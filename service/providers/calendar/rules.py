"""The rules for changing one calendar event, the same ones the Mac app applies
(app/Sources/HarborApp/CalendarMove.swift), with one more: an account that can't be
relied on to tell the invitees never changes an event that has any.

tests/test_linux_calendar_rules.py runs the Swift file's own cases against this one.
"""
from __future__ import annotations

import math

from service.providers.calendar.base import Facts, Found

_CHANGED = "That event changed since Harbor last read your calendar; nothing was "


def same_title(a: str, b: str) -> bool:
    return " ".join(str(a).split()) == " ".join(str(b).split())


def _changed(found: Found, title: str, start: float, invitees: int) -> bool:
    return (not abs(found.facts.start - start) < 1 or not same_title(found.facts.title, title)
            or found.invitees != invitees)


def _not_ours(found: Found, notifies: bool, verb: str) -> str | None:
    if not found.writable:
        return "That event's calendar can't be changed from this computer"
    if found.organizer_is_user is False:
        # Someone else's event, whatever its attendee list shows.
        tail = ("ask them or propose a new time in your calendar" if verb == "move"
                else "decline it in your calendar instead")
        return f"Only the organizer can {verb} this event; {tail}"
    if found.invitees > 0 and found.organizer_is_user is None:
        return (f"Your calendar doesn't say who organizes this event, so Harbor won't {verb} it; "
                f"{verb} it in your calendar")
    if found.invitees > 0 and not notifies:
        return (f"That event has invitees, and this calendar may not tell them; nothing was "
                f"changed. {verb.capitalize()} it in your calendar app so they are told")
    return None


def move_refusal(found: Found, *, title: str, start: float, invitees: int, start_taken: bool,
                 notifies: bool) -> str | None:
    """Why this occurrence must not be moved, or None. Checked before any write."""
    if _changed(found, title, start, invitees):
        return _CHANGED + "moved"
    if (reason := _not_ours(found, notifies, "move")):
        return reason
    if start_taken:
        return "Another occurrence of this event already starts then; nothing was moved"
    if found.facts.all_day:
        return "Harbor doesn't move all-day events; move it in your calendar"
    return None


def cancel_refusal(found: Found, *, title: str, start: float, invitees: int,
                   notifies: bool) -> str | None:
    if _changed(found, title, start, invitees):
        return _CHANGED + "cancelled"
    return _not_ours(found, notifies, "cancel")


def delete_refusal(found: Found) -> str | None:
    """A delete names only the event, so no card said who would be told: an event with
    invitees is never deleted."""
    if (reason := _not_ours(found, True, "delete")):
        return reason
    if found.invitees > 0:
        return ("That event has invitees who would be notified, so Harbor won't delete it; "
                "cancel it from Day or in your calendar")
    return None


def new_end(facts: Facts, start: float, duration_min: int | None) -> float:
    if duration_min is not None:
        return start + duration_min * 60
    length = facts.end - facts.start
    return start + (max(0.0, length) if math.isfinite(length) else 0.0)


def mismatch(before: Facts, after: Facts, start: float, end: float) -> str | None:
    """None when the read-back shows exactly the move, else the fields that differ."""
    changed = []
    if not abs(after.start - start) < 1:
        changed.append("start")
    if not abs(after.end - end) < 1:
        changed.append("end")
    for label, field in (("title", "title"), ("all-day", "all_day"), ("calendar", "calendar_id"),
                         ("time zone", "time_zone"), ("notes", "notes"), ("URL", "url"),
                         ("location", "location"), ("attendees", "attendees"), ("alerts", "alarms"),
                         ("availability", "availability")):
        if getattr(before, field) != getattr(after, field):
            changed.append(label)
    return ", ".join(changed) or None
