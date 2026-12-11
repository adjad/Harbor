"""Who carries out an action on Linux. A Mac hands sends, calendar changes and reminder
changes to the Harbor app over its event stream; on Linux the service does them itself,
through the handler a feature registered (service/assistant/outbox.py calls run()).

    executors.register("send_email", send)      # in the feature's start(app)

    async def send(event: dict) -> dict:        # or a plain function, run in a thread
        return {"ok": True, "status": "succeeded", "error": ""}

`event` is what the Mac app is sent: type, action_id and the payload's own fields. The
result has the same fields the Mac app reports for that kind. A tool that needs a kind is
offered only while its executor is registered (service/linux/capabilities.py).

- Raise NotAttempted("plain sentence") only when nothing can have been sent or changed.
- Any other exception, or a result that isn't valid, is reported as unknown: it may have
  happened, so it is never tried again by itself.
- Raise it only before the first recipient is contacted. Once one of several has been,
  nothing can be proved about the whole send any more: let the error out instead.
- A handler still working when the caller stops waiting (a Stop, a timeout) is left to
  finish. When Harbor quits or is reset, what is running gets a few seconds and nothing new
  starts; what still isn't done is cut off and reported as unknown. finish() does that.
- A change cut off between its claim and its saved receipt is never tried again: the next
  request for it says unknown. Reading the item back to settle it is the calendar and
  reminder parts' job (AssistantStore.complete_calendar_action(..., reconcile=True)).

ask_shell() is the other direction: the few things only a program with a window can do
(the clipboard on GNOME, a picture of the screen), asked of the Linux shell.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Awaitable, Callable, Coroutine

log = logging.getLogger(__name__)

Handler = Callable[[dict], "dict | Awaitable[dict]"]

_handlers: dict[str, Handler] = {}
_service_loop: asyncio.AbstractEventLoop | None = None
_running: set[asyncio.Task] = set()     # actions being carried out now
_closing = False                        # Harbor is quitting or being reset: start nothing

CLOSING = "Harbor was closing, so nothing was done."
NOTHING_SET_UP = "Nothing on this computer is set up for Harbor to do that, so nothing was done."


class NotAttempted(Exception):
    """Proof that nothing was sent or changed. Its text is shown to the person."""


def register(kind: str, handler: Handler) -> Callable[[], None]:
    """Make `handler` carry out `kind`. Returns a function that takes it back. One
    handler per kind: a second one would leave it unclear which account acted."""
    if not isinstance(kind, str) or not kind or not callable(handler):
        raise TypeError("register() needs an action name and a function")
    if _handlers.get(kind, handler) is not handler:
        raise ValueError(f"{kind} already has an executor")
    _handlers[kind] = handler
    from service.linux import capabilities
    capabilities.executors_changed()

    def unregister() -> None:
        if _handlers.get(kind) is handler:
            del _handlers[kind]
            capabilities.executors_changed()
    return unregister


def in_service() -> bool:
    """Whether this host's service carries out actions itself (Linux)."""
    from service import hostplatform
    return hostplatform.IS_LINUX


def handler(kind: str) -> Handler | None:
    """The handler for `kind`, or None. Always None on a Mac."""
    return _handlers.get(kind) if in_service() else None


def available(kind: str | None = None) -> bool:
    """Whether `kind` can be carried out here (with no kind: whether anything can)."""
    return in_service() and (bool(_handlers) if kind is None else kind in _handlers)


def ready(hub, kind: str | None = None) -> bool:
    """Whether work that a Mac leaves until the Harbor app is connected may go ahead: there,
    whether the app is on `hub`. Here the service reads and acts by itself, so reading never
    waits for a window, and an action (`kind`) needs only its executor."""
    if not in_service():
        return bool(hub.has_subscribers)
    return kind is None or available(kind)


