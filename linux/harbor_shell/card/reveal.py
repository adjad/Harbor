"""The black shape that holds the card: it grows out of the top edge, follows its page's height,
and shrinks back. The content never moves or scales; only how much of it shows changes."""
from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
import cairo  # noqa: E402
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk  # noqa: E402

from ..kit import theme, tokens  # noqa: E402
from ..surface import motion  # noqa: E402


class _Layout(Gtk.LayoutManager):
    __gtype_name__ = "HarborRevealLayout"

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self, widget, orientation, _for_size):
        size = widget.window[0 if orientation == Gtk.Orientation.HORIZONTAL else 1]
        return size, size, -1, -1

    def do_allocate(self, widget, width, _height, _baseline):
        child, (w, h) = widget.get_first_child(), widget.target
        if child is not None:
            child.measure(Gtk.Orientation.VERTICAL, w)
            place = Gsk.Transform().translate(Graphene.Point().init((width - w) // 2, 0))
            child.allocate(w, h, -1, place)


class Reveal(Gtk.Box):
    __gtype_name__ = "HarborReveal"

    def __init__(self, child: Gtk.Widget):
        super().__init__()
        self.set_layout_manager(_Layout())
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.target = self.window = (tokens.CARD_WIDTH, 120)
        self.shape = motion.closed(tokens.CARD_WIDTH)
        self.square = False
        """No rounded corners: an X11 desktop without a compositor would show black ones."""
        self.resized: Callable[[int, int], Any] = lambda w, h: None
        self._from = self._to = self.shape
        self._path: list[float] = [1.0]
        self._began = 0
        self._tick = 0
        self._done: Callable[[], Any] | None = None
        self._mode = ""
        self._content = 1.0
        self._shrink = 0
        self.append(child)

    # ---- what the card asks

    def open(self, size: tuple[int, int]) -> None:
        self._cancel_shrink()
        if self._mode != "closing":
            self.shape = motion.closed(size[0])
        self._set_window(size)
        self.target = size
        self._run("opening", self._full(size), motion.opening(size[1]))

    def fit(self, size: tuple[int, int]) -> None:
        """The page has another size. Growing happens at once; the window shrinks afterwards."""
        if size == self.target or self._mode == "closing":
            return
        was, self.target = self.target, size
        self._cancel_shrink()
        self._set_window((max(self.window[0], size[0]), max(self.window[1], size[1])))
        if self._mode != "opening":
            self._run("fitting", self._full(size), motion.opening(abs(size[1] - was[1]) + abs(size[0] - was[0])))
        else:
            self._to = self._full(size)
        self.queue_allocate()

    def close(self, done: Callable[[], Any]) -> None:
        self._cancel_shrink()
        self._run("closing", motion.closed(self.target[0]), motion.closing(), done)

    @property
    def readable(self) -> bool:
        """False while the content is still fading in, or on its way out."""
        return self._mode != "closing" and self._content >= 1

    @property
    def moving(self) -> bool:
        return bool(self._tick)

    # ---- moving

    def _full(self, size: tuple[int, int]) -> motion.Shape:
        return motion.Shape(size[0], size[1], 0 if self.square else tokens.CARD_RADIUS)

    def _set_window(self, size: tuple[int, int]) -> None:
        if size != self.window:
            self.window = size
            self.queue_resize()
            self.resized(*size)

    def _cancel_shrink(self) -> None:
        if self._shrink:
            GLib.source_remove(self._shrink)
            self._shrink = 0

    def _shrunk(self) -> bool:
        self._shrink = 0
        self._set_window(self.target)
        self._region()
        return GLib.SOURCE_REMOVE

    def _run(self, mode: str, to: motion.Shape, path: list[float], done: Callable[[], Any] | None = None) -> None:
        self._mode, self._from, self._to, self._path, self._done = mode, self.shape, to, path, done
        self._began = 0
        if theme.current().reduced_motion or not self.get_mapped() and mode == "closing":
            self._finish()
        elif not self._tick:
            self._tick = self.add_tick_callback(self._step)
        if mode == "opening" and not theme.current().reduced_motion:
            self._content = 0.0
        self.queue_draw()

    def _step(self, _widget, clock) -> bool:
        now = clock.get_frame_time()
        self._began = self._began or now
        elapsed = (now - self._began) / 1e6
        self.shape = self._from.toward(self._to, motion.at(self._path, elapsed))
        if self._mode == "opening":
            self._content = motion.veil(elapsed)
        elif self._mode == "closing":
            self._content = max(1 - elapsed / motion.CLOSE_FADE, 0.0)
        if elapsed >= max(motion.duration(self._path),
                          motion.VEIL_DELAY + motion.VEIL_FADE if self._mode == "opening" else 0):
            self._tick = 0
            self._finish()
            return GLib.SOURCE_REMOVE
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def _finish(self) -> None:
        if self._tick:
            self.remove_tick_callback(self._tick)
            self._tick = 0
        mode, self._mode = self._mode, ""
        self.shape, self._content = self._to, 0.0 if mode == "closing" else 1.0
        if mode != "closing" and self.window != self.target and not self._shrink:
            if theme.current().reduced_motion:
                self._set_window(self.target)
            else:
                self._shrink = GLib.timeout_add(int(motion.SHRINK_WAIT * 1000), self._shrunk)
        self._region()
        self.queue_draw()
        done, self._done = self._done, None
        if done:
            done()

    def _region(self) -> None:
        """Presses beside the card go to what is under it."""
        native = self.get_native()
        surface = native.get_surface() if native else None
        if surface is None:
            return
        left = round((self.window[0] - self.shape.width) / 2)
        surface.set_input_region(cairo.Region(cairo.RectangleInt(
            left, 0, round(self.shape.width), round(self.shape.height))))

    def do_snapshot(self, snapshot):
        shape, t = self.shape, theme.current()
        left = (self.get_width() - shape.width) / 2
        rect = Graphene.Rect().init(left, 0, shape.width, shape.height)
        rounded = Gsk.RoundedRect()
        rounded.init_from_rect(rect, 0 if self.square else shape.radius)
        snapshot.push_rounded_clip(rounded)
        black = Gdk.RGBA()
        black.parse(t.surface)
        snapshot.append_color(black, rect)
        child = self.get_first_child()
        if child is not None and self._content > 0:
            snapshot.push_opacity(self._content)
            self.snapshot_child(child, snapshot)
            snapshot.pop()
        snapshot.pop()
        line = Gdk.RGBA()
        line.parse(t.hairline)
        snapshot.append_border(rounded, [1, 1, 1, 1], [line] * 4)
