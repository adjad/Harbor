"""Why a calendar or reminders can't be read or changed, as a Mac says it and as Linux does."""
from __future__ import annotations

import time

import pytest

from service import hostplatform
from service.assistant import checkin, scheduler, sync_status, today

MAC_ONLY = ("System Settings", "Apple", "macOS", "this Mac", " in Calendar")


@pytest.fixture(params=["mac", "linux"])
def linux(request, monkeypatch):
    on = request.param == "linux"
    monkeypatch.setattr(hostplatform, "IS_LINUX", on)
    return on


@pytest.mark.parametrize("source, label", [("calendar", "Calendar"), ("reminders", "Reminders")])
def test_a_source_that_never_finishes_says_why(linux, monkeypatch, source, label):
    since = time.time() - sync_status.SYNC_STALL_S - 5
    monkeypatch.setattr(scheduler, "connectors_status", lambda: {
        source: {"syncing": True, "syncing_since": since, "last_sync": since, "available": False}})
    told = sync_status.source_status(source)
    assert told["state"] == "unavailable"
    assert told["reason"] == (
        f"Harbor hasn't finished reading {label}. Quit and reopen Harbor if this doesn't clear." if linux else
        f"{label} access hasn't been granted. Open System Settings > Privacy & Security > {label} and turn Harbor on.")


TITLE = "Move it in Calendar from this Mac"       # a title is never reworded
ROWS = [dict(calendar_writable=False), dict(invitee_count=None),
        dict(invitee_count=2, organizer_is_user=False, title=TITLE), dict(invitee_count=2, organizer_is_user=None)]


@pytest.mark.parametrize("why, mac", [
    (checkin.cancel_block_reason, [
        "On a read-only calendar; Harbor can't change it from this Mac.",
        "Harbor hasn't synced this event's invitees yet; cancel it in Calendar.",
        f"Only the organizer can cancel “{TITLE}”; decline it in Calendar instead.",
        "Calendar doesn't say who organizes this event; cancel it in Calendar."]),
    (checkin.move_block_reason, [
        "On a read-only calendar; Harbor can't change it from this Mac.",
        "Harbor hasn't synced this event's invitees yet; move it in Calendar.",
        f"Only the organizer can move “{TITLE}”; propose a new time in Calendar instead.",
        "Calendar doesn't say who organizes this event; move it in Calendar."])])
def test_why_an_event_cant_be_changed(linux, why, mac):
    said = [why(row) for row in ROWS]
    if not linux:
        assert said == mac
        return
    assert TITLE in said[2]
    for text in said:
        rest = text.replace(TITLE, "")
        assert not any(word in rest for word in MAC_ONLY) and "Calendar doesn't" not in rest, text


@pytest.mark.parametrize("diagnostics, blocked", [
    ({"reason_kind": "calendar_access"}, "calendar_access"),
    ({"authorized": False, "status": 2}, "calendar_access"), ({"authorized": False, "status": 0}, "calendar_access")])
def test_a_reason_nobody_wrote_points_to_the_right_settings(linux, diagnostics, blocked):
    live = {"last_sync": 1.0, "available": False, "diagnostics": diagnostics}
    told = today.source_access("calendar", live, now=1000.0, started_at=0.0)
    assert (told["state"], told["blocked"]) == ("unavailable", blocked)
    assert ("System Settings" in told["reason"]) is not linux
    if linux:
        assert told["reason"] == "Harbor can't read your Calendar. Check it in Harbor's Settings."
    else:
        assert "Calendars" in told["reason"]



def test_the_brief_says_reminders_without_apple_on_linux(linux, monkeypatch):
    from service.assistant import brief
    monkeypatch.setattr(brief, "_harbor_only_reminder", lambda item: True)
    said = brief._reminder_title({"title": "Water the plants", "source": "harbor"}, 80)
    assert said == ("Water the plants" if linux else "Water the plants [Harbor-only; Apple status unverified]")
