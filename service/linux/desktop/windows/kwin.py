"""Windows on KDE Plasma 5 and 6, through a small script KWin runs for us.

KWin has no window-list call on D-Bus. Its scripting interface runs a JavaScript file inside
KWin; the script does one thing and reports back by calling a method on our own bus
connection. The path of that call carries a random token, and nothing else is listened to.
The only values placed in the script are json.dumps of fixed words, a validated window id and
our own connection's name and path: never a title or anything an app wrote.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets

from service.linux import bus
from service.linux.bus import BusError
from service.linux.desktop import session as sessions
from service.linux.desktop.session import Session
from service.linux.desktop.windows.base import ACTIONS, Backend, Window, WindowError, clean

KWIN = "org.kde.KWin"
SCRIPTING = "org.kde.kwin.Scripting"
SCRIPT = "org.kde.kwin.Script"
REPORT = "com.harbor.assistant.WindowsReport"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MAX_WINDOWS = 500
_WAIT_SECONDS = 5.0

# Plasma 6 and Plasma 5 name a few things differently; each is found by testing for it.
_JS = r"""
(function () {
  var SERVICE = %(service)s, PATH = %(path)s, IFACE = %(iface)s;
  var ACTION = %(action)s, WANTED = %(window)s;
  var six = typeof workspace.windowList === "function";
  var all = six ? workspace.windowList() : workspace.clientList();
  var current = six ? workspace.activeWindow : workspace.activeClient;
  function uuid(w) { return String(w.internalId).replace(/[{}]/g, "").toLowerCase(); }
  function reply(value) { callDBus(SERVICE, PATH, IFACE, "Report", JSON.stringify(value)); }
  function onDesktop(w) {
    if (w.onAllDesktops) return true;
    if (!six) return w.desktop === workspace.currentDesktop;
    var d = w.desktops;
    for (var i = 0; i < d.length; i++) if (d[i] === workspace.currentDesktop) return true;
    return d.length === 0;
  }
  var normal = [];
  for (var i = 0; i < all.length; i++) if (all[i].normalWindow) normal.push(all[i]);
  if (ACTION === "list") {
    var stack = workspace.stackingOrder || [], rank = {};
    for (var s = 0; s < stack.length; s++) rank[uuid(stack[s])] = s;
    normal.sort(function (a, b) {
      var x = rank[uuid(a)], y = rank[uuid(b)];
      return (y === undefined ? -1 : y) - (x === undefined ? -1 : x);
    });
    reply({windows: normal.map(function (w) {
      var g = w.frameGeometry !== undefined ? w.frameGeometry : w.geometry;
      return {id: uuid(w), app_id: w.desktopFileName || w.resourceClass || "",
              title: w.caption || "", pid: w.pid, focused: !!current && uuid(current) === uuid(w),
              minimized: !!w.minimized, visible: !w.minimized && onDesktop(w),
              fullscreen: !!w.fullScreen,
              x: Math.round(g.x), y: Math.round(g.y),
              width: Math.round(g.width), height: Math.round(g.height)};
    })});
    return;
  }
  var t = null;
  for (var k = 0; k < normal.length; k++) if (uuid(normal[k]) === WANTED) t = normal[k];
  if (!t) { reply({ok: false, error: "gone"}); return; }
  if (ACTION === "close") t.closeWindow();
  else if (ACTION === "minimize") t.minimized = true;
  else if (ACTION === "fullscreen") t.fullScreen = true;
  else if (ACTION === "exit_fullscreen") t.fullScreen = false;
  else if (ACTION === "zoom") { t.minimized = false; t.setMaximize(true, true); }
  else if (ACTION === "focus") {
    t.minimized = false;
    if (six) workspace.activeWindow = t; else workspace.activeClient = t;
  } else {
    var a = workspace.clientArea(KWin.MaximizeArea, t);
    var half = Math.floor(a.width / 2);
    t.fullScreen = false;
    t.minimized = false;
    t.setMaximize(false, false);
    var box = {x: ACTION === "left" ? a.x : a.x + a.width - half, y: a.y,
               width: half, height: a.height};
    if (t.frameGeometry !== undefined) t.frameGeometry = box; else t.geometry = box;
  }
  reply({ok: true});
})();
"""


def _int(value) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _trouble(exc: BusError) -> WindowError:
    return WindowError(f"KDE's window manager did not answer ({clean(exc.message)}).")


def _script(action: str, window: str, service: str, path: str) -> str:
    return _JS % {"service": json.dumps(service), "path": json.dumps(path),
                  "iface": json.dumps(REPORT), "action": json.dumps(action),
                  "window": json.dumps(window)}


def _run(conn, script_id: int) -> None:
    """Start a loaded script: Plasma 6 and recent 5 serve it under /Scripting, older 5 at /<id>."""
    try:
        conn.call(KWIN, f"/Scripting/Script{script_id}", SCRIPT, "run")
    except BusError:
        conn.call(KWIN, f"/{script_id}", SCRIPT, "run")


def _ask(action: str, window: str = "") -> dict:
    """Run one script and return the JSON it reported."""
    token = secrets.token_hex(8)
    path = f"/com/harbor/assistant/windows/t{token}"
    name = f"harbor-windows-{token}"
    try:
        folder = sessions.private_dir()
    except OSError as exc:
        raise WindowError(f"Harbor has no private folder to give KDE its window script ({exc}).") from None
    file = folder / f"kwin-{token}.js"
    try:
        with bus.connect() as conn:
            fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(_script(action, window, conn.unique_name, path))
            with conn.incoming(kind="method_call", path=path, member="Report", interface=REPORT,
                               sender=conn.owner(KWIN)) as wait:     # only KWin's report counts
                try:
                    script_id = conn.call(KWIN, "/Scripting", SCRIPTING, "loadScript", "ss",
                                          (str(file), name))[0]
                    if not isinstance(script_id, int) or script_id < 0:
                        raise WindowError("KDE's window manager would not load Harbor's script.")
                    _run(conn, script_id)
                    answer = wait(_WAIT_SECONDS)
                finally:
                    with contextlib.suppress(BusError):
                        conn.call(KWIN, "/Scripting", SCRIPTING, "unloadScript", "s", (name,))
    except BusError as exc:
        raise _trouble(exc) from None
    finally:
        with contextlib.suppress(OSError):
            file.unlink()
    if answer is None:
        raise WindowError("KDE's window manager did not report back. Its scripting may be off.")
    try:
        report = json.loads(answer[1][0])
    except (IndexError, TypeError, ValueError):
        report = None
    if not isinstance(report, dict):
        raise WindowError("KDE's window manager gave an answer Harbor could not read.")
    return report


def _window(raw) -> Window:
    """One entry of the script's list, checked: it is another process's text."""
    if not isinstance(raw, dict):
        raise WindowError("KDE's window manager gave an answer Harbor could not read.")
    ident = raw.get("id")
    flags = ("focused", "minimized", "visible", "fullscreen")
    numbers = ("pid", "x", "y", "width", "height")
    if (not isinstance(ident, str) or not _UUID.fullmatch(ident)
            or any(not isinstance(raw.get(f), bool) for f in flags)
            or any(not isinstance(raw.get(n), (int, float)) or isinstance(raw.get(n), bool)
                   for n in numbers)):
        raise WindowError("KDE's window manager gave an answer Harbor could not read.")
    return Window(id=ident, app_id=clean(raw.get("app_id"), 120), title=clean(raw.get("title")),
                  **{f: raw[f] for f in flags}, **{n: _int(raw[n]) for n in numbers})


class KWin(Backend):
    name = "KDE Plasma"
    actions = frozenset(ACTIONS)
    limits: dict[str, str] = {}

    def list(self) -> list[Window]:
        found = _ask("list").get("windows")
        if not isinstance(found, list) or len(found) > _MAX_WINDOWS:
            raise WindowError("KDE's window manager gave an answer Harbor could not read.")
        return [_window(raw) for raw in found]

    def act(self, window: Window, action: str) -> None:
        if action not in self.actions:
            raise WindowError(f"KDE Plasma has no way to {action} a window.")
        self._send(window, action)

    def focus(self, window: Window) -> None:
        self._send(window, "focus")

    def _send(self, window: Window, action: str) -> None:
        if not _UUID.fullmatch(window.id):
            raise WindowError("That is not a window KDE knows.")
        report = _ask(action, window.id)
        if report.get("ok") is not True:
            raise WindowError("That window has closed." if report.get("error") == "gone"
                              else "KDE's window manager would not do that.")


def probe(session: Session) -> Backend | str:
    if not bus.has_name(KWIN):
        return ("Harbor could not reach KDE's window manager (KWin) over the session bus, so it "
                "can't list or move windows.")
    try:
        sessions.private_dir()
    except OSError:
        return "Harbor has no private folder to give KDE its window script, so it can't move windows."
    return KWin()
