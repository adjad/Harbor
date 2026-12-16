"""Who is on the other end of a connection, and whether our parent is still there.

Harbor's card (linux/harbor_shell) starts this service, gives it a listening Unix socket,
and names itself in the launch frame by pid, start time and boot id. A pid alone can be
used again by another program; the three together name one process for good.

What this is for: telling the card from a command the assistant ran, a sandboxed app, or
any other program, before doing something only the person may ask for. What it is not for:
a program running freely as the same person can change Harbor's own files, and nothing
here stops that (docs/linux/DESIGN.md, sections 3 and 8).

Standard library only: the entry point imports this before anything else is loaded.
"""
from __future__ import annotations

import ctypes
import os
import re
import signal
import socket
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

PROC = Path("/proc")
# The ASGI scope key that marks a request as having come from the card. Only the Unix
# socket's connection class sets it (service/linux/serve.py); nothing a request carries can.
SCOPE_KEY = "harbor.linux.shell"
_BOOT_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_PR_SET_PDEATHSIG, _PR_SET_DUMPABLE, _PR_GET_DUMPABLE = 1, 4, 3


@dataclass(frozen=True)
class ShellIdentity:
    """One process, for good: no other program can ever have all three."""
    pid: int
    start: int      # /proc/<pid>/stat field 22, in clock ticks since boot
    boot: str       # /proc/sys/kernel/random/boot_id


def identity_from(doc: dict) -> ShellIdentity:
    """The identity in a version 2 launch frame. ValueError for anything malformed."""
    pid, start, boot = doc.get("shell_pid"), doc.get("shell_start"), doc.get("shell_boot")
    if (type(pid) is not int or not 1 < pid < 2 ** 31 or type(start) is not int or not 0 < start < 2 ** 64
            or not isinstance(boot, str) or not _BOOT_ID.fullmatch(boot)):
        raise ValueError
    return ShellIdentity(pid, start, boot)


def start_ticks(pid: int, proc: Path | None = None) -> int | None:
    """When a process started, or None when it is gone or can't be read."""
    try:
        raw = ((proc or PROC) / str(pid) / "stat").read_bytes()
    except OSError:
        return None
    # The program's name is in brackets and may itself hold brackets and spaces.
    fields = raw.rpartition(b")")[2].split()
    try:
        return int(fields[19])
    except (IndexError, ValueError):
        return None


def boot_id(proc: Path | None = None) -> str | None:
    try:
        value = ((proc or PROC) / "sys/kernel/random/boot_id").read_text("ascii").strip()
    except (OSError, ValueError):
        return None
    return value if _BOOT_ID.fullmatch(value) else None


def is_parent(shell: ShellIdentity) -> bool:
    """`shell` started this process and is still running. While it is our parent its pid
    cannot be used again, so this is also what makes a peer's pid worth comparing.

    Where /proc is mounted with hidepid, the card's entry can't be read because the card is
    closed to debuggers. Being our parent is proof enough then: a process whose parent has
    ended is given another one at once. It is asked again after the read, so a card that ended
    in between doesn't pass for a hidden one."""
    if os.getppid() != shell.pid or boot_id() != shell.boot:
        return False
    start = start_ticks(shell.pid)
    return os.getppid() == shell.pid if start is None else start == shell.start


def peer_credentials(sock) -> tuple[int, int]:
    """(pid, uid) of the process that connected, as the kernel recorded it then.

    `sock` is whatever the event loop calls the connection's socket. uvloop's stand-in has
    no getsockopt, so the question goes to a duplicate of its descriptor."""
    duplicate = socket.socket(fileno=os.dup(sock.fileno()))
    try:
        if duplicate.family != socket.AF_UNIX:
            raise OSError("not a Unix socket")
        size = struct.calcsize("=iII")
        raw = duplicate.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size)
        pid, uid, _gid = struct.unpack("=iII", raw)
        return pid, uid
    finally:
        duplicate.close()


def connected_by(sock, shell: ShellIdentity) -> bool:
    """The process that opened this connection is the card that started this service."""
    try:
        pid, uid = peer_credentials(sock)
    except (OSError, struct.error, AttributeError):
        return False
    return pid == shell.pid and uid == os.getuid() and is_parent(shell)


def is_shell(request) -> bool:
    """The request came over a connection the card opened, and the card is still running.
    For a change only the person may make: full access, Reset Harbor, acting without asking."""
    shell = request.scope.get(SCOPE_KEY)
    return isinstance(shell, ShellIdentity) and is_parent(shell)


# -- this process ------------------------------------------------------------------------------

def _prctl(option: int, value: int) -> int:
    if not sys.platform.startswith("linux"):
        raise OSError("prctl is Linux only")
    result = ctypes.CDLL(None, use_errno=True).prctl(option, value, 0, 0, 0)
    if result < 0:
        raise OSError(ctypes.get_errno(), "prctl failed")
    return result


def close_to_debuggers() -> None:
    """No other program of this person can attach to this process, read its memory or find
    the app key in a core file. It lasts until exec, so children are unaffected."""
    _prctl(_PR_SET_DUMPABLE, 0)
    if _prctl(_PR_GET_DUMPABLE, 0) != 0:
        raise OSError("the process is still open to debuggers")


def end_with_parent() -> None:
    """SIGTERM to this process when the thread that started it ends. No signal comes when
    the parent was gone before this call, so the caller checks is_parent afterwards."""
    _prctl(_PR_SET_PDEATHSIG, int(signal.SIGTERM))
