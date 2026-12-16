"""The small GTK pieces READY FOR YOU is made of: buttons, a card's top, a page, a row, the notes and the box.

Each draws one value from ready_shapes.py and calls `do(name, ref, arg)` when it is pressed. Nothing here
decides a word; `Slot` and `Stack` redraw a part only when its value changed.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable

from gi.repository import Gtk

from ...kit import theme, tokens, widgets as w
from ...logic import proactive_models as pm
from ..day.settle import Settle
from .layout import Wrap
from .ready_shapes import (Acting, Btn, Busy, Consent, Done, Draft, Head, Item, Line, Member, Notes, Page, Row,
                           Text)

Do = Callable[..., None]
TONE = {"bad": "bad", "warn": "warn", "muted": "muted", "plain": "secondary"}


def css(t: tokens.Tokens) -> str:
    return f"""
.ready-quote {{ border-radius: 8px; padding: 6px 10px; background-color: {t.code_fill}; }}
.ready-line {{ padding: 5px 0; border-top: 1px solid {t.hairline}; }}
.ready-hero {{ border-radius: 12px; padding: 10px 12px; background-color: {t.card_fill};
  box-shadow: inset 0 0 0 1px {t.hairline}; }}
.ready-box {{ border-radius: 10px; padding: 8px 10px; background-color: {t.card_fill};
  box-shadow: inset 0 0 0 1px {t.hairline}; }}
.h-button.ready-faint {{ color: {t.muted}; }}
"""


theme.add_css("ready", css)


class Slot(Gtk.Box):
    """One part that is rebuilt only when its value changes."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._value: Any = object()
        self.child: Gtk.Widget | None = None

    def set(self, value: Any, build: Callable[[], Gtk.Widget | None]) -> None:
        if value == self._value:
            return
        self._value = value
        w.clear(self)
        self.child = build()
        if self.child is not None:
            self.append(self.child)
        self.set_visible(self.child is not None)


class Stack(Gtk.Box):
    """A column of Slots: item i is redrawn only when it differs from what slot i drew."""

    def __init__(self, spacing: int = 0) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
        self.slots: list[Slot] = []

    def sync(self, values: list[Any], build: Callable[[Any], Gtk.Widget | None]) -> None:
        while len(self.slots) > len(values):
            self.remove(self.slots.pop())
        while len(self.slots) < len(values):
            self.slots.append(Slot())
            self.append(self.slots[-1])
        for slot, value in zip(self.slots, values):
            slot.set(value, lambda v=value: build(v))


# ---- Buttons and lines -----------------------------------------------------------------------------

def item(it: Item, do: Do) -> Gtk.Widget:
    """A button, a spinner with words, or a finished action's words."""
    if isinstance(it, Busy):
        return w.working(it.text) if it.text else w.hbox(w.Pulse(), spacing=6)
    if isinstance(it, Done):
        return w.hbox(w.icon("alert" if it.warns else "check", 11, "warn" if it.warns else "ok"),
                      w.label(it.text, "footnote", tone="warn" if it.warns else "secondary"), spacing=5)
    return button(it, do)


def button(b: Btn, do: Do) -> Gtk.Button:
    run = lambda: do(b.do, b.ref, b.arg)  # noqa: E731
    if b.label:
        widget = w.button(b.label, run, b.style if b.style in w.BUTTONS else "quiet", icon_name=b.icon,
                          trailing_icon=b.trail, tip=b.tip, say=b.spoken, enabled=b.enabled)
    else:
        widget = w.icon_button(b.icon, b.tip or b.spoken, run, style="bare", enabled=b.enabled)
        if b.spoken and b.spoken != b.tip:
            w.spoken(widget, b.spoken)
    if b.faint:
        w.classes(widget, "ready-faint")
    return widget


def buttons(items: tuple[Item, ...], do: Do) -> Gtk.Widget:
    return Wrap(*[item(i, do) for i in items], gap=8)


def lines(shown: tuple[Line, ...]) -> list[Gtk.Widget]:
    return [w.label(x.text, "footnote", tone=TONE.get(x.tone, "muted")) for x in shown]


def text(t: Text) -> Gtk.Widget:
    """A block of words: the email's own, a drafted reply set in, what a reply answers."""
    if t.kind == "quote":
        box = w.vbox(w.label(t.text, "body", tone="secondary", lines=t.lines), css="ready-quote")
    elif t.kind == "context":
        box = w.label(t.text, "footnote", tone="muted", lines=1)
    else:
        box = w.label(t.text, "body", tone="secondary", lines=t.lines)
    if t.tip:
        box.set_tooltip_text(t.tip)
    return w.spoken(box, t.spoken) if t.spoken else box


