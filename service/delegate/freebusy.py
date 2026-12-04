"""The delegate's ONLY view of the owner's calendar: busy intervals, nothing else.

`busy_intervals(start, end)` returns `Busy(known, intervals)`, where `intervals` is a
tuple of (start_ts, end_ts) float pairs, merged and sorted. That is the whole interface.
No other module of service/delegate/ imports the calendar store, a calendar tool or
sync code (tests/test_delegate.py checks the imports), so an event's title, location,
attendees, notes, calendar name or id never enter the delegate's process state: the
query below selects three columns (start, end, all-day flag) and nothing more.

- Only Calendar events (source 'calendar'), active ones, overlapping the window. Harbor's
  own reminders and Day items are not meetings and are not read.
- An event without a recorded end counts as busy for DEFAULT_SPAN_S (conservative).
- All-day events never count as busy. Harbor's copy of the calendar doesn't record
  whether an all-day entry is marked busy (EventKit availability isn't synced), and most
  all-day entries are birthdays, holidays or trip reminders. Counting them would make
  the owner look away on any day with one. The owner switches on "Away today" in
  Settings instead, and the delegate answers "away" only then.
- A calendar Harbor hasn't read (sync not ready, an error) is `known=False`: the
  delegate says it can't check, never that the owner is free.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

DEFAULT_SPAN_S = 30 * 60
MAX_WINDOW_S = 16 * 86400

# Tests replace these two with fakes; nothing else here touches the store.
_store = None


def _calendar_ready() -> bool:
    from service.assistant import sync_status
    return sync_status.source_status("calendar").get("state") == "ready"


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


@dataclass(frozen=True)
class Busy:
    known: bool
    intervals: tuple[tuple[float, float], ...] = ()


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _field(row, index: int, name: str):
    try:
        return row[name]
    except (KeyError, IndexError, TypeError):
        try:
            return row[index]
        except (KeyError, IndexError, TypeError):
            return None


def busy_intervals(start: float, end: float) -> Busy:
    """Merged busy intervals clipped to [start, end). Never raises."""
    try:
        start, end = float(start), float(end)
        if not (math.isfinite(start) and math.isfinite(end)) or end <= start or end - start > MAX_WINDOW_S:
            return Busy(False)
        if not _calendar_ready():
            return Busy(False)
        rows = _interval_rows(start, end)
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
    merged: list[list[float]] = []
    for begin, finish in sorted(spans):
        if merged and begin <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], finish)
        else:
            merged.append([begin, finish])
    return Busy(True, tuple((b, f) for b, f in merged))
