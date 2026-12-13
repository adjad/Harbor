"""How Harbor's card starts this service: `python -m service.linux.serve --fd N`.

The card binds and listens on a Unix socket in a folder only this person can enter, then
hands over the listening descriptor, so nothing can get in front of the service. Every
connection is checked against the kernel's record of who opened it (service/linux/peers.py):
only the card's own process is served, and anything else is closed unanswered.

uvicorn gives an app no socket on a Unix connection, which is why the check lives in a small
subclass of its HTTP protocol class and the service has this entry point instead of
`python -m uvicorn`.

Order matters: closed to debuggers before the app key arrives; the data folder's lock held
before the app is imported; the app imported (which runs
an unfinished reset, reads the launch frame and so learns who the card is) before anything
is served; and the parent checked after both.
"""
from __future__ import annotations

import argparse
import os
import socket
import stat
import struct
import sys

from service.linux import data_lock, peers, phone_socket


class StartRefused(SystemExit):
    def __init__(self, reason: str):
        print(f"Harbor's service can't start: {reason}", file=sys.stderr, flush=True)
        super().__init__(78)        # EX_CONFIG


def _listening(sock: socket.socket) -> bool:
    return bool(sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN))


def adopt_socket(fd: int) -> socket.socket:
    """The inherited descriptor, checked to be what the card hands over."""
    try:
        if fd < 3 or not stat.S_ISSOCK(os.fstat(fd).st_mode):
            raise OSError
        os.set_inheritable(fd, False)           # nothing this service runs may hold it
        sock = socket.socket(fileno=fd)
    except OSError:
        raise StartRefused("it was not given its socket") from None
    if (sock.family != socket.AF_UNIX or sock.type != socket.SOCK_STREAM
            or not _listening(sock)):
        raise StartRefused("it was given the wrong kind of socket")
    return sock


def _server_classes():
    """Built here so importing this module stays light (the checks above run first)."""
    from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol
    from uvicorn.server import Server

    class ShellProtocol(HttpToolsProtocol):
        """A connection on the Unix socket: the card's, or closed."""
        shell: peers.ShellIdentity

        def connection_made(self, transport) -> None:
            if not peers.connected_by(transport.get_extra_info("socket"), self.shell):
                self._refused = True
                transport.abort()
                return
            super().connection_made(transport)
            app, shell = self.app, self.shell

            async def from_shell(scope, receive, send):
                await app({**scope, peers.SCOPE_KEY: shell}, receive, send)

            self.app = from_shell

        _refused = False

        def data_received(self, data: bytes) -> None:
            if not self._refused:
                super().data_received(data)

        def connection_lost(self, exc) -> None:
            if not self._refused:
                super().connection_lost(exc)

    class PortProtocol(HttpToolsProtocol):
        """A connection on 127.0.0.1. It never carries the card's mark."""
        opened: set

        def connection_made(self, transport) -> None:
            # Kept by transport: a WebSocket replaces this object but not its transport.
            self.opened.difference_update([old for old in self.opened if old.is_closing()])
            self.opened.add(transport)
            super().connection_made(transport)

    class PhoneProtocol(PortProtocol):
        """A connection on the phone's socket (service/linux/phone_socket.py): only one this
        person's own program opened, and it never carries the card's mark either."""

        _refused = False

        def connection_made(self, transport) -> None:
            if not _same_person(transport.get_extra_info("socket")):
                self._refused = True
                transport.abort()
                return
            super().connection_made(transport)

        def data_received(self, data: bytes) -> None:
            if not self._refused:
                super().data_received(data)

        def connection_lost(self, exc) -> None:
            if not self._refused:
                super().connection_lost(exc)

    class HarborServer(Server):
        def __init__(self, config, unix_socket: socket.socket, shell: peers.ShellIdentity):
            super().__init__(config)
            self.unix_socket = unix_socket
            self.shell = shell
            self._port_server = None
            self._port_connections: set = set()
            self._phone_server = None
            self._phone_connections: set = set()
            self._phone_made: tuple[str, int, int] | None = None    # (path, device, inode) of ours

        def _factory(self, protocol, **attributes):
            def create(_loop=None):
                made = protocol(config=self.config, server_state=self.server_state,
                                app_state=self.lifespan.state, _loop=_loop)
                for name, value in attributes.items():
                    setattr(made, name, value)
                return made
            return create

        async def startup(self, sockets=None) -> None:
            import asyncio
            from service.linux import local_port
            await super().startup(sockets=[])       # the lifespan only; it opens nothing
            if not self.started:
                return
            loop = asyncio.get_running_loop()
            self.servers.append(await loop.create_unix_server(
                self._factory(ShellProtocol, shell=self.shell), sock=self.unix_socket,
                backlog=self.config.backlog))
            await local_port.bind(self)

        async def shutdown(self, sockets=None) -> None:
            from service.linux import local_port
            await local_port.bind(None)
            await self.close_phone()        # a socket left behind would look like a running Harbor
            await super().shutdown(sockets=sockets)

        # -- the local port (service/linux/local_port.Listener) ----------------------------

        def port_open(self) -> int | None:
            server = self._port_server
            return server.sockets[0].getsockname()[1] if server is not None and server.sockets else None

        async def open_port(self, port: int) -> None:
            import asyncio
            if self.port_open() == port:
                return
            await self.close_port()
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", port))
                self._port_server = await asyncio.get_running_loop().create_server(
                    self._factory(PortProtocol, opened=self._port_connections), sock=sock, backlog=self.config.backlog)
            except OSError:
                sock.close()
                raise
            self.servers.append(self._port_server)

        async def close_port(self) -> None:
            """Closed at once, including connections that are open now."""
            server, self._port_server = self._port_server, None
            if server is None:
                return
            server.close()
            if server in self.servers:
                self.servers.remove(server)
            for transport in list(self._port_connections):
                transport.abort()
            self._port_connections.clear()

        # -- the phone's socket (service/linux/phone_socket.py) ------------------------------

        def phone_open(self) -> bool:
            return self._phone_server is not None

        async def open_phone(self) -> None:
            """Make the folder, then bind beside the socket's name and move it into place, so
            the name is only ever a socket that is listening. OSError with a sentence."""
            import asyncio
            if self._phone_server is not None:
                return
            where = phone_socket.make_folder()
            _remove_stale(where)
            spare = phone_socket.spare(where)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                try:
                    os.unlink(spare)
                except FileNotFoundError:
                    pass
                _bind_private(sock, spare)
                sock.listen(self.config.backlog)
                os.rename(spare, where)
                info = os.lstat(where)
                self._phone_made = (os.fspath(where), info.st_dev, info.st_ino)
                self._phone_server = await asyncio.get_running_loop().create_unix_server(
                    self._factory(PhoneProtocol, opened=self._phone_connections), sock=sock)
            except OSError:
                sock.close()
                for name in (spare, where):
                    _remove_ours(name, self._phone_made)
                self._phone_made = None
                raise
            self.servers.append(self._phone_server)

        async def close_phone(self) -> None:
            """Closed at once, with what is open on it, and its name removed."""
            server, self._phone_server = self._phone_server, None
            made, self._phone_made = self._phone_made, None
            if server is not None:
                server.close()
                if server in self.servers:
                    self.servers.remove(server)
            for transport in list(self._phone_connections):
                transport.abort()
            self._phone_connections.clear()
            if made is not None:
                _remove_ours(made[0], made)

    HarborServer.phone_protocol = PhoneProtocol      # for tests of who it refuses
    return HarborServer


