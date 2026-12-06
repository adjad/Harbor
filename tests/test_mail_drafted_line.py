"""The "Drafted with Harbor, an AI assistant." line under mail Harbor's model wrote
(service/mail_mark.py): the helper, the switch and its routes, the Ask loop's approval card,
the Brief composer, proactive reply cards, and the writing-style samples that must never
learn it. Scratch HARBOR_HOME, stubbed model, bridge and approver; invented values only."""
from __future__ import annotations

import asyncio
import json
import os
import stat

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import mail_mark
from service.mail_mark import MAIL_DRAFT_MARK, mark_drafted_body, mark_drafted_mail, strip_mark
from service.proactive import prepare, stable
# The real agent loop behind a fake bridge, and the proactive card fixtures, shared with
# the tests that own them.
from tests.test_send_recipient_preflight import (  # noqa: F401
    ADDRESS, REAL_TOOLS, _email_call, chat, endpoint)
from tests.test_reply_drafts_context import GOOD, HOUR, NEWEST, NOW, TZ, Model, judged, mail  # noqa: F401
from service.assistant import email_reply_api as api
from service.router.model_led import family_for, registry_specs
from tests.test_model_led_entrypoint import tool_call

LINE = "\n\n" + MAIL_DRAFT_MARK
BODY = "Hi Sam,\n\nThe fixture report is ready for Thursday.\n\nBest,\nAlex"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def _off():
    mail_mark.set_enabled(False)


# --- the line ---------------------------------------------------------------------------

def test_the_line_is_exact():
    assert MAIL_DRAFT_MARK == "Drafted with Harbor, an AI assistant."


def test_marking_adds_one_line_after_one_blank_line_and_never_twice():
    once = mark_drafted_body(BODY)
    assert once == BODY + LINE
    assert mark_drafted_body(once) == once
    assert mark_drafted_body(mark_drafted_body(once)).count(MAIL_DRAFT_MARK) == 1
    # Trailing space on the body still gives exactly one blank line.
    assert mark_drafted_body(BODY + "\n\n  \n") == BODY + LINE


def test_a_copy_the_model_echoed_is_replaced_not_doubled():
    echoed = BODY + "\n\ndrafted with harbor, an AI assistant  \n"
    assert mark_drafted_body(echoed) == BODY + LINE
    middle = "Hi Sam,\n\nDrafted with Harbor, an AI assistant.\nThe report is ready."
    assert mark_drafted_body(middle) == "Hi Sam,\nThe report is ready." + LINE


def test_strip_takes_only_whole_lines_and_the_blank_line_before():
    assert strip_mark(BODY + LINE) == BODY
    kept = "I drafted with Harbor, an AI assistant. today"
    assert strip_mark(kept) == kept
    assert strip_mark("") == "" and strip_mark(None) is None


@pytest.mark.parametrize("blank", ["", "   ", "\n\n"])
def test_a_blank_body_is_left_alone(blank):
    assert mark_drafted_body(blank) == blank
    assert mark_drafted_mail("send_email", {"to": ADDRESS, "body": blank}) == {"to": ADDRESS, "body": blank}


def test_the_switch_off_leaves_the_body_unchanged():
    _off()
    assert mark_drafted_body(BODY) == BODY
    assert mark_drafted_mail("send_email", {"to": ADDRESS, "body": BODY})["body"] == BODY
    # A copy the model echoed is still taken out of an Ask send.
    assert mark_drafted_mail("send_email", {"to": ADDRESS, "body": BODY + LINE})["body"] == BODY


# --- which tools ------------------------------------------------------------------------

@pytest.mark.parametrize("tool", ["send_email", "draft_email", "reply_to_email"])
def test_each_mail_tool_gets_the_line_in_a_new_dict(tool):
    args = {"to": ADDRESS, "subject": "Report", "body": BODY}
    out = mark_drafted_mail(tool, args)
    assert out["body"] == BODY + LINE and out is not args
    assert args["body"] == BODY, "the caller's dict is not changed"
    assert {k: v for k, v in out.items() if k != "body"} == {"to": ADDRESS, "subject": "Report"}


