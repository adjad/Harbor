"""Discord Gateway session for the Discord adapter: one outbound websocket.

Checked against Discord's developer documentation (Gateway; Opcodes and Status
Codes), API v10, JSON encoding, no compression:
  - connect to GET /gateway/bot's url with ?v=10&encoding=json;
  - Hello (op 10) gives heartbeat_interval (ms). The first Heartbeat (op 1,
    d = last sequence or null) goes after interval * random jitter, then every
    interval. No Heartbeat ACK (op 11) before the next beat: the connection is
    zombied: close with a code other than 1000/1001 and resume. An op 1 from
    Discord asks for a heartbeat at once;
  - Identify (op 2) {token, intents, properties {os, browser, device}};
  - Ready gives session_id and resume_gateway_url; Resume (op 6) {token,
    session_id, seq} goes to resume_gateway_url and ends with RESUMED;
  - Reconnect (op 7): reconnect and resume. Invalid Session (op 9): d true
    may resume, d false must identify again on a new connection;
  - close codes 4004 (authentication failed), 4010, 4011, 4012, 4013 (invalid
    intents) and 4014 (disallowed intents: a privileged intent not turned on)
    must not be retried; every other close may reconnect. Closing with 1000 or
    1001 ends the session (used only when we stop for good).

The token lives only in this object's memory while it runs and is never logged.
The websocket factory is injected, so tests drive a fake Gateway.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Any, Awaitable, Callable

log = logging.getLogger("service.platforms.discord")

GATEWAY_VERSION = 10
# GUILDS | GUILD_MESSAGES | DIRECT_MESSAGES | MESSAGE_CONTENT (privileged).
INTENT_GUILDS = 1 << 0
INTENT_GUILD_MESSAGES = 1 << 9
INTENT_DIRECT_MESSAGES = 1 << 12
INTENT_MESSAGE_CONTENT = 1 << 15
INTENTS = INTENT_GUILDS | INTENT_GUILD_MESSAGES | INTENT_DIRECT_MESSAGES | INTENT_MESSAGE_CONTENT

FATAL_CLOSE_CODES = {4004, 4010, 4011, 4012, 4013, 4014}
# Closes after which the old session cannot be resumed.
FRESH_CLOSE_CODES = {4003, 4007, 4009}
DEFAULT_GATEWAY = "wss://gateway.discord.gg"
_GATEWAY_DOMAINS = ("discord.gg", "discord.com")
BACKOFF_START_S = 1.0
BACKOFF_MAX_S = 60.0


def safe_gateway_url(url) -> bool:
    """Whether a Gateway URL from Discord (GET /gateway/bot, READY's
    resume_gateway_url) may receive the token: wss:// only, a discord.gg or
    discord.com host, no credentials, the standard port, no path or query."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(str(url or ""))
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "wss" and not parts.username and not parts.password
            and port in (None, 443) and parts.path in ("", "/") and not parts.query
            and not parts.fragment
            and any(host == d or host.endswith("." + d) for d in _GATEWAY_DOMAINS))


class GatewayClosed(Exception):
    """The websocket closed; `code` is the close code (None: no close frame)."""

    def __init__(self, code: int | None = None):
        super().__init__(f"gateway closed ({code})")
        self.code = code


class FatalGatewayError(Exception):
    def __init__(self, code: int):
        super().__init__(f"gateway refused ({code})")
        self.code = code


class Connection:
    """What the session needs from a websocket. recv() returns one text frame
    or raises GatewayClosed."""

    async def send(self, data: str) -> None: ...
    async def recv(self) -> str: ...
    async def close(self, code: int = 1000) -> None: ...


async def websockets_connect(url: str) -> Connection:
    """The real transport: the `websockets` package (a runtime dependency)."""
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    ws = await connect(url, max_size=2 ** 24, open_timeout=15, close_timeout=2,
                       ping_interval=None)

    class _Conn(Connection):
        async def send(self, data: str) -> None:
            try:
                await ws.send(data)
            except ConnectionClosed as exc:
                raise GatewayClosed(_close_code(exc)) from None

        async def recv(self) -> str:
            try:
                data = await ws.recv()
            except ConnectionClosed as exc:
                raise GatewayClosed(_close_code(exc)) from None
            return data.decode("utf-8", "replace") if isinstance(data, bytes) else data

        async def close(self, code: int = 1000) -> None:
            try:
                await ws.close(code)
            except Exception:  # noqa: BLE001
                pass

    return _Conn()


def _close_code(exc: Exception) -> int | None:
    frame = getattr(exc, "rcvd", None)
    return getattr(frame, "code", None)


