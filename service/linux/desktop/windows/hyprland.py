"""Windows on Hyprland, through hyprctl.

hyprctl rather than the request socket: it is installed with Hyprland, it finds the socket
wherever this version keeps it, and it goes through proc.run like every other program here.
"""
from __future__ import annotations

import json
import re

from service.linux.desktop import proc
from service.linux.desktop.session import Session
from service.linux.desktop.windows.base import ACTIONS, Backend, Window, WindowError, clean

_ADDRESS = re.compile(r"0x[0-9a-f]+")
_NO_HYPRCTL = "Harbor needs hyprctl (it comes with Hyprland) to list and move windows on Hyprland."
_SIDEWAYS = (1, 3, 5, 7)        # monitor transforms that turn it on its side


def _int(value) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _hyprctl(*args: str, timeout: float = 5.0) -> proc.Result:
    exe = proc.which("hyprctl")
    if not exe:
        raise WindowError(_NO_HYPRCTL)
    return proc.run([exe, *args], timeout=timeout)


def _json(*query: str):
    res = _hyprctl("-j", *query)
    try:
        return json.loads(res.out)
    except ValueError:
        raise WindowError(f"Hyprland did not answer Harbor's question ({res.why}).") from None


def _dispatch(name: str, argument: str) -> proc.Result:
    """Hyprland replies "ok" or says what was wrong; both come back as the output."""
    res = _hyprctl("dispatch", name, argument)
    if res.out.strip() != "ok":
        return proc.Result(res.code or 1, res.out, res.err)
    return res


def _must(name: str, argument: str) -> None:
    res = _dispatch(name, argument)
    if not res.ok:
        raise WindowError(f"Hyprland refused: {clean(res.out or res.err) or 'it gave no reason'}.")


def _pair(value) -> tuple[int, int]:
    if isinstance(value, list) and len(value) == 2:
        return _int(value[0]), _int(value[1])
    return 0, 0


def _read() -> tuple[list[dict], list[dict], str]:
    clients, monitors = _json("clients"), _json("monitors")
    if not isinstance(clients, list) or not isinstance(monitors, list):
        raise WindowError("Hyprland gave an answer Harbor could not read.")
    try:
        active = _json("activewindow")
    except WindowError:
        active = {}
    address = active.get("address") if isinstance(active, dict) else ""
    return ([c for c in clients if isinstance(c, dict)],
            [m for m in monitors if isinstance(m, dict)], address if isinstance(address, str) else "")


def _fullscreen(client: dict) -> bool:
    state = client.get("fullscreen")
    # Older versions say true or false; newer ones count 0 none, 1 maximized, 2 fullscreen.
    return state is True or (isinstance(state, int) and not isinstance(state, bool) and state >= 2)


def _windows() -> list[Window]:
    clients, monitors, active = _read()
    shown = {m["activeWorkspace"].get("id") for m in monitors
             if isinstance(m.get("activeWorkspace"), dict)}
    ranked = sorted((c for c in clients if c.get("mapped", True) is not False),
                    key=lambda c: (_int(c.get("focusHistoryID", -1)) < 0,
                                   _int(c.get("focusHistoryID", -1))))
    out = []
    for c in ranked:
        address = c.get("address")
        if not isinstance(address, str) or not _ADDRESS.fullmatch(address):
            continue
        space = c.get("workspace") if isinstance(c.get("workspace"), dict) else {}
        away = str(space.get("name", "")).startswith("special")     # where minimize puts a window
        x, y = _pair(c.get("at"))
        w, h = _pair(c.get("size"))
        out.append(Window(
            id=address, app_id=clean(c.get("class"), 120), title=clean(c.get("title")),
            pid=_int(c.get("pid")), focused=address == active, minimized=away,
            visible=not away and space.get("id") in shown and c.get("hidden") is not True,
            fullscreen=_fullscreen(c), x=x, y=y, width=w, height=h))
    return out


