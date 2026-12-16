"""Drawing and input regions that work whether or not PyGObject can hand cairo objects to GTK.

PyGObject converts `cairo.Context` and `cairo.Region` through its own cairo module (`gi._gi_cairo`;
python3-gi-cairo on Debian and Ubuntu, python3-gobject with pycairo elsewhere). Where that is missing,
or refuses as it did on Ubuntu 26.04 with PyGObject 3.56, `Gtk.Snapshot.append_cairo` raises TypeError
("Couldn't find foreign struct converter for 'cairo.Context'") and `cairo.Region` cannot be passed to
`Gdk.Surface.set_input_region` (KeyError "could not find foreign type Region"), on every frame.

So it is asked once. Without the bridge, icons are drawn with GTK's own paths (`Pen`), and the input
region is left as it is, so the whole window takes presses (`input_rect`). Either way nothing raises
per frame.
"""
from __future__ import annotations

import math
import os
import sys
from typing import Any, Callable

_bridge: bool | None = None


def bridge() -> bool:
    """True while cairo objects can pass between GTK and pycairo."""
    global _bridge
    if _bridge is None and os.environ.get("HARBOR_DRAW_WITHOUT_CAIRO") == "1":
        _bridge = False         # the pictures job draws the gallery this way too
    if _bridge is None:
        try:
            import gi

            gi.require_foreign("cairo")
            import cairo  # noqa: F401
            _bridge = True
        except Exception:  # noqa: BLE001 - ImportError, or a PyGObject without the cairo module
            _bridge = False
    return _bridge


def refused(error: BaseException) -> None:
    """A hand-over raised although the bridge seemed there: said once, never tried again."""
    global _bridge
    if _bridge is not False:
        print(f"Harbor draws without pycairo from here on: {error}", file=sys.stderr, flush=True)
    _bridge = False


# ---- input regions

_said_region = False


def input_rect(surface: Any, x: int, y: int, width: int, height: int) -> bool:
    """Presses inside the rectangle go to the surface, the rest to what is under it. Without the bridge
    there is no safe way to pass a region, so it is said once and the whole window takes presses."""
    global _said_region
    if bridge():
        import cairo

        try:
            surface.set_input_region(cairo.Region(cairo.RectangleInt(x, y, width, height)))
            return True
        except (KeyError, TypeError) as error:
            refused(error)
    if not _said_region:
        _said_region = True
        print("Harbor's window takes presses beside the card too: install python3-gi-cairo "
              "(Fedora: python3-gobject with pycairo) to let them through.", file=sys.stderr, flush=True)
    return False


# ---- drawing without cairo

BUTT, ROUND, SQUARE = 0, 1, 2       # cairo's line caps; its joins are MITER, ROUND, BEVEL in the same order
DEST_OUT = 9


