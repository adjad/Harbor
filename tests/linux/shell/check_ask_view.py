"""Ask on a real display: what a person presses and sees, with a fake service."""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Graphene, Gtk  # noqa: E402

from harbor_shell.kit import shot, theme, widgets as w  # noqa: E402
from harbor_shell.kit.fake import FakeContext  # noqa: E402
from harbor_shell.pages.ask import PAGE, attachments, preview  # noqa: E402
from harbor_shell.pages.ask.model import Chat  # noqa: E402
from harbor_shell.pages.ask.rules import Attachment  # noqa: E402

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


def appears(widget, text: str) -> bool:
    """Text counts once GTK has drawn it, which on a busy computer takes longer than a fixed wait."""
    end = time.monotonic() + 10
    while text not in words(widget) and time.monotonic() < end:
        shot.settle(50)
    return text in words(widget)


def buttons(widget, title: str) -> list:
    return [b for b in walk(widget) if isinstance(b, Gtk.Button) and (
        getattr(b, "text_label", None) and b.text_label.get_label() == title or b.get_tooltip_text() == title)]


def press(widget, title: str) -> None:
    found = [b for b in buttons(widget, title) if b.get_mapped()]
    assert len(found) == 1, f"{title}: {len(found)} buttons"
    found[0].emit("clicked")
    shot.settle(150)


def press_at_once(widget, title: str):
    """As soon as there is such a button, before anybody can have read what it is for."""
    end = time.monotonic() + 10
    while not buttons(widget, title) and time.monotonic() < end:
        GLib.MainContext.default().iteration(False)
    button, = buttons(widget, title)
    button.emit("clicked")
    return button


def counts(view, card) -> bool:
    """Waits until a yes on `card` counts."""
    end = time.monotonic() + 10
    while not view.model._settled(card) and time.monotonic() < end:
        shot.settle(50)
    return view.model._settled(card)


def waits(button) -> bool:
    return button.has_css_class("waiting")


def becomes_ready(view, button, card) -> bool:
    """The button looks ready, and never before a press on it counts."""
    end = time.monotonic() + 10
    while waits(button) and time.monotonic() < end:
        GLib.MainContext.default().iteration(True)
    return not waits(button) and view.model._settled(card)


APPROVAL = {"type": "confirm", "id": "a", "request_id": "r", "tool": "move_file", "grantable": True,
            "scope_hint": "~/Notes", "reason": "Harbor wants to move 1 file.", "preview": "~/Notes/a.md"}


def ask(view, text, *events):
    view.model.box = text
    view.model.submit()
    view.ctx.api.streams[-1].send(*events)
    shot.settle(200)
    return view.ctx.api.streams[-1]


def test_the_box_has_the_keyboard_and_a_suggestion_is_sent(view):
    assert view.window.get_focus() is view.composer.field.view
    assert appears(view, "Hi, Sam.")
    press(view, "What's due this week?")
    assert view.ctx.api.sent("STREAM", "/agent")[0]["prompt"] == "What's due this week?"
    assert appears(view.talk, "What's due this week?")


def test_what_was_sent_is_in_the_very_next_frame(view):
    """The first frames on a new computer take a tenth of a second or more each."""
    seen = []
    view.model.box = "hello"
    view.queue_draw()
    view.window.get_frame_clock().connect("before-paint", lambda *_: seen.append(view.talk.get_visible()))
    view.model.submit()
    shot.settle(100)
    assert seen and seen[0]


def test_the_shortcut_shows_once_the_desktop_has_confirmed_it(view):
    keys = view.ctx.shell.keys
    ask_key = next(k for k in keys if k["id"] == "ask")
    ask_key.update(keys="Ctrl+Alt+Space", state="off")
    view.ctx.events.emit("hotkeys")
    assert not view.keys.get_visible()
    ask_key["state"] = "on"
    view.ctx.events.emit("hotkeys")
    assert appears(view, "Ctrl+Alt+Space")


