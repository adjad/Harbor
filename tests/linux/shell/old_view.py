"""Ask on a real display: what a person presses and sees, with a fake service."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GdkPixbuf, Gtk  # noqa: E402

from harbor_shell.kit import shot, theme, widgets as w  # noqa: E402
from harbor_shell.kit.fake import FakeContext  # noqa: E402
from harbor_shell.pages.ask import PAGE, attachments, preview  # noqa: E402

assert Gtk.init_check()
look = theme.install(portal=False)
look.set(reduced_motion=True)


@pytest.fixture
def view():
    ctx = FakeContext(PAGE)
    preview._ready(ctx)
    ctx.api.reply("POST", "/agent/approve", {"ok": True})
    ctx.api.reply("POST", "/assistant/send_message_draft", {"ok": True, "result": "Sent"})
    made = PAGE.build(ctx)
    window = Gtk.Window(child=w.Pinned(w.vbox(made, css="harbor h-surface"), 640), decorated=False)
    window.present()
    ctx.show()
    shot.settle(150)
    made.window = window
    yield made
    window.destroy()


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def words(widget) -> str:
    return "\n".join(x.get_text() for x in walk(widget) if isinstance(x, Gtk.Label) and x.get_mapped())


def press(widget, title: str) -> None:
    from gi.repository import GLib
    t0 = GLib.get_monotonic_time(); now = lambda: (GLib.get_monotonic_time() - t0) // 1000
    log = []; clock = widget.window.get_frame_clock(); made = widget
    was = made._draw
    def draw():
        a = now(); was(); log.append(f"draw {a}-{now()}")
    made._draw = draw
    clock.connect("before-paint", lambda *_: log.append(f"frame {now()}")); clock.connect("after-paint", lambda *_: log.append(f"end {now()}"))
    found = [b for b in walk(widget) if isinstance(b, Gtk.Button) and b.get_mapped() and (
        getattr(b, "text_label", None) and b.text_label.get_label() == title or b.get_tooltip_text() == title)]
    assert len(found) == 1, f"{title}: {len(found)} buttons"
    found[0].emit("clicked"); log.append(f"clicked {now()}")
    shot.settle(150)
    print("\nPROBE", log[:14], "ended", now(), flush=True)


def ask(view, text, *events):
    view.model.box = text
    view.model.submit()
    view.ctx.api.streams[-1].send(*events)
    shot.settle(200)
    return view.ctx.api.streams[-1]


def test_the_box_has_the_keyboard_and_a_suggestion_is_sent(view):
    assert view.window.get_focus() is view.composer.field.view
    assert "Hi, Sam." in words(view)
    press(view, "What's due this week?")
    assert view.ctx.api.sent("STREAM", "/agent")[0]["prompt"] == "What's due this week?"
    assert "What's due this week?" in words(view.talk)


def test_typing_enables_send_and_an_answer_shows_stop(view):
    assert not view.composer.send.get_sensitive()
    view.composer.field.buffer.set_text("hello")
    shot.settle(150)
    assert view.composer.send.get_sensitive() and "typed" in view.ctx.holds
    view.composer.send.emit("clicked")
    shot.settle(150)
    assert view.composer.field.text == "" and "answer" in view.ctx.holds
    press(view, "Stop")
    assert view.ctx.api.streams[-1].cancelled and "Stopped." in words(view.talk)


def test_an_answer_is_written_once_and_its_details_open(view):
    stream = ask(view, "hi", preview.ROUTED, {"type": "delta", "text": "Hello **there"})
    assert words(view.talk).count("Hello") == 1 and "**" not in words(view.talk)
    stream.send({"type": "delta", "text": "**."}, {"type": "done"})
    stream.finish()
    shot.settle(200)
    assert words(view.talk).count("Hello") == 1
    assert "harbor-local" not in words(view.talk)
    press(view, "Details")
    assert "harbor-local" in words(view.talk)
    press(view, "Copy")
    assert view.ctx.copied == ["Hello **there**."]


@pytest.mark.parametrize("title, approved, scope", [("Deny", False, "once"), ("Allow once", True, "once"),
                                                   ("Always allow", True, "always")])
def test_an_approval_waits_for_a_press_and_sends_that_answer(view, title, approved, scope):
    ask(view, "move it", preview.ROUTED,
        {"type": "confirm", "id": "a", "request_id": "r", "tool": "move_file", "grantable": True,
         "scope_hint": "~/Notes", "reason": "Harbor wants to move 1 file.", "preview": "~/Notes/a.md"})
    assert view.ctx.asked_for == ["Harbor needs your approval."]
    assert "~/Notes/a.md" in words(view) and "on ~/Notes" in words(view)
    assert view.ctx.api.sent("POST", "/agent/approve") == []
    press(view, title)
    sent = view.ctx.api.sent("POST", "/agent/approve")
    assert [(s["approved"], s["scope"], s["action_id"]) for s in sent] == [(approved, scope, "a")]


def test_a_drafted_text_goes_only_when_send_is_pressed(view):
    ask(view, "tell Priya", {"type": "message_draft", "to": "Priya", "text": "Running late"}, {"type": "done"})
    assert view.ctx.api.sent("POST", "/assistant/send_message_draft") == []
    press(view, "Edit")
    card = view.draft_slot.get_first_child()
    card.field.buffer.set_text("Running ten minutes late")
    press(view, "Done")
    press(card, "Send")
    assert view.ctx.api.sent("POST", "/assistant/send_message_draft") == [
        {"to": "Priya", "text": "Running ten minutes late"}]
    assert "Message sent" in words(view)


def test_a_picture_is_made_small_and_sent_as_jpeg(view, tmp_path):
    big = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 3200, 1600)
    big.fill(0x3366CC80)
    big.savev(str(tmp_path / "boat.png"), "png", [], [])
    view._files([str(tmp_path / "boat.png")])
    for _ in range(50):
        shot.settle(100)
        if not view.model.reading:
            break
    assert view.model.attachment.label == "boat.png"
    data = view.model.attachment.fields["image"]
    assert data.startswith("data:image/jpeg;base64,/9j/")
    again = attachments.load(str(tmp_path / "boat.png"))
    assert again.fields["image"] == data


def test_up_brings_back_the_last_question(view):
    ask(view, "first question", {"type": "delta", "text": "ok"}, {"type": "done"})
    assert view.composer._key(None, Gdk.KEY_Up, 0, Gdk.ModifierType(0))
    assert view.composer.field.text == "first question"


def test_retry_is_offered_only_when_the_service_is_down(view):
    assert "Ready" in words(view) and not view.retry.get_visible()
    view.ctx.events.emit("service", state="down", detail="")
    shot.settle(150)
    press(view, "Retry")
    assert view.ctx.shell.restarts == 1


def test_every_button_has_a_name_for_a_screen_reader(view):
    ask(view, "hi", preview.ROUTED, {"type": "delta", "text": "ok"}, {"type": "done"})
    for button in (b for b in walk(view) if isinstance(b, Gtk.Button)):
        assert button.get_tooltip_text() or getattr(button, "text_label", None) or any(
            isinstance(x, Gtk.Label) and x.get_text() for x in walk(button))
