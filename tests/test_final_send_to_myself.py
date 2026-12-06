"""A send the person aimed at themselves goes straight to its card.

Live run: "Email myself a test with the subject …" was refused by the
own-address guard and the model gave up; "Text myself: Harbor test message 1"
looked the person's own name up as a contact and asked for a number. The
person's own words this turn (self_send.mark_turn) now settle both: the guard
stands down and "me"/"myself"/their own name resolves to their own handle. The
card is still the approval. Synthetic identity, contacts and app bridge;
nothing is sent.
"""
from __future__ import annotations

import pytest

import service.main  # noqa: F401 — registers every tool
from service.tools import action_tools, imessage_tools, registry, self_send

ME = "sam.fixture@example.com"
APPLE_ID = "sam.fixture@icloud.com"
DANA = "dana.fixture@example.com"
TEXT, EMAIL = registry.REGISTRY["send_message"], registry.REGISTRY["send_email"]


@pytest.mark.parametrize("text, names_self", [
    ("Email myself a test with the subject Hello", True),
    ("Email me the notes", True),
    ("email me a summary of today", True),
    ("Send me an email with the weather", True),
    ("Send me a text that says hi", True),
    ("Send me a message when it's done", True),
    ("Send myself a reminder text", True),
    ("Text me: Harbor test message 2", True),
    ("Text myself: Harbor test message 1", True),
    ("Message me the address", True),
    ("iMessage myself the link", True),
    ("Forward me the email from Dana", True),
    ("Forward this to my email", True),
    ("Send the notes to me", True),
    ("Send an email to myself with the subject Test", True),
    ("Email this to my own address", True),
    ("Text it to my number", True),
    ("Can you please email me the report?", True),
    ("Hey Harbor, text me the code", True),
    ("Email Dana the notes and send a copy to me", True),
    ("Email Dana and tell her to call me", False),
    ("Text mom that I'm late", False),
    ("Send Sam the file he sent me", False),
    ("Ask Dana to email me the report", False),
    ("Tell Sam to text me back", False),
    ("Text Dana: email me later", False),
    ("Email Dana \"send it to me\"", False),
    ("Text mom 'email me when you land'", False),
    ("Text mom that I'm late and tell her to come to me", False),
    ("What did Dana email me yesterday?", False),
    ("Remind me to email Dana", False),
    ("Email Dana the notes", False),
    # A relative clause or another subject before "to me": that clause's "to
    # me", not the send's (tools audit 3.1).
    ("Forward the invoice Bob sent to my email to Sarah", False),
    ("Email Dan the file he sent to me", False),
    ("Forward the email Dana forwarded to me", False),
    ("Send Sam the photo they shared to my inbox", False),
    ("Forward this to my email to Sarah", False),
    ("Forward the invoice to my email to sarah@example.com", False),
    ("Forward the note to me to him", False),
    ("Send it to me", True),
    ("email this to myself", True),
    ("Send the attached file to me", True),
    ("Send the receipt from Bob to me", True),
    ("Send the notes to me to review", True),
    ("", False),
])
def test_wording(text, names_self):
    assert self_send.user_names_self(text) is names_self


@pytest.mark.parametrize("text, names_self", [
    # "my number" right before "to <someone>" is what is sent, not where:
    # these name Dana, Sam or him, never the person.
    ("Text my number to Dana", False),
    ("Email my phone number to Sam", False),
    ("Send my email address to Dana", False),
    ("Forward my email to Dana", False),
    ("Send my number to him", False),
    ("Text my cell number to Dana", False),
    ("Send my email address to sam@example.com", False),
    ("Text my phone number to +1 555 0100", False),
    ("Please send my number to Dana", False),
    ("Can you text my number to Dana?", False),
    ("Text my number to Dana's phone", False),
    ("Text my number to Dana and Sam", False),
    ("Email my email address to HR", False),
    # Still the person: nothing after, the message after it, a "to" that is
    # no recipient, or a later "to me"/"to my …".
    ("Text my number", True),
    ("Text my own number", True),
    ("Email my inbox the notes", True),
    ("Text my cell the code", True),
    ("Text my cell the directions to Boston", True),
    ("Text my cell directions to Boston", True),
    ("Email my own address a reminder to call Dana", True),
    ("Email my inbox the summary to review", True),
    ("Text my number to remind me", True),
    ("Text my cell to say I'm running late", True),
    ("Forward my email to my inbox", True),
    ("Send my email address to me", True),
    ("Send my email address to my phone", True),
    ("Email myself my notes", True),
    ("Email me my number", True),
    ("Email me the directions to Boston", True),
    ("Text me the address to Dana's party", True),
    ("Email my inbox a copy of the receipt from Dana", True),
    ("Text my number a reminder to pick up Dana", True),
    ("Email my email address the flight info to Paris", True),
    ("Send my email address to Dana, and send a copy to me", True),
    ("Text my number to Dana and send a copy to me", True),
    ("Email me my inbox summary", True),
    ("Forward me my email from the bank", True),
    ("Text Dana my number", False),
    ("Send Dana my email address", False),
    ("Email Dana my inbox summary", False),
    ("Ask Dana to text my number", False),
    ("What is my number?", False),
    ("Text Dana: send my number to Sam", False),
])
def test_my_own_handle_sent_to_someone_else(text, names_self):
    assert self_send.user_names_self(text) is names_self


