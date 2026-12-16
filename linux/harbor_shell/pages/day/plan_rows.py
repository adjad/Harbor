"""Draws "Plan your day" from the values `planning.py` makes: the day and its hours, your tasks, the task
being written, and the daily email. Nothing here decides a word or a rule."""
from __future__ import annotations

from typing import Any, Callable

from gi.repository import GLib, Gtk

from ...kit import widgets as w
from . import shapes as s
from .settle import Settle


class PlanDrawing:
    def __init__(self, drawing: Any, settle: Settle):
        self.d, self.settle = drawing, settle

    def choice(self, c: s.Choice) -> Gtk.Widget:
        button = w.menu_button(c.label, lambda: self.d.items(c.options), style="chip", tip=c.tip)
        w.spoken(button, f"{c.tip}: {c.label}")
        button.set_sensitive(c.enabled and bool(c.options))
        return button

    def top(self, p: s.Planning, any_tasks: bool) -> list[Gtk.Widget | None]:
        bad = lambda text: w.label(text, "footnote", tone="bad") if text else None  # noqa: E731
        return [
            w.hbox(w.heading("Plan your day", "callout"), w.spacer(), self.choice(p.day)),
            w.hbox(w.label("Working hours", "small", tone="secondary", wrap=False), self.choice(p.start),
                   w.label("to", "small", tone="muted", wrap=False), self.choice(p.end), self.d.button(p.use, "chip"),
                   spacing=8),
            bad(p.hours_note),
            w.label("For this day only. Your usual hours are in Settings.", "footnote", tone="muted"),
            w.section("Your tasks"),
            None if any_tasks else w.label("Nothing here yet. Add your first task below.", "small", tone="muted"),
            bad(p.error)]

    def task(self, t: s.PlanTask) -> Gtk.Widget:
        failure = w.label(t.failure, "footnote", tone="bad", lines=2) if t.failure else None
        if t.undo is not None:
            return w.vbox(w.hbox(w.label(t.title, "small", tone="secondary", lines=2, expand=True),
                                 self.d.button(t.undo, "chip")), failure, spacing=2)
        title = w.label(t.title, "body", weight="medium", tone="secondary" if t.done else "primary", lines=2)
        if t.done:
            w.classes(title, "day-struck")
        words = w.vbox(title, w.label(t.detail, "footnote", tone="muted", lines=2), failure, spacing=1)
        words.set_hexpand(True)
        return w.hbox(words, *[self.d.button(a) for a in t.lengths], self.d.button(t.check),
                      self.d.more(t.menu, t.title), spacing=6)

    def editor(self, e: s.TaskEditor, title: str, changed: Callable[[str], Any]) -> list[Gtk.Widget | None]:
        field = w.Field("What the task is", "Study for an exam, finish a project…", title, changed=changed,
                        submitted=lambda _t: self.d.do(e.save.do))
        # Not `focus()`, which selects the title: the next key would replace it.
        GLib.idle_add(lambda: field.get_root() is not None and field.view.grab_focus_without_selecting() and False)
        due = [self.choice(c) for c in e.due or ()]
        return [
            w.divider(), w.label(e.heading, "callout", weight="semibold"),
            w.label(e.zone, "footnote", tone="muted") if e.zone else None, field,
            w.hbox(self.choice(e.kind), self.choice(e.minutes), self.choice(e.priority), spacing=8),
            w.hbox(w.label("Due", "small", tone="secondary", wrap=False) if due else None, *due, self.d.button(e.due_toggle),
                   spacing=8),
            w.hbox(w.label("Starts at", "small", tone="secondary", wrap=False) if e.pin else None,
                   self.choice(e.pin) if e.pin else None, self.d.button(e.pin_toggle), spacing=8),
            w.label(e.error, "footnote", tone="bad") if e.error else None,
            w.hbox(w.spacer(), self.d.button(e.cancel, "chip"), self.d.button(e.save, "chip"), spacing=8)]

    def email(self, toggle: s.Act, e: s.Email | None) -> list[Gtk.Widget | None]:
        self.settle.watch(None)
        if e is None:
            return [self.d.button(toggle, "chip")]
        parts: list[Gtk.Widget | None] = [
            w.divider(), w.hbox(w.label("Daily plan email", "callout", weight="semibold", expand=True),
                                self.d.button(toggle, "chip")),
            w.label(e.about, "small", tone="secondary"),
            w.label(e.state, "body", weight="medium") if e.state else None]
        if e.to is not None:
            parts += [w.hbox(w.label("To", "small", tone="secondary", wrap=False), self.choice(e.to), spacing=8),
                      w.hbox(w.label("Every day at", "small", tone="secondary", wrap=False), self.choice(e.time),
                             self.choice(e.zone), spacing=8)]
        parts += [self.d.line(line, "footnote") for line in e.lines]
        if e.error:
            parts.append(w.label(e.error, "footnote", tone="bad"))
        if e.example is not None:
            x = e.example
            body = w.label(x.body, "small")
            body.set_selectable(True)
            # All of it, with no scroll of its own: it is what the person agrees to.
            parts += [w.label(x.route, "small", tone="secondary"), w.label(x.subject, "body", weight="semibold"),
                      body, w.label(x.explanation, "footnote", tone="muted"),
                      w.label(x.refused, "footnote", tone="bad") if x.refused else None]
        # "Turn on" takes the place of "Review example email", so it waits a moment.
        go = self.d.button(e.go, "chip", self.settle if e.example is not None else None) if e.go else None
        if e.example is not None:
            self.settle.watch(go)
        parts.append(w.hbox(self.d.button(e.refresh, "chip"), self.d.button(e.pause, "chip") if e.pause else None,
                            w.spacer(), go, spacing=8))
        return parts
