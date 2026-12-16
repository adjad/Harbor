"""Draws a page's plain data (spec.py) with the kit's widgets.

`mount(ctx, model)` gives a widget that follows the model. When the model changes, the new
nodes are matched to the drawn ones and only what differs is touched: a switch slides, a
progress bar moves, and a half-typed field keeps its text, cursor and focus.

IMPORTANT: nothing here decides what a page says or does. Text is shown as written; only
Markdown interprets it, and its links go back to the model as ("open_link", url).
"""
from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from ...kit import theme, widgets as kit  # noqa: E402
from .. import SETTLE_SECONDS  # noqa: E402
from . import spec  # noqa: E402
from .layout import FILLS, Beside, Body, Wrap  # noqa: E402

TONE = {"plain": "secondary", "muted": "muted", "good": "primary", "warn": "warn", "bad": "bad"}
BUTTON = {"pill": "quiet", "primary": "primary", "danger": "danger", "link": "link"}
ROLES = {"title": "title", "heading": "callout", "body": "body", "footnote": "footnote", "mono": "footnote"}

Act = Callable[..., None]


def _css(t) -> str:
    return f"""
.pg-card {{ padding: 2px 0; border-radius: 14px; background-color: {t.raised};
  box-shadow: inset 0 0 0 1px {t.hairline}; }}
.pg-cell {{ padding: 11px 14px; }}
.pg-cell.after-row {{ padding-top: 0; }}
button.pg-cell {{ all: unset; padding: 11px 14px; border-radius: 12px; }}
button.pg-cell:hover {{ background-color: {t.card_fill}; }}
button.pg-cell:focus-visible {{ outline: 2px solid {t.blue}; outline-offset: -2px; }}
.pg-key {{ border-radius: 6px; padding: 2px 8px; font-size: {t.px(11.5)}; font-weight: 600;
  background-color: {t.chip_fill}; box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.pg-step {{ all: unset; border-radius: 999px; padding: 4px 10px; font-size: {t.px(11)}; color: {t.muted}; }}
.pg-step.done {{ color: {t.secondary}; }}
.pg-step.now {{ color: rgb(0,0,0); background-color: {t.primary}; font-weight: 600; }}
.pg-step:focus-visible {{ outline: 2px solid {t.blue}; }}
.pg-switch.amber:checked {{ background-color: {t.warn}; }}
.pg-code {{ font-size: {t.px(22)}; font-weight: 600; letter-spacing: 3px; }}
"""


# --- pieces: one drawn node each ----------------------------------------------------------

class Piece:
    """A node and its widget. `update` returns False when the widget must be made again."""

    def __init__(self, node: Any, act: Act):
        self.node, self.act = node, act
        self.widget: Gtk.Widget = self.make(node)

    def make(self, node: Any) -> Gtk.Widget:
        raise NotImplementedError

    def update(self, _node: Any) -> bool:
        return False


def _name(node: Any) -> tuple:
    """What makes a node the same one as before, whatever it shows now."""
    kind = type(node).__name__
    for field in ("key", "id"):
        if getattr(node, field, ""):
            return kind, getattr(node, field)
    if isinstance(node, (spec.Row, spec.Group, spec.More)):
        return kind, node.title
    if isinstance(node, (spec.Switch, spec.Chips, spec.Toggles, spec.Dropdown, spec.Stepper)):
        return kind, node.label
    if isinstance(node, spec.Button):
        return kind, node.action
    return (kind,)


class Pieces:
    """Keeps a box's children matching a tuple of nodes."""

    def __init__(self, box: Any, act: Act):
        self.box, self.act = box, act
        self.drawn: list[tuple[tuple, Piece]] = []

    def show(self, nodes: tuple[Any, ...]) -> None:
        old: dict[tuple, list[Piece]] = {}
        for name, piece in self.drawn:
            old.setdefault(name, []).append(piece)
        now: list[tuple[tuple, Piece]] = []
        for node in nodes:
            if node is None:
                continue
            name = _name(node)
            waiting = old.get(name)
            piece = waiting.pop(0) if waiting else None
            if piece is not None and piece.node != node:
                if piece.update(node):
                    piece.node = node
                else:
                    self.box.remove(piece.widget)
                    piece = None
            if piece is None:
                piece = PIECES[type(node)](node, self.act)
                self.box.append(piece.widget)
            now.append((name, piece))
        for left in old.values():
            for piece in left:
                self.box.remove(piece.widget)
        before = None
        for _, piece in now:
            if piece.widget.get_prev_sibling() is not before:
                self.box.reorder_child_after(piece.widget, before)
            before = piece.widget
        self.drawn = now


