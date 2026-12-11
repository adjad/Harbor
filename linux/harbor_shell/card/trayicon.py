"""The status icon's pixels: Harbor's white orb with a corner badge and a download ring.

The orb has a thin dark outline so it reads on dark and light panels at 16 pixels. Hosts want
ARGB32 with the bytes in network order (alpha, red, green, blue) and colours not premultiplied;
cairo gives premultiplied words in the machine's own order, so `to_network_argb` converts.
"""
from __future__ import annotations

import math
import sys

from .status import Status

SIZES = (16, 22, 24, 32, 48, 64, 96)
DIM_ALPHA = 0.35     # the low half of the working pulse
STILL_ALPHA = 0.55   # the one picture under reduced motion

_AMBER = (0.94, 0.71, 0.35)
_GREEN = (0.37, 0.83, 0.55)
_RED = (0.90, 0.28, 0.30)
_INK = (0.08, 0.08, 0.08)


def to_network_argb(data: bytes, *, byteorder: str = sys.byteorder) -> bytes:
    """Cairo ARGB32 (premultiplied, machine order) to straight ARGB, most significant byte first."""
    out = bytearray(len(data))
    little = byteorder == "little"
    for i in range(0, len(data) - 3, 4):
        if little:
            b, g, r, a = data[i], data[i + 1], data[i + 2], data[i + 3]
        else:
            a, r, g, b = data[i], data[i + 1], data[i + 2], data[i + 3]
        if a == 0:
            r = g = b = 0
        elif a != 255:
            r, g, b = (min(255, (c * 255 + a // 2) // a) for c in (r, g, b))
        out[i:i + 4] = bytes((a, r, g, b))
    return bytes(out)


def draw(status: Status, size: int, alpha: float = 1.0) -> bytes:
    """One square icon as network-order ARGB32 bytes."""
    import cairo

    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    cr = cairo.Context(surface)
    mid = size / 2
    line = max(1.0, size / 16)

    radius = 0.34 * size
    cr.set_source_rgba(0, 0, 0, 0.6 * alpha)
    cr.arc(mid, mid, radius + line / 2, 0, 2 * math.pi)
    cr.set_line_width(line)
    cr.stroke()
    glow = cairo.RadialGradient(mid, mid, 0, mid, mid, radius)
    glow.add_color_stop_rgba(0, 1, 1, 1, alpha)
    glow.add_color_stop_rgba(0.7, 0.97, 0.97, 0.97, alpha)
    glow.add_color_stop_rgba(1, 0.80, 0.80, 0.80, alpha)
    cr.set_source(glow)
    cr.arc(mid, mid, radius, 0, 2 * math.pi)
    cr.fill()

    if status.download is not None:
        _ring(cr, mid, size, line, min(1.0, max(0.0, status.download)))
    _badge(cr, status, size, line)

    surface.flush()
    return to_network_argb(bytes(surface.get_data()))


def _ring(cr, mid: float, size: int, line: float, fraction: float) -> None:
    ring = 0.42 * size
    width = max(1.4, size / 16)
    start = -math.pi / 2
    cr.set_line_width(width)
    cr.set_source_rgba(1, 1, 1, 0.25)
    cr.arc(mid, mid, ring, 0, 2 * math.pi)
    cr.stroke()
    if fraction <= 0:
        return
    end = start + fraction * 2 * math.pi
    cr.set_line_width(width + 2 * (line / 2 + 0.5))
    cr.set_source_rgba(0, 0, 0, 0.6)
    cr.arc(mid, mid, ring, start, end)
    cr.stroke()
    cr.set_line_width(width)
    cr.set_source_rgba(1, 1, 1, 1)
    cr.arc(mid, mid, ring, start, end)
    cr.stroke()


def _badge(cr, status: Status, size: int, line: float) -> None:
    kind = status.kind
    text = {"due": _count_text(status.due, size), "setup": "!"}.get(kind, "")
    colour = {"due": _AMBER, "setup": _AMBER, "ready": _GREEN, "recording": _RED}.get(kind)
    if colour is None:
        return
    cx, cy = 0.72 * size, 0.28 * size
    radius = (0.25 if text else 0.19) * size
    cr.set_source_rgba(0, 0, 0, 0.7)
    cr.arc(cx, cy, radius + line / 2, 0, 2 * math.pi)
    cr.set_line_width(line)
    cr.stroke()
    cr.set_source_rgb(*colour)
    cr.arc(cx, cy, radius, 0, 2 * math.pi)
    cr.fill()
    if text:
        import cairo

        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(radius * (1.0 if len(text) > 1 else 1.4))
        x_bearing, y_bearing, width, height, _dx, _dy = cr.text_extents(text)
        cr.set_source_rgb(*_INK)
        cr.move_to(cx - (x_bearing + width / 2), cy - (y_bearing + height / 2))
        cr.show_text(text)


def _count_text(count: int, size: int) -> str:
    if count < 10:
        return str(count)
    return "9+" if size >= 32 else "9"


def pixmaps(status: Status, dim: bool | float = False) -> list[tuple[int, int, bytes]]:
    """The icon at every size. `dim` is the low half of the pulse, or an alpha to hold still at."""
    alpha = 1.0 if dim is False else DIM_ALPHA if dim is True else float(dim)
    return [(s, s, draw(status, s, alpha)) for s in SIZES]
