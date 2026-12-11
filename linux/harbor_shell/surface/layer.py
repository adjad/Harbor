"""Layer-shell: the card and its top-edge sensor on compositors that offer wlr-layer-shell.

`preload()` must run before anything imports `gi`: gtk4-layer-shell works by being loaded ahead of
libwayland-client. Nothing is put in the environment, so programs Harbor starts are not affected."""
from __future__ import annotations

import ctypes
import os
import time
from pathlib import Path
from typing import Any, Callable

from .dwell import Dwell

LIBRARY = "libgtk4-layer-shell.so.0"
SENSOR_WIDTH, SENSOR_HEIGHT = 240, 2
GAP = 8
"""Space between the desktop's bar and the card."""
_loaded = False


def preload(own: str | os.PathLike | None = None) -> bool:
    """Loads the desktop's library, or Harbor's own copy in `own` where the distribution has none."""
    global _loaded
    if not os.environ.get("WAYLAND_DISPLAY"):
        return False
    for name in (LIBRARY, str(Path(own) / LIBRARY) if own else ""):
        if not name:
            continue
        try:
            ctypes.CDLL(name, mode=ctypes.RTLD_GLOBAL)
        except OSError:
            continue
        _loaded = True
        if own and (Path(own) / "girepository-1.0").is_dir():
            try:
                import gi

                gi.require_version("GIRepository", "2.0")
                from gi.repository import GIRepository
            except (ImportError, ValueError):
                return True         # PyGObject is missing: cli.py says so next

            GIRepository.Repository.prepend_search_path(str(Path(own) / "girepository-1.0"))
            GIRepository.Repository.prepend_library_path(str(own))
        return True
    return False


def loaded() -> bool:
    return _loaded


def library() -> Any:
    """The bindings when this compositor offers layer-shell, else None. Needs a display."""
    if not _loaded:
        return None
    try:
        import gi

        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell
    except (ImportError, ValueError):
        return None
    return Gtk4LayerShell if Gtk4LayerShell.is_supported() else None


class LayerPlacement:
    rung = "layer-shell"
    sentence = "Harbor opens at the top of the screen. Rest the pointer at the top edge, or use the shortcut."

    def __init__(self, lib: Any):
        self.lib = lib
        self._on_demand = lib.get_protocol_version() >= 4
        self.window: Any = None

    def prepare(self, window: Any) -> None:
        L = self.lib
        self.window = window
        L.init_for_window(window)
        L.set_namespace(window, "harbor-card")
        L.set_layer(window, L.Layer.OVERLAY)
        L.set_anchor(window, L.Edge.TOP, True)
        L.set_margin(window, L.Edge.TOP, GAP)
        L.set_exclusive_zone(window, 0)
        L.set_keyboard_mode(window, L.KeyboardMode.NONE)

    def open(self, monitor: Any, keyboard: str) -> None:
        self.lib.set_monitor(self.window, monitor)      # None: the compositor's active screen
        self.keyboard(keyboard)
        self.window.present()

    def keyboard(self, mode: str) -> None:
        modes = self.lib.KeyboardMode
        wanted = {"none": modes.NONE, "exclusive": modes.EXCLUSIVE,
                  "on-demand": modes.ON_DEMAND if self._on_demand else modes.NONE}[mode]
        self.lib.set_keyboard_mode(self.window, wanted)

    def resized(self, width: int, height: int) -> None:
        pass        # anchored to the top edge, centred by the compositor

    def close(self) -> None:
        self.window.set_visible(False)


class LayerEdge:
    """A strip two pixels tall at the top middle of every screen. Resting on it opens the card."""

    def __init__(self, lib: Any, push: Callable[[Any], None], enabled: Callable[[], bool]):
        self.lib, self.push, self.enabled = lib, push, enabled
        self._windows: list[Any] = []
        self._monitors: Any = None
        self._dwell = Dwell()
        self._timer = 0
        self._over: Any = None

    def start(self) -> None:
        from gi.repository import Gdk

        self._monitors = Gdk.Display.get_default().get_monitors()
        self._monitors.connect("items-changed", lambda *_: self._rebuild())
        self._rebuild()

    def stop(self) -> None:
        for window in self._windows:
            window.destroy()
        self._windows.clear()

    def _rebuild(self) -> None:
        self.stop()
        for i in range(self._monitors.get_n_items()):
            self._windows.append(self._strip(i, self._monitors.get_item(i)))

    def _strip(self, index: int, monitor: Any) -> Any:
        from gi.repository import Gtk

        L = self.lib
        area = Gtk.Box(accessible_role=Gtk.AccessibleRole.PRESENTATION)
        area.set_size_request(SENSOR_WIDTH, SENSOR_HEIGHT)
        window = Gtk.Window(child=area, decorated=False, resizable=False, css_classes=["h-sensor"])
        L.init_for_window(window)
        L.set_namespace(window, "harbor-edge")
        L.set_layer(window, L.Layer.TOP)        # full-screen windows cover it
        L.set_anchor(window, L.Edge.TOP, True)
        L.set_exclusive_zone(window, -1)        # over the desktop's bar, not under it
        L.set_keyboard_mode(window, L.KeyboardMode.NONE)
        L.set_monitor(window, monitor)
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_: self._moved(index, monitor))
        motion.connect("motion", lambda *_: self._moved(index, monitor))
        motion.connect("leave", lambda *_: self._moved(None, None))
        window.add_controller(motion)
        window.present()
        return window

    def card_closed(self) -> None:
        self._dwell.did_collapse(self._over is not None)

    def _moved(self, index: int | None, monitor: Any) -> None:
        self._over = (index, monitor) if index is not None else None
        if self._dwell.moved(time.monotonic(), index, False, self.enabled()) == "begin":
            self._wait()

    def _wait(self) -> None:
        from gi.repository import GLib

        left = self._dwell.remaining(time.monotonic())
        if left is not None and not self._timer:
            self._timer = GLib.timeout_add(int(left * 1000) + 1, self._due)

    def _due(self) -> bool:
        self._timer = 0
        zone = self._over[0] if self._over else None
        if self._dwell.due(time.monotonic(), zone, False, self.enabled()) is not None:
            self.push(self._over[1])
        elif zone is not None:
            self._wait()
        return False
