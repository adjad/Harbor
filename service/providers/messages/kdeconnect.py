"""The calls Harbor makes to KDE Connect over the session bus. Blocking: worker threads only.

IMPORTANT: KDE Connect accepts a text for a phone that is gone, or with an address it can't
read, and reports nothing. So the phone's state is checked right before a send, and each
address is sent as the struct KDE Connect expects: as a plain string it would arrive empty.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Callable
from xml.etree import ElementTree

from service.linux import bus
from service.providers.messages.feed import Part, Text
from service.providers.messages.numbers import canonical

SERVICE = "org.kde.kdeconnect"
ROOT = "/modules/kdeconnect"
DAEMON = "org.kde.kdeconnect.daemon"
DEVICE = "org.kde.kdeconnect.device"
SMS = "org.kde.kdeconnect.device.sms"
CONVERSATIONS = "org.kde.kdeconnect.device.conversations"
PLUGIN = "kdeconnect_sms"
PROGRAMS = frozenset({"kdeconnectd"})      # the daemon's program, as /proc/<pid>/exe names it

MISSING, NOT_PAIRED, OFFLINE, PLUGIN_OFF, NO_PERMISSION, TOO_OLD = (
    "kdeconnect_missing", "not_paired", "phone_offline", "plugin_disabled", "permission_missing",
    "kdeconnect_too_old")
STOPPED = "stopped"
WHY = {
    MISSING: "KDE Connect isn't running on this computer. Install it, then open it once.",
    NOT_PAIRED: "Your phone isn't paired with KDE Connect any more. Pair it again in KDE Connect.",
    OFFLINE: "Harbor can't reach your phone. Check that it is on, on the same network and has KDE Connect open.",
    PLUGIN_OFF: "Texts are turned off for your phone in KDE Connect. Turn on the SMS plugin there.",
    NO_PERMISSION: "Your phone isn't sharing its texts. Open KDE Connect on the phone and allow SMS.",
    STOPPED: "The text was stopped before it reached your phone, so nothing was sent.",
    TOO_OLD: "This version of KDE Connect can't send texts for Harbor. Update it.",
}
# The D-Bus standard's own errors that prove the call reached nothing that could act on it.
_NEVER_RAN = frozenset("org.freedesktop.DBus.Error." + name for name in (
    "ServiceUnknown", "NameHasNoOwner", "UnknownObject", "UnknownInterface", "UnknownMethod"))


class Unavailable(Exception):
    """The phone can't be used now. Nothing was asked of it. `str()` is for the person."""

    def __init__(self, kind: str):
        super().__init__(WHY[kind])
        self.kind = kind


class NeverTaken(Unavailable):
    """KDE Connect was given the text, and D-Bus proves that nothing there took it."""


@dataclass(frozen=True)
class Phone:
    id: str
    name: str
    reachable: bool


def device_path(device: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_]{1,128}", device or ""):
        raise Unavailable(NOT_PAIRED)
    return f"{ROOT}/devices/{device}"


def parse(value) -> Text | None:
    """KDE Connect's message struct (isa(s)xiixixa(xsss)), or None if it isn't one. A field
    added after these is ignored."""
    try:
        _event, body, addresses, date, kind, read, thread, uid, _sim, parts = value[:10]
        if not (isinstance(body, str) and all(type(n) is int for n in (_event, date, kind, read, thread, uid))):
            return None
        people = tuple(dict.fromkeys(canonical(a[0]) for a in addresses if a[0].strip()))
        files = tuple(Part(int(p[0]), str(p[1]), str(p[3])) for p in parts)
    except (TypeError, ValueError, IndexError, AttributeError):
        return None
    return Text(thread=thread, uid=uid, date_ms=date, kind=kind, read=bool(read), body=body, people=people,
                group=bool(_event & 2) or len(people) > 1, parts=files)


def _in_args(method) -> str:
    return "".join(a.get("type", "") for a in method.findall("arg") if a.get("direction", "in") == "in")


def _methods(link, path: str, interface: str) -> dict[str, set[str]]:
    """method -> the argument signatures it is offered with, or {} where it isn't."""
    xml = link.call(SERVICE, path, "org.freedesktop.DBus.Introspectable", "Introspect")[0]
    found: dict[str, set[str]] = {}
    for node in ElementTree.fromstring(xml).findall("interface"):
        if node.get("name") == interface:
            for method in node.findall("method"):
                found.setdefault(method.get("name", ""), set()).add(_in_args(method))
    return found


