"""The delegate's ONLY view of the owner's calendar: busy intervals, nothing else.

`busy_intervals(start, end)` returns `Busy(known, intervals)`, where `intervals` is a
tuple of (start_ts, end_ts) float pairs, merged and sorted. That is the whole interface.
No other module of service/delegate/ imports the calendar store, the sync status, Harbor's
own-event record or a calendar tool (tests/test_delegate.py checks the imports), so an
event's title, location, attendees, notes, calendar name or id never reach the delegate:

- the calendar query selects three columns (start, end, all-day flag) and nothing more;
- Harbor's own Day blocks that were written to the calendar are left out of Harbor's copy
  of the calendar (they are Day's, not meetings), so they are read separately from their
  record (service/assistant/harbor_events.py), parsed so that only the two time fields are
  kept as the JSON is read; they count as busy like any event. Day plans that were NOT
  added to the calendar are not busy time: the delegate can't see them (docs say so);
- the sync facts (when the calendar was last read and which days that read covered) come
  from scheduler.calendar_sync_facts(), which reads those five numbers and flags in place
  and returns nothing else; they are cached for _FACTS_CACHE_S seconds.

Rules:
- An event without a recorded end counts as busy for DEFAULT_SPAN_S (conservative).
- All-day events never count as busy. Harbor's copy of the calendar doesn't record whether
  an all-day entry is marked busy (EventKit availability isn't synced), and most are
  birthdays, holidays or trip reminders. The owner switches on "Away today" instead.
- The calendar is unknown (`known=False`), never free, when Harbor hasn't read it, when the
  last complete read is older than FRESH_S, or when the window asked about lies outside
  the days that read covered. The delegate then says it can't check.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass

DEFAULT_SPAN_S = 30 * 60
MAX_WINDOW_S = 16 * 86400
FRESH_S = 10 * 60

# Tests replace these; nothing else here touches the store.
_store = None


def _number(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


_FACTS_CACHE_S = 5.0
_facts_cache: tuple[float, dict] | None = None


def _sync_facts() -> dict:
    """The last Calendar read, as numbers and flags only, from the scheduler's narrow
    accessor (which never copies the status's other fields), cached for a few seconds so one
    "earliest" question (dozens of busy checks) reads it once."""
    global _facts_cache
    tick = time.monotonic()
    if _facts_cache is not None and 0 <= tick - _facts_cache[0] < _FACTS_CACHE_S:
        return dict(_facts_cache[1])
    from service.assistant import scheduler
    raw = scheduler.calendar_sync_facts()
    facts = {"available": raw.get("available") is True,
             "last_sync": _number(raw.get("last_sync")),
             "coverage_start": _number(raw.get("coverage_start")),
             "coverage_end": _number(raw.get("coverage_end")),
             "complete": raw.get("complete") is True}
    _facts_cache = (tick, facts)
    return dict(facts)


def _readable(start: float, end: float, now: float) -> bool:
    facts = _sync_facts()
    last, lo, hi = facts.get("last_sync"), facts.get("coverage_start"), facts.get("coverage_end")
    return (facts.get("available") is True and facts.get("complete") is True
            and last is not None and 0 <= now - last <= FRESH_S
            and lo is not None and hi is not None and lo <= start and end <= hi)


def _interval_rows(start: float, end: float) -> list:
    """(start_ts, end_ts, all_day) per active Calendar event overlapping [start, end)."""
    from service.assistant import store as assistant_store_module
    store = _store if _store is not None else assistant_store_module.assistant_store
    with store.transaction(write=False) as db:
        return list(db.execute(
            "SELECT c.when_ts AS start_ts, e.end_ts AS end_ts, c.all_day AS all_day "
            "FROM scheduled_commitments c LEFT JOIN calendar_event_ends e ON e.commitment_id=c.id "
            "WHERE c.status='active' AND c.source='calendar' AND c.when_ts < ? "
            "AND (c.when_ts >= ? OR e.end_ts > ?)" + assistant_store_module._seed_clause(),
            (end, start - DEFAULT_SPAN_S, start)).fetchall())


def _times_only(pairs):
    return {k: v for k, v in pairs if k in ("when_ts", "end_ts")}


def _day_block_rows(start: float, end: float) -> list:
    """(start_ts, end_ts, 0) per Day block Harbor wrote to the calendar, from its record,
    keeping only the two time fields while parsing."""
    from service.assistant import harbor_events
    try:
        rows = json.loads(harbor_events._path().read_text(encoding="utf-8"), object_pairs_hook=_times_only)
    except (OSError, ValueError, RecursionError):
        return []
    out = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            out.append((row.get("when_ts"), row.get("end_ts"), 0))
    return out


@dataclass(frozen=True)
class Busy:
    known: bool
    intervals: tuple[tuple[float, float], ...] = ()


def _field(row, index: int, name: str):
    try:
        return row[name]
    except (KeyError, IndexError, TypeError):
        try:
            return row[index]
        except (KeyError, IndexError, TypeError):
            return None


def busy_intervals(start: float, end: float, *, now: float | None = None) -> Busy:
    """Merged busy intervals clipped to [start, end). Never raises."""
    try:
        start, end = float(start), float(end)
        if not (math.isfinite(start) and math.isfinite(end)) or end <= start or end - start > MAX_WINDOW_S:
            return Busy(False)
        if not _readable(start, end, time.time() if now is None else now):
            return Busy(False)
        rows = list(_interval_rows(start, end)) + list(_day_block_rows(start, end))
    except Exception:  # noqa: BLE001 - an unread calendar is never a free one
        return Busy(False)
    spans: list[list[float]] = []
    for row in rows:
        if _field(row, 2, "all_day"):
            continue
        begin = _number(_field(row, 0, "start_ts"))
        if begin is None:
            continue
        finish = _number(_field(row, 1, "end_ts"))
        finish = begin + DEFAULT_SPAN_S if finish is None or finish <= begin else finish
        begin, finish = max(begin, start), min(finish, end)
        if finish > begin:
            spans.append([begin, finish])
    return Busy(True, merge(spans))


def merge(spans) -> tuple[tuple[float, float], ...]:
    merged: list[list[float]] = []
    for begin, finish in sorted([list(s) for s in spans]):
        if merged and begin <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], finish)
        else:
            merged.append([begin, finish])
    return tuple((b, f) for b, f in merged)
