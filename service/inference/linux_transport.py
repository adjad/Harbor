"""Requests to the engine this service owns on Linux, over its private Unix socket.

The endpoint address (runtime.CHAT_URL, runtime.EMBED_URL) only says which engine is
meant: no TCP connection is ever opened for it. Each request takes a hold on the engine,
which starts it if needed and keeps it from being stopped, opens its own connection, and
checks before a byte is sent that the kernel names our own child as the other end
(SO_PEERCRED). The key is that child's alone, whatever the caller held.
"""
from __future__ import annotations

import os
import socket
import struct

import httpcore
import httpx
from httpcore._backends.auto import AutoBackend

from service.engine.linux import runtime

_NAMES = {httpx.URL(runtime.CHAT_URL).port: runtime.CHAT, httpx.URL(runtime.EMBED_URL).port: runtime.EMBED}
_PEERCRED = getattr(socket, "SO_PEERCRED", 17)


def engine_for(url: httpx.URL) -> str | None:
    """Which of the service's own engines `url` names, if any."""
    return _NAMES.get(url.port) if url.scheme == "http" and url.host == "127.0.0.1" else None


def peer(sock: socket.socket) -> tuple[int, int]:
    """(pid, uid) of the process that listens at the other end."""
    pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, _PEERCRED, struct.calcsize("3i")))
    return pid, uid


class _SocketBackend(AutoBackend):
    def __init__(self, child):
        self.child = child

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        stream = await super().connect_unix_socket(path, timeout=timeout, socket_options=socket_options)
        try:
            sock = stream.get_extra_info("socket")
            if sock is None or peer(sock) != (self.child.pid, os.getuid()) or not self.child.alive():
                from .inference_errors import ModelLoadError
                error = ModelLoadError("Harbor's engine was refused: another program answered in its place.")
                error.reason = "linux_engine_unverified"
                raise error
        except BaseException:
            await stream.aclose()
            raise
        return stream


class _Stream(httpx.AsyncByteStream):
    def __init__(self, stream, pool, lease):
        self._stream, self._pool, self._lease = stream, pool, lease
        self._ended = False

    async def __aiter__(self):
        try:
            async for part in self._stream:
                yield part
            self._ended = True
        except (httpcore.NetworkError, httpcore.ProtocolError):
            raise httpx.ReadError("Harbor's engine stopped while it was answering.") from None
        except httpcore.TimeoutException:
            raise httpx.ReadTimeout("Harbor's engine took too long to answer.") from None

    async def aclose(self):
        try:
            await self._stream.aclose()
            await self._pool.aclose()
        finally:
            self._lease.close(cut_short=not self._ended)


def _has_picture(request: httpx.Request) -> bool:
    try:
        return b'"image_url"' in request.content
    except httpx.RequestNotRead:
        return False


class OwnedEngineTransport(httpx.AsyncBaseTransport):
    """`quiet`: for the clients that treat any httpx error as "not available now" and
    carry on without the engine (search by meaning); a refusal reaches them as one."""

    def __init__(self, base_url, *, quiet: bool = False):
        self.origin = httpx.URL(base_url)
        self.engine, self.quiet = engine_for(self.origin), quiet
        if self.engine is None:
            raise ValueError("not an address of an engine this service owns")

    def invalidate(self) -> None:
        """Nothing is kept between requests."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        from .inference_errors import ModelLoadError
        if engine_for(request.url) != self.engine:
            raise httpx.ConnectError("Harbor's engine is asked only at its own address")
        try:
            # Reading what is loaded must never load something.
            lease = await runtime.lease(self.engine, start=request.method == "POST",
                                        vision=self.engine == runtime.CHAT and _has_picture(request))
        except ModelLoadError as error:
            if self.quiet:
                raise httpx.ConnectError(str(error)) from None
            raise
        pool = None
        try:
            child = lease.child
            request.headers.pop("Authorization", None)
            headers = [*request.headers.raw, (b"Authorization", b"Bearer " + child.key.encode("ascii"))]
            pool = httpcore.AsyncConnectionPool(uds=str(child.socket), network_backend=_SocketBackend(child),
                                                retries=0, max_connections=1, max_keepalive_connections=0)
            response = await pool.handle_async_request(httpcore.Request(
                method=request.method, headers=headers, content=request.stream, extensions=request.extensions,
                url=httpcore.URL(scheme=request.url.raw_scheme, host=request.url.raw_host, port=request.url.port,
                                 target=request.url.raw_path)))
            return httpx.Response(response.status, headers=response.headers,
                                  stream=_Stream(response.stream, pool, lease), extensions=response.extensions)
        except BaseException as error:
            try:
                if pool is not None:
                    await pool.aclose()
            finally:
                lease.close(cut_short=True)
            if isinstance(error, httpcore.TimeoutException):
                raise httpx.ReadTimeout("Harbor's engine took too long to answer.") from None
            if isinstance(error, (httpcore.NetworkError, httpcore.ProtocolError)):
                raise httpx.ConnectError("Harbor's engine stopped. Try again.") from None
            if self.quiet and isinstance(error, ModelLoadError):
                raise httpx.ConnectError(str(error)) from None
            raise

    async def aclose(self) -> None:
        """Each request closes its own connection."""
