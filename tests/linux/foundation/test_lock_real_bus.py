"""The screen lock reading (service/linux/signals.py) over desktop's real service/linux/bus.py.

signals counts "there is no bus" as no word about the lock and anything else, such as a bus
that is there but turns Harbor away or never answers, as locked. Desktop's
tests/linux/desktop/test_bus_errors.py checks what bus.connect() raises; this checks what
the lock reading makes of it. The stand-in buses are desktop's own, on real Unix sockets in a
temporary folder. Every address and name is invented; nothing reaches a real bus.
"""
from __future__ import annotations

import os
import socket
import sys

import pytest

from service.linux import bus, signals
from tests.linux.desktop.test_bus_errors import folder, needs_jeepney, serve, silent  # noqa: F401 - fixture


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """No other address leaks in, and nothing is kept from an earlier reading."""
    for name in ("DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(signals, "_bus_module", lambda: bus)        # the real one, never a stand-in
    signals.drop_caches()
    yield
    signals.drop_caches()


def asked(which: str, where: str, monkeypatch) -> bool | None:
    """What one lock question to the bus at `where` comes to (signals._ask_lock)."""
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS" if which == "system" else "DBUS_SESSION_BUS_ADDRESS", where)
    return signals._ask_lock(which, signals._lock_logind if which == "system" else signals._lock_savers)


def test_without_the_d_bus_library_the_lock_is_unknown(monkeypatch):
    monkeypatch.setitem(sys.modules, "jeepney.io.blocking", None)        # import raises ImportError
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent/hb-invented")
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", "unix:path=/nonexistent/hb-invented")
    assert signals._ask_lock("session", signals._lock_savers) is None
    assert signals.screen_locked() is None


@needs_jeepney
@pytest.mark.parametrize("which", ["system", "session"])
def test_no_bus_is_no_word_about_the_lock(folder, monkeypatch, which):  # noqa: F811
    made, _ = folder
    dead = os.path.join(made, "dead")
    with socket.socket(socket.AF_UNIX) as gone:
        gone.bind(dead)                         # a socket file nobody listens on
    for label, where in {"no socket file": f"unix:path={made}/nope", "nobody listens": f"unix:path={dead}",
                         "switched off": "disabled:", "only TCP": "tcp:host=localhost,port=1"}.items():
        assert asked(which, where, monkeypatch) is None, label


@needs_jeepney
@pytest.mark.parametrize("which", ["system", "session"])
def test_a_bus_that_is_there_but_wont_answer_counts_as_locked(folder, monkeypatch, which):  # noqa: F811
    made, servers = folder
    mute = socket.socket(socket.AF_UNIX)
    mute.bind(os.path.join(made, "mute"))
    mute.listen(1)                              # takes the connection, never signs anyone in
    servers.append(mute)
    for label, where in {"silent at sign-in": f"unix:path={made}/mute",
                         "signed in, never answers Hello": serve(folder, f"h{which[:2]}", silent)}.items():
        assert asked(which, where, monkeypatch) is True, label


@needs_jeepney
def test_the_whole_reading_with_no_bus_anywhere_is_unknown(folder, monkeypatch):  # noqa: F811
    made, _ = folder
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", f"unix:path={made}/nope")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={made}/nope")
    assert signals.screen_locked() is None


@needs_jeepney
def test_the_whole_reading_with_a_silent_session_bus_is_locked(folder, monkeypatch):  # noqa: F811
    made, _ = folder
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", f"unix:path={made}/nope")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", serve(folder, "mute", silent))
    assert signals.screen_locked() is True
