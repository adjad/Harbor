"""How busy the rest of a day's calendar is, in plain words: "Light day: just PA 2 (all day)", "Busy
afternoon: 3 meetings, 1-5 PM", "Packed: back-to-back 10 AM-4 PM", "Free all day".

Port of DayLoad (app/Sources/HarborApp/NotchDay.swift). Calendar entries only, never learned away windows.
The math follows the weekly report (service/behavior/weekly.py): busy time is the union of events clipped
to 9 AM-6 PM, and two meetings are back to back when the next starts between 5 minutes before and 10
minutes after the last ends. An event with no end counts as an hour, and makes the times read "about".
"""
from __future__ import annotations

import enum
import math
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

from .day_sources import FIXED_LOCALE, uses_24_hour
from .day_types import DayCalendar, rounded


class Verdict(enum.Enum):
    FREE = "free"
    LIGHT = "light"
    STEADY = "steady"
    BUSY = "busy"
    PACKED = "packed"

    @property
    def raw_value(self) -> str:
        return self.value

    @property
    def article(self) -> str:
        """The lede's opening: "A light Saturday."."""
        return {Verdict.FREE: "A free", Verdict.LIGHT: "A light", Verdict.STEADY: "A steady",
                Verdict.BUSY: "A busy", Verdict.PACKED: "A packed"}[self]


@dataclass
class LoadEvent:
    title: str
    start: float
    end: float | None = None


class _Chain(NamedTuple):
    start: float
    end: float
    length: int


ASSUMED_LENGTH = 3600.0


def _parts(t: float, zone: str) -> tuple[int, int]:
    moment = datetime.fromtimestamp(math.floor(t), ZoneInfo(zone))
    return moment.hour, moment.minute


def _bare(t: float, zone: str) -> tuple[str, bool]:
    h, m = _parts(t, zone)
    shown = 12 if h % 12 == 0 else h % 12
    return (str(shown) if m == 0 else f"{shown}:{m:02d}"), h >= 12


def at(hour: int, day_start: float, zone: str) -> float:
    """That hour of the day on the wall clock, so a daylight-saving day is right."""
    return at_minute(hour * 60, day_start, zone)


