"""Hotkeys, the edge dwell and the X11 layouts: the parts that need no display."""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))

from harbor_shell.surface import hotkeys as hk  # noqa: E402
from harbor_shell.surface import xlib  # noqa: E402
from harbor_shell.surface.dwell import Dwell, Rect, edge_zone, has_screen_above  # noqa: E402
from harbor_shell.surface.xlib import Event  # noqa: E402

Keys = hk.Keys


def test_the_four_actions_and_their_default_keys():
    assert hk.ACTIONS == ("ask", "voice", "look", "search")
    assert [hk.LABELS[a] for a in hk.ACTIONS] == ["Ask Harbor", "Ask by voice", "Look at the screen", "Search"]
    assert [hk.DEFAULTS[a].words() for a in hk.ACTIONS] == [
        "Ctrl+Alt+Space", "Ctrl+Alt+Shift+Space", "Ctrl+Alt+L", "Ctrl+Alt+F"]
    assert len({hk.DEFAULTS[a] for a in hk.ACTIONS}) == 4


def test_keys_move_between_every_spelling():
    ask = hk.DEFAULTS["ask"]
    assert ask.gtk() == "<Control><Alt>space"
    assert ask.portal() == "CTRL+ALT+space"
    assert ask.x() == (0x20, 4 | 8)
    for text in ("<Control><Alt>space", "<Primary><Mod1>space", "<ctrl><alt>SPACE", "CTRL+ALT+space",
                 "Ctrl+Alt+Space", "ctrl+alt+space"):
        assert Keys.parse(text) == ask, text
    voice = Keys.parse("<Control><Alt><Shift>space")
    assert voice.x() == (0x20, 4 | 8 | 1) and voice.words() == "Ctrl+Alt+Shift+Space"
    assert Keys.from_x(*voice.x()) == voice
    assert Keys.from_x(ord("l"), 4 | 8) == hk.DEFAULTS["look"]
    f5 = Keys.parse("<Super>F5")
    assert f5.x() == (0xFFC2, 64) and f5.portal() == "LOGO+F5" and f5.words() == "Super+F5"
    assert Keys.from_x(*f5.x()) == f5
    assert Keys.parse("<Shift><Control>Page_Up").words() == "Ctrl+Shift+Page Up"
    assert Keys.parse("<Control>L") == Keys.parse("<Control>l")


def test_text_that_is_not_keys_is_refused():
    for text in ("", "<Weird>a", "<Control>", "CTRL+", "<Control>two words"):
        assert Keys.parse(text) is None, text
    assert Keys.from_x(0x1234567, 0) is None
    assert Keys.parse("<Control>Alt") is None
    assert Keys.parse("CTRL+NUM+ALT+space") == hk.DEFAULTS["ask"]


def test_a_key_with_no_known_keysym_is_left_to_the_server():
    odd = Keys.parse("<Control>Menu")
    assert odd.keysym() == 0 and odd.x() == (0, 4)


def test_every_desktop_gets_its_line():
    line = hk.manual_line
    assert line("sway", "ask") == "bindsym ctrl+alt+space exec harbor ctl ask"
    assert line("i3", "voice") == "bindsym ctrl+alt+shift+space exec harbor ctl voice"
    assert line("Hyprland", "look") == "bind = CTRL ALT, l, exec, harbor ctl look"
    assert line("niri", "search") == 'Ctrl+Alt+F { spawn "harbor" "ctl" "search"; }'
    for desktop, place in (("COSMIC", "Spawn"), ("XFCE", "Application Shortcuts"), ("MATE", "Keyboard Shortcuts"),
                           ("X-Cinnamon", "Custom Shortcuts"), ("KDE", "System Settings"),
                           ("ubuntu:GNOME", "Custom Shortcuts")):
        text = line(desktop, "ask", "wayland")
        assert place in text and "harbor ctl ask" in text and "Ctrl+Alt+Space" in text, desktop
    assert "window manager" in line("", "ask", "x11") and "compositor" in line("Weston", "ask", "wayland")
    for desktop in ("sway", "kde", "gnome", "weird"):
        for action in hk.ACTIONS:
            text = line(desktop, action, "")
            assert f"harbor ctl {action}" in text
            for banned in ("Mac", "notch", "Apple", "Option", "Cmd"):
                assert banned not in text


