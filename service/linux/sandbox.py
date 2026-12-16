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
import fcntl
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

log = logging.getLogger(__name__)

NOT_HERE = ("This computer can't run commands in a sandbox, so Harbor doesn't run them. Installing the "
            "bubblewrap package may fix it.")
NOT_YET = "Harbor is still checking this computer's sandbox. Try again in a moment."
FAILED = "Harbor couldn't start its sandbox, so nothing was run."
UNSURE = "Harbor's sandbox stopped with an error, and Harbor can't tell whether the command ran."
REFUSED = 125                           # harbor_jail.py's exit code when it ran nothing; a command can use it too
_RETRY_S = 30.0                         # how long a failed check stands before it is tried again
_CHECK_S = 20.0
_RETRY_AT_MOST_S = 900.0                # Harbor checks by itself again and again, less and less often


class Unavailable(RuntimeError):
    """There is no working sandbox, so the thing asked for was not run."""


@dataclass(frozen=True)
class Form:
    name: str                           # "bwrap" or "landlock"
    bwrap: str                          # the bubblewrap used; a fixed path either way
    ports: bool                         # this kernel can keep a command off single ports
    scope: bool                         # systemd can hold memory and processes to a limit


# -- handing a command to the helper --------------------------------------------------------

# Linux's own numbers (include/uapi/linux/fcntl.h and memfd.h), for interpreters built
# without them: the packaged one's fcntl has no F_ADD_SEALS, though every kernel it runs on
# can seal. Elsewhere there is nothing to seal, so no numbers.
_LINUX = sys.platform.startswith("linux")
F_ADD_SEALS = getattr(fcntl, "F_ADD_SEALS", 1024 + 9) if _LINUX else None
F_GET_SEALS = getattr(fcntl, "F_GET_SEALS", 1024 + 10) if _LINUX else None
F_SEAL_SEAL = getattr(fcntl, "F_SEAL_SEAL", 0x1)
F_SEAL_SHRINK = getattr(fcntl, "F_SEAL_SHRINK", 0x2)
F_SEAL_GROW = getattr(fcntl, "F_SEAL_GROW", 0x4)
F_SEAL_WRITE = getattr(fcntl, "F_SEAL_WRITE", 0x8)
MFD_CLOEXEC = getattr(os, "MFD_CLOEXEC", 0x1)
MFD_ALLOW_SEALING = getattr(os, "MFD_ALLOW_SEALING", 0x2)


def private_file(name: str, data: bytes = b""):
    """An open file in memory, never on disk, with no name that anybody else could open. With
    `data` it holds that, can't be changed any more and is read from its start. On Linux, if
    it can't be sealed, nothing is handed over: Unavailable."""
    if hasattr(os, "memfd_create"):
        made = os.fdopen(os.memfd_create(name, MFD_CLOEXEC | MFD_ALLOW_SEALING), "w+b", buffering=0)
    else:                               # a Mac, where only tests come here
        made = tempfile.TemporaryFile(buffering=0)
    if data:
        left = memoryview(data)
        while left:
            left = left[made.write(left):]
        made.seek(0)
        if not _seal(made.fileno()) and F_ADD_SEALS is not None:
            made.close()
            raise Unavailable(FAILED)
    return made


class Command(list):
    """A command line for harbor_jail.py. What it runs, and by which rules, is in a file it is
    handed and not on the line: systemd-run would expand $ there, and write it to the journal.
    Start it with `given`, or the helper has nothing to run. `outcome` is the helper's own word."""

    def __init__(self, policy: dict, argv: list[str]):
        self.order = private_file("harbor-order", json.dumps({"policy": policy, "argv": argv}).encode())
        self.report = private_file("harbor-report")
        super().__init__([sys.executable, "-I", "-S", str(_jail_file()), "--start", str(self.order.fileno()),
                          str(self.report.fileno())])

    @property
    def given(self) -> dict:
        return {"pass_fds": (self.order.fileno(), self.report.fileno())}

    def outcome(self) -> str:
        """Once it has ended or was stopped: "started", "refused" or "" (can't tell). The helper
        must write "started" here before it starts anything. The report is sealed before it is
        read, so without that word nothing ran, and nothing will any more."""
        sealed = _seal(self.report.fileno())
        if b"started" in os.pread(self.report.fileno(), 64, 0):
            return "started"
        return "refused" if sealed else ""


