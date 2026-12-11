"""What may be said aloud, on a private bus with stand-ins for the screen saver and the registry."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_tray import own, pump  # noqa: E402
from gi.repository import Gio, GLib  # noqa: E402

from harbor_shell.card import aloud  # noqa: E402

LOCKED = {"org.freedesktop.ScreenSaver": False, "org.gnome.ScreenSaver": False, "logind": False}
EVENTS: list[tuple[str, str]] = []


def serve(conn, path, iface, method, kind, answer, takes=""):
    words = "".join(f'<arg type="{t}" direction="in"/>' for t in takes)
    xml = f'<node><interface name="{iface}"><method name="{method}">{words}<arg type="{kind}" direction="out"/></method></interface></node>'

    def called(_c, _sender, _path, _iface, _method, _params, invocation):
        invocation.return_value(GLib.Variant(f"({kind})", (answer(),)))

    conn.register_object(path, Gio.DBusNodeInfo.new_for_xml(xml).lookup_interface(iface), called, None, None)


@pytest.fixture(scope="module")
def speech():
    daemon = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
    daemon.up()
    address = daemon.get_bus_address()
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    mine, other = (Gio.DBusConnection.new_for_address_sync(address, flags, None, None) for _ in range(2))
    for name, path, iface, method, _words in aloud.SAVERS:
        serve(other, path, iface, method, "b", lambda name=name: LOCKED[name])
        own(other, name)
    # logind's property is read through the ordinary Properties call; GDBus answers that one itself.
    session = Gio.DBusNodeInfo.new_for_xml(
        '<node><interface name="org.freedesktop.login1.Session"><property name="LockedHint" type="b" access="read"/>'
        "</interface></node>").lookup_interface("org.freedesktop.login1.Session")
    other.register_object(aloud.LOGIND[1], session, None, lambda *_: GLib.Variant("b", LOCKED["logind"]), None)
    own(other, aloud.LOGIND[0])
    serve(other, aloud.A11Y[1], aloud.A11Y[2], aloud.A11Y[3], "s", lambda: address)
    own(other, aloud.A11Y[0])
    serve(other, aloud.REGISTRY[1], aloud.REGISTRY[2], aloud.REGISTRY[3], "a(ss)", lambda: EVENTS)
    own(other, aloud.REGISTRY[0])
    yield aloud.Aloud(mine, mine)
    mine.close_sync(None)
    other.close_sync(None)
    daemon.down()


@pytest.fixture(autouse=True)
def start():
    LOCKED.update(dict.fromkeys(LOCKED, False))
    EVENTS[:] = [(":1.9", "object:announcement")]


def runs(ask) -> bool:
    ran = []
    ask(lambda: ran.append(1))
    pump(lambda: ran, 0.7)
    return ran == [1]


def test_it_is_said_once_when_someone_listens_and_nothing_is_locked(speech):
    assert runs(speech.unlocked) and runs(speech.heard)


@pytest.mark.parametrize("who", list(LOCKED))
def test_one_word_of_a_lock_is_enough_to_stay_quiet(speech, who):
    LOCKED[who] = True
    assert not runs(speech.unlocked) and not runs(speech.heard)


@pytest.mark.parametrize("events", [[], [(":1.9", "object:state-changed:focused")]])
def test_nothing_is_said_when_nobody_listens(speech, events):
    EVENTS[:] = events
    assert runs(speech.unlocked) and not runs(speech.heard)


def test_a_desktop_that_answers_nothing_counts_as_unlocked_with_nobody_listening():
    daemon = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
    daemon.up()
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    alone = Gio.DBusConnection.new_for_address_sync(daemon.get_bus_address(), flags, None, None)
    quiet = aloud.Aloud(alone)
    assert runs(quiet.unlocked) and not runs(quiet.heard)
    alone.close_sync(None)
    daemon.down()
