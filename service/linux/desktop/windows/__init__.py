"""The open windows, through whichever compositor this session runs."""
from __future__ import annotations

import importlib
import time

from service.linux.desktop import session as sessions
from service.linux.desktop.windows.base import ACTIONS, Backend, Window, WindowError

__all__ = ["ACTIONS", "Backend", "Window", "WindowError", "backend", "control", "front", "reason"]

# Desktop -> its backend module. Each exports probe(session) -> Backend, or a whole sentence
# saying why not and what would make it work. Any X11 session falls to `x11`.
_MODULES = {"sway": "sway", "hyprland": "hyprland", "niri": "niri", "kde": "kwin", "gnome": "gnome"}


def probe(session=None) -> Backend | str:
    session = session or sessions.detect()
    if not session.graphical:
        return "Harbor is not running inside a desktop session, so it can't see any windows."
    # An X11 session is one protocol whatever the desktop.
    name = "x11" if session.x11 else _MODULES.get(session.desktop, "")
    if not name:
        return (f"{session.name[0].upper()}{session.name[1:]} gives other apps no way to list or "
                "move windows.")
    return importlib.import_module(f"{__name__}.{name}").probe(session)


def backend(session=None) -> Backend:
    """This session's backend, or WindowError with the reason there is none."""
    found = probe(session)
    if isinstance(found, str):
        raise WindowError(found)
    return found


def reason(session=None) -> str:
    """Why windows can't be controlled here, or ""."""
    found = probe(session)
    return found if isinstance(found, str) else ""


def front(windows: list[Window]) -> Window | None:
    """The window the person means by "this window": the focused one, or the one they used
    last when Harbor's own card has the focus. Never one of Harbor's."""
    others = [w for w in windows if not w.harbor]
    shown = [w for w in others if not w.minimized]
    return next((w for w in shown if w.focused), None) or next(iter(shown or others), None)


_DONE = {"close": "Closed", "minimize": "Minimized", "zoom": "Zoomed",
         "fullscreen": "Entered full screen for", "exit_fullscreen": "Exited full screen for"}
_SETTLE_SECONDS = 2.0
_POLL_SECONDS = 0.1


def _took(before: Window, after: Window | None, action: str) -> bool:
    if action == "close":
        return after is None
    if after is None:
        return False
    if action == "minimize":
        return after.minimized
    if action in ("fullscreen", "exit_fullscreen"):
        return after.fullscreen == (action == "fullscreen")
    # Tiling: the app has the last word on its size, so a changed place is enough, and a
    # window already there changes nothing.
    return True


def control(action: str, app: str = "", *, use: Backend | None = None) -> str:
    """Act on the front window, or on `app`'s, and say what happened."""
    action = (action or "").strip().lower()
    if action not in ACTIONS:
        return f"(error: unknown action {action!r}. Use one of: {', '.join(sorted(ACTIONS))}.)"
    try:
        found = use or backend()
        if action not in found.actions:
            return f"({found.limits.get(action) or f'{found.name} has no way to do that to a window.'})"
        from service.linux.desktop import apps
        windows = found.list()
        wanted = app.strip()
        if wanted:
            label, mine, ask = apps.windows_named(wanted, windows)
            if ask:
                return ask
            target = front(mine)
            if target is None:
                return f"({label} has no window open right now.)"
        else:
            target = front(windows)
            if target is None:
                return "(No app has a window open right now.)"
            label = apps.name_of(target.app_id)
        found.act(target, action)
        deadline = time.monotonic() + _SETTLE_SECONDS
        while True:
            now = next((w for w in found.list() if w.id == target.id), None)
            if _took(target, now, action):
                break
            if time.monotonic() >= deadline:
                if action == "close":
                    return ("(I asked the window to close, but it is still open. The app may be "
                            "asking about unsaved work.)")
                return f"(I asked {found.name} to do that, but the window did not change.)"
            time.sleep(_POLL_SECONDS)
    except WindowError as exc:
        return f"({exc})"
    whose = f"{label}'s window" if label else "the front window"
    if action in ("left", "right"):
        return f"Tiled {whose} to the {action} half."
    note = found.notes.get(action, "")
    return f"{_DONE[action]} {whose}." + (f" {note}" if note else "")
