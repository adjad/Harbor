"""service/linux/signals.py and the places that call it: idle, session, power, memory
pressure, sleep and wake.

A fake service.linux.bus module stands in for D-Bus and made-up trees for /proc and /sys.
Nothing here talks to a real bus, a real X server or a real battery.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import logging
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from service import hostplatform
from service.linux import capabilities, signals

LOGIND = "org.freedesktop.login1"
SESSION = "/org/freedesktop/login1/session/_32"
MUTTER_IDLE = ("session", "org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
               "org.gnome.Mutter.IdleMonitor", "GetIdletime")
SESSION_PROPS = ("system", LOGIND, SESSION, "org.freedesktop.login1.Session", "")
NEW_PROFILE = ("system", "org.freedesktop.UPower.PowerProfiles", "/org/freedesktop/UPower/PowerProfiles",
               "org.freedesktop.UPower.PowerProfiles", "ActiveProfile")
OLD_PROFILE = ("system", "net.hadess.PowerProfiles", "/net/hadess/PowerProfiles",
               "net.hadess.PowerProfiles", "ActiveProfile")
LOCKED_HINT = ("system", LOGIND, "/org/freedesktop/login1/session/auto", "org.freedesktop.login1.Session",
               "LockedHint")
SCREEN = ("session", "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
          "org.gnome.Mutter.DisplayConfig", "PowerSaveMode")


class FakeBusError(Exception):
    def __init__(self, name="org.freedesktop.DBus.Error.ServiceUnknown", message=""):
        super().__init__(message or name)
        self.name = name


def error(name):
    return FakeBusError("org.freedesktop.DBus.Error." + name)


class Fake:
    """service.linux.bus with scripted answers.

    `answers` maps (bus, destination, path, interface, member or property) to the value, or
    to an exception to raise, or to a threading.Event to wait on (a source that hangs).
    A key not listed fails the way a missing service does.
    """

    def __init__(self, answers):
        self.answers = answers
        self.connects: list[str] = []
        self.calls: list[tuple] = []
        self.subscriptions: list[tuple] = []
        self.BusError = FakeBusError
        self.unreachable: dict[str, Exception] = {}

    @contextlib.contextmanager
    def connect(self, which="session"):
        self.connects.append(which)
        if which in self.unreachable:               # as service.linux.bus says it
            try:
                raise self.unreachable[which]
            except Exception as error:
                raise FakeBusError("", f"not reachable: {error}") from None
        yield _Bus(self, which)

    def subscribe(self, which, rule, callback):
        self.subscriptions.append((which, rule, callback))
        return lambda: None


class _Bus:
    def __init__(self, fake, which):
        self.fake, self.which = fake, which

    def _answer(self, key):
        self.fake.calls.append(key)
        value = self.fake.answers.get(key, FakeBusError())
        if isinstance(value, threading.Event):
            value.wait(10)
            raise FakeBusError("hung")
        if isinstance(value, BaseException):
            raise value
        return value

    def names(self):
        return sorted({key[1] for key in self.fake.answers if key[0] == self.which})

    def call(self, dest, path, interface, method, sig="", args=(), timeout=5.0):
        return (self._answer((self.which, dest, path, interface, method)),)

    def get(self, dest, path, interface, prop, timeout=5.0):
        return self._answer((self.which, dest, path, interface, prop))

    def get_all(self, dest, path, interface, timeout=5.0):
        return self._answer((self.which, dest, path, interface, ""))


@pytest.fixture(autouse=True)
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)
    monkeypatch.setattr(signals, "PROC", tmp_path / "proc")
    monkeypatch.setattr(signals, "SYS", tmp_path / "sys")
    monkeypatch.setattr(signals, "_cache", {})
    monkeypatch.setattr(signals, "_generation", 0)
    monkeypatch.setattr(signals, "_lock_probes", {})
    monkeypatch.setattr(signals, "_idle_source", None)
    monkeypatch.setattr(signals, "_critical_streak", 0)
    monkeypatch.setattr(signals, "_swapin", None)
    monkeypatch.setattr(signals, "_offset", None)
    monkeypatch.setattr(signals, "_wake_epoch", 1000.0)
    monkeypatch.setattr(signals, "_wake_source", "start")
    monkeypatch.setattr(signals, "_noticed", None)
    monkeypatch.setattr(signals, "_resume_callbacks", [])
    monkeypatch.setattr(signals, "_lock_callbacks", [])
    monkeypatch.setattr(signals, "_started", False)
    monkeypatch.setattr(capabilities, "_tasks", [])
    for name in ("XDG_SESSION_TYPE", "XDG_SESSION_ID", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)


def bus(monkeypatch, answers=None, **extra) -> Fake:
    fake = Fake(answers or {})
    monkeypatch.setitem(sys.modules, "service.linux.bus", fake)
    return fake


def no_bus(monkeypatch):
    """A build without service.linux.bus: importing it fails."""
    monkeypatch.setitem(sys.modules, "service.linux.bus", None)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


# -- idle ---------------------------------------------------------------------------

def test_mutter_milliseconds_become_seconds(monkeypatch):
    bus(monkeypatch, {MUTTER_IDLE: 12_500})
    assert signals.idle_seconds() == 12.5
    assert signals.snapshot()["idle"] == {"seconds": 12.5, "backend": "mutter"}


def test_zero_idle_is_a_real_answer_but_unknown_is_never_zero(monkeypatch):
    bus(monkeypatch, {MUTTER_IDLE: 0})
    assert signals.idle_seconds() == 0.0
    signals.drop_caches()
    bus(monkeypatch, {})
    assert signals.idle_seconds() is None
    assert signals.snapshot()["idle"] == {"seconds": None, "backend": "none"}


def test_no_bus_library_is_unknown(monkeypatch):
    no_bus(monkeypatch)
    assert signals.idle_seconds() is None
    assert signals.session_state() == (None, None, None)
    assert signals.power() == (True, None, False)


@pytest.mark.parametrize("bad", [-5, True, "12", None, float("inf"), float("nan"), [1]])
def test_a_nonsense_reading_is_not_used(monkeypatch, bad):
    bus(monkeypatch, {MUTTER_IDLE: bad})
    assert signals.idle_seconds() is None


@pytest.mark.parametrize("error", [FakeBusError("", "refused"), TimeoutError(), OSError("socket gone"),
                                   ValueError("odd")])
def test_a_failing_bus_falls_through_to_the_next_source(monkeypatch, error):
    bus(monkeypatch, {MUTTER_IDLE: error})
    signals.set_idle_source(lambda: 42.0)
    assert signals.idle_seconds() == 42.0
    assert signals.snapshot()["idle"]["backend"] == "wayland-helper"


def test_the_helper_hook_can_be_removed_and_a_bad_helper_is_passed_over(monkeypatch):
    bus(monkeypatch, {})
    signals.set_idle_source(lambda: 1 / 0)
    assert signals.idle_seconds() is None
    signals.set_idle_source(lambda: None)
    assert signals.idle_seconds() is None
    signals.set_idle_source(lambda: 7)
    assert signals.idle_seconds() == 7.0
    signals.set_idle_source(None)
    assert signals.idle_seconds() is None


def test_mutter_beats_the_helper(monkeypatch):
    bus(monkeypatch, {MUTTER_IDLE: 3000})
    signals.set_idle_source(lambda: 99.0)
    assert signals.idle_seconds() == 3.0


class FakeX:
    """libX11, libXss and libXext as plain functions (ctypes sets restype on them)."""

    def __init__(self, idle_ms=4321, extension=True, display=1, dpms=None):
        self.opened = self.closed = 0

        def open_display(name):
            self.opened += 1
            return display

        def close_display(handle):
            self.closed += 1

        def query_info(handle, root, ref):
            ref._obj.idle = idle_ms
            return 1

        def dpms_info(handle, level, state):
            level._obj.value, state._obj.value = dpms
            return 1
        self.libs = {
            "X11": SimpleNamespace(XOpenDisplay=open_display, XCloseDisplay=close_display,
                                   XDefaultRootWindow=lambda handle: 7),
            "Xss": SimpleNamespace(XScreenSaverQueryExtension=lambda h, a, b: int(extension),
                                   XScreenSaverQueryInfo=query_info),
            "Xext": SimpleNamespace(DPMSCapable=lambda h: int(dpms is not None), DPMSInfo=dpms_info),
        }


def with_x(monkeypatch, fake: FakeX):
    def load(name):
        if name not in fake.libs:
            raise OSError("missing")
        return fake.libs[name]
    monkeypatch.setattr(signals, "_load_lib", load)


def test_xscreensaver_is_used_on_x11(monkeypatch):
    no_bus(monkeypatch)
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("DISPLAY", ":0")
    x = FakeX(idle_ms=4321)
    with_x(monkeypatch, x)
    assert signals.idle_seconds() == pytest.approx(4.321)
    assert signals.snapshot()["idle"]["backend"] == "xscreensaver"
    assert x.opened >= 1 and x.opened == x.closed           # every display opened is closed


def test_xscreensaver_is_never_asked_on_wayland(monkeypatch):
    no_bus(monkeypatch)
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("DISPLAY", ":0")                     # Xwayland sets this
    x = FakeX()
    with_x(monkeypatch, x)
    assert signals.idle_seconds() is None
    assert x.opened == 0


@pytest.mark.parametrize("fake,closed", [(FakeX(extension=False), 1), (FakeX(display=0), 0)])
def test_missing_extension_or_display_is_unknown(monkeypatch, fake, closed):
    no_bus(monkeypatch)
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("DISPLAY", ":0")
    with_x(monkeypatch, fake)
    assert signals.idle_seconds() is None
    assert fake.opened == 1 and fake.closed == closed        # a display that opened is closed


def test_x11_without_the_library_or_a_display_name_is_unknown(monkeypatch):
    no_bus(monkeypatch)
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("DISPLAY", ":0")
    with_x(monkeypatch, SimpleNamespace(libs={}))
    assert signals.idle_seconds() is None
    monkeypatch.delenv("DISPLAY")
    with_x(monkeypatch, FakeX())
    signals.drop_caches()
    assert signals.idle_seconds() is None


def test_logind_idle_counts_only_when_it_says_idle(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 5000.0)
    since = int(4400.0 * 1e6)
    session = {"IdleHint": True, "IdleSinceHint": since, "Active": True}
    bus(monkeypatch, {("system", LOGIND, "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
                       "GetSessionByPID"): SESSION, SESSION_PROPS: session})
    assert signals.idle_seconds() == pytest.approx(600.0)
    assert signals.snapshot()["idle"]["backend"] == "logind"
    session["IdleHint"] = False
    signals.drop_caches()
    assert signals.idle_seconds() is None
    session.update(IdleHint=True, IdleSinceHint=0)          # idle, but since when is not known
    signals.drop_caches()
    assert signals.idle_seconds() is None


def test_logind_session_comes_from_xdg_session_id_then_from_the_process(monkeypatch):
    manager = ("system", LOGIND, "/org/freedesktop/login1", "org.freedesktop.login1.Manager")
    fake = bus(monkeypatch, {manager + ("GetSession",): SESSION,
                             manager + ("GetSessionByPID",): "/org/freedesktop/login1/session/_9",
                             SESSION_PROPS: {"Active": True}})
    monkeypatch.setenv("XDG_SESSION_ID", "32")
    assert signals.session_state()[0] is True
    assert manager + ("GetSessionByPID",) not in fake.calls
    monkeypatch.setitem(fake.answers, manager + ("GetSession",), FakeBusError("", "no such session"))
    monkeypatch.setitem(fake.answers, ("system", LOGIND, "/org/freedesktop/login1/session/_9",
                                       "org.freedesktop.login1.Session", ""), {"Active": False})
    signals.drop_caches()
    assert signals.session_state()[0] is False


def test_a_hung_source_costs_at_most_the_limit_then_the_next_one_answers(monkeypatch):
    stuck = threading.Event()
    bus(monkeypatch, {MUTTER_IDLE: stuck})
    monkeypatch.setattr(signals, "PROBE_S", 0.2)
    signals.set_idle_source(lambda: 9.0)
    started = time.monotonic()
    try:
        assert signals.idle_seconds() == 9.0
        assert time.monotonic() - started < 1.5
    finally:
        stuck.set()


def test_polled_readings_are_kept_for_five_seconds(monkeypatch):
    fake = bus(monkeypatch, {MUTTER_IDLE: 1000})
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    assert signals.idle_seconds() == 1.0
    fake.answers[MUTTER_IDLE] = 2000
    clock[0] += 4.9
    assert signals.idle_seconds() == 1.0
    clock[0] += 0.2
    assert signals.idle_seconds() == 2.0
    fake.answers[MUTTER_IDLE] = 3000
    signals.drop_caches()
    assert signals.idle_seconds() == 3.0


# -- session ------------------------------------------------------------------------

def session_bus(monkeypatch, props, extra=None):
    answers = {("system", LOGIND, "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
                "GetSessionByPID"): SESSION, SESSION_PROPS: props, **(extra or {})}
    if isinstance(props, dict):
        answers[LOCKED_HINT] = props.get("LockedHint", error("UnknownProperty"))
    return bus(monkeypatch, answers)


def test_session_state_from_logind_and_mutter(monkeypatch):
    session_bus(monkeypatch, {"Active": True, "LockedHint": False}, {SCREEN: 0})
    assert signals.session_state() == (True, False, True)
    snap = signals.snapshot()["session"]
    assert snap["backends"] == {"session": "logind", "screen": "mutter", "lock": "logind"}
    signals.drop_caches()
    session_bus(monkeypatch, {"Active": False, "LockedHint": True}, {SCREEN: 1})
    assert signals.session_state() == (False, True, False)


def test_missing_or_odd_session_fields_are_none_not_false(monkeypatch):
    session_bus(monkeypatch, {"Active": "yes"}, {SCREEN: -1})
    assert signals.session_state() == (None, None, None)       # -1: the desktop has no answer


def test_screen_state_falls_to_dpms_on_x11(monkeypatch):
    session_bus(monkeypatch, {"Active": True, "LockedHint": False})
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("DISPLAY", ":0")
    with_x(monkeypatch, FakeX(dpms=(3, 1)))                    # DPMS enabled, level off
    assert signals.session_state() == (True, False, False)
    assert signals.snapshot()["session"]["backends"]["screen"] == "dpms"
    signals.drop_caches()
    with_x(monkeypatch, FakeX(dpms=(0, 1)))
    assert signals.session_state()[2] is True
    signals.drop_caches()
    with_x(monkeypatch, FakeX(dpms=(3, 0)))                    # DPMS turned off: the screen stays on
    assert signals.session_state()[2] is True
    signals.drop_caches()
    with_x(monkeypatch, FakeX(dpms=None))                      # the server has no DPMS
    assert signals.session_state()[2] is None


def test_no_logind_is_all_unknown(monkeypatch):
    bus(monkeypatch, {})
    assert signals.session_state() == (None, None, None)
    assert signals.snapshot()["session"]["backends"] == {"session": "none", "screen": "none", "lock": "none"}


# -- lock -----------------------------------------------------------------------------

def saver(desktop, path=None):
    name = f"org.{desktop}.ScreenSaver"
    return ("session", name, path or f"/org/{desktop}/ScreenSaver", name, "GetActive")


KDE, LIGHT, GNOME = saver("freedesktop", "/ScreenSaver"), saver("freedesktop"), saver("gnome")
SAVERS = [KDE, LIGHT, GNOME, saver("cinnamon"), saver("mate"), saver("xfce")]


def lock_bus(monkeypatch, hint, savers):
    """logind's LockedHint and the savers' answers; None: it isn't there."""
    return bus(monkeypatch, {key: value for key, value in {LOCKED_HINT: hint, **savers}.items() if value is not None})


