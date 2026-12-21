"""Regression tests for the 0.2.4 known-issue fixes:

1. One-digit hour ISO datetimes ('2026-12-22T9:00', '2026-12-22 9:30') are
   normalized and accepted across reminder, calendar, and time-range parsers,
   while genuinely invalid forms ('9:5', '25:00') stay refused.
2. Explicit relative day+clock phrases ('tonight at 9', 'tomorrow at 3pm',
   'today at 5:30pm') align an LLM-computed when_iso if it slipped by a day
   or AM/PM, without touching multi-day, multi-clock, or named-date prompts.
3. Unasked suggested replies keep their closing sentence when that sentence
   promises to check something ('I'll check the venue today'), while genuine
   assistant narration ('I am also checking the recent inbox now…') still splits.
4. Long reminder requests with a second clause ('Remind me tomorrow at 5pm to
   buy milk and check my email', '...and also send Sam a text') split cleanly
   so the reminder title does not swallow the second action.
5. Missed Day blocks proactively offer the next open slot later today
   (suggested_reschedule_start / suggested_reschedule_end) without moving the
   missed block or altering its warning contract.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from service import model_only as mo
from service.agent import loop
from service.assistant.today import MISSED_WARNING, build_plan
from service.schedule_title import align_schedule_when
from service.tasks.compiler import compile_reminder_create, reminder_request_clauses
from service.tasks.temporal import normalize_iso_datetime
from service.tools.assistant_tools import _calendar_local_start, _reminder_due_time
from service.tools.timeranges import BadWhen, resolve_when


# --- 1. One-digit hour ISO datetimes -----------------------------------------


@pytest.mark.parametrize("raw,expected", [
    ("2026-12-22T9:00", "2026-12-22T09:00"),
    ("2026-12-22T9:30:00", "2026-12-22T09:30:00"),
    ("2026-12-22 8:15", "2026-12-22 08:15"),
    ("2026-12-22T0:45", "2026-12-22T00:45"),
    ("2026-12-22T9:00Z", "2026-12-22T09:00Z"),
    ("2026-12-22T9:00-08:00", "2026-12-22T09:00-08:00"),
    # Already canonical or invalid shapes remain unchanged.
    ("2026-12-22T09:00", "2026-12-22T09:00"),
    ("2026-12-22T9:5", "2026-12-22T9:5"),
    ("2026-12-22T25:00", "2026-12-22T25:00"),
    ("not-a-date", "not-a-date"),
])
def test_normalize_iso_datetime_handles_one_digit_hours_only(raw, expected):
    assert normalize_iso_datetime(raw) == expected


def test_parsers_accept_one_digit_hour_iso_and_reject_bad_times():
    ts, label = _reminder_due_time("2026-12-22T9:00")
    assert ts > 0 and "9:00 AM" in label

    start, local = _calendar_local_start("2026-12-22T9:30")
    assert (start.hour, start.minute) == (9, 30)
    assert (local.hour, local.minute) == (9, 30)

    dt, human = resolve_when("2026-12-22T9:00", now=datetime(2026, 12, 21, 10, 0))
    assert dt == datetime(2026, 12, 22, 9, 0) and "9:00 AM" in human

    with pytest.raises(ValueError):
        _reminder_due_time("2026-12-22T9:5")
    with pytest.raises(ValueError):
        _calendar_local_start("2026-12-22T25:00")
    with pytest.raises(BadWhen):
        resolve_when("2026-12-22T9:5", now=datetime(2026, 12, 21, 10, 0))


# --- 2. Relative day/time alignment ("tonight at 9") -------------------------


NOW = datetime(2026, 12, 21, 14, 0)


@pytest.mark.parametrize("when_iso,user_text,expected", [
    # Wrong day (tomorrow instead of tonight)
    ("2026-12-22T21:00", "Remind me to take my pills tonight at 9", "2026-12-21T21:00"),
    ("2026-12-22T21:00", "Add dinner to my calendar tonight at 9", "2026-12-21T21:00"),
    ("2026-12-22T21:00", "Schedule a meeting at 9 tonight", "2026-12-21T21:00"),
    # AM/PM slip on tonight + one-digit hour combined
    ("2026-12-21T9:00", "Add dinner tonight at 9", "2026-12-21T21:00"),
    ("2026-12-22T9:00", "Add dinner tonight at 9", "2026-12-21T21:00"),
    # Wrong day on tomorrow / today
    ("2026-12-21T15:00", "Add dentist tomorrow at 3pm", "2026-12-22T15:00"),
    ("2026-12-22T17:30", "Add standup today at 5:30pm", "2026-12-21T17:30"),
    # Already right -> unchanged
    ("2026-12-21T21:00", "Add dinner tonight at 9", "2026-12-21T21:00"),
])
def test_align_schedule_when_repairs_day_and_ampm_slips(when_iso, user_text, expected):
    assert align_schedule_when(when_iso, user_text, now=NOW) == expected


@pytest.mark.parametrize("when_iso,user_text", [
    # Two day words -> ambiguous, untouched
    ("2026-12-22T09:00", "Move today's call to tomorrow at 9am"),
    # Named date alongside -> untouched
    ("2026-12-25T21:00", "Add dinner Dec 25 tonight at 9"),
    # Lead time before an event (different minute/hour) -> untouched
    ("2026-12-21T20:30", "Remind me 30 minutes before my meeting tonight at 9"),
    ("2026-12-21T20:00", "Remind me 1 hour before my meeting tonight at 9"),
    # Multi-clock prompt -> untouched
    ("2026-12-21T19:00", "Dinner tonight at 7pm and call at 9pm"),
    # No explicit clock (bare "tonight") -> untouched
    ("2026-12-21T21:30", "Add dinner tonight"),
    # Distant fixed/synthetic date (more than 2 days away from now) -> untouched
    ("2026-10-21T09:15", "Remind me tomorrow at 9:15 to call Mom"),
])
def test_align_schedule_when_leaves_ambiguous_or_lead_times_untouched(when_iso, user_text):
    assert align_schedule_when(when_iso, user_text, now=NOW) == when_iso


def test_schedule_title_clean_normalizes_one_digit_hour():
    cleaned = loop._schedule_title_clean(
        "add_reminder",
        {"title": "Call dentist", "when_iso": "2026-12-22T9:00"},
        "Remind me to call dentist",
    )
    assert cleaned["when_iso"] == "2026-12-22T09:00"


# --- 3. Unasked suggested reply endings preserved ----------------------------


@pytest.mark.parametrize("text", [
    ("Dana asked about the deposit.\n\nSuggested reply:\n"
     "Thanks for checking in. I'll check the deposit with the venue."),
    ("Dana asked about the deposit.\n\n**Suggested reply:**\n\n"
     "Sounds good — I'll look into the contract tonight."),
    ("Here's a reply you could send Dana: Thanks for checking in. "
     "I'll check the deposit with the venue."),
    ("You could reply:\nGot it, I'll check with the team and follow up."),
    ("Dana asked about the deposit.\n\n```\nThanks! I'll check my schedule today.\n```"),
])
def test_unasked_suggested_reply_keeps_closing_promise(text):
    assert mo.split_pending_work(text) == (text, "")


def test_assistant_source_check_still_splits_even_after_suggested_reply_header():
    text = ("Suggested reply:\nThanks for the note.\n\n"
            "I am also checking your inbox now to see if anyone else replied.")
    kept, pending = mo.split_pending_work(text)
    assert pending == "I am also checking your inbox now to see if anyone else replied."
    assert kept == "Suggested reply:\nThanks for the note."


# --- 4. Reminder titles never swallow a second clause ------------------------


@pytest.mark.parametrize("prompt", [
    "Remind me tomorrow at 5pm to buy milk and check my email",
    "Remind me tomorrow at 5pm to call the dentist and also send Sam a text",
    "Remind me tomorrow morning to pack my charger and check the weather in Boston",
    "Remind me tomorrow at 5pm to buy milk and tell me what's on my calendar",
    "Remind me tomorrow at 5pm to call Mom and then mute my volume",
    "Remind me tomorrow at 5pm to pay rent and remind me Friday at 9am to file taxes",
])
def test_long_reminder_splits_second_action_clause(prompt):
    clauses = reminder_request_clauses(prompt)
    assert len(clauses) == 2
    assert compile_reminder_create(prompt, now=NOW) is None


@pytest.mark.parametrize("prompt,expected_title", [
    ("Remind me tomorrow at 5pm to pick up dry cleaning and buy milk",
     "pick up dry cleaning and buy milk"),
    ("Remind me tomorrow morning to stretch and drink water",
     "stretch and drink water"),
    ("can u send me a reminder before my move in date to ask kristy for a 48 or 64gb mac min",
     "ask kristy for a 48 or 64gb mac min"),
])
def test_single_coordinated_reminder_still_compiles(prompt, expected_title):
    plan = compile_reminder_create(prompt, now=NOW)
    assert plan is not None
    assert plan.subject.value == expected_title


# --- 5. Missed Day blocks offer next open slot -------------------------------


DAY = "2026-10-14"
ZONE = "America/Los_Angeles"
TZ = ZoneInfo(ZONE)
PREF = dict(start_minute=9 * 60, end_minute=18 * 60)


def _at(hour: int, minute: int = 0) -> float:
    return datetime(2026, 10, 14, hour, minute, tzinfo=TZ).timestamp()


def _ready(now: float) -> dict:
    return {s: dict(available=True, last_sync=now, snapshot_started_at=now,
                    diagnostics=dict(coverage_start=_at(0) - 86400, coverage_end=_at(23, 59) + 86400))
            for s in ("calendar", "reminders")}


def _task(tid: str = "t-1", title: str = "Write draft", minutes: int = 60, **extra) -> dict:
    return dict(id=tid, title=title, day=DAY, timezone=ZONE, kind="task",
                duration_minutes=minutes, priority=2, status="active", **extra)


def test_missed_day_block_offers_next_open_slot_without_moving():
    meeting = dict(id="cal-1", source="calendar", kind="meeting", title="Team sync",
                   when_ts=_at(11, 30), end_ts=_at(12, 30), all_day=False)
    plan = build_plan(
        DAY, ZONE, [_task()], [meeting], PREF, _ready(_at(11, 30)),
        now=_at(11, 30), held={"t-1": _at(10, 0)},
    )
    blk = next(b for b in plan["blocks"] if b.get("task_id") == "t-1")
    # Original missed placement and warning contract stay intact.
    assert blk["start"] == _at(10, 0) and blk["end"] == _at(11, 0)
    assert blk["missed"] is True and blk["warnings"] == [MISSED_WARNING]
    # Next open slot avoids the 11:30–12:30 meeting and lands at 12:30–13:30.
    assert blk["suggested_reschedule_start"] == _at(12, 30)
    assert blk["suggested_reschedule_end"] == _at(13, 30)


def test_two_missed_blocks_get_distinct_non_overlapping_offers():
    plan = build_plan(
        DAY, ZONE,
        [_task("t-1", "First", 60), _task("t-2", "Second", 30)],
        [], PREF, _ready(_at(12, 0)),
        now=_at(12, 0), held={"t-1": _at(9, 0), "t-2": _at(10, 0)},
    )
    b1 = next(b for b in plan["blocks"] if b.get("task_id") == "t-1")
    b2 = next(b for b in plan["blocks"] if b.get("task_id") == "t-2")
    assert b1["suggested_reschedule_start"] == _at(12, 0)
    assert b1["suggested_reschedule_end"] == _at(13, 0)
    assert b2["suggested_reschedule_start"] == _at(13, 0)
    assert b2["suggested_reschedule_end"] == _at(13, 30)


def test_missed_block_with_no_room_left_today_omits_offer():
    plan = build_plan(
        DAY, ZONE, [_task("t-1", "Long task", 90)], [], PREF, _ready(_at(17, 0)),
        now=_at(17, 0), held={"t-1": _at(10, 0)},
    )
    blk = next(b for b in plan["blocks"] if b.get("task_id") == "t-1")
    assert blk["missed"] is True
    assert "suggested_reschedule_start" not in blk
