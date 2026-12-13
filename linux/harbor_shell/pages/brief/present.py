"""What the Brief shows, worked out without a display: the page header, YOUR LISTS and the rows in it.

The widgets in `view.py` and `lists.py` draw these values and nothing else, so two equal values need no
redraw. Ported from NotchBriefView.swift and the YOUR LISTS half of ProactiveCards.swift.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from ...logic import proactive_actions as pa
from ...logic import proactive_models as pm
from ...logic.brief_content import day_clock, long_date
from ...logic.brief_summary import BriefLists, BriefMail, BriefPlate
from ...logic.cloud_words import in_background, until_restart
from ...logic.day_plan import TodayPlan
from ...logic.day_sources import LINUX_KINDS, SourceState
from ...logic.day_study import due_short
from ...logic.day_timeline import DayTimeline, InNeedsYou, Unscheduled
from ...logic.day_types import DayBlockInput, DayCalendar, DayTitle, NeedsYouRow, NeedsYouRowAction

UPDATING = "Updating your Brief…"
COMPOSING = "Building your brief…"
FIRST_BRIEF = "Building your first Brief…"
LOADING = "Loading your day…"
REFRESH_TIP = "Compose a new brief and reload your day"

_ICONS = {"mail": "mail", "email": "mail", "messages": "message", "text": "message", "texts": "message",
          "calendar": "calendar", "reminders": "list", "notes": "file", "harbor": "clock", "plan": "clock"}


def source_icon(source: str) -> str:
    return _ICONS.get(source.lower(), "circle")


# ---- The top of the page ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Header:
    title: str
    updated: str
    refreshing: bool
    # Refresh can be pressed.
    ready: bool


@dataclass(frozen=True)
class Status:
    """One line under the heading: `working` breathes, `bad` is a problem, "late" is muted."""
    kind: str
    text: str
    help: str = ""


def header(store: Any) -> Header:
    today, plan, brief = store.today, store.brief_plan, store.shown_brief
    planned = plan.generated_at if plan is not None else None
    updated = planned if brief is None else max(brief.at, planned if planned is not None else brief.at)
    day = today.now if plan is not None and not today.is_showing_current_day else today.selected_date
    return Header(long_date(day, today.timezone), "" if updated is None else "Updated " + today.clock(updated),
                  store.feed.composing, not store.feed.composing and not today.busy)


def proactive_of(store: Any) -> pm.ProactiveState | None:
    """The engine's Brief, when there is one to draw; else the tiles and the Top 3 show."""
    plan, today = store.brief_plan, store.today
    if plan is None or plan.workspace is None:
        return None
    return plan.workspace.proactive if today.is_showing_current_day or today.current_plan is None else None


def building_first(store: Any) -> bool:
    today = store.today
    return (today.is_showing_current_day and store.shown_brief is None and today.brief_schedule is not None
            and today.brief_schedule.building_first)


def statuses(store: Any) -> list[Status]:
    """What is wrong or under way, in order."""
    today, state, out = store.today, proactive_of(store), []
    if today.error:
        out.append(Status("bad", today.error))
    elif today.stale_notice:
        out.append(Status("bad", today.stale_notice))
    if store.feed.composing:
        out.append(Status("working", COMPOSING))
    elif building_first(store):
        out.append(Status("working", FIRST_BRIEF))
    if store.brief_plan is None and not today.error:
        out.append(Status("working", today.outage_notice or LOADING))
    if state is not None:
        late = pm.BriefBuilding.late_line(state.late)
        if state.building:
            label = pm.BriefBuilding.LABEL
            out.append(Status("working", label, pm.BriefBuilding.waiting_line(state.building_for) or label))
        elif late is not None:
            out.append(Status("late", late))
        elif state.updating and not state.is_working:
            out.append(Status("working", UPDATING))
    return out


def foot(state: pm.ProactiveState) -> tuple[str, str] | None:
    """What Harbor read, and the longer line for its tooltip."""
    return None if state.foot_line is None else (state.foot_line, state.work_line or state.foot_line)


