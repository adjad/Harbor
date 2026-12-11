"""Carries out the reminder actions the Mac app carries out there: create, update,
complete and delete, each checked by reading the reminder back from the file.

Takes the published event and returns the same result the app returns
(service/assistant/verified_reminders.validate_result). Nothing here is retried, and nothing
is saved once the person has been answered (executors.begin).
"""
from __future__ import annotations

from service.linux import executors
from service.providers.tasks.store import ReminderStore, StoreError, due, reminders, source_id

KINDS = ("create_reminder", "update_reminder", "complete_reminder", "delete_reminder")
_GONE = "That reminder isn't there any more, so nothing was changed."
_CHANGED = "That reminder changed since Harbor last read it, so nothing was changed. Ask again."


def _failed(error: str) -> dict:
    return {"ok": False, "status": "failed", "error": error}


def _unknown(error: str) -> dict:
    return {"ok": False, "status": "unknown", "error": error}


def _same_minute(a, b) -> bool:
    return (a is None) == (b is None) and (a is None or int(a // 60) == int(b // 60))


def _is_target(row: dict, event: dict) -> bool:
    """The reminder is still the one that was approved: its title and its due time."""
    if row["title"] != event["expected_title"]:
        return False
    if event.get("expected_due_date"):
        return row.get("due_date") == event["expected_due_date"]
    return not row.get("due_date") and _same_minute(due(row), event.get("expected_due_ts"))


def _read_back(row: dict | None, event: dict) -> dict:
    if row is None:
        return _unknown("Harbor couldn't read the reminder back, so it can't confirm the change.")
    result = {"ok": True, "status": "succeeded", "error": "",
              "source_id": source_id(row), "title": row["title"]}
    if event.get("all_day"):
        matches = row.get("due_date") == event["due_date"]
        result.update(all_day=True, due_date=row.get("due_date"))
    else:
        matches = not row.get("due_date") and _same_minute(due(row), event["due_ts"])
        result["due_ts"] = due(row)
    if not matches or row["title"] != event["title"]:
        return _unknown("The reminder doesn't read back the way it was asked for.")
    return result


def _find(event: dict, store: ReminderStore) -> dict | None:
    return (store.by_action(event["action_id"]) if event["type"] == "create_reminder"
            else store.get(event["source_id"]))


def _save(event: dict, store: ReminderStore) -> None:
    kind = event["type"]
    timed = {"due_date": event.get("due_date")} if event.get("all_day") else {"due_ts": event.get("due_ts")}
    if kind == "create_reminder":
        store.create(event["title"], kind=event["commitment_kind"], action_id=event["action_id"], **timed)
    elif kind == "update_reminder":
        store.update(event["source_id"], title=event["title"], **timed)
    elif kind == "complete_reminder":
        store.complete(event["source_id"])
    else:
        store.delete(event["source_id"])


def _outcome(event: dict, before: dict | None, after: dict | None) -> dict:
    kind = event["type"]
    if kind in ("create_reminder", "update_reminder"):
        return _read_back(after, event)
    done = {"ok": True, "status": "succeeded", "error": "", "source_id": event["source_id"]}
    if kind == "complete_reminder":
        # A repeating one is finished for this time and stays in the list for its next.
        finished = after is not None and after.get("done_ts") is not None and (
            after.get("completed_ts") is not None or after.get("done_due") == due(before))
        return {**done, "is_completed": True} if finished else _unknown(
            "Harbor couldn't confirm that the reminder was finished.")
    return {**done, "is_absent": True} if after is None else _unknown(
        "Harbor couldn't confirm that the reminder was deleted.")


def run(event: dict, store: ReminderStore = reminders) -> dict:
    """Blocking (one small file): call it off the event loop. "Failed" is said only before
    anything is saved, or when the file, read again after a save that failed, is unchanged."""
    kind = event["type"]
    if kind not in KINDS:
        return _failed("Harbor can't do that with a reminder.")
    try:
        before = _find(event, store)
    except StoreError as exc:
        return _failed(str(exc))
    if kind != "create_reminder":
        if before is None or before.get("completed_ts") is not None:
            return _failed(_GONE)
        if not _is_target(before, event):
            return _failed(_CHANGED)
    executors.begin()
    problem = ""
    try:
        _save(event, store)
    except StoreError as exc:
        problem = str(exc)
    try:
        after = _find(event, store)
    except StoreError:
        return _unknown("Harbor couldn't read its reminders file afterwards, so it can't say whether this was saved.")
    # On a home folder kept on a server, a save can report an error and still have been made.
    if problem and after == before and not (kind == "create_reminder" and after):
        return _failed(problem)
    return _outcome(event, before, after)


def look_up(event: dict, store: ReminderStore = reminders) -> dict | None:
    """What became of a change Harbor started before it stopped (service/providers/readback.py).
    Only reads. This file is the only copy, so "it isn't there" proves it was never made."""
    kind = event["type"]
    stopped = "Harbor stopped before this was done, so nothing was changed."
    try:
        row = store.by_action(event["action_id"]) if kind == "create_reminder" else store.get(event["source_id"])
    except StoreError:
        return None
    if kind == "create_reminder":
        return _failed(stopped) if row is None else _read_back(row, event)
    done = {"ok": True, "status": "succeeded", "error": "", "source_id": event["source_id"]}
    if kind == "delete_reminder" and row is None:
        return {**done, "is_absent": True}
    if row is not None:
        if kind == "update_reminder" and (result := _read_back(row, event))["ok"]:
            return result
        if kind == "complete_reminder" and row.get("done_ts") is not None:
            if row.get("completed_ts") is not None or (
                    row.get("repeat") and _same_minute(row.get("done_due"), event.get("expected_due_ts"))):
                return {**done, "is_completed": True}
        if row.get("completed_ts") is None and _is_target(row, event):
            return _failed(stopped)
    return _unknown("Harbor stopped while changing this reminder and it has changed since, "
                    "so Harbor can't say whether that was done.")


async def handle(event: dict) -> dict:
    import asyncio

    from service.providers.tasks import feed
    try:
        result = await asyncio.to_thread(run, event)
    except asyncio.CancelledError:
        executors.start().give_up()         # the thread goes on: it must not save any more
        raise
    feed.refresh_soon()
    return result
