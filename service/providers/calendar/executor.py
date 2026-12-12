"""Carries out the calendar actions the Mac app carries out there: create, move, cancel
and delete, on whichever account the event belongs to.

Every change goes the same way: find the exact event on the server now, check the rules,
make the change once, find it again, and report only what was read back. A change whose
answer was lost is looked up and reported as unknown unless it can be seen to have
happened; it is never sent again (service/assistant/outbox.py keeps that promise too).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging

from service.linux import executors
from service.linux.executors import NotAttempted
from service.providers.calendar import accounts, hub, rules
from service.providers.calendar.base import (AlreadyThere, Found, NewEvent, NotWritten, ProviderError,
                                             TurnedDown, WriteUnknown)

_log = logging.getLogger(__name__)

KINDS = ("create_calendar_event", "move_calendar_event", "cancel_calendar_event", "delete_calendar_event")
_TURNED_DOWN = "Your calendar turned the change down, but Harbor couldn't check that nothing was"
_LOOK = "Look at your calendar before trying again"
_one_at_a_time: asyncio.Lock | None = None


def _failed(error: str) -> dict:
    return {"ok": False, "status": "failed", "error": error.rstrip(".")}


def _unknown(error: str) -> dict:
    return {"ok": False, "status": "unknown", "error": f"{error.rstrip('.')}. {_LOOK}"}


_DONE = {"ok": True, "status": "succeeded", "error": ""}


def event_uid(action_id: str) -> str:
    """The same for one action always, so a create whose answer was lost can be looked up."""
    return hashlib.sha256(f"harbor-event\0{action_id}".encode()).hexdigest()[:32] + "@harbor"


async def _write(work) -> str:
    """"" when the server took it, else why the outcome is unknown. NotWritten comes out, and so
    does NotAttempted: the person was answered before anything was sent (the provider asks
    executors.begin() right before its request)."""
    try:
        await work
        return ""
    except (NotWritten, NotAttempted):
        raise
    except WriteUnknown as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 - it may have gone through
        _log.warning("a calendar change ended without an answer (%s)", type(exc).__name__)
        return "Your calendar didn't confirm the change, so it may or may not have been made"


async def _create(event: dict) -> dict:
    from service.attention.detectors import local_timezone
    try:
        provider, calendar = await accounts.write_target()
    except (accounts.AccountError, ProviderError) as exc:
        return _failed(f"{str(exc).rstrip('.')}; nothing was added")
    all_day = event.get("all_day") is True
    zone = event.get("timezone") if all_day else await asyncio.to_thread(local_timezone)
    start = float(event["when_ts"])
    new = NewEvent(uid=event_uid(event["action_id"]), title=event["title"], start=start,
                   end=start + event["duration_min"] * 60, location=event.get("location") or "",
                   all_day=all_day, date=event.get("due_date") or "", time_zone=zone or "")
    refused = ""             # why the server said no; "failed" only once that is seen to be true
    try:
        lost = await _write(provider.create(calendar.id, new))
    except AlreadyThere:
        # This action's own event: it landed, whatever this request was told. Looked up below.
        executors.begin()
        lost = "Your calendar already has this event, but Harbor couldn't read it back"
    except TurnedDown as exc:
        refused, lost = str(exc), f"{_TURNED_DOWN} added"
    except NotWritten as exc:
        return _failed(str(exc))
    try:
        hit = await provider.find_uid(calendar.id, new.uid)
    except ProviderError:
        hit, refused = None, ""
    if hit is None and refused:
        return _failed(refused)
    if hit is None:
        return _unknown(lost or "Your calendar took the event but Harbor couldn't read it back")
    source_id, found = hit
    facts = found.facts
    same = (rules.same_title(facts.title, new.title) and facts.all_day == all_day
            and (all_day or (abs(facts.start - new.start) < 1 and abs(facts.end - new.end) < 1)))
    if not same:
        return _unknown("The event was added but doesn't read back the way it was asked for")
    return {**_DONE, "source_id": source_id}


async def _find(event: dict, start: float, verb: str) -> tuple[object, Found] | dict:
    """(the account's provider, the live event), or the result to give instead."""
    provider = await asyncio.to_thread(accounts.provider_for, event["source_id"])
    if provider is None:
        return _failed(f"That event's calendar account isn't connected; nothing was {verb}")
    try:
        found = await provider.find(event["source_id"], start)
    except ProviderError as exc:
        return _failed(f"{str(exc).rstrip('.')}; nothing was {verb}")
    if found is None:
        return _failed(f"That event is no longer at the time Harbor last read; nothing was {verb}")
    return provider, found


async def _move(event: dict) -> dict:
    was, start = float(event["expected_start_ts"]), float(event["when_ts"])
    hit = await _find(event, was, "moved")
    if isinstance(hit, dict):
        return hit
    provider, found = hit
    try:
        taken = abs(start - was) >= 1 and await provider.find(event["source_id"], start) is not None
    except ProviderError as exc:
        return _failed(f"{str(exc).rstrip('.')}; nothing was moved")
    if (reason := rules.move_refusal(found, title=event["expected_title"], start=was,
                                     invitees=event["invitee_count"], start_taken=taken,
                                     notifies=provider.notifies_invitees)):
        return _failed(reason)
    end = rules.new_end(found.facts, start, event.get("duration_min"))
    refused = ""
    try:
        lost = await _write(provider.move(found, start, end))
    except TurnedDown as exc:
        refused, lost = str(exc), f"{_TURNED_DOWN} moved"
    except NotWritten as exc:
        return _failed(str(exc))
    try:
        after = await provider.find(event["source_id"], start)
    except ProviderError:
        after, refused = None, ""
    if after is None and refused:
        return _failed(refused)
    if after is None:
        return _unknown(lost or "Your calendar took the move but Harbor couldn't read the event back")
    if (changed := rules.mismatch(found.facts, after.facts, start, end)):
        if refused and not rules.mismatch(found.facts, after.facts, found.facts.start, found.facts.end):
            return _failed(refused)          # only its length was to change, and it didn't
        return _unknown(lost or f"The event was moved but doesn't read back as expected ({changed})")
    return {**_DONE, "when_ts": after.facts.start, "end_ts": after.facts.end}


async def _remove(event: dict, start: float, refusal, verb: str) -> dict | None:
    """None when the event is verifiably gone, else the result to give."""
    hit = await _find(event, start, verb)
    if isinstance(hit, dict):
        return hit
    provider, found = hit
    if (reason := refusal(provider, found)):
        return _failed(reason)
    refused = ""
    try:
        lost = await _write(provider.remove(found))
    except TurnedDown as exc:
        refused, lost = str(exc), f"{_TURNED_DOWN} {verb}"
    except NotWritten as exc:
        return _failed(str(exc))
    try:
        after = await provider.find(event["source_id"], start)
    except ProviderError:
        return _unknown(lost or f"Harbor couldn't confirm that the event was {verb}")
    if refused:
        # Gone, but by whose hand can't be seen: this change sent twice, or somebody else's.
        return _failed(refused) if after is not None else _unknown(
            f"Your calendar turned the change down, but the event isn't there any more, so Harbor can't say "
            f"whether it was {verb}")
    if after is not None:
        return _unknown(lost or f"Your calendar accepted the change but the event still reads back, "
                                f"so Harbor can't say it was {verb}")
    return None


async def _cancel(event: dict) -> dict:
    start = float(event["expected_start_ts"])
    result = await _remove(event, start, lambda provider, found: rules.cancel_refusal(
        found, title=event["expected_title"], start=start, invitees=event["invitee_count"],
        notifies=provider.notifies_invitees), "cancelled")
    return result or {**_DONE, "is_absent": True}


async def _delete(event: dict) -> dict:
    result = await _remove(event, float(event["when_ts"]), lambda provider, found: rules.delete_refusal(found),
                           "deleted")
    return result or dict(_DONE)


async def look_up(event: dict) -> dict | None:
    """What became of a change Harbor started before it stopped (service/providers/readback.py).
    Only reads. None when an account can't be read now. "Not there" never proves that a server
    didn't get it, so anything not seen is unknown."""
    kind = event["type"]
    stopped = _unknown("Harbor stopped while changing your calendar and can't say whether it was done")
    if kind == "create_calendar_event":
        providers = [p for p in await asyncio.to_thread(accounts.providers) if p.writes]
        unread = not providers
        for provider in providers:
            try:
                for calendar in await provider.calendars():
                    if not calendar.writable:
                        continue
                    hit = await provider.find_uid(calendar.id, event_uid(event["action_id"]))
                    if hit is not None:
                        source_id, found = hit
                        same = (rules.same_title(found.facts.title, event["title"])
                                and abs(found.facts.start - float(event["when_ts"])) < 1)
                        return {**_DONE, "source_id": source_id} if same else stopped
            except ProviderError:
                unread = True
        return None if unread else stopped
    provider = await asyncio.to_thread(accounts.provider_for, event["source_id"])
    if provider is None:
        return None
    try:
        if kind == "move_calendar_event":
            after = await provider.find(event["source_id"], float(event["when_ts"]))
            if after is None or not rules.same_title(after.facts.title, event["expected_title"]):
                return stopped
            length, minutes = after.facts.end - after.facts.start, event.get("duration_min")
            if minutes is not None and abs(length - minutes * 60) >= 1:
                return stopped
            return {**_DONE, "when_ts": after.facts.start, "end_ts": after.facts.end}
        cancel = kind == "cancel_calendar_event"
        if await provider.find(event["source_id"], float(event["expected_start_ts" if cancel else "when_ts"])):
            return stopped
    except ProviderError:
        return None
    return {**_DONE, "is_absent": True} if cancel else dict(_DONE)


_WORK = dict(zip(KINDS, (_create, _move, _cancel, _delete)))


async def handle(event: dict) -> dict:
    global _one_at_a_time
    if _one_at_a_time is None:
        _one_at_a_time = asyncio.Lock()
    async with _one_at_a_time, hub.writing():
        return await _WORK[event["type"]](event)
