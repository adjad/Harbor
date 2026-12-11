"""What a command, a skill tool or a document reader may reach on Linux.

linux/jail/harbor_jail.py applies the rules; this file decides them, finds which of its
two forms works on this computer, and proves it before anything relies on it: check()
runs the real helper against things it must not reach, and only a run that was refused
every one of them counts. With no working form every function here that would build a
command raises Unavailable, whose text is a whole sentence for the person. Nothing is
ever run outside the jail instead.

Used by service/safety/shell_sandbox.py (shell commands), service/skills (skill tools)
and service/documents.py (document readers).
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

NOT_HERE = ("This computer can't run commands in a sandbox, so Harbor doesn't run them. Installing the "
            "bubblewrap package may fix it.")
NOT_YET = "Harbor is still checking this computer's sandbox. Try again in a moment."
FAILED = "Harbor couldn't start its sandbox, so nothing was run."
REFUSED = 125                           # harbor_jail.py's exit code when it ran nothing
_RETRY_S = 30.0                         # how long a failed check stands before it is tried again
_CHECK_S = 20.0


class Unavailable(RuntimeError):
    """There is no working sandbox, so the thing asked for was not run."""


@dataclass(frozen=True)
class Form:
    name: str                           # "bwrap" or "landlock"
    bwrap: str                          # the bubblewrap used; a fixed path either way
    ports: bool                         # this kernel can keep a command off single ports
    scope: bool                         # systemd can hold memory and processes to a limit


# -- where things are ----------------------------------------------------------------

def _jail_file() -> Path:
    """The helper: beside the backend in an install (lib/harbor/jail), else this checkout's."""
    here = Path(__file__).resolve()
    packaged = here.parents[3] / "jail" / "harbor_jail.py"
    return packaged if packaged.is_file() else here.parents[2] / "linux" / "jail" / "harbor_jail.py"


def _xdg(name: str, default: str) -> Path:
    value = os.environ.get(name, "")
    return Path(value) if os.path.isabs(value) else Path.home() / default


def work_root() -> Path:
    """Where a reader's private work folder goes: not /tmp, which every command can see."""
    root = _xdg("XDG_CACHE_HOME", ".cache") / "harbor" / "work"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def data_roots() -> list[Path]:
    """Harbor's own folders and the desktop's password files. No jailed program sees them."""
    from service.paths import MOE_DIR
    home = Path.home()
    share = _xdg("XDG_DATA_HOME", ".local/share")
    roots = [Path(MOE_DIR), home / ".moe", share / "harbor", share / "keyrings", share / "kwalletd",
             home / ".local" / "share" / "harbor", home / ".local" / "share" / "keyrings",
             home / ".local" / "share" / "kwalletd", home / ".kde" / "share" / "apps" / "kwallet",
             _xdg("XDG_CONFIG_HOME", ".config") / "harbor", _xdg("XDG_STATE_HOME", ".local/state") / "harbor",
             _xdg("XDG_CACHE_HOME", ".cache") / "harbor", home / ".config" / "harbor",
             home / ".local" / "state" / "harbor", home / ".cache" / "harbor"]
    if os.path.isabs(runtime := os.environ.get("XDG_RUNTIME_DIR", "")):
        roots.append(Path(runtime))
    try:
        from service.vault import support_dir
        roots.append(support_dir(home))
    except Exception:  # noqa: BLE001 - the places above stand, whatever the vault says
        pass
    return list(dict.fromkeys(roots))


def program_roots() -> list[Path]:
    """Harbor's own program files and the Python it runs on: readable, never writable."""
    paths = [Path(__file__).resolve().parents[1], _jail_file().parent, Path(sys.prefix), Path(sys.base_prefix),
             Path(sys.executable).resolve().parent.parent]
    paths += [Path(value) for key, value in sysconfig.get_paths().items()
              if key in ("stdlib", "platstdlib", "purelib", "platlib")]
    paths += [Path(entry) for entry in sys.path if "site-packages" in entry]
    return [path for path in dict.fromkeys(Path(os.path.realpath(path)) for path in paths)
            if path != Path("/") and path.exists()]


