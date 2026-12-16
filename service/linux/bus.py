"""D-Bus for the Linux service: blocking calls with a time limit, from worker threads.

`connect()` opens one connection for one piece of work, so threads share nothing.
`subscribe()` keeps one open on a thread of its own and hands each signal on. Values
come back plain: a variant is replaced by what it holds, following the message's own
signature (a struct whose first member is a string looks just like jeepney's variants).
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import quote

log = logging.getLogger(__name__)

DBUS = "org.freedesktop.DBus"
PROPERTIES = "org.freedesktop.DBus.Properties"
PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"


class BusError(Exception):
    """A call that failed: the D-Bus error name (or "") and a sentence."""

    def __init__(self, name: str, message: str = ""):
        super().__init__(message or name)
        self.name = name
        self.message = message or name


# -- signatures --------------------------------------------------------------------

def _next_type(sig: str, at: int) -> int:
    """Where the single complete type starting at `at` ends."""
    c = sig[at]
    if c == "a":
        return _next_type(sig, at + 1)
    if c in "({":
        close = ")" if c == "(" else "}"
        at += 1
        while sig[at] != close:
            at = _next_type(sig, at)
        return at + 1
    return at + 1


def _types(sig: str) -> list[str]:
    out, at = [], 0
    while at < len(sig):
        end = _next_type(sig, at)
        out.append(sig[at:end])
        at = end
    return out


def plain(sig: str, value):
    """`value` of the one complete type `sig` with every variant replaced by its contents."""
    if sig == "v":
        inner, held = value
        return plain(inner, held)
    if sig.startswith("a{"):
        key, val = _types(sig[2:-1])
        return {plain(key, k): plain(val, v) for k, v in dict(value).items()}
    if sig == "ay":
        return bytes(value)
    if sig.startswith("a"):
        return [plain(sig[1:], item) for item in value]
    if sig.startswith("("):
        return tuple(plain(t, item) for t, item in zip(_types(sig[1:-1]), value))
    return value


def plain_body(sig: str, body) -> tuple:
    return tuple(plain(t, item) for t, item in zip(_types(sig or ""), body))


# -- the connection ----------------------------------------------------------------

def address(which: str, environ=None) -> str:
    env = os.environ if environ is None else environ
    if which == "system":
        return env.get("DBUS_SYSTEM_BUS_ADDRESS") or "unix:path=/run/dbus/system_bus_socket"
    if env.get("DBUS_SESSION_BUS_ADDRESS"):
        return env["DBUS_SESSION_BUS_ADDRESS"]
    runtime = env.get("XDG_RUNTIME_DIR", "")
    if runtime and os.path.exists(os.path.join(runtime, "bus")):
        return "unix:path=" + quote(os.path.join(runtime, "bus"), safe="/-_.")
    raise BusError("", "this session has no D-Bus session bus")


class Bus:
    """One open connection. Tests replace this with FakeBus (tests/linux/desktop/fakes.py)."""

    def __init__(self, conn):
        self._conn = conn

    @property
    def unique_name(self) -> str:
        return self._conn.unique_name

    def call(self, dest: str, path: str, interface: str, method: str, sig: str = "",
             args: tuple = (), timeout: float = 5.0) -> tuple:
        """The reply's values, or BusError."""
        from jeepney import DBusAddress, HeaderFields, MessageType, new_method_call
        msg = new_method_call(DBusAddress(path, bus_name=dest, interface=interface),
                              method, sig or None, tuple(args))
        try:
            reply = self._conn.send_and_get_reply(msg, timeout=timeout)
        except TimeoutError:
            raise BusError("org.freedesktop.DBus.Error.NoReply",
                           f"{dest} did not answer within {timeout:g} seconds") from None
        except (OSError, EOFError) as exc:
            raise BusError("", f"the D-Bus connection failed: {exc}") from None
        body = plain_body(reply.header.fields.get(HeaderFields.signature, ""), reply.body)
        if reply.header.message_type == MessageType.error:
            name = reply.header.fields.get(HeaderFields.error_name, "")
            raise BusError(name, str(body[0]) if body else name)
        return body

    def get(self, dest: str, path: str, interface: str, prop: str, timeout: float = 5.0):
        return self.call(dest, path, PROPERTIES, "Get", "ss", (interface, prop), timeout)[0]

    def get_all(self, dest: str, path: str, interface: str, timeout: float = 5.0) -> dict:
        return self.call(dest, path, PROPERTIES, "GetAll", "s", (interface,), timeout)[0]

    def set(self, dest: str, path: str, interface: str, prop: str, sig: str, value,
            timeout: float = 5.0) -> None:
        self.call(dest, path, PROPERTIES, "Set", "ssv", (interface, prop, (sig, value)), timeout)

    def names(self) -> list[str]:
        return list(self.call(DBUS, "/org/freedesktop/DBus", DBUS, "ListNames")[0])

    def owner(self, name: str) -> str:
        """The unique name (":1.42") of the program that holds `name` now, or BusError."""
        return str(self.call(DBUS, "/org/freedesktop/DBus", DBUS, "GetNameOwner", "s", (name,))[0])

    def has(self, name: str, *, activatable: bool = False) -> bool:
        """The name is owned now, or with `activatable` could be started by a call to it."""
        if self.call(DBUS, "/org/freedesktop/DBus", DBUS, "NameHasOwner", "s", (name,))[0]:
            return True
        return activatable and name in self.call(
            DBUS, "/org/freedesktop/DBus", DBUS, "ListActivatableNames")[0]

    @contextlib.contextmanager
    def incoming(self, *, path: str, member: str, interface: str, sender: str,
                 kind: str = "signal"):
        """Yields wait(timeout) -> (sender, values) for messages of this shape sent from now
        on by `sender`, a unique name from owner(): a signal, or a `method_call` made to this
        connection. Anyone on the bus can send either, so the sender is always checked.
        None when time runs out."""
        from jeepney import HeaderFields, MatchRule, new_method_return
        from jeepney.bus_messages import message_bus
        if not sender.startswith(":"):
            raise ValueError("incoming() needs the sender's unique name")
        rule = MatchRule(type=kind, path=path, member=member, interface=interface, sender=sender)
        if kind == "signal":
            self._conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=5)
        with self._conn.filter(rule, bufsize=64) as queue:
            def wait(timeout: float):
                try:
                    msg = self._conn.recv_until_filtered(queue, timeout=timeout)
                except TimeoutError:
                    return None
                except (OSError, EOFError) as exc:
                    raise BusError("", f"the D-Bus connection failed: {exc}") from None
                if kind == "method_call":
                    with contextlib.suppress(OSError):
                        self._conn.send(new_method_return(msg))
                fields = msg.header.fields
                return (fields.get(HeaderFields.sender, ""),
                        plain_body(fields.get(HeaderFields.signature, ""), msg.body))
            yield wait

    # The portal looks at the process that asks, and the running service can't be looked at.
    # So these three are asked by a program of their own (service/linux/portal_child.py).

    def portal(self, interface: str, method: str, sig: str, args: tuple, options: dict,
               timeout: float) -> tuple[int, dict]:
        """One portal request whose last argument is its options: (response, results), where
        response 0 is done, 1 cancelled by the person and 2 ended some other way. TimeoutError
        when nobody answered in time (the request is then closed)."""
        response, results = self._ask_portal(
            {"ask": "request", "interface": interface, "method": method, "sig": sig,
             "args": args, "options": options, "timeout": timeout}, timeout + 30)
        return response, results

    def portal_call(self, interface: str, methods: tuple[str, ...], sig: str = "", args: tuple = (),
                    timeout: float = 5.0):
        """The first value answered by the first of `methods` this portal has."""
        return self._ask_portal({"ask": "call", "interface": interface, "methods": methods, "sig": sig,
                                 "args": args, "timeout": timeout}, timeout * len(methods) + 10)

    def portal_get(self, interface: str, prop: str, timeout: float = 5.0):
        return self._ask_portal({"ask": "get", "interface": interface, "prop": prop,
                                 "timeout": timeout}, timeout + 10)

    def _ask_portal(self, question: dict, limit: float):
        return _portal_value(_portal_child(question, limit))

    def _portal_request(self, interface: str, method: str, sig: str, args: tuple, options: dict,
                        timeout: float) -> tuple[int, dict]:
        token = "harbor" + secrets.token_hex(8)
        sender = self.unique_name.lstrip(":").replace(".", "_")
        path = f"{PORTAL_PATH}/request/{sender}/{token}"
        request = "org.freedesktop.portal.Request"
        options = {**options, "handle_token": ("s", token)}
        with self.incoming(path=path, member="Response", interface=request,
                           sender=self.owner(PORTAL)) as wait:
            self.call(PORTAL, PORTAL_PATH, interface, method, sig + "a{sv}", (*args, options), 20)
            answer = wait(timeout)
            if answer is None:
                with contextlib.suppress(BusError):
                    self.call(PORTAL, path, request, "Close")
                raise TimeoutError("nobody answered the desktop's dialog")
            _, (response, results) = answer
            return int(response), results