def test_the_desktop_name_is_found_in_a_list():
    assert hk.desktop_name("ubuntu:GNOME") == "gnome"
    assert hk.desktop_name("X-Cinnamon") == "cinnamon"
    assert hk.desktop_name("KDE") == "kde" and hk.desktop_name("") == "other"


def test_portal_paths_and_entries():
    assert hk.request_path(":1.42", "harbor_ab") == "/org/freedesktop/portal/desktop/request/1_42/harbor_ab"
    assert hk.new_token() != hk.new_token() and hk.new_token("session").startswith("session_")
    entries = hk.shortcut_entries({a: hk.DEFAULTS[a] for a in hk.ACTIONS}, ["ask", "look"])
    assert entries == [("ask", {"description": "Ask Harbor", "preferred_trigger": "CTRL+ALT+space"}),
                       ("look", {"description": "Look at the screen", "preferred_trigger": "CTRL+ALT+l"})]
    assert hk.parse_shortcuts([("ask", {"trigger_description": "Ctrl+Alt+Space", "description": "x"}),
                               ("look", {"description": "x"})]) == {"ask": "Ctrl+Alt+Space", "look": ""}


# ---- the dwell

def test_a_pointer_brushing_past_does_not_open():
    d = Dwell()
    assert d.moved(0.0, 0, False, True) == "begin"
    assert d.moved(0.05, None, False, True) == "cancel"
    assert d.due(1.0, None, False, True) is None
    assert d.remaining(1.0) is None


def test_a_held_button_never_begins_or_opens():
    d = Dwell()
    assert d.moved(0.0, 0, True, True) == "none"
    assert not d.should_open(0, True, True)
    assert d.remaining(0.0) is None
    d.moved(0.0, 0, False, True)
    assert d.due(0.5, 0, True, True) is None, "a button went down during the dwell"


def test_an_open_card_ignores_the_zone():
    d = Dwell()
    assert d.moved(0.0, 0, False, False) == "none"
    assert d.moved(0.0, None, False, False) == "cancel"


def test_it_opens_after_the_dwell_and_only_once():
    d = Dwell()
    assert d.dwell == 0.2
    assert d.moved(10.0, 1, False, True) == "begin"
    assert d.moved(10.1, 1, False, True) == "begin"
    assert abs(d.remaining(10.1) - 0.1) < 1e-9, "more motion does not restart the wait"
    assert d.due(10.19, 1, False, True) is None
    assert d.due(10.2, 1, False, True) == 1
    assert d.due(10.3, 1, False, True) is None
    assert d.moved(10.3, 1, False, False) == "none"


def test_moving_to_another_screen_restarts_the_wait():
    d = Dwell()
    d.moved(0.0, 0, False, True)
    d.moved(0.15, 1, False, True)
    assert d.due(0.25, 1, False, True) is None
    assert d.due(0.35, 1, False, True) == 1
    d.moved(1.0, 0, False, True)
    assert d.due(1.3, 1, False, True) is None, "the pointer is no longer where the wait began"


def test_a_pointer_resting_after_a_close_must_leave_first():
    d = Dwell()
    d.did_collapse(True)
    assert d.moved(0.0, 0, False, True) == "none"
    assert not d.should_open(0, False, True)
    d.moved(0.1, None, False, True)
    assert d.moved(0.2, 0, False, True) == "begin"
    assert d.should_open(0, False, True)
    away = Dwell()
    away.did_collapse(False)
    assert away.moved(0.0, 0, False, True) == "begin"


# ---- where the edge is

TWO = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1280, 1024)]
STACKED = [Rect(0, 0, 1920, 1080), Rect(0, 1080, 1920, 1080)]