class KdeConnect:
    """Everything source.py and send.py ask for. Tests use a plain Python stand-in."""

    def phones(self) -> list[Phone]:
        """The phones paired with KDE Connect. Starts its daemon if it isn't running."""
        with self._connect() as link:
            paired = self._devices(link, False)
            near = set(self._devices(link, True))
            out = []
            for device in paired:
                try:
                    name = str(link.get(SERVICE, device_path(device), DEVICE, "name"))[:80]
                except (bus.BusError, Unavailable):
                    name = ""
                out.append(Phone(device, name or "Android phone", device in near))
            return out

    def owner(self) -> str:
        """The bus name of the daemon now running; a new one has forgotten every text. Raises
        Unavailable(MISSING) when the program holding KDE Connect's name isn't kdeconnectd:
        any program of this user can take the name while the daemon is stopped."""
        with self._connect() as link:
            name = link.call(bus.DBUS, "/org/freedesktop/DBus", bus.DBUS, "GetNameOwner", "s", (SERVICE,))[0]
            try:
                pid = int(link.call(bus.DBUS, "/org/freedesktop/DBus", bus.DBUS,
                                    "GetConnectionUnixProcessID", "s", (name,))[0])
                program = os.path.basename(os.readlink(f"/proc/{pid}/exe").removesuffix(" (deleted)"))
            except (bus.BusError, OSError, ValueError, TypeError, IndexError):
                program = ""
        if program not in PROGRAMS:
            raise Unavailable(MISSING)
        return name

    def check(self, device: str) -> None:
        """Returns when texts can be read and sent now, else raises Unavailable."""
        with self._connect() as link:
            self._check(link, device)

    def request_all(self, device: str) -> None:
        """Ask the phone for the newest text of every conversation."""
        self._sms(device, "requestAllConversations")

    def request(self, device: str, thread: int, count: int) -> None:
        """Ask the phone for the newest `count` texts of one conversation."""
        self._sms(device, "requestConversation", "xxx", (thread, -1, count))

    def newest(self, device: str) -> list[Text]:
        """The newest text KDE Connect holds for each conversation."""
        with self._connect() as link:
            path = self._conversations(link, device)
            rows = link.call(SERVICE, path, CONVERSATIONS, "activeConversations", timeout=20.0)[0]
        return [text for text in map(parse, rows) if text is not None]

    def page(self, device: str, thread: int, count: int) -> None:
        """Have KDE Connect announce the newest `count` texts it holds of a conversation.
        Never more than it said it holds: it would wait for the phone without limit."""
        with self._connect() as link:
            link.call(SERVICE, self._conversations(link, device), CONVERSATIONS, "requestConversation",
                      "xii", (thread, 0, count))

    def fetch(self, device: str, part: Part, to: str = SERVICE) -> None:
        """Ask for one attached file; the attachmentReceived signal says where it is. `to` is
        the bus name of the daemon whose texts were read, so no other program is asked."""
        self._sms(device, "getAttachment", "xs", (part.id, part.key), to)

    def send(self, device: str, number: str, text: str, may_leave: Callable[[], bool], to: str = SERVICE) -> None:
        """Hand one text to the phone, if `may_leave()` says so. It is asked once, right before
        the text goes; what it raises comes out, with nothing handed over. The text goes to `to`,
        the bus name of the daemon whose texts were read: if that program has gone, D-Bus says
        so and nothing else is given the text.
        Unavailable proves nothing was handed over; NeverTaken, that the hand-over was tried
        and refused. Any other exception, and a plain return, leave open whether it goes out."""
        handed_over = False
        try:
            with self._connect() as link:
                self._check(link, device)
                path = device_path(device) + "/sms"
                if "avsavx" not in _methods(link, path, SMS).get("sendSms", set()):
                    raise Unavailable(TOO_OLD)
                if not may_leave():
                    raise Unavailable(STOPPED)
                handed_over = True
                link.call(to, path, SMS, "sendSms", "avsavx",
                          ([("(s)", (number,))], text, [], -1), timeout=10.0)
        except (bus.BusError, ElementTree.ParseError) as error:
            if not handed_over:
                raise Unavailable(OFFLINE) from None
            if getattr(error, "name", "") not in _NEVER_RAN:
                raise
            raise NeverTaken(OFFLINE) from None

    def listen(self, device: str, callback):
        """Call `callback(sender, member, values)` for each conversation signal of this phone.
        Returns a function that stops it."""
        base = device_path(device)

        def heard(sender, path, member, values):
            if path == base or path == base + "/sms":
                callback(sender, member, values)
        return bus.subscribe("session", {"interface": CONVERSATIONS}, heard)

    # -- parts -------------------------------------------------------------------

    def _connect(self):
        return bus.connect("session")

    @staticmethod
    def _devices(link, reachable: bool) -> list[str]:
        try:
            return list(link.call(SERVICE, ROOT, DAEMON, "devices", "bb", (reachable, True))[0])
        except bus.BusError as error:
            if error.name in _NEVER_RAN or "Spawn" in error.name:
                raise Unavailable(MISSING) from None
            raise

    def _check(self, link, device: str) -> None:
        path = device_path(device)
        if device not in self._devices(link, False):
            raise Unavailable(NOT_PAIRED)
        if device not in self._devices(link, True):
            raise Unavailable(OFFLINE)
        if not link.call(SERVICE, path, DEVICE, "hasPlugin", "s", (PLUGIN,))[0]:
            wanted = link.call(SERVICE, path, DEVICE, "isPluginEnabled", "s", (PLUGIN,))[0]
            raise Unavailable(NO_PERMISSION if wanted else PLUGIN_OFF)

    def _sms(self, device: str, method: str, sig: str = "", args: tuple = (), to: str = SERVICE) -> None:
        with self._connect() as link:
            link.call(to, device_path(device) + "/sms", SMS, method, sig, args)

    @staticmethod
    def _conversations(link, device: str) -> str:
        """Upstream puts this interface on the device itself; the plugin's own path is tried too."""
        base = device_path(device)
        for path in (base, base + "/sms"):
            try:
                if _methods(link, path, CONVERSATIONS):
                    return path
            except (bus.BusError, ElementTree.ParseError):
                continue
        raise Unavailable(OFFLINE)
