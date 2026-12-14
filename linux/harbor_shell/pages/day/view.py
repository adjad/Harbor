"""The Day page: the week, the evening check-in, what is on today and what is still to fit.

`present.DayPresenter` decides every word and rule; `rows.Drawing` draws its values. This file only keeps the
page's parts, redraws once for a burst of changes, and rebuilds just the parts whose value changed, so a
field being typed in or a menu being open survives a read in the background.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable

from gi.repository import GLib, Gtk

from ...kit import theme, tokens, widgets as w
from . import shapes as s
from .live import live
from .present import DayPresenter
from .plan_rows import PlanDrawing
from .rows import Drawing
from .settle import Settle

HALF_GAP = 28
UNSET = object()


def css(t: tokens.Tokens) -> str:
    white = lambda alpha: f"rgba(255,255,255,{alpha})"  # noqa: E731
    bars = {"calendar": f"solid {white(0.9)}", "task": f"solid {white(0.45)}", "suggested": f"dashed {t.blue}",
            "usual": f"solid {white(0.2)}", "caught": f"solid {t.warn}", "needs_you": f"dotted {white(0.6)}",
            "overdue": f"solid {t.bad}", "todo": f"solid {t.teal}"}
    lines = "\n".join(f".day-bar-{name} {{ border-left: 3px {look}; }}" for name, look in bars.items())
    return f"""
