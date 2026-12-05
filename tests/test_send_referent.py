"""'send this to Trishy' sends Harbor's earlier answer (service/memory/send_referent.py).

2026-12-03 debug export: a day plan, then "send this to trishe", then the
recipient question, then "just Trishy" -> the card's text was "Thanks for the
clarification! I'm sending this now." Values below are invented."""
from __future__ import annotations

import os
import tempfile

import pytest

os.environ.setdefault("HARBOR_HOME", tempfile.mkdtemp(prefix="harbor-referent-"))

from service.memory import send_referent as sr  # noqa: E402

PLAN = (
    "It sounds like you have a full day ahead tomorrow, Sam.\n\n"
    "**Tomorrow's Schedule (Friday)**\n\n"
    "*   **9:00 AM – 10:00 AM:** Essay draft for HIST 2.\n"
    "*   **10:30 AM – 11:30 AM:** Problem set 4 for MATH 3.\n\n"
    "I hope this helps you prepare for tomorrow. Let me know if you'd like more detail!"
)
ASK_WHO = ("I found a couple of matches. Could you tell me if you mean **Robin** "
           "or the **Group of 3 (Mom, Dad, Robin)**?")


def test_the_export_case_binds_the_day_plan_not_a_filler_line():
    history = [("what is up for tomorrow", PLAN), ("send this to robn", ASK_WHO)]
    got = sr.referent(history, "just Robin")
    assert got is not None
    assert "9:00 AM – 10:00 AM: Essay draft for HIST 2." in got
    assert "**" not in got and "- 10:30 AM" in got
    assert "Let me know" not in got and "I hope" not in got


def test_the_pointing_turn_itself_binds_the_answer_before_it():
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "send this to Robin")
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "can you forward that to mom?")
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "text Robin this")
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "share the schedule with dad")


def test_a_message_of_the_users_own_is_never_replaced():
    for prompt in ("text mom that I'm running late", "send this to mom: running late",
                   "send Robin a text saying I'm on my way", "tell Robin I'll be late",
                   'send "on my way" to Robin', "send it to Robin"):
        assert sr.referent([("what's tomorrow", PLAN)], prompt) is None, prompt


def test_a_new_short_request_after_the_send_is_not_part_of_the_chain():
    sent = "Done — I sent your plan to Robin."
    weather = "It's 61° and sunny in Santa Cruz right now, with a light breeze off the bay."
    history = [("what's tomorrow", PLAN), ("send this to Robin", sent), ("what's the weather", weather)]
    # "send that to dad" now means the weather, not the plan two turns back.
    assert "61°" in sr.referent(history, "send that to dad")
    # A short reply that does not answer a question of Harbor's is not a recipient.
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", sent)], "thanks") is None


def test_harbors_own_draft_offer_is_left_to_the_model():
    draft = "Here's a draft for Robin: \"Running 10 minutes late, sorry!\" Want me to send it?"
    assert sr.referent([("draft a text to robin", draft)], "send that to Robin") is None


LONG_BODY = " ".join(["Running about ten minutes late, the bus broke down near the library."] * 8)


@pytest.mark.parametrize("answer", [
    'You could say: "Hey Robin, running about 10 minutes late, sorry! Save me a seat."',
    "Sure! Here's a message you could send Robin:\n\nHey Robin! Running about 10 minutes "
    "late, sorry. Save me a seat?\n\nSee you soon!",
    f"Here's a draft text for Sam:\n\n{LONG_BODY}\n\nSee you soon, Robin",
    "Something like this works:\n\n“Hey Robin, running about 10 minutes late. Save me a seat!”",
    '"Hey Robin, running about 10 minutes late, sorry! Save me a seat." Short and friendly.',
])
def test_a_suggested_message_without_an_offer_is_left_to_the_model(answer):
    assert sr.referent([("what should I text Robin to say I'm late?", answer)], "send that to Robin") is None


@pytest.mark.parametrize("answer", [
    "You have a free hour at 2 PM tomorrow, so you could text Robin about lunch then. "
    "The rest of the day is meetings.",
    'Your next class is "Intro to Ceramics" at 10 AM in room 4, then lunch with Robin at noon.',
])
def test_an_answer_that_only_mentions_texting_is_still_bound(answer):
    assert sr.referent([("what's tomorrow", answer)], "send this to mom") == sr.for_text(answer)


