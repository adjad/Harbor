"""Day blocks keep the time they were given (service/assistant/day_placements.py).

Owner report: a homework block was "starting in 1 minute" on every refresh. The
planner placed each flexible block at the first gap after "now" and nothing kept
that choice. These contracts use invented tasks, events and assignments only.
"""
from datetime import datetime
from zoneinfo import ZoneInfo
import os
import tempfile

_scratch = tempfile.TemporaryDirectory(prefix="harbor-day-fixed-times-")
os.environ["HARBOR_HOME"] = _scratch.name

import pytest

from service.assistant import day_placements, today_api
from service.assistant.daily_workspace import assess
from service.assistant.store import AssistantStore
from service.assistant.today import MISSED_SUGGESTION_WARNING, MISSED_WARNING, build_plan
from service.study import plan as study_plan

DAY = "2026-09-24"
ZONE = "America/Los_Angeles"
PREF = dict(start_minute=540, end_minute=1080, not_before=None)


def at(hour, minute=0):
    return datetime(2026, 9, 24, hour, minute, tzinfo=ZoneInfo(ZONE)).timestamp()


def ready(now):
    return {s: dict(available=True, last_sync=now, snapshot_started_at=now,
                    diagnostics=dict(coverage_start=at(0) - 86400, coverage_end=at(23, 59) + 86400))
            for s in ("calendar", "reminders")}


def task(**values):
    return dict(id="hw-1", title="Invented homework set", day=DAY, kind="task", duration_minutes=60,
                priority=2, status="active", due_ts=None, pinned_start=None, revision=1) | values


def event(id="ev-1", start=None, end=None, **values):
    return dict(id=id, source_id=id, source="calendar", title="Invented seminar", kind="event",
                when_ts=start, end_ts=end, all_day=False) | values


def plan(now, *, tasks=None, commitments=(), held=None, preferences=None, status=None):
    return build_plan(DAY, ZONE, [task()] if tasks is None else tasks, list(commitments),
                      preferences or PREF, status or ready(now), now=now, held=held)


def block(p, task_id="hw-1"):
    found = [b for b in p["blocks"] if b.get("task_id") == task_id]
    return found[0] if found else None


def remembered(p):
    return {b["task_id"]: b["start"] for b in p["blocks"] if b.get("task_id")}


# ---------------------------------------------------------------- the root cause

def test_without_held_times_the_block_slides_with_the_clock():
    """The bug as reported: placed again from "now", the start moves every refresh."""
    first, later = plan(at(10, 7)), plan(at(10, 40))
    assert block(first)["start"] == at(10, 7)
    assert block(later)["start"] == at(10, 40)


# ---------------------------------------------------------------- planner

def test_repeated_refreshes_keep_the_same_start():
    held = remembered(plan(at(10, 7)))
    assert held == {"hw-1": at(10, 7)}
    for now in (at(10, 8), at(10, 31), at(10, 59)):
        b = block(plan(now, held=held))
        assert b["start"] == at(10, 7) and b["end"] == at(11, 7)
        assert not b.get("missed") and b["warnings"] == []


def test_future_held_start_is_kept_while_it_still_fits():
    held = {"hw-1": at(15)}
    for now in (at(10), at(12, 45), at(14, 59)):
        assert block(plan(now, held=held))["start"] == at(15)


def test_calendar_conflict_moves_it_once_then_it_stays():
    held = {"hw-1": at(15)}
    seminar = event(start=at(14, 30), end=at(15, 30))
    moved = plan(at(11), held=held, commitments=[seminar])
    assert block(moved)["start"] == at(11)          # first free gap: placed afresh, once
    held = remembered(moved)
    for now in (at(11, 20), at(11, 50)):
        assert block(plan(now, held=held, commitments=[seminar]))["start"] == at(11)


def test_passed_block_is_marked_missed_not_slid_forward():
    held = {"hw-1": at(10, 7)}
    p = plan(at(11, 30), held=held)
    b = block(p)
    assert b["start"] == at(10, 7) and b["end"] == at(11, 7)
    assert b["missed"] is True and b["warnings"] == [MISSED_WARNING]
    assert not p["unscheduled"]
    # It stays missed on later refreshes too; nothing re-places it at "now".
    assert block(plan(at(13), held=held))["start"] == at(10, 7)


def test_new_task_never_takes_a_held_slot():
    held = {"hw-1": at(10, 7)}
    other = task(id="hw-2", title="Invented reading", priority=1)
    p = plan(at(10, 20), tasks=[task(), other], held=held)
    assert block(p)["start"] == at(10, 7)
    assert block(p, "hw-2")["start"] == at(11, 7)


