"""The Emails tab: three sections as an accordion, the opened email above them.

Drawn from ready_shapes.Board (emails_present.py works every word out). A section redraws only when its
own value changes.
"""
from __future__ import annotations

from gi.repository import Gtk

from ...kit import widgets as w
from .ready_parts import Do, Stack, button
from .ready_shapes import BoardRow, Section


def board_row(r: BoardRow, do: Do) -> Gtk.Widget:
    """One email: who wrote and what they asked, a reply mark when Harbor drafted one."""
    mark = w.icon("reply", 11, "warn") if r.drafted else None
    words = w.hbox(w.label(r.sender, "body", weight="medium", wrap=False), w.label(r.gist, "footnote", tone="muted",
                                                                                    lines=1, expand=True), spacing=8)
    line = w.hbox(mark, words, spacing=6)
    widget = Gtk.Button(child=line, css_classes=["h-row", "clickable"], hexpand=True, tooltip_text=r.tip)
    widget.set_cursor_from_name("pointer")
    if r.open:
        w.classes(widget, "active")
    w.spoken(widget, r.spoken, r.hint)
    widget.connect("clicked", lambda _b: do("toggle_email", r.id))
    return widget


def section(s: Section, do: Do) -> Gtk.Widget:
    """ACT NOW 1 · 1 drafted. Open: a line per email. Folded: who wrote, in one line."""
    title = w.label(s.title.upper(), "footnote", tone="warn" if s.warm else "secondary", weight="semibold", wrap=False)
    parts: list[Gtk.Widget | None] = [title, w.badge(s.count, "ready" if s.warm else ""),
                                      w.label(s.tail, "footnote", tone="muted", wrap=False) if s.tail else None]
    if not s.open and s.preview:
        parts.append(w.label(s.preview, "footnote", tone="muted", lines=1, expand=True))
    head = Gtk.Button(child=w.hbox(*parts, w.spacer(), w.icon("chevron-up" if s.open else "chevron-down", 10, "muted"),
                                   spacing=8), css_classes=["h-row", "clickable"], hexpand=True, tooltip_text=s.tip)
    head.set_cursor_from_name("pointer")
    w.spoken(head, s.spoken, s.hint)
    head.connect("clicked", lambda _b: do("section", "", s.id))
    body: list[Gtk.Widget] = []
    if s.open:
        body = [board_row(r, do) for r in s.rows] or [w.label(s.empty_line, "footnote", tone="muted")]
        if s.more is not None:
            body.append(button(s.more, do))
    return w.vbox(head, *body, spacing=2)


class BoardView(Gtk.Box):
    """The opened email (a PageHost from ready.py) above the sections."""

    def __init__(self, do: Do, host: Gtk.Widget) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.host = host
        self.sections = Stack(spacing=6)
        w.pack(self, host, self.sections)

    def show(self, sections: tuple[Section, ...], do: Do) -> None:
        self.sections.sync(list(sections), lambda s: section(s, do))