def test_typing_enables_send_and_an_answer_shows_stop(view):
    assert not view.composer.send.get_sensitive()
    view.composer.field.buffer.set_text("hello")
    shot.settle(150)
    assert view.composer.send.get_sensitive() and "typed" in view.ctx.holds
    view.composer.send.emit("clicked")
    shot.settle(150)
    assert view.composer.field.text == "" and "answer" in view.ctx.holds
    press(view, "Stop")
    assert view.ctx.api.streams[-1].cancelled and appears(view.talk, "Stopped.")


def test_an_answer_is_written_once_and_its_details_open(view):
    stream = ask(view, "hi", preview.ROUTED, {"type": "delta", "text": "Hello **there"})
    assert appears(view.talk, "Hello") and words(view.talk).count("Hello") == 1 and "**" not in words(view.talk)
    stream.send({"type": "delta", "text": "**."}, {"type": "done"})
    stream.finish()
    shot.settle(200)
    assert words(view.talk).count("Hello") == 1
    assert "harbor-local" not in words(view.talk)
    press(view, "Details")
    assert appears(view.talk, "harbor-local")
    press(view, "Copy")
    assert view.ctx.copied == ["Hello **there**."]


@pytest.mark.parametrize("title, approved, scope", [("Deny", False, "once"), ("Allow once", True, "once"),
                                                   ("Always allow", True, "always")])
def test_an_approval_waits_for_a_press_and_sends_that_answer(view, title, approved, scope):
    ask(view, "move it", preview.ROUTED, APPROVAL)
    assert view.ctx.asked_for == ["Harbor needs your approval."]
    assert appears(view, "~/Notes/a.md") and appears(view, "on ~/Notes")
    assert view.ctx.api.sent("POST", "/agent/approve") == []
    assert counts(view, view.model.pending)
    press(view, title)
    sent = view.ctx.api.sent("POST", "/agent/approve")
    assert [(s["approved"], s["scope"], s["action_id"]) for s in sent] == [(approved, scope, "a")]


def test_an_approval_hides_nothing_about_what_it_approves(view):
    ask(view, "move it", preview.ROUTED,
        {"type": "confirm", "id": "a", "request_id": "r", "tool": "move_file", "reason": "Move <b>invoice\u202efdp.exe</b>",
         "preview": "ana@exa\u200cmple.com \u202e"})
    assert appears(view, "Move <b>invoice[U+202E]fdp.exe</b>") and appears(view, "ana@exa[U+200C]mple.com [U+202E]")


def test_a_long_preview_can_be_read_to_its_last_word_before_anything_is_allowed(view):
    """The service sends the whole action, however long it is."""
    long = "\n".join(f"{i}. Move ~/Notes/{i}.md to ~/Archive/{i}.md" for i in range(200)) + "\nand delete ~/Notes"
    assert len(long) > 8000
    ask(view, "move them", preview.ROUTED, {**APPROVAL, "preview": long})
    assert appears(view, "and delete ~/Notes")
    words, = [x for x in walk(view.card_slot) if isinstance(x, Gtk.Label) and "and delete" in x.get_text()]
    assert words.get_text() == long and not words.get_layout().is_ellipsized() and words.get_selectable()
    box = words.get_ancestor(Gtk.ScrolledWindow)
    bar = box.get_vadjustment()
    assert bar.get_upper() >= words.get_layout().get_pixel_size()[1] > bar.get_page_size()

    def bottom() -> float:
        return words.compute_point(box, Graphene.Point().init(0, words.get_height()))[1].y

    assert bottom() > box.get_height()
    assert box.child_focus(Gtk.DirectionType.TAB_FORWARD), "the keyboard reaches it too"
    box.emit("scroll-child", Gtk.ScrollType.END, False)
    for _ in range(40):
        shot.settle(50)
        if bottom() <= box.get_height():
            break
    assert bottom() <= box.get_height(), "its last line is in sight"
    assert view.ctx.api.sent("POST", "/agent/approve") == [] and buttons(view, "Allow once")[0].get_mapped()