# The sign-in and the first message (Hello) each have this long. jeepney waits for Hello forever.
AUTH_SECONDS = 2.0
HELLO_SECONDS = 5.0


def _open(where: str, on_socket=None):
    """A connection to the bus at `where`, signed in and named. `on_socket(sock)` is told the
    socket before Hello is sent, so another thread can shut it down to stop the wait."""
    from jeepney.bus import get_bus
    from jeepney.bus_messages import message_bus
    from jeepney.io.blocking import DBusConnection, DBusConnectionBase, Proxy, prep_socket
    from jeepney.io.common import MessageFilters
    from jeepney.wrappers import unwrap_msg

    class Connection(DBusConnection):
        def __init__(self, sock):        # DBusConnection's own, but with a limit on Hello
            DBusConnectionBase.__init__(self, sock, False)
            self._filters = MessageFilters()
            self.bus_proxy = Proxy(message_bus, self)
            if on_socket is not None:
                on_socket(sock)
            reply = self.send_and_get_reply(message_bus.Hello(), timeout=HELLO_SECONDS)
            self.unique_name = unwrap_msg(reply)[0]

    sock = prep_socket(get_bus(where), False, timeout=AUTH_SECONDS)
    try:
        return Connection(sock)
    except BaseException:
        sock.close()
        raise


