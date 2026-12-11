"""A small layer over libX11 and libXi with ctypes (64-bit layouts). Standard library only.

`XDisplay` is its own connection to the X server, separate from GDK's. Open it after GTK has
started: GDK installs its own error handler, and ours passes on every error that is not ours.
The caller watches `fd` with `GLib.unix_fd_add_full` and calls `dispatch()` when it is readable.
"""
from __future__ import annotations

import ctypes
from ctypes import (POINTER, Structure, Union, byref, c_char_p, c_int, c_long, c_ubyte, c_uint, c_ulong,
                    c_void_p)
from dataclasses import dataclass
from typing import Callable, Iterator, Sequence

from .dwell import Rect

KEY_PRESS, PROPERTY_NOTIFY, CLIENT_MESSAGE, GENERIC_EVENT = 2, 28, 33, 35
SUBSTRUCTURE_NOTIFY, SUBSTRUCTURE_REDIRECT, PROPERTY_CHANGE = 1 << 19, 1 << 20, 1 << 22
SHIFT, LOCK, CONTROL, MOD1, MOD2, MOD4 = 1, 2, 4, 8, 16, 64
"""Modifier bits: Alt is Mod1, NumLock is Mod2 and Super is Mod4 on nearly every keyboard."""
BUTTONS = 0x1F00
"""Pointer buttons 1 to 5 in a `pointer()` mask."""
BAD_ACCESS = 10
XA_ATOM, XA_CARDINAL, XA_WINDOW = 4, 6, 33
XI_RAW_MOTION, XI_ALL_MASTER_DEVICES = 17, 1
_LOCK_VARIANTS = (0, LOCK, MOD2, LOCK | MOD2)
_SOURCE_TOOL = 2
_ROOT_MASK = SUBSTRUCTURE_REDIRECT | SUBSTRUCTURE_NOTIFY


class XUnavailable(Exception):
    """There is no X server to talk to, or the libraries are missing."""


class XKeyEvent(Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p),
                ("window", c_ulong), ("root", c_ulong), ("subwindow", c_ulong), ("time", c_ulong),
                ("x", c_int), ("y", c_int), ("x_root", c_int), ("y_root", c_int),
                ("state", c_uint), ("keycode", c_uint), ("same_screen", c_int)]


class XPropertyEvent(Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p),
                ("window", c_ulong), ("atom", c_ulong), ("time", c_ulong), ("state", c_int)]


class XClientMessageEvent(Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p),
                ("window", c_ulong), ("message_type", c_ulong), ("format", c_int), ("data", c_long * 5)]


class XGenericEventCookie(Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p),
                ("extension", c_int), ("evtype", c_int), ("cookie", c_uint), ("data", c_void_p)]


class XEvent(Union):
    _fields_ = [("type", c_int), ("key", XKeyEvent), ("property", XPropertyEvent),
                ("client", XClientMessageEvent), ("cookie", XGenericEventCookie), ("pad", c_long * 24)]


class XErrorEvent(Structure):
    _fields_ = [("type", c_int), ("display", c_void_p), ("resourceid", c_ulong), ("serial", c_ulong),
                ("error_code", c_ubyte), ("request_code", c_ubyte), ("minor_code", c_ubyte)]


class XWMHints(Structure):
    _fields_ = [("flags", c_long), ("input", c_int), ("initial_state", c_int), ("icon_pixmap", c_ulong),
                ("icon_window", c_ulong), ("icon_x", c_int), ("icon_y", c_int), ("icon_mask", c_ulong),
                ("window_group", c_ulong)]


class XIEventMask(Structure):
    _fields_ = [("deviceid", c_int), ("mask_len", c_int), ("mask", POINTER(c_ubyte))]


_ErrorProto = ctypes.CFUNCTYPE(c_int, c_void_p, POINTER(XErrorEvent))
_open: dict[int, "XDisplay"] = {}
_previous = None
_handler = None


def _on_error(display, event) -> int:
    owner = _open.get(display or 0)
    if owner is not None:
        owner.last_error = (event.contents.error_code, event.contents.request_code)
        return 0
    return _previous(display, event) if _previous else 0