def test_pinned_done_or_changed_hours_override_a_held_time():
    held = {"hw-1": at(15)}
    assert block(plan(at(10), tasks=[task(pinned_start=at(16))], held=held))["start"] == at(16)
    assert block(plan(at(10), tasks=[task(status="done")], held=held)) is None
    short_day = dict(PREF, end_minute=14 * 60)
    assert block(plan(at(10), held=held, preferences=short_day))["start"] == at(10)
    assert block(plan(at(10), tasks=[task(due_ts=at(13))], held=held))["start"] == at(10)


def test_running_block_survives_a_calendar_sync_gap():
    stale = {s: dict(available=False) for s in ("calendar", "reminders")}
    p = plan(at(10, 30), held={"hw-1": at(10, 7)}, status=stale)
    assert block(p)["start"] == at(10, 7)
    future = plan(at(10, 30), held={"hw-1": at(15)}, status=stale)
    assert block(future) is None and future["unscheduled"][0]["task_id"] == "hw-1"


# ---------------------------------------------------------------- suggestions (Brief/Day proposal)

def _workspace_state(now):
    return dict(tasks=[], commitments=[], preferences=dict(PREF), sources=ready(now))


def _mail():
    return {"email": dict(ready=True, detail="Synthetic bounded source", records=[dict(
        id="mail-1", title="Invented lab question", quote="Could you look at the lab outline?",
        review_reason="Review original; request ownership unknown", received_at=at(8))])}


def _suggestion(result):
    found = [b for b in result["proposed_plan"]["blocks"] if b.get("kind") == "suggestion"]
    return found[0] if found else None


def test_suggested_block_keeps_its_time_across_refreshes():
    first = assess(DAY, ZONE, _workspace_state(at(10, 7)), _mail(), now=at(10, 7))
    start = _suggestion(first)["start"]
    assert start == at(10, 7)
    held = day_placements.starts({"workspace": first}, [])
    assert list(held.values()) == [start] and next(iter(held)).startswith("daily:")
    later = assess(DAY, ZONE, _workspace_state(at(10, 15)), _mail(), now=at(10, 15), held=held)
    assert _suggestion(later)["start"] == start
    gone = assess(DAY, ZONE, _workspace_state(at(11)), _mail(), now=at(11), held=held)
    b = _suggestion(gone)
    assert b["start"] == start and b["missed"] is True
    assert "Suggested time · duration is an estimate" not in b["warnings"]
    # A suggestion has no task to mark done: its copy says move or dismiss.
    assert b["warnings"] == [MISSED_SUGGESTION_WARNING] and MISSED_WARNING not in b["warnings"]


def test_authored_task_in_workspace_keeps_its_held_time_without_a_past_pin_warning():
    s = _workspace_state(at(10, 30))
    s["tasks"] = [task()]
    result = assess(DAY, ZONE, s, {}, now=at(10, 30), held={"hw-1": at(10, 7)})
    b = [x for x in result["proposed_plan"]["blocks"] if x.get("task_id") == "hw-1"][0]
    assert b["start"] == at(10, 7)
    assert not any(w.startswith("Pinned time is in the past") for w in b["warnings"])


def test_grouped_review_keeps_one_key_when_its_members_change():
    assert day_placements.placement_key("daily:reviews:abc") == "daily:reviews"
    assert day_placements.for_tasks({"daily:reviews": at(12)}, ["daily:reviews:xyz"])["daily:reviews:xyz"] == at(12)


# ---------------------------------------------------------------- study blocks

S_DAY = "2026-11-16"
S_ZONE = ZoneInfo(ZONE)


def s_at(h, mi=0):
    return datetime(2026, 11, 16, h, mi, tzinfo=S_ZONE).timestamp()


def assignment():
    return {"id": "a-1", "course_id": "canvas:1", "title": "Invented problem set", "kind": "assignment",
            "due_ts": s_at(23, 59), "all_day": False, "points": 10.0, "score": None, "status": "upcoming",
            "url": None, "source": "canvas", "sample": False, "course_code": None, "course_name": None}


def study(now, busy=(), held=None):
    return study_plan.study_blocks([assignment()], list(busy), now=now, timezone=ZONE, day=S_DAY, held=held)