LOCK_CASES = [
    (False, {}, False), (True, {GNOME: False}, True), (None, {GNOME: False}, False), (None, {}, None),
    (False, {KDE: error("NotSupported"), GNOME: False}, False),                 # GNOME's own answer
    (FakeBusError("org.freedesktop.login1.NoSessionForPID"), {}, None),
    (FakeBusError("org.freedesktop.login1.NoSessionForPID"), {KDE: False}, False),
    (False, {KDE: error("UnknownObject"), LIGHT: True}, True),
    (error("AccessDenied"), {GNOME: False}, True), (False, {GNOME: error("NoReply")}, True),
    (False, {GNOME: FakeBusError("", "the connection failed")}, True), (False, {GNOME: "yes"}, True),
    (False, {GNOME: RuntimeError("a bug")}, True)]


@pytest.mark.parametrize("hint, savers, locked", LOCK_CASES)
def test_locked_when_any_source_says_so_or_refuses_to_say(monkeypatch, hint, savers, locked):
    lock_bus(monkeypatch, hint, savers)
    assert signals.screen_locked() is locked
    assert signals.session_state()[1] is locked             # one reading in the service
    assert signals.snapshot()["session"]["locked"] is locked


ALOUD = Path(__file__).resolve().parents[1] / "linux" / "harbor_shell" / "card" / "aloud.py"