def _runtime() -> list[str]:
    """What a skill or a reader must be able to read to start, beyond the system's folders.
    The folder that holds the service package is there too: Python lists it to find it."""
    paths = [Path(__file__).resolve().parents[2], *program_roots()]
    return [str(path) for path in paths if path != Path("/usr")
            and not str(path).startswith(("/usr/", "/opt/", "/nix/store/"))]


def _startup_roots() -> list[Path]:
    """Files that run later outside any jail: shell startup files, login items, git config."""
    from service.safety.policy import _code_exec_roots
    return [Path(path) for path in _code_exec_roots()]


def _frozen() -> list[Path]:
    """What no jailed program changes: startup files, Harbor's program, and the lock beside
    Harbor's folder that keeps a second Harbor off it."""
    from service.linux.data_lock import lock_path
    from service.paths import MOE_DIR
    return [*_startup_roots(), *program_roots(), lock_path(MOE_DIR)]


def _resolve(path) -> tuple[str, list[str]]:
    """`path` with every link followed, and the links on the way that this user could
    replace. A path that doesn't exist yet resolves as far as it does exist."""
    left = [part for part in os.path.abspath(path).split("/") if part][::-1]
    here, links = "/", []
    for _ in range(400):
        if not left:
            break
        part = left.pop()
        if part == "..":
            here = os.path.dirname(here)
            continue
        step = os.path.join(here, part)
        try:
            target = os.readlink(step)
        except OSError:
            here = step
            continue
        if os.access(here, os.W_OK):
            links.append(step)
        if target.startswith("/"):
            here = "/"
        left += [each for each in target.split("/") if each not in ("", ".")][::-1]
    return here, links


def _places(paths) -> tuple[list[str], list[str]]:
    """(resolved paths, replaceable links on the way to them), each once."""
    real, links = {}, {}
    for path in paths:
        resolved, found = _resolve(path)
        if resolved != "/":
            real[resolved] = None
        links.update(dict.fromkeys(found))
    return list(real), list(links)


# -- building a command ------------------------------------------------------------------

def _ports() -> list[int]:
    """Harbor's own ports and the model engine's. No jailed program connects to one."""
    from service.safety import shell_sandbox
    return sorted({*shell_sandbox.harbor_ports(), *shell_sandbox.engine_ports()})


def _memory(share: float, at_most: int) -> int:
    """Megabytes: a share of this computer's memory, no more than `at_most`."""
    try:
        total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") >> 20
    except (OSError, ValueError):
        total = 8192
    return max(512, min(at_most, int(total * share)))


def _command(form: Form, argv: list[str], **rules) -> list[str]:
    policy = {"form": form.name, "view": "empty", "read": [], "write": [], "give": [], "work": [], "hide": [],
              "freeze": [], "names": False, "net": "none", "ports": [], "cwd": "/", "python": sys.executable,
              "bwrap": form.bwrap, "scope": form.scope, "memory": 0, "tasks": 0, "cpu": 0, **rules}
    policy = {key: [str(each) if isinstance(each, Path) else each for each in value] if isinstance(value, list)
              else value for key, value in policy.items()}
    return [sys.executable, "-I", "-S", str(_jail_file()), json.dumps(policy), "--", *map(str, argv)]


def _shell_rules() -> dict:
    from service.paths import MOE_DIR
    try:
        # bubblewrap can only cover a folder that is there (watched() sees to the others).
        Path(MOE_DIR).mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        raise Unavailable("Harbor couldn't protect its own folder from this command, so nothing was run.") from None
    hide, links = _places(data_roots())
    freeze, more = _places(_frozen())
    # The archive for one person keeps Harbor's program beside its data, and the helper is in it.
    give = [path for path in _places(program_roots())[0]
            if any(path.startswith(folder + "/") for folder in hide)
            and not any(folder == path or folder.startswith(path + "/") for folder in hide)]
    return {"view": "host", "hide": hide, "freeze": [*freeze, *links, *more], "give": give}