def test_study_block_keeps_its_time_then_is_missed():
    first = study(s_at(9, 5))[0]
    assert first["start"] == s_at(9, 30)
    held = {first["id"]: first["start"]}
    assert study(s_at(9, 31), held=held)[0]["start"] == s_at(9, 30)       # running, not slid to 10:00
    assert study(s_at(9, 55), held=held)[0]["start"] == s_at(9, 30)
    missed = study(s_at(11), held=held)
    assert missed[0]["start"] == s_at(9, 30) and missed[0]["missed"] is True
    assert missed[0]["warnings"] == [MISSED_WARNING]


def test_study_block_moves_once_for_a_new_event():
    held = {"study-block:a-1": s_at(15)}
    moved = study(s_at(9, 5), busy=[(s_at(14, 30), s_at(16))], held=held)[0]
    assert moved["start"] == s_at(9, 30)


# ---------------------------------------------------------------- store and snapshot

@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "assistant.db"


def test_store_keeps_placements_across_a_restart(db_path):
    store = AssistantStore(db_path)
    assert store.remember_placements(DAY, ZONE, {"hw-1": at(10, 7)}, at(10, 7)) == 1
    assert store.remember_placements(DAY, ZONE, {"hw-1": at(10, 7)}, at(10, 30)) == 0   # unchanged: no write
    store._db.close()
    reopened = AssistantStore(db_path)
    assert reopened.day_placements(DAY, ZONE) == {"hw-1": at(10, 7)}
    assert reopened.day_placements(DAY, "UTC") == {}
    # Pruned by the real local today: 20 days on, this day's rows are older than 14 days.
    reopened.remember_placements("2026-10-14", ZONE, {"x": at(9) + 20 * 86400}, at(9) + 20 * 86400)
    assert reopened.day_placements(DAY, ZONE) == {}
    reopened.clear_placements("2026-10-30", ZONE)
    assert reopened.day_placements("2026-10-30", ZONE) == {}
    reopened._db.close()


def test_snapshot_keeps_a_saved_task_at_one_time_across_refreshes_and_restart(db_path, monkeypatch, tmp_path):
    """GET /assistant/today end to end: the receipt is synced at the real clock (as the
    source-health check requires), in an Etc zone where it's about noon, so the
    working-hours day is open whatever time the suite runs."""
    import time as real_time
    from datetime import timezone as tz
    monkeypatch.setenv("MOE_DIR", str(tmp_path))
    real = real_time.time()
    offset = 12 - datetime.fromtimestamp(real, tz.utc).hour      # local hour about 12
    zone = "UTC" if offset == 0 else f"Etc/GMT{'-' if offset > 0 else '+'}{abs(offset)}"
    day = datetime.fromtimestamp(real, ZoneInfo(zone)).date().isoformat()
    store = AssistantStore(db_path)
    clock = {"now": real + 60}
    monkeypatch.setattr(today_api, "assistant_store", store)
    monkeypatch.setattr(today_api.time, "time", lambda: clock["now"])
    store.today_save_preferences(day, zone, dict(start_minute=0, end_minute=23 * 60 + 59, not_before=None), 0)
    saved = store.today_save_task(dict(title="Invented homework set", day=day, timezone=zone, duration_minutes=15))
    tid = saved["id"]

    def snap():
        # A current, covering receipt at the test clock (time.time is patched for the store too).
        for source in ("calendar", "reminders"):
            store.sync_source(source, [], diagnostics=dict(coverage_start=real - 3 * 86400,
                                                           coverage_end=real + 3 * 86400))
        result = today_api.snapshot(day, zone)
        found = [b for b in result["blocks"] if b.get("task_id") == tid]
        return found[0] if found else None

    first = snap()
    assert first is not None, "the synthetic calendar receipt must be current for this contract"
    placed = store.day_placements(day, zone)[tid]
    assert placed == first["start"]
    for minutes in (3, 6, 9):
        clock["now"] = real + minutes * 60
        assert snap()["start"] == placed
    store._db.close()
    store = AssistantStore(db_path)          # a restart
    monkeypatch.setattr(today_api, "assistant_store", store)
    clock["now"] = real + 11 * 60
    assert snap()["start"] == placed
    clock["now"] = placed + 20 * 60          # its 15 minutes passed unstarted
    b = snap()
    assert b["start"] == placed and b.get("missed") is True
    # Replan is the person asking for a fresh placement: the held time is dropped.
    store.clear_placements(day, zone)
    assert store.day_placements(day, zone) == {}
    store._db.close()