@pytest.mark.skipif(not ALOUD.exists(), reason="the card doesn't read aloud yet")
def test_the_card_goes_by_the_same_rule(monkeypatch):
    """The card and the service are separate programs that share no code, so the rule is written
    twice. Both go through the same cases here, and ask the same services."""
    spec = importlib.util.spec_from_file_location("harbor_card_aloud", ALOUD)
    aloud = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aloud)
    assert aloud.NOT_THERE == signals.NO_WORD and aloud.WAIT_MS == signals.LOCK_PROBE_S * 1000
    assert {saver[:2] for saver in aloud.SAVERS} == set(signals.SCREEN_SAVERS)
    assert aloud.LOGIND[:2] == LOCKED_HINT[1:3] and aloud.LOGIND[4][1] == LOCKED_HINT[3:]
    each = [(False, {key: value}, locked) for key in SAVERS for value, locked in ((True, True), (False, False))]
    unsaid = [(None, {GNOME: error(name.rpartition(".")[2])}, None) for name in signals.NO_WORD if "DBus" in name]
    for hint, savers, locked in LOCK_CASES + each + unsaid:
        def call(_bus, ask, done, hint=hint, savers=savers):
            key = LOCKED_HINT if ask is aloud.LOGIND else ("session", ask[0], ask[1], ask[2], ask[3])
            answer = {LOCKED_HINT: hint, **savers}.get(key)
            if answer is None:
                done(None, "org.freedesktop.DBus.Error.ServiceUnknown")     # it isn't running
            elif isinstance(answer, Exception):
                done(None, getattr(answer, "name", ""))
            else:
                done(answer)
        monkeypatch.setattr(aloud, "_call", call)
        spoken = []
        aloud.Aloud(object(), object()).unlocked(lambda: spoken.append(True))
        assert bool(spoken) is (locked is not True), (hint, savers)
        signals.drop_caches()
        lock_bus(monkeypatch, hint, savers)
        assert signals.screen_locked() is locked, (hint, savers)


@pytest.mark.parametrize("key", SAVERS, ids=lambda key: key[2])
def test_each_screen_saver_is_heard(monkeypatch, key):
    for active in (True, False):
        signals.drop_caches()
        lock_bus(monkeypatch, None, {key: active})
        assert signals.screen_locked() is active


@pytest.mark.parametrize("name", ["ServiceUnknown", "NameHasNoOwner", "UnknownObject", "UnknownInterface",
                                  "UnknownMethod", "UnknownProperty", "NotSupported"])
