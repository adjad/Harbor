"""The Day and Brief's plain types: blocks, needs, rows, agenda, and what the Day may say about its sources.

Port of app/Sources/HarborApp/NotchDay.swift (DayStyle through DayDueState) and of Swift's `Calendar`
as far as the Day uses it (DayCalendar). Nothing here writes anywhere; suggestions, learned windows and
caught plans keep the planner's `action_authority: none` and reach the plan only through the person's
Keep, Move or Add in the view.

Times are epoch seconds (float). A struct whose Swift fields put a required one after one with a default
takes keywords only, so every call reads the way the Swift one does.
"""
from __future__ import annotations

import enum
import math
import os
import re
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import ClassVar, NamedTuple
from zoneinfo import ZoneInfo

from .day_sources import SourceAccess, SourceState


# ---- Swift's Calendar and text helpers ---------------------------------------------------------------

@lru_cache(maxsize=64)
def _zone(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def local_zone_name() -> str:
    """The machine's IANA zone: $TZ, else where /etc/localtime points, else UTC."""
    name = os.environ.get("TZ", "").lstrip(":")
    if name:
        try:
            _zone(name)
            return name
        except Exception:
            pass
    try:
        target = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in target:
            guess = target.split("zoneinfo/", 1)[1]
            _zone(guess)
            return guess
    except Exception:
        pass
    return "UTC"


class LocalParts(NamedTuple):
    year: int
    month: int
    day: int
    # Swift's numbering: Sunday is 1.
    weekday: int
    hour: int
    minute: int
    second: int


@dataclass(frozen=True)
class DayCalendar:
    """A Gregorian calendar in one zone, and the weekday its week starts on (Sunday 1 ... Saturday 7)."""
    zone: str
    first_weekday: int = 1

    @property
    def tz(self) -> ZoneInfo:
        return _zone(self.zone)

    def components(self, ts: float) -> LocalParts:
        d = datetime.fromtimestamp(ts, self.tz)
        return LocalParts(d.year, d.month, d.day, (d.weekday() + 1) % 7 + 1, d.hour, d.minute, d.second)

    def date_from(self, year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: float = 0) -> float:
        """The instant of that wall-clock time; one that doesn't exist (a clock change) moves forward."""
        naive = datetime(year, month, day) + timedelta(hours=hour, minutes=minute, seconds=second)
        return naive.replace(tzinfo=self.tz).timestamp()

    def start_of_day(self, ts: float) -> float:
        p = self.components(ts)
        return self.date_from(p.year, p.month, p.day)

    def add_days(self, ts: float, days: int) -> float:
        """The same wall-clock time `days` days on."""
        d = datetime.fromtimestamp(ts, self.tz)
        naive = d.replace(tzinfo=None) + timedelta(days=days)
        return naive.replace(tzinfo=self.tz).timestamp()

    def day_key(self, ts: float) -> str:
        p = self.components(ts)
        return f"{p.year:04d}-{p.month:02d}-{p.day:02d}"


def rounded(x: float) -> int:
    """Swift's .rounded(): halves away from zero."""
    return int(math.copysign(math.floor(abs(x) + 0.5), x)) if x else 0


_WHITESPACE = "\t\n\u000b\u000c\r\u0085"


def trimmed(text: str) -> str:
    """Swift's trimmingCharacters(in: .whitespacesAndNewlines)."""
    def blank(ch: str) -> bool:
        return ch in _WHITESPACE or unicodedata.category(ch).startswith("Z")
    start, end = 0, len(text)
    while start < end and blank(text[start]):
        start += 1
    while end > start and blank(text[end - 1]):
        end -= 1
    return text[start:end]


# ---- Styles and inputs -------------------------------------------------------------------------------

class DayStyle(enum.IntEnum):
    """How sure Harbor is about a block, which is how its agenda row is marked."""
    # On your calendar: solid white.
    CALENDAR = 0
    # One of your own planner tasks: solid gray.
    TASK = 1
    # Suggested by Harbor from your sources: dashed blue, with Keep and Move.
    SUGGESTED = 2
    # Learned "usually busy" or "usually away": dim, with Not today.
    USUAL = 3
    # A plan caught in your texts: amber, with Add and Ignore.
    CAUGHT = 4
    # A reminder due later today: dotted.
    NEEDS_YOU = 5
    # Past due: red, near now.
    OVERDUE = 6
    # A to-do Harbor found in your mail, texts, notes or reminders, at its time.
    TODO = 7

    @property
    def raw_value(self) -> int:
        return int(self)


@dataclass
class DayMember:
    """One item a grouped review suggestion covers: an email, message or note."""
    title: str
    evidence_id: str


@dataclass(kw_only=True)
class DayBlockInput:
    """One planner block, as the view hands it over."""
    id: str
    title: str
    # The service's tidied title, shown instead of `title`; matching stays on `title`.
    shown: str | None = None
    start: float
    end: float | None = None
    kind: str
    task_id: str | None = None
    pattern_id: str | None = None
    evidence_id: str | None = None
    # For a grouped review suggestion ("Review 3 emails"): what it covers.
    members: list[DayMember] = field(default_factory=list)


class DayTitle:
    """A title for display: the service's tidied form when it sent one. Everything that matches (the same
    reminder in two lists, a to-do already planned, an action sent back) keeps using the raw title."""

    @staticmethod
    def clean(text: str | None) -> str | None:
        """A display field as sent: None when missing or blank."""
        t = trimmed(text or "")
        return t if t else None

    @staticmethod
    def pick(*choices: str | None) -> str:
        """The first that says something; the last is the raw title."""
        for choice in choices:
            cleaned = DayTitle.clean(choice)
            if cleaned is not None:
                return cleaned
        return ""


@dataclass
class DayNeedInput:
    """One "Needs you" item from the daily workspace."""
    id: str
    title: str
    source: str
    due: float | None = None
    # A date-only reminder: `due` is that day's last minute, the reminders reader's stand-in, not a time
    # the person chose.
    all_day: bool = False
    # The service's tidied title (`display_title`), shown instead of `title`.
    shown: str | None = None
    # As it reads in Day's summary sentence (`summary_title`).
    summary: str | None = None

    @property
    def label(self) -> str:
        """What a row shows."""
        return DayTitle.pick(self.shown, self.title)

    @property
    def summary_label(self) -> str:
        """What the summary sentence says: the summary form, else the row's."""
        return DayTitle.pick(self.summary, self.shown, self.title)


@dataclass(kw_only=True)
class NeedsYouInput:
    """One item of the Brief's Needs you line, as the service phrased it."""
    # "overdue", "due", "plan", "mail" or "text".
    id: str | None = None
    kind: str
    text: str
    due: float | None = None
    all_day: bool = False
    # What the row said, as the service fingerprinted it; Clear sends it back.
    fingerprint: str | None = None
    # A dated reminder the service can complete (daily_workspace.needs_you).
    can_complete: bool = False
    # A WhatsApp, Slack or Discord link that opens the chat (kind "chat").
    url: str | None = None


class NeedsYouRowAction(enum.Enum):
    """What a Needs you row offers behind its x. Clear only hides the row from Needs you
    (service/assistant/needs_you_api.py); the reminder itself stays. Mark done completes a reminder through
    the verified native path. Later hides the row until tomorrow morning, on this machine only
    (NeedsYouSnooze)."""
    CLEAR = "clear"
    MARK_DONE = "markDone"
    LATER = "later"

    @property
    def raw_value(self) -> str:
        return self.value

    @property
    def title(self) -> str:
        return {NeedsYouRowAction.CLEAR: "Clear", NeedsYouRowAction.MARK_DONE: "Mark done",
                NeedsYouRowAction.LATER: "Later"}[self]

    @property
    def progress(self) -> str:
        """Said while the service works on it."""
        return {NeedsYouRowAction.CLEAR: "Clearing…", NeedsYouRowAction.MARK_DONE: "Marking done…",
                NeedsYouRowAction.LATER: "Hiding till tomorrow…"}[self]

    @property
    def path(self) -> str:
        """The service path under /assistant/needs_you/<id>/. Later never posts."""
        return {NeedsYouRowAction.CLEAR: "clear", NeedsYouRowAction.MARK_DONE: "done",
                NeedsYouRowAction.LATER: ""}[self]

    def accessibility_label(self, text: str) -> str:
        if self is NeedsYouRowAction.CLEAR:
            return f"Clear “{text}” from Needs you"
        if self is NeedsYouRowAction.MARK_DONE:
            return f"Mark “{text}” done in your reminders"
        return f"Hide “{text}” until tomorrow morning"

    def help(self, text: str) -> str:
        if self is NeedsYouRowAction.CLEAR:
            return "Hide this from Needs you. It stays in your reminders, and comes back if it changes."
        if self is NeedsYouRowAction.MARK_DONE:
            return "Complete this reminder"
        return "Later: hide this until tomorrow morning. It comes back by itself."


NEEDS_YOU_ROUTE = "assistant/needs_you"
TODO_ROUTE = "assistant/proactive/todos"
THREAD_ROUTE = "assistant/proactive/threads"

# The same pattern as service/assistant/chat_attention._SAFE_URL, character for character
# (tests/test_platforms.py keeps the two in step).
CHAT_LINK_PATTERN = (r"^(?:https://(?:[a-z0-9-]+\.)*slack\.com/archives/[A-Za-z0-9]+/p\d+(?:\?[\w=&.%-]*)?"
                     r"|https://(?:ptb\.|canary\.)?discord(?:app)?\.com/channels/\d+/\d+/\d+"
                     r"|whatsapp://[\w/?=&%.+@-]+)$")
_CHAT_LINK = re.compile(CHAT_LINK_PATTERN)


@dataclass
class NeedsYouRow:
    """One scannable row in the Brief's structured Needs you section."""
    id: str
    label: str | None
    text: str
    overdue: bool
    fingerprint: str | None = None
    can_complete: bool = False
    # Where its answers go: <route>/<id>/clear|done. The Brief's Needs you rows by default; the proactive
    # Brief's to-dos and threads have their own.
    route: str = NEEDS_YOU_ROUTE
    # What Later keys on when the row's wording isn't stable (`later_tied`); None keys it on
    # `dismissal_key`, like Clear.
    later_key: str | None = None
    # A chat app's link that opens the chat this row is about, as the service sent it.
    open_url: str | None = None

    NEEDS_YOU_ROUTE: ClassVar[str] = NEEDS_YOU_ROUTE
    TODO_ROUTE: ClassVar[str] = TODO_ROUTE
    THREAD_ROUTE: ClassVar[str] = THREAD_ROUTE
    CHAT_LINK_PATTERN: ClassVar[str] = CHAT_LINK_PATTERN

    @property
    def actions(self) -> list[NeedsYouRowAction]:
        """Clear for any row the service identified; Mark done for a reminder too. A row with no service
        id or fingerprint (an older service) offers nothing."""
        if not self.fingerprint or self.id.startswith("needs-you-"):
            return []
        if self.can_complete:
            return [NeedsYouRowAction.CLEAR, NeedsYouRowAction.MARK_DONE]
        return [NeedsYouRowAction.CLEAR]

    def help(self, action: NeedsYouRowAction) -> str:
        """The tooltip for one action on this row: a thread's Clear marks nothing read."""
        if action is NeedsYouRowAction.CLEAR and self.route == THREAD_ROUTE:
            return "Hide this from the Brief. Nothing is marked read; a new message brings it back."
        return action.help(self.text)

    @property
    def dismissal_key(self) -> str:
        """What a Clear hides: this id while it still says the same thing."""
        return self.id + "#" + (self.fingerprint or "")

    @property
    def snooze_key(self) -> str:
        """What a Later hides. A Needs you row's wording is built by rule from its source ("2 texts from
        Mom", a reminder's title), so Later, like Clear, lets it back early once it reads differently."""
        return self.later_key if self.later_key is not None else self.dismissal_key

    def later_tied(self, to: float | None) -> NeedsYouRow:
        """This row with Later tied to its id and its own time (a to-do's due time, a thread's last
        message) to the minute, not to its wording. The proactive Brief's titles are written by the model
        and can be reworded by the next cycle with nothing new; a new message or a moved due time still
        brings the row back early. Clear keeps its own key. A row that answers on the Needs you route (a
        Day reminder) is a Needs you item under its own id and fingerprint, so it keeps the Needs you key:
        one Later hides it in the Top 3 and the to-do list alike."""
        if self.route != NEEDS_YOU_ROUTE:
            return replace(self, later_key=NeedsYouRow.later_key_for(self.route, self.id, to))
        return self

    @staticmethod
    def later_key_for(route: str, id: str, stamp: float | None) -> str:
        minute = ""
        if stamp is not None and math.isfinite(stamp):
            minute = str(math.floor(stamp / 60))
        return "later:" + route + "/" + id + "@" + minute

    @staticmethod
    def safe_chat_link(value: str | None) -> str | None:
        """The chat link to open, only when it is exactly the shape the service sends: a Slack message
        permalink, a Discord message link, or a whatsapp:// link. Anything else opens nothing."""
        raw = trimmed(value or "")
        if not raw or len(raw) > 600 or not _CHAT_LINK.fullmatch(raw):
            return None
        return raw

    @property
    def chat_link(self) -> str | None:
        return NeedsYouRow.safe_chat_link(self.open_url)


@dataclass
class NeedsYouList:
    """The items selected by the service plus its count of additional items."""
    rows: list[NeedsYouRow]
    more: int


@dataclass
class DayTodoInput:
    """One to-do from the proactive engine (`workspace.proactive.todos`), as the Day tab hands it over."""
    id: str
    title: str
    # "mail", "messages", "calendar", "reminders" or "notes".
    source: str
    who: str = ""
    due: float | None = None
    due_label: str = ""
    # The engine's kind; "event", "meeting", "call" and "plan" happen at their time.
    kind: str = ""
    done: bool = False


@dataclass
class DayFitRow:
    """One row of the Day tab's "Still to fit": a task the planner couldn't place, or a to-do with no time
    today."""
    id: str
    title: str
    detail: str
    # A symbol name for where it came from.
    symbol: str
    # Set for a to-do, so the row can check it off or add it to the day.
    todo_id: str | None = None
    # Set for a task the planner couldn't place, so the row can check it off.
    task_id: str | None = None


@dataclass(kw_only=True)
class DayCaughtInput:
    """One "Caught for you" record from the attention runner."""
    id: str
    title: str
    when: float | None = None
    # "shadow" (would add, preview) or "created" (added to your reminders). Others are not drawn.
    state: str


@dataclass(kw_only=True)
class DayItem:
    """A block on the timeline."""
    id: str
    # As the source wrote it: what actions and matching use.
    title: str
    # The service's tidied title, when it sent one.
    shown: str | None = None
    detail: str
    start: float
    end: float
    style: DayStyle
    # What the block came from, for its actions.
    block_id: str | None = None
    task_id: str | None = None
    pattern_id: str | None = None
    need_id: str | None = None
    caught_id: str | None = None
    # For a suggestion: the "Needs you" item it was made from.
    evidence_id: str | None = None
    # "behavior_away" for a learned away window.
    kind: str = ""
    # For a grouped review suggestion: the items one Keep plans together.
    members: list[DayMember] = field(default_factory=list)
    # For a to-do: its id and where it came from ("mail", "messages", ...).
    todo_id: str | None = None
    source: str = ""
    # Over before now, on today: drawn dim, inside the lane's two hours back.
    past: bool = False
    # For a reminder or to-do due by a time: that time, which the agenda lists it at. None for what holds a
    # stretch of time or happens at a time.
    due: float | None = None
    # For a reminder due on a day with no time of its own: `due` is only that day's last minute, so the
    # agenda says "All day" and never that minute.
    all_day: bool = False
    # The block's own times before the lane clipped them to its hours, for the agenda's time column.
    # `ends` is None when the source gave no end.
    begins: float | None = None
    ends: float | None = None

    @property
    def label(self) -> str:
        """What the row, the Next card and the screen reader say."""
        return DayTitle.pick(self.shown, self.title)

    def is_over(self, cancel_active: bool) -> bool:
        """Whether the block is drawn as over: dim, with nothing left to act on. A block that ended keeps
        its controls while a cancel on it is still in its Undo window or being sent: the person tapped
        Cancel while it was still on, and the clock passing its end must not take Undo away mid-window (or
        hide the spinner while the service works). The menu never offers a new Cancel on a past block
        (CheckInCancel.menuEntries), so this only keeps a cancel that began in time."""
        return self.past and not cancel_active


@dataclass
class DayAgendaItem:
    CASE: ClassVar[str] = "item"
    value: DayItem

    @property
    def id(self) -> str:
        return self.value.id


@dataclass
class DayAgendaFree:
    """Time nothing holds, before the next thing that does."""
    CASE: ClassVar[str] = "free"
    start: float
    end: float

    @property
    def id(self) -> str:
        return f"free:{int(self.start)}"


DayAgendaRow = DayAgendaItem | DayAgendaFree


@dataclass
class DayAgenda:
    """The Day tab's calendar as a list (DayTimeline.agenda). A narrow panel has no room for an hour grid:
    overlapping events squeezed side by side lost their titles, so each thing gets a full-width row."""
    # Over before now, on today.
    earlier: list[DayItem]
    # On now and later, or the whole day on another day.
    ahead: list[DayAgendaItem | DayAgendaFree]

    @property
    def things_ahead(self) -> int:
        """How many things (not free stretches) are listed ahead."""
        return sum(1 for row in self.ahead if isinstance(row, DayAgendaItem))

    def first_rows(self, holding: int) -> list[DayAgendaItem | DayAgendaFree]:
        """The first rows of `ahead` holding at most `holding` things. A free stretch is never left last,
        where the thing that ends it would be hidden."""
        rows: list[DayAgendaItem | DayAgendaFree] = []
        things = 0
        for row in self.ahead:
            if isinstance(row, DayAgendaItem):
                if things == holding:
                    break
                things += 1
            rows.append(row)
        if rows and isinstance(rows[-1], DayAgendaFree):
            rows.pop()
        return rows


# ---- What the Day may say about its sources ----------------------------------------------------------

class DayCalendarState(enum.Enum):
    """What the Day may say about the calendar, by the Brief's rule (the Brief's `calendarKnown`): read once
    the service says the calendar is ready, or when its events are on the plan anyway. Not read, Day never
    calls the day empty, free or clear: still syncing it says it is reading; not granted, unavailable or
    unknown (no word from the service) it says it can't read the calendar."""
    READ = "read"
    READING = "reading"
    UNREAD = "unread"

    @staticmethod
    def of(ready: bool | None, events_shown: bool, access: SourceAccess | None) -> DayCalendarState:
        """`ready`: the service's `sources.calendar.ready`, None when it sent none. `events_shown`: a
        calendar event or a real all-day item is on the plan. `access`: `TodayPlan.access("calendar")`,
        None when unknown."""
        if ready is True or events_shown:
            return DayCalendarState.READ
        if access is not None and access.state == SourceState.SYNCING:
            return DayCalendarState.READING
        return DayCalendarState.UNREAD

    @property
    def is_read(self) -> bool:
        return self is DayCalendarState.READ

    @property
    def summary_line(self) -> str | None:
        """The summary's sentence when the calendar isn't read."""
        if self is DayCalendarState.READ:
            return None
        if self is DayCalendarState.READING:
            return "Harbor is still reading your calendar, so this may not be your whole day."
        return "Harbor can't read your calendar yet. Connect a calendar account in Settings."

    @property
    def next_line(self) -> str | None:
        """The Next line's words when the calendar isn't read."""
        if self is DayCalendarState.READ:
            return None
        if self is DayCalendarState.READING:
            return "Reading your calendar…"
        return "Harbor can't read your calendar."


class DayDueState(enum.Enum):
    """Whether the Day knows what is due: reminders were read and the workspace (where "Needs you" comes
    from) was built. Until then the summary speaks for the calendar only and never says "nothing is due" or
    "nothing planned"."""
    READ = "read"
    READING = "reading"
    UNREAD = "unread"

    @staticmethod
    def of(reminders: SourceAccess | None, workspace_read: bool) -> DayDueState:
        """`reminders`: `TodayPlan.access("reminders")`; None (a service that sends no reminders health)
        counts as read, as before. `workspace_read`: the plan carries a workspace."""
        if not workspace_read:
            return DayDueState.UNREAD
        state = reminders.state if reminders is not None else None
        if state == SourceState.SYNCING:
            return DayDueState.READING
        if state == SourceState.UNAVAILABLE:
            return DayDueState.UNREAD
        return DayDueState.READ

    @property
    def is_read(self) -> bool:
        return self is DayDueState.READ

    @property
    def summary_line(self) -> str | None:
        """Said after the calendar's part while reminders are still coming in. An unread source has its
        own row saying why, so nothing more is added."""
        return "Harbor is still reading your reminders." if self is DayDueState.READING else None
