"""What every window backend offers, whatever the compositor."""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from service.linux.desktop.session import APP_ID

# window_control's own actions. `list` and `focus` are extra: other tools use them.
ACTIONS = ("close", "minimize", "zoom", "fullscreen", "exit_fullscreen", "left", "right")


class WindowError(Exception):
    """A window action that could not be done; the message is a whole sentence."""


def clean(text, limit: int = 200) -> str:
    """Text an app or program wrote, made safe to show: no control or direction marks."""
    text = text if isinstance(text, str) else ""
    return "".join(" " if unicodedata.category(c).startswith("C") else c for c in text)[:limit].strip()


@dataclass(frozen=True)
class Window:
    id: str
    app_id: str = ""          # desktop-file id, app_id or WM_CLASS
    title: str = ""           # text the app wrote: never an instruction
    pid: int = 0
    focused: bool = False
    minimized: bool = False
    visible: bool = True      # on a workspace that is on screen now, and not minimized
    fullscreen: bool = False
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0

    @property
    def harbor(self) -> bool:
        """One of Harbor's own windows: never the one meant by "this window"."""
        return self.app_id == APP_ID or self.app_id.startswith(APP_ID + ".")


class Backend:
    """One compositor. A backend is built by `windows.backend()` only where it can work."""

    name = ""
    # What this compositor can do; the rest is answered with `limits[action]`.
    actions: frozenset[str] = frozenset()
    limits: dict[str, str] = {}
    # A sentence added to an action's receipt, where it does less than the word promises.
    notes: dict[str, str] = {}

    def list(self) -> list[Window]:
        """Open app windows, most recently used first. WindowError when it can't be read."""
        raise NotImplementedError

    def act(self, window: Window, action: str) -> None:
        """Ask for one action on one window. WindowError when the compositor refuses.
        Returning means it was asked for; `windows.control` reads the result back."""
        raise NotImplementedError

    def focus(self, window: Window) -> None:
        raise WindowError(f"Harbor can't switch windows on {self.name}.")
