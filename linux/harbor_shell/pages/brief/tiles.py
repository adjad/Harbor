"""The Brief without the engine's cards: one sentence, four tiles, the Top 3 or a tile's list, and what to
ask next. `BriefContent` decides the words; this draws them.
"""
from __future__ import annotations

from typing import Any

from gi.repository import Gdk, Gtk

from ...kit import widgets as w
from ...logic.brief_content import BriefContent
from ...logic.brief_needs import NeedsYouSnooze
from ...logic.brief_summary import BriefDetailLine, BriefTile, BriefTiles, ComposedBrief
from ...logic.day_study import SchoolSlidesText, StudyBriefCardOpen, due_short, slide_pages
from ...logic.day_timeline import BriefSource
from ...logic.day_types import DayCalendar
from . import present
from ..day.live import MAKE_CARDS, make_cards
from .layout import RowLine, Wrap
from .lists import RowActions, plain_row

LABEL_GAP = 10
_SOURCES = {BriefSource.MAIL: "Open your mail ↗", BriefSource.MESSAGES: "Open your messages ↗"}


def label_width(lines: list[BriefDetailLine]) -> int:
    """Room for "DUE 11:59 PM"; for "10:00 AM–11:30 AM" only when a row has a span."""
    return 118 if any("–" in line.leading for line in lines) else 78