def at_minute(minute: int, day_start: float, zone: str) -> float:
    if minute >= 24 * 60:       # 24:00 is the next midnight, which no clock time on this day names
        return at_minute(24 * 60 - 1, day_start, zone) + 60
    calendar = DayCalendar(zone)
    parts = calendar.components(day_start + 12 * 3600)
    return calendar.date_from(parts.year, parts.month, parts.day, minute // 60, minute % 60)


def union(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for a, b in sorted(intervals, key=lambda i: i[0]):
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def part(starts: list[float], ends: list[float], day_start: float, zone: str) -> str:
    """"morning", "afternoon", "evening" when every remaining meeting falls in one, else "day"."""
    noon, five = at(12, day_start, zone), at(17, day_start, zone)
    if all(e <= noon for e in ends):
        return "morning"
    if all(s >= five for s in starts):
        return "evening"
    if all(s >= noon for s in starts):
        return "afternoon"
    return "day"


def hours(h: float) -> str:
    half = rounded(h * 2) / 2
    return f"{int(half)} h" if half == math.floor(half) else f"{half:.1f} h"


def clock(t: float, zone: str, locale: str = FIXED_LOCALE) -> str:
    """"3 PM", "3:30 PM"; "15:00", "15:30" in a 24-hour locale."""
    if uses_24_hour(locale):
        h, m = _parts(t, zone)
        return f"{h:02d}:{m:02d}"
    text, pm = _bare(t, zone)
    return text + (" PM" if pm else " AM")


def span(a: float, b: float, zone: str, locale: str = FIXED_LOCALE) -> str:
    """"1-5 PM", "10 AM-4 PM"; "13:00-17:00" in a 24-hour locale."""
    if uses_24_hour(locale):
        return clock(a, zone, locale) + "–" + clock(b, zone, locale)
    x, y = _bare(a, zone), _bare(b, zone)
    if x[1] == y[1]:
        return x[0] + "–" + y[0] + (" PM" if y[1] else " AM")
    return clock(a, zone, locale) + "–" + clock(b, zone, locale)


@dataclass
class DayLoad:
    verdict: Verdict
    # The CAL line.
    summary: str
    # The next event's time, for the line's trailing label.
    next: str | None
    # Booked hours left in the 9-6 window.
    occupied_hours: float
    meetings: int
    back_to_back: int
    # Longest free stretch left in the 9-6 window, in hours.
    largest_gap_hours: float
    uncertain: bool

    Verdict = Verdict
    Event = LoadEvent
    assumed_length = ASSUMED_LENGTH

    @staticmethod
    def assess(events: list[LoadEvent], all_day: list[str], from_: float, day_start: float, is_today: bool,
               zone: str, locale: str = FIXED_LOCALE, work_start: int = 9 * 60, work_end: int = 18 * 60) -> DayLoad:
        """`from_`: now on the current day, the day's start otherwise; earlier events are over.
        `day_start`: the day's midnight, for the working window, which is
        `work_start` to `work_end` in minutes after midnight."""
        from .day_timeline import DayTimeline

        def clk(t: float) -> str:
            return clock(t, zone, locale)

        def spn(a: float, b: float) -> str:
            return span(a, b, zone, locale)

        if work_end <= work_start:
            work_start, work_end = 9 * 60, 18 * 60
        window_start, window_end = at_minute(work_start, day_start, zone), at_minute(work_end, day_start, zone)

        # An event with no end, or an end before its start, counts as an hour and reads "about".
        def end(e: LoadEvent) -> float:
            return e.end if e.end is not None and e.end > e.start else e.start + ASSUMED_LENGTH

        def guessed(e: LoadEvent) -> bool:
            return True if e.end is None else e.end <= e.start

        left = sorted((LoadEvent(DayTimeline.event_title(e.title), e.start, e.end)
                       for e in events if not DayTimeline.is_placeholder_event(e.title) and end(e) > from_),
                      key=lambda e: e.start)
        all_day_titles = [DayTimeline.event_title(t) for t in all_day if not DayTimeline.is_placeholder_event(t)]
        uncertain = any(guessed(e) for e in left)

        lo = max(from_, window_start)
        pieces = []
        for e in left:
            a, b = max(lo, e.start), min(window_end, end(e))
            if b > a:
                pieces.append((a, b))
        busy = union(pieces)
        occupied = sum(b - a for a, b in busy) / 3600
        gap, cursor = 0.0, lo
        for a, b in busy:
            gap = max(gap, a - cursor)
            cursor = max(cursor, b)
        if window_end > cursor:
            gap = max(gap, window_end - cursor)
        largest_gap = max(0.0, gap) / 3600

        # Back-to-back chains: runs of meetings that follow each other. The longest one (the first, on a
        # tie) is the "back-to-back" span.
        pairs = 0
        chains: list[_Chain] = []
        for event in left:
            if chains and -300 <= event.start - chains[-1].end <= 600:
                pairs += 1
                last = chains[-1]
                chains[-1] = _Chain(last.start, max(last.end, end(event)), last.length + 1)
            else:
                chains.append(_Chain(event.start, end(event), 1))
        longest: _Chain | None = None
        for chain in chains:
            if chain.length > (longest.length if longest else 0):
                longest = chain
        best_length = longest.length if longest else 0

        about = "about " if uncertain else ""
        next_start = next((e.start for e in left if e.start > from_), None)
        next_text = clk(next_start) if next_start is not None else None
        n = len(left)
        meetings = f"{n} meeting{'' if n == 1 else 's'}"
        last_end = max((end(e) for e in left), default=0)
        if n == 0:
            if all_day_titles:
                verdict = Verdict.LIGHT
                more = f" and {len(all_day_titles) - 1} more" if len(all_day_titles) > 1 else ""
                summary = f"Light day: just {all_day_titles[0]} (all day)" + more
            else:
                verdict = Verdict.FREE
                summary = "Free " + ("for the rest of today" if is_today and from_ > window_start else "all day")
        elif occupied >= 5 or (best_length >= 3 and largest_gap < 1):
            verdict = Verdict.PACKED
            if longest is not None and longest.length >= 3:
                summary = "Packed: back-to-back " + about + spn(longest.start, longest.end)
            else:
                summary = f"Packed: {meetings}, " + about + hours(occupied) + " booked"
        elif occupied >= 3 or n >= 4:
            verdict = Verdict.BUSY
            day_part = part([e.start for e in left], [end(e) for e in left], day_start, zone)
            summary = f"Busy {day_part}: {meetings}, " + about + spn(left[0].start, last_end)
        elif occupied < 1.5 and n <= 2:
            verdict = Verdict.LIGHT
            if n == 1:
                summary = f"Light day: just {left[0].title} at " + clk(left[0].start) + (", end time unknown" if uncertain else "")
            else:
                summary = "Light day: 2 meetings, " + about + spn(left[0].start, last_end)
        else:
            verdict = Verdict.STEADY
            # Nothing booked in what's left of 9-6 (late in the day, or only evening meetings): say when
            # they start rather than "0 h booked".
            if lo >= window_end or occupied < 0.25:
                tail = " from " + clk(max(from_, left[0].start))
            elif largest_gap >= 1:
                tail = ", longest free stretch " + about + hours(largest_gap)
            else:
                tail = ", " + about + hours(occupied) + " booked"
            summary = f"Steady: {meetings}" + tail
        return DayLoad(verdict=verdict, summary=summary, next=next_text, occupied_hours=occupied, meetings=n,
                       back_to_back=pairs, largest_gap_hours=largest_gap, uncertain=uncertain)

    union = staticmethod(union)
    part = staticmethod(part)
    at = staticmethod(at)
    hours = staticmethod(hours)
    clock = staticmethod(clock)
    span = staticmethod(span)