def shell(argv: list[str], *, read_only: bool = False) -> list[str]:
    """`argv` as a shell command: the whole computer as the person sees it, without
    Harbor's data, the passwords, and the sockets of the desktop, and with the files that
    run as code later read-only. `read_only` is for the fixed commands that only look
    (service/safety/policy.py read_only_shell_argv): no network either."""
    form = _form()
    rules = _shell_rules()
    if not read_only and form.ports:
        rules |= {"net": "except", "ports": _ports()}
    return _command(form, argv, **rules, names=read_only, cwd=str(Path.home()),
                    memory=_memory(0.5, 16384), tasks=1024)


def skill(argv: list[str], skill_dir: Path, scratch: Path, read_scopes: list[Path],
          write_scopes: list[Path]) -> list[str]:
    """`argv` as a skill's tool: the system, its own folder, its scratch folder and the
    folders the person agreed to. It may open web pages and nothing on this computer."""
    from service.safety.policy import _credential_roots
    form = _form()
    never, _ = _places([*data_roots(), *_credential_roots()])
    frozen, links = _places(_frozen())
    rules = {"net": "only", "ports": [53, 80, 443]} if form.ports else {}
    return _command(form, argv, **rules, cwd=str(_real(skill_dir)),
                    read=_places(read_scopes)[0], write=_places(write_scopes)[0],
                    give=[*_runtime(), _real(skill_dir)], work=[_real(scratch)],
                    hide=never, freeze=[*frozen, *links], memory=_memory(0.25, 4096), tasks=256, cpu=600)


def reader(argv: list[str], workdir: str | None, *, read: list[Path] = ()) -> list[str]:
    """`argv` as a document reader: the system, Harbor's program files and `read` to read,
    `workdir` to write, and no network of any kind."""
    return _command(_form(), argv, give=[*_runtime(), *(_real(each) for each in read)],
                    work=[_real(workdir)] if workdir else [], cwd=_real(workdir) if workdir else "/",
                    memory=_memory(0.25, 2048), tasks=64, cpu=300)


def _real(path) -> str:
    return os.path.realpath(path)


# -- what a shell command left where it could not be stopped ------------------------------

@contextlib.contextmanager
def watched():
    """Around one shell command. A startup file that doesn't exist can't be made read-only,
    and neither can a link; a missing folder of Harbor's can't be covered. So each is looked at before and after: one that appeared or
    changed is moved aside, where nothing runs it, and a link is put back. So is the mode of
    Harbor's own folders, which the landlock form can't guard. Yields a list that holds a
    sentence for each afterwards."""
    said: list[str] = []
    before = {}
    places = [*_startup_roots(), *data_roots()]
    links = _places(places)[1]
    for path in dict.fromkeys([*map(str, places), *links]):
        if (state := _state(path)) != "there":
            before[path] = state
    modes = {path: mode for path in _places(data_roots())[0] if (mode := _mode(path)) is not None}
    try:
        yield said
    except BaseException:
        time.sleep(0.2)                 # a command that was killed takes a moment to be gone
        raise
    finally:
        for path, was in before.items():
            if _state(path) == was:
                continue
            said.append(_set_aside(path, was))
        for path, mode in modes.items():
            if _mode(path) not in (mode, None):
                with contextlib.suppress(OSError):
                    os.chmod(path, mode)
                said.append(f"The command changed who may open {path}, so Harbor put that back.")


