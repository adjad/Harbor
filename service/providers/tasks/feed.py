"""Posts Harbor's reminders into the service the way the Mac app posts the ones it reads:
one full snapshot at a time, through the same function, so Ask, Day and the Brief see no
difference. Posted after every change and at least every two minutes, because Day calls a
source stale after three."""
from __future__ import annotations

import asyncio
import logging
import time

from service.providers.tasks.store import StoreError, due, reminders, source_id

_log = logging.getLogger(__name__)

LIST_NAME = "Reminders"
HEARTBEAT_S = 100.0

_wake: asyncio.Event | None = None
_loop: asyncio.AbstractEventLoop | None = None
_posting: asyncio.Lock | None = None
_last_started = 0.0


def snapshot(store=reminders) -> tuple[list[dict], list[dict]]:
    """(dated rows, undated rows) as the sync route takes them."""
    dated, undated = [], []
    for row in store.open():
        when = due(row)
        shared = {"source_id": source_id(row), "title": row["title"], "context": LIST_NAME}
        if when is None:
            undated.append({**shared, "created_ts": row.get("created_ts")})
        else:
            dated.append({**shared, "kind": row.get("kind") or "reminder", "when_ts": when,
                          "all_day": bool(row.get("due_date")), "due_date": row.get("due_date"),
                          "location": ""})
    return dated, undated


async def post(store=reminders) -> bool:
    """Read the file and post it. A file that can't be read is reported as unavailable,
    never as "no reminders"."""
    global _last_started, _posting
    if _posting is None:
        _posting = asyncio.Lock()
    async with _posting:
        # Each snapshot must begin strictly after the one before it.
        started = _last_started = max(time.time(), _last_started + 0.001)
        body: dict = {"source": "reminders", "events": []}
        try:
            await asyncio.to_thread(store.roll)
            dated, undated = await asyncio.to_thread(snapshot, store)
            body.update(events=dated, undated=undated, undated_total=len(undated),
                        diagnostics={"authorized": True, "count": len(dated),
                                     "snapshot_started_at": started})
        except StoreError as exc:
            body["diagnostics"] = {"authorized": True, "available": False,
                                   "snapshot_started_at": started, "reason": str(exc)}
        from service.providers import ingest
        await ingest.ingest_calendar(body)
        return "undated" in body


def refresh_soon() -> None:
    """After a change in Harbor: post it, and pass it on to a synced list."""
    from service.providers.tasks import sync
    post_soon()
    sync.soon()


def post_soon() -> None:
    """Post again now. Safe from any thread; does nothing before `run` has started."""
    wake, loop = _wake, _loop
    if wake is None or loop is None or loop.is_closed():
        return
    loop.call_soon_threadsafe(wake.set)


async def run(store=reminders) -> None:
    """The background loop: post, then wait for a change or the heartbeat."""
    global _wake, _loop, _posting
    _wake, _loop, _posting = asyncio.Event(), asyncio.get_running_loop(), asyncio.Lock()
    from service.providers import readback
    from service.providers.tasks import executor
    try:
        try:
            await readback.settle(executor.KINDS, lambda event: asyncio.to_thread(executor.look_up, event, store))
        except Exception:  # noqa: BLE001 - those stay unconfirmed until the next start
            _log.warning("unconfirmed reminder changes could not be looked up", exc_info=True)
        while True:
            _wake.clear()
            try:
                await post(store)
            except Exception:  # noqa: BLE001 - one failed post must not end the feed
                _log.warning("reminders could not be posted", exc_info=True)
            try:
                await asyncio.wait_for(_wake.wait(), HEARTBEAT_S)
            except asyncio.TimeoutError:
                pass
    finally:
        _wake = _loop = None