@contextlib.contextmanager
def connect(which: str = "session", *, on_socket=None):
    """`with connect("system") as bus:`. BusError when there is no such bus. The error's
    __context__ is what really went wrong, which foundation's lock check reads: ImportError,
    FileNotFoundError or ConnectionRefusedError when there is no bus, TimeoutError when one
    doesn't answer, None when no address is set (tests/linux/desktop/test_bus_errors.py)."""
    try:
        import jeepney.io.blocking  # noqa: F401
    except ImportError:
        raise BusError("", "this build has no D-Bus library") from None
    try:
        conn = _open(address(which), on_socket)
    except BusError:
        raise
    except Exception as exc:  # noqa: BLE001 - refused, unreadable socket, failed sign-in, no Hello
        raise BusError("", f"the {which} D-Bus is not reachable: {str(exc) or type(exc).__name__}") from None
    try:
        yield Bus(conn)
    finally:
        with contextlib.suppress(OSError):
            conn.close()


def has_name(name: str, which: str = "session", *, activatable: bool = False) -> bool:
    """For probes: False also when there is no bus."""
    try:
        with connect(which) as bus:
            return bus.has(name, activatable=activatable)
    except BusError:
        return False


def portal_version(interface: str) -> int:
    """The portal's version of `interface`, or 0 when this desktop doesn't offer it."""
    try:
        with connect() as bus:
            return int(bus.portal_get(interface, "version", timeout=3.0))
    except (BusError, TypeError, ValueError):
        return 0


_PORTAL_CHILD = Path(__file__).parent / "portal_child.py"
# What the portal's program needs to find this session, and nothing else the service holds.
_PORTAL_ENV = ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "HOME", "PATH", "LANG", "LC_ALL")


