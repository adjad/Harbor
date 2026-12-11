"""Lock the screen or put the computer to sleep through systemd-logind."""
from __future__ import annotations

import os
import time

from service.linux import bus
from service.linux.bus import BusError

# Locking and sleeping may only happen when the person asks for it in that very turn. The
# safety policy that enforces this is not merged yet. Until it is, each action stays hidden
# and is refused here, so a model cannot do either unasked. Turn one to True only with it.
LOCK_NEEDS_ASKING = False
SLEEP_ASKS = False

_LOCK_WAIT = 2.0
_LOGIND = "org.freedesktop.login1"
_PATH = "/org/freedesktop/login1"
_MANAGER = "org.freedesktop.login1.Manager"
_SESSION = "org.freedesktop.login1.Session"
_NOT_ENABLED = {"lock": "Locking the screen from here isn't turned on in this build.",
                "sleep": "Putting the computer to sleep from here isn't turned on in this build."}
_NO_LOGIND = "Harbor needs systemd-logind (or elogind) to lock the screen or put the computer to sleep."
_SLEEP_WORDS = {"challenge": "This computer needs your password or approval to sleep, so Harbor can't do it from here.",
                "no": "This computer isn't set up to sleep.",
                "na": "This computer can't sleep."}


def _enabled(action: str) -> bool:
    return LOCK_NEEDS_ASKING if action == "lock" else SLEEP_ASKS


def _reason(action: str) -> str:
    if not _enabled(action):
        return _NOT_ENABLED[action]
    return "" if bus.has_name(_LOGIND, "system") else _NO_LOGIND


def available() -> dict[str, str]:
    return {action: _reason(action) for action in ("lock", "sleep")}


def _session(system) -> tuple[str, str]:
    """(id, object path) of the login session this service runs in."""
    wanted = os.environ.get("XDG_SESSION_ID", "")
    if wanted:
        try:
            return wanted, system.call(_LOGIND, _PATH, _MANAGER, "GetSession", "s", (wanted,))[0]
        except BusError:
            pass
    try:
        path = system.call(_LOGIND, _PATH, _MANAGER, "GetSessionByPID", "u", (os.getpid(),))[0]
        return str(system.get(_LOGIND, path, _SESSION, "Id")), path
    except BusError:
        pass
    user = system.call(_LOGIND, _PATH, _MANAGER, "GetUser", "u", (os.getuid(),))[0]
    sid, path = system.get(_LOGIND, user, "org.freedesktop.login1.User", "Display")
    return str(sid), path


# "I am not here", "I have no such thing", "you have no session": no word about a lock. The same
# list as foundation's lock check (service/linux/signals.py), which this hands over to once it is in.
_NO_WORD = frozenset({*("org.freedesktop.DBus.Error." + name for name in (
    "ServiceUnknown", "NameHasNoOwner", "UnknownObject", "UnknownInterface", "UnknownMethod",
    "UnknownProperty", "NotSupported")), "org.freedesktop.login1.NoSessionForPID"})
# Connecting failed because there is no bus at all: no library, no socket, nobody listening.
_NO_BUS = (ImportError, FileNotFoundError, ConnectionRefusedError)


def _no_bus_at(which: str) -> bool:
    """The address says there is no bus Harbor can use: none, switched off ("disabled:") or
    only transports it can't speak (tcp:). As foundation's _no_bus_at in signals.py."""
    try:
        found = bus.address(which)
    except BusError:
        return True
    return not any(entry.strip().startswith("unix:") for entry in str(found).split(";"))


def screen_locked() -> bool:
    """Whether the screen may be locked now. Only "there is no bus" and "logind doesn't know"
    count as unlocked: a bus that refuses, fails or doesn't answer in time counts as locked. Lock
    programs that tell nobody (swaylock on its own) are still missed."""
    from service.linux import signals
    ask = getattr(signals, "screen_locked", None)
    if callable(ask):                       # foundation's check, with the screen savers too
        return ask() is True
    if _no_bus_at("system"):
        return False
    try:
        with bus.connect("system") as system:
            try:
                _sid, path = _session(system)
                return system.get(_LOGIND, path, _SESSION, "LockedHint", timeout=1.0) is not False
            except BusError as exc:
                return exc.name not in _NO_WORD
            except (ValueError, TypeError):             # an answer Harbor can't read
                return True
    except BusError as exc:
        return exc.__context__ is not None and not isinstance(exc.__context__, _NO_BUS)


def _lock(system) -> str:
    try:
        sid, path = _session(system)
    except (BusError, ValueError, TypeError):
        return "(Harbor couldn't find the login session of this desktop, so it didn't lock the screen.)"
    try:
        system.call(_LOGIND, _PATH, _MANAGER, "LockSession", "s", (sid,))
    except BusError as exc:
        return f"(The desktop didn't lock the screen: {exc.message.rstrip('.')}.)"
    end = time.monotonic() + _LOCK_WAIT
    while True:
        try:
            if system.get(_LOGIND, path, _SESSION, "LockedHint"):
                return "Locked the screen."
        except BusError:
            break
        if time.monotonic() >= end:
            break
        time.sleep(0.1)
    return ("(I asked the desktop to lock the screen, but it didn't say that it locked. "
            "Check that it did.)")


def _sleep(system) -> str:
    can = system.call(_LOGIND, _PATH, _MANAGER, "CanSuspend")[0]
    if can != "yes":
        return f"({_SLEEP_WORDS.get(can, 'This computer says it can not sleep right now.')})"
    system.call(_LOGIND, _PATH, _MANAGER, "Suspend", "b", (False,))
    return "Asked the computer to sleep."


def lock_or_sleep(action: str) -> str:
    if action not in ("lock", "sleep"):
        return "(error: the action must be exactly 'lock' or 'sleep'.)"
    if not _enabled(action):
        return f"({_NOT_ENABLED[action]})"
    try:
        with bus.connect("system") as system:
            return _lock(system) if action == "lock" else _sleep(system)
    except BusError as exc:
        return f"(The computer didn't {action}: {exc.message.rstrip('.')}.)"
