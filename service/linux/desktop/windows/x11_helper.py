"""Reads and moves windows on any EWMH window manager, and takes a picture of one.

Harbor runs this as a child process: python -I x11_helper.py <command> ...
It is a process of its own because Xlib's default error handler ends the whole process, and
a window that closes at the wrong moment must not end Harbor. It uses ctypes with libX11 and
the standard library only, imports nothing from the service, and prints one JSON document:
the answer, or {"error": "<a whole sentence>"} with exit code 1.

  windows                  the open windows, most recently used first
  act <id> <action>        close, minimize, zoom, fullscreen, exit_fullscreen, left, right, focus
  grab <id|root> <out.png> a picture of one window or the whole screen
"""
from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
import time
import zlib

ACTIONS = ("close", "minimize", "zoom", "fullscreen", "exit_fullscreen", "left", "right", "focus")
MAX_PIXELS = 64_000_000
_LONG = ctypes.sizeof(ctypes.c_long)
_CLIENT_MESSAGE = 33
_REDIRECT_MASK = (1 << 20) | (1 << 19)      # SubstructureRedirect | SubstructureNotify
_SOURCE_PAGER = 2                          # tells the window manager a person-driven tool asked
_STATIC_GRAVITY = 10                       # x and y then name the client area's top left


class Failure(Exception):
    """Something that stops this command; the message is a whole sentence for the person."""


# -- pure parts: no X server needed ---------------------------------------------------

def decode_longs(raw: bytes, size: int = _LONG) -> list[int]:
    """Format-32 property data arrives as C longs (8 bytes each on 64-bit); values are 32-bit."""
    return [int.from_bytes(raw[i:i + size], sys.byteorder) & 0xFFFFFFFF
            for i in range(0, len(raw) - size + 1, size)]


def decode_strings(raw: bytes) -> list[str]:
    """A property of NUL-separated strings, such as WM_CLASS."""
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def decode_text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace")


def pick_work_area(values: list[int], desktop: int, fallback: tuple[int, int, int, int]):
    """_NET_WORKAREA holds x, y, width, height for each desktop in turn."""
    at = desktop * 4
    return tuple(values[at:at + 4]) if 0 <= desktop and len(values) >= at + 4 else fallback


def monitor_area(area, monitors, window) -> tuple[int, int, int, int]:
    """The part of the work area on the monitor holding the window's middle: the work area
    covers every monitor together, and half of that is not half of a screen."""
    mid_x, mid_y = window[0] + window[2] // 2, window[1] + window[3] // 2
    for x, y, w, h in monitors:
        if x <= mid_x < x + w and y <= mid_y < y + h:
            left, top = max(x, area[0]), max(y, area[1])
            right, bottom = min(x + w, area[0] + area[2]), min(y + h, area[1] + area[3])
            if right > left and bottom > top:
                return left, top, right - left, bottom - top
    return tuple(area)


def tile_box(area, frame, side: str) -> tuple[int, int, int, int]:
    """The client rectangle that makes the window's frame fill the left or right half of
    `area`; `frame` is (left, right, top, bottom) as _NET_FRAME_EXTENTS gives it."""
    x, y, w, h = area
    left, right, top, bottom = frame
    half = w // 2
    box_x = x if side == "left" else x + w - half
    return (box_x + left, y + top, max(1, half - left - right), max(1, h - top - bottom))


def rgb_rows(data: bytes, width: int, height: int, stride: int, bits: int,
             masks: tuple[int, int, int], msb_first: bool):
    """Rows of R, G, B bytes from ZPixmap data whose channels each fill a whole byte, which
    is every ordinary 24- or 32-bit TrueColor screen."""
    if bits not in (24, 32):
        raise Failure("This screen's colour format is one Harbor can't take a picture of.")
    unit = bits // 8
    places = []
    for mask in masks:
        if mask not in (0xFF << s for s in range(0, bits, 8)):
            raise Failure("This screen's colour format is one Harbor can't take a picture of.")
        shift = (mask.bit_length() - 1) // 8
        places.append(unit - 1 - shift if msb_first else shift)
    red, green, blue = places
    for y in range(height):
        row = data[y * stride:y * stride + width * unit]
        out = bytearray(width * 3)
        out[0::3], out[1::3], out[2::3] = row[red::unit], row[green::unit], row[blue::unit]
        yield bytes(out)


