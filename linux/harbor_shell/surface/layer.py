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


def _prepend_typelib_paths(own: Path) -> None:
    typelib_dir = own / "girepository-1.0"
    if not typelib_dir.is_dir():
        return
    try:
        import gi
    except ImportError:
        return                      # PyGObject is missing: cli.py says so next
    version_info = getattr(gi, "version_info", None)
    versions = ("2.0", "3.0") if (isinstance(version_info, tuple) and version_info < (3, 52)) else ("3.0", "2.0")
    for version in versions:
        try:
            gi.require_version("GIRepository", version)
            from gi.repository import GIRepository
        except (ImportError, ValueError):
            continue
        repo_cls = GIRepository.Repository
        if version == "3.0":
            if not hasattr(repo_cls, "dup_default"):
                continue
            repo = repo_cls.dup_default()
        else:
            default = repo_cls.get_default() if hasattr(repo_cls, "get_default") else None
            repo = default if (default is not None and hasattr(default, "prepend_search_path")) else repo_cls
        repo.prepend_search_path(str(typelib_dir))
        repo.prepend_library_path(str(own))
        return


def preload(own: str | os.PathLike | None = None) -> bool:
    """Loads the desktop's library, or Harbor's own copy in `own` where the distribution has none."""
    global _loaded
    if not os.environ.get("WAYLAND_DISPLAY"):
        return False
    candidates: list[tuple[str, bool]] = [(LIBRARY, False)]
    if own:
        candidates.append((str(Path(own) / LIBRARY), True))
    for name, bundled in candidates:
        try:
            ctypes.CDLL(name, mode=ctypes.RTLD_GLOBAL)
        except OSError:
            continue
        _loaded = True
        if bundled and own:
            _prepend_typelib_paths(Path(own))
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

