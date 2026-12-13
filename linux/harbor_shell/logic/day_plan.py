"""The Day's plan as the service sends it, and what the Brief and Day keep of it.

Port of the pure types in app/Sources/HarborApp/TodayView.swift (TodayTask through TodayHoursDraft),
the workspace types TodayPlan carries (DailyWorkspaceView.swift) and the "Caught for you" records
(CaughtForYou.swift). The model that reads the plan is in day_model.py.

The service's JSON is read as the app's decoder reads it: only the day and zone a plan is for are
required, a row that doesn't decode is dropped, and a part this build can't read is left out, so one new
or changed field never blanks the Brief and Day. A field the app declares without a leniency (a task's
title, a block's start) is required, and a row without it is one of those dropped rows.

Times are epoch seconds (float); zones are IANA names.
"""
from __future__ import annotations

import json
import math
import os
import re
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone as dt_timezone
from functools import lru_cache
from typing import Any, Callable, ClassVar, NamedTuple, Optional
from zoneinfo import ZoneInfo

from .day_sources import HarborClock, SourceAccess, UncheckedMail
from .day_study import (DecodeError, SchoolReview, SchoolSlides, StudyBlock, StudyDaySummary)
from .day_types import DayCalendarState, DayNeedInput, DayTitle
from .proactive_models import ProactiveState


# ---- reading JSON the way Swift's Decodable does ----------------------------------------------------

def _missing(key: str) -> DecodeError:
    error = DecodeError(f"no value for {key}")
    error.code = 4865  # type: ignore[attr-defined]  # Cocoa's "value not found"
    return error


def _mismatch(key: str) -> DecodeError:
    error = DecodeError(f"{key} is not what was expected")
    error.code = 4864  # type: ignore[attr-defined]  # Cocoa's "read corrupt"
    return error


def decode_error_code(error: Exception) -> int:
    return getattr(error, "code", 4864)


def _object(value: Any) -> dict:
    if not isinstance(value, dict):
        raise _mismatch("object")
    return value


def _is_str(v: Any) -> bool:
    return isinstance(v, str)