# The reasons a person fixes with a permission or an account (SourceAccess.blocked). A read that failed
# this once is not a setup row.
_SETUP_BLOCKS = {"calendar_access", "reminders_access", "full_disk_access", "mail_automation", "mail_closed",
                 "notes_closed", "contacts_access"} | LINUX_KINDS
FINISH_HELP = "Harbor can't see some of your things yet. Open setup to connect them."


def finish_setup(unread: list[Any], finished: bool) -> str | None:
    """"Finish setup · 3" until setup is finished, while something can't be read; else None."""
    if finished:
        return None
    missing = {a.source for a in unread if not a.readable and a.state == SourceState.UNAVAILABLE
               and a.blocked in _SETUP_BLOCKS}
    return f"Finish setup · {len(missing)}" if missing else None


# ---- The day beside it ------------------------------------------------------------------------------

def _calendar_blocks(plan: TodayPlan) -> list[Any]:
    return [b for b in plan.display_blocks
            if b.kind in ("calendar", "manual") and not DayTimeline.is_placeholder_event(b.title)]


def _end(block: Any) -> float:
    return block.end if block.end is not None else block.start + 1800


def rest_of_today(plan: TodayPlan, now: float) -> list[pm.EventRow]:
    return [pm.EventRow(b.start, b.end, DayTimeline.event_title(b.title))
            for b in sorted(_calendar_blocks(plan), key=lambda b: b.start) if _end(b) > now]


def ended_today(plan: TodayPlan, now: float) -> int:
    return sum(1 for b in _calendar_blocks(plan) if _end(b) <= now)


def all_day_today(plan: TodayPlan) -> list[str]:
    return [DayTimeline.event_title(b.title) for b in plan.all_day if not DayTimeline.is_placeholder_event(b.title)]


def coverage(plan: TodayPlan) -> list[Any]:
    found = (plan.access(source) for source in ("calendar", "reminders", "email", "messages"))
    return [a for a in found if a is not None]


def chosen_account(store: Any, state: pm.ProactiveState) -> str | None:
    picked = store.actions.account
    return picked if picked in state.accounts else None


# ---- YOUR LISTS -------------------------------------------------------------------------------------

class RowIcon(NamedTuple):
    """One of a row's icons: Later, Mark done, Clear. None holds its place empty."""
    action: NeedsYouRowAction
    icon: str
    help: str
    spoken: str


@dataclass(frozen=True)
class RowControls:
    """A row's trailing icons, or what it is doing now."""
    icons: tuple[RowIcon | None, ...] = ()
    enabled: bool = True
    busy: str = ""
    # Opens the chat the row is about, in its own app.
    chat: str | None = None
    chat_spoken: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.busy and self.chat is None and not any(self.icons)


_ROW_ICONS = ((NeedsYouRowAction.LATER, "snooze"), (NeedsYouRowAction.MARK_DONE, "check"),
              (NeedsYouRowAction.CLEAR, "close"))


def row_controls(row: NeedsYouRow, needs: Any) -> RowControls:
    link = row.chat_link
    spoken = f"Open the chat for “{row.text}”" if link else ""
    offered = needs.actions(row)
    if offered and row.id in needs.busy:
        return RowControls(busy=needs.busy[row.id].progress, chat=link, chat_spoken=spoken)
    icons = tuple(RowIcon(a, name, row.help(a), a.accessibility_label(row.text)) if a in offered else None
                  for a, name in _ROW_ICONS)
    return RowControls(icons=icons if offered else (), enabled=not needs.busy, chat=link, chat_spoken=spoken)


@dataclass(frozen=True)
class TodoRow:
    todo: Any
    id: str
    line: pa.TodoLine
    done: bool
    busy: bool
    can_check: bool
    add: pa.AddToDayIcon
    controls: RowControls
    failure: str


@dataclass(frozen=True)
class SchoolRow:
    title: str
    course: str
    due: str
    url: str | None
    help: str
    spoken: str


