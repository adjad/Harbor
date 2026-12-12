"""After a crash or a power cut: what became of a change that had started.

A calendar or reminder change is claimed, made, and then its receipt is saved. When Harbor
stops between the claim and the receipt, nobody knows whether the change was made. This
looks the exact item up and saves the receipt it can prove. It only reads: the change itself
is never sent again, and what can't be proven is saved as unknown.
"""
from __future__ import annotations

import inspect
import json
import logging
import time
from typing import Awaitable, Callable

_log = logging.getLogger(__name__)

# The look-up's answer when it couldn't look (offline, a locked keyring): try again later.
LATER = None
# An older one than this was seen to by the person long ago.
KEEP_LOOKING_S = 30 * 86400.0
_NOT_LOOKED_UP = "Harbor stopped before this was confirmed and couldn't look it up afterwards"


def unconfirmed(kinds, store=None, before: float | None = None) -> list[dict]:
    """The changes of these kinds that an earlier run of Harbor claimed and left without a
    receipt, oldest first. One this run is making now is never among them."""
    from service.assistant import scheduler
    from service.assistant.store import assistant_store
    store, kinds = store or assistant_store, tuple(kinds)
    with store.transaction(write=False) as db:
        rows = db.execute(
            "SELECT id,kind,payload,claim_token,claimed_at FROM assistant_events WHERE claim_token IS NOT NULL "
            f"AND result IS NULL AND claimed_at<? AND kind IN ({','.join('?' * len(kinds))}) ORDER BY claim_order",
            (scheduler.STARTED_AT if before is None else before, *kinds)).fetchall()
    return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]


async def settle(kinds, look_up: Callable[[dict], "dict | None | Awaitable[dict | None]"], store=None,
                 before: float | None = None, now: float | None = None) -> int:
    """Look each one up and save its receipt. Returns how many are still waiting."""
    from service.assistant.store import assistant_store
    store, waiting = store or assistant_store, 0
    for row in unconfirmed(kinds, store, before):
        try:
            result = look_up(row["payload"])
            if inspect.isawaitable(result):
                result = await result
            if result is LATER:
                if (time.time() if now is None else now) - row["claimed_at"] < KEEP_LOOKING_S:
                    waiting += 1
                    continue
                result = {"ok": False, "status": "unknown", "error": _NOT_LOOKED_UP}
            store.complete_calendar_action(row["id"], row["kind"], row["claim_token"], result)
            _log.info("a %s from before Harbor stopped is %s", row["kind"], result["status"])
        except Exception as exc:  # noqa: BLE001 - one bad row must not hide the others
            waiting += 1
            _log.warning("a %s from before Harbor stopped could not be settled (%s)",
                         row["kind"], type(exc).__name__)
    return waiting
