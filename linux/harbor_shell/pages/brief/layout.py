"""Three layouts of the Brief's own: a row whose title keeps its room longest, two equal columns, and buttons that wrap."""
from __future__ import annotations

from gi.repository import Gtk

from ...kit import theme, widgets as w
from .present import row_widths, wrap_lines


class _RowLayout(Gtk.LayoutManager):
    __gtype_name__ = "HarborBriefRowLayout"

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self, widget, orientation, _for_size):
        sizes = [part.measure(orientation, -1) for part in widget.parts if part is not None]
        if orientation == Gtk.Orientation.HORIZONTAL:
            return 0, sum(s[1] for s in sizes) + widget.spacing * (len(sizes) - 1), -1, -1
        tall = max(s[1] for s in sizes)
        return tall, tall, -1, -1

    def do_allocate(self, widget, width, height, _baseline):
        natural = [None if p is None else p.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for p in widget.parts]
        scale = theme.current().scale
        widths = row_widths(width, widget.spacing, natural[0], natural[1], natural[2],
                            round(widget.title_min * scale), round(48 * scale))
        x, right_to_left = 0, widget.get_direction() == Gtk.TextDirection.RTL
        for part, wide in zip(widget.parts, widths):
            if part is None:
                continue
            part.set_child_visible(wide > 0)
            if wide <= 0:
                continue
            # A label refuses less than its own minimum; the row is clipped instead.
            wide = max(wide, part.measure(Gtk.Orientation.HORIZONTAL, -1)[0])
            at = width - x - wide if right_to_left else x
            part.size_allocate(_rect(at, wide, height), -1)
            x += wide + widget.spacing


def _rect(x: int, width: int, height: int, y: int = 0):
    from gi.repository import Gdk

    rect = Gdk.Rectangle()
    rect.x, rect.y, rect.width, rect.height = x, y, width, height
    return rect


class RowLine(Gtk.Box):
    """`title`, then `fixed` and `extra` when there are any, all on one line."""

    __gtype_name__ = "HarborBriefRowLine"

    def __init__(self, title: Gtk.Label, fixed: Gtk.Label | None = None, extra: Gtk.Label | None = None, *,
                 spacing: int = 7, title_min: int = 150):
        super().__init__(hexpand=True, valign=Gtk.Align.CENTER, overflow=Gtk.Overflow.HIDDEN)
        self.parts, self.spacing, self.title_min = (title, fixed, extra), spacing, title_min
        self.set_layout_manager(_RowLayout())
        for part in self.parts:
            if part is not None:
                self.append(part)


class _ColumnsLayout(Gtk.LayoutManager):
    __gtype_name__ = "HarborBriefColumnsLayout"

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, widget, orientation, for_size):
        sides = (widget.left, widget.right)
        if orientation == Gtk.Orientation.HORIZONTAL:
            sizes = [s.measure(orientation, -1) for s in sides]
            return (2 * max(s[0] for s in sizes) + widget.gap, 2 * max(s[1] for s in sizes) + widget.gap, -1, -1)
        each = -1 if for_size < 0 else max(0, (for_size - widget.gap) // 2)
        sizes = [s.measure(orientation, max(each, s.measure(Gtk.Orientation.HORIZONTAL, -1)[0]) if each >= 0 else -1)
                 for s in sides]
        return max(s[0] for s in sizes), max(s[1] for s in sizes), -1, -1

    def do_allocate(self, widget, width, height, _baseline):
        each = max(0, (width - widget.gap) // 2)
        first, second = ((widget.right, widget.left) if widget.get_direction() == Gtk.TextDirection.RTL
                         else (widget.left, widget.right))
        first.size_allocate(_rect(0, each, height), -1)
        second.size_allocate(_rect(width - each, each, height), -1)
        widget.line.size_allocate(_rect((width - 1) // 2, 1, height), -1)


class Columns(Gtk.Box):
    """Two columns of one width with a hairline between them, as tall as the taller one."""

    __gtype_name__ = "HarborBriefColumns"

    def __init__(self, left: Gtk.Widget, right: Gtk.Widget, gap: int):
        super().__init__(hexpand=True)
        self.left, self.right, self.gap, self.line = left, right, gap, w.divider(vertical=True)
        self.set_layout_manager(_ColumnsLayout())
        for child in (left, self.line, right):
            self.append(child)


class _WrapLayout(Gtk.LayoutManager):
    __gtype_name__ = "HarborBriefWrapLayout"

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    @staticmethod
    def sizes(widget) -> list[tuple[int, int]]:
        return [(p.measure(Gtk.Orientation.HORIZONTAL, -1)[1], p.measure(Gtk.Orientation.VERTICAL, -1)[1])
                for p in widget.parts]

    def do_measure(self, widget, orientation, for_size):
        sizes, gap = self.sizes(widget), widget.gap
        if not sizes:
            return 0, 0, -1, -1
        if orientation == Gtk.Orientation.HORIZONTAL:
            least = max(p.measure(orientation, -1)[0] for p in widget.parts)
            return least, sum(s[0] for s in sizes) + gap * (len(sizes) - 1), -1, -1
        lines = wrap_lines(for_size, gap, sizes) if for_size >= 0 else [list(range(len(sizes)))]
        tall = sum(max(sizes[i][1] for i in line) for line in lines) + gap * (len(lines) - 1)
        return tall, tall, -1, -1

    def do_allocate(self, widget, width, _height, _baseline):
        sizes, y = self.sizes(widget), 0
        right_to_left = widget.get_direction() == Gtk.TextDirection.RTL
        for line in wrap_lines(width, widget.gap, sizes):
            tall, x = max(sizes[i][1] for i in line), 0
            for i in line:
                wide = min(sizes[i][0], width)
                at = width - x - wide if right_to_left else x
                widget.parts[i].size_allocate(_rect(at, wide, sizes[i][1], y + (tall - sizes[i][1]) // 2), -1)
                x += wide + widget.gap
            y += tall + widget.gap


class Wrap(Gtk.Box):
    """Buttons on one line, going on to further lines only when there is no room."""

    __gtype_name__ = "HarborBriefWrap"

    def __init__(self, *parts: Gtk.Widget, gap: int = 6):
        super().__init__(hexpand=True)
        self.parts, self.gap = list(parts), gap
        self.set_layout_manager(_WrapLayout())
        for part in self.parts:
            self.append(part)
