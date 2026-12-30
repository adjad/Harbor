"""A stand-in for PageContext, for the Linux pages' models. No GTK, no service.

    ctx = FakeContext({"GET /setup/progress": {"finished": False}})
    ctx.routes["POST /x"] = lambda body: (409, {"detail": "No."})
    page = Page(ctx)
    press(page, "connect", "imap")         # finds the control in page.view() and presses it
    ctx.sent                               # [("POST", "/x", {...}), ...]
"""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))

from harbor_shell.kit import icons  # noqa: E402
from harbor_shell.pages.settings import spec  # noqa: E402


class FakeApi:
    def __init__(self, ctx):
        self.ctx = ctx

    def _call(self, method, path, body, done):
        self.ctx.sent.append((method, path, body))
        # With no body the card sends no Content-Type, and many routes refuse a change that isn't JSON.
        assert method == "GET" or isinstance(body, dict), f"{method} {path} must send a body, {{}} at least"
        route = self.ctx.routes.get(f"{method} {path}", self.ctx.routes.get(f"{method} {path.split('?')[0]}"))
        if route is None:
            answer = (404, {"detail": "Not Found"})
        elif callable(route):
            answer = route(body)
        else:
            answer = route
        status, data = answer if isinstance(answer, tuple) else (200, answer)
        if self.ctx.slow:
            self.ctx.waiting.append(lambda: done(status, data))
        else:
            done(status, data)

    def get(self, path, body, done): self._call("GET", path, body, done)
    def post(self, path, body, done): self._call("POST", path, body, done)
    def put(self, path, body, done): self._call("PUT", path, body, done)
    def patch(self, path, body, done): self._call("PATCH", path, body, done)
    def delete(self, path, body, done): self._call("DELETE", path, body, done)

    def stream(self, path, body, event, done, method: str = "POST"):
        """Keeps the stream open: a test plays it with ctx.streams[-1].event({...}) and .done(200, {})."""
        verb = method.upper()
        self.ctx.sent.append(("STREAM", path, body))
        handle = FakeStream(event, done, path=path, method=verb)
        self.ctx.streams.append(handle)
        return handle


class FakeStream:
    def __init__(self, event, done, path: str = "", method: str = "POST"):
        self.event, self.done, self.cancelled = event, done, False
        self.path, self.method = path, method.upper()

    def cancel(self):
        self.cancelled = True


class FakeShell:
    """ctx.shell, as linux/harbor_shell/pages/__init__.py describes it."""

    def __init__(self):
        self.first_run = False
        self.rung = {"rung": "layer-shell", "sentence": "Harbor opens at the top of the screen."}
        self.keys = [
            {"id": "ask", "label": "Ask", "keys": "Ctrl+Alt+Space", "state": "on", "detail": ""},
            {"id": "voice", "label": "Ask by voice", "keys": "Ctrl+Alt+Shift+Space", "state": "on", "detail": ""}]
        self.gnome = {"offered": False, "installed": False, "enabled": False, "needs_logout": False}
        self.starts_at_login = False
        self.problem = ""               # what the next change fails with, "" for none
        self.restarts = 0
        self.asked_keys: list[str] = []

    def surface(self): return dict(self.rung)
    def hotkeys(self): return [dict(k) for k in self.keys]

    def set_hotkey(self, action, done):
        self.asked_keys.append(action)
        done(next(dict(k) for k in self.keys if k["id"] == action))

    def extension(self): return dict(self.gnome)

    def install_extension(self, done):
        if not self.problem:
            self.gnome = {**self.gnome, "installed": True, "needs_logout": True}
        done(self.problem)

    def remove_extension(self):
        if not self.problem:
            self.gnome = {**self.gnome, "installed": False, "enabled": False, "needs_logout": False}
            self.rung = {"rung": "window", "sentence": "Harbor opens in a window of its own."}
        return self.problem

    def autostart(self): return self.starts_at_login

    def set_autostart(self, on):
        if not self.problem:
            self.starts_at_login = on
        return self.problem

    def restart_service(self, done):
        self.restarts += 1
        done(self.problem)


class FakeEvents:
    def __init__(self):
        self.handlers: dict[str, list] = {}

    def on(self, kind, handler):
        self.handlers.setdefault(kind, []).append(handler)
        return lambda: self.handlers[kind].remove(handler)

    def send(self, kind, data):
        for handler in self.handlers.get(kind, []):
            handler(data)


