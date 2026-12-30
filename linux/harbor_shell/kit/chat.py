"""What every page with a conversation uses: the bubble, the box to type in, and a transcript
that scrolls inside the card. Ask, Ideate and Study share these."""
from __future__ import annotations

from typing import Any, Callable, Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gtk  # noqa: E402

from . import widgets as w  # noqa: E402

TRANSCRIPT_HEIGHT = 360
LEAD_LIMIT = 280
"""A question longer than this would push its answer out of sight, so the answer leads."""


def bubble(text: str) -> Gtk.Box:
    """What the person said, on the right."""
    words = w.label(text, "reading", selectable=True)
    box = w.vbox(words, css="h-bubble")
    box.set_halign(Gtk.Align.END)
    return w.margins(box, left=40)


class Composer(Gtk.Box):
    """The box, what is attached, and the send button, which becomes Stop while Harbor answers.

    `arrow("up" | "down")` may return text to put in the box. `files(paths)` and `picture(texture)`
    get what is dropped on it or pasted into it."""

    __gtype_name__ = "HarborComposer"

    def __init__(self, name: str, placeholder: str, *, changed: Callable[[str], Any], submit: Callable[[], Any],
                 stop: Callable[[], Any] | None = None, arrow: Callable[[str], str | None] | None = None,
                 files: Callable[[list[str]], Any] | None = None, picture: Callable[[Gdk.Texture], Any] | None = None,
                 leading: Sequence[Gtk.Widget] = (), tools: Sequence[Gtk.Widget] = (),
                 unattach: Callable[[], Any] | None = None):
        super().__init__(spacing=10)
        self._submit, self._stop, self._arrow = submit, stop, arrow
        self._files, self._picture = files, picture
        self._stopping = False
        for widget in leading:
            if widget.get_valign() == Gtk.Align.FILL:
                widget.set_valign(Gtk.Align.CENTER)
        self.field = w.Field(name, placeholder, role="input", multiline=True, max_lines=6,
                             changed=changed, submitted=lambda _text: submit())
        self.chip_words = w.label("", "footnote", tone="secondary", wrap=False)
        self.chip_words.set_max_width_chars(22)
        self.chip = w.hbox(w.icon("attach", 11, "secondary"), self.chip_words,
                           w.icon_button("close", "Remove the attachment", unattach, style="bare", size=20, glyph=9),
                           spacing=5, css="h-chip")
        self.chip.set_valign(Gtk.Align.CENTER)
        self.queue = w.label("", "footnote", tone="muted", weight="medium", wrap=False)
        self.send = w.icon_button("arrow-up", "Send", self._pressed, style="send", size=22, glyph=12)
        w.pack(self, *leading, self.field, self.chip, self.queue, w.hbox(*tools, spacing=4) if tools else None,
               self.send)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.field.view.add_controller(keys)
        if files or picture:
            drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
            drop.connect("drop", self._dropped)
            self.add_controller(drop)
        self.set_state(False)
        self.set_attachment("")
        self.set_queue("")

    def set_text(self, text: str) -> None:
        if w.whole(text) != self.field.text:      # or it is put back, and the cursor moved, at every draw
            self.field.set_text(text)

    def set_state(self, can_send: bool, *, busy: bool = False) -> None:
        """While busy the button stops the answer, unless there is something typed to send next."""
        self._stopping = busy and not can_send and self._stop is not None
        self.send.set_icon("stop" if self._stopping else "arrow-up")
        self.send.set_tip("Stop" if self._stopping else "Send after this answer" if busy else "Send")
        self.send.set_sensitive(can_send or self._stopping)

    def set_attachment(self, label: str) -> None:
        self.chip_words.set_text(label)
        self.chip.set_visible(bool(label))

    def set_queue(self, label: str) -> None:
        self.queue.set_text(label)
        self.queue.set_visible(bool(label))

    def focus(self) -> None:
        self.field.focus()

    def _pressed(self) -> None:
        (self._stop if self._stopping else self._submit)()

    def _key(self, _controller, key, _code, state) -> bool:
        plain = not state & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK)
        if key in (Gdk.KEY_Up, Gdk.KEY_Down) and plain and self._arrow:
            text = self._arrow("up" if key == Gdk.KEY_Up else "down")
            if text is None:
                return False
            self.set_text(text)
            return True
        if key in (Gdk.KEY_v, Gdk.KEY_V) and state & Gdk.ModifierType.CONTROL_MASK:
            return self._paste()
        return False

    def _paste(self) -> bool:
        """Files and pictures are attached; text is the field's own business."""
        clipboard = self.get_clipboard()
        formats = clipboard.get_formats()
        if self._files and formats.contain_gtype(Gdk.FileList):
            def files_read(source, result):
                try:
                    self._dropped(None, source.read_value_finish(result), 0, 0)
                except GLib.Error:
                    pass
            clipboard.read_value_async(Gdk.FileList, GLib.PRIORITY_DEFAULT, None, files_read)
            return True
        if self._picture and formats.contain_gtype(Gdk.Texture) and not formats.contain_gtype(str):
            def picture_read(source, result):
                try:
                    texture = source.read_texture_finish(result)
                except GLib.Error:
                    return
                if texture is not None:
                    self._picture(texture)
            clipboard.read_texture_async(None, picture_read)
            return True
        return False

    def _dropped(self, _target, files, _x, _y) -> bool:
        paths = [f.get_path() for f in files.get_files() if f.get_path()] if files else []
        if paths and self._files:
            self._files(paths)
        return bool(paths)


class Transcript(Gtk.Overlay):
    """A column that grows to `height` and then scrolls, fading out at its lower edge."""

    __gtype_name__ = "HarborTranscript"

    def __init__(self, height: int = TRANSCRIPT_HEIGHT):
        super().__init__()
        self.column = w.vbox(spacing=12)
        self.column.set_margin_bottom(14)
        self.view = w.scroll(self.column, height)
        self.set_child(self.view)
        fade = Gtk.Box(css_classes=["h-fade"], can_target=False, valign=Gtk.Align.END)
        self.add_overlay(fade)

    def to_end(self) -> None:
        self._settled(lambda: self._move(self.view.get_vadjustment().get_upper()))

    def to(self, child: Gtk.Widget) -> None:
        """Puts the top of `child` at the top."""
        def go():
            if child.is_ancestor(self.column):
                found, point = child.compute_point(self.column, Graphene.Point().init(0, 0))
                if found:
                    self._move(point.y)
        self._settled(go)

    def _move(self, value: float) -> None:
        adjustment = self.view.get_vadjustment()
        adjustment.set_value(min(value, adjustment.get_upper() - adjustment.get_page_size()))

    def _settled(self, fn: Callable[[], Any]) -> None:
        """After the next two frames, when what was just added has its size."""
        left = [2]

        def step(_widget, _clock):
            left[0] -= 1
            if left[0]:
                return GLib.SOURCE_CONTINUE
            fn()
            return GLib.SOURCE_REMOVE

        self.add_tick_callback(step)


def question_leads(text: str) -> bool:
    return len(text) <= LEAD_LIMIT