@pytest.mark.parametrize("title", ["Allow once", "Always allow"])
def test_a_press_that_comes_with_an_approval_allows_nothing(view, title):
    view.model.box = "move it"
    view.model.submit()
    view.ctx.api.streams[-1].send(preview.ROUTED, APPROVAL)
    button = press_at_once(view, title)
    assert [waits(b) for b in buttons(view.card_slot, "Deny") + view.card_slot.get_first_child().yes] == [False, True, True]
    assert view.model.pending and view.ctx.api.sent("POST", "/agent/approve") == []
    while not button.get_width():           # its first layout comes with the next frame
        GLib.MainContext.default().iteration(True)
    assert waits(button)
    place = button.compute_bounds(view)[1]
    assert becomes_ready(view, button, view.model.pending)
    after = button.compute_bounds(view)[1]
    assert (place.get_width(), place.get_height()) == (after.get_width(), after.get_height())
    button.emit("clicked")
    assert len(view.ctx.api.sent("POST", "/agent/approve")) == 1


def test_a_press_that_comes_with_a_draft_sends_nothing(view):
    view.model.box = "tell Priya"
    view.model.submit()
    view.ctx.api.streams[-1].send({"type": "message_draft", "to": "Priya", "text": "Running late"}, {"type": "done"})
    button = press_at_once(view.draft_slot, "Send")
    assert waits(button) and not waits(buttons(view.draft_slot, "Discard")[0])
    assert view.model.draft.state == "draft" and view.ctx.api.sent("POST", "/assistant/send_message_draft") == []
    assert becomes_ready(view, button, view.model.draft)
    button.emit("clicked")
    assert len(view.ctx.api.sent("POST", "/assistant/send_message_draft")) == 1


def test_a_second_press_after_an_approval_does_not_send_the_draft_that_moved_up(view):
    ask(view, "tell Priya", {"type": "message_draft", "to": "Priya", "text": "Running late"}, {"type": "done"})
    ask(view, "move it", preview.ROUTED, APPROVAL)
    assert counts(view, view.model.pending) and counts(view, view.model.draft)
    yes, send = buttons(view.card_slot, "Allow once")[0], buttons(view.draft_slot, "Send")[0]
    yes.emit("clicked")
    while view.card_slot.get_visible():
        GLib.MainContext.default().iteration(True)
    send.emit("clicked")
    assert len(view.ctx.api.sent("POST", "/agent/approve")) == 1 and waits(send)
    assert view.ctx.api.sent("POST", "/assistant/send_message_draft") == []


def test_the_buttons_of_an_outdated_draft_do_nothing_and_say_so(view):
    ask(view, "tell Sam", {"type": "message_draft", "to": "Sam", "text": "To Sam"}, {"type": "done"})
    old = view.draft_slot.get_first_child()
    ask(view, "and Ana", {"type": "message_draft", "to": "Ana", "text": "To Ana"}, {"type": "done"})
    new = view.model.draft
    assert counts(view, new)
    for button in (old.send, old.edit, old.discard):
        before = len(view.ctx.notices)
        button.emit("clicked")
        assert view.ctx.notices[before:] == ["That draft isn't here any more. Nothing was done."]
    assert view.model.draft is new and new.state == "draft" and not new.editing
    assert view.ctx.api.sent("POST", "/assistant/send_message_draft") == []


def _away_and_back(view):
    view.ctx.hide()
    view.ctx.show()


@pytest.mark.parametrize("back", [_away_and_back, lambda view: view.ctx.events.emit("moved")], ids=["shown", "moved"])
def test_a_card_that_comes_back_into_sight_waits_again(view, back):
    ask(view, "tell Priya", {"type": "message_draft", "to": "Priya", "text": "Running late"}, {"type": "done"})
    ask(view, "move it", preview.ROUTED, APPROVAL)
    assert counts(view, view.model.pending) and counts(view, view.model.draft)
    back(view)
    press_at_once(view.card_slot, "Allow once")
    press_at_once(view.draft_slot, "Send")
    assert view.ctx.api.sent("POST", "/agent/approve") == []
    assert view.ctx.api.sent("POST", "/assistant/send_message_draft") == []
    assert counts(view, view.model.pending) and counts(view, view.model.draft)