class GatewaySession:
    """Runs until stop() or a fatal close. `on_dispatch(t, d)` is awaited for
    every dispatch (READY and RESUMED included); `on_state(state, code)` gets
    "ready", "resumed", "reconnecting" and "fatal"."""

    def __init__(self, token: str, url: str, *,
                 connect: Callable[[str], Awaitable[Connection]] = websockets_connect,
                 on_dispatch: Callable[[str, Any], Awaitable[None]],
                 on_state: Callable[[str, int | None], Any] | None = None,
                 intents: int = INTENTS, jitter: Callable[[], float] = random.random,
                 pause: Callable[[float], Awaitable[Any]] = asyncio.sleep):
        self._token = token
        # The token goes only to a checked Discord Gateway host.
        self._url = (url if safe_gateway_url(url) else DEFAULT_GATEWAY).rstrip("/")
        self._connect = connect
        self._on_dispatch = on_dispatch
        self._on_state = on_state or (lambda state, code: None)
        self.intents = intents
        self._jitter = jitter
        # Waits between connections (backoff, invalid session); injectable so
        # tests need not wait. Heartbeats always use real time.
        self._pause = pause
        self.session_id = ""
        self.resume_url = ""
        self.seq: int | None = None
        self._conn: Connection | None = None
        self._stopping = False
        self._acked = True
        self.identifies = 0
        self.resumes = 0

    # -- outer loop ---------------------------------------------------------
    async def run(self) -> None:
        backoff = BACKOFF_START_S
        while not self._stopping:
            try:
                healthy = await self._run_once()
                if healthy:
                    backoff = BACKOFF_START_S
            except FatalGatewayError as exc:
                self._state("fatal", exc.code)
                return
            except asyncio.CancelledError:
                await self._close(1000)
                raise
            except Exception:  # noqa: BLE001 - a network failure: reconnect
                log.info("discord gateway: connection failed; reconnecting")
            if self._stopping:
                break
            self._state("reconnecting", None)
            await self._pause(backoff * (0.5 + self._jitter() / 2))
            backoff = min(BACKOFF_MAX_S, backoff * 2)

    def _state(self, state: str, code: int | None) -> None:
        try:
            self._on_state(state, code)
        except Exception:  # noqa: BLE001
            pass

    async def stop(self) -> None:
        """Stop for good: close with 1000 (the session ends; the bot goes offline)."""
        self._stopping = True
        await self._close(1000)

    async def _close(self, code: int) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                await asyncio.wait_for(conn.close(code), 2)
            except Exception:  # noqa: BLE001
                pass

    def _forget_session(self) -> None:
        self.session_id, self.resume_url, self.seq = "", "", None

    # -- one connection -------------------------------------------------------
    async def _run_once(self) -> bool:
        """One websocket, from Hello to its close. True when it got as far as
        READY/RESUMED (so the backoff restarts)."""
        resuming = bool(self.session_id and safe_gateway_url(self.resume_url))
        url = (self.resume_url if resuming else self._url).rstrip("/")
        conn = await self._connect(f"{url}/?v={GATEWAY_VERSION}&encoding=json")
        self._conn = conn
        healthy = False
        beat: asyncio.Task | None = None
        try:
            hello = json.loads(await conn.recv())
            if hello.get("op") != 10:
                raise GatewayClosed(None)
            interval = float(hello["d"]["heartbeat_interval"]) / 1000.0
            self._acked = True
            beat = asyncio.create_task(self._heartbeat(conn, interval))
            if resuming:
                self.resumes += 1
                await self._send(conn, 6, {"token": self._token, "session_id": self.session_id,
                                           "seq": self.seq})
            else:
                await self._identify(conn)
            while True:
                try:
                    payload = json.loads(await conn.recv())
                except ValueError:
                    continue
                op = payload.get("op")
                if payload.get("s") is not None:
                    self.seq = payload["s"]
                if op == 0:
                    kind, data = payload.get("t"), payload.get("d")
                    if kind == "READY":
                        self.session_id = str(data.get("session_id") or "")
                        resume = str(data.get("resume_gateway_url") or "")
                        # Unchecked: the next connection identifies afresh
                        # on the default Gateway instead of resuming there.
                        self.resume_url = resume if safe_gateway_url(resume) else ""
                        healthy = True
                        self._state("ready", None)
                    elif kind == "RESUMED":
                        healthy = True
                        self._state("resumed", None)
                    try:
                        await self._on_dispatch(str(kind or ""), data)
                    except Exception:  # noqa: BLE001 - one bad event never drops the socket
                        log.warning("discord gateway: an event handler failed")
                elif op == 1:
                    await self._send(conn, 1, self.seq)
                elif op == 11:
                    self._acked = True
                elif op == 7:
                    await self._close(4000)
                    return healthy
                elif op == 9:
                    if not payload.get("d"):
                        self._forget_session()
                    await self._close(4000)
                    # Discord asks for a short random wait before trying again.
                    await self._pause(1 + 4 * self._jitter())
                    return healthy
        except GatewayClosed as exc:
            if self._stopping:
                return healthy
            if exc.code in FATAL_CLOSE_CODES:
                self._forget_session()
                raise FatalGatewayError(exc.code) from None
            if exc.code in FRESH_CLOSE_CODES:
                self._forget_session()
            return healthy
        finally:
            if beat is not None:
                beat.cancel()
            if self._conn is conn:
                await self._close(4000)

    async def _identify(self, conn: Connection) -> None:
        self.identifies += 1
        await self._send(conn, 2, {"token": self._token, "intents": self.intents,
                                   "properties": {"os": "macos", "browser": "harbor",
                                                  "device": "harbor"}})

    async def _send(self, conn: Connection, op: int, data: Any) -> None:
        await conn.send(json.dumps({"op": op, "d": data}))

    async def _heartbeat(self, conn: Connection, interval: float) -> None:
        try:
            await asyncio.sleep(interval * self._jitter())
            while True:
                if not self._acked:
                    # Zombied: no ACK since the last beat. Close (not 1000) and resume.
                    log.info("discord gateway: no heartbeat ack; reconnecting")
                    await conn.close(4000)
                    return
                self._acked = False
                await self._send(conn, 1, self.seq)
                await asyncio.sleep(interval)
        except (GatewayClosed, asyncio.CancelledError):
            return
        except Exception:  # noqa: BLE001
            return