def _seal(number: int) -> bool:
    """Whether nothing can be written to this open file from now on."""
    if F_ADD_SEALS is None:
        return False
    with contextlib.suppress(OSError):  # it is sealed already
        fcntl.fcntl(number, F_ADD_SEALS, F_SEAL_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL)
    with contextlib.suppress(OSError):
        return bool(fcntl.fcntl(number, F_GET_SEALS) & F_SEAL_WRITE)
    return False


def settle(command) -> str:
    """After `command` has ended or was stopped: "" when the helper started it, else a sentence
    for the person. Without that word the sandbox is no longer trusted, and the next command
    proves it again. A plain list (a Mac, or nothing to settle) is always ""."""
    global _found, _checked_at
    if not isinstance(command, Command) or (said := command.outcome()) == "started":
        return ""
    _found, _checked_at = None, None    # no lock: a check that is running now is a newer proof
    _check_later(0)
    return FAILED if said == "refused" else UNSURE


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
    """Where a reader's private work folder goes: in Harbor's own folder, so a document's pages
    and sound are inside the vault when it is on. Not /tmp, which every command can see; no
    command sees this folder either (data_roots), and a reader is given only its own."""
    from service.paths import MOE_DIR
    root = Path(MOE_DIR) / "reader-work"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def forget_old_work() -> None:
    """At the service's start, before any reader runs: what readers left behind goes. That is
    each folder in work_root(), and the whole folder earlier builds used, ~/.cache/harbor/work,
    which a vault never covered. A link is removed, never followed."""
    import shutil
    from service.paths import MOE_DIR
    for root, whole in ((_xdg("XDG_CACHE_HOME", ".cache") / "harbor" / "work", True),
                        (Path(MOE_DIR) / "reader-work", False)):
        try:
            if root.is_symlink():
                root.unlink()
                continue
            if not root.is_dir():
                continue
            for each in ([root] if whole else list(root.iterdir())):
                if each.is_symlink() or not each.is_dir():
                    each.unlink()
                else:
                    shutil.rmtree(each)
        except OSError as error:
            log.warning("couldn't remove a reader's old work folder (%s)", type(error).__name__)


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
    """Files that run later outside any jail, or let somebody in: shell startup files, login
    items, git and ssh settings. Also where XDG_CONFIG_HOME and XDG_DATA_HOME moved them."""
    from service.safety.policy import _code_exec_roots
    home = Path.home()
    roots = [Path(path) for path in _code_exec_roots()]
    roots += [home / name for name in (".bash_aliases", ".pam_environment", ".ssh/authorized_keys",
                                       ".ssh/authorized_keys2", ".ssh/rc", ".ssh/environment", ".ssh/config")]
    for name, default in (("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share")):
        moved = _xdg(name, default)
        roots += [moved / root.relative_to(home / default) for root in roots if (home / default) in root.parents]
    return list(dict.fromkeys(roots))


def _own_folders() -> list[Path]:
    """The folders that are only Harbor's, where this launch keeps them."""
    from service.paths import MOE_DIR
    return list(dict.fromkeys([Path(MOE_DIR), _xdg("XDG_DATA_HOME", ".local/share") / "harbor",
                               _xdg("XDG_CONFIG_HOME", ".config") / "harbor",
                               _xdg("XDG_STATE_HOME", ".local/state") / "harbor",
                               _xdg("XDG_CACHE_HOME", ".cache") / "harbor"]))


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


def _command(form: Form, argv: list[str], **rules) -> Command:
    policy = {"form": form.name, "view": "empty", "read": [], "write": [], "give": [], "work": [], "hide": [],
              "freeze": [], "names": False, "net": "none", "ports": [], "cwd": "/", "python": sys.executable,
              "bwrap": form.bwrap, "scope": form.scope, "memory": 0, "tasks": 0, "cpu": 0, **rules}
    policy = {key: [str(each) if isinstance(each, Path) else each for each in value] if isinstance(value, list)
              else value for key, value in policy.items()}
    return Command(policy, [str(each) for each in argv])