async def call(kind: str, event: dict) -> dict:
    """Run the handler for `event` and return its result dict. NotAttempted and every
    other exception come out; outbox.py decides what each one means."""
    work = _handlers.get(kind)
    if _closing or work is None:
        raise NotAttempted(CLOSING if _closing else NOTHING_SET_UP)
    try:
        result = (work(dict(event)) if inspect.iscoroutinefunction(work)
                  else await asyncio.to_thread(work, dict(event)))
        if inspect.isawaitable(result):
            result = await result
    except SystemExit as exc:               # it would end the whole service
        raise RuntimeError(f"the {kind} executor tried to stop Harbor") from exc
    if not isinstance(result, dict):
        raise TypeError(f"the {kind} executor returned no result")
    return result


def run(work: Coroutine, name: str) -> None:
    """Carry out one action apart from the request waiting for it (outbox.py)."""
    task = asyncio.get_running_loop().create_task(work, name=name)
    _running.add(task)
    task.add_done_callback(_running.discard)


async def finish(seconds: float) -> list[str]:
    """Harbor is quitting or being reset: start no more actions, give the running ones
    `seconds` to finish, then cut off the rest, whose callers are told the outcome is
    unknown. Returns the kinds that were cut off. A plain function's thread can't be stopped."""
    global _closing
    _closing = True
    if not _running:
        return []
    _done, left = await asyncio.wait(set(_running), timeout=seconds)
    for task in left:
        task.cancel()
    if left:
        log.warning("%d action(s) didn't finish before Harbor stopped", len(left))
        await asyncio.wait(left, timeout=0.5)
    await asyncio.sleep(0)                  # the requests waiting for them hear first
    return sorted(task.get_name() for task in left)


_WHAT = {
    "send_email": "Sending an email", "reply_to_email": "Sending an email reply",
    "forward_email": "Forwarding an email", "send_message": "Sending a message",
    "create_calendar_event": "Adding a calendar event", "move_calendar_event": "Changing a calendar event",
    "cancel_calendar_event": "Canceling a calendar event", "delete_calendar_event": "Deleting a calendar event",
    "create_reminder": "Adding a reminder", "update_reminder": "Changing a reminder",
    "complete_reminder": "Completing a reminder", "delete_reminder": "Deleting a reminder",
}


def unfinished(kinds: list[str]) -> str:
    """What finish() cut off, for the person: which actions, and nothing that was in them."""
    said = [_WHAT.get(kind, "Something Harbor was doing") for kind in dict.fromkeys(kinds)]
    return " ".join(f"{what} didn't finish in time. Check whether it went through." for what in said)


def where(error: BaseException) -> str:
    """An action's error for the log: its type and place, never its text, which can hold
    an address or a title."""
    at = error.__traceback__
    while at is not None and at.tb_next is not None:
        at = at.tb_next
    return type(error).__name__ + (f" at {at.tb_frame.f_code.co_filename}:{at.tb_lineno}" if at else "")


# -- asking the shell ----------------------------------------------------------------

def bind(loop: asyncio.AbstractEventLoop | None) -> None:
    """The service's event loop, set when it starts."""
    global _service_loop, _closing
    _service_loop, _closing = loop, False


def ask_shell(kind: str, payload: dict, timeout: float) -> dict | None:
    """Ask the Linux shell to do something and wait for its answer, from a worker thread.

    None when no shell is connected, or on the event loop's own thread, where waiting
    would stop the answer arriving. {"ok": False, "error": ...} when it didn't answer in
    time, which does not prove that nothing happened."""
    from service.assistant import outbox
    if kind in outbox.OUTBOUND | outbox.NATIVE:
        raise ValueError(f"{kind} is carried out by an executor, never by the shell")
    loop = _service_loop
    if loop is None or loop.is_closed() or not outbox.hub.has_subscribers:
        return None
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        log.error("ask_shell(%s) was called on an event loop's thread", kind)
        return None
    waiting = asyncio.run_coroutine_threadsafe(outbox.request(kind, payload, timeout), loop)
    try:
        return waiting.result(timeout + 5)
    except Exception as exc:  # noqa: BLE001 - the loop stopped, or the request was cancelled
        waiting.cancel()
        return {"ok": False, "error": f"Harbor's window didn't answer ({type(exc).__name__})."}