def test_the_zone_is_the_top_row_near_the_middle():
    assert edge_zone(960, 0, TWO) == 0
    assert edge_zone(960, 1, TWO) == 0
    assert edge_zone(960, 2, TWO) is None
    assert edge_zone(960 + 120, 0, TWO) == 0 and edge_zone(960 + 121, 0, TWO) is None
    assert edge_zone(960 - 120, 0, TWO) == 0 and edge_zone(960 - 121, 0, TWO) is None
    assert edge_zone(1920 + 640, 0, TWO) == 1
    assert edge_zone(100, 0, TWO) is None


def test_a_screen_with_another_above_has_no_zone():
    assert has_screen_above(1, STACKED) and not has_screen_above(0, STACKED)
    assert edge_zone(960, 1080, STACKED) is None
    assert edge_zone(960, 0, STACKED) == 0
    side = [Rect(0, 0, 1000, 800), Rect(1000, 0, 1000, 800)]
    assert not has_screen_above(1, side)
    offset = [Rect(0, 0, 1000, 800), Rect(1000, 800, 1000, 600)]
    assert not has_screen_above(1, offset), "next to it, not above it"
    shifted = [Rect(0, 0, 3000, 800), Rect(1200, 800, 1000, 600)]
    assert has_screen_above(1, shifted)


# ---- X layouts (64-bit)

def test_the_x_structs_have_the_c_layout():
    if ctypes.sizeof(ctypes.c_long) != 8:
        return
    assert ctypes.sizeof(xlib.XEvent) == 192
    assert ctypes.sizeof(xlib.XKeyEvent) == 96 and xlib.XKeyEvent.state.offset == 80 and xlib.XKeyEvent.keycode.offset == 84
    assert ctypes.sizeof(xlib.XPropertyEvent) == 64 and xlib.XPropertyEvent.atom.offset == 40
    assert xlib.XClientMessageEvent.message_type.offset == 40 and xlib.XClientMessageEvent.format.offset == 48
    assert xlib.XClientMessageEvent.data.offset == 56 and ctypes.sizeof(xlib.XClientMessageEvent) == 96
    assert xlib.XGenericEventCookie.extension.offset == 32 and xlib.XGenericEventCookie.evtype.offset == 36
    assert xlib.XGenericEventCookie.data.offset == 48
    assert ctypes.sizeof(xlib.XErrorEvent) == 40 and xlib.XErrorEvent.error_code.offset == 32
    assert ctypes.sizeof(xlib.XWMHints) == 56 and xlib.XWMHints.input.offset == 8
    assert ctypes.sizeof(xlib.XIEventMask) == 16 and xlib.XIEventMask.mask.offset == 8


def test_opening_without_a_server_says_so():
    import os
    old = os.environ.pop("DISPLAY", None)
    try:
        try:
            xlib.XDisplay().open("")
        except xlib.XUnavailable as error:
            assert str(error)
        else:
            raise AssertionError("opened a display that is not there")
    finally:
        if old is not None:
            os.environ["DISPLAY"] = old


# ---- the chain, with a pretend X server

class FakeX:
    def __init__(self, taken=()):
        self.taken, self.grabbed, self.listener = set(taken), [], None

    def listen(self, fn):
        self.listener = fn
        return lambda: setattr(self, "listener", None)

    def keysym(self, name):
        return ord(name)

    def keycode(self, keysym):
        return keysym + 100

    def grab_key(self, keycode, mask):
        if (keycode, mask) in self.taken:
            return False
        self.grabbed.append((keycode, mask))
        return True

    def ungrab_key(self, keycode, mask):
        self.grabbed.remove((keycode, mask))


def test_x11_rows_say_which_keys_are_taken():
    x = FakeX(taken={(0x20 + 100, 4 | 8)})
    chain = hk.Hotkeys(xdisplay=x, desktop="XFCE", session_type="x11")
    told = []
    chain.changed = lambda: told.append(1)
    chain.start()
    rows = {r["id"]: r for r in chain.rows()}
    assert chain.backend == "x11" and told
    assert rows["ask"]["state"] == "failed" and "Another program" in rows["ask"]["detail"]
    assert rows["voice"]["state"] == "on" and rows["voice"]["keys"] == "Ctrl+Alt+Shift+Space"
    assert set(rows["look"]) == {"id", "label", "keys", "state", "detail"}
    x.taken.clear()
    chain.bind()
    assert {r["id"]: r["state"] for r in chain.rows()} == dict.fromkeys(hk.ACTIONS, "on")


