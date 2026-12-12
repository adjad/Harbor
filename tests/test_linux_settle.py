"""Presses that can't be taken back wait until their button has been in sight (pages/day/settle.py), who a reply
goes to is written out, and a draft keeps its field while Send changes.

No display and no GTK here: the widget code runs over stand-ins that remember what was drawn, with a clock the
test moves. tests/linux/today/check_brief.py and check_day.py press the same buttons on a real display.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

WAIT = 0.3          # written out: a shorter wait in the app must fail here


class Plain:
    """A GTK class: it can be subclassed, and takes any call."""

    def __init__(self, *_args, **_kwargs):
        pass

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return MagicMock()


class Button:
    def __init__(self, title, on_click, enabled):
        self.title, self.on_click, self.enabled = title, on_click, enabled

    def press(self):
        if self.enabled:
            self.on_click()


class Field:
    """A text field: `type` is what the person's keys do."""

    def __init__(self, text, changed=None, submitted=None):
        self.text, self.changed, self.submitted = text, changed, submitted
        self.view = SimpleNamespace(has_focus=lambda: self.focused)
        self.focused, self.sensitive = False, True

    def set_text(self, text):
        self.text = text

    def set_sensitive(self, on):
        self.sensitive = on

    def type(self, text):
        self.focused, self.text = True, text
        self.changed(text)


class Screen:
    """What the page drew, and the clock. `seen()` is the moment the watched button is really on screen."""

    def __init__(self, load):
        self.time = 0.0
        self.labels, self.buttons, self.fields, self.waits = [], [], [], []
        self.ctx = SimpleNamespace(events=load("harbor_shell.kit.fake").FakeEvents())
        self.load = load

    def settle(self):
        return self.load("harbor_shell.pages.day.settle").Settle(self.ctx, lambda: self.time)

    def when_settled(self, widget, buttons, seconds, painted):
        wait = SimpleNamespace(widget=widget, seconds=seconds, painted=painted, stopped=False)
        self.waits.append(wait)
        return lambda: setattr(wait, "stopped", True)

    def label(self, text, *_args, **how):
        self.labels.append((text, how))
        return MagicMock()

    def button(self, title, on_click=None, *_args, enabled=True, **_how):
        self.buttons.append(Button(title, on_click, enabled))
        return self.buttons[-1]

    def field(self, _name, _placeholder="", text="", *_args, changed=None, submitted=None, **_how):
        self.fields.append(Field(text, changed, submitted))
        return self.fields[-1]

    def last(self, title):
        return [b for b in self.buttons if b.title == title][-1]

    def seen(self):
        [wait] = [x for x in self.waits if not x.stopped]
        wait.painted()

    def check_waits(self, title, sent):
        """Pressing `title` does nothing until it has been in sight for the whole wait, then once each."""
        button = self.last(title)
        assert [x.widget for x in self.waits if not x.stopped] == [button], "it looks as if it waits"
        button.press()
        self.time += 10
        button.press()
        assert not sent, f"{title} counted before it was ever in sight"
        self.seen()
        button.press()
        self.time += WAIT - 0.01
        button.press()
        assert not sent, f"{title} counted too soon"
        self.time += 0.02
        button.press()
        assert len(sent) == 1
        self.ctx.events.emit("moved")
        button.press()
        self.time += 10
        button.press()
        assert len(sent) == 1, f"{title} counted after the page moved, before it was in sight again"
        self.seen()
        self.time += WAIT + 0.01
        button.press()
        assert len(sent) == 2


@pytest.fixture
def screen(monkeypatch):
    """The pages over the stand-ins. Every module they load is forgotten afterwards, so no other test sees one."""
    ours = lambda name: name.split(".")[0] in ("harbor_shell", "gi", "cairo")  # noqa: E731
    before = {name: module for name, module in sys.modules.items() if ours(name)}
    for name in before:
        del sys.modules[name]
    toolkit = MagicMock()
    for name in ("Box", "Widget", "Button", "Label", "Fixed", "Window", "Popover", "FlowBox", "LayoutManager"):
        setattr(toolkit.Gtk, name, type(name, (Plain,), {}))
    sys.modules.update({"cairo": MagicMock(), "gi": MagicMock(), "gi.repository": toolkit})
    try:
        made = Screen(importlib.import_module)
        widgets = importlib.import_module("harbor_shell.kit.widgets")
        for name in ("when_settled", "label", "button"):
            monkeypatch.setattr(widgets, name, getattr(made, name))
        monkeypatch.setattr(widgets, "Field", made.field)
        for name in ("hbox", "vbox", "card", "icon", "working", "spoken", "classes", "clear", "spacer", "divider",
                     "menu_button", "icon_button", "tag"):
            monkeypatch.setattr(widgets, name, MagicMock())
        yield made
    finally:
        for name in [name for name in sys.modules if ours(name)]:
            del sys.modules[name]
        sys.modules.update(before)


def test_one_button_waits_at_a_time_and_none_when_there_is_none(screen):
    settle, ran = screen.settle(), []
    do = settle.only(lambda *a: ran.append(a))
    screen.ctx.events.emit("moved")
    assert not screen.waits and not settle.over
    settle.watch("first")
    settle.watch("second")
    assert [x.stopped for x in screen.waits] == [True, False] and screen.waits[-1].seconds == WAIT
    screen.seen()
    screen.time = 1
    do("a", 2)
    assert ran == [("a", 2)]
    settle.watch(None)
    do("b")
    assert ran == [("a", 2)] and all(x.stopped for x in screen.waits)