def png_encode(width: int, height: int, rows) -> bytes:
    """A PNG of `height` rows of `width` RGB pixels."""
    def chunk(tag: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + tag + body
                + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF))
    packer = zlib.compressobj(3)
    packed = []
    for row in rows:
        if len(row) != width * 3:
            raise ValueError("a row is the wrong length")
        packed.append(packer.compress(b"\0" + row))
    packed.append(packer.flush())
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", b"".join(packed)) + chunk(b"IEND", b""))


# -- Xlib ------------------------------------------------------------------------------

class XErrorEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("display", ctypes.c_void_p),
                ("resourceid", ctypes.c_ulong), ("serial", ctypes.c_ulong),
                ("error_code", ctypes.c_ubyte), ("request_code", ctypes.c_ubyte),
                ("minor_code", ctypes.c_ubyte)]


class XClientMessageEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", ctypes.c_ulong),
                ("message_type", ctypes.c_ulong), ("format", ctypes.c_int),
                ("data", ctypes.c_long * 5)]


class XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("xclient", XClientMessageEvent),
                ("pad", ctypes.c_long * 24)]


class XImage(ctypes.Structure):
    # Only the part this file reads; Xlib allocates the whole thing.
    _fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int),
                ("format", ctypes.c_int), ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int),
                ("bitmap_unit", ctypes.c_int), ("bitmap_bit_order", ctypes.c_int),
                ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int),
                ("bytes_per_line", ctypes.c_int), ("bits_per_pixel", ctypes.c_int),
                ("red_mask", ctypes.c_ulong), ("green_mask", ctypes.c_ulong),
                ("blue_mask", ctypes.c_ulong)]


class XineramaScreenInfo(ctypes.Structure):
    _fields_ = [("screen_number", ctypes.c_int), ("x", ctypes.c_short), ("y", ctypes.c_short),
                ("width", ctypes.c_short), ("height", ctypes.c_short)]


_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(XErrorEvent))


def _declare(lib) -> None:
    """Every function's argument and result types: left alone, ctypes passes 64-bit pointers
    and window ids as 32-bit ints and cuts them off."""
    c = ctypes
    u, i, p, ul = c.c_ulong, c.c_int, c.c_void_p, c.c_ulong
    table = {
        "XOpenDisplay": (p, [c.c_char_p]),
        "XCloseDisplay": (i, [p]),
        "XDefaultRootWindow": (u, [p]),
        "XDefaultScreen": (i, [p]),
        "XInternAtom": (u, [p, c.c_char_p, i]),
        "XGetWindowProperty": (i, [p, u, u, c.c_long, c.c_long, i, u, c.POINTER(u),
                                   c.POINTER(i), c.POINTER(ul), c.POINTER(ul),
                                   c.POINTER(c.POINTER(c.c_ubyte))]),
        "XFree": (i, [p]),
        "XSendEvent": (i, [p, u, i, c.c_long, c.POINTER(XEvent)]),
        "XFlush": (i, [p]),
        "XSync": (i, [p, i]),
        "XIconifyWindow": (i, [p, u, i]),
        "XGetGeometry": (i, [p, u, c.POINTER(u), c.POINTER(i), c.POINTER(i), c.POINTER(c.c_uint),
                             c.POINTER(c.c_uint), c.POINTER(c.c_uint), c.POINTER(c.c_uint)]),
        "XTranslateCoordinates": (i, [p, u, u, i, i, c.POINTER(i), c.POINTER(i), c.POINTER(u)]),
        "XGetImage": (c.POINTER(XImage), [p, u, i, i, c.c_uint, c.c_uint, u, i]),
        "XDestroyImage": (i, [c.POINTER(XImage)]),
        "XSetErrorHandler": (p, [_HANDLER]),
    }
    for name, (result, arguments) in table.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments


