"""The reply composer under an email: who it goes to, Harbor's draft to edit, and Send, Cancel, Copy and Open.

`ReadyPresenter.reply_view` decides every word; this draws it. The draft keeps its text, cursor and focus
while the panel redraws around it, and a view with the same words is not redrawn at all.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable

from gi.repository import Gtk

from ...kit import widgets as w
from .layout import Wrap
from .ready_parts import TONE, Do, item
from .ready_shapes import ReplyView


class ReplyBox(Gtk.Box):
    """One thread's composer; `show(None)` empties it."""

    def __init__(self, do: Do, edit: Callable[[str, str], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.do, self.edit = do, edit
        self._shape: ReplyView | None = None
        self._field: w.Field | None = None

    def show(self, view: ReplyView | None) -> None:
        if view is None:
            if self._shape is not None:
                w.clear(self)
                self._shape, self._field = None, None
            self.set_visible(False)
            return
        self.set_visible(True)
        shape = replace(view, text="")
        if shape != self._shape:
            self._build(view)
            self._shape = shape
        elif self._field is not None and not self._field.view.has_focus() and self._field.text != view.text:
            self._field.set_text(view.text)

    def _build(self, v: ReplyView) -> None:
        w.clear(self)
        self._field = None
        parts: list[Gtk.Widget | None] = [w.label(v.header, "footnote", tone="muted", weight="semibold", wrap=False)]
        for name, who in v.recipients:
            parts.append(w.label(f"{name}  {who}", "footnote", tone="secondary" if name == "To" else "primary",
                                 lines=1))
        if v.subject:
            parts.append(w.label("Subject: " + v.subject, "footnote", tone="muted", lines=1))
        if v.drafting:
            parts.append(w.working("Drafting…"))
        else:
            field = w.Field("Reply", "", v.text, multiline=True, max_lines=10, return_submits=False,
                            changed=lambda t: self.edit(v.ref, t), submitted=lambda _t: self._send(v.send))
            field.set_sensitive(v.editable)
            self._field = field
            parts.append(field)
        if v.status:
            parts.append(w.label(v.status, "footnote", tone=TONE.get(v.tone, "muted")))
        parts.append(Wrap(*[item(i, self.do) for i in v.items], gap=8))
        self.append(w.card(*parts, style="faint", spacing=6))

    def _send(self, send: Any) -> None:
        """Ctrl+Return in the draft sends when Send is enabled."""
        if send is not None and send.enabled:
            self.do(send.do, send.ref, send.arg)