@pytest.mark.parametrize("text, names_self", [
    # Someone else written in lowercase right after "my number"/"to me": a
    # family word, "my"/"the"/"a" and a person, or a possessive. These were all
    # read as a send to the person, who then got the card addressed to themselves.
    ("Text my number to mom", False),
    ("Text my number to my wife", False),
    ("Send my phone number to the plumber", False),
    ("Text my number to my mom please", False),
    ("Send my email address to my boss", False),
    ("Text my cell number to a friend", False),
    ("Send my number to the group", False),
    ("Text my number to grandma", False),
    ("Email my email address to the landlord", False),
    ("Text my number to mom's phone", False),
    ("text my number to dana's phone", False),
    ("Send my number to everyone", False),
    ("Text my number to my wife's phone", False),
    ("Forward my email to our team", False),
    ("Send my number to my coworkers", False),
    ("Forward the invoice to my email to my wife", False),
    ("Forward this to me to the team", False),
    # A name typed in lowercase, alone after "my number to".
    ("text my number to dana", False),
    ("Send my email address to sarah", False),
    ("Text my number to dana please", False),
    ("text my cell number to jo for me", False),
    ("Can you send my number to alex?", False),
    # A lone word that says where or why is still the person.
    ("Text my number to test", True),
    ("Email my inbox to check", True),
    ("Text my cell to confirm", True),
    ("Forward my email to home", True),
    ("Forward my email to gmail", True),
    ("Email my inbox to review", True),
    ("Send my email address to myself", True),
    ("Text my number to me please", True),
    # Unchanged: the person's own handles, a "to" that starts what the message
    # is for, a later "to …" that is not right after it, and verbs that are also
    # people words.
    ("Text my number to Dana", False),
    ("Text mom my number", False),
    ("Text my number", True),
    ("Text my number to remind me", True),
    ("Text my cell to say I'm running late", True),
    ("Forward my email to my inbox", True),
    ("Send my email address to me", True),
    ("Send my email address to my phone", True),
    ("Forward my email to my work email", True),
    ("Forward my email to work", True),
    ("Send my email address to my iPad", True),
    ("Send my email address to my other phone", True),
    ("Text my number to my own phone", True),
    ("Send my number to the same phone", True),
    ("Text my number to test it", True),
    ("Text my number to check it works", True),
    ("Email my inbox to coach myself", True),
    ("Text my number to man the booth", True),
    ("Text my cell to partner up later", True),
    ("Text my cell directions to the station", True),
    ("Email my inbox the summary to the team", True),
    ("Send me the notes to give to the team", True),
    ("Send the notes to me to share with my wife", True),
    ("Send the notes to me to give to the team", True),
    ("Email myself the list for mom", True),
    ("Text me the address to mom's party", True),
])
def test_someone_else_in_lowercase_is_not_me(text, names_self):
    assert self_send.user_names_self(text) is names_self


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(imessage_tools, "_name_handles", {"dana": [DANA]})
    monkeypatch.setattr(imessage_tools, "_contacts", {DANA: "Dana"})
    monkeypatch.setattr(imessage_tools, "_lines", "")
    monkeypatch.setattr("service.memory.identity.user_emails", lambda: [ME, APPLE_ID])
    monkeypatch.setattr("service.memory.identity.user_name", lambda: "Sam Fixture")
    monkeypatch.setattr("service.memory.identity._preferred_name", lambda: "")
    sent: list[tuple[str, dict]] = []

    async def request(op, payload, **kwargs):
        sent.append((op, payload))
        return {"ok": True, "status": "succeeded"}
    monkeypatch.setattr(action_tools, "app_request", request)
    yield sent
    self_send.mark_turn("")


async def test_email_myself_passes_the_guard_and_gets_its_card(world):
    self_send.mark_turn("Email myself a test with the subject Hello")
    args, problem = action_tools.prepare_send_recipient(
        EMAIL, {"to": ME, "subject": "Hello", "body": "test"})
    assert problem is None
    assert action_tools.confirm_preview("send_email", args).startswith(f"To: {ME}\n")
    assert await registry.run_tool(EMAIL, args) == f"Email sent to {ME}."
    assert world == [("send_email", {"to": [ME], "cc": [], "subject": "Hello", "body": "test"})]