class _Button(Piece):
    def make(self, node):
        if node.style == "icon":
            return kit.icon_button(node.icon, node.hint or node.label, self._press, enabled=node.enabled)
        return kit.button(node.label, self._press, BUTTON[node.style], icon_name=node.icon, tip=node.hint,
                          enabled=node.enabled)

    def _press(self):
        self.act(self.node.action)

    def update(self, node):
        if (node.style, node.icon, node.hint) != (self.node.style, self.node.icon, self.node.hint):
            return False
        if node.style != "icon" and node.label != self.node.label:
            kit.set_title(self.widget, node.label)
        self.widget.set_sensitive(node.enabled)
        return True


class _Switch(Piece):
    def make(self, node):
        widget = kit.Switch(node.label, node.on, lambda on: self.act(self.node.action, on), node.enabled)
        kit.classes(widget, "pg-switch", "amber" if node.amber else "")
        return widget

    def update(self, node):
        self.widget.set_on(node.on)
        self.widget.set_sensitive(node.enabled)
        kit.toggle_class(self.widget, "amber", node.amber)
        return True


class _Chips(Piece):
    def make(self, node):
        box = Wrap()
        kit.spoken(box, node.label)
        self.chips = {}
        for value, words in node.options:
            chip = kit.button(words, lambda v=value: self.act(self.node.action, v), "chip", enabled=node.enabled)
            self.chips[value] = chip
            box.append(chip)
        self._mark(node)
        return box

    def _on(self, node) -> tuple[str, ...]:
        return (node.chosen,)

    def _mark(self, node):
        for value, chip in self.chips.items():
            on = value in self._on(node)
            kit.toggle_class(chip, "selected", on)
            chip.update_state([Gtk.AccessibleState.PRESSED], [int(on)])
            chip.set_sensitive(node.enabled)

    def update(self, node):
        if node.options != self.node.options:
            return False
        self._mark(node)
        return True


class _Toggles(_Chips):
    def _on(self, node):
        return node.chosen


class _Dropdown(Piece):
    def make(self, node):
        widget = kit.menu_button(self._shown(node), self._items, style="chip", tip=node.label)
        widget.set_sensitive(node.enabled)
        kit.spoken(widget, f"{node.label}, {self._shown(node)}")
        return widget

    def _shown(self, node):
        return dict(node.options).get(node.chosen, "Choose…")

    def _items(self):
        return [kit.MenuItem(words, lambda v=value: self.act(self.node.action, v), checked=value == self.node.chosen)
                for value, words in self.node.options]

    def update(self, node):
        kit.set_title(self.widget, self._shown(node))
        kit.spoken(self.widget, f"{node.label}, {self._shown(node)}")
        self.widget.set_sensitive(node.enabled)
        return True


class _Stepper(Piece):
    def make(self, node):
        self.less = kit.icon_button("minus", f"Less: {node.label}", lambda: self.act(self.node.less))
        self.more = kit.icon_button("plus", f"More: {node.label}", lambda: self.act(self.node.more))
        self.value = kit.classes(kit.label(node.value, "body", weight="medium", wrap=False, align="center"),
                                 "h-tabular")
        self.value.set_size_request(62, -1)
        box = kit.hbox(self.less, self.value, self.more, spacing=4)
        self._set(node)
        return box

    def _set(self, node):
        self.value.set_text(node.value)
        kit.spoken(self.value, f"{node.label}, {node.value}")
        self.less.set_sensitive(node.less is not None)
        self.more.set_sensitive(node.more is not None)

    def update(self, node):
        self._set(node)
        return True


