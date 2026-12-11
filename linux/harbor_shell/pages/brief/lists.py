"""YOUR LISTS: the calendar line, TO-DOS, SCHOOL and NEEDS ATTENTION, as short lists.

`present.lists` decides every word and row; this draws them and passes on what is pressed.
"""
from __future__ import annotations

from typing import Any, Callable

from gi.repository import Gtk, Pango

from ...kit import tokens, widgets as w
from ...logic import proactive_actions as pa
from ...logic.day_types import NeedsYouRowAction
from . import present
from .layout import Columns, RowLine, Wrap


def link_button(text: str, tip: str, action: Callable[[], Any]) -> Gtk.Button:
    """"Day", "Study", "All 6", each with its chevron."""
    button = w.button(text, action, style="link", trailing_icon="chevron-right", tip=tip)
    button.set_halign(Gtk.Align.END)
    return button


def plain_row(child: Gtk.Widget, tip: str, action: Callable[[], Any], say: str = "") -> Gtk.Button:
    """A whole line that can be pressed."""
    button = Gtk.Button(child=child, css_classes=["h-row", "clickable", "brief-row"], hexpand=True, tooltip_text=tip)
    button.set_cursor_from_name("pointer")
    w.spoken(button, say or tip)
    button.connect("clicked", lambda _b: action())
    return button


def _slot() -> Gtk.Widget:
    """An icon's place, kept empty so the icons line up down a list."""
    slot = Gtk.Box(accessible_role=Gtk.AccessibleRole.PRESENTATION)
    slot.set_size_request(tokens.ICON_BUTTON, 1)
    return slot


class RowActions:
    """What a row's Later, Mark done, Clear and chat link do, on either Brief."""

    def __init__(self, ctx: Any, live: Any):
        self.ctx, self.live, self.store = ctx, live, live.store

    def answer(self, action: NeedsYouRowAction, row: Any) -> None:
        if action is NeedsYouRowAction.LATER:
            # Gone at once; nothing waits on the service and nothing is read again.
            self.store.needs.later(row)
            return

        def answered(confirmed: bool) -> None:
            if confirmed:
                self.store.today.refresh(after_mutation=True)
        self.store.needs.perform(action, row, answered)

    def controls(self, row: Any, shown: present.RowControls, slots: bool = False) -> Gtk.Widget | None:
        if shown.is_empty and not slots:
            return None
        box = w.hbox(spacing=0)
        if shown.chat:
            button = w.icon_button("open-box", "Open this chat in its app", lambda: self.live.open_url(shown.chat),
                                   style="bare", glyph=11)
            w.spoken(button, shown.chat_spoken)
            box.append(button)
        if shown.busy:
            w.pack(box, w.Pulse(), w.label(shown.busy, "footnote", tone="secondary", wrap=False))
            return box
        for item in shown.icons or ((None,) * 3 if slots else ()):
            if item is None:
                if slots:
                    box.append(_slot())
                continue
            button = w.icon_button(item.icon, item.help, lambda action=item.action: self.answer(action, row),
                                   style="bare", glyph=11, enabled=shown.enabled)
            w.spoken(button, item.spoken)
            box.append(w.classes(button, "brief-quiet"))
        return box


