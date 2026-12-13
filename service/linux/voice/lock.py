"""Whether the screen is locked. Behind a locked screen Harbor says nothing aloud and hears no
question, because whoever is there may not be its owner. The reading itself is service/linux/signals.py's.

Some desktops announce the lock, which is heard at once. The others are asked every second.

No answer in time, or a question that fails, counts as locked. None is different: every source said
that it isn't there or can't know. A lock screen that tells neither logind nor the desktop can't be
seen from here, and Harbor then speaks and listens as if unlocked: refusing would leave it without a
voice for good on such a computer, and docs/linux/notes/voice.md says so. None right after "locked"
still counts as locked for a while.
"""
from __future__ import annotations

import asyncio
import logging
import time

from service.linux import signals

log = logging.getLogger(__name__)

EVERY_S = 1.0               # how often it is asked while Harbor speaks or listens
_ANSWER_S = 3.0
_REMEMBER_S = 60.0
_SETTLE_S = 6.0             # how long a "not locked" after an announced lock may be an old answer: signals.py keeps
                            # one for up to 5 s. Once "locked" was read, "not locked" is believed at once.

_locked_at: float | None = None
since: float | None = None  # when the lock was first known: announced, or the start of the reading that first saw it
_announced_at: float | None = None


def _read() -> bool | None:
    return signals.screen_locked()


async def locked() -> bool:
    global _locked_at, _announced_at, since
    asked = time.monotonic()
    try:
        said = await asyncio.wait_for(asyncio.to_thread(_read), _ANSWER_S)
    except Exception as error:  # noqa: BLE001 - whatever went wrong, it may be locked
        log.info("voice: could not ask about the lock (%s)", type(error).__name__)
        since = since or asked
        return True
    now = time.monotonic()
    if said:
        _announced_at = None
    elif _announced_at is not None and now - _announced_at < _SETTLE_S:
        return True
    if said is None:
        said = _locked_at is not None and now - _locked_at < _REMEMBER_S
        since = since if said else None
        return said
    _locked_at = now if said else None
    since = (since or asked) if said else None
    return said


async def until_locked() -> float:
    """Returns once the screen is locked: when it was first known to be (see `since`)."""
    announced = asyncio.Event()

    def hear() -> None:
        global _announced_at, _locked_at, since
        _announced_at = _locked_at = time.monotonic()
        since = since or _announced_at
        announced.set()
    forget = signals.on_lock(hear)
    try:
        while not announced.is_set() and not await locked():
            try:
                await asyncio.wait_for(announced.wait(), EVERY_S)
            except TimeoutError:
                pass
    finally:
        forget()
    return since or time.monotonic()


async def until_unlocked() -> None:
    while await locked():
        await asyncio.sleep(EVERY_S)
