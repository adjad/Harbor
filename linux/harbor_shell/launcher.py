"""Start and stop Harbor's two children on Linux: llama-server, then the service.

The launcher owns both. It starts the engine on a free loopback port with a fresh
per-launch key in a 0600 file, waits until the engine is healthy while its own child
is still alive, then starts the service with the engine's address and key file.

The service is reached over a Unix socket in a folder only this user can enter. The
launcher binds it and listens, then gives the service the listening descriptor, so no
other program can stand in for the service. The frame on the service's stdin
(service/credential_pipe.py) carries a per-launch app key, which every request the shell
sends repeats, and says which process the launcher is; the service answers that process
only (service/linux/peers.py).

On exit the service stops first, then the engine; with PR_SET_PDEATHSIG both also die if
the launcher is killed outright. The launcher holds two locks, one for the data folder and
one for the runtime folder, and shares both with the service, so a new launcher can never
run beside a service an earlier one left behind.
"""
from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import json
import math
import os
import queue
import re
import secrets
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import paths
from .client import NotHarborsService, ServiceAddress, get_json

# The real app's backend, oMLX and the bundled engine. The engine never takes one.
RESERVED_PORTS = frozenset({8000, 8765, 8791})
SOCKET_NAME = "backend.sock"
ENGINE_START_TIMEOUT = 600      # loading 3 GB on a slow disk and CPU
SERVICE_START_TIMEOUT = 180
STOP_TIMEOUT = 12     # the service may take 3 s to finish a send, after 2 s for open requests
# How long a service whose launcher is gone may take to end (parent_watch's bound, 12 s,
# and a little more) before a new launcher gives up waiting for it.
ORPHAN_TIMEOUT = 16
LOG_TAIL_LINES = 40
MAX_THREADS = 8

CREDENTIAL_MAGIC = b"HRBRCP1\n"
# The service consumes these from the frame only; an inherited copy makes it refuse.
CREDENTIAL_NAMES = ("HARBOR_LOCAL_OMLX_KEY", "HARBOR_MINI_INFERENCE_KEY", "HARBOR_MINI_NODE_KEY")
# Chosen per launch here; an inherited value is never passed on (as in BackendManager.swift).
_NOT_INHERITED = frozenset({
    "HARBOR_BROWSER_BRIDGE_CONTROL", "HARBOR_LAUNCH_NONCE", "HARBOR_CREDENTIAL_PIPE",
    "HARBOR_CREDENTIAL_GENERATION", "HARBOR_APP_KEY_FILE", "HARBOR_ENGINE_URL",
    "HARBOR_ENGINE_KEY_FILE", "HARBOR_ENGINE_MODEL", "HARBOR_ENGINE_CONTEXT", *CREDENTIAL_NAMES,
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONEXECUTABLE",
    "PYTHONPYCACHEPREFIX", "PYTHONSAFEPATH", "PYTHONINSPECT",
})
_PR_SET_PDEATHSIG, _PR_GET_DUMPABLE, _PR_SET_DUMPABLE = 1, 3, 4
PRIVATE_UMASK = 0o077
# Who runs the engine: "service" (also when unset) or "launcher".
ENGINE_OWNER = "HARBOR_ENGINE_OWNER"


class LaunchError(RuntimeError):
    """A child could not be started; `log` is the failing child's log, if any."""

    def __init__(self, message: str, log: Path | None = None):
        super().__init__(message)
        self.log = log

    def tail(self, lines: int = LOG_TAIL_LINES) -> str:
        if self.log is None:
            return ""
        try:
            with open(self.log, "r", encoding="utf-8", errors="replace") as source:
                return "".join(deque(source, maxlen=lines))
        except OSError:
            return ""


def close_to_debuggers() -> None:
    """No other program of this person can attach to this process, read its memory or find
    the app key in a core file. The service does the same (service/linux/peers.py). Children
    are unaffected: it ends at exec."""
    if not sys.platform.startswith("linux"):
        return
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    if prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0 or prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise LaunchError("this system does not let Harbor protect itself from other programs")