def test_not_being_there_is_no_word_about_the_lock(monkeypatch, name):
    lock_bus(monkeypatch, error(name), {GNOME: error(name)})
    assert signals.screen_locked() is None


def test_a_screen_saver_that_is_not_running_is_never_asked(monkeypatch):
    """A call to a name that isn't there can make the bus start its program."""
    fake = lock_bus(monkeypatch, False, {})
    assert signals.screen_locked() is False
    assert fake.calls == [LOCKED_HINT]                      # and nothing about the display either


@pytest.mark.parametrize("stuck", [LOCKED_HINT, KDE, GNOME])
def test_no_answer_in_time_counts_as_locked(monkeypatch, stuck):
    hang = threading.Event()
    fake = lock_bus(monkeypatch, False, {KDE: False, GNOME: False})
    fake.answers[stuck] = hang
    monkeypatch.setattr(signals, "LOCK_PROBE_S", 0.3)
    started = time.monotonic()
    try:
        assert signals.screen_locked() is True
        assert time.monotonic() - started < 1.5
        assert signals.snapshot()["session"]["backends"]["lock"] == "no answer"
    finally:
        hang.set()


def test_a_lock_is_told_without_waiting_for_a_stuck_source(monkeypatch):
    hang = threading.Event()
    lock_bus(monkeypatch, True, {GNOME: hang})
    monkeypatch.setattr(signals, "LOCK_PROBE_S", 5.0)
    started = time.monotonic()
    try:
        assert signals.screen_locked() is True
        assert time.monotonic() - started < 2
    finally:
        hang.set()


@pytest.mark.parametrize("why, alone, beside", [
    (FileNotFoundError("no socket"), None, False), (ImportError("no jeepney"), None, False),
    (ConnectionRefusedError("a socket file nobody listens on"), None, False),
    (PermissionError("not allowed"), True, True), (ValueError("the sign-in failed"), True, True)])
def test_no_bus_is_no_word_but_a_bus_that_turns_us_away_counts_as_locked(monkeypatch, why, alone, beside):
    lock_bus(monkeypatch, None, {}).unreachable["session"] = why
    assert signals.screen_locked() is alone
    signals.drop_caches()
    lock_bus(monkeypatch, False, {}).unreachable["session"] = why
    assert signals.screen_locked() is beside


@pytest.mark.parametrize("address, locked", [
    ("disabled:", None), ("tcp:host=127.0.0.1,port=1", None), (FakeBusError("", "no session bus"), None),
    ("unix:path=/run/user/1000/bus", True), ("tcp:host=x,port=1;unix:path=/run/user/1000/bus", True)])
def test_an_address_harbor_cannot_use_is_no_bus(monkeypatch, address, locked):
    """service.linux.bus only speaks unix:, so another address is never "there and silent"."""
    def where(which):
        if isinstance(address, Exception):
            raise address
        return address
    fake = lock_bus(monkeypatch, None, {})
    fake.address = where
    fake.unreachable["session"] = RuntimeError("the library can't use this address")
    assert signals.screen_locked() is locked


def test_a_bus_that_never_answers_gets_one_question_at_a_time(monkeypatch):
    hang = threading.Event()
    fake = lock_bus(monkeypatch, False, {GNOME: hang})
    monkeypatch.setattr(signals, "LOCK_PROBE_S", 0.1)
    before = threading.active_count()
    try:
        for _ in range(12):
            signals.drop_caches()
            assert signals.screen_locked() is True
        assert threading.active_count() - before <= 2
        assert fake.connects.count("session") == 1
    finally:
        hang.set()
    for probe in list(signals._lock_probes.values()):
        probe.thread.join(5)
    signals.drop_caches()
    fake.answers[GNOME] = False
    assert signals.screen_locked() is False                 # asked again once it has answered


def test_a_source_that_has_answered_is_not_still_out(monkeypatch):
    """Its thread may still be ending when the next reading starts, on a slow computer."""
    lock_bus(monkeypatch, False, {GNOME: False})
    run = signals._Probe._run

    def lingers(self):
        run(self)
        time.sleep(0.2)
    monkeypatch.setattr(signals._Probe, "_run", lingers)
    for _ in range(3):
        signals.drop_caches()
        assert signals.screen_locked() is False


def slow_logind(monkeypatch):
    logind = signals._lock_logind

    def slow(mod, bus):
        time.sleep(0.3)
        return logind(mod, bus)
    monkeypatch.setattr(signals, "_lock_logind", slow)


def test_a_slow_source_left_behind_by_a_lock_is_waited_for(monkeypatch):
    """A saver says "locked" at once, so the reading ends while logind is still being asked. The
    next reading waits for that same question instead of calling the screen locked, or asking
    again. On a busy computer this failed tests at random."""
    fake = lock_bus(monkeypatch, False, {GNOME: True})
    slow_logind(monkeypatch)
    monkeypatch.setattr(signals, "LOCK_CACHE_S", 0.0)       # read again each time
    assert signals.screen_locked() is True
    fake.answers[GNOME] = False
    assert signals.screen_locked() is False
    assert fake.connects.count("system") == 1               # the same question, not a second one
    assert signals.screen_locked() is False and fake.connects.count("system") == 2


def test_an_answer_from_before_a_lock_is_asked_again(monkeypatch):
    """A question still out when the screen locks may carry an answer from before; it is asked again."""
    fake = lock_bus(monkeypatch, False, {GNOME: True})
    slow_logind(monkeypatch)
    assert signals.screen_locked() is True                  # logind's question is still out
    fake.answers[GNOME], fake.answers[LOCKED_HINT] = False, True
    signals._on_session(":1.2", "/s", "Lock", ())
    assert signals.screen_locked() is True and fake.connects.count("system") == 2


@pytest.mark.parametrize("dies", [SystemExit(3), GeneratorExit()])
def test_a_question_that_dies_counts_as_locked_once_and_is_asked_again(monkeypatch, dies):
    lock_bus(monkeypatch, False, {GNOME: False})
    savers, failed = signals._lock_savers, []

    def once(mod, bus):
        if not failed:
            failed.append(True)
            raise dies
        return savers(mod, bus)
    monkeypatch.setattr(signals, "_lock_savers", once)
    monkeypatch.setattr(threading, "excepthook", lambda args: None)     # the dying thread's report
    began = time.monotonic()
    assert signals.screen_locked() is True
    assert time.monotonic() - began < signals.LOCK_PROBE_S / 2          # told at once, not waited out
    signals.drop_caches()
    assert signals.screen_locked() is False