def _shell_rules(*, make: bool = True) -> dict:
    """With `make` False (`harbor doctor`, which only looks), Harbor's folders are not made:
    those that aren't there are left out, as the helper leaves out any it can't find."""
    from service.paths import MOE_DIR
    # bubblewrap can only cover a folder that is there. One that Harbor makes while a command
    # runs would be open to it. Where this person can't make one, nothing of theirs can either.
    for folder in _own_folders() if make else ():
        try:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            if folder != Path(MOE_DIR):
                continue
            raise Unavailable("Harbor couldn't protect its own folders from this command, so nothing was run.") from None
    hide, links = _places(data_roots())
    freeze, more = _places(_frozen())
    # The archive for one person keeps Harbor's program beside its data, and the helper is in it.
    give = [path for path in _places(program_roots())[0]
            if any(path.startswith(folder + "/") for folder in hide)
            and not any(folder == path or folder.startswith(path + "/") for folder in hide)]
    return {"view": "host", "hide": hide, "freeze": [*freeze, *links, *more], "give": give}


def shell(argv: list[str], *, read_only: bool = False) -> Command:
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
          write_scopes: list[Path]) -> Command:
    """`argv` as a skill's tool: the system, its own folder, its scratch folder and the
    folders the person agreed to. It may connect to ports 53, 80 and 443, and send datagrams,
    anywhere: on this computer too, since neither form can tell one address from another.
    The card that asks about a new tool says so (service/skills/scopes.py describe)."""
    from service.safety.policy import _credential_roots
    form = _form()
    never, _ = _places([*data_roots(), *_credential_roots()])
    frozen, links = _places(_frozen())
    rules = {"net": "only", "ports": [53, 80, 443]} if form.ports else {}
    return _command(form, argv, **rules, cwd=str(_real(skill_dir)),
                    read=_places(read_scopes)[0], write=_places(write_scopes)[0],
                    give=[*_runtime(), _real(skill_dir)], work=[_real(scratch)],
                    hide=never, freeze=[*frozen, *links], memory=_memory(0.25, 4096), tasks=256, cpu=600)


def reader(argv: list[str], workdir: str | None, *, read: list[Path] = ()) -> Command:
    """`argv` as a document reader: the system, Harbor's program files and `read` to read,
    `workdir` to write, and no network of any kind."""
    return _command(_form(), argv, give=[*_runtime(), *(_real(each) for each in read)],
                    work=[_real(workdir)] if workdir else [], cwd=_real(workdir) if workdir else "/",
                    memory=_memory(0.25, 2048), tasks=64, cpu=300)


def speech(argv: list[str], *, read: list[Path | str] = ()) -> Command:
    """`argv` as a speech worker (service/linux/voice): the system and Harbor's program files to
    read, and `read`, the folders of the model it loads. Nothing to write, no network of any
    kind, at most half this computer's memory up to 4 GiB, and no limit on processor time: a
    meeting is heard for hours (reader's 300 s would end it). Unavailable when no form works;
    ValueError for a folder that is not absolute, or would show it Harbor's or the desktop's
    saved passwords or keys."""
    folders = [_speech_folder(each) for each in read]
    return _command(_form(), argv, give=[*_runtime(), *folders],
                    memory=_memory(0.5, 4096), tasks=64)


def _speech_folder(path: Path | str) -> str:
    from service.safety.policy import _credential_roots
    if not os.path.isabs(str(path)):
        raise ValueError(f"a model folder must be absolute: {path!r}")
    real = Path(_real(path))
    if real == Path("/") or real == Path(_real(Path.home())):
        raise ValueError(f"too wide for a speech model: {real}")
    secrets = [Path(_real(each)) for each in (*_credential_roots(), *_password_stores())]
    wide = [Path(_real(each)) for each in data_roots()]
    if any(real.is_relative_to(each) or each.is_relative_to(real) for each in secrets) \
            or any(each.is_relative_to(real) for each in wide):
        raise ValueError(f"a speech model can't read {real}: it holds saved passwords or keys")
    return str(real)