def test_a_card_that_is_not_on_the_screen_never_settles(view):
    ask(view, "move it", preview.ROUTED, APPROVAL)
    view.window.set_visible(False)
    view.ctx.events.emit("moved")
    shot.settle(600)
    assert view.model.pending.drawn is None


def test_broken_text_never_keeps_an_approval_off_the_screen(view):
    """Half an emoji: GTK refuses it, and everything after it on the page used to be missing."""
    half = "\ud83d"
    view.model.box = "so " + half
    shot.settle(50)
    view._changed()
    view.model.submit()
    view.ctx.api.streams[-1].send(
        preview.ROUTED, {"type": "status", "text": half}, {"type": "reasoning", "text": "Thinking " + half},
        {"type": "tool_call", "name": "find " + half, "decision": "allow"}, {"type": "delta", "text": "Well " + half},
        {"type": "message_draft", "to": "Priya " + half, "text": "Hi " + half},
        {**APPROVAL, "reason": "Move " + half, "preview": "caf\udce9.txt", "scope_hint": half})
    assert appears(view, "Move [U+D83D]") and appears(view, "caf[U+DCE9].txt") and appears(view, "Hi \ufffd")
    assert counts(view, view.model.pending)
    press(view, "Allow once")
    assert len(view.ctx.api.sent("POST", "/agent/approve")) == 1
    view.ctx.api.streams[-1].send({"type": "error", "message": "Broken " + half, "detail": half})
    view.model.chats, view.model.title = [Chat("x", half)], half
    view.model.attach(Attachment("image", half + ".png", half, {}))
    view.ctx.events.emit("service", state="down", detail="Broken " + half)
    assert appears(view, "Broken \ufffd")


def test_the_next_question_leaves_a_draft_on_the_screen(view):
    ask(view, "tell Priya", {"type": "message_draft", "to": "Priya", "text": "Running late"}, {"type": "done"})
    ask(view, "and the weather?", {"type": "delta", "text": "Sunny."}, {"type": "done"})
    assert appears(view, "Sunny.") and appears(view.draft_slot, "Running late")
    assert counts(view, view.model.draft)
    press(view.draft_slot, "Discard")
    assert appears(view, "The text to Priya was discarded. It was not sent.")


def test_a_drafted_text_goes_only_when_send_is_pressed(view):
    ask(view, "tell Priya", {"type": "message_draft", "to": "Priya", "text": "Running late"}, {"type": "done"})
    assert view.ctx.api.sent("POST", "/assistant/send_message_draft") == []
    press(view, "Edit")
    card = view.draft_slot.get_first_child()
    card.field.buffer.set_text("Running ten minutes late")
    press(view, "Done")
    assert counts(view, view.model.draft)
    press(card, "Send")
    assert view.ctx.api.sent("POST", "/assistant/send_message_draft") == [
        {"to": "Priya", "text": "Running ten minutes late"}]
    assert appears(view, "Message sent")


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
    assert appears(view, "Ready") and not view.retry.get_visible()
    view.ctx.events.emit("service", state="down", detail="")
    shot.settle(150)
    press(view, "Retry")
    assert view.ctx.shell.restarts == 1


VAULT_OFF = {"pending": "off", "title": "Turn off the vault?", "yes": "Turn off", "no": "Not now",
             "text": "This moves your data out of the encrypted vault and can take minutes. Harbor starts when it's done."}


def vault_asks(view, question=VAULT_OFF):
    view.ctx.events.emit("service", state="down", detail=question["title"], vault_question=dict(question))


def test_the_vault_question_is_its_own_card_and_waits_before_a_press_counts(view):
    vault_asks(view)
    press_at_once(view.vault_slot, "Turn off")
    press_at_once(view.vault_slot, "Not now")
    assert view.ctx.shell.vault_answers == [], "pressed before anybody could read it"
    assert appears(view, "Turn off the vault?") and appears(view, VAULT_OFF["text"])
    assert not view.retry.get_visible() and view.state.get_text() == "Harbor is waiting for your answer"
    yes = buttons(view.vault_slot, "Turn off")[0]
    assert becomes_ready(view, yes, view.model.vault)
    press(view.vault_slot, "Not now")
    assert view.ctx.shell.vault_answers == [("no", "off")] and view.ctx.shell.downloads == 0


