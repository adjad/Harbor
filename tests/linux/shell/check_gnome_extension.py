"""Harbor's side of the GNOME extension, on a private bus: who may speak as the extension, and an old one."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_tray import own, pump  # noqa: E402
from gi.repository import Gio, GLib  # noqa: E402

from harbor_shell.surface import gnome  # noqa: E402

MENU = '<method name="SetMenu"><arg type="a(ss)" direction="in"/></method>'


class Shell:
    """A program that serves the extension's object. `called` is what Harbor asked of it."""

    def __init__(self, address, methods=""):
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        self.bus, self.called = Gio.DBusConnection.new_for_address_sync(address, flags, None, None), []
        xml = f'<node><interface name="{gnome.SHELL_IFACE}"><method name="GrabKeys"><arg type="b" direction="in"/></method>' \
              f"{methods}</interface></node>"
        self.bus.register_object(gnome.SHELL_PATH, Gio.DBusNodeInfo.new_for_xml(xml).lookup_interface(gnome.SHELL_IFACE),
                                 self._call, None, None)

    def _call(self, _conn, _sender, _path, _iface, method, params, invocation):
        self.called.append((method, *params.unpack()))
        invocation.return_value(None)

    def emit(self, to, row):
        self.bus.emit_signal(to, gnome.SHELL_PATH, gnome.SHELL_IFACE, "MenuChosen", GLib.Variant("(s)", (row,)))


@pytest.fixture
def desk():
    daemon = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
    daemon.up()
    address, opened = daemon.get_bus_address(), []

    def program(methods=""):
        opened.append(Shell(address, methods))
        return opened[-1]

    mine = program()
    heard = {"chosen": [], "changed": []}
    ext = gnome.GnomeExtension(mine.bus, edge=lambda *_: None, key=lambda *_: None, button=lambda *_: None,
                               chosen=heard["chosen"].append, changed=heard["changed"].append)
    yield ext, heard, program, mine.bus.get_unique_name()
    ext.close()
    for each in opened:
        each.bus.close_sync(None)
    daemon.down()


def menu(ext):
    said = []
    ext.set_menu([("quit", "Quit Harbor")], said.append)
    assert pump(lambda: said)
    return said[0]


def test_only_gnome_shell_itself_is_the_extension(desk):
    ext, heard, program, me = desk
    shell, stranger = program(MENU), program(MENU)
    own(shell.bus, "org.gnome.Shell")
    taken = own(stranger.bus, gnome.SHELL_NAME)
    assert not pump(lambda: ext.present, 1) and heard["changed"] == []
    assert menu(ext) is False and stranger.called == [], "the status icon would go for it"
    stranger.emit(me, "quit")
    assert not pump(lambda: heard["chosen"], 0.5)
    Gio.bus_unown_name(taken)
    real = own(shell.bus, gnome.SHELL_NAME)
    assert pump(lambda: ext.present) and heard["changed"] == [True]
    assert menu(ext) is True and shell.called == [("SetMenu", [("quit", "Quit Harbor")])]
    stranger.emit(me, "quit")
    assert not pump(lambda: heard["chosen"], 0.5), "a signal from anyone else is not a press"
    shell.emit(me, "quit")
    assert pump(lambda: heard["chosen"] == ["quit"])
    Gio.bus_unown_name(real)
    assert pump(lambda: not ext.present) and heard["changed"] == [True, False]


def test_without_gnome_nobody_is_the_extension(desk):
    ext, heard, program, _me = desk
    own(program(MENU).bus, gnome.SHELL_NAME)
    assert not pump(lambda: ext.present, 1) and heard["changed"] == []


def test_an_older_extension_has_no_menu(desk):
    ext, _heard, program, _me = desk
    shell = program()
    own(shell.bus, "org.gnome.Shell")
    own(shell.bus, gnome.SHELL_NAME)
    assert pump(lambda: ext.present) and menu(ext) is False
