"""D-Bus for the Linux service: blocking calls with a time limit, from worker threads.

`connect()` opens one connection for one piece of work, so threads share nothing.
`subscribe()` keeps one open on a thread of its own and hands each signal on. Values
come back plain: a variant is replaced by what it holds, following the message's own
signature (a struct whose first member is a string looks just like jeepney's variants).
"""
from __future__ import annotations

import contextlib
import logging
import os
import secrets
import socket
import threading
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

    def has(self, name: str, *, activatable: bool = False) -> bool:
        """The name is owned now, or with `activatable` could be started by a call to it."""
        if self.call(DBUS, "/org/freedesktop/DBus", DBUS, "NameHasOwner", "s", (name,))[0]:
            return True
        return activatable and name in self.call(
            DBUS, "/org/freedesktop/DBus", DBUS, "ListActivatableNames")[0]

    @contextlib.contextmanager
    def incoming(self, *, path: str, member: str, interface: str, kind: str = "signal"):
        """Yields wait(timeout) -> (sender, values) for messages of this shape sent from now
        on: a signal, or a `method_call` made to this connection. None when time runs out."""
        from jeepney import HeaderFields, MatchRule, new_method_return
        from jeepney.bus_messages import message_bus
        rule = MatchRule(type=kind, path=path, member=member, interface=interface)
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

    def portal(self, interface: str, method: str, sig: str, args: tuple, options: dict,
               timeout: float) -> tuple[int, dict]:
        """One portal request whose last argument is its options: (response, results), where
        response 0 is done, 1 cancelled by the person and 2 ended some other way. TimeoutError
        when nobody answered in time (the request is then closed)."""
        token = "harbor" + secrets.token_hex(8)
        sender = self.unique_name.lstrip(":").replace(".", "_")
        path = f"{PORTAL_PATH}/request/{sender}/{token}"
        request = "org.freedesktop.portal.Request"
        options = {**options, "handle_token": ("s", token)}
        with self.incoming(path=path, member="Response", interface=request) as wait:
            self.call(PORTAL, PORTAL_PATH, interface, method, sig + "a{sv}", (*args, options), 20)
            answer = wait(timeout)
            if answer is None:
                with contextlib.suppress(BusError):
                    self.call(PORTAL, path, request, "Close")
                raise TimeoutError("nobody answered the desktop's dialog")
            _, (response, results) = answer
            return int(response), results


@contextlib.contextmanager
def connect(which: str = "session"):
    """`with connect("system") as bus:`. BusError when there is no such bus."""
    try:
        from jeepney.io.blocking import open_dbus_connection
    except ImportError:
        raise BusError("", "this build has no D-Bus library") from None
    try:
        conn = open_dbus_connection(bus=address(which))
    except BusError:
        raise
    except Exception as exc:  # noqa: BLE001 - refused, unreadable socket, failed sign-in
        raise BusError("", f"the {which} D-Bus is not reachable: {exc}") from None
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
            return int(bus.get(PORTAL, PORTAL_PATH, interface, "version", timeout=3.0))
    except (BusError, TypeError, ValueError):
        return 0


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
            try:
                with connect(which) as bus:
                    conn = bus._conn
                    with lock:
                        if stopped.is_set():
                            return
                        held[:] = [conn]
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
            for conn in held:
                with contextlib.suppress(OSError):
                    conn.sock.shutdown(socket.SHUT_RDWR)      # wakes the blocked receive()
    return unsubscribe
