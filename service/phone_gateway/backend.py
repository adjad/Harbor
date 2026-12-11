"""Where the gateway forwards to: Harbor's loopback http URL, or a Unix socket.

A socket is given as `unix:/absolute/path`. It is accepted only when it is a socket
this user owns, inside a folder this user owns that no one else can open. Every check
uses lstat, so a link is refused rather than followed. The folder check is what keeps
another account from putting its own socket in the place of Harbor's.

On Linux only a socket is accepted. Harbor's port there is closed unless it is wanted, so
another account's program could be listening on it, and the gateway would hand that program
its link key and everything the phone asks.

Over a socket the Host header stays 127.0.0.1:8765: the service's loopback guard
needs one, and http carries it anyway.
"""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from service import hostplatform

from . import DEFAULT_BACKEND

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
UNIX_PREFIX = "unix:"


# The service has no socket for the gateway on Linux yet. Until it has, nothing about the
# phone link starts there: linux_problem() is asked before an address is opened, a phone is
# saved, a unit is written or a link key is made.
LINUX_HAS_SOCKET = False
NOT_ON_LINUX = "Harbor on your phone isn't available on Linux yet."
ONLY_A_SOCKET = "On Linux the phone link only uses Harbor's own socket: unix:/absolute/path."


def linux_problem() -> str:
    """Why the phone link can't run on this computer, or "" (always "" on a Mac)."""
    return NOT_ON_LINUX if hostplatform.IS_LINUX and not LINUX_HAS_SOCKET else ""


@dataclass(frozen=True)
class Backend:
    url: str                    # the base URL requests are built on (the Host header comes from it)
    socket_path: str | None     # set when the backend is a Unix socket


def parse_backend(backend: str) -> Backend:
    """Validate the --backend value. Raises ValueError with a plain sentence."""
    if backend.startswith(UNIX_PREFIX):
        path = backend[len(UNIX_PREFIX):]
        problem = _path_problem(path)
        if problem:
            raise ValueError(problem)
        return Backend(url=DEFAULT_BACKEND, socket_path=path)
    if hostplatform.IS_LINUX:
        raise ValueError(ONLY_A_SOCKET)
    parts = urlsplit(backend)
    if parts.scheme != "http" or (parts.hostname or "") not in LOOPBACK_HOSTS:
        raise ValueError(f"backend must be an http loopback URL or unix:/absolute/path, got {backend!r}")
    return Backend(url=backend.rstrip("/"), socket_path=None)


def _path_problem(path: str) -> str | None:
    if not path or "\0" in path or not os.path.isabs(path) or os.path.normpath(path) != path:
        return "A backend socket must be a plain absolute path, like unix:/run/user/1000/harbor/backend.sock."
    if path == "/":
        return "A backend socket must be a plain absolute path, like unix:/run/user/1000/harbor/backend.sock."
    return None


def check_unix_socket(path: str, *, allow_missing: bool = False) -> None:
    """Raise ValueError unless `path` is this user's own socket in this user's private folder.

    With allow_missing, a socket or a folder that is not there yet passes: the service makes
    both, may start after the gateway, and the folder is gone after a restart. One that is
    there is still checked, and every request checks again without allow_missing.
    """
    problem = _path_problem(path)
    if problem:
        raise ValueError(problem)
    me = os.getuid()
    folder = os.path.dirname(path)
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        if allow_missing:
            return
        raise ValueError("The backend socket isn't there yet.") from None
    except OSError:
        raise ValueError("The backend socket's folder can't be read.") from None
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("The backend socket's folder is a link or not a folder; links are refused.")
    if info.st_uid != me or info.st_mode & 0o077:
        raise ValueError("The backend socket's folder must belong to you and be closed to everyone else.")
    # Any link higher up would make the checks above describe some other folder.
    if os.path.realpath(folder) != folder:
        raise ValueError("The backend socket's path goes through a link; links are refused.")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        if allow_missing:
            return
        raise ValueError("The backend socket isn't there yet.") from None
    except OSError:
        raise ValueError("The backend socket can't be read.") from None
    if not stat.S_ISSOCK(info.st_mode):
        raise ValueError("The backend path is not a socket.")
    if info.st_uid != me:
        raise ValueError("The backend socket belongs to someone else.")


class CheckedUnixTransport(httpx.AsyncBaseTransport):
    """httpx's Unix-socket transport, re-checking the socket before every request, so a
    socket swapped in after start-up is refused (as a failed connection)."""

    def __init__(self, path: str):
        self.path = path
        self._inner = httpx.AsyncHTTPTransport(uds=path)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            check_unix_socket(self.path)
        except ValueError as exc:
            raise httpx.ConnectError(str(exc), request=request) from None
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()
