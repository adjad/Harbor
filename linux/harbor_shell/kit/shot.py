"""Saves a window's own drawing to a PNG, with no screenshot tool and on any display server."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import GLib, Graphene, Gtk  # noqa: E402


def settle(milliseconds: int = 400) -> None:
    """Runs the main loop for a while, so layout and transitions finish."""
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()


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
