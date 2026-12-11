"""What this Linux session is doing: idle time, lock, sleep and wake, power, memory pressure.

Every reading comes from the first source that answers, and an answer nobody gave is None
(or "unknown"), never 0: 0 idle seconds would mean "the person is here" and quietly stop
all idle work. Nothing here raises. Polled sources are kept for 5 seconds and none may hold
a caller for more than 2, because a stuck bus must not stall the service. The lock is kept
for half a second and answers within 1, because speech has to stop when the screen locks.

The probes are synchronous: call them from a worker thread. D-Bus goes through
service.linux.bus, imported when needed; a missing library, a refusal or a timeout all mean
"unknown". Sleep and wake are announced through on_resume, so each sleep is one call.
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
import ctypes.util
import importlib
import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Callable

from service.linux import hardware

log = logging.getLogger(__name__)

# Where the kernel publishes its tables. Tests point these at a made-up tree.
PROC = Path("/proc")
SYS = Path("/sys")

CACHE_S = 5.0                  # how long a polled reading is kept
PROBE_S = 2.0                  # the longest any one source may take
LOCK_CACHE_S = 0.5             # the same two for the lock, which is asked once a second
LOCK_PROBE_S = 1.0
TICK_S = 30.0                  # how often the clock is checked for a sleep
SLEEP_GROWTH_S = 1.0           # more suspended time than this between ticks means it slept
DEDUP_S = 60.0                 # a second notice of the same wake inside this is the same wake

NORMAL, WARN, CRITICAL, UNKNOWN = "normal", "warn", "critical", "unknown"
_PSI_WARN_SOME = 10.0          # starting points from the design, not measured
_PSI_CRITICAL_FULL = 5.0
_PSI_CRITICAL_SOME = 40.0
_AVAILABLE_WARN = 0.15         # of MemTotal, when the kernel has pressure files
_AVAILABLE_WARN_NO_PSI = 0.10
_AVAILABLE_CRITICAL_NO_PSI = 0.05

LOGIND = "org.freedesktop.login1"
LOGIND_PATH = "/org/freedesktop/login1"
LOGIND_SESSION = "org.freedesktop.login1.Session"
MUTTER_IDLE = "org.gnome.Mutter.IdleMonitor"
MUTTER_IDLE_PATH = "/org/gnome/Mutter/IdleMonitor/Core"
MUTTER_DISPLAY = "org.gnome.Mutter.DisplayConfig"
MUTTER_DISPLAY_PATH = "/org/gnome/Mutter/DisplayConfig"
UPOWER_PATH = "/org/freedesktop/UPower"
PROPERTIES = "org.freedesktop.DBus.Properties"
# (D-Bus name and interface, path) of the screen savers that say whether they are on. The card
# asks the same ones by the same rule: linux/harbor_shell/card/aloud.py.
SCREEN_SAVERS = (
    ("org.freedesktop.ScreenSaver", "/ScreenSaver"),                    # KDE
    ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver"),    # light-locker
    ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver"),
    ("org.cinnamon.ScreenSaver", "/org/cinnamon/ScreenSaver"),
    ("org.mate.ScreenSaver", "/org/mate/ScreenSaver"),
    ("org.xfce.ScreenSaver", "/org/xfce/ScreenSaver"),
)
# "I am not here", "I have no such thing", and logind's "you have no session": no word about a lock.
# GNOME answers NotSupported under the freedesktop name.
NO_WORD = frozenset({*("org.freedesktop.DBus.Error." + name for name in (
    "ServiceUnknown", "NameHasNoOwner", "UnknownObject", "UnknownInterface", "UnknownMethod",
    "UnknownProperty", "NotSupported")), "org.freedesktop.login1.NoSessionForPID"})
# (D-Bus name and interface, path): the newer name first. tuned-ppd answers the same way.
PROFILE_DAEMONS = (
    ("org.freedesktop.UPower.PowerProfiles", "/org/freedesktop/UPower/PowerProfiles"),
    ("net.hadess.PowerProfiles", "/net/hadess/PowerProfiles"),
)

_lock = threading.RLock()
_cache: dict[str, tuple[float, object]] = {}
_generation = 0                                 # drop_caches() adds one; older readings aren't kept
_lock_probes: dict[str, "_Probe"] = {}       # the last lock question, per source
_lock_said = threading.Condition(_lock)        # a lock question was answered
_idle_source: Callable[[], float | None] | None = None
_critical_streak = 0
_swapin: int | None = None
_offset: float | None = None                    # CLOCK_BOOTTIME minus monotonic at the last tick
_wake_epoch = time.time()                       # no sleep seen yet: when the service started
_wake_source = "start"
_noticed: tuple[float, str] | None = None       # when and by whom the last wake was announced
_resume_callbacks: list[tuple[Callable[[], None], asyncio.AbstractEventLoop | None]] = []
_lock_callbacks: list[tuple[Callable[[], None], asyncio.AbstractEventLoop | None]] = []
_started = False


# -- helpers --------------------------------------------------------------------------

def _bounded(probe: Callable[[], object]):
    """probe()'s answer, or None when it fails or takes over PROBE_S (it is left behind)."""
    box: list = []

    def run() -> None:
        try:
            box.append(probe())
        except Exception:  # noqa: BLE001 - an unreadable source is an unknown one
            log.debug("signal probe failed", exc_info=True)

    thread = threading.Thread(target=run, name="harbor-signal-probe", daemon=True)
    thread.start()
    thread.join(PROBE_S)
    return box[0] if box else None


