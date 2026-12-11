"""Windows on Sway, through swaymsg (it is installed with Sway itself, and speaks its IPC)."""
from __future__ import annotations

import json
import re
import time

from service.linux.desktop import proc
from service.linux.desktop.session import Session
from service.linux.desktop.windows.base import ACTIONS, Backend, Window, WindowError, clean

_SCRATCH = "__i3_scratch"       # where Sway keeps hidden scratchpad windows
_MAX_DEPTH = 32
_SETTLE = 0.15          # seconds a window gets to redraw at its new size
_SLACK = 40             # a terminal keeps to whole characters, so its size is never exact
_ID = re.compile(r"[0-9]{1,12}")
_NO_SWAYMSG = "Harbor needs swaymsg (it comes with Sway) to list and move windows on Sway."


def _int(value) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _swaymsg() -> str:
    exe = proc.which("swaymsg")
    if not exe:
        raise WindowError(_NO_SWAYMSG)
    return exe


def _ask(*query: str):
    res = proc.run([_swaymsg(), "-t", *query, "-r"], timeout=5)
    try:
        return json.loads(res.out)
    except ValueError:
        raise WindowError(f"Sway did not answer Harbor's question ({res.why}).") from None


def _rect(node: dict) -> tuple[int, int, int, int]:
    rect = node.get("rect") if isinstance(node.get("rect"), dict) else {}
    return tuple(_int(rect.get(k)) for k in ("x", "y", "width", "height"))


def _views(node, workspace, out: list, depth: int = 0) -> None:
    """Collect (window, its workspace) most recently used first: each container's `focus`
    names its children's ids, newest first, so following it walks the windows by use."""
    if not isinstance(node, dict) or depth > _MAX_DEPTH:
        return
    if node.get("type") == "workspace":
        workspace = node
    kids = [k for k in (*node.get("nodes", []), *node.get("floating_nodes", []))
            if isinstance(k, dict)]
    if not kids:
        if node.get("type") in ("con", "floating_con") and node.get("pid"):
            out.append((node, workspace))
        return
    order = {i: n for n, i in enumerate(node.get("focus", []))}
    for kid in sorted(kids, key=lambda k: order.get(k.get("id"), len(order))):
        _views(kid, workspace, out, depth + 1)


def _read() -> list[tuple[Window, tuple[int, int, int, int] | None]]:
    """Every window with the rectangle of its workspace (bars excluded), or None if hidden."""
    tree = _ask("get_tree")
    spaces = _ask("get_workspaces")
    if not isinstance(tree, dict) or not isinstance(spaces, list):
        raise WindowError("Sway gave an answer Harbor could not read.")
    shown = {s.get("name") for s in spaces if isinstance(s, dict) and s.get("visible") is True}
    found: list = []
    _views(tree, None, found)
    out = []
    for node, workspace in found:
        con = node.get("id")
        if not isinstance(con, int) or isinstance(con, bool):
            continue
        name = workspace.get("name") if workspace else None
        hidden = name == _SCRATCH
        props = node.get("window_properties")
        app = node.get("app_id") or (props.get("class") if isinstance(props, dict) else "")
        x, y, w, h = _rect(node)
        out.append((Window(
            id=str(con), app_id=clean(app, 120), title=clean(node.get("name")),
            pid=_int(node.get("pid")), focused=node.get("focused") is True, minimized=hidden,
            visible=not hidden and name in shown,
            fullscreen=_int(node.get("fullscreen_mode")) != 0, x=x, y=y, width=w, height=h),
            None if hidden or workspace is None else _rect(workspace)))
    return out


def _command(con: int, *words: str) -> None:
    """One command for one container. Sway answers with a list of {success, error}."""
    # One argument: swaymsg reads options anywhere on its line, so a loose "-1920" (a screen
    # left of the main one) would be taken for one. Every word is a fixed string or a number.
    res = proc.run([_swaymsg(), "-r", f"[con_id={con}] " + " ".join(words)], timeout=5)
    try:
        replies = json.loads(res.out)
    except ValueError:
        replies = None
    if not isinstance(replies, list) or not replies:
        raise WindowError(f"Sway did not take that ({res.why}).")
    for reply in replies:
        if not isinstance(reply, dict) or reply.get("success") is not True:
            why = clean(reply.get("error")) if isinstance(reply, dict) else ""
            raise WindowError(f"Sway refused: {why or 'it gave no reason'}.")


def _con(window: Window) -> int:
    if not _ID.fullmatch(window.id):
        raise WindowError("That is not a window Sway knows.")
    return int(window.id)


class Sway(Backend):
    name = "Sway"
    actions = frozenset(ACTIONS)
    limits: dict[str, str] = {}

    def list(self) -> list[Window]:
        return [window for window, _ in _read()]

    def act(self, window: Window, action: str) -> None:
        if action not in self.actions:
            raise WindowError(f"Sway has no way to {action} a window.")
        con = _con(window)
        if action == "close":
            _command(con, "kill")
        elif action in ("fullscreen", "exit_fullscreen"):
            _command(con, "fullscreen", "enable" if action == "fullscreen" else "disable")
        elif action == "minimize":
            _command(con, "move", "scratchpad")      # Sway's one way to put a window away
        else:
            self._place(con, action)

    def _place(self, con: int, action: str) -> None:
        current = next((area for w, area in _read() if w.id == str(con)), "gone")
        if current == "gone":
            raise WindowError("That window has closed.")
        if current is None:
            raise WindowError("That window is minimized, so Harbor can't place it.")
        x, y, w, h = current
        if action == "left":
            w //= 2
        elif action == "right":
            x, w = x + w - w // 2, w // 2
        # One command, so Sway asks the app for its new size once. An app that was still drawing
        # at its old size can undo the new one, so look again and repeat.
        for _ in range(3):
            _command(con, "fullscreen disable, floating enable,",
                     "resize set width", str(w), "px height", str(h), "px,",
                     "move absolute position", str(x), str(y))
            time.sleep(_SETTLE)
            now = next((found for found, _ in _read() if found.id == str(con)), None)
            if now is None or (abs(now.width - w) <= _SLACK and abs(now.x - x) <= _SLACK):
                return

    def focus(self, window: Window) -> None:
        con = _con(window)
        # A scratchpad window comes back with `scratchpad show`; `focus` would not reach it.
        _command(con, *(("scratchpad", "show") if window.minimized else ("focus",)))


def probe(session: Session) -> Backend | str:
    exe = proc.which("swaymsg")
    if not exe:
        return _NO_SWAYMSG
    res = proc.run([exe, "-t", "get_version", "-r"], timeout=2)
    if not res.ok:
        return f"Harbor could not reach Sway ({res.why})."
    return Sway()