class Pen:
    """The part of a cairo context that `icons.draw` uses, recorded as filled and stroked paths.

    `ops` are (kind, points, colour, width, cap, join, cut): `points` a list of ("move" | "line" | "cubic" |
    "close", coordinates) in device units; `cut` when it is drawn with DEST_OUT, which cuts it out of
    everything drawn before. `emit` puts them on a Gtk.Snapshot."""

    def __init__(self) -> None:
        self.ops: list[tuple] = []
        self._state = {"scale": 1.0, "dx": 0.0, "dy": 0.0, "colour": (0.0, 0.0, 0.0, 1.0), "width": 2.0,
                       "cap": BUTT, "join": 0, "cut": False}
        self._saved: list[dict] = []
        self.new_path()

    # transforms: only translate and a uniform scale are used

    def save(self) -> None:
        self._saved.append(dict(self._state))

    def restore(self) -> None:
        self._state = self._saved.pop()

    def translate(self, x: float, y: float) -> None:
        s = self._state
        s["dx"], s["dy"] = s["dx"] + s["scale"] * x, s["dy"] + s["scale"] * y

    def scale(self, x: float, y: float | None = None) -> None:
        if y is not None and y != x:
            raise ValueError("Pen draws with a uniform scale only")
        self._state["scale"] *= x

    def _device(self, x: float, y: float) -> tuple[float, float]:
        s = self._state
        return s["dx"] + s["scale"] * x, s["dy"] + s["scale"] * y

    # state

    def set_source_rgba(self, r: float, g: float, b: float, a: float = 1.0) -> None:
        self._state["colour"] = (r, g, b, a)

    def set_line_width(self, width: float) -> None:
        self._state["width"] = width

    def set_line_cap(self, cap: int) -> None:
        self._state["cap"] = int(cap)

    def set_line_join(self, join: int) -> None:
        self._state["join"] = int(join)

    def set_operator(self, operator: int) -> None:
        self._state["cut"] = int(operator) == DEST_OUT

    # paths, in user units for the current point as cairo keeps it

    def new_path(self) -> None:
        self._points: list[tuple[str, tuple[float, ...]]] = []
        self._current: tuple[float, float] | None = None
        self._start: tuple[float, float] | None = None

    def has_current_point(self) -> bool:
        return self._current is not None

    def get_current_point(self) -> tuple[float, float]:
        return self._current or (0.0, 0.0)

    def move_to(self, x: float, y: float) -> None:
        self._points.append(("move", self._device(x, y)))
        self._current = self._start = (x, y)

    def line_to(self, x: float, y: float) -> None:
        if self._current is None:
            self.move_to(x, y)
            return
        self._points.append(("line", self._device(x, y)))
        self._current = (x, y)

    def curve_to(self, x1: float, y1: float, x2: float, y2: float, x3: float, y3: float) -> None:
        if self._current is None:
            self.move_to(x1, y1)
        self._points.append(("cubic", (*self._device(x1, y1), *self._device(x2, y2), *self._device(x3, y3))))
        self._current = (x3, y3)

    def arc(self, xc: float, yc: float, radius: float, start: float, end: float) -> None:
        """As cairo: a line from the current point to the start, then the arc counter-clockwise in
        cairo's sense (angles growing), split into quarter turns of cubic curves."""
        while end < start:
            end += 2 * math.pi
        first = (xc + radius * math.cos(start), yc + radius * math.sin(start))
        (self.line_to if self._current is not None else self.move_to)(*first)
        turns = max(1, math.ceil((end - start) / (math.pi / 2) - 1e-9))
        step = (end - start) / turns
        h = 4 / 3 * math.tan(step / 4)
        a = start
        for _ in range(turns):
            b = a + step
            ca, sa, cb, sb = math.cos(a), math.sin(a), math.cos(b), math.sin(b)
            self.curve_to(xc + radius * (ca - h * sa), yc + radius * (sa + h * ca),
                          xc + radius * (cb + h * sb), yc + radius * (sb - h * cb),
                          xc + radius * cb, yc + radius * sb)
            a = b

    def close_path(self) -> None:
        if self._current is not None:
            self._points.append(("close", ()))
            self._current = self._start

    def fill(self) -> None:
        self._take("fill")

    def stroke(self) -> None:
        self._take("stroke")

    def _take(self, kind: str) -> None:
        s = self._state
        if self._points:
            self.ops.append((kind, self._points, s["colour"], s["width"] * s["scale"], s["cap"], s["join"], s["cut"]))
        self.new_path()

    # onto GTK

    def emit(self, snapshot: Any) -> None:
        from gi.repository import Gdk, Gsk

        def path(points):
            builder = Gsk.PathBuilder.new()
            for verb, v in points:
                {"move": builder.move_to, "line": builder.line_to, "cubic": builder.cubic_to,
                 "close": builder.close}[verb](*v)
            return builder.to_path()

        def put(op) -> None:
            kind, points, colour, width, cap, join, _cut = op
            rgba = Gdk.RGBA()
            rgba.red, rgba.green, rgba.blue, rgba.alpha = colour
            if kind == "fill":
                snapshot.append_fill(path(points), Gsk.FillRule.WINDING, rgba)
            else:
                stroke = Gsk.Stroke.new(width)
                stroke.set_line_cap(Gsk.LineCap(cap))
                stroke.set_line_join(Gsk.LineJoin(join))
                snapshot.append_stroke(path(points), stroke, rgba)

        cuts = [op for op in self.ops if op[6]]
        if cuts:
            snapshot.push_mask(Gsk.MaskMode.INVERTED_ALPHA)
            for op in cuts:
                put((*op[:2], (0.0, 0.0, 0.0, 1.0), *op[3:]))
            snapshot.pop()
        for op in self.ops:
            if not op[6]:
                put(op)
        if cuts:
            snapshot.pop()


def glow_rings(pen: Pen, side: float, stops, rings: int = 16) -> None:
    """A radial gradient from the middle out, as rings each in the gradient's colour at its middle."""
    radius = side / 2
    width = radius / rings
    for k in range(rings):
        t = (k + 0.5) / rings
        for (a, ca), (b, cb) in zip(stops, stops[1:]):
            if a <= t <= b:
                f = (t - a) / (b - a) if b > a else 0.0
                pen.set_source_rgba(*(x + (y - x) * f for x, y in zip(ca, cb)))
                break
        pen.set_line_width(width * 1.05)        # a hair over, so no seam shows between rings
        pen.arc(radius, radius, t * radius, 0, 2 * math.pi)
        pen.close_path()
        pen.stroke()


def draw_icon(snapshot: Any, width: float, height: float, draw: Callable[[Any], None]) -> None:
    """`draw(cr)` on a cairo context where the bridge works, else on a `Pen`; never raises for the bridge."""
    if bridge():
        from gi.repository import Graphene

        try:
            cr = snapshot.append_cairo(Graphene.Rect().init(0, 0, width, height))
        except (KeyError, TypeError) as error:
            refused(error)
        else:
            draw(cr)
            return
    pen = Pen()
    draw(pen)
    pen.emit(snapshot)