class Display:
    def __init__(self):
        try:
            self.lib = ctypes.CDLL("libX11.so.6")
        except OSError:
            raise Failure("Harbor needs the X11 library (libX11) to work with windows on X11.") from None
        _declare(self.lib)
        self.errors: list[int] = []
        self._handler = _HANDLER(self._on_error)       # kept: Xlib holds only a bare pointer
        self.lib.XSetErrorHandler(self._handler)
        self.dpy = self.lib.XOpenDisplay(None)
        if not self.dpy:
            raise Failure("Harbor can't open the X display this session uses.")
        self.root = self.lib.XDefaultRootWindow(self.dpy)
        self._atoms: dict[str, int] = {}

    def _on_error(self, _display, event) -> int:
        self.errors.append(event.contents.error_code)
        return 0

    def close(self) -> None:
        self.lib.XCloseDisplay(self.dpy)

    def settle(self) -> bool:
        """Wait for the server; True when none of what was sent so far was refused."""
        self.lib.XSync(self.dpy, 0)
        failed = bool(self.errors)
        self.errors.clear()
        return not failed

    def atom(self, name: str) -> int:
        if name not in self._atoms:
            self._atoms[name] = self.lib.XInternAtom(self.dpy, name.encode(), 0)
        return self._atoms[name]

    def prop(self, window: int, name: str) -> tuple[int, bytes] | None:
        """(format, raw bytes) of a property, or None when it isn't set or the window is gone."""
        actual, fmt = ctypes.c_ulong(), ctypes.c_int()
        count, after = ctypes.c_ulong(), ctypes.c_ulong()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        self.lib.XGetWindowProperty(self.dpy, window, self.atom(name), 0, 1 << 20, 0, 0,
                                    ctypes.byref(actual), ctypes.byref(fmt), ctypes.byref(count),
                                    ctypes.byref(after), ctypes.byref(data))
        ok = self.settle()
        try:
            if not ok or not data or actual.value == 0:
                return None
            unit = {8: 1, 16: 2, 32: _LONG}.get(fmt.value)
            if unit is None:
                return None
            return fmt.value, ctypes.string_at(data, count.value * unit)
        finally:
            if data:
                self.lib.XFree(ctypes.cast(data, ctypes.c_void_p))

    def longs(self, window: int, name: str) -> list[int] | None:
        found = self.prop(window, name)
        return decode_longs(found[1]) if found and found[0] == 32 else None

    def text(self, window: int, *names: str) -> str:
        for name in names:
            found = self.prop(window, name)
            if found and found[0] == 8:
                return decode_text(found[1])
        return ""

    def geometry(self, window: int):
        """(x, y, width, height) with x and y on the whole screen, or None if it is gone."""
        c = ctypes
        root, x, y, w, h, border, depth = c.c_ulong(), c.c_int(), c.c_int(), c.c_uint(), \
            c.c_uint(), c.c_uint(), c.c_uint()
        self.lib.XGetGeometry(self.dpy, window, c.byref(root), c.byref(x), c.byref(y), c.byref(w),
                              c.byref(h), c.byref(border), c.byref(depth))
        if not self.settle():
            return None
        sx, sy, child = c.c_int(), c.c_int(), c.c_ulong()
        self.lib.XTranslateCoordinates(self.dpy, window, self.root, 0, 0, c.byref(sx),
                                       c.byref(sy), c.byref(child))
        if not self.settle():
            return None
        return sx.value, sy.value, w.value, h.value

    def monitors(self) -> list[tuple[int, int, int, int]]:
        """Each monitor's rectangle; none when the Xinerama library or extension is missing."""
        try:
            lib = ctypes.CDLL("libXinerama.so.1")
        except OSError:
            return []
        lib.XineramaQueryScreens.restype = ctypes.POINTER(XineramaScreenInfo)
        lib.XineramaQueryScreens.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        count = ctypes.c_int()
        found = lib.XineramaQueryScreens(self.dpy, ctypes.byref(count))
        if not found:
            return []
        try:
            return [(m.x, m.y, m.width, m.height) for m in found[:count.value]]
        finally:
            self.lib.XFree(ctypes.cast(found, ctypes.c_void_p))

    def message(self, window: int, name: str, data: list[int]) -> None:
        """A client message to the root window, which is how EWMH asks a window manager."""
        event = XEvent()
        event.xclient.type = _CLIENT_MESSAGE
        event.xclient.window = window
        event.xclient.message_type = self.atom(name)
        event.xclient.format = 32
        for n, value in enumerate(data + [0] * (5 - len(data))):
            event.xclient.data[n] = value
        self.lib.XSendEvent(self.dpy, self.root, 0, _REDIRECT_MASK, ctypes.byref(event))
        self.lib.XFlush(self.dpy)
        if not self.settle():
            raise Failure("That window has closed.")


