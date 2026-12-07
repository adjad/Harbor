"""Held Day placements: the start each flexible block was given, kept across refreshes.

The planner (today.build_plan, study.plan.study_blocks) places a flexible block in
the first free gap after "now". Without a memory of that choice every refresh
placed it again from the new "now", so a block was always "starting in 1 minute".
``held`` reads the starts given out earlier for a day; ``remember`` stores the
starts a finished snapshot shows. Both are never fatal: without the store the
planner simply places afresh, as before.

Flexible blocks are keyed by ``placement_key``: an authored task by its id, a
suggestion by its ``daily:`` id (a grouped review by one key, so a new email in
the group doesn't move it), a study block by its ``study-block:`` id.
"""
from __future__ import annotations

import logging
import math

log = logging.getLogger(__name__)

GROUP_PREFIX = "daily:reviews:"
GROUP_KEY = "daily:reviews"


def placement_key(item_id: str) -> str:
    return GROUP_KEY if item_id.startswith(GROUP_PREFIX) else item_id


def local_today(timezone: str, now: float) -> str | None:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        return datetime.fromtimestamp(now, ZoneInfo(timezone)).date().isoformat()
    except Exception:  # noqa: BLE001
        return None


def held(store, day: str, timezone: str, now: float) -> dict[str, float]:
    """Held starts for ``day``, only when it is today where the person is. Another
    day's plan (the week row, move suggestions, a day browsed ahead) is never held:
    a time "given out" days early would read as Missed the first time Day opens it."""
    if day != local_today(timezone, now):
        return {}
    read = getattr(store, "day_placements", None)
    if read is None:
        return {}
    try:
        return dict(read(day, timezone))
    except Exception:  # noqa: BLE001 - no held times: the day is placed afresh
        log.debug("day placements unreadable", exc_info=True)
        return {}


def for_tasks(held_starts: dict, ids) -> dict[str, float]:
    """``held_starts`` translated to planner task ids (a grouped review's id varies)."""
    out = dict(held_starts or {})
    for item_id in ids:
        key = placement_key(item_id)
        if key != item_id and key in out:
            out[item_id] = out[key]
    return out


def _start(block) -> float | None:
    start = block.get("start") if isinstance(block, dict) else None
    if isinstance(start, bool) or not isinstance(start, (int, float)) or not math.isfinite(start):
        return None
    return float(start)


def starts(result: dict, tasks) -> dict[str, float]:
    """{placement key: start} for every flexible block a snapshot shows: unpinned
    authored tasks, suggested blocks and study blocks not yet on the calendar."""
    flexible = {t.get("id") for t in tasks or () if isinstance(t, dict) and t.get("pinned_start") is None}
    out: dict[str, float] = {}

    def take(blocks):
        for b in blocks or ():
            start = _start(b)
            if start is None:
                continue
            ident = str(b.get("id") or "")
            if b.get("task_id") in flexible:
                out[b["task_id"]] = start
            elif b.get("kind") == "suggestion" and ident.startswith("task:daily:"):
                out[placement_key(ident[len("task:"):])] = start
            elif b.get("kind") == "study" and ident.startswith("study-block:") and not b.get("added"):
                out[ident] = start

    take(result.get("blocks"))
    workspace = result.get("workspace")
    proposed = workspace.get("proposed_plan") if isinstance(workspace, dict) else None
    if isinstance(proposed, dict):
        take(proposed.get("blocks"))
    return out


def remember(store, day: str, timezone: str, result: dict, tasks, now: float) -> int:
    """Store the starts a plan of today shows; any other day writes nothing."""
    if day != local_today(timezone, now):
        return 0
    write = getattr(store, "remember_placements", None)
    if write is None:
        return 0
    try:
        return write(day, timezone, starts(result, tasks), now)
    except Exception:  # noqa: BLE001 - the plan stands; the next refresh tries again
        log.debug("day placements not saved", exc_info=True)
        return 0
