"""Reminders, kept by Harbor on this computer. They need no account, so they always work."""
from __future__ import annotations

import asyncio
import time

AREA = "reminders"
TOOLS = {
    "add_reminder": ("create_reminder",), "update_reminder": ("update_reminder",),
    "complete_reminder": ("complete_reminder",), "search_reminders": (),
    # Harbor's list holds events and reminders together, so these can reach either.
    "clear_reminders": ("cancel_calendar_event", "delete_reminder"),
    "clear_past_reminders": ("cancel_calendar_event", "delete_reminder"),
}


def tools() -> dict[str, str]:
    return dict.fromkeys(TOOLS, "")


def doctor() -> list[tuple[str, str, str]]:
    from service.providers.tasks.store import StoreError, reminders
    try:
        count = len(reminders.open())
    except StoreError as exc:
        return [("Reminders", "missing", str(exc))]
    return [("Reminders", "ok", "Kept on this computer. "
             + ("None are open." if not count else "1 is open." if count == 1 else f"{count} are open."))]


def start(app) -> None:
    from service.assistant.hub import hub
    from service.assistant.store import assistant_store
    from service.linux import capabilities, executors
    from service.providers.tasks import alerts, executor, feed, sync
    from service.providers.tasks import tools as reminder_tools
    reminder_tools.install()
    for kind in executor.KINDS:
        executors.register(kind, executor.handle, calls_begin=True)
    hub.listen("sync_assistant_sources_now", lambda event: feed.refresh_soon()
               if "reminders" in (event.get("sources") or ["reminders"]) else None)
    capabilities.background(feed.run(), "reminders")
    capabilities.background(sync.run(), "reminder sync")
    capabilities.background(alerts.run(assistant_store, hub), "reminder alerts")
    try:
        from service.linux import signals
    except ImportError:
        return                      # the alert loop's own clock still catches a wake
    signals.on_resume(alerts.wake)


def _public(row: dict) -> dict:
    from service.providers.tasks import repeats
    from service.providers.tasks.store import due, source_id
    return {"id": source_id(row), "title": row["title"], "due_ts": due(row),
            "due_date": row.get("due_date"), "repeat": repeats.describe(row.get("repeat") or ""),
            "snoozed": row.get("snoozed_until") is not None}


def routers() -> list:
    from fastapi import APIRouter, HTTPException

    from service import hostplatform
    from service.providers.tasks import feed, repeats, sync
    from service.providers.tasks.store import StoreError, reminders
    router = APIRouter(prefix="/providers/reminders")

    async def change(work, *args) -> dict:
        # The same change as the tool makes, so it is refused whenever the tool is hidden.
        if reason := hostplatform.mac_only_reason("update_reminder"):
            raise HTTPException(status_code=409, detail=reason)
        try:
            row = await asyncio.to_thread(work, *args)
        except (StoreError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if row is None:
            raise HTTPException(status_code=404, detail="That reminder isn't there any more.")
        feed.refresh_soon()
        return _public(row)

    @router.get("")
    async def listed() -> dict:
        try:
            return {"reminders": [_public(row) for row in await asyncio.to_thread(reminders.open)]}
        except StoreError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.get("/sync")
    async def synced() -> dict:
        return await asyncio.to_thread(sync.status)

    @router.post("/sync")
    async def choose_list(body: dict) -> dict:
        """{"account", "list"} to sync with that list, or {} to stop."""
        account, list_id = body.get("account"), body.get("list")
        try:
            if account or list_id:
                await asyncio.to_thread(sync.choose, str(account or ""), str(list_id or ""))
            else:
                await asyncio.to_thread(sync.stop)
        except sync.SyncError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await asyncio.to_thread(sync.status)

    @router.post("/{reminder_id}/snooze")
    async def snooze(reminder_id: str, body: dict) -> dict:
        minutes = body.get("minutes", 10)
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 1 <= minutes <= 10080:
            raise HTTPException(status_code=422, detail="minutes must be from 1 to 10080")
        return await change(reminders.snooze, reminder_id, time.time() + minutes * 60)

    @router.post("/{reminder_id}/repeat")
    async def repeat(reminder_id: str, body: dict) -> dict:
        rule = repeats.parse(str(body.get("repeat") or ""))
        if rule is None:
            raise HTTPException(status_code=422, detail="Harbor can't repeat a reminder that way.")
        return await change(reminders.set_repeat, reminder_id, rule)

    return [router]