def _clients(x: Display) -> list[int]:
    if x.prop(x.root, "_NET_SUPPORTING_WM_CHECK") is None:
        raise Failure("This desktop's window manager does not follow the standard way of "
                      "listing windows, so Harbor can't see or move them.")
    found = x.longs(x.root, "_NET_CLIENT_LIST") or []
    return found


def list_windows(x: Display) -> dict:
    clients = _clients(x)
    ordered = x.longs(x.root, "_NET_CLIENT_LIST_STACKING") or clients
    ordered = [w for w in reversed(ordered) if w in clients]      # top of the stack first
    active = (x.longs(x.root, "_NET_ACTIVE_WINDOW") or [0])[0]
    desktop = (x.longs(x.root, "_NET_CURRENT_DESKTOP") or [0])[0]
    allowed = {x.atom("_NET_WM_WINDOW_TYPE_NORMAL"), x.atom("_NET_WM_WINDOW_TYPE_DIALOG")}
    hidden, full = x.atom("_NET_WM_STATE_HIDDEN"), x.atom("_NET_WM_STATE_FULLSCREEN")
    out = []
    for window in ordered:
        kinds = x.longs(window, "_NET_WM_WINDOW_TYPE")
        if kinds and not allowed & set(kinds):
            continue
        box = x.geometry(window)
        if box is None:
            continue
        state = set(x.longs(window, "_NET_WM_STATE") or [])
        on = (x.longs(window, "_NET_WM_DESKTOP") or [desktop])[0]
        wm_class = x.prop(window, "WM_CLASS")
        names = decode_strings(wm_class[1]) if wm_class else []
        pid = (x.longs(window, "_NET_WM_PID") or [0])[0]
        frame = (x.longs(window, "_NET_FRAME_EXTENTS") or [0, 0, 0, 0])[:4]
        out.append({
            "id": window, "app_id": names[-1] if names else "",
            "title": x.text(window, "_NET_WM_NAME", "WM_NAME"), "pid": pid,
            "focused": window == active, "minimized": hidden in state,
            "visible": hidden not in state and on in (0xFFFFFFFF, desktop),
            "fullscreen": full in state, "x": box[0], "y": box[1], "width": box[2],
            "height": box[3], "frame": frame})
    return {"windows": out}


def act(x: Display, window: int, action: str) -> dict:
    if window not in _clients(x):
        raise Failure("That window has closed.")
    state = "_NET_WM_STATE"
    vert, horz = x.atom("_NET_WM_STATE_MAXIMIZED_VERT"), x.atom("_NET_WM_STATE_MAXIMIZED_HORZ")
    full = x.atom("_NET_WM_STATE_FULLSCREEN")
    if action == "close":
        x.message(window, "_NET_CLOSE_WINDOW", [0, _SOURCE_PAGER])
    elif action == "minimize":
        if not x.lib.XIconifyWindow(x.dpy, window, x.lib.XDefaultScreen(x.dpy)):
            raise Failure("The window manager would not minimize that window.")
        x.lib.XFlush(x.dpy)
    elif action in ("fullscreen", "exit_fullscreen"):
        x.message(window, state, [int(action == "fullscreen"), full, 0, _SOURCE_PAGER])
    elif action == "zoom":
        x.message(window, state, [1, vert, horz, _SOURCE_PAGER])
    elif action == "focus":
        x.message(window, "_NET_ACTIVE_WINDOW", [_SOURCE_PAGER, 0, 0])
    else:
        held = set(x.longs(window, state) or [])
        x.message(window, state, [0, vert, horz, _SOURCE_PAGER])
        x.message(window, state, [0, full, 0, _SOURCE_PAGER])
        if held & {vert, horz, full}:
            time.sleep(0.2)         # let it un-maximize before it is told where to go
        screen = x.geometry(x.root) or (0, 0, 0, 0)
        area = pick_work_area(x.longs(x.root, "_NET_WORKAREA") or [],
                              (x.longs(x.root, "_NET_CURRENT_DESKTOP") or [0])[0], screen)
        area = monitor_area(area, x.monitors(), x.geometry(window) or screen)
        frame = (x.longs(window, "_NET_FRAME_EXTENTS") or [0, 0, 0, 0])[:4]
        left, top, width, height = tile_box(area, frame, action)
        # Flags: gravity, then "x, y, width, height are all given", then who is asking.
        flags = _STATIC_GRAVITY | (0xF << 8) | (_SOURCE_PAGER << 12)
        x.message(window, "_NET_MOVERESIZE_WINDOW", [flags, left, top, width, height])
    x.lib.XFlush(x.dpy)
    if not x.settle():
        raise Failure("That window has closed.")
    return {"ok": True}


