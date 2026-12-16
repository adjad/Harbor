"""What goes on the Day's timeline, and the Brief's sentence and lines.

Port of DayTimeline and its extension (app/Sources/HarborApp/NotchDay.swift): the lane of blocks and how
each is styled, the badge, the Brief's lede and rows, the Day's blurb, the Next card's lines, the agenda,
Still to fit, and the plain-language rewrites of planner warnings.

Nothing here writes anywhere. Suggestions, learned windows and caught plans keep the planner's
`action_authority: none`; they reach the plan only through the person's Keep, Move or Add in the view.

Swift's overloaded `agenda` is two names here: `DayTimeline.agenda(self, now, is_today)` builds the list and
`DayTimeline.agenda_without(agenda, without, calendar_read)` takes the Next card's item out of it.
"""
from __future__ import annotations

import enum
import math
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar, NamedTuple

from .day_load import DayLoad, Verdict
from .day_sources import FIXED_LOCALE, SourceAccess, UncheckedMail, uses_24_hour
from .day_types import (DayAgenda, DayAgendaFree, DayAgendaItem, DayBlockInput, DayCalendarState,
                        DayCaughtInput, DayDueState, DayFitRow, DayItem, DayNeedInput,
                        DayStyle, DayTodoInput, NeedsYouInput, NeedsYouList, NeedsYouRow, rounded)

HOUR = 3600.0

# ---- Swift's character sets and string helpers -------------------------------------------------------

_NEWLINES = "\t\n\u000b\u000c\r\u0085"


def _is_blank(ch: str) -> bool:
    """CharacterSet.whitespacesAndNewlines."""
    return ch in _NEWLINES or unicodedata.category(ch).startswith("Z")


def _is_punctuation(ch: str) -> bool:
    return unicodedata.category(ch).startswith("P")


def _is_space(ch: str) -> bool:
    """CharacterSet.whitespaces: spaces and the tab, not line breaks."""
    return ch == "\t" or unicodedata.category(ch) == "Zs"


def _strip(text: str, drop: Callable[[str], bool]) -> str:
    start, end = 0, len(text)
    while start < end and drop(text[start]):
        start += 1
    while end > start and drop(text[end - 1]):
        end -= 1
    return text[start:end]


def _trim_blank(text: str) -> str:
    return _strip(text, _is_blank)


def _trim_blank_punctuation(text: str) -> str:
    return _strip(text, lambda c: _is_blank(c) or _is_punctuation(c))


def _is_letter(ch: str) -> bool:
    """Character.isLetter: the Unicode Alphabetic property, here letters and letter numbers."""
    category = unicodedata.category(ch)
    return category.startswith("L") or category == "Nl"


def capitalized_first(text: str) -> str:
    return text[:1].upper() + text[1:]


def _split_whitespace(text: str) -> list[str]:
    return [p for p in re.split(r"[\t\n\u000b\u000c\r\u0085\s]+", text) if p]


def _swift_int(text: str) -> int | None:
    """Int("12"): ASCII digits with an optional sign, within 64 bits."""
    if not re.fullmatch(r"[+-]?[0-9]+", text):
        return None
    value = int(text)
    return value if -(2 ** 63) <= value < 2 ** 63 else None


def _quotient(a: int, b: int) -> int:
    """Swift's integer division truncates toward zero."""
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def _remainder(a: int, b: int) -> int:
    return a - _quotient(a, b) * b


# ---- Types the timeline answers with -----------------------------------------------------------------

class Gutter(NamedTuple):
    top: str
    bottom: str


class LaterRows(NamedTuple):
    timed: list[DayItem]
    due: list[DayItem]


class Unscheduled(NamedTuple):
    """A task the planner couldn't place."""
    id: str
    title: str
    reason: str


class InNeedsYou(NamedTuple):
    id: str
    text: str


class PlannedTask(NamedTuple):
    title: str
    active: bool


class NextTitle(NamedTuple):
    title: str
    time: str


class NextButton(enum.Enum):
    """The Next card's two buttons beside its menu: Open (the event in your calendar) and Move."""
    OPEN = "open"
    MOVE = "move"


@dataclass(kw_only=True)
class BriefTask:
    """One task-like thing Day holds that the Brief's to-do list adds to the to-dos it already lists: a task
    the planner couldn't place (Still to fit) or a reminder that is due today or overdue."""
    # "task:<planner id>" or "need:<needs id>".
    id: str
    title: str
    # Its due line as the Brief's to-dos phrase it ("Today", "Overdue since Fri"), or "".
    due_label: str
    # What a task row says under its title (why it didn't fit), or "".
    note: str
    due: float | None
    # The planner task it checks off, or the Needs you item (Mark done).
    task_id: str | None = None
    need_id: str | None = None


class BriefSource(enum.Enum):
    CALENDAR = "calendar"
    MAIL = "mail"
    MESSAGES = "messages"
    REMINDERS = "reminders"


@dataclass
class BriefLine:
    tag: str
    text: str
    trailing: str
    source: BriefSource
    # A source Harbor can't read yet: shown dim, so the Brief keeps its shape and says why a row has
    # nothing in it.
    muted: bool = False

    @property
    def id(self) -> str:
        return self.tag


@dataclass
class SoonItem:
    CASE: ClassVar[str] = "item"
    title: str
    when: str
    source: str


@dataclass
class SoonNothing:
    """The week was read and holds nothing."""
    CASE: ClassVar[str] = "nothing"


@dataclass
class SoonUnknown:
    """The week hasn't been read (or couldn't be)."""
    CASE: ClassVar[str] = "unknown"


Soon = SoonItem | SoonNothing | SoonUnknown


class BriefSection(NamedTuple):
    """Mail or texts as the Brief's rows take them: whether they were read, and what needs you."""
    ready: bool
    needing: list[BriefNeed]


JUNK_TITLES = frozenset([
    "nothing", "none", "n/a", "na", "null", "nil", "no", "yes", "ok", "okay",
    "untitled", "new reminder", "tbd", "todo", "to do", "asdf", "idk", "nothing really",
    "nothing much", "not sure", "no plans",
])

BULK_MAIL_PHRASES = [
    "you're subscribed", "you’re subscribed", "you are subscribed", "subscription confirmed",
    "thanks for subscribing", "thank you for subscribing", "unsubscribe", "newsletter",
    "weekly digest", "daily digest", "flash sale", "free shipping", "promo code",
]

_MESSAGE_REVIEW = re.compile(r"^\s*review\s+\d+\s+(emails?|messages?)\b", re.IGNORECASE)
_PERCENT_OFF = re.compile(r"\b\d{1,2}% off\b")

# The most overdue reminders the agenda lists one by one.
MAX_OVERDUE_SHOWN = 3


