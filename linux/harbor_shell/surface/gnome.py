"""The shell's side of the optional GNOME Shell extension.

`GnomeExtension` talks to the extension over the session bus; `extension_state` and `install` answer
the setup questions ("is it offered, installed, on, does it need a log-out"). Nothing here imports
`gi` at module load, so the pure parts run anywhere.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

UUID = "harbor@adjad.github.io"
SCHEMA = "org.gnome.shell.extensions.harbor"

HARBOR_NAME = "com.harbor.assistant"
SHELL_NAME = "com.harbor.assistant.Shell"
SHELL_PATH = "/com/harbor/assistant/Shell"
SHELL_IFACE = "com.harbor.assistant.Shell1"
WINDOWS_PATH = "/com/harbor/assistant/Windows"
WINDOWS_IFACE = "com.harbor.assistant.Windows1"

TIMEOUT_MS = 2000
KEY_ACTIONS = ("ask", "ask-voice", "look", "search")

# GNOME's own manager, which says which extensions the running shell has seen.
_MANAGER = ("org.gnome.Shell.Extensions", "/org/gnome/Shell/Extensions", "org.gnome.Shell.Extensions")

# Uuids the running shell has listed; None until someone asked.
_seen: Optional[frozenset] = None


def _user_dir(home: os.PathLike) -> Path:
    return Path(home) / ".local" / "share" / "gnome-shell" / "extensions" / UUID


def _gnome_settings() -> Any:
    """GNOME's own settings, or None where it has none: asking for those ends the whole program."""
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio

        source = Gio.SettingsSchemaSource.get_default()
        if source is None or source.lookup("org.gnome.shell", True) is None:
            return None
        return Gio.Settings.new("org.gnome.shell")
    except Exception:
        return None


def _read_enabled() -> Optional[tuple]:
    """(enabled-extensions, disabled-extensions, user extensions allowed), or None when unreadable."""
    s = _gnome_settings()
    if s is None:
        return None
    return (
        list(s.get_strv("enabled-extensions")),
        list(s.get_strv("disabled-extensions")),
        not s.get_boolean("disable-user-extensions"),
    )


def extension_state(
    home: os.PathLike,
    data_dirs: Iterable[os.PathLike],
    *,
    enabled: Optional[tuple] = None,
    seen: Optional[Iterable[str]] = None,
    environ: Optional[dict] = None,
) -> dict:
    """{"offered", "installed", "enabled", "needs_logout"}, all bool.

    `enabled` is (enabled uuids, disabled uuids, user extensions allowed) and defaults to GNOME's
    settings; `seen` is the uuids the running shell knows and defaults to the last answer it gave.
    A shell that has not been asked yet is not assumed to be missing the extension."""
    env = os.environ if environ is None else environ
    offered = "GNOME" in str(env.get("XDG_CURRENT_DESKTOP", "")).upper()
    places = [_user_dir(home)] + [Path(d) / "gnome-shell" / "extensions" / UUID for d in data_dirs]
    installed = any((p / "metadata.json").is_file() for p in places)
    if enabled is None:
        enabled = _read_enabled()
    is_on = False
    if enabled is not None:
        on, off, allowed = enabled
        is_on = UUID in on and UUID not in off and allowed
    known = _seen if seen is None else frozenset(seen)
    needs_logout = bool(installed and known is not None and UUID not in known)
    return {"offered": offered, "installed": installed, "enabled": is_on, "needs_logout": needs_logout}


def _variant(signature: str, *args: Any) -> Any:
    from gi.repository import GLib

    return GLib.Variant(signature, tuple(args))


def refresh_seen(connection: Any, done: Callable[[bool], Any] = lambda _ok: None) -> None:
    """Ask the shell which extensions it has loaded; `done(True)` when it answered."""
    from gi.repository import Gio, GLib

    def finished(conn: Any, result: Any) -> None:
        global _seen
        try:
            listing = conn.call_finish(result).unpack()[0]
        except Exception:
            done(False)
            return
        _seen = frozenset(listing)
        done(True)

    connection.call(
        _MANAGER[0], _MANAGER[1], _MANAGER[2], "ListExtensions", None,
        GLib.VariantType("(a{sa{sv}})"), Gio.DBusCallFlags.NONE, TIMEOUT_MS, None, finished,
    )


