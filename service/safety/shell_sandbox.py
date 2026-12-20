"""Kernel-enforced write protection for Harbor's own folder, for run_shell.

run_shell hands a command to /bin/sh. The policy (service/safety/policy.py) reads the
command's TEXT and asks first when it names one of Harbor's own files, but text is all it
can read: a name built at run time (a shell variable, an interpreter, find's own matching,
`$'\\x2e'`) never appears in it. With Full access on, such a command could write
`act_for_me.json` (the person's yes to "Let Harbor act for me"), `grants.json` or
`access_mode.json` with no card at all.

So the command runs under macOS's `sandbox-exec` with three rules:
- no writing inside Harbor's data folder, the Keychains folder, the encrypted vault's folder
  (its record and image), or the Harbor app itself (its bundle holds the code and the
  packaged policy this service runs at its next start);
- no mounting a volume over those folders or a parent of them;
- no connecting to Harbor's own local service.
The kernel refuses the write whatever the path was spelled like, including through a symlink,
a hard link, `..`, another letter case or the /System/Volumes/Data spelling, and for every
process the command starts. Everything else (reads, the rest of the network, writes
anywhere else) is as before.

What was checked on macOS 27.0.1, and is pinned by tests/test_shell_sandbox.py:
- a write-deny on a folder also refuses creating, deleting, renaming, chmod and touch
  inside it, renaming the folder itself, and making a hard link to a file in it;
- it does NOT stop a PARENT folder being renamed, which would leave Harbor's path pointing
  at a fresh folder anyone can fill. Every parent folder is therefore denied by its exact
  path; that stops the rename and does not stop files being made in the parent;
- it does NOT stop a disk image being mounted over the folder (`hdiutil attach
  -mountpoint`), which swaps every file in it at once. Mounting is denied separately;
- Harbor's service writes files in that folder for the app, and most of its routes that do
  (setup, skills, MCP, Gmail connect, and until 0.5.0 the access mode and standing rules)
  tell a browser from a local program, not the app from a script. A script the shell
  runs is refused the connection instead, whatever the route.

What this is NOT: a guarantee that nothing a shell command sets in motion can ever change
these files. It covers the command's own processes. It does not cover work the command
hands to a process the shell did not start:
- `osascript`, `shortcuts`, `open`, `launchctl`, a cron table, a LaunchAgent file, a line
  added to a shell profile. launchd, cron, another app or the person's next Terminal run
  that work outside the sandbox, now or later. The policy asks first when the command's
  text names one of these; when the name is built at run time, or sits in a script file,
  nothing asks on a turn that shows no card for shell commands;
- other tools: AppleScript, Shortcuts and skill tools have their own rules and are not
  run through here;
- a backend run from a source checkout: its code is ordinary files in a folder the person
  works in, and is not protected. Only a packaged app's bundle is.
It also costs two things:
- a command that needs a sandbox of its own (`swift build` without `--disable-sandbox`,
  Homebrew builds from source, other agent CLIs) fails, because macOS does not nest
  sandboxes; and a command that saves to the login Keychain (`security
  add-generic-password`, `gh auth login`) is refused. explain() tells the model why;
- a Harbor backend that is itself sandboxed (Simulation QA, some CI) cannot apply one:
  usable() is False there and the command runs as it did before.
"""
from __future__ import annotations

import contextlib
import logging
import os
import subprocess
from pathlib import Path

from service.skills.sandbox import SANDBOX_EXEC, _q

log = logging.getLogger(__name__)

# Only a success is remembered. A failure is checked again at the next command, so one slow
# moment cannot leave the shell unprotected for the rest of the run.
_usable = False
_warned = False


