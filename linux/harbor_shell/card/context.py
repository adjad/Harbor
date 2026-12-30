"""The PageContext every page gets in the real card (Interface 3, pages/__init__.py)."""
from __future__ import annotations

from typing import Any, Callable

from gi.repository import Gio, GLib, Gtk

from ..kit import markdown
from ..pages import Answer, ConfirmCard, PageSpec
from .backend import Stream


class _Nobody:
    """Stands in for the card once a page was thrown away: what that page still asks for does nothing."""

    wide = False

    def __init__(self) -> None:
        self.settings = self

    def get(self, _key: str, default: Any = None) -> Any:
        return default

    def ask(self, _card: ConfirmCard, done: Callable[[Answer], Any]) -> None:
        done(Answer())

    def aside(self) -> Callable[[], None]:
        return lambda: None

    def can(self, _what: str) -> bool:
        return False

    def __getattr__(self, _name: str) -> Callable[..., None]:
        return lambda *_args, **_more: None


class _Calls:
    """The service, for one page. Once that page was thrown away it neither sends nor hears anything."""

    def __init__(self, api: Any):
        self._api, self._streams = api, []
        self.over = False

    def _send(self, verb: str, path: str, *args: Any, done: Callable[..., Any] | None) -> None:
        if not self.over:
            getattr(self._api, verb)(path, *args, done and (lambda *answer: None if self.over else done(*answer)))

    def get(self, path, body=None, done=None):
        self._send("get", path, body, done=done)

    def post(self, path, body=None, done=None):
        self._send("post", path, body, done=done)

    def put(self, path, body=None, done=None):
        self._send("put", path, body, done=done)

    def patch(self, path, body=None, done=None):
        self._send("patch", path, body, done=done)

    def delete(self, path, body=None, done=None):
        self._send("delete", path, body, done=done)

    def data(self, path, done):
        self._send("data", path, done=done)

    def stream(self, path, body, event, done=None, method: str = "POST"):
        if self.over:
            return Stream()
        handle = (self._api.stream(path, body, event, done) if method.upper() == "POST"
                  else self._api.stream(path, body, event, done, method=method))
        self._streams = [s for s in self._streams if not s.cancelled] + [handle]
        return handle

    def end(self) -> None:
        self.over = True
        for handle in self._streams:
            handle.cancel()
        self._streams.clear()


class _Heard:
    """Hub events, for one page."""

    def __init__(self, events: Any):
        self._events, self._stops = events, []
        self.over = False

    def on(self, kind: str, handler: Callable[[dict], Any]) -> Callable[[], None]:
        if self.over:
            return lambda: None
        stop = self._events.on(kind, lambda event: None if self.over else handler(event))
        self._stops.append(stop)
        return stop

    def end(self) -> None:
        self.over = True
        for stop in self._stops:
            stop()
        self._stops.clear()


