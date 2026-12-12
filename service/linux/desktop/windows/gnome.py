"""Windows on GNOME, through Harbor's own GNOME Shell extension.

Stock GNOME Shell gives other programs no way to list or move windows, so the extension
(shell/gnome-extension) offers two methods on the Shell's bus name. Its answer comes from
another process: it is checked here before anything is used.
"""
from __future__ import annotations

import json
import re

from service.linux import bus
from service.linux.bus import BusError
from service.linux.desktop.session import Session
from service.linux.desktop.windows.base import ACTIONS, Backend, Window, WindowError, clean

DEST = "org.gnome.Shell"
PATH = "/com/harbor/assistant/Windows"
IFACE = "com.harbor.assistant.Windows1"
_MAX_WINDOWS = 500
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_ABSENT = ("Moving and closing windows on GNOME needs Harbor's GNOME extension, which is not "
           "turned on.")
_DENIED = ("GNOME Shell would not let Harbor use its windows extension, so Harbor can't list or "
           "move windows.")
_UNREADABLE = "Harbor's GNOME extension gave an answer Harbor could not read."
_GONE = {"org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.UnknownObject",
         "org.freedesktop.DBus.Error.UnknownMethod", "org.freedesktop.DBus.Error.UnknownInterface"}
_DENIED_NAMES = {"org.freedesktop.DBus.Error.AccessDenied",
                 "org.freedesktop.DBus.Error.AuthFailed"}


def _problem(exc: BusError) -> WindowError:
    if exc.name in _GONE:
        return WindowError(_ABSENT)
    if exc.name in _DENIED_NAMES:
        return WindowError(_DENIED)
    return WindowError(f"GNOME Shell did not answer ({clean(exc.message)}).")


def _call(method: str, sig: str = "", args: tuple = (), timeout: float = 5.0) -> tuple:
    try:
        with bus.connect() as conn:
            return conn.call(DEST, PATH, IFACE, method, sig, args, timeout=timeout)
    except BusError as exc:
        raise _problem(exc) from None


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse(text) -> list[Window]:
    """The extension's JSON, strictly: a list of at most 500 entries, each with the right types."""
    try:
        found = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        found = None
    if not isinstance(found, list) or len(found) > _MAX_WINDOWS:
        raise WindowError(_UNREADABLE)
    out = []
    for raw in found:
        ok = isinstance(raw, dict)
        ok = ok and isinstance(raw.get("id"), str) and bool(_ID.fullmatch(raw["id"]))
        ok = ok and all(isinstance(raw.get(k), str) for k in ("app_id", "title"))
        ok = ok and all(isinstance(raw.get(k), bool) for k in ("focused", "minimized", "visible"))
        ok = ok and all(_number(raw.get(k)) for k in ("pid", "x", "y", "width", "height"))
        ok = ok and isinstance(raw.get("fullscreen", False), bool)
        if not ok:
            raise WindowError(_UNREADABLE)
        out.append(Window(
            id=raw["id"], app_id=clean(raw["app_id"], 120), title=clean(raw["title"]),
            pid=int(raw["pid"]), focused=raw["focused"], minimized=raw["minimized"],
            visible=raw["visible"], fullscreen=raw.get("fullscreen", False),
            x=int(raw["x"]), y=int(raw["y"]), width=int(raw["width"]), height=int(raw["height"])))
    return out


class Gnome(Backend):
    name = "GNOME"
    actions = frozenset(ACTIONS)
    limits: dict[str, str] = {}

    def list(self) -> list[Window]:
        # The extension answers in the Shell's own tab order: the window used last first.
        values = _call("List")
        return parse(values[0] if values else None)

    def act(self, window: Window, action: str) -> None:
        if action not in self.actions:
            raise WindowError(f"GNOME has no way to {action} a window.")
        self._send(window, action)

    def focus(self, window: Window) -> None:
        self._send(window, "focus")

    def _send(self, window: Window, action: str) -> None:
        if not _ID.fullmatch(window.id):
            raise WindowError("That is not a window GNOME knows.")
        values = _call("Act", "ss", (window.id, action))
        if len(values) != 2 or not isinstance(values[0], bool):
            raise WindowError(_UNREADABLE)
        if not values[0]:
            raise WindowError(f"GNOME refused: {clean(values[1]) or 'it gave no reason'}.")


def probe(session: Session) -> Backend | str:
    try:
        with bus.connect() as conn:
            conn.call(DEST, PATH, IFACE, "List", timeout=2.0)
    except BusError as exc:
        return str(_problem(exc)) if exc.name else "Harbor could not reach GNOME Shell."
    return Gnome()
