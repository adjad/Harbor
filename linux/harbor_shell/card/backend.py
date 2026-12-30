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

from ..client import APP_KEY_HEADER, READ_TIMEOUT, connection, host_header, parse_sse

REQUEST_TIMEOUT = 15 * 60
"""Making a study guide or reading a course takes minutes before its answer starts. A service
that is not there answers at once, with 0."""
RECONNECT_SECONDS = 3
MAX_REPLY = 64 * 1024 * 1024
EVENTS_PATH = "/assistant/events"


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


class Api:
    def __init__(self, post: Callable[..., None]):
        self._post = post
        self.where: tuple[int | Path, str | None] | None = None

    def connect_to(self, address: "int | Path", app_key: str | None) -> None:
        self.where = (address, app_key)

    def disconnect(self) -> None:
        self.where = None

    def _open(self, timeout: float, where: tuple | None) -> tuple[http.client.HTTPConnection, dict]:
        if where is None:
            raise ConnectionError("the service is not running")
        address, key = where
        headers = {"Host": host_header(address)}
        if key:
            headers[APP_KEY_HEADER] = key
        return connection(address, timeout=timeout), headers

    def _send(self, conn, headers: dict, method: str, path: str, body: Any, *, raw: bool = False) -> http.client.HTTPResponse:
        data = None
        if method == "GET":
            if body:
                path += ("&" if "?" in path else "?") + urlencode(body, doseq=True)
            if not raw:
                headers.setdefault("Content-Type", "application/json")
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, data, headers)
        return conn.getresponse()

    def call(self, method: str, path: str, body: Any = None, *, raw: bool = False,
             timeout: float = REQUEST_TIMEOUT) -> tuple[int, Any]:
        """Waits for the answer: never on the main thread. (0, None) when none came."""
        return self._call(self.where, method, path, body, raw, timeout)

    def _call(self, where: tuple | None, method: str, path: str, body: Any, raw: bool,
              timeout: float = REQUEST_TIMEOUT) -> tuple[int, Any]:
        conn = None
        try:
            conn, headers = self._open(timeout, where)
            response = self._send(conn, headers, method, path, body, raw=raw)
            data = response.read(MAX_REPLY)
            return response.status, (data if raw else _decoded(data))
        except (OSError, http.client.HTTPException, ValueError):
            return 0, (b"" if raw else None)
        finally:
            if conn is not None:
                conn.close()

    def _later(self, method: str, path: str, body: Any, done: Callable | None, raw: bool = False) -> None:
        where = self.where       # as it is now: what was asked before a reset never reaches the service after it

        def work() -> None:
            status, answer = self._call(where, method, path, body, raw)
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

    def stream(self, path, body, event, done=None, method: str = "POST") -> Stream:
        handle, where = Stream(), self.where
        verb = method.upper()

        def tell(fn: Callable, *args: Any) -> None:
            # Checked on the main loop too: nothing arrives after cancel() has returned.
            self._post(lambda: None if handle.cancelled else fn(*args))

        def work() -> None:
            status, answer = self.follow(verb, path, body, lambda e: tell(event, e), handle, where=where)
            if done:
                tell(done, status, answer)
        threading.Thread(target=work, name="harbor-stream", daemon=True).start()
        return handle

    def follow(self, method: str, path: str, body: Any, event: Callable[[dict], Any], handle: Stream,
               opened: Callable[[], Any] = lambda: None, *, where: tuple | None) -> tuple[int, Any]:
        """Reads server-sent events until they end. Its status is that of the opened stream even
        when it broke off; 0 when nothing was received."""
        status, conn = 0, None
        try:
            conn, headers = self._open(READ_TIMEOUT, where)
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


class Closing(Exception):
    """Harbor is quitting, so nothing more is started."""


def _reset_marker() -> bool:
    """The service's mark that a reset has begun and is not over (launcher.finish_reset reads it)."""
    from .. import paths
    from ..launcher import RESET_MARKER

    try:
        return (paths.data_root() / RESET_MARKER).exists()
    except OSError:
        return False


VAULT_QUESTION = ("pending", "title", "text", "yes", "no")


def vault_question(question: Any) -> dict | None:
    """The launcher's question, with exactly its words, or None for anything else."""
    if (isinstance(question, dict) and set(question) == set(VAULT_QUESTION) and question["pending"] in ("on", "off")
            and all(isinstance(question[k], str) and question[k].strip() for k in VAULT_QUESTION)):
        return dict(question)
    return None


