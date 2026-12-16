"""The Day tab's week row: the week route's reply, the seven day cards, and each card's load.

Port of DayWeekReply, DayWeekCard, DayLoadBar and DayWeek (app/Sources/HarborApp/NotchDay.swift). Only a day
whose plan Harbor has actually read (the day on screen, with the calendar readable) carries a load; every
other day shows its date alone, never an invented bar or count.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import NamedTuple
from urllib.parse import quote

from .day_types import DayBlockInput, DayCalendar, rounded


class Stretch(NamedTuple):
    """A stretch of time, in seconds (the Swift code's `(start:, end:)` tuple)."""
    start: float
    end: float


@dataclass(init=False)
class DayLoadSegment:
    # Swift calls the first field `from`, a Python keyword: it is `from_` here, and the recorded
    # vectors' `from` key is accepted by the constructor.
    from_: float
    to: float
    # Over before now, on today: drawn dim.
    past: bool

    def __init__(self, from_: float = 0.0, to: float = 0.0, past: bool = False, **swift: float) -> None:
        self.from_ = swift["from"] if "from" in swift else from_
        self.to = to
        self.past = past


DayLoadSegment.__annotations__["from"] = float


@dataclass
class DayLoadBar:
    """A day's load as its card draws it: how many things are on the clock and due, and the stretches its
    timed things hold, as fractions of the bar."""
    on_clock: int
    due: int
    # Minutes the timed things hold, overlaps counted once.
    minutes: int
    segments: list[DayLoadSegment]
    # Where now falls on the bar, on today while it is inside the bar's span.
    now: float | None


@dataclass
class DayWeekCard:
    # "2026-11-11", the key `GET /assistant/today?day=` takes.
    day: str
    date: float
    # "WED" and "Wednesday".
    weekday: str
    weekday_name: str
    number: int
    is_today: bool
    # The day the tab shows.
    is_shown: bool
    load: DayLoadBar | None = None

    @property
    def id(self) -> str:
        return self.day


@dataclass
class DayWeekSpan:
    # Minutes from the day's local midnight.
    start: int
    end: int
    kind: str


@dataclass
class DayWeekDay:
    day: str
    ready: bool
    on_clock: int = 0
    minutes: int = 0
    due: int = 0
    spans: list[DayWeekSpan] = field(default_factory=list)


_NOT_HELD = ("suggestion", "behavior", "behavior_away")


def _count(value: object) -> int | None:
    """A JSON number that is a whole count (not a boolean), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value < 0 or value != math.floor(value):
        return None
    return int(value)


def _refuse_constant(name: str) -> None:
    raise ValueError(name)


@dataclass
class DayWeekReply:
    """`GET /assistant/today/week?start=&timezone=` (service/assistant/today_api.py): seven days from the
    calendar copy and the planner, read-only. A day whose calendar isn't current has `ready` false and no
    numbers."""
    start: str
    timezone: str
    days: list[DayWeekDay]

    PATH = "/assistant/today/week"

    @staticmethod
    def query(start: str, timezone: str) -> str:
        safe = "/:@?!$'()*,;+-._~"
        return (f"{DayWeekReply.PATH}?start={quote(start, safe=safe)}"
                f"&timezone={quote(timezone, safe=safe)}")

    @staticmethod
    def decode(data: str | bytes, start: str, timezone: str, days: list[str]) -> DayWeekReply | None:
        """The reply for exactly the week asked for, or None: not an object, another week or zone, or not
        seven consecutive days in order. Extra keys are ignored. A day marked ready that lacks a number or
        has a malformed span is read as not ready (its date alone), never guessed."""
        if len(days) != 7:
            return None
        try:
            obj = json.loads(data, parse_constant=_refuse_constant)
        except (ValueError, TypeError, RecursionError):
            return None
        if not isinstance(obj, dict) or obj.get("start") != start or obj.get("timezone") != timezone:
            return None
        rows = obj.get("days")
        if not isinstance(rows, list) or len(rows) != 7:
            return None
        out: list[DayWeekDay] = []
        for row, key in zip(rows, days):
            if not isinstance(row, dict) or row.get("day") != key:
                return None
            out.append(DayWeekReply._day(row, key))
        return DayWeekReply(start=start, timezone=timezone, days=out)

    @staticmethod
    def _day(row: dict, key: str) -> DayWeekDay:
        not_ready = DayWeekDay(day=key, ready=False)
        on_clock = _count(row.get("on_clock"))
        minutes = _count(row.get("on_clock_minutes"))
        due = _count(row.get("due"))
        raw_spans = row.get("spans")
        if (row.get("calendar_ready") is not True or on_clock is None or minutes is None or due is None
                or not isinstance(raw_spans, list)):
            return not_ready
        spans: list[DayWeekSpan] = []
        for raw in raw_spans:
            if not isinstance(raw, list) or len(raw) != 3:
                return not_ready
            start, end, kind = _count(raw[0]), _count(raw[1]), raw[2]
            if start is None or end is None or not isinstance(kind, str) or end <= start or end > 24 * 60 + 60:
                return not_ready
            spans.append(DayWeekSpan(start=start, end=end, kind=kind))
        if len(spans) != on_clock:
            return not_ready
        return DayWeekDay(day=key, ready=True, on_clock=on_clock, minutes=minutes, due=due, spans=spans)

    @staticmethod
    def load(day: DayWeekDay, work_start: int, work_end: int) -> DayLoadBar | None:
        """A ready day's card load, counted and drawn the way the shown day's is: the spans of real
        commitments (calendar events, plan and study blocks; suggestions and learned "usually busy" windows
        hold nothing), on a bar over the working hours `work_start`-`work_end` (minutes) widened to whole
        hours around them. The count is those spans, so it can be below the service's `on_clock`, which
        counts every timed block. None when not ready."""
        if not day.ready:
            return None
        held = [s for s in day.spans if s.kind not in _NOT_HELD]
        spans = [Stretch(float(s.start * 60), float(s.end * 60)) for s in held]
        span = DayWeek.span(float(work_start * 60), float(work_end * 60), spans, 0, 86400)
        return DayWeek.load(len(held), day.due, spans, span, None)

    def loads(self, work_start: int, work_end: int) -> dict[str, DayLoadBar]:
        """Loads by day key, for the cards other than the shown one."""
        out: dict[str, DayLoadBar] = {}
        for day in self.days:
            bar = DayWeekReply.load(day, work_start, work_end)
            if bar is not None:
                out[day.day] = bar
        return out


class DayWeek:
    WEEKDAYS = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"]
    WEEKDAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]

    @staticmethod
    def dates(containing: float, calendar: DayCalendar) -> list[float]:
        """The seven days of the week holding `containing`, in `calendar`'s own week order (its first
        weekday), each at its midnight in the calendar's zone."""
        day = calendar.start_of_day(containing)
        weekday = calendar.components(day).weekday
        back = (weekday - calendar.first_weekday + 7) % 7
        first = calendar.add_days(day, -back)
        return [calendar.add_days(first, n) for n in range(7)]

    @staticmethod
    def cards(shown: float, today: float, calendar: DayCalendar, shown_load: DayLoadBar | None,
              week_loads: dict[str, DayLoadBar] | None = None) -> list[DayWeekCard]:
        """The week row for the week holding `shown`: `shown_load` (the shown day's own plan) on the shown
        day's card, `week_loads` (the week route's) on the others, by day key."""
        loads = week_loads or {}
        shown_key = calendar.day_key(shown)
        today_key = calendar.day_key(today)
        out: list[DayWeekCard] = []
        for date in DayWeek.dates(shown, calendar):
            parts = calendar.components(date)
            index = max(0, min(6, parts.weekday - 1))
            day = calendar.day_key(date)
            out.append(DayWeekCard(day=day, date=date, weekday=DayWeek.WEEKDAYS[index],
                                   weekday_name=DayWeek.WEEKDAY_NAMES[index], number=parts.day,
                                   is_today=day == today_key, is_shown=day == shown_key,
                                   load=shown_load if day == shown_key else loads.get(day)))
        return out

    @staticmethod
    def spans(blocks: list[DayBlockInput], day_start: float, day_end: float) -> list[Stretch]:
        """The stretches of the day that real commitments hold: calendar events and planned or study
        blocks, clipped to the day. Suggestions and learned "usually busy" windows are not commitments, so
        they never add load."""
        from .day_timeline import DayTimeline
        out: list[Stretch] = []
        for block in blocks:
            if block.kind in _NOT_HELD:
                continue
            from_calendar = block.kind in ("calendar", "manual")
            if from_calendar:
                if DayTimeline.is_placeholder_event(block.title):
                    continue
            elif DayTimeline.is_junk(block.title):
                continue
            end = block.end if block.end is not None and block.end > block.start else block.start + 30 * 60
            start, stop = max(block.start, day_start), min(end, day_end)
            if stop > start:
                out.append(Stretch(start, stop))
        return out

    @staticmethod
    def span(work_start: float, work_end: float, spans: list[Stretch], day_start: float,
             day_end: float) -> Stretch:
        """The bar's span: working hours, widened to whole hours around anything held outside them, never
        past the day."""
        from .day_timeline import DayTimeline
        first = min(work_start, min((s.start for s in spans), default=work_start))
        last = max(work_end, max((s.end for s in spans), default=work_end))
        start = max(day_start, DayTimeline.floor_hour(first, day_start))
        end = min(day_end, DayTimeline.ceil_hour(last, day_start))
        return Stretch(start, end) if end > start else Stretch(day_start, day_end)

    @staticmethod
    def load(on_clock: int, due: int, spans: list[Stretch], span: Stretch, now: float | None) -> DayLoadBar:
        """The card's load: counts as the summary gives them, and `spans` merged and placed on the bar's
        span. `now` only on today."""
        merged: list[list[float]] = []
        for s in sorted(spans, key=lambda s: (s.start, s.end)):
            if merged and s.start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], s.end)
            else:
                merged.append([s.start, s.end])
        width = max(1.0, span.end - span.start)

        def fraction(x: float) -> float:
            return min(1.0, max(0.0, (x - span.start) / width))

        segments: list[DayLoadSegment] = []
        for start, end in merged:
            a, b = fraction(start), fraction(end)
            if b > a:
                segments.append(DayLoadSegment(from_=a, to=b, past=end <= now if now is not None else False))
        minutes = rounded(sum(end - start for start, end in merged) / 60)
        now_at = fraction(now) if now is not None and span.start <= now <= span.end else None
        return DayLoadBar(on_clock=on_clock, due=due, minutes=minutes, segments=segments, now=now_at)

    @staticmethod
    def full_row(cards: list[DayWeekCard]) -> bool:
        """The full-height row (a count line and a bar on every card) is for a week where more than the
        shown day carries a load: a week load for the other days. With the shown day's alone, the compact
        row."""
        return sum(1 for c in cards if c.load is not None) > 1

    @staticmethod
    def full(latched: bool | None, cards: list[DayWeekCard]) -> bool:
        """The form a week row keeps while the panel is open: chosen before its first frame from what was
        already read (`latched`), so a week arriving while it's open fills the compact cards in place and
        the height never jumps; the full row waits for the next open."""
        return latched if latched is not None else DayWeek.full_row(cards)

    @staticmethod
    def start(of: float, calendar: DayCalendar) -> str:
        """The first day of the person's calendar week holding `of`, as the week route's `start`."""
        dates = DayWeek.dates(of, calendar)
        return calendar.day_key(dates[0] if dates else of)

    @staticmethod
    def keys(dates: list[float], calendar: DayCalendar) -> list[str]:
        """The week's seven day keys from `start`, as the route answers them."""
        return [calendar.day_key(d) for d in dates]

    @staticmethod
    def weights(cards: list[DayWeekCard], full: bool) -> list[float]:
        """Each card's share of the row: equal in the full row; in the compact row the shown day twice as
        wide, so its count fits beside its date. From which day is shown only, never from whether its load
        has arrived."""
        return [1.0 if full or not c.is_shown else 2.0 for c in cards]

    @staticmethod
    def count_text(load: DayLoadBar) -> str:
        """The card's count: "3", "3 · 2 due", "2 due", "free"."""
        n, d = load.on_clock, load.due
        if n == 0 and d == 0:
            return "free"
        if d == 0:
            return f"{n}"
        if n == 0:
            return f"{d} due"
        return f"{n} · {d} due"

    @staticmethod
    def short_count_text(load: DayLoadBar) -> str:
        """The count when the full one doesn't fit: the things on the clock alone."""
        return f"{load.on_clock}" if load.on_clock > 0 else DayWeek.count_text(load)

    @staticmethod
    def spoken(card: DayWeekCard) -> str:
        """The card for a screen reader: "Wednesday 11, 4 things", "Saturday 14, today, 3 things and 2
        due", "Sunday 15, free", or the date alone without a load."""
        parts = [f"{card.weekday_name} {card.number}"]
        if card.is_today:
            parts.append("today")
        if card.is_shown and not card.is_today:
            parts.append("shown")
        if card.load is not None:
            n, d = card.load.on_clock, card.load.due
            things = f"{n} thing{'' if n == 1 else 's'}"
            if n == 0 and d == 0:
                parts.append("free")
            elif d == 0:
                parts.append(things)
            elif n == 0:
                parts.append(f"{d} due")
            else:
                parts.append(things + f" and {d} due")
        return ", ".join(parts)
