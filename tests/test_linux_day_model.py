"""The Day's model on Linux (logic/day_model.py): reading the plan, kept days, quiet retries, the background
loop, the stored brief and every change the person makes. Each case mirrors a check in
tests/TodayPlanChecks.swift, with a fake service and fake timers in place of the app's transport and sleeps."""
from __future__ import annotations

import json
import re
import stat
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harbor_shell.logic.day_model import TodayModel  # noqa: E402
from harbor_shell.logic.day_plan import (DayPlanDiskCache, DayRefreshPace, TodayDeadlineDraft,  # noqa: E402
                                         TodayPlan, TodayTask)
from harbor_shell.logic.day_sources import HarborClock  # noqa: E402
from harbor_shell.logic.day_study import (BlockOutcomeFailed, BlockOutcomeRouteMissing,  # noqa: E402
                                          BlockOutcomeSucceeded, BlockOperation, StudyBlockCalendar)
from harbor_shell.logic.brief_summary import BriefSchedule  # noqa: E402

LA = "America/Los_Angeles"
HOLD = object()


def instant(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def query(path: str, name: str) -> str:
    return parse_qs(urlsplit(path).query)[name][0]


class Call:
    def __init__(self, method: str, path: str, body, done) -> None:
        self.method, self.path, self.body, self.done, self.answered = method, path, body, done, False

    @property
    def route(self) -> str:
        return urlsplit(self.path).path

    def answer(self, status: int, data=None) -> None:
        assert not self.answered
        self.answered = True
        self.done(status, data)


class FakeApi:
    """Answers each call from `handler(call)`: a (status, json) pair, or HOLD to answer it later."""

    def __init__(self, handler=None) -> None:
        self.handler = handler
        self.calls: list[Call] = []

    def _call(self, method: str, path: str, body, done) -> None:
        call = Call(method, path, body, done)
        self.calls.append(call)
        if self.handler is None:
            return
        reply = self.handler(call)
        if reply is not HOLD:
            call.answer(*reply)

    def get(self, path, body, done): self._call("GET", path, body, done)
    def post(self, path, body, done): self._call("POST", path, body, done)
    def delete(self, path, body, done): self._call("DELETE", path, body, done)
    def patch(self, path, body, done): self._call("PATCH", path, body, done)
    def put(self, path, body, done): self._call("PUT", path, body, done)

    def held(self) -> list[Call]:
        return [c for c in self.calls if not c.answered]

    def of(self, route: str) -> list[Call]:
        return [c for c in self.calls if c.route == route]


class Timer:
    def __init__(self, seconds: float, fn) -> None:
        self.seconds, self.fn, self.cancelled, self.fired = seconds, fn, False, False

    def cancel(self) -> None:
        self.cancelled = True

    @property
    def pending(self) -> bool:
        return not self.cancelled and not self.fired

    def fire(self) -> None:
        assert self.pending
        self.fired = True
        self.fn()


class FakeTimers:
    def __init__(self) -> None:
        self.all: list[Timer] = []

    def later(self, seconds: float, fn) -> Timer:
        timer = Timer(seconds, fn)
        self.all.append(timer)
        return timer

    @property
    def pending(self) -> list[Timer]:
        return [t for t in self.all if t.pending]

    @property
    def seconds(self) -> list[float]:
        return [t.seconds for t in self.all]

    def fire_first(self) -> None:
        self.pending[0].fire()


class Env:
    def __init__(self, at: str = "2026-10-22T19:00:00Z", zone: str = LA, handler=None, cache=None, report=None,
                 journal=None) -> None:
        self.t = instant(at)
        self.zone = zone
        self.api = FakeApi(handler)
        self.timers = FakeTimers()
        self.model = TodayModel(self.api, lambda: self.t, lambda: self.zone, self.timers.later, plan_cache=cache,
                                report=report, journal=journal)
        self.model.clock_locale = HarborClock.fixed_locale


def plan_data(day: str, zone: str, blocks: list[str] | None = None) -> dict:
    return {"day": day, "timezone": zone, "generated_at": 1000, "revision": 3, "provisional": False, "warnings": [],
            "tasks": [], "blocks": [{"id": f"event-{i}", "title": title, "start": 1000.0, "kind": "calendar", "warnings": []}
                                    for i, title in enumerate(blocks or [])],
            "deadlines": [], "all_day": [], "unscheduled": [],
            "sources": {"calendar": {"ready": True, "last_sync": 1000, "reason": "Up to date"}},
            "preferences": {"start_minute": 540, "end_minute": 1080, "not_before": None}}


def good(call: Call, blocks: list[str] | None = None):
    return 200, plan_data(query(call.path, "day"), query(call.path, "timezone"), blocks or [])


def titles(model: TodayModel) -> list[str]:
    return [b.title for b in model.plan.blocks] if model.plan else []


# ---- refresh, cancellation and quiet retries ---------------------------------------------------------

def test_cancellation_keeps_the_plan_and_the_diagnostic():
    env = Env(handler=lambda c: good(c, ["Retained event"]))
    model = env.model
    model.refresh()
    env.api.handler = lambda c: HOLD
    for _ in range(2):
        job = model.refresh()
        job.cancel()
        env.api.held()[-1].answer(0)
        assert titles(model) == ["Retained event"] and model.error == ""
        assert model.diagnostic_snapshot().metadata["client_outcome"] == "completed", \
            "Cancellation must not replace a successful diagnostic with refresh_failed"
    empty = Env(handler=lambda c: HOLD)
    job = empty.model.refresh()
    job.cancel()
    empty.api.held()[-1].answer(0)
    assert empty.model.plan is None and empty.model.error == "", "Initial cancellation must not publish a cancelled page"


def test_concurrent_same_day_refreshes_share_one_request_and_cancelled_ones_publish_nothing():
    env = Env(handler=lambda c: good(c, ["Retained event"]))
    model = env.model
    model.refresh()
    env.api.handler = lambda c: HOLD
    first = model.refresh()
    assert len(env.api.held()) == 1
    model.refresh()
    assert len(env.api.held()) == 1, "Concurrent same-day refreshes must share one request"
    held = env.api.held()[0]
    first.cancel()
    held.answer(*good(held, ["Cancelled response"]))
    assert titles(model) == ["Retained event"] and model.error == "", \
        "A transport completing after cancellation cannot publish its response"


def test_a_mutation_read_supersedes_a_pre_write_read():
    env = Env(handler=lambda c: good(c, ["Retained event"]))
    model = env.model
    model.refresh()
    env.api.handler = lambda c: HOLD if c.method == "GET" else (200, {})
    stale = model.refresh()
    pre = env.api.held()[0]
    mutation = model.mutate("/assistant/today/tasks", "POST", {})
    follow = [c for c in env.api.held() if c is not pre][0]
    assert model.busy, "Mutation controls stay disabled during follow-up"
    pre.answer(0)
    assert stale.finished
    model.refresh()
    assert model.error == "", "An old read cannot clear or fail the mutation's new read"
    follow.answer(*good(follow, ["After edit"]))
    assert mutation.result is True and not model.busy and titles(model) == ["After edit"]


def test_quiet_retries_back_off_and_a_refusal_is_a_real_error():
    env = Env(handler=lambda c: good(c, ["After edit"]))
    model, timers = env.model, env.timers
    model.refresh()
    env.api.handler = lambda c: (0, None)
    model.refresh()
    assert titles(model) == ["After edit"] and model.error == "", "A timeout keeps the last good plan on screen and shows no error"
    assert model.transient_failures == 1 and model.outage_notice is None
    assert model.stale_notice is None and not model.plan_is_stale
    env.t += TodayModel.stale_after
    assert model.stale_notice.startswith("Harbor isn't answering right now. Showing your day as of ") and model.plan_is_stale
    assert timers.seconds == [1] and len(timers.pending) == 1, "The first retry comes after a second"
    env.api.handler = lambda c: good(c, ["Recovered"])
    timers.fire_first()
    assert titles(model) == ["Recovered"], "The retry reloads the day by itself"
    assert model.transient_failures == 0 and model.error == "" and not timers.pending
    assert model.stale_notice is None and not model.plan_is_stale, "a good read clears the stale notice"
    env.api.handler = lambda c: (0, None)
    model.refresh()
    assert titles(model) == ["Recovered"] and model.error == ""
    assert len(timers.pending) == 1, "A second failure retries again"
    env.api.handler = lambda c: (503, {"detail": "Today is unavailable"})
    timers.fire_first()
    assert len(timers.pending) == 1 and model.transient_failures == 2, "A 503 is also retried quietly"
    assert timers.seconds[-1] == 2 and model.error == "", "Retries back off"
    assert TodayModel.retry_delay(3) == 4 and TodayModel.retry_delay(9) == 15
    late_end = 1_800_000_000.0
    assert TodayModel.running_late_time(late_end - 3600, 15, late_end) == late_end - 2700
    assert TodayModel.running_late_time(late_end - 600, 15, late_end) == late_end, \
        "Running late is held to the day's end, so the service never refuses it"
    env.api.handler = lambda c: (409, {"detail": "Refresh before editing"})
    timers.fire_first()
    assert model.error == "Refresh before editing"
    assert model.plan is None and model.transient_failures == 0 and not timers.pending, \
        "Real failures still clear unsafe planner actions, once, without retrying"
    env.api.handler = lambda c: (200, {"day": 3})
    model.refresh()
    assert model.error == "Harbor couldn't read today's plan from its service.", "An unreadable reply is said plainly"


def test_the_loading_row_says_so_after_several_quiet_failures():
    env = Env(handler=lambda c: (0, None))
    model, timers = env.model, env.timers
    model.refresh()
    for attempt in range(2, 5):
        assert len(timers.pending) == 1, "Each failed start retries"
        timers.fire_first()
        assert model.transient_failures == attempt
    assert model.plan is None and model.error == "" and model.outage_notice == "Harbor is taking a while to start. Still trying…"
    assert len(timers.pending) == 1, "It keeps trying"
    env.api.handler = lambda c: good(c)
    timers.fire_first()
    assert model.plan is not None, "The day loads once the service answers"
    assert model.outage_notice is None and model.transient_failures == 0


def test_a_retry_that_was_cancelled_by_a_good_read_never_fires_a_second_read():
    env = Env(handler=lambda c: (0, None))
    env.model.refresh()
    retry = env.timers.pending[0]
    env.api.handler = lambda c: good(c)
    env.model.refresh()
    assert retry.cancelled and not env.timers.pending


# ---- the app's own loop ------------------------------------------------------------------------------

def loop_handler(counts: dict):
    def handle(call: Call):
        if call.route == "/assistant/today":
            counts["today"] += 1
            return good(call, ["Retained event"])
        if call.route == "/assistant/upcoming":
            counts["upcoming"] += 1
            return 200, {"commitments": []}
        counts["brief"] += 1
        return 404, {}
    return handle


def test_the_background_loop_reads_waits_and_follows_the_clock():
    counts = {"today": 0, "upcoming": 0, "brief": 0}
    env = Env(handler=loop_handler(counts))
    model, timers = env.model, env.timers
    cycles = []
    model.start_background_refresh(after_refresh=lambda: cycles.append(1))
    assert len(cycles) == 1 and len(timers.pending) == 1, "Background refresh must load without a mounted tab"
    assert counts == {"today": 1, "upcoming": 1, "brief": 1}
    assert timers.seconds == [30], "A loaded Brief waits the full interval"
    model.start_background_refresh()
    assert counts["today"] == 1 and len(timers.pending) == 1, "Reopening must not restart the loop or refetch"
    for tick in range(1, 5):
        env.t += 30
        timers.fire_first()
        assert len(cycles) == tick + 1 and len(timers.pending) == 1, "Each background tick must complete"
        assert counts["today"] == tick + 1
        assert counts["upcoming"] == (2 if tick == 4 else 1) and counts["brief"] == (2 if tick == 4 else 1), \
            "Supplementary Brief reads stay on the two-minute cadence"
    env.t = instant("2026-10-24T19:00:00Z")
    timers.fire_first()
    assert len(cycles) == 6 and model.plan.day == "2026-10-24" and counts["upcoming"] == 3 and counts["brief"] == 3, \
        "Background tick must reconcile a multi-day wake"
    model.select_date(instant("2026-10-20T19:00:00Z"))
    env.zone = "Asia/Tokyo"
    timers.fire_first()
    assert len(cycles) == 7
    assert model.plan.timezone == "Asia/Tokyo" and model.day == "2026-10-20" and not model.follows_today, \
        "Background refresh must preserve a manually selected civil day"
    assert counts["upcoming"] == 4 and counts["brief"] == 4, "Zone changes invalidate the slower Brief cadence"
    model.stop_background_refresh()
    assert not timers.pending
    assert counts["today"] == 7, "Stopping the app refresh must prevent another read"


def test_the_pace_is_fast_while_someone_looks_and_slow_when_away():
    Pace = DayRefreshPace
    assert Pace.active == 30 and Pace.away == 300 and Pace.away_after == 600
    assert Pace.interval(True, 86_400) == Pace.active, "An open Day is read every 30 s even when no one is typing"
    assert Pace.interval(False, 0) == Pace.active, "Input keeps the fast pace"
    assert Pace.interval(False, Pace.away_after - 1) == Pace.active
    assert Pace.interval(False, Pace.away_after) == Pace.away
    assert Pace.interval(False, 100_000) == Pace.away


def test_a_wake_reads_at_once_but_never_closer_than_the_floor():
    Pace = DayRefreshPace
    env = Env(at="2026-10-28T18:00:00Z")
    env.model.refresh_soon()  # before the loop starts: nothing to wake, nothing happens
    assert not env.api.calls
    reads = []
    held_read = {"next": False}

    def handler(call: Call):
        if call.route == "/assistant/today":
            reads.append(1)
            if held_read["next"]:
                held_read["next"] = False
                return HOLD
            return 200, plan_data(env.model.day, LA)
        if call.route == "/assistant/upcoming":
            return 200, {"commitments": []}
        return 404, {}
    env.api.handler = handler
    model, timers = env.model, env.timers
    notch_open = {"v": False}
    cadence = lambda: Pace.interval(notch_open["v"], 3600)  # noqa: E731
    model.start_background_refresh()
    assert len(reads) == 1 and len(timers.pending) == 1 and timers.seconds == [30], \
        "Without a cadence the loop keeps the 30 s interval"
    model.start_background_refresh(cadence=cadence)
    assert len(reads) == 1 and len(timers.pending) == 1, "A second start keeps one loop and takes the new cadence"

    # A wake ends the wait now, but two reads never start closer than the floor.
    env.t += 4
    model.refresh_soon()
    assert timers.seconds[-1] == 6 and len(timers.pending) == 1, "A wake cuts the wait short and owes the rest of the floor"
    assert len(reads) == 1, "The floor holds the read a few seconds, it does not drop it"
    model.refresh_soon()
    assert len(reads) == 1 and len(timers.pending) == 1, "A second wake during the floor changes nothing"
    timers.fire_first()
    assert len(reads) == 2 and timers.seconds[-1] == 300 and len(timers.pending) == 1, \
        "Away and closed, the next wait is five minutes"

    # Opening the Day reads at once, with no floor owed after a quiet spell.
    env.t += 60
    notch_open["v"] = True
    model.refresh_soon(if_older_than=Pace.wake_floor)
    assert len(reads) == 3 and timers.seconds[-1] == 30 and len(timers.pending) == 1, \
        "Opening the Day reads now and goes back to 30 s"
    model.refresh_soon(if_older_than=Pace.wake_floor)
    assert len(reads) == 3 and len(timers.pending) == 1 and timers.seconds[-1] == 30, "A read that just began is fresh enough"

    # A change that arrives mid-read is not lost: one more read follows it.
    env.t += 60
    held_read["next"] = True
    model.refresh_soon()
    assert len(reads) == 4 and len(env.api.held()) == 1, "The wake starts a read that is still in flight"
    model.refresh_soon()
    env.t += 1
    env.api.held()[0].answer(200, plan_data(model.day, LA))
    assert timers.seconds[-1] == 9 and len(timers.pending) == 1, "The finished read hands straight to the floor, not to a long wait"
    timers.fire_first()
    assert len(reads) == 5 and timers.seconds[-1] == 30 and len(timers.pending) == 1, "One more read follows"

    # Stopping ends the loop and a later wake does nothing.
    model.stop_background_refresh()
    assert not timers.pending, "Stopping ends the wait"
    model.refresh_soon()
    assert len(reads) == 5 and not timers.pending, "A stopped loop does not read again"


def test_a_loop_read_cancelled_by_stop_publishes_nothing():
    env = Env(handler=lambda c: HOLD)
    env.model.start_background_refresh()
    held = env.api.held()[0]
    env.model.stop_background_refresh()
    held.answer(*good(held, ["Late"]))
    assert env.model.plan is None and not env.timers.pending


def test_an_empty_screen_waits_three_seconds_not_the_whole_interval():
    env = Env(handler=lambda c: (0, None))
    env.model.start_background_refresh()
    assert 3.0 in env.timers.seconds


# ---- the summary the service kept --------------------------------------------------------------------

def test_the_stored_brief_is_read_for_today_forgotten_on_404_and_kept_through_other_failures():
    now = 1_800_043_200.0  # noon, 2027-01-15, Los Angeles
    status = {"v": 200}

    def handler(call: Call):
        if status["v"] == 200:
            return 200, {"text": "**Keeping in mind**\n- PA 2", "composed_at": 1800039600, "part_of_day": "morning"}
        return status["v"], {"detail": "no composed summary for that day"}
    env = Env(handler=handler)
    env.t = now
    model = env.model
    assert not model.stored_brief_checked, "unknown until asked"
    model.refresh_stored_brief()
    assert model.stored_brief_checked and model.stored_brief.text == "**Keeping in mind**\n- PA 2" and model.stored_brief.day == "2027-01-15"
    assert "/assistant/daily_summary/latest?day=2027-01-15" in env.api.calls[-1].path
    status["v"] = 500
    model.refresh_stored_brief()
    assert model.stored_brief is not None, "a failed read keeps the summary read before"
    status["v"] = 404
    model.refresh_stored_brief()
    assert model.stored_brief is None, "none composed today: forgotten"


def test_the_summary_schedule_is_read_and_a_failure_keeps_it():
    now = 1_800_043_200.0
    reply = {"status": 200, "body": {"times": {"morning": 7, "evening": 18}, "first_brief_building": True}}
    env = Env(handler=lambda c: (reply["status"], reply["body"]))
    env.t = now
    model = env.model
    assert model.brief_schedule is None, "no schedule until read"
    model.refresh_brief_schedule()
    assert model.brief_schedule == BriefSchedule(morning=7, evening=18, building_first=True), "the schedule is read"
    reply["status"] = 500
    model.refresh_brief_schedule()
    assert model.brief_schedule.building_first is True, "a failed read keeps the schedule read before"
    reply["status"], reply["body"] = 200, {"times": {"morning": 7, "evening": 18}}
    model.refresh_brief_schedule()
    assert model.brief_schedule == BriefSchedule(morning=7, evening=18), "the first Brief came: no longer building"
    assert {c.route for c in env.api.calls} == {"/assistant/summary_schedule"}
    reply["body"] = {"times": {"morning": 13, "evening": 18}}
    model.refresh_brief_schedule()
    assert model.brief_schedule == BriefSchedule(morning=7, evening=18), "hours outside their half of the day are no schedule"


@pytest.mark.parametrize("old_status", [200, 404])
def test_a_delayed_summary_of_yesterday_never_overwrites_today(old_status: int):
    env = Env(at="2026-10-23T06:59:00Z")
    held: dict = {}

    def handler(call: Call):
        if query(call.path, "day") == "2026-10-22":
            held["call"] = call
            return HOLD
        return 200, {"text": "Today's brief", "composed_at": env.t}
    env.api.handler = handler
    env.model.refresh_stored_brief()
    assert "call" in held, "Yesterday's summary read must be held"
    env.t = instant("2026-10-23T07:01:00Z")
    env.model.refresh_stored_brief()
    held["call"].answer(old_status, {"text": "Yesterday's brief", "composed_at": env.t - 120})
    assert env.model.stored_brief.text == "Today's brief" and env.model.stored_brief.day == "2026-10-23", \
        "A delayed old-day success or 404 cannot overwrite today's summary"


def test_a_summary_with_nothing_readable_still_settles_the_note():
    env = Env(handler=lambda c: (200, {"text": " "}))
    env.model.refresh_stored_brief()
    assert env.model.stored_brief is None and not env.model.stored_brief_checked
    env.api.handler = lambda c: (0, None)
    env.model.refresh_stored_brief()
    assert env.model.stored_brief_checked, "any answer settles it, a service that can't say included"


def test_upcoming_keeps_the_last_reply_and_publishes_only_a_new_one():
    reply = {"v": (200, {"commitments": [{"title": "Dentist"}]})}
    env = Env(handler=lambda c: reply["v"])
    changes = []
    env.model.on_change(lambda: changes.append(1))
    env.model.refresh_upcoming()
    assert env.model.upcoming_reply == {"commitments": [{"title": "Dentist"}]} and len(changes) == 1
    env.model.refresh_upcoming()
    assert len(changes) == 1, "the same reply again redraws nothing"
    reply["v"] = (500, {})
    env.model.refresh_upcoming()
    assert env.model.upcoming_reply is not None, "a failed read keeps the reply"
    for odd in ({"commitments": "no"}, {"commitments": [1]}, [1]):
        reply["v"] = (200, odd)
        env.model.refresh_upcoming()
        assert env.model.upcoming_reply == {"commitments": [{"title": "Dentist"}]}
    assert env.api.calls[0].path == "/assistant/upcoming?days=7"


# ---- study blocks --------------------------------------------------------------------------------------

def test_study_block_calendar_requests():
    env = Env(at="2026-11-14T20:00:00Z")
    reply = {"v": (200, {"ok": True, "status": "succeeded", "block_id": "b", "source_id": "ev-7"})}
    env.api.handler = lambda c: reply["v"]
    model = env.model
    added = model.study_block_calendar(BlockOperation.ADD, "study-block:canvas:12/3").result
    assert added == BlockOutcomeSucceeded("ev-7"), "add succeeds with the event id"
    add = env.api.calls[-1]
    assert add.method == "POST" and add.path == "/study/blocks/study-block%3Acanvas%3A12%2F3/add" and StudyBlockCalendar.timeout == 60
    assert add.body == {"day": "2026-11-14", "timezone": LA} and add.body["day"] == model.day, \
        "add sends the day and zone /assistant/today is read with"
    reply["v"] = (200, {"ok": True, "status": "succeeded"})
    model.study_block_calendar(BlockOperation.UNDO, "study-block:canvas:12/3")
    undo = env.api.calls[-1]
    assert undo.method == "POST" and undo.path.endswith("/undo") and undo.body == {}, "undo: POST with {}"
    reply["v"] = (404, {"detail": "Not Found"})
    assert model.study_block_calendar(BlockOperation.ADD, "study-block:x").result == BlockOutcomeRouteMissing(), "an older service: 404"
    reply["v"] = (0, None)
    assert model.study_block_calendar(BlockOperation.ADD, "study-block:x").result == BlockOutcomeFailed(StudyBlockCalendar.fallback_error), \
        "a transport error reads the fallback"


# ---- the kept plan on disk ---------------------------------------------------------------------------

def test_disk_cache_writes_are_private_and_say_why_they_kept_nothing(tmp_path: Path):
    folder = tmp_path / "home"
    folder.mkdir(mode=0o700)
    cache = DayPlanDiskCache(folder, lambda: True)
    cache.save(b'{"a":1}')
    cache.flush()
    assert Path(cache.url).read_bytes() == b'{"a":1}', f"A save keeps the reply's bytes ({DayPlanDiskCache.last_failure_reason()})"
    assert DayPlanDiskCache.last_failure_reason() is None, "A kept plan leaves no failure behind"
    assert stat.S_IMODE(Path(cache.url).stat().st_mode) == 0o600 and stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert [p.name for p in folder.iterdir()] == [DayPlanDiskCache.file_name], "no temporary file is left"

    # A missing folder is never created, and says so.
    missing = DayPlanDiskCache(folder / "absent", lambda: True)
    missing.save(b"{}")
    assert not (folder / "absent").exists(), "The home is never created"
    assert "missing" in DayPlanDiskCache.last_failure_reason()

    # A folder that cannot be written keeps the last plan and logs why.
    folder.chmod(0o500)
    try:
        import os
        if os.geteuid() != 0:
            cache.save(b'{"b":2}')
            assert Path(cache.url).read_bytes() == b'{"a":1}', "The last kept plan stays"
            assert "cannot create" in DayPlanDiskCache.last_failure_reason(), "The refused write is logged"
    finally:
        folder.chmod(0o700)

    # An oversized reply is not kept, and says so.
    cache.save(bytes(DayPlanDiskCache.max_bytes + 1))
    assert "over" in DayPlanDiskCache.last_failure_reason(), "An oversized reply is logged"
    assert Path(cache.url).read_bytes() == b'{"a":1}'
    cache.save(b'{"c":3}')
    assert DayPlanDiskCache.last_failure_reason() is None, "A good save clears the failure"


def test_the_kept_plan_stands_in_until_this_launch_reads_one(tmp_path: Path):
    (tmp_path / "home").mkdir(mode=0o700)
    cache = DayPlanDiskCache(tmp_path / "home", lambda: True)
    stamp = {"v": 1000.0}

    def reply(call: Call, blocks: list[str]):
        stamp["v"] += 30  # each read differs from the last in what the service always changes
        day = query(call.path, "day") if "?" in call.path else "2026-10-22"
        zone = query(call.path, "timezone") if "?" in call.path else LA
        body = plan_data(day, zone, blocks)
        body["generated_at"] = stamp["v"]
        body["trace_id"] = "%032x" % int(stamp["v"])
        return 200, body
    down = lambda c: (0, None)  # noqa: E731

    # No kept plan: nothing to show, and the Day says it is loading (no error, no plan).
    first = Env(handler=down, cache=cache)
    assert first.model.saved_plan is None and first.model.plan is None, "No kept plan means no stand-in"
    first.model.refresh()
    assert first.model.plan is None and first.model.error == "" and first.model.saved_plan is None, \
        "A service still starting shows the loading row, never an empty or failed day"

    # A good read is kept for the next launch.
    first.api.handler = lambda c: reply(c, ["Invented standup"])
    first.model.refresh()
    assert titles(first.model) == ["Invented standup"], "The read is shown"
    assert Path(cache.url).exists(), f"Today's plan is kept on disk ({DayPlanDiskCache.last_failure_reason()})"
    assert DayPlanDiskCache.last_failure_reason() is None
    assert stat.S_IMODE(Path(cache.url).stat().st_mode) == 0o600, "The kept plan is readable by its owner only"

    # The next launch: the kept plan is there at once, before any read.
    relaunch = Env(handler=down, cache=cache)
    assert relaunch.model.saved_plan.blocks[0].title == "Invented standup" and relaunch.model.plan is None, \
        "The kept plan stands in, and is never taken for this launch's read"
    for _ in range(4):
        relaunch.model.refresh()
        while relaunch.timers.pending:
            relaunch.timers.pending[0].cancel()
    assert relaunch.model.saved_plan is not None and relaunch.model.error == "", "Quiet failures keep the stand-in up"
    assert relaunch.model.outage_notice is None or relaunch.model.plan is None
    relaunch.api.handler = lambda c: reply(c, ["Invented standup", "Invented review"])
    relaunch.model.refresh()
    assert relaunch.model.saved_plan is None and len(relaunch.model.plan.blocks) == 2, "This launch's read replaces the stand-in"

    # Another day or zone never shows the kept plan.
    assert Env(at="2026-10-23T19:00:00Z", handler=down, cache=cache).model.saved_plan is None, \
        "Yesterday's kept plan is never shown as today's"
    assert Env(zone="Asia/Tokyo", handler=down, cache=cache).model.saved_plan is None, "A kept plan for another zone is never shown"
    picking = Env(handler=down, cache=cache)
    picking.model.select_date(instant("2026-10-24T19:00:00Z"))
    assert picking.model.saved_plan is None, "Another picked day shows no kept plan"
    # A damaged file is no plan.
    Path(cache.url).write_bytes(b"{not json")
    assert Env(handler=down, cache=cache).model.saved_plan is None, "An unreadable kept plan is ignored"
    # No cache passed: nothing is kept.
    elsewhere = Env(handler=lambda c: reply(c, ["Invented"]))
    elsewhere.model.refresh()
    assert Path(cache.url).read_bytes() == b"{not json", "Checks and QA never write the app's kept plan"

    # Unchanged reads: published once, not on every read.
    blocks = ["Invented standup"]
    quiet = Env(handler=lambda c: reply(c, blocks), cache=cache)
    changes, plans = [], []
    quiet.model.on_change(lambda: changes.append(1))
    quiet.model.on_change(lambda: plans.append(quiet.model.plan) if not plans or plans[-1] is not quiet.model.plan else None)
    for _ in range(10):
        quiet.model.refresh()
        quiet.t += 10
    assert len(plans) == 1 and len(changes) == 1, f"Ten reads with nothing new publish once (were {len(plans)}, {len(changes)})"
    assert quiet.model.last_refreshed == quiet.t - 10, "An unchanged read still counts as a refresh"
    shown_at = quiet.model.plan.generated_at
    quiet.t += TodayModel.republish_after
    quiet.model.refresh()
    assert len(plans) == 2 and quiet.model.plan.generated_at != shown_at, \
        "An unchanged plan is published again after republish_after, so its time stays current"
    blocks.append("Invented lab")
    quiet.model.refresh()
    assert len(plans) == 3 and len(quiet.model.plan.blocks) == 2, "A read with something new is published at once"
    quiet.model.mutate("/assistant/today/tasks", "POST", {})
    assert len(plans) == 4, "The read after a change is always published"
    quiet.model.capture_planner_details = True
    quiet.model.refresh()
    assert len(plans) == 5, "A debug read is always published"


def test_a_new_marker_alone_does_not_publish_the_plan_again():
    """`marker` says what the service built the plan from (service/assistant/day_changes.py). It can
    differ when the plan does not: after a service restart, say. Only a different plan is published."""
    blocks, reads = ["Invented standup"], []

    def handler(call: Call):
        reads.append(call)
        return 200, {**plan_data(query(call.path, "day"), query(call.path, "timezone"), blocks), "marker": f"1.made-up-{len(reads)}."}

    env = Env(handler=handler)
    env.model.refresh()
    changes = []
    env.model.on_change(lambda: changes.append(1))
    env.t += 10
    env.model.refresh()
    assert len(reads) == 2 and not changes, "the same plan with another marker redraws nothing"
    blocks.append("Invented lab")
    env.t += 10
    env.model.refresh()
    assert len(changes) == 1 and len(env.model.plan.blocks) == 2, "a plan with something new still shows at once"


# ---- kept days and the week's prefetch ---------------------------------------------------------------

WEEK = ["2026-10-18", "2026-10-19", "2026-10-20", "2026-10-21", "2026-10-22", "2026-10-23", "2026-10-24"]


def test_a_prefetched_day_shows_at_once_and_a_change_clears_every_kept_day():
    reads: dict[str, int] = {}
    named: dict[str, str] = {}
    failing: set[str] = set()

    def handler(call: Call):
        day = query(call.path, "day") if "?" in call.path else "2026-10-22"
        reads[day] = reads.get(day, 0) + 1
        if day in failing:
            return 0, None
        return 200, plan_data(day, LA, [named.get(day, f"Invented block {day}")])
    env = Env(handler=handler)
    model = env.model
    model.refresh()
    assert model.current_plan.day == "2026-10-22", "Today is read first"

    # The week's other days are read once each, never today again.
    failing.add("2026-10-24")
    model.prefetch_days(WEEK)
    assert all(reads[d] == 1 for d in WEEK), "The prefetch reads each other day once and never the day shown"
    assert not model.has_kept_day("2026-10-24") and model.has_kept_day("2026-10-20"), "A failed prefetch keeps nothing"
    model.prefetch_days(WEEK)
    assert reads["2026-10-20"] == 1, "A day read moments ago is not read again"
    failing.clear()

    # The tap: the day is on screen before any read, live (no stand-in).
    model.select_date(instant("2026-10-20T19:00:00Z"))
    assert model.current_plan.day == "2026-10-20" and model.current_plan.blocks[0].title == "Invented block 2026-10-20", \
        "A prefetched day shows at once"
    assert model.saved_plan is None and model.error == "", "Nothing faded, nothing failed"
    shown_at = model.current_plan.generated_at
    changes = []
    model.on_change(lambda: changes.append(1))
    model.refresh()
    assert reads["2026-10-20"] == 2 and model.current_plan.generated_at == shown_at, \
        "The day is read again, and an unchanged reply is not swapped in"
    assert not changes, "nothing is published for an unchanged read"

    # Another kept day that changed meanwhile: shown at once, then swapped.
    named["2026-10-21"] = "Invented block moved"
    model.select_date(instant("2026-10-21T19:00:00Z"))
    assert model.current_plan.blocks[0].title == "Invented block 2026-10-21", "The kept day stands in at once"
    model.refresh()
    assert model.current_plan.blocks[0].title == "Invented block moved", "A changed day is swapped in after its read"

    # A day never read still loads (no kept plan to show).
    model.select_date(instant("2026-10-24T19:00:00Z"))
    assert model.current_plan is None, "A day not kept waits for its read"
    model.refresh()
    assert model.current_plan.day == "2026-10-24", "Then it shows"

    # A change the person makes forgets every kept day.
    model.mutate("/assistant/today/tasks", "POST", {})
    assert not model.has_kept_day("2026-10-20") and not model.has_kept_day("2026-10-21"), "A change clears the kept days"
    model.select_date(instant("2026-10-20T19:00:00Z"))
    assert model.current_plan is None, "After a change, a day is read before it is shown"
    model.refresh()

    # A kept day too old is not shown as live.
    model.prefetch_days(WEEK)
    assert model.has_kept_day("2026-10-23"), "Prefetched again after the change"
    env.t += TodayModel.kept_day_max_age + 1
    assert not model.has_kept_day("2026-10-23"), "A kept day expires"
    model.select_date(instant("2026-10-23T19:00:00Z"))
    assert model.current_plan is None, "An expired kept day waits for its read"
    model.refresh()


def test_the_kept_days_hold_at_most_eight():
    env = Env(handler=lambda c: good(c))
    days = [f"2026-11-{n:02d}" for n in range(1, 12)]
    env.model.prefetch_days(days)
    assert sum(env.model.has_kept_day(d) for d in days) == TodayModel.kept_day_limit
    assert not env.model.has_kept_day("2026-11-01") and env.model.has_kept_day("2026-11-11")


def due_plan(day: str, items: list[str], due: float) -> dict:
    body = plan_data(day, LA)
    body["workspace"] = {
        "attention": [{"id": f"att-{i}", "source": "email", "title": item, "reason": "Due today", "quote": "", "due_ts": due,
                       "priority": 1, "reference": f"ref-{i}", "suggested_minutes": 15, "needs_review": False}
                      for i, item in enumerate(items)],
        "attention_omitted": 0, "source_coverage": [], "proposed_plan": {"blocks": [], "unscheduled": [], "warnings": []}}
    return body


def test_the_due_badge_comes_from_the_kept_plan_and_is_never_zeroed(tmp_path: Path):
    due = instant("2026-10-22T23:00:00Z")
    (tmp_path / "home").mkdir(mode=0o700)
    cache = DayPlanDiskCache(tmp_path / "home", lambda: True)
    cache.save(json.dumps(due_plan("2026-10-22", ["Invented reply to Dana", "Invented form for Ola"], due)))
    replies: list[dict] = []
    env = Env(handler=lambda c: HOLD, cache=cache)
    model = env.model
    assert model.current_plan is None and model.due_today_count == 2, \
        f"The first frame shows the kept count before any read ({model.due_today_count})"

    def release():
        call = env.api.held()[-1]
        call.answer(200, replies.pop(0))
    # The reload: the count holds while the read is in flight, then stays.
    replies.append(due_plan("2026-10-22", ["Invented reply to Dana", "Invented form for Ola"], due))
    model.refresh()
    assert model.due_today_count == 2, "A reload in flight never zeroes the count"
    release()
    assert model.current_plan is not None and model.due_today_count == 2, "The same count after the read"

    # Another day picked in the week row: still today's count, before and after its read.
    model.select_date(instant("2026-10-20T19:00:00Z"))
    assert model.due_today_count == 2, "Another day shown keeps today's count"
    replies.append(due_plan("2026-10-20", [], due))
    model.refresh()
    release()
    assert model.current_plan.day == "2026-10-20" and model.due_today_count == 2, "Another day's read never changes it"

    # Back to today with a new item: the fresh read says 3.
    model.return_to_today()
    assert model.due_today_count == 2, "Back on today, the count holds until the read"
    replies.append(due_plan("2026-10-22", ["Invented reply to Dana", "Invented form for Ola", "Invented call"], due))
    model.refresh()
    release()
    assert model.due_today_count == 3, "A fresh read of today changes the count"

    # The day turns: yesterday's count is not today's.
    env.t = instant("2026-10-23T19:00:00Z")
    assert model.due_today_count == 0, "A new day shows no count until it is read"


def test_kept_day_races():
    due = instant("2026-10-22T23:00:00Z")
    titles_by_day: dict[str, str] = {}
    today_items = ["Invented reply to Dana", "Invented form for Ola"]
    hold = {"day": None, "write": False}

    def handler(call: Call):
        if call.method == "POST":
            if hold["write"]:
                hold["write"] = False
                return HOLD
            return 200, {}
        day = query(call.path, "day") if "?" in call.path else "2026-10-22"
        title = titles_by_day.get(day, f"Invented block {day}")  # read when the request is made
        if hold["day"] == day:
            hold["day"] = None
            call.reply = lambda: (200, today_body(day, title))  # type: ignore[attr-defined]
            return HOLD
        return 200, today_body(day, title)

    def today_body(day: str, title: str) -> dict:
        body = plan_data(day, LA, [title])
        if day == "2026-10-22":
            body = due_plan(day, today_items, due)
            body["blocks"] = plan_data(day, LA, [title])["blocks"]
        return body
    env = Env(handler=handler)
    model = env.model
    model.refresh()

    # 1. A prefetch begun before a change, answering while it is written, is not kept; nor is one begun
    # while the change is being written.
    hold["day"] = "2026-10-20"
    early = model.prefetch_days(["2026-10-20"])
    prefetch_first = env.api.held()[0]
    hold["write"] = True
    change = model.mutate("/assistant/today/tasks", "POST", {})
    write_held = [c for c in env.api.held() if c.method == "POST"][0]
    prefetch_first.answer(*prefetch_first.reply())
    assert early.finished
    assert not model.has_kept_day("2026-10-20"), "A prefetch begun before a change is not kept"
    model.prefetch_days(["2026-10-21"])  # begun and answered during the write
    assert not model.has_kept_day("2026-10-21"), "A prefetch during a change is not kept"
    write_held.answer(200, {})
    assert change.result is True
    assert sum(1 for c in env.api.calls if c.method == "POST") == 1, "The change was written"
    model.prefetch_days(["2026-10-20"])
    assert model.has_kept_day("2026-10-20"), "After the change, a prefetch is kept again"

    # 2. A late prefetch never replaces a newer read of its day.
    env.t += TodayModel.prefetch_fresh_for + 1
    titles_by_day["2026-10-20"] = "Invented old"
    hold["day"] = "2026-10-20"
    late = model.prefetch_days(["2026-10-20"])
    prefetch_held = [c for c in env.api.held()][0]  # in flight, with the old title
    titles_by_day["2026-10-20"] = "Invented new"
    model.select_date(instant("2026-10-20T19:00:00Z"))
    model.refresh()  # a newer read of the day, shown
    assert model.current_plan.blocks[0].title == "Invented new", "The day's own read shows"
    model.return_to_today()  # the day is left again
    prefetch_held.answer(*prefetch_held.reply())
    assert late.finished
    model.select_date(instant("2026-10-20T19:00:00Z"))
    assert model.current_plan.blocks[0].title == "Invented new", "The late prefetch lost to the newer read"
    model.refresh()

    # 3. Marked done while another day is shown: today's count follows.
    assert model.due_today_count == 2, "Today's count before the change"
    today_items[:] = ["Invented form for Ola"]
    model.mutate("/assistant/today/tasks/x", "PATCH", {})
    assert model.current_plan.day == "2026-10-20" and model.due_today_count == 1, \
        f"A change on another day updates today's count ({model.due_today_count})"
    assert env.api.calls[-3].method == "PATCH" or any(c.method == "PATCH" for c in env.api.calls)


def test_a_prefetch_stops_when_the_zone_changes_or_capture_is_on():
    env = Env(handler=lambda c: good(c))
    env.model.capture_planner_details = True
    env.model.prefetch_days(WEEK)
    assert not env.api.calls
    env.model.capture_planner_details = False
    env.zone = "Asia/Tokyo"
    job = env.model.prefetch_days(["2026-10-20"])
    assert job.finished and env.api.calls[-1].path.endswith("timezone=Asia/Tokyo")


# ---- the week row --------------------------------------------------------------------------------------

def week_body(start: str, zone: str, days: list[str]) -> dict:
    return {"start": start, "timezone": zone,
            "days": [{"day": d, "calendar_ready": False} for d in days]}


def test_the_week_is_read_once_per_week_zone_and_revision():
    days = ["2026-10-18", "2026-10-19", "2026-10-20", "2026-10-21", "2026-10-22", "2026-10-23", "2026-10-24"]
    answers = {"v": (200, week_body("2026-10-18", LA, days))}
    env = Env(handler=lambda c: answers["v"])
    model = env.model
    model.refresh_week("2026-10-18", days, 3)
    assert env.api.calls[-1].path == f"/assistant/today/week?start=2026-10-18&timezone={LA}"
    assert model.week_reply_for("2026-10-18").start == "2026-10-18" and model.week_reply_for("2026-10-25") is None
    model.refresh_week("2026-10-18", days, 3)
    assert len(env.api.calls) == 1, "one read per week, zone and revision"
    model.refresh_week("2026-10-18", days, 4)
    assert len(env.api.calls) == 2, "a new revision reads again"
    answers["v"] = (500, {})
    model.refresh_week("2026-10-18", days, 5)
    model.refresh_week("2026-10-18", days, 5)
    assert len(env.api.calls) == 4 and model.week_reply is not None, "a passing failure is asked again and keeps the reply"
    answers["v"] = (404, {"detail": "Not Found"})
    model.refresh_week("2026-10-18", days, 6)
    model.refresh_week("2026-10-18", days, 6)
    assert len(env.api.calls) == 5, "a service without the route is asked once"
    answers["v"] = (200, week_body("2026-10-11", LA, days))
    model.refresh_week("2026-10-18", days, 7)
    assert model.week_reply.start == "2026-10-18", "a reply for another week is no data"
    env.zone = "Asia/Tokyo"
    assert model.week_reply_for("2026-10-18") is None, "the Day reads it only for its own zone"


def test_the_week_row_keeps_its_form_for_an_opening_of_the_day():
    env = Env()
    model = env.model
    assert model.week_row_latched("2026-10-18") is None
    assert model.week_row_full("2026-10-18", True) is True
    assert model.week_row_full("2026-10-18", False) is True, "the form chosen at the first frame stays"
    assert model.week_row_latched("2026-10-18") is True and model.week_row_latched("2026-10-25") is None
    assert model.week_row_full("2026-10-25", False) is False
    model.week_row_closed()
    assert model.week_row_latched("2026-10-25") is None
    assert model.week_row_full("2026-10-25", True) is True


# ---- the day's own clock and the changes the person makes --------------------------------------------

def test_labels_and_the_clock():
    env = Env(at="2026-09-24T19:00:00Z")
    env.model.clock_locale = HarborClock.fixed_locale
    assert env.model.clock(instant("2026-09-24T07:00:00Z")) == "12:00 AM"
    assert env.model.clock(instant("2026-09-24T19:05:00Z")) == "12:05 PM"
    assert env.model.clock(instant("2026-09-24T22:05:00Z")) == "3:05 PM"
    us = HarborClock.fixed_locale
    assert TodayModel.working_hour_label(0, us) == "12:00 AM"
    assert TodayModel.working_hour_label(12, us) == "12:00 PM"
    assert TodayModel.working_hour_label(18, us) == "6:00 PM"
    assert TodayModel.working_hour_label(24, us) == "12:00 AM (next day)"


def test_default_deadlines_use_the_next_civil_midnight():
    assert TodayModel.default_deadline("2026-03-08", LA) == instant("2026-03-09T07:00:00Z"), \
        "Spring-forward deadline must use the next civil midnight after a 23-hour day"
    assert TodayModel.default_deadline("2026-11-01", LA) == instant("2026-11-02T08:00:00Z"), \
        "Fall-back deadline must use the next civil midnight after a 25-hour day"
    assert TodayModel.default_deadline("2026-09-24", "Asia/Tokyo") == instant("2026-09-24T15:00:00Z"), "Deadline must use the task's zone"
    assert TodayModel.default_deadline("soon", LA) is None and TodayModel.default_deadline("2026-09", LA) is None
    # The day a clock change skips midnight on (Havana moves 00:00 to 01:00): the day starts at 01:00.
    havana = ZoneInfo("America/Havana")
    assert TodayModel.default_deadline("2026-03-08", "America/Havana") == datetime(2026, 3, 9, 0, 0, tzinfo=havana).timestamp()
    # The day's length from its own midnights.
    env = Env(at="2026-03-08T20:00:00Z")
    assert (env.model.day_interval.end - env.model.day_interval.start) == 23 * 3600
    env = Env(at="2026-11-01T20:00:00Z")
    assert (env.model.day_interval.end - env.model.day_interval.start) == 25 * 3600


def test_the_deadline_draft_follows_the_day_shown():
    la = ZoneInfo(LA)
    now = instant("2026-09-24T19:00:00Z")
    env = Env(at="2026-09-24T19:00:00Z")
    draft = TodayDeadlineDraft()
    env.model.select_date(instant("2026-09-25T19:00:00Z"))
    draft.set_enabled(True, env.model.day, env.model.timezone)
    assert draft.date == instant("2026-09-26T07:00:00Z")
    env.model.return_to_today()
    draft.rebase_default(env.model.day, env.model.timezone)
    assert env.model.day == "2026-09-24" and draft.date == instant("2026-09-25T07:00:00Z"), \
        "Today button must rebase an untouched default deadline to today's ending midnight"
    sent = {"calls": []}

    def handler(call: Call):
        sent["calls"].append(call)
        return good(call) if call.method == "GET" else (200, None)
    env.api.handler = handler
    assert env.model.add("Today task", "task", 30, 2, draft.selected_date).result is True
    post = next(c for c in sent["calls"] if c.method == "POST")
    assert post.body["day"] == "2026-09-24" and post.body["due_ts"] == instant("2026-09-25T07:00:00Z"), \
        "Task day and default deadline must stay aligned after returning to Today"
    del la, now


def test_a_chosen_deadline_survives_day_zone_and_clock_changes():
    env = Env(at="2026-09-24T19:00:00Z")
    model = env.model
    draft = TodayDeadlineDraft()
    draft.set_enabled(True, model.day, model.timezone)
    chosen = 1_790_281_800.0
    draft.select_date(chosen)
    draft.set_enabled(False, model.day, model.timezone)
    draft.set_enabled(True, model.day, model.timezone)
    assert draft.date == chosen and not draft.uses_default, "Toggling a manually selected deadline off and on must preserve it"
    posts: list[Call] = []

    def handler(call: Call):
        if call.method == "POST":
            posts.append(call)
            return 200, None
        return good(call)
    env.api.handler = handler
    assert model.add("Manual deadline", "task", 30, 2, draft.selected_date).result is True
    assert posts[0].body["due_ts"] == chosen, "Adding after toggling the deadline off and on must save the chosen instant"
    draft.set_enabled(False, model.day, model.timezone)
    model.select_date(instant("2026-09-25T19:00:00Z"))
    draft.rebase_default(model.day, model.timezone)
    env.zone = "Asia/Tokyo"
    assert model.reconcile_clock()
    draft.rebase_default(model.day, model.timezone)
    env.t = instant("2026-09-25T19:00:00Z")
    model.return_to_today()
    draft.rebase_default(model.day, model.timezone)
    draft.set_enabled(True, model.day, model.timezone)
    assert draft.date == chosen and not draft.uses_default, "Manual deadline must survive day, timezone, and clock changes while disabled"
    assert draft.reset_to_default(model.day, model.timezone) and draft.date == TodayModel.default_deadline(model.day, model.timezone) \
        and draft.uses_default, "Explicit reset must restore the current day's automatic default"


def test_an_untouched_default_deadline_tracks_day_zone_and_clock_while_disabled():
    env = Env(at="2026-09-24T19:00:00Z")
    model = env.model
    draft = TodayDeadlineDraft()
    draft.set_enabled(True, model.day, model.timezone)
    draft.set_enabled(False, model.day, model.timezone)
    model.select_date(instant("2026-09-25T19:00:00Z"))
    draft.rebase_default(model.day, model.timezone)
    assert draft.date == instant("2026-09-26T07:00:00Z"), "Automatic default must track a selected-day change while disabled"
    env.zone = "Asia/Tokyo"
    assert model.reconcile_clock()
    draft.rebase_default(model.day, model.timezone)
    assert draft.date == instant("2026-09-25T15:00:00Z"), "Automatic default must track a timezone change while disabled"
    env.t = instant("2026-09-25T19:00:00Z")
    model.return_to_today()
    draft.rebase_default(model.day, model.timezone)
    assert model.day == "2026-09-26" and draft.date == instant("2026-09-26T15:00:00Z"), \
        "Automatic default must track a clock-day change while disabled"
    draft.set_enabled(True, model.day, model.timezone)
    assert draft.date == instant("2026-09-26T15:00:00Z") and draft.uses_default, "Re-enabling must retain the rebased automatic default"


def test_add_replan_and_edit_send_the_service_what_it_expects():
    env = Env(at="2026-09-24T19:00:00Z")
    model = env.model
    fixture = plan_data("2026-09-24", LA)
    env.api.handler = lambda c: (200, fixture)
    model.refresh()
    assert model.plan.revision == 3
    assert query(env.api.calls[0].path, "timezone") == LA and model.day == "2026-09-24"
    assert model.add("Study", "study", 45, 1, None).result is True
    post = next(c for c in env.api.calls if c.method == "POST")
    assert post.path == "/assistant/today/tasks" and post.body["duration_minutes"] == 45 and post.body["day"] == "2026-09-24"
    assert post.body["timezone"] == LA and post.body["kind"] == "study" and post.body["priority"] == 1
    assert "due_ts" not in post.body and "pinned_start" not in post.body and "origin_ts" not in post.body and "covers" not in post.body
    default_due = TodayModel.default_deadline("2026-09-24", LA)
    assert model.add("Project", "project", 45, 2, default_due, pinned=1000.0, origin=900.0, covers=["a", "b"]).result is True
    due_post = [c for c in env.api.calls if c.method == "POST"][-1]
    assert due_post.body["due_ts"] == default_due, "New task must send the selected day's ending midnight"
    assert due_post.body["pinned_start"] == 1000.0 and due_post.body["origin_ts"] == 900.0 and due_post.body["covers"] == ["a", "b"]

    env.api.calls.clear()
    seen = {"busy": False}

    def handler(call: Call):
        if call.method == "GET":
            seen["busy"] = model.busy
        return 200, fixture
    env.api.handler = handler
    model.replan(540, 1080)
    assert seen["busy"] and not model.busy, "Controls must stay disabled through mutation refresh"
    replan = env.api.calls[0]
    assert replan.path == "/assistant/today/replan" and replan.body["revision"] == 3 and replan.body["not_before"] is None
    assert replan.body["start_minute"] == 540 and replan.body["end_minute"] == 1080 and "plan_all_day" not in replan.body
    # Running late holds the start to the day's end.
    model.replan(540, 1080, delay_minutes=15)
    late = [c for c in env.api.calls if c.path == "/assistant/today/replan"][-1]
    assert late.body["not_before"] == env.t + 15 * 60
    model.replan(540, 1080, plan_all_day=True)
    assert [c for c in env.api.calls if c.path == "/assistant/today/replan"][-1].body["plan_all_day"] is True
    # A replan keeps the person's "Plan my day anyway".
    anyway = plan_data("2026-09-24", LA)
    anyway["preferences"]["plan_all_day"] = True
    env.api.handler = lambda c: (200, anyway)
    model.refresh()
    model.replan(540, 1080)
    assert [c for c in env.api.calls if c.path == "/assistant/today/replan"][-1].body["plan_all_day"] is True
    # Nothing to replan without the day's plan.
    bare = Env()
    assert bare.model.replan(540, 1080).finished and not bare.api.calls

    task = TodayTask.from_value({"id": "t 1", "title": "x", "day": "2026-09-24", "kind": "study", "duration_minutes": 60,
                                 "priority": 2, "status": "active", "revision": 7})
    env.api.calls.clear()
    model.edit(task, {"status": "done"})
    patch = env.api.calls[0]
    assert patch.method == "PATCH" and patch.path == "/assistant/today/tasks/t 1" and patch.body == {"status": "done", "revision": 7}


def test_a_refusal_clears_the_plan_and_says_why():
    env = Env(at="2026-09-24T19:00:00Z", handler=lambda c: good(c))
    model = env.model
    model.refresh()
    env.api.handler = lambda c: (409, {"detail": "Refresh before editing"})
    result = model.mutate("/assistant/today/tasks/x", "PATCH", {"revision": 1})
    assert result.result is False and model.error == "Refresh before editing" and model.plan is None
    assert model.diagnostic_snapshot().metadata["client_outcome"] == "mutation_failed"


def test_a_mutation_that_cannot_be_written_still_reads_the_day_and_says_why():
    env = Env(at="2026-09-24T19:00:00Z")
    model = env.model
    env.api.handler = lambda c: good(c) if c.method == "GET" else (0, None)
    assert model.mutate("/assistant/today/tasks", "POST", {}).result is False
    assert model.error == "Could not update your day. Try again." and model.plan is not None and not model.busy
    assert model.mutate("/assistant/today/tasks", "POST", {}).result is False


def test_a_second_change_while_busy_is_refused():
    env = Env(handler=lambda c: HOLD)
    first = env.model.mutate("/assistant/today/tasks", "POST", {})
    assert env.model.busy
    assert env.model.mutate("/assistant/today/tasks", "POST", {}).result is False
    assert len(env.api.calls) == 1 and not first.finished


def test_a_response_for_the_previous_day_never_replaces_the_current_one():
    env = Env(at="2026-09-24T19:00:00Z", handler=lambda c: good(c))
    model = env.model
    model.refresh()

    def handler(call: Call):
        model.select_date(model.selected_date + 86400)
        return good(call)
    env.api.handler = handler
    model.refresh()
    assert model.plan is None, "Response for previous day must not replace current day"


def test_the_day_follows_local_dates_across_midnight_wake_and_zone_changes():
    queried: list[tuple[str, str]] = []

    def handler(call: Call):
        day, zone = query(call.path, "day"), query(call.path, "timezone")
        queried.append((day, zone))
        return 200, plan_data(day, zone, ["Yesterday's event"] if day == "2026-09-24" else [])
    env = Env(at="2026-09-25T06:59:00Z", handler=handler)  # Sep 24, 23:59 in Los Angeles
    following = env.model
    following.refresh()
    assert following.day == "2026-09-24" and len(following.plan.blocks) == 1
    env.t = instant("2026-09-25T07:01:00Z")
    assert following.reconcile_clock() and following.plan is None, "Midnight clears old events before fetch"
    following.refresh()
    assert following.day == "2026-09-25" and following.plan.blocks == []
    assert queried[-1][0] == "2026-09-25", "Midnight queries the new local day"
    env.t = instant("2026-09-27T19:00:00Z")  # synthetic multi-day sleep/wake
    following.refresh()
    assert following.day == "2026-09-27" and following.plan.day == "2026-09-27"
    env.zone = "America/New_York"
    assert following.reconcile_clock() and following.plan is None, "Time-zone change clears the old-zone plan"
    following.refresh()
    assert queried[-1][1] == "America/New_York" and following.plan.timezone == "America/New_York"

    # Date selections remain civil dates through zone changes; choosing Today resumes following.
    following.select_date(instant("2026-09-23T16:00:00Z"))
    following.refresh()
    assert not following.follows_today and following.day == "2026-09-23"
    env.zone = LA
    following.refresh()
    assert following.day == "2026-09-23" and following.plan.timezone == LA
    assert datetime.fromtimestamp(following.selected_date, ZoneInfo(LA)).day == 23
    env.t = instant("2026-09-29T19:00:00Z")
    following.refresh()
    assert following.day == "2026-09-23", "Explicit date must survive later local days"
    following.return_to_today()
    following.refresh()
    assert following.follows_today and following.day == "2026-09-29"
    following.select_date(env.t)
    assert following.follows_today, "Selecting today's date also resumes following"
    env.t = instant("2026-09-25T04:00:00Z")  # Sep 24 in LA, Sep 25 in New York
    following.refresh()
    assert following.day == "2026-09-24"
    env.zone = "America/New_York"
    following.refresh()
    assert following.day == "2026-09-25" and queried[-1] == ("2026-09-25", "America/New_York"), \
        "Moving across local date zones queries the destination day's events"


@pytest.mark.parametrize("before,after,expected", [
    ("2026-03-08T09:59:00Z", "2026-03-08T10:01:00Z", "2026-03-08"),
    ("2026-03-09T06:59:00Z", "2026-03-09T07:01:00Z", "2026-03-09"),
    ("2026-11-01T08:59:00Z", "2026-11-01T09:01:00Z", "2026-11-01"),
    ("2026-11-02T07:59:00Z", "2026-11-02T08:01:00Z", "2026-11-02"),
])
def test_clock_change_days_use_civil_dates_not_86400_seconds(before: str, after: str, expected: str):
    env = Env(at=before)
    initial = env.model.day
    env.t = instant(after)
    env.model.reconcile_clock()
    assert env.model.day == expected
    assert (initial == expected) == ("03-08" in before or "11-01" in before)


def test_a_late_answer_for_yesterday_cannot_restore_it_after_midnight():
    env = Env(at="2026-09-25T06:59:00Z")
    held = {}

    def handler(call: Call):
        if query(call.path, "day") == "2026-09-24":
            held["call"] = call
            return HOLD
        return 200, plan_data(query(call.path, "day"), query(call.path, "timezone"))
    env.api.handler = handler
    stale = env.model.refresh()
    assert "call" in held
    env.t = instant("2026-09-25T07:01:00Z")
    env.model.refresh()
    assert env.model.plan.day == "2026-09-25" and env.model.plan.blocks == []
    held["call"].answer(200, plan_data("2026-09-24", LA, ["Old event"]))
    assert stale.finished
    assert env.model.plan.day == "2026-09-25" and env.model.plan.blocks == [], \
        "Delayed old-day response must not replace the empty current day"


def test_the_window_rollover_never_shows_a_late_answer_for_yesterday():
    # The mounted window's check, as the model sees it: yesterday's read held, midnight passes, today shown.
    env = Env(at="2026-09-25T06:59:00Z")
    hold_yesterday = {"on": False, "call": None}

    def handler(call: Call):
        day, zone = query(call.path, "day"), query(call.path, "timezone")
        if hold_yesterday["on"] and day == "2026-09-24":
            hold_yesterday["call"] = call
            return HOLD
        return 200, plan_data(day, zone, ["Yesterday's event"] if day == "2026-09-24" else [])
    env.api.handler = handler
    model = env.model
    shown: list[list[str]] = []
    model.on_change(lambda: shown.append(titles(model)))
    model.refresh()
    assert titles(model) == ["Yesterday's event"]
    hold_yesterday["on"] = True
    stale = model.refresh()
    assert hold_yesterday["call"] is not None
    env.t = instant("2026-09-25T07:01:00Z")
    index = len(shown)
    model.refresh()
    assert model.plan.day == "2026-09-25" and titles(model) == []
    hold_yesterday["call"].answer(200, plan_data("2026-09-24", LA, ["Late yesterday"]))
    assert stale.finished and all("Late yesterday" not in t for t in shown[index:])
    assert titles(model) == []
    # A zone change queries the new zone; a manual date survives wake and zone change.
    env.zone = "America/New_York"
    model.refresh()
    assert model.plan.timezone == "America/New_York"
    env.t = instant("2026-09-27T19:00:00Z")
    model.refresh()
    assert model.day == "2026-09-27" == model.picker_day
    model.select_date(instant("2026-09-23T16:00:00Z"))
    model.refresh()
    assert model.picker_day == "2026-09-23" and not model.follows_today
    env.t = instant("2026-09-29T19:00:00Z")
    env.zone = LA
    model.refresh()
    assert model.day == "2026-09-23" == model.picker_day and model.plan.timezone == LA and not model.follows_today
    model.return_to_today()
    model.refresh()
    assert model.day == "2026-09-29" == model.picker_day and model.follows_today


class FakeReport:
    def __init__(self) -> None:
        self.opened: list[dict] = []
        self.closed = 0
        self.snapshot = None

    def open(self, key, metadata, details) -> None:
        self.opened.append({"key": key, "metadata": metadata, "details": details})
        self.snapshot = type("Snapshot", (), {"key": key, "has_details": details is not None})()

    def close(self) -> None:
        self.closed += 1
        self.snapshot = None


def test_diagnostics_hold_no_planner_details_unless_capture_is_on():
    debug = {"asked": False}
    report = FakeReport()

    def handler(call: Call):
        debug["asked"] = "debug=true" in call.path
        if call.method == "POST":
            return 409, {"detail": "PRIVATE-MUTATION-FAILURE"}
        body = plan_data(query(call.path, "day"), query(call.path, "timezone"))
        body["trace_id"] = "a" * 32
        body["replay"] = {"private_title": "PRIVATE-TASK"}
        return 200, body
    env = Env(at="2026-09-24T08:00:00Z", zone="UTC", handler=handler, report=report,
              journal=lambda trace: {"events": ["x"]} if trace == "a" * 32 else None)
    model = env.model
    model.refresh()
    assert not debug["asked"] and model.diagnostic_snapshot().details is None
    assert model.diagnostic_snapshot().metadata["trace"] == {"events": ["x"]} and model.diagnostic_snapshot().metadata["journal_available"]
    model.capture_planner_details = True
    model.refresh()
    assert debug["asked"] and model.diagnostic_snapshot().details is not None
    # Report a problem opens inline, keyed to this plan's trace.
    model.report_problem()
    assert report.opened[-1]["key"] == "today:" + "a" * 32 and report.opened[-1]["details"] is not None
    model.capture_planner_details = False
    model.clear_planner_details()
    assert report.closed == 1, "Turning capture off closes a report holding planner details"
    assert model.diagnostic_snapshot().details is None
    saved = model.mutate("/assistant/today/tasks", "POST", {})
    metadata = model.diagnostic_snapshot().metadata
    assert saved.result is False and metadata["client_outcome"] == "mutation_failed" and metadata["client_error_code"] == 409
    assert "trace_id" not in metadata and metadata["refresh_trace_id"] == "a" * 32 and metadata["mutation_method"] == "POST"
    assert "PRIVATE" not in str(metadata)
    model.select_date(instant("2026-09-25T08:00:00Z"))
    assert model.diagnostic_snapshot().metadata["client_outcome"] == "not_loaded"


def test_report_problem_without_a_trace_uses_a_fresh_key():
    report = FakeReport()
    env = Env(report=report)
    env.model.report_problem()
    assert re.fullmatch(r"today:[0-9a-f-]{36}", report.opened[0]["key"])


def test_published_values_tell_listeners_and_a_listener_can_leave():
    env = Env(handler=lambda c: good(c))
    heard = []
    remove = env.model.on_change(lambda: heard.append(1))
    env.model.refresh()
    assert heard
    count = len(heard)
    remove()
    env.model.select_date(instant("2026-10-25T19:00:00Z"))
    assert len(heard) == count


def test_the_zone_a_task_is_edited_in_and_the_day_it_belongs_to():
    base = {"id": "travel", "title": "Study", "day": "2026-09-24", "kind": "study", "duration_minutes": 60, "priority": 2,
            "status": "active", "revision": 1}
    pinned = TodayTask.from_value({**base, "timezone": LA, "pinned_start": 1790317800.0})
    assert pinned.editing_time_zone == LA
    assert pinned.initial_deadline(instant("2026-09-24T20:00:00Z")) == TodayModel.default_deadline(pinned.day, pinned.editing_time_zone), \
        "Enabling a deadline in the editor must default to the task day's ending midnight"
    edits = pinned.edit_fields("Renamed", "study", 1, 90, None, pinned.pinned_start)
    assert "timezone" not in edits and "day" not in edits, "Ordinary edits must preserve the task's timezone and date"
    assert edits["pinned_start"] == pinned.pinned_start and edits["due_ts"] is None
    existing = instant("2026-09-24T21:30:00Z")
    with_due = TodayTask.from_value({**base, "timezone": LA, "due_ts": existing})
    assert with_due.initial_deadline(instant("2026-09-25T20:00:00Z")) == existing, "Opening the editor must retain an existing deadline"
    assert with_due.edit_fields(with_due.title, with_due.kind, with_due.priority, with_due.duration_minutes, with_due.due_ts, None)["due_ts"] == existing


def test_nothing_the_model_says_names_a_mac():
    source = (Path(__file__).resolve().parent.parent / "linux/harbor_shell/logic/day_model.py").read_text(encoding="utf-8")
    assert not re.search(r"\bMac\b|System Settings|⌘|notch", source.replace("notch_open", ""))
    env = Env(handler=lambda c: (0, None))
    env.model.refresh()
    env.t += 1000
    for _ in range(4):
        env.timers.pending and env.timers.pending[0].fire()
    for text in (env.model.outage_notice or "", env.model.stale_notice or "", env.model.error):
        assert not re.search(r"\bMac\b|notch|System Settings|⌘", text)
