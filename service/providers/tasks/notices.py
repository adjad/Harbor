"""One way to show a desktop notification from this part, whatever the desktop offers."""
from __future__ import annotations

import asyncio
import inspect
import logging

_log = logging.getLogger(__name__)


async def show(title: str, body: str, *, key: str, sound: str = "", urgency: str = "normal",
               actions: list[tuple[str, str]] | None = None, on_action=None,
               expires: float | None = None) -> bool:
    """Whether the desktop took it. False means nobody saw it, so it may be tried again."""
    try:
        from service.linux import notify
        return bool(await notify.send(
            title, body, key=key, urgency=urgency, sound=sound, actions=actions or [],
            on_action=_on_loop(on_action), expires=expires))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - no notification service is an ordinary state
        _log.warning("a notification could not be shown (%s)", type(exc).__name__)
        return False


_running: set[asyncio.Task] = set()


def _on_loop(handler):
    """`handler(action_id)` run on this loop, from whichever thread the click comes."""
    if handler is None:
        return None
    loop = asyncio.get_running_loop()

    async def work(action: str) -> None:
        try:
            result = handler(action)
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001 - a click must never end the service's loop
            _log.exception("a notification button failed")

    def start(action: str) -> None:
        task = loop.create_task(work(action))
        _running.add(task)
        task.add_done_callback(_running.discard)

    def clicked(action: str) -> None:
        if not loop.is_closed():
            loop.call_soon_threadsafe(start, action)
    return clicked