class _Field(Piece):
    """The text lives in the model's drafts. It is loaded when the field is made and again
    when `reset` goes up, never on an ordinary redraw."""

    def make(self, node):
        self.field = kit.Field(node.label, node.placeholder, self.act.draft(node.id), multiline=node.multiline,
                               secret=node.secret, return_submits=not node.multiline,
                               changed=lambda text: self.act(("draft", self.node.id), text),
                               submitted=lambda _t: self.node.submit and self.act(self.node.submit))
        if not node.wide and not node.multiline:
            self.field.set_size_request(230, -1)
        if not node.show_label and not node.help:
            return self._filling(node, self.field)
        return self._filling(node, kit.vbox(kit.label(node.label, "body", tone="secondary") if node.show_label else None, self.field,
                        kit.label(node.help, "footnote", tone="muted") if node.help else None, spacing=4))

    @staticmethod
    def _filling(node, widget):
        return kit.classes(widget, FILLS) if node.wide else widget

    def update(self, node):
        same = (node.label, node.secret, node.multiline, node.help, node.show_label, node.wide)
        if same != (self.node.label, self.node.secret, self.node.multiline, self.node.help, self.node.show_label,
                    self.node.wide):
            return False
        if node.placeholder != self.node.placeholder:
            self.field.set_placeholder(node.placeholder)
        if node.reset != self.node.reset:
            self.field.set_text(self.act.draft(node.id))
        return True


class _Progress(Piece):
    def make(self, node):
        self.bar = kit.Progress(node.fraction, name=node.label or "Progress")
        self.bar.set_size_request(110, -1)
        self.words = kit.label(node.label, "body", tone="secondary", wrap=False)
        self.words.set_visible(bool(node.label))
        return kit.hbox(self.words, self.bar, spacing=8)

    def update(self, node):
        self.bar.set_fraction(node.fraction)
        self.words.set_text(node.label)
        self.words.set_visible(bool(node.label))
        return True


class _Spinner(Piece):
    def make(self, node):
        return kit.working(node.label)

    def update(self, node):
        self.widget.words.set_text(node.label)
        return True


class _Keys(Piece):
    def make(self, node):
        box = kit.hbox(*(Gtk.Label(label=key, css_classes=["pg-key"]) for key in node.keys), spacing=4)
        return kit.spoken(box, " + ".join(node.keys))


class _Level(Piece):
    def make(self, node):
        self.bar = kit.Progress(node.value, name=node.label)
        self.bar.set_size_request(90, -1)
        return self.bar

    def update(self, node):
        self.bar.set_fraction(node.value)
        return True


# --- rows and cards

class _Row(Piece):
    def make(self, node):
        self.title = kit.label(node.title, "callout", weight="medium")
        self.detail = kit.label(node.detail, "body", tone=TONE[node.tone])
        self.detail.set_visible(bool(node.detail))
        words = kit.vbox(self.title, self.detail, spacing=2)
        words.set_valign(Gtk.Align.CENTER)
        if node.icon:
            words.set_hexpand(True)
            words = kit.hbox(kit.icon(node.icon, 15, "secondary"), words, spacing=10)
        self.controls = None
        content = words
        if node.controls:
            row = Wrap(align="start" if node.under else "end")
            self.controls = Pieces(row, self.act)
            self.controls.show(node.controls)
            content = Beside(words, row, always_under=node.under)
        if node.action is None:
            return kit.vbox(content, css="pg-cell")
        words.set_hexpand(True)
        line = kit.hbox(content, kit.icon("chevron-right", 11, "muted"), spacing=8)
        press = Gtk.Button(child=line, css_classes=["pg-cell"])
        press.set_cursor_from_name("pointer")
        press.connect("clicked", lambda _b: self.act(self.node.action))
        return kit.spoken(press, node.title, node.detail)

    def update(self, node):
        before = self.node
        if (bool(node.controls), node.icon, node.under, node.action is None) != (
                bool(before.controls), before.icon, before.under, before.action is None):
            return False
        self.title.set_text(node.title)
        self.detail.set_text(node.detail)
        self.detail.set_visible(bool(node.detail))
        if node.tone != before.tone:
            self.detail.remove_css_class(f"h-{TONE[before.tone]}")
            self.detail.add_css_class(f"h-{TONE[node.tone]}")
        if self.controls:
            self.controls.show(node.controls)
        if node.action is not None:
            kit.spoken(self.widget, node.title, node.detail)
        return True


class _Note(Piece):
    def make(self, node):
        widget = kit.label(node.text, "footnote", tone=TONE[node.tone])
        return kit.vbox(widget, css="pg-note")