def test_a_dead_question_is_never_waited_for(monkeypatch):
    """However it ended, a question whose thread is gone is asked again."""
    fake = lock_bus(monkeypatch, False, {GNOME: False})
    dead = signals._Probe("session", signals._lock_savers)
    signals._lock_probes["screensaver"] = dead              # never started, never answered
    assert signals.screen_locked() is False and fake.connects.count("session") == 1


def test_no_thread_to_ask_with_counts_as_locked(monkeypatch):
    lock_bus(monkeypatch, False, {GNOME: False})

    def refused(self):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(threading.Thread, "start", refused)
    assert signals.screen_locked() is True


def test_a_reading_begun_before_a_lock_is_not_kept(monkeypatch):
    """The Lock signal clears what was kept; an older "unlocked" must not come back after it."""
    lock_bus(monkeypatch, False, {})
    reading = signals._read_lock

    def lock_arrives_meanwhile():
        found = reading()
        signals._on_session(":1.2", "/s", "Lock", ())
        return found
    monkeypatch.setattr(signals, "_read_lock", lock_arrives_meanwhile)
    assert signals.screen_locked() is False                 # what that one reading said
    assert "lock" not in signals._cache


def test_without_the_bus_code_the_lock_is_unknown(monkeypatch):
    no_bus(monkeypatch)
    assert signals.screen_locked() is None