LOCK_NEEDS = ("passphrase", "recovery", "keyring")


def vault_locked(locked: Any) -> dict | None:
    """What a locked vault needs, from the launcher's error, or None for anything else: exactly
    {"needs": "passphrase" | "recovery" | "keyring", "recovery": bool, "passphrase_too": bool}.
    "recovery" when the recovery key may be offered; "passphrase_too", only with needs "recovery", when
    the password file's passphrase must go with the key."""
    if (isinstance(locked, dict) and set(locked) == {"needs", "recovery", "passphrase_too"}
            and locked["needs"] in LOCK_NEEDS and type(locked["recovery"]) is bool
            and type(locked["passphrase_too"]) is bool
            and (locked["needs"] == "recovery" or not locked["passphrase_too"])):
        return dict(locked)
    return None


def unlock_shape(unlock: Any) -> bool:
    """("passphrase", text) or ("recovery", key, passphrase or None), with something typed."""
    if not isinstance(unlock, tuple) or not unlock:
        return False
    typed = lambda value: isinstance(value, str) and bool(value.strip())  # noqa: E731
    if unlock[0] == "passphrase":
        return len(unlock) == 2 and typed(unlock[1])
    if unlock[0] == "recovery":
        return len(unlock) == 3 and typed(unlock[1]) and (unlock[2] is None or typed(unlock[2]))
    return False


def unlock_fits(unlock: tuple, locked: dict | None) -> bool:
    """The unlock is the kind the lock waits for: a passphrase for needs "passphrase"; a recovery key for
    needs "recovery", or for "passphrase" when the key is offered, which needs the password file's
    passphrase too (that file is locked). The passphrase goes with a key exactly when it is needed."""
    if not locked:
        return False
    needs = locked["needs"]
    if unlock[0] == "passphrase":
        return needs == "passphrase"
    if needs == "recovery":
        return (unlock[2] is not None) == locked["passphrase_too"]
    return needs == "passphrase" and locked["recovery"] and unlock[2] is not None


SCRUBBED = "Harbor could not open the vault."


def _plain(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def _without(text: str, typed: tuple) -> str:
    """Nothing the person typed to unlock the vault is said or kept, even if a launcher put it there: as
    typed, JSON-escaped, quoted with repr, in another case, or for a long value with its spaces, dashes
    and other marks taken out (as a recovery key is read). A backstop only: the launcher never echoes it."""
    if not typed or not text:
        return text
    folded, plain = text.casefold(), _plain(text)
    for value in typed:
        value = value.strip() if isinstance(value, str) else ""
        if not value:
            continue
        forms = {value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], repr(value)[1:-1]}
        if any(form.casefold() in folded for form in forms):
            return SCRUBBED
        if len(_plain(value)) >= 8 and _plain(value) in plain:
            return SCRUBBED
    return text


