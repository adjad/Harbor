"""The Linux Ask page's behaviour, with a fake service. Cases follow the Mac app's own checks
(AskRecall, PromptQueue, NotchCommand, AgentSend, and the approval answer)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))

from harbor_shell.kit.fake import FakeContext  # noqa: E402
from harbor_shell.pages.ask import attachments, report, rules  # noqa: E402
from harbor_shell.pages.ask.model import AskModel, Chat  # noqa: E402
from harbor_shell.pages.ask.rules import Attachment, Prompt, Queue, Recall  # noqa: E402
from harbor_shell.pages.ask.voice import Voice  # noqa: E402

PICTURE = Attachment("image", "boat.jpg", "boat.jpg", {"image": "data:image/jpeg;base64,AAAA"})


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def ask():
    ctx = FakeContext()
    ctx.show()
    ctx.api.reply("GET", "/chats", {"chats": []})
    ctx.api.reply("GET", "/assistant/ask/suggestions", {"prompts": [], "nudged": []})
    ctx.api.reply("POST", "/agent/approve", {"ok": True, "scope": "once"})
    model = AskModel(ctx, now=Clock())
    model.service_changed("ready")
    return model


def send(model, text):
    model.box = text
    model.submit()
    return model.ctx.api.streams[-1]


def asked(model):
    return [c.body["prompt"] for c in model.ctx.api.calls if c.method == "STREAM"]


# ---- a turn

def test_an_answer_streams_and_lands_in_the_chat(ask):
    stream = send(ask, "  What is due?  ")
    assert ask.box == "" and ask.turns[0].text == "What is due?" and ask.working_line == "Routing…"
    stream.send({"type": "session", "id": "s1"},
                {"type": "routed", "model": "m", "role": "general", "route_source": "local", "needs_tools": False},
                {"type": "delta", "text": "Two "}, {"type": "delta", "text": "things."})
    assert ask.answer == "Two things." and ask.busy
    stream.send({"type": "done"})
    assert not ask.busy and ask.turns[-1].text == "Two things." and ask.answer == ""
    assert ask.turns[-1].details.headline.startswith("m · general (local)")
    send(ask, "And tomorrow?")
    assert ask.ctx.api.sent("STREAM", "/agent")[-1]["session_id"] == "s1"


def test_text_before_a_tool_call_is_not_the_answer(ask):
    send(ask, "Any mail?").send(
        {"type": "delta", "text": "Let me look"}, {"type": "clear_answer"},
        {"type": "tool_call", "id": "1", "name": "search_email", "decision": "allow"},
        {"type": "tool_result", "id": "1", "result": "2\nfound"},
        {"type": "tool_result", "id": "2", "result": "a note", "internal": True},
        {"type": "text", "text": "Two."}, {"type": "done"})
    assert ask.turns[-1].text == "Two." and ask.turns[-1].rolls
    assert ask.turns[-1].activity == ["search_email (ok)", "→ 2 found"]


def test_heartbeats_show_seconds_by_who_sends_them(ask):
    stream = send(ask, "Think")
    stream.send({"type": "routed", "needs_tools": True}, *[{"type": "heartbeat"}] * 4)
    assert ask.working_line == "Working… (6s)"
    stream.send({"type": "status", "text": "Loading the model…"})
    assert ask.working_line == "Loading the model…"


def test_stop_keeps_what_was_written_and_declines_a_waiting_card(ask):
    stream = send(ask, "Long one")
    stream.send({"type": "session", "id": "s"}, {"type": "delta", "text": "So far"},
                {"type": "confirm", "id": "a", "request_id": "r", "tool": "t", "reason": "Why"})
    ask.stop()
    assert stream.cancelled and ask.turns[-1].text == "So far" and ask.turns[-1].stopped and not ask.busy
    assert ask.ctx.api.sent("POST", "/agent/approve") == [
        {"session_id": "s", "action_id": "a", "approved": False, "scope": "once", "surface": "linux", "request_id": "r"}]
    stream.send({"type": "delta", "text": "late"})
    assert ask.answer == ""


def test_events_of_an_old_turn_are_ignored(ask):
    old = send(ask, "One")
    ask.new_chat()
    old.cancelled = False           # as if the service had already sent it
    old.send({"type": "delta", "text": "late"}, {"type": "done"})
    assert ask.turns == [] and ask.answer == ""


def test_an_empty_answer_is_said(ask):
    send(ask, "Hm").send({"type": "done"})
    assert ask.turns[-1].error and "empty answer" in ask.turns[-1].text


# ---- questions behind a question

def test_questions_wait_their_turn(ask):
    first = send(ask, "One")
    send(ask, "Two")
    assert ask.queue_label == "1 queued" and asked(ask) == ["One"]
    first.send({"type": "text", "text": "1"}, {"type": "done"})
    assert asked(ask) == ["One", "Two"] and ask.queue_label == ""


def test_a_question_never_taken_is_sent_once_more_then_put_back(ask):
    send(ask, "One").finish(0)
    ask.ctx.run_timers()
    assert asked(ask) == ["One", "One"]
    ask.ctx.api.streams[-1].finish(0)
    assert ask.box == "One" and ask.turns == [] and not ask.busy
    assert ask.ctx.notices[-1] == ("Harbor isn't running right now. Your message is back in the box. "
                                   "Press Return to send it again.")


def test_a_question_whose_stream_broke_is_never_sent_again_by_itself(ask):
    stream = send(ask, "Delete the draft")
    ask.box = "something else"
    stream.finish(200)
    assert asked(ask) == ["Delete the draft"] and ask.box == "something else"
    assert "won't be sent again by itself" in ask.ctx.notices[-1]
    ask.box = ""
    ask.submit()
    assert ask.box == "Delete the draft" and asked(ask) == ["Delete the draft"]


def test_a_broken_answer_says_it_was_cut_off(ask):
    stream = send(ask, "Tell me")
    stream.send({"type": "delta", "text": "It was"})
    stream.finish(200)
    assert ask.turns[-1].error and ask.turns[-1].text == "It was\n\nThe answer was cut off."


def test_a_refused_question_says_why(ask):
    send(ask, "x").finish(422, {"detail": "prompt must be text"})
    assert ask.turns[-1].error and ask.turns[-1].text == "prompt must be text"


def test_a_model_still_starting_gets_one_retry(ask):
    for tries in (2, 2):
        send(ask, "Hello") if not ask.box else ask.submit()
        ask.ctx.api.streams[-1].send({"type": "error", "code": "model_loading", "message": "…"}, {"type": "done"})
        assert ask.box == "Hello" and ask.turns == []
        ask.ctx.run_timers()
        assert len(asked(ask)) == tries
        if ask.busy:
            ask.ctx.api.streams[-1].send({"type": "error", "code": "model_loading", "message": "…"})
            assert "press Return in a moment" in ask.ctx.notices[-1]
            break


def test_no_model_opens_setup(ask):
    ask.ctx.abilities.add("setup")
    send(ask, "Hello").send({"type": "error", "code": "setup_needed", "message": ""})
    assert ask.ctx.opened == [("setup", {})] and ask.box == "Hello"


def test_questions_wait_for_the_service_to_start():
    ctx = FakeContext()
    ctx.show()
    model = AskModel(ctx)
    model.box = "Early"
    model.submit()
    assert asked(model) == [] and model.queue_label == "1 waiting for Harbor to start"
    model.service_changed("ready")
    assert asked(model) == ["Early"] and model.queue_label == ""


def test_without_a_model_a_question_waits_and_says_so():
    ctx = FakeContext()
    ctx.show()
    model = AskModel(ctx, now=Clock())
    model.service_changed("down", "Harbor has no model yet.", 3.3)
    model.box = "What is due?"
    model.submit()
    assert not ctx.api.streams and model.box == ""
    assert "no model yet" in str(ctx.notices[-1])
    model.service_changed("starting", "Downloading the model, 4% of 3.3 GB")
    assert model.download_gb is None and not ctx.api.streams
    model.service_changed("ready")
    assert asked(model) == ["What is due?"]


def test_while_a_vault_change_waits_a_question_waits_too_and_says_so():
    ctx = FakeContext()
    ctx.show()
    model = AskModel(ctx, now=Clock())
    model.service_changed("down", "Turn on the vault?", None, {"pending": "on", "title": "Turn on the vault?",
                                                                "text": "Invented words.", "yes": "Turn on", "no": "Not now"})
    model.box = "What is due?"
    model.submit()
    assert not ctx.api.streams and str(ctx.notices[-1]).startswith("Harbor is waiting for your answer about the vault")
    model.service_changed("starting", "Moving your data into the vault, 10%")
    assert model.vault is None
    model.service_changed("ready")
    assert asked(model) == ["What is due?"]


VAULT_ON = {"pending": "on", "title": "Turn on the vault?", "text": "Invented words.", "yes": "Turn on", "no": "Not now"}


def vault_waits(clock):
    ctx = FakeContext()
    ctx.show()
    model = AskModel(ctx, now=clock)
    model.service_changed("down", "Turn on the vault?", None, dict(VAULT_ON))
    return ctx, model


def test_a_vault_answer_counts_only_once_the_question_has_been_in_sight_for_a_moment():
    clock = Clock()
    ctx, model = vault_waits(clock)
    shown = model.vault
    model.answer_vault(True, of=shown)
    assert ctx.shell.vault_answers == [], "nobody has seen it yet"
    model.drawn(shown)
    clock.t += 0.1
    model.answer_vault(True, of=shown)
    model.answer_vault(False, of=shown)
    assert ctx.shell.vault_answers == [], "a press this soon may have been meant for what was there before"
    clock.t += 0.3
    model.answer_vault(True, of=shown)
    assert ctx.shell.vault_answers == [("yes", "on")]


def test_a_press_on_a_question_that_was_replaced_answers_nothing():
    clock = Clock()
    ctx, model = vault_waits(clock)
    old = model.vault
    model.drawn(old)
    clock.t += 1
    model.service_changed("down", "Turn off the vault?", None, {**VAULT_ON, "pending": "off", "yes": "Turn off"})
    assert model.vault is not old
    model.answer_vault(True, of=old)
    model.answer_vault(True, of=model.vault)
    assert ctx.shell.vault_answers == [], "the new question has not been seen"



def test_the_same_question_asked_again_waits_again():
    """After Not now or a failed answer the launcher may ask the very same thing again."""
    clock = Clock()
    ctx, model = vault_waits(clock)
    first = model.vault
    model.drawn(first)
    clock.t += 1
    model.service_changed("down", "Turn on the vault?", None, dict(VAULT_ON))
    again = model.vault
    assert again is not first and again.question == first.question and again.drawn is None
    model.answer_vault(True, of=first)
    model.answer_vault(True, of=again)
    assert ctx.shell.vault_answers == [], "neither the old question nor the new one, unseen, is answered"
    model.drawn(again)
    clock.t += 0.1
    model.answer_vault(True, of=again)
    assert ctx.shell.vault_answers == []
    clock.t += 0.3
    model.answer_vault(True, of=again)
    assert ctx.shell.vault_answers == [("yes", "on")]


def test_while_harbor_answers_a_second_press_counts_for_nothing():
    clock = Clock()
    ctx, model = vault_waits(clock)
    held = []
    ctx.shell.restart_service = lambda done, **more: held.append((done, more))
    model.drawn(model.vault)
    clock.t += 1
    model.answer_vault(True, of=model.vault)
    model.answer_vault(True, of=model.vault)
    model.answer_vault(False, of=model.vault)
    assert [more for _done, more in held] == [{"vault": "yes", "question": VAULT_ON}]
    held[0][0]("Harbor is already starting.")
    assert "already starting" in str(ctx.notices[-1])


PASSPHRASE = "invented-pass 7"
RECOVERY = "ABCD-EFGH-invented"


def vault_locked(clock, recovery=True):
    ctx = FakeContext()
    ctx.show()
    model = AskModel(ctx, now=clock)
    model.service_changed("down", "Enter your password file's passphrase to open Harbor's vault.", None, None,
                          {"needs": "passphrase", "recovery": recovery, "passphrase_too": False})
    return ctx, model


def test_a_locked_vault_opens_only_from_its_box_once_it_has_been_in_sight():
    clock = Clock()
    ctx, model = vault_locked(clock)
    box = model.lock
    assert box.needs == "passphrase" and box.recovery
    assert not model.unlock(PASSPHRASE, of=box) and ctx.shell.unlocks == [], "nobody has seen it yet"
    model.drawn(box)
    clock.t += 0.1
    assert not model.unlock(PASSPHRASE, of=box) and ctx.shell.unlocks == []
    clock.t += 0.3
    assert not model.unlock("   ", of=box), "nothing typed is nothing to send"
    assert model.unlock(PASSPHRASE, of=box)
    assert ctx.shell.unlocks == [("passphrase", PASSPHRASE)]


def test_a_box_asked_again_after_a_wrong_passphrase_waits_again_and_the_old_one_sends_nothing():
    clock = Clock()
    ctx, model = vault_locked(clock)
    first = model.lock
    model.drawn(first)
    clock.t += 1
    model.service_changed("down", "That passphrase didn't open the vault.", None, None,
                          {"needs": "passphrase", "recovery": False, "passphrase_too": False})
    again = model.lock
    assert again is not first and again.drawn is None and not again.recovery
    assert not model.unlock(PASSPHRASE, of=first) and not model.unlock(PASSPHRASE, of=again)
    assert ctx.shell.unlocks == []


def test_one_unlock_at_a_time_and_none_tried_again_by_itself():
    clock = Clock()
    ctx, model = vault_locked(clock)
    held = []
    ctx.shell.restart_service = lambda done, **more: held.append((done, more))
    model.drawn(model.lock)
    clock.t += 1
    assert model.unlock(PASSPHRASE, of=model.lock)
    assert not model.unlock(PASSPHRASE, of=model.lock), "Harbor is still answering the first"
    held[0][0]("Harbor is already starting.")
    assert len(held) == 1, "a failed unlock is not sent again"
    assert PASSPHRASE not in str(ctx.notices)


def test_the_recovery_key_is_offered_only_when_harbor_says_so_and_its_box_waits_again():
    clock = Clock()
    ctx, model = vault_locked(clock, recovery=False)
    plain = model.lock
    model.use_recovery_key(of=plain)
    assert model.lock is plain, "Harbor didn't offer the recovery key"
    ctx, model = vault_locked(clock)
    offered = model.lock
    model.drawn(offered)
    clock.t += 1
    model.use_recovery_key(of=offered)
    key = model.lock
    assert key is not offered and key.needs == "recovery" and key.passphrase_too and key.drawn is None
    model.drawn(key)
    clock.t += 1
    assert not model.unlock(RECOVERY, of=offered), "the passphrase box is gone"
    assert not model.unlock(RECOVERY, "  ", of=key), "the password file's passphrase must go with it"
    assert model.unlock(RECOVERY, PASSPHRASE, of=key)
    assert ctx.shell.unlocks == [("recovery", RECOVERY, PASSPHRASE)]


@pytest.mark.parametrize("too, sent", [(False, None), (True, PASSPHRASE)])
def test_the_recovery_key_goes_with_the_passphrase_only_when_harbor_asks_for_it(too, sent):
    clock = Clock()
    ctx = FakeContext()
    ctx.show()
    model = AskModel(ctx, now=clock)
    model.service_changed("down", "Enter your recovery key.", None, None,
                          {"needs": "recovery", "recovery": False, "passphrase_too": too})
    model.drawn(model.lock)
    clock.t += 1
    assert model.unlock(RECOVERY, PASSPHRASE, of=model.lock)
    assert ctx.shell.unlocks == [("recovery", RECOVERY, sent)]


def test_while_the_vault_is_locked_a_question_waits_and_nothing_typed_is_kept():
    clock = Clock()
    ctx, model = vault_locked(clock)
    model.box = "What is due?"
    model.submit()
    assert not ctx.api.streams and str(ctx.notices[-1]).startswith("Harbor's vault is locked")
    model.drawn(model.lock)
    clock.t += 1
    model.unlock(PASSPHRASE, of=model.lock)
    model.service_changed("starting", "Opening the vault")
    assert model.lock is None
    model.service_changed("ready")
    assert asked(model) == ["What is due?"]
    assert PASSPHRASE not in repr(vars(model)) and PASSPHRASE not in repr(vars(model.lock or model))


@pytest.mark.parametrize("locked", [None, {"needs": "keyring", "recovery": False, "passphrase_too": False}])
def test_a_keyring_lock_or_anything_else_is_a_plain_retry(locked):
    ctx = FakeContext()
    ctx.show()
    model = AskModel(ctx, now=Clock())
    model.service_changed("down", "Harbor could not start.", None, None, locked)
    assert model.lock is None


def test_another_pages_words_never_replace_the_persons_own(ask):
    ask.offer("About “Dentist”: ")
    assert ask.box == "About “Dentist”: " and not ask.ctx.api.streams and not ask.ctx.notices
    ask.offer("About “Dentist”: ")
    assert not ask.ctx.notices, "the same button twice"
    ask.offer("About “Gym”: ")
    assert ask.box == "About “Dentist”: " and "still here" in str(ask.ctx.notices[-1])


def test_try_again_is_only_for_an_error_that_ran_nothing(ask):
    send(ask, "One").send({"type": "error", "message": "The model failed."})
    assert ask.can_retry(ask.turns[-1])
    ask.box = "typed"
    ask.try_again(ask.turns[-1])
    assert asked(ask) == ["One"] and ask.box == "typed"
    ask.box = ""
    ask.try_again(ask.turns[-1])
    assert asked(ask) == ["One", "One"] and len(ask.turns) == 1
    ask.ctx.api.streams[-1].send({"type": "tool_call", "name": "t", "decision": "allow"},
                                 {"type": "error", "message": "x"})
    assert not ask.can_retry(ask.turns[-1])
    ask.attach(PICTURE)
    send(ask, "What's this?").send({"type": "error", "message": "x"})
    assert not ask.can_retry(ask.turns[-1])


def test_an_attachment_goes_with_one_question_and_leaves_only_a_marker(ask):
    ask.attach(PICTURE)
    stream = send(ask, "")
    body = ask.ctx.api.sent("STREAM", "/agent")[-1]
    assert body["prompt"] == "What's in this image?" and body["image"].startswith("data:")
    assert ask.turns[0].text == "What's in this image? [image]" and ask.attachment is None
    stream.finish(0)
    ask.ctx.run_timers()
    ask.ctx.api.streams[-1].finish(0)
    assert ask.attachment == PICTURE and ask.box == "What's in this image?"


# ---- cards

def confirm(ask, **extra):
    stream = send(ask, "Move it")
    stream.send({"type": "session", "id": "s"},
                {"type": "confirm", "id": "a", "request_id": "r", "tool": "move_file", "reason": "Move a file",
                 **extra})
    seen(ask, ask.pending)
    return stream


def seen(ask, card):
    """It has been on the screen long enough to be read."""
    ask.drawn(card)
    ask._now.t += 1


def test_a_card_waits_and_the_answer_goes_to_its_own_request(ask):
    confirm(ask, grantable=True, scope_hint="~/Notes")
    assert ask.phase == "confirming" and ask.ctx.asked_for == ["Harbor needs your approval."]
    ask.resolve(True, always=True)
    assert ask.ctx.api.sent("POST", "/agent/approve") == [
        {"session_id": "s", "action_id": "a", "approved": True, "scope": "always", "surface": "linux",
         "request_id": "r"}]
    assert ask.pending is None and ask.ctx.notices == []


def test_a_press_on_an_old_card_never_answers_the_next(ask):
    confirm(ask)
    old = ask.pending
    ask.resolve(False, of=old)
    confirm(ask)
    ask.resolve(True, of=old)
    assert ask.pending is not None and [b["approved"] for b in ask.ctx.api.sent("POST", "/agent/approve")] == [False]


def test_a_card_nobody_has_seen_allows_nothing(ask):
    confirm(ask, grantable=True)
    for unseen in (None, "behind another window"):
        ask.pending.drawn = None
        if unseen:
            seen(ask, ask.pending)
            ask.drawn(ask.pending, in_sight=False)
        ask._now.t += 60
        ask.resolve(True)
        ask.resolve(True, always=True)
    assert ask.pending and ask.ctx.api.sent("POST", "/agent/approve") == []
    ask.resolve(False)
    assert [b["approved"] for b in ask.ctx.api.sent("POST", "/agent/approve")] == [False]


def test_a_draft_nobody_has_seen_is_not_sent(ask):
    send(ask, "Text Sam").send({"type": "message_draft", "to": "Sam", "text": "On my way"}, {"type": "done"})
    ask._now.t += 60
    ask.send_draft()
    assert ask.draft.state == "draft" and ask.ctx.api.sent("POST", "/assistant/send_message_draft") == []


def test_a_press_that_comes_with_the_card_allows_nothing(ask):
    confirm(ask, grantable=True)
    ask.drawn(ask.pending)
    ask._now.t += 0.2
    ask.resolve(True)
    ask.resolve(True, always=True)
    assert ask.pending and ask.ctx.api.sent("POST", "/agent/approve") == []
    ask.resolve(False)      # a no is always taken
    assert [b["approved"] for b in ask.ctx.api.sent("POST", "/agent/approve")] == [False]


def test_a_press_that_comes_with_a_draft_sends_nothing(ask):
    send(ask, "Text Sam").send({"type": "message_draft", "to": "Sam", "text": "On my way"})
    ask.drawn(ask.draft)
    ask.send_draft()
    assert ask.draft.state == "draft" and ask.ctx.api.sent("POST", "/assistant/send_message_draft") == []
    ask._now.t += 0.31
    ask.send_draft()
    assert ask.draft.state != "draft"


def test_closing_harbor_with_a_card_waiting_allows_nothing(ask):
    confirm(ask)
    ask.ctx.hide()
    assert ask.pending is not None and ask.ctx.api.sent("POST", "/agent/approve") == []


def test_always_is_only_offered_when_the_service_says_so(ask):
    confirm(ask, grantable="yes")
    assert ask.pending.grantable is False


def test_a_late_allow_never_claims_nothing_happened(ask):
    ask.ctx.api._replies.clear()
    ask.ctx.api.reply("POST", "/agent/approve", None, status=0)
    ask.ctx.api.reply("POST", "/agent/approve", {"ok": False, "error": "no pending action for that id"})
    confirm(ask)
    ask.resolve(True)
    ask.ctx.run_timers()
    assert ask.pending is None and ask.ctx.notices[-1] == rules.MAY_HAVE_RUN


def test_an_unanswered_allow_comes_back_and_is_remembered(ask):
    ask.ctx.api._replies.clear()
    ask.ctx.api.reply("POST", "/agent/approve", None, status=0)
    confirm(ask)
    ask.resolve(True)
    ask.ctx.run_timers()
    assert ask.pending.earlier_allow and ask.ctx.notices[-1] == rules.NO_REPLY
    ask.ctx.api._replies.clear()
    ask.ctx.api.reply("POST", "/agent/approve", {"ok": False})
    ask.resolve(False)
    assert ask.ctx.notices[-1] == rules.EARLIER_ALLOW


def test_a_card_that_ended_says_nothing_was_done(ask):
    ask.ctx.api._replies.clear()
    ask.ctx.api.reply("POST", "/agent/approve", {"ok": False})
    confirm(ask)
    ask.resolve(True)
    assert ask.ctx.notices[-1] == "That request had already ended, so nothing was done."


def test_leaving_the_chat_declines_the_card(ask):
    confirm(ask)
    ask.new_chat()
    assert ask.ctx.api.sent("POST", "/agent/approve")[0]["approved"] is False


def draft(ask):
    send(ask, "Text Sam").send({"type": "message_draft", "to": "+15550100", "text": "On my way"}, {"type": "done"})
    assert ask.turns[-1].text == "Drafted a text to +15550100. It goes only when you press Send."
    seen(ask, ask.draft)


def test_the_next_question_leaves_a_draft_that_still_waits_for_send(ask):
    ask.ctx.api.reply("POST", "/assistant/send_message_draft", {"ok": True, "result": "Message sent"})
    stream = send(ask, "Text Sam")
    ask.box = "What's the weather?"
    ask.submit()
    stream.send({"type": "message_draft", "to": "Sam", "text": "On my way"}, {"type": "done"})
    assert asked(ask)[-1] == "What's the weather?" and ask.draft.text == "On my way"
    ask.ctx.api.streams[-1].send({"type": "done"})
    assert ask.turns[-1].error, "an empty answer is not the earlier draft's"
    seen(ask, ask.draft)
    ask.send_draft()
    assert ask.turns[1].text == "Text to Sam: Sent"
    send(ask, "Thanks")
    assert ask.draft is None


@pytest.mark.parametrize("how", ["discarded", "another draft"])
def test_a_draft_that_has_gone_is_not_said_to_be_waiting(ask, how):
    draft(ask)
    if how == "discarded":
        ask.discard_draft()
        assert ask.draft is None
    else:
        send(ask, "And Ana").send({"type": "message_draft", "to": "Ana", "text": "Hello"}, {"type": "done"})
        assert ask.draft.to == "Ana" and "only when you press Send" in ask.turns[-1].text
    assert ask.turns[1].text == "The text to +15550100 was discarded. It was not sent."
    assert ask.ctx.api.sent("POST", "/assistant/send_message_draft") == []


@pytest.mark.parametrize("end", ["done", "error", "stop"])
def test_what_became_of_a_draft_is_said_when_the_answer_had_words_too(ask, end):
    ask.ctx.api.reply("POST", "/assistant/send_message_draft", {"ok": True, "result": "Message sent"})
    stream = send(ask, "Text Sam")
    stream.send({"type": "delta", "text": "Here it is."}, {"type": "message_draft", "to": "Sam", "text": "Hi"})
    ask.stop() if end == "stop" else stream.send({"type": end, "message": "It broke."})
    assert [t.text for t in ask.turns[1:]] == ["It broke." if end == "error" else "Here it is.",
                                               "Drafted a text to Sam. It goes only when you press Send."]
    if end == "done":
        ask.discard_draft()
        assert ask.turns[1].text == "Here it is." and ask.turns[2].text == "The text to Sam was discarded. It was not sent."
    else:
        seen(ask, ask.draft)
        ask.send_draft()
        assert ask.turns[2].text == "Text to Sam: Sent"


@pytest.mark.parametrize("leave", [lambda a: a.new_chat(), lambda a: a.open_chat(Chat("other", "Other"))], ids=["new", "opened"])
def test_a_draft_does_not_follow_into_another_chat(ask, leave):
    ask.ctx.api.reply("GET", "/sessions/other", {"ok": True, "turns": []})
    draft(ask)
    old = ask.draft
    leave(ask)
    assert ask.draft is None and ask.turns == []
    ask.send_draft(of=old)
    ask.send_draft()
    assert ask.ctx.api.sent("POST", "/assistant/send_message_draft") == []


def test_a_press_on_an_outdated_draft_does_nothing_and_says_so(ask):
    draft(ask)
    sams = ask.draft
    send(ask, "And Ana").send({"type": "message_draft", "to": "Ana", "text": "Hello"}, {"type": "done"})
    seen(ask, ask.draft)
    for press in (ask.send_draft, ask.edit_draft, ask.discard_draft):
        ask.ctx.notices.clear()
        press(of=sams)
        assert ask.ctx.notices == ["That draft isn't here any more. Nothing was done."]
    assert ask.draft.to == "Ana" and ask.draft.state == "draft" and not ask.draft.editing
    assert ask.ctx.api.sent("POST", "/assistant/send_message_draft") == []


def test_a_draft_discarded_while_harbor_still_answers_is_said(ask):
    stream = send(ask, "Text Sam")
    stream.send({"type": "message_draft", "to": "Sam", "text": "Hi"})
    ask.discard_draft()
    stream.send({"type": "done"})
    assert ask.turns[-1].text == "The text to Sam was discarded. It was not sent." and not ask.turns[-1].error


def test_half_an_emoji_in_a_draft_is_sent_as_it_is_shown(ask):
    send(ask, "Text Sam").send({"type": "message_draft", "to": "Sam", "text": "Hi \ud83d"})
    assert ask.draft.text == "Hi \ufffd"


def test_a_draft_is_sent_once_and_says_what_became_of_it(ask):
    ask.ctx.api.reply("POST", "/assistant/send_message_draft", {"ok": True, "result": "Message sent to +15550100"})
    draft(ask)
    ask.edit_draft()
    ask.draft.text = "On my way, 5 min"
    ask.send_draft()
    ask.send_draft()
    assert ask.ctx.api.sent("POST", "/assistant/send_message_draft") == [{"to": "+15550100", "text": "On my way, 5 min"}]
    assert ask.draft.state == "sent" and ask.turns[-1].text == "Text to +15550100: Sent"


@pytest.mark.parametrize("status, body", [(0, None), (200, {"ok": False, "status": "unknown"}), (500, None)])
def test_a_draft_that_may_have_gone_out_is_never_offered_again(ask, status, body):
    ask.ctx.api.reply("POST", "/assistant/send_message_draft", body, status=status)
    draft(ask)
    ask.send_draft()
    assert ask.draft.state == "unknown" and not ask.draft.can_send and "may have gone out" in ask.draft.status


# ---- chats

def test_opening_a_chat_loads_its_turns_and_a_late_one_is_dropped(ask):
    ask.ctx.api.reply("GET", "/sessions/one", {"ok": True, "turns": [
        {"role": "user", "content": "Hi"}, {"role": "tool", "content": "x"}, {"role": "assistant", "content": "Hello"}]})
    ask.ctx.api.reply("GET", "/sessions/two", {"ok": True, "turns": [{"role": "user", "content": "Other"}]})
    ask.ctx.api.hold = True
    ask.open_chat(Chat("one", "First"))
    ask.open_chat(Chat("two", "Second"))
    ask.ctx.api.flush()
    assert [t.text for t in ask.turns] == ["Other"] and ask.chat_title == "Second"
    ask.open_chat(Chat("one", "First"))
    ask.ctx.api.flush()
    assert [t.text for t in ask.turns] == ["Hi", "Hello"]


def test_starters_are_the_persons_own_then_the_general_ones(ask):
    assert ask.starters == ["What can you do?", "Is my data private?", "How do I use Harbor?"]
    ask.unreadable = set()
    assert "What's on my calendar today?" in ask.starters
    ask.personal = ["When is the book due?"]
    assert ask.starters == ["When is the book due?"]


def test_suggestions_never_hold_a_command():
    assert rules.suggested({"prompts": ["/resetharbor", " a  b ", "A B", 3, "x" * 121], "nudged": ["email", 1]}) \
        == (["a b"], ["email"])
    assert rules.suggested(["x"]) is None


# ---- rules

def test_recall_steps_like_a_shell():
    recall = Recall()
    history = lambda: Recall.history(["Daily summary", "one", "two [image]", "two", "three\n[image attached]"])
    assert history() == ["three", "two", "one"]
    assert recall.step("down", "", history) is None
    assert recall.step("up", "typed", history) is None
    assert [recall.step("up", "", history), recall.step("up", "three", history)] == ["three", "two"]
    assert recall.step("up", "two", history) == "one"
    assert recall.step("up", "one", history) == "one"
    assert recall.step("down", "one", history) == "two"
    assert recall.step("down", "two", history) == "three"
    assert recall.step("down", "three", history) == ""
    assert recall.step("up", "", history) == "three"
    assert recall.step("up", "three, edited", history) is None


def test_commands_match_like_the_mac():
    assert rules.match("/set").name == "settings"
    assert rules.match("/re").name == "research"        # /resetharbor only in full
    assert rules.match("/reset") is None and rules.match("/resetharbor").name == "resetharbor"
    assert rules.match("/s").name == "settings" and rules.match("/") is None
    assert rules.match("/etc/hosts") is None and rules.match("today") is None
    assert len(rules.suggestions("/")) == len(rules.COMMANDS) and rules.suggestions("hello") == []
    assert rules.route_prefix("/ideate a kite") == ("ideate", "a kite")
    assert rules.route_prefix("ask: build it") == ("ask", "build it")
    assert rules.route_prefix("/asking") is None


def test_a_command_is_offered_only_when_its_page_is_here(ask):
    assert [c.name for c in ask.commands] == ["new"]
    ask.ctx.abilities |= {"settings", "look"}
    assert [c.name for c in ask.commands] == ["settings", "new", "resetharbor", "screen"]


def test_the_queue_holds_behind_a_dropped_question():
    queue = Queue()
    turn, _ = queue.submit(Prompt("one"))
    queue.submit(Prompt("two"))
    assert queue.drop(turn + 1) is None
    assert queue.drop_to_front(turn) and len(queue) == 2 and queue.held
    assert queue.label == "2 waiting for your message"
    turn, prompt = queue.submit(Prompt("new"))
    assert prompt.text == "new"
    turn, prompt = queue.complete(turn)
    assert prompt.text == "one" and queue.complete(turn)[1].text == "two"


def test_always_allow_names_its_limit():
    assert rules.always_line("move_file", "~/Notes") == "Always allow applies to move file on ~/Notes."
    assert rules.always_line("move_file", "") == "Always allow applies to every move file action."


def test_an_approval_reply_is_read_strictly():
    assert rules.approval_outcome(200, {"ok": True}) == "delivered"
    assert rules.approval_outcome(200, {"ok": "true"}) == "lost"
    assert rules.approval_outcome(200, {"ok": False}) == "ended"
    assert rules.approval_outcome(0, None) == "no_reply"
    assert rules.approval_outcome(500, {"ok": True}) == "lost"


# ---- attachments, voice and reports

def test_files_are_told_apart_and_refused_in_plain_words(tmp_path):
    assert [attachments.kind(n) for n in ("a.PNG", "b.docx", "c.xls", "d.mp4", "e.bin")] == [
        "image", "document", "legacy", "clip", "other"]
    for name, words in (("old.xls", attachments.LEGACY), ("x.bin", attachments.OTHER), ("gone.txt", attachments.UNREADABLE)):
        with pytest.raises(attachments.Refused) as refused:
            attachments.load(str(tmp_path / name))
        assert str(refused.value) == words
    (tmp_path / "notes.txt").write_text("hello")
    found = attachments.load(str(tmp_path / "notes.txt"))
    assert found.label == "notes.txt · TXT"
    assert found.fields == {"document": {"name": "notes.txt", "data": "aGVsbG8="}}
    with pytest.raises(attachments.Refused):
        attachments.document("big.pdf", b"x" * (attachments.MAX_BYTES + 1))


def test_a_picture_keeps_its_shape_and_small_ones_are_left_alone():
    assert attachments.fitted(3136, 1568) == (1568, 784)
    assert attachments.fitted(800, 600) == (800, 600)
    assert attachments.fitted(20000, 2) == (1568, 1)


@pytest.fixture
def voice():
    ctx, said = FakeContext(), []
    ctx.api.reply("POST", "/voice/listen/stop", {"ok": True})
    made = Voice(ctx, lambda: None, said.append)
    made.said = said
    return made


def test_voice_sends_what_it_heard_once(voice):
    voice.toggle()
    stream = voice.ctx.api.streams[-1]
    stream.send({"type": "state", "state": "listening"}, {"type": "partial", "text": "what is"})
    assert voice.state == "listening" and voice.line == "what is"
    voice.toggle()
    assert voice.state == "finishing" and voice.ctx.api.sent("POST", "/voice/listen/stop") == [{}]
    stream.send({"type": "done", "text": " what is due ", "reason": "stopped"})
    stream.finish()
    assert voice.said == ["what is due"] and voice.state == "" and voice.ctx.notices == []


def test_voice_cancelled_keeps_nothing(voice):
    voice.toggle()
    stream = voice.ctx.api.streams[-1]
    voice.toggle()
    stream.send({"type": "done", "text": "late"})
    assert stream.cancelled and voice.said == [] and voice.state == ""


def test_voice_says_why_it_stopped(voice):
    voice.start()
    voice.ctx.api.streams[-1].send({"type": "error", "detail": "No microphone was found."})
    voice.start()
    voice.ctx.api.streams[-1].finish(404)
    voice.start()
    voice.ctx.api.streams[-1].finish(200)
    assert voice.ctx.notices == ["No microphone was found.", "Asking by voice isn't available here yet.",
                                 "The microphone stopped. Nothing was kept."]


UNSEALED = "Invented: the hearing process runs without its sandbox <b>here</b>."


def test_while_the_microphone_is_open_it_says_word_for_word_that_hearing_runs_without_the_sandbox(voice):
    voice.ctx.api.reply("GET", "/voice/state", {"recording": None, "unsealed": {"hearing": UNSEALED, "speaking": "x"}})
    voice.start()
    assert voice.unsealed == UNSEALED and voice.ctx.api.sent("GET", "/voice/state") == [None]
    voice.ctx.api.streams[-1].send({"type": "state", "state": "listening"})
    assert voice.unsealed == UNSEALED
    voice.cancel()
    assert voice.unsealed == "" and voice.state == ""


@pytest.mark.parametrize("answer, status", [
    ({"unsealed": {"hearing": "", "speaking": "Only speaking is unsandboxed."}}, 200),
    ({"unsealed": {"hearing": "   "}}, 200), ({"unsealed": {"hearing": 3}}, 200), ({"unsealed": "yes"}, 200),
    ({}, 200), (["unsealed"], 200), ({"unsealed": {"hearing": UNSEALED}}, 500), (None, 0)])
def test_nothing_is_said_unless_the_hearing_sentence_is_there(voice, answer, status):
    voice.ctx.api.reply("GET", "/voice/state", answer, status)
    voice.start()
    assert voice.unsealed == "" and voice.state == "loading"


def test_the_sentence_is_asked_again_each_time_and_a_late_answer_for_a_closed_microphone_is_dropped(voice):
    voice.ctx.api.reply("GET", "/voice/state", {"unsealed": {"hearing": UNSEALED}})
    voice.ctx.api.hold = True
    voice.start()
    voice.cancel()
    voice.ctx.api.flush()
    assert voice.unsealed == ""
    voice.start()
    voice.ctx.api.streams[-1].send({"type": "done", "text": "hello"})
    voice.ctx.api.flush()
    assert voice.unsealed == "" and voice.said == ["hello"]
    voice.ctx.api.hold = False
    voice.start()
    assert voice.unsealed == UNSEALED and len(voice.ctx.api.sent("GET", "/voice/state")) == 3


def test_a_report_never_holds_the_conversation(ask, tmp_path):
    ask.box = "a private question"
    ask.submit()
    stream = ask.ctx.api.streams[-1]
    stream.send({"type": "routed", "model": "m", "role": "agent", "trace_id": "a" * 32, "reason": "private reason"},
                {"type": "tool_call", "name": "read_email", "decision": "allow"},
                {"type": "tool_result", "result": "private result"}, {"type": "delta", "text": "private answer"},
                {"type": "done"})
    body = report.payload(ask.turns[-1], "my note", system="Linux", version="1")
    text = report.text(body)
    assert "private" not in text
    assert body["tools"] == ["read_email (ok)"] and body["trace_id"] == "a" * 32
    path = tmp_path / "report.json"
    assert report.save(str(path), text) == "" and path.read_text() == text
    assert path.stat().st_mode & 0o077 == 0
    assert "Pick another folder" in report.save(str(tmp_path / "no" / "r.json"), text)


# ---- answers read aloud

def test_an_answer_is_offered_to_be_read_aloud_and_says_if_the_question_was_spoken(ask):
    ask.ctx.abilities |= {"voice"}
    ask.box = "What is due?"
    ask.submit(by_voice=True)
    assert ask.ctx.api.sent("POST", "/voice/speak/stop") == [{}], "a new question quiets the last answer"
    ask.ctx.api.streams[-1].send({"type": "delta", "text": "Two things."}, {"type": "done"})
    send(ask, "And tomorrow?").send({"type": "delta", "text": "Nothing."}, {"type": "done"})
    assert ask.ctx.api.sent("POST", "/voice/speak") == [{"text": "Two things.", "asked_by_voice": True},
                                                        {"text": "Nothing.", "asked_by_voice": False}]


def test_errors_and_computers_without_a_voice_stay_quiet(ask):
    send(ask, "What is due?").send({"type": "delta", "text": "Two things."}, {"type": "done"})
    ask.ctx.abilities |= {"voice"}
    send(ask, "And tomorrow?").send({"type": "done"})
    assert ask.turns[-1].error and ask.ctx.api.sent("POST", "/voice/speak") == []


@pytest.fixture
def heard(ask):
    said: list[str] = []
    ask.say = said.append
    return said


ANSWER = {"type": "delta", "text": "**Two** things:\n\n- [Boat](https://example.com)\n- `oars`"}


def test_a_screen_reader_is_told_the_finished_answer_once(ask, heard):
    stream = send(ask, "What is due?")
    stream.send(ANSWER)
    assert heard == []
    stream.send({"type": "done"})
    assert heard == ["Harbor: Two things:\nBoat\noars"]


@pytest.mark.parametrize("reply, quiet", [({"speaking": True, "id": "v1"}, True), ({"speaking": False}, False), (None, False)])
def test_an_answer_is_never_said_by_harbors_voice_and_the_screen_reader_both(ask, heard, reply, quiet):
    ask.ctx.abilities |= {"voice"}
    if reply:
        ask.ctx.api.reply("POST", "/voice/speak", reply)
    send(ask, "What is due?").send(ANSWER, {"type": "done"})
    assert len(ask.ctx.api.sent("POST", "/voice/speak")) == 1
    assert heard == ([] if quiet else ["Harbor: Two things:\nBoat\noars"])


def test_nothing_is_read_out_behind_a_locked_screen(ask, heard):
    ask.ctx.abilities |= {"voice"}
    ask.unlocked = lambda then: None
    send(ask, "What is due?").send(ANSWER, {"type": "done"})
    assert ask.ctx.api.sent("POST", "/voice/speak") == [] and heard == []


def test_an_answer_is_not_said_once_its_chat_was_left(ask, heard):
    ask.ctx.abilities |= {"voice"}
    ask.ctx.api.hold = True
    send(ask, "What is due?").send(ANSWER, {"type": "done"})
    ask.new_chat()
    ask.ctx.api.flush()
    assert ask.ctx.api.sent("POST", "/voice/speak") and heard == []


def test_a_screen_reader_is_told_what_went_wrong_but_not_that_the_person_pressed_stop(ask, heard):
    send(ask, "What is due?").send({"type": "error", "message": "It broke."})
    assert heard == ["Harbor couldn't answer: It broke."]
    send(ask, "And now?").send({"type": "delta", "text": "Well"})
    ask.stop()
    assert len(heard) == 1


def test_a_draft_is_said_with_the_answer(ask, heard):
    draft = {"type": "message_draft", "to": "Sam", "text": "Hi"}
    send(ask, "Text Sam").send({"type": "delta", "text": "Here it is."}, draft, {"type": "done"})
    send(ask, "Again").send(draft, {"type": "done"})
    line = "Drafted a text to Sam. It goes only when you press Send."
    assert heard == [f"Harbor: Here it is.\n{line}", f"Harbor: {line}"]


def test_the_microphone_button_stops_the_reading_first(voice):
    voice.spoke({"type": "speaking", "speaking": {"id": "s1"}})
    voice.toggle()
    assert voice.ctx.api.sent("POST", "/voice/speak/stop") == [{}] and voice.state == ""
    voice.spoke({"type": "speaking", "speaking": None})
    voice.toggle()
    assert voice.state == "loading"


def test_the_mic_button_sits_left_of_the_ask_composer_away_from_send():
    """Matches macOS #275: mic leads on the left of the text box, separate from attach/eye/send."""
    root = Path(__file__).resolve().parents[1] / "linux" / "harbor_shell"
    chat_src = (root / "kit" / "chat.py").read_text(encoding="utf-8")
    view_src = (root / "pages" / "ask" / "view.py").read_text(encoding="utf-8")
    assert "leading: Sequence[Gtk.Widget] = ()" in chat_src
    pack_line = chat_src[chat_src.index("w.pack(self,"):chat_src.index("keys = Gtk.EventControllerKey")]
    assert pack_line.index("*leading") < pack_line.index("self.field") < pack_line.index("self.send")
    composer_call = view_src[view_src.index("self.composer = Composer("):view_src.index("self.commands =")]
    assert "leading=(self.mic,)" in composer_call
    assert "tools=(attach, self.eye)" in composer_call
    assert "self.mic" not in composer_call[composer_call.index("tools="):]