class _Confirm(Piece):
    """Its Yes counts only once the question has been in sight for SETTLE_SECONDS and hasn't moved since,
    so a press meant for what was there before can't answer it. The model decides (`confirm_yes`)."""

    def make(self, node):
        line = Wrap()
        self.buttons = Pieces(line, self._press)
        self.buttons.show((node.yes, node.no))
        box = kit.vbox(kit.label(node.title, "callout", weight="medium"),
                       kit.label(node.message, "body", tone="secondary"), line, spacing=8, css="pg-cell")
        # The question is on screen to be answered: the safe answer has the keyboard.
        box.connect("map", lambda _b: GLib.idle_add(self._focus))
        self._cancel: Callable[[], None] = lambda: None
        box.connect("unrealize", lambda _b: self._cancel())
        live = getattr(self.act, "confirms", None)
        if live is not None:
            live.add(self)
        self.widget = box
        self.arm()
        return box

    def arm(self) -> None:
        """Wait again from the next time it is painted: it is new, has moved, or came back into sight."""
        self._cancel()
        self.act(("confirm_moved",))
        self._cancel = kit.when_settled(self.widget, [self.buttons.drawn[0][1].widget], SETTLE_SECONDS,
                                        lambda: self.act(("confirm_drawn", self.node.title)))

    def _press(self, action: tuple, *value: Any) -> None:
        if action == self.node.yes.action:
            self.act(("confirm_yes", self.node.title, action, *value))
        else:
            self.act(action, *value)

    def _focus(self):
        self.buttons.drawn[-1][1].widget.grab_focus()
        return GLib.SOURCE_REMOVE


class _Controls(Piece):
    def make(self, node):
        if node.align == "spread":
            box = Gtk.CenterBox(hexpand=True)
            left, right = Wrap(), Wrap(align="end")
            box.set_start_widget(left)
            box.set_end_widget(right)
            self.ends = (Pieces(left, self.act), Pieces(right, self.act))
        else:
            box = Wrap(align=node.align)
            self.ends = (Pieces(box, self.act),)
        self._show(node)
        return box

    def _show(self, node):
        if node.align == "spread":
            self.ends[0].show(node.items[:1])
            self.ends[1].show(node.items[1:])
        else:
            self.ends[0].show(node.items)

    def update(self, node):
        if node.align != self.node.align:
            return False
        self._show(node)
        return True


class _Card(Piece):
    """Cells with a hairline between them. A note belongs to the row above it."""

    def make(self, node):
        self.box = kit.vbox(css="pg-card")
        self.list = Pieces(_CardBox(self.box), self.act)
        self.list.show(node.rows)
        self.list.box.tidy()
        return self.box

    def update(self, node):
        self.list.show(node.rows)
        self.list.box.tidy()
        return True


class _CardBox:
    """Lets `Pieces` treat a card as a box of its nodes while each child sits in a holder with
    its hairline."""

    def __init__(self, box: Gtk.Box):
        self.box = box
        self.holders: dict[Gtk.Widget, Gtk.Box] = {}

    def append(self, child: Gtk.Widget) -> None:
        holder = kit.vbox()
        holder.line = kit.divider()
        holder.append(holder.line)
        cell = child
        if not (child.has_css_class("pg-cell")):
            cell = kit.vbox(child, css="pg-cell")
            holder.cell = cell
        holder.append(cell)
        holder.is_note = child.has_css_class("pg-note")
        self.holders[child] = holder
        self.box.append(holder)

    def remove(self, child: Gtk.Widget) -> None:
        self.box.remove(self.holders.pop(child))

    def reorder_child_after(self, child: Gtk.Widget, sibling: Gtk.Widget | None) -> None:
        self.box.reorder_child_after(self.holders[child], self.holders[sibling] if sibling else None)

    def tidy(self) -> None:
        holder, first = self.box.get_first_child(), True
        while holder is not None:
            holder.line.set_visible(not first and not holder.is_note)
            if holder.is_note and not first:
                kit.classes(holder.cell, "after-row")
            first, holder = False, holder.get_next_sibling()


class _Group(Piece):
    def make(self, node):
        body = kit.vbox(spacing=10)
        self.list = Pieces(body, self.act)
        self.list.show(node.blocks)
        return kit.vbox(kit.section(node.title) if node.title else None, body, spacing=6)

    def update(self, node):
        if node.title != self.node.title:
            return False
        self.list.show(node.blocks)
        return True


class _More(Piece):
    def make(self, node):
        body = kit.vbox(spacing=8)
        self.list = Pieces(body, self.act)
        self.list.show(node.blocks)
        return kit.Disclosure(node.title, body, open=node.open,
                              changed=lambda is_open: self.act(self.node.action, is_open))

    def update(self, node):
        if node.title != self.node.title:
            return False
        self.list.show(node.blocks)
        self.widget._set(node.open) if node.open != self.widget.is_open else None
        return True


# --- words and chat