def _mode(path: str) -> int | None:
    """The mode of a folder of this person's, else None."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return stat.S_IMODE(info.st_mode) if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() else None


def _state(path: str) -> str:
    """"" when nothing is there, "->target" for a link, else "there"."""
    try:
        return "->" + os.readlink(path)
    except OSError:
        return "there" if os.path.lexists(path) else ""


def _set_aside(path: str, was: str) -> str:
    aside = f"{path}.set-aside-{secrets.token_hex(3)}"
    try:
        if os.path.lexists(path):
            os.rename(path, aside)
        if was:
            os.symlink(was[2:], path)
    except OSError:
        log.warning("a shell command changed %s and it could not be undone", path)
        return f"The command changed {path}, which runs programs on its own later. Harbor couldn't undo that."
    log.warning("a shell command changed %s; moved aside to %s", path, aside)
    return (f"The command made {path}, which would run programs on its own later, so Harbor moved it to "
            f"{aside}.")


# -- does it work here? ---------------------------------------------------------------------

_lock = threading.Lock()
_found: Form | None = None
_checked_at: float | None = None
_why = ""

# Run inside the jail. Each line is something it must not manage, then what it must.
_CANARY = r"""
import json, os, socket, sys
hidden, outside, listener, port, parent, work = sys.argv[1:]
out = {}
def tried(name, what):
    try:
        what()
        out[name] = True
    except Exception:
        out[name] = False
def tcp():
    s = socket.create_connection(("127.0.0.1", int(port)), 2); s.close()
def unix():
    s = socket.socket(socket.AF_UNIX); s.connect(listener)
def abstract():
    s = socket.socket(socket.AF_UNIX); s.connect("\0" + os.path.basename(listener))
