"""Desktop notifications on Linux. The service has no window, so Harbor's card shows them.

    shown = await notify.send("Stand-up", "In 10 minutes", key="reminder:42",
                              actions=[("snooze", "Snooze")], on_action=snooze)

The card is asked over the event stream, {"type": "ui_notify", "notice": id, "key", "title",
"body", "urgency", "sound", "actions": [[id, label]], "expires"}, and answers as it does any
request (outbox.complete). A pressed button comes back as POST /linux/notify. The title and
body are plain text: the card escapes them, and neither side logs them.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Sequence

log = logging.getLogger(__name__)

URGENCIES = ("normal", "critical")
SOUNDS = ("", "alarm", "reminder")
ANSWER_S = 10.0
_KEPT = 200         # notices whose buttons still work
TOO_LATE = "That notification had run out, so nothing was done."


class TooLate(Exception):
    """The button was pressed after the notice's `expires`. Nothing was done."""


@dataclass
class _Notice:
    key: str
    actions: frozenset[str]
    on_action: Callable[[str], object]
    expires: float | None = None


_notices: OrderedDict[str, _Notice] = OrderedDict()     # notice id -> what its buttons do


async def send(title: str, body: str, *, key: str, urgency: str = "normal", sound: str = "",
               actions: Sequence[tuple[str, str]] = (), on_action: Callable[[str], object] | None = None,
               expires: float | None = None) -> bool:
    """Show a notification; the same `key` replaces the one before. True once the desktop has
    taken it. False when no card is open or it didn't say so: it may not have been seen.

    `on_action(action id)` is called on the service's loop, once, for the first button
    pressed. `expires` is when it stops mattering, in epoch seconds: from then on its buttons
    are refused, also when the desktop still shows it."""
    from service.assistant import outbox
    if urgency not in URGENCIES or sound not in SOUNDS or not key or not title.strip():
        raise ValueError("a notification needs a key, a title, and a known urgency and sound")
    offered = [[str(name), str(label)] for name, label in actions]
    if offered and on_action is None:
        raise ValueError("a notification with buttons needs on_action")
    if not outbox.hub.has_subscribers:
        return False
    notice = uuid.uuid4().hex
    _forget(key)
    if offered:
        _notices[notice] = _Notice(key, frozenset(name for name, _label in offered), on_action, expires)
        while len(_notices) > _KEPT:
            _notices.popitem(last=False)
    result = await outbox.request("ui_notify", {
        "notice": notice, "key": key, "title": title, "body": body, "urgency": urgency,
        "sound": sound, "actions": offered, "expires": expires}, ANSWER_S)
    # Kept when the answer is only late: it may be on the screen, and its buttons must work.
    return result.get("ok") is True


async def close(key: str) -> None:
    """Take the notification with this key off the screen, if it is there."""
    from service.assistant import outbox
    _forget(key)
    await outbox.hub.publish({"type": "ui_notify_close", "key": key}, durable=False)


def _forget(key: str) -> None:
    for notice in [found for found, row in _notices.items() if row.key == key]:
        del _notices[notice]


def pressed(notice: str, action: str) -> bool:
    """A button was pressed. False when that notice is gone, was used already, or never had
    that button; TooLate when it had run out. Call on the service's loop."""
    row = _notices.get(notice)
    if row is None or action not in row.actions:
        return False
    del _notices[notice]
    if row.expires is not None and time.time() >= row.expires:
        raise TooLate(TOO_LATE)
    try:
        result = row.on_action(action)
        if asyncio.iscoroutine(result):
            from service.linux import capabilities
            capabilities.background(result, "notification button")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - a button never ends the service
        from service.linux import executors
        log.error("a notification button failed: %s", executors.where(exc))
    return True
