"""Where Harbor's phone gateway reaches the service on Linux: a Unix socket of its own.

On a Mac the gateway speaks to 127.0.0.1:8765. On Linux that port is for developers only,
because any program of any account could connect to it. The service opens this socket instead
while a phone is wanted (local_port.set_wanted("phone", ...)), and only while it runs.

    $XDG_RUNTIME_DIR/harbor-phone/phone.sock     when that folder is private and this person's
    $XDG_STATE_HOME/harbor/phone/phone.sock      otherwise (~/.local/state by default)

The service makes the folder 0700 and the socket 0600, serves only connections whose
kernel-recorded uid is this person's, never gives one the card's mark, and leaves
AppKeyGuard as it is: the gateway's own key opens only the routes it forwards.

Both sides import this: standard library only, and nothing here creates anything except
make_folder(), which only the service calls. A missing socket means Harbor isn't running
or no phone is wanted. Before sending its key, the gateway asks problem() about the socket
it is about to use, then checks the uid of whoever answers (peer_uid).
"""
from __future__ import annotations

import os
import socket
import stat
import struct
from pathlib import Path
from typing import Mapping

NAME = "phone.sock"
# sun_path holds 108 bytes on Linux, the closing NUL included.
PATH_LIMIT = 107


def location(environ: Mapping[str, str] | None = None) -> tuple[Path, Path]:
    """(the folder that must already be private, the socket's path). Creates nothing."""
    environ = os.environ if environ is None else environ
    runtime = environ.get("XDG_RUNTIME_DIR", "")
    if runtime and os.path.isabs(runtime) and _own_and_private(Path(runtime)):
        return Path(runtime), Path(runtime) / "harbor-phone" / NAME
    state = environ.get("XDG_STATE_HOME", "")
    if not (state and os.path.isabs(state)):
        home = environ.get("HOME") or os.path.expanduser("~")
        state = os.path.join(home, ".local", "state")
    return Path(state), Path(state) / "harbor" / "phone" / NAME


def path(environ: Mapping[str, str] | None = None) -> Path:
    return location(environ)[1]


def _own_and_private(folder: Path) -> bool:
    try:
        info = os.lstat(folder)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def _folders(base: Path, where: Path) -> list[Path]:
    """base and every folder between it and the socket, outermost first."""
    chain, folder = [], where.parent
    while folder != base:
        if folder == folder.parent:
            raise ValueError(f"{where} is not inside {base}")
        chain.append(folder)
        folder = folder.parent
    return [base, *reversed(chain)]


def problem(environ: Mapping[str, str] | None = None, *, socket_too: bool = True) -> str | None:
    """Why the phone's socket can't be trusted where it is, or None.

    Every folder from the base down must be a real folder (no link) of this person's that no
    other account can change, and the socket's own folder private: otherwise another account
    could move it aside and put its own socket there, and the gateway would hand that one its
    key. With `socket_too` the socket must also be there, a socket, and this person's."""
    base, where = location(environ)
    if len(os.fsencode(where)) > PATH_LIMIT:
        return f"The path {where} is too long for a socket."
    for folder in _folders(base, where):
        try:
            info = os.lstat(folder)
        except FileNotFoundError:
            return f"{folder} isn't there."
        except OSError:
            return f"{folder} can't be read."
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return f"{folder} must be a folder of yours."
        if info.st_mode & (0o077 if folder == where.parent else 0o022):
            return f"{folder} can be changed by other accounts. Close it with: chmod 700 {folder}"
    if socket_too:
        try:
            info = os.lstat(where)
        except FileNotFoundError:
            return "Harbor isn't running, or no phone is set up."
        except OSError:
            return f"{where} can't be read."
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            return f"{where} isn't Harbor's."
    return None


def make_folder(environ: Mapping[str, str] | None = None) -> Path:
    """The service's side: make the missing folders below the base 0700, then check the whole
    chain. Returns the socket's path; OSError with a sentence when it can't be trusted. Never
    changes a folder that is already there."""
    base, where = location(environ)
    if not base.is_absolute():
        raise OSError(f"{base} isn't a full path.")
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
    except OSError:
        raise OSError(f"Harbor can't make {base}.") from None
    for folder in _folders(base, where)[1:]:
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass
        except OSError:
            raise OSError(f"Harbor can't make {folder}.") from None
    why = problem(environ, socket_too=False)
    if why:
        raise OSError(why)
    return where


def peer_uid(sock: socket.socket) -> int:
    """The uid the kernel recorded for the other end of a connected Unix socket (Linux).
    The gateway compares it with its own before sending anything."""
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("=iII"))
    return struct.unpack("=iII", raw)[1]
