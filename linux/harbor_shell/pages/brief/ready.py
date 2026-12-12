"""READY FOR YOU: the amber card with the Ready and Emails tabs, drawn from what ReadyPresenter describes.

`ReadyPanel.update(plan, wide)` is called after every store change and each minute; it redraws only the parts
whose description changed, and a draft being edited keeps its text, cursor and focus.
"""
from __future__ import annotations

from typing import Any

from gi.repository import Gtk

from ...kit import widgets as w
from ..day.settle import Settle
from . import ready_parts as parts
from .emails import BoardView
from .ready_parts import Do, Slot, Stack
from .ready_present import ReadyPresenter
from .ready_shapes import Empty, Found, Header, Page, Panel, Progress, ReadyBody
from .reply import ReplyBox


class PageHost(Gtk.Box):
    """A page of the large card with its reply composer under it."""

    def __init__(self, presenter: ReadyPresenter) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.presenter = presenter
        self.body = Slot()
        self.settle = Settle(presenter.ctx)
        self.reply = ReplyBox(presenter.do, presenter.edit_reply, Settle(presenter.ctx))
        self._field: w.Field | None = None
        w.pack(self, self.body, self.reply)

    def show(self, page: Page | None) -> None:
        self.set_visible(page is not None)
        if page is None:
            self.settle.watch(None)
            self.body.set(None, lambda: None)
            self.reply.show(None)
            return

        def build() -> Gtk.Widget:
            shown, self._field = parts.page(page, self.presenter.do, self.presenter.edit_draft, self.settle)
            return shown

        self.body.set(parts.blank_draft(page), build)
        field = self._field
        if page.draft is not None and field is not None and not field.view.has_focus() and field.text != page.draft.text:
            field.set_text(page.draft.text)
        self.reply.show(self.presenter.reply_view(page.reply) if page.reply else None)


def header(h: Header, do: Do) -> Gtk.Widget:
    """The sparkle, READY FOR YOU, the count, where it read from, the account menu and Analyze."""
    name = w.label("READY FOR YOU", "footnote", tone="warn", mono=True, wrap=False)
    source = w.label(" · ".join(h.source[:1]), "footnote", tone="muted", wrap=False, expand=True)
    return w.hbox(w.icon("sparkles", 12, "warn"), name, w.badge(h.count, "ready"), source, accounts(h.accounts, h.account, do),
                  parts.button(h.analyze, do) if h.analyze is not None else None, spacing=8)


def accounts(choices: tuple, current: str, do: Do) -> Gtk.Widget | None:
    """The account menu, only when there is more than one account."""
    if not choices:
        return None
    items = [w.MenuItem(c.label, lambda c=c: do(c.do, c.ref, c.arg)) for c in choices]
    return w.menu_button(current, items, style="chip", tip="Choose which account Harbor shows")


