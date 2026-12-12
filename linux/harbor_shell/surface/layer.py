"""Layer-shell: the card at the top of the screen on compositors that offer wlr-layer-shell.

`preload()` must run before anything imports `gi`: gtk4-layer-shell works by being loaded ahead of
libwayland-client. Nothing is put in the environment, so programs Harbor starts are not affected."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
from typing import Any

LIBRARY = "libgtk4-layer-shell.so.0"
GAP = 0
"""None: the card meets the desktop's bar, or the screen's top where there is no bar."""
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
    sentence = "Harbor opens at the top of the screen, from its shortcut, the harbor command or its icon."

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

