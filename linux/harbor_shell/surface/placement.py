"""Which way the card reaches the top of the screen, and the two that need no help: X11 and the
plain window. Layer-shell is in `layer.py`, GNOME's extension in `gnome.py`."""
from __future__ import annotations

import os
from typing import Any, Mapping

from . import layer

TITLE = "Harbor card"
"""The GNOME extension finds the card by this title and the application id."""


def is_x11_session(environ: Mapping[str, str] = os.environ) -> bool:
    """A real X11 desktop. Under Wayland's X server Harbor could not see the pointer or place itself."""
    return bool(environ.get("DISPLAY")) and not environ.get("WAYLAND_DISPLAY") \
        and environ.get("XDG_SESSION_TYPE") != "wayland"


class WindowPlacement:
    """An ordinary window: every desktop has this."""

    rung = "window"
    sentence = ("This desktop doesn't let apps place themselves at the top of the screen, so Harbor opens as a "
                "window. The shortcut and the status icon open it.")

    def __init__(self, sentence: str = ""):
        self.sentence = sentence or self.sentence
        self.window: Any = None

    def prepare(self, window: Any) -> None:
        self.window = window

    def open(self, monitor: Any, keyboard: str) -> None:
        self.window.present()

    def keyboard(self, mode: str) -> None:
        pass        # the desktop decides

    def tallest(self, screen: int, opened: int) -> int:
        """How tall the card may grow on a `screen` this tall after opening `opened` tall. Desktops
        put a new window in the middle or higher, keep its top where it is and let it grow down."""
        return (screen + opened) // 2

    def resized(self, width: int, height: int) -> None:
        pass

    def close(self) -> None:
        self.window.set_visible(False)


class GnomePlacement(WindowPlacement):
    rung = "gnome"
    sentence = "Harbor's GNOME extension places it at the top of the screen."

    def __init__(self, extension: Any):
        super().__init__()
        self.extension = extension

    def tallest(self, screen: int, opened: int) -> int:
        return screen

    def open(self, monitor: Any, keyboard: str) -> None:
        self.window.present()
        self.extension.place(monitor if isinstance(monitor, int) else -1, keyboard != "none")

    def close(self) -> None:
        self.extension.clear()
        self.window.set_visible(False)


class X11Placement(WindowPlacement):
    rung = "x11"
    sentence = "Harbor opens at the top of the screen. Rest the pointer at the top edge, or use the shortcut."

    def __init__(self, xdisplay: Any):
        super().__init__()
        self.xd = xdisplay
        self._before = 0
        self._area = None

    def _xid(self) -> int:
        return self.window.get_surface().get_xid()

    def _scale(self) -> int:
        return self.window.get_scale_factor()

    def tallest(self, screen: int, opened: int) -> int:
        return screen

    def prepare(self, window: Any) -> None:
        super().prepare(window)
        window.realize()
        self.xd.set_type(self._xid(), "UTILITY")
        self.xd.set_states(self._xid(), ["ABOVE", "STICKY", "SKIP_TASKBAR", "SKIP_PAGER"], mapped=False)

    def open(self, monitor: Any, keyboard: str) -> None:
        mine = self._xid()
        active = self.xd.active_window()
        self._before = active if active != mine else 0
        self._area = self._screen(monitor)
        self.xd.set_input_hint(mine)
        if keyboard == "none":
            self.window.get_surface().set_user_time(0)      # "nobody asked for this window": no focus
        self.window.present()
        self.resized(self.window.get_width(), self.window.get_height())
        if keyboard != "none":
            self.xd.activate(mine, 0)

    def _screen(self, monitor: Any) -> Any:
        """The part of a screen the desktop's bars leave free, in the X server's pixels."""
        from gi.repository import Gdk

        screens = Gdk.Display.get_default().get_monitors()
        boxes = [screens.get_item(i).get_geometry() for i in range(screens.get_n_items())]
        scale = self._scale()
        if not isinstance(monitor, int):
            x, y, _mask = self.xd.pointer()
            monitor = next((i for i, b in enumerate(boxes) if b.x * scale <= x < (b.x + b.width) * scale
                            and b.y * scale <= y < (b.y + b.height) * scale), 0)
        box = boxes[min(monitor, len(boxes) - 1)]
        whole = (box.x * scale, box.y * scale, box.width * scale, box.height * scale)
        free = self.xd.work_area()
        if free is None:
            return whole
        # One work area covers all screens, so it only says where this one's own top bar ends.
        top = max(whole[1], free.y) if free.y < whole[1] + whole[3] // 2 else whole[1]
        return whole[0], top, whole[2], whole[3] - (top - whole[1])

    def keyboard(self, mode: str) -> None:
        if mode == "exclusive" and self.window.get_visible() and self.xd.active_window() != self._xid():
            self.xd.activate(self._xid(), 0)

    def resized(self, width: int, height: int) -> None:
        if self._area and width > 0:
            scale = self._scale()
            x, y, w, _h = self._area
            self.xd.move(self._xid(), x + (w - width * scale) // 2, y + layer.GAP * scale)

    def close(self) -> None:
        had_keyboard = self.xd.active_window() in (self._xid(), 0)
        self.window.set_visible(False)
        # The keyboard goes back to what had it, unless the person has already moved on.
        if had_keyboard and self._before:
            self.xd.activate(self._before, 0)
        self._before = 0
