"""Who carries out an action on Linux. A Mac hands sends, calendar changes and reminder
changes to the Harbor app over its event stream; on Linux the service does them itself,
through the handler a feature registered (service/assistant/outbox.py calls run()).

    executors.register("send_email", send, calls_begin=True)     # in the feature's start(app)

    async def send(event: dict) -> dict:        # or a plain function, run in a thread
        ...                                     # look things up, build the message
        executors.begin()                       # right before anything can leave or change
        return {"ok": True, "status": "succeeded", "error": ""}

`event` is what the Mac app is sent: type, action_id and the payload's own fields. The
result has the same fields the Mac app reports for that kind. A tool that needs a kind is
offered only while its executor is registered (service/linux/capabilities.py).

- can_run=check, when registering, says whether it could work right now: calendar registers
  at start-up, also with no account connected. `check()` returns True or False from what
  Harbor already knows: quickly (it runs on the service's event loop), without the network
  and without opening a locked store. Anything but True, an error included, is "not now".
  Work Harbor starts by itself asks ready(); what a person asks for still runs, and the
  handler tells them what is missing.
- Raise NotAttempted("plain sentence") only when nothing can have been sent or changed.
- Any other exception, or a result that isn't valid, is reported as unknown: it may have
  happened, so it is never tried again by itself.
- Raise it only before the first recipient is contacted. Once one of several has been,
  nothing can be proved about the whole send any more: let the error out instead.
- begin() is the point of no return, and the only one: once the person has been answered
  (a timeout, a Stop, Harbor quitting), it raises NotAttempted, so nothing starts behind
  their back. Every send and every calendar or reminder change must call it right before the
  first request that could take effect, in whatever thread makes that request, and
  declares so when it registers (calls_begin=True); registering without that is refused. A
  success without it is reported as unknown. A change that turns out to be there already
  calls it too.
- NotAttempted after begin() is reported as unknown. When handing it over failed and the
  other side provably never got it, raise HandOverFailed("plain sentence") instead.
- A calendar or reminder change that the other side refused may also return {"ok": False,
  "status": "failed", "error": "plain sentence"} after begin(), as the Mac app does, and can
  then be asked for again. It must be true of every request the action made: one that timed
  out or lost its connection makes the whole change unknown. A send can't return this.
- Once the handler has returned or raised, nothing it left behind can begin().
- unwaited() is for Harbor's own background writes. Never enter it in anything an action's
  handler waits for: not in a child task, which looks like a background one, and not in a raw
  thread (run_in_executor, Thread), which inherits no action to recognise. Code can't catch
  either, nor a calls_begin=True that isn't so; both are for review to check.
- A handler past begin() when the caller stops waiting is left to finish, and the person is
  told the outcome is unknown. Before begin(), they are told that nothing was done. When
  Harbor quits or is reset, what is running gets a few seconds and nothing new starts; what
  still isn't done is cut off. finish() does that.
- A change cut off between its claim and its saved receipt is never tried again: the next
  request for it says unknown. Reading the item back to settle it is the calendar and
  reminder parts' job (AssistantStore.complete_calendar_action(..., reconcile=True)).

ask_shell() is the other direction: the few things only a program with a window can do
(the clipboard on GNOME, a picture of the screen), asked of the Linux shell.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import logging
import threading
from typing import Awaitable, Callable, Coroutine

log = logging.getLogger(__name__)

Handler = Callable[[dict], "dict | Awaitable[dict]"]

_handlers: dict[str, Handler] = {}
_checks: dict[str, tuple[Handler, Callable[[], bool] | None]] = {}     # kind -> its handler, and can_run
_unsure: set[str] = set()               # kinds whose can_run failed: logged once
_service_loop: asyncio.AbstractEventLoop | None = None
_running: dict[asyncio.Task, Start] = {}    # actions being carried out now
_closing = False                        # Harbor is quitting or being reset: start nothing

CLOSING = "Harbor was closing, so nothing was done."
NOTHING_SET_UP = "Nothing on this computer is set up for Harbor to do that, so nothing was done."

TOO_LATE = "Harbor didn't get to this in time, so nothing was done."
STOPPED = "Harbor stopped with an error before it began, so nothing was done."


class NotAttempted(Exception):
    """Proof that nothing was sent or changed. Its text is shown to the person. After
    begin() it proves nothing, and the person is told the outcome is unknown."""


class HandOverFailed(NotAttempted):
    """The same proof for a hand-over that failed after begin(): the program or server that
    was to send or save it provably never got it. Believed only when the action called
    begin() exactly once, because an earlier one may have gone out."""


class NotNow(Exception):
    """A write of Harbor's own (unwaited) can't start. Never a NotAttempted: it says nothing
    about any action someone asked for."""


class Start:
    """Whether one action may still start. Its handler and the request waiting for it race
    for this, from any thread, and exactly one wins: after give_up() says True nothing has
    started and nothing can; when it says False, the action may have taken effect."""

    def __init__(self, *, checked: bool = False, unwaited: bool = False) -> None:
        self._lock = threading.Lock()
        self._begins = 0
        self._closed = self._ended = False
        self._checked = checked             # its handler declared that it calls begin()
        self._unwaited = unwaited
        self._task: asyncio.Task | None = None      # the handler's own

    def begin(self) -> bool:
        """True when the action may go ahead. A second call, for a second recipient, stays
        True after a give_up(), but nothing begins once the handler has ended."""
        with self._lock:
            if self._ended or (self._closed and not self._begins) or (self._unwaited and _closing):
                return False
            self._begins += 1
            return True

    def give_up(self) -> bool:
        with self._lock:
            self._closed = True
            return self._checked and not self._begins

    def end(self) -> int:
        """The handler has ended, so what it left behind (a thread, a child task) may not
        begin any more. How often it had begun, which can't change now."""
        with self._lock:
            self._closed = self._ended = True
            return self._begins


