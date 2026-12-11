"""Desktop notifications, spoken straight to org.freedesktop.Notifications.

Talking to the server ourselves gives the things `Gio.Notification` hides: which actions and
markup it supports, the activation token a click carries, and an error when no server answers.
A notification's title, text and info are never logged or saved; only its key is remembered.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable

from ..kit.markdown_text import whole

BUS_NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
APP_ID = "com.harbor.assistant"
KEEP = 500


def escape_markup(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def notify_args(title: str, body: str, actions: list[tuple[str, str]], caps, urgent: bool,
                replaces: int, sound: str = "") -> tuple:
    """Plain values for Notify: (app, replaces, icon, summary, body, actions, hints, timeout).

    `hints` maps a name to (type string, value). Actions go out only when the server has them;
    the "default" one is what a click on the notification itself does.
    """
    title, body = whole(title), whole(body)
    flat: list[str] = []
    if "actions" in caps:
        flat = ["default", "Open"]
        for action_id, label in actions:
            flat += [action_id, label]
    shown = escape_markup(body) if "body-markup" in caps else body
    hints = {"desktop-entry": ("s", APP_ID), "urgency": ("y", 2 if urgent else 1)}
    if sound and "sound" in caps:
        hints["sound-name"] = ("s", sound)
    return "Harbor", replaces, APP_ID, title, shown, flat, hints, -1


class KeyStore:
    """The last `limit` keys that were delivered, in a JSON file only this user can read."""

    def __init__(self, path: str | os.PathLike, limit: int = KEEP):
        self._path = Path(path)
        self._limit = limit
        self._keys: list[str] = []
        try:
            data = json.loads(self._path.read_text())
            if isinstance(data, list):
                self._keys = [k for k in data if isinstance(k, str)][-limit:]
        except (OSError, ValueError):
            pass

    def __contains__(self, key: object) -> bool:
        return key in self._keys

    def clear(self) -> None:
        self._keys = []
        self._path.unlink(missing_ok=True)

    def add(self, key: str) -> None:
        if key in self._keys:
            self._keys.remove(key)
        self._keys.append(key)
        del self._keys[:-self._limit]
        self._save()

    def _save(self) -> None:
        folder = self._path.parent
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            temp = folder / f".{self._path.name}.{os.getpid()}.tmp"
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as handle:
                json.dump(self._keys, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self._path)
        except OSError:
            pass  # the keys stay in memory; losing the file only repeats a notice after a restart


def _gi():
    from gi.repository import Gio, GLib
    return Gio, GLib


class Notifier:
    def __init__(self, connection, *, act: Callable[[str, str, dict], None], remember: KeyStore):
        Gio, _GLib = _gi()
        self._conn, self._act, self._remember = connection, act, remember
        self._caps: frozenset[str] | None = None
        self._asking = False
        self._round = 0
        self._waiting: list[tuple[Callable, Callable]] = []
        self._ids: dict[str, int] = {}
        self._keys: dict[int, str] = {}
        self._info: dict[str, dict] = {}
        self._tokens: dict[int, str] = {}
        flags = Gio.DBusSignalFlags.NONE

        def listen(member, handler):
            return connection.signal_subscribe(BUS_NAME, BUS_NAME, member, PATH, None, flags, handler)

        self._subs = [
            listen("ActionInvoked", self._on_action),
            listen("NotificationClosed", self._on_closed),
            listen("ActivationToken", self._on_token),
            connection.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
                                        "/org/freedesktop/DBus", BUS_NAME, flags, self._on_owner),
        ]

    def send(self, key: str, title: str, body: str, *, actions: list[tuple[str, str]] = (),
             info: dict | None = None, urgent: bool = False, sound: str = "", done: Callable[[bool], None] | None = None) -> None:
        """Show it, or replace the earlier one with this key. `done(True)` once the server took it."""
        finish, now = done or (lambda _ok: None), self._round

        def ready(caps) -> None:
            if now == self._round:
                self._notify(key, title, body, list(actions), dict(info or {}), urgent, sound, finish, caps)
            else:
                finish(False)

        self._with_caps(ready, lambda: finish(False))

    def withdraw(self, key: str) -> None:
        number = self._ids.pop(key, None)
        self._info.pop(key, None)
        if number is None:
            return
        self._keys.pop(number, None)
        self._take_back(number)

    def _take_back(self, number: int) -> None:
        Gio, GLib = _gi()
        self._conn.call(BUS_NAME, PATH, BUS_NAME, "CloseNotification", GLib.Variant("(u)", (number,)),
                        None, Gio.DBusCallFlags.NONE, -1, None, lambda *_: None)

    def seen(self, key: str) -> bool:
        return key in self._remember

    def forget(self) -> None:
        """After a reset: what is still on the screen goes too, and what is on its way is taken back."""
        self._round += 1
        for key in list(self._ids):
            self.withdraw(key)
        self._tokens.clear()
        self._remember.clear()

    def close(self) -> None:
        for sub in self._subs:
            self._conn.signal_unsubscribe(sub)
        self._subs = []

    # --- sending ---

    def _with_caps(self, ready: Callable, failed: Callable) -> None:
        Gio, GLib = _gi()
        if self._caps is not None:
            ready(self._caps)
            return
        self._waiting.append((ready, failed))
        if self._asking:
            return
        self._asking = True

        def answered(source, result):
            self._asking = False
            waiting, self._waiting = self._waiting, []
            try:
                self._caps = frozenset(source.call_finish(result).unpack()[0])
            except GLib.Error:
                for _ready, fail in waiting:
                    fail()
                return
            for ok, _failed in waiting:
                ok(self._caps)

        self._conn.call(BUS_NAME, PATH, BUS_NAME, "GetCapabilities", None, GLib.VariantType.new("(as)"),
                        Gio.DBusCallFlags.NONE, -1, None, answered)

    def _notify(self, key, title, body, actions, info, urgent, sound, done, caps) -> None:
        Gio, GLib = _gi()
        app, replaces, icon, summary, shown, flat, hints, timeout = notify_args(
            title, body, actions, caps, urgent, self._ids.get(key, 0), sound)
        params = GLib.Variant("(susssasa{sv}i)", (
            app, replaces, icon, summary, shown, flat,
            {name: GLib.Variant(sig, value) for name, (sig, value) in hints.items()}, timeout))

        now = self._round

        def answered(source, result):
            try:
                number = source.call_finish(result).unpack()[0]
            except GLib.Error:
                done(False)
                return
            if now != self._round:
                self._take_back(number)
                done(False)
                return
            self._keys.pop(self._ids.get(key, 0), None)
            self._ids[key], self._keys[number], self._info[key] = number, key, info
            self._remember.add(key)
            done(True)

        self._conn.call(BUS_NAME, PATH, BUS_NAME, "Notify", params, GLib.VariantType.new("(u)"),
                        Gio.DBusCallFlags.NONE, -1, None, answered)

    # --- what the server tells us ---

    def _on_token(self, _c, _s, _p, _i, _n, params) -> None:
        number, token = params.unpack()
        self._tokens[number] = token

    def _on_action(self, _c, _s, _p, _i, _n, params) -> None:
        number, action_id = params.unpack()
        key = self._keys.get(number)
        token = self._tokens.pop(number, None)
        if key is None:
            return
        info = dict(self._info.get(key, {}))
        if token:
            info["activation_token"] = token
        self._act(key, action_id, info)

    def _on_closed(self, _c, _s, _p, _i, _n, params) -> None:
        number, _reason = params.unpack()
        self._tokens.pop(number, None)
        key = self._keys.pop(number, None)
        if key is not None and self._ids.get(key) == number:
            del self._ids[key]
            self._info.pop(key, None)

    def _on_owner(self, *_args) -> None:
        """A different server has the name; its numbers and abilities are not the old one's."""
        self._caps = None
        self._ids.clear()
        self._keys.clear()
        self._info.clear()
        self._tokens.clear()