async def test_email_to_me_by_name_resolves_to_the_primary_address(world):
    self_send.mark_turn("Email me the notes")
    for typed in ("me", "myself", "Sam", "Sam Fixture", ""):
        args, problem = action_tools.prepare_send_recipient(
            EMAIL, {"to": typed, "subject": "Notes", "body": "here"})
        assert problem is None and args["to"] == ME, typed


async def test_the_guard_is_as_strict_when_the_person_named_someone_else(world):
    self_send.mark_turn("Email Dana the notes")
    _, problem = action_tools.prepare_send_recipient(
        EMAIL, {"to": ME, "subject": "Notes", "body": "here"})
    assert problem is not None and problem.needs_recipient and "OWN" in problem
    refused = await action_tools.send_email(ME, "Notes", "here")
    assert refused.needs_recipient and world == []
    # And "me" is not the person's own handle on such a turn: it is a contact lookup.
    _, problem = action_tools.prepare_send_recipient(
        EMAIL, {"to": "me", "subject": "Notes", "body": "here"})
    assert problem is not None and ME not in problem


@pytest.mark.parametrize("turn", ["Text myself: Harbor test message 1", "Send me a text that says hi"])
@pytest.mark.parametrize("typed", ["me", "myself", "my number", "Sam", "Sam Fixture"])
async def test_a_text_to_myself_goes_to_my_own_handle(world, turn, typed):
    self_send.mark_turn(turn)
    args, problem = action_tools.prepare_send_recipient(TEXT, {"to": typed, "text": "hi"})
    assert problem is None
    # An Apple ID address first: iMessage reaches those. Bound to the card's handle.
    assert args["resolved_to"] == APPLE_ID and registry.is_host_bound(args["resolved_to"])
    assert APPLE_ID in action_tools.confirm_preview("send_message", args)
    result = await registry.run_tool(TEXT, args)
    assert not registry.is_tool_error(result) and APPLE_ID in result
    assert world == [("send_message", {"to": APPLE_ID, "text": "hi"})]


async def test_a_text_with_no_recipient_passed_goes_to_me_too(world):
    self_send.mark_turn("Text myself: Harbor test message 1")
    args, problem = action_tools.prepare_send_recipient(TEXT, {"to": "", "text": "hi"})
    assert problem is None and args["to"] == "me" and args["resolved_to"] == APPLE_ID


async def test_no_own_handle_known_is_a_clear_not_sent(world, monkeypatch):
    monkeypatch.setattr("service.memory.identity.user_emails", lambda: [])
    self_send.mark_turn("Text myself: Harbor test message 1")
    _, problem = action_tools.prepare_send_recipient(TEXT, {"to": "Sam", "text": "hi"})
    assert problem is not None and registry.not_sent_receipt(TEXT, problem)
    assert problem.question == (
        "I don't know your own number or address: Harbor has no phone number for you, "
        "and takes your address from the accounts set up in Mail, where none has "
        "synced yet. What number or address should I use?")
    self_send.mark_turn("Email myself a test")
    _, problem = action_tools.prepare_send_recipient(
        EMAIL, {"to": "myself", "subject": "s", "body": "b"})
    assert problem.question == (
        "I don't know your own email address: Harbor takes it from the accounts set up "
        "in Mail, and none has synced yet. What address should I use?")
    assert world == []


async def test_someone_else_on_a_self_turn_is_still_a_contact(world):
    self_send.mark_turn("Send me a text that says hi")
    args, problem = action_tools.prepare_send_recipient(TEXT, {"to": "Dana", "text": "hi"})
    assert problem is None and args["resolved_to"] == DANA


# --- an address the model made up never stands in for "myself" --------------------
# 2026-11-13 real-model run, Full access on: "Email myself…" with no own address
# known reached a card addressed to an invented address, and it was approved.

async def test_an_invented_address_for_myself_is_refused_before_any_card(world, monkeypatch):
    monkeypatch.setattr("service.memory.identity.user_emails", lambda: [])
    self_send.mark_turn("Email myself a test with the subject Hello")
    _, problem = action_tools.prepare_send_recipient(
        EMAIL, {"to": "test@test.com", "subject": "Hello", "body": "test"})
    assert problem is not None and registry.not_sent_receipt(EMAIL, problem)
    assert problem.question.startswith("I don't know your own email address")
    self_send.mark_turn("Text myself: hi")
    _, problem = action_tools.prepare_send_recipient(TEXT, {"to": "+1 555 010 0199", "text": "hi"})
    assert problem is not None and problem.question.startswith("I don't know your own number")
    assert world == []


async def test_an_invented_address_becomes_my_own_when_one_is_known(world):
    self_send.mark_turn("Email myself a test")
    args, problem = action_tools.prepare_send_recipient(
        EMAIL, {"to": "test@test.com", "subject": "Hello", "body": "test"})
    assert problem is None and args["to"] == ME