_starts: dict[str, Start] = {}          # by action_id, while the action runs
_current: contextvars.ContextVar[Start] = contextvars.ContextVar("harbor_action_start")


def _needs_begin(kind: str) -> bool:
    from service.assistant import outbox
    return kind in outbox.OUTBOUND | outbox.NATIVE


def start() -> Start:
    """The running action's Start, to carry into a thread that asyncio.to_thread didn't make
    (run_in_executor and Thread don't pass it on). RuntimeError outside an action."""
    try:
        return _current.get()
    except LookupError:
        raise RuntimeError("not inside an action: take executors.start() before changing thread") from None


def begin() -> None:
    """Call right before the first thing that can't be taken back. NotAttempted when the
    person has already been answered; NotNow in an unwaited() write that may not start."""
    this = start()
    if not this.begin():
        raise NotNow("Harbor was closing, or this write had ended") if this._unwaited else NotAttempted(TOO_LATE)


@contextlib.contextmanager
def unwaited():
    """For a write Harbor makes by itself, with nobody waiting for an answer (Day's own blocks,
    a reminder sync), through code that calls begin(). Enter it in the background task that
    writes, around the writes and before any change of thread. It replaces whatever action
    that task inherited: neither can stop or start the other.

    NotNow when Harbor is quitting, and inside an action's own handler, where it would get
    round the check that the person is still waiting. A thread can't tell the two apart, so
    one that inherited an action is refused as well. Neither a child task the handler waits
    for nor a raw thread (run_in_executor, Thread), which inherits nothing, can be told from
    a background write: never enter it there."""
    outer = _current.get(None)
    if outer is not None and not outer._unwaited:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        if task is None or task is outer._task:
            raise NotNow("unwaited() is for a background task, not for an action someone asked for")
    if _closing:
        raise NotNow("Harbor is closing")
    this = Start(unwaited=True)
    token = _current.set(this)
    try:
        yield
    finally:
        this.end()
        _current.reset(token)


def give_up(action_id: str) -> bool:
    """Nobody waits for this action any more (outbox.py). True: it had not begun and now
    never will. False: it had, or it isn't running here."""
    found = _starts.get(action_id)
    return found is not None and found.give_up()


def register(kind: str, handler: Handler, *, calls_begin: bool = False,
             can_run: Callable[[], bool] | None = None) -> Callable[[], None]:
    """Make `handler` carry out `kind`. Returns a function that takes it back. One
    handler per kind: a second one would leave it unclear which account acted.

    calls_begin=True declares that it calls begin() before anything can be sent or changed.
    When the person is told that nothing was done, this is what that rests on, for every error:
    a handler that raises anything before begin() is reported as "nothing was done", not only
    one that raises NotAttempted (call()). So one that writes before begin() and then fails
    tells the person something false. tests/linux/foundation/test_begin_before_write.py checks
    the real ones; add a new one there.
    can_run() says whether it could work right now; see ready()."""
    if not isinstance(kind, str) or not kind or not callable(handler):
        raise TypeError("register() needs an action name and a function")
    if can_run is not None and (not callable(can_run) or inspect.iscoroutinefunction(can_run)
                                or inspect.iscoroutinefunction(getattr(can_run, "__call__", None))):
        raise TypeError(f"{kind}: can_run must be a plain function that returns True or False")
    if calls_begin is not True and _needs_begin(kind):
        raise ValueError(f"{kind} sends or changes something: its executor must call begin() "
                         "first, and say so with calls_begin=True")
    if _handlers.get(kind, handler) is not handler:
        raise ValueError(f"{kind} already has an executor")
    if kind in _handlers and _checks.get(kind, (handler, None)) != (handler, can_run):
        raise ValueError(f"{kind} already has an executor with another can_run")
    _handlers[kind] = handler
    _checks[kind] = (handler, can_run)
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
    """Whether `kind` has an executor here (with no kind: whether anything has). It may still
    have no account to use: ready() asks that."""
    return in_service() and (bool(_handlers) if kind is None else kind in _handlers)


