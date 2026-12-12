"""The reply composer under an email: who it goes to, Harbor's draft to edit, and Send, Cancel, Copy and Open.

`ReadyPresenter.reply_view` decides every word; this draws it. The draft keeps its text, cursor and focus
while the panel redraws around it, and a part with the same words is not redrawn at all.
"""
from __future__ import annotations

from typing import Any, Callable

from gi.repository import Gtk

from ...kit import widgets as w
from ..day.settle import Settle
from .layout import Wrap
from .ready_parts import TONE, Do, Slot, item
from .ready_shapes import ReplyView


class ReplyBox(Gtk.Box):
    """One thread's composer; `show(None)` empties it. Its parts are redrawn one by one, so the draft keeps its
    cursor and focus while Send, under it, comes and goes with the words in it."""

    def __init__(self, do: Do, edit: Callable[[str, str], None], settle: Settle) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.do, self.edit, self.settle = do, edit, settle
        self._view: ReplyView | None = None
        self._field: w.Field | None = None
        self._head, self._draft, self._status, self._buttons = Slot(), Slot(), Slot(), Slot()
        self.append(w.card(self._head, self._draft, self._status, self._buttons, style="faint", spacing=6))
        self.set_visible(False)

    def show(self, view: ReplyView | None) -> None:
        self.set_visible(view is not None)
        self._view = view
        if view is None:
            self._field = None
            self.settle.watch(None)
            for slot in (self._head, self._draft, self._status, self._buttons):
                slot.set(None, lambda: None)
            return
        v = view
        self._head.set((v.header, v.recipients, v.subject), lambda: self._who(v))
        self._draft.set((v.ref, v.drafting), lambda: self._text(v))
        if self._field is not None:
            self._field.set_sensitive(v.editable)
            if not self._field.view.has_focus() and self._field.text != v.text:
                self._field.set_text(v.text)
        self._status.set((v.status, v.tone), lambda: w.label(v.status, "footnote", tone=TONE.get(v.tone, "muted"))
                         if v.status else None)
        self._buttons.set((v.items, v.send), lambda: self._row(v))

    def _who(self, v: ReplyView) -> Gtk.Widget:
        # Everyone Send goes to, on as many lines as it takes.
        return w.vbox(
            w.label(v.header, "footnote", tone="muted", weight="semibold", wrap=False),
            *[w.label(f"{name}  {who}", "footnote", tone="secondary" if name == "To" else "primary")
              for name, who in v.recipients],
            w.label("Subject: " + v.subject, "footnote", tone="muted", lines=1) if v.subject else None, spacing=6)

    def _text(self, v: ReplyView) -> Gtk.Widget:
        self._field = None
        if v.drafting:
            return w.working("Drafting…")
        self._field = w.Field("Reply", "", v.text, multiline=True, max_lines=10, return_submits=False,
                              changed=lambda t: self.edit(v.ref, t), submitted=lambda _t: self._send())
        return self._field

    def _row(self, v: ReplyView) -> Gtk.Widget:
        shown = [item(i, self.settle.only(self.do) if i is v.send else self.do) for i in v.items]
        self.settle.watch(next((s for i, s in zip(v.items, shown) if i is v.send), None))
        return Wrap(*shown, gap=8)

    def _send(self) -> None:
        """Ctrl+Return in the draft sends when a press on Send would."""
        send = self._view.send if self._view is not None else None
        if send is not None and send.enabled:
            self.settle.only(self.do)(send.do, send.ref, send.arg)
