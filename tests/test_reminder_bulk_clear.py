#!/usr/bin/env python3
"""Regression coverage for harbor-debug-2026-08-24_18-22-45.json."""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
SCRATCH = Path(tempfile.mkdtemp(prefix="harbor-reminder-clear-"))
os.environ["HARBOR_HOME"] = str(SCRATCH)

from service.assistant.store import AssistantStore  # noqa: E402
from service.assistant.hub import Hub  # noqa: E402
from service.assistant import outbox  # noqa: E402
from service.tools import assistant_tools  # noqa: E402

PASS = FAIL = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


def main() -> int:
    store = AssistantStore(SCRATCH / "assistant.db")
    now = datetime.now()
    yesterday = (now - timedelta(days=1)).replace(hour=10, minute=0, second=0,
                                                        microsecond=0)
    today = now.replace(hour=18, minute=0, second=0, microsecond=0)
    tomorrow = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0,
                                                  microsecond=0)
    store.add_manual("Old personal reminder", yesterday.timestamp())
    store.add_manual("Finish canvas assignment", today.timestamp(), kind="assignment")
    store.sync_source("reminders", [{
        "source_id": "ek-finish", "kind": "reminder",
        "title": "Finish canvas assignment", "when_ts": today.timestamp(),
    }])
    store.add_manual("Call dentist", tomorrow.timestamp())
    store.sync_source("calendar", [{
        "source_id": "cal-lunch", "kind": "meeting", "title": "Lunch with Alex",
        "when_ts": today.timestamp(),
    }])

    real = assistant_tools.assistant_store
    assistant_tools.assistant_store = store
    try:
        today_rows = assistant_tools.reminders_matching("today", now=now.timestamp())
        check("today returns one collapsed reminder",
              [r["title"] for r in today_rows] == ["Finish canvas assignment"],
              str(today_rows))
        check("calendar meeting is outside reminder scope",
              all(r["title"] != "Lunch with Alex" for r in today_rows))
        all_rows = assistant_tools.reminders_matching("all", now=now.timestamp())
        check("all includes past, today, and future reminders",
              {r["title"] for r in all_rows} == {
                  "Old personal reminder", "Finish canvas assignment", "Call dentist"},
              str(all_rows))

        async def clear_with_native_receipt() -> str:
            fixture_hub = Hub(store)
            queue = fixture_hub.subscribe()
            try:
                with patch.object(outbox, "hub", fixture_hub):
                    pending = asyncio.create_task(assistant_tools.clear_reminders("today"))
                    event = await asyncio.wait_for(queue.get(), 1)
                    assert event["type"] == "delete_reminder"
                    row = store.event_by_key("action:" + event["action_id"])
                    assert row is not None
                    claim = store.claim_calendar_action(row["id"], event["type"],
                                                        event["action_id"], row["payload"])
                    assert claim["execute"] is True
                    receipt = {"ok": True, "status": "succeeded", "error": "",
                               "source_id": "ek-finish", "is_absent": True}
                    store.complete_calendar_action(row["id"], event["type"],
                                                   claim["claim_token"], receipt)
                    assert outbox.complete(event["action_id"], receipt)
                    return await pending
            finally:
                fixture_hub.unsubscribe(queue)

        result = asyncio.run(clear_with_native_receipt())
        check("today clear reports its exact scope",
              result == "Cleared 1 reminder(s) for today.", result)
        remaining = store.active_between()
        check("today reminder and mirrored twin are retired",
              all(r["title"] != "Finish canvas assignment" for r in remaining),
              str(remaining))
        check("other reminders and calendar meeting remain",
              {r["title"] for r in remaining} == {
                  "Old personal reminder", "Call dentist", "Lunch with Alex"},
              str(remaining))

        # A Harbor-only reminder that shares its title and minute with a
        # Calendar event collapses into one row with the event as its twin.
        # Clearing reminders removes the reminder and never cancels the event.
        sync_at = tomorrow.replace(hour=11)
        store.add_manual("Team sync", sync_at.timestamp())
        store.sync_source("calendar", [
            {"source_id": "cal-lunch", "kind": "meeting", "title": "Lunch with Alex",
             "when_ts": today.timestamp()},
            {"source_id": "cal-sync", "kind": "meeting", "title": "Team sync",
             "when_ts": sync_at.timestamp()},
        ])
        sync_rows = assistant_tools.reminders_matching("tomorrow", "team sync",
                                                       now=now.timestamp())
        check("manual reminder collapses with its calendar twin",
              [(r["source"], r.get("duplicate_sources")) for r in sync_rows]
              == [("manual", ["calendar"])], str(sync_rows))
        bridge_calls: list[str] = []

        async def record_request(kind, payload, *args, **kwargs):
            bridge_calls.append(kind)
            return {"ok": True, "status": "succeeded"}

        with patch.object(outbox, "request", record_request):
            result = asyncio.run(assistant_tools.clear_reminders(
                "tomorrow", "team sync", expected_ids=[r["id"] for r in sync_rows]))
        check("clearing a reminder with a calendar twin reports one reminder",
              result == "Cleared 1 reminder(s) for tomorrow matching 'team sync'.", result)
        check("clearing reminders sends no calendar cancellation",
              bridge_calls == [], str(bridge_calls))
        remaining = store.active_between()
        sync_left = [(r["source"], r["title"]) for r in remaining if r["title"] == "Team sync"]
        check("the calendar event stays and the reminder is gone",
              sync_left == [("calendar", "Team sync")], str(sync_left))

        # Clearing past-due reminders never touches Calendar: not a past event
        # of the user's own, not one they were invited to (which used to stop
        # the run after earlier events were already deleted), and not the
        # Calendar twin of a past reminder.
        past = AssistantStore(SCRATCH / "past.db")
        assistant_tools.assistant_store = past
        gym = (now - timedelta(days=2)).replace(hour=7, minute=0, second=0, microsecond=0)
        review = gym - timedelta(days=1)
        plants = gym - timedelta(days=2)

        def event(source_id: str, title: str, start: datetime, **extra) -> dict:
            return {"source_id": source_id, "kind": "meeting", "title": title,
                    "when_ts": start.timestamp(), "end_ts": start.timestamp() + 3600,
                    "invitee_count": 0, "calendar_writable": True, **extra}

        past.sync_source("calendar", [
            event("cal-gym", "Gym", gym),
            event("cal-review", "Quarterly review", review, invitee_count=3,
                  organizer_is_user=False),
            event("cal-plants", "Water plants", plants),
        ])
        past.add_manual("Pay rent", (review - timedelta(hours=3)).timestamp())
        past.add_manual("Water plants", plants.timestamp())
        listed = assistant_tools.past_due_matching()
        check("past-due clear lists reminders only, never Calendar events",
              sorted(r["title"] for r in listed) == ["Pay rent", "Water plants"]
              and all(r["source"] != "calendar" for r in listed), str(listed))
        check("past-due clear drops a reminder's Calendar twin",
              all("calendar" not in (r.get("duplicate_sources") or [])
                  and not r.get("duplicate_ids") for r in listed), str(listed))
        native_calls: list[str] = []

        async def record_native(kind, payload, *args, **kwargs):
            native_calls.append(kind)
            return {"ok": True, "status": "succeeded", "error": "", "is_absent": True}

        with patch.object(outbox, "request", record_native):
            result = asyncio.run(assistant_tools.clear_past_reminders(
                expected_ids=[str(r["id"]) for r in listed]))
        check("past-due clear removes every past reminder",
              result == "Cleared 2 past-due item(s).", result)
        check("past-due clear sends no Calendar cancellation",
              native_calls == [], str(native_calls))
        left = sorted((r["source"], r["title"]) for r in past.history(include_stale=True))
        check("past Calendar events stay and past reminders are gone",
              left == [("calendar", "Gym"), ("calendar", "Quarterly review"),
                       ("calendar", "Water plants")], str(left))

        # A refusal part-way through says how many were already cleared.
        past.sync_source("reminders", [
            {"source_id": "ek-bins", "kind": "reminder", "title": "Take out bins",
             "when_ts": (gym - timedelta(hours=1)).timestamp()},
            {"source_id": "ek-library", "kind": "reminder", "title": "Return library books",
             "when_ts": (review - timedelta(hours=1)).timestamp()},
        ])

        async def refuse_library(kind, payload, *args, **kwargs):
            if payload.get("expected_title") == "Return library books":
                return {"ok": False, "status": "failed", "error": "Reminders refused the change."}
            return {"ok": True, "status": "succeeded", "error": "", "is_absent": True}

        with patch.object(outbox, "request", refuse_library):
            result = asyncio.run(assistant_tools.clear_past_reminders())
        check("a part-way refusal reports what was already cleared",
              result == ("(error: stopped before completing all removals: Reminders refused "
                         "the change. 1 of 2 past-due item(s) were already cleared.)"), result)
    finally:
        assistant_tools.assistant_store = real
        shutil.rmtree(SCRATCH, ignore_errors=True)

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