def ready(hub, kind: str | None = None) -> bool:
    """Whether work that a Mac leaves until the Harbor app is connected may go ahead: there,
    whether the app is on `hub`. Here the service reads and acts by itself, so reading never
    waits for a window, and an action (`kind`) needs its executor, which must say that it
    could work right now (can_run). No promise: the action can still fail."""
    if not in_service():
        return bool(hub.has_subscribers)
    if kind is None:
        return True
    work = _handlers.get(kind)
    if work is None:
        return False
    owner, can_run = _checks.get(kind, (None, None))
    if owner is not work or can_run is None:
        return True                         # it has no check, so being there is all there is
    try:
        answer = can_run()
    except KeyboardInterrupt:
        raise
    except BaseException as exc:  # noqa: BLE001 - it can't tell (also when cancelled), so not now
        if kind not in _unsure:
            _unsure.add(kind)
            log.warning("the %s executor couldn't say whether it can run: %s", kind, where(exc))
        return False
    if inspect.iscoroutine(answer):
        answer.close()                      # never awaited: it isn't an answer
    return answer is True


async def call(kind: str, event: dict) -> dict:
    """Run the handler for `event` and return its result dict. A NotAttempted that comes out
    is proof; every other exception means it may have happened (outbox.py). An error from a
    handler that declared it calls begin(), before it did, is proof too: a send that never
    began is never "unknown"."""
    work = _handlers.get(kind)
    if _closing or work is None:
        raise NotAttempted(CLOSING if _closing else NOTHING_SET_UP)
    this = _starts.get(str(event.get("action_id"))) or Start(checked=_needs_begin(kind))
    this._task = asyncio.current_task()
    token = _current.set(this)
    try:
        result = (work(dict(event)) if inspect.iscoroutinefunction(work)
                  else await asyncio.to_thread(work, dict(event)))
        if inspect.isawaitable(result):
            result = await result
    except SystemExit as exc:               # it would end the whole service
        _stopped_before_begin(kind, this, exc)
        raise RuntimeError(f"the {kind} executor tried to stop Harbor") from exc
    except NotAttempted as exc:
        begins = this.end()
        if begins > (1 if isinstance(exc, HandOverFailed) else 0):
            raise RuntimeError(f"the {kind} executor said nothing was done after begin()") from exc
        raise
    except asyncio.CancelledError:          # finish() cut it off
        if _closing and this.give_up():
            raise NotAttempted(CLOSING) from None
        raise
    except Exception as exc:  # noqa: BLE001 - before begin() it is proof; after it, unknown
        _stopped_before_begin(kind, this, exc)
        raise
    finally:
        begins = this.end()
        _current.reset(token)
    if not isinstance(result, dict):
        raise TypeError(f"the {kind} executor returned no result")
    if result.get("ok") is True and not begins and _needs_begin(kind):
        # It can act after the person was told that nothing was done.
        raise RuntimeError(f"the {kind} executor never called begin()")
    return result


def _stopped_before_begin(kind: str, this: Start, error: BaseException) -> None:
    """Raise NotAttempted when the handler failed before it could begin: give_up() then also
    stops anything it left behind from beginning later. Otherwise the caller re-raises, and
    the action may have taken effect."""
    if this.give_up():
        log.warning("the %s executor stopped before it began, so nothing was done: %s", kind, where(error))
        raise NotAttempted(STOPPED) from error


def run(work: Coroutine, name: str, action_id: str) -> None:
    """Carry out one action apart from the request waiting for it (outbox.py)."""
    this = _starts[action_id] = Start(checked=_needs_begin(name))
    task = asyncio.get_running_loop().create_task(work, name=name)
    _running[task] = this

    def done(_task: asyncio.Task) -> None:
        _running.pop(task, None)
        if _starts.get(action_id) is this:
            del _starts[action_id]
    task.add_done_callback(done)


async def finish(seconds: float) -> list[str]:
    """Harbor is quitting or being reset: start no more actions, give the running ones
    `seconds` to finish, then cut off the rest. Returns the kinds whose outcome is unknown;
    the ones that had not begun never will, and their callers are told that nothing was done.
    A plain function's thread can't be stopped, but it can't begin any more either."""
    global _closing
    _closing = True
    if not _running:
        return []
    _done, left = await asyncio.wait(set(_running), timeout=seconds)
    unknown = [task for task in left if not _running[task].give_up()]
    for task in left:
        task.cancel()
    if left:
        log.warning("%d action(s) didn't finish before Harbor stopped", len(left))
        await asyncio.wait(left, timeout=0.5)
    await asyncio.sleep(0)                  # the requests waiting for them hear first
    return sorted(task.get_name() for task in unknown)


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