def test_a_click_meant_for_retry_never_answers_the_question_that_replaces_it(view):
    view.ctx.events.emit("service", state="down", detail="")
    shot.settle(150)
    retry = view.retry
    press(view, "Retry")
    vault_asks(view)
    retry.emit("clicked")                       # the second of a double click, on the same spot
    press_at_once(view.vault_slot, "Turn off")
    assert view.ctx.shell.vault_answers == [] and not retry.get_visible()
    assert buttons(view.vault_slot, "Turn off")[0] is not retry


def test_the_same_question_asked_again_gets_buttons_that_wait_again(view):
    vault_asks(view)
    assert counts(view, view.model.vault)
    old, = buttons(view.vault_slot, "Turn off")
    vault_asks(view)
    old.emit("clicked")                     # before the card is drawn again: meant for the last question
    end = time.monotonic() + 10
    while buttons(view.vault_slot, "Turn off") == [old] and time.monotonic() < end:
        GLib.MainContext.default().iteration(False)
    new, = buttons(view.vault_slot, "Turn off")
    assert new is not old
    new.emit("clicked")                     # as soon as it is there
    assert view.ctx.shell.vault_answers == []
    assert becomes_ready(view, new, view.model.vault)
    press(view.vault_slot, "Turn off")
    assert view.ctx.shell.vault_answers == [("yes", "off")]


def test_return_never_reaches_the_vaults_yes(view):
    vault_asks(view)
    assert counts(view, view.model.vault)
    view.composer.focus()
    view.model.box = ""
    view.composer._key(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0))
    window = view.get_root()
    assert window.get_default_widget() is None
    window.activate_default()                   # what Return does where nothing takes it
    shot.settle(150)
    assert not any(b.has_focus() for b in buttons(view.vault_slot, "Turn off") + buttons(view.vault_slot, "Not now"))
    assert view.ctx.shell.vault_answers == []


def test_a_new_question_gets_new_buttons_that_wait_again(view):
    vault_asks(view, {**VAULT_OFF, "pending": "on", "title": "Turn on the vault?", "yes": "Turn on"})
    assert counts(view, view.model.vault)
    vault_asks(view)
    press_at_once(view.vault_slot, "Turn off")
    assert view.ctx.shell.vault_answers == []
    assert becomes_ready(view, buttons(view.vault_slot, "Turn off")[0], view.model.vault)
    press(view.vault_slot, "Turn off")
    assert view.ctx.shell.vault_answers == [("yes", "off")]


PASSPHRASE = "invented-pass 7"
RECOVERY = "ABCD-EFGH-invented"


def vault_locked(view, needs="passphrase", recovery=True, detail="Enter your password file's passphrase.",
                 passphrase_too=False):
    view.ctx.events.emit("service", state="down", detail=detail,
                         vault_locked={"needs": needs, "recovery": recovery, "passphrase_too": passphrase_too})
    shot.settle(150)


def fields(view) -> list:
    return [f for f in walk(view.lock_slot) if isinstance(f, Gtk.PasswordEntry)]


def test_the_locked_vault_has_a_hidden_field_that_is_emptied_once_sent(view):
    vault_locked(view)
    field, = fields(view)
    hidden, = [t for t in walk(field) if isinstance(t, Gtk.Text)]
    assert not hidden.get_visibility() and appears(view, "Harbor's vault is locked")
    assert not view.retry.get_visible(), "Retry would only meet the same lock"
    field.set_text(PASSPHRASE)
    press_at_once(view.lock_slot, "Open")
    assert view.ctx.shell.unlocks == [], "pressed before anybody could read it"
    assert field.get_text() == PASSPHRASE, "kept, so the person can press again"
    assert becomes_ready(view, buttons(view.lock_slot, "Open")[0], view.model.lock)
    press(view.lock_slot, "Open")
    assert view.ctx.shell.unlocks == [("passphrase", PASSPHRASE)] and field.get_text() == ""