def test_delete_in_a_reminders_question_waits(screen):
    """Cancel on a reminder is replaced by Keep and Delete: pressed twice, it must not delete."""
    from harbor_shell.pages.day import rows, shapes as s

    did = []
    row = s.Row(key="r", top="", bottom="", title="Call the bank", detail="", style="usual", question=(
        "Delete it?", s.Act("Keep", ("keep_reminder",)), s.Act("Delete", ("delete_reminder", "r"), danger=True)))
    rows.Drawing(did.append, screen.settle()).trailing(row)
    screen.check_waits("Delete", did)
    assert did == [("delete_reminder", "r")] * 2
    screen.ctx.events.emit("moved")
    screen.last("Keep").press()
    assert did[-1] == ("keep_reminder",), "Keep never waits"


def test_turning_on_the_daily_email_waits(screen):
    """It takes the place of "Review example email"."""
    from harbor_shell.pages.day import plan_rows, rows, shapes as s

    did, go = [], s.Act("Turn on daily email", ("email_enable",))
    form = s.Email(about="", state="", to=None, time=None, zone=None, lines=(), error="", refresh=s.Act("Refresh", ("x",)),
                   pause=None, go=go, example=s.Example("To ada@school.example", "Your plan", "Body", "", ""))
    drawing = rows.Drawing(did.append, screen.settle())
    plan_rows.PlanDrawing(drawing, screen.settle()).email(s.Act("Hide", ("x",)), form)
    screen.check_waits("Turn on daily email", did)
    assert did == [("email_enable",)] * 2


def test_send_under_a_cards_draft_waits_and_everyone_is_named(screen):
    from harbor_shell.pages.brief import ready_parts
    from harbor_shell.pages.brief.ready_shapes import Btn, Draft

    sent = []
    everyone = "TO  " + ", ".join(f"person.number.{n}@a-long-department-name.example.edu" for n in range(12))
    ready_parts.draft(Draft("card", "Hi", True, "", "", "", everyone, "", Btn("fire", "card", label="Send")),
                      lambda *a: sent.append(a), lambda *_: None, screen.settle())
    screen.check_waits("Send", sent)
    assert sent[0] == ("fire", "card", "")
    assert whole(screen, everyone)


def whole(screen, text) -> bool:
    """The words were drawn with as many lines as they need."""
    [how] = [how for words, how in screen.labels if words == text]
    return how.get("wrap", True) and not how.get("lines")


def view(**changes):
    from harbor_shell.pages.brief.ready_shapes import Btn, ReplyView

    text = changes.pop("text", "Hi Sam")
    send = Btn("reply_send", "t", label="Send", enabled=bool(text.strip()))
    return ReplyView(**{**dict(
        ref="t", header="REPLY · ME", subject="Re: Coffee", drafting=False, text=text, editable=True, status="", tone="bad",
        recipients=(("To", "sam@example.com"),), items=(Btn("reply_close", "t", label="Cancel"), send), send=send), **changes})


def test_send_in_a_reply_waits_and_so_does_control_return(screen):
    from harbor_shell.pages.brief.reply import ReplyBox

    sent = []
    box = ReplyBox(lambda *a: sent.append(a), lambda *_: None, screen.settle())
    box.show(view())
    screen.check_waits("Send", sent)
    screen.ctx.events.emit("moved")
    screen.fields[0].submitted("Hi Sam")
    assert len(sent) == 2
    screen.seen()
    screen.time += WAIT + 0.01
    screen.fields[0].submitted("Hi Sam")
    assert len(sent) == 3
    box.show(None)
    screen.time += 10
    screen.fields[0].submitted("Hi Sam")
    assert len(sent) == 3


def test_a_reply_names_everyone_it_goes_to(screen):
    from harbor_shell.pages.brief.reply import ReplyBox

    many = ", ".join(f"person.number.{n}@a-long-department-name.example.edu" for n in range(12))
    ReplyBox(lambda *_: None, lambda *_: None, screen.settle()).show(
        view(recipients=(("To", many), ("CC", many), ("BCC", many))))
    assert all(whole(screen, f"{name}  {many}") for name in ("To", "CC", "BCC"))


def test_the_draft_keeps_its_field_while_send_goes_and_comes_back(screen):
    from harbor_shell.pages.brief.reply import ReplyBox

    sent, typed = [], []
    box = ReplyBox(lambda *a: sent.append(a), lambda _ref, text: (typed.append(text), box.show(view(text=text))),
                   screen.settle())
    box.show(view())
    [field] = screen.fields
    field.type("")
    assert screen.fields == [field] and field.focused and not screen.last("Send").enabled
    field.submitted("")
    field.type("N")
    field.type("No")
    assert screen.fields == [field] and field.text == "No" and typed == ["", "N", "No"]
    assert screen.last("Send").enabled and not sent
    box.show(view(text="No", status="Sending…", editable=False))
    assert screen.fields == [field] and not field.sensitive
    field.focused = False
    box.show(view(text="Other words"))
    assert field.text == "Other words"
    box.show(view(ref="u"))
    assert len(screen.fields) == 2, "another email's reply has a field of its own"