def _ask() -> bool:
    """Start a fixed command under an empty sandbox profile; True when it ran. Popen and not
    subprocess.run, so the answer never comes from whatever stands in for a caller's run()."""
    try:
        probe = subprocess.Popen([SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"})
    except (OSError, ValueError):
        return False
    try:
        return probe.wait(timeout=10) == 0
    except subprocess.TimeoutExpired:
        probe.kill()
        probe.wait()
        return False


def usable() -> bool:
    """Whether a sandbox can be applied to a child of this process. It is asked with a fixed
    command, never by looking at how the user's command failed: a command could fake that."""
    global _usable, _warned
    if not _usable:
        _usable = _ask()
        if not _usable and not _warned:
            _warned = True
            log.warning(
                "WARNING: macOS sandbox-exec is unavailable here; run_shell cannot enforce "
                "kernel read/write guards and all shell commands will require confirmation "
                "(set HARBOR_SHELL_SANDBOX_STRICT=1 to fail closed)"
            )
    return _usable


def strict_mode() -> bool:
    """Opt-in fail-closed mode on macOS (HARBOR_SHELL_SANDBOX_STRICT=1): refuse to run
    shell commands when sandbox-exec is unavailable instead of falling back."""
    return os.environ.get("HARBOR_SHELL_SANDBOX_STRICT", "").strip().lower() in ("1", "true", "yes", "on")


def app_bundle() -> Path | None:
    """The .app this service runs from when it is packaged (the outermost one), else None."""
    bundles = [parent for parent in Path(__file__).resolve().parents if parent.suffix == ".app"]
    return bundles[-1] if bundles else None


def protected_roots() -> list[Path]:
    """The folders no shell command may change: Harbor's data folder (where HARBOR_HOME points,
    and the standard one), the login Keychains, the vault's folder (its record and image), and
    the packaged app."""
    from service.paths import MOE_DIR
    home = Path.home()
    # Should service/vault.py fail to say where the vault's folder is, the app's own place
    # stands in, never a raise: the document readers build their sandbox from these roots.
    vault_dir = home / "Library" / "Application Support" / "Harbor" / "Vault"
    try:
        from service.vault import support_dir
        vault_dir = support_dir(home)
    except Exception:  # noqa: BLE001 - the folder stays protected, never lost to a raise
        pass
    roots = [Path(MOE_DIR), home / ".moe", home / "Library" / "Keychains", vault_dir]
    if (bundle := app_bundle()) is not None:
        roots.append(bundle)
    return list(dict.fromkeys(roots))


def _spellings(root: Path) -> list[Path]:
    """`root` as an absolute path, and as it resolves on disk. The kernel judges the resolved
    path; the path as written is kept too, so a symlink on the way cannot be swapped."""
    written = Path(os.path.abspath(root))
    try:
        real = Path(os.path.realpath(written))
    except (OSError, ValueError):
        real = written
    return list(dict.fromkeys((written, real)))


HARBOR_PORT = 8765


def harbor_ports() -> list[int]:
    """The local ports Harbor's own service may be listening on: the standard one, and the
    one this process was started with when that differs (an isolated test backend)."""
    from service.identity import bind_port
    try:
        own = bind_port()
    except (ValueError, OSError):
        own = None
    # A number that is not a port would make the whole profile invalid.
    return list(dict.fromkeys(port for port in (HARBOR_PORT, own)
                              if isinstance(port, int) and 1 <= port <= 65535))


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def _loopback_port(url: str) -> int | None:
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(str(url))
        if (parts.hostname or "").lower() not in _LOOPBACK_HOSTS:
            return None
        return parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None


def engine_ports() -> list[int]:
    """The local inference engines a shell command has no business reaching: oMLX's
    standard port, the bundled engine's, and the configured oMLX and local provider
    when they are on this Mac. Their load and unload endpoints would let a command
    swap or evict the model under Harbor (pentest #21). A config that can't be read
    still leaves the fixed ports denied."""
    from service.engine.manager import BUNDLED_PORT
    ports: list[int | None] = [8000, BUNDLED_PORT]
    try:
        from service import config
        ports.append(_loopback_port(config.omlx_base_url()))
    except Exception:  # noqa: BLE001 - a profile is still built without it
        pass
    try:
        from service import config
        ports.append(_loopback_port(config.local_provider_settings().get("base_url", "")))
    except Exception:  # noqa: BLE001
        pass
    return [port for port in dict.fromkeys(ports) if isinstance(port, int) and 1 <= port <= 65535]


def denied_read_paths() -> list[Path]:
    """Secret stores and Harbor internal DBs/caches that no shell command may read.
    Reuses _NEVER_READ and _NEVER_READ_HARBOR from service/skills/sandbox.py."""
    from service.paths import MOE_DIR
    from service.skills.sandbox import _NEVER_READ, _NEVER_READ_HARBOR
    home = Path.home()
    paths = [Path(raw.replace("~", str(home), 1)) for raw in _NEVER_READ]
    for moe in dict.fromkeys((Path(MOE_DIR), home / ".moe")):
        paths += [moe / name for name in _NEVER_READ_HARBOR]
    return list(dict.fromkeys(paths))


def build_profile() -> str:
    """The sandbox profile: everything allowed, except writing under protected_roots(),
    mounting over them, reading secret stores or Harbor's internal DBs/caches, and
    reaching Harbor's own service or the local engines."""
    folders, parents = [], []
    for root in protected_roots():
        for path in _spellings(root):
            folders.append(path)
            parents.extend(parent for parent in path.parents if str(parent) != "/")
    folders = list(dict.fromkeys(folders))
    # A parent's exact path only: renaming or replacing it is refused, files in it are not.
    parents = [path for path in dict.fromkeys(parents) if path not in folders]
    read_denied: list[Path] = []
    for target in denied_read_paths():
        read_denied.extend(_spellings(target))
    read_denied = list(dict.fromkeys(read_denied))
    lines = ["(version 1)", "(allow default)"]
    for what in ("file-write*", "file-mount"):
        lines += [f'(deny {what} (subpath "{_q(path)}"))' for path in folders]
        lines += [f'(deny {what} (literal "{_q(path)}"))' for path in parents]
    lines += [f'(deny file-read* (subpath "{_q(path)}"))' for path in read_denied]
    ports = dict.fromkeys([*harbor_ports(), *engine_ports()])
    lines += [f'(deny network-outbound (remote ip "localhost:{port}"))' for port in ports]
    # An engine may listen on this Mac's LAN address too, which "localhost" does not
    # cover; SBPL names no host but localhost or "*", so the engine ports are denied
    # on every address (candidate review #4). A remote service on one of these
    # port numbers is unreachable from run_shell as a result.
    lines += [f'(deny network-outbound (remote ip "*:{port}"))' for port in engine_ports()]
    return "\n".join(lines) + "\n"


class GuardUnavailable(RuntimeError):
    """No write guard can be applied on this host, and nothing runs without one."""


def contain(argv: list[str], *, read_only: bool = False, strict: bool | None = None) -> tuple[list[str], bool]:
    """`argv` to run under the write/read guard, and whether the guard is on. On Linux the
    guard is the whole sandbox (service/linux/sandbox.py), `read_only` the stricter one for
    the fixed commands that only look, and where none works this refuses (GuardUnavailable)
    instead of running unguarded. On macOS, pass strict=True or set
    HARBOR_SHELL_SANDBOX_STRICT=1 to fail closed with GuardUnavailable if sandbox-exec is
    unavailable."""
    from service import hostplatform
    if hostplatform.IS_LINUX:
        from service.linux import sandbox
        try:
            return sandbox.shell(argv, read_only=read_only), True
        except sandbox.Unavailable as error:
            raise GuardUnavailable(str(error)) from None
    if not usable():
        if strict if strict is not None else strict_mode():
            raise GuardUnavailable("macOS shell sandbox (sandbox-exec) is unavailable and strict mode is enabled")
        return list(argv), False
    return [SANDBOX_EXEC, "-p", build_profile(), *argv], True


_NOTE = ("[note] Harbor's shell cannot change or mount over Harbor's own data folder or the "
         "Keychains folder, cannot read saved credentials or Harbor's private databases, "
         "cannot call Harbor's own local service, and a command run from it "
         "cannot start a sandbox of its own (`swift build` needs --disable-sandbox). "
         "\"Operation not permitted\" above may be that guard. Do not retry it another way; "
         "tell the person what was refused.")


_LINUX_NOTE = ("[note] Harbor runs commands in a sandbox. A command there cannot see Harbor's own data or the "
               "saved passwords, cannot change files that run programs later (shell startup files, programs "
               "in ~/.local/bin, git settings, login items), and cannot reach Harbor, the desktop's own "
               "services, Docker or sudo. The refusal above may be that. Do not retry it another way; tell "
               "the person what was refused, and that they can run it in a terminal themselves.")
_LINUX_REFUSALS = ("Operation not permitted", "Permission denied", "Read-only file system", "harbor-jail:")


@contextlib.contextmanager
def watched(said: list[str] | None = None):
    """Around running one contained command: yields a list (`said`, if given) that holds,
    afterwards, a sentence for each thing that had to be undone. Always empty on a Mac."""
    from service import hostplatform
    said = [] if said is None else said
    if not hostplatform.IS_LINUX:
        yield said
        return
    from service.linux import sandbox
    with sandbox.watched(said):
        yield said


def given(argv) -> dict:
    """What subprocess must be told to start `argv` from contain(): on Linux the files it is
    handed, on a Mac nothing."""
    return getattr(argv, "given", {})


def settle(argv) -> str:
    """After `argv` from contain() has ended: a sentence when it may not have run, else ""."""
    if not hasattr(argv, "given"):
        return ""
    from service.linux import sandbox
    return sandbox.settle(argv)


def nothing_ran(sentence: str) -> bool:
    """Whether settle()'s sentence is the one that rests on proof that nothing was run."""
    from service.linux import sandbox
    return sentence == sandbox.FAILED


def explain(contained: bool, returncode: int, stderr: str | None) -> str:
    """A line for the model when a failed command may have met the guard, else ""."""
    if not contained or returncode == 0 or not stderr:
        return ""
    from service import hostplatform
    if hostplatform.IS_LINUX:
        return _LINUX_NOTE if any(word in stderr for word in _LINUX_REFUSALS) else ""
    return _NOTE if ("Operation not permitted" in stderr or "sandbox_apply" in stderr) else ""