.day-bar {{ padding-left: 12px; }}
{lines}
.day-row {{ padding: 4px 0; }}
.day-struck label {{ text-decoration: line-through; }}
label.day-struck {{ text-decoration: line-through; }}
.day-now-rule {{ min-height: 2px; background-color: {t.bad}; border-radius: 1px; }}
.day-free {{ padding: 3px 0; }}
.day-blurb {{ border-left: 2px solid {t.chip_stroke}; }}
.day-allday {{ border-radius: 999px; padding: 4px 10px; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.day-week {{ all: unset; border-radius: 10px; padding: 6px 8px; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.day-week:hover {{ background-color: {t.hover_fill}; }}
.day-week.shown {{ background-color: rgb(255,255,255); box-shadow: none; }}
.day-week:focus-visible {{ outline: 2px solid {t.blue}; outline-offset: 1px; }}
.day-rest {{ border-left: 1px solid {t.hairline}; padding-left: {HALF_GAP // 2}px; }}
.day-lead.split {{ padding-right: {HALF_GAP // 2}px; }}
"""


class Section:
    """A box holding one part of the page, rebuilt only when its value changes."""

    def __init__(self, spacing: int = 6):
        self.box = w.vbox(spacing=spacing)
        self.last: Any = UNSET

    def set(self, value: Any, build: Callable[[Any], list[Gtk.Widget | None]]) -> bool:
        if value == self.last:
            return False
        self.last = value
        w.clear(self.box)
        shown = [c for c in (build(value) if value else []) if c is not None]
        for child in shown:
            self.box.append(child)
        self.box.set_visible(bool(shown))
        return True


class Keyed:
    """A column of parts, each kept while its value is unchanged: only a changed or new part is made again,
    so an open menu on another row is left alone."""

    def __init__(self, spacing: int = 2):
        self.box = w.vbox(spacing=spacing)
        self.parts: dict[str, tuple[Any, Gtk.Widget]] = {}
        self.order: list[str] = []

    def set(self, entries: list[tuple[str, Any, Callable[[], Gtk.Widget]]]) -> bool:
        keys, parts, changed = [k for k, _, _ in entries], {}, False
        for key, value, make in entries:
            old = self.parts.get(key)
            parts[key] = old if old is not None and old[0] == value else (value, make())
            changed = changed or parts[key] is not old
        if keys == self.order:
            for key in keys:
                if parts[key] is not self.parts[key]:
                    self.box.insert_child_after(parts[key][1], self.parts[key][1])
                    self.box.remove(self.parts[key][1])
        else:
            changed = True
            for _, widget in self.parts.values():
                if widget.get_parent() is self.box and not any(widget is p[1] for p in parts.values()):
                    self.box.remove(widget)
            for key in keys:
                widget = parts[key][1]
                if widget.get_parent() is self.box:
                    self.box.remove(widget)
            for key in keys:
                self.box.append(parts[key][1])
        self.parts, self.order = parts, keys
        self.box.set_visible(bool(keys))
        return changed


class DayPage(Gtk.Box):
    def __init__(self, ctx: Any):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        theme.add_css("day", css)
        self.ctx, self.live = ctx, live(ctx)
        self.store = self.live.store
        self.p = DayPresenter(ctx, self.live)
        self.draw_with = Drawing(self.act, Settle(ctx))
        self.plan_with = PlanDrawing(self.draw_with, Settle(ctx))
        self._drawing = 0
        self._ticks: list[Callable[[], None]] = []
        self._seconds: Callable[[], None] | None = None

        self.notices, self.week, self.checkin, self.goal = Section(), Section(), Section(), Section()
        self.head, self.loading, self.add, self.foot = Section(8), Section(), Section(), Section()
        self.warning, self.after, self.offer, self.mover = Section(), Section(), Section(), Section()
        self.next, self.stale, self.fit, self.school = Section(), Section(), Section(), Section(6)
        self.plan_top, self.plan_new, self.plan_email = Section(8), Section(8), Section(8)
        self.plan_tasks = Keyed(4)
        self.planning = w.card(self.plan_top.box, self.plan_tasks.box, self.plan_new.box, self.plan_email.box, spacing=10)
        self.planning.set_visible(False)
        self.agenda = Keyed()
        self.agenda_head = Section()
        self.agenda_box = w.vbox(self.agenda_head.box, self.agenda.box, spacing=2)
        self.lead = w.vbox(self.warning.box, self.after.box, self.offer.box, self.mover.box, self.next.box,
                           self.agenda_box, self.stale.box, spacing=10, css="day-lead")
        self.rest = w.vbox(self.fit.box, self.school.box, spacing=10)
        self.halves = Gtk.Box(homogeneous=True, spacing=0)
        self.halves.append(self.lead)
        self.halves.append(self.rest)
        self.top = w.vbox(self.notices.box, self.week.box, self.checkin.box, self.goal.box, self.head.box,
                          spacing=10)
        # Report a problem with this plan, under the footer while one is open (report_card).
        self.report_box = w.vbox()
        self.report_box.set_visible(False)
        self._report: dict[str, Any] = {}
        w.pack(self, self.top, self.loading.box, self.halves, self.add.box, self.planning, self.foot.box,
               self.report_box)

        self.store.listen(self._changed)
        theme.on_change(self._changed)
        ctx.on_show(self._show)
        ctx.on_hide(self._hide)
        ctx.on_wide(lambda _wide: self._changed())

    # ---- when to draw

    def act(self, what: tuple) -> None:
        self.p.do(what)
        self._changed()

    def _changed(self) -> None:
        """One redraw for a burst of changes, and none while the page is hidden: showing it draws."""
        if self.ctx.visible and not self._drawing:
            self._drawing = GLib.idle_add(self._draw_soon)

    def _draw_soon(self) -> bool:
        self._drawing = 0
        if self.ctx.visible:
            self.draw()
        return False

    def _show(self) -> None:
        self.live.ctx = self.ctx
        self.store.restore_day()
        self.store.opened("day")
        self.draw()
        self._minute()

    def _hide(self) -> None:
        self.store.closed("day")
        for cancel in self._ticks:
            cancel()
        self._ticks = []
        self._seconds = None
        self.ctx.release("day")

    def _minute(self) -> None:
        """Times, what is left of the day and "free until" are read again on each minute."""
        def again() -> None:
            self._changed()
            self._minute()
        self._ticks.append(self.ctx.after(60 - self.store.now() % 60, again))

    def _second(self) -> None:
        """While an Undo window is open, its line shrinks once a second; nothing is rebuilt for it."""
        if self._seconds is not None or not self.p.ticking:
            return

        def again() -> None:
            self._seconds = None
            for event_id, bar in self.draw_with.countdowns.items():
                bar.set_fraction(self.p.undo_fraction(event_id))
            self._second()
        self._seconds = self.ctx.after(1, again)
        self._ticks.append(self._seconds)

    # ---- drawing

    def draw(self) -> None:
        p, d = self.p, self.draw_with
        page = p.page()
        resized = [
            self.notices.set(page.notices, lambda v: [d.line(line) for line in v]),
            self.week.set(page.week, lambda v: [d.week(v)]),
            self.checkin.set(page.checkin, lambda v: [d.checkin(v)]),
            self.goal.set(page.goal, lambda v: [d.goal(v)]),
            self.head.set(page.head, lambda v: [*[d.access(a) for a in v.access], d.blurb(v)]),
            self.loading.set(page.loading, lambda v: [w.label(v, "body", tone="secondary")]),
            self.add.set(page.add, self._add_row),
            self.foot.set(page.foot, lambda v: [d.foot(v)]),
            self._planning(page.planning),
            self._lead(page),
            self.fit.set(page.rest.fit if page.rest else None, lambda v: [d.fit(v)]),
            self.school.set(page.rest.school if page.rest else None, lambda v: [d.school(v)]),
            self._report_card(p.report_view()),
        ]
        self._arrange(page)
        self.live.tell_badge(self.ctx)
        (self.ctx.hold if p.holds else self.ctx.release)("day")
        p.read_week()
        self._second()
        if any(resized):
            self.ctx.resize()

    def _report_card(self, v: s.Report | None) -> bool:
        """Built once per report and kept while the person types in it: only what changes is set again."""
        parts = self._report
        if (v.key if v else None) != parts.get("key"):
            w.clear(self.report_box)
            self._report = parts = {"key": v.key if v else None}
            self.report_box.set_visible(v is not None)
            if v is None:
                return True
            self.report_box.append(self._build_report(v, parts))
        elif v is None or parts.get("shown") == (v.preview, v.status, v.saved):
            return False
        parts["shown"] = (v.preview, v.status, v.saved)
        parts["preview"].set_text(v.preview)
        parts["status"].set_text(v.status)
        w.set_title(parts["cancel"], "Done" if v.saved else "Cancel")
        parts["share"].set_visible(v.saved)
        return True

    def _build_report(self, v: s.Report, parts: dict[str, Any]) -> Gtk.Widget:
        p = self.p

        def again() -> None:
            now = p.report_view()
            if now is not None:
                parts["preview"].set_text(now.preview)
                parts["status"].set_text(now.status)

        def typed(text: str) -> None:
            p.report_note(text)
            again()

        def details(on: bool) -> None:
            p.report_details(on)
            again()

        note = w.Field("What did you expect?", "What did you expect the plan to be? (optional)", v.note,
                       role="body", multiline=True, max_lines=4, return_submits=False, changed=typed)
        include = None if v.details is None else w.hbox(
            w.label("Include planner details: your plan's tasks and events, as the planner saw them", "footnote",
                    tone="secondary", expand=True),
            w.Switch("Include planner details", v.details, changed=details))
        parts["preview"] = w.label(v.preview, "footnote", tone="secondary", mono=True, selectable=True)
        parts["status"] = w.label(v.status, "footnote", tone="secondary", expand=True)
        parts["cancel"] = w.button("Done" if v.saved else "Cancel", lambda: self.act(("report_close",)))
        save = w.button("Save report…", lambda: self.act(("report_save",)), "primary")
        parts["share"] = w.hbox(
            w.label("To share it, open an issue and attach the report yourself. Issues are public, so remove "
                    "personal details first.", "footnote", tone="muted", expand=True),
            w.button("Open an issue on GitHub", lambda: self.act(("report_issue",))))
        parts["share"].set_visible(v.saved)
        return w.card(
            w.heading("Report a problem with this plan", "callout"), note, include,
            w.label("The report says how this plan was made: counts, timings and what went wrong, not your events "
                    "or tasks. It is saved on this computer, where you choose, and never uploaded.", "footnote",
                    tone="muted"),
            w.vbox(w.scroll(parts["preview"], 118), css="h-code"),
            w.hbox(parts["status"], parts["cancel"], save), parts["share"], spacing=10)

    def _arrange(self, page: s.Page) -> None:
        """Two halves in the wide page, side by side only when the right half has something."""
        split = self.p.wide and self.p.following and page.rest is not None and (
            page.rest.fit is not None or page.rest.school is not None)
        self.halves.set_orientation(Gtk.Orientation.HORIZONTAL if split else Gtk.Orientation.VERTICAL)
        self.halves.set_homogeneous(split)
        self.halves.set_spacing(0 if split else 10)
        w.toggle_class(self.lead, "split", split)
        w.toggle_class(self.rest, "day-rest", split)
        self.halves.set_opacity(0.4 if page.faded else 1)
        self.halves.set_sensitive(not page.faded)
        self.head.box.set_sensitive(not page.faded)
        self.halves.set_visible(page.lead is not None)
        self.rest.set_visible(page.rest is not None)

    def _planning(self, p: s.Planning | None) -> bool:
        """The task being written keeps its field while the rest of the planner is read again."""
        d = self.plan_with
        was = self.planning.get_visible()
        self.planning.set_visible(p is not None)
        editor = p.editor if p else None
        return any([
            was != (p is not None),
            self.plan_top.set((replace(p, tasks=(), new=p.use, editor=None, email=None, email_toggle=p.use), bool(p.tasks))
                              if p else None, lambda v: d.top(*v)),
            self.plan_tasks.set([(t.id, t, lambda t=t: d.task(t)) for t in p.tasks] if p else []),
            self.plan_new.set((editor, p.new) if p else None,
                              lambda _v: d.editor(editor, self.p.draft.title, self.p.set_draft_title) if editor
                              else [self.draw_with.button(p.new, "chip")]),
            self.plan_email.set((p.email_toggle, p.email) if p else None, lambda _v: d.email(p.email_toggle, p.email)),
        ])

    def _lead(self, page: s.Page) -> bool:
        lead, d = page.lead, self.draw_with
        if lead is None:
            return any([self.warning.set(None, list), self.after.set(None, list), self.offer.set(None, list),
                        self.mover.set(None, list), self.next.set(None, list), self.stale.set(None, list),
                        self._agenda(None)])
        return any([
            self.warning.set(lead.warning, lambda v: [d.line(v, "small")]),
            self.after.set(lead.after_hours, lambda v: [d.line(v, "small")]),
            self.offer.set(lead.offer, lambda v: [d.offer(v)]),
            self.mover.set(lead.mover, lambda v: [d.mover(v)]),
            self.next.set(lead.next, lambda v: [d.next_card(v)]),
            self._agenda(lead.agenda),
            self.stale.set(lead.stale, lambda v: [d.stale(v)]),
        ])

    def _agenda(self, agenda: s.Agenda | None) -> bool:
        d = self.draw_with
        entries: list[tuple[str, Any, Callable[[], Gtk.Widget]]] = []
        head = self.agenda_head.set(
            None if agenda is None else (agenda.lane, agenda.earlier, agenda.earlier_text),
            lambda v: [self._agenda_head(agenda)])
        if agenda is not None:
            entries += [("e:" + r.key, r, lambda r=r: d.agenda_row(r)) for r in agenda.earlier_rows]
            for row in agenda.rows:
                if isinstance(row, s.Row):
                    entries.append((row.key, row, lambda r=row: d.lane_row(r) if r.lane else d.agenda_row(r)))
                elif isinstance(row, s.Free):
                    entries.append((f"free:{row.text}", row, lambda r=row: d.free_row(r)))
                else:
                    entries.append(("now", row, lambda r=row: d.now_mark(r)))
            if agenda.more is not None:
                entries.append(("more", agenda.more, lambda a=agenda.more: d.more_line(a)))
        rows = self.agenda.set(entries)
        self.agenda_box.set_visible(agenda is not None)
        return head or rows

    def _agenda_head(self, agenda: s.Agenda) -> Gtk.Widget | None:
        d = self.draw_with
        if not agenda.lane:
            return d.earlier(agenda.earlier, agenda.earlier_text) if agenda.earlier is not None else None
        return w.hbox(w.section("Later today"), d.earlier(agenda.earlier, agenda.earlier_text) if agenda.earlier else None)

    def _add_row(self, a: s.AddRow) -> list[Gtk.Widget]:
        box, field = self.draw_with.add_row(a, self.p.task_text, self.p.set_task_text, lambda: self.act(("add_task",)))
        GLib.idle_add(lambda: field.focus() or False)
        return [box]