def _area(monitor: dict) -> tuple[int, int, int, int]:
    """What a window may fill on this monitor: its logical size less the bars' reserved edges."""
    scale = monitor.get("scale")
    scale = float(scale) if isinstance(scale, (int, float)) and scale > 0 else 1.0
    w, h = _int(monitor.get("width")), _int(monitor.get("height"))
    if _int(monitor.get("transform")) in _SIDEWAYS:
        w, h = h, w
    reserved = monitor.get("reserved")
    left, top, right, bottom = ([_int(v) for v in reserved] if isinstance(reserved, list)
                                and len(reserved) == 4 else [0, 0, 0, 0])
    return (_int(monitor.get("x")) + left, _int(monitor.get("y")) + top,
            round(w / scale) - left - right, round(h / scale) - top - bottom)


def _address(window: Window) -> str:
    if not _ADDRESS.fullmatch(window.id):
        raise WindowError("That is not a window Hyprland knows.")
    return window.id


class Hyprland(Backend):
    name = "Hyprland"
    actions = frozenset(ACTIONS)
    limits: dict[str, str] = {}

    def list(self) -> list[Window]:
        return _windows()

    def act(self, window: Window, action: str) -> None:
        if action not in self.actions:
            raise WindowError(f"Hyprland has no way to {action} a window.")
        target = f"address:{_address(window)}"
        if action == "close":
            _must("closewindow", target)
        elif action == "minimize":
            _must("movetoworkspacesilent", f"special,{target}")
        elif action in ("fullscreen", "exit_fullscreen"):
            self._fullscreen(window, action == "fullscreen")
        else:
            self._place(window, action)

    def _fullscreen(self, window: Window, on: bool) -> None:
        # Read its state first and send nothing when it is already as wanted: some versions
        # toggle even `fullscreenstate`, and older ones only have the toggling `fullscreen`.
        now = next((c for c in _read()[0] if c.get("address") == window.id), None)
        if now is None:
            raise WindowError("That window has closed.")
        if _fullscreen(now) == on:
            return
        _must("focuswindow", f"address:{window.id}")      # these dispatchers act on the focused window
        if not _dispatch("fullscreenstate", "2 2" if on else "0 0").ok:
            _must("fullscreen", "0")

    def _place(self, window: Window, action: str) -> None:
        clients, monitors, _ = _read()
        client = next((c for c in clients if c.get("address") == window.id), None)
        if client is None:
            raise WindowError("That window has closed.")
        if str(client.get("workspace", {}).get("name", "")).startswith("special"):
            raise WindowError("That window is minimized, so Harbor can't place it.")
        monitor = next((m for m in monitors if m.get("id") == client.get("monitor")), None)
        if monitor is None:
            raise WindowError("Hyprland did not say which screen that window is on.")
        x, y, w, h = _area(monitor)
        if action == "left":
            w //= 2
        elif action == "right":
            x, w = x + w - w // 2, w // 2
        target = f"address:{window.id}"
        _must("setfloating", target)
        _must("resizewindowpixel", f"exact {w} {h},{target}")
        _must("movewindowpixel", f"exact {x} {y},{target}")

    def focus(self, window: Window) -> None:
        target = f"address:{_address(window)}"
        if window.minimized:
            monitors = _read()[1]
            here = next((m for m in monitors if m.get("focused") is True), monitors[0] if monitors else {})
            space = here.get("activeWorkspace") if isinstance(here.get("activeWorkspace"), dict) else {}
            if not isinstance(space.get("id"), int):
                raise WindowError("Hyprland did not say which workspace is showing.")
            _must("movetoworkspace", f"{space['id']},{target}")
        else:
            _must("focuswindow", target)


def probe(session: Session) -> Backend | str:
    if not proc.which("hyprctl"):
        return _NO_HYPRCTL
    res = _hyprctl("-j", "version", timeout=2)
    if not res.ok:
        return f"Harbor could not reach Hyprland ({res.why})."
    return Hyprland()