def _cached(key: str, read: Callable[[], object], keep: float = CACHE_S):
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < keep:
            return hit[1]
        begun = _generation
    value = read()
    with _lock:
        if begun == _generation:            # a lock or a wake while reading makes it stale
            _cache[key] = (time.monotonic(), value)
    return value


def drop_caches() -> None:
    """Forget kept readings, so the next question reads the system again. A reading already
    under way when this is called is not kept either."""
    global _generation
    with _lock:
        _generation += 1
        _cache.clear()


def _bus_module():
    return importlib.import_module("service.linux.bus")


def _seconds(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, ValueError):
        return ""


def _int(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


def _on_x11() -> bool:
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "x11" and bool(os.environ.get("DISPLAY"))


# -- X11 through ctypes ---------------------------------------------------------------

class _XScreenSaverInfo(ctypes.Structure):
    _fields_ = [("window", ctypes.c_ulong), ("state", ctypes.c_int), ("kind", ctypes.c_int),
                ("til_or_since", ctypes.c_ulong), ("idle", ctypes.c_ulong),
                ("event_mask", ctypes.c_ulong)]


def _load_lib(name: str):
    found = ctypes.util.find_library(name)
    if not found:
        raise OSError(f"lib{name} is not installed")
    return ctypes.CDLL(found)


def _x_query(use: Callable):
    """use(x11, display) on the X server, or None where there is no X session to ask."""
    if not _on_x11():
        return None
    x11 = _load_lib("X11")
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    display = x11.XOpenDisplay(None)
    if not display:
        return None
    try:
        return use(x11, display)
    finally:
        x11.XCloseDisplay(display)


def _xss_idle(x11, display) -> float | None:
    xss = _load_lib("Xss")
    xss.XScreenSaverQueryExtension.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    xss.XScreenSaverQueryInfo.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
    events, errors = ctypes.c_int(), ctypes.c_int()
    # Without the extension the query returns 0 and leaves the struct untouched.
    if not xss.XScreenSaverQueryExtension(display, ctypes.byref(events), ctypes.byref(errors)):
        return None
    info = _XScreenSaverInfo()
    if not xss.XScreenSaverQueryInfo(display, x11.XDefaultRootWindow(display), ctypes.byref(info)):
        return None
    return info.idle / 1000


def _dpms_awake(x11, display) -> bool | None:
    ext = _load_lib("Xext")
    ext.DPMSCapable.argtypes = [ctypes.c_void_p]
    ext.DPMSInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    if not ext.DPMSCapable(display):
        return None
    level, enabled = ctypes.c_ushort(), ctypes.c_ubyte()
    if not ext.DPMSInfo(display, ctypes.byref(level), ctypes.byref(enabled)):
        return None
    return not enabled.value or level.value == 0


# -- logind ---------------------------------------------------------------------------

def _session_path(bus, bus_error) -> str:
    """This process's login session: the one XDG_SESSION_ID names, else the one it runs in."""
    manager = "org.freedesktop.login1.Manager"
    named = os.environ.get("XDG_SESSION_ID")
    if named:
        with contextlib.suppress(bus_error):
            return str(bus.call(LOGIND, LOGIND_PATH, manager, "GetSession", "s", (named,),
                                timeout=PROBE_S)[0])
    return str(bus.call(LOGIND, LOGIND_PATH, manager, "GetSessionByPID", "u", (os.getpid(),),
                        timeout=PROBE_S)[0])


def _logind_session() -> dict | None:
    """The session's properties (Active, LockedHint, IdleHint, ...), kept briefly."""
    def read():
        mod = _bus_module()
        with mod.connect("system") as bus:
            path = _session_path(bus, mod.BusError)
            return dict(bus.get_all(LOGIND, path, LOGIND_SESSION, timeout=PROBE_S))
    return _cached("logind", lambda: _bounded(read))


# -- idle -----------------------------------------------------------------------------

def set_idle_source(source: Callable[[], float | None] | None) -> None:
    """Where idle time comes from on Wayland desktops other than GNOME (the helper that
    listens to the compositor). `source()` gives seconds, or None when it cannot tell."""
    global _idle_source
    _idle_source = source
    drop_caches()


def _idle_mutter() -> float | None:
    mod = _bus_module()
    with mod.connect("session") as bus:
        milliseconds = bus.call(MUTTER_IDLE, MUTTER_IDLE_PATH, MUTTER_IDLE, "GetIdletime",
                                timeout=PROBE_S)[0]
    seconds = _seconds(milliseconds)
    return None if seconds is None else seconds / 1000


def _idle_x11() -> float | None:
    return _x_query(_xss_idle)


def _idle_logind() -> float | None:
    props = _logind_session()
    if not props or props.get("IdleHint") is not True:      # many desktops never set it
        return None
    since = _seconds(props.get("IdleSinceHint"))             # microseconds, wall clock
    return None if not since else max(time.time() - since / 1e6, 0.0)


def _read_idle() -> tuple[float | None, str]:
    chain = [("mutter", _idle_mutter)]
    if _idle_source is not None:
        chain.append(("wayland-helper", _idle_source))
    if _on_x11():
        chain.append(("xscreensaver", _idle_x11))
    chain.append(("logind", _idle_logind))
    for backend, probe in chain:
        seconds = _seconds(_bounded(probe))
        if seconds is not None:
            return seconds, backend
    return None, "none"


def idle_seconds() -> float | None:
    """Seconds since the last keyboard or mouse input, or None when nothing can say."""
    return _cached("idle", _read_idle)[0]


# -- lock -----------------------------------------------------------------------------

def _lock_answer(mod, ask: Callable[[], object]) -> bool | None:
    """Whether this source says locked. An answer that isn't False, or a refusal, counts as
    locked; only "I'm not here" and "I don't know that" are no word about it."""
    try:
        return ask() is not False
    except mod.BusError as error:
        return None if error.name in NO_WORD else True


def _lock_logind(mod, bus) -> bool | None:
    return _lock_answer(mod, lambda: bus.get(LOGIND, LOGIND_PATH + "/session/auto", LOGIND_SESSION,
                                             "LockedHint", timeout=LOCK_PROBE_S))


def _lock_savers(mod, bus) -> bool | None:
    """One after another: a saver that keeps the rest waiting counts as locked anyway."""
    running, found = set(bus.names()), None         # asking one that isn't running could start it
    for name, path in SCREEN_SAVERS:
        if name in running:
            says = _lock_answer(mod, lambda name=name, path=path: bus.call(
                name, path, name, "GetActive", timeout=LOCK_PROBE_S)[0])
            if says:
                return True
            found = found if says is None else False
    return found


# Connecting failed because there is no bus to ask: no library, no socket file, or a socket
# file nobody listens on. Anything else, such as a bus that refuses to let us in, may hide a lock.
_NO_BUS = (ImportError, FileNotFoundError, ConnectionRefusedError)


def _no_bus_at(mod, which: str) -> bool:
    """Whether the address says there is no bus Harbor can reach: none set, switched off
    ("disabled:"), or only transports the library can't use (tcp:). Only unix: is used."""
    address = getattr(mod, "address", None)
    if address is None:
        return False
    try:
        found = address(which)
    except mod.BusError:
        return True
    return not any(entry.strip().startswith("unix:") for entry in str(found).split(";"))


def _ask_lock(which: str, ask: Callable) -> bool | None:
    try:
        mod = _bus_module()
    except ImportError:
        return None
    if _no_bus_at(mod, which):
        return None
    connected = False
    try:
        with mod.connect(which) as bus:
            connected = True
            return ask(mod, bus)
    except mod.BusError as error:
        # No bus here is no word: nothing could ever tell. A bus that is there and turns us
        # away, or fails later, counts as locked.
        if connected or error.__context__ is None:
            return True
        return None if isinstance(error.__context__, _NO_BUS) else True


class _Probe:
    """One lock question to one source. Every reading that comes while it is out waits for it."""

    def __init__(self, which: str, ask: Callable) -> None:
        self.which, self.ask = which, ask
        self.answered = False
        self.locked: bool | None = True
        self.generation = _generation          # asked before a later lock or wake: stale
        self.thread = threading.Thread(target=self._run, name="harbor-signal-probe", daemon=True)

    def _run(self) -> None:
        locked: bool | None = True
        try:
            locked = _ask_lock(self.which, self.ask)
        except Exception:  # noqa: BLE001 - what went wrong may be hiding a lock
            log.debug("lock probe failed", exc_info=True)
        finally:                                # also when the thread dies: "locked", and ask again
            with _lock_said:
                self.locked, self.answered = locked, True
                _lock_said.notify_all()


def _read_lock() -> tuple[bool | None, str]:
    """logind and the screen savers at once, within LOCK_PROBE_S. No answer by then is "locked".

    One question out per source: a reading while one is still out waits for that one instead
    of asking again, which would only pile up threads and sockets on a bus that never answers.
    An answer to a question asked before a lock or a wake (drop_caches) is stale: once it is in,
    the source is asked again, still within the same time."""
    asks = (("logind", "system", _lock_logind), ("screensaver", "session", _lock_savers))
    until = time.monotonic() + LOCK_PROBE_S
    with _lock_said:
        probes: list[tuple[str, _Probe]] = []

        def current(backend: str, which: str, ask: Callable) -> _Probe | None:
            probe = _lock_probes.get(backend)
            if probe is None or probe.answered or not probe.thread.is_alive():
                probe = _Probe(which, ask)
                try:
                    probe.thread.start()
                except RuntimeError:            # no more threads: nothing can say it's unlocked
                    return None
                _lock_probes[backend] = probe
            return probe

        for backend, which, ask in asks:
            probe = current(backend, which, ask)
            if probe is None:
                return True, "no answer"
            probes.append((backend, probe))
        while True:
            for index, ((backend, probe), (_, which, ask)) in enumerate(zip(probes, asks)):
                if probe.answered and probe.generation != _generation:
                    fresh = current(backend, which, ask)
                    if fresh is None:
                        return True, "no answer"
                    probes[index] = (backend, fresh)
            for backend, probe in probes:
                if probe.answered and probe.locked:
                    return True, backend
            if all(probe.answered for _, probe in probes):
                said = [backend for backend, probe in probes if probe.locked is False]
                return (False, said[0]) if said else (None, "none")
            left = until - time.monotonic()
            if left <= 0:
                return True, "no answer"
            _lock_said.wait(left)


def screen_locked() -> bool | None:
    """True when anything says the screen is locked, or is there and doesn't answer. False when
    something says it isn't and nothing counts as locked. None when nothing here can tell. A locker
    that tells nobody (swaylock on its own) can't be seen, so False is not a promise."""
    return _cached("lock", _read_lock, LOCK_CACHE_S)[0]


# -- session --------------------------------------------------------------------------

def _screen_mutter() -> bool | None:
    mod = _bus_module()
    with mod.connect("session") as bus:
        mode = bus.get(MUTTER_DISPLAY, MUTTER_DISPLAY_PATH, MUTTER_DISPLAY, "PowerSaveMode",
                       timeout=PROBE_S)
    if isinstance(mode, bool) or not isinstance(mode, int) or mode < 0:
        return None                                     # -1: the desktop does not support it
    return mode == 0


def _screen_x11() -> bool | None:
    return _x_query(_dpms_awake)


def _read_session() -> tuple[tuple[bool | None, bool | None], dict[str, str]]:
    """(active, screen awake). The lock has a reading of its own: see screen_locked()."""
    props = _logind_session()
    active = props.get("Active") if props else None
    active = active if isinstance(active, bool) else None
    awake, screen_backend = None, "none"
    for backend, probe in (("mutter", _screen_mutter), ("dpms", _screen_x11)):
        value = _bounded(probe)
        if isinstance(value, bool):
            awake, screen_backend = value, backend
            break
    return (active, awake), {"session": "logind" if props else "none",
                             "screen": screen_backend}


def session_state() -> tuple[bool | None, bool | None, bool | None]:
    """(active, locked, screen awake); each None where no source says."""
    active, awake = _cached("session", _read_session)[0]
    return active, screen_locked(), awake


# -- power ----------------------------------------------------------------------------

def _read_supplies() -> tuple[bool, int | None] | None:
    """(on AC, battery percent) from /sys/class/power_supply, or None when it is not there."""
    try:
        entries = sorted((SYS / "class" / "power_supply").iterdir())
    except OSError:
        return None
    mains: list[bool] = []
    percents: list[int] = []
    statuses: list[str] = []
    for entry in entries:
        if _text(entry / "scope").lower() == "device":         # a mouse or a game pad
            continue
        kind = _text(entry / "type")
        if kind == "Mains" or kind.startswith("USB"):
            mains.append(_text(entry / "online") == "1")
        elif kind in ("Battery", "UPS"):
            if _text(entry / "present") == "0":
                continue
            percent = _int(_text(entry / "capacity"))
            if percent is not None and 0 <= percent <= 100:
                percents.append(percent)
            statuses.append(_text(entry / "status"))
    percent = round(sum(percents) / len(percents)) if percents else None
    if any(mains):
        return True, percent
    if not statuses or percent is None:                         # a desktop, as on macOS
        return True, percent
    if mains:
        return False, percent
    # No supply says so, as on some laptops: the battery's own status does.
    return any(s in ("Charging", "Full", "Not charging") for s in statuses), percent


def _read_profile() -> tuple[str | None, str]:
    mod = _bus_module()
    with mod.connect("system") as bus:
        for interface, path in PROFILE_DAEMONS:
            try:
                profile = bus.get(interface, path, interface, "ActiveProfile", timeout=PROBE_S)
            except mod.BusError:                                # no owner under this name
                continue
            if isinstance(profile, str):
                return profile, interface
    return None, "none"


def _read_power() -> dict:
    supplies = _bounded(_read_supplies)
    profile, profile_backend = _bounded(_read_profile) or (None, "none")
    on_ac, percent = supplies if supplies else (True, None)
    return {"on_ac": on_ac, "percent": percent, "low_power": profile == "power-saver",
            "backend": "sysfs" if supplies else "none", "profile_backend": profile_backend}


def power() -> tuple[bool, int | None, bool]:
    """(on AC power, battery percent or None, power-saver on). A desktop, or a read that
    failed, is on AC with no percent and no power-saver."""
    info = _cached("power", _read_power)
    return info["on_ac"], info["percent"], info["low_power"]


# -- memory pressure ------------------------------------------------------------------

def _read_psi() -> dict[str, float] | None:
    """The avg10 of the `some` and `full` lines, or None when the kernel has no pressure files."""
    found: dict[str, float] = {}
    for line in _text(PROC / "pressure" / "memory").splitlines():
        kind, _, rest = line.partition(" ")
        fields = dict(part.split("=", 1) for part in rest.split() if "=" in part)
        with contextlib.suppress(KeyError, ValueError):
            found[kind] = float(fields["avg10"])
    return found if "some" in found else None


def _pswpin() -> int | None:
    for line in _text(PROC / "vmstat").splitlines():
        name, _, value = line.partition(" ")
        if name == "pswpin":
            return _int(value.strip())
    return None


def _read_pressure() -> tuple[str, str]:
    global _critical_streak, _swapin
    memory = hardware.meminfo(PROC)
    total, available = memory.get("MemTotal"), memory.get("MemAvailable")
    free = available / total if total and available is not None else None
    psi = _read_psi()
    with _lock:
        if psi is not None:
            backend, raw = "psi", NORMAL
            if psi["some"] >= _PSI_WARN_SOME or (free is not None and free < _AVAILABLE_WARN):
                raw = WARN
            if psi.get("full", 0.0) >= _PSI_CRITICAL_FULL or psi["some"] >= _PSI_CRITICAL_SOME:
                raw = CRITICAL
        elif free is not None:
            # Swapping in while memory is nearly gone is what separates critical from tight.
            backend, now = "meminfo", _pswpin()
            rising = now is not None and _swapin is not None and now > _swapin
            _swapin = now
            raw = CRITICAL if free < _AVAILABLE_CRITICAL_NO_PSI and rising \
                else WARN if free < _AVAILABLE_WARN_NO_PSI else NORMAL
        else:
            _critical_streak = 0
            return UNKNOWN, "none"
        _critical_streak = _critical_streak + 1 if raw == CRITICAL else 0
        # One bad sample is a spike; parking the model needs two in a row.
        return (WARN if raw == CRITICAL and _critical_streak < 2 else raw), backend


def pressure_level() -> str:
    """normal, warn, critical, or unknown (which never parks anything)."""
    return _cached("pressure", _read_pressure)[0]


# -- sleep and wake -------------------------------------------------------------------

def _boot_offset() -> float | None:
    """How far CLOCK_BOOTTIME (which runs in sleep) is ahead of the monotonic clock (which
    does not). None where the platform has no CLOCK_BOOTTIME."""
    clock = getattr(time, "CLOCK_BOOTTIME", None)
    if clock is None:
        return None
    try:
        return time.clock_gettime(clock) - time.monotonic()
    except OSError:
        return None


def last_wake_epoch() -> float:
    """When the machine last woke, as wall-clock seconds; the service's start until a sleep is seen."""
    return _wake_epoch


def _fire(callbacks, what: str) -> None:
    with _lock:
        entries = list(callbacks)
    for callback, loop in entries:
        if loop is None:
            _call(callback, what)
            continue
        try:
            loop.call_soon_threadsafe(_call, callback, what)
        except RuntimeError:                                    # its loop has closed
            log.warning("%s callback skipped: its event loop is closed", what)


def _call(callback: Callable[[], None], what: str) -> None:
    try:
        callback()
    except Exception:  # noqa: BLE001 - one callback must not stop the others
        log.exception("%s callback failed", what)


def _subscribe_to(callbacks, callback: Callable[[], None]) -> Callable[[], None]:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None                                             # no loop: called where it fires
    entry = (callback, loop)
    with _lock:
        callbacks.append(entry)

    def unsubscribe() -> None:
        with _lock, contextlib.suppress(ValueError):
            callbacks.remove(entry)
    return unsubscribe


def on_resume(callback: Callable[[], None]) -> Callable[[], None]:
    """Call `callback()` once after each sleep, on the asyncio loop running now.
    Returns the function that stops it."""
    return _subscribe_to(_resume_callbacks, callback)


def on_lock(callback: Callable[[], None]) -> Callable[[], None]:
    """Call `callback()` when the screen is locked, on the asyncio loop running now."""
    return _subscribe_to(_lock_callbacks, callback)


def _woke(source: str) -> None:
    """Record a wake that `source` ("logind" or "clock") noticed, once however many notice."""
    global _wake_epoch, _wake_source, _noticed, _offset
    now = time.time()
    with _lock:
        if source == "logind":
            offset = _boot_offset()
            if offset is not None:
                _offset = offset                                # the next tick must not count it again
        if _noticed and _noticed[1] != source and now - _noticed[0] < DEDUP_S:
            return
        _noticed = (now, source)
        _wake_epoch, _wake_source = now, source
    drop_caches()
    _fire(_resume_callbacks, "resume")


def tick() -> None:
    """Look for a sleep since the last tick: the boot clock gained more than a second on the
    monotonic one. Run it every TICK_S."""
    global _offset
    offset = _boot_offset()
    if offset is None:
        return
    with _lock:
        before, _offset = _offset, offset
    if before is not None and offset - before > SLEEP_GROWTH_S:
        _woke("clock")


# -- events ---------------------------------------------------------------------------

def _on_sleep(sender, path, member, values) -> None:
    """PrepareForSleep(true) is about to sleep; (false) is the wake."""
    if values and values[0] is False:
        _woke("logind")
    else:
        drop_caches()


def _on_session(sender, path, member, values) -> None:
    drop_caches()
    if member == "Lock":
        _fire(_lock_callbacks, "lock")


def _on_upower(sender, path, member, values) -> None:
    changed = values[1] if len(values) > 1 else {}
    invalidated = values[2] if len(values) > 2 else []
    if "OnBattery" in changed or "OnBattery" in invalidated:
        drop_caches()


def _subscribe() -> None:
    try:
        mod = _bus_module()
        mod.subscribe("system", {"interface": "org.freedesktop.login1.Manager",
                                 "member": "PrepareForSleep", "path": LOGIND_PATH}, _on_sleep)
        mod.subscribe("system", {"interface": PROPERTIES, "member": "PropertiesChanged",
                                 "path": UPOWER_PATH}, _on_upower)

        def session_path():
            with mod.connect("system") as bus:
                return _session_path(bus, mod.BusError)
        path = _bounded(session_path)
        for member in ("Lock", "Unlock") if path else ():
            mod.subscribe("system", {"interface": LOGIND_SESSION, "member": member,
                                     "path": path}, _on_session)
    except Exception:  # noqa: BLE001 - without events the 30 s tick still finds a sleep
        log.info("system events are not available; relying on the clock", exc_info=True)


async def _run() -> None:
    await asyncio.to_thread(_subscribe)
    while True:
        tick()
        await asyncio.sleep(TICK_S)


def start() -> None:
    """Listen for sleep, lock and power changes and check the clock every 30 seconds.
    Call once, on the service's event loop."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    from service.linux import capabilities, wl_helper
    capabilities.background(_run(), "linux-signals")
    wl_helper.start()


# -- for the route --------------------------------------------------------------------

def snapshot() -> dict:
    """Every reading with the source that gave it ("none" where nothing did)."""
    idle, idle_backend = _cached("idle", _read_idle)
    (active, awake), session_backends = _cached("session", _read_session)
    locked, lock_backend = _cached("lock", _read_lock, LOCK_CACHE_S)
    info = _cached("power", _read_power)
    level, pressure_backend = _cached("pressure", _read_pressure)
    return {
        "idle": {"seconds": idle, "backend": idle_backend},
        "session": {"active": active, "locked": locked, "screen_awake": awake,
                    "backends": {**session_backends, "lock": lock_backend}},
        "power": {"on_ac": info["on_ac"], "percent": info["percent"],
                  "low_power": info["low_power"], "backend": info["backend"],
                  "profile_backend": info["profile_backend"]},
        "memory_pressure": {"level": level, "backend": pressure_backend},
        "wake": {"epoch": _wake_epoch, "backend": _wake_source},
    }
