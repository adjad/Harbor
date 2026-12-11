"""The X11 layer on a real server: Xvfb with openbox, both started here. Needs xdotool and python3-gi.
Named check_* because the service's test environment has no X; .github/workflows/linux-shell.yml runs it."""
from __future__ import annotations

import atexit
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))

from gi.repository import GLib  # noqa: E402

from harbor_shell.surface.dwell import Rect  # noqa: E402
from harbor_shell.surface.edge_x11 import EdgeSensorX11  # noqa: E402
from harbor_shell.surface.hotkeys import DEFAULTS, X11Hotkeys  # noqa: E402
from harbor_shell.surface.xlib import BAD_ACCESS, CONTROL, MOD1, XDisplay  # noqa: E402

SCREEN = Rect(0, 0, 1280, 800)
CHILD = r'''
import sys, gi
gi.require_version("Gtk", "4.0")
gi.require_version("GdkX11", "4.0")
from gi.repository import Gtk, GLib, GdkX11
Gtk.init()
win = Gtk.Window(title="harbor-probe", default_width=300, default_height=200)
win.connect("map", lambda w: GLib.timeout_add(100, lambda: print(w.get_surface().get_xid(), flush=True) and False))
if "full" in sys.argv:
    win.fullscreen()
win.present()
GLib.MainLoop().run()
'''

_state: dict = {}


