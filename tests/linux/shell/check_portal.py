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
    """Answers like xdg-desktop-portal: a handle at once, the real answer in a Response signal."""

    def __init__(self, bus: Bus, version: int = 2, bound: dict | None = None, grant: dict | None = None) -> None:
        self.conn = bus.connect()
        self.version, self.bound, self.grant = version, dict(bound or {}), dict(grant if grant is not None else SENDING)
        self.calls: list[tuple[str, tuple]] = []
        self.session = ""
        self.owned = False
        Gio.bus_own_name_on_connection(self.conn, NAME, Gio.BusNameOwnerFlags.NONE,
                                       lambda *a: setattr(self, "owned", True), None)
        info = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
        self.conn.register_object(PATH, info, self.on_call, lambda *a: GLib.Variant("u", self.version), None)
        assert spin(lambda: self.owned)

    def listing(self, items: dict) -> GLib.Variant:
        rows = [(i, {"description": GLib.Variant("s", i), "trigger_description": GLib.Variant("s", d)})
                for i, d in items.items()]
        return GLib.Variant("a(sa{sv})", rows)

    def on_call(self, conn, sender, path, iface, method, params, invocation) -> None:
        args = params.unpack()
        self.calls.append((method, args))
        if method == "ConfigureShortcuts":
            invocation.return_value(None)
            return
        token = args[-1]["handle_token"]
        request = f"{PATH}/request/{sender[1:].replace('.', '_')}/{token}"
        invocation.return_value(GLib.Variant("(o)", (request,)))
        results: dict = {}
        if method == "CreateSession":
            self.session = f"{PATH}/session/{sender[1:].replace('.', '_')}/{args[0]['session_handle_token']}"
            results = {"session_handle": GLib.Variant("s", self.session)}
        elif method == "ListShortcuts":
            results = {"shortcuts": self.listing(self.bound)}
        elif method == "BindShortcuts":
            for sid, _props in args[1]:
                if sid in self.grant:
                    self.bound[sid] = self.grant[sid]
            results = {"shortcuts": self.listing({sid: self.bound[sid] for sid, _ in args[1] if sid in self.bound})}
        GLib.idle_add(self.respond, request, results)

    def respond(self, request: str, results: dict) -> bool:
        self.conn.emit_signal(None, request, "org.freedesktop.portal.Request", "Response",
                              GLib.Variant("(ua{sv})", (0, results)))
        return False

    def activate(self, action: str, token: str) -> None:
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


def test_it_lists_what_is_set_and_binds_nothing():
    bus = Bus()
    try:
        fake = FakePortal(bus, bound=SENDING)
        keys = chain(bus)
        changes = []
        keys.changed = lambda: changes.append(1)
        keys.start()
        assert spin(lambda: keys.backend == "portal")
        assert fake.names() == ["CreateSession", "ListShortcuts"]
        assert keys.portal.version == 2
        assert [(r["id"], r["state"], r["keys"]) for r in keys.rows()] == [(a, "on", SENDING[a]) for a in hk.ACTIONS]
        assert fake.calls[0][1][0]["session_handle_token"].startswith("session_")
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
        assert fake.calls[-1][1][1] == [("voice", {"description": "Ask by voice", "preferred_trigger": "CTRL+ALT+SHIFT+space"})]
        assert {r["state"] for r in keys.rows()} == {"on"}
        keys.stop()
    finally:
        bus.down()


def test_start_can_ask_at_once():
    bus = Bus()
    try:
        fake = FakePortal(bus)
        portal = hk.PortalHotkeys(bus.connect(), lambda: dict(hk.DEFAULTS), lambda a, t: None, lambda: None)
        done = []
        portal.start(True, done.append)
        assert spin(lambda: done) and done == [True]
        assert fake.names() == ["CreateSession", "ListShortcuts", "BindShortcuts"]
        assert not portal.missing() and all(portal.registered(a) for a in hk.ACTIONS)
    finally:
        bus.down()


def test_an_older_portal_cannot_open_a_shortcut_window():
    bus = Bus()
    try:
        fake = FakePortal(bus, version=1, bound=SENDING)
        keys = chain(bus)
        keys.start()
        assert spin(lambda: keys.backend == "portal")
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
        portal.start(False, done.append)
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