# ---- A card's top ----------------------------------------------------------------------------------

def head(h: Head, do: Do) -> Gtk.Widget:
    """Tag, meta line, the Today | Earlier switch, "‹ 2 of 4 ›" and the card's own buttons, as the Mac lays them
    out (HeadPart rows)."""
    def part(name: str) -> Gtk.Widget | None:
        if name == pm.HeadPart.TAG.value:
            return w.tag(h.tag, "warn") if h.tag else None
        if name == pm.HeadPart.META.value:
            meta = h.meta
            if h.group_word:
                meta = f"{h.group_word} · {meta}" if meta else h.group_word
            label = w.label(meta, "footnote", tone="muted", wrap=False, expand=True)
            label.set_tooltip_text(h.meta_tip)
            return label
        if name == pm.HeadPart.GROUP_SWITCH.value and h.switch is not None:
            options = [(s.id, s.title) for s in h.switch.segments]
            seg = w.Segmented(options, h.switch.chosen, lambda key: do("group", "", key), name="Show Today or Earlier",
                              amber=True)
            return seg
        if name == pm.HeadPart.PAGER.value and h.pager is not None:
            count = w.label(h.pager.text, "footnote", tone="muted", wrap=False)
            w.spoken(count, h.pager.spoken)
            return w.hbox(button(h.pager.back, do), count, button(h.pager.ahead, do), spacing=2)
        if name == pm.HeadPart.TRAILING.value:
            return w.hbox(*[item(i, do) for i in h.trailing], spacing=4)
        return None

    rows = [w.hbox(*[part(n) for n in row], spacing=8) for row in h.rows]
    return w.vbox(*rows, spacing=6)


# ---- Pages and rows --------------------------------------------------------------------------------

def consent(c: Consent, do: Do) -> Gtk.Widget:
    parts = [w.label(c.question, "body"), w.hbox(button(c.yes, do), button(c.not_now, do), spacing=10)]
    if c.problem:
        parts.append(w.label(c.problem, "footnote", tone="bad"))
    return w.vbox(*parts, spacing=6, css="ready-box")


def member(m: Member, do: Do) -> Gtk.Widget:
    top = w.hbox(w.label(m.title + (" · " + m.when if m.when else ""), "body", tone="secondary", expand=True),
                 item(m.item, do) if m.item is not None else None, spacing=8)
    return w.vbox(top, *lines(m.lines), spacing=2)


def draft(d: Draft, do: Do, edit: Callable[[str, str], None], settle: Settle) -> tuple[Gtk.Widget, w.Field]:
    """A reply's draft open for editing, with what it answers above and Send under it. Send appears where the
    button that opened the draft was, so it waits a moment."""
    field = w.Field("Draft reply", "", d.text, multiline=True, max_lines=8, role="body",
                    changed=lambda t: edit(d.ref, t))
    field.set_sensitive(d.editable)
    parts: list[Gtk.Widget | None] = []
    if d.context:
        parts.append(text(Text(d.context, "context", 1, d.context, d.context_spoken)))
    elif d.source:
        parts.append(w.label(d.source, "footnote", tone="muted", lines=2))
    if d.to:
        # Everyone Send goes to, on as many lines as it takes.
        parts.append(w.label(d.to, "footnote", tone="muted"))
    send = item(d.send, settle.only(do)) if d.send is not None else None
    settle.watch(send if isinstance(d.send, Btn) else None)
    parts.extend([field, send])
    return w.vbox(*parts, spacing=6), field


def page(p: Page, do: Do, edit: Callable[[str, str], None], settle: Settle) -> tuple[Gtk.Widget, w.Field | None]:
    """One page of the large card, and its draft editor when one is open."""
    field = None
    settle.watch(None)
    parts: list[Gtk.Widget | None] = [head(p.head, do), w.label(p.title, "headline", weight="semibold")]
    if p.who is not None:
        parts.append(w.hbox(w.label(p.who.line, "footnote", tone="secondary", wrap=False, expand=True),
                            w.label(p.who.time, "footnote", tone="muted", wrap=False), spacing=8))
    if p.from_line:
        parts.append(w.label(p.from_line, "footnote", tone="muted", wrap=False))
    if p.subject:
        parts.append(w.label("Subject: " + p.subject, "footnote", tone="muted", lines=1))
    parts.extend(text(t) for t in p.texts)
    parts.extend(member(m, do) for m in p.members)
    parts.extend(w.label(n, "footnote", tone="muted") for n in p.notes)
    if p.more:
        parts.append(w.label(p.more, "footnote", tone="muted"))
    if p.did:
        parts.append(w.hbox(w.icon(p.did_icon, 11, "secondary"), w.label(p.did, "footnote", tone="secondary"),
                            spacing=5))
    if p.draft is not None:
        shown, field = draft(p.draft, do, edit, settle)
        parts.append(shown)
    if p.actions:
        parts.append(buttons(p.actions, do))
    if p.lock:
        lock = w.hbox(w.icon("lock", 10, "muted"), w.label(p.lock, "footnote", tone="muted", wrap=False), spacing=5)
        lock.set_tooltip_text(p.lock_tip)
        parts.append(lock)
    if p.consent is not None:
        parts.append(consent(p.consent, do))
    parts.extend(lines(p.lines))
    box = w.vbox(*parts, spacing=8)
    return w.spoken(box, p.spoken), field