class Tiles(Gtk.Box):
    def __init__(self, ctx: Any, live: Any):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True)
        self.ctx, self.live, self.store = ctx, live, live.store
        self.rows = RowActions(ctx, live)
        self.open_tile: BriefTile | None = None
        self._all_in_mind = False
        self._all_in: set[BriefTile] = set()
        self._shown: Any = None
        self._buttons: dict[BriefTile, Gtk.Button] = {}
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)

    def update(self, content: BriefContent) -> None:
        needs = self.store.needs
        shown = (content, self.open_tile, self._all_in_mind, frozenset(self._all_in), dict(needs.busy),
                 dict(needs.failures), [needs.is_hidden(line.need) for line in content.top if line.need])
        if shown == self._shown:
            return
        self._shown = shown
        focused = next((tile for tile, button in self._buttons.items() if button.is_focus()), None)
        w.clear(self)
        self.append(w.label(content.lede, "title", selectable=True))
        if content.intro:
            self.append(self._lines([BriefDetailLine(f"intro-{i}", "How it works" if i == 0 else "", text)
                                     for i, text in enumerate(content.intro)], "How Harbor works"))
        if content.summary:
            self.append(self._in_mind(content.summary))
        self.append(self._strip(content))
        if self.open_tile is not None:
            self.append(self._tile_list(self.open_tile, content.tiles[self.open_tile].detail))
        else:
            self.append(self._top(content))
        if content.suggestions:
            self.append(w.spoken(Wrap(*(
                w.button(s.title, lambda prompt=s.prompt: self.ctx.open("ask", prompt=prompt), "chip", icon_name="open",
                         tip="Open Ask with a prompt you can review and send") for s in content.suggestions), gap=8),
                "Suggestions for this time of day"))
        if focused is not None:
            self._buttons[focused].grab_focus()

    def _changed(self) -> None:
        self.store.changed()

    # ---- the four tiles

    def _strip(self, content: BriefContent) -> Gtk.Widget:
        strip = Gtk.Box(spacing=8, homogeneous=True)
        w.spoken(strip, "Today at a glance")
        self._buttons = {}
        for tile in BriefTile:
            count, opened = content.tiles[tile].count, self.open_tile is tile
            number = w.label("–" if count is None else str(count), "input", weight="semibold",
                             tone="secondary" if not count and not opened else "primary")
            w.classes(number, "h-tabular")
            button = Gtk.Button(child=w.vbox(
                w.label(tile.title.upper(), "caption", tone="secondary" if opened else "muted", mono=True), number, spacing=3),
                css_classes=["h-button", "brief-tile", *(["open"] if opened else [])], hexpand=True)
            button.set_cursor_from_name("pointer")
            button.set_tooltip_text((f"Back to the Top 3 ({tile.shortcut})" if opened
                                     else f"Show {tile.title} ({tile.shortcut})"))
            w.spoken(button, f"{tile.title}, not read yet" if count is None else f"{tile.title}, {count}")
            button.update_state([Gtk.AccessibleState.EXPANDED], [opened])
            button.connect("clicked", lambda _b, t=tile: self.toggle(t))
            self._buttons[tile] = button
            strip.append(button)
        return strip

    def toggle(self, tile: BriefTile) -> None:
        self.open_tile = None if self.open_tile is tile else tile
        self._changed()

    def _key(self, _controller, key: int, _code: int, state: Gdk.ModifierType) -> bool:
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK):
            return False
        pressed = Gdk.keyval_name(key) or ""
        for tile in BriefTile:
            if pressed in (tile.shortcut, "KP_" + tile.shortcut):
                self.toggle(tile)
                return True
        focused = next((tile for tile, button in self._buttons.items() if button.is_focus()), None)
        step = {"Left": -1, "Up": -1, "Right": 1, "Down": 1}.get(pressed)
        if focused is None or step is None:
            return False
        self._buttons[focused.moved(step)].grab_focus()
        return True

    # ---- rows

    def _lines(self, lines: list[BriefDetailLine], spoken: str, *after: Any) -> Gtk.Widget:
        width = label_width(lines)
        box = w.vbox(*(self._plain(line, width, "secondary") for line in lines), *after, spacing=4)
        return w.spoken(box, spoken)

    def _plain(self, line: BriefDetailLine, width: int, tone: str = "primary") -> Gtk.Widget:
        name = w.label(line.leading.upper(), "caption", tone="muted", mono=True)
        name.set_size_request(width, -1)
        name.set_valign(Gtk.Align.BASELINE_FILL)
        text = w.label(line.text, "reading" if line.paragraph else "callout", tone="muted" if line.muted else tone,
                       lines=0 if line.paragraph else 2, selectable=True, expand=True)
        text.set_valign(Gtk.Align.BASELINE_FILL)
        return w.hbox(name, text, spacing=LABEL_GAP)

    def _row(self, line: BriefDetailLine, width: int) -> Gtk.Widget:
        need = line.need
        if need is None:
            return self._plain(line, width)
        controls = self.rows.controls(need, present.row_controls(need, self.store.needs))
        row = w.hbox(self._plain(line, width), controls)
        failure = self.store.needs.failures.get(need.id)
        return row if not failure else w.vbox(
            row, w.margins(w.label(failure, "chip", tone="secondary"), left=width + LABEL_GAP), spacing=3)

    def _in_mind(self, lines: list[str]) -> Gtk.Widget:
        shown, more = ComposedBrief.in_mind(lines, self._all_in_mind)
        rows = [BriefDetailLine(f"goal-{i}", "In mind" if i == 0 else "", text) for i, text in enumerate(shown)]
        button = None
        if more > 0 or self._all_in_mind and len(lines) > ComposedBrief.KEEPING_SHOWN:
            def toggle() -> None:
                self._all_in_mind = not self._all_in_mind
                self._changed()
            button = w.margins(w.button("Show fewer" if self._all_in_mind else f"Show all {len(lines)}", toggle, "link"),
                               left=label_width(rows) + LABEL_GAP)
        return self._lines(rows, "Keeping in mind", button)

    # ---- the Top 3, then what mail and texts are about

    def _top(self, content: BriefContent) -> Gtk.Widget:
        lines = NeedsYouSnooze.shown(content.top, self.store.needs.is_hidden)
        width = label_width(lines + content.glance)
        if not lines:
            lines = [BriefDetailLine("empty", "", BriefTiles.empty_top(content.unread, content.unchecked_mail), muted=True)]
        box = w.vbox(w.vbox(w.section("Top 3"), *(self._row(line, width) for line in lines), spacing=6), spacing=12)
        cards = content.study_cards
        # With no School line (nothing due this week), the study cards stand on their own.
        loose = bool(cards.cards) and not any(line.id == "glance-SCHOOL" for line in content.glance)
        if content.glance:
            # A hairline keeps a Top 3 mail item from reading as the summary's first line.
            box.append(w.divider())
            glance = w.spoken(w.vbox(spacing=6), "Mail and texts")
            for line in content.glance:
                if line.id == "glance-SCHOOL":
                    glance.append(self._school(line, content.school, width))
                    if cards.cards:
                        glance.append(self._study(cards, width, content.school.more_line is None))
                else:
                    glance.append(self._row(line, width))
            box.append(glance)
        if loose:
            box.append(self._study(cards, width, True))
        return box

    def _school(self, line: BriefDetailLine, rows: Any, width: int) -> Gtk.Widget:
        """The School line, which opens Study: the summary, then this week's work one line each."""
        today, inset = self.store.today, width + LABEL_GAP
        head = w.hbox(self._plain(line, width), w.label("Study", "chip", tone="secondary", weight="medium", wrap=False),
                      w.icon("chevron-right", 9, "secondary"), spacing=4)
        for part in _labels(head):
            part.set_selectable(False)
        box = w.vbox(head, spacing=2)
        calendar = DayCalendar(today.timezone)
        for item in rows.items:
            row = w.hbox(RowLine(w.label(item.shown_title, "body", tone="secondary", wrap=False), None,
                                 w.label(item.course, "footnote", tone="muted", wrap=False) if item.course else None, spacing=6),
                         w.label(due_short(item, today.now, calendar, today.clock_locale), "chip", tone="muted"))
            row.set_tooltip_text(" · ".join(p for p in (item.shown_title, item.course) if p))
            box.append(w.margins(row, left=inset))
        if rows.more_line:
            box.append(w.margins(w.label(rows.more_line, "footnote", tone="muted"), left=inset))
        return plain_row(box, "Your school work", lambda: self.ctx.open("study"), f"School: {line.text}. Opens Study.")

    def _study(self, cards: Any, width: int, shows_more: bool) -> Gtk.Widget:
        box = w.spoken(w.vbox(spacing=4), "Ready in Study")
        for card in cards.cards:
            slides = SchoolSlidesText.line(card.slides, slide_pages)
            text = RowLine(w.label(card.text, "body", wrap=False), None,
                           w.label(slides, "footnote", tone="muted", wrap=False) if slides else None)
            text.set_tooltip_text(card.text + ("\n" + slides if slides else ""))
            button = None
            if card.action is not None and card.action_title:
                opens = isinstance(card.action, StudyBriefCardOpen)
                title = card.action_title if opens else MAKE_CARDS
                button = w.button(title, lambda card=card: open_study(self.ctx, card), "small",
                                  say=f"{title}: {card.text}", tip="Open it in Study" if opens
                                  else "Make flash cards from these slides, in Study")
            box.append(w.hbox(text, button))
        more = cards.more_line if shows_more else None
        if more:
            box.append(w.label(more, "footnote", tone="muted"))
        return w.margins(box, left=width + LABEL_GAP)

    # ---- one tile's list

    def _tile_list(self, tile: BriefTile, detail: Any) -> Gtk.Widget:
        every = tile in self._all_in
        lines = detail.visible(every)
        width = label_width(lines)
        box = w.spoken(w.vbox(w.section(tile.title), spacing=6), tile.title)

        def toggle() -> None:
            (self._all_in.discard if every else self._all_in.add)(tile)
            self._changed()

        for line in lines:
            box.append(w.margins(w.button(line.text, toggle, "link"), left=width + LABEL_GAP) if line.toggle
                       else self._row(line, width))
        if detail.action is not None:
            title, act = detail.action.label, lambda: self.live.open_url(detail.action.url)
        elif detail.source in _SOURCES:
            title, act = _SOURCES[detail.source], lambda: self.live.open_app(detail.source.value)
        else:
            title, act = "See my day →", lambda: self.ctx.open("day")
        box.append(w.margins(w.button(title, act, "plain"), top=2, left=width + LABEL_GAP))
        return box


def open_study(ctx: Any, card: Any) -> None:
    """Study opens what it made, or makes flash cards from the slides a card names."""
    if isinstance(card.action, StudyBriefCardOpen):
        ctx.open("study", material=card.action.material_id)
    else:
        make_cards(ctx, card.action.pages, card.action.title)


def _labels(widget: Gtk.Widget) -> list[Gtk.Label]:
    if isinstance(widget, Gtk.Label):
        return [widget]
    out, child = [], widget.get_first_child()
    while child is not None:
        out += _labels(child)
        child = child.get_next_sibling()
    return out