def test_a_grabbed_key_fires_its_action_whatever_the_lock_keys_say():
    x = FakeX()
    chain = hk.Hotkeys(xdisplay=x)
    got = []
    chain.fired = lambda action, token: got.append((action, token))
    chain.start()
    code = ord("l") + 100
    for lock in (0, 2, 16, 18):
        x.listener(Event("key", keycode=code, state=4 | 8 | lock))
    x.listener(Event("key", keycode=code, state=4))
    x.listener(Event("property", name="_NET_ACTIVE_WINDOW"))
    assert got == [("look", "")] * 4
    chain.stop()
    assert x.grabbed == [] and x.listener is None


def test_picking_other_keys_regrabs_and_saves():
    x = FakeX()
    saved = []
    chain = hk.Hotkeys(xdisplay=x, save=lambda a, k: saved.append((a, k)))
    chain.start()
    notes = []
    chain._picked("look", Keys.parse("<Control><Alt>k"), lambda note="": notes.append(note))
    assert saved == [("look", "<Control><Alt>k")] and notes == [""]
    assert (ord("k") + 100, 12) in x.grabbed and (ord("l") + 100, 12) not in x.grabbed
    chain._picked("look", hk.DEFAULTS["ask"], lambda note="": notes.append(note))
    assert "already uses" in notes[-1] and len(saved) == 1
    x.taken.add((ord("j") + 100, 12))
    chain._picked("look", Keys.parse("<Control><Alt>j"), lambda note="": notes.append(note))
    assert "Another program" in notes[-1] and chain.keys()["look"] == Keys.parse("<Control><Alt>k")
    assert (ord("k") + 100, 12) in x.grabbed


def test_with_nothing_else_the_rows_carry_the_line():
    chain = hk.Hotkeys(desktop="sway", session_type="wayland")
    chain.start()
    rows = chain.rows()
    assert chain.backend == "manual" and {r["state"] for r in rows} == {"manual"}
    assert rows[0]["detail"] == "bindsym ctrl+alt+space exec harbor ctl ask"
    chain.set_from_extension(True)
    assert chain.backend == "extension" and {r["state"] for r in chain.rows()} == {"on"}
    chain.set_from_extension(False)
    assert chain.backend == "manual"


def test_chosen_keys_replace_the_defaults():
    chain = hk.Hotkeys(chosen={"ask": "<Super>space", "look": "nonsense words"})
    assert chain.keys()["ask"].words() == "Super+Space" and chain.keys()["look"] == hk.DEFAULTS["look"]


# ---- an ordinary window that cannot be moved

def test_a_plain_window_never_grows_past_the_bottom_of_the_screen():
    from harbor_shell.surface.placement import GnomePlacement, WindowPlacement, X11Placement

    for screen, opened in ((600, 248), (900, 248), (1080, 700)):
        top = (screen - opened) // 2
        assert top + WindowPlacement().tallest(screen, opened) <= screen
    for at_the_top in (GnomePlacement(None), X11Placement(None)):
        assert at_the_top.tallest(600, 248) == 600


def test_the_session_bus_is_found_as_the_bus_itself_names_it():
    from harbor_shell.surface.portal_bus import bus_socket

    def at(address, **more):
        return bus_socket({"DBUS_SESSION_BUS_ADDRESS": address, **more})

    assert at("unix:path=/run/user/1000/bus") == "/run/user/1000/bus"
    assert at("unix:path=/tmp/a%20b,guid=0f") == "/tmp/a b"
    assert at("unix:abstract=/tmp/dbus-x,guid=0f") == "\0/tmp/dbus-x"
    assert at("tcp:host=localhost,port=1;unix:path=/b") == "/b"
    assert at("unixexec:path=ssh", XDG_RUNTIME_DIR="/run/user/1000") is None
    assert bus_socket({"XDG_RUNTIME_DIR": "/run/user/1000"}) == "/run/user/1000/bus"
    assert bus_socket({}) is None
