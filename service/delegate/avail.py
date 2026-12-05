"""Free time from busy intervals and working hours. Pure arithmetic.

Everything here takes busy intervals from freebusy.busy_intervals (start/end numbers
only) and the owner's working hours (service/user_hours.py), so nothing it returns can
carry anything about an event but when it is. All wall-clock arithmetic goes through
zone-aware datetimes built per civil day (datetime.combine with the owner's ZoneInfo),
so a day that gains or loses an hour for daylight saving gets its real working window.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from service.delegate import freebusy

MIN_FREE_MIN = 15
ROUND_MIN = 5
MAX_WINDOWS = 6
LIGHT_BELOW = 0.35
HEAVY_FROM = 0.70


@dataclass(frozen=True)
class Window:
    start: float
    end: float

    @property
    def minutes(self) -> int:
        return int((self.end - self.start) // 60)


def _at(day: date, minute: int, zone: ZoneInfo) -> float:
    if minute >= 24 * 60:
        return datetime.combine(day + timedelta(days=1), dtime(0), zone).timestamp()
    return datetime.combine(day, dtime(minute // 60, minute % 60), zone).timestamp()


def working_span(day: date, hours, zone: ZoneInfo) -> tuple[float, float] | None:
    """The owner's working window on `day` as epoch seconds, or None on a day off.
    A window that wraps midnight uses its longer side (Hours.day_span)."""
    if hours.is_empty or day.weekday() not in hours.days:
        return None
    start, end = hours.day_span()
    if end <= start:
        return None
    return _at(day, start, zone), _at(day, end, zone)


def round_up(ts: float, zone: ZoneInfo) -> float:
    """Up to the next ROUND_MIN minutes on the owner's clock."""
    moment = datetime.fromtimestamp(ts, zone).replace(second=0, microsecond=0)
    if datetime.fromtimestamp(ts, zone) > moment:
        moment += timedelta(minutes=1)
    extra = (-moment.minute) % ROUND_MIN
    return (moment + timedelta(minutes=extra)).timestamp()


def free_windows(day: date, *, now: float, hours, zone: ZoneInfo, busy_fn=None,
                 min_minutes: int = MIN_FREE_MIN) -> list[Window] | None:
    """Free windows inside working hours on `day`, never before `now`. [] when none,
    None when the calendar can't be read. A day off is []."""
    span = working_span(day, hours, zone)
    if span is None:
        return []
    lo, hi = span
    lo = max(lo, round_up(now, zone))
    if hi - lo < min_minutes * 60:
        return []
    busy = (busy_fn or freebusy.busy_intervals)(lo, hi)
    if not busy.known:
        return None
    windows: list[Window] = []
    cursor = lo
    for begin, finish in busy.intervals:
        if begin > cursor:
            windows.append(Window(cursor, min(begin, hi)))
        cursor = max(cursor, finish)
        if cursor >= hi:
            break
    if cursor < hi:
        windows.append(Window(cursor, hi))
    return [w for w in windows if w.end - w.start >= min_minutes * 60]


def busy_until(now: float, *, hours, zone: ZoneInfo, busy_fn=None) -> tuple[str, float | None]:
    """("outside", None) | ("busy", until) | ("free", until or None) | ("unknown", None).
    `until` for free is the next busy start within working hours (None: free to the end
    of the working day, reported without a time)."""
    today = datetime.fromtimestamp(now, zone).date()
    span = working_span(today, hours, zone)
    if span is None or not span[0] <= now < span[1]:
        return "outside", None
    busy = (busy_fn or freebusy.busy_intervals)(now, span[1])
    if not busy.known:
        return "unknown", None
    for begin, finish in busy.intervals:
        if begin <= now < finish:
            # Back-to-back blocks (under ROUND_MIN apart) read as one.
            end = finish
            for nb, nf in busy.intervals:
                if nb >= end and nb - end < ROUND_MIN * 60:
                    end = max(end, nf)
            return "busy", min(end, span[1])
        if begin > now:
            return "free", begin
    return "free", None


def load(days: list[date], *, now: float, hours, zone: ZoneInfo, busy_fn=None) -> str | None:
    """light / moderate / heavy for the working time of `days` (all of it, past and to
    come, so a morning full of meetings still counts), or None if unreadable or no
    working time. Fixed thresholds: under 35% busy is light, 70% or more heavy."""
    total = taken = 0.0
    for day in days:
        span = working_span(day, hours, zone)
        if span is None:
            continue
        busy = (busy_fn or freebusy.busy_intervals)(span[0], span[1])
        if not busy.known:
            return None
        total += span[1] - span[0]
        taken += sum(min(f, span[1]) - max(b, span[0]) for b, f in busy.intervals
                     if f > span[0] and b < span[1])
    if total <= 0 or not math.isfinite(taken):
        return None
    share = taken / total
    return "light" if share < LIGHT_BELOW else "moderate" if share < HEAVY_FROM else "heavy"


def week_days(today: date, week: int) -> list[date]:
    """This week's remaining days (from today) or all of next week, Monday first."""
    monday = today - timedelta(days=today.weekday())
    if week == 0:
        return [today + timedelta(days=i) for i in range(7 - today.weekday())]
    start = monday + timedelta(days=7)
    return [start + timedelta(days=i) for i in range(7)]


def first_slot(days: list[date], minutes: int, *, now: float, hours, zone: ZoneInfo, busy_fn=None,
               at_minute: int | None = None) -> tuple[float, str] | None:
    """The first start with `minutes` free inside working hours across `days`: (start_ts,
    "ok"), or with `at_minute` exactly that time on the first day (start_ts, "ok") /
    (start_ts, "not_free"). None when nothing fits; raises LookupError when unreadable."""
    for day in days:
        windows = free_windows(day, now=now, hours=hours, zone=zone, busy_fn=busy_fn,
                               min_minutes=minutes)
        if windows is None:
            raise LookupError("calendar unreadable")
        if at_minute is not None:
            start = _at(day, at_minute, zone)
            fits = any(w.start <= start and start + minutes * 60 <= w.end for w in windows)
            return start, "ok" if fits else "not_free"
        if windows:
            return windows[0].start, "ok"
    return None
