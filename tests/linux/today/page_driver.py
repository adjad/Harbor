"""Opens a page from one of its picture scenes on a real display, and finds and presses what is on it.

Uses the display there is, or starts its own Xvfb. Imported by the check_*.py files here.
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "linux"), str(ROOT)]

if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
    from tests.linux.harness.displays import X11Display

    _folder = Path(tempfile.mkdtemp(prefix="harbor-screen-"))
    _display = X11Display(_folder)
    atexit.register(shutil.rmtree, _folder, True)
    atexit.register(_display.stop)
    os.environ.update(_display.env)
    os.environ.pop("WAYLAND_DISPLAY", None)
os.environ.setdefault("GTK_A11Y", "none")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from harbor_shell.kit import shot, theme, widgets as w  # noqa: E402
from harbor_shell.kit.fake import FakeContext  # noqa: E402

assert Gtk.init_check()
look = theme.install(portal=False)
look.set(reduced_motion=True)


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


class Opened:
    """A page on screen. `words()` is its visible text; `press(title)` presses the button with that
    title or tooltip."""

    def __init__(self, spec, scene, *, wide: bool = False):
        self.ctx = FakeContext(spec, wide=wide)
        result = scene(self.ctx)
        self.page = spec.build(self.ctx)
        self.window = Gtk.Window(child=w.Pinned(w.vbox(self.page, css="harbor h-surface"), 808 if wide else 608),
                                 decorated=False)
        self.window.present()
        self.ctx.show(**(result if isinstance(result, dict) else {}))
        self.settle()
        if callable(result):
            result(self.page)
            self.settle()

    def walk(self):
        return walk(self.page)

    def settle(self) -> None:
        shot.settle(150)

    def words(self, part: Gtk.Widget | None = None) -> str:
        return "\n".join(x.get_text() for x in walk(part or self.page) if isinstance(x, Gtk.Label) and x.get_mapped())

    def buttons(self, title: str) -> list[Gtk.Button]:
        return [b for b in walk(self.page) if isinstance(b, Gtk.Button) and b.get_mapped() and (
            getattr(b, "text_label", None) and b.text_label.get_label() == title or b.get_tooltip_text() == title)]

    def ready(self, title: str, number: int = 0) -> Gtk.Button:
        """The button with that title, once it is drawn and no longer looks dimmed, as a person would wait for it.
        Pages redraw on an idle callback, so a button a press just asked for may not be there yet."""
        found: list[Gtk.Button] = []
        for _ in range(60):
            found = self.buttons(title)
            if len(found) > number and not found[number].has_css_class("waiting"):
                return found[number]
            shot.settle(50)
        assert len(found) > number, f"{title!r}: {len(found)} buttons on the page"
        raise AssertionError(f"{title!r} still waits")

    def press(self, title: str, number: int = 0) -> None:
        button = self.ready(title, number)
        assert button.is_sensitive(), f"{title!r} can't be pressed"
        button.emit("clicked")
        self.settle()

    def close(self) -> None:
        self.ctx.hide()
        self.window.destroy()