def _child_hook(umask: int | None = None):
    """A preexec_fn for a child. It gives the child `umask` (None: the launcher's own),
    and on Linux makes the child get SIGTERM when the launcher dies. None when there is
    nothing to do.

    The umask is set here rather than with Popen(umask=), which Python 3.8 lacks.
    PDEATHSIG fires when the *thread* that forked exits, so the launcher must run on a
    thread that lives as long as Harbor does (the main thread, or the window's backend
    thread). libc is loaded here, before the fork, so the child only makes the call."""
    prctl = ctypes.CDLL(None, use_errno=True).prctl if sys.platform.startswith("linux") else None
    if prctl is None and umask is None:
        return None
    parent = os.getpid()

    def hook() -> None:
        if umask is not None:
            os.umask(umask)
        if prctl is not None:
            prctl(_PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
            if os.getppid() != parent:      # the launcher died before prctl took effect
                os._exit(1)
    return hook


def free_port(exclude=RESERVED_PORTS) -> int:
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        if port not in exclude:
            return port
    raise LaunchError("no free loopback port")


def physical_cores(cpuinfo: str | None = None) -> int:
    """Physical cores from /proc/cpuinfo (hyper-threads share a core and slow
    llama.cpp down), capped at MAX_THREADS."""
    if cpuinfo is None:
        try:
            cpuinfo = Path("/proc/cpuinfo").read_text(errors="replace")
        except OSError:
            cpuinfo = ""
    cores, physical = set(), "0"
    for line in cpuinfo.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "physical id":
            physical = value
        elif key == "core id":
            cores.add((physical, value))
    count = len(cores) or os.cpu_count() or 1
    return max(1, min(MAX_THREADS, count))


def listener_pid_matches(pid: int, port: int, proc: Path = Path("/proc")) -> bool | None:
    """Whether the socket listening on 127.0.0.1:`port` is one of `pid`'s open files.
    None where /proc cannot tell (not Linux): the caller then relies on the child
    still being alive."""
    try:
        table = (proc / "net" / "tcp").read_text()
    except OSError:
        return None
    wanted = f"0100007F:{port:04X}"
    inodes = set()
    for row in table.splitlines()[1:]:
        fields = row.split()
        # local_address, state 0A (LISTEN), inode
        if len(fields) > 9 and fields[1] == wanted and fields[3] == "0A":
            inodes.add(fields[9])
    if not inodes:
        return False
    try:
        for fd in (proc / str(pid) / "fd").iterdir():
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target.startswith("socket:[") and target[8:-1] in inodes:
                return True
    except OSError:
        return False
    return False


def write_secret(path: Path, value: str) -> None:
    """A new 0600 file, never through a symlink and never over an existing file."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, (value + "\n").encode("ascii"))
    finally:
        os.close(fd)


def moe_refusal(home: Path) -> str | None:
    """Why <home>/.moe stops Harbor from starting, or None. `harbor doctor` asks the same.

    A ~/.moe that other accounts can write is refused, never closed and then used: what
    they may have put in it would be trusted. Ubuntu's umask 002 makes a folder the user
    makes by hand 0775, so the refusal says how to close it."""
    parent = home / ".moe"
    try:
        info = parent.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return f"{parent} must be a directory of this user that only this user can write"
    if info.st_mode & 0o022:
        return (f"{parent} must be a directory of this user that only this user can write. "
                f"Other accounts can change it now; close it with: chmod 700 {parent}")
    return None


def credential_generation(home: Path) -> str:
    """The value the service's recovery gate will read from <home>/.moe
    (service/config/quarantine.py RecoveryGate.generation). The frame and
    HARBOR_CREDENTIAL_GENERATION must both carry it, or the service refuses to start."""
    parent = home / ".moe"
    if not os.path.lexists(parent):
        return "absent"
    refusal = moe_refusal(home)
    if refusal is not None:
        raise LaunchError(refusal)
    if (parent / ".helper-transaction.json").exists():
        raise LaunchError("a credential recovery is in progress; Harbor cannot start until it finishes")
    try:
        fd = os.open(parent / ".credential-generation", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return "absent"
    except OSError as error:
        raise LaunchError(f"cannot read the credential generation marker: {error}") from None
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        value = source.read(65)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600 or not re.fullmatch(rb"[0-9a-f]{64}", value)):
        raise LaunchError("the credential generation marker is not in the expected form")
    return value.decode("ascii")


def own_identity(proc: Path = Path("/proc")) -> tuple[int, int, str]:
    """(pid, start time in clock ticks, boot id): together they name this process and no
    other, ever. The service reads the same three (service/linux/peers.py)."""
    pid = os.getpid()
    try:
        start = int((proc / str(pid) / "stat").read_bytes().rpartition(b")")[2].split()[19])
        boot = (proc / "sys/kernel/random/boot_id").read_text("ascii").strip()
    except (OSError, ValueError, IndexError):
        raise LaunchError("cannot read /proc, which Harbor needs to prove who started its service") from None
    return pid, start, boot


def listening_socket(runtime: Path) -> tuple[socket.socket, Path]:
    """The service's socket, bound and listening in `runtime` (0700, this user's own). The
    caller holds the launcher's lock, so a socket already there belongs to nobody."""
    path = runtime / SOCKET_NAME
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            # Linux takes the new file's mode from here, so it is never open to others.
            os.fchmod(sock.fileno(), 0o600)
        except OSError:
            pass
        sock.bind(str(path))
        os.chmod(path, 0o600)
        sock.listen(128)
    except OSError as error:
        sock.close()
        raise LaunchError(f"cannot open Harbor's socket at {path}: {error}") from None
    return sock, path


def credential_frame(*, pid: int, app_key: str, generation: str, shell: tuple[int, int, str]) -> bytes:
    """Version 2 of the primary frame: what BackendCredentials.writePipe writes (no provider
    keys, only the app key) and the process that wrote it. JSON with sorted keys, after
    the magic and a big-endian length."""
    shell_pid, shell_start, shell_boot = shell
    body = json.dumps({"app_key": app_key, "credentials": {}, "generation": generation, "pid": pid,
                       "role": "primary", "shell_boot": shell_boot, "shell_pid": shell_pid,
                       "shell_start": shell_start, "uid": os.getuid(), "version": 2},
                      sort_keys=True, separators=(",", ":")).encode("ascii")
    frame = CREDENTIAL_MAGIC + struct.pack("!I", len(body)) + body
    if len(frame) > 4096:
        raise LaunchError("credential frame too large")
    return frame


def engine_command(server: Path, model: Path, *, port: int, key_file: Path, model_id: str,
                   context: int, threads: int, temperature: float | None = None) -> list[str]:
    command = [str(server), "--model", str(model), "--alias", model_id,
               "--host", "127.0.0.1", "--port", str(port),
               # One slot keeps memory predictable; a background model call can therefore
               # delay a foreground question until it finishes.
               "--ctx-size", str(context), "--parallel", "1", "--threads", str(threads),
               "--no-webui", "--api-key-file", str(key_file)]
    if temperature is not None:
        command += ["--temp", f"{temperature:g}"]
    return command