def test_the_lock_is_read_again_after_half_a_second(monkeypatch):
    fake = session_bus(monkeypatch, {"Active": True, "LockedHint": False})
    clock = [100.0]
    monkeypatch.setattr(signals, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    assert signals.session_state()[:2] == (True, False)     # also fills the 5 s reading of the session
    fake.answers[LOCKED_HINT] = True
    clock[0] += 0.4
    assert signals.screen_locked() is False
    clock[0] += 0.2
    assert signals.screen_locked() is True and signals.session_state()[:2] == (True, True)


# -- power --------------------------------------------------------------------------

def supply(tmp_path, name, **files):
    for file, text in files.items():
        write(tmp_path / "sys" / "class" / "power_supply" / name / file, text + "\n")


def test_a_laptop_on_battery(monkeypatch, tmp_path):
    bus(monkeypatch, {})
    supply(tmp_path, "AC", type="Mains", online="0")
    supply(tmp_path, "BAT0", type="Battery", capacity="64", status="Discharging")
    assert signals.power() == (False, 64, False)


def test_a_laptop_on_the_charger(monkeypatch, tmp_path):
    bus(monkeypatch, {})
    supply(tmp_path, "ACAD", type="Mains", online="1")
    supply(tmp_path, "BAT0", type="Battery", capacity="64", status="Charging")
    assert signals.power() == (True, 64, False)


def test_usb_power_counts_as_a_charger(monkeypatch, tmp_path):
    bus(monkeypatch, {})
    supply(tmp_path, "ucsi-source-psy-1", type="USB_PD", online="1")
    supply(tmp_path, "BAT0", type="Battery", capacity="40", status="Charging")
    assert signals.power() == (True, 40, False)


def test_a_mouse_or_pad_battery_is_not_the_computers(monkeypatch, tmp_path):
    bus(monkeypatch, {})
    supply(tmp_path, "hid-mouse", type="Battery", scope="Device", capacity="3", status="Discharging")
    supply(tmp_path, "hid-pad-usb", type="USB", scope="Device", online="1")
    supply(tmp_path, "AC", type="Mains", online="0")
    supply(tmp_path, "BAT0", type="Battery", scope="System", capacity="80", status="Discharging")
    assert signals.power() == (False, 80, False)


def test_a_desktop_has_no_battery_and_is_on_ac(monkeypatch, tmp_path):
    bus(monkeypatch, {})
    supply(tmp_path, "AC", type="Mains", online="0")           # even a charger entry reading off
    assert signals.power() == (True, None, False)
    assert signals.snapshot()["power"]["backend"] == "sysfs"


def test_no_power_supply_directory_is_ac_and_unknown(monkeypatch):
    bus(monkeypatch, {})
    assert signals.power() == (True, None, False)
    assert signals.snapshot()["power"]["backend"] == "none"


def test_two_batteries_average_and_an_absent_one_is_skipped(monkeypatch, tmp_path):
    bus(monkeypatch, {})
    supply(tmp_path, "AC", type="Mains", online="0")
    supply(tmp_path, "BAT0", type="Battery", capacity="20", status="Discharging")
    supply(tmp_path, "BAT1", type="Battery", capacity="61", status="Discharging")
    supply(tmp_path, "BAT2", type="Battery", capacity="0", present="0", status="Unknown")
    assert signals.power() == (False, 40, False)


def test_a_ups_counts_as_a_battery(monkeypatch, tmp_path):
    bus(monkeypatch, {})
    supply(tmp_path, "AC", type="Mains", online="0")
    supply(tmp_path, "ups0", type="UPS", capacity="55", status="Discharging")
    assert signals.power() == (False, 55, False)


@pytest.mark.parametrize("capacity", ["abc", "", "101", "-1"])
def test_an_unreadable_capacity_is_no_percent_and_counts_as_ac(monkeypatch, tmp_path, capacity):
    bus(monkeypatch, {})
    supply(tmp_path, "AC", type="Mains", online="0")
    supply(tmp_path, "BAT0", type="Battery", capacity=capacity, status="Discharging")
    assert signals.power() == (True, None, False)


@pytest.mark.parametrize("status,on_ac", [("Charging", True), ("Full", True), ("Not charging", True),
                                          ("Discharging", False), ("Unknown", False)])
def test_without_any_charger_entry_the_battery_status_decides(monkeypatch, tmp_path, status, on_ac):
    bus(monkeypatch, {})
    supply(tmp_path, "BAT0", type="Battery", capacity="50", status=status)
    assert signals.power() == (on_ac, 50, False)


def test_power_saver_from_the_new_daemon_name(monkeypatch):
    bus(monkeypatch, {NEW_PROFILE: "power-saver"})
    assert signals.power()[2] is True
    assert signals.snapshot()["power"]["profile_backend"] == "org.freedesktop.UPower.PowerProfiles"


def test_the_old_daemon_name_is_tried_when_the_new_one_has_no_owner(monkeypatch):
    bus(monkeypatch, {OLD_PROFILE: "power-saver"})
    assert signals.power()[2] is True
    assert signals.snapshot()["power"]["profile_backend"] == "net.hadess.PowerProfiles"


@pytest.mark.parametrize("answers", [{NEW_PROFILE: "balanced"}, {NEW_PROFILE: "performance"}, {},
                                     {NEW_PROFILE: TimeoutError(), OLD_PROFILE: 5}])
def test_anything_but_power_saver_is_not_low_power(monkeypatch, answers):
    bus(monkeypatch, answers)
    assert signals.power()[2] is False


def test_unknown_power_never_raises_and_says_ac(monkeypatch):
    bus(monkeypatch, {NEW_PROFILE: OSError("gone"), OLD_PROFILE: ValueError()})
    assert signals.power() == (True, None, False)


# -- memory pressure ----------------------------------------------------------------

def meminfo(tmp_path, available_kb, total_kb=1_000_000):
    write(tmp_path / "proc" / "meminfo", f"MemTotal: {total_kb} kB\nMemAvailable: {available_kb} kB\n")


def psi(tmp_path, some=0.0, full=0.0):
    write(tmp_path / "proc" / "pressure" / "memory",
          f"some avg10={some:.2f} avg60=0.00 avg300=0.00 total=1\nfull avg10={full:.2f} avg60=0.00 avg300=0.00 total=1\n")


def sample():
    signals.drop_caches()
    return signals.pressure_level()


def test_quiet_memory_is_normal(tmp_path):
    meminfo(tmp_path, 500_000)
    psi(tmp_path)
    assert sample() == "normal"
    assert signals.snapshot()["memory_pressure"] == {"level": "normal", "backend": "psi"}


def test_some_stall_over_ten_or_little_available_memory_warns(tmp_path):
    meminfo(tmp_path, 500_000)
    psi(tmp_path, some=10.0)
    assert sample() == "warn"
    psi(tmp_path, some=1.0)
    meminfo(tmp_path, 149_000)
    assert sample() == "warn"
    meminfo(tmp_path, 150_000)
    assert sample() == "normal"


def test_critical_needs_two_samples_in_a_row(tmp_path):
    meminfo(tmp_path, 500_000)
    psi(tmp_path, some=1.0, full=5.0)
    assert sample() == "warn"                                  # one spike is not enough
    assert sample() == "critical"
    psi(tmp_path)
    assert sample() == "normal"                                # and the count starts again
    psi(tmp_path, some=1.0, full=9.0)
    assert sample() == "warn"


def test_a_long_partial_stall_is_critical_too(tmp_path):
    meminfo(tmp_path, 500_000)
    psi(tmp_path, some=40.0)
    assert (sample(), sample()) == ("warn", "critical")


def test_one_reading_is_kept_so_a_repeat_call_is_not_a_second_sample(tmp_path):
    meminfo(tmp_path, 500_000)
    psi(tmp_path, full=6.0)
    signals.drop_caches()
    assert signals.pressure_level() == "warn"
    assert signals.pressure_level() == "warn"                  # same sample, from the cache


def test_without_pressure_files_available_memory_warns_under_ten_percent(tmp_path):
    meminfo(tmp_path, 99_000)
    assert sample() == "warn"
    assert signals.snapshot()["memory_pressure"]["backend"] == "meminfo"
    meminfo(tmp_path, 120_000)
    assert sample() == "normal"


def test_without_pressure_files_critical_needs_rising_swap_in_twice(tmp_path):
    meminfo(tmp_path, 40_000)
    write(tmp_path / "proc" / "vmstat", "pswpin 10\n")
    assert sample() == "warn"                                  # no earlier count to compare
    write(tmp_path / "proc" / "vmstat", "pswpin 10\n")
    assert sample() == "warn"                                  # not rising
    write(tmp_path / "proc" / "vmstat", "pswpin 500\n")
    assert sample() == "warn"                                  # rising, first critical sample
    write(tmp_path / "proc" / "vmstat", "pswpin 900\n")
    assert sample() == "critical"


def test_an_unreadable_pressure_file_falls_back(tmp_path):
    meminfo(tmp_path, 500_000)
    write(tmp_path / "proc" / "pressure" / "memory", "garbage\n")
    assert sample() == "normal"
    assert signals.snapshot()["memory_pressure"]["backend"] == "meminfo"


def test_nothing_readable_is_unknown_which_never_parks(tmp_path):
    assert sample() == "unknown"
    assert signals.snapshot()["memory_pressure"] == {"level": "unknown", "backend": "none"}
    write(tmp_path / "proc" / "meminfo", "MemTotal: 0 kB\nMemAvailable: 0 kB\n")
    assert sample() == "unknown"


def test_pressure_files_alone_are_enough(tmp_path):
    psi(tmp_path, some=12.0)
    assert sample() == "warn"


# -- sleep and wake -----------------------------------------------------------------

def offsets(monkeypatch, values):
    """Each tick (or logind rebaseline) reads the next value; the last one repeats."""
    queue = list(values)
    monkeypatch.setattr(signals, "_boot_offset", lambda: queue.pop(0) if len(queue) > 1 else queue[0])


def clock(monkeypatch, start=2000.0):
    now = [start]
    monkeypatch.setattr(time, "time", lambda: now[0])
    return now


def count_resumes():
    calls: list[float] = []
    signals.on_resume(lambda: calls.append(signals.last_wake_epoch()))
    return calls


def test_before_any_sleep_the_wake_is_the_start(monkeypatch):
    assert signals.last_wake_epoch() == 1000.0
    assert signals.snapshot()["wake"] == {"epoch": 1000.0, "backend": "start"}


def test_growth_of_the_boot_clock_means_the_machine_slept(monkeypatch):
    now = clock(monkeypatch)
    offsets(monkeypatch, [10.0, 10.2, 3610.0, 3610.1])
    calls = count_resumes()
    signals.tick()                                             # no history: nothing to compare
    signals.tick()                                             # small drift is not a sleep
    assert calls == [] and signals.last_wake_epoch() == 1000.0
    now[0] = 5000.0
    signals.tick()
    assert calls == [5000.0] and signals.last_wake_epoch() == 5000.0
    signals.tick()
    assert calls == [5000.0]
    assert signals.snapshot()["wake"] == {"epoch": 5000.0, "backend": "clock"}


def test_without_a_boot_clock_tick_does_nothing(monkeypatch):
    monkeypatch.delattr(time, "CLOCK_BOOTTIME", raising=False)
    assert signals._boot_offset() is None
    calls = count_resumes()
    signals.tick()
    signals.tick()
    assert calls == [] and signals.last_wake_epoch() == 1000.0


def test_the_boot_offset_is_boot_minus_monotonic(monkeypatch):
    monkeypatch.setattr(time, "CLOCK_BOOTTIME", 7, raising=False)
    monkeypatch.setattr(time, "clock_gettime", lambda which: 500.0 if which == 7 else 0.0, raising=False)
    monkeypatch.setattr(time, "monotonic", lambda: 120.0)
    assert signals._boot_offset() == 380.0
    monkeypatch.setattr(time, "clock_gettime", lambda which: (_ for _ in ()).throw(OSError()), raising=False)
    assert signals._boot_offset() is None


def test_the_logind_event_and_the_clock_make_one_call_logind_first(monkeypatch):
    now = clock(monkeypatch)
    offsets(monkeypatch, [10.0, 3610.0])
    calls = count_resumes()
    signals.tick()                                             # baseline 10
    now[0] = 5000.0
    signals._on_sleep("", "", "PrepareForSleep", (False,))     # logind sees the wake first
    now[0] = 5020.0
    signals.tick()                                             # the clock now agrees: no new call
    assert calls == [5000.0]


def test_the_logind_event_and_the_clock_make_one_call_clock_first(monkeypatch):
    now = clock(monkeypatch)
    offsets(monkeypatch, [10.0, 3610.0])
    calls = count_resumes()
    signals.tick()
    now[0] = 5000.0
    signals.tick()
    now[0] = 5010.0
    signals._on_sleep("", "", "PrepareForSleep", (False,))
    assert calls == [5000.0]


def test_two_real_sleeps_make_two_calls(monkeypatch):
    now = clock(monkeypatch)
    offsets(monkeypatch, [10.0, 3610.0, 3610.0, 9000.0])
    calls = count_resumes()
    signals.tick()
    now[0] = 5000.0
    signals.tick()
    now[0] = 5030.0
    signals.tick()                                             # no growth
    now[0] = 9000.0
    signals.tick()
    assert calls == [5000.0, 9000.0]


def test_going_to_sleep_is_not_a_wake(monkeypatch):
    calls = count_resumes()
    signals._on_sleep("", "", "PrepareForSleep", (True,))
    signals._on_sleep("", "", "PrepareForSleep", ())
    assert calls == []


def test_a_wake_forgets_kept_readings(monkeypatch):
    bus(monkeypatch, {MUTTER_IDLE: 5000})
    assert signals.idle_seconds() == 5.0
    signals._woke("logind")
    assert signals._cache == {}


def run_on_a_loop(work):
    return asyncio.run(work())


def test_callbacks_run_on_the_loop_that_registered_them(monkeypatch):
    seen = {}

    async def scenario():
        loop_thread = threading.get_ident()
        signals.on_resume(lambda: seen.setdefault("resume", threading.get_ident()))
        signals.on_lock(lambda: seen.setdefault("lock", threading.get_ident()))
        worker = threading.Thread(target=lambda: (signals._on_sleep("", "", "PrepareForSleep", (False,)),
                                                  signals._on_session("", "", "Lock", ())))
        worker.start()
        worker.join()
        await asyncio.sleep(0.05)
        return loop_thread

    loop_thread = run_on_a_loop(scenario)
    assert seen == {"resume": loop_thread, "lock": loop_thread}


def test_a_failing_callback_is_logged_and_the_others_still_run(monkeypatch, caplog):
    ran = []

    async def scenario():
        signals.on_resume(lambda: 1 / 0)
        signals.on_resume(lambda: ran.append("second"))
        signals._woke("logind")
        await asyncio.sleep(0.05)

    with caplog.at_level(logging.ERROR, logger=signals.log.name):
        run_on_a_loop(scenario)
    assert ran == ["second"]
    assert any("resume callback failed" in r.getMessage() for r in caplog.records)


def test_unsubscribe_stops_calls_and_is_safe_twice(monkeypatch):
    ran = []

    async def scenario():
        stop = signals.on_resume(lambda: ran.append(1))
        stop()
        stop()
        signals._woke("logind")
        await asyncio.sleep(0.02)

    run_on_a_loop(scenario)
    assert ran == []


def test_a_callback_whose_loop_has_closed_is_skipped_without_raising(monkeypatch, caplog):
    loop = asyncio.new_event_loop()

    async def register():
        signals.on_resume(lambda: 1 / 0)
    loop.run_until_complete(register())
    loop.close()
    ran = []
    signals.on_resume(lambda: ran.append("no loop here"))        # registered with no loop: runs in place
    with caplog.at_level(logging.WARNING, logger=signals.log.name):
        signals._woke("logind")
    assert ran == ["no loop here"]
    assert any("loop is closed" in r.getMessage() for r in caplog.records)


def test_lock_callbacks_hear_a_lock_but_not_an_unlock():
    ran = []

    async def scenario():
        signals.on_lock(lambda: ran.append("lock"))
        signals._on_session("", "", "Unlock", ())
        signals._on_session("", "", "Lock", ())
        await asyncio.sleep(0.02)

    run_on_a_loop(scenario)
    assert ran == ["lock"]


def test_a_power_change_drops_kept_readings_but_other_changes_do_not():
    signals._cache["power"] = (time.monotonic(), "kept")
    signals._on_upower("", "", "PropertiesChanged", ("org.freedesktop.UPower", {"LidIsClosed": True}, []))
    assert "power" in signals._cache
    signals._on_upower("", "", "PropertiesChanged", ("org.freedesktop.UPower", {"OnBattery": True}, []))
    assert signals._cache == {}
    signals._cache["power"] = (time.monotonic(), "kept")
    signals._on_upower("", "", "PropertiesChanged", ("org.freedesktop.UPower", {}, ["OnBattery"]))
    assert signals._cache == {}
    signals._on_upower("", "", "PropertiesChanged", ())          # a malformed signal changes nothing


# -- start --------------------------------------------------------------------------

def test_start_subscribes_and_ticks_through_the_background_helper(monkeypatch):
    fake = session_bus(monkeypatch, {"Active": True})
    ticks = []
    monkeypatch.setattr(signals, "tick", lambda: ticks.append(1))
    monkeypatch.setattr(signals, "TICK_S", 0.01)

    async def scenario():
        signals.start()
        signals.start()                                          # once only
        await asyncio.sleep(0.15)
        return list(capabilities._tasks)

    tasks = run_on_a_loop(scenario)
    assert len(tasks) == 1 and tasks[0].get_name() == "linux-signals"
    members = sorted((s[1]["interface"].rsplit(".", 1)[-1], s[1]["member"]) for s in fake.subscriptions)
    assert members == [("Manager", "PrepareForSleep"), ("Properties", "PropertiesChanged"),
                       ("Session", "Lock"), ("Session", "Unlock")]
    assert all(s[0] == "system" for s in fake.subscriptions)
    assert {s[1]["path"] for s in fake.subscriptions if s[1]["member"] in ("Lock", "Unlock")} == {SESSION}
    assert len(ticks) >= 2


def test_start_works_without_a_bus_and_the_loop_keeps_ticking(monkeypatch):
    no_bus(monkeypatch)
    ticks = []
    monkeypatch.setattr(signals, "tick", lambda: ticks.append(1))
    monkeypatch.setattr(signals, "TICK_S", 0.01)

    async def scenario():
        signals.start()
        await asyncio.sleep(0.1)

    run_on_a_loop(scenario)
    assert len(ticks) >= 2


def test_start_survives_a_bus_that_fails_while_subscribing(monkeypatch):
    fake = bus(monkeypatch, {})

    def broken(*args, **kwargs):
        raise OSError("no socket")
    fake.subscribe = broken
    monkeypatch.setattr(signals, "TICK_S", 0.01)
    ticks = []
    monkeypatch.setattr(signals, "tick", lambda: ticks.append(1))

    async def scenario():
        signals.start()
        await asyncio.sleep(0.1)

    run_on_a_loop(scenario)
    assert ticks


# -- snapshot -----------------------------------------------------------------------

def test_the_snapshot_names_every_backend_even_when_nothing_answers(monkeypatch):
    no_bus(monkeypatch)
    snap = signals.snapshot()
    assert snap["idle"] == {"seconds": None, "backend": "none"}
    assert snap["session"] == {"active": None, "locked": None, "screen_awake": None,
                               "backends": {"session": "none", "screen": "none", "lock": "none"}}
    assert snap["power"] == {"on_ac": True, "percent": None, "low_power": False,
                             "backend": "none", "profile_backend": "none"}
    assert snap["memory_pressure"] == {"level": "unknown", "backend": "none"}
    assert snap["wake"] == {"epoch": 1000.0, "backend": "start"}


# -- the hooks ----------------------------------------------------------------------

def as_mac(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)

    def forbidden(*args, **kwargs):
        raise AssertionError("the Linux signals were read on a Mac")
    for name in ("idle_seconds", "power", "pressure_level", "last_wake_epoch"):
        monkeypatch.setattr(signals, name, forbidden)


def test_mail_memory_reads_idle_and_power_from_the_signals_on_linux(monkeypatch):
    from service.mail_memory import runner
    monkeypatch.setattr(signals, "idle_seconds", lambda: 321.0)
    monkeypatch.setattr(signals, "power", lambda: (False, 33, True))
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: pytest.fail("ran a program"))
    assert runner._read_hid_idle_s() == 321.0
    assert runner._power() == (False, 33, True)
    monkeypatch.setattr(signals, "idle_seconds", lambda: None)
    assert runner._read_hid_idle_s() is None                     # unknown stays unknown


