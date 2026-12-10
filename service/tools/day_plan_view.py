"""Day's plan as the one authority for a day's times in Ask's schedule reads.

Real failure (0.2.1): "what is up for tomorrow?" listed a reminder ("text mom ... at 2PM
tmrow") at its raw Reminders time AND Day's study block at the same 2 PM, while the Day tab
showed the reminder placed elsewhere. Ask merged Day's rows with the raw calendar/Reminders
rows and only dropped a raw row when it had the block's exact title AND start minute, so a
reminder Day had placed at another time stayed in at its own time.

Rules:
- A Reminders/manual/Google Tasks row that Day's plan placed as a block on the same local
  day (same title, or Day's cleaned title is a word-prefix of the raw one) gives way to the
  block: the block's time is the one Day shows. Calendar events are never dropped here
  (day_agenda.merge handles a block written to the calendar).
- A Day "due" row for the same thing as a block that day is dropped too: one item, at the
  block's time.
- Reading Day's plan never makes a model call (today_api.snapshot is deterministic); when
  it cannot be read the caller says so instead of claiming Day's times.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime

log = logging.getLogger(__name__)

RAW_SOURCES = frozenset({"reminders", "manual", "google_tasks"})
BUDGET_S = 20.0

# Result lines (model-facing; short on purpose: the context window is tight).
NOTE_FROM_DAY = ("Items marked planned or suggested are Day's plan: these are the times the Day tab "
                 "shows. Give them as listed, never a time written inside a reminder's title.")
NOTE_UNREADABLE = ("Day's plan could not be read, so the times below come straight from calendar and "
                   "reminders and may differ from the Day tab; do not claim they match it.")


def _norm(title) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", str(title or "").casefold()).split())


def same_thing(raw_title, block_title) -> bool:
    """True when a raw reminder title and a Day block title name the same item."""
    a, b = _norm(raw_title), _norm(block_title)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 8 and long_.startswith(short + " ")


def _local_day(ts, zone):
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    return datetime.fromtimestamp(float(ts), zone).date()


def _blocks_by_day(day_rows: list[dict], zone) -> dict:
    out: dict = {}
    for row in day_rows:
        if row.get("kind") == "block":
            out.setdefault(_local_day(row.get("when_ts"), zone), []).append(row)
    return out


def _covered(title, ts, by_day: dict, zone) -> bool:
    day = _local_day(ts, zone)
    return day is not None and any(same_thing(title, b.get("title")) or same_thing(title, b.get("display_title"))
                                   for b in by_day.get(day, ()))


def shown_title(row: dict) -> str:
    """The title Day shows for its row: the cleaned `display_title` when Day has one."""
    return row.get("display_title") or row.get("title") or ""


def drop_superseded(items: list[dict], day_rows: list[dict], zone=None, *,
                    ts_key: str = "when_ts", sources=RAW_SOURCES) -> list[dict]:
    """`items` without the raw rows Day's plan placed as a block that day."""
    by_day = _blocks_by_day(day_rows, zone)
    if not by_day:
        return items
    return [i for i in items
            if not (i.get("source") in sources and _covered(i.get("title"), i.get(ts_key), by_day, zone))]


def own_rows(day_rows: list[dict], zone=None) -> list[dict]:
    """Day's rows with a "due" row dropped when a block that day is the same thing."""
    by_day = _blocks_by_day(day_rows, zone)
    return [r for r in day_rows
            if not (r.get("kind") == "due" and _covered(r.get("title"), r.get("when_ts"), by_day, zone))]


def _readable(start: float, end: float, now: float, tz: str) -> bool:
    """Whether Day's plan can be read for every day in [start, end) (asked only when it gave
    no rows, to tell "nothing planned" from "could not read the plan")."""
    from service.assistant import day_agenda
    for day in day_agenda._days(start, end, now, tz):
        try:
            day_agenda.snapshot_fn(day, tz)
        except Exception:  # noqa: BLE001
            return False
    return True


async def read(start: float, end: float, *, now: float, tz: str) -> tuple[list[dict], bool]:
    """Day's rows in [start, end) (day_agenda.rows, the same read Day's agenda tools use) and
    whether the plan was read. Never fatal; never a model call."""
    from service.assistant import day_agenda
    try:
        rows = await day_agenda.rows(start, end, now=now, tz=tz)
    except Exception:  # noqa: BLE001
        rows = []
    if rows:
        return rows, True
    try:
        ok = await asyncio.wait_for(asyncio.to_thread(_readable, start, end, now, tz), timeout=BUDGET_S + 5)
    except Exception:  # noqa: BLE001
        ok = False
    return [], ok
