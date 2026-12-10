"""0.2.2 Ask quality: Ask reads the same plan Day shows; emoji backstop for Ask's answer.

Real failure (invented stand-in values): "what is up for tomorrow?" listed a reminder ("text mom
... at 2PM tmrow") at its raw Reminders time beside Day's study block, while the Day tab showed
the reminder placed elsewhere; and the answer ended with an emoji.

Invented data only; no model, no server, no user store.
"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from service.assistant import day_agenda
from service.proactive import cycle
from service.text_emoji import strip_emoji
from service.tools import assistant_tools, day_plan_view, proactive_tools, timeranges

TZ = "America/Los_Angeles"
NOW = datetime(2026, 11, 2, 18, 20)          # Mon evening, local (TZ)
RAW_TITLE = "Text Mom at 2pm tmrow"


def ts(day, hour=0, minute=0, tz=TZ):
    return datetime(2026, 11, day, hour, minute, tzinfo=ZoneInfo(tz)).timestamp()


def plan(day_iso, tz=TZ, *, text_mom=(14, 0), study=(16, 30)):
    d = int(day_iso[-2:])
    blocks = [
        {"id": "task:t1", "title": "Text Mom", "start": ts(d, *text_mom, tz=tz), "end": ts(d, *text_mom, tz=tz) + 900,
         "kind": "task", "task_id": "t1", "warnings": []},
        {"id": "study-block:s1", "title": "Study: Unit 5 review", "start": ts(d, *study, tz=tz),
         "end": ts(d, *study, tz=tz) + 3600, "kind": "study", "task_id": None, "warnings": []},
    ]
    # Day also lists the reminder as due at its raw time; the block stands for it.
    deadlines = [{"id": "r1", "title": RAW_TITLE, "due_ts": ts(d, 9, tz=tz), "source": "reminders"}]
    return {"blocks": blocks, "deadlines": deadlines, "workspace": {"proposed_plan": {"blocks": blocks}}}


@pytest.fixture(autouse=True)
def world(monkeypatch):
    monkeypatch.setenv("TZ", TZ)
    time.tzset()
    clock = SimpleNamespace(time=lambda: NOW.timestamp())
    monkeypatch.setattr(assistant_tools, "time", clock)
    monkeypatch.setattr(proactive_tools, "time", clock)
    raw = {"id": "r1", "title": RAW_TITLE, "source": "reminders", "kind": "reminder", "when_ts": ts(3, 9),
           "end_ts": None, "all_day": False, "account": ""}
    rows = {"calendar": [], "reminders": [raw]}
    fake_store = SimpleNamespace(
        upcoming=lambda **_kw: [], hidden_commitment_ids=lambda *_a: set(),
        active_between=lambda start, end: [r for r in rows["calendar"] + rows["reminders"]
                                           if start <= r["when_ts"] < end],
        calendar_events_overlapping=lambda start, end: [])
    monkeypatch.setattr(assistant_tools, "assistant_store", fake_store)
    monkeypatch.setattr("service.assistant.store.assistant_store", fake_store)
    monkeypatch.setattr(timeranges, "resolve_span",
                        lambda period, **kw: timeranges.resolve_period(period, **{**kw, "now": NOW}))
    monkeypatch.setattr("service.assistant.sync_status.ensure_sources", AsyncMock(return_value={"sources": [
        {"id": "calendar", "label": "Calendar", "state": "ready"},
        {"id": "reminders", "label": "Reminders", "state": "ready"}]}))
    monkeypatch.setattr("service.proactive.store.store", lambda: (_ for _ in ()).throw(RuntimeError("no store")))
    monkeypatch.setattr(cycle, "_zone", lambda: TZ)
    monkeypatch.setattr(day_agenda, "snapshot_fn", lambda day, tz: plan(day, tz))
    world.todos = [{"id": "x1", "title": RAW_TITLE, "source": "reminders", "due_ts": ts(3, 9), "due_label": "",
                    "done": False, "timed": True}]
    monkeypatch.setattr(cycle, "snapshot", lambda **kw: {"state": "ready", "todos": list(world.todos),
                                                         "threads": [], "cards": []})
    monkeypatch.setattr("service.proactive.sources.schedule", lambda *_a, **_k: {"calendar": [], "reminders": []})
    monkeypatch.setattr("service.google_tasks_source.rows", lambda: [])
    monkeypatch.setattr(proactive_tools, "read_brief_snapshot", lambda _now: {})
    world.rows = rows
    yield
    monkeypatch.undo()
    time.tzset()


def day_plan(day="tomorrow"):
    return asyncio.run(proactive_tools.get_my_day_plan(day=day))


def line_of(text, needle):
    return next(l for l in text.splitlines() if needle in l)


# --- A. Ask reads the same plan Day shows -----------------------------------------------------

def test_day_plan_tool_lists_days_blocks_at_days_times_and_not_the_raw_reminder_time():
    text = day_plan()
    assert "2 pm · Text Mom" in text, text
    assert "4:30 pm · Study: Unit 5 review" in text, text
    assert text.index("2 pm · Text Mom") < text.index("4:30 pm · Study")
    # Nothing at the reminder's own 9 AM, and the raw title (with its own "2pm") is gone.
    assert "9 am" not in text and RAW_TITLE not in text, text
    assert day_plan_view.NOTE_FROM_DAY in text


def test_upcoming_for_tomorrow_lists_the_block_once_at_days_time():
    text = asyncio.run(assistant_tools.get_upcoming(period="tomorrow"))
    assert RAW_TITLE not in text and "9:00 AM" not in text, text
    assert text.count("Text Mom") == 1 and "2:00 PM" in line_of(text, "Text Mom"), text
    assert "4:30 PM" in line_of(text, "Study: Unit 5 review"), text


def test_block_keeping_the_raw_title_shows_days_cleaned_title(monkeypatch):
    # 0.2.2 Day: the block keeps the raw reminder title as its key and carries display_title.
    def raw_titled(day, tz):
        snap = plan(day, tz)
        snap["blocks"][0] = {**snap["blocks"][0], "title": RAW_TITLE, "display_title": "Text Mom"}
        return snap
    monkeypatch.setattr(day_agenda, "snapshot_fn", raw_titled)
    for text in (day_plan(), asyncio.run(assistant_tools.get_upcoming(period="tomorrow"))):
        assert RAW_TITLE not in text and text.count("Text Mom") == 1, text
        assert re.search(r"2(:00)? [ap]m", line_of(text, "Text Mom"), re.I), text


def test_a_reminder_day_did_not_place_stays_at_its_own_time():
    world.todos.append({"id": "x2", "title": "Water plants", "source": "reminders", "due_ts": ts(3, 9, 30),
                        "due_label": "", "done": False, "timed": True})
    assert "9:30 am · Water plants" in day_plan()


def test_tomorrow_is_the_users_timezone_not_the_hosts(monkeypatch):
    # Host clock is Los Angeles (Mon 18:20) but the user is in Tokyo, where it is already Tue 11:20.
    tokyo = "Asia/Tokyo"
    monkeypatch.setattr(cycle, "_zone", lambda: tokyo)
    asked = []

    def tokyo_plan(day, tz):
        asked.append((day, tz))
        return plan(day, tz)
    monkeypatch.setattr(day_agenda, "snapshot_fn", tokyo_plan)
    world.todos[:] = []
    text = day_plan()
    assert ("2026-11-04", tokyo) in asked and all(d != "2026-11-03" for d, _ in asked), asked
    assert "Wed Nov 4" in text and "2 pm · Text Mom" in text and "4:30 pm · Study" in text, text
    # The "until" clock is the user's too: the study block ends 5:30 PM Tokyo time.
    assert "until 5:30 pm" in line_of(text, "Study: Unit 5 review"), text


def test_plan_that_cannot_be_read_falls_back_and_says_so(monkeypatch):
    def boom(*_a):
        raise RuntimeError("no plan")
    monkeypatch.setattr(day_agenda, "snapshot_fn", boom)
    text = day_plan()
    assert day_plan_view.NOTE_UNREADABLE in text and day_plan_view.NOTE_FROM_DAY not in text
    assert "9 am · " + RAW_TITLE in text            # current behaviour: the raw reminder stands


def test_an_empty_day_plan_adds_no_note(monkeypatch):
    monkeypatch.setattr(day_agenda, "snapshot_fn", lambda day, tz: {"blocks": [], "deadlines": []})
    text = day_plan()
    assert day_plan_view.NOTE_FROM_DAY not in text and day_plan_view.NOTE_UNREADABLE not in text
    assert "9 am · " + RAW_TITLE in text


@pytest.mark.parametrize("raw,block,same", [
    ("Text Mom at 2pm tmrow", "Text Mom", True),
    ("text mom", "Text  Mom", True),
    ("Text mom after she reaches Tulsa at 2PM tmrow", "Text mom after she reaches Tulsa", True),
    ("Call", "Call dentist", False),           # too short a prefix to claim
    ("Text Momo", "Text Mom", False),          # not a word boundary
])
def test_same_thing_matching(raw, block, same):
    assert day_plan_view.same_thing(raw, block) is same


# --- B. Emoji backstop (pure function; wiring is the agent-loop owner's) ----------------------

@pytest.mark.parametrize("text,want", [
    ("Have a lovely day 😊", "Have a lovely day"),
    ("Great news! 🎉", "Great news!"),
    ("All set ✅ — the reminder is saved.", "All set — the reminder is saved."),
    ("Family dinner 👨‍👩‍👧‍👦 at 6.", "Family dinner at 6."),
    ("Trip to Japan 🇯🇵 is next week.", "Trip to Japan is next week."),
    ("Nice work 👍🏽!", "Nice work!"),
    ("Step 1️⃣ is done.", "Step is done."),
    ("Love you ❤️", "Love you"),
    ("✨ Here is your plan", "Here is your plan"),
    ("Line one 🌟\nLine two", "Line one\nLine two"),
    ("Wales 🏴󠁧󠁢󠁷󠁬󠁳󠁿 trip", "Wales trip"),
])
def test_emoji_removed_and_spacing_tidied(text, want):
    assert strip_emoji(text) == want


@pytest.mark.parametrize("text", [
    "9:00 → 10:00 • Study ✓ 72°F © 2026 – done… 3 × 4 ÷ 2 ± 1 €5 £3 ¥7 ™ ★",
    "会議は明日です。Café, naïve, résumé, Ångström.",
    "x² + y² ≤ z², ∑ ∞ ≠ √2",
    "Two  spaces stay where nothing was removed.",
])
def test_ordinary_symbols_and_text_untouched(text):
    assert strip_emoji(text) == text


def test_code_keeps_its_emoji():
    text = "Use `print('🎉')` here 🎉.\n```\nmsg = \"done ✅\"\n```\nThanks 🙏"
    assert strip_emoji(text) == "Use `print('🎉')` here.\n```\nmsg = \"done ✅\"\n```\nThanks"


def test_empty_and_plain_text_pass_through():
    assert strip_emoji("") == ""
    assert strip_emoji("Plain answer.") == "Plain answer."
    assert not re.search(r"\s{2}|\s$", strip_emoji("Tomorrow 🙂 looks calm 🌤️ overall 😌"))