def _password_stores() -> list[Path]:
    """The folders inside data_roots() that hold passwords: Harbor's file and the keyrings."""
    home = Path.home()
    share = _xdg("XDG_DATA_HOME", ".local/share")
    return [share / "harbor", share / "keyrings", share / "kwalletd", home / ".local" / "share" / "harbor",
            home / ".local" / "share" / "keyrings", home / ".local" / "share" / "kwalletd",
            home / ".kde" / "share" / "apps" / "kwallet"]


def _real(path) -> str:
    return os.path.realpath(path)


# -- what a shell command left where it could not be stopped ------------------------------

@contextlib.contextmanager
def watched(said: list[str] | None = None):
    """Around one shell command. A startup file that doesn't exist can't be made read-only,
    and neither can a link. So each is looked at before and after: a startup file that
    appeared is moved aside, where nothing runs it, and a link is put back. Other programs
    run at the same time, so what is said never names who did it. Harbor's data and the
    keyrings are never moved: something else may have made them just now, and saved passwords
    would be gone. The landlock form can't guard the modes of Harbor's own files, so those
    are put back. Yields a list that holds a sentence for each afterwards."""
    said = [] if said is None else said
    data = data_roots()
    startup = [path for path in _startup_roots() if not _holds_data(path, data)]
    links = _places([*startup, *data])[1]
    data_links = {*_places(data)[1]}
    before = {path: state for path in dict.fromkeys([*map(str, startup), *links])
              if (state := _state(path)) != "there"}
    modes = _modes()
    try:
        yield said
    except BaseException:
        time.sleep(0.2)                 # a command that was killed takes a moment to be gone
        raise
    finally:
        for path, was in before.items():
            if (now := _state(path)) == was:
                continue
            if was and now != "there":
                said.append(_point_back(path, was[2:]))
            elif path in data_links:
                said.append(f"{path} was a link to {was[2:]} and changed while the command ran. Harbor left it as it "
                            "is, so check it: Harbor's data or your saved passwords may be in the other place.")
            else:
                said.append(_set_aside(path, was))
        if changed := sum(_put_back(path, *was) for path, was in sorted(modes.items())):
            said.append(f"Who may open {changed} of Harbor's own files or folders changed while the command ran, so "
                        "Harbor put that back.")


def _holds_data(path: Path, data: list[Path]) -> bool:
    """Whether `path` is one of `data`, or inside one, or holds one."""
    return any(path == each or each in path.parents or path in each.parents for each in data)


def _modes() -> dict[str, tuple[int, int]]:
    """Harbor's folders, and in the landlock form all that is in its own: path -> (file, mode)."""
    tops = [path for path in _places(data_roots())[0] if _own(path, folder=True)]
    found = {path: seen for path in tops if (seen := _own(path, folder=True))}
    if not _found or _found.name != "landlock":
        return found
    programs = {*_places(program_roots())[0]}
    own = {*_places(_own_folders())[0]}
    for top in tops:
        if top not in own:
            continue
        for folder, folders, files in os.walk(top):
            folders[:] = [name for name in folders if os.path.join(folder, name) not in programs]
            for name in (*folders, *files):
                path = os.path.join(folder, name)
                if seen := _own(path):
                    found[path] = seen
    return found


