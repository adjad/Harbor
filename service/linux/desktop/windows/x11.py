"""Windows on any X11 session whose window manager follows EWMH, through x11_helper.py.

The helper is a child process (see its docstring); this module only runs it and checks what
it prints. `grab` is for the screenshot code, which asks the same helper for a picture.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from service.linux.desktop import proc
from service.linux.desktop.session import Session
from service.linux.desktop.windows.base import ACTIONS, Backend, Window, WindowError, clean

HELPER = Path(__file__).with_name("x11_helper.py")
_ID = re.compile(r"[0-9]{1,20}")
_MAX_WINDOWS = 500


def _helper(*args: str, timeout: float = 10.0) -> dict:
    res = proc.run([sys.executable, "-I", str(HELPER), *args], timeout=timeout,
                   clean_env=proc.helper_env())
    try:
        doc = json.loads(res.out)
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        raise WindowError(f"Harbor's X11 helper did not answer ({res.why}).")
    if "error" in doc:
        raise WindowError(clean(str(doc["error"])) or "Harbor's X11 helper failed.")
    return doc


def _window(raw) -> Window:
    numbers = ("id", "pid", "x", "y", "width", "height")
    flags = ("focused", "minimized", "visible", "fullscreen")
    if (not isinstance(raw, dict)
            or any(not isinstance(raw.get(n), int) or isinstance(raw.get(n), bool) for n in numbers)
            or any(not isinstance(raw.get(f), bool) for f in flags)):
        raise WindowError("Harbor's X11 helper gave an answer Harbor could not read.")
    return Window(id=str(raw["id"]), app_id=clean(raw.get("app_id"), 120),
                  title=clean(raw.get("title")), pid=raw["pid"],
                  **{f: raw[f] for f in flags}, **{n: raw[n] for n in numbers[2:]})


def grab(target: str, out: str) -> None:
    """Write a PNG of window `target` (its id) or of the whole screen ("root") to `out`,
    which must not exist yet. WindowError says why not."""
    if target != "root" and not _ID.fullmatch(target):
        raise WindowError("That is not a window number.")
    _helper("grab", target, out, timeout=20.0)


class X11(Backend):
    name = "your window manager"
    actions = frozenset(ACTIONS)
    limits: dict[str, str] = {}

    def list(self) -> list[Window]:
        found = _helper("windows").get("windows")
        if not isinstance(found, list) or len(found) > _MAX_WINDOWS:
            raise WindowError("Harbor's X11 helper gave an answer Harbor could not read.")
        return [_window(raw) for raw in found]

    def act(self, window: Window, action: str) -> None:
        if action not in self.actions:
            raise WindowError(f"Harbor has no way to {action} a window on X11.")
        self._send(window, action)

    def focus(self, window: Window) -> None:
        self._send(window, "focus")

    def _send(self, window: Window, action: str) -> None:
        if not _ID.fullmatch(window.id):
            raise WindowError("That is not a window number.")
        _helper("act", window.id, action)


def probe(session: Session) -> Backend | str:
    try:
        _helper("windows", timeout=4.0)
    except WindowError as exc:
        return str(exc)
    return X11()