def test_return_in_the_field_sends_it_only_once_it_counts(view):
    vault_locked(view)
    field, = fields(view)
    field.set_text(PASSPHRASE)
    field.emit("activate")
    assert view.ctx.shell.unlocks == []
    assert counts(view, view.model.lock)
    field.emit("activate")
    assert view.ctx.shell.unlocks == [("passphrase", PASSPHRASE)] and field.get_text() == ""


def test_a_wrong_passphrase_gets_a_new_empty_box_that_waits_again(view):
    vault_locked(view)
    old, = fields(view)
    assert counts(view, view.model.lock)
    old.set_text(PASSPHRASE)
    vault_locked(view, recovery=False, detail="That passphrase didn't open the vault.")
    new, = fields(view)
    assert new is not old and new.get_text() == "" and appears(view, "That passphrase didn't open the vault.")
    new.set_text(PASSPHRASE)
    press_at_once(view.lock_slot, "Open")
    assert view.ctx.shell.unlocks == []
    assert not buttons(view.lock_slot, "Use the recovery key instead"), "Harbor didn't offer it this time"


def test_a_recovery_key_box_has_a_passphrase_field_only_when_harbor_asks_for_it(view):
    vault_locked(view, needs="recovery", recovery=False, detail="Enter your recovery key.")
    key, = fields(view)
    key.set_text(RECOVERY)
    assert becomes_ready(view, buttons(view.lock_slot, "Open")[0], view.model.lock)
    press(view.lock_slot, "Open")
    assert view.ctx.shell.unlocks == [("recovery", RECOVERY, None)] and key.get_text() == ""


def test_the_recovery_key_box_takes_the_key_and_the_password_files_passphrase(view):
    vault_locked(view)
    assert counts(view, view.model.lock)
    press(view.lock_slot, "Use the recovery key instead")
    key, passphrase = fields(view)
    key.set_text(RECOVERY)
    passphrase.set_text(PASSPHRASE)
    assert becomes_ready(view, buttons(view.lock_slot, "Open")[0], view.model.lock)
    press(view.lock_slot, "Open")
    assert view.ctx.shell.unlocks == [("recovery", RECOVERY, PASSPHRASE)]
    assert key.get_text() == "" and passphrase.get_text() == ""


def test_nothing_typed_into_the_box_is_said_anywhere_on_the_card(view):
    vault_locked(view)
    field, = fields(view)
    field.set_text(PASSPHRASE)
    assert counts(view, view.model.lock)
    press(view.lock_slot, "Open")
    assert PASSPHRASE not in words(view) and PASSPHRASE not in str(view.ctx.notices)


def test_the_listening_sign_says_when_hearing_runs_without_the_sandbox_and_only_while_the_microphone_is_open(view):
    sentence = "Invented: the hearing process runs without its sandbox <i>here</i>."
    view.ctx.api.reply("GET", "/voice/state", {"unsealed": {"hearing": sentence, "speaking": ""}})
    press(view, "Ask by voice")
    view.ctx.api.streams[-1].send({"type": "state", "state": "listening"})
    assert appears(view, sentence) and view.unsealed.get_mapped()
    view.voice.cancel()
    shot.settle(150)
    assert sentence not in words(view) and not view.unsealed.get_visible()


def test_nothing_is_under_the_listening_sign_when_hearing_is_in_its_sandbox(view):
    view.ctx.api.reply("GET", "/voice/state", {"unsealed": {"hearing": "", "speaking": ""}})
    press(view, "Ask by voice")
    view.ctx.api.streams[-1].send({"type": "state", "state": "listening"})
    assert appears(view, "Listening") and not view.unsealed.get_visible()
    view.voice.cancel()


def test_every_button_has_a_name_for_a_screen_reader(view):
    ask(view, "hi", preview.ROUTED, {"type": "delta", "text": "ok"}, {"type": "done"})
    for button in (b for b in walk(view) if isinstance(b, Gtk.Button)):
        assert button.get_tooltip_text() or getattr(button, "text_label", None) or any(
            isinstance(x, Gtk.Label) and x.get_text() for x in walk(button))
