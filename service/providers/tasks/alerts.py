"""Rings reminders and event alerts on Linux, where no app and no system alarm does.

What is due, and when it stops being worth saying, is decided where it always was
(service/assistant/reminders.py). This shows each queued alert once as a desktop
notification and then acknowledges it. An alert the desktop didn't take stays queued and
is tried again until it expires.

A reminder that passed more than half an hour ago while the computer slept is past that
point, and on Linux nothing else would have rung for it, so those are named together in
one quiet notification when the computer is back.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime

from service.providers.tasks import feed, notices
from service.providers.tasks.store import PREFIX, ReminderStore, StoreError, due, reminders, source_id

_log = logging.getLogger(__name__)

LOOK_EVERY_S = 15.0
SNOOZE_S = 600.0
MISSED_WITHIN_S = 24 * 3600.0
_MISSED_NAMED = 4

_wake: asyncio.Event | None = None


def wake() -> None:
    """Look again now (the computer woke up). On the service's loop."""
    if _wake is not None:
        _wake.set()


def _clock(when: float) -> str:
    return datetime.fromtimestamp(when).strftime("%-I:%M %p")


def _body(event: dict, now: float) -> str:
    when = float(event["when_ts"])
    if event.get("stage") == "due":
        return f"Due at {_clock(when)}" if now - when > 60 else "Due now"
    from service.assistant.reminders import _humanize
    lead = _humanize(when - now)
    return f"{'Starting now' if lead == 'now' else lead[0].upper() + lead[1:]}, {_clock(when)}"


def _time(row: dict) -> tuple:
    """The time it is set for, whatever it was snoozed to."""
    return row.get("due_ts"), row.get("due_date")


async def _moved_on(title: str) -> None:
    await notices.show("That reminder has another time now, so nothing was changed", title, key="reminder-problem")


async def _finish(sid: str, title: str, rang: tuple | None) -> None:
    """The Done button: the same checked action Ask uses, for the reminder as it is now. It may
    be pressed hours later. A repeating one that has moved on is another time's, and finishing
    that would keep it from ringing."""
    from service.assistant import outbox
    row = await asyncio.to_thread(reminders.get, sid)
    if row is None or row.get("completed_ts") is not None or row["title"] != title:
        return
    if row.get("repeat") and _time(row) != rang:
        await _moved_on(title)
        return
    target = {"source_id": sid, "expected_title": row["title"], "expected_due_ts": due(row)}
    if row.get("due_date"):
        target["expected_due_date"] = row["due_date"]
    result = await outbox.request("complete_reminder", target)
    if result.get("ok") is not True:
        await notices.show("That reminder wasn't marked as done", title, key="reminder-problem")


async def _snooze(sid: str, title: str, rang: tuple | None) -> None:
    row = await asyncio.to_thread(reminders.get, sid)
    if row is None or row.get("completed_ts") is not None:
        return
    if _time(row) != rang:                       # snoozing would take the place of its new time
        await _moved_on(title)
        return
    if await asyncio.to_thread(reminders.snooze, sid, time.time() + SNOOZE_S) is not None:
        feed.refresh_soon()


async def _show(event: dict, commitment: dict | None, now: float) -> bool:
    sid = str((commitment or {}).get("source_id") or "")
    mine = (commitment or {}).get("source") == "reminders" and sid.startswith(PREFIX)
    actions, on_action = [], None
    if mine:
        row = await asyncio.to_thread(reminders.get, sid)
        rang = _time(row) if row and due(row) == float(event["when_ts"]) else None
        actions = [("done", "Done"), ("snooze", "Remind me in 10 minutes")]

        def on_action(action: str):
            return _finish(sid, event["title"], rang) if action == "done" else (
                _snooze(sid, event["title"], rang) if action == "snooze" else None)
    # No `expires`: the buttons would be refused from then on, and Done is as true an hour later.
    shown = await notices.show(
        event["title"], _body(event, now), key="reminder:" + event["event_id"],
        sound="reminder", actions=actions, on_action=on_action)
    if shown and mine:
        await asyncio.to_thread(reminders.mark_rang, sid, float(event["when_ts"]))
    return shown


async def deliver(assistant_store, now: float | None = None) -> int:
    """Show every queued alert that may be shown now. Returns how many were."""
    from service import quiet_hold
    now = time.time() if now is None else now
    shown = 0
    for row in await asyncio.to_thread(assistant_store.pending_events):
        event = {**row["payload"], "event_id": row["id"]}
        if event.get("type") != "reminder" or quiet_hold.held(event, assistant_store, now=now):
            continue
        expires = event.get("expires_at")
        if isinstance(expires, (int, float)) and expires <= now:
            continue                         # the store retires it
        commitment = await asyncio.to_thread(assistant_store.get, event.get("commitment_id") or "")
        if await _show(event, commitment, now):
            await asyncio.to_thread(assistant_store.acknowledge_event, row["id"], "reminder")
            shown += 1
    return shown


async def tell_missed(now: float | None = None, store: ReminderStore = reminders) -> int:
    """Name the reminders nobody rang for. Returns how many."""
    from service import user_hours
    from service.assistant.reminders import DUE_EXPIRY_S
    now = time.time() if now is None else now
    rows = await asyncio.to_thread(store.missed, now, after=DUE_EXPIRY_S, within=MISSED_WITHIN_S)
    if not rows or user_hours.in_quiet_hours():
        return 0
    lines = [f"{row['title']} ({_clock(due(row))})" for row in rows[:_MISSED_NAMED]]
    if len(rows) > _MISSED_NAMED:
        lines.append(f"and {len(rows) - _MISSED_NAMED} more")
    title = "You missed a reminder" if len(rows) == 1 else f"You missed {len(rows)} reminders"
    if not await notices.show(title, "\n".join(lines), key="reminders-missed"):
        return 0
    for row in rows:
        await asyncio.to_thread(store.mark_rang, source_id(row), due(row))
    return len(rows)


async def step(assistant_store, hub) -> None:
    """One look: move repeating reminders on, queue what is due, show it, name what was missed."""
    from service import text_me
    from service.assistant.reminders import due_reminders
    try:
        if await asyncio.to_thread(reminders.roll):
            await feed.post()
    except StoreError as exc:
        _log.warning("reminders could not be moved on: %s", exc)
    # The scheduler does the same twice a minute; here it happens on time.
    for note in await asyncio.to_thread(due_reminders, assistant_store):
        await hub.publish(note)
        text_me.offer_reminder(note)
    await deliver(assistant_store)
    try:
        await tell_missed()
    except StoreError:
        pass


def _until_next(now: float) -> float:
    """Seconds to the next reminder's time, so it rings then and not up to a look later."""
    try:
        ahead = [when - now for row in reminders.open()
                 if (when := due(row)) is not None and not row.get("due_date") and when > now]
    except StoreError:
        return LOOK_EVERY_S
    return max(0.2, min([LOOK_EVERY_S, *ahead]))


async def run(assistant_store, hub) -> None:
    global _wake
    _wake = asyncio.Event()
    try:
        while True:
            _wake.clear()
            try:
                await step(assistant_store, hub)
            except Exception:  # noqa: BLE001 - one bad look must not end the alerts
                _log.warning("reminder alerts failed once", exc_info=True)
            try:
                await asyncio.wait_for(_wake.wait(), _until_next(time.time()))
            except asyncio.TimeoutError:
                pass
    finally:
        _wake = None
