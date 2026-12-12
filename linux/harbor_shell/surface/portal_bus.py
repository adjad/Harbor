"""Bus connections the desktop portal will answer.

The portal looks at the process behind a connection before it answers: it opens /proc/<pid>/root.
The card keeps its own /proc entry closed to other programs, because it holds the key to Harbor's
service, so the portal would refuse it. The bus remembers which process opened a connection, not
which one uses it. So a small helper with nothing to hide, this file run as a program, opens the
connections, hands them over and waits. It ends when the card does, however the card ends."""
from __future__ import annotations

import array
import os
import socket
import subprocess
import sys
from typing import Any
from urllib.parse import unquote

WAIT_S = 3.0
_KEPT = ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "PATH", "LANG", "LC_ALL")
_held: list[tuple[subprocess.Popen, socket.socket]] = []     # the helper ends when its socket closes


def bus_socket(environ: Any = os.environ) -> str | None:
    """The session bus's socket, a leading "\\0" for an abstract one; None for any other kind."""
    for address in environ.get("DBUS_SESSION_BUS_ADDRESS", "").split(";"):
        kind, _, rest = address.partition(":")
        parts = dict(part.split("=", 1) for part in rest.split(",") if "=" in part)
        if kind == "unix" and "path" in parts:
            return unquote(parts["path"])
        if kind == "unix" and "abstract" in parts:
            return "\0" + unquote(parts["abstract"])
    runtime = environ.get("XDG_RUNTIME_DIR", "")
    return f"{runtime}/bus" if runtime and not environ.get("DBUS_SESSION_BUS_ADDRESS") else None


def opened(count: int, environ: Any = os.environ) -> list[socket.socket]:
    """`count` sockets to the session bus that belong to the helper; none if it could not be done."""
    if bus_socket(environ) is None:
        return []
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        with theirs:
            helper = subprocess.Popen(
                [sys.executable, "-I", "-S", os.path.abspath(__file__), str(count)], stdin=theirs,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={key: environ[key] for key in _KEPT if key in environ})
    except OSError:
        ours.close()
        return []
    fds = array.array("i")
    try:
        ours.settimeout(WAIT_S)
        _, sent, _, _ = ours.recvmsg(1, socket.CMSG_SPACE(count * fds.itemsize))
        for level, kind, data in sent:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                fds.frombytes(data[:len(data) - len(data) % fds.itemsize])
    except OSError:
        pass
    found = [socket.socket(fileno=fd) for fd in fds]
    if len(found) != count:
        for one in found:
            one.close()
        ours.close()
        helper.kill()
        helper.wait()
        return []
    _held.append((helper, ours))
    return found


def connections(count: int) -> list[Any]:
    """`count` Gio.DBusConnections the portal will answer; none when the plain way has to do."""
    from gi.repository import Gio, GLib
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    made = []
    for one in opened(count):
        try:
            stream = Gio.Socket.new_from_fd(one.detach()).connection_factory_create_connection()
            made.append(Gio.DBusConnection.new_sync(stream, None, flags, None, None))
        except GLib.Error:
            return []
    return made


def _help(count: int) -> None:
    door = socket.socket(fileno=0)
    buses = []
    for _ in range(count):
        bus = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        bus.connect(bus_socket() or "")
        buses.append(bus)
    door.sendmsg([b"."], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [bus.fileno() for bus in buses]))])
    for bus in buses:
        bus.close()     # the card's now; what counts is that this process goes on
    while door.recv(1):
        pass


if __name__ == "__main__":
    _help(int(sys.argv[1]))