def test_schedule_send_is_marked_only_for_email():
    email = mark_drafted_mail("schedule_send", {"channel": "email", "to": ADDRESS, "when": "5pm", "body": BODY})
    assert email["body"] == BODY + LINE
    alias = mark_drafted_mail("schedule_send", {"channel": " Email ", "to": ADDRESS, "when": "5pm", "text": BODY})
    assert alias["text"] == BODY + LINE and "body" not in alias
    message = {"channel": "message", "to": "+15550100123", "when": "5pm", "body": "On my way"}
    assert mark_drafted_mail("schedule_send", message) is message


@pytest.mark.parametrize("tool, args", [
    ("send_message", {"to": "+15550100123", "text": "On my way"}),
    ("draft_message", {"to": "+15550100123", "text": "On my way"}),
    ("send_chat", {"app": "slack", "to": "general", "text": "On my way"}),
    ("forward_email", {"message_id": "<a@fixture>", "to": ADDRESS, "note": "  "}),  # no note
    ("create_note", {"title": "x", "body": BODY}),
])
def test_messages_chats_and_other_tools_are_untouched(tool, args):
    assert mark_drafted_mail(tool, args) is args


def test_dictated_text_gets_no_line():
    said = "email sam.fixture@example.com and say “Running late, start without me”"
    assert mark_drafted_mail("send_email", {"to": ADDRESS, "body": "Running late, start without me."},
                             said=said)["body"] == "Running late, start without me."
    spaced = mark_drafted_mail("send_email", {"to": ADDRESS, "body": "running   late,\nstart without me"},
                               said=said)
    assert spaced["body"] == "running   late,\nstart without me"
    # Words the model added make it the model's text.
    wrote = mark_drafted_mail("send_email", {"to": ADDRESS, "body": "Hi Sam,\n\nRunning late, start without me."},
                              said=said)
    assert wrote["body"].endswith(LINE)


def test_a_forward_note_the_model_wrote_gets_the_line_and_the_original_is_not_touched():
    args = {"message_id": "<a@fixture>", "to": ADDRESS, "note": "Sam, I'm in, see below."}
    out = mark_drafted_mail("forward_email", args)
    assert out["note"] == "Sam, I'm in, see below." + LINE and out is not args
    assert {k: v for k, v in out.items() if k != "note"} == {"message_id": "<a@fixture>", "to": ADDRESS}
    # The person's own words for the note stay theirs.
    said = "forward Dana's email to Sam and say \"I'm in, see you there\""
    note = "I'm in, see you there"
    assert mark_drafted_mail("forward_email", {**args, "note": note}, said=said)["note"] == note
    # Short, but the whole of what they quoted after "say": still their words.
    said = "forward Dana's email to Sam and say \"I'm in\""
    assert mark_drafted_mail("forward_email", {**args, "note": "I'm in"}, said=said)["note"] == "I'm in"
    # The same two words met elsewhere in their message are not dictation.
    said = "forward Dana's email to Sam, I'm in a rush"
    assert mark_drafted_mail("forward_email", {**args, "note": "I'm in"}, said=said)["note"] == "I'm in" + LINE


def test_crlf_is_evened_out_before_the_line_is_added():
    out = mark_drafted_body("Hi Jo,\r\nSee you.\r\n")
    assert out == "Hi Jo,\nSee you." + LINE and "\r" not in out


@pytest.mark.parametrize("copy", ["Drafted\u00a0with Harbor, an AI assistant.",
                                  "Drafted with\u202fHarbor,\u2009an AI  assistant",
                                  "\ufeffDrafted with Harbor, an AI assistant."])
def test_a_copy_with_odd_spaces_counts_as_the_line(copy):
    out = mark_drafted_body("Hi\n\n" + copy)
    assert out == "Hi" + LINE and out.count("Drafted") == 1


def test_words_the_person_gave_in_an_earlier_message_get_no_line():
    said = ['email phone only, subject My week, saying "Thursday at 10 works."', ADDRESS]
    out = mark_drafted_mail("send_email", {"to": ADDRESS, "body": "Thursday at 10 works."}, said=said)
    assert out["body"] == "Thursday at 10 works."