def _libs():
    """The two libraries with every argument and result type declared."""
    try:
        x = ctypes.CDLL("libX11.so.6")
    except OSError as error:
        raise XUnavailable("The X libraries are not installed.") from error
    try:
        xi = ctypes.CDLL("libXi.so.6")
    except OSError:
        xi = None
    D, W, A, I, P = c_void_p, c_ulong, c_ulong, c_int, POINTER
    sigs = {
        "XOpenDisplay": (D, [c_char_p]), "XCloseDisplay": (I, [D]), "XConnectionNumber": (I, [D]),
        "XDefaultRootWindow": (W, [D]), "XDefaultScreen": (I, [D]), "XFlush": (I, [D]),
        "XSync": (I, [D, I]), "XPending": (I, [D]), "XNextEvent": (I, [D, P(XEvent)]),
        "XInternAtom": (A, [D, c_char_p, I]), "XGetAtomName": (c_void_p, [D, A]),
        "XFree": (I, [c_void_p]),
        "XGetWindowProperty": (I, [D, W, A, c_long, c_long, I, A, P(A), P(I), P(c_ulong), P(c_ulong),
                                   P(c_void_p)]),
        "XChangeProperty": (I, [D, W, A, A, I, I, c_void_p, I]),
        "XSendEvent": (I, [D, W, I, c_long, P(XEvent)]),
        "XSelectInput": (I, [D, W, c_long]), "XMoveWindow": (I, [D, W, I, I]),
        "XGetSelectionOwner": (W, [D, A]),
        "XQueryPointer": (I, [D, W, P(W), P(W), P(I), P(I), P(I), P(I), P(c_uint)]),
        "XGrabKey": (I, [D, I, c_uint, W, I, I, I]), "XUngrabKey": (I, [D, I, c_uint, W]),
        "XKeysymToKeycode": (c_ubyte, [D, c_ulong]), "XStringToKeysym": (c_ulong, [c_char_p]),
        "XQueryExtension": (I, [D, c_char_p, P(I), P(I), P(I)]),
        "XGetWMHints": (P(XWMHints), [D, W]), "XSetWMHints": (I, [D, W, P(XWMHints)]),
        "XSetErrorHandler": (_ErrorProto, [_ErrorProto]),
    }
    for name, (res, args) in sigs.items():
        function = getattr(x, name)
        function.restype, function.argtypes = res, args
    if xi is not None:
        xi.XIQueryVersion.restype, xi.XIQueryVersion.argtypes = I, [D, P(I), P(I)]
        xi.XISelectEvents.restype, xi.XISelectEvents.argtypes = I, [D, W, P(XIEventMask), I]
    return x, xi


@dataclass
class Event:
    """kind: "key" (a grabbed key went down), "property" (a root property changed, `name` says which),
    "raw_motion" (the pointer moved) or "other"."""

    kind: str
    window: int = 0
    keycode: int = 0
    state: int = 0
    time: int = 0
    name: str = ""


def _long_name(prefix: str, name: str) -> str:
    return name if name.startswith("_") else prefix + name