def _is_double(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and (not isinstance(v, float) or math.isfinite(v))


def _is_int(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return -2**63 <= v < 2**63
    return isinstance(v, float) and math.isfinite(v) and v == int(v) and -2**63 <= v < 2**63


def _is_bool(v: Any) -> bool:
    return isinstance(v, bool)


def _as_double(v: Any) -> float:
    return float(v)


def _as_int(v: Any) -> int:
    return int(v)


# (check, convert) per Swift type
_STR = (_is_str, lambda v: v)
_DOUBLE = (_is_double, _as_double)
_INT = (_is_int, _as_int)
_BOOL = (_is_bool, lambda v: v)


def need(o: dict, key: str, kind: tuple) -> Any:
    """`decode(T.self, forKey:)`: the key must be there, not null, and of the type."""
    if key not in o or o[key] is None:
        raise _missing(key)
    if not kind[0](o[key]):
        raise _mismatch(key)
    return kind[1](o[key])


def opt(o: dict, key: str, kind: tuple) -> Any:
    """`decodeIfPresent`: missing or null is None; a value of the wrong type is an error."""
    if key not in o or o[key] is None:
        return None
    if not kind[0](o[key]):
        raise _mismatch(key)
    return kind[1](o[key])


def lenient(o: dict, key: str, kind: tuple) -> Any:
    """`(try? decodeIfPresent(...)) ?? nil`: the value, or None when missing, null or the wrong type."""
    v = o.get(key)
    if v is None or not kind[0](v):
        return None
    return kind[1](v)


def lenient_with(o: dict, key: str, make: Callable[[Any], Any]) -> Any:
    """`c.lenient(key, T.self)` for a type with its own decoder."""
    v = o.get(key)
    if v is None:
        return None
    try:
        return make(v)
    except DecodeError:
        return None


def need_list(o: dict, key: str, kind: tuple) -> list:
    """`decode([T].self)`: every element must decode."""
    if key not in o or o[key] is None:
        raise _missing(key)
    v = o[key]
    if not isinstance(v, list) or not all(kind[0](x) for x in v):
        raise _mismatch(key)
    return [kind[1](x) for x in v]


def opt_with(o: dict, key: str, make: Callable[[Any], Any]) -> Any:
    """`decodeIfPresent` of a type with its own decoder: errors in it are errors here."""
    if key not in o or o[key] is None:
        return None
    return make(o[key])


def lossy(value: Any, make: Callable[[Any], Any]) -> Optional[list]:
    """`LossyList<T>`: the rows that decode; None when the value is not an array."""
    if not isinstance(value, list):
        return None
    out = []
    for row in value:
        try:
            out.append(make(row))
        except DecodeError:
            pass
    return out


def lossy_field(o: dict, key: str, make: Callable[[Any], Any]) -> list:
    """`c.lenient(key, LossyList<T>.self)?.items ?? []`."""
    return lossy(o.get(key), make) or []


def _string_row(v: Any) -> str:
    if not isinstance(v, str):
        raise _mismatch("string")
    return v


def _swift_int(text: str) -> Optional[int]:
    """Swift's Int("..."): an optional sign and ASCII digits, nothing else."""
    return int(text) if re.fullmatch(r"[+-]?[0-9]+", text) else None


def _swift_rem(a: int, b: int) -> int:
    """Swift's % keeps the sign of the dividend."""
    return int(math.fmod(a, b))


# ---- zones and civil days ---------------------------------------------------------------------------

@lru_cache(maxsize=64)
def zone_of(name: str) -> Optional[ZoneInfo]:
    """The zone, or None for a name that isn't one."""
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def _zone(name: str) -> ZoneInfo:
    return zone_of(name) or ZoneInfo("UTC")


def day_string(ts: float, zone: str) -> str:
    """"yyyy-MM-dd" of the instant in the zone."""
    moment = datetime.fromtimestamp(math.floor(ts), _zone(zone))
    return f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"


def _civil_date(day: str) -> Optional[date]:
    """The date a "yyyy-MM-dd" names, with Calendar's leniency: month 13 is next January, day 0 is the
    last day before."""
    parts = [n for n in (_swift_int(p) for p in day.split("-") if p) if n is not None]
    if len(parts) != 3:
        return None
    year, month, number = parts
    try:
        return date(year + (month - 1) // 12, (month - 1) % 12 + 1, 1) + timedelta(days=number - 1)
    except (ValueError, OverflowError):
        return None


def _start_of_civil_day(d: date, zone: ZoneInfo) -> float:
    """The first instant of the date in the zone (after a midnight that a clock change skipped)."""
    naive = datetime(d.year, d.month, d.day)
    early = naive.replace(tzinfo=zone, fold=0).timestamp()
    late = naive.replace(tzinfo=zone, fold=1).timestamp()
    real = [t for t in (early, late) if datetime.fromtimestamp(t, zone).replace(tzinfo=None) == naive]
    return min(real) if real else early


class DateInterval(NamedTuple):
    start: float
    end: float


def picker_date(day: str, zone: str, fallback: float = 0.0) -> float:
    """Noon of the civil day, which a date picker holds so no zone moves it to another date."""
    d = _civil_date(day)
    if d is None:
        return fallback
    return datetime.combine(d, dtime(12), tzinfo=_zone(zone)).timestamp()


def day_interval_of(day: str, zone: str) -> Optional[DateInterval]:
    """Midnight to midnight of the civil day: 23 or 25 hours on a clock-change day."""
    d = _civil_date(day)
    if d is None:
        return None
    tz = _zone(zone)
    return DateInterval(_start_of_civil_day(d, tz), _start_of_civil_day(d + timedelta(days=1), tz))


def default_deadline(day: str, zone: str) -> Optional[float]:
    """The end of the civil day: the next midnight in the zone."""
    interval = day_interval_of(day, zone)
    return interval.end if interval else None


# ---- the plan's rows --------------------------------------------------------------------------------

@dataclass(frozen=True)
class TodayTask:
    id: str
    title: str
    day: str
    timezone: Optional[str]
    kind: str
    duration_minutes: int
    priority: int
    due_ts: Optional[float]
    pinned_start: Optional[float]
    status: str
    revision: int
    # The day this task was first planned for, when the evening check-in or the morning carry-forward
    # moved it here (service/assistant/checkin.py).
    carried_from: Optional[str]

    @classmethod
    def from_value(cls, value: Any) -> TodayTask:
        o = _object(value)
        return cls(id=need(o, "id", _STR), title=need(o, "title", _STR), day=need(o, "day", _STR),
                   timezone=opt(o, "timezone", _STR), kind=need(o, "kind", _STR),
                   duration_minutes=need(o, "duration_minutes", _INT), priority=need(o, "priority", _INT),
                   due_ts=opt(o, "due_ts", _DOUBLE), pinned_start=opt(o, "pinned_start", _DOUBLE),
                   status=need(o, "status", _STR), revision=need(o, "revision", _INT),
                   carried_from=opt(o, "carried_from", _STR))

    @property
    def editing_time_zone(self) -> str:
        """The zone the task's times are edited in: its own, else UTC; GMT for a name that isn't a zone."""
        name = self.timezone if self.timezone is not None else "UTC"
        return name if zone_of(name) is not None else "GMT"

    def initial_deadline(self, fallback: float) -> float:
        if self.due_ts is not None:
            return self.due_ts
        found = default_deadline(self.day, self.editing_time_zone)
        return found if found is not None else fallback

    def edit_fields(self, title: str, kind: str, priority: int, minutes: int, due: Optional[float],
                    pin: Optional[float]) -> dict[str, Any]:
        # Metadata edits preserve the task's original date/timezone contract.
        return {"title": title, "kind": kind, "priority": priority, "duration_minutes": minutes,
                "due_ts": due, "pinned_start": pin}


@dataclass(frozen=True)
class TodayBlockMember:
    """One email, message or note a grouped review suggestion covers."""
    title: str
    evidence_id: str
    sender: Optional[str]

    @classmethod
    def from_value(cls, value: Any) -> TodayBlockMember:
        o = _object(value)
        return cls(title=need(o, "title", _STR), evidence_id=need(o, "evidence_id", _STR),
                   sender=opt(o, "sender", _STR))


@dataclass(frozen=True, kw_only=True)
class TodayBlock:
    id: str
    title: str
    # The title tidied for display (absent from an older service). `title` stays raw for matching.
    # The app's decoder never reads it, so it is always None, as there.
    display_title: Optional[str] = None
    start: float
    end: Optional[float]
    kind: str
    task_id: Optional[str]
    warnings: list[str]
    pattern_id: Optional[str]
    # For a suggestion: the daily-workspace item it was made from.
    evidence_id: Optional[str]
    # For a grouped review suggestion ("Review 3 emails"): the items it covers.
    members: Optional[list[TodayBlockMember]]
    # For a calendar block: which synced occurrence it is and what the Day timeline's Cancel and Move
    # need. All absent from an older service, which then offers neither.
    source_id: Optional[str]
    all_day: Optional[bool]
    invitee_count: Optional[int]
    organizer_is_user: Optional[bool]
    calendar_writable: Optional[bool]
    cancel_blocked: Optional[str]
    move_blocked: Optional[str]
    # For a study block (service/study/day_hook.py): the slides that cover what it is for, and
    # "Lectures 7 and 8 cover it."; empty and None from an older service and for every other block.
    slides: list[SchoolSlides] = field(default_factory=list)
    covers_text: Optional[str] = None
    # For a study block: whether the service booked it on the calendar, and the event it made. `added`
    # is None from a service without that flow, which then offers no "Add to calendar".
    added: Optional[bool] = None
    event_source_id: Optional[str] = None
    # A time Harbor held for the person on its own ("Let Harbor act for me"): it stays on the Day plan
    # in Harbor and is never written to the calendar.
    harbor_hold: Optional[bool] = None

    @classmethod
    def from_value(cls, value: Any) -> TodayBlock:
        """The fields it always had decode as before; a study block's slides and covers line are
        lenient, so an odd one never drops the block."""
        o = _object(value)
        return cls(
            id=need(o, "id", _STR), title=need(o, "title", _STR), display_title=None,
            start=need(o, "start", _DOUBLE), end=opt(o, "end", _DOUBLE), kind=need(o, "kind", _STR),
            task_id=opt(o, "task_id", _STR), warnings=need_list(o, "warnings", _STR),
            pattern_id=opt(o, "pattern_id", _STR), evidence_id=opt(o, "evidence_id", _STR),
            members=opt_with(o, "members", _members), source_id=opt(o, "source_id", _STR),
            all_day=opt(o, "all_day", _BOOL), invitee_count=opt(o, "invitee_count", _INT),
            organizer_is_user=opt(o, "organizer_is_user", _BOOL),
            calendar_writable=opt(o, "calendar_writable", _BOOL), cancel_blocked=opt(o, "cancel_blocked", _STR),
            move_blocked=opt(o, "move_blocked", _STR), slides=school_slides(o.get("slides")),
            covers_text=lenient(o, "covers_text", _STR), added=lenient(o, "added", _BOOL),
            event_source_id=lenient(o, "event_source_id", _STR), harbor_hold=lenient(o, "harbor_hold", _BOOL))

    @property
    def evidence_label(self) -> str:
        if self.kind == "calendar":
            return "Calendar"
        if self.kind == "manual":
            return "Fixed Harbor event"
        if self.kind == "behavior":
            return "Tentative busy period · behavioral evidence"
        if self.kind == "behavior_away":
            return "Computer inactivity · availability unknown"
        if self.kind == "suggestion":
            return "Source-backed suggestion · estimated duration"
        return f"{_capitalized(self.kind)} · estimated duration"

    @property
    def inference_ignore_help(self) -> str:
        return ("Ignore this possible time away for the selected day" if self.kind == "behavior_away"
                else "Ignore this tentative busy period for the selected day")

    @property
    def calendar_add_facts(self) -> StudyBlock:
        """The facts "Add to calendar" decides by."""
        return StudyBlock(id=self.id, kind=self.kind, start=self.start, added=self.added,
                          event_source_id=self.event_source_id)


def _members(value: Any) -> list[TodayBlockMember]:
    if not isinstance(value, list):
        raise _mismatch("members")
    return [TodayBlockMember.from_value(v) for v in value]


def school_slides(value: Any) -> list[SchoolSlides]:
    """A study row's slides, leniently: an odd value is no slides."""
    return lossy(value, SchoolSlides.from_value) or []


def _capitalized(text: str) -> str:
    """Swift's String.capitalized: each word's first letter up, the rest down."""
    out, start = [], True
    for ch in text:
        out.append(ch.upper() if start else ch.lower())
        start = not (ch.isalnum() or ch in "'’")
    return "".join(out)


@dataclass(frozen=True)
class TodayDeadline:
    id: str
    title: str
    due_ts: float
    source: str
    all_day: Optional[bool]
    due_date: Optional[str]
    # For a school deadline (source "study"): the slides that cover it, its "Lectures 7 and 8 cover
    # it.", and a short review of those slides. All absent from an older service, which then shows
    # the deadline as before.
    slides: list[SchoolSlides] = field(default_factory=list)
    covers_text: Optional[str] = None
    review: Optional[SchoolReview] = None

    @classmethod
    def from_value(cls, value: Any) -> TodayDeadline:
        """The fields it always had decode as before; the school ones are lenient, so an odd one never
        drops the deadline."""
        o = _object(value)
        return cls(id=need(o, "id", _STR), title=need(o, "title", _STR), due_ts=need(o, "due_ts", _DOUBLE),
                   source=need(o, "source", _STR), all_day=opt(o, "all_day", _BOOL),
                   due_date=opt(o, "due_date", _STR), slides=school_slides(o.get("slides")),
                   covers_text=lenient(o, "covers_text", _STR),
                   review=lenient_with(o, "review", SchoolReview.from_value))


@dataclass(frozen=True)
class TodayUnscheduled:
    task_id: str
    title: str
    reason: str

    @property
    def id(self) -> str:
        return self.task_id

    @classmethod
    def from_value(cls, value: Any) -> TodayUnscheduled:
        o = _object(value)
        return cls(task_id=need(o, "task_id", _STR), title=need(o, "title", _STR), reason=need(o, "reason", _STR))


@dataclass(frozen=True)
class TodayPreferences:
    start_minute: int
    end_minute: int
    not_before: Optional[float]
    # The person chose to plan this day although an all-day event reads like time away.
    plan_all_day: Optional[bool] = None

    @classmethod
    def from_value(cls, value: Any) -> TodayPreferences:
        o = _object(value)
        return cls(start_minute=need(o, "start_minute", _INT), end_minute=need(o, "end_minute", _INT),
                   not_before=opt(o, "not_before", _DOUBLE), plan_all_day=opt(o, "plan_all_day", _BOOL))


@dataclass(frozen=True)
class TodaySource:
    ready: bool
    last_sync: Optional[float]
    reason: str
    # "ready", "syncing" or "unavailable" (service/assistant/today.py with_access).
    state: Optional[str] = None
    # What the person must grant, e.g. "calendar_access"; absent when unknown.
    blocked: Optional[str] = None

    @classmethod
    def from_value(cls, value: Any) -> TodaySource:
        o = _object(value)
        return cls(ready=need(o, "ready", _BOOL), last_sync=opt(o, "last_sync", _DOUBLE),
                   reason=need(o, "reason", _STR), state=opt(o, "state", _STR), blocked=opt(o, "blocked", _STR))


# ---- the daily workspace ----------------------------------------------------------------------------

@dataclass(frozen=True, kw_only=True)
class DailyAttentionItem:
    id: str
    source: str
    # As the person wrote it. Matching uses this, never the display fields.
    title: str
    # The title tidied for display, and as it reads in Day's summary sentence. Absent from an older
    # service: the raw title shows.
    display_title: Optional[str] = None
    summary_title: Optional[str] = None
    reason: str
    quote: str
    due_ts: Optional[float]
    all_day: Optional[bool]
    due_date: Optional[str]
    priority: int
    reference: str
    suggested_minutes: int
    needs_review: bool
    task_kind: Optional[str]
    ownership: Optional[str]
    # Email and Messages only: who it's from, whether that looks like a person, when it came, and
    # whether you've texted that conversation since.
    sender: Optional[str]
    person: Optional[bool]
    received_ts: Optional[float]
    replied: Optional[bool]
    # "google_tasks" for a Google task (source "reminders"); absent otherwise and from an older service.
    backend: Optional[str]

    @classmethod
    def from_value(cls, value: Any) -> DailyAttentionItem:
        o = _object(value)
        return cls(id=need(o, "id", _STR), source=need(o, "source", _STR), title=need(o, "title", _STR),
                   display_title=opt(o, "display_title", _STR), summary_title=opt(o, "summary_title", _STR),
                   reason=need(o, "reason", _STR), quote=need(o, "quote", _STR),
                   due_ts=opt(o, "due_ts", _DOUBLE), all_day=opt(o, "all_day", _BOOL),
                   due_date=opt(o, "due_date", _STR), priority=need(o, "priority", _INT),
                   reference=need(o, "reference", _STR), suggested_minutes=need(o, "suggested_minutes", _INT),
                   needs_review=need(o, "needs_review", _BOOL), task_kind=opt(o, "task_kind", _STR),
                   ownership=opt(o, "ownership", _STR), sender=opt(o, "sender", _STR),
                   person=opt(o, "person", _BOOL), received_ts=opt(o, "received_ts", _DOUBLE),
                   replied=opt(o, "replied", _BOOL), backend=opt(o, "backend", _STR))


@dataclass(frozen=True)
class DailySourceCoverage:
    source: str
    ready: bool
    detail: str
    inspected: int
    omitted: int
    # What the user must grant before this source can be read: "full_disk_access", "calendar_access",
    # "reminders_access", "mail_automation", ...
    blocked: Optional[str] = None
    # "syncing" or "unavailable" for a source that isn't ready.
    state: Optional[str] = None
    # The service's one sentence about a source that isn't ready.
    reason: Optional[str] = None

    @property
    def id(self) -> str:
        return self.source

    @classmethod
    def from_value(cls, value: Any) -> DailySourceCoverage:
        o = _object(value)
        return cls(source=need(o, "source", _STR), ready=need(o, "ready", _BOOL), detail=need(o, "detail", _STR),
                   inspected=need(o, "inspected", _INT), omitted=need(o, "omitted", _INT),
                   blocked=opt(o, "blocked", _STR), state=opt(o, "state", _STR), reason=opt(o, "reason", _STR))

    @property
    def access(self) -> SourceAccess:
        """Whether Harbor could read it, and what fixes it when it couldn't."""
        return SourceAccess.make(self.source, self.ready, self.state, self.blocked, self.reason)


@dataclass(frozen=True)
class DailyProposal:
    blocks: list[TodayBlock]
    unscheduled: list[TodayUnscheduled]
    warnings: list[str]

    @classmethod
    def from_value(cls, value: Any) -> DailyProposal:
        """Rows that don't decode are dropped rather than failing the plan."""
        o = _object(value)
        blocks = lossy(o.get("blocks"), TodayBlock.from_value)
        if blocks is None:
            raise _missing("blocks") if o.get("blocks") is None else _mismatch("blocks")
        return cls(blocks=blocks, unscheduled=lossy_field(o, "unscheduled", TodayUnscheduled.from_value),
                   warnings=lossy_field(o, "warnings", _string_row))


@dataclass(frozen=True)
class DailyOverview:
    text: str
    # "model" for a gist, "summary" for the sentence built without one.
    source: str

    @classmethod
    def from_value(cls, value: Any) -> DailyOverview:
        o = _object(value)
        return cls(text=need(o, "text", _STR), source=need(o, "source", _STR))


@dataclass(frozen=True)
class DailyNeedsYouItem:
    id: str
    kind: str
    text: str
    due_ts: Optional[float]
    all_day: Optional[bool]
    # What Clear sends back (daily_workspace.needs_you_fingerprint).
    fingerprint: Optional[str] = None
    # A dated reminder Mark done can complete.
    can_complete: Optional[bool] = None
    # A chat app's link that opens the chat (kind "chat"; daily_workspace._chat_needs).
    url: Optional[str] = None

    @classmethod
    def from_value(cls, value: Any) -> DailyNeedsYouItem:
        o = _object(value)
        return cls(id=need(o, "id", _STR), kind=need(o, "kind", _STR), text=need(o, "text", _STR),
                   due_ts=opt(o, "due_ts", _DOUBLE), all_day=opt(o, "all_day", _BOOL),
                   fingerprint=opt(o, "fingerprint", _STR), can_complete=opt(o, "can_complete", _BOOL),
                   url=opt(o, "url", _STR))


@dataclass(frozen=True)
class DailyNeedsYou:
    items: list[DailyNeedsYouItem]
    more: int

    @classmethod
    def from_value(cls, value: Any) -> DailyNeedsYou:
        """An item of a kind or shape this build doesn't know is dropped, not the line."""
        o = _object(value)
        return cls(items=lossy_field(o, "items", DailyNeedsYouItem.from_value), more=lenient(o, "more", _INT) or 0)


@dataclass(frozen=True)
class DailyWorkspace:
    attention: list[DailyAttentionItem]
    attention_omitted: int
    source_coverage: list[DailySourceCoverage]
    behavior_detail: str
    proposed_plan: DailyProposal
    explanation: str
    # The Brief's one-line MAIL and TEXTS overviews (service/assistant/mail_gists.py); absent from an
    # older service, or for a source that couldn't be read.
    mail_overview: Optional[DailyOverview] = None
    texts_overview: Optional[DailyOverview] = None
    # The written inbox summary under MAIL: a model's paragraph, or prose built without one.
    mail_summary: Optional[DailyOverview] = None
    # The Brief's "Needs you today" line (daily_workspace.needs_you); absent from an older service.
    needs_you: Optional[DailyNeedsYou] = None
    # What the proactive engine caught up on (service/proactive): cards, to-dos and thread summaries
    # for the Brief, timed to-dos for the Day. Absent from an older service; its decoding never fails
    # the plan.
    proactive: Optional[ProactiveState] = None
    # Today's items kept off the plan by Remove (daily_workspace.assess); empty from an older service.
    removed_suggestions: list[str] = field(default_factory=list)
    # How many removed blocks those ids are (a grouped review is one); the id count from a service
    # that doesn't send it.
    removed_suggestion_blocks: int = 0

    @classmethod
    def from_value(cls, value: Any) -> DailyWorkspace:
        """Only the proposed plan is required (the Day draws from it). Every other part decodes on its
        own: a missing, null or changed field leaves that part out, never the whole workspace."""
        o = _object(value)
        if o.get("proposed_plan") is None:
            raise _missing("proposed_plan")
        proposed = DailyProposal.from_value(o["proposed_plan"])
        removed = lossy_field(o, "removed_suggestions", _string_row)
        blocks = lenient(o, "removed_suggestion_blocks", _INT)
        return cls(
            attention=lossy_field(o, "attention", DailyAttentionItem.from_value),
            attention_omitted=lenient(o, "attention_omitted", _INT) or 0,
            source_coverage=lossy_field(o, "source_coverage", DailySourceCoverage.from_value),
            behavior_detail=lenient(o, "behavior_detail", _STR) or "", proposed_plan=proposed,
            explanation=lenient(o, "explanation", _STR) or "",
            mail_overview=lenient_with(o, "mail_overview", DailyOverview.from_value),
            texts_overview=lenient_with(o, "texts_overview", DailyOverview.from_value),
            mail_summary=lenient_with(o, "mail_summary", DailyOverview.from_value),
            needs_you=lenient_with(o, "needs_you", DailyNeedsYou.from_value),
            proactive=lenient_with(o, "proactive", ProactiveState.from_value),
            removed_suggestions=removed,
            removed_suggestion_blocks=0 if not removed else min(len(removed), max(1, blocks if blocks is not None else len(removed))))


# ---- the plan ---------------------------------------------------------------------------------------

class MailTile(NamedTuple):
    ready: bool
    access: Optional[SourceAccess]


@dataclass(frozen=True)
class TodayPlan:
    day: str
    timezone: str
    generated_at: float
    trace_id: Optional[str]
    revision: int
    provisional: bool
    warnings: list[str]
    preferences: TodayPreferences
    sources: dict[str, TodaySource]
    tasks: list[TodayTask]
    blocks: list[TodayBlock]
    deadlines: list[TodayDeadline]
    all_day: list[TodayBlock]
    unscheduled: list[TodayUnscheduled]
    workspace: Optional[DailyWorkspace]
    workspace_error: Optional[str]
    # School work due, from the Study tab's store (service/study/day_hook.py); None when the service
    # sent none.
    study: Optional[StudyDaySummary]

    # What the Brief shows when the service's workspace was there but couldn't be read.
    unreadable_workspace: ClassVar[str] = "Some of today's details couldn't be read; your saved day plan is shown."
    # Sources the plan's own health never reports.
    workspace_only: ClassVar[frozenset[str]] = frozenset({"email", "messages"})

    @classmethod
    def from_value(cls, value: Any) -> TodayPlan:
        """Tolerant: only the day and time zone it is for are required. A row that doesn't decode is
        dropped, a missing list is empty, and a workspace this build can't read (a field changed shape)
        is left out with a note, so one new or changed field never blanks the Brief and Day."""
        o = _object(value)
        day = need(o, "day", _STR)
        zone = need(o, "timezone", _STR)
        sources: dict[str, TodaySource] = {}
        if isinstance(o.get("sources"), dict):
            for key, row in o["sources"].items():
                try:
                    sources[key] = TodaySource.from_value(row)
                except DecodeError:
                    pass
        workspace = lenient_with(o, "workspace", DailyWorkspace.from_value)
        present = "workspace" in o and o["workspace"] is not None
        workspace_error = lenient(o, "workspace_error", _STR)
        if workspace_error is None and present and workspace is None:
            workspace_error = cls.unreadable_workspace
        preferences = lenient_with(o, "preferences", TodayPreferences.from_value) \
            or TodayPreferences(start_minute=540, end_minute=1080, not_before=None)
        return cls(
            day=day, timezone=zone, generated_at=lenient(o, "generated_at", _DOUBLE) or 0.0,
            trace_id=lenient(o, "trace_id", _STR), revision=lenient(o, "revision", _INT) or 0,
            provisional=lenient(o, "provisional", _BOOL) or False,
            warnings=lossy_field(o, "warnings", _string_row), preferences=preferences, sources=sources,
            tasks=lossy_field(o, "tasks", TodayTask.from_value), blocks=lossy_field(o, "blocks", TodayBlock.from_value),
            deadlines=lossy_field(o, "deadlines", TodayDeadline.from_value),
            all_day=lossy_field(o, "all_day", TodayBlock.from_value),
            unscheduled=lossy_field(o, "unscheduled", TodayUnscheduled.from_value),
            workspace=workspace, workspace_error=workspace_error,
            study=lenient_with(o, "study", StudyDaySummary.from_value))

    @classmethod
    def decode(cls, json_text: str) -> TodayPlan:
        """A plan reply's text; DecodeError when it isn't one."""
        try:
            value = json.loads(json_text, parse_constant=_refuse_constant)
        except (ValueError, TypeError, RecursionError) as error:
            raise _mismatch("json") from error
        return cls.from_value(value)

    @property
    def display_blocks(self) -> list[TodayBlock]:
        if self.workspace is None:
            return self.blocks
        planned = self.workspace.proposed_plan.blocks
        # Study blocks ride on the plan's own list; keep them beside the workspace's.
        ids = {b.id for b in planned}
        return planned + [b for b in self.blocks if b.kind == "study" and b.id not in ids]

    @property
    def display_unscheduled(self) -> list[TodayUnscheduled]:
        return self.workspace.proposed_plan.unscheduled if self.workspace is not None else self.unscheduled

    @property
    def display_warnings(self) -> list[str]:
        return self.workspace.proposed_plan.warnings if self.workspace is not None else self.warnings

    def access(self, source: str) -> Optional[SourceAccess]:
        """Whether Harbor could read a source and what fixes it when it couldn't: calendar and reminders
        from the plan's own source health, the rest from the workspace's coverage. Mail and texts are
        known only through the workspace, so without one (it failed to build or to decode) they count as
        unread: the Brief never gives an all-clear for them. None when the service said nothing about
        any other source."""
        health = self.sources.get(source)
        if health is not None:
            return SourceAccess.make(source, health.ready, health.state, health.blocked, health.reason)
        row = next((r for r in (self.workspace.source_coverage if self.workspace else []) if r.source == source), None)
        if row is not None:
            # Mail by the one rule the proactive section uses too (SourceAccess.mail), so the top
            # line, the tile and it agree.
            if source == "email":
                return SourceAccess.mail(row.access, self.mail_read_by, self.unchecked_mail)
            return row.access
        if source in self.workspace_only:
            return SourceAccess.make(source, False, "unavailable")
        return None

    @property
    def mail_tile(self) -> Optional[MailTile]:
        """The mail tile's state, from the same rule as access("email"): when a connected Google account
        read the mail, the tile reads as ready with no mail-app access problem, as the top line says.
        None when the workspace says nothing about mail. `ready` means there is read mail to show; with
        an account unchecked the access is not readable, and the tile names it over what was read."""
        row = next((r for r in (self.workspace.source_coverage if self.workspace else []) if r.source == "email"), None)
        if row is None:
            return None
        return MailTile(ready=row.ready or bool(self.mail_read_by), access=self.access("email"))

    @property
    def mail_read_by(self) -> list[str]:
        """Google accounts whose mail Harbor read, and ones it couldn't check."""
        proactive = self.workspace.proactive if self.workspace else None
        return proactive.mail_read_by if proactive is not None else []

    @property
    def mail_unread_by(self) -> list[str]:
        proactive = self.workspace.proactive if self.workspace else None
        return proactive.mail_unread_by if proactive is not None else []

    @property
    def unchecked_mail(self) -> UncheckedMail:
        proactive = self.workspace.proactive if self.workspace else None
        return proactive.unchecked_mail if proactive is not None else UncheckedMail()

    @property
    def unread_sources(self) -> list[str]:
        """The sources behind the Brief Harbor couldn't read, in reading order."""
        out = []
        for source in ("calendar", "reminders", "email", "messages"):
            found = self.access(source)
            if found is not None and not found.readable:
                out.append(source)
        return out

    @property
    def calendar_state(self) -> DayCalendarState:
        """What the Day may say about the calendar, by the Brief's `calendarKnown` rule: read once the
        service says so, or when calendar events (or a real all-day item) are on the plan anyway."""
        from .day_timeline import DayTimeline
        shown = any(b.kind in ("calendar", "manual") and not DayTimeline.is_placeholder_event(b.title)
                    for b in self.display_blocks) or any(not DayTimeline.is_placeholder_event(b.title) for b in self.all_day)
        calendar = self.sources.get("calendar")
        return DayCalendarState.of(calendar.ready if calendar else None, shown, self.access("calendar"))

    @property
    def day_needs(self) -> list[DayNeedInput]:
        """The workspace's "Needs you" items, for the timeline and the badge."""
        return [DayNeedInput(id=a.id, title=a.title, source=a.source, due=a.due_ts, all_day=a.all_day is True,
                             shown=DayTitle.clean(a.display_title), summary=DayTitle.clean(a.summary_title))
                for a in (self.workspace.attention if self.workspace else [])]

    @property
    def study_needs(self) -> list[DayNeedInput]:
        """School work due that day (deadlines from service/study/day_hook.py), for the agenda only:
        "Due 11:59 PM". Not counted in the badge."""
        return [DayNeedInput(id=d.id, title=d.title, source="study", due=d.due_ts, all_day=d.all_day is True)
                for d in self.deadlines if d.source == "study"]


def _refuse_constant(name: str) -> None:
    raise ValueError(name)


def decode_today_plan(json: str) -> TodayPlan:
    """TodayPlan decoded from a reply's text (the vector harness's entry)."""
    return TodayPlan.decode(json)


# ---- what is kept of a day --------------------------------------------------------------------------

class TimedText(NamedTuple):
    text: str
    at: float


@dataclass(frozen=True)
class StoredBrief:
    """A composed Daily Summary the service kept (`/assistant/daily_summary/latest`), read again after a
    relaunch, when the live event and Refresh are gone."""
    text: str
    composed_at: float
    # The day it was asked for, "yyyy-MM-dd".
    day: str

    @staticmethod
    def parse(obj: dict[str, Any], day: str) -> Optional[StoredBrief]:
        text = obj.get("text")
        at = obj.get("composed_at")
        # A JSON number (a Swift NSNumber, which a boolean also is), finite and after 1970.
        if not isinstance(text, str) or not _swift_trim(text) or not isinstance(at, (int, float)):
            return None
        at = float(at)
        if not math.isfinite(at) or at <= 0:
            return None
        return StoredBrief(text=text, composed_at=at, day=day)

    @staticmethod
    def newest(live: Optional[TimedText], stored: Optional[StoredBrief],
               same_day: Callable[[float], bool]) -> Optional[TimedText]:
        """The newer of the brief this launch received and the stored one, among those from `day` (per
        `same_day`); None when neither is."""
        candidates = [c for c in (live, TimedText(stored.text, stored.composed_at) if stored else None)
                      if c is not None and same_day(c.at)]
        best: Optional[TimedText] = None
        for c in candidates:
            if best is None or best.at < c.at:
                best = c
        return best

    @staticmethod
    def shown_is_live(shown: Optional[TimedText], live: Optional[TimedText]) -> bool:
        """Whether the brief on screen is the one this launch received, so "Ask about this" may continue
        its saved chat. When the Brief shows the stored brief instead (newer, or the only one from
        today), the live one is a different brief, and continuing it would answer about the wrong one."""
        if shown is None or live is None:
            return False
        return shown.text == live.text and shown.at == live.at


def _swift_trim(text: str) -> str:
    from .day_types import trimmed
    return trimmed(text)


class DayRefreshPace:
    """How often the app refreshes the day in the background. The service builds the whole snapshot for
    every read, so it is read every 30 s only while someone can see it or is at the keyboard: the Day is
    open, or there was input in the last ten minutes. Otherwise every five minutes, which still keeps
    the collapsed bar's badge honest. Opening the Day reads at once (TodayModel.refresh_soon).

    Seconds since the last key press or mouse event come from the shell (the desktop session's idle
    time); only that number is read, here, to pick a pace."""
    active: ClassVar[float] = 30.0
    away: ClassVar[float] = 300.0
    # Seconds without a key press or mouse event after which the person counts as away.
    away_after: ClassVar[float] = 600.0
    # The fewest seconds between the starts of two reads when `refresh_soon` cuts the wait short, so a
    # burst of changes is one read, not many.
    wake_floor: ClassVar[float] = 10.0

    @staticmethod
    def interval(notch_open: bool, seconds_since_input: float) -> float:
        return DayRefreshPace.active if notch_open or seconds_since_input < DayRefreshPace.away_after else DayRefreshPace.away


class DayPlanDiskCache:
    """The last good plan for today, kept on disk in Harbor's home so the Day's first open after a launch
    shows the day at once (faded, inert) while the service starts and the fresh read comes in. One file,
    today's plan only, owner-only permissions; Start over removes it with the rest of Harbor's home
    (service/harbor_reset.py). A plan for another day or zone is never shown.

    The folder is Harbor's home as the caller made it (mode 0700); it is never created here."""
    # Larger replies are not kept: decoding one at launch would cost more than it saves.
    max_bytes: ClassVar[int] = 4 << 20
    file_name: ClassVar[str] = "day-plan-cache.json"
    # Why the last write kept nothing; None after one that kept the plan.
    _last_failure: ClassVar[Optional[str]] = None

    def __init__(self, folder: str | os.PathLike[str], keep: Callable[[], bool]) -> None:
        """While `keep()` is anything but True nothing is written: the page's `not ended(ctx)`, so a plan
        that arrives after a reset never goes back into the erased home. No default: every caller says."""
        self.folder, self._keep = os.fspath(folder), keep

    @property
    def url(self) -> str:
        return os.path.join(self.folder, self.file_name)

    @staticmethod
    def app(keep: Callable[[], bool], environ: Optional[dict[str, str]] = None) -> DayPlanDiskCache:
        """Harbor's home (HARBOR_HOME, else ~/.moe), as the service and the ledgers use it."""
        env = os.environ if environ is None else environ
        home = env.get("HARBOR_HOME") or os.path.join(os.path.expanduser("~"), ".moe")
        return DayPlanDiskCache(home, keep)

    def load(self, day: str, zone: str) -> Optional[TodayPlan]:
        """The kept plan when it is for `day` in `zone`; None otherwise, or when it is missing, too
        large or unreadable."""
        try:
            size = os.stat(self.url).st_size
            if size <= 0 or size > self.max_bytes:
                return None
            with open(self.url, "rb") as handle:
                data = handle.read()
            plan = TodayPlan.decode(data.decode("utf-8"))
        except (OSError, ValueError, DecodeError):
            return None
        return plan if plan.day == day and plan.timezone == zone else None

    def save(self, data: bytes | str) -> None:
        """Keeps `data` (a plan reply that decoded) in place of the last one. Never creates Harbor's
        home; a failed write keeps nothing and says why (`last_failure_reason`). Written to a private
        temporary file and renamed over the last one, so a reader sees one whole plan or the other."""
        if not _may_write(self._keep):
            return self._failed("not kept: Harbor was reset")
        raw = data.encode("utf-8") if isinstance(data, str) else data
        if len(raw) > self.max_bytes:
            return self._failed(f"not kept: a {len(raw)}-byte reply is over {self.max_bytes} bytes")
        if not os.path.isdir(self.folder):
            return self._failed(f"not kept: its folder {os.path.basename(self.folder)} is missing")
        temporary = os.path.join(self.folder, "." + self.file_name + ".tmp")
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        except OSError as error:
            return self._failed(f"not kept: cannot create {os.path.basename(temporary)} ({os.strerror(error.errno or 0)})")
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(raw)
            while view:
                view = view[os.write(fd, view):]
        except OSError as error:
            os.close(fd)
            self._remove(temporary)
            return self._failed(f"not kept: cannot create {os.path.basename(temporary)} ({os.strerror(error.errno or 0)})")
        os.close(fd)
        try:
            os.rename(temporary, self.url)
        except OSError as error:
            self._remove(temporary)
            return self._failed(f"not kept: rename to {self.file_name} failed ({os.strerror(error.errno or 0)})")
        DayPlanDiskCache._last_failure = None

    @staticmethod
    def _remove(path: str) -> None:
        try:
            os.remove(path)
        except OSError:
            pass

    @staticmethod
    def _failed(reason: str) -> None:
        DayPlanDiskCache._last_failure = reason

    @staticmethod
    def last_failure_reason() -> Optional[str]:
        return DayPlanDiskCache._last_failure

    def flush(self) -> None:
        """Writes happen at once here, so there is nothing to wait for."""


class TodayPlanFingerprint:
    """What a plan reply says, without the fields the service changes on every read (when it was built
    and the read's trace id), so a read that brings nothing new is known as such and not published
    again."""

    @staticmethod
    def of(data: str | bytes) -> Optional[str]:
        """The reply's text in a fixed form (sorted keys), or None when it isn't a JSON object."""
        try:
            text = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else data
            reply = json.loads(text, parse_constant=_refuse_constant)
        except (ValueError, TypeError, RecursionError):
            return None
        return TodayPlanFingerprint.of_reply(reply)

    @staticmethod
    def of_reply(reply: Any) -> Optional[str]:
        """The same from a reply already read as JSON."""
        if not isinstance(reply, dict):
            return None
        reply = dict(reply)
        reply.pop("generated_at", None)
        reply.pop("trace_id", None)
        workspace = reply.get("workspace")
        if isinstance(workspace, dict):
            workspace = dict(workspace)
            workspace.pop("generated_at", None)
            proposed = workspace.get("proposed_plan")
            if isinstance(proposed, dict):
                proposed = dict(proposed)
                proposed.pop("generated_at", None)
                workspace["proposed_plan"] = proposed
            reply["workspace"] = workspace
        return _sorted_json(reply)


def _sorted_json(value: Any) -> str:
    """JSON with sorted keys, the way Foundation writes it (slashes escaped, no spaces, a whole number
    without a fraction)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value == int(value) and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("/", "\\/")
    if isinstance(value, list):
        return "[" + ",".join(_sorted_json(v) for v in value) + "]"
    return "{" + ",".join(_sorted_json(k) + ":" + _sorted_json(value[k]) for k in sorted(value)) + "}"


@dataclass(frozen=True)
class TodayPresentation:
    day: str
    picker_day: str
    timezone: str
    follows_today: bool
    loading: bool
    block_titles: list[str]


@dataclass
class TodayDeadlineDraft:
    enabled: bool = False
    date: float = field(default_factory=_time.time)
    uses_default: bool = False
    is_initialized: bool = False

    def set_enabled(self, enabled: bool, day: str, zone: str) -> None:
        self.enabled = enabled
        if not enabled or self.is_initialized:
            return
        self.reset_to_default(day, zone)

    def reset_to_default(self, day: str, zone: str) -> bool:
        found = default_deadline(day, zone)
        if found is None:
            return False
        self.date = found
        self.uses_default = True
        self.is_initialized = True
        return True

    def select_date(self, date: float) -> None:
        self.date = date
        self.uses_default = False
        self.is_initialized = True

    def rebase_default(self, day: str, zone: str) -> None:
        if not (self.is_initialized and self.uses_default):
            return
        found = default_deadline(day, zone)
        if found is None:
            return
        self.date = found

    @property
    def selected_date(self) -> Optional[float]:
        return self.date if self.enabled else None


@dataclass
class TodayHoursDraft:
    """The window's working-hours pickers, in minutes after midnight, so a plan of 8:30 to 5:30 is shown
    and replanned as it is. They follow the plan's hours until the person picks a time; copying the plan
    in is never their change, so a later plan (Plan tonight) still shows."""
    start: int = 540
    end: int = 1080
    # The person picked a time since the hours were last reset.
    edited: bool = False

    def follow(self, start: int, end: int) -> None:
        """The plan's hours, unless the person has picked a time."""
        if self.edited:
            return
        self.start = start
        self.end = end

    def set_start(self, minute: int) -> None:
        self.start = minute
        self.edited = True

    def set_end(self, minute: int) -> None:
        self.end = minute
        self.edited = True

    def reset(self) -> None:
        """The plan's hours win again: another day shown, the clock moved, or a Replan sent."""
        self.edited = False

    @staticmethod
    def start_options(including: int) -> list[int]:
        """Every half hour, as About you offers, plus the plan's own minute between them, so the time
        shown is never rounded. The start runs to 11:30 PM; the end runs from 12:30 AM to midnight."""
        return TodayHoursDraft._options(0, 1410, including)

    @staticmethod
    def end_options(including: int) -> list[int]:
        return TodayHoursDraft._options(30, 1440, including)

    @staticmethod
    def _options(first: int, last: int, including: int) -> list[int]:
        times = list(range(first, last + 1, 30))
        if 0 <= including <= 1440 and including not in times:
            times.append(including)
            times.sort()
        return times


def working_hour_label(hour: int, locale: str) -> str:
    display = 12 if _swift_rem(hour, 12) == 0 else _swift_rem(hour, 12)
    if HarborClock.uses_24_hour(locale):
        label = f"{_swift_rem(hour, 24):02d}:00"
    else:
        label = f"{display}:00 {'AM' if _swift_rem(hour, 24) < 12 else 'PM'}"
    return label + (" (next day)" if hour == 24 else "")


def working_minute_label(minute: int, locale: str) -> str:
    """A working-hours picker's time to the minute: "8:30 AM" (or "08:30"), midnight at the end as the
    next day's."""
    hour = int(minute / 60)
    rest = f"{_swift_rem(minute, 60):02d}"
    display = 12 if _swift_rem(hour, 12) == 0 else _swift_rem(hour, 12)
    if HarborClock.uses_24_hour(locale):
        label = f"{_swift_rem(hour, 24):02d}:{rest}"
    else:
        label = f"{display}:{rest} {'AM' if _swift_rem(hour, 24) < 12 else 'PM'}"
    return label + (" (next day)" if minute == 1440 else "")


def retry_delay(failures: int) -> float:
    """Seconds before the next quiet retry after `failures` failed reads in a row."""
    return float(min(15, 1 << min(max(failures - 1, 0), 4)))


def running_late_time(now: float, delay_minutes: int, day_end: float) -> float:
    """When "running late" lets the planner start again: the delay from now, held to the day's end,
    which the service accepts. Past it, no slot is left."""
    return min(now + float(delay_minutes * 60), day_end)


# ---- "Caught for you" -------------------------------------------------------------------------------

@dataclass(frozen=True)
class CaptureEffect:
    status: str
    error: Optional[str]

    @classmethod
    def from_value(cls, value: Any) -> CaptureEffect:
        o = _object(value)
        return cls(status=need(o, "status", _STR), error=opt(o, "error", _STR))


@dataclass(frozen=True)
class AttentionRecord:
    """What the attention runner (service/assistant/attention_runner.py) noticed in your texts. A plan
    stated in a message that is on neither your calendar nor your reminders gets a reminder: in Live
    mode Harbor adds it, in Preview mode ("shadow" in the backend) it only lists what it would have
    added."""
    source_id: str
    state: str
    title: Optional[str]
    due_ts: Optional[float]
    event_ts: Optional[float]
    decided_at: float
    when: Optional[str]
    quote: Optional[str]
    # The backend's view of whether Undo can work (identity recorded, title on file).
    undoable: Optional[bool]
    paired: Optional[bool]
    fingerprint: Optional[str]
    captureable: Optional[bool]
    effects: Optional[dict[str, CaptureEffect]]

    # States worth showing. `already_on_file` means nothing needed doing.
    shown: ClassVar[frozenset[str]] = frozenset({"created", "shadow", "capped", "unknown", "failed", "undone", "partial"})

    @property
    def id(self) -> str:
        return self.source_id

    @classmethod
    def from_value(cls, value: Any) -> AttentionRecord:
        o = _object(value)
        effects = None
        if o.get("effects") is not None:
            raw = o["effects"]
            if not isinstance(raw, dict):
                raise _mismatch("effects")
            effects = {k: CaptureEffect.from_value(v) for k, v in raw.items()}
        return cls(source_id=need(o, "source_id", _STR), state=need(o, "state", _STR),
                   title=opt(o, "title", _STR), due_ts=opt(o, "due_ts", _DOUBLE), event_ts=opt(o, "event_ts", _DOUBLE),
                   decided_at=need(o, "decided_at", _DOUBLE), when=opt(o, "when", _STR),
                   quote=opt(o, "quote", _STR), undoable=opt(o, "undoable", _BOOL), paired=opt(o, "paired", _BOOL),
                   fingerprint=opt(o, "fingerprint", _STR), captureable=opt(o, "captureable", _BOOL), effects=effects)

    @property
    def label(self) -> str:
        if self.paired is True:
            names = {"calendar": "Calendar", "reminder": "Reminder"}
            if self.effects:
                summary = ("Partially added · " if self.state == "partial"
                           else ("Check your calendar and reminders · " if self.state == "unknown" else ""))
                parts = []
                for kind in ("calendar", "reminder"):
                    effect = self.effects.get(kind)
                    if effect is None:
                        continue
                    status = {"succeeded": "added", "already_on_file": "already saved",
                              "unknown": "check it · outcome unknown", "claimed": "check it · outcome unknown",
                              "needs_duration": "needs an end time", "blocked": "blocked"}.get(effect.status, "couldn't add")
                    parts.append(f"{names.get(kind, kind)}: {status}")
                return summary + " · ".join(parts)
            return "Calendar + reminder · preview"
        return {"created": "Added to your reminders", "shadow": "Would add · preview",
                "capped": "Not added · daily limit reached", "unknown": "Outcome unknown · check your reminders",
                "failed": "Couldn't add", "undone": "Removed"}.get(self.state, self.state)


@dataclass(frozen=True)
class AttentionSettings:
    mode: str
    daily_cap: int
    capture_events: Optional[bool]

    @classmethod
    def from_value(cls, value: Any) -> AttentionSettings:
        o = _object(value)
        return cls(mode=need(o, "mode", _STR), daily_cap=need(o, "daily_cap", _INT),
                   capture_events=opt(o, "capture_events", _BOOL))


@dataclass(frozen=True)
class AttentionStatus:
    settings: AttentionSettings
    created_today: int
    recent: list[AttentionRecord]

    @classmethod
    def from_value(cls, value: Any) -> AttentionStatus:
        o = _object(value)
        if o.get("settings") is None:
            raise _missing("settings")
        recent = o.get("recent")
        if recent is None:
            raise _missing("recent")
        if not isinstance(recent, list):
            raise _mismatch("recent")
        return cls(settings=AttentionSettings.from_value(o["settings"]), created_today=need(o, "created_today", _INT),
                   recent=[AttentionRecord.from_value(r) for r in recent])


# ---- what the models share --------------------------------------------------------------------------

class Job:
    """One asynchronous call's handle: `cancel()` is what cancelling the app's task is, `then(fn)` runs
    `fn(result)` when it finishes (at once when it already has)."""

    def __init__(self) -> None:
        self.cancelled = False
        self.finished = False
        self.result: Any = None
        self._callbacks: list[Callable[[Any], None]] = []

    def cancel(self) -> None:
        self.cancelled = True

    def finish(self, result: Any = None) -> None:
        if self.finished:
            return
        self.finished = True
        self.result = result
        callbacks, self._callbacks = self._callbacks, []
        for fn in callbacks:
            fn(result)

    def then(self, fn: Callable[[Any], None]) -> Job:
        if self.finished:
            fn(self.result)
        else:
            self._callbacks.append(fn)
        return self


class Observable:
    """What SwiftUI's ObservableObject is to the app: `on_change(fn)` is called after each set of a
    published value (a set of the same value too, as every set redraws there)."""
    _published: ClassVar[frozenset[str]] = frozenset()

    def __init__(self) -> None:
        object.__setattr__(self, "_listeners", [])

    def on_change(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Registers `fn`; the answer removes it."""
        self._listeners.append(fn)  # type: ignore[attr-defined]

        def remove() -> None:
            if fn in self._listeners:  # type: ignore[attr-defined]
                self._listeners.remove(fn)  # type: ignore[attr-defined]
        return remove

    def _changed(self) -> None:
        for fn in list(self._listeners):  # type: ignore[attr-defined]
            fn()

    def __setattr__(self, name: str, value: Any) -> None:
        object.__setattr__(self, name, value)
        if name in self._published:
            self._did_set(name, value)
            self._changed()

    def _did_set(self, name: str, value: Any) -> None:
        """A published value was set (before the listeners hear of it)."""


class ServiceError(Exception):
    """A request that didn't succeed: `code` is the HTTP status, 0 when nothing answered."""

    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def decoding_message(error: Exception) -> str:
    """What a reply that doesn't decode says (the system's own words in the app)."""
    if decode_error_code(error) == 4865:
        return "The data couldn’t be read because it is missing."
    return "The data couldn’t be read because it isn’t in the correct format."


def service_reply(fallback: str, status: int, data: Any) -> Optional[ServiceError]:
    """None for a 2xx reply; otherwise the service's own `detail`, or `fallback`."""
    if isinstance(status, int) and not isinstance(status, bool) and 200 <= status < 300:
        return None
    detail = data.get("detail") if isinstance(data, dict) else None
    return ServiceError(detail if isinstance(detail, str) else fallback, status if isinstance(status, int) else 0)


class AttentionModel(Observable):
    """The "Caught for you" list and its switches (`/assistant/attention`). `api` has get, post and put,
    each `(path, body, done)` calling `done(status, json)` later; status 0 is no reply. A capture waits up
    to `capture_timeout` seconds, the others `request_timeout`."""
    request_timeout: ClassVar[float] = 15.0
    capture_timeout: ClassVar[float] = 120.0
    fallback: ClassVar[str] = "Harbor's local service didn't answer."
    _published = frozenset({"status", "error", "busy"})

    def __init__(self, api: Any, now: Callable[[], float]) -> None:
        super().__init__()
        self.status: Optional[AttentionStatus] = None
        self.error = ""
        self.busy = False
        self._api = api
        self._now = now
        # Each refresh's ticket. A response to an older request (a poll that left before an Undo or a
        # switch) is dropped instead of overwriting the newer status.
        self._generation = 0

    @property
    def capture_events(self) -> bool:
        return self.status is not None and self.status.settings.capture_events is True

    @property
    def live(self) -> bool:
        return self.status is not None and self.status.settings.mode == "live"

    @property
    def items(self) -> list[AttentionRecord]:
        """The last week's decisions that say something, newest first."""
        floor = self._now() - 7 * 86400
        rows = [r for r in (self.status.recent if self.status else [])
                if r.state in AttentionRecord.shown and r.decided_at >= floor]
        return sorted(rows, key=lambda r: r.decided_at, reverse=True)

    def _send(self, path: str, method: str, body: Optional[dict[str, Any]],
              done: Callable[[Optional[ServiceError], Any], None]) -> None:
        call = getattr(self._api, method.lower())
        call(path, body, lambda status, data: self._answered(status, data, done))

    def _answered(self, status: int, data: Any, done: Callable[[Optional[ServiceError], Any], None]) -> None:
        done(service_reply(self.fallback, status, data), data)

    def refresh(self, keep_error: bool = False, done: Optional[Callable[[Any], None]] = None) -> Job:
        """`keep_error` is for the reload after an action, so a refusal ("that reminder was changed after
        Harbor created it") stays on screen instead of being cleared by the reload."""
        job = Job()
        if done:
            job.then(done)
        self._refresh(keep_error, job, job.finish)
        return job

    def _refresh(self, keep_error: bool, job: Job, end: Callable[[], None]) -> None:
        self._generation += 1
        ticket = self._generation

        def answered(failure: Optional[ServiceError], data: Any) -> None:
            message = failure.message if failure else None
            if failure is None:
                try:
                    status = AttentionStatus.from_value(data)
                except DecodeError as error:
                    message = decoding_message(error)
                else:
                    if ticket != self._generation:
                        return end()
                    self.status = status
                    if not keep_error:
                        self.error = ""
                    return end()
            if ticket != self._generation or job.cancelled:
                return end()
            if not keep_error or not self.error:
                self.error = message or self.fallback
            end()
        self._send("/assistant/attention", "GET", None, answered)

    def _act(self, path: str, method: str, body: dict[str, Any], done: Optional[Callable[[Any], None]]) -> Job:
        """The write every action makes, then the reload that keeps its refusal on screen."""
        job = Job()
        if done:
            job.then(done)
        self.busy = True

        def written(failure: Optional[ServiceError], _data: Any) -> None:
            self.error = failure.message if failure else ""

            def reloaded() -> None:
                self.busy = False
                job.finish()
            self._refresh(True, job, reloaded)
        self._send(path, method, body, written)
        return job

    def set_live(self, live: bool, done: Optional[Callable[[Any], None]] = None) -> Job:
        """Live adds reminders; Preview only lists them. Switching into Live never acts on messages that
        arrived before the switch (the backend re-baselines)."""
        if self.busy:
            return _finished(done)
        return self._act("/assistant/attention/settings", "PUT", {"mode": "live" if live else "shadow"}, done)

    def set_capture_events(self, enabled: bool, done: Optional[Callable[[Any], None]] = None) -> Job:
        if self.busy:
            return _finished(done)
        return self._act("/assistant/attention/settings", "PUT", {"capture_events": enabled}, done)

    def capture(self, record: AttentionRecord, done: Optional[Callable[[Any], None]] = None) -> Job:
        if self.busy or record.captureable is not True or record.fingerprint is None:
            return _finished(done)
        return self._act("/assistant/attention/capture", "POST",
                         {"source_id": record.source_id, "fingerprint": record.fingerprint}, done)

    def undo(self, record: AttentionRecord, done: Optional[Callable[[Any], None]] = None) -> Job:
        """Removes exactly the reminder this record created (the backend refuses anything else)."""
        if self.busy or record.state != "created" or record.undoable is not True:
            return _finished(done)
        return self._act("/assistant/attention/undo", "POST", {"source_id": record.source_id}, done)


def _finished(done: Optional[Callable[[Any], None]] = None, result: Any = None) -> Job:
    job = Job()
    job.finish(result)
    if done:
        done(result)
    return job

def _may_write(keep: Callable[[], bool]) -> bool:
    """Whether `keep()` allows a write. Anything but True, or an error, means no: after a reset that
    can't be told apart, nothing is written (fail closed)."""
    try:
        return keep() is True
    except Exception:  # noqa: BLE001 - an answer that can't be read is "don't write"
        return False