def _own(path: str, *, folder: bool = False) -> tuple[int, int] | None:
    """(inode, mode) of a file or folder of this person's, else None."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    kind = stat.S_ISDIR(info.st_mode) or not folder and stat.S_ISREG(info.st_mode)
    return (info.st_ino, stat.S_IMODE(info.st_mode)) if kind and info.st_uid == os.getuid() else None


def _put_back(path: str, inode: int, was: int) -> bool:
    """Give the owner back what was taken and take back what others were given. A mode that
    Harbor itself made stricter meanwhile stays."""
    now = _own(path)
    if now is None or now[0] != inode:
        return False
    mode = (now[1] | was & 0o700) & ~(now[1] & ~was & 0o7077)
    if mode == now[1]:
        return False
    with contextlib.suppress(OSError):
        os.chmod(path, mode)
        return True
    return False


def _state(path: str) -> str:
    """"" when nothing is there, "->target" for a link, else "there"."""
    try:
        return "->" + os.readlink(path)
    except OSError:
        return "there" if os.path.lexists(path) else ""


def _point_back(path: str, target: str) -> str:
    """A link that points elsewhere now, or is gone, is made again. Nothing is lost by that."""
    new = f"{path}.harbor-{secrets.token_hex(3)}"
    try:
        os.symlink(target, new)
        os.replace(new, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(new)
        return f"The link {path} changed while the command ran, and Harbor couldn't point it back to {target}."
    return f"The link {path} changed while the command ran, so Harbor pointed it back to {target}."


def _set_aside(path: str, was: str) -> str:
    aside = f"{path}.set-aside-{secrets.token_hex(3)}"
    try:
        os.rename(path, aside)
        if was:
            os.symlink(was[2:], path)
    except OSError:
        log.warning("a startup file appeared while a command ran and could not be moved aside")
        return (f"{path} appeared or changed while the command ran. It runs programs on its own later, and Harbor "
                "couldn't move it aside.")
    log.warning("a startup file appeared while a command ran; it was moved aside")
    return (f"{path} appeared or changed while the command ran. It would run programs on its own later, so Harbor "
            f"moved it to {aside}. If you made it yourself, you can move it back.")


# -- does it work here? ---------------------------------------------------------------------

_lock = threading.Lock()
_found: Form | None = None
_checked_at: float | None = None
_why = ""
_failures = 0                           # checks in a row that found nothing
_timer: threading.Timer | None = None
_until: float | None = None             # a check with a time limit (doctor's) ends by then


def _time_left() -> float:
    return _CHECK_S if _until is None else max(0.1, min(_CHECK_S, _until - time.monotonic()))


_REAP_S = 2.0                           # how long a killed trial's output is waited for


def _out_of_time() -> bool:
    return _until is not None and time.monotonic() >= _until


def _run_child(argv, **given) -> subprocess.CompletedProcess:
    """A trial command in a process group of its own. When it takes too long, the whole group
    is killed and waited for, so no helper, bubblewrap or systemd-run outlives the check. That
    wait is bounded too: something outside the group may still hold the output open, and then
    the pipes are closed rather than read, and the trial still counts as failed."""
    child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=True, **given)
    try:
        out, err = child.communicate(timeout=_time_left())
    except BaseException:
        with contextlib.suppress(OSError):
            os.killpg(child.pid, signal.SIGKILL)
        try:
            child.communicate(timeout=_REAP_S)
        except subprocess.TimeoutExpired:
            for pipe in (child.stdout, child.stderr):
                with contextlib.suppress(OSError):
                    pipe.close()
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(timeout=_REAP_S)
        raise
    return subprocess.CompletedProcess(argv, child.returncode, out, err)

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
        rules = _shell_rules(make=_until is None)   # the real ones, so what is proven is what will be used
        argv = _command(form, [sys.executable, "-I", "-S", "-c", _CANARY, hidden, frozen, listener, port,
                               os.getpid(), work],
                        view="host", hide=[*rules["hide"], hidden], freeze=[*rules["freeze"], frozen],
                        give=rules["give"], cwd=str(work), **net,
                        memory=_memory(0.5, 16384), tasks=64)
        try:
            done = _run_child(argv, env=child_environment(), **argv.given)
        except (OSError, subprocess.SubprocessError, Unavailable) as error:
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
        if argv.outcome() != "started":
            return "it could not say that a command had started"
        return ""


def _facts() -> tuple[int, bool, list[str]]:
    """(Landlock's version, whether systemd can limit, the bubblewraps here), asked in a
    process of its own: the helper's file is data to this one, never imported."""
    code = ("import json, os, runpy, sys; j = runpy.run_path(sys.argv[1]); "
            "print(json.dumps([j['landlock_abi'](), [p for p in j['BWRAPS'] if os.access(p, os.X_OK)], "
            "j['SYSTEMD_RUN']]))")
    done = _run_child([sys.executable, "-I", "-S", "-B", "-c", code, str(_jail_file())])
    abi, bwraps, systemd_run = json.loads(done.stdout)
    scope = False
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        scope = subprocess.run([systemd_run, "--user", "--scope", "--quiet", "--collect",
                                "--description=Harbor: can this system limit a program",
                                "-p", "TasksMax=16", "--", "/bin/true"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=_time_left()).returncode == 0
    return abi, scope, bwraps


def check(*, only: str = "", within: float | None = None) -> Form | None:
    """Try each form for real, best first. The first that holds is kept for this run; with
    none, the next call after a while tries again. `only` names one form (CI).

    `within` (seconds) is for a process that only looks, such as `harbor doctor`'s: no later
    check is planned, nobody is told, and when time runs out first nothing is recorded, so
    the answer stays "checking". Every trial has ended and is cleaned up when this returns."""
    global _found, _checked_at, _why, _failures, _until
    looking = within is not None
    with _lock:
        if not only and (_found or _checked_at is not None and time.monotonic() - _checked_at < _RETRY_S):
            return _found
        problems, found, _until = [], None, (time.monotonic() + within if looking else None)
        try:
            abi, scope, bwraps = _facts()
            candidates = [Form("bwrap", path, abi >= 4, scope) for path in bwraps]
            if abi >= 3:
                candidates.append(Form("landlock", "/usr/bin/bwrap", abi >= 4, scope))
            for form in candidates:
                if only and form.name != only:
                    continue
                if _out_of_time():
                    break
                why = _try(form)
                if why and form.scope and not _out_of_time() and not _try(replace(form, scope=False)):
                    form, why = replace(form, scope=False), ""      # only systemd's part doesn't work here
                if not why:
                    found = form
                    break
                problems.append(f"{form.name} ({form.bwrap}): {why}" if form.name == "bwrap" else f"{form.name}: {why}")
            if not candidates:
                problems.append("no bubblewrap, and Landlock is missing or too old")
        except Exception as error:  # noqa: BLE001 - whatever went wrong, there is no proven sandbox
            problems.append(type(error).__name__)
        ran_out = _out_of_time()
        _until = None
        if looking and ran_out and not found:
            return None                 # not an answer: still "checking"
        _found, _why, _checked_at = found, "; ".join(problems), time.monotonic()
        _failures = 0 if found else _failures + 1
        if not found and not only and not looking:
            _check_later(min(_RETRY_S * 2 ** min(_failures, 10), _RETRY_AT_MOST_S))
    if found:
        log.info("commands run in a sandbox: %s", found)
    else:
        log.warning("no sandbox works on this computer (%s); commands, skills and documents are refused", _why)
    if not looking:                     # doctor's process tells nobody
        _announce()
    if found and not looking:
        for each in list(on_ready):
            try:
                each()
            except Exception:  # noqa: BLE001 - one listener never stops the others
                log.exception("a listener for the sandbox failed")
    return found


def _check_later(seconds: float) -> None:
    """Commands are taken off Harbor's list while no sandbox works, so no command would ever
    ask again: this does, until one works."""
    global _timer
    if _timer:
        _timer.cancel()
    _timer = threading.Timer(seconds, check)
    _timer.daemon = True
    _timer.start()


# Called, on the thread that proved it, each time a sandbox is proven (features/security.py).
on_ready: list = []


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


def skill_online() -> bool:
    """Whether a skill's tool gets the internet (ports 53, 80 and 443): only where the proven
    form can keep it off single ports (skill). Never waits."""
    form = known()[1]
    return form is not None and form.ports


def full_access_allowed() -> bool:
    """Whether Full access may be offered: only over a sandbox already proven. Never waits:
    it is asked on the service's event loop, and proving is the background check's job."""
    return known()[0] == "ready"


def full_access_pending() -> bool:
    """Whether the answer above is only "not proven yet"."""
    return known()[0] == "checking"