def grab(x: Display, target: str, out: str) -> dict:
    if target == "root":
        drawable = x.root
        box = x.geometry(x.root)
    else:
        drawable = int(target)
        if drawable not in _clients(x):
            raise Failure("That window has closed.")
        box = x.geometry(drawable)
    if box is None:
        raise Failure("That window has closed.")
    width, height = box[2], box[3]
    if width < 1 or height < 1 or width * height > MAX_PIXELS:
        raise Failure("That picture would be too large to take.")
    image = x.lib.XGetImage(x.dpy, drawable, 0, 0, width, height, 0xFFFFFFFFFFFFFFFF, 2)
    if not x.settle() or not image:
        raise Failure("The screen would not give Harbor a picture of that. A minimized or "
                      "partly hidden window can't be captured.")
    try:
        found = image.contents
        if found.depth not in (24, 32):
            raise Failure("This screen's colour depth is one Harbor can't take a picture of.")
        data = ctypes.string_at(found.data, found.bytes_per_line * found.height)
        rows = rgb_rows(data, found.width, found.height, found.bytes_per_line,
                        found.bits_per_pixel, (found.red_mask, found.green_mask, found.blue_mask),
                        found.byte_order == 1)
        png = png_encode(found.width, found.height, rows)
    finally:
        x.lib.XDestroyImage(image)
    try:
        # Exclusive: a path that already exists, or a link, is never written through.
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        raise Failure("Harbor could not create the picture file.") from None
    with os.fdopen(fd, "wb") as handle:
        handle.write(png)
    return {"ok": True, "width": found.width, "height": found.height}


# -- command line ----------------------------------------------------------------------

def _whole_number(text: str) -> int:
    if not (text.isascii() and text.isdigit() and len(text) <= 20):
        raise Failure("That is not a window number.")
    return int(text)


def run(argv: list[str]) -> dict:
    command = argv[0] if argv else ""
    if command == "windows" and len(argv) == 1:
        session = lambda x: list_windows(x)       # noqa: E731
    elif command == "act" and len(argv) == 3:
        window = _whole_number(argv[1])
        if argv[2] not in ACTIONS:
            raise Failure("That is not something Harbor can do to a window.")
        session = lambda x: act(x, window, argv[2])     # noqa: E731
    elif command == "grab" and len(argv) == 3:
        target = "root" if argv[1] == "root" else str(_whole_number(argv[1]))
        session = lambda x: grab(x, target, argv[2])    # noqa: E731
    else:
        raise Failure("The X11 helper was asked something it does not know.")
    x = Display()
    try:
        return session(x)
    finally:
        x.close()


def main(argv: list[str]) -> int:
    try:
        answer, code = run(argv), 0
    except Failure as exc:
        answer, code = {"error": str(exc)}, 1
    except Exception:  # noqa: BLE001 - whatever else: still one JSON document, never a traceback
        answer, code = {"error": "Harbor's X11 helper stopped unexpectedly."}, 1
    sys.stdout.write(json.dumps(answer))
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