class Service:
    """Starts Harbor's service, watches it, and starts it again when asked.

    `start(say, agreed)` returns a launcher: `service_address`, `app_key`, `exited(wait)` and
    `stop()`. `say(line, part)` tells the person what is happening; `part` is how much of a download
    is done, 0 to 1. `agreed` is whether the person has said yes to downloading the model. Without
    that it raises an error with `download_gb` when the model is missing, and the state is then
    "down" with that size in `download_gb`.

    A vault change asked for in Settings waits for the person's yes at the next start: `start` then
    raises an error with `vault_question` (docs/linux/vault.md), and the state is "down" with it. Only
    Yes or Not now on the card answers, as
    `start(say, agreed, vault="yes" | "no", vault_pending="on" | "off")`; every other start
    passes nothing, so the question only comes back.

    The unlock hand-over, which the launcher keeps to: what was typed goes from the unlock box through
    Python calls only, to `start(..., unlock=)`, and from the launcher to the vault helper only on its
    stdin or an inherited pipe: never argv, the environment, a temporary file, vault.log or any log. The
    launcher's errors and `say` lines never carry it, nor the helper's command or arguments (no
    CalledProcessError text). The card still scrubs every line it shows or keeps, as a backstop.

    A locked vault raises an error with `vault_locked` (see `vault_locked`), and the state is "down"
    with it. Only the card's unlock box answers, as `start(say, agreed, unlock=...)` for that one start,
    with the person's yes or no again when the start that found the vault locked carried one (Harbor's
    password file is locked again for every run of the vault helper);
    what was typed is never kept in the state, an event, a log tail or a sentence."""

    def __init__(self, start: Callable[[Callable[..., None], bool], Any], post: Callable[..., None],
                 reset_due: Callable[[], bool] | None = None):
        self.api, self.events = Api(post), Events()
        self._reset_due = reset_due or _reset_marker
        self._start, self._post = start, post
        self._state = {"state": "starting", "detail": ""}
        self._wake = threading.Event()
        self._closing = False
        self._again: Callable[[str], Any] | None = None
        self._agreed = False
        self._vault: tuple[str, str] | None = None     # the answer, and the change it answers
        self._unlock: tuple | None = None               # for the next start only, then dropped
        # The person's own answer to the vault question, when the start it went with found the vault locked:
        # it goes again with the unlock, as Harbor's password file is locked again for every run of the helper.
        self._locked_answer: tuple[str, str] | None = None
        self._typed: tuple = ()                         # what the last start was given, to scrub, never said
        self._asking = threading.Lock()                 # restart's check and set, as one step
        self._listening: Stream | None = None
        self.launcher: Any = None
        self.log_tail = ""
        self.thread = threading.Thread(target=self._run, name="harbor-service", daemon=True)

    def state(self) -> dict:
        return dict(self._state)

    def begin(self) -> None:
        self.thread.start()

    def restart(self, done: Callable[[str], Any], *, download: bool = False, vault: str | None = None,
                question: dict | None = None, unlock: tuple | None = None) -> None:
        """`unlock` only from the card's unlock box, while the vault is locked: it goes with this one start
        and is then dropped, never retried. `download` and `vault` only when the person has just pressed a button that says so: `vault` is
        "yes" or "no" to `question`, the vault question as the card showed it, and goes with this one
        start only. An answer to any other question than the one Harbor is waiting on is refused."""
        if vault not in (None, "yes", "no"):
            raise ValueError(f"vault is yes or no, not {vault!r}")
        if unlock is not None and (vault is not None or not unlock_shape(unlock)):
            raise ValueError("unlock is (\"passphrase\", text) or (\"recovery\", key, passphrase or None), alone")
        with self._asking:
            refused = self._restart(done, download, vault, question, unlock)
        if refused:
            done(refused)       # outside the lock: `done` may ask again

    def _restart(self, done: Callable[[str], Any], download: bool, vault: str | None, question: dict | None,
                 unlock: tuple | None) -> str:
        """"" once the start is asked for, else why not. Under `_asking`."""
        if self._again is not None or self._state["state"] == "starting":
            return "Harbor is already starting."
        waiting = self._state.get("vault_question")
        if vault is not None and not waiting:
            return "There is no vault question to answer."
        if vault is not None and question != waiting:
            return "The vault question changed. Look at it again before you answer."
        locked = self._state.get("vault_locked")
        if unlock is not None and (locked or {}).get("needs") not in ("passphrase", "recovery"):
            return "Harbor's vault isn't waiting to be unlocked."
        if unlock is not None and not unlock_fits(unlock, locked):
            return "That isn't what Harbor's vault is waiting for. Look at it again."
        self._agreed = download
        self._vault = (vault, waiting["pending"]) if vault is not None else None
        self._unlock = unlock
        self._again = done
        self._wake.set()
        return ""

    def close(self, timeout: float = 15) -> None:
        self._closing = True
        self._typed, self._locked_answer = (), None
        self._wake.set()
        if self._listening:
            self._listening.cancel()
        if self.thread.is_alive():
            self.thread.join(1)
            if self.thread.is_alive() and self.launcher is not None:
                self.launcher.stop()
            self.thread.join(timeout)

    # ---- on the service thread

    def _tell(self, state: str, detail: str = "", **more: Any) -> None:
        def change() -> None:
            self._state = {"state": state, "detail": detail, **more}
            self.events.emit({"type": "service", **self._state})
        self._post(change)

    def _run(self) -> None:
        while not self._closing:
            # Taken before the start: a restart asked once the card has heard "ready", even before this
            # thread got back here, is a new start, never told the answer to this one.
            # With what that restart asked for, in one step: a second restart can't swap its unlock in.
            with self._asking:
                again, self._again = self._again, None
                job = (self._agreed, self._vault, self._unlock)
                if job[2] and not job[1]:
                    job = (job[0], self._locked_answer, job[2])     # the answer this unlock is for, if any
                self._agreed, self._vault, self._unlock, self._locked_answer = False, None, None, None
            problem = self._once(*job)
            job = None
            if again:
                self._post(again, problem)
            if not problem:
                self._watch()
            # Nothing of that start can be said any more, but by a `say` it kept, which scrubs on its own.
            self._typed = ()
            while self._again is None and not self._closing:
                self._wake.wait()
                self._wake.clear()
            self._stop()

    def _once(self, agreed: bool = False, vault: tuple | None = None, unlock: tuple | None = None) -> str:
        """"" when the service is up, else why not."""
        self._tell("starting")
        last = [("", None)]
        # Kept, privately, until the next start: a line said late, or when this run of the service ends,
        # is scrubbed against it too.
        typed = self._typed = tuple(unlock[1:]) if unlock else ()

        def say(line: str, part: float | None = None) -> None:
            if self._closing:
                raise Closing       # a download stops here, and goes on from there next time
            line = _without(line, typed)
            if (line, part) != last[0]:
                last[0] = (line, part)
                self._tell("starting", line, **({} if part is None else {"download": part}))

        begun = False
        if self._reset_due():
            # Before the launcher, which deletes the marker once the reset is over: if Harbor ends between the
            # two, the card would keep its own files for good.
            self._forget(None)
            if self._closing:
                return "Harbor is closing."
            begun = True
        try:
            # Only an answer is passed on, so a launcher that has no vault question keeps working.
            # The launcher checks the change again against the one that is waiting when it acts.
            # The same for an unlock: one typed for this start alone, with the answer it unlocks for, if any.
            more = {**({"vault": vault[0], "vault_pending": vault[1]} if vault else {}),
                    **({"unlock": unlock} if unlock else {})}
            self.launcher = self._start(say, agreed, **more)
            more = {}
        except Closing:
            return "Harbor is closing."
        except Exception as error:  # noqa: BLE001 - said on the card, not lost on a thread
            tail, size = getattr(error, "tail", None), getattr(error, "download_gb", None)
            question = vault_question(getattr(error, "vault_question", None))
            locked = vault_locked(getattr(error, "vault_locked", None))
            self._locked_answer = vault if locked and locked["needs"] in ("passphrase", "recovery") else None
            self.log_tail = _without(tail() if callable(tail) else "", typed)
            problem = _without(str(error) if size or question or locked else f"Harbor could not start: {error}",
                               typed)
            self._tell("down", problem, **({"download_gb": size} if size else {}),
                       **({"vault_question": question} if question else {}),
                       **({"vault_locked": locked} if locked else {}))
            return problem
        finally:
            unlock = more = None
        self._locked_answer = None
        if self._closing:
            return ""
        left = getattr(self.launcher, "reset_problems", None)
        if left is not None:
            self._forget(list(left), forgotten=begun)
            if self._closing:
                return ""
        self.api.connect_to(self.launcher.service_address, self.launcher.app_key)
        self._tell("ready")
        self._listening = handle = Stream()
        threading.Thread(target=self._listen, args=(handle,), name="harbor-events", daemon=True).start()
        return ""

    def _forget(self, left: list[str] | None, forgotten: bool = False) -> None:
        """Waits until the card has heard about the reset: `left` None when it has begun, else what it
        could not delete once it is over; `forgotten` when the card was told at the beginning of this start.
        Until then nothing can reach the new service, so nothing old can be saved there again."""
        heard = threading.Event()

        def tell() -> None:
            try:
                self.events.emit({"type": "was_reset", "left": left, "forgotten": forgotten})
            finally:
                heard.set()

        self._post(tell)
        while not heard.wait(0.05) and not self._closing:
            pass

    def _watch(self) -> None:
        while not self._closing and self._again is None:
            exited = self.launcher.exited()
            if exited is not None:
                self.log_tail = _without(exited.tail(), self._typed)
                self._stop()        # the other child too, so the model's memory is freed
                self._tell("down", _without(f"{exited}.", self._typed))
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
            self.api.follow("GET", EVENTS_PATH, None, emit, handle, lambda: emit({"type": "connected"}),
                            where=self.api.where)
            for _ in range(RECONNECT_SECONDS * 10):
                if handle.cancelled:
                    return
                threading.Event().wait(0.1)