def engine_temperature(environ=os.environ) -> float | None:
    """HARBOR_ENGINE_TEMPERATURE: the sampling temperature llama-server uses for a
    request that names none, and Harbor's service names none on Linux. Unset keeps
    the engine's own default. At 0 the engine always takes the most likely next word,
    so one question gets one answer; the package's smoke test relies on that."""
    raw = (environ.get("HARBOR_ENGINE_TEMPERATURE") or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not 0 <= value <= 2:
        raise LaunchError(f"HARBOR_ENGINE_TEMPERATURE must be a number from 0 to 2, not {raw!r}")
    return value + 0.0    # "-0" is 0, not an argument that starts with a dash


def engine_environment(environ=os.environ) -> dict:
    """From scratch: llama-server reads LLAMA_ARG_* and LLAMA_API_KEY from its
    environment, which could rebind it to another address, add a model URL or
    replace the key. Its libraries are found through RUNPATH=$ORIGIN."""
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    if environ.get("HOME"):
        env["HOME"] = environ["HOME"]
    return env


def service_command(python: Path, socket_fd: int, lock_fd: int, data_lock_fd: int) -> list[str]:
    return [str(python), "-m", "service.linux.serve", "--fd", str(socket_fd), "--lock-fd", str(lock_fd),
            "--data-lock-fd", str(data_lock_fd)]


def service_environment(*, engine_port: int, key_file: Path, model_id: str, context: int,
                        generation: str, site_packages: Path | None, launch_nonce: str,
                        environ=os.environ) -> dict:
    env = {key: value for key, value in environ.items() if key not in _NOT_INHERITED}
    env.update({
        "HARBOR_ENGINE_URL": f"http://127.0.0.1:{engine_port}",
        "HARBOR_ENGINE_KEY_FILE": str(key_file),
        "HARBOR_ENGINE_MODEL": model_id,
        "HARBOR_ENGINE_CONTEXT": str(context),
        "HARBOR_CREDENTIAL_GENERATION": generation,
        # Marks the service Harbor itself started: it finishes an interrupted reset and
        # ends with its launcher. /identity repeats it.
        "HARBOR_LAUNCH_NONCE": launch_nonce,
        "PYTHONUNBUFFERED": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    if environ.get("HARBOR_HOME"):
        # The service runs from the backend folder and does not make HARBOR_HOME
        # absolute, so a relative value would put its data inside the install tree
        # while the launcher's logs and run files go where the user meant.
        env["HARBOR_HOME"] = str(paths.data_root(environ))
    if site_packages is not None:
        # The package's own dependencies, and nothing inherited (removed above).
        env["PYTHONPATH"] = str(site_packages)
    return env


def vault_command(python: Path, *arguments: str) -> list[str]:
    """The vault helper (service/linux/vault.py, docs/linux/vault.md), on the service's Python."""
    return [str(python), "-m", "service.linux.vault", *arguments]


def vault_environment(environ, site_packages: Path | None) -> dict:
    env = {key: value for key, value in environ.items() if key not in _NOT_INHERITED}
    env.update({"PYTHONUNBUFFERED": "1", "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    if site_packages is not None:
        env["PYTHONPATH"] = str(site_packages)
    return env


# The vault (docs/linux/vault.md). A request to turn it on or off waits for the person's yes,
# which only Harbor's window may give: these are the window's question and the move's words.
VAULT_STEP = "HARBOR_VAULT_STEP"
VAULT_QUESTIONS = {
    "on": {"pending": "on", "title": "Turn on the vault?",
           "text": "This moves your data into an encrypted vault and can take minutes. Harbor starts when it's done.",
           "yes": "Turn on", "no": "Not now"},
    "off": {"pending": "off", "title": "Turn off the vault?",
            "text": "This moves your data out of the encrypted vault and can take minutes. Harbor starts when it's done.",
            "yes": "Turn off", "no": "Not now"},
}
VAULT_WAITING = "A change to the vault is waiting for your answer. Open Harbor's window to answer it."
VAULT_BUSY = "Harbor is still moving your data for the vault. Try again in a minute."
VAULT_LOCKED = {
    "keyring": "Harbor's vault is locked. Unlock your keyring, then start Harbor again.",
    "passphrase": "Enter your password file's passphrase to open Harbor's vault.",
    "recovery": "Enter Harbor's recovery key to open its vault.",
}
# After an unlock that didn't open it. Always these: the helper's own sentence could quote it.
VAULT_WRONG = {
    "passphrase": "That passphrase didn't open your password file.",
    "recovery": "That recovery key didn't open Harbor's vault.",
}
VAULT_UNLOCK_SHAPE = "That can't be used to open Harbor's vault. Type it again."
# Far above any passphrase or key, and small enough that writing it to the helper never waits.
UNLOCK_MAX_BYTES = 4096
VAULT_FAILED = "Harbor couldn't open its vault."
STOPPED = "Harbor was closed while it was starting."
# How long stop() waits for `unmount`, which it runs holding _stop_lock. Past it the helper is
# left to finish by itself (its own session) and the next start opens or closes the vault.
UNMOUNT_TIMEOUT = 30.0
_MOVING = {"on": "Moving your data into the vault", "off": "Moving your data out of the vault"}


class VaultQuestion(LaunchError):
    """A turn-on or turn-off waits for the person's yes. The window shows `vault_question` and
    starts again with vault="yes" or "no"; the service was not started."""

    def __init__(self, pending: str):
        self.vault_question = dict(VAULT_QUESTIONS[pending])
        super().__init__(self.vault_question["title"])


class VaultLocked(LaunchError):
    """The vault stays shut until the person types something: `vault_locked` is exactly
    {"needs": "passphrase" | "recovery" | "keyring", "recovery": bool, "passphrase_too": bool}.
    "recovery": the recovery key may be offered instead; "passphrase_too", only with needs
    "recovery": the password file's passphrase must come with the key. The window answers with
    `unlock` for one start: ("passphrase", text) or ("recovery", key, passphrase or None)."""

    def __init__(self, message: str, needs: str, *, recovery: bool, passphrase_too: bool = False):
        self.vault_locked = {"needs": needs, "recovery": bool(recovery),
                             "passphrase_too": bool(passphrase_too) and needs == "recovery"}
        super().__init__(message)


def _unlock_lines(unlock) -> tuple[str, tuple[str, ...]]:
    """What the vault helper is run with for an unlock, and the lines for its standard input:
    `recover` reads the key and then, with --passphrase, the passphrase; `mount` the passphrase
    alone. Raises VaultLocked, never with what was typed, for anything else."""
    def typed(value) -> bool:
        return (isinstance(value, str) and bool(value.strip()) and "\n" not in value and "\r" not in value
                and len(value.encode("utf-8", "replace")) <= UNLOCK_MAX_BYTES)
    if isinstance(unlock, tuple) and len(unlock) == 2 and unlock[0] == "passphrase" and typed(unlock[1]):
        return "mount", (unlock[1],)
    if (isinstance(unlock, tuple) and len(unlock) == 3 and unlock[0] == "recovery" and typed(unlock[1])
            and (unlock[2] is None or typed(unlock[2]))):
        return "recover", tuple(value for value in unlock[1:] if value is not None)
    kind = unlock[0] if isinstance(unlock, tuple) and unlock and unlock[0] in VAULT_WRONG else "passphrase"
    too = kind == "recovery" and isinstance(unlock, tuple) and len(unlock) == 3 and unlock[2] is not None
    unlock = None                           # not left in this frame, which the error's traceback keeps
    raise VaultLocked(VAULT_UNLOCK_SHAPE, kind, recovery=kind == "recovery", passphrase_too=too)


INNER_LOCK = ".harbor-lock"     # Reset Harbor keeps it (service/linux/data_lock.py)
_LOCK_FLAGS = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC


def _open_data_lock(environ) -> int:
    path = paths.data_lock(environ)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            return os.open(path, _LOCK_FLAGS, 0o600)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise
            # A data folder in a place this user can't write to, such as a disk of its own.
            return os.open(paths.data_root(environ).resolve() / INNER_LOCK, _LOCK_FLAGS, 0o600)
    except OSError as error:
        raise LaunchError(f"cannot lock Harbor's data folder at {path}: {error}") from None


_LOCK_UNSUPPORTED = (errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EINVAL)


def _take_lock(fd: int, folder: Path, refusal: str, advice: str) -> int:
    """`fd`, a file in or for `folder`, locked. When the launcher that had the lock is gone its service is ending, so
    this waits for that; when it still runs, LaunchError(refusal)."""
    deadline = time.monotonic() + ORPHAN_TIMEOUT
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if _launcher_alive(fd) or time.monotonic() > deadline:
                    raise LaunchError(refusal) from None
                time.sleep(0.2)
        os.ftruncate(fd, 0)
        os.pwrite(fd, str(os.getpid()).encode("ascii"), 0)
    except OSError as error:
        os.close(fd)
        if error.errno in _LOCK_UNSUPPORTED:
            raise LaunchError(f"the disk that holds {folder} can't lock files, so Harbor can't keep its data "
                              f"safe there. {advice}") from None
        raise LaunchError(f"cannot lock {folder}: {error.strerror or error}") from None
    except LaunchError:
        os.close(fd)
        raise
    return fd


def _launcher_alive(lock_fd: int) -> bool:
    """Whether the launcher that wrote its pid in the lock file still runs. A pid used
    again by another program counts as alive, which only means a plain refusal."""
    try:
        pid = int(os.pread(lock_fd, 20, 0))
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, ValueError):
        return True
    return True


RESET_MARKER, RESET_APP_DONE = ".reset-pending", ".reset-pending.app"


def finish_reset(root: Path) -> list[str] | None:
    """The launcher's part of Reset Harbor (service/harbor_reset.py). The service deletes
    everything, over as many starts as that takes, and then marks the reset "erased";
    removing the marker is left to whoever started it. Returns what could not be
    deleted, or None when no reset has just finished."""
    marker = root / RESET_MARKER
    try:
        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as source:
            doc = json.loads(source.read(1 << 20))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("phase") != "erased":
        return None
    for name in (RESET_APP_DONE, RESET_MARKER):
        try:
            os.unlink(root / name)
        except OSError:
            pass
    problems = doc.get("problems")
    return [line for line in problems if isinstance(line, str)] if isinstance(problems, list) else []


def _how(returncode: int) -> str:
    """Popen gives a child killed by a signal as minus the signal number; say which
    signal instead, and that SIGKILL is what the kernel sends when memory runs out."""
    if returncode >= 0:
        return f"exit code {returncode}"
    try:
        how = f"killed by signal {signal.Signals(-returncode).name}"
    except ValueError:
        return f"killed by signal {-returncode}"
    return how + (", possibly out of memory" if -returncode == signal.SIGKILL else "")


def _open_log(path: Path):
    """A fresh 0600 log per launch; the previous one is kept as <name>.1."""
    if path.exists():
        os.replace(path, path.with_name(path.name + ".1"))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    return os.fdopen(fd, "ab", buffering=0)


@dataclass
class Settings:
    """Everything the launcher needs, resolved up front (tests build one directly)."""
    engine_server: Path
    model: Path
    model_id: str
    context: int
    python: Path
    backend_root: Path
    site_packages: Path | None
    runtime: Path
    logs: Path
    environ: dict = field(default_factory=lambda: dict(os.environ))
    threads: int = 0
    temperature: float | None = None  # None: the engine's own default
    # The service's umask. None: the launcher's own, which `harbor` has set to 077 by
    # then, so the command passes the one it was started with. The service saves files
    # for the user (a document, a web page) and those must not all come out owner-only.
    # Used only when the data folder is closed to other accounts (_start_service).
    service_umask: int | None = None
    engine_timeout: float = ENGINE_START_TIMEOUT
    service_timeout: float = SERVICE_START_TIMEOUT
    # The service starts, chooses and stops the engine itself (service/engine/linux). Then
    # no model is needed to start: Harbor's setup downloads one. Otherwise this launcher
    # starts one engine on a loopback port and the service only talks to it.
    service_owns_engine: bool = False
    engine_command: Callable[..., list[str]] = engine_command
    service_command: Callable[[Path, int, int, int], list[str]] = service_command
    vault_command: Callable[..., list[str]] = vault_command


def settings_from_layout(layout: paths.Layout, environ=os.environ, *,
                         service_umask: int | None = None) -> Settings:
    lock = layout.lock()
    return Settings(
        engine_server=layout.engine_server, model=paths.model_path(lock, environ),
        model_id=lock.model_id, context=lock.model_context, python=layout.python,
        backend_root=layout.backend_root, site_packages=layout.site_packages,
        # Made by start(), once the vault is open: ~/.moe may be its mount point.
        runtime=paths.runtime_dir(environ), logs=paths.logs_dir(environ),
        environ=dict(environ), temperature=engine_temperature(environ),
        service_umask=service_umask,
        service_owns_engine=(environ.get(ENGINE_OWNER) or "service") == "service")


class Launcher:
    """`vault` answers a waiting turn-on or turn-off: None raises VaultQuestion for the window
    to ask; "yes" and "no" are the person's answer, from the window's own buttons only, and come
    with `vault_pending`, the change the question that was shown named ("on" or "off"): when the
    change waiting now is another one, it is asked again. "later" leaves it waiting and says so
    (a terminal, which has no window to ask in). `progress(line, part)` hears how far a move is,
    part 0 to 1; without it the lines go to `say`. `prepare_model(path)`, where this launcher runs
    the engine, makes sure the model is at `path` once the vault is open (cli: the download).

    A vault that needs something typed raises VaultLocked. `start(unlock=...)` answers it for
    that one start; the value goes to the vault helper on its standard input only, never in its
    arguments, its environment, a file or a log, and is not kept on the Launcher."""

    def __init__(self, settings: Settings, *, say: Callable[[str], None] = lambda _: None,
                 vault: str | None = None, vault_pending: str | None = None,
                 progress: Callable[[str, float], None] | None = None,
                 prepare_model: Callable[[Path], None] | None = None):
        if vault not in (None, "yes", "no", "later"):
            raise ValueError(vault)
        if (vault in ("yes", "no")) != (vault_pending in VAULT_QUESTIONS):
            raise ValueError("an answer about the vault names the change it answers, and only an answer does")
        self.s = settings
        self.say = say
        self.vault = vault
        self.vault_pending = vault_pending
        self._progress = progress or (lambda line, part: say(line))
        self._prepare_model = prepare_model
        # Read and written under _stop_lock: stop() may run on another thread during a move.
        self._stopped = False
        self._vault_open = False            # this launcher opened it, so it closes it
        self._vault_moving = False          # the helper may be opening or moving: never closed under it
        self.engine: subprocess.Popen | None = None
        self.service: subprocess.Popen | None = None
        self.engine_port = 0
        self.service_address: ServiceAddress | None = None
        self.app_key: str | None = None
        # What an earlier Reset Harbor could not delete, for the card to show once; None
        # when this start did not finish a reset.
        self.reset_problems: list[str] | None = None
        self._launch_nonce = ""
        self._lock_fd: int | None = None
        self._data_lock_fd: int | None = None
        self._engine_key_file: Path | None = None
        # The window may stop from its main thread while the backend thread also does.
        self._stop_lock = threading.Lock()
        self._logs: list = []
        self._secrets: list[Path] = []

    @property
    def service_port(self) -> ServiceAddress | None:
        """The old name of service_address; window.py still reads it."""
        return self.service_address

    @property
    def engine_log(self) -> Path:
        return self.s.logs / "engine.log"

    @property
    def service_log(self) -> Path:
        return self.s.logs / "service.log"

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    # -- start ---------------------------------------------------------------------------------

    def start(self, *, unlock: tuple | None = None) -> None:
        if not self.s.engine_server.is_file():
            raise LaunchError(f"llama-server not found at {self.s.engine_server}")
        try:
            close_to_debuggers()                # before there is a key to find
            self._take_data_lock()
            self._take_runtime_lock()
            # Before anything reads or writes ~/.moe. An unlock is passed only when there is one.
            self._open_vault(*(() if unlock is None else (unlock,)))
            unlock = None
            if not self.s.service_owns_engine:
                if self._prepare_model is not None:
                    with self._stop_lock:
                        self._refuse_if_stopped()       # no download after a stop
                    self._prepare_model(self.s.model)
                if not self.s.model.is_file():
                    raise LaunchError(f"the model is not downloaded yet ({self.s.model}); run `harbor setup`")
            with self._stop_lock:
                self._refuse_if_stopped()
            paths.private_dir(self.s.logs)      # Reset Harbor deletes it
            if not self.s.service_owns_engine:
                self._start_engine()
            self._start_service()
        except BaseException:
            self.stop()
            raise
        finally:
            unlock = None                       # not left in this frame, which an error's traceback keeps

    def _refuse_if_stopped(self) -> None:
        """Called under _stop_lock, right before anything is made or started."""
        if self._stopped:
            raise LaunchError(STOPPED)

    # -- the vault (docs/linux/vault.md) -----------------------------------------------------

    def _vault_applies(self) -> bool:
        return not self.s.environ.get("HARBOR_HOME")        # another data folder has no vault

    def _open_vault(self, unlock: tuple | None = None) -> None:
        if not self._vault_applies():
            return                                  # nothing to unlock either
        try:
            command, typed = ("mount", ()) if unlock is None else _unlock_lines(unlock)
        finally:
            unlock = None
        # The passphrase, kept only for this call: every run of the helper is a new process, and
        # Harbor's password file is locked again in each.
        passphrase = typed[-1] if command == "mount" and typed else typed[1] if len(typed) == 2 else None
        try:
            answer = self._mounted(self._run_vault(command, "--prompt", *(("--passphrase",) if passphrase else ()),
                                                   lines=typed), sent=(command, passphrase is not None))
            typed = ()
            pending = answer.get("pending")
            if pending in VAULT_QUESTIONS:
                if self.vault is None or (self.vault != "later" and self.vault_pending != pending):
                    raise VaultQuestion(pending)        # nothing asked, or the answer was to another change
                if self.vault == "later":
                    self.say(VAULT_WAITING)
                elif self.vault == "no":
                    self._check(self._run_vault("decline"))
                elif answer.get("needs") == "passphrase" and not passphrase:
                    raise VaultLocked(VAULT_LOCKED["passphrase"], "passphrase", recovery=False)
                else:
                    with_passphrase = ("--passphrase",) if passphrase else ()
                    answer = self._mounted(self._run_vault("mount", "--prompt", *with_passphrase, "--progress",
                                                           f"--agreed-{pending}", moving=pending,
                                                           lines=(passphrase,) if passphrase else ()),
                                           sent=("mount", passphrase is not None))
        finally:
            typed = passphrase = None
        models = answer.get("models")
        if (isinstance(models, str) and os.path.isabs(models) and answer.get("state") not in ("migrating", "disabling")
                and not self.s.environ.get("HARBOR_MODEL_DIR")):
            self.s.model = Path(models) / self.s.model.name

    def _mounted(self, answer: dict, sent: tuple[str, bool] = ("mount", False)) -> dict:
        """A mount's answer, checked. Fails closed: a vault that is on but not open (a move cut
        short that wasn't finished, say) starts nothing."""
        try:
            self._check(answer, sent)
        except LaunchError:
            answer = None                       # the helper's text may quote what was typed
            raise
        opened = answer.get("open") is True
        with self._stop_lock:
            self._vault_open = self._vault_open or opened
        if answer.get("state") != "off" and not opened:      # no state at all is not "off"
            raise LaunchError(VAULT_FAILED)
        return answer

    @staticmethod
    def _check(answer: dict, sent: tuple[str, bool] = ("mount", False)) -> dict:
        """The helper's answer when it may start, else LaunchError in plain words. `sent`: the
        command run and whether a passphrase went with it, which say whether what was typed was
        wrong. The helper's answer never carries a secret (service/linux/vault.py main)."""
        if answer.get("ok") is True:
            return answer
        if answer.get("code") == "busy":
            raise LaunchError(VAULT_BUSY)
        needs, recovery = answer.get("needs"), answer.get("recovery") is True
        if needs not in VAULT_LOCKED and recovery:
            needs = "recovery"
        if needs in VAULT_LOCKED:
            command, with_passphrase = sent
            # What was typed didn't open it: a passphrase that was sent and is asked for again,
            # or a recovery key that was. A recovery key after a passphrase lock needs the
            # passphrase with it again, since the next helper is a new process.
            wrong = (needs == "passphrase" and with_passphrase) or (needs == "recovery" and command == "recover")
            answer = None                       # not kept in the error's traceback: it may quote what was typed
            raise VaultLocked(VAULT_WRONG[needs] if wrong else VAULT_LOCKED[needs],
                              needs, recovery=recovery or needs == "recovery",
                              passphrase_too=needs == "recovery" and with_passphrase)
        # After an unlock the helper's own text could quote what was typed: it is neither shown nor
        # kept in this frame, which the error's traceback keeps.
        message = None if sent[0] == "recover" or sent[1] else answer.get("message")
        answer = None
        raise LaunchError(message if isinstance(message, str) and message.strip() else VAULT_FAILED)

    def _run_vault(self, *arguments: str, moving: str | None = None, lines: tuple[str, ...] = ()) -> dict:
        """Run the helper and return its last answer. It runs in a session of its own, with no
        signal when Harbor ends: a move is never cut off. While a mount runs (it may open the
        vault or move data) stop() leaves the vault alone; if `progress` raises (the window is
        closing) or stop() came meanwhile, it stays left alone and nothing else is done. `lines`,
        what the person typed, go to its standard input and nowhere else."""
        log = self.s.runtime / "vault.log"     # not in ~/.moe, which may not be open yet
        mounting = arguments[0] == "mount"
        if arguments[0] != "unmount":           # unmount runs from stop(), under _stop_lock already
            with self._stop_lock:
                self._refuse_if_stopped()
                self._vault_moving = self._vault_moving or mounting
        try:
            with _open_log(log) as sink:
                child = subprocess.Popen(self.s.vault_command(self.s.python, *arguments),
                                         stdin=subprocess.PIPE if lines else subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=sink, cwd=self.s.backend_root,
                                         env=vault_environment(self.s.environ, self.s.site_packages),
                                         close_fds=True, start_new_session=True, umask=PRIVATE_UMASK)
        except OSError as error:
            self._settled(mounting)
            lines = ()
            # strerror only: str(error) may name the command it ran.
            raise LaunchError(f"{VAULT_FAILED} ({error.strerror})" if error.strerror else VAULT_FAILED) from None
        if lines:
            # A few short lines fit the pipe whole, so this never waits on the helper.
            with contextlib.suppress(OSError):
                child.stdin.write("".join(line + "\n" for line in lines).encode())
            with contextlib.suppress(OSError):
                child.stdin.close()
            lines = ()
        answers: queue.Queue = queue.Queue()

        def read() -> None:
            for raw in child.stdout:
                answers.put(raw)
            answers.put(None)
            child.stdout.close()
        threading.Thread(target=read, name="harbor-vault", daemon=True).start()
        answer: dict = {}
        deadline = time.monotonic() + UNMOUNT_TIMEOUT if arguments[0] == "unmount" else None
        while True:
            try:
                raw = answers.get(timeout=None if deadline is None else max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                return {}                           # left running: it ends by itself
            if raw is None:
                break
            try:
                doc = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(doc, dict):
                continue
            if "ok" in doc:
                answer = doc
            elif moving and isinstance(doc.get("done"), int) and isinstance(doc.get("total"), int):
                part = min(1.0, doc["done"] / doc["total"]) if doc["total"] > 0 else 0.0
                self._progress(f"{_MOVING[moving]}, {int(part * 100)}%", part)    # raising: left moving
        try:
            child.wait(None if deadline is None else max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return answer                           # it ends by itself
        self._settled(mounting)
        return answer

    def _settled(self, mounting: bool) -> None:
        """The helper has ended: stop() may close the vault again, unless it already ran."""
        if mounting:
            with self._stop_lock:
                if not self._stopped:
                    self._vault_moving = False

    def _close_vault(self) -> None:
        """After the service and the engine have stopped, by the launcher that opened it and only
        while it still holds the locks (called under _stop_lock). A mount or move still running is
        not touched; "busy" and any other answer are left as they are."""
        if not self._vault_open or self._vault_moving or self._data_lock_fd is None:
            return
        self._vault_open = False
        try:
            self._run_vault("unmount")
        except Exception:  # noqa: BLE001 - the next start opens or finishes it
            pass

    def _take_data_lock(self) -> None:
        """One Harbor per data folder. The runtime folder depends on XDG_RUNTIME_DIR, which cron
        and `su` don't set, so its lock alone would let a second service open the same
        databases."""
        root = paths.data_root(self.s.environ)
        self._data_lock_fd = _take_lock(
            _open_data_lock(self.s.environ), root,
            f"Harbor is already running with the same data ({root}). Ask there, or quit it and try again.",
            "Set HARBOR_HOME to a folder on this computer's own disk.")

    def _take_runtime_lock(self) -> None:
        """One launcher per runtime directory. Holding the lock also proves that key
        files left there belong to a launcher that is gone, so they can be removed.

        The service holds the same lock until it has ended. When the launcher that took it
        is gone, its service is ending, so this waits for that rather than refusing."""
        self._lock_fd = _take_lock(
            os.open(self.s.runtime / "launcher.lock", _LOCK_FLAGS, 0o600), self.s.runtime,
            f"Harbor is already running with other data, and {self.s.runtime} has room for one. Quit it and try again.",
            "Set XDG_STATE_HOME to a folder on this computer's own disk.")
        for name in ("engine.key", "app.key"):
            try:
                os.unlink(self.s.runtime / name)
            except FileNotFoundError:
                pass

    def _new_secret(self, name: str) -> tuple[str, Path]:
        value = secrets.token_hex(32)
        path = self.s.runtime / name
        write_secret(path, value)
        self._secrets.append(path)
        return value, path

    def _spawn(self, command: list[str], *, log: Path, env: dict, cwd: Path | None = None,
               stdin=subprocess.DEVNULL, umask: int | None = None,
               pass_fds: tuple[int, ...] = ()) -> subprocess.Popen:
        sink = _open_log(log)
        self._logs.append(sink)
        try:
            return subprocess.Popen(command, stdin=stdin, stdout=sink, stderr=subprocess.STDOUT,
                                    env=env, cwd=cwd, close_fds=True, pass_fds=pass_fds,
                                    start_new_session=True,
                                    preexec_fn=_child_hook(umask))
        except OSError as error:
            raise LaunchError(f"cannot run {command[0]}: {error}", log) from None

    def _start_engine(self) -> None:
        _, key_file = self._new_secret("engine.key")
        self._engine_key_file = key_file
        self.engine_port = free_port()
        command = self.s.engine_command(self.s.engine_server, self.s.model, port=self.engine_port,
                                        key_file=key_file, model_id=self.s.model_id,
                                        context=self.s.context, threads=self.s.threads or physical_cores(),
                                        temperature=self.s.temperature)
        self.say(f"Starting the engine on 127.0.0.1:{self.engine_port}…")
        # The engine writes nothing for the user: whatever it creates is owner-only,
        # whatever umask the launcher itself runs under.
        with self._stop_lock:               # a stop now kills it; a stop before means none starts
            self._refuse_if_stopped()
            self.engine = self._spawn(command, log=self.engine_log, env=engine_environment(self.s.environ),
                                      umask=PRIVATE_UMASK)
        self._wait("engine", self.engine, self.engine_log, self.s.engine_timeout,
                   lambda: get_json(self.engine_port, "/health")[0] == 200)
        # On Linux, also prove the listener is our child's own socket: a stranger that
        # took the port before llama-server bound it would otherwise look healthy.
        if listener_pid_matches(self.engine.pid, self.engine_port) is False:
            raise LaunchError(f"127.0.0.1:{self.engine_port} is held by another program", self.engine_log)

    def _start_service(self) -> None:
        self.app_key = secrets.token_hex(32)
        generation = credential_generation(Path(self.s.environ.get("HOME") or Path.home()))
        # After the check above, which refuses a ~/.moe that others can write rather
        # than repair it. Under the user's umask the service's files are only as private
        # as the data folder they are in; where that cannot be closed to other accounts,
        # the service keeps the private umask instead.
        umask = self.s.service_umask
        if not paths.close_data_root(self.s.environ):
            if umask != PRIVATE_UMASK:      # otherwise nothing changes for the user
                self.say(f"{paths.data_root(self.s.environ)} cannot be closed to other accounts, so every "
                         "file Harbor writes is readable by you alone, the ones it saves for you too.")
            umask = PRIVATE_UMASK
        self._launch_nonce = secrets.token_hex(16)
        env = service_environment(engine_port=self.engine_port, key_file=self._engine_key_file,
                                  model_id=self.s.model_id, context=self.s.context,
                                  generation=generation, site_packages=self.s.site_packages,
                                  launch_nonce=self._launch_nonce, environ=self.s.environ)
        env.pop(ENGINE_OWNER, None)
        env[VAULT_STEP] = "1"                   # this launcher opens and closes the vault
        if self.s.service_owns_engine:
            env = {name: value for name, value in env.items()
                   if name not in ("HARBOR_ENGINE_URL", "HARBOR_ENGINE_KEY_FILE", "HARBOR_ENGINE_MODEL",
                                   "HARBOR_ENGINE_CONTEXT")}
            env[ENGINE_OWNER] = "service"
        self.say("Starting the service…")
        listener, path = listening_socket(self.s.runtime)
        self._secrets.append(path)      # removed with the keys
        try:
            fds = (listener.fileno(), self._lock_fd, self._data_lock_fd)
            command = self.s.service_command(self.s.python, *fds)
            with self._stop_lock:
                self._refuse_if_stopped()
                self.service = self._spawn_with_frame(command, env, generation, umask, fds)
            self.service_address = ServiceAddress(path, self.service)
        finally:
            # Only the service listens from here on: once it ends, a request fails at once
            # instead of waiting in a queue nobody reads.
            listener.close()
        pid = self.service.pid
        self._wait("service", self.service, self.service_log, self.s.service_timeout,
                   lambda: self._service_ready(pid))
        self.reset_problems = finish_reset(paths.data_root(self.s.environ))

    def _spawn_with_frame(self, command: list[str], env: dict, generation: str,
                          umask: int | None, fds: tuple[int, ...]) -> subprocess.Popen:
        """The child's stdin is the read end of a fresh pipe whose identity is named in
        HARBOR_CREDENTIAL_PIPE; the frame naming the child's pid is written once it exists."""
        read_end, write_end = os.pipe()
        try:
            info = os.fstat(read_end)
            env["HARBOR_CREDENTIAL_PIPE"] = f"v1:{info.st_dev}:{info.st_ino}"
            child = self._spawn(command, log=self.service_log, env=env, cwd=self.s.backend_root,
                                stdin=read_end, umask=umask, pass_fds=fds)
            os.close(read_end)
            read_end = -1
            frame = credential_frame(pid=child.pid, app_key=self.app_key, generation=generation,
                                     shell=own_identity())
            try:
                # Under PIPE_BUF, so one write is atomic; a child that already died gets EPIPE.
                if os.write(write_end, frame) != len(frame):
                    raise LaunchError("credential frame was cut short", self.service_log)
            except BrokenPipeError:
                raise LaunchError("the service exited before it read its credentials",
                                  self.service_log) from None
            return child
        finally:
            if read_end >= 0:
                os.close(read_end)
            os.close(write_end)

    def _service_ready(self, pid: int) -> bool:
        # Only our child was given the listening socket. /identity repeats its pid and this
        # launch's nonce, which catches a wrapper that started the service on its behalf.
        # ServiceAddress has already checked who holds the socket.
        try:
            status, body = get_json(self.service_address, "/identity")
        except NotHarborsService as error:
            raise LaunchError(str(error), self.service_log) from None
        if status != 200 or not isinstance(body, dict) or body.get("service") != "harbor-backend":
            return False
        if body.get("pid") != pid or body.get("launch_nonce") != self._launch_nonce:
            raise LaunchError("another process answers on Harbor's socket", self.service_log)
        return get_json(self.service_address, "/health", timeout=10)[0] == 200

    def _wait(self, name: str, child: subprocess.Popen, log: Path, timeout: float,
              ready: Callable[[], bool]) -> None:
        deadline = time.monotonic() + timeout
        while True:
            if child.poll() is not None:
                raise LaunchError(f"the {name} exited during start-up (status {child.returncode})", log)
            try:
                ok = ready()
            except (OSError, ValueError):
                ok = False
            if ok:
                # Healthy, but is the answer ours? A child that died while something
                # else holds its port would look healthy here.
                if child.poll() is not None:
                    raise LaunchError(f"the {name} exited but its port still answers: another "
                                      "program owns it", log)
                return
            if time.monotonic() > deadline:
                raise LaunchError(f"the {name} did not become ready within {int(timeout)} s", log)
            time.sleep(0.25)

    # -- after start-up ------------------------------------------------------------------------

    def exited(self, wait: float = 0) -> LaunchError | None:
        """A child that is no longer running, as an error naming it, its exit code and
        its log; None while both run. `wait` gives a child whose connection just closed
        a moment to finish exiting before it counts as alive."""
        deadline = time.monotonic() + wait
        while True:
            for name, child, log in (("service", self.service, self.service_log),
                                     ("engine", self.engine, self.engine_log)):
                if child is not None and child.poll() is not None:
                    return LaunchError(f"Harbor's {name} stopped ({_how(child.returncode)})", log)
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)

    # -- stop ----------------------------------------------------------------------------------

    def stop(self) -> None:
        """Service first (it may still be talking to the engine), then the engine."""
        with self._stop_lock:
            self._stopped = True
            self._stop()

    def _stop(self) -> None:
        for attr in ("service", "engine"):
            child = getattr(self, attr)
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(STOP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        for sink in self._logs:
            sink.close()
        self._logs.clear()
        for path in self._secrets:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        self._secrets.clear()
        self._close_vault()                     # while this launcher still holds the locks
        for attr in ("_lock_fd", "_data_lock_fd"):
            fd = getattr(self, attr)
            if fd is not None:
                os.close(fd)
                setattr(self, attr, None)