class ReadyPanel(Gtk.Box):
    """The card. Entry points: `update(plan, wide)` and `emails_tab_shown`."""

    def __init__(self, ctx: Any, live: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.ctx, self.live = ctx, live
        self.presenter = ReadyPresenter(ctx, live)
        do = self.presenter.do
        self.do = do
        self.head, self.progress, self.error = Slot(), Slot(), Slot()
        self.tabs = w.Segmented([("ready", "Ready"), ("emails", "Emails")], "ready", lambda k: do("tab", "", k),
                                name="Ready or Emails")
        self.tabs_slot = w.vbox(self.tabs)
        self.empty = Slot()
        # Ready tab
        self.page = w.classes(PageHost(self.presenter), "ready-hero")
        self.tags = parts.tag_group()
        self.rows, self.more, self.confirm, self.notes, self.acting = Stack(), Slot(), Slot(), Slot(), Slot()
        self.ready = w.vbox(self.page, self.rows, self.more, self.confirm, self.notes, self.acting, spacing=8)
        # Emails tab
        self.board_page = PageHost(self.presenter)
        self.board = BoardView(do, self.board_page)
        self.card = w.card(self.head, self.tabs_slot, self.progress, self.error, self.empty, self.ready, self.board,
                           style="ready", spacing=10)
        self.append(self.card)
        self._tabs_value: Any = None

    @property
    def emails_tab_shown(self) -> bool:
        """The Emails tab has the Brief to itself: the lists step aside."""
        return self.presenter.emails_alone

    def update(self, plan: Any, wide: bool) -> None:
        view = self.presenter.panel(plan, wide)
        self._show(view)

    def _show(self, v: Panel) -> None:
        do = self.do
        self.head.set(v.header, lambda: header(v.header, do) if v.header is not None else None)
        self.tabs_slot.set_visible(v.tabs is not None)
        if v.tabs is not None and v.tabs != self._tabs_value:
            self._tabs_value = v.tabs
            self.tabs.set_options([("ready", "Ready", v.tabs.ready), ("emails", "Emails", v.tabs.emails)], v.tabs.chosen)
        self.progress.set(v.progress, lambda: self._progress(v.progress))
        self.error.set(v.analyze_error, lambda: w.label(v.analyze_error, "footnote", tone="bad") if v.analyze_error else None)
        self.empty.set(v.empty, lambda: self._empty(v.empty))
        self.ready.set_visible(v.ready is not None)
        self.board.set_visible(v.board is not None)
        if v.ready is not None:
            self._body(v.ready)
        if v.board is not None:
            self.board_page.show(v.board.opened)
            self.board.show(v.board.sections, do)

    def _progress(self, p: Progress | None) -> Gtk.Widget | None:
        if p is None:
            return None
        return w.vbox(w.Progress(p.fraction, name=p.text), w.label(p.text, "footnote", tone="muted"), spacing=4)

    def _body(self, b: ReadyBody) -> None:
        do = self.do
        self.page.show(b.page)
        self.rows.sync(list(b.rows), lambda r: parts.row(r, do, self.tags))
        self.more.set(b.more, lambda: w.hbox(*[parts.button(x, do) for x in (b.more.show, b.more.study) if x is not None],
                                             spacing=12) if b.more is not None else None)
        self.confirm.set(b.found_confirmation, lambda: w.label(b.found_confirmation, "footnote", tone="secondary")
                         if b.found_confirmation else None)
        self.notes.set(b.notes, lambda: parts.notes(b.notes, do, self.tags) if b.notes is not None else None)
        self.acting.set(b.acting, lambda: parts.acting(b.acting, do) if b.acting is not None else None)

    def _empty(self, e: Empty | None) -> Gtk.Widget | None:
        if e is None:
            return None
        do = self.do
        top = w.hbox(w.icon("sparkles", 12, "warn"), w.label("READY FOR YOU", "footnote", tone="warn", mono=True,
                                                             wrap=False, expand=True), accounts(e.accounts, e.account, do),
                     spacing=8)
        box = [top, w.label(e.line, "body", tone="secondary"), parts.button(e.analyze, do) if e.analyze is not None else None]
        if e.acting_log is not None:
            box.append(parts.button(e.acting_log, do))
            if e.log_open:
                box.extend(parts.log(e.log, e.log_empty))
        if e.notes is not None:
            box.append(parts.notes(e.notes, do))
        return w.vbox(*box, spacing=8)


class FoundSection(Gtk.Box):
    """"Found in your mail" under the tiles, with its Add?, dismissal and notes; nothing when there is none."""

    def __init__(self, presenter: ReadyPresenter) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.presenter, self.slot = presenter, Slot()
        self.append(self.slot)

    def update(self, stamp: Any) -> None:
        found = self.presenter.found_alone(stamp)
        self.slot.set(found, lambda: self._draw(found) if found is not None else None)
        self.set_visible(found is not None)

    def _draw(self, found: Found) -> Gtk.Widget:
        do, tags = self.presenter.do, parts.tag_group()
        return w.vbox(w.section("Found in your mail"), *(parts.row(r, do, tags) for r in found.rows),
                      w.label(found.confirmation, "footnote", tone="muted") if found.confirmation else None,
                      parts.notes(found.notes, do, tags) if found.notes is not None else None, spacing=6)
