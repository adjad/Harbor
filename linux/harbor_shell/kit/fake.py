"""A PageContext with no service, no card and no display, for tests and previews.

    ctx = FakeContext()
    ctx.api.reply("GET", "/proactive/day", {"blocks": []})
    page = DayModel(ctx); ctx.show()
    assert ctx.api.calls[0].path == "/proactive/day"

Callbacks run at once. Set `ctx.api.hold = True` to queue them and `ctx.api.flush()` to run
them, which is how to test a reply that lands after the page was left.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any, Callable

from ..pages import Answer, ConfirmCard, PageSpec


@dataclass
class Call:
    method: str
    path: str
    body: Any = None
    http_method: str | None = None

    def __post_init__(self) -> None:
        if self.http_method is None and self.method != "STREAM":
            self.http_method = self.method


class FakeStream:
    def __init__(self, event: Callable[[dict], Any], done: Callable | None,
                 path: str = "", method: str = "POST"):
        self._event, self._done = event, done
        self.path, self.method = path, method.upper()
        self.cancelled = self.finished = False

    def cancel(self) -> None:
        self.cancelled = True

    def send(self, *events: dict) -> None:
        for event in events:
            if not (self.cancelled or self.finished):
                self._event(event)

    def finish(self, status: int = 200, body: Any = None) -> None:
        if not (self.cancelled or self.finished):
            self.finished = True
            if self._done:
                self._done(status, body)


class FakeApi:
    """Answers from `reply(...)`. An unexpected call gets 404 and is still recorded."""

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.streams: list[FakeStream] = []
        self.hold = False
        self._replies: dict[tuple[str, str], deque] = defaultdict(deque)
        self._events: dict[str, list[dict]] = {}
        self._waiting: deque[Callable[[], Any]] = deque()

    def reply(self, method: str, path: str, body: Any = None, status: int = 200) -> None:
        """Queues an answer; the last one queued for a path repeats. A function is called with the
        request body, and returns the reply's."""
        self._replies[method.upper(), path].append((status, body))

    def stream_events(self, path: str, *events: dict) -> None:
        """Sent as soon as the stream opens, and then it ends. Without this, drive
        `ctx.api.streams[-1]` by hand."""
        self._events[path] = list(events)

    def sent(self, method: str, path: str) -> list[Any]:
        return [c.body for c in self.calls if (c.method, c.path) == (method.upper(), path)]

    def _call(self, method: str, path: str, body: Any, done: Callable | None) -> None:
        self.calls.append(Call(method, path, body))
        queue = self._replies.get((method, path))
        if not queue:
            status, answer = 404, {"detail": "no fake reply"}
        else:
            status, answer = queue.popleft() if len(queue) > 1 else queue[0]
            if callable(answer):
                answer = answer(body)
        if done:
            self._waiting.append(lambda: done(status, answer))
            if not self.hold:
                self.flush()

    def flush(self) -> None:
        while self._waiting:
            self._waiting.popleft()()

    def get(self, path, body=None, done=None):
        self._call("GET", path, body, done)

    def post(self, path, body=None, done=None):
        self._call("POST", path, body, done)

    def put(self, path, body=None, done=None):
        self._call("PUT", path, body, done)

    def patch(self, path, body=None, done=None):
        self._call("PATCH", path, body, done)

    def delete(self, path, body=None, done=None):
        self._call("DELETE", path, body, done)

    def data(self, path, done):
        self._call("GET", path, None, done)

    def stream(self, path, body, event, done=None, method: str = "POST") -> FakeStream:
        verb = method.upper()
        self.calls.append(Call("STREAM", path, body, verb))
        handle = FakeStream(event, done, path=path, method=verb)
        self.streams.append(handle)
        if path in self._events:
            handle.send(*self._events[path])
            handle.finish()
        return handle


class FakeEvents:
    def __init__(self) -> None:
        self.handlers: dict[str, list[Callable]] = defaultdict(list)

    def on(self, kind: str, handler: Callable[[dict], Any]) -> Callable[[], None]:
        self.handlers[kind].append(handler)
        return lambda: self.handlers[kind].remove(handler) if handler in self.handlers[kind] else None

    def emit(self, kind: str, **data: Any) -> None:
        event = {"type": kind, **data}
        for handler in [*self.handlers[kind], *self.handlers["*"]]:
            handler(event)