def _same_person(sock) -> bool:
    try:
        return peers.peer_credentials(sock)[1] == os.getuid()
    except (OSError, struct.error, AttributeError):
        return False


def _bind_private(sock: socket.socket, name) -> None:
    """Bind with the socket's file born 0600: a chmod afterwards would follow a link put in its
    place. The umask is the process's own, so it is changed only around the one call; a file
    another thread makes in that moment comes out more private, never less. Checked after."""
    previous = os.umask(0o177)
    try:
        sock.bind(os.fspath(name))
    finally:
        os.umask(previous)
    info = os.lstat(name)
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o177:
        raise OSError(f"{name} didn't come out private.")


def _remove_stale(where) -> None:
    """A socket of this person's left by a Harbor that ended without closing it, removed. The
    service holds its data folder's lock from before the app loads (main), and only the real
    data folder's service opens this socket; but two homes can share one runtime folder, so a
    socket that still answers is another Harbor's and is left alone. Any other kind of file, or
    one of another account's, is left alone too, and refused."""
    try:
        info = os.lstat(where)
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise OSError(f"Something that isn't Harbor's is at {where}.")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(1)
    try:
        probe.connect(os.fspath(where))
    except OSError:
        pass                                # nobody answers: left behind
    else:
        raise OSError(f"Another Harbor is answering phones at {where}.")
    finally:
        probe.close()
    os.unlink(where)


def _remove_ours(name, made) -> None:
    """Remove `name` only if it is still the socket this service made, or a spare of its own."""
    try:
        info = os.lstat(name)
    except OSError:
        return
    ours = made is not None and (info.st_dev, info.st_ino) == made[1:]
    spare = os.path.basename(os.fspath(name)).startswith(".") and stat.S_ISSOCK(info.st_mode) \
        and info.st_uid == os.getuid()
    if ours or spare:
        try:
            os.unlink(name)
        except OSError:
            pass


def build_config(app="service.main:app"):
    """The options BackendManager.swift passes; see the reasons there."""
    import uvicorn
    return uvicorn.Config(app, timeout_graceful_shutdown=2, access_log=False, proxy_headers=False)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="service.linux.serve", allow_abbrev=False)
    parser.add_argument("--fd", type=int, required=True, help="the listening Unix socket")
    parser.add_argument("--lock-fd", type=int, default=-1,
                        help="the card's lock, held until this service has ended too")
    parser.add_argument("--data-lock-fd", type=int, default=-1,
                        help="the card's lock on the data folder; without it, the service takes it")
    args = parser.parse_args(argv)
    try:
        peers.close_to_debuggers()
        peers.end_with_parent()
    except OSError as error:
        raise StartRefused(f"it can't protect itself from other programs ({error})") from None
    if args.lock_fd >= 3:
        try:
            os.set_inheritable(args.lock_fd, False)
        except OSError:
            raise StartRefused("it was not given the card's lock") from None
    # Before the app is imported: that opens the databases and finishes a reset.
    if args.data_lock_fd >= 3:
        try:
            data_lock.adopt(args.data_lock_fd)
        except OSError:
            raise StartRefused("it was not given the lock on its data folder") from None
    elif not data_lock.hold():
        raise StartRefused("another Harbor is using the same data folder")
    unix_socket = adopt_socket(args.fd)
    config = build_config()
    config.load()
    from service.credential_pipe import app_key_state, shell_identity
    shell = shell_identity()
    if shell is None or not app_key_state()[1]:
        raise StartRefused("Harbor's card did not say who it is")
    if not peers.is_parent(shell):
        raise StartRefused("Harbor's card is no longer running")
    _server_classes()(config, unix_socket, shell).run()


if __name__ == "__main__":
    main()