def _server() -> dict:
    """Xvfb, then openbox with an empty configuration (no key bindings of its own)."""
    if _state:
        return _state
    work = Path(tempfile.mkdtemp(prefix="harbor-x11-"))
    atexit.register(shutil.rmtree, work, True)
    config = work / "rc.xml"
    config.write_text('<?xml version="1.0"?><openbox_config xmlns="http://openbox.org/3.4/rc"/>')
    read, write = os.pipe()
    xvfb = subprocess.Popen(["Xvfb", "-displayfd", str(write), "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
                            pass_fds=(write,), stderr=subprocess.DEVNULL)
    os.close(write)
    display = ":" + os.read(read, 32).split(b"\n")[0].decode()
    os.close(read)
    env = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
    env.update(DISPLAY=display, GDK_BACKEND="x11", GSK_RENDERER="cairo", NO_AT_BRIDGE="1", HOME=str(work))
    openbox = subprocess.Popen(["openbox", "--config-file", str(config)], env=env, stderr=subprocess.DEVNULL)
    atexit.register(lambda: [p.terminate() for p in (openbox, xvfb)])
    _state.update(display=display, env=env, children=[])
    probe = XDisplay().open(display)
    assert wait(lambda: probe.window_manager() == "Openbox", 10), "openbox did not start"
    probe.close()
    return _state


def wait(until, seconds: float = 5.0, xds=()) -> bool:
    """Runs the main loop and reads X events until `until()` is true."""
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for xd in xds:
            xd.dispatch()
        while context.pending():
            context.iteration(False)
        if until():
            return True
        time.sleep(0.01)
    return False


def display() -> XDisplay:
    xd = XDisplay().open(_server()["display"])
    return xd


def xdotool(*args: str) -> None:
    subprocess.run(["xdotool", *args], env=_server()["env"], check=True)


def point(x: int, y: int) -> None:
    """Puts the pointer there as a mouse would. `mousemove` alone warps it, which makes no raw
    motion, so the last pixel is a real movement."""
    xdotool("mousemove", str(x), str(y + 1))
    xdotool("mousemove_relative", "--", "0", "-1")


def window(*flags: str) -> tuple[subprocess.Popen, int]:
    """A GTK window on the server; returns its process and X id once it is on screen."""
    child = subprocess.Popen([sys.executable, "-c", CHILD, *flags], env=_server()["env"], stdout=subprocess.PIPE, text=True)
    _server()["children"].append(child)
    atexit.register(child.terminate)
    ready, _, _ = select.select([child.stdout], [], [], 20)
    assert ready, "the probe window did not appear"
    return child, int(child.stdout.readline())


def test_the_server_describes_itself():
    xd = display()
    assert xd.window_manager() == "Openbox"
    # Openbox says where windows may go a moment after it starts.
    assert wait(lambda: xd.work_area() == SCREEN, 3) and len(xd.work_areas()) >= 1
    assert xd.current_desktop() == 0
    assert not xd.has_compositor()
    assert xd.atom("_NET_WM_STATE") == xd.atom("_NET_WM_STATE") and xd.atom_name(xd.atom("WM_NAME")) == "WM_NAME"
    assert xd.fd > 2
    xd.close()


def test_a_grabbed_key_arrives_with_or_without_the_lock_keys():
    xd = display()
    code = xd.keycode(xd.keysym("space"))
    assert xd.grab_key(code, CONTROL | MOD1)
    seen = []
    xd.listen(seen.append)
    xdotool("key", "ctrl+alt+space")
    assert wait(lambda: any(e.kind == "key" for e in seen), xds=[xd])
    key = next(e for e in seen if e.kind == "key")
    assert key.keycode == code and key.state & (CONTROL | MOD1) == CONTROL | MOD1
    seen.clear()
    xdotool("key", "Caps_Lock")
    xdotool("key", "ctrl+alt+space")
    xdotool("key", "Caps_Lock")
    assert wait(lambda: any(e.kind == "key" for e in seen), xds=[xd])
    xd.ungrab_key(code, CONTROL | MOD1)
    seen.clear()
    xdotool("key", "ctrl+alt+space")
    assert not wait(lambda: any(e.kind == "key" for e in seen), 0.5, xds=[xd])
    assert xd.last_error is None
    xd.close()


def test_a_key_another_connection_holds_reports_false_and_nothing_is_left_grabbed():
    first, second = display(), display()
    code = first.keycode(first.keysym("l"))
    assert first.grab_key(code, CONTROL | MOD1)
    assert second.grab_key(code, CONTROL | MOD1) is False
    assert second.last_error[0] == BAD_ACCESS
    assert second.grab_key(0, CONTROL) is False
    first.ungrab_key(code, CONTROL | MOD1)
    assert second.grab_key(code, CONTROL | MOD1) is True
    first.close()
    second.close()


def test_the_four_default_keys_fire_their_actions():
    xd = display()
    got = []
    hotkeys = X11Hotkeys(xd, lambda: dict(DEFAULTS), lambda action, token: got.append((action, token)))
    hotkeys.start()
    assert set(hotkeys.state.values()) == {"on"}
    for keys in ("ctrl+alt+space", "ctrl+alt+shift+space", "ctrl+alt+l", "ctrl+alt+f"):
        xdotool("key", keys)
    assert wait(lambda: len(got) == 4, xds=[xd])
    assert got == [("ask", ""), ("voice", ""), ("look", ""), ("search", "")]
    hotkeys.stop()
    xd.close()


def test_the_pointer_at_the_top_edge_opens_after_a_rest():
    xd = display()
    pushed = []
    sensor = EdgeSensorX11(xd, lambda: [SCREEN], pushed.append)
    sensor.start()
    assert not sensor.polling, "this server has XInput2"
    point(640, 400)
    assert not wait(lambda: pushed, 0.3, xds=[xd])
    point(640, 0)
    assert wait(lambda: pushed, 3, xds=[xd])
    assert not wait(lambda: len(pushed) > 1, 0.6, xds=[xd]), "once, until the card closes and the pointer leaves"
    sensor.stop()
    xd.close()


def test_brushing_past_and_a_pointer_left_at_the_edge_do_not_open():
    xd = display()
    pushed = []
    sensor = EdgeSensorX11(xd, lambda: [SCREEN], pushed.append)
    sensor.start()
    point(640, 400)
    point(640, 0)
    wait(lambda: False, 0.05, xds=[xd])
    point(640, 300)
    assert not wait(lambda: pushed, 0.6, xds=[xd])
    point(640, 0)
    assert wait(lambda: pushed, 3, xds=[xd])
    pushed.clear()
    sensor.card_closed()
    point(700, 0)
    assert not wait(lambda: pushed, 0.6, xds=[xd])
    point(700, 300)
    wait(lambda: False, 0.05, xds=[xd])
    point(700, 0)
    assert wait(lambda: pushed == [0], 3, xds=[xd])
    sensor.stop()
    xd.close()


def test_without_xinput2_the_edge_is_polled():
    xd = display()
    xd.select_raw_motion = lambda: False
    pushed = []
    sensor = EdgeSensorX11(xd, lambda: [SCREEN], pushed.append)
    point(640, 400)
    sensor.start()
    assert sensor.polling
    point(640, 0)
    assert wait(lambda: pushed == [0], 3, xds=[xd])
    sensor.stop()
    xd.close()


def test_the_active_window_can_be_saved_and_restored():
    xd = display()
    first, first_id = window()
    assert wait(lambda: xd.active_window() == first_id, xds=[xd])
    saved = xd.active_window()
    second, second_id = window()
    assert wait(lambda: xd.active_window() == second_id, xds=[xd])
    xd.activate(saved, 0)
    assert wait(lambda: xd.active_window() == saved, xds=[xd])
    first.terminate()
    second.terminate()
    xd.close()


def test_a_full_screen_window_keeps_the_edge_quiet():
    xd = display()
    child, window_id = window("full")
    assert wait(lambda: xd.is_fullscreen(xd.active_window()), xds=[xd])
    pushed = []
    sensor = EdgeSensorX11(xd, lambda: [SCREEN], pushed.append)
    sensor.start()
    point(640, 300)
    point(640, 0)
    assert not wait(lambda: pushed, 0.8, xds=[xd])
    child.terminate()
    assert wait(lambda: not xd.is_fullscreen(xd.active_window()), xds=[xd])
    point(640, 300)
    point(640, 0)
    assert wait(lambda: pushed == [0], 3, xds=[xd])
    sensor.stop()
    xd.close()


def test_a_window_takes_its_type_and_states():
    xd = display()
    child, window_id = window()
    xd.set_type(window_id, "UTILITY")
    assert xd.get_longs(window_id, "_NET_WM_WINDOW_TYPE") == [xd.atom("_NET_WM_WINDOW_TYPE_UTILITY")]
    xd.set_states(window_id, ["ABOVE", "STICKY"], mapped=True)
    assert wait(lambda: xd.atom("_NET_WM_STATE_ABOVE") in xd.get_longs(window_id, "_NET_WM_STATE"), xds=[xd])
    xd.set_input_hint(window_id)
    xd.move(window_id, 100, 50)
    xd.sync()
    assert xd.last_error is None
    xd.watch_root_properties()
    xd.activate(window_id, 0)
    names = []
    xd.listen(lambda e: names.append(e.name) if e.kind == "property" else None)
    assert wait(lambda: "_NET_ACTIVE_WINDOW" in names, xds=[xd]) or xd.active_window() == window_id
    child.terminate()
    xd.close()


def test_a_bad_window_is_recorded_and_not_fatal():
    xd = display()
    xd.get_longs(0x7FFFFFF, "_NET_WM_STATE")
    xd.sync()
    assert xd.last_error is not None
    assert xd.is_fullscreen(0) is False
    xd.close()
