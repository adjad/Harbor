"""Saves a window's own drawing to a PNG, with no screenshot tool and on any display server."""
from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import GLib, Graphene, Gtk  # noqa: E402


def settle(milliseconds: int = 400) -> None:
    """Runs the main loop for a while, so layout and transitions finish."""
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()


QUIET_MS = 50
"""How long the main loop must have had nothing to do before `quiet` calls the drawing done."""


def quiet(most_ms: int = 400, ready=lambda: True) -> None:
    """Runs the main loop until it has had nothing to do for QUIET_MS, or for `most_ms` at most. Unlike
    `settle` it does not wait out the time when layout and drawing finish sooner: a picture whose page
    is ready takes a few frames, not the whole wait. `ready()` must also hold, for a window to be on
    the screen, say."""
    context = GLib.MainContext.default()
    now = time.monotonic()
    end, calm = now + most_ms / 1000, now
    while now < end:
        if context.iteration(False):
            calm = time.monotonic()
        elif now - calm >= QUIET_MS / 1000 and ready():
            return
        else:
            time.sleep(0.002)
        now = time.monotonic()


def fit(window: Gtk.Window) -> None:
    """Gives a window the height its content has now; by itself it keeps the one it opened with."""
    child = window.get_child()
    width = child.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
    window.set_default_size(width, child.measure(Gtk.Orientation.VERTICAL, width)[1])
    quiet()


def save(window: Gtk.Window, path: str, scale: float = 2.0) -> tuple[int, int]:
    """Draws `window` at `scale` into `path` and returns the size in pixels."""
    width, height = window.get_width(), window.get_height()
    if not width or not height:
        raise RuntimeError("the window has not been laid out yet")
    snapshot = Gtk.Snapshot()
    snapshot.scale(scale, scale)
    Gtk.WidgetPaintable.new(window).snapshot(snapshot, width, height)
    node = snapshot.to_node()
    if node is None:
        raise RuntimeError("the window drew nothing")
    area = Graphene.Rect().init(0, 0, width * scale, height * scale)
    texture = window.get_native().get_renderer().render_texture(node, area)
    if not texture.save_to_png(path):
        raise RuntimeError(f"could not write {path}")
    return texture.get_width(), texture.get_height()
