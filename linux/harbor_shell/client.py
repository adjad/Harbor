"""Talk to the Harbor service: POST /agent and read its server-sent events.

The event names follow service/main.py and the app's reducer
(app/Sources/HarborApp/Chat/ChatTypes.swift): `delta` and `text` carry answer text,
`clear_answer` drops what was collected (text streamed before a tool call is not
the answer), `error` is followed by `done`, and a stream that closes with neither
was cut off.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator

APP_KEY_HEADER = "X-Harbor-App-Key"
# Per-read idle limit. A CPU-only first step can prefill for minutes. The agent loop
# beats while it does, but only for its first 15 minutes (loop.PROMPT_READ_BEAT_CAP_S),
# so an engine that hung is still caught here.
READ_TIMEOUT = 1800

EXIT_ANSWER, EXIT_EMPTY, EXIT_ERROR, EXIT_CUT_OFF, EXIT_START_FAILED = 0, 1, 2, 3, 4


# The service wants a loopback Host on every request (service/local_http.py); a Unix socket
# has no address of its own to name.
SOCKET_HOST = "127.0.0.1:8765"

# Below, an `address` is the service's Unix socket (the launcher's ServiceAddress, or a plain
# path in tests, which nothing checks), or the engine's port on 127.0.0.1.


class NotHarborsService(ConnectionError):
    """Something other than the service this launcher started holds its socket."""


def peer_of(sock: socket.socket) -> tuple[int, int]:
    """(pid, uid) of the process that listens on the other end, from the kernel."""
    pid, uid, _gid = struct.unpack("=iII", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                           struct.calcsize("=iII")))
    return pid, uid


@dataclass(frozen=True)
class ServiceAddress:
    """The service's socket and the child that serves it. Every connection is checked before
    a byte is sent, so the app key and a question reach that child only.

    The kernel names the process that last called listen(): this one, which made the socket
    and gave it to nobody but the child, until the child listens on it itself."""
    path: Path
    service: subprocess.Popen

    def __fspath__(self) -> str:
        return os.fspath(self.path)

    def check(self, sock: socket.socket) -> None:
        try:
            pid, uid = peer_of(sock)
        except (OSError, AttributeError, struct.error):
            raise NotHarborsService("cannot tell who answers on Harbor's socket") from None
        # First, because a child that ended and was waited for no longer owns its pid.
        if self.service.poll() is not None:
            raise ConnectionError("Harbor's service has stopped")
        if uid != os.getuid() or pid not in (os.getpid(), self.service.pid):
            raise NotHarborsService("another process answers on Harbor's socket")

class UnixConnection(http.client.HTTPConnection):
    """HTTP over a Unix socket."""

    def __init__(self, path, *, timeout: float):
        super().__init__("127.0.0.1", timeout=timeout)
        self._address = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(os.fspath(self._address))
            if isinstance(self._address, ServiceAddress):
                self._address.check(sock)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


def connection(address, *, timeout: float) -> http.client.HTTPConnection:
    if isinstance(address, int):
        return http.client.HTTPConnection("127.0.0.1", address, timeout=timeout)
    return UnixConnection(address, timeout=timeout)


def host_header(address) -> str:
    return f"127.0.0.1:{address}" if isinstance(address, int) else SOCKET_HOST


def parse_sse(lines: Iterable[bytes | str]) -> Iterator[dict]:
    """Events from an SSE byte stream. The service sends one `data:` line per event;
    multi-line data is joined as the SSE format says. Lines that are not JSON objects
    are skipped, never guessed at."""
    data: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        line = line.rstrip("\r\n")
        if not line:
            if data:
                event = _decode("\n".join(data))
                data = []
                if event is not None:
                    yield event
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            value = line[5:]
            data.append(value[1:] if value.startswith(" ") else value)
    if data:
        event = _decode("\n".join(data))
        if event is not None:
            yield event


def _decode(payload: str) -> dict | None:
    try:
        event = json.loads(payload)
    except ValueError:
        return None
    return event if isinstance(event, dict) and isinstance(event.get("type"), str) else None


@dataclass
class TurnState:
    """One Ask turn, as the events describe it. Pure: no I/O, so the terminal and the
    window share it and tests drive it with canned events."""
    answer: str = ""
    status: str = ""
    session_id: str | None = None
    error: str | None = None
    error_detail: str = ""
    finished: bool = False
    tools: list[str] = field(default_factory=list)

    def apply(self, event: dict) -> str | None:
        """Fold one event in; return what changed ('answer', 'status', 'error',
        'done') or None. Events after `done` are ignored."""
        if self.finished:
            return None
        kind = event.get("type")
        text = event.get("text")
        if kind in ("delta", "text"):
            if isinstance(text, str) and text:
                self.answer += text
                return "answer"
            return None
        if kind == "clear_answer":
            self.answer = ""
            return "answer"
        if kind == "session":
            if isinstance(event.get("id"), str):
                self.session_id = event["id"]
            return None
        if kind == "status" and isinstance(text, str):
            self.status = text
            return "status"
        if kind == "tool_call":
            name = event.get("name") if isinstance(event.get("name"), str) else "a tool"
            self.tools.append(name)
            self.status = f"Using {name}…"
            return "status"
        if kind == "confirm":
            # Approvals are not in this build: nothing is approved, and the service
            # times the request out on its own (confirm_timeout).
            self.status = "Harbor asked to confirm an action; confirming is not available on Linux yet."
            return "status"
        if kind == "error":
            message = event.get("message")
            self.error = message if isinstance(message, str) and message else "Something went wrong."
            detail = event.get("detail")
            self.error_detail = detail if isinstance(detail, str) else ""
            return "error"
        if kind == "done":
            self.finished = True
            return "done"
        return None

    def exit_code(self) -> int:
        if self.error is not None:
            return EXIT_ERROR
        if not self.finished:
            return EXIT_CUT_OFF
        return EXIT_ANSWER if self.answer.strip() else EXIT_EMPTY


class Client:
    """`address`: the launcher's `service_address`."""

    def __init__(self, address, app_key: str | None, *, timeout: float = READ_TIMEOUT):
        self.address = address
        self.app_key = app_key
        self.timeout = timeout

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {"Host": host_header(self.address)}
        if self.app_key:
            headers[APP_KEY_HEADER] = self.app_key
        headers.update(extra or {})
        return headers

    def request(self, method: str, path: str, body: object = None, *,
                timeout: float = 30) -> tuple[int, object]:
        """(status, decoded JSON or None) for one call to the service."""
        conn = connection(self.address, timeout=timeout)
        try:
            if body is None:
                conn.request(method, path, headers=self._headers({"Accept": "application/json"}))
            else:
                conn.request(method, path, json.dumps(body).encode("utf-8"),
                             self._headers({"Accept": "application/json", "Content-Type": "application/json"}))
            response = conn.getresponse()
            return response.status, _json_or_none(response.read())
        finally:
            conn.close()

    def ask(self, prompt: str, *, session_id: str | None = None,
            on_event: Callable[[TurnState, str | None, dict], None] | None = None,
            cancelled: Callable[[], bool] = lambda: False) -> TurnState:
        """Run one turn. Transport problems become an error on the returned state, so
        callers handle every outcome through TurnState."""
        state = TurnState()
        body = {"prompt": prompt, "debug": False}
        if session_id:
            body["session_id"] = session_id
        conn = connection(self.address, timeout=self.timeout)
        try:
            conn.request("POST", "/agent", json.dumps(body).encode("utf-8"),
                         self._headers({"Content-Type": "application/json", "Accept": "text/event-stream"}))
            response = conn.getresponse()
            if response.status != 200:
                text = response.read(400).decode("utf-8", "replace")
                state.error = f"The service answered HTTP {response.status}."
                state.error_detail = text
                if on_event:
                    on_event(state, "error", {"type": "error"})
                return state
            for event in parse_sse(iter(response.readline, b"")):
                change = state.apply(event)
                if on_event:
                    on_event(state, change, event)
                if state.finished or cancelled():
                    break
        except (OSError, http.client.HTTPException) as error:
            if state.error is None and not state.finished:
                # A cut connection is "ended early", not an error event from the service.
                state.status = f"Connection to the service ended: {error}"
        finally:
            conn.close()
        return state


def _json_or_none(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def get_json(address, path: str, *, timeout: float = 2.0) -> tuple[int, object]:
    """(status, decoded body or None) for a GET on the service or the engine."""
    conn = connection(address, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Host": host_header(address)})
        response = conn.getresponse()
        return response.status, _json_or_none(response.read(65536))
    finally:
        conn.close()