YOGA = ("There's a beginner yoga class at 6 PM at the community center, about ten minutes away.\n\n"
        "Would you like me to add it to your calendar?")


@pytest.mark.parametrize("prompt", [
    "I'll pass on that", "pass on that.", "drop that", "let's drop this.", "pass on this please",
    "I'll pass", "drop it", "I think I'll pass on that one"])
def test_passing_on_or_dropping_an_answer_is_a_decline_not_a_send(prompt):
    assert not sr.points_at_answer(prompt), prompt
    assert sr.referent([("anything fun tonight?", YOGA)], prompt) is None, prompt


@pytest.mark.parametrize("prompt", [
    "pass this along to Sam", "pass that on to mom", "drop this in the family chat",
    "can you pass this to Robin?"])
def test_passing_or_dropping_it_somewhere_still_sends_it(prompt):
    assert "beginner yoga class" in sr.referent([("anything fun tonight?", YOGA)], prompt), prompt


def test_the_chain_is_short_lived():
    history = [("what's tomorrow", PLAN), ("send this to robn", ASK_WHO),
               ("robin", "Text or email?"), ("text", "Which number?"), ("the mobile", "Home or work?")]
    assert sr.referent(history, "home") is None


def test_bindings_cover_every_send_and_draft_tool():
    b = sr.bindings("hello there")
    assert b["send_message"] == {"text": "hello there"} and b["send_email"] == {"body": "hello there"}
    assert set(b) == {"send_message", "draft_message", "send_email", "draft_email", "schedule_send"}


def test_store_pairs_turns_oldest_first(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path))
    from service.memory.store import SessionStore
    store = SessionStore(tmp_path / "m.db")
    sid = store.create_session()
    for role, text in (("user", "what's tomorrow"), ("assistant", PLAN),
                       ("user", "send this to robn"), ("assistant", ASK_WHO)):
        store.add_turn(sid, role, text)
    assert store.recent_exchanges(sid) == [("what's tomorrow", PLAN), ("send this to robn", ASK_WHO)]
    assert sr.referent(store.recent_exchanges(sid), "just Robin").startswith("It sounds like")


# ---- Independent review of #33 (BLOCK), each case fixed ----------------------
GROUP_Q = "Trishy or the family group?"


@pytest.mark.parametrize("reply, prompt", [
    ("Sent to Robin. Anything else?", "no thanks"),
    (GROUP_Q, "never mind"),
    (GROUP_Q, "actually what's the weather"),
    ("Okay, I didn't send it. Want to change anything?", "no"),
    (GROUP_Q, "just tell her hi"),
])
def test_a_decline_a_new_subject_or_a_dictated_line_ends_the_chain(reply, prompt):
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", reply)], prompt) is None


@pytest.mark.parametrize("prompt", [
    "send this to mom with a note about dinner", "text that to mom, she'll love it",
    "email this to sam with subject Plans"])
def test_a_pointer_that_adds_to_the_message_is_left_to_the_model(prompt):
    assert sr.referent([("what's tomorrow", PLAN)], prompt) is None


def test_harbors_own_question_is_never_sent_on():
    question = "Which week do you mean, this one or the next one, since both have exams coming up?"
    assert sr.referent([("plan my week", question)], "send this to mom") is None


def test_recipient_answers_still_continue_the_chain():
    for reply, prompt in ((GROUP_Q, "Trishy"), ("Text or email?", "text"),
                          ("Do you mean Robin Lee or Robin Park?", "Robin Park")):
        assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN), ("send this to robn", reply)], prompt)
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "send this to Robin, please")


@pytest.mark.parametrize("question, answer", [
    ("Should I include the dinner or leave it out?", "leave out dinner"),
    ("Full plan or just the meetings?", "just the meetings"),
    ("Want me to add the 6pm dinner too, or keep it short?", "keep it short"),
    ("Do you want it formal or casual?", "casual"),
])
def test_an_either_or_about_the_content_is_not_a_recipient_question(question, answer):
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", question)], answer) is None


