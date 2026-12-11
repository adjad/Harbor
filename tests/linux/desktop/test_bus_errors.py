"""What bus.connect() raises for each way a bus can be missing or wrong, over stand-in buses
on real sockets. Foundation's lock check reads the error's __context__: "no bus" is no word
about a lock, anything else counts as locked. Every value here is invented."""
from __future__ import annotations

import importlib.util
import os
import socket
import tempfile
import threading
import time

import pytest

from service.linux import bus

pytestmark = pytest.mark.skipif(importlib.util.find_spec("jeepney") is None,
                                reason="needs the jeepney D-Bus library")


def _refusal() -> str | None:
    folder = tempfile.mkdtemp(prefix="hb")
    try:
        with socket.socket(socket.AF_UNIX) as probe:
            probe.bind(os.path.join(folder, "s"))
    except OSError:
        return "needs Unix sockets (refused by this sandbox)"
    finally:
        for name in os.listdir(folder):
            os.unlink(os.path.join(folder, name))
        os.rmdir(folder)
    return None


@pytest.fixture
def folder(monkeypatch):
    if reason := _refusal():
        pytest.skip(reason)
    # On a BSD-style system jeepney signs in another way, which the stand-ins don't speak.
    monkeypatch.delattr(socket, "SCM_CREDS", raising=False)
    monkeypatch.setattr(bus, "AUTH_SECONDS", 0.5)
    monkeypatch.setattr(bus, "HELLO_SECONDS", 0.5)
    made = tempfile.mkdtemp(prefix="hb")         # short: a socket's name has a limit
    servers: list[socket.socket] = []
    yield made, servers
    for server in servers:
        server.close()
    for name in os.listdir(made):
        os.unlink(os.path.join(made, name))
    os.rmdir(made)


def serve(folder, name, after_begin):
    """A stand-in bus that signs anyone in, then does `after_begin(conn, data)`."""
    made, servers = folder
    path = os.path.join(made, name)
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen(4)
    servers.append(server)

    def run():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=talk, args=(conn,), daemon=True).start()

    def talk(conn):
        data = b""
        with conn:
            while b"BEGIN\r\n" not in data:
                got = conn.recv(4096)
                if not got:
                    return
                data += got
                if b"AUTH" in data and data.endswith(b"\r\n") and b"OK" not in data:
                    conn.sendall(b"OK 0123456789abcdef0123456789abcdef\r\n")
                    data += b"OK"
            after_begin(conn, data.split(b"BEGIN\r\n", 1)[1])
    threading.Thread(target=run, daemon=True).start()
    return f"unix:path={path}"


def silent(conn, _data):
    while conn.recv(4096):
        pass


def answers_hello(conn, data):
    from jeepney import Parser
    from jeepney.low_level import Message  # noqa: F401
    from jeepney.wrappers import new_method_return
    parser = Parser()
    while True:
        parser.add_data(data)
        hello = parser.get_next_message()
        if hello is not None:
            break
        data = conn.recv(4096)
        if not data:
            return
    conn.sendall(new_method_return(hello, "s", (":1.7",)).serialise(serial=1))
    silent(conn, b"")


def failed(monkeypatch, where, env=None):
    """The BusError connect() raised, and how long it took."""
    for name in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
        monkeypatch.delenv(name, raising=False)
    if where is not None:
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", where)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    began = time.monotonic()
    with pytest.raises(bus.BusError) as caught:
        with bus.connect("session"):
            pass
    return caught.value, time.monotonic() - began


def kind(error) -> str:
    return type(error.__context__).__name__ if error.__context__ is not None else "None"


def test_each_missing_bus_says_why(folder, monkeypatch):
    made, _ = folder
    dead = os.path.join(made, "dead")
    with socket.socket(socket.AF_UNIX) as gone:
        gone.bind(dead)                         # a socket file nobody listens on
    cases = {
        "no address": (None, {}, "None"),
        "a runtime folder without a bus": (None, {"XDG_RUNTIME_DIR": made}, "None"),
        "a socket file that isn't there": (f"unix:path={made}/nope", {}, "FileNotFoundError"),
        "a socket nobody listens on": (f"unix:path={dead}", {}, "ConnectionRefusedError"),
    }
    for label, (where, env, expected) in cases.items():
        error, took = failed(monkeypatch, where, env)
        assert (kind(error), error.name) == (expected, ""), label
        assert took < 0.5, label


def test_a_bus_that_is_there_but_wrong_is_not_called_missing(folder, monkeypatch):
    from jeepney.auth import AuthenticationError
    made, servers = folder
    silent_path = os.path.join(made, "mute")
    mute = socket.socket(socket.AF_UNIX)
    mute.bind(silent_path)
    mute.listen(1)                               # takes the connection, never signs anyone in
    servers.append(mute)
    refusing = os.path.join(made, "no")
    refuser = socket.socket(socket.AF_UNIX)
    refuser.bind(refusing)
    refuser.listen(1)
    servers.append(refuser)

    def refuse():
        with refuser.accept()[0] as conn:
            data = b""
            while b"AUTH" not in data or not data.endswith(b"\r\n"):
                data += conn.recv(4096)
            conn.sendall(b"REJECTED EXTERNAL\r\n")
            time.sleep(0.5)
    threading.Thread(target=refuse, daemon=True).start()
    cases = {
        "silent at sign-in": (f"unix:path={silent_path}", TimeoutError),
        "signed in, never answers Hello": (serve(folder, "hello", silent), TimeoutError),
        "sign-in refused": (f"unix:path={refusing}", AuthenticationError),
        "switched off": ("disabled:", ValueError),
        "only a TCP address": ("tcp:host=localhost,port=1", RuntimeError),
    }
    for label, (where, expected) in cases.items():
        error, took = failed(monkeypatch, where)
        assert isinstance(error.__context__, expected), (label, kind(error))
        assert took < 2.0, (label, took)


def test_a_bus_that_answers_hello_is_used(folder, monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", serve(folder, "ok", answers_hello))
    with bus.connect("session") as found:
        assert found.unique_name == ":1.7"


def test_stopping_a_subscription_wakes_it_while_it_waits_for_hello(folder, monkeypatch):
    monkeypatch.setattr(bus, "HELLO_SECONDS", 30.0)
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", serve(folder, "slow", silent))
    before = {t for t in threading.enumerate() if t.name == "harbor-dbus-signals"}
    stop = bus.subscribe("session", {"interface": "org.example.Invented"}, lambda *a: None)
    time.sleep(0.3)                                        # now waiting for Hello
    stop()
    deadline = time.monotonic() + 3
    while any(t.is_alive() for t in threading.enumerate()
              if t.name == "harbor-dbus-signals" and t not in before):
        assert time.monotonic() < deadline, "the subscription is still waiting for Hello"
        time.sleep(0.05)
