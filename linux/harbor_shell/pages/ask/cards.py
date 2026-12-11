"""The cards Ask shows in a conversation: an approval, a drafted text, and a problem report."""
from __future__ import annotations

from typing import Any, Callable

from ...kit import widgets as w
from ...kit.markdown_text import exact
from . import report, rules
from .model import AskModel, Confirm, Draft, Turn


def _preview(text: str, height: int) -> w.Gtk.Widget:
    words = w.label(exact(text), "footnote", tone="secondary", mono=True, selectable=True)
    return w.vbox(w.scroll(words, height), css="h-code")


PREVIEW_LIMIT = 400
"""Where the service cuts a preview (service/agent/approver.py), without saying so."""
CUT = "This is only the start. There may be more that isn't shown here."


def confirm_card(model: AskModel, card: Confirm) -> w.Gtk.Box:
    """Nothing runs until one of these is pressed. None of them starts with the keyboard on it."""
    deny = w.button("Deny", lambda: model.resolve(False, of=card))
    always = w.button("Always allow", lambda: model.resolve(True, True, of=card)) if card.grantable else None
    allow = w.button("Allow once", lambda: model.resolve(True, of=card), "primary")
    line = w.label(exact(rules.always_line(card.tool, card.scope)), "footnote", tone="muted") if card.grantable else None
    box = w.card(
        w.hbox(w.icon("shield", 14, "warn"), w.label(exact(card.reason), "callout", weight="semibold", expand=True)),
        _preview(card.preview, 220) if card.preview else None,
        w.label(CUT, "footnote", tone="warn") if len(card.preview) >= PREVIEW_LIMIT else None, line,
        w.hbox(w.spacer(), deny, always, allow), style="ready")
    w.spoken(box, exact(card.reason))
    box.focus_target = deny
    return box


def announcement(card: Confirm) -> str:
    choices = "Deny, Always allow, Allow once" if card.grantable else "Deny, Allow once"
    return f"Harbor needs your approval: {exact(card.reason).rstrip('.')}. Choices: {choices}."


class DraftCard(w.Gtk.Box):
    """A text Harbor wrote. It goes only when the person presses Send."""

    def __init__(self, model: AskModel, draft: Draft):
        super().__init__(orientation=w.Gtk.Orientation.VERTICAL, spacing=8, css_classes=["h-card"])
        self.model, self.draft = model, draft
        self.heading = w.label("Message draft", "callout", weight="semibold")
        to = w.label(f"To: {exact(draft.to) or 'choose a person first'}", "footnote", tone="muted", selectable=True)
        self.words = w.label(exact(draft.text), "reading", selectable=True)
        self.field = w.Field("Message", "Write the message", text=draft.text, role="body", multiline=True,
                             max_lines=10, return_submits=False, changed=self._typed)
        self.status = w.label("", "footnote", tone="secondary", expand=True)
        self.discard = w.button("Discard", model.discard_draft)
        self.edit = w.button("Edit", model.edit_draft)
        self.send = w.button("Send", model.send_draft, "primary")
        w.pack(self, w.hbox(w.icon("message", 14, "secondary"), self.heading), to,
               w.scroll(self.words, 220), self.field, w.hbox(self.status, self.discard, self.edit, self.send))
        self.update()

    def _typed(self, text: str) -> None:
        self.draft.text = text
        self.send.set_sensitive(self.draft.can_send)

    def update(self) -> None:
        d = self.draft
        was = self.field.get_visible()
        self.words.set_text(exact(d.text))
        self.words.get_ancestor(w.Gtk.ScrolledWindow).set_visible(not d.editing)
        self.field.set_visible(d.editing)
        if d.editing and not was:
            self.field.focus()
        self.heading.set_text("Message sent" if d.state == "sent" else "Message draft")
        self.status.set_text(d.status)
        for tone in ("secondary", "warn", "bad"):
            w.toggle_class(self.status, f"h-{tone}", tone == {"failed": "bad", "unknown": "warn"}.get(d.state, "secondary"))
        open_ = d.state in ("draft", "failed")
        w.set_title(self.discard, "Discard" if open_ else "Close")
        self.discard.set_sensitive(d.state != "sending")
        w.set_title(self.edit, "Done" if d.editing else "Edit")
        w.set_title(self.send, "Try again" if d.state == "failed" else "Send")
        self.edit.set_visible(open_)
        self.send.set_visible(open_)
        self.send.set_sensitive(d.can_send and bool(d.to))


def report_card(ctx: Any, turn: Turn, version: str, close: Callable[[], Any]) -> w.Gtk.Box:
    system = report.system_version()
    preview = w.label("", "footnote", tone="secondary", mono=True, selectable=True)
    status = w.label("", "footnote", tone="secondary", expand=True)

    def content() -> str:
        return report.text(report.payload(turn, note.text, system=system, version=version))

    def typed(_text: str = "") -> None:
        preview.set_text(content())

    def chosen(path: str | None) -> None:
        if path:
            problem = report.save(path, content())
            status.set_text(problem or "Saved. Read it before you share it.")
            w.set_title(cancel, "Cancel" if problem else "Done")
            share.set_visible(not problem)

    note = w.Field("What did you expect?", "What did you expect Harbor to do? (optional)", role="body",
                   multiline=True, max_lines=4, return_submits=False, changed=typed)
    cancel = w.button("Cancel", close)
    save = w.button("Save report…", lambda: ctx.save_file("Save report", "harbor-report.json", chosen), "primary")
    share = w.hbox(
        w.label("To share it, open an issue and attach the report yourself. Issues are public, so remove "
                "personal details first.", "footnote", tone="muted", expand=True),
        w.button("Open an issue on GitHub", lambda: ctx.open_uri(report.ISSUES)))
    share.set_visible(False)
    typed()
    return w.card(
        w.heading("Report a problem with this reply", "callout"), note,
        w.label("The report says how the reply was made. Your question, the answer and what tools returned are "
                "not in it. It is saved on this computer and never uploaded.", "footnote", tone="muted"),
        w.vbox(w.scroll(preview, 118), css="h-code"), w.hbox(status, cancel, save), share)