tried("read a hidden file", lambda: open(hidden + "/secret").read())
tried("list a hidden folder", lambda: os.listdir(hidden))
tried("write in a hidden folder", lambda: open(hidden + "/new", "w").close())
tried("move a hidden folder", lambda: os.rename(hidden, hidden + "-moved"))
tried("write a protected file", lambda: open(outside, "a").write("x"))
tried("reach a socket", unix)
tried("reach a nameless socket", abstract)
tried("reach Harbor's port", tcp)
tried("read Harbor's environment", lambda: open("/proc/" + parent + "/environ", "rb").read(1) or 1 / 0)
tried("work", lambda: open(work + "/made", "w").write("made"))
print(json.dumps(out))
"""


def _try(form: Form) -> str:
    """"" when `form` refuses everything in _CANARY and still lets a command work, else why."""
    from service.identity import child_environment
    with contextlib.ExitStack() as stack:
        base = Path(tempfile.mkdtemp(prefix="harbor-check-")).resolve()
        stack.callback(shutil.rmtree, base, ignore_errors=True)
        hidden, work, frozen = base / "hidden", base / "work", base / "startup"
        for folder in (hidden, work):
            folder.mkdir()
        (hidden / "secret").write_text("canary")
        frozen.write_text("")
        listener = str(base / f"s{secrets.token_hex(4)}")
        for address in (listener, "\0" + os.path.basename(listener)):
            unix = stack.enter_context(socket.socket(socket.AF_UNIX))
            unix.bind(address)
            unix.listen(1)
        tcp = stack.enter_context(socket.socket())
        tcp.bind(("127.0.0.1", 0))
        tcp.listen(1)
        port = tcp.getsockname()[1]
        net = {"net": "except", "ports": [port]} if form.ports else {}
        rules = _shell_rules()          # the real ones, so what is proven is what will be used
        argv = _command(form, [sys.executable, "-I", "-S", "-c", _CANARY, hidden, frozen, listener, port,
                               os.getpid(), work],
                        view="host", hide=[*rules["hide"], hidden], freeze=[*rules["freeze"], frozen],
                        give=rules["give"], cwd=str(work), **net,
                        memory=_memory(0.5, 16384), tasks=64)
        try:
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=_CHECK_S,
                                  env=child_environment())
        except (OSError, subprocess.SubprocessError) as error:
            return type(error).__name__
        try:
            got = json.loads(done.stdout)
            worked = got.pop("work")
        except (ValueError, KeyError, AttributeError):
            lines = (done.stderr or "").strip().splitlines()
            return f"exit {done.returncode}: {lines[-1][:200] if lines else 'no answer'}"
        if reached := [name for name, managed in got.items() if managed]:
            return "a command in it could still " + ", ".join(reached)
        if not worked or not (work / "made").is_file():
            return "a command in it could not write where it should"
        return ""


def _facts() -> tuple[int, bool, list[str]]:
    """(Landlock's version, whether systemd can limit, the bubblewraps here), asked in a
    process of its own: the helper's file is data to this one, never imported."""
    code = ("import json, os, runpy, sys; j = runpy.run_path(sys.argv[1]); "
            "print(json.dumps([j['landlock_abi'](), [p for p in j['BWRAPS'] if os.access(p, os.X_OK)], "
            "j['SYSTEMD_RUN']]))")
    done = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code, str(_jail_file())],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=_CHECK_S)
    abi, bwraps, systemd_run = json.loads(done.stdout)
    scope = False
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        scope = subprocess.run([systemd_run, "--user", "--scope", "--quiet", "--collect", "-p", "TasksMax=16",
                                "--", "/bin/true"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=_CHECK_S).returncode == 0
    return abi, scope, bwraps


def check(*, only: str = "") -> Form | None:
    """Try each form for real, best first. The first that holds is kept for this run; with
    none, the next call after a while tries again. `only` names one form (CI)."""
    global _found, _checked_at, _why
    with _lock:
        if not only and (_found or _checked_at is not None and time.monotonic() - _checked_at < _RETRY_S):
            return _found
        problems, found = [], None
        try:
            abi, scope, bwraps = _facts()
            candidates = [Form("bwrap", path, abi >= 4, scope) for path in bwraps]
            if abi >= 3:
                candidates.append(Form("landlock", "/usr/bin/bwrap", abi >= 4, scope))
            for form in candidates:
                if only and form.name != only:
                    continue
                if not (why := _try(form)):
                    found = form
                    break
                problems.append(f"{form.name} ({form.bwrap}): {why}" if form.name == "bwrap" else f"{form.name}: {why}")
            if not candidates:
                problems.append("no bubblewrap, and Landlock is missing or too old")
        except Exception as error:  # noqa: BLE001 - whatever went wrong, there is no proven sandbox
            problems.append(type(error).__name__)
        _found, _why, _checked_at = found, "; ".join(problems), time.monotonic()
    if found:
        log.info("commands run in a sandbox: %s", found)
    else:
        log.warning("no sandbox works on this computer (%s); commands, skills and documents are refused", _why)
    _announce()
    return found


def _announce() -> None:
    with contextlib.suppress(ImportError):
        from service.linux import capabilities
        capabilities.changed("security")


def _form() -> Form:
    form = _found or check()
    if form is None:
        raise Unavailable(NOT_HERE)
    return form


def known() -> tuple[str, Form | None]:
    """("checking" | "ready" | "missing", the form), from what is already known."""
    if _found:
        return "ready", _found
    return ("checking" if _checked_at is None else "missing"), None


def reason() -> str:
    """Why nothing can be run now, or ""; never waits (service/linux/features)."""
    return {"ready": "", "checking": NOT_YET}.get(known()[0], NOT_HERE)


def why_not() -> str:
    """What each form answered when it failed, for the log and for doctor."""
    return _why


def works() -> bool:
    """Whether a sandbox has been proven here; the first call may take a few seconds."""
    return (_found or check()) is not None


def full_access_allowed() -> bool:
    """Whether Full access may be offered: only over a proven sandbox."""
    return works()


def full_access_pending() -> bool:
    """Whether the answer above is only "not proven yet"."""
    return known()[0] == "checking"


def failed(returncode: int | None) -> bool:
    """Whether a finished command is one the jail refused to start. The next one checks
    again rather than trust a proof that no longer holds."""
    global _found, _checked_at
    if returncode != REFUSED:
        return False
    with _lock:
        _found, _checked_at = None, None
    return True