class _Text(Piece):
    def make(self, node):
        if node.style == "title":
            return kit.heading(node.text, "title")
        tone = "primary" if node.tone == "plain" and node.style != "footnote" else TONE[node.tone]
        return kit.label(node.text, ROLES[node.style], tone=tone, mono=node.style == "mono",
                         weight="semibold" if node.style == "heading" else "", selectable=node.selectable)

    def update(self, node):
        if (node.style, node.tone, node.selectable) != (self.node.style, self.node.tone, self.node.selectable):
            return False
        self.widget.set_text(node.text)
        return True


class _Markdown(Piece):
    def make(self, node):
        from ...kit.markdown import Markdown
        widget = Markdown(node.text, open_link=lambda url: self.act(("open_link", url)))
        return widget

    def update(self, node):
        self.widget.set_text(node.text)
        return True


class _Bubble(Piece):
    def make(self, node):
        mine = node.who == "me"
        if mine:
            self.words = kit.label(node.text, "reading", selectable=True)
            body = kit.vbox(self.words, css="h-bubble")
            body.set_halign(Gtk.Align.END)
            body.set_margin_start(48)
        else:
            self.words = _Markdown(spec.Markdown(node.text, node.streaming), self.act)
            body = self.words.widget
        self.wait = kit.working("Writing…")
        self.wait.set_visible(node.streaming and not node.text)
        self.note = kit.label(node.note, "footnote", tone="muted")
        self.note.set_visible(bool(node.note))
        line = Wrap(align="end" if mine else "start")
        self.controls = Pieces(line, self.act)
        self.controls.show(node.controls)
        return kit.vbox(body, self.wait, self.note, line, spacing=4)

    def update(self, node):
        if node.who != self.node.who:
            return False
        if node.text != self.node.text:
            self.words.set_text(node.text) if node.who == "me" else self.words.update(
                spec.Markdown(node.text, node.streaming))
        self.wait.set_visible(node.streaming and not node.text)
        self.note.set_text(node.note)
        self.note.set_visible(bool(node.note))
        self.controls.show(node.controls)
        return True


class _Composer(Piece):
    def make(self, node):
        self.field = kit.Field(node.placeholder, node.placeholder, self.act.draft(node.id), role="reading",
                               multiline=True, changed=self._typed, submitted=lambda _t: self._send())
        self.button = kit.icon_button("arrow-up", "Send", self._press, style="send", size=28)
        self._set(node)
        return kit.hbox(self.field, self.button, spacing=8)

    def _typed(self, text):
        self.act(("draft", self.node.id), text)
        self._set(self.node)

    def _send(self):
        if self.node.enabled and self.node.stop is None and self.act.draft(self.node.id).strip():
            self.act(self.node.send)

    def _press(self):
        self.act(self.node.stop) if self.node.stop else self._send()

    def _set(self, node):
        self.button.set_icon("stop" if node.stop else "arrow-up")
        self.button.set_tip("Stop" if node.stop else "Send")
        self.button.set_sensitive(bool(node.stop) or (node.enabled and bool(self.act.draft(node.id).strip())))

    def update(self, node):
        if node.placeholder != self.node.placeholder:
            self.field.set_placeholder(node.placeholder)
        if node.reset != self.node.reset:
            self.field.set_text(self.act.draft(node.id))
        self._set(node)
        return True


# --- the rest

class _Steps(Piece):
    def make(self, node):
        box = Wrap(spacing=2)
        for index, name in enumerate(node.names):
            step = Gtk.Button(label=name, css_classes=["pg-step"], sensitive=node.action is not None)
            kit.toggle_class(step, "now", index == node.now)
            kit.toggle_class(step, "done", index in node.done and index != node.now)
            state = "current step" if index == node.now else "done" if index in node.done else ""
            kit.spoken(step, f"{name}, {state}" if state else name)
            step.connect("clicked", lambda _b, i=index: self.act(self.node.action, i))
            box.append(step)
        return box


class _Tabs(Piece):
    def make(self, node):
        self.strip = kit.Segmented(list(node.options), node.chosen, lambda v: self.act(self.node.action, v),
                                   name="Sections")
        return self.strip

    def update(self, node):
        if node.options != self.node.options:
            return False
        self.strip.select(node.chosen)
        return True


