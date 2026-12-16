"""Layouts GTK has no widget for: lines that wrap, words beside their controls when there is room
but above them when there isn't (SwiftUI's ViewThatFits), and a scroller that knows its height."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gsk, Graphene, Gtk  # noqa: E402


ANY_WIDTH = 100_000


def _at(child: Gtk.Widget, x: float, y: float, width: int, height: int) -> None:
    child.allocate(int(width), int(height), -1,
                   Gsk.Transform().translate(Graphene.Point().init(x, y)))


def _children(widget: Gtk.Widget) -> list[Gtk.Widget]:
    found, child = [], widget.get_first_child()
    while child is not None:
        if child.should_layout():
            found.append(child)
        child = child.get_next_sibling()
    return found


class _Container(Gtk.Widget):
    """Children are added with `append`, as to a Gtk.Box."""

    def append(self, child: Gtk.Widget) -> None:
        child.set_parent(self)

    def remove(self, child: Gtk.Widget) -> None:
        child.unparent()

    def reorder_child_after(self, child: Gtk.Widget, sibling: Gtk.Widget | None) -> None:
        child.insert_after(self, sibling)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_dispose(self):
        while (child := self.get_first_child()) is not None:
            child.unparent()


FILLS = "pg-fills"          # a child of Wrap with this class takes the room left on its line


class Wrap(_Container):
    """Chips and buttons in lines, each its own width. A wide field fills its line."""

    __gtype_name__ = "HarborPagesWrap"

    def __init__(self, spacing: int = 6, align: str = "start"):
        super().__init__()
        self.spacing, self.align = spacing, align

    def _lines(self, width: int) -> list[tuple[list[tuple[Gtk.Widget, int, int]], int, int]]:
        """Lines of (child, width, height), each with its own width and height."""
        lines, line, used, tall = [], [], 0, 0
        for child in _children(self):
            least, natural, _, _ = child.measure(Gtk.Orientation.HORIZONTAL, -1)
            wide = max(least, min(natural, width))
            if line and used + self.spacing + wide > width:
                lines.append((line, used, tall))
                line, used, tall = [], 0, 0
            high = child.measure(Gtk.Orientation.VERTICAL, wide)[1]
            used += wide + (self.spacing if line else 0)
            tall = max(tall, high)
            line.append((child, wide, high))
        if line:
            lines.append((line, used, tall))
        return [self._filled(*line, width) for line in lines]

    def _filled(self, line, used: int, tall: int, width: int):
        fills = [child for child, _, _ in line if child.has_css_class(FILLS)]
        extra = (width - used) // len(fills) if fills else 0
        if extra <= 0 or width >= ANY_WIDTH:
            return line, used, tall
        wider = [(child, wide + extra, child.measure(Gtk.Orientation.VERTICAL, wide + extra)[1])
                 if child in fills else (child, wide, high) for child, wide, high in line]
        return wider, used + extra * len(fills), max(high for _, _, high in wider)

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            sizes = [child.measure(orientation, -1)[:2] for child in _children(self)]
            if not sizes:
                return 0, 0, -1, -1
            return (max(s[0] for s in sizes),
                    sum(s[1] for s in sizes) + self.spacing * (len(sizes) - 1), -1, -1)
        lines = self._lines(for_size if for_size >= 0 else ANY_WIDTH)
        height = sum(line[2] for line in lines) + self.spacing * max(0, len(lines) - 1)
        return height, height, -1, -1

    def do_size_allocate(self, width, _height, _baseline):
        y = 0
        rtl = self.get_direction() == Gtk.TextDirection.RTL
        for line, used, tall in self._lines(width):
            gap = {"start": 0, "center": (width - used) / 2, "end": width - used}.get(self.align, 0)
            x = max(0, gap)
            for child, wide, high in line:
                _at(child, width - x - wide if rtl else x, y + (tall - high) / 2, wide, high)
                x += wide + self.spacing
            y += tall + self.spacing


class Beside(_Container):
    """Words, then controls: on one line while the words keep `least` pixels, else stacked."""

    __gtype_name__ = "HarborPagesBeside"

    def __init__(self, words: Gtk.Widget, controls: Gtk.Widget, *, least: int = 210, gap: int = 12,
                 always_under: bool = False):
        super().__init__(hexpand=True)
        self.words, self.controls = words, controls
        self.least, self.gap, self.always_under = least, gap, always_under
        words.set_parent(self)
        controls.set_parent(self)

    def _beside(self, width: int) -> int | None:
        """The controls' width when they fit beside the words, else None."""
        if self.always_under:
            return None
        natural = self.controls.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        return natural if width - natural - self.gap >= self.least else None

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            words, controls = (w.measure(orientation, -1) for w in (self.words, self.controls))
            return max(words[0], controls[0]), max(words[1], self.least) + self.gap + controls[1], -1, -1
        width = for_size if for_size >= 0 else ANY_WIDTH
        side = self._beside(width)
        if side is None:
            height = (self.words.measure(orientation, width)[1] + 8
                      + self.controls.measure(orientation, width)[1])
        else:
            height = max(self.words.measure(orientation, width - side - self.gap)[1],
                         self.controls.measure(orientation, side)[1])
        return height, height, -1, -1

    def do_size_allocate(self, width, height, _baseline):
        side = self._beside(width)
        vertical = Gtk.Orientation.VERTICAL
        if side is None:
            tall = self.words.measure(vertical, width)[1]
            _at(self.words, 0, 0, width, tall)
            _at(self.controls, 0, tall + 8, width, max(0, height - tall - 8))
            return
        room = width - side - self.gap
        tall = self.words.measure(vertical, room)[1]
        controls = self.controls.measure(vertical, side)[1]
        rtl = self.get_direction() == Gtk.TextDirection.RTL
        _at(self.words, side + self.gap if rtl else 0, (height - tall) / 2, room, tall)
        _at(self.controls, 0 if rtl else width - side, (height - controls) / 2, side, controls)


class Body(_Container):
    """A scroller that asks for exactly the height its content has at the width it gets. A plain
    one measures the content without that width, so text that wraps makes it too short or tall."""

    __gtype_name__ = "HarborPagesBody"

    def __init__(self, scroller: Gtk.ScrolledWindow, content: Gtk.Widget):
        super().__init__(hexpand=True, vexpand=True)
        self.scroller, self.content = scroller, content
        scroller.set_parent(self)

    def do_measure(self, orientation, for_size):
        least, natural, _, _ = self.scroller.measure(orientation, for_size)
        if orientation == Gtk.Orientation.VERTICAL and for_size >= 0:
            natural = max(least, self.content.measure(orientation, for_size)[1])
        return least, natural, -1, -1

    def do_size_allocate(self, width, height, _baseline):
        _at(self.scroller, 0, 0, width, height)