@pytest.mark.parametrize("body, said", [
    ("OK", "book a table and email Sam"),                      # "ok" sits inside "book"
    ("Thanks!", "email Sam to say thanks for the lunch"),      # a whole word, but one word
    ("See you there", "email Sam I'll see you there tomorrow"),  # three words is still too short
    ("Thanks for the lunch", "email Sam to say thanks for the lunchbox"),  # "lunch" is not "lunchbox"
    ("Thanks for lunch today", "email Sam to say thanks for the lunch today"),  # not one unbroken run
])
def test_a_short_or_partial_match_in_the_persons_words_still_gets_the_line(body, said):
    out = mark_drafted_mail("send_email", {"to": ADDRESS, "body": body}, said=[said])
    assert out["body"] == body + LINE


@pytest.mark.parametrize("body, said", [
    ("hello", 'Email Mom about Update saying "hello"'),       # the fast path's own send
    ("hello", 'Email Mom about Update tomorrow morning saying "hello"; remind me to buy milk'),
    ("Thanks!", "email Sam to say thanks"),                    # after "say", to the end
    ("Running late", "email Sam saying running late. Then remind me at 5"),  # to the sentence end
    ("On my way", "email Sam that says on my way"),
    ("Yes", "email Sam that yes"),
    ("Sounds good", "email Sam and tell her sounds good"),
    ("Noted", "email Sam: noted"),
    ("See you then", "reply to Dana with “see you then”"),     # a quote is a dictation mark
    ("Will do", "email Sam, I said 'will do'"),
])
def test_a_short_body_in_dictation_position_gets_no_line(body, said):
    out = mark_drafted_mail("send_email", {"to": ADDRESS, "body": body}, said=[said])
    assert out["body"] == body


@pytest.mark.parametrize("body, said", [
    ("hello", 'say "hi" hello and email Sam'),                 # after a closed quote, not in one
    ("Running late", "email Sam saying running late and buy milk"),  # the run after "saying" goes on
    ("See you", "email Sam saying. see you"),                 # the mark ends its own sentence
    ("Thanks", "email Sam thanks"),                            # no dictation mark at all
])
def test_a_short_body_outside_dictation_position_gets_the_line(body, said):
    out = mark_drafted_mail("send_email", {"to": ADDRESS, "body": body}, said=[said])
    assert out["body"] == body + LINE


@pytest.mark.parametrize("said", [
    "About “Dana: Can you confirm the meeting at 3pm on Friday?” (Email from Dana): forward this to Jo",
    "About “Dana: Can you confirm the meeting at 3pm on Friday?”: forward this to Jo",
    "About “Dana: Can you confirm the meeting at 3pm on Friday?",  # never closed: all of it is the quote
])
def test_the_quote_ask_about_this_puts_in_front_is_not_the_persons_words(said):
    body = "Can you confirm the meeting at 3pm on Friday?"
    out = mark_drafted_mail("forward_email", {"message_id": "<a@fixture>", "to": ADDRESS, "note": body},
                            said=[said])
    assert out["note"] == body + LINE


def test_words_typed_after_the_ask_about_this_quote_still_count():
    said = "About “Dana: are you in?” (Email from Dana): reply saying “yes, count me in”"
    out = mark_drafted_mail("reply_to_email", {"message_id": "<a@fixture>", "body": "Yes, count me in"},
                            said=[said])
    assert out["body"] == "Yes, count me in"
    said = "About “Dana: ok”: reply"
    out = mark_drafted_mail("reply_to_email", {"message_id": "<a@fixture>", "body": "OK"}, said=[said])
    assert out["body"] == "OK" + LINE


def test_dictation_checks_stay_fast_on_long_input():
    import time
    hostile = ['saying "hello" ' * 50_000, "say " * 200_000 + "hello", "“" + "a" * 500_000]
    started = time.perf_counter()
    for body in ("hello", "hello there friend now", "a"):
        mark_drafted_mail("send_email", {"to": ADDRESS, "body": body}, said=hostile)
    # Linear work is well under a second here; a quadratic scan would take minutes.
    assert time.perf_counter() - started < 10