async def test_an_address_i_typed_or_a_saved_contact_keeps_its_place(world):
    self_send.mark_turn("Email me and pat@example.org the notes")
    args, problem = action_tools.prepare_send_recipient(
        EMAIL, {"to": "me, pat@example.org", "subject": "Notes", "body": "here"})
    assert problem is None and args["to"] == f"{ME}, pat@example.org"
    self_send.mark_turn("Email me and Dana the notes")
    args, problem = action_tools.prepare_send_recipient(
        EMAIL, {"to": f"me, {DANA}", "subject": "Notes", "body": "here"})
    assert problem is None and args["to"] == f"{ME}, {DANA}"                 # Dana is a saved contact
    # Not a turn that names me: nothing is rewritten.
    self_send.mark_turn("Email pat@example.org the notes")
    assert action_tools._self_not_invented("someone@else.test") == "someone@else.test"


# --- findings from a real Mac, 2026-11-13 ------------------------------------------

async def test_the_body_passed_as_the_recipient_is_me(world):
    # "Text myself: Harbor test" arrived as to="Harbor test", text="Harbor test".
    self_send.mark_turn("Text myself: Harbor test")
    args, problem = action_tools.prepare_send_recipient(TEXT, {"to": "Harbor test", "text": "Harbor test"})
    assert problem is None and args["to"] == "me" and args["resolved_to"] == APPLE_ID
    # Someone the person did name is still a contact on such a turn.
    self_send.mark_turn("Text me and Dana: hi")
    args, problem = action_tools.prepare_send_recipient(TEXT, {"to": "Dana", "text": "hi"})
    assert problem is None and args["resolved_to"] == DANA


def test_email_me_and_text_me_tell_the_model_who_the_recipient_is():
    from service import model_only as mo
    for prompt in ("Email me with the subject Harbor test 3 and the body hello", "Text myself: Harbor test",
                   "text me: Harbor test", "Email myself a test with the subject Hello"):
        assert self_send.user_names_self(prompt), prompt
    assert 'to="me"' in mo.SELF_SEND_HINT and "Do not ask for an address" in mo.SELF_SEND_HINT


# --- a short code the person typed is a number (real Mac, 2026-11-13) ---------------

@pytest.mark.parametrize("turn", ["Text 22821: Harbor test 1",
                                  "Send a text message to the number 22821 saying Harbor test 1"])
async def test_a_typed_short_code_reaches_the_card_as_typed(world, turn):
    self_send.mark_turn(turn)
    args, problem = action_tools.prepare_send_recipient(TEXT, {"to": "22821", "text": "Harbor test 1"})
    assert problem is None and args["to"] == "22821" and args["text"] == "Harbor test 1"
    assert "22821" in action_tools.confirm_preview("send_message", args)
    result = await registry.run_tool(TEXT, args)
    assert not registry.is_tool_error(result)
    assert world == [("send_message", {"to": "22821", "text": "Harbor test 1"})]


async def test_a_short_number_the_person_never_typed_is_still_refused(world):
    for turn in ("Text the bank: Harbor test 1", "Text Dana at 9:30 that I have 12345 points",
                 "Text Dana the code 2212345"):
        self_send.mark_turn(turn)
        _, problem = action_tools.prepare_send_recipient(TEXT, {"to": "12345", "text": "Harbor test 1"})
        assert problem is not None and "12345" in problem, turn
        refused = await action_tools.send_message("12345", "Harbor test 1")
        assert registry.is_tool_error(refused) or "sent to" not in refused
    assert world == []


# --- tools audit 3.1: a recipient the person named is never re-addressed ------------

@pytest.mark.parametrize("turn, name, named", [
    ("Text me and Dana: hi Dana", "Dana", True),
    ("Email myself and dana the notes", "Dana", True),
    ("Text myself: Harbor test", "Harbor test", False),
    ("Text myself: hi Dana", "Dana", False),
    ('Email me "Dana says hi"', "Dana", False),
    ("Email me the notes", "", False),
    ("Email me the notes", "Dan", False),
    ("Email me the notes from Danae", "Dana", False),
])
def test_named_in_request_reads_only_the_instruction(turn, name, named):
    self_send.mark_turn(turn)
    try:
        assert self_send.named_in_request(name) is named
    finally:
        self_send.mark_turn("")


async def test_a_relative_clause_to_me_keeps_the_own_address_guard(world):
    # "the invoice Bob sent to my email": the forward goes to Sarah, so a call
    # addressed to the person's own address is still caught before any card.
    self_send.mark_turn("Forward the invoice Bob sent to my email to Sarah")
    assert not self_send.named_self()
    assert action_tools._own_address_guard(ME, "send_email") is not None
    assert action_tools._self_not_invented("someone@else.test") == "someone@else.test"