@pytest.mark.parametrize("question, answer", [
    ("Should I send the Friday plan or just Monday?", "just Monday"),
    ("Monday or Tuesday?", "Monday"),
    ("Should I add the Zoom link or leave it?", "leave it"),
    ("Include the PM review or only the AM items?", "only the AM items"),
    ("Should I keep the **Dinner** item or drop it?", "drop it"),
    ("Should I mention Dr. Patel or keep it vague?", "keep it vague"),
    ("Do you mean the whole day or just the morning?", "just the morning"),
    ("Which parts should I include?", "the morning"),
    ("Which version, full or short?", "short"),
])
def test_an_answer_about_the_message_is_never_a_recipient(question, answer):
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", question)], answer) is None


@pytest.mark.parametrize("question, answer", [
    ("Trishy or the family group?", "the family group"),
    ("Mom or Dad?", "mom"),
    ("Did you mean Trish Kim or Trish Lee?", "trish lee"),
    ("What's her number?", "+1 555 010 0123"),
    ("Messages or email?", "email"),
])
def test_naming_one_of_the_offered_recipients_continues(question, answer):
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN), ("send this to robn", question)], answer)


def test_a_scheduled_send_is_bound_too():
    assert sr.bindings("x")["schedule_send"] == {"body": "x", "text": "x"}


# ---- End to end: real /agent turns, real send tool, scripted model ----------
from tests.test_send_recipient_preflight import REAL_TOOLS, chat  # noqa: E402,F401
from tests.test_model_led_entrypoint import endpoint, tool_call  # noqa: E402,F401
from service.router.model_led import family_for, registry_specs  # noqa: E402

FILLER = "Thanks for the clarification! I'm sending this now."


def _text_call(to, text=FILLER):
    family = family_for(registry_specs({"send_message": REAL_TOOLS["send_message"]})[0])
    return [[tool_call("get_tool_schemas", families=[family], tools=["send_message"])],
            [tool_call("send_message", to=to, text=text)], "Sent."]


def test_the_export_conversation_sends_the_plan(chat):  # noqa: F811
    for role, text in (("user", "what is up for tomorrow"), ("assistant", PLAN),
                       ("user", "send this to robn"), ("assistant", ASK_WHO)):
        chat.store.add_turn(chat.sid, role, text)
    chat.script = _text_call("+15550100123")
    chat.request("just Robin", chat.sid)
    assert len(chat.cards.shown) == 1
    preview = chat.cards.shown[0]["preview"]
    assert "Essay draft for HIST 2" in preview and FILLER not in preview
    assert chat.dispatched == [("send_message", {"to": "+15550100123", "text": sr.for_text(PLAN)})]
    request = chat.owned[-1].requests[0]
    assert any(m["role"] == "system" and "Harbor fills in that answer" in str(m["content"])
               for m in request["messages"])


def test_a_text_the_user_dictates_is_sent_as_written(chat):  # noqa: F811
    chat.store.add_turn(chat.sid, "user", "what is up for tomorrow")
    chat.store.add_turn(chat.sid, "assistant", PLAN)
    chat.script = _text_call("+15550100123", "Running late")
    chat.request("text +15550100123 that I'm running late", chat.sid)
    assert chat.dispatched and chat.dispatched[0][1]["text"] == "Running late"


# ---- An open "who should get it?" question offers no names -------------------
# Invented contacts; the reply must be one of them, or a relation word alone.
@pytest.fixture
def contacts():
    from service.tools import imessage_tools
    imessage_tools.cache_contacts(
        {"+15550100123": "Robin Park", "sam@example.com": "Sam Lee", "+15550100777": "Jordy Vale"},
        aliases={"jordy vale": ["Jo-Jo"]})
    yield
    imessage_tools.clear_contacts()


@pytest.mark.parametrize("question, answer", [
    ("Who should I send it to?", "Jordy"),
    ("Who should I send it to?", "just robin"),
    ("Sure. Who do you want me to text it to?", "Robin Park"),
    ("Who's it for?", "my sister"),
    ("Which contact should get it?", "Sam, please"),
    ("Who should I send this to?", "jo-jo"),
    ("Who should I send it to?", "Mom"),
    ("Your mom or the family group?", "mom"),
    ("Did you mean Trish Kim or Trish Lee?", "Trish Lee please"),
])
def test_a_recipient_given_to_a_who_question_continues(contacts, question, answer):
    history = [("what's tomorrow", PLAN), ("send this", question)]
    assert "Problem set 4" in sr.referent(history, answer)