def _list_extension(uuid: str, on: bool) -> None:
    """On: GNOME loads it at the next log-in. Off: GNOME's lists forget it, and a running GNOME stops it."""
    s = _gnome_settings()
    if s is None:
        return
    for key, wanted in (("enabled-extensions", on), ("disabled-extensions", False)):
        now = list(s.get_strv(key))
        new = [u for u in now if u != uuid] + [uuid] * wanted
        if (uuid in now) != wanted:
            s.set_strv(key, new)
    type(s).sync()      # written before a short program ends


def _copy_in(source_dir: Path, home: Path) -> str:
    """Copy the bundled extension into place and compile its settings. "" or one sentence."""
    try:
        meta = json.loads((source_dir / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "The bundled GNOME extension is missing or damaged."
    if meta.get("uuid") != UUID:
        return "The bundled GNOME extension is not Harbor's."
    dest = _user_dir(home)
    try:
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source_dir, dest, ignore=shutil.ignore_patterns("__pycache__", "*.compiled"))
    except OSError:
        return "Harbor could not copy its GNOME extension into your home folder."
    compiler = shutil.which("glib-compile-schemas")
    if compiler and (dest / "schemas").is_dir():
        try:
            subprocess.run([compiler, str(dest / "schemas")], check=True, timeout=20,
                           stdin=subprocess.DEVNULL, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            pass  # installed without its keys; the extension still places the card
    return ""


def install(
    source_dir: os.PathLike,
    done: Callable[[str], Any],
    *,
    connection: Any = None,
    home: Optional[os.PathLike] = None,
) -> None:
    """Copy the bundled extension to ~/.local/share/gnome-shell/extensions and turn it on.

    `done("")` when it worked, else one sentence. When GNOME has not seen the extension yet (a first
    install on Wayland) it is still switched on for the next log-in, and `extension_state` then says
    `needs_logout`. `connection` is the session bus; without one the files are copied and the rest
    waits for a log-in."""
    from gi.repository import Gio, GLib

    home_path = Path(home) if home else Path(os.environ.get("HOME") or Path.home())

    def after_copy(problem: str) -> bool:
        if problem:
            done(problem)
            return False
        if connection is None:
            _list_extension(UUID, True)
            done("")
            return False

        def enabled(conn: Any, result: Any) -> None:
            def listed(ok: bool) -> None:
                if not (ok and _seen is not None and UUID in _seen):
                    _list_extension(UUID, True)
                done("")

            try:
                conn.call_finish(result)
            except Exception:
                pass
            refresh_seen(connection, listed)

        connection.call(
            _MANAGER[0], _MANAGER[1], _MANAGER[2], "EnableExtension", _variant("(s)", UUID),
            GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, TIMEOUT_MS, None, enabled,
        )
        return False

    def work() -> None:
        problem = _copy_in(Path(source_dir), home_path)
        GLib.idle_add(after_copy, problem)

    threading.Thread(target=work, name="harbor-gnome-install", daemon=True).start()


def remove(home: Optional[os.PathLike] = None) -> str:
    """Turn the extension off and delete the copy `install` made. "" when it is gone, else one sentence."""
    _list_extension(UUID, False)
    copy = _user_dir(home or os.environ.get("HOME") or Path.home())
    try:
        if copy.is_symlink():
            copy.unlink()       # a link someone made themself: what it points at is theirs
        elif copy.exists():
            shutil.rmtree(copy)
    except OSError:
        return f"Harbor could not delete its GNOME extension. You can delete this folder yourself: {copy}"
    return ""


class GnomeExtension:
    """The extension's bus object, from Harbor's side. Every call is asynchronous and quiet when the
    extension is not there."""

    def __init__(
        self,
        connection: Any,
        *,
        edge: Callable[[int], Any],
        key: Callable[[str], Any],
        button: Callable[[int, int], Any],
        chosen: Callable[[str], Any],
        changed: Callable[[bool], Any],
    ) -> None:
        from gi.repository import Gio

        self._conn = connection
        self._edge, self._key, self._button, self._chosen, self._changed = edge, key, button, chosen, changed
        self.present = False
        self._owner = ""
        self._keys_wanted = False
        self._sub = connection.signal_subscribe(
            SHELL_NAME, SHELL_IFACE, None, SHELL_PATH, None, Gio.DBusSignalFlags.NONE, self._signal
        )
        self._watch = Gio.bus_watch_name_on_connection(
            connection, SHELL_NAME, Gio.BusNameWatcherFlags.NONE, self._appeared, self._vanished
        )

    def _appeared(self, _conn: Any, _name: str, owner: str) -> None:
        """Any program can take the extension's name, and the status icon makes way for it. So it only
        counts when GNOME Shell itself has it."""
        from gi.repository import Gio, GLib

        self._owner = owner

        def answered(conn: Any, result: Any) -> None:
            try:
                shell = conn.call_finish(result).unpack()[0]
            except Exception:
                shell = ""
            if self._owner != owner or shell != owner:
                return
            self.present = True
            if self._keys_wanted:
                self.grab_keys(True)
            self._changed(True)

        self._conn.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
                        GLib.Variant("(s)", ("org.gnome.Shell",)), GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE,
                        TIMEOUT_MS, None, answered)

    def _vanished(self, *_args: Any) -> None:
        self._owner = ""
        was, self.present = self.present, False
        if was:
            self._changed(False)

    def _signal(self, _conn: Any, sender: Any, _path: Any, _iface: Any, name: str, params: Any) -> None:
        if not self.present or sender != self._owner:
            return
        args = params.unpack()
        try:
            if name == "EdgeTriggered":
                self._edge(int(args[0]))
            elif name == "KeyActivated":
                self._key(str(args[0]))
            elif name == "ButtonClicked":
                self._button(int(args[0]), int(args[1]))
            elif name == "MenuChosen":
                self._chosen(str(args[0]))
        except Exception:
            pass  # a handler's mistake must not stop the next signal

    def _call(self, method: str, signature: Optional[str], *args: Any, reply: Optional[str] = None,
              done: Optional[Callable[[Any], Any]] = None, path: str = SHELL_PATH,
              iface: str = SHELL_IFACE) -> None:
        if not self.present:
            if done:
                done(None)
            return
        from gi.repository import Gio, GLib

        def finished(conn: Any, result: Any) -> None:
            try:
                value = conn.call_finish(result).unpack()
            except Exception:
                value = None
            if done:
                done(value)

        self._conn.call(
            self._owner, path, iface, method, GLib.Variant(signature, args) if signature else None,
            GLib.VariantType(reply) if reply else None, Gio.DBusCallFlags.NONE, TIMEOUT_MS, None, finished,
        )

    def place(self, monitor: int, focus: bool) -> None:
        self._call("PlaceCard", "(ib)", int(monitor), bool(focus))

    def clear(self) -> None:
        self._call("ClearCard", None)

    def set_status(self, kind: str, count: int, progress: float, label: str) -> None:
        self._call("SetStatus", "(sids)", kind, int(count), float(progress), label)

    def set_menu(self, rows: list[tuple[str, str]], done: Callable[[bool], Any] = lambda _ok: None) -> None:
        """(id, title) for each row of the button's menu; ("", "") is a line between two. `done(True)`
        when the button is there and has them; an older extension has no menu."""
        self._call("SetMenu", "(a(ss))", rows, done=lambda answer: done(answer is not None))

    def grab_keys(self, on: bool) -> None:
        self._keys_wanted = bool(on)
        self._call("GrabKeys", "(b)", bool(on))

    def work_areas(self, done: Callable[[list], Any]) -> None:
        """`done([(x, y, width, height), ...])` per monitor, or [] when unavailable."""
        self._call("WorkAreas", None, reply="(a(iiii))",
                   done=lambda v: done([tuple(a) for a in v[0]] if v else []))

    def focused_monitor(self, done: Callable[[int], Any]) -> None:
        """`done(index)`, or -1 when unavailable."""
        self._call("FocusedMonitor", None, reply="(i)", done=lambda v: done(v[0] if v else -1))

    def version(self, done: Callable[[int], Any]) -> None:
        """`done(protocol version)`, or 0 when unavailable."""
        self._call("Version", None, reply="(i)", done=lambda v: done(v[0] if v else 0))

    def close(self) -> None:
        from gi.repository import Gio

        self._keys_wanted = False
        if self.present:
            self._call("GrabKeys", "(b)", False)
            self._call("ClearCard", None)
        self._conn.signal_unsubscribe(self._sub)
        Gio.bus_unwatch_name(self._watch)
        self.present = False


if __name__ == "__main__":      # for the uninstaller, which has no card to ask
    if sys.argv[1:] != ["--remove"]:
        sys.exit("usage: python3 -m harbor_shell.surface.gnome --remove")
    sys.exit(remove() or 0)