@dataclass(frozen=True)
class ThreadRow:
    thread: Any
    id: str
    icon: str
    who: str
    line: str
    reply: bool
    time: str
    help: str
    opened: bool
    # Under an opened thread: its subject, and what can be done.
    subject: str | None
    open_label: str
    controls: RowControls
    failure: str


@dataclass(frozen=True)
class SkippedRow:
    icon: str
    text: str
    time: str
    help: str


@dataclass(frozen=True)
class Foot:
    """Under the mail and texts: what the service left out at its caps, then what it skipped."""
    cut: str = ""
    skipped_label: str = ""
    open: bool = False
    skipped: tuple[SkippedRow, ...] = ()
    not_listed: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.cut and not self.skipped_label


@dataclass(frozen=True)
class Lists:
    calendar: str
    calendar_quiet: bool
    todo_heading: str
    todo_link: str | None
    todos: tuple[TodoRow, ...]
    todo_cut: str
    school_heading: str
    school: tuple[SchoolRow, ...]
    thread_heading: str
    thread_link: str | None
    threads: tuple[ThreadRow, ...]
    foot: Foot
    # To-dos and school beside the texts.
    split: bool


def day_todos(store: Any, plan: TodayPlan, listed: list[Any]) -> list[Any]:
    """What Day holds that the engine's to-dos don't: tasks the planner couldn't place and reminders due
    today or overdue. A reminder only comes if Needs you can mark it done, so its check works."""
    today = store.today
    if not today.is_showing_current_day:
        return []
    items = _needs_you_items(plan)
    completable = {}
    for item in items:
        if item.can_complete is True and item.fingerprint:
            completable.setdefault(item.id, (item.fingerprint, True))
    blocks = [DayBlockInput(id=b.id, title=b.title, shown=DayTitle.clean(b.display_title), start=b.start, end=b.end,
                            kind=b.kind, task_id=b.task_id, evidence_id=b.evidence_id) for b in plan.display_blocks]
    start, end = today.day_interval
    zone, locale = today.timezone, today.clock_locale
    tasks = DayTimeline.brief_tasks(
        [Unscheduled(u.task_id, u.title, u.reason) for u in plan.display_unscheduled],
        [n for n in plan.day_needs if n.id in completable], blocks, [t.title for t in listed], today.now, start, end,
        True, today.clock, lambda ts: day_clock(ts, zone, locale), [InNeedsYou(i.id, i.text) for i in items])
    return pa.day_todos(tasks, completable)


def _needs_you_items(plan: TodayPlan) -> list[Any]:
    picked = plan.workspace.needs_you if plan.workspace is not None else None
    return picked.items if picked is not None else []


def _todos(store: Any, plan: TodayPlan, shown: pm.ProactiveState, named: list[str]) -> list[Any]:
    today, hidden = store.today, store.needs.is_hidden
    start, end = today.day_interval
    showing = _needs_you_items(plan) if today.is_showing_current_day else []
    return pa.list_todos(shown.todos, day_todos(store, plan, shown.todos), [(i.id, i.text) for i in showing],
                         lambda t: hidden(pa.brief_row_todo(t)), store.actions.is_done, today.now, start, end,
                         DayCalendar(today.timezone).add_days(end, 1), named)


def _todo_row(store: Any, todo: Any) -> TodoRow:
    actions, done = store.actions, store.actions.is_done(todo)
    busy = todo.id in actions.todo_busy
    failure = actions.todo_errors.get(todo.id) or store.needs.failures.get(pa.brief_row_todo(todo).id) or ""
    return TodoRow(todo=todo, id=todo.id, line=pa.todo_line(todo, done), done=done, busy=busy,
                   can_check=not busy and pa.brief_row_todo(todo).id not in store.needs.busy,
                   add=pa.add_to_day_icon(todo, done, actions.is_added_to_day(todo)),
                   controls=row_controls(pa.brief_row_todo(todo), store.needs), failure=failure)


