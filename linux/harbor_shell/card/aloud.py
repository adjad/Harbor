"""Whether something may be said aloud now. An answer or an approval can hold private words.

Nobody listening: GTK would still put the words on the accessibility bus, so the bus is asked first
whether any program, such as a screen reader, has asked for announcements.
Locked: nothing is said. This is asked last, right before the words. GNOME, KDE and Cinnamon tell
logind, and most desktops also answer for their screen saver. One that does not answer in time, or
refuses to, counts as locked. Only one that isn't there, or says that it doesn't know, counts as
nothing: GNOME answers to the general name with "not supported". A locker that tells nobody, such
as swaylock on its own, can't be seen from here."""
from __future__ import annotations

from typing import Any, Callable, Iterable

WAIT_MS = 1000
LOGIND = ("org.freedesktop.login1", "/org/freedesktop/login1/session/auto", "org.freedesktop.DBus.Properties", "Get",
          ("(ss)", ("org.freedesktop.login1.Session", "LockedHint")))
SAVERS = tuple((name, path, name, "GetActive", None) for name, path in (
    ("org.freedesktop.ScreenSaver", "/ScreenSaver"),                    # KDE
    ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver"),    # light-locker
    ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver"),
    ("org.cinnamon.ScreenSaver", "/org/cinnamon/ScreenSaver"),
    ("org.mate.ScreenSaver", "/org/mate/ScreenSaver"),
    ("org.xfce.ScreenSaver", "/org/xfce/ScreenSaver")))
# "I am not here", "I have no such thing", and logind's "you have no session": no word about a lock.
NOT_THERE = frozenset([*("org.freedesktop.DBus.Error." + name for name in (
    "ServiceUnknown", "NameHasNoOwner", "UnknownObject", "UnknownInterface", "UnknownMethod", "UnknownProperty",
    "NotSupported")), "org.freedesktop.login1.NoSessionForPID"])
A11Y = ("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", None)
REGISTRY = ("org.a11y.atspi.Registry", "/org/a11y/atspi/registry", "org.a11y.atspi.Registry", "GetRegisteredEvents", None)


def wants_announcements(events: Iterable[str]) -> bool:
    """`events` as programs asked for them: "object:announcement", or less of it for more kinds."""
    whole = ["object", "announcement"]
    asked = ([part for part in event.lower().split(":") if part] for event in events)
    return any(parts[:2] == whole[:len(parts[:2])] for parts in asked)


class Aloud:
    def __init__(self, session: Any, system: Any = None):
        self._session, self._system = session, system
        self._a11y: Any = None

    def unlocked(self, then: Callable[[], Any]) -> None:
        """Runs `then` unless the screen is locked."""
        asks = [(self._session, saver) for saver in SAVERS]
        if self._system is not None:
            asks.append((self._system, LOGIND))
        left, locked = [len(asks)], [False]

        def told(answer: Any, problem: str | None = None) -> None:
            left[0] -= 1
            locked[0] = locked[0] or (answer is not False if problem is None else problem not in NOT_THERE)
            if not left[0] and not locked[0]:
                then()

        for bus, ask in asks:
            _call(bus, ask, told)

    def heard(self, then: Callable[[], Any]) -> None:
        """Runs `then` if a program listens for announcements and the screen is not locked."""
        self._registry(lambda events, _problem=None: wants_announcements(
            event for _who, event in events or ()) and self.unlocked(then))

    def _registry(self, done: Callable[..., Any]) -> None:
        from gi.repository import Gio

        if self._a11y is not None and not self._a11y.is_closed():
            _call(self._a11y, REGISTRY, done)
            return

        def connected(_source: Any, result: Any) -> None:
            try:
                self._a11y = Gio.DBusConnection.new_for_address_finish(result)
            except Exception:
                done(None)
                return
            self._a11y.set_exit_on_close(False)
            _call(self._a11y, REGISTRY, done)

        def found(address: Any, _problem: str | None = None) -> None:
            if not address:
                done(None)
                return
            flags = Gio.DBusConnectionFlags
            Gio.DBusConnection.new_for_address(address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION,
                                               None, None, connected)

        _call(self._session, A11Y, found)


def _call(bus: Any, ask: tuple, done: Callable[..., Any]) -> None:
    """`done(answer)`, or `done(None, problem)`: the error's name on the bus, "" for one that never came
    from there, such as no answer in time. A program that isn't running is not started."""
    from gi.repository import Gio, GLib

    name, path, iface, method, words = ask

    def finished(conn: Any, result: Any) -> None:
        try:
            answer = conn.call_finish(result).unpack()[0]
        except GLib.Error as error:
            done(None, Gio.DBusError.get_remote_error(error) or "")
            return
        except Exception:
            done(None, "")
            return
        done(answer)

    bus.call(name, path, iface, method, GLib.Variant(*words) if words else None, None,
             Gio.DBusCallFlags.NO_AUTO_START, WAIT_MS, None, finished)
