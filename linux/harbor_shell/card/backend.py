"""The service, as pages see it: requests, streams and hub events, off the main thread.

One thread starts the launcher and lives as long as the card, because its children are tied to
that thread (launcher.py). `post(fn)` runs a function on the main loop. No GTK here."""
from __future__ import annotations

import http.client
import json
import socket
import sys
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

from ..client import APP_KEY_HEADER, READ_TIMEOUT, parse_sse

REQUEST_TIMEOUT = 15 * 60
"""Making a study guide or reading a course takes minutes before its answer starts. A service
that is not there answers at once, with 0."""
RECONNECT_SECONDS = 3
MAX_REPLY = 64 * 1024 * 1024
EVENTS_PATH = "/assistant/events"
SOCKET_HOST = "127.0.0.1:8765"
"""The Host header over the service's socket, which has no port of its own."""


def _report(what: str, error: BaseException) -> None:
    """A handler's own mistake. Its type only: the message could quote what it was handling."""
    print(f"harbor: {what} failed: {type(error).__name__}", file=sys.stderr, flush=True)


class Events:
    """Hub events by their `type`. Runs on the main loop."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Callable[[dict], Any]]] = defaultdict(list)

    def on(self, kind: str, handler: Callable[[dict], Any]) -> Callable[[], None]:
        self._handlers[kind].append(handler)

        def stop() -> None:
            if handler in self._handlers[kind]:
                self._handlers[kind].remove(handler)
        return stop

    def emit(self, event: dict) -> None:
        for handler in [*self._handlers.get(event.get("type", ""), ()), *self._handlers.get("*", ())]:
            try:
                handler(event)
            except Exception as error:  # noqa: BLE001 - one page must not silence the others
                _report(f"a handler for {event.get('type')}", error)


class Stream:
    def __init__(self) -> None:
        self.cancelled = False
        self._conn: http.client.HTTPConnection | None = None
        self._lock = threading.Lock()

    def opened(self, conn: http.client.HTTPConnection) -> bool:
        with self._lock:
            self._conn = conn
            return not self.cancelled

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            sock = self._conn.sock if self._conn else None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)     # wakes the thread that is reading
            except OSError:
                pass


def _by_socket(conn: http.client.HTTPConnection, path: Path) -> None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(conn.timeout)
        sock.connect(str(path))
    except BaseException:
        sock.close()
        raise
    conn.sock = sock


class Api:
    def __init__(self, post: Callable[..., None]):
        self._post = post
        self._address: tuple[int | Path, str | None] | None = None

    def connect_to(self, address: "int | Path", app_key: str | None) -> None:
        self._address = (address, app_key)

    def disconnect(self) -> None:
        self._address = None

    def _open(self, timeout: float) -> tuple[http.client.HTTPConnection, dict]:
        """The one place that knows how the service is reached."""
        if self._address is None:
            raise ConnectionError("the service is not running")
        address, key = self._address
        port = address if isinstance(address, int) else None
        headers = {"Host": f"127.0.0.1:{port}" if port else SOCKET_HOST}
        if key:
            headers[APP_KEY_HEADER] = key
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        if port is None:
            conn.connect = lambda: _by_socket(conn, address)
        return conn, headers

    def _send(self, conn, headers: dict, method: str, path: str, body: Any) -> http.client.HTTPResponse:
        data = None
        if method == "GET":
            if body:
                path += ("&" if "?" in path else "?") + urlencode(body, doseq=True)
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, data, headers)
        return conn.getresponse()

    def call(self, method: str, path: str, body: Any = None, *, raw: bool = False,
             timeout: float = REQUEST_TIMEOUT) -> tuple[int, Any]:
        """Waits for the answer: never on the main thread. (0, None) when none came."""
        conn = None
        try:
            conn, headers = self._open(timeout)
            response = self._send(conn, headers, method, path, body)
            data = response.read(MAX_REPLY)
            return response.status, (data if raw else _decoded(data))
        except (OSError, http.client.HTTPException, ValueError):
            return 0, (b"" if raw else None)
        finally:
            if conn is not None:
                conn.close()

    def _later(self, method: str, path: str, body: Any, done: Callable | None, raw: bool = False) -> None:
        def work() -> None:
            status, answer = self.call(method, path, body, raw=raw)
            if done:
                self._post(done, status, answer)
        threading.Thread(target=work, name="harbor-request", daemon=True).start()

    def get(self, path, body=None, done=None):
        self._later("GET", path, body, done)

    def post(self, path, body=None, done=None):
        self._later("POST", path, body, done)

    def put(self, path, body=None, done=None):
        self._later("PUT", path, body, done)

    def patch(self, path, body=None, done=None):
        self._later("PATCH", path, body, done)

    def delete(self, path, body=None, done=None):
        self._later("DELETE", path, body, done)

    def data(self, path, done):
        self._later("GET", path, None, done, raw=True)

    def stream(self, path, body, event, done=None) -> Stream:
        handle = Stream()

        def tell(fn: Callable, *args: Any) -> None:
            # Checked on the main loop too: nothing arrives after cancel() has returned.
            self._post(lambda: None if handle.cancelled else fn(*args))

        def work() -> None:
            status, answer = self.follow("POST", path, body, lambda e: tell(event, e), handle)
            if done:
                tell(done, status, answer)
        threading.Thread(target=work, name="harbor-stream", daemon=True).start()
        return handle

    def follow(self, method: str, path: str, body: Any, event: Callable[[dict], Any], handle: Stream,
               opened: Callable[[], Any] = lambda: None) -> tuple[int, Any]:
        """Reads server-sent events until they end. Its status is that of the opened stream even
        when it broke off; 0 when nothing was received."""
        status, conn = 0, None
        try:
            conn, headers = self._open(READ_TIMEOUT)
            if not handle.opened(conn):
                return 0, None
            headers["Accept"] = "text/event-stream"
            response = self._send(conn, headers, method, path, body)
            status = response.status
            if status != 200:
                return status, _decoded(response.read(MAX_REPLY))
            if handle.cancelled:
                return status, None
            opened()
            for item in parse_sse(iter(response.readline, b"")):
                if handle.cancelled:
                    break
                event(item)
        except (OSError, http.client.HTTPException, ValueError, AttributeError):
            pass        # AttributeError: http.client, when the socket is closed under it
        finally:
            if conn is not None:
                conn.close()
        return status, None


def _decoded(data: bytes) -> Any:
    try:
        return json.loads(data) if data else None
    except ValueError:
        return None


class Service:
    """Starts Harbor's service, watches it, and starts it again when asked.

    `start(say)` returns a launcher: `service_port`, `app_key`, `exited(wait)` and `stop()`."""

    def __init__(self, start: Callable[[Callable[[str], None]], Any], post: Callable[..., None]):
        self.api, self.events = Api(post), Events()
        self._start, self._post = start, post
        self._state = {"state": "starting", "detail": ""}
        self._wake = threading.Event()
        self._closing = False
        self._again: Callable[[str], Any] | None = None
        self._listening: Stream | None = None
        self.launcher: Any = None
        self.log_tail = ""
        self.thread = threading.Thread(target=self._run, name="harbor-service", daemon=True)

    def state(self) -> dict:
        return dict(self._state)

    def begin(self) -> None:
        self.thread.start()

    def restart(self, done: Callable[[str], Any]) -> None:
        if self._again is not None or self._state["state"] == "starting":
            done("Harbor is already starting.")
            return
        self._again = done
        self._wake.set()

    def close(self, timeout: float = 15) -> None:
        self._closing = True
        self._wake.set()
        if self._listening:
            self._listening.cancel()
        if self.thread.is_alive():
            self.thread.join(1)
            if self.thread.is_alive() and self.launcher is not None:
                self.launcher.stop()
            self.thread.join(timeout)

    # ---- on the service thread

    def _tell(self, state: str, detail: str = "") -> None:
        def change() -> None:
            self._state = {"state": state, "detail": detail}
            self.events.emit({"type": "service", **self._state})
        self._post(change)

    def _run(self) -> None:
        while not self._closing:
            problem = self._once()
            again, self._again = self._again, None
            if again:
                self._post(again, problem)
            if not problem:
                self._watch()
            else:
                self._tell("down", problem)
            while self._again is None and not self._closing:
                self._wake.wait()
                self._wake.clear()
            self._stop()

    def _once(self) -> str:
        """"" when the service is up, else why not."""
        self._tell("starting")
        try:
            self.launcher = self._start(lambda line: self._tell("starting", line))
        except Exception as error:  # noqa: BLE001 - said on the card, not lost on a thread
            tail = getattr(error, "tail", None)
            self.log_tail = tail() if callable(tail) else ""
            return f"Harbor could not start: {error}"
        if self._closing:
            return ""
        address = getattr(self.launcher, "service_address", None) or self.launcher.service_port
        self.api.connect_to(address, self.launcher.app_key)
        self._tell("ready")
        left = getattr(self.launcher, "reset_problems", None)
        if left is not None:
            self._post(self.events.emit, {"type": "was_reset", "left": list(left)})
        self._listening = handle = Stream()
        threading.Thread(target=self._listen, args=(handle,), name="harbor-events", daemon=True).start()
        return ""

    def _watch(self) -> None:
        while not self._closing and self._again is None:
            exited = self.launcher.exited()
            if exited is not None:
                self.log_tail = exited.tail()
                self._stop()        # the other child too, so the model's memory is freed
                self._tell("down", f"{exited}.")
                return
            self._wake.wait(1)
            self._wake.clear()

    def _stop(self) -> None:
        self.api.disconnect()
        if self._listening:
            self._listening.cancel()
            self._listening = None
        launcher, self.launcher = self.launcher, None
        if launcher is not None:
            launcher.stop()

    def _listen(self, handle: Stream) -> None:
        """Hub events, for as long as this run of the service lasts. "connected" follows each
        connection: what was sent while there was none is not sent again."""
        def emit(event: dict) -> None:
            self._post(lambda: None if handle.cancelled else self.events.emit(event))

        while not handle.cancelled:
            self.api.follow("GET", EVENTS_PATH, None, emit, handle, lambda: emit({"type": "connected"}))
            for _ in range(RECONNECT_SECONDS * 10):
                if handle.cancelled:
                    return
                threading.Event().wait(0.1)
