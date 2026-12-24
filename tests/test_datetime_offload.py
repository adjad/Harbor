"""Tests for Track C / P1.2: Python-side date, time, daypart, range, and overlap arithmetic."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from service.assistant import outbox
from service.assistant.hub import hub
from service.assistant.store import AssistantStore
from service.tools import assistant_tools as A
from service.tools import contacts_tools as C
from service.tools import maps_travel as M
from service.tools import proactive_tools as P
from service.tools import schedule_extras as S
from service.tools.timeranges import (
    DAYPART_SPANS,
    BadPeriod,
    BadWhen,
    resolve_daypart_span,
    resolve_when_range,
)

ZONE = "America/Los_Angeles"
NOW = dt.datetime(2026, 10, 12, 10, 0)  # Monday Oct 12 2026, 10:00 AM


# ---------------------------------------------------------------------------
# 1. timeranges: resolve_daypart_span & resolve_when_range
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("phrase,expected_day,expected_hours", [
    ("tomorrow morning", "2026-10-13", DAYPART_SPANS["morning"]),
    ("tomorrow afternoon", "2026-10-13", DAYPART_SPANS["afternoon"]),
    ("tomorrow evening", "2026-10-13", DAYPART_SPANS["evening"]),
    ("tomorrow night", "2026-10-13", DAYPART_SPANS["night"]),
    ("this morning", "2026-10-12", DAYPART_SPANS["morning"]),
    ("this afternoon", "2026-10-12", DAYPART_SPANS["afternoon"]),
    ("this evening", "2026-10-12", DAYPART_SPANS["evening"]),
    ("tonight", "2026-10-12", DAYPART_SPANS["night"]),
    ("friday afternoon", "2026-10-16", DAYPART_SPANS["afternoon"]),
    ("on friday in the evening", "2026-10-16", DAYPART_SPANS["evening"]),
    ("nov 3 morning", "2026-11-03", DAYPART_SPANS["morning"]),
    ("2026-10-20 evening", "2026-10-20", DAYPART_SPANS["evening"]),
])
def test_resolve_daypart_span_parses_dayparts(phrase, expected_day, expected_hours):
    lo, hi, start_h, end_h, label = resolve_daypart_span(phrase, now=NOW, forward=True)
    assert dt.datetime.fromtimestamp(lo).date().isoformat() == expected_day
    assert (dt.datetime.fromtimestamp(hi) - dt.datetime.fromtimestamp(lo)).days == 1
    assert (start_h, end_h) == expected_hours
    assert label


def test_resolve_daypart_span_without_daypart_returns_none_hours():
    lo, hi, start_h, end_h, label = resolve_daypart_span("tomorrow", now=NOW, forward=True)
    assert dt.datetime.fromtimestamp(lo).date().isoformat() == "2026-10-13"
    assert start_h is None and end_h is None and label == "tomorrow"


def test_resolve_daypart_span_rejects_empty_and_invalid():
    for bad in ("", "   ", "someday afternoon", "nonsense"):
        with pytest.raises(BadPeriod):
            resolve_daypart_span(bad, now=NOW, forward=True)


@pytest.mark.parametrize("phrase,expected_start,expected_dur", [
    ("tomorrow 6-7pm", dt.datetime(2026, 10, 13, 18, 0), 60),
    ("tomorrow 6–7pm", dt.datetime(2026, 10, 13, 18, 0), 60),
    ("tomorrow from 6 to 7:30pm", dt.datetime(2026, 10, 13, 18, 0), 90),
    ("tomorrow 11-1pm", dt.datetime(2026, 10, 13, 11, 0), 120),
    ("friday 2-3:30pm", dt.datetime(2026, 10, 16, 14, 0), 90),
    ("2026-10-15 14:00-15:30", dt.datetime(2026, 10, 15, 14, 0), 90),
    ("nov 3 9am-11am", dt.datetime(2026, 11, 3, 9, 0), 120),
    ("tomorrow morning 9-11", dt.datetime(2026, 10, 13, 9, 0), 120),
    ("6-7pm", dt.datetime(2026, 10, 12, 18, 0), 60),
    ("11pm-1am", dt.datetime(2026, 10, 12, 23, 0), 120),
])
def test_resolve_when_range_parses_natural_ranges(phrase, expected_start, expected_dur):
    start_dt, duration_min, label = resolve_when_range(phrase, now=NOW)
    assert start_dt == expected_start
    assert duration_min == expected_dur
    assert "–" in label


def test_resolve_when_range_delegates_single_moments_and_preserves_iso_offsets():
    dt_single, dur, _ = resolve_when_range("tomorrow at 3pm", now=NOW)
    assert dt_single == dt.datetime(2026, 10, 13, 15, 0) and dur is None

    dt_dur, dur2, _ = resolve_when_range("in 25 minutes", now=NOW)
    assert dt_dur == dt.datetime(2026, 10, 12, 10, 25) and dur2 is None

    # Negative UTC offset "-07:00" must NOT be mistaken for a time range separator.
    iso_dt, iso_dur, _ = resolve_when_range("2026-10-15T14:00:00-07:00", now=NOW)
    assert iso_dur is None and iso_dt.hour == 14 and iso_dt.utcoffset() == dt.timedelta(hours=-7)


def test_resolve_when_range_rejects_zero_duration_and_empty():
    for bad in ("", "tomorrow 6-6pm", "not a time"):
        with pytest.raises(BadWhen):
            resolve_when_range(bad, now=NOW)


# ---------------------------------------------------------------------------
# 2. Assistant tools: natural `when`, `shift_minutes`, `period`
# ---------------------------------------------------------------------------


@pytest.fixture
def store_and_bridge(tmp_path, monkeypatch):
    s = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(A, "assistant_store", s)
    calls = []

    async def fake_request(kind, payload, timeout=None):
        calls.append((kind, payload))
        if kind == "move_calendar_event":
            start = payload["when_ts"]
            length = (payload["duration_min"] or 60) * 60
            return {"ok": True, "status": "succeeded", "when_ts": start, "end_ts": start + length}
        return {"ok": True, "status": "succeeded", "source_id": "native-1"}

    monkeypatch.setattr(outbox, "request", fake_request)
    monkeypatch.setattr(outbox, "app_connected", AsyncMock(return_value=True))
    monkeypatch.setattr(hub, "publish", AsyncMock())
    yield s, calls
    s._db.close()


def test_add_reminder_accepts_natural_when_and_rejects_missing_time(store_and_bridge):
    _, calls = store_and_bridge
    res = asyncio.run(A.add_reminder(title="Call Mom", when="in 30 minutes"))
    assert "Reminder set:" in res and "Call Mom" in res
    assert calls and calls[0][0] == "create_reminder"
    assert abs(calls[0][1]["due_ts"] - (time.time() + 1800)) < 15

    missing = asyncio.run(A.add_reminder(title="Call Mom"))
    assert "needs `when`" in missing


def test_add_calendar_event_accepts_natural_when_range_and_infers_duration(store_and_bridge):
    _, calls = store_and_bridge
    res = asyncio.run(A.add_calendar_event(title="Dinner", when="tomorrow 6-7:30pm"))
    assert "Added “Dinner”" in res and "90 min" in res
    assert calls and calls[0][0] == "create_calendar_event"
    assert calls[0][1]["duration_min"] == 90


def test_update_reminder_accepts_natural_when(store_and_bridge):
    s, _ = store_and_bridge
    future_ts = time.time() + 7200
    s.add_manual("Pay electric bill", future_ts, kind="reminder")
    res = asyncio.run(A.update_reminder(title="electric bill", when="tomorrow at 10am"))
    assert "Reminder updated:" in res and "10:00 AM" in res


def test_update_event_accepts_when_and_shift_minutes(store_and_bridge):
    s, calls = store_and_bridge
    base = int(time.time() // 3600) * 3600 + 26 * 3600
    s.sync_source("calendar", [{
        "source_id": "ek-lunch", "kind": "meeting", "title": "Lunch with Priya",
        "when_ts": base, "end_ts": base + 3600, "context": "Personal", "invitee_count": 0,
    }])

    # shift_minutes=+60 pushes Lunch forward 1 hour without the model computing ISO
    prep = A.prepare_event_move({"title": "Lunch with Priya", "shift_minutes": 60})
    assert "error" not in prep
    assert abs(prep["binding"]["payload"]["when_ts"] - (base + 3600)) < 1
    with A.bound_event_move(prep["binding"]):
        res = asyncio.run(A.update_event(**prep["args"]))
    assert res.startswith("Moved “Lunch with Priya”")
    assert calls[-1][0] == "move_calendar_event"

    # Natural `when` range also updates duration_min
    prep2 = A.prepare_event_move({"title": "Lunch with Priya", "when": "tomorrow 2-3:30pm"})
    assert "error" not in prep2 and prep2["args"]["duration_min"] == 90

    # Mutual exclusion and invalid shift_minutes
    assert "error" in A.event_move_plan("Lunch", when="tomorrow 3pm", shift_minutes=60)
    assert "error" in A.event_move_plan("Lunch", shift_minutes=0)
    assert "error" in A.event_move_plan("Lunch", shift_minutes=True)


def test_cancel_event_disambiguates_with_natural_when(store_and_bridge):
    s, _ = store_and_bridge
    tomorrow = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)
    t1 = tomorrow.replace(hour=10).timestamp()
    t2 = tomorrow.replace(hour=15).timestamp()
    s.add_manual("Standup", t1, kind="reminder")
    s.add_manual("Standup", t2, kind="reminder")

    # Ambiguous without when
    assert "Several items match" in A.cancel_plan("Standup")["error"]
    # Disambiguated cleanly with natural `when`
    plan = A.cancel_plan("Standup", when="tomorrow at 3pm")
    assert "error" not in plan and abs(plan["row"]["when_ts"] - t2) < 60


def test_get_past_events_supports_period(tmp_path, monkeypatch):
    s = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(A, "assistant_store", s)
    monkeypatch.setattr("service.assistant.sync_status.ensure_sources", AsyncMock(return_value={
        "sources": [{"id": "calendar", "label": "Calendar", "state": "ready"}]}))
    now = dt.datetime(2026, 10, 14, 12, 0)  # Wednesday
    monkeypatch.setattr(A.time, "time", lambda: now.timestamp())
    last_week_ts = dt.datetime(2026, 10, 7, 14, 0).timestamp()
    yesterday_ts = dt.datetime(2026, 10, 13, 10, 0).timestamp()
    s.sync_source("calendar", [
        {"source_id": "p1", "kind": "meeting", "title": "Last Week Retro", "when_ts": last_week_ts, "end_ts": last_week_ts + 3600},
        {"source_id": "p2", "kind": "meeting", "title": "Yesterday Sync", "when_ts": yesterday_ts, "end_ts": yesterday_ts + 3600},
    ])
    try:
        out = asyncio.run(A.get_past_events(period="last week"))
        assert "Last Week Retro" in out and "Yesterday Sync" not in out
        out_y = asyncio.run(A.get_past_events(period="yesterday"))
        assert "Yesterday Sync" in out_y and "Last Week Retro" not in out_y
        assert asyncio.run(A.get_past_events(period="someday")).startswith("(error:")
    finally:
        s._db.close()


def test_contact_dates_supports_period(monkeypatch):
    class _Day(dt.date):
        @classmethod
        def today(cls):
            return dt.date(2026, 10, 12)

    monkeypatch.setattr(C.datetime, "date", _Day)
    monkeypatch.setattr(C, "birthdays_raw", lambda: {
        "10-20": ["October Friend"],
        "11-05": ["November Friend"],
        "01-10": ["January Friend"],
    })
    out_this = C.contact_dates(period="this month")
    assert "October Friend" in out_this and "November Friend" not in out_this
    out_next = C.contact_dates(period="next month")
    assert "November Friend" in out_next and "October Friend" not in out_next
    assert C.contact_dates(period="someday").startswith("(error:")


# ---------------------------------------------------------------------------
# 3. schedule_extras: find_free_time dayparts & plan_meeting natural `when`
# ---------------------------------------------------------------------------


def test_find_free_time_supports_dayparts(monkeypatch):
    zone = ZoneInfo(ZONE)
    pinned = dt.datetime(2026, 10, 10, 9, 0, tzinfo=zone)

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return pinned.astimezone(tz) if tz else pinned.replace(tzinfo=None)

    monkeypatch.setattr(S, "dt", SimpleNamespace(datetime=Clock, time=dt.time, timedelta=dt.timedelta))
    monkeypatch.setattr(S, "_availability_timezone", lambda: ZONE)
    monkeypatch.setattr("service.assistant.sync_status.ensure_sources", AsyncMock(return_value={
        "sources": [{"id": "calendar", "state": "ready"}]}))

    def stamp(iso):
        return dt.datetime.fromisoformat(iso).replace(tzinfo=zone).timestamp()

    sync = {"available": True, "syncing": False, "last_sync": pinned.timestamp(),
            "snapshot_started_at": pinned.timestamp(),
            "diagnostics": {"coverage_start": stamp("2026-10-01T00:00"), "coverage_end": stamp("2026-12-01T00:00")}}
    busy = [{"id": "cal.1", "source_id": "n1", "source": "calendar", "title": "Lunch", "status": "active",
             "when_ts": stamp("2026-10-11T12:00"), "end_ts": stamp("2026-10-11T13:30"), "all_day": False}]
    monkeypatch.setattr(S, "_store", SimpleNamespace(
        today_snapshot=lambda day, tz: {"sources": {"calendar": sync}, "commitments": busy if day == "2026-10-11" else [], "tasks": []}))

    aft = asyncio.run(S.find_free_time(period="tomorrow afternoon", minutes=60))
    assert "12:00–17:00" in aft and "1:30 PM–2:30 PM" in aft

    morn = asyncio.run(S.find_free_time(period="tomorrow morning", minutes=60))
    assert "8:00–12:00" in morn and "8:00 AM–9:00 AM" in morn

    eve = asyncio.run(S.find_free_time(period="this evening", minutes=60))
    assert "17:00–21:00" in eve and "5:00 PM–6:00 PM" in eve


def test_plan_meeting_accepts_natural_when(monkeypatch):
    zone = ZoneInfo(ZONE)
    pinned = dt.datetime(2026, 10, 12, 10, 0, tzinfo=zone)

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return pinned.astimezone(tz) if tz else pinned.replace(tzinfo=None)

    monkeypatch.setattr(S, "dt", SimpleNamespace(datetime=Clock, time=dt.time, timedelta=dt.timedelta))
    monkeypatch.setattr(S, "_availability_timezone", lambda: ZONE)
    monkeypatch.setattr("service.assistant.sync_status.ensure_sources", AsyncMock(return_value={
        "sources": [{"id": "calendar", "state": "ready"}]}))

    def stamp(iso):
        return dt.datetime.fromisoformat(iso).replace(tzinfo=zone).timestamp()

    sync = {"available": True, "syncing": False, "last_sync": pinned.timestamp(),
            "diagnostics": {"coverage_start": stamp("2026-10-01T00:00"), "coverage_end": stamp("2026-12-01T00:00")}}
    monkeypatch.setattr(S, "_store", SimpleNamespace(
        today_snapshot=lambda day, tz: {"sources": {"calendar": sync}, "commitments": []}))

    raw = asyncio.run(S.plan_meeting(title="Focus block", duration_min=45, when="tomorrow at 2pm"))
    data = json.loads(raw.split(": ", 1)[1])
    assert data["status"] == "ready"
    assert data["private_block"]["when_iso"] == "2026-10-13T14:00:00-07:00"
    assert data["private_block"]["duration_min"] == 45


# ---------------------------------------------------------------------------
# 4. maps_travel: route_to_arrive defaults timezone to local timezone
# ---------------------------------------------------------------------------


def test_route_to_arrive_defaults_omitted_timezone(monkeypatch):
    monkeypatch.setenv("TZ", ZONE)
    now_utc = dt.datetime(2026, 10, 12, 20, 0, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(M, "_arrival_now", lambda: now_utc)
    seen = []

    async def fake_provider(req):
        seen.append(req)
        target = dt.datetime.fromisoformat(req["arrival_at"])
        return {
            "status": "ok", "request_id": req["request_id"],
            "provider": "apple_mapkit_eta", "traffic_basis": "expected_traffic",
            "observed_at": now_utc.isoformat(), "valid_until": (now_utc + dt.timedelta(minutes=5)).isoformat(),
            "duration_seconds": 1800,
            "expected_arrival": target.isoformat(),
            "expected_departure": (target - dt.timedelta(minutes=30)).isoformat(),
            "origin": {"requested": req["origin"], "resolved": req["origin"], "latitude": 37.33, "longitude": -121.89, "source": "mapkit_search"},
            "destination": {"requested": "SFO", "resolved": "San Francisco International Airport", "latitude": 37.62, "longitude": -122.38, "source": "mapkit_search"},
        }

    monkeypatch.setattr(M, "_arrival_provider", fake_provider)
    out = asyncio.run(M.route_to_arrive(destination="SFO", arrive_by="2026-10-12T23:00:00-07:00", origin="200 Oak St, San Jose, CA"))
    assert seen and seen[0]["timezone"] == ZONE
    assert "leave by 2026-10-12 22:30 PDT" in out


# ---------------------------------------------------------------------------
# 5. end_ts preservation, start–end rendering, and deterministic Conflicts:
# ---------------------------------------------------------------------------


def test_store_schedule_preserves_end_ts(tmp_path, monkeypatch):
    s = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr("service.assistant.store.assistant_store", s)
    start = dt.datetime(2026, 10, 15, 14, 0).timestamp()
    end = start + 3600
    s.sync_source("calendar", [{
        "source_id": "cal-end-1", "kind": "meeting", "title": "Design Review",
        "when_ts": start, "end_ts": end,
    }])
    try:
        out = P._store_schedule(start - 3600, end + 3600, start - 7200)
        assert len(out["calendar"]) == 1
        assert out["calendar"][0]["end_ts"] == end
    finally:
        s._db.close()


def test_proactive_render_shows_start_end_and_conflicts():
    zone = ZoneInfo(ZONE)
    t = lambda h, m=0: dt.datetime(2026, 10, 15, h, m, tzinfo=zone).timestamp()  # noqa: E731
    snap = {
        "state": "ready", "summary": "", "cards": [], "threads": [],
        "todos": [
            {"title": "Standup", "source": "calendar", "due_ts": t(9, 0), "end_ts": t(10, 0), "done": False, "timed": True},
            {"title": "Back-to-back 1:1", "source": "calendar", "due_ts": t(10, 0), "end_ts": t(11, 0), "done": False, "timed": True},
            {"title": "Overlapping Demo", "source": "calendar", "due_ts": t(10, 30), "end_ts": t(11, 30), "done": False, "timed": True},
        ],
    }
    text = P.render_day_plan(snap, now=t(8, 0), tz=ZONE, day="today")
    assert "9 am–10 am · Standup (calendar)" in text
    assert "10 am–11 am · Back-to-back 1:1 (calendar)" in text
    assert "10:30 am–11:30 am · Overlapping Demo (calendar)" in text
    # Touching 9-10 and 10-11 do NOT conflict; 10-11 and 10:30-11:30 DO conflict.
    assert "Conflicts: overlaps Back-to-back 1:1 (10 am–11 am)" in text
    assert "overlaps Standup" not in text


def test_forward_agenda_shows_start_end_and_conflicts():
    base = dt.datetime(2026, 10, 15, 8, 0)
    t = lambda h, m=0: base.replace(hour=h, minute=m).timestamp()  # noqa: E731
    items = [
        {"id": "1", "source": "calendar", "kind": "meeting", "title": "Design Sync", "when_ts": t(10, 0), "end_ts": t(11, 0)},
        {"id": "2", "source": "calendar", "kind": "meeting", "title": "Client Call", "when_ts": t(10, 30), "end_ts": t(11, 30)},
        {"id": "3", "source": "calendar", "kind": "meeting", "title": "Lunch", "when_ts": t(11, 30), "end_ts": t(12, 30)},
    ]
    text = A._format_forward_agenda(items, now=t(8, 0), window_label="today")
    assert "- **10:00 AM–11:00 AM** — Design Sync" in text
    assert "- **10:30 AM–11:30 AM** — Client Call · Conflicts: overlaps Design Sync (10:00 AM–11:00 AM)" in text
    assert "- **11:30 AM–12:30 PM** — Lunch" in text
    assert "Lunch · Conflicts:" not in text
