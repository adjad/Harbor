"""The status icon and notifications on a private session bus (hosted CI, Ubuntu's python3-gi).

A fake StatusNotifierWatcher and a fake notification server run on a second connection in this
process, so every call is async and the main loop is pumped by hand. The tests share one bus and
run in file order. Named check_* because the service's test environment has no GTK."""
from __future__ import annotations

import os
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))

from gi.repository import Gio, GLib  # noqa: E402
import pytest  # noqa: E402

from harbor_shell.card.notifications import KeyStore, Notifier  # noqa: E402
from harbor_shell.card.status import Status  # noqa: E402
from harbor_shell.card.tray import Tray, TrayItem  # noqa: E402

CTX = GLib.MainContext.default()
ITEM = "org.kde.StatusNotifierItem"
MENU = "com.canonical.dbusmenu"
NOTES = "org.freedesktop.Notifications"
SIZES = [16, 22, 24, 32, 48, 64, 96]


def pump(until=lambda: False, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while not until() and time.monotonic() < end:
        if not CTX.iteration(False):
            time.sleep(0.01)
    return until()


def call(conn, dest, path, iface, method, args=None):
    box = []

    def done(source, result):
        try:
            box.append(source.call_finish(result))
        except GLib.Error as error:
            box.append(error)

    conn.call(dest, path, iface, method, args, None, Gio.DBusCallFlags.NONE, 5000, None, done)
    assert pump(lambda: box), f"{method} never answered"
    if isinstance(box[0], GLib.Error):
        raise box[0]
    return box[0].unpack()


def listen(conn, dest, path):
    """Names of the signals the object at `dest` sends, newest last."""
    seen = []
    conn.signal_subscribe(dest, None, None, path, None, Gio.DBusSignalFlags.NONE,
                          lambda _c, _s, _p, _i, name, _params: seen.append(name))
    return seen


def own(conn, name):
    got = []
    ident = Gio.bus_own_name_on_connection(conn, name, Gio.BusNameOwnerFlags.NONE,
                                           lambda *_: got.append(1), lambda *_: None)
    assert pump(lambda: got), f"could not own {name}"
    return ident


@pytest.fixture(scope="module")
def buses():
    daemon = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
    daemon.up()
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    mine = Gio.DBusConnection.new_for_address_sync(daemon.get_bus_address(), flags, None, None)
    other = Gio.DBusConnection.new_for_address_sync(daemon.get_bus_address(), flags, None, None)
    yield mine, other
    mine.close_sync(None)
    other.close_sync(None)
    daemon.down()


class FakeWatcher:
    XML = """<node><interface name="org.kde.StatusNotifierWatcher"><method name="RegisterStatusNotifierItem">
    <arg type="s" name="service" direction="in"/></method></interface></node>"""

    def __init__(self, conn):
        self.conn, self.registered, self._reg, self._own = conn, [], None, None

    def start(self):
        info = Gio.DBusNodeInfo.new_for_xml(self.XML).lookup_interface("org.kde.StatusNotifierWatcher")
        self._reg = self.conn.register_object("/StatusNotifierWatcher", info, self._call, None, None)
        self._own = own(self.conn, "org.kde.StatusNotifierWatcher")

    def stop(self):
        Gio.bus_unown_name(self._own)
        self.conn.unregister_object(self._reg)

    def _call(self, _c, _sender, _path, _iface, method, params, invocation):
        self.registered.append(params.unpack()[0])
        invocation.return_value(None)


class World:
    """One Tray with its callbacks written down."""

    def __init__(self, mine, other):
        self.mine, self.other = mine, other
        self.activated, self.secondary, self.chosen, self.opening, self.hosted, self.when = [], [], [], [], [], []
        self.items = [TrayItem("open", "Open Harbor"), TrayItem("", "", separator=True),
                      TrayItem("later", "Later", enabled=False), TrayItem("demo", "Demo mode", checked=True),
                      TrayItem("quit", "Quit")]
        self.started = time.monotonic()
        self.tray = Tray(mine, activate=lambda x, y: self.activated.append((x, y)),
                         secondary=lambda: self.secondary.append(1), items=lambda: list(self.items),
                         chosen=self.chosen.append, menu_opening=lambda: self.opening.append(1),
                         hosted=self._hosted)
        self.name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self.watcher = FakeWatcher(other)

    def _hosted(self, value):
        self.hosted.append(value)
        self.when.append(time.monotonic())

    def props(self):
        return call(self.other, self.name, "/StatusNotifierItem", "org.freedesktop.DBus.Properties",
                    "GetAll", GLib.Variant("(s)", (ITEM,)))[0]

    def menu(self, method, args=None):
        return call(self.other, self.name, "/MenuBar", MENU, method, args)


@pytest.fixture(scope="module")
def world(buses):
    made = World(*buses)
    yield made
    made.tray.close()


def pixel(size, data, x_fraction, y_fraction):
    at = (int(size * y_fraction) * size + int(size * x_fraction)) * 4
    return tuple(data[at:at + 4])


def test_no_watcher_means_not_hosted_after_three_seconds(world):
    assert pump(lambda: world.hosted == [False], 8)
    assert 2.5 <= world.when[0] - world.started <= 6


def test_it_registers_when_the_watcher_appears(world):
    world.watcher.start()
    assert pump(lambda: world.watcher.registered)
    assert world.watcher.registered == [world.name]
    assert pump(lambda: world.hosted == [False, True])
    assert call(world.other, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "NameHasOwner", GLib.Variant("(s)", (world.name,))) == (True,)


def test_properties_and_pixmaps(world):
    props = world.props()
    assert props["Category"] == "ApplicationStatus" and props["Id"] == "harbor" and props["Title"] == "Harbor"
    assert props["Menu"] == "/MenuBar" and props["ItemIsMenu"] is False and props["IconName"] == ""
    assert props["XAyatanaLabel"] == ""
    pixmaps = props["IconPixmap"]
    assert [w for w, _h, _d in pixmaps] == SIZES
    assert all(w == h and len(d) == w * w * 4 for w, h, d in pixmaps)
    w, _h, data = pixmaps[-1]
    assert pixel(w, data, 0.01, 0.01)[0] == 0                 # the corner is clear
    assert pixel(w, data, 0.5, 0.5) == (255, 255, 255, 255)   # the orb is white and solid


def test_a_count_is_drawn_and_spoken(world):
    seen = listen(world.other, world.name, "/StatusNotifierItem")
    world.tray.set_status(Status(due=2))
    assert pump(lambda: {"NewIcon", "NewToolTip", "XAyatanaNewLabel", "PropertiesChanged"} <= set(seen))
    props = world.props()
    assert props["XAyatanaLabel"] == "2"
    assert props["ToolTip"] == ("", [], "Harbor", "2 due")
    w, _h, data = props["IconPixmap"][-1]
    a, r, g, b = pixel(w, data, 0.86, 0.28)                   # inside the badge, off the digit
    assert a == 255 and r > g > b and abs(r - 240) <= 3       # amber, so the byte order is right


def test_download_ring_and_recording_dot(world):
    world.tray.set_status(Status(download=0.5, recording=True))
    props = world.props()
    assert props["ToolTip"][3] == "Recording. Downloading the model, 50%"
    w, _h, data = props["IconPixmap"][-1]
    a, r, g, b = pixel(w, data, 0.72, 0.28)                   # the badge centre
    assert a == 255 and r > 200 and g < 100
    assert pixel(w, data, 0.5, 0.08)[0] > 0                   # the ring, top of its arc


def test_working_pulses_once_a_second_and_holds_still_with_reduced_motion(world):
    seen = listen(world.other, world.name, "/StatusNotifierItem")
    world.tray.set_status(Status(working=True))
    pump(lambda: False, 2.4)
    assert seen.count("NewIcon") >= 2
    world.tray.set_reduced_motion(True)
    pump(lambda: False, 0.3)
    count = seen.count("NewIcon")
    pump(lambda: False, 2.2)
    assert seen.count("NewIcon") == count
    w, _h, data = world.props()["IconPixmap"][-1]
    assert 120 <= pixel(w, data, 0.5, 0.5)[0] <= 160
    world.tray.set_reduced_motion(False)
    world.tray.set_status(Status())
    pump(lambda: False, 0.3)
    count = seen.count("NewIcon")
    pump(lambda: False, 1.6)
    assert seen.count("NewIcon") == count                     # no pulse unless working


def test_clicks_reach_the_owner(world):
    call(world.other, world.name, "/StatusNotifierItem", ITEM, "Activate", GLib.Variant("(ii)", (10, 20)))
    call(world.other, world.name, "/StatusNotifierItem", ITEM, "SecondaryActivate", GLib.Variant("(ii)", (0, 0)))
    call(world.other, world.name, "/StatusNotifierItem", ITEM, "ContextMenu", GLib.Variant("(ii)", (0, 0)))
    assert world.activated == [(10, 20)] and world.secondary == [1]


def test_menu_layout_and_properties(world):
    revision, (root, props, kids) = world.menu("GetLayout", GLib.Variant("(iias)", (0, -1, [])))
    assert root == 0 and props == {"children-display": "submenu"} and revision >= 1
    assert [k[1].get("label") for k in kids] == ["Open Harbor", None, "Later", "Demo mode", "Quit"]
    assert kids[1][1]["type"] == "separator" and kids[2][1]["enabled"] is False
    assert kids[3][1]["toggle-type"] == "checkmark" and kids[3][1]["toggle-state"] == 1
    assert world.menu("GetProperty", GLib.Variant("(is)", (kids[0][0], "label"))) == ("Open Harbor",)
    assert len(world.menu("GetGroupProperties", GLib.Variant("(aias)", ([], ["label"])))[0]) == 6
    version = call(world.other, world.name, "/MenuBar", "org.freedesktop.DBus.Properties", "Get",
                   GLib.Variant("(ss)", (MENU, "Version")))
    assert version == (3,)


def test_clicking_a_menu_row_chooses_it(world):
    _rev, (_root, _props, kids) = world.menu("GetLayout", GLib.Variant("(iias)", (0, -1, [])))
    click = lambda number: world.menu("Event", GLib.Variant("(isvu)", (number, "clicked", GLib.Variant("i", 0), 0)))  # noqa: E731
    click(kids[0][0])
    click(kids[2][0])      # disabled
    click(kids[1][0])      # separator
    click(999)             # nobody
    assert world.menu("EventGroup", GLib.Variant("(a(isvu))", ([(999, "clicked", GLib.Variant("i", 0), 0)],))) == ([999],)
    click(kids[4][0])
    assert world.chosen == ["open", "quit"]


def test_unknown_menu_ids_do_not_break_it(world):
    with pytest.raises(GLib.Error):
        world.menu("GetLayout", GLib.Variant("(iias)", (999, -1, [])))
    with pytest.raises(GLib.Error):
        world.menu("GetProperty", GLib.Variant("(is)", (999, "label")))
    assert world.menu("GetGroupProperties", GLib.Variant("(aias)", ([999], []))) == ([],)
    assert world.menu("AboutToShowGroup", GLib.Variant("(ai)", ([999],))) == ([], [999])
    assert world.menu("AboutToShow", GLib.Variant("(i)", (999,))) == (False,)


def test_about_to_show_reports_opening_and_changes(world):
    seen = listen(world.other, world.name, "/MenuBar")
    assert world.menu("AboutToShow", GLib.Variant("(i)", (0,))) == (False,)
    assert world.opening == [1]
    world.items.append(TrayItem("report", "Report a problem"))
    assert world.menu("AboutToShow", GLib.Variant("(i)", (0,))) == (True,)
    assert pump(lambda: "LayoutUpdated" in seen)
    seen.clear()
    world.items.pop()
    world.tray.refresh_menu()
    assert pump(lambda: "LayoutUpdated" in seen)


def test_it_registers_again_when_the_watcher_comes_back(world):
    world.watcher.stop()
    pump(lambda: False, 0.5)
    world.watcher.start()
    assert pump(lambda: len(world.watcher.registered) == 2)
    assert world.hosted == [False, True]                      # a quick restart is not "no host"
    world.watcher.stop()
    assert pump(lambda: world.hosted[-1] is False, 6)
    world.watcher.start()
    assert pump(lambda: len(world.watcher.registered) == 3 and world.hosted[-1] is True)


def test_it_steps_aside_for_another_button_and_comes_back(world):
    for shown, status in ((False, "Passive"), (True, "Active")):
        world.tray.set_shown(shown)
        assert pump(lambda: world.props()["Status"] == status)


def test_close_gives_the_name_back(world):
    world.tray.close()
    for _ in range(50):
        pump(lambda: False, 0.1)
        if call(world.other, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "NameHasOwner", GLib.Variant("(s)", (world.name,))) == (False,):
            break
    else:
        raise AssertionError("the name was never released")
    world.watcher.stop()


class FakeServer:
    XML = """<node><interface name="org.freedesktop.Notifications">
    <method name="Notify"><arg type="s" direction="in"/><arg type="u" direction="in"/><arg type="s" direction="in"/>
    <arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="as" direction="in"/>
    <arg type="a{sv}" direction="in"/><arg type="i" direction="in"/><arg type="u" direction="out"/></method>
    <method name="CloseNotification"><arg type="u" direction="in"/></method>
    <method name="GetCapabilities"><arg type="as" direction="out"/></method>
    <signal name="NotificationClosed"><arg type="u"/><arg type="u"/></signal>
    <signal name="ActionInvoked"><arg type="u"/><arg type="s"/></signal>
    <signal name="ActivationToken"><arg type="u"/><arg type="s"/></signal>
    </interface></node>"""

    def __init__(self, conn, caps):
        self.conn, self.caps, self.fail = conn, caps, False
        self.notes, self.closed, self.next_id = [], [], 1
        self._reg = self._own = None

    def start(self):
        info = Gio.DBusNodeInfo.new_for_xml(self.XML).lookup_interface(NOTES)
        self._reg = self.conn.register_object("/org/freedesktop/Notifications", info, self._call, None, None)
        self._own = own(self.conn, NOTES)

    def stop(self):
        Gio.bus_unown_name(self._own)
        self.conn.unregister_object(self._reg)

    def emit(self, name, values, signature="(us)"):
        self.conn.emit_signal(None, "/org/freedesktop/Notifications", NOTES, name, GLib.Variant(signature, values))

    def _call(self, _c, _sender, _path, _iface, method, params, invocation):
        if method == "GetCapabilities":
            invocation.return_value(GLib.Variant("(as)", (self.caps,)))
        elif method == "CloseNotification":
            self.closed.append(params.unpack()[0])
            invocation.return_value(None)
        elif self.fail:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", "no")
        else:
            note = params.unpack()
            self.notes.append(note)
            number = note[1]
            if not number:
                number, self.next_id = self.next_id, self.next_id + 1
            invocation.return_value(GLib.Variant("(u)", (number,)))


@pytest.fixture(scope="module")
def notes(buses, tmp_path_factory):
    mine, other = buses
    server = FakeServer(other, ["actions", "body-markup"])
    server.start()
    path = tmp_path_factory.mktemp("harbor") / "state" / "sent.json"
    acted = []
    notifier = Notifier(mine, act=lambda key, action, info: acted.append((key, action, info)),
                        remember=KeyStore(path))
    yield server, notifier, acted, path
    notifier.close()
    server.stop()


def send(notifier, *args, **kwargs):
    results = []
    notifier.send(*args, done=results.append, **kwargs)
    assert pump(lambda: results)
    return results[0]


def test_send_says_what_the_server_needs(notes):
    server, notifier, _acted, path = notes
    assert send(notifier, "k1", "Title", "a<b", actions=[("do", "Do it")], info={"n": 1}) is True
    app, replaces, icon, title, body, actions, hints, _timeout = server.notes[0]
    assert (app, replaces, title, body) == ("Harbor", 0, "Title", "a&lt;b")
    assert actions == ["default", "Open", "do", "Do it"]
    assert hints["desktop-entry"] == "com.harbor.assistant"
    assert notifier.seen("k1") and not notifier.seen("nope")
    assert "k1" in KeyStore(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_the_same_key_replaces_the_earlier_one(notes):
    server, notifier, *_ = notes
    assert send(notifier, "k1", "Title again", "x", info={"n": 1}) is True
    assert server.notes[1][1] == 1


def test_a_click_carries_the_activation_token(notes):
    server, _notifier, acted, _path = notes
    server.emit("ActivationToken", (1, "tok"))
    server.emit("ActionInvoked", (1, "default"))
    assert pump(lambda: acted)
    assert acted[0] == ("k1", "default", {"n": 1, "activation_token": "tok"})
    server.emit("ActionInvoked", (1, "do"))
    assert pump(lambda: len(acted) == 2)
    assert acted[1] == ("k1", "do", {"n": 1})


def test_a_closed_notification_is_not_replaced_next_time(notes):
    server, notifier, *_ = notes
    server.emit("NotificationClosed", (1, 2), "(uu)")
    pump(lambda: False, 0.3)
    assert send(notifier, "k1", "Back", "x") is True
    assert server.notes[-1][1] == 0


def test_withdraw_closes_it(notes):
    server, notifier, *_ = notes
    send(notifier, "k2", "Later", "x")
    number = server.next_id - 1
    notifier.withdraw("k2")
    assert pump(lambda: number in server.closed)


def test_a_reset_takes_back_what_is_shown_and_what_is_on_its_way(notes):
    server, notifier, acted, path = notes
    send(notifier, "shown", "Dentist", "x")
    shown, late = server.next_id - 1, []
    notifier.send("late", "Dentist", "x", done=late.append)
    notifier.forget()
    assert pump(lambda: {shown, shown + 1} <= set(server.closed)) and late == [False]
    assert not path.exists() and not notifier.seen("late")
    before = len(acted)
    server.emit("ActionInvoked", (shown + 1, "default"))
    pump(lambda: False, 0.3)
    assert len(acted) == before, "its button leads nowhere"
    assert send(notifier, "after", "Back", "x") is True and notifier.seen("after")


def test_a_server_without_actions_or_markup_gets_plain_text(buses, notes, tmp_path):
    server, *_ = notes
    server.caps = []
    plain = Notifier(buses[0], act=lambda *_: None, remember=KeyStore(tmp_path / "plain.json"))
    try:
        assert send(plain, "k3", "T", "a<b", actions=[("do", "Do")]) is True
        assert server.notes[-1][4] == "a<b" and server.notes[-1][5] == []
    finally:
        plain.close()
        server.caps = ["actions", "body-markup"]


def test_a_dbus_error_is_a_failed_delivery(notes):
    server, notifier, *_ = notes
    server.fail = True
    assert send(notifier, "k4", "T", "x") is False
    assert not notifier.seen("k4")
    server.fail = False


def test_no_server_is_a_failed_delivery(buses, notes, tmp_path):
    server, *_ = notes
    server.stop()
    lonely = Notifier(buses[0], act=lambda *_: None, remember=KeyStore(tmp_path / "a" / "b.json"))
    try:
        assert send(lonely, "k5", "T", "x") is False
        assert not lonely.seen("k5")
    finally:
        lonely.close()
        server.start()