def _portal_child(question: dict, limit: float) -> dict:
    env = {name: os.environ[name] for name in _PORTAL_ENV if name in os.environ}
    try:
        done = subprocess.run([sys.executable, "-I", str(_PORTAL_CHILD)], input=json.dumps(question),
                              capture_output=True, text=True, timeout=limit, env=env)
        answer = json.loads(done.stdout) if done.returncode == 0 else None
    except subprocess.TimeoutExpired:
        raise BusError("org.freedesktop.DBus.Error.NoReply", "the desktop's portal did not answer") from None
    except (OSError, ValueError, TypeError) as exc:      # never the question: it may hold a letter
        raise BusError("", f"Harbor couldn't ask the desktop's portal ({type(exc).__name__})") from None
    if not isinstance(answer, dict):
        raise BusError("", "Harbor couldn't ask the desktop's portal")
    return answer


def _portal_value(answer: dict):
    if answer.get("late"):
        raise TimeoutError("nobody answered the desktop's dialog")
    if "error" in answer:
        raise BusError(str(answer.get("name", "")), str(answer["error"]))
    return answer.get("value")


def answer_portal(question: dict, bus: Bus | None = None) -> dict:
    """The portal's program: one question answered on its own connection (tests give `bus`)."""
    try:
        with connect() if bus is None else contextlib.nullcontext(bus) as on:
            return {"value": _answer_portal(on, question)}
    except TimeoutError:
        return {"late": True}
    except BusError as exc:
        return {"error": exc.message, "name": exc.name}


def _answer_portal(bus: Bus, q: dict):
    if q["ask"] == "get":
        return bus.get(PORTAL, PORTAL_PATH, q["interface"], q["prop"], q["timeout"])
    if q["ask"] == "request":
        options = {name: (sig, value) for name, (sig, value) in q["options"].items()}
        return bus._portal_request(q["interface"], q["method"], q["sig"], tuple(q["args"]),
                                   options, q["timeout"])
    failed = BusError("", "no method was named")
    for method in q["methods"]:
        try:
            return bus.call(PORTAL, PORTAL_PATH, q["interface"], method, q["sig"], tuple(q["args"]),
                            q["timeout"])[0]
        except BusError as exc:
            failed = exc
    raise failed


# Between tries to reach a bus that went away (a user session that restarted).
_RETRY_SECONDS = 15.0


def subscribe(which: str, rule: dict, callback):
    """Call `callback(sender, path, member, values)` for each signal matching `rule`, the
    MatchRule fields as a dict (interface, member, path, sender...). It runs on this
    subscription's own thread and may take its time; an exception it raises is logged.
    It must not write files itself: hand that to the service's own work, which shutdown waits for.
    Returns unsubscribe(). A bus that is missing or goes away is tried again later, and
    signals sent meanwhile are lost: read the state once when you need it to be right."""
    from jeepney import HeaderFields, MatchRule
    from jeepney.bus_messages import message_bus
    stopped = threading.Event()
    lock = threading.Lock()
    held: list = []

    def listen():
        match = MatchRule(type="signal", **rule)
        while not stopped.is_set():
            def hold(sock):
                with lock:
                    if stopped.is_set():
                        sock.shutdown(socket.SHUT_RDWR)
                    held[:] = [sock]
            try:
                with connect(which, on_socket=hold) as bus:
                    conn = bus._conn
                    if stopped.is_set():
                        return
                    conn.send_and_get_reply(message_bus.AddMatch(match), timeout=5)
                    while not stopped.is_set():
                        msg = conn.receive()
                        if not match.matches(msg):
                            continue
                        fields = msg.header.fields
                        try:
                            callback(fields.get(HeaderFields.sender, ""),
                                     fields.get(HeaderFields.path, ""),
                                     fields.get(HeaderFields.member, ""),
                                     plain_body(fields.get(HeaderFields.signature, ""), msg.body))
                        except Exception:  # noqa: BLE001 - one bad handler must not end the feed
                            log.exception("D-Bus signal handler failed")
            except (BusError, OSError, EOFError):
                pass
            finally:
                with lock:
                    held.clear()
            stopped.wait(_RETRY_SECONDS)

    threading.Thread(target=listen, name="harbor-dbus-signals", daemon=True).start()

    def unsubscribe():
        stopped.set()
        with lock:
            for sock in held:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)      # wakes a blocked receive(), Hello's too
    return unsubscribe