@dataclass
class DayTimeline:
    # Hour-aligned range the lane covers.
    from_: float
    to: float
    # In order of start.
    items: list[DayItem]
    all_day: list[str]

    hour: ClassVar[float] = HOUR
    max_overdue_shown: ClassVar[int] = MAX_OVERDUE_SHOWN
    # The shortest free stretch the agenda names. One that starts now counts from 15 minutes: "free until
    # 2 PM" is what you act on next.
    shortest_free: ClassVar[float] = 30 * 60
    shortest_free_now: ClassVar[float] = 15 * 60
    junk_titles: ClassVar[frozenset[str]] = JUNK_TITLES
    bulk_mail_phrases: ClassVar[list[str]] = BULK_MAIL_PHRASES

    # ---- Next up and Later today ---------------------------------------------------------------------

    @staticmethod
    def next_up(items: list[DayItem], now: float) -> DayItem | None:
        """What the Next card shows: the first thing still on the clock, by when it begins; at the same
        time a calendar event before a plan block before a caught plan, then the shorter, then by id.
        Suggestions, usual windows, due-by rows and all-day items are never "next"."""
        live = [i for i in items
                if not i.past and DayTimeline.is_on_the_clock(i) and not i.all_day and i.end > now]
        if not live:
            return None

        def key(i: DayItem):
            return (i.begins if i.begins is not None else i.start, int(i.style),
                    i.ends if i.ends is not None else i.end, i.id)
        return min(live, key=key)

    @staticmethod
    def nothing_next_line(calendar: DayCalendarState) -> str:
        """The Next line when there is no Next card: "Nothing else on the clock today." only once the
        calendar was read; otherwise the calendar line is the only thing it says."""
        return calendar.next_line or "Nothing else on the clock today."

    @staticmethod
    def is_on_now(item: DayItem, now: float) -> bool:
        """Whether the next thing is already on."""
        begins = item.begins if item.begins is not None else item.start
        ends = item.ends if item.ends is not None else item.end
        return begins <= now < ends

    @staticmethod
    def next_label(item: DayItem, now: float) -> str:
        """"NEXT · IN 40 MIN", "NEXT · IN 1 H 5 MIN", "NEXT · STARTING NOW", or for one already on
        "NOW · 25 MIN LEFT"."""
        if DayTimeline.is_on_now(item, now):
            ends = item.ends if item.ends is not None else item.end
            left = math.ceil((ends - now) / 60)
            return "NOW · " + DayTimeline.length(max(1, left)).upper() + " LEFT"
        begins = item.begins if item.begins is not None else item.start
        minutes = math.ceil((begins - now) / 60)
        return "NEXT · STARTING NOW" if minutes <= 0 else "NEXT · IN " + DayTimeline.length(minutes).upper()

    @staticmethod
    def spoken_next_label(item: DayItem, now: float) -> str:
        """The same, for the screen reader: "Next, in 40 min", "Now, 25 min left"."""
        label = DayTimeline.next_label(item, now).lower()
        return label[:1].upper() + label[1:].replace(" · ", ", ")

    @staticmethod
    def now_free_line(items: list[DayItem], now: float, clock: Callable[[float], str],
                      calendar_read: bool = True) -> str | None:
        """"Now 1:20 PM · free until 2:00 PM": nothing holds the time from now until the next thing that
        does, a minute or more away. None otherwise, and always None when Harbor can't read the calendar:
        it can't know you're free."""
        if not calendar_read:
            return None
        holding = [i for i in items if not i.past and DayTimeline.holds_time(i)]
        for i in holding:
            if (i.begins if i.begins is not None else i.start) <= now < i.end:
                return None
        starts = [i.begins if i.begins is not None else i.start for i in holding]
        later = [s for s in starts if s > now]
        if not later:
            return None
        until = min(later)
        if until - now < 60:
            return None
        return "Now " + clock(now) + " · free until " + clock(until)

    @staticmethod
    def next_time_line(item: DayItem, clock: Callable[[float], str]) -> str:
        """The Next card's time line: "11:45 AM – 2:00 PM · 2 h 15 min", then what it is when it isn't a
        calendar event ("· Study block", "· Your plan", "· Caught in texts"); "From 6:00 PM" for an event
        the source gave no end, "At 7:00 PM" for a to-do or a caught plan."""
        begins = item.begins if item.begins is not None else item.start
        if item.ends is not None:
            line = (clock(begins) + " – " + clock(item.ends) + " · "
                    + DayTimeline.length(rounded((item.ends - begins) / 60)))
        else:
            line = ("From " if item.style == DayStyle.CALENDAR else "At ") + clock(begins)
        if item.style == DayStyle.TASK:
            line += " · Study block" if item.kind == "study" else " · Your plan"
        elif item.style == DayStyle.CAUGHT:
            line += " · Caught in texts"
        elif item.style == DayStyle.TODO and DayTimeline.source_name(item.source):
            line += " · " + DayTimeline.source_name(item.source)
        return line

    @staticmethod
    def agenda_without(agenda: DayAgenda, without: DayItem | None, calendar_read: bool = True) -> DayAgenda:
        """The Next card's item taken out of the agenda (the card replaces its row), with the free stretch
        that ran up to it: the card says that. Without a read calendar (`calendar_read` false) there are no
        free stretches at all: Harbor can't know the time is free."""
        if without is None and calendar_read:
            return agenda
        ahead = []
        for row in agenda.ahead:
            if isinstance(row, DayAgendaItem):
                keep = without is None or row.value.id != without.id
            else:
                keep = calendar_read and (without is None or row.end != without.start)
            if keep:
                ahead.append(row)
        return DayAgenda(earlier=agenda.earlier, ahead=ahead)

    @staticmethod
    def later_rows(agenda: DayAgenda, excluding: DayItem | None) -> LaterRows:
        """Later today: what the agenda still lists after the Next card's item, as rows at a time
        (`timed`, overdue first as the agenda has them) and what is due by a time (`due`), each in agenda
        order."""
        items = [row.value for row in agenda.ahead
                 if isinstance(row, DayAgendaItem) and (excluding is None or row.value.id != excluding.id)]
        return LaterRows([i for i in items if not DayTimeline.is_due_by(i)],
                         [i for i in items if DayTimeline.is_due_by(i)])

    @staticmethod
    def more_line(hidden: list[DayItem], clock: Callable[[float], str]) -> str:
        """The "Show N more" line under Later today, naming what it hides: "Show 2 more · due 11:59 PM:
        Lab 4 and Problem set 6" when all of it is due at one time, else "Show 3 more: Lab 4, Club and 1
        more"."""
        if not hidden:
            return ""
        titles = [i.title for i in hidden]
        if len(titles) == 1:
            named = titles[0]
        elif len(titles) == 2:
            named = titles[0] + " and " + titles[1]
        else:
            named = titles[0] + ", " + titles[1] + f" and {len(titles) - 2} more"
        times = set()
        for item in hidden:
            if DayTimeline.is_due_by(item) and item.due is not None:
                times.add("today" if item.all_day else clock(item.due))
            else:
                times.add("")
        lead = f"Show {len(hidden)} more"
        if len(times) == 1:
            time = next(iter(times))
            if time:
                return lead + " · due " + time + ": " + named
        return lead + ": " + named

    @staticmethod
    def later_time(item: DayItem, clock: Callable[[float], str]) -> str:
        """A Later row's time: its start, "Overdue", its due time, or "All day"."""
        return DayTimeline.gutter(item, clock).top

    @staticmethod
    def duration_fraction(item: DayItem) -> float | None:
        """How much of a Later row's duration bar is filled: its length against two hours (a longer one
        fills it), and never less than a sliver. None for what is due by a time or overdue: those hold no
        stretch of time."""
        if not DayTimeline.holds_time(item):
            return None
        minutes = ((item.ends if item.ends is not None else item.end)
                   - (item.begins if item.begins is not None else item.start)) / 60
        return min(1.0, max(0.12, minutes / 120))

    @staticmethod
    def later_detail(item: DayItem, now: float, is_today: bool, clock: Callable[[float], str]) -> str:
        """A Later row's muted detail: how long it runs ("1 h 30 min"), "Suggested · about 45 min",
        "Usually busy · ...", "Needs you", or a to-do's source."""
        if item.style == DayStyle.CALENDAR:
            if item.ends is None:
                return "Calendar"
            begins = item.begins if item.begins is not None else item.start
            if is_today and begins <= now < item.ends:
                return DayTimeline.length(math.ceil((item.ends - now) / 60)) + " left"
            return DayTimeline.length(rounded((item.ends - begins) / 60))
        if item.style == DayStyle.TASK and item.kind == "study":
            return DayTimeline.length(rounded((item.end - item.start) / 60))
        return DayTimeline.agenda_detail(item, now, is_today, clock)

    @staticmethod
    def rows_before_more(base: int = 8, *, has_next: bool, one_fewer: bool) -> int:
        """How many things a list shows before its "Show N more": eight, less one for the Next card that
        stands in for the first, and less one more when asked (`one_fewer`: the wide halves out of balance,
        or the narrow Day held to its height from before the card)."""
        return max(1, base - (1 if has_next else 0) - (1 if one_fewer else 0))

    @staticmethod
    def trim_later(trimmed: bool, left: float, right: float, row_allowance: float) -> bool:
        """Whether wide Later today shows one fewer row, from the halves' drawn heights: when the left runs
        more than a third taller than the right. Once trimmed it stays trimmed unless the left, with a
        row's worth (`row_allowance`) added back, would still be within the third, so the choice can't flip
        back and forth on its own result. No right half, no trim."""
        if not (right > 0 and left > 0):
            return False
        limit = right * 4 / 3
        return left + row_allowance > limit if trimmed else left > limit

    @staticmethod
    def next_buttons(is_described_event: bool, menu_offers_move: bool, cancel_active: bool) -> list[NextButton]:
        """The Next card's two buttons beside its menu, for a calendar event the service described: Open,
        and Move only where the timeline's own menu offers Move. Nothing for any other kind of row, and
        nothing while a cancel of it is in its Undo window or being sent."""
        if not is_described_event or cancel_active:
            return []
        return [NextButton.OPEN, NextButton.MOVE] if menu_offers_move else [NextButton.OPEN]

    # ---- The lane ------------------------------------------------------------------------------------

    @staticmethod
    def build(blocks: list[DayBlockInput], all_day: list[str], needs: list[DayNeedInput],
              caught: list[DayCaughtInput], now: float, day_start: float, day_end: float, work_start: float,
              work_end: float, is_today: bool, clock: Callable[[float], str], day_clock: Callable[[float], str],
              todos: list[DayTodoInput] | None = None) -> DayTimeline:
        """Lays the day out on one clock.

        now: the current time; on today the lane runs from two hours before its hour (never before midnight)
        to at least three hours after it. day_start, day_end: the day's midnight bounds. work_start,
        work_end: working hours, as timestamps on that day. is_today: whether the day shown is the current
        day. clock formats a time ("3:30 PM"); day_clock formats one on another day ("Fri 5 PM")."""
        todos = todos or []
        T = DayTimeline
        # On today, two hours back so what just happened stays in view, dim.
        earliest = (max(day_start, T.floor_hour(min(max(now, day_start), day_end - HOUR), day_start) - 2 * HOUR)
                    if is_today else day_start)
        items: list[DayItem] = []

        for block in blocks:
            given = block.end if block.end is not None and block.end > block.start else None
            end = given if given is not None else block.start + 30 * 60
            # A calendar event is real whatever it's called ("1:1", an emoji, no title at all); only a
            # placeholder word ("nothing", "n/a") is left off.
            from_calendar = block.kind in ("calendar", "manual")
            if not (end > earliest and block.start < day_end):
                continue
            if T.is_placeholder_event(block.title) if from_calendar else T.is_junk(block.title):
                continue
            minutes = rounded((end - block.start) / 60)
            if block.kind in ("calendar", "manual"):
                style = DayStyle.CALENDAR
                detail = ("From " + clock(block.start) if block.end is None
                          else clock(block.start) + " – " + clock(end))
            elif block.kind == "suggestion":
                style = DayStyle.SUGGESTED
                if len(block.members) > 1:
                    detail = f"Suggested · {len(block.members)} to read · about {T.duration(minutes)}"
                else:
                    detail = f"Suggested · about {T.duration(minutes)}"
            elif block.kind == "behavior":
                style = DayStyle.USUAL
                detail = "Usually busy · not on your calendar"
            elif block.kind == "behavior_away":
                style = DayStyle.USUAL
                detail = "Usually away · not on your calendar"
            elif block.kind == "study":
                # A study block (service/study/day_hook.py): drawn like your own plan, never as a calendar
                # event, so it offers no Open in calendar, Move or Cancel.
                style = DayStyle.TASK
                detail = f"Study block · {T.duration(minutes)}"
            else:
                style = DayStyle.CALENDAR if block.task_id is None else DayStyle.TASK
                detail = (f"Your plan · {T.duration(minutes)}" if style == DayStyle.TASK
                          else clock(block.start) + " – " + clock(end))
            items.append(DayItem(
                id="block:" + block.id,
                title=T.event_title(block.title) if from_calendar else block.title,
                shown=None if block.shown is None else (T.event_title(block.shown) if from_calendar else block.shown),
                detail=detail, start=block.start, end=end, style=style, block_id=block.id,
                task_id=block.task_id, pattern_id=block.pattern_id, evidence_id=block.evidence_id,
                kind=block.kind, members=block.members, begins=block.start, ends=given))

        # A reminder that already has a suggested block is drawn once, as the suggestion. The same goes for
        # one already on the day as your own plan block (a reminder Harbor scheduled): that block is where
        # it is, so it isn't also a due row.
        suggested = {b.evidence_id for b in blocks if b.kind == "suggestion" and b.evidence_id is not None}
        planned = T.planned_titles(blocks)
        for need in needs:
            if not (need.source != "calendar" and not T.is_junk(need.title) and need.id not in suggested
                    and T.todo_key(need.title) not in planned):
                continue
            if need.due is None:
                continue
            due = need.due
            if is_today and due < now:
                start = max(earliest, now)
                # A date-only reminder names its day, never the stand-in last minute.
                since = (T._overdue_day(due, day_start, day_clock) if need.all_day
                         else T._overdue_label(due, day_start, clock, day_clock))
                items.append(DayItem(id="need:" + need.id, title=need.title, shown=need.shown,
                                     detail="Overdue since " + since, start=start, end=start + 30 * 60,
                                     style=DayStyle.OVERDUE, need_id=need.id))
            elif day_start <= due <= day_end and due > earliest:
                start = max(earliest, due - 30 * 60)
                when = ("today" if is_today else "that day") if need.all_day else clock(due)
                items.append(DayItem(id="need:" + need.id, title=need.title, shown=need.shown,
                                     detail="Due " + when + " · Needs you", start=start,
                                     end=max(due, start + 15 * 60), style=DayStyle.NEEDS_YOU, need_id=need.id,
                                     due=due, all_day=need.all_day))

        # A first day can bring a long overdue backlog. Listed one by one at "now" they would push the rest
        # of the day out of view, so the agenda shows the three most recent and one row for the rest.
        overdue_needs = [i for i, item in enumerate(items) if item.style == DayStyle.OVERDUE and item.need_id is not None]
        if len(overdue_needs) > MAX_OVERDUE_SHOWN:
            start = max(earliest, now)
            rest = len(overdue_needs) - (MAX_OVERDUE_SHOWN - 1)
            keep = set(overdue_needs[:MAX_OVERDUE_SHOWN - 1])
            dropped = set(overdue_needs)
            items = [item for i, item in enumerate(items) if i not in dropped or i in keep]
            items.append(DayItem(id="need:overdue-more", title=f"{rest} more overdue",
                                 detail="Older reminders · open your reminders to see them",
                                 start=start, end=start + 30 * 60, style=DayStyle.OVERDUE, source="reminders"))

        # A plan Harbor already added to your reminders comes back as a reminder; draw it once.
        reminder_titles = {n.title.lower() for n in needs}
        for record in caught:
            if T.is_junk(record.title) or record.state not in ("shadow", "created"):
                continue
            if record.state == "created" and record.title.lower() in reminder_titles:
                continue
            when = record.when
            if when is None or not (day_start <= when < day_end and when + HOUR > earliest):
                continue
            detail = ("Caught in texts · added to your reminders" if record.state == "created"
                      else "Caught in texts · not on your calendar")
            items.append(DayItem(id="caught:" + record.id, title=record.title, detail=detail, start=when,
                                 end=when + HOUR, style=DayStyle.CAUGHT, caught_id=record.id, begins=when))

        # To-dos with a time today go on the clock, once: not calendar events (already blocks), not what's
        # done, nor one a block or reminder already draws.
        drawn = {T.todo_key(b.title) for b in blocks} | {T.todo_key(n.title) for n in needs}
        for todo in todos:
            if todo.done or todo.source == "calendar" or T.is_junk(todo.title) or T.todo_key(todo.title) in drawn:
                continue
            if todo.due is None or not T.is_timed(todo.due, day_start, day_end):
                continue
            due = todo.due
            origin = " · ".join(p for p in (T.source_name(todo.source), todo.who) if p)
            if is_today and due < now:
                start = max(earliest, now)
                items.append(DayItem(id="todo:" + todo.id, title=todo.title,
                                     detail="Overdue since " + clock(due) + (" · " + origin if origin else ""),
                                     start=start, end=start + 30 * 60, style=DayStyle.OVERDUE,
                                     todo_id=todo.id, source=todo.source))
            elif due > earliest:
                at_time = T.happens_at_time(todo.kind)
                start = due if at_time else max(earliest, due - 30 * 60)
                end = due + 30 * 60 if at_time else max(due, start + 15 * 60)
                when = ("At " if at_time else "Due ") + clock(due)
                items.append(DayItem(id="todo:" + todo.id, title=todo.title,
                                     detail=" · ".join(p for p in (when, origin) if p),
                                     start=start, end=end, style=DayStyle.TODO, todo_id=todo.id,
                                     source=todo.source, due=None if at_time else due,
                                     begins=due if at_time else None))

        latest = max((i.end for i in items), default=earliest)
        to = T.ceil_hour(max(earliest + 4 * HOUR, max(work_end, now + 3 * HOUR) if is_today else work_end, latest),
                         day_start)
        to = min(to, day_end)
        from_ = earliest
        if not is_today:
            first = min((i.start for i in items), default=work_start)
            from_ = max(day_start, T.floor_hour(min(work_start, first), day_start))
        if to <= from_:
            to = min(day_end, from_ + HOUR)

        for item in items:
            item.start = max(item.start, from_)
            item.end = min(max(item.end, item.start + 15 * 60), to)
            item.past = is_today and item.end <= now
        items = sorted((i for i in items if i.end > i.start), key=lambda i: (i.start, i.end, int(i.style), i.id))
        return DayTimeline(from_=from_, to=to, items=items,
                           all_day=[T.event_title(t) for t in all_day if not T.is_placeholder_event(t)])

    @staticmethod
    def is_placeholder_event(title: str) -> bool:
        """A calendar entry that is only a placeholder word ("nothing", "n/a", "tbd"). Unlike is_junk, a
        title with no letters ("1:1", an emoji) or no title at all is a real event."""
        word = _trim_blank_punctuation(title).lower()
        return bool(word) and word != "untitled" and word in JUNK_TITLES

    @staticmethod
    def event_title(title: str) -> str:
        """A calendar event's title as shown: "(untitled)" when blank."""
        return "(untitled)" if not _trim_blank(title) else title

    # ---- To-dos --------------------------------------------------------------------------------------

    @staticmethod
    def is_timed(due: float, day_start: float, day_end: float) -> bool:
        """A to-do's due time names a moment on this day, not just the day: date-only to-dos come as
        midnight or the day's last minute."""
        return due > day_start and due < day_end - 60

    @staticmethod
    def happens_at_time(kind: str) -> bool:
        """Kinds that happen at their time (start there) rather than being due by it."""
        return kind.lower() in ("event", "meeting", "call", "plan", "appointment")

    @staticmethod
    def todo_key(title: str) -> str:
        """One spelling for comparing titles: lowercased letters and digits only."""
        return "".join(ch for ch in title.lower() if unicodedata.category(ch)[0] in "LMN")

    @staticmethod
    def is_message_source(source: str) -> bool:
        """An email or a text: what the Brief shows as a card, not Day as a row."""
        return source.lower() in ("mail", "email", "messages", "text", "texts")

    @staticmethod
    def is_message_review(title: str) -> bool:
        """The planner's grouped "Review 8 emails · ..." (or messages) task: reading mail, which the Brief's
        cards now hold."""
        return _MESSAGE_REVIEW.search(title) is not None

    @staticmethod
    def messages_waiting_line(count: int) -> str:
        """Day's line for the emails and texts the Brief holds as cards."""
        return "1 email or text waits in the Brief" if count == 1 else f"{count} emails and texts wait in the Brief"

    @staticmethod
    def source_symbol(source: str) -> str:
        """The icon name for a to-do's or summary's source."""
        return {"mail": "envelope", "email": "envelope", "messages": "message", "text": "message",
                "texts": "message", "calendar": "calendar", "reminders": "checklist", "notes": "note.text",
                "harbor": "clock", "plan": "clock"}.get(source.lower(), "circle.dashed")

    @staticmethod
    def source_name(source: str) -> str:
        """Where a to-do came from, in a word."""
        return {"mail": "Mail", "email": "Mail", "messages": "Texts", "text": "Texts", "texts": "Texts",
                "calendar": "Calendar", "reminders": "Reminders", "notes": "Notes"}.get(source.lower(), "")

    @staticmethod
    def still_to_fit(todos: list[DayTodoInput], unscheduled: list[Unscheduled], blocks: list[DayBlockInput],
                     now: float, day_start: float, day_end: float, is_today: bool,
                     day_clock: Callable[[float], str], needs: list[DayNeedInput] | None = None,
                     leaving_messages: bool = False) -> list[DayFitRow]:
        """The Day tab's "Still to fit": tasks the planner couldn't place, then to-dos with no time today
        (undated, dated today without a time, or past due from an earlier day), each once. Calendar events,
        done to-dos and to-dos for a later day are left out; so is anything already on the day. With
        `leaving_messages`, emails and texts are left out: they wait in the Brief as cards, and Day says
        how many."""
        T = DayTimeline
        needs = needs or []
        if leaving_messages:
            todos = [t for t in todos if not T.is_message_source(t.source)]
            unscheduled = [u for u in unscheduled if not T.is_message_review(u.title)]
        rows: list[DayFitRow] = []
        # A reminder the lane already draws, as Needs you or Overdue, isn't still to fit.
        seen = {T.todo_key(b.title) for b in blocks}
        seen |= {T.todo_key(n.title) for n in needs if n.due is not None and day_start <= n.due < day_end}
        seen |= {T.todo_key(n.title) for n in T._drawn_overdue(needs, blocks, now, is_today)}
        for task in unscheduled:
            if T.is_junk(task.title) or T.todo_key(task.title) in seen:
                continue
            seen.add(T.todo_key(task.title))
            rows.append(DayFitRow(id="task:" + task.id, title=task.title,
                                  detail=capitalized_first(T.plain_reason(task.reason)),
                                  symbol=T.source_symbol("harbor"), task_id=task.id))
        for todo in todos:
            if todo.done or todo.source == "calendar" or T.is_junk(todo.title) or T.todo_key(todo.title) in seen:
                continue
            if todo.due is not None:
                at = todo.due
                if T.is_timed(at, day_start, day_end):
                    continue  # on the clock
                if at >= day_end:
                    continue  # a later day's
                if at < day_start:
                    if not is_today:
                        continue
                    due = "Overdue since " + day_clock(at)
                else:
                    due = todo.due_label if todo.due_label else ("Today" if is_today else "That day")
            else:
                due = todo.due_label
            seen.add(T.todo_key(todo.title))
            rows.append(DayFitRow(id="todo:" + todo.id, title=todo.title,
                                  detail=" · ".join(p for p in (todo.who, due) if p),
                                  symbol=T.source_symbol(todo.source), todo_id=todo.id))
        return rows

    @staticmethod
    def planned_titles(blocks: list[DayBlockInput]) -> set[str]:
        """The titles of the day's own plan blocks (a task Harbor or the person put on the clock), in
        todo_key spelling. A reminder with one of these titles is drawn as that block, once."""
        return {DayTimeline.todo_key(b.title) for b in blocks
                if b.task_id is not None and not DayTimeline.is_junk(b.title)}

    @staticmethod
    def _drawn_overdue(needs: list[DayNeedInput], blocks: list[DayBlockInput], now: float,
                       is_today: bool) -> list[DayNeedInput]:
        """The overdue reminders the agenda lists by name. Past `MAX_OVERDUE_SHOWN` the rest fold into one
        "N more overdue" row, so those keep their place in Still to fit."""
        T = DayTimeline
        if not is_today:
            return []
        suggested = {b.evidence_id for b in blocks if b.kind == "suggestion" and b.evidence_id is not None}
        planned = T.planned_titles(blocks)
        overdue = [n for n in needs
                   if n.source != "calendar" and not T.is_junk(n.title) and n.id not in suggested
                   and T.todo_key(n.title) not in planned and n.due is not None and n.due < now]
        return overdue[:MAX_OVERDUE_SHOWN - 1] if len(overdue) > MAX_OVERDUE_SHOWN else overdue

    # ---- The Brief's to-do list ----------------------------------------------------------------------

    @staticmethod
    def brief_tasks(unscheduled: list[Unscheduled], needs: list[DayNeedInput], blocks: list[DayBlockInput],
                    listed: list[str], now: float, day_start: float, day_end: float, is_today: bool,
                    clock: Callable[[float], str], day_clock: Callable[[float], str],
                    in_needs_you: list[InNeedsYou] | None = None) -> list[BriefTask]:
        """What Day adds to the Brief's to-do list, each once and only task-like: the planner's
        still-to-fit tasks and the reminders due by today's end (or overdue), never calendar events, study
        blocks, suggested or held time blocks, mail or texts. `listed` is every title the Brief's to-do
        list already shows (the proactive to-dos): anything with one of them is left out. A reminder Day
        already placed as a plan block, or suggested a block for, is that block, not a to-do.
        `in_needs_you` is what the Brief's Needs you section already shows (by id or title): an item shows
        once in the Brief."""
        T = DayTimeline
        in_needs_you = in_needs_you or []
        if not is_today:
            return []
        needs_ids = {n.id for n in in_needs_you}
        seen = {T.todo_key(t) for t in listed} | {T.todo_key(n.text) for n in in_needs_you}
        rows: list[BriefTask] = []
        placed = {T.todo_key(b.title) for b in blocks}
        for task in unscheduled:
            if T.is_junk(task.title) or T.todo_key(task.title) in seen or T.todo_key(task.title) in placed:
                continue
            seen.add(T.todo_key(task.title))
            rows.append(BriefTask(id="task:" + task.id, title=task.title, due_label="",
                                  note=capitalized_first(T.plain_reason(task.reason)), due=None, task_id=task.id))
        suggested = {b.evidence_id for b in blocks if b.kind == "suggestion" and b.evidence_id is not None}
        planned = T.planned_titles(blocks)
        due_needs = sorted(
            (n for n in needs
             if n.source == "reminders" and not T.is_junk(n.title) and n.id not in suggested
             and T.todo_key(n.title) not in planned and n.id not in needs_ids
             and n.due is not None and n.due < day_end),
            key=lambda n: (n.due if n.due is not None else 0, n.id))
        for need in due_needs:
            if T.todo_key(need.title) in seen or need.due is None:
                continue
            at = need.due
            seen.add(T.todo_key(need.title))
            if at < now:
                label = "Overdue since " + (T._overdue_day(at, day_start, day_clock) if need.all_day
                                            else T._overdue_label(at, day_start, clock, day_clock))
            else:
                label = "Today" if need.all_day else "Due " + clock(at)
            rows.append(BriefTask(id="need:" + need.id, title=need.title, due_label=label, note="", due=at,
                                  need_id=need.id))
        return rows

    # ---- Agenda --------------------------------------------------------------------------------------

    @staticmethod
    def holds_time(item: DayItem) -> bool:
        """Whether a row holds a stretch of the day, so the time it covers isn't free. Overdue and due-by
        rows are asks pinned to a moment; a to-do that happens at its time (a call, a meeting) holds its
        half hour."""
        if item.style in (DayStyle.CALENDAR, DayStyle.TASK, DayStyle.SUGGESTED, DayStyle.USUAL, DayStyle.CAUGHT):
            return True
        if item.style == DayStyle.TODO:
            return item.due is None and item.begins is not None
        return False

    def agenda(self, now: float, is_today: bool) -> DayAgenda:
        """The day as a list: what's over, then what's on now and next in time order, each on its own row,
        with the free stretches between. Something due by a time is listed at that time; an overdue one at
        now."""
        earlier = [i for i in self.items if i.past] if is_today else []
        ahead = [i for i in self.items if not i.past] if is_today else list(self.items)
        rows: list[tuple[float, bool, DayAgendaItem | DayAgendaFree]] = [
            (i.due if i.due is not None else i.start, False, DayAgendaItem(i)) for i in ahead]
        # Free time counts from now on today, from the first thing on another day.
        opening = max(now, self.from_) if is_today else None
        cursor = opening
        for item in ahead:
            if not DayTimeline.holds_time(item):
                continue
            if cursor is not None:
                need = DayTimeline.shortest_free_now if cursor == opening else DayTimeline.shortest_free
                if item.start - cursor >= need:
                    rows.append((cursor, True, DayAgendaFree(start=cursor, end=item.start)))
            cursor = max(cursor if cursor is not None else item.end, item.end)
        # A free stretch follows what's listed at its start; ties keep their order.
        ordered = sorted(enumerate(rows), key=lambda p: (p[1][0], 1 if p[1][1] else 0, p[0]))
        return DayAgenda(earlier=earlier, ahead=[row for _, (_, _, row) in ordered])

    @staticmethod
    def gutter(item: DayItem, clock: Callable[[float], str]) -> Gutter:
        """The agenda's time column for a row, as two short lines: "6:30 PM" over "7:30 PM", "8:00 PM" over
        "Due", "All day" over "Due" for a reminder with a date and no time, or "Overdue"."""
        if item.style == DayStyle.OVERDUE:
            return Gutter("Overdue", "")
        if item.due is not None:
            return Gutter("All day" if item.all_day else clock(item.due), "Due")
        return Gutter(clock(item.begins if item.begins is not None else item.start),
                      clock(item.ends) if item.ends is not None else "")

    @staticmethod
    def agenda_detail(item: DayItem, now: float, is_today: bool, clock: Callable[[float], str]) -> str:
        """A row's second line in the agenda, without the time its column shows: what kind of thing it is,
        and for an event on now, how long is left."""
        style = item.style
        if style == DayStyle.CALENDAR:
            if item.ends is None:
                return "Calendar"
            begins = item.begins if item.begins is not None else item.start
            if is_today and begins <= now < item.ends:
                return "Calendar · " + DayTimeline.length(math.ceil((item.ends - now) / 60)) + " left"
            return "Calendar · " + DayTimeline.length(rounded((item.ends - begins) / 60))
        if style == DayStyle.OVERDUE:
            lead = "Overdue since "
            return "Since " + item.detail[len(lead):] if item.detail.startswith(lead) else item.detail
        if style == DayStyle.NEEDS_YOU:
            return "Needs you"
        if style == DayStyle.TODO:
            # "Due 3:00 PM · Mail · Jordan" keeps where it came from.
            at = item.due if item.due is not None else item.begins
            if at is None:
                return item.detail
            for lead in ("Due ", "At "):
                prefix = lead + clock(at)
                if item.detail.startswith(prefix):
                    rest = item.detail[len(prefix):]
                    return rest[3:] if rest.startswith(" · ") else "To-do"
            return item.detail
        return item.detail

    @staticmethod
    def free_line(start: float, end: float, starts_now: bool, clock: Callable[[float], str]) -> str:
        """"Free until 6:30 PM · 25 min" from now; "Free 2:00 PM – 6:00 PM · 4 h" later, since the row above
        may end before the stretch starts."""
        return (("Free until " + clock(end)) if starts_now else ("Free " + clock(start) + " – " + clock(end))) \
            + " · " + DayTimeline.length(rounded((end - start) / 60))

    @staticmethod
    def earlier_line(items: list[DayItem]) -> str:
        """What ended in the last two hours, in one line: "Standup and 2 more"."""
        return DayTimeline._list([i.title for i in items])

    @staticmethod
    def length(minutes: int) -> str:
        """"25 min", "1 h", "2 h 15 min"."""
        if minutes < 60:
            return f"{minutes} min"
        rest = _remainder(minutes, 60)
        return f"{_quotient(minutes, 60)} h" + ("" if rest == 0 else f" {rest} min")

    @staticmethod
    def floor_hour(t: float, day_start: float) -> float:
        return day_start + math.floor((t - day_start) / HOUR) * HOUR

    @staticmethod
    def ceil_hour(t: float, day_start: float) -> float:
        return day_start + math.ceil((t - day_start) / HOUR) * HOUR

    @staticmethod
    def duration(minutes: int) -> str:
        if minutes < 60:
            return f"{minutes} min"
        hours = minutes / 60
        return f"{int(hours)} h" if hours == math.floor(hours) else f"{hours:.1f} h"

    @staticmethod
    def _overdue_label(due: float, day_start: float, clock: Callable[[float], str],
                       day_clock: Callable[[float], str]) -> str:
        return clock(due) if due >= day_start else day_clock(due)

    @staticmethod
    def _overdue_day(due: float, day_start: float, day_clock: Callable[[float], str]) -> str:
        """The day a date-only reminder was due, without a clock time: "today", or the day's name alone
        ("Mon"), which `day_clock` leads with."""
        if due >= day_start:
            return "today"
        label = day_clock(due)
        parts = [p for p in label.split(" ") if p]
        return parts[0] if parts else label

    # ---- Calm rules ----------------------------------------------------------------------------------

    @staticmethod
    def is_junk(title: str) -> bool:
        """Titles that aren't a thing to do: empty, punctuation, or a placeholder like "nothing" that a
        reminder or a parsed text sometimes holds. Not a rule for mail subjects or texts from someone:
        "Yes" or "?" is a real reply (BriefNeed.is_placeholder)."""
        trimmed = _trim_blank_punctuation(title).lower()
        # One Latin letter is a stray keystroke; one CJK character can be a word.
        if not any(_is_letter(c) for c in trimmed):
            return True
        ascii_only = all(ord(c) < 128 for c in trimmed)
        if not (len(trimmed.replace("\r\n", "\n")) >= 2 or not ascii_only):
            return True
        return trimmed in JUNK_TITLES

    @staticmethod
    def badge_count(needs: list[DayNeedInput], end_of_day: float) -> int:
        """The badge: "Needs you" items due today or already past due. Calendar events aren't due, and
        undated items wait in the Brief."""
        return sum(1 for n in needs if n.source != "calendar" and not DayTimeline.is_junk(n.title)
                   and n.due is not None and n.due <= end_of_day)

    @staticmethod
    def plain_warning(warning: str) -> str | None:
        """A planner warning in plain words, or None for one the timeline already says by how it draws the
        block."""
        w = _strip(warning, _is_space)
        if not w or w.startswith("Tentative") or w.startswith("Suggested time"):
            return None
        if w.startswith("Calendar is not current"):
            return "Harbor is still reading your calendar, so I'm waiting before placing tasks."
        if w.startswith("Older calendar events have unknown end times"):
            return "A few earlier events have no end time, so these times are rough."
        if w.startswith("Some fixed events have no end time"):
            return "Some events have no end time, so I'm waiting before placing tasks."
        if w.startswith("All-day calendar events may reserve this day"):
            return "An all-day event looks like time away, so I haven't placed your tasks."
        if w.startswith("Reminders are not current"):
            return "Reminders haven't synced, so a deadline could be missing."
        if w.startswith("Pinned time is in the past"):
            return "This time has passed. Move it or mark it done."
        # A suggested or flexible block keeps the time it was given; when that passes unstarted it stays
        # there, marked, instead of sliding to "now" on every refresh.
        if w.startswith("Missed: this suggested time"):
            return "Missed. This time passed. Move it or dismiss it."
        if w.startswith("Missed:"):
            return "Missed. This time passed. Move it or mark it done."
        if w.startswith("Pinned outside working hours"):
            return "Outside your working hours."
        if w.startswith("Pinned block ends after its deadline"):
            return "Ends after it's due."
        if w.startswith("Pinned on a day with an all-day event"):
            return "There's an all-day event today. Check you're free."
        if w.startswith("Fixed event has no end time"):
            return "No end time on your calendar."
        if w.startswith("Continues from the previous day"):
            return "Started yesterday."
        if w.startswith("Overlaps "):
            return "Overlaps " + w[len("Overlaps "):] + "."
        return w

    @staticmethod
    def after_hours_line(start: int, end: int, locale: str = FIXED_LOCALE) -> str:
        """"It's after your working hours (9 AM-6 PM)."."""
        def label(minute: int) -> str:
            hour, rest = _quotient(minute, 60), _remainder(minute, 60)
            if uses_24_hour(locale):
                return f"{_remainder(hour, 24):02d}:{rest:02d}"
            shown = 12 if _remainder(hour, 12) == 0 else _remainder(hour, 12)
            return (str(shown) if rest == 0 else f"{shown}:{rest:02d}") + (" AM" if _remainder(hour, 24) < 12 else " PM")
        return f"It's after your working hours ({label(start)}–{label(end)}), so nothing new is placed today."

    @staticmethod
    def plain_reason(reason: str) -> str:
        """Why a task couldn't be placed, in plain words."""
        if reason.startswith("All-day event needs"):
            return "an all-day event looks like time away"
        if reason.startswith("It's after your working hours"):
            return "it's after your working hours"
        if reason.startswith("Waiting for a current calendar"):
            return "waiting until Harbor can read your calendar"
        if reason.startswith("Needs "):
            gap = reason.find("is ")
            if gap >= 0:
                parts = [p for p in reason[gap + 3:].split(" ") if p]
                largest = parts[0] if parts else ""
                # Short, and the number and its unit never part: the row's reason was cut right at the
                # number ("...stretch is 6...").
                return "no gap long enough" + (f" (the longest is {largest} min)" if largest else "")
        return reason

    # ---- Words ---------------------------------------------------------------------------------------

    @staticmethod
    def count(n: int) -> str:
        words = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
        return words[n] if 0 <= n < len(words) else str(n)

    @staticmethod
    def _list(titles: list[str]) -> str:
        if len(titles) == 0:
            return ""
        if len(titles) == 1:
            return titles[0]
        if len(titles) == 2:
            return titles[0] + " and " + titles[1]
        return titles[0] + f" and {len(titles) - 1} more"

    @staticmethod
    def blurb(timeline: DayTimeline, needs: list[DayNeedInput], is_today: bool, end_of_day: float,
              clock: Callable[[float], str], day_start: float | None = None,
              calendar: DayCalendarState = DayCalendarState.READ, due: DayDueState = DayDueState.READ) -> str:
        """The Day tab's blurb, at most two short sentences and a tail: what's up today and why the day is
        laid out the way it is."""
        T = DayTimeline
        # What's already over doesn't shape the rest of the day.
        items = [i for i in timeline.items if not i.past]
        start = day_start if day_start is not None else end_of_day - 86400
        open_needs = [n for n in needs
                      if n.source != "calendar" and not T.is_junk(n.title) and n.due is not None and n.due <= end_of_day]
        # What's due today leads; a backlog from earlier days is counted, never called "the main thing".
        due_today = [n for n in open_needs if (n.due or 0) >= start]
        backlog = len(open_needs) - len(due_today)
        suggestions = [i for i in items if i.style == DayStyle.SUGGESTED]
        usual = [i for i in items if i.style == DayStyle.USUAL]
        # Counted from the list the agenda draws: what happens at a time (calendar events, plan and study
        # blocks, plans caught in texts, to-dos at their time), and apart from it what is due by a time
        # (reminders, school work, to-dos due by then).
        events = [i for i in items if T.is_on_the_clock(i)]
        due_count = sum(1 for i in items if T.is_due_by(i))
        when_today = "today" if is_today else "that day"
        line = calendar.summary_line
        if line is not None:
            # Not "nothing is planned", "nothing else" or "clear after": Harbor hasn't read the calendar.
            # Only what it did read is counted: what's due, and the overdue backlog.
            first = line
            if due_count > 0:
                first += f" {capitalized_first(T.things(due_count))} due {when_today}."
            if backlog > 0:
                first += f" {capitalized_first(T.count(backlog))} overdue reminder{'' if backlog == 1 else 's'} to look at."
            return first
        if due_today:
            main = due_today[0]
            for_main = sum(1 for i in suggestions if i.evidence_id == main.id)
            first = f"{main.summary_label} is the main thing {when_today}."
            if for_main > 0:
                first += f" I've given it {T.count(for_main)} block{'' if for_main == 1 else 's'}"
                if usual:
                    first += (", around when you're usually away." if usual[0].kind == "behavior_away"
                              else ", around when you're usually busy.")
                else:
                    first += "."
            elif suggestions:
                first += f" I've suggested time for {T._list([i.label for i in suggestions])}."
        elif backlog > 0:
            first = f"{capitalized_first(T.count(backlog))} overdue reminder{'' if backlog == 1 else 's'} to look at"
            if not events and due_count == 0:
                first += "."
            elif due_count == 0:
                first += f", and {T.things(len(events))} on the clock."
            else:
                first += ", " + T.clock_and_due(len(events), due_count, is_today) + "."
        elif not due.is_read:
            # What's due isn't known yet (reminders still coming in, or not read): only the calendar is
            # spoken for, never "nothing is due" or "nothing planned".
            if suggestions:
                first = (f"I've suggested {T.count(len(suggestions))} block{'' if len(suggestions) == 1 else 's'}"
                         " around your calendar.")
            elif not events and due_count == 0:
                first = "Nothing on the calendar for the rest of today." if is_today else "Nothing on the calendar that day."
            elif due_count == 0:
                first = f"{capitalized_first(T.things(len(events)))} on the clock{' for the rest of today' if is_today else ''}."
            else:
                first = capitalized_first(T.clock_and_due(len(events), due_count, is_today)) + "."
            if due.summary_line is not None:
                first += " " + due.summary_line
            return first
        elif suggestions:
            first = (f"Nothing is due. I've suggested {T.count(len(suggestions))} "
                     f"block{'' if len(suggestions) == 1 else 's'} around your calendar.")
        else:
            if not events and due_count == 0:
                first = "Nothing is planned for the rest of today." if is_today else "Nothing is planned that day."
            elif due_count == 0:
                first = (f"{capitalized_first(T.things(len(events)))} on the clock"
                         f"{' for the rest of today' if is_today else ''}, nothing else planned.")
            else:
                first = capitalized_first(T.clock_and_due(len(events), due_count, is_today)) + "."
        # "Clear after" only once what's due is known too.
        if due.is_read and items:
            last = max(i.end for i in items)
            if last < end_of_day - 2 * HOUR:
                first += " Clear after " + clock(last) + "."
        if due.summary_line is not None:
            first += " " + due.summary_line
        return first

    @staticmethod
    def is_on_the_clock(item: DayItem) -> bool:
        """On the agenda at a time of its own: a calendar event, a plan or study block, a plan caught in
        texts, a to-do that happens at its time."""
        if item.style in (DayStyle.CALENDAR, DayStyle.TASK, DayStyle.CAUGHT):
            return True
        if item.style == DayStyle.TODO:
            return item.due is None
        return False

    @staticmethod
    def is_due_by(item: DayItem) -> bool:
        """On the agenda as due by a time, still ahead: a reminder, school work, a to-do due by then.
        Overdue rows are the backlog, counted apart."""
        return item.style == DayStyle.NEEDS_YOU or (item.style == DayStyle.TODO and item.due is not None)

    @staticmethod
    def things(n: int) -> str:
        """"one thing", "four things"."""
        return f"{DayTimeline.count(n)} thing{'' if n == 1 else 's'}"

    @staticmethod
    def clock_and_due(events: int, due: int, is_today: bool) -> str:
        """"four things on the clock and two due today", "two things due today"."""
        when = "today" if is_today else "that day"
        if events == 0:
            return f"{DayTimeline.things(due)} due {when}, nothing on the clock"
        return f"{DayTimeline.things(events)} on the clock and {DayTimeline.count(due)} due {when}"

    # ---- Brief ---------------------------------------------------------------------------------------

    @staticmethod
    def lede(weekday: str, is_today: bool, load: Verdict | None, due_today: list[str], overdue: list[str],
             next: NextTitle | None, others_need_you: bool = False, opening_override: str | None = None,
             due_reference: str | None = None, unread: list[str] | None = None,
             unchecked_mail: UncheckedMail | None = None) -> str:
        """The Brief's one sentence, from the day itself. The default opening shares the CAL verdict. A
        current-day caller can supply a time-aware opening and due reference without rewriting its factual
        clauses or empty state. `others_need_you`: the Needs you line under it lists something (a person's
        email or text, a plan task), so the lede never says nothing does."""
        T = DayTimeline
        unread = unread or []
        unchecked_mail = unchecked_mail if unchecked_mail is not None else UncheckedMail()
        parts: list[str] = []
        due = [t for t in due_today if not T.is_junk(t)]
        late = [t for t in overdue if not T.is_junk(t)]
        if due:
            parts.append(T._list(due) + (" is due " if len(due) == 1 else " are due ")
                         + (due_reference if due_reference is not None else ("today" if is_today else "that day")))
        if late:
            parts.append(late[0] + " is still open" if len(late) == 1
                         else f"{T.count(len(late))} overdue reminders are still open")
        # Without a current calendar there's no verdict to give.
        opening = (opening_override if opening_override is not None
                   else (load.article + " " + weekday + "." if load is not None else f"It's {weekday}."))
        if not parts:
            if next is not None:
                return opening + f" Next up: {next.title} at {next.time}."
            if others_need_you:
                return opening
            # An all-clear only from sources Harbor has read.
            if unread:
                return opening + " " + SourceAccess.cant_see(unread, unchecked_mail)
            return opening + (" Nothing needs you right now." if is_today else " Nothing needs you that day.")
        return opening + " " + capitalized_first(", and ".join(parts)) + "."

    @staticmethod
    def needs_you(items: list[NeedsYouInput], more: int, clock: Callable[[float], str]) -> str | None:
        """The Brief's line under the lede: today's work that needs the user, as the service picked it
        (daily_workspace.needs_you, from the same attention items the Day tab's Needs you reads). "Needs
        you today: Pay rent (overdue), PA 2 (due 11:59 PM), a text from Mom and 2 more." None when nothing
        is listed: the lede already says so, and an empty header says nothing."""
        shown = [i for i in items if not DayTimeline.is_junk(i.text)]
        if not shown:
            return None
        phrases = []
        for item in shown:
            if item.kind == "overdue":
                phrases.append(item.text + " (overdue)")
            elif item.kind == "due":
                if item.due is None:
                    phrases.append(item.text)
                else:
                    phrases.append(item.text + (" (due today)" if item.all_day else f" (due {clock(item.due)})"))
            else:
                phrases.append(item.text)
        if more > 0:
            phrases.append(f"{more} more")
        joined = phrases[0] if len(phrases) == 1 else ", ".join(phrases[:-1]) + " and " + phrases[-1]
        return "Needs you today: " + joined + "."

    @staticmethod
    def needs_you_list(items: list[NeedsYouInput], more: int, clock: Callable[[float], str]) -> NeedsYouList | None:
        """Keeps the service-picked items separate for the Brief's one-item-per-row presentation. Missing
        due times stay undated; the label says only "DUE"."""
        shown = [(index, item) for index, item in enumerate(items) if not DayTimeline.is_junk(item.text)]
        if not shown:
            return None
        rows = []
        for index, item in shown:
            due = item.due if item.due is not None and math.isfinite(item.due) else None
            if item.kind == "overdue":
                label: str | None = "OVERDUE"
            elif item.kind == "due":
                if due is not None:
                    label = "DUE TODAY" if item.all_day else "DUE " + clock(due)
                else:
                    label = "DUE"
            elif item.kind == "alert":
                label = "ALERT"
            elif item.kind == "plan":
                label = "PLAN"
            elif item.kind == "mail":
                label = "MAIL"
            elif item.kind == "text":
                label = "TEXT"
            elif item.kind == "chat":
                label = "CHAT"
            else:
                label = None
            rows.append(NeedsYouRow(id=item.id if item.id is not None else f"needs-you-{index}", label=label,
                                    text=item.text, overdue=item.kind in ("overdue", "alert"),
                                    fingerprint=item.fingerprint, can_complete=item.can_complete,
                                    open_url=item.url))
        return NeedsYouList(rows=rows, more=max(0, more))

    @staticmethod
    def brief_source(source: str) -> BriefSource:
        if source in ("calendar", "manual"):
            return BriefSource.CALENDAR
        if source in ("email", "mail"):
            return BriefSource.MAIL
        if source == "messages":
            return BriefSource.MESSAGES
        return BriefSource.REMINDERS

    @staticmethod
    def brief_lines(*, calendar: DayLoad | None, mail: BriefSection | None, texts: BriefSection | None,
                    soon: Soon, calendar_unsynced: bool = False, calendar_access: SourceAccess | None = None,
                    calendar_read: bool = False, texts_need_access: bool = False,
                    mail_access: SourceAccess | None = None, texts_access: SourceAccess | None = None,
                    mail_overview: str | None = None, texts_overview: str | None = None,
                    school: str = "") -> list[BriefLine]:
        """Always four rows, CAL, MAIL, TEXTS and SOON, so the Brief keeps its shape, and SCHOOL after CAL
        when school work is due today or tomorrow. A source Harbor can't read yet shows a dim row saying so
        instead of disappearing. CAL without a day's load: "Nothing on your calendar" only when the
        calendar was read (`calendar_read`, or its access says ready); while it is still coming in, after a
        read that timed out, or when nothing says either way, a dim "not checked yet" line, never an empty
        calendar."""
        from .brief_summary import BriefMail, BriefTexts

        T = DayTimeline
        lines: list[BriefLine] = []
        if calendar is not None:
            lines.append(BriefLine("CAL", calendar.summary, calendar.next or "", BriefSource.CALENDAR))
        else:
            unread = calendar_access if calendar_access is not None and not calendar_access.readable else None
            read = (not calendar_unsynced and unread is None
                    and (calendar_read or (calendar_access is not None and calendar_access.readable)))
            if unread is not None:
                text = unread.headline
            elif calendar_unsynced:
                text = "Reading your calendar…"
            elif read:
                text = "Nothing on your calendar"
            else:
                text = "Calendar hasn't been checked yet"
            lines.append(BriefLine("CAL", text, "", BriefSource.CALENDAR, muted=not read))
        # School work due today or tomorrow (StudyDaySummary.line), only when there is some: Study is
        # optional, so the row never says "nothing due".
        school = _trim_blank(school)
        if school:
            lines.append(BriefLine("SCHOOL", school, "", BriefSource.REMINDERS))
        # No coverage entry means the workspace couldn't be read: unknown, not off.
        if mail is not None and mail.ready and mail_overview is not None:
            # What the inbox is about, and how many emails need you.
            lines.append(BriefLine("MAIL", BriefMail.row(mail_overview, mail.needing), "", BriefSource.MAIL))
        elif mail is not None and mail.ready:
            # An older service sends no overview: what the top email is about.
            shown = BriefMail.shown(mail.needing)
            promos = BriefMail.bulk_count(mail.needing)
            hidden = BriefMail.private_count(mail.needing)
            if shown:
                text = shown[0].row_line
            elif hidden > 0:
                text = f"{hidden} private email{'' if hidden == 1 else 's'} not shown"
            else:
                text = "Nothing needs a reply"
            # Say when more mail or promos were left out, so a hidden email is never silent.
            if len(shown) > 1:
                trailing = f"+{len(shown) - 1} more"
            elif promos > 0:
                trailing = f"+{promos} promo{'' if promos == 1 else 's'}"
            else:
                trailing = ""
            lines.append(BriefLine("MAIL", text, trailing, BriefSource.MAIL))
        else:
            why = (mail_access.headline if mail_access is not None and not mail_access.readable
                   else "Mail hasn't been checked yet")
            lines.append(BriefLine("MAIL", why, "", BriefSource.MAIL, muted=True))
        if texts_need_access:
            # Not "haven't been checked yet": Harbor can't read them until the person connects them.
            lines.append(BriefLine("TEXTS", "Texts need an account connected in Harbor's Settings", "", BriefSource.MESSAGES))
        elif texts is not None and texts.ready and texts_overview is not None:
            # What texts are about and how many people are waiting, never what they wrote.
            lines.append(BriefLine("TEXTS", BriefTexts.row_overview(texts_overview, BriefTexts.waiting(texts.needing)),
                                   "", BriefSource.MESSAGES))
        elif texts is not None and texts.ready:
            # Who is waiting on you, never what they wrote.
            lines.append(BriefLine("TEXTS", BriefTexts.row(BriefTexts.waiting(texts.needing)), "", BriefSource.MESSAGES))
        else:
            why = (texts_access.headline if texts_access is not None and not texts_access.readable
                   else "Messages haven't been checked yet")
            lines.append(BriefLine("TEXTS", why, "", BriefSource.MESSAGES, muted=True))
        if isinstance(soon, SoonItem) and not T.is_junk(soon.title):
            lines.append(BriefLine("SOON", soon.title, soon.when, T.brief_source(soon.source)))
        elif isinstance(soon, (SoonItem, SoonNothing)):
            lines.append(BriefLine("SOON", "Nothing in the next week", "", BriefSource.REMINDERS))
        else:
            lines.append(BriefLine("SOON", "The week ahead hasn't loaded yet", "", BriefSource.REMINDERS, muted=True))
        return lines

    @staticmethod
    def removal_ids(item: DayItem) -> list[str]:
        """What Remove and Keep send for a suggested block: every item a grouped review covers, or the one
        item it came from. Nothing for any other block."""
        if item.style != DayStyle.SUGGESTED:
            return []
        members = [m.evidence_id for m in item.members]
        if members:
            return members
        return [item.evidence_id] if item.evidence_id is not None else []

    @staticmethod
    def removed_notice(item: DayItem) -> str:
        """The Undo bar's words after Remove. A grouped review says how many items went, in the kind its
        title names ("Review 3 messages"), since Undo brings them all back together."""
        if len(item.members) <= 1:
            return f"Removed “{item.title}” from your day"
        words = _split_whitespace(item.title.lower())
        noun = "items"
        if len(words) >= 3 and words[0] == "review" and _swift_int(words[1]) is not None \
                and words[2] in ("emails", "messages", "notes"):
            noun = words[2]
        return f"Removed {len(item.members)} {noun} from your day"

    @staticmethod
    def bring_back_label(blocks: int) -> str | None:
        """The menu entry that brings back today's removed suggestions, or None when there are none. It
        names only today's, which is all it restores. It counts removed blocks, so a grouped review of five
        emails is one."""
        if blocks < 1:
            return None
        if blocks == 1:
            return "Bring back today's removed suggestion"
        return f"Bring back today's {blocks} removed suggestions"

    @staticmethod
    def undo_failed_notice(still_showing: bool) -> str:
        """What a failed Undo says. Its bar comes back only while it is still the newest Remove's; an
        older one points at Bring back instead."""
        if still_showing:
            return "Couldn't undo that just now. Try Undo again."
        return "Couldn't undo the earlier Remove. Bring it back from ⋯ below."

    @staticmethod
    def planned_title(title: str, review: bool) -> str:
        """The task Plan time makes from a need: "Review: ..." for mail and texts."""
        return "Review: " + title if review else title

    @staticmethod
    def plan_origin(due: float | None, now: float) -> float | None:
        """When a task made from a reminder first mattered: the reminder's due time once it has passed. A
        reminder due two weeks ago makes a task two weeks old on its first day, so the morning
        carry-forward leaves it behind instead of carrying it as new. None for one not yet due or
        undated."""
        if due is None or not math.isfinite(due) or not due > 0 or not due <= now:
            return None
        return due

    @staticmethod
    def action_failure(need_failure: str | None, todo_error: str | None, cancel_failure: str | None) -> str | None:
        """The one red line under a Day row whose own button didn't go through: Done on a reminder (Needs
        you; a failed one also takes Done away), Done or Plan time on a to-do, or Cancel's Delete. The
        first with something to say, in that order; None when nothing failed."""
        for text in (need_failure, todo_error, cancel_failure):
            if text:
                return text
        return None

    @staticmethod
    def already_planned(title: str, tasks: list[PlannedTask]) -> bool:
        """Whether the day already has an active task for this need (its title, or "Review: " and its
        title), so a second Plan time can't add a duplicate."""
        def key(s: str) -> str:
            return " ".join(_split_whitespace(s)).lower()
        wanted = {key(title), key(DayTimeline.planned_title(title, True))}
        return any(t.active and key(t.title) in wanted for t in tasks)

    @staticmethod
    def mail_needing_you(subjects: list[str]) -> list[str]:
        """Mail worth the MAIL row's count: no placeholders, newsletters or promos."""
        return [s for s in subjects if not DayTimeline.is_junk(s) and not DayTimeline.is_bulk_mail(s)]

    @staticmethod
    def is_bulk_mail(subject: str) -> bool:
        """An unmistakable newsletter, promotion or subscription notice, by its subject. Deliberately
        narrow: "Last chance to submit your form" or "Webinar slides" from a person must still count, so
        only phrases a person wouldn't write are here."""
        s = subject.lower()
        return any(p in s for p in BULK_MAIL_PHRASES) or _PERCENT_OFF.search(s) is not None


# The nested Swift types are reachable from the namespace too.
DayTimeline.BriefTask = BriefTask
DayTimeline.BriefLine = BriefLine
DayTimeline.BriefSource = BriefSource
DayTimeline.Soon = Soon
DayTimeline.NextButton = NextButton

# BriefSection names BriefNeed; brief_summary imports this module, so the name arrives last.
try:
    from .brief_summary import BriefNeed  # noqa: E402,F401
except ImportError:
    pass