def test_writing_a_far_ahead_day_never_prunes_todays_held_rows(db_path):
    """Auditor note 2: the prune cutoff comes from the real local today, not the day written."""
    store = AssistantStore(db_path)
    now = at(10, 7)
    store.remember_placements(DAY, ZONE, {"hw-1": at(10, 7)}, now)
    store.remember_placements("2026-10-20", ZONE, {"hw-9": at(9) + 26 * 86400}, now)   # 26 days ahead
    assert store.day_placements(DAY, ZONE) == {"hw-1": at(10, 7)}
    store._db.close()


class _Recorder:
    """Only the two placement calls: anything else would be a test bug."""
    def __init__(self, rows=None):
        self.rows, self.writes = dict(rows or {}), []

    def day_placements(self, day, timezone):
        return dict(self.rows)

    def remember_placements(self, day, timezone, starts, now):
        self.writes.append((day, dict(starts)))
        return len(starts)


def test_only_today_is_held_or_remembered():
    """Auditor note 1: planning another day (move suggestions, the week row, a day browsed
    ahead) never gives out or applies a held time, so Day on that day starts fresh."""
    store = _Recorder({"hw-1": at(9)})
    now_two_days_before = at(10) - 2 * 86400
    assert day_placements.held(store, DAY, ZONE, now_two_days_before) == {}
    shown = {"blocks": [dict(id="task:hw-1", task_id="hw-1", start=at(9), end=at(10), kind="task")]}
    assert day_placements.remember(store, DAY, ZONE, shown, [task()], now_two_days_before) == 0
    assert store.writes == []
    assert day_placements.held(store, DAY, ZONE, at(10)) == {"hw-1": at(9)}
    assert day_placements.remember(store, DAY, ZONE, shown, [task()], at(10)) == 1


def test_workspace_for_a_future_day_writes_nothing_and_today_then_places_fresh(db_path, tmp_path, monkeypatch):
    """The Auditor's scenario end to end: two days early, a plan of day D (as
    checkin.move_suggestions builds) holds nothing; Day on D at 14:00 places the
    homework afresh rather than showing a 09:00 block as Missed."""
    from service.assistant import daily_workspace
    monkeypatch.setenv("MOE_DIR", str(tmp_path))
    import time as time_module
    early = at(9) - 2 * 86400
    monkeypatch.setattr(time_module, "time", lambda: early)      # the receipt is current at that clock
    store = AssistantStore(db_path)
    for source in ("calendar", "reminders"):
        store.sync_source(source, [], diagnostics=dict(coverage_start=early - 86400, coverage_end=early + 5 * 86400,
                                                       snapshot_started_at=early - 1))
    store.today_save_task(dict(title="Invented homework set", day=DAY, timezone=ZONE, duration_minutes=60))
    plan_of_d = daily_workspace.workspace(store, DAY, ZONE, now=early)
    assert any(b.get("kind") == "task" for b in plan_of_d["proposed_plan"]["blocks"]), "D was planned"
    assert store.day_placements(DAY, ZONE) == {}
    later = build_plan(DAY, ZONE, [task()], [], PREF, ready(at(14)), now=at(14),
                       held=day_placements.held(store, DAY, ZONE, at(14)))
    b = block(later)
    assert b["start"] == at(14) and not b.get("missed")
    store._db.close()


def test_week_row_for_today_counts_the_held_time(db_path, monkeypatch):
    """Note 5: today's week row plans with the same held times Day shows."""
    import time as real_time
    from datetime import timezone as tz
    real = real_time.time()
    offset = 12 - datetime.fromtimestamp(real, tz.utc).hour
    zone = "UTC" if offset == 0 else f"Etc/GMT{'-' if offset > 0 else '+'}{abs(offset)}"
    day = datetime.fromtimestamp(real, ZoneInfo(zone)).date().isoformat()
    store = AssistantStore(db_path)
    monkeypatch.setattr(today_api, "assistant_store", store)
    for source in ("calendar", "reminders"):
        store.sync_source(source, [], diagnostics=dict(coverage_start=real - 3 * 86400, coverage_end=real + 3 * 86400))
    store.today_save_preferences(day, zone, dict(start_minute=0, end_minute=23 * 60 + 59, not_before=None), 0)
    saved = store.today_save_task(dict(title="Invented homework set", day=day, timezone=zone, duration_minutes=15))
    held_start = real + 3 * 3600
    store.remember_placements(day, zone, {saved["id"]: held_start}, real)
    row = today_api.week_day(day, zone, real + 60)
    assert row["calendar_ready"] is True
    local = datetime.fromtimestamp(held_start, ZoneInfo(zone))
    # Without the held time the task would be placed a minute after "now", hours earlier.
    assert any(r[0] == local.hour * 60 + local.minute and r[2] == "task" for r in row["spans"])
    store._db.close()