def test_mail_memory_is_unchanged_on_a_mac(monkeypatch):
    from service.mail_memory import runner
    as_mac(monkeypatch)
    seen = []

    def run(argv, **kwargs):
        seen.append(argv[0])
        text = {"ioreg": '"HIDIdleTime" = 2500000000', "pmset": "Now drawing from 'AC Power'"}
        return SimpleNamespace(stdout=text[Path(argv[0]).name])
    monkeypatch.setattr(runner.subprocess, "run", run)
    assert runner._read_hid_idle_s() == 2.5
    assert runner._power() == (True, None, False)
    assert seen[0] == "/usr/sbin/ioreg" and seen[1:] == ["pmset", "pmset"]


def test_save_memory_reads_pressure_from_the_signals_on_linux(monkeypatch):
    from service import memory_saver
    for level in ("normal", "warn", "critical", "unknown"):
        monkeypatch.setattr(signals, "pressure_level", lambda level=level: level)
        assert memory_saver.pressure_level() == level
    assert {memory_saver.NORMAL, memory_saver.WARN, memory_saver.CRITICAL, memory_saver.UNKNOWN} == \
        {"normal", "warn", "critical", "unknown"}


def test_save_memory_is_unchanged_on_a_mac(monkeypatch):
    import ctypes
    from service import memory_saver
    as_mac(monkeypatch)

    class Libc:
        def sysctlbyname(self, name, value, size, new, newlen):
            assert name == b"kern.memorystatus_vm_pressure_level"
            value._obj.value = 2
            return 0
    monkeypatch.setattr(memory_saver, "_libc", Libc())
    assert memory_saver.pressure_level() == memory_saver.WARN
    monkeypatch.setattr(memory_saver, "_libc", SimpleNamespace(sysctlbyname=lambda *a: 1))
    assert memory_saver.pressure_level() == memory_saver.UNKNOWN
    assert ctypes                                                 # the module still uses ctypes there