class FakeShell:
    """Change the attributes to try other machines."""

    def __init__(self) -> None:
        self.first_run = False
        self.rung = {"rung": "layer-shell", "sentence": "Harbor opens at the top of the screen."}
        self.keys = [
            {"id": "ask", "label": "Ask", "keys": "Ctrl+Alt+Space", "state": "on", "detail": ""},
            {"id": "voice", "label": "Ask by voice", "keys": "Ctrl+Alt+Shift+Space", "state": "on", "detail": ""},
            {"id": "look", "label": "Look", "keys": "Ctrl+Alt+L", "state": "on", "detail": ""},
            {"id": "search", "label": "Search", "keys": "Ctrl+Alt+F", "state": "on", "detail": ""}]
        self.gnome = {"offered": False, "installed": False, "enabled": False, "needs_logout": False}
        self.starts_at_login = False
        self.problem = ""
        self.restarts, self.downloads, self.vault_answers = 0, 0, []
        self.unlocks: list[tuple] = []      # invented test values only
        self.state = {"state": "ready", "detail": ""}
        self.picture = {"ok": False, "reason": "There is no screen here."}

    def service(self):
        return dict(self.state)

    def surface(self):
        return dict(self.rung)

    def hotkeys(self):
        return [dict(k) for k in self.keys]

    def set_hotkey(self, action, done):
        done(next(dict(k) for k in self.keys if k["id"] == action))

    def extension(self):
        return dict(self.gnome)

    def install_extension(self, done):
        done(self.problem)

    def remove_extension(self):
        if not self.problem:
            self.gnome.update(installed=False, enabled=False, needs_logout=False)
        return self.problem

    def autostart(self):
        return self.starts_at_login

    def set_autostart(self, on):
        if not self.problem:
            self.starts_at_login = on
        return self.problem

    def restart_service(self, done, download=False, vault=None, question=None, unlock=None):
        self.restarts += 1
        self.downloads += download
        if vault is not None:
            self.vault_answers.append((vault, (question or {}).get("pending")))
        if unlock is not None:
            self.unlocks.append(unlock)
        done(self.problem)

    def look(self, region, done):
        done(dict(self.picture))


class FakeContext:
    """Records what the page asked for. `answers` are the replies to `confirm`, in order; when
    they run out the answer is no."""

    def __init__(self, page: PageSpec | None = None, *, wide: bool = False, answers: list[Answer] | None = None,
                 settings: dict[str, Any] | None = None):
        self.page = page or PageSpec(id="fake", title="Fake", order=0, build=lambda _ctx: None)
        self.api, self.events, self.shell = FakeApi(), FakeEvents(), FakeShell()
        self.timers: list[tuple[float, Callable[[], Any]]] = []
        self.folder: str | None = None
        self.args: dict[str, Any] = {}
        self.wide, self.visible = wide, False
        self.answers = deque(answers or [])
        self.settings = dict(settings or {})
        self.holds: set[str] = set()
        self.confirmed: list[ConfirmCard] = []
        self.opened: list[tuple[str, dict]] = []
        self.notices: list[str] = []
        self.copied: list[str] = []
        self.uris: list[str] = []
        self.files: list[str] = []
        self.save_path: str | None = None
        self.abilities: set[str] = set()
        self.asked_for: list[str] = []
        self.waiting = ""
        self.count = 0
        self.resizes = 0
        self._show: list[Callable] = []
        self._hide: list[Callable] = []
        self._wide: list[Callable] = []

    # What a test does.
    def start(self) -> None:
        """What the card does once the service answers, for a page with a `start`."""
        if self.page.start:
            self.page.start(self)

    def show(self, **args: Any) -> None:
        self.args, self.visible = args, True
        for fn in list(self._show):
            fn()

    def hide(self) -> None:
        self.visible = False
        self.timers.clear()
        for fn in list(self._hide):
            fn()

    def set_wide(self, wide: bool) -> None:
        self.wide = wide
        for fn in list(self._wide):
            fn(wide)

    def run_timers(self) -> None:
        """Runs every waiting `after` call, soonest first."""
        due, self.timers = sorted(self.timers, key=lambda t: t[0]), []
        for _, fn in due:
            fn()

    # What a page does.
    def after(self, seconds, fn):
        timer = (seconds, fn)
        self.timers.append(timer)
        return lambda: self.timers.remove(timer) if timer in self.timers else None

    def on_show(self, fn):
        self._show.append(fn)

    def on_hide(self, fn):
        self._hide.append(fn)

    def on_wide(self, fn):
        self._wide.append(fn)

    def hold(self, reason):
        self.holds.add(reason)

    def release(self, reason):
        self.holds.discard(reason)

    def open(self, page_id, **args):
        self.opened.append((page_id, args))

    def can(self, what):
        return what in self.abilities

    def attention(self, sentence):
        self.asked_for.append(sentence)
        self.waiting = sentence

    def attention_over(self):
        self.waiting = ""

    def resize(self):
        self.resizes += 1

    def confirm(self, card, done=None):
        self.confirmed.append(card)
        answer = self.answers.popleft() if self.answers else Answer()
        if done is None:
            return answer
        done(answer)
        return None

    def notice(self, text, *, bad=False):
        self.notices.append(text)

    def badge(self, count):
        self.count = count

    def copy(self, text):
        self.copied.append(text)

    def open_uri(self, uri):
        self.uris.append(uri)

    def choose_files(self, title, done, *, patterns=None, multiple=False):
        done(self.files if multiple else self.files[:1])

    def choose_folder(self, title, done):
        done(self.folder)

    def save_file(self, title, name, done):
        done(self.save_path)

    def setting(self, key, default=None):
        return self.settings.get(key, default)

    def save_setting(self, key, value):
        self.settings[key] = value