class _Qr(Piece):
    """The service sends the finished code as rows of 0 and 1."""

    def make(self, node):
        rows = node.text.split()
        area = Gtk.DrawingArea(content_width=190, content_height=190, halign=Gtk.Align.CENTER)

        def draw(_area, cr, width, height):
            count = len(rows) + 8           # four modules of quiet border on every side
            side = min(width, height) // count
            off = (min(width, height) - side * count) / 2 + side * 4
            cr.set_source_rgb(1, 1, 1)
            cr.paint()
            cr.set_source_rgb(0, 0, 0)
            for y, line in enumerate(rows):
                for x, bit in enumerate(line):
                    if bit == "1":
                        cr.rectangle(off + x * side, off + y * side, side, side)
            cr.fill()
        area.set_draw_func(draw)
        return kit.spoken(area, node.label)


class _Empty(Piece):
    def make(self, node):
        line = Wrap(align="center")
        Pieces(line, self.act).show(node.controls)
        return kit.empty_state(node.title, node.detail, icon_name=node.icon, action=line if node.controls else None)


PIECES: dict[type, type[Piece]] = {
    spec.Button: _Button, spec.Switch: _Switch, spec.Chips: _Chips, spec.Toggles: _Toggles,
    spec.Dropdown: _Dropdown, spec.Stepper: _Stepper, spec.Field: _Field, spec.Progress: _Progress,
    spec.Spinner: _Spinner, spec.Keys: _Keys, spec.Level: _Level, spec.Row: _Row, spec.Note: _Note,
    spec.Confirm: _Confirm, spec.Controls: _Controls, spec.Card: _Card, spec.Group: _Group, spec.More: _More,
    spec.Text: _Text, spec.Markdown: _Markdown, spec.Bubble: _Bubble, spec.Composer: _Composer,
    spec.Steps: _Steps, spec.Tabs: _Tabs, spec.Qr: _Qr, spec.Empty: _Empty,
}


# --- the page

class _Act:
    """What the pieces call: the model's `act` and its drafts."""

    def __init__(self, ctx: Any, model: spec.Model):
        self.ctx, self.model = ctx, model
        self.confirms: set = set()          # the questions on screen, to wait again after a move

    def __call__(self, action: tuple, *value: Any) -> None:
        self.model.act(action, *value)

    def draft(self, name: str) -> str:
        return self.model.draft(name)


class Mounted(Gtk.Box):
    """A page: its top and bottom stay, its body scrolls. Redraws at most once a frame."""

    __gtype_name__ = "HarborPagesMounted"

    def __init__(self, ctx: Any, model: spec.Model):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        theme.add_css("pages", _css)
        self.ctx, self.model = ctx, model
        act = _Act(ctx, model)
        self.tops, self.bodies, self.bottoms = (kit.vbox(spacing=10) for _ in range(3))
        self.parts = [Pieces(box, act) for box in (self.tops, self.bodies, self.bottoms)]
        self.scroller = kit.scroll(self.bodies)
        kit.pack(self, self.tops, Body(self.scroller, self.bodies), self.bottoms)
        self._due = False
        self._follow = False
        self._at_end = True
        bar = self.scroller.get_vadjustment()
        bar.connect("value-changed", self._scrolled)
        bar.connect("changed", self._grew)
        model.on_change(self._later)
        self._act = act
        ctx.events.on("moved", lambda _event: self._rearm())
        ctx.on_show(self._rearm)
        self.draw()

    def _rearm(self) -> None:
        for confirm in list(self._act.confirms):
            if confirm.widget.get_root() is None:       # taken off the page: a changed question is made anew
                self._act.confirms.discard(confirm)
            else:
                confirm.arm()

    def _later(self) -> None:
        if not self._due:
            self._due = True
            GLib.idle_add(self._now, priority=GLib.PRIORITY_HIGH_IDLE + 15)

    def _now(self) -> bool:
        self._due = False
        self.draw()
        return GLib.SOURCE_REMOVE

    def draw(self) -> None:
        view = self.model.view()
        self._follow = view.follow
        for part, nodes in zip(self.parts, (view.top, view.body, view.bottom)):
            part.show(nodes)
            part.box.set_visible(bool(nodes))
        self.ctx.resize()

    # A chat keeps its end in sight unless the person scrolled up to read.
    def _scrolled(self, bar) -> None:
        self._at_end = bar.get_value() >= bar.get_upper() - bar.get_page_size() - 24

    def _grew(self, bar) -> None:
        if self._follow and self._at_end:
            bar.set_value(bar.get_upper() - bar.get_page_size())


def mount(ctx: Any, model: spec.Model) -> Gtk.Widget:
    return Mounted(ctx, model)