class FakeContext:
    def __init__(self, routes: dict[str, Any] | None = None):
        self.routes = dict(routes or {})
        self.sent: list[tuple[str, str, Any]] = []
        self.streams: list[FakeStream] = []
        self.waiting: list = []
        self.slow = False
        self.api, self.shell, self.events = FakeApi(self), FakeShell(), FakeEvents()
        self.shown: list = []
        self.hidden: list = []
        self.holds: set[str] = set()
        self.pages: list[tuple[str, dict]] = []
        self.args: dict[str, Any] = {}
        self.visible = False
        self.settings: dict[str, Any] = {}      # ctx.setting / save_setting
        self.uris: list[str] = []               # ctx.open_uri
        self.copied: list[str] = []
        self.notices: list[str] = []
        self.folder: str | None = "/home/sam/Notes"     # what choose_folder answers; None is Cancel
        self.files: list[str] = []
        self.save_path: str | None = None
        self.timers: list[tuple[float, Any]] = []

    def on_show(self, fn): self.shown.append(fn)
    def on_hide(self, fn): self.hidden.append(fn)
    def hold(self, reason): self.holds.add(reason)
    def release(self, reason): self.holds.discard(reason)
    def open(self, page, **args): self.pages.append((page, args))
    def confirm(self, card): raise AssertionError("pages ask in place; only a send or a write uses ctx.confirm")
    def resize(self): pass
    def notice(self, text, *, bad=False): self.notices.append(text)
    def badge(self, count): pass
    def copy(self, text): self.copied.append(text)
    def open_uri(self, uri): self.uris.append(uri)
    def choose_folder(self, title, done): done(self.folder)
    def choose_files(self, title, done, *, patterns=None, multiple=False): done(self.files)
    def save_file(self, title, name, done): done(self.save_path)
    def setting(self, key, default=None): return self.settings.get(key, default)
    def save_setting(self, key, value): self.settings[key] = value

    def after(self, seconds, fn):
        """One call on the main thread later. Returns a cancel function."""
        entry = (seconds, fn)
        self.timers.append(entry)
        return lambda: self.timers.remove(entry) if entry in self.timers else None

    # for tests
    def show(self, **args):
        self.args, self.visible = args, True
        for fn in list(self.shown):
            fn()

    def hide(self):
        """As the shell does: every waiting `after` call is dropped too."""
        self.visible = False
        self.timers.clear()
        for fn in list(self.hidden):
            fn()

    def tick(self):
        due, self.timers = self.timers, []
        for _, fn in due:
            fn()

    def answer(self):
        due, self.waiting = self.waiting, []
        for fn in due:
            fn()


def said(model) -> str:
    """Everything the page shows, one piece a line."""
    return "\n".join(spec.words(model.view()))


def press(model, verb, *args, value=None):
    """Press the control on screen whose action starts with (verb, *args)."""
    node = spec.find(model.view(), verb, *args)
    assert node is not None, f"nothing on screen does {(verb, *args)}"
    assert getattr(node, "enabled", True), f"{(verb, *args)} is off"
    for name in ("action", "send", "stop", "submit", "less", "more"):
        action = getattr(node, name, None)
        if isinstance(action, tuple) and action[:1 + len(args)] == (verb, *args):
            break
    model.act(action, *([] if value is None else [value]))


def type_in(model, field_id, text):
    model.act(("draft", field_id), text)


BANNED = ("notch", "mac", "macos", "system settings", "finder", "keychain", "apple", "menu bar", "imessage",
          "safari", "spotlight", "cmd", "⌘", "⌥", "dock", "full disk access", "touch bar",
          "todo", "coming soon", "beta", "not yet implemented")


def nodes(thing):
    """Every node on the page, outermost first."""
    if isinstance(thing, tuple):
        for item in thing:
            yield from nodes(item)
    elif dataclasses.is_dataclass(thing):
        yield thing
        for field in dataclasses.fields(thing):
            yield from nodes(getattr(thing, field.name))


def check_words(model) -> None:
    """The wording rule (no Mac terms, no unfinished-sounding labels), and that the page can be
    drawn as written: icons the kit has, no switch without words beside it, rows only in cards."""
    import re
    text = said(model).lower()
    for word in BANNED:
        assert not re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text), f"{word!r} is on screen:\n{text}"
    view = model.view()
    for node in nodes(view):
        if icon := getattr(node, "icon", ""):
            icons.resolve(icon)
    in_rows = {id(control) for node in nodes(view) if isinstance(node, spec.Row) for control in node.controls}
    in_cards = {id(row) for node in nodes(view) if isinstance(node, spec.Card) for row in node.rows}
    for node in nodes(view):
        if isinstance(node, spec.Row):
            assert id(node) in in_cards, f"the row {node.title!r} is not in a card"
        if isinstance(node, spec.Switch):
            assert id(node) in in_rows, f"the switch {node.label!r} has no words beside it"