def zone_system(monkeypatch, tmp_path, timezone_file: str | None, link: str | None = None):
    from service.attention import detectors
    monkeypatch.delenv("TZ", raising=False)

    def readlink(path):
        if link is None:
            raise OSError("not a link")                          # /etc/localtime is a copied file
        return link
    monkeypatch.setattr(detectors.os, "readlink", readlink)
    monkeypatch.setattr(detectors.os.path, "realpath", lambda p: "/etc/localtime")
    target = tmp_path / "timezone"
    if timezone_file is not None:
        target.write_text(timezone_file)
    monkeypatch.setattr(detectors, "ETC_TIMEZONE", str(target))
    return detectors


def test_a_copied_localtime_falls_back_to_etc_timezone_on_linux(monkeypatch, tmp_path):
    detectors = zone_system(monkeypatch, tmp_path, "Europe/Invented\nignored line\n")
    assert detectors._zone_candidates() == ["Europe/Invented"]


def test_etc_timezone_comes_last_and_is_not_repeated(monkeypatch, tmp_path):
    detectors = zone_system(monkeypatch, tmp_path, "Asia/Tokyo\n", link="/usr/share/zoneinfo/Asia/Tokyo")
    assert detectors._zone_candidates() == ["Asia/Tokyo"]
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    assert detectors._zone_candidates() == ["America/Los_Angeles", "Asia/Tokyo"]


@pytest.mark.parametrize("content", [None, "", "\n", "/usr/share/zoneinfo/X\n"])
def test_a_missing_empty_or_odd_etc_timezone_adds_nothing(monkeypatch, tmp_path, content):
    detectors = zone_system(monkeypatch, tmp_path, content)
    assert detectors._zone_candidates() == []


def test_a_name_that_does_not_match_the_clock_is_still_refused(monkeypatch, tmp_path):
    detectors = zone_system(monkeypatch, tmp_path, "Europe/Not-A-Zone\n")
    assert detectors.local_timezone() is None


def test_the_zone_fallback_is_off_on_a_mac(monkeypatch, tmp_path):
    detectors = zone_system(monkeypatch, tmp_path, "Asia/Tokyo\n")
    as_mac(monkeypatch)
    assert detectors._zone_candidates() == []