def test_four_dictated_words_get_no_line():
    said = ["email Sam to say the room is booked"]
    out = mark_drafted_mail("send_email", {"to": ADDRESS, "body": "The room is booked."}, said=said)
    assert out["body"] == "The room is booked."


def test_a_long_dictated_body_counts_whatever_its_case_punctuation_and_line_breaks():
    said = ["hi", "Email Sam: Running late today — please start the review without me, "
                  "I'll join by the second half and catch up on notes."]
    body = ("running late today. Please start the review\nwithout me; I’ll join by the second half\n\n"
            "and catch up on notes!")
    out = mark_drafted_mail("send_email", {"to": ADDRESS, "body": body}, said=said)
    assert out["body"] == body


def test_unmarked_mail_gives_the_models_own_words_back():
    marked = mark_drafted_mail("send_email", {"to": ADDRESS, "body": BODY})
    assert mail_mark.unmarked_mail("send_email", marked)["body"] == BODY
    plain = {"to": ADDRESS, "body": BODY}
    assert mail_mark.unmarked_mail("send_email", plain) is plain


# --- the switch and its routes ----------------------------------------------------------

def test_the_switch_is_on_by_default_and_any_unreadable_file_means_on(home):
    assert mail_mark.enabled() is True
    path = home / "mail" / "settings.json"
    path.parent.mkdir(parents=True)
    for text in ("{not json", "[]", '{"mark_mail_drafts": 0}', '{"mark_mail_drafts": "no"}'):
        path.write_text(text)
        assert mail_mark.enabled() is True, text
    path.write_text('{"mark_mail_drafts": false}')
    assert mail_mark.enabled() is False


def test_the_switch_file_is_private_and_keeps_other_keys(home):
    path = home / "mail" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"other": 1}')
    _off()
    assert json.loads(path.read_text()) == {"other": 1, "mark_mail_drafts": False}
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    with pytest.raises(ValueError):
        mail_mark.set_enabled("no")


def _client():
    from service.mail_mark_api import router
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_routes_read_and_change_the_switch():
    client = _client()
    assert client.get("/assistant/mail/drafted-line").json() == {"enabled": True}
    r = client.put("/assistant/mail/drafted-line", json={"enabled": False})
    assert r.status_code == 200 and r.json() == {"enabled": False}
    assert mail_mark.enabled() is False
    assert client.get("/assistant/mail/drafted-line").json() == {"enabled": False}


@pytest.mark.parametrize("kwargs, status", [
    ({"json": {"enabled": "no"}}, 422),
    ({"json": {"enabled": False, "extra": 1}}, 422),
    ({"json": {"enabled": False}, "headers": {"Origin": "https://page.example"}}, 403),
    ({"content": "enabled=false", "headers": {"Content-Type": "application/x-www-form-urlencoded"}}, 415),
])
def test_a_page_or_a_bad_body_cannot_change_the_switch(kwargs, status):
    assert _client().put("/assistant/mail/drafted-line", **kwargs).status_code == status
    assert mail_mark.enabled() is True


def test_the_service_serves_the_routes():
    from service import main
    served = {(m.upper(), p) for p, ms in main.app.openapi()["paths"].items() for m in ms}
    assert {("GET", "/assistant/mail/drafted-line"), ("PUT", "/assistant/mail/drafted-line")} <= served


# --- the Ask loop -----------------------------------------------------------------------

def _ask(chat, body, prompt):
    family = family_for(registry_specs({"send_email": REAL_TOOLS["send_email"]})[0])
    chat.script = [[tool_call("get_tool_schemas", families=[family], tools=["send_email"])],
                   [_email_call(ADDRESS, "Report", body)], "Sent it."]
    return chat.request(prompt, chat.sid)