class XDisplay:
    def __init__(self) -> None:
        self._dpy: c_void_p | None = None
        self._x = self._xi = None
        self._atoms: dict[str, int] = {}
        self._names: dict[int, str] = {}
        self._listeners: list[Callable[[Event], None]] = []
        self._xi_opcode = -1
        self.root = 0
        self.last_error: tuple[int, int] | None = None
        """(error code, request code) of the latest error on this connection."""

    # ---- connection

    def open(self, name: str | None = None) -> "XDisplay":
        global _handler, _previous
        if self._dpy:
            return self
        self._x, self._xi = _libs()
        dpy = self._x.XOpenDisplay(name.encode() if name else None)
        if not dpy:
            raise XUnavailable("There is no X display to connect to.")
        self._dpy = c_void_p(dpy)
        _open[dpy] = self
        if _handler is None:
            _handler = _ErrorProto(_on_error)
        old = self._x.XSetErrorHandler(_handler)
        if ctypes.cast(old, c_void_p).value not in (None, ctypes.cast(_handler, c_void_p).value):
            _previous = old
        self.root = self._x.XDefaultRootWindow(self._dpy)
        return self

    def close(self) -> None:
        if self._dpy:
            _open.pop(self._dpy.value, None)
            self._x.XCloseDisplay(self._dpy)
            self._dpy = None
        self._listeners.clear()

    @property
    def fd(self) -> int:
        return self._x.XConnectionNumber(self._dpy)

    def sync(self) -> None:
        self._x.XSync(self._dpy, 0)

    def _trap(self, call: Callable[[], object]) -> tuple[int, int] | None:
        """Runs `call`, waits for the server, and returns the error it caused, if any."""
        self.sync()
        self.last_error = None
        call()
        self.sync()
        return self.last_error

    # ---- events

    def events(self) -> Iterator[Event]:
        """Everything waiting now; does not block."""
        while self._x.XPending(self._dpy):
            raw = XEvent()
            self._x.XNextEvent(self._dpy, byref(raw))
            yield self._decode(raw)

    def _decode(self, raw: XEvent) -> Event:
        kind = raw.type
        if kind == KEY_PRESS:
            k = raw.key
            return Event("key", k.window, k.keycode, k.state, k.time)
        if kind == PROPERTY_NOTIFY:
            p = raw.property
            return Event("property", p.window, time=p.time, name=self.atom_name(p.atom))
        if kind == GENERIC_EVENT and raw.cookie.extension == self._xi_opcode and raw.cookie.evtype == XI_RAW_MOTION:
            return Event("raw_motion")
        return Event("other")

    def listen(self, fn: Callable[[Event], None]) -> Callable[[], None]:
        """Calls `fn` for each event from `dispatch`. Returns a function that stops it."""
        self._listeners.append(fn)
        return lambda: self._listeners.remove(fn) if fn in self._listeners else None

    def dispatch(self) -> bool:
        """Hands each waiting event to every listener. Always True, for `unix_fd_add_full`."""
        for event in self.events():
            for fn in list(self._listeners):
                fn(event)
        return True

    # ---- atoms and properties

    def atom(self, name: str) -> int:
        found = self._atoms.get(name)
        if found is None:
            found = self._x.XInternAtom(self._dpy, name.encode(), 0)
            self._atoms[name], self._names[found] = found, name
        return found

    def atom_name(self, atom: int) -> str:
        name = self._names.get(atom)
        if name is None:
            raw = self._x.XGetAtomName(self._dpy, atom)
            name = ctypes.string_at(raw).decode("utf-8", "replace") if raw else ""
            if raw:
                self._x.XFree(raw)
            self._names[atom] = name
        return name

    def _get(self, window: int, prop: str, kind: int = 0) -> tuple[int, int, c_void_p]:
        """(format, item count, data) of a property; format 0 when it is not set."""
        got_type, fmt, count, after, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
        status = self._x.XGetWindowProperty(self._dpy, window, self.atom(prop), 0, 1 << 16, 0, kind,
                                            byref(got_type), byref(fmt), byref(count), byref(after), byref(data))
        if status != 0 or not data.value:
            return 0, 0, data
        return fmt.value, count.value, data

    def get_longs(self, window: int, prop: str, kind: int = 0) -> list[int]:
        """A property of 32-bit items (read as C longs); [] when it is not set."""
        fmt, count, data = self._get(window, prop, kind)
        if not data.value:
            return []
        items = [v & 0xFFFFFFFF for v in (c_ulong * count).from_address(data.value)] if fmt == 32 else []
        self._x.XFree(data)
        return items

    def get_text(self, window: int, prop: str) -> str:
        fmt, count, data = self._get(window, prop)
        if not data.value:
            return ""
        text = ctypes.string_at(data.value, count).decode("utf-8", "replace") if fmt == 8 else ""
        self._x.XFree(data)
        return text

    def set_longs(self, window: int, prop: str, kind: int, values: Sequence[int]) -> None:
        array = (c_long * max(len(values), 1))(*values)
        self._x.XChangeProperty(self._dpy, window, self.atom(prop), kind, 32, 0, array, len(values))
        self._x.XFlush(self._dpy)

    def _tell_root(self, window: int, message: str, data: Sequence[int]) -> None:
        raw = XEvent()
        m = raw.client
        m.type, m.send_event, m.display, m.window = CLIENT_MESSAGE, 1, self._dpy, window
        m.message_type, m.format = self.atom(message), 32
        for i, value in enumerate(data):
            m.data[i] = value
        self._x.XSendEvent(self._dpy, self.root, 0, _ROOT_MASK, byref(raw))
        self._x.XFlush(self._dpy)

    def watch_root_properties(self) -> None:
        """Property changes on the root window arrive as "property" events."""
        self._x.XSelectInput(self._dpy, self.root, PROPERTY_CHANGE)
        self._x.XFlush(self._dpy)

    # ---- windows

    def active_window(self) -> int:
        found = self.get_longs(self.root, "_NET_ACTIVE_WINDOW")
        return found[0] if found else 0

    def activate(self, window: int, timestamp: int = 0) -> None:
        """Asks the window manager to focus `window` (source indication 2: a tool, like a pager)."""
        self._tell_root(window, "_NET_ACTIVE_WINDOW", [_SOURCE_TOOL, timestamp, 0, 0, 0])

    def set_states(self, window: int, names: Sequence[str], mapped: bool = False) -> None:
        """`_NET_WM_STATE` entries such as "ABOVE": a property before the window is shown, messages after."""
        atoms = [self.atom(_long_name("_NET_WM_STATE_", n)) for n in names]
        if not mapped:
            self.set_longs(window, "_NET_WM_STATE", XA_ATOM, atoms)
            return
        for i in range(0, len(atoms), 2):
            pair = atoms[i:i + 2] + [0]
            self._tell_root(window, "_NET_WM_STATE", [1, pair[0], pair[1], 1, 0])

    def set_type(self, window: int, name: str) -> None:
        """`_NET_WM_WINDOW_TYPE`, such as "UTILITY"."""
        self.set_longs(window, "_NET_WM_WINDOW_TYPE", XA_ATOM, [self.atom(_long_name("_NET_WM_WINDOW_TYPE_", name))])

    def set_input_hint(self, window: int) -> None:
        """WM_HINTS input = true, keeping the other hints."""
        found = self._x.XGetWMHints(self._dpy, window)
        hints = found.contents if found else XWMHints()
        hints.flags |= 1
        hints.input = 1
        self._x.XSetWMHints(self._dpy, window, byref(hints))
        self._x.XFlush(self._dpy)
        if found:
            self._x.XFree(found)

    def move(self, window: int, x: int, y: int) -> None:
        self._x.XMoveWindow(self._dpy, window, x, y)
        self._x.XFlush(self._dpy)

    def is_fullscreen(self, window: int) -> bool:
        return bool(window) and self.atom("_NET_WM_STATE_FULLSCREEN") in self.get_longs(window, "_NET_WM_STATE")

    # ---- the desktop

    def work_areas(self) -> list[Rect]:
        """One area per virtual desktop, from `_NET_WORKAREA`."""
        v = self.get_longs(self.root, "_NET_WORKAREA", XA_CARDINAL)
        return [Rect(*v[i:i + 4]) for i in range(0, len(v) - 3, 4)]

    def current_desktop(self) -> int:
        found = self.get_longs(self.root, "_NET_CURRENT_DESKTOP")
        return found[0] if found else 0

    def work_area(self) -> Rect | None:
        """The work area of the desktop showing now."""
        areas = self.work_areas()
        return areas[min(self.current_desktop(), len(areas) - 1)] if areas else None

    def has_compositor(self, screen: int | None = None) -> bool:
        number = self._x.XDefaultScreen(self._dpy) if screen is None else screen
        return bool(self._x.XGetSelectionOwner(self._dpy, self.atom(f"_NET_WM_CM_S{number}")))

    def window_manager(self) -> str:
        """The window manager's name, or "" when none says."""
        found = self.get_longs(self.root, "_NET_SUPPORTING_WM_CHECK", XA_WINDOW)
        return self.get_text(found[0], "_NET_WM_NAME") if found else ""

    # ---- pointer and keys

    def pointer(self) -> tuple[int, int, int]:
        """(x, y, button and modifier mask) on the root window."""
        root, child, rx, ry, wx, wy, mask = c_ulong(), c_ulong(), c_int(), c_int(), c_int(), c_int(), c_uint()
        self._x.XQueryPointer(self._dpy, self.root, byref(root), byref(child), byref(rx), byref(ry),
                              byref(wx), byref(wy), byref(mask))
        return rx.value, ry.value, mask.value

    def keysym(self, name: str) -> int:
        return self._x.XStringToKeysym(name.encode())

    def keycode(self, keysym: int) -> int:
        return self._x.XKeysymToKeycode(self._dpy, keysym)

    def grab_key(self, keycode: int, modifiers: int) -> bool:
        """Grabs the key on the root window with NumLock and CapsLock on or off. False when another
        program holds it (nothing stays grabbed then) or the key does not exist."""
        if not keycode:
            return False
        done: list[int] = []
        for extra in _LOCK_VARIANTS:
            error = self._trap(lambda e=extra: self._x.XGrabKey(self._dpy, keycode, modifiers | e, self.root, 0, 1, 1))
            if error:
                for e in done:
                    self._x.XUngrabKey(self._dpy, keycode, modifiers | e, self.root)
                self.sync()
                return False
            done.append(extra)
        return True

    def ungrab_key(self, keycode: int, modifiers: int) -> None:
        for extra in _LOCK_VARIANTS:
            self._x.XUngrabKey(self._dpy, keycode, modifiers | extra, self.root)
        self.sync()

    def select_raw_motion(self) -> bool:
        """Raw pointer motion through XInput2. False when the server or libXi lacks version 2."""
        if self._xi is None:
            return False
        opcode, first_event, first_error = c_int(), c_int(), c_int()
        if not self._x.XQueryExtension(self._dpy, b"XInputExtension", byref(opcode), byref(first_event),
                                       byref(first_error)):
            return False
        major, minor = c_int(2), c_int(0)
        if self._xi.XIQueryVersion(self._dpy, byref(major), byref(minor)) != 0 or major.value < 2:
            return False
        bits = (c_ubyte * 4)()
        bits[XI_RAW_MOTION >> 3] |= 1 << (XI_RAW_MOTION & 7)
        mask = XIEventMask(XI_ALL_MASTER_DEVICES, 4, ctypes.cast(bits, POINTER(c_ubyte)))
        if self._trap(lambda: self._xi.XISelectEvents(self._dpy, self.root, byref(mask), 1)):
            return False
        self._xi_opcode = opcode.value
        return True
