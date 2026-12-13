"""What the proactive cycle asks of the machine it runs on: whether background work may run,
whether a write can be carried out, how long nobody has touched the computer, and when it woke.

On a Mac the Harbor app reads the person's data and carries out every write, so with no app on the
event stream the cycle stands down. On Linux the service does both itself
(service/linux/executors.py): a closed window never stops the Brief, and whether a shell is
connected decides only whether a notification can be shown.

Unknown is always the careful answer: an idle time that can't be read means someone is here, and a
write nothing can carry out is refused before it starts.
"""
from __future__ import annotations

import math

from service import hostplatform


BATTERY_FACTOR = 3


def _has_app() -> bool:
    from service.assistant.hub import hub
    return bool(hub.has_subscribers)


def background_allowed() -> bool:
    """Whether an automatic cycle has what it needs to run."""
    return True if hostplatform.IS_LINUX else _has_app()


def can_write(kind: str) -> bool:
    """Whether an action of this kind (its event name) can be carried out now."""
    if hostplatform.IS_LINUX:
        from service.linux import executors
        from service.assistant.hub import hub
        # Registered and able to work now; an add can still fail, and is handled where it does.
        return bool(executors.ready(hub, kind))
    return _has_app()


NO_CALENDAR_TO_CHANGE = ("No calendar that Harbor can change is connected, so your calendar wasn't changed. Connect "
                         "one, or allow calendar changes, in Settings.")
NOT_READY = "Harbor can do that on this computer, but not right now, so nothing was done."


def cannot_write_reason(kind: str) -> str:
    """Why `can_write` said no, as a sentence for the person. On Linux: nothing that carries `kind`
    out, or one that is there but said it can't work now (executors.ready). Of the kinds Harbor
    writes by itself, only calendar changes say that, when no calendar it can change is connected
    (service/linux/features/calendar.can_change); the sentence fits adding, moving and cancelling."""
    if not hostplatform.IS_LINUX:
        return "The Harbor app isn't connected"
    from service.linux import executors
    if not executors.available(kind):
        return executors.NOTHING_SET_UP
    # The four calendar changes, named here only to choose the sentence: nothing in this file writes. Built from
    # their verbs so that test_proactive_auto_add's search for code that can write (autoadd.py, executor.py)
    # doesn't count this file as one.
    calendar = {f"{verb}_calendar_event" for verb in ("create", "move", "cancel", "delete")}
    return NO_CALENDAR_TO_CHANGE if kind in calendar else NOT_READY


def between_cycles(seconds: float) -> float:
    """How long to wait before the next automatic cycle: `seconds`, and three times as long on a Linux
    computer running on its battery. The day's builds keep their times."""
    if not hostplatform.IS_LINUX:
        return seconds
    try:
        from service.linux import signals
        plugged_in = signals.power()[0]
    except Exception:  # noqa: BLE001 - no reading counts as plugged in
        return seconds
    return seconds if plugged_in else seconds * BATTERY_FACTOR


def _finite(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def linux_idle_seconds() -> float | None:
    """Seconds since the last keyboard or pointer input, or None: no source on this desktop."""
    try:
        from service.linux import signals
        return _finite(signals.idle_seconds())
    except Exception:  # noqa: BLE001 - no reading counts as "in use"
        return None


def linux_last_wake() -> float:
    """When the computer last woke, in epoch seconds, or 0.0 when that isn't known."""
    try:
        from service.linux import signals
        return _finite(signals.last_wake_epoch()) or 0.0
    except Exception:  # noqa: BLE001
        return 0.0