def _school_row(today: Any, item: Any) -> SchoolRow:
    due = due_short(item, today.now, DayCalendar(today.timezone), today.clock_locale)
    title, course = item.shown_title, item.course
    return SchoolRow(title, course, due, item.url, " · ".join(p for p in (title, course, due) if p) + "\nOpen it in Study",
                     ", ".join(p for p in ("School: " + title, course, "due " + due) if p))


def _thread_row(store: Any, state: pm.ProactiveState, thread: Any) -> ThreadRow:
    today, actions = store.today, store.actions
    return ThreadRow(
        thread=thread, id=thread.id, icon=source_icon(thread.source), who=pa.thread_who(thread), line=thread.line,
        reply=thread.needs_reply,
        time=pa.time_label(thread.received_ts, today.day_interval.start, today.timezone, today.clock),
        help=pa.thread_help(thread), opened=thread.id in actions.expanded, subject=pa.thread_detail_title(thread),
        open_label=pa.open_label(thread, state.owner_id), controls=row_controls(pa.brief_row_thread(thread), store.needs),
        failure=store.needs.failures.get(thread.id) or store.needs.failures.get(pa.brief_row_thread(thread).id, ""))


def attention_foot(store: Any, state: pm.ProactiveState) -> Foot:
    stats, today, opened = state.stats, store.today, store.actions.show_skipped
    if stats is None:
        return Foot()
    cut = stats.cut_count("mail", "texts", "threads")
    rows = stats.filtered_rows or []
    if not rows:
        return Foot(cut=BriefLists.cut_line(cut) if cut > 0 else "")
    total = max(stats.filtered, len(rows))
    skipped = []
    for row in rows if opened else []:
        who = BriefMail.display_name(row.sender) if row.sender else "Someone"
        what = row.title or BriefMail.NO_SUBJECT
        skipped.append(SkippedRow(source_icon(row.source or "mail"), f"{who} · {what}",
                                  pa.time_label(row.ts, today.day_interval.start, today.timezone, today.clock),
                                  f"{who}: {what}"))
    return Foot(cut=BriefLists.cut_line(cut) if cut > 0 else "", skipped_label=BriefLists.skipped_label(total, opened),
                open=opened, skipped=tuple(skipped),
                not_listed=BriefLists.not_listed(total - len(rows)) if opened and total > len(rows) else "")


def lists(store: Any, plan: TodayPlan, state: pm.ProactiveState, side_by_side: bool, text_scale: float) -> Lists:
    """The right zone, or the second one when the zones are stacked."""
    today, actions = store.today, store.actions
    chosen = chosen_account(store, state)
    shown = state.only(chosen)
    unread = state.unread_sources(coverage(plan))
    events, all_day = rest_of_today(plan, today.now), all_day_today(plan)
    todos = _todos(store, plan, shown, pa.calendar_named(all_day, [e.title for e in events]))
    cards = pa.live_cards(shown, list(actions.kept.values()), actions.hidden, chosen)
    threads = [t for t in pa.listed_threads(shown, cards, lambda t: store.needs.is_hidden(pa.brief_row_thread(t)),
                                            actions.replied_threads, actions.replying)
               if not pm.is_email(t.source)]
    # Still building: no "no to-dos" until the reminders are in.
    empty = shown.todo_line_unread(unread) if not todos and not state.building else None
    line, quiet = pa.calendar_line([(e.start, e.title) for e in events], all_day, ended_today(plan, today.now),
                                   any(a.source == "calendar" for a in unread), state.building, state.building_for,
                                   state.late, today.clock, empty)

    limit = BriefLists.todos_shown(side_by_side)
    open_count = sum(1 for t in todos if not actions.is_done(t))
    cut = state.stats.cut_count("reminders", "notes") if state.stats is not None else 0
    school = plan.study.brief_plate if plan.study is not None else None
    school_items = school.items if school is not None else []
    start, end = today.day_interval
    due_today = BriefLists.due_today([i.due_ts for i in school_items], start, end)
    replies = sum(1 for t in threads if t.needs_reply)
    opened = any(t.id in actions.expanded for t in threads)
    return Lists(
        calendar=line, calendar_quiet=quiet, todo_heading=BriefPlate.heading("TO-DOS", open_count),
        todo_link=_more(len(todos), limit, actions.show_all_todos),
        todos=tuple(_todo_row(store, t) for t in (todos if actions.show_all_todos else todos[:limit])),
        todo_cut=BriefLists.cut_line(cut) if cut > 0 else "",
        school_heading=BriefLists.school_heading(due_today, len(school_items) + (school.more if school else 0)),
        school=tuple(_school_row(today, i) for i in school_items[:BriefLists.school_shown(side_by_side)]),
        thread_heading=BriefLists.attention_heading(replies, len(threads)),
        thread_link=_more(len(threads), BriefLists.THREADS_SHOWN, actions.show_all_threads),
        threads=tuple(_thread_row(store, state, t)
                      for t in (threads if actions.show_all_threads else threads[:BriefLists.THREADS_SHOWN])),
        foot=attention_foot(store, state),
        # An opened thread, its actions and a reply being written, takes the full width.
        split=not side_by_side and text_scale < 1.2 and not opened and bool(threads) and bool(todos or school_items))


