"""The Day's rows and small panels, drawn from the values in `shapes.py`. Nothing here decides a word or a
rule: it draws what `present.py` made and hands a button's `do` tuple back through `do`."""
from __future__ import annotations

from typing import Any, Callable

from gi.repository import Gtk

from ...kit import theme, widgets as w
from . import shapes as s
from .settle import Settle

TIME_COLUMN = 62
BAR = 3


def time_column(widget: Gtk.Widget) -> Gtk.Widget:
    widget.set_size_request(round(TIME_COLUMN * theme.current().scale), -1)
    widget.set_valign(Gtk.Align.START)
    return widget


class Drawing:
    """Draws rows, panels and buttons; `do` runs a button's action."""

    def __init__(self, do: Callable[[tuple], Any], asks: Settle):
        self.do = do
        # Delete in a row's question stands about where the Cancel that asked it was, so it waits a moment. One
        # for the page: only one reminder asks at a time (DayReminderCancel.asking).
        self.asks = asks
        # The shrinking Undo line of each card event, moved by the page once a second.
        self.countdowns: dict[str, w.Progress] = {}

    # ---- buttons

    def button(self, a: s.Act, style: str = "small", settle: Settle | None = None) -> Gtk.Button:
        style = "primary" if a.primary and style == "chip" else "danger" if a.danger else style
        do = self.do if settle is None else settle.only(self.do)
        return w.button(a.label, lambda: do(a.do), style, tip=a.tip, say=a.say, enabled=a.enabled)

    def items(self, acts: tuple[s.Act | None, ...]) -> list[Any]:
        return [None if a is None else w.MenuItem(a.label, lambda a=a: self.do(a.do), enabled=a.enabled)
                for a in acts]

    def more(self, acts: tuple[s.Act | None, ...], name: str) -> Gtk.Widget:
        button = w.menu_button("", lambda: self.items(acts), style="", icon_name="more", tip="More")
        w.spoken(button, f"More actions for {name}")
        return button

    def menu_chip(self, title: str, acts: tuple[s.Act, ...], tip: str) -> Gtk.Widget:
        return w.menu_button(title, lambda: self.items(acts), style="chip", tip=tip)

    def line(self, line: s.Line, role: str = "small") -> Gtk.Widget:
        text = w.label(line.text, role, tone=line.tone, expand=True)
        return w.hbox(text, self.button(line.act, "chip") if line.act else None, spacing=8)

    # ---- an agenda or Later today row

    def trailing(self, r: s.Row) -> Gtk.Widget | None:
        if r.question is not None:
            words, keep, delete = r.question
            sure = self.button(delete, settle=self.asks)
            self.asks.watch(sure)
            return w.hbox(w.label(words, "chip", weight="medium", wrap=False), self.button(keep), sure, spacing=6)
        if r.busy:
            return w.label(r.busy, "chip", tone="muted", wrap=False)
        if not r.buttons and not r.menu:
            return None
        return w.hbox(*[self.button(a) for a in r.buttons], self.more(r.menu, r.title) if r.menu else None, spacing=4)

    def words(self, r: s.Row, lines: int = 2) -> Gtk.Widget:
        tone = "secondary" if r.style == "usual" else "primary"
        head = w.hbox(w.icon(r.icon, 10, "secondary") if r.icon else None,
                      w.label(r.title, "callout", tone=tone, weight="semibold", lines=lines, expand=True), spacing=5)
        if r.struck:
            w.classes(head, "day-struck")
        bad = r.status_bad or bool(r.failure)
        detail = w.label(r.detail, "footnote", tone="bad" if bad and not r.failure and r.status_bad else "muted",
                         lines=2) if r.detail else None
        return w.vbox(head, detail, w.label(r.covers, "footnote", tone="muted", lines=1) if r.covers else None,
                      w.label(r.status, "footnote", tone="bad" if r.status_bad else "muted", lines=1) if r.status else None,
                      w.label(r.failure, "footnote", tone="bad", lines=2) if r.failure else None, spacing=2)

    def agenda_row(self, r: s.Row) -> Gtk.Widget:
        gutter = time_column(w.vbox(
            w.label(r.top, "body", tone="bad" if r.style == "overdue" else "primary", weight="semibold", wrap=False),
            w.label(r.bottom, "footnote", tone="muted", wrap=False) if r.bottom else None, spacing=1, css="h-tabular"))
        text = self.words(r)
        text.set_hexpand(True)
        trailing = self.trailing(r)
        if trailing is not None:
            trailing.set_valign(Gtk.Align.START)
        body = w.hbox(text, trailing, spacing=8, css=f"day-bar day-bar-{r.style}")
        body.set_valign(Gtk.Align.START)
        line = w.hbox(gutter, body, spacing=10, css="day-row")
        line.set_valign(Gtk.Align.START)
        body.set_hexpand(True)
        return self.finish(line, r)

    def lane_row(self, r: s.Row) -> Gtk.Widget:
        time = time_column(w.label(r.top, "callout", tone="bad" if r.style == "overdue" else "primary", weight="semibold",
                                   wrap=False))
        bar = w.Progress(r.fraction, name="How long it runs", height=4) if r.fraction is not None else Gtk.Box()
        # A Progress is never narrower than 40; the empty one matches it, so every title starts at one place.
        bar.set_size_request(max(40, round(30 * theme.current().scale)), 4)
        bar.set_hexpand(False)
        bar.set_valign(Gtk.Align.START)
        bar.set_margin_top(8)
        text = self.words(r, 1)
        text.set_hexpand(True)
        trailing = self.trailing(r)
        line = w.hbox(time, bar, text, trailing, spacing=10, css="day-row")
        line.set_valign(Gtk.Align.START)
        return self.finish(line, r)

    def finish(self, line: Gtk.Widget, r: s.Row) -> Gtk.Widget:
        line.set_tooltip_text(r.tip or None)
        w.spoken(line, r.spoken)
        line.set_opacity(0.45 if r.over else 1)
        return line

    def now_mark(self, mark: s.NowMark) -> Gtk.Widget:
        rule = Gtk.Box(css_classes=["day-now-rule"], hexpand=True, valign=Gtk.Align.CENTER)
        line = w.hbox(time_column(w.label(mark.time, "footnote", tone="bad", weight="semibold", wrap=False)), rule,
                      spacing=10, css="h-tabular")
        return w.spoken(line, f"Now, {mark.time}")

    def free_row(self, free: s.Free) -> Gtk.Widget:
        return w.hbox(time_column(Gtk.Box()), w.label(free.text, "footnote", tone="muted", expand=True),
                      spacing=10, css="day-free")

    def earlier(self, a: s.Act, text: str) -> Gtk.Widget:
        shown = a.label if not text else f"{a.label}: {text}"
        return w.button(shown, lambda: self.do(a.do), "link", trailing_icon="chevron-down" if not text else "chevron-right",
                        tip=a.tip, say=a.say)

    def more_line(self, a: s.Act) -> Gtk.Widget:
        button = w.button(a.label, lambda: self.do(a.do), "plain", tip=a.label,
                          trailing_icon="chevron-up" if a.label == "Show fewer" else "chevron-down")
        button.set_margin_start(round(TIME_COLUMN * theme.current().scale) + 10)
        return button

    # ---- the Next card

    def next_card(self, n: s.Next) -> Gtk.Widget:
        if n.row is None:
            return w.hbox(w.label("NEXT", "chip", tone="muted", mono=True, wrap=False),
                          w.label(n.nothing, "body", tone="secondary", expand=True), spacing=8)
        r = n.row
        head = w.hbox(w.label(n.label, "chip", tone="warn", mono=True, weight="medium", wrap=False), w.spacer(),
                      w.label(n.free, "small", tone="secondary", wrap=False) if n.free else None)
        title = w.label(r.title, "headline", weight="semibold", lines=2, expand=True)
        if r.struck:
            w.classes(title, "day-struck")
        trailing = self.trailing(r)
        extra = [w.label(r.detail, "small", tone="secondary", lines=2)]
        for text, bad in ((r.status, r.status_bad), (r.failure, True)):
            if text:
                extra.append(w.label(text, "footnote", tone="bad" if bad else "muted", lines=2))
        card = w.card(head, w.hbox(title, trailing, spacing=10), *extra, spacing=4)
        return w.spoken(card, r.spoken)

    # ---- the week

    def week(self, week: s.Week) -> Gtk.Widget:
        cards = []
        for c in week.cards:
            tone = "on-light" if c.shown else "secondary"
            count = c.count if week.full or c.shown else ""
            top = w.hbox(w.label(c.weekday, "caption", tone="on-light" if c.shown else "muted", mono=True, wrap=False),
                         spacing=4)
            number = w.label(str(c.number), "title", tone="on-light" if c.shown else "primary", weight="semibold",
                             wrap=False)
            parts = [top, number]
            if count:
                parts.append(w.label(count, "caption", tone=tone, wrap=False))
            if c.has_load and (week.full or c.shown):
                parts.append(LoadBar(c.segments, c.now, c.shown))
            box = w.vbox(*parts, spacing=2)
            button = Gtk.Button(child=box, css_classes=["day-week"], hexpand=True, tooltip_text=c.tip)
            w.toggle_class(button, "shown", c.shown)
            w.toggle_class(button, "today", c.today)
            button.set_cursor_from_name("pointer")
            w.spoken(button, c.spoken)
            button.connect("clicked", lambda _b, do=c.do: self.do(do))
            cards.append(button)
        row = Gtk.Box(spacing=6, homogeneous=True)
        for card in cards:
            row.append(card)
        return row

    # ---- small panels

    def offer(self, offer: s.Offer) -> Gtk.Widget:
        return w.hbox(w.label(offer.text, "small", tone="secondary", lines=3, expand=True),
                      *[self.button(a) for a in offer.acts], spacing=8)

    def stale(self, stale: s.Stale) -> Gtk.Widget:
        head = w.hbox(w.heading("Old reminders", "small"), w.spacer(), self.button(stale.keep_all) if stale.keep_all else None)
        rows = []
        for r in stale.rows:
            words = w.vbox(w.label(r.title, "body", lines=2), w.label(r.detail, "footnote", tone="muted", lines=1),
                           w.label(r.failure, "footnote", tone="bad", lines=2) if r.failure else None, spacing=1)
            words.set_hexpand(True)
            end = w.working("") if r.busy else w.hbox(*[self.button(a) for a in r.acts], spacing=6)
            rows.append(w.hbox(words, end, spacing=8))
        more = w.button(stale.more.label, lambda: self.do(stale.more.do), "plain") if stale.more else None
        return w.vbox(head, w.label(stale.explanation, "footnote", tone="muted"), *rows, more, spacing=6)

    def fit(self, fit: s.Fit) -> Gtk.Widget:
        rows = []
        for r in fit.rows:
            words = w.vbox(w.label(r.title, "body", lines=2),
                           w.label(r.detail, "footnote", tone="muted", lines=3) if r.detail else None,
                           w.label(r.failure, "footnote", tone="bad", lines=2) if r.failure else None, spacing=1)
            words.set_hexpand(True)
            end = (w.working("") if r.busy else w.label("ADDED ✓", "caption", tone="muted", mono=True, wrap=False)
                   if r.added else None)
            rows.append(w.hbox(w.icon(r.icon, 11, "muted"), words, end, *([] if r.busy else [
                self.button(a) for a in r.acts]), spacing=9))
        more = w.label(fit.more, "footnote", tone="muted") if fit.more else None
        waiting = None
        if fit.waiting is not None:
            waiting = w.button(fit.waiting.label, lambda: self.do(fit.waiting.do), "plain", icon_name="mail",
                               trailing_icon="chevron-right", tip=fit.waiting.tip)
        return w.vbox(w.section("Still to fit"), *rows, more, waiting, spacing=5)

    def school(self, school: s.School) -> Gtk.Widget:
        lines = []
        for r in school.rows:
            course = w.label(r.course, "footnote", tone="muted", wrap=False)
            course.set_max_width_chars(14)
            lines.append(w.hbox(w.icon(r.icon, 11, "muted"), w.label(r.title, "body", wrap=False, expand=True), course,
                                w.label(r.due, "small", tone="secondary", wrap=False, ), spacing=9, css="h-tabular"))
        head = w.section("School this week", w.label(school.more, "small", tone="secondary", wrap=False))
        box = w.vbox(head, *lines, spacing=3)
        button = Gtk.Button(child=box, css_classes=["h-row", "clickable"], hexpand=True)
        button.set_cursor_from_name("pointer")
        button.set_tooltip_text(school.open.tip)
        w.spoken(button, school.spoken, school.open.say)
        button.connect("clicked", lambda _b: self.do(school.open.do))
        return button

    # ---- the move panel

    def mover(self, m: s.Mover) -> Gtk.Widget:
        head = w.hbox(self.button(m.back, "plain"), w.label(m.title, "body", weight="medium", wrap=False, expand=True),
                      w.label(m.now_label, "caption", tone="muted", wrap=False), spacing=8)
        parts: list[Gtk.Widget | None] = [head]
        if m.state == "loading":
            parts.append(w.working(m.text))
        elif m.state == "failed":
            parts.append(w.hbox(w.label(m.text, "small", tone="muted", expand=True),
                                self.button(m.retry, "chip") if m.retry else None))
        elif m.state == "none":
            parts.append(w.label(m.text, "small", tone="muted"))
        for slot in m.slots:
            parts.append(w.hbox(w.label(slot.label, "callout", weight="medium", wrap=False),
                                w.label(slot.reason, "footnote", tone="muted", lines=1, expand=True),
                                self.button(slot.act, "chip"), spacing=8))
        if m.other:
            parts.append(w.hbox(self.menu_chip(m.day_label, m.days, "Choose a day"),
                                self.menu_chip(m.time_label, m.times, "Choose a time"),
                                self.button(m.go, "chip") if m.go else None, spacing=8))
        elif m.other_act is not None:
            parts.append(self.button(m.other_act, "chip"))
        parts.append(w.label(m.note, "caption", tone="muted"))
        panel = w.card(*parts, spacing=8)
        return w.spoken(panel, m.title)

    # ---- the evening check-in

    def checkin(self, c: s.CheckIn) -> Gtk.Widget:
        self.countdowns.clear()
        parts: list[Gtk.Widget | None] = [
            w.hbox(w.label(c.title.upper(), "chip", tone="secondary", weight="semibold", wrap=False),
                   w.label(c.headline, "caption", tone="muted", wrap=False) if c.headline else None, spacing=6)]
        if c.first:
            parts.append(w.label(c.first, "small", tone="secondary"))
        for t in c.tasks:
            words = w.vbox(w.label(t.title, "body", weight="medium", lines=2),
                           w.label(t.carried, "caption", tone="muted") if t.carried else None, spacing=1)
            words.set_hexpand(True)
            parts.append(w.hbox(words, *[self.button(a, "chip") for a in t.acts], spacing=8))
        if c.mover is not None:
            parts.append(self.mover(c.mover))
        if c.events:
            parts.append(w.label(c.events_line, "body"))
            parts += [self.event_row(e) for e in c.events]
        parts += [w.label(o.text, "small", tone=o.tone) for o in c.outcomes]
        if c.error:
            parts.append(w.label(c.error, "footnote", tone="bad"))
        if c.done is not None:
            parts.append(w.hbox(w.label(c.footer, "caption", tone="muted", lines=1, expand=True), self.button(c.done, "chip")))
        return w.card(*parts, spacing=10)

    def event_row(self, e: s.EventRow) -> Gtk.Widget:
        title = w.label(e.title, "body", weight="medium", lines=1, expand=True)
        if e.struck:
            w.classes(title, "day-struck")
        time = w.label(e.time, "small", tone="secondary", wrap=False)
        time.set_size_request(round(TIME_COLUMN * theme.current().scale), -1)
        end: list[Gtk.Widget | None] = []
        if e.undo is not None:
            end += [w.label(e.undo_text, "small", tone="secondary", wrap=False), self.button(e.undo, "chip")]
        elif e.quiet:
            end.append(w.label(e.quiet, "small", tone="muted", wrap=False))
        else:
            end += [self.button(a, "chip") for a in e.buttons]
        top = w.hbox(time, title, *end, spacing=8)
        extra: list[Gtk.Widget | None] = []
        if e.countdown is not None:
            bar = w.Progress(e.countdown, name="Time left to undo", height=2)
            self.countdowns[e.id] = bar
            extra.append(bar)
        if e.text:
            extra.append(w.label(e.text, "footnote", tone="muted"))
        if e.failure:
            extra.append(w.hbox(w.label(e.failure, "footnote", tone="bad", expand=True),
                                self.button(e.retry, "chip") if e.retry else None, spacing=8))
        return w.vbox(top, *extra, spacing=4)

    def goal(self, g: s.Goal) -> Gtk.Widget:
        head = w.hbox(w.label(g.goal, "body", weight="medium", lines=2, expand=True),
                      w.label(g.line, "caption", tone="muted", wrap=False), spacing=8)
        return w.card(w.label("THIS WEEK", "chip", tone="secondary", weight="semibold", wrap=False), head,
                      w.hbox(*[self.button(a, "chip") for a in g.acts], spacing=6),
                      w.label(g.note, "caption", tone="muted"), spacing=8)

    # ---- the head

    def access(self, a: s.Access) -> Gtk.Widget:
        words = w.vbox(w.label(a.headline, "small", weight="medium"), w.label(a.detail, "footnote", tone="muted"), spacing=1)
        words.set_hexpand(True)
        return w.hbox(w.icon(a.icon, 11, "muted"), words, self.button(a.fix) if a.fix else None, spacing=8)

    def blurb(self, head: s.Head) -> Gtk.Widget:
        text = w.label(head.blurb, "reading", lines=3, expand=True)
        text.set_margin_start(10)
        left = w.hbox(text, css="day-blurb")
        left.set_hexpand(True)
        chip = None
        if head.fix is not None:
            chip = self.button(head.fix)
        elif head.all_day is not None:
            a = head.all_day
            chip = w.hbox(w.label("ALL DAY", "caption", tone="muted", mono=True, wrap=False),
                          w.label(a.text, "small", tone="secondary" if a.held else "primary", weight="semibold",
                                  wrap=False),
                          w.label(f"+{a.more}", "small", tone="muted", wrap=False) if a.more else None,
                          spacing=6, css="day-allday")
            chip.set_tooltip_text(a.tip)
            w.spoken(chip, a.spoken)
        return w.hbox(left, chip, spacing=12)

    # ---- the foot and the add row

    def add_row(self, a: s.AddRow, text: str, changed: Callable[[str], Any], submit: Callable[[], Any]) -> tuple[Gtk.Widget, Any]:
        add = self.button(a.add, "chip")
        add.set_sensitive(a.add.enabled and bool(text.strip()))

        def edited(typed: str) -> None:
            changed(typed)
            add.set_sensitive(a.add.enabled and bool(typed.strip()))
        field = w.Field("What to make time for", "Make time for something…", text, changed=edited,
                        submitted=lambda _t: submit())
        minutes = w.menu_button(f"{a.minutes} min", lambda: self.items(a.options), style="chip",
                                tip="Your estimate for how long it takes")
        parts = [w.hbox(field, minutes, add, spacing=8)]
        if a.error:
            parts.append(w.label(a.error, "footnote", tone="bad"))
        return w.vbox(*parts, spacing=4), field

    def foot(self, f: s.Foot) -> Gtk.Widget:
        make, plan = self.button(f.make, "chip"), self.button(f.plan, "chip")
        replan = self.button(f.replan, "chip") if f.replan else None
        more = w.menu_button("", lambda: self.items(f.menu), style="", icon_name="more", tip="More")
        w.spoken(more, "More day actions")
        return w.hbox(make, plan, replan, w.spacer(), more, spacing=8)


class LoadBar(Gtk.DrawingArea):
    """A day's load: the stretches its timed things hold, and where now is."""

    __gtype_name__ = "HarborDayLoadBar"

    def __init__(self, segments: tuple[tuple[float, float, bool], ...], now: float | None, shown: bool):
        super().__init__(hexpand=True)
        self.set_content_height(4)
        self.segments, self.now, self.shown = segments, now, shown
        self.set_draw_func(self._draw)
        self.set_valign(Gtk.Align.CENTER)

    def _draw(self, _area: Any, cr: Any, width: int, height: int) -> None:
        ink = 0.0 if self.shown else 1.0
        cr.set_source_rgba(ink, ink, ink, 0.18)
        cr.rectangle(0, 0, width, height)
        cr.fill()
        for start, end, past in self.segments:
            cr.set_source_rgba(ink, ink, ink, 0.35 if past else 0.85)
            cr.rectangle(start * width, 0, max(1.0, (end - start) * width), height)
            cr.fill()
        if self.now is not None:
            cr.set_source_rgba(1.0, 0.54, 0.5, 1.0)
            cr.rectangle(max(0.0, self.now * width - 1), 0, 2, height)
            cr.fill()
