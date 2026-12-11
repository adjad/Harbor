"""service/linux/bus.py against a real dbus-daemon."""
from __future__ import annotations

import os
import subprocess
import threading
import time

import pytest

from service.linux import bus

NAME, PATH, IFACE = "org.harbor.Test", "/org/harbor/Test", "org.harbor.Test"
MOCK = "org.freedesktop.DBus.Mock"


@pytest.fixture
def mock(session_bus):
    pytest.importorskip("jeepney")
    session_bus.mock_object(NAME, PATH, IFACE)
    session_bus.call(NAME, PATH, f"{MOCK}.AddMethod", IFACE, "Echo", "s", "s", "ret = args[0] + '!'")
    session_bus.call(NAME, PATH, f"{MOCK}.AddProperty", IFACE, "Level", "<uint32 3>")
    return session_bus


def test_calls_properties_and_errors(mock):
    with bus.connect() as b:
        assert b.call(NAME, PATH, IFACE, "Echo", "s", ("héllo $(id)",)) == ("héllo $(id)!",)
        assert b.get(NAME, PATH, IFACE, "Level") == 3
        b.set(NAME, PATH, IFACE, "Level", "u", 7)
        assert b.get_all(NAME, PATH, IFACE) == {"Level": 7}
        assert b.has(NAME) and NAME in b.names() and not b.has("org.harbor.Missing")
        with pytest.raises(bus.BusError) as failed:
            b.call(NAME, PATH, IFACE, "NoSuchMethod")
        assert failed.value.name.endswith("UnknownMethod") and failed.value.message
        with pytest.raises(bus.BusError) as gone:
            b.call("org.harbor.Missing", PATH, IFACE, "Echo", "s", ("x",))
        assert "ServiceUnknown" in gone.value.name
    assert bus.has_name(NAME) and not bus.has_name("org.harbor.Missing")


def _emit(mock, text):
    mock.call(NAME, PATH, f"{MOCK}.EmitSignal", IFACE, "Said", "s", f"[<'{text}'>]")


def test_a_signal_is_received_and_waiting_ends(mock):
    with bus.connect() as b, b.incoming(path=PATH, member="Said", interface=IFACE) as wait:
        _emit(mock, "hello")
        sender, values = wait(5)
        assert sender.startswith(":") and values == ("hello",)
        started = time.monotonic()
        assert wait(0.2) is None and time.monotonic() - started < 2


def test_a_call_made_to_us_is_answered(mock):
    # How a KWin script hands its result back: a method call to our own connection.
    with bus.connect() as b, b.incoming(kind="method_call", path="/harbor/abc", member="Done",
                                        interface=IFACE) as wait:
        child = subprocess.Popen(["gdbus", "call", "--session", "--dest", b.unique_name,
                                  "--object-path", "/harbor/abc", "--method", f"{IFACE}.Done",
                                  "'result'"], env=dict(os.environ))
        _, values = wait(10)
        assert values == ("result",) and child.wait(10) == 0


def test_a_subscription_delivers_until_it_ends(mock):
    got, arrived = [], threading.Event()

    def heard(sender, path, member, values):
        got.append((path, member, values))
        arrived.set()
        raise RuntimeError("a handler that fails must not end the feed")

    stop = bus.subscribe("session", {"interface": IFACE, "member": "Said"}, heard)
    try:
        for n in range(2):
            arrived.clear()
            end = time.monotonic() + 10
            while not arrived.is_set() and time.monotonic() < end:
                _emit(mock, f"n{n}")               # repeated: it listens from a thread of its own
                arrived.wait(0.2)
            assert arrived.is_set()
        assert got[0] == (PATH, "Said", ("n0",))
    finally:
        stop()
    time.sleep(0.2)
    count = len(got)
    _emit(mock, "late")
    time.sleep(0.2)
    assert len(got) == count and not [t for t in threading.enumerate()
                                      if t.name == "harbor-dbus-session"]


def test_no_bus_is_an_error_not_a_crash(monkeypatch, tmp_path):
    pytest.importorskip("jeepney")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path}/none")
    with pytest.raises(bus.BusError, match="not reachable"):
        with bus.connect():
            pass
    assert not bus.has_name(NAME) and bus.portal_version("org.freedesktop.portal.Screenshot") == 0