class ListsZone(Gtk.Box):
    """`update(lists)` redraws only when something it shows has changed."""

    def __init__(self, ctx: Any, live: Any):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10, hexpand=True)
        w.spoken(self, "Your lists")
        self.ctx, self.live, self.store = ctx, live, live.store
        self.rows = RowActions(ctx, live)
        self._shown: present.Lists | None = None
        # The reply being written under a text stays one widget through redraws, so no typing is lost.
        self._composer: tuple[str, Gtk.Widget] | None = None
        self._owner = "me"

    def update(self, shown: present.Lists, owner_id: str) -> None:
        self._owner = owner_id
        if shown == self._shown:
            return
        self._shown = shown
        focused = self._composer_focus()
        if self._composer is not None and (holder := self._composer[1].get_parent()) is not None:
            holder.remove(self._composer[1])
        w.clear(self)
        self.append(self._heading(shown))
        todos, school, threads = self._todos(shown), self._school(shown), self._threads(shown)
        left = [part for part in (todos, school) if part is not None]
        if shown.split:
            self.append(Columns(w.vbox(*left, spacing=12), threads, 22))
        else:
            for part in (*left, threads):
                if part is not None:
                    self.append(part)
        if not any(row.replying for row in shown.threads):
            self._composer = None
        elif focused is not None:
            focused.grab_focus()

    def _composer_focus(self) -> Gtk.Widget | None:
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        return focus if focus is not None and self._composer is not None and focus.is_ancestor(self._composer[1]) else None

    # ---- the calendar line

    def _heading(self, shown: present.Lists) -> Gtk.Widget:
        line = w.hbox(
            w.icon("clock", 11, "muted"),
            w.label(shown.calendar, "callout", tone="muted" if shown.calendar_quiet else "secondary", lines=3, expand=True),
            w.hbox(w.label("Day", "chip", tone="secondary", weight="medium", wrap=False), w.icon("chevron-right", 9, "secondary"),
                   spacing=2), spacing=9)
        name = w.section("Your lists")
        name.set_hexpand(False)      # the calendar line has all the room beside it
        return w.hbox(name,
                      plain_row(line, "The rest of today, hour by hour", lambda: self.ctx.open("day"),
                                shown.calendar + ". Opens Day."), spacing=14)

    def _list(self, heading: str, link: str | None, tip: str, action: Callable[[], Any], *rows: Any) -> Gtk.Widget:
        return w.vbox(w.section(heading, link_button(link, tip, action) if link else None), *rows, spacing=1)

    def _toggle(self, name: str) -> None:
        setattr(self.store.actions, name, not getattr(self.store.actions, name))
        self.store.changed()

    # ---- to-dos

    def _todos(self, shown: present.Lists) -> Gtk.Widget | None:
        cut = w.label(shown.todo_cut, "chip", tone="muted") if shown.todo_cut else None
        if not shown.todos:
            return cut
        every = self.store.actions.show_all_todos
        return self._list(shown.todo_heading, shown.todo_link, "Show the first few" if every else "Show every to-do",
                          lambda: self._toggle("show_all_todos"), *(self._todo(row) for row in shown.todos), cut)

    def _todo(self, row: present.TodoRow) -> Gtk.Widget:
        todo, line, actions, today = row.todo, row.line, self.store.actions, self.store.today

        def check() -> None:
            route = pa.check_route(todo)
            if route is pa.CheckRoute.PLAN_TASK:
                actions.complete_plan_task(todo.plan_task_id, todo.id, today)
            elif route is pa.CheckRoute.NEEDS_YOU:
                self.rows.answer(NeedsYouRowAction.MARK_DONE, pa.brief_row_todo(todo))
            else:
                actions.toggle_done(todo, today)

        tick = w.icon_button("done" if row.done else "circle", "Mark as not done" if row.done else "Check it off", check,
                             style="bare", glyph=14, enabled=row.can_check)
        w.spoken(tick, ("Done: " if row.done else "Check off ") + todo.title)
        title = w.label(line.title, "callout", tone="muted" if row.done else "primary", wrap=False)
        if row.done:
            w.classes(title, "brief-struck")
        text = RowLine(title,
                       w.label(line.due, "chip", tone="warn" if line.overdue else "muted", wrap=False) if line.due else None,
                       w.label(line.sender, "footnote", tone="muted", wrap=False) if line.sender else None)
        text.set_tooltip_text(line.help)
        trailing = w.hbox(w.Pulse()) if row.busy else w.hbox(self._add_to_day(row), self.rows.controls(
            pa.brief_row_todo(todo), row.controls, slots=True), spacing=0)
        main = w.hbox(tick, text, trailing, spacing=6)
        return main if not row.failure else w.vbox(main, self._failure(row.failure, 30))

    def _add_to_day(self, row: present.TodoRow) -> Gtk.Widget:
        if row.add is pa.AddToDayIcon.NONE:
            return _slot()
        if row.add is pa.AddToDayIcon.ON_DAY:
            mark = w.hbox(w.icon("calendar", 11, "muted"))
            mark.set_size_request(tokens.ICON_BUTTON, tokens.ICON_BUTTON)
            mark.get_first_child().set_hexpand(True)
            mark.set_tooltip_text("On your Day")
            return w.spoken(mark, "On your Day: " + row.todo.title)
        button = w.icon_button("plus", "Add to Day: fit it into today's plan",
                               lambda: self.store.actions.add_to_day(row.todo, self.store.today), style="bare", glyph=11)
        w.spoken(button, "Add to Day: " + row.todo.title)
        return w.classes(button, "brief-quiet")

    @staticmethod
    def _failure(text: str, inset: int) -> Gtk.Widget:
        return w.margins(w.label(text, "footnote", tone="secondary"), left=inset)

    # ---- school

    def _school(self, shown: present.Lists) -> Gtk.Widget | None:
        if not shown.school:
            return None
        linked = any(row.url for row in shown.school)

        def line(row: present.SchoolRow) -> Gtk.Widget:
            text = RowLine(w.label(row.title, "callout", wrap=False), None,
                           w.label(row.course, "footnote", tone="muted", wrap=False) if row.course else None, spacing=8)
            due = w.label(row.due, "small", tone="secondary", mono=True, wrap=False)
            due.set_ellipsize(Pango.EllipsizeMode.NONE)
            main = plain_row(w.hbox(text, due), row.help, lambda: self.ctx.open("study"), row.spoken)
            out = None
            if row.url:
                out = w.icon_button("open-box", f"Open {row.title} in your browser",
                                    lambda: self.live.open_url(row.url), style="bare", glyph=11)
            elif linked:
                out = _slot()
            return w.hbox(main, out, spacing=2)

        return self._list(shown.school_heading, "Study", "Your school work", lambda: self.ctx.open("study"),
                          *(line(row) for row in shown.school))

    # ---- texts

    def _threads(self, shown: present.Lists) -> Gtk.Widget | None:
        foot = attention_foot(self.store, shown.foot)
        if not shown.threads:
            return foot
        every = self.store.actions.show_all_threads
        return self._list(shown.thread_heading, shown.thread_link, "Show the first few" if every else "Show all texts",
                          lambda: self._toggle("show_all_threads"), *(self._thread(row) for row in shown.threads), foot)

    def _thread(self, row: present.ThreadRow) -> Gtk.Widget:
        actions = self.store.actions

        def toggle() -> None:
            (actions.expanded.discard if row.opened else actions.expanded.add)(row.id)
            self.store.changed()

        tone, strong = ("secondary", "primary") if row.reply else ("muted", "secondary")
        who = w.label(row.who, "callout", tone=strong, weight="semibold", wrap=False)
        words, spoken = pa.thread_badge(row.reply)
        badge = w.spoken(w.tag(words, "strong" if row.reply else ""), spoken)
        time = w.label(row.time, "caption", tone="muted", mono=True, wrap=False)
        time.set_ellipsize(Pango.EllipsizeMode.NONE)
        if row.opened:
            main = w.hbox(w.icon(row.icon, 11, tone), w.vbox(who, w.label(row.line, "callout", tone=tone), spacing=1), badge, time)
            main.get_first_child().get_next_sibling().set_hexpand(True)
        else:
            main = w.hbox(w.icon(row.icon, 11, tone),
                          RowLine(who, None, w.label(row.line, "callout", tone=tone, wrap=False), spacing=8, title_min=0), badge, time)
        pressed = plain_row(main, row.help, toggle, f"{row.who}: {row.line}. {spoken}. {row.time}")
        pressed.update_state([Gtk.AccessibleState.EXPANDED], [row.opened])
        out = w.vbox(w.hbox(pressed, self.rows.controls(pa.brief_row_thread(row.thread), row.controls), spacing=2), spacing=6)
        if row.failure:
            out.append(self._failure(row.failure, 30))
        if row.opened:
            out.append(self._detail(row))
        return out

    def _detail(self, row: present.ThreadRow) -> Gtk.Widget:
        thread, actions = row.thread, self.store.actions

        def reply() -> None:
            (actions.close_reply if row.replying else actions.open_reply)(thread.id)
            self.store.changed()

        buttons = Wrap(
            *([w.button(pa.reply_button_label(row.replying), reply, "small",
                        tip="Harbor drafts a reply you edit before sending")] if row.can_reply else []),
            w.button("Ask about this", lambda: self.ctx.open("ask", prompt=f"{thread.who}: {thread.line}"), "small"),
            w.button(row.open_label, lambda: self.live.open_source(pa.open_source(thread, self._owner)), "small"))
        box = w.vbox(w.label(row.subject, "chip", tone="muted", wrap=False) if row.subject else None, buttons, spacing=8)
        if row.replying:
            box.append(self._compose(thread))
        return w.margins(box, left=32, bottom=6)

    def _compose(self, thread: Any) -> Gtk.Widget:
        from .reply import ReplyBox

        if self._composer is None or self._composer[0] != thread.id:
            self._composer = (thread.id, ReplyBox(self.ctx, self.live, thread))
        return self._composer[1]


def attention_foot(store: Any, foot: present.Foot) -> Gtk.Widget | None:
    """What the service left out, then "Skipped 12 newsletters · Show", which opens in place: muted and
    read-only, so a mail skipped by mistake is seen."""
    if foot.is_empty:
        return None
    box = w.vbox(w.label(foot.cut, "chip", tone="muted") if foot.cut else None, spacing=1)
    if foot.skipped_label:
        def toggle() -> None:
            store.actions.show_skipped = not foot.open
            store.changed()

        button = w.button(foot.skipped_label, toggle, "link",
                          tip="Hide what Harbor skipped" if foot.open else "List what Harbor skipped as newsletters")
        button.update_state([Gtk.AccessibleState.EXPANDED], [foot.open])
        box.append(button)
        for row in foot.skipped:
            line = w.hbox(w.icon(row.icon, 10, "muted"), w.label(row.text, "body", tone="muted", wrap=False, expand=True),
                          w.label(row.time, "caption", tone="muted", mono=True, wrap=False))
            line.set_tooltip_text(row.help)
            box.append(line)
        if foot.not_listed:
            box.append(w.label(foot.not_listed, "footnote", tone="muted"))
    return w.margins(box, left=6)