def test_the_ask_card_shows_the_line_and_the_approved_text_is_sent(chat):
    _ask(chat, BODY, f"email {ADDRESS} that the report is ready")
    assert len(chat.cards.shown) == 1
    card = chat.cards.shown[0]
    assert card["preview"].endswith(BODY + LINE)
    assert card["args"]["body"] == BODY + LINE
    assert chat.dispatched == [("send_email", {"to": [ADDRESS], "cc": [], "subject": "Report",
                                               "body": BODY + LINE})]


def test_the_ask_loop_leaves_dictated_text_alone(chat):
    _ask(chat, "The report is ready.", f"email {ADDRESS}: the report is ready")
    assert len(chat.cards.shown) == 1
    assert MAIL_DRAFT_MARK not in chat.cards.shown[0]["preview"]
    assert chat.dispatched[0][1]["body"] == "The report is ready."


def test_words_dictated_in_one_turn_and_sent_after_the_address_in_the_next_get_no_line(chat):
    # Turn 1 words the body; Harbor asks for an address; turn 2 gives only the address.
    words = "Thursday at 10 works."
    family = family_for(registry_specs({"send_email": REAL_TOOLS["send_email"]})[0])
    chat.script = [[tool_call("get_tool_schemas", families=[family], tools=["send_email"])],
                   [_email_call("Phone Only", "My week", words)], "Unused."]
    chat.request(f'email phone only, subject My week, saying "{words}"', chat.sid)
    assert chat.dispatched == []
    chat.script = [[_email_call(ADDRESS, "My week", words)], "Sent it."]
    chat.request(ADDRESS, chat.sid)
    assert len(chat.cards.shown) == 1
    assert MAIL_DRAFT_MARK not in chat.cards.shown[0]["preview"]
    assert chat.dispatched == [("send_email", {"to": [ADDRESS], "cc": [], "subject": "My week",
                                               "body": words})]


def test_the_ask_loop_with_the_switch_off_sends_no_line(chat):
    _off()
    _ask(chat, BODY, f"email {ADDRESS} that the report is ready")
    assert MAIL_DRAFT_MARK not in chat.cards.shown[0]["preview"]
    assert chat.dispatched[0][1]["body"] == BODY


def test_the_ask_loop_never_marks_a_text(chat):
    family = family_for(registry_specs({"send_message": REAL_TOOLS["send_message"]})[0])
    chat.script = [[tool_call("get_tool_schemas", families=[family], tools=["send_message"])],
                   [tool_call("send_message", to="+15550100199", text="Hi! The report is ready.")],
                   "Sent."]
    chat.request("text +15550100199 that the report is ready", chat.sid)
    assert chat.dispatched == [("send_message", {"to": "+15550100199", "text": "Hi! The report is ready."})]


# --- the Brief composer -----------------------------------------------------------------

def test_the_composer_draft_has_the_line_and_an_empty_draft_does_not(mail, monkeypatch):
    replies = ["Hi Dana, Thursday at 2 works.", ""]

    async def model(system, material):
        return replies.pop(0)
    monkeypatch.setattr(api, "_model_reply", model)
    monkeypatch.setattr(api, "_native_accounts", lambda: [])
    ref = {"message_id": NEWEST["message_id"], "account": "School", "account_id": ""}
    assert asyncio.run(api.draft_reply(ref))["draft"] == "Hi Dana, Thursday at 2 works." + LINE
    empty = asyncio.run(api.draft_reply(ref))
    assert empty["draft"] == "" and empty["draft_error"]


def test_the_composer_with_the_switch_off_has_no_line(mail, monkeypatch):
    _off()

    async def model(system, material):
        return "Hi Dana, Thursday at 2 works."
    monkeypatch.setattr(api, "_model_reply", model)
    monkeypatch.setattr(api, "_native_accounts", lambda: [])
    ref = {"message_id": NEWEST["message_id"], "account": "School", "account_id": ""}
    assert asyncio.run(api.draft_reply(ref))["draft"] == "Hi Dana, Thursday at 2 works."


def test_the_composer_send_sends_the_persons_text_as_it_is():
    """send_reviewed_reply adds nothing: the person may have deleted the line."""
    import inspect
    assert "mail_mark" not in inspect.getsource(api.send_reviewed_reply)