class Context:
    def __init__(self, card: Any, page: PageSpec):
        self._card, self.page = card, page
        self.shell, self.api, self.events = card.shell, _Calls(card.service.api), _Heard(card.service.events)
        self.args: dict[str, Any] = {}
        self.visible = False
        self._show: list[Callable[[], Any]] = []
        self._hide: list[Callable[[], Any]] = []
        self._wide: list[Callable[[bool], Any]] = []
        self._timers: set[int] = set()

    # ---- what the card does

    def shown(self, args: dict[str, Any]) -> None:
        self.args, self.visible = args, True
        for fn in list(self._show):
            fn()

    def hidden(self) -> None:
        if not self.visible:
            return
        self.visible = False
        for timer in list(self._timers):
            GLib.source_remove(timer)
        self._timers.clear()
        for fn in list(self._hide):
            fn()

    def end(self) -> None:
        """The page is thrown away. Whatever of it still runs changes nothing and saves nothing."""
        self._card = _Nobody()
        self.api.end()
        self.events.end()
        self.hidden()       # last: a page's own handler may fail

    def widened(self, wide: bool) -> None:
        for fn in list(self._wide):
            fn(wide)

    # ---- what a page does

    @property
    def wide(self) -> bool:
        return self.page.wide and self._card.wide

    def on_show(self, fn):
        self._show.append(fn)

    def on_hide(self, fn):
        self._hide.append(fn)

    def on_wide(self, fn):
        self._wide.append(fn)

    def after(self, seconds, fn):
        source = 0

        def run() -> bool:
            self._timers.discard(source)
            fn()
            return GLib.SOURCE_REMOVE

        def cancel() -> None:
            if source in self._timers:
                self._timers.discard(source)
                GLib.source_remove(source)

        source = GLib.timeout_add(max(1, int(seconds * 1000)), run)
        self._timers.add(source)
        return cancel

    def hold(self, reason):
        self._card.hold(f"{self.page.id}:{reason}")

    def release(self, reason):
        self._card.release(f"{self.page.id}:{reason}")

    def open(self, page_id, **args):
        self._card.show_page(page_id, args)

    def can(self, what):
        return self._card.can(what)

    def attention(self, sentence):
        self._card.attention(self.page.id, sentence)

    def attention_over(self):
        self._card.attention_over(self.page.id)

    def resize(self):
        self._card.fit_soon()

    def confirm(self, card: ConfirmCard, done=None):
        if done is not None:
            self._card.ask(card, done)
            return None
        loop, found = GLib.MainLoop(), []

        def answered(answer: Answer) -> None:
            found.append(answer)
            loop.quit()

        self._card.ask(card, answered)
        if not found:
            loop.run()
        return found[0] if found else Answer()

    def notice(self, text, *, bad=False):
        self._card.notice(text, bad=bad)

    def badge(self, count):
        self._card.badge(self.page.id, count)

    def copy(self, text):
        markdown.copy_text(text)

    def open_uri(self, uri):
        """Web pages, and files the person asked for. Anything else is refused."""
        if uri.startswith("/"):
            uri = GLib.filename_to_uri(uri, None)
        if not uri.lower().startswith(("http://", "https://", "file:///", "mailto:")):
            self.notice("Harbor doesn't open that kind of link.", bad=True)
            return

        def opened(_source, result) -> None:
            try:
                Gio.AppInfo.launch_default_for_uri_finish(result)
            except GLib.Error:
                self.notice("Nothing on this computer could open that.", bad=True)

        Gio.AppInfo.launch_default_for_uri_async(uri, self._card.launch_context(), None, opened)
        self._card.step_back()

    def _dialog(self, title: str) -> Gtk.FileDialog:
        return Gtk.FileDialog(title=title, modal=True)

    def _file(self, start: Callable, finish: Callable, done: Callable[[Any], Any], empty: Any) -> None:
        """The card steps aside while the desktop's own file window is up, and comes back after."""
        back = self._card.aside()

        def chosen(dialog, result) -> None:
            try:
                found = finish(dialog, result)
            except GLib.Error:
                found = empty           # closed without choosing
            back()
            done(found)

        start(self._card.dialog_parent(), None, chosen)

    def choose_files(self, title, done, *, patterns=None, multiple=False):
        dialog = self._dialog(title)
        if patterns:
            wanted = Gtk.FileFilter(name="Files Harbor can read")
            for pattern in patterns:
                wanted.add_suffix(pattern[2:]) if pattern.startswith("*.") else wanted.add_pattern(pattern)
            dialog.set_default_filter(wanted)
        if multiple:
            self._file(dialog.open_multiple, lambda d, r: [p for p in (f.get_path() for f in d.open_multiple_finish(r)) if p],
                       done, [])
        else:
            self._file(dialog.open, lambda d, r: [p for p in [d.open_finish(r).get_path()] if p], done, [])

    def choose_folder(self, title, done):
        dialog = self._dialog(title)
        self._file(dialog.select_folder, lambda d, r: d.select_folder_finish(r).get_path(), done, None)

    def save_file(self, title, name, done):
        dialog = self._dialog(title)
        dialog.set_initial_name(name)
        self._file(dialog.save, lambda d, r: d.save_finish(r).get_path(), done, None)

    def setting(self, key, default=None):
        return self._card.settings.get(key, default)

    def save_setting(self, key, value):
        self._card.settings.set(key, value)
        self._card.setting_changed(key)
