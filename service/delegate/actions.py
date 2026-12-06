"""What the delegate may change, and how it tells the owner. Nothing here reads a calendar.

- create_event: one timed event, after the owner's Approve in the notch (or the owner's
  auto-accept switch for that one person). Goes through Harbor's verified calendar-create
  path, attention_calendar.create_calendar, with that module's host-only approval for this
  exact plan; view-only mode and the calendar_write policy are enforced inside it, and
  `still_ok` is asked again right before dispatch.
- cancel_event / move_event: only an event recorded in the delegate's own `bookings`
  (created above), by its identifier, the title Harbor gave it and its start; the app
  refuses if any of them differ, so no other event can be touched.
- notify_owner: one notch notification, written here from fixed words. During quiet hours
  it isn't sent (the engine keeps it and sends it when they end).

Tests replace these functions; they never reach the app.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from zoneinfo import ZoneInfo


def event_title(platform: str, asker_id: str) -> str:
    """The title on the owner's calendar: fixed words, the app and the asker's stable id
    (letters and digits only, bounded). Never the display name, never anything they typed."""
    app = {"slack": "Slack", "discord": "Discord"}.get(platform, "chat")
    safe = "".join(ch for ch in str(asker_id or "") if ch.isascii() and ch.isalnum())[:32] or "unknown"
    return f"Meeting via {app} (user {safe})"


async def create_event(*, key: str, title: str, start_ts: float, minutes: int, zone: str,
                       still_ok, attempt: str) -> dict:
    """`attempt` names this booking's write (engine._attempt): the outbox keeps a capture's
    result for good, so a slot booked again after a recorded booking (and a cancel) gets a
    new one, never a replay of the first write, while a retry of a booking whose outcome
    was lost keeps it, so the outbox replays that write instead of adding a second event."""
    from service.assistant.attention_calendar import approve_capture, create_calendar
    day = datetime.fromtimestamp(start_ts, ZoneInfo(zone)).date().isoformat()
    digest = hashlib.sha256(f"{key}|{attempt}|{start_ts}|{minutes}".encode()).hexdigest()[:32]
    plan = {"capture_key": "capture:delegate:" + digest, "source_id": "delegate:" + digest,
            "title": title, "day": day, "timezone": zone, "start_ts": float(start_ts),
            "duration_min": int(minutes), "all_day": False, "automatic": False}
    result = await create_calendar(plan, approval=approve_capture(plan), source_current=still_ok)
    return result if isinstance(result, dict) else {"ok": False, "status": "unknown"}


async def cancel_event(booking: dict) -> dict:
    from service.safety import read_only
    if read_only():
        return {"ok": False, "status": "blocked", "error": "View-only mode"}
    from service.assistant.outbox import request
    result = await request("cancel_calendar_event", {
        "source_id": booking["source_id"], "expected_title": booking["title"],
        "expected_start_ts": float(booking["start_ts"]), "invitee_count": 0})
    return result if isinstance(result, dict) else {"ok": False, "status": "unknown"}


async def move_event(booking: dict, new_start: float) -> dict:
    from service.safety import read_only
    if read_only():
        return {"ok": False, "status": "blocked", "error": "View-only mode"}
    from service.assistant.outbox import request
    result = await request("move_calendar_event", {
        "source_id": booking["source_id"], "expected_title": booking["title"],
        "expected_start_ts": float(booking["start_ts"]), "when_ts": float(new_start),
        "duration_min": int(booking["minutes"]), "invitee_count": 0})
    return result if isinstance(result, dict) else {"ok": False, "status": "unknown"}


def notify_owner(notice_id: str, body: str) -> None:
    """A notch notification ("Needs your attention"), durable and once per id. Reuses the
    urgent-notice event, which the app shows as a plain notification and which quiet
    hours hold. Never raises."""
    try:
        from service.assistant.hub import hub
        hub.publish_sync({"type": "urgent_notice", "notice": "delegate:" + notice_id, "body": body},
                         dedupe_key="delegate:" + notice_id)
    except Exception:  # noqa: BLE001 - the Settings card is the record
        pass
