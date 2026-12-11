"""Search on the card: a field, an answer with its sources, and the places found."""
from __future__ import annotations

from typing import Any

from gi.repository import Gdk, GLib, Gtk

from ...kit import widgets as w
from .model import Citation, Hit, SearchModel

ICONS = {"literal": "search", "lexical": "list", "semantic": "spark"}


def _escaped(text: str) -> str:
    return GLib.markup_escape_text(w.whole(" ".join(text.split()) if text.strip() else text))


class SearchView(Gtk.Box):
    __gtype_name__ = "HarborSearch"

    def __init__(self, ctx: Any):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.ctx = ctx
        self.model = SearchModel(ctx, self._draw)
        self._reader: Any = None
        self._idle = 0
        self._rows: list[Gtk.Widget] = []
        self._shown: Any = None
        self.field = w.Field("Search this window", "Ask about this page…", changed=self._typed,
                             submitted=self._enter)
        self.field.set_hexpand(True)
        self.count = w.label("", "footnote", tone="muted", mono=True, wrap=False)
        self.busy = w.Pulse()
        self.line = w.label("", "footnote", tone="muted", lines=1)
        self.cards = w.vbox(spacing=8)
        self.list = w.vbox(spacing=2)
        self.results = w.scroll(w.vbox(self.cards, self.list, spacing=8), 360)
        w.pack(self, w.hbox(w.icon("search", 18, "secondary"), self.field, self.busy, self.count), self.line, self.results)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        ctx.on_show(self._show)
        ctx.on_hide(self._hide)
        self._draw()

    # ---- the window that was in front

    def _show(self) -> None:
        target = self.ctx.args.get("target")
        self.ctx.hold("searching")      # the person reads the other window while this is open
        if target is not None:
            self.field.set_text("")
            self.model.start_reading(target.title)
            from ...desktop.document import Reader

            self._reader = Reader(target)
            self._idle = GLib.idle_add(self._read)
        elif not self.model.text and not self.model.reading:
            self.model.problem = "Open Search with its shortcut while the window you want to search is in front."
            self._draw()
        self.field.focus()

    def _hide(self) -> None:
        self.ctx.release("searching")
        if self._idle:
            GLib.source_remove(self._idle)
            self._idle = 0
        self.model.leave()

    def _read(self) -> bool:
        if not self._reader.step():
            return GLib.SOURCE_CONTINUE
        self._idle = 0
        self.model.read(self._reader.page)
        return GLib.SOURCE_REMOVE

    # ---- typing

    def _typed(self, text: str) -> None:
        self.model.typed(text)

    def _enter(self, _text: str = "") -> None:
        self.model.choose(self.model.selected)

    def _key(self, _controller, key, _code, state) -> bool:
        if key in (Gdk.KEY_Up, Gdk.KEY_Down):
            self.model.move(1 if key == Gdk.KEY_Down else -1)
            return True
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and state & Gdk.ModifierType.CONTROL_MASK:
            self.model.ask_anyway()
            return True
        return False

    # ---- drawing

    def _draw(self) -> None:
        m, rows = self.model, self.model.rows
        self.busy.set_visible(m.busy or m.reading)
        self.count.set_text(f"{m.selected + 1}/{len(rows)}" if rows else "")
        self.line.set_text(m.line)
        self.line.set_visible(bool(m.line))
        self._draw_cards()
        if self._shown != rows:
            self._shown = rows
            w.clear(self.list)
            self._rows = [self._row(i, hit) for i, hit in enumerate(rows)]
            w.pack(self.list, *self._rows)
        for i, row in enumerate(self._rows):
            w.toggle_class(row, "selected", i == m.selected)
        if rows and m.selected:
            self._into_sight(self._rows[m.selected])
        self.results.set_visible(bool(rows or self.cards.get_first_child()))
        self.ctx.resize()

    def _into_sight(self, row: Gtk.Widget) -> None:
        found, box = row.compute_bounds(self.results.get_child())
        if found:
            self.results.get_vadjustment().clamp_page(box.get_y(), box.get_y() + box.get_height())

    def _draw_cards(self) -> None:
        m = self.model
        w.clear(self.cards)
        if m.problem or m.error:
            w.pack(self.cards, w.card(w.hbox(w.icon("warning", 14, "muted"),
                                             w.label(m.problem or m.error, "body", tone="secondary", expand=True))))
        if m.answering:
            w.pack(self.cards, w.card(w.working("Loading a stronger model for this…" if m.stronger
                                                else "Reading the passages…")))
        if m.answer:
            w.pack(self.cards, self._answer())
        if m.not_found:
            w.pack(self.cards, w.card(
                w.label("No direct answer in the matching passages." if m.can_widen
                        else "Harbor couldn't answer that from this document.", "body", tone="secondary"),
                w.hbox(w.button("Read the whole document", m.read_everything, "small")) if m.can_widen else None))

    def _answer(self) -> Gtk.Widget:
        m = self.model
        sources = [w.button(f"[{c.n}]", lambda c=c: m.show_source(c), "small", tip="Show this source")
                   for c in m.citations]
        opened = next((c for c in m.citations if c.n == m.open_citation), None)
        return w.card(
            w.label("Overview, read across the document", "footnote", tone="muted") if m.scope == "global" else None,
            w.label(m.answer, "reading", selectable=True),
            w.hbox(*sources, w.spacer(),
                   w.icon_button("copy", "Copy the answer with its source", lambda: self.ctx.copy(m.copied_answer),
                                 style="bare"), spacing=6),
            self._source(opened) if opened else None)

    def _source(self, citation: Citation) -> Gtk.Widget:
        hint = "" if self.model.can_jump else "Harbor can't jump to it in this app. Copy the quote to find it."
        return w.vbox(w.label(citation.preview, "footnote", tone="secondary", selectable=True),
                      w.hbox(w.label(hint, "footnote", tone="muted", expand=True),
                             w.button("Copy quote", lambda: self.ctx.copy(citation.preview), "small")),
                      spacing=6, css="h-code")

    def _row(self, index: int, hit: Hit) -> Gtk.Widget:
        words = w.label("", "body", tone="secondary", lines=2, expand=True)
        words.set_markup(f"{_escaped(hit.prefix)}<span weight='bold'>{_escaped(hit.match)}</span>"
                         f"{_escaped(hit.suffix)}")
        return w.row("", leading=w.hbox(w.icon(ICONS.get(hit.kind, "spark"), 12, "muted"), words),
                     trailing=w.label(str(hit.line), "footnote", tone="muted", mono=True, wrap=False),
                     on_click=lambda: self.model.choose(index))