# --- proactive reply cards ----------------------------------------------------------------

def _reply_item():
    raw = {"source": "mail", "person": True, "reply_ref": judged()["item"]["reply_ref"], "text": "poster",
           "ref": {}, "received_ts": NOW - HOUR}
    return judged(raw, kind="reply", primary="mail:a", account="school", due_ts=None, asks=["ask:mail:a@1"],
                  fingerprints=["mail:a:1"], urgency="high", why="")


def _cards(item, model, drafts=None):
    freeze = lambda ref: {"ok": True, "can_send": True, "envelope": "e", "to": ["dana@example.edu"],
                          "subject": "Re: x"}
    sched = {"calendar": [], "reminders": []}
    return asyncio.run(prepare.prepare([dict(item)], sched, model, None, now=NOW, tz=TZ, freeze=freeze,
                                       drafts=drafts))[1]


def test_a_model_reply_card_is_marked_a_template_is_not_and_reuse_keeps_one_line(mail, monkeypatch):
    monkeypatch.setattr(prepare, "_user_names", lambda: [])
    item = _reply_item()
    template = _cards(item, Model(""))
    assert template[0]["action"]["draft_source"] == "template"
    assert MAIL_DRAFT_MARK not in template[0]["action"]["draft"]
    assert prepare.is_template(template[0]["action"]["draft"])
    first = _cards(item, Model(GOOD), stable.reusable_drafts(template))
    assert first[0]["action"]["draft"] == GOOD + LINE and first[0]["action"]["draft_source"] == "model"
    reused = _cards(item, Model(), stable.reusable_drafts(first))
    assert reused[0]["action"]["draft"] == GOOD + LINE
    assert reused[0]["action"]["draft"].count(MAIL_DRAFT_MARK) == 1
    _off()
    assert _cards(item, Model(), stable.reusable_drafts(first))[0]["action"]["draft"] == GOOD


# --- never learned as the person's style ----------------------------------------------------

def test_writing_samples_drop_the_line():
    from service.behavior import writing
    with_line = writing.measure("email", "Hi Sam,\n\nSee you at the review.\n\nThanks,\nJordan Example" + LINE)
    without = writing.measure("email", "Hi Sam,\n\nSee you at the review.\n\nThanks,\nJordan Example")
    assert with_line == without and with_line["signoff"] == "Thanks"
    assert writing.strip_quoted("Sure, noon works." + LINE + "\n\nOn Mon, Sam wrote:\n> lunch?") == "Sure, noon works."


@pytest.mark.parametrize("copy", ["Drafted\u00a0with Harbor, an AI assistant.",
                                  " Drafted with\u202fHarbor,\u2009an AI  assistant",
                                  "\ufeffDrafted with Harbor,\u200ban AI assistant.\u00a0",
                                  # Any run of full stops, as the other two matchers accept.
                                  "Drafted with Harbor, an AI assistant.."])
def test_writing_samples_drop_a_copy_of_the_line_with_odd_spaces(copy):
    from service.behavior import writing
    assert mail_mark.is_mark_line(copy)
    assert writing.strip_quoted("Sure, noon works.\n\n" + copy) == "Sure, noon works."


def test_style_training_samples_drop_the_line(monkeypatch):
    from service import personal_style as P
    from service.mail_memory import bridge, extract
    index = [{"rowid": 1, "box": "sent", "ts": 200, "conversation_id": 0}]

    async def read_index(days, timeout=60.0):
        return index, False

    async def read_body(rowid, timeout=15.0):
        return b"1", ""
    monkeypatch.setattr(bridge, "read_index", read_index)
    monkeypatch.setattr(bridge, "read_body", read_body)
    monkeypatch.setattr(extract, "parse_raw", lambda raw, ts: extract.Email(
        "a@example.com", "b@example.com", "Subject", extract.datetime.now(), "",
        "Sounds good, see you at noon on Friday." + LINE))
    got = asyncio.run(P.collect())
    assert got[0]["messages"][2]["content"] == "Sounds good, see you at noon on Friday."