@pytest.mark.parametrize("answer", [
    # declines and dismissals
    "never mind", "Not now", "Not yet", "Skip", "Sorry", "Wrong", "Undo", "Hmm", "Lol",
    "Whoever", "Go ahead", "Send", "Nobody", "Me", "both", "the first one please now ok",
    # new requests and edits
    "what's the weather", "Open Safari", "Play music", "Check weather", "Add lunch", "Shorter",
    "Call Jordy", "Remind Robin", "Email Sam", "Text Sam", "tell her hi", "send it to her and say hi",
    "just the morning",
    # greetings, assistants, partial or unknown names
    "Hello", "Hi mom", "Hey Jordy", "Siri", "Also Sam", "Ro", "the team", "Casey",
])
def test_anything_else_after_a_who_question_ends_the_chain(contacts, answer):
    history = [("what's tomorrow", PLAN), ("send this", "Who should I send it to?")]
    assert sr.referent(history, answer) is None


@pytest.mark.parametrize("question, answer", [
    ("Who should I send it to, and should I include dinner?", "Sam"),
    ("Who should I send it to? Also, want the dinner in it?", "Sam"),
    ("Should I add the Standup too?", "standup"),
    ("Sent to Robin. Who else should get it?", "Sam"),
])
def test_a_who_question_that_asks_more_or_follows_a_send_takes_no_name(contacts, question, answer):
    assert sr.referent([("what's tomorrow", PLAN), ("send this", question)], answer) is None


# A question that offers to send ("Should this be sent to ...?") reports no send.
@pytest.mark.parametrize("question, answer", [
    ("Should this be sent to Trishy or the family group?", "just Trishy"),
    ("Do you want it sent to Trishy or the family group chat?", "just Trishy"),
    ("Who would you like this sent to?", "Mom"),
    ("Who would you like this sent to?", "just robin"),
    ("Should it be scheduled for Trishy or sent now?", "Trishy"),
])
def test_a_question_offering_the_send_continues_the_chain(contacts, question, answer):
    history = [("what's tomorrow", PLAN), ("send this", question)]
    assert sr.referent(history, answer) == sr.for_text(PLAN)


@pytest.mark.parametrize("question", [
    "I sent it to Robin, anyone else?",
    "Sent to Robin, who else should get it?",
    "I've scheduled it for Robin. Who else should get it?",
])
def test_a_reported_send_before_a_question_still_ends_the_chain(contacts, question):
    assert sr.referent([("what's tomorrow", PLAN), ("send this", question)], "Sam") is None


def test_no_saved_contacts_means_only_relation_words(contacts):
    from service.tools import imessage_tools
    imessage_tools.clear_contacts()
    history = [("what's tomorrow", PLAN), ("send this", "Who should I send it to?")]
    assert sr.referent(history, "Jordy") is None
    assert "Problem set 4" in sr.referent(history, "dad")


def test_the_export_shape_with_an_open_question_sends_the_plan(contacts):
    history = [("what is up for tomorrow", PLAN), ("send this to jordi", "Who should I send it to?")]
    assert sr.referent(history, "Jordy") == sr.for_text(PLAN)


@pytest.mark.parametrize("question, answer", [
    ("Should I mention Dr. Patel or keep it vague?", "Dr. Patel"),
    ("Should I include the Zoom link?", "Zoom"),
])
def test_a_name_from_a_question_about_the_content_is_not_a_recipient(question, answer):
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", question)], answer) is None


def test_an_open_who_question_then_a_name_sends_the_plan(chat, contacts):  # noqa: F811
    for role, text in (("user", "what is up for tomorrow"), ("assistant", PLAN),
                       ("user", "send this"), ("assistant", "Who should I send it to?")):
        chat.store.add_turn(chat.sid, role, text)
    chat.script = _text_call("+15550100123")
    chat.request("Robin", chat.sid)
    assert chat.dispatched == [("send_message", {"to": "+15550100123", "text": sr.for_text(PLAN)})]
