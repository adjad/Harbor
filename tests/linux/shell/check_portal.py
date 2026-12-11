"""The shortcut portal client against a pretend GlobalShortcuts portal on a private bus. Needs python3-gi
and dbus-daemon. Named check_* because the service's test environment has no GLib; the workflow runs it."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))

from gi.repository import Gio, GLib  # noqa: E402

from harbor_shell.surface import hotkeys as hk  # noqa: E402

NAME = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
IFACE = "org.freedesktop.portal.GlobalShortcuts"
XML = """<node><interface name="org.freedesktop.portal.GlobalShortcuts">
<method name="CreateSession"><arg type="a{sv}" direction="in"/><arg type="o" direction="out"/></method>
<method name="ListShortcuts"><arg type="o" direction="in"/><arg type="a{sv}" direction="in"/><arg type="o" direction="out"/></method>
<method name="BindShortcuts"><arg type="o" direction="in"/><arg type="a(sa{sv})" direction="in"/><arg type="s" direction="in"/><arg type="a{sv}" direction="in"/><arg type="o" direction="out"/></method>
<method name="ConfigureShortcuts"><arg type="o" direction="in"/><arg type="s" direction="in"/><arg type="a{sv}" direction="in"/></method>
<property name="version" type="u" access="read"/>
<signal name="Activated"><arg type="o"/><arg type="s"/><arg type="t"/><arg type="a{sv}"/></signal>
<signal name="ShortcutsChanged"><arg type="o"/><arg type="a(sa{sv})"/></signal>
</interface><interface name="org.freedesktop.host.portal.Registry">
<method name="Register"><arg type="s" direction="in"/><arg type="a{sv}" direction="in"/></method>
</interface></node>"""
SENDING = {"ask": "Ctrl+Alt+Space", "voice": "Ctrl+Alt+Shift+Space", "look": "Ctrl+Alt+L", "search": "Ctrl+Alt+F"}


def spin(until, seconds: float = 5.0) -> bool:
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        if until():
            return True
        time.sleep(0.005)
    return False


class Bus:
    """A private session bus, and connections to it."""

    def __init__(self) -> None:
        self.test = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        self.test.up()
        self.address = self.test.get_bus_address()

    def connect(self) -> Gio.DBusConnection:
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        return Gio.DBusConnection.new_for_address_sync(self.address, flags, None, None)

    def down(self) -> None:
        self.test.down()


class FakePortal:
    """Answers like xdg-desktop-portal: a handle at once, the real answer in a Response signal. Like
    GNOME's, a key only works in a session that was bound (`live`); like KDE's, a bind forgets every
    key it leaves out. `answer` is what BindShortcuts comes to."""

    def __init__(self, bus: Bus, version: int = 2, bound: dict | None = None, grant: dict | None = None,
                 answer: int = 0) -> None:
        self.conn = bus.connect()
        self.version, self.bound, self.grant = version, dict(bound or {}), dict(grant if grant is not None else SENDING)
        self.calls: list[tuple[str, tuple]] = []
        self.session = ""
        self.answer = answer
        self.live: set[str] = set()
        self.owned = False
        Gio.bus_own_name_on_connection(self.conn, NAME, Gio.BusNameOwnerFlags.NONE,
                                       lambda *a: setattr(self, "owned", True), None)
        for info in Gio.DBusNodeInfo.new_for_xml(XML).interfaces:
            self.conn.register_object(PATH, info, self.on_call, lambda *a: GLib.Variant("u", self.version), None)
        assert spin(lambda: self.owned)

    def listing(self, items: dict) -> GLib.Variant:
        rows = [(i, {"description": GLib.Variant("s", i), "trigger_description": GLib.Variant("s", d)})
                for i, d in items.items()]
        return GLib.Variant("a(sa{sv})", rows)

    def on_call(self, conn, sender, path, iface, method, params, invocation) -> None:
        args = params.unpack()
        self.calls.append((method, args))
        if method in ("ConfigureShortcuts", "Register"):
            invocation.return_value(None)
            return
        token = args[-1]["handle_token"]
        request = f"{PATH}/request/{sender[1:].replace('.', '_')}/{token}"
        invocation.return_value(GLib.Variant("(o)", (request,)))
        results: dict = {}
        answer = 0
        if method == "CreateSession":
            self.live = set()
            self.session = f"{PATH}/session/{sender[1:].replace('.', '_')}/{args[0]['session_handle_token']}"
            results = {"session_handle": GLib.Variant("s", self.session)}
        elif method == "ListShortcuts":
            results = {"shortcuts": self.listing(self.bound)}
        elif method == "BindShortcuts":
            answer = self.answer
            if not answer:
                self.bound = {sid: self.grant[sid] for sid, _ in args[1] if sid in self.grant}
                self.live = set(self.bound)
                results = {"shortcuts": self.listing(self.bound)}
        GLib.idle_add(self.respond, request, results, answer)

    def respond(self, request: str, results: dict, answer: int) -> bool:
        self.conn.emit_signal(None, request, "org.freedesktop.portal.Request", "Response",
                              GLib.Variant("(ua{sv})", (answer, results)))
        return False

    def activate(self, action: str, token: str) -> None:
        assert action in self.live, "this desktop gives no keys to a session that was not bound"
        options = {"activation_token": GLib.Variant("s", token)}
        self.conn.emit_signal(None, PATH, IFACE, "Activated", GLib.Variant("(osta{sv})", (self.session, action, 1, options)))

    def change(self, action: str, words: str) -> None:
        self.bound[action] = words
        self.conn.emit_signal(None, PATH, IFACE, "ShortcutsChanged",
                              GLib.Variant.new_tuple(GLib.Variant("o", self.session),
                                                     self.listing({action: words})))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def chain(bus: Bus, **kwargs) -> hk.Hotkeys:
    kwargs.setdefault("desktop", "sway")
    kwargs.setdefault("session_type", "wayland")
    return hk.Hotkeys(bus=bus.connect(), **kwargs)


def test_keys_agreed_to_before_work_again_at_the_next_start():
    bus = Bus()
    try:
        fake = FakePortal(bus, bound=SENDING)
        told = []
        keys = chain(bus, answered=told.append)
        changes = []
        keys.changed = lambda: changes.append(1)
        keys.start(ask=True)
        assert spin(lambda: told) and told == [True]
        assert fake.names() == ["Register", "CreateSession", "ListShortcuts", "BindShortcuts"]
        assert fake.calls[0][1][0] == "com.harbor.assistant"
        assert keys.portal.version == 2
        assert [(r["id"], r["state"], r["keys"]) for r in keys.rows()] == [(a, "on", SENDING[a]) for a in hk.ACTIONS]
        assert fake.calls[1][1][0]["session_handle_token"].startswith("session_")
        got = []
        keys.fired = lambda action, token: got.append((action, token))
        fake.activate("look", "token-1")
        assert spin(lambda: got)
        assert got == [("look", "token-1")]
        before = len(changes)
        fake.change("look", "Ctrl+Alt+K")
        assert spin(lambda: len(changes) > before)
        assert {r["id"]: r["keys"] for r in keys.rows()}["look"] == "Ctrl+Alt+K"
        rows = []
        keys.change("ask", None, rows.append)
        assert spin(lambda: rows)
        assert fake.calls[-1][0] == "ConfigureShortcuts" and fake.calls[-1][1][0] == fake.session
        assert rows[0]["id"] == "ask" and rows[0]["state"] == "on"
        keys.stop()
    finally:
        bus.down()


def test_nothing_is_bound_until_asked_and_a_refusal_shows_the_line():
    bus = Bus()
    try:
        fake = FakePortal(bus, grant={a: SENDING[a] for a in ("ask", "look", "search")})
        keys = chain(bus)
        keys.start()
        assert spin(lambda: keys.backend == "portal")
        assert "BindShortcuts" not in fake.names()
        assert {(r["state"], r["detail"]) for r in keys.rows()} == {("off", "Not set yet.")}
        keys.bind()
        assert spin(lambda: "BindShortcuts" in fake.names() and keys.portal.failed)
        method, args = fake.calls[-1]
        assert args[0] == fake.session and args[2] == ""
        assert args[1][0] == ("ask", {"description": "Ask Harbor", "preferred_trigger": "CTRL+ALT+space"})
        assert [sid for sid, _ in args[1]] == list(hk.ACTIONS)
        assert args[1][1][1]["preferred_trigger"] == "CTRL+ALT+SHIFT+space"
        rows = {r["id"]: r for r in keys.rows()}
        assert [rows[a]["state"] for a in hk.ACTIONS] == ["on", "failed", "on", "on"]
        assert "bindsym ctrl+alt+shift+space exec harbor ctl voice" in rows["voice"]["detail"]
        fake.grant["voice"] = SENDING["voice"]
        creates = fake.names().count("CreateSession")
        keys.bind()
        assert spin(lambda: keys.portal.registered("voice"))
        assert fake.names().count("CreateSession") == creates + 1, "a second try needs a new session"
        assert [sid for sid, _ in fake.calls[-1][1][1]] == list(hk.ACTIONS), "KDE forgets a key that is left out"
        assert {r["state"] for r in keys.rows()} == {"on"}
        keys.stop()
    finally:
        bus.down()


def test_a_no_is_remembered_and_the_first_choice_of_keys_asks_again():
    """GNOME answers a closed dialog with 2, KDE with 1."""
    for answer in (1, 2):
        bus = Bus()
        try:
            fake = FakePortal(bus, answer=answer)
            told = []
            keys = chain(bus, answered=told.append)
            keys.set_from_extension(False)
            keys.start(ask=True)
            assert spin(lambda: told) and told == [False]
            assert keys.backend == "portal", "nothing else takes the keys after a no"
            assert {r["state"] for r in keys.rows()} == {"failed"}
            fake.answer = 0
            rows = []
            keys.change("ask", None, rows.append)
            assert spin(lambda: rows) and rows[0]["state"] == "on" and told == [False, True]
            assert "ConfigureShortcuts" not in fake.names()
            keys.stop()
        finally:
            bus.down()


def test_the_keys_come_back_when_the_portal_restarts():
    bus = Bus()
    try:
        fake = FakePortal(bus)
        keys = chain(bus)
        keys.start(ask=True)
        assert spin(lambda: fake.live)
        fake.conn.close_sync(None)
        again = FakePortal(bus)
        assert spin(lambda: again.live == set(hk.ACTIONS)), again.names()
        assert again.names()[0] == "Register"
        keys.stop()
    finally:
        bus.down()


def test_an_older_portal_cannot_open_a_shortcut_window():
    bus = Bus()
    try:
        fake = FakePortal(bus, version=1, bound=SENDING)
        keys = chain(bus)
        keys.start(ask=True)
        assert spin(lambda: fake.live and keys.portal.registered("ask") and keys.portal.asked)
        rows = []
        keys.change("ask", None, rows.append)
        assert spin(lambda: rows)
        assert "keyboard settings" in rows[0]["detail"] and "ConfigureShortcuts" not in fake.names()
    finally:
        bus.down()


def test_no_portal_gives_up_with_a_reason_and_the_manual_line_takes_over():
    bus = Bus()
    try:
        portal = hk.PortalHotkeys(bus.connect(), lambda: dict(hk.DEFAULTS), lambda a, t: None, lambda: None)
        done = []
        portal.start(done.append)
        assert spin(lambda: done) and done == [False]
        assert portal.gone and portal.reason == "This desktop has no shortcut service."
        keys = chain(bus)
        keys.start()
        assert spin(lambda: keys.backend == "manual")
        rows = keys.rows()
        assert {r["state"] for r in rows} == {"manual"}
        assert rows[0]["detail"] == "bindsym ctrl+alt+space exec harbor ctl ask"
    finally:
        bus.down()