def tag_group() -> Gtk.SizeGroup:
    """Rows given the same one start their titles at the same place, past the widest tag."""
    return Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)


def row(r: Row, do: Do, tags: Gtk.SizeGroup | None = None) -> Gtk.Widget:
    """A compact row under a hairline: tag, title with its muted line, then its buttons."""
    # The tag sits in a box of its own, so its outline stays as narrow as its word.
    column = w.hbox(w.tag(r.tag)) if r.tag else None
    if column is not None and tags is not None:
        tags.add_widget(column)
    words = w.vbox(w.label(r.title, "body", weight="semibold", lines=1), w.label(r.detail, "footnote", tone="muted", lines=1)
                   if r.detail else None)
    top = w.hbox(column, words, w.spacer(), *[item(i, do) for i in r.items], spacing=8)
    words.set_tooltip_text(r.tip)
    parts: list[Gtk.Widget | None] = [top, *lines(r.lines)]
    if r.consent is not None:
        parts.append(consent(r.consent, do))
    box = w.vbox(*parts, spacing=3, css="ready-line")
    box.set_hexpand(True)
    return w.spoken(box, r.spoken)


def notes(n: Notes, do: Do, tags: Gtk.SizeGroup | None = None) -> Gtk.Widget:
    """What Found in your mail couldn't check or held back."""
    parts: list[Gtk.Widget | None] = []
    if n.failed:
        failed = w.label(n.failed, "footnote", tone="warn")
        failed.set_tooltip_text(n.failed_tip)
        parts.append(w.hbox(failed, button(n.retry, do) if n.retry is not None else None, spacing=8))
    if n.held:
        parts.append(w.hbox(w.label(n.held, "footnote", tone="muted"),
                            button(n.held_toggle, do) if n.held_toggle is not None else None, spacing=8))
        if n.held_open:
            parts.extend(row(r, do, tags) for r in n.held_rows)
            if n.held_line:
                parts.append(w.hbox(w.label(n.held_line, "footnote", tone="muted"),
                                    button(n.held_retry, do) if n.held_retry is not None else None, spacing=8))
    if n.unchecked:
        parts.append(w.label(n.unchecked, "footnote", tone="muted"))
    return w.vbox(*parts, spacing=4)


def acting(a: Acting, do: Do) -> Gtk.Widget:
    """"ON Acting for you · 3 today", what Harbor added with its Undo, and the log."""
    parts: list[Gtk.Widget | None] = []
    if a.on:
        top = w.hbox(w.tag("On", "warn"), w.label("Acting for you " + a.count, "footnote", tone="secondary", wrap=False),
                     w.spacer(), button(a.log_button, do) if a.log_button is not None else None, spacing=8)
        top.set_tooltip_text(a.tip)
        parts.append(w.spoken(top, "Acting for you " + a.count))
    for added in a.added:
        if added.row is not None:
            parts.append(row(added.row, do))
        else:
            parts.extend(member(m, do) for m in added.members)
            parts.extend(w.label(n, "footnote", tone="muted") for n in added.notes)
            if added.more:
                parts.append(w.label(added.more, "footnote", tone="muted"))
    if a.on and a.log_open:
        parts.extend(log(a.log, a.log_empty))
    return w.vbox(*parts, spacing=6, css="ready-box")


def log(entries: tuple, empty: str) -> list[Gtk.Widget]:
    if not entries:
        return [w.label(empty, "footnote", tone="muted")]
    return [w.hbox(w.icon(e.icon, 10, "muted"), w.label(e.text, "footnote", tone="secondary", lines=1, expand=True),
                   w.label(e.ago, "footnote", tone="muted", wrap=False), spacing=6) for e in entries]


def blank_draft(p: Page) -> Page:
    """The page without its draft's words, so typing in the draft doesn't count as a change."""
    return p if p.draft is None else replace(p, draft=replace(p.draft, text=""))