def _more(count: int, limit: int, all_shown: bool) -> str | None:
    return ("Fewer" if all_shown else f"All {count}") if count > limit else None


# ---- One row's room ----------------------------------------------------------------------------------

class Widths(NamedTuple):
    title: int
    fixed: int
    extra: int


def row_widths(width: int, spacing: int, title: int, fixed: int | None, extra: int | None, title_min: int,
               extra_min: int) -> Widths:
    """The title, then a short word kept whole (when it is due), then who it is from only while a readable
    part of it fits, never a one-letter sliver (BriefRowLine.widths)."""
    gap = 0 if fixed is None else spacing
    kept = min(title, title_min)
    fixed_width = 0 if fixed is None else min(fixed, max(0, width - kept - gap))
    title_width = max(0, min(title, width - fixed_width - gap))
    extra_width = 0
    if extra is not None:
        room = width - title_width - fixed_width - gap - spacing
        if room >= min(extra, extra_min):
            extra_width = min(extra, room)
    return Widths(title_width, fixed_width, extra_width)


def wrap_lines(width: int, gap: int, sizes: list[tuple[int, int]]) -> list[list[int]]:
    """Which items go on each line, by their natural (width, height), when a line is `width` across."""
    out: list[list[int]] = []
    used = 0
    for i, (wide, _tall) in enumerate(sizes):
        if out and used + gap + wide <= width:
            out[-1].append(i)
            used += gap + wide
        else:
            out.append([i])
            used = wide
    return out


# ---- the cloud footnote

CLOUD_PATH = "/inference/cloud"
_PROVIDER_WORDS = {"openrouter": "OpenRouter", "gemini": "Gemini API"}     # as Settings › Models names them


def cloud_note(settings: Any) -> str | None:
    """The footnote under the Brief while a cloud model does everything, in Settings › Models' words
    (cloud_words). `settings` is the service's answer to CLOUD_PATH: `everything` is what is saved and
    `restart_required` says the running service differs from it (config.cloud_provider_settings), so the cloud does
    everything right now exactly when the two differ.
    - Running, as saved: what the provider gets in the background (in_background).
    - Running, though turned off: the same, until Harbor restarts (until_restart).
    - Not running (no cloud, cloud only for other kinds of work, or turned on but not yet restarted): None.
    - An answer that can't be read: None. Nothing on the Brief then says the work stays on this computer."""
    if not isinstance(settings, dict) or not isinstance(settings.get("everything"), bool) \
            or not isinstance(settings.get("restart_required"), bool):
        return None
    saved, pending = settings["everything"], settings["restart_required"]
    if saved == pending:
        return None
    name = _PROVIDER_WORDS.get(str(settings.get("provider") or ""))
    if name is None:
        try:
            name = urlsplit(str(settings.get("base_url") or "")).hostname
        except ValueError:
            name = None
    name = name or "your cloud provider"
    return in_background(name) if saved else until_restart(name)
