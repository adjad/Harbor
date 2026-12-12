"""Windows on niri, through `niri msg`.

niri keeps windows in columns it places itself: it has no minimize, and no half-screen tiling
for tiled windows. Zoom and full screen are both toggles there: full screen is only sent when
niri reports the window's state, and zoom can't be read back, so it is "asked", not "done".
"""
from __future__ import annotations

import json
import re

from service.linux.desktop import proc
from service.linux.desktop.session import Session
from service.linux.desktop.windows.base import Backend, Window, WindowError, clean

_ID = re.compile(r"[0-9]{1,20}")
_NO_NIRI = "Harbor needs the niri program to list and move windows on niri."
_BLIND = ("This version of niri does not say whether a window is full screen, so Harbor can't "
          "switch it without risking doing the opposite.")


def _num(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _niri(*args: str, timeout: float = 5.0) -> proc.Result:
    exe = proc.which("niri")
    if not exe:
        raise WindowError(_NO_NIRI)
    return proc.run([exe, "msg", *args], timeout=timeout)


def _json(query: str):
    res = _niri("--json", query)
    try:
        return json.loads(res.out)
    except ValueError:
        raise WindowError(f"niri did not answer Harbor's question ({res.why}).") from None


def _raw() -> tuple[list[dict], list[dict], dict]:
    windows, spaces, outputs = _json("windows"), _json("workspaces"), _json("outputs")
    if not isinstance(windows, list) or not isinstance(spaces, list) or not isinstance(outputs, dict):
        raise WindowError("niri gave an answer Harbor could not read.")
    return ([w for w in windows if isinstance(w, dict)],
            [s for s in spaces if isinstance(s, dict)], outputs)


def _stamp(window: dict) -> float:
    """When the window last had the focus, newest largest; 0 when this version doesn't say."""
    at = window.get("focus_timestamp")
    return _num(at.get("secs")) * 1e9 + _num(at.get("nanos")) if isinstance(at, dict) else 0.0


def _window(w: dict, spaces: dict, outputs: dict) -> Window | None:
    ident = w.get("id")
    if not isinstance(ident, int) or isinstance(ident, bool):
        return None
    space = spaces.get(w.get("workspace_id"), {})
    logical = (outputs.get(space.get("output")) or {}).get("logical") or {}
    ox, oy, ow, oh = (round(_num(logical.get(k))) for k in ("x", "y", "width", "height"))
    layout = w.get("layout") if isinstance(w.get("layout"), dict) else {}
    size, pos = layout.get("window_size"), layout.get("tile_pos_in_workspace_view")
    offset = layout.get("window_offset_in_tile") or [0, 0]
    shown = space.get("is_active") is True
    if isinstance(size, list) and isinstance(pos, list) and len(size) == len(pos) == 2:
        x = ox + round(_num(pos[0]) + _num(offset[0]))
        y = oy + round(_num(pos[1]) + _num(offset[1]))
        width, height = round(_num(size[0])), round(_num(size[1]))
        # A column scrolled out of view is on a workspace that is showing, but not on screen.
        shown = shown and x < ox + ow and x + width > ox and y < oy + oh and y + height > oy
    else:
        # Where it is isn't reported: say it fills its screen rather than nowhere, so a
        # check for what is on screen errs toward "yes".
        x, y, width, height = ox, oy, ow, oh
    return Window(id=str(ident), app_id=clean(w.get("app_id"), 120), title=clean(w.get("title")),
                  pid=int(_num(w.get("pid"))), focused=w.get("is_focused") is True,
                  visible=shown, fullscreen=w.get("is_fullscreen") is True,
                  x=x, y=y, width=width, height=height)


def _all() -> list[tuple[dict, Window]]:
    windows, spaces, outputs = _raw()
    by_id = {s.get("id"): s for s in spaces}
    # Focused first, then last focused; windows with no timestamp keep newest-opened first.
    windows.sort(key=lambda w: (w.get("is_focused") is True, _stamp(w), _num(w.get("id"))),
                 reverse=True)
    return [(w, built) for w in windows if (built := _window(w, by_id, outputs))]


class Niri(Backend):
    name = "niri"
    actions = frozenset({"close", "zoom", "fullscreen", "exit_fullscreen"})
    limits = {
        "minimize": "niri has no way to minimize a window, so Harbor can't do that there.",
        "left": ("niri places windows in columns by itself, so Harbor does not move one to "
                 "half of the screen."),
        "right": ("niri places windows in columns by itself, so Harbor does not move one to "
                  "half of the screen."),
    }

    notes = {"zoom": "On niri this switches back and forth, so asking again undoes it."}

    def list(self) -> list[Window]:
        return [built for _, built in _all()]

    def act(self, window: Window, action: str) -> None:
        if action not in self.actions:
            raise WindowError(self.limits.get(action) or f"niri has no way to {action} a window.")
        if not _ID.fullmatch(window.id):
            raise WindowError("That is not a window niri knows.")
        if action == "close":
            self._do("close-window", window.id)
        elif action == "zoom":
            self._zoom(window.id)
        else:
            self._fullscreen(window.id, action == "fullscreen")

    def _do(self, name: str, ident: str) -> None:
        res = _niri("action", name, "--id", ident)
        if not res.ok:
            raise WindowError(f"niri refused: {clean(res.why) or 'it gave no reason'}.")

    def _fullscreen(self, ident: str, on: bool) -> None:
        raw = next((w for w, _ in _all() if str(w.get("id")) == ident), None)
        if raw is None:
            raise WindowError("That window has closed.")
        if not isinstance(raw.get("is_fullscreen"), bool):
            raise WindowError(_BLIND)        # `fullscreen-window` toggles: never guess
        if raw["is_fullscreen"] != on:
            self._do("fullscreen-window", ident)

    def _zoom(self, ident: str) -> None:
        # Newer niri maximizes any window by id; older ones only maximize the focused column.
        # Either toggles, so asking a zoomed window again would put it back.
        if "maximize-window-to-edges" in _niri("action", "--help").out:
            self._do("maximize-window-to-edges", ident)
        else:
            self._do("focus-window", ident)
            res = _niri("action", "maximize-column")
            if not res.ok:
                raise WindowError(f"niri refused: {clean(res.why) or 'it gave no reason'}.")

    def focus(self, window: Window) -> None:
        if not _ID.fullmatch(window.id):
            raise WindowError("That is not a window niri knows.")
        self._do("focus-window", window.id)


def probe(session: Session) -> Backend | str:
    if not proc.which("niri"):
        return _NO_NIRI
    res = _niri("--json", "version", timeout=2)
    if not res.ok:
        return f"Harbor could not reach niri ({res.why})."
    return Niri()
