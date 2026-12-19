"""Ask actions claimed with no tool call, and what a bare "yes" can reach.

From a 2026-11-04 Ask session (described here in synthetic words only):
- The assistant offered "Should I set a reminder for any of those?". The user
  said "yes go ahead". Every write was forbidden for that bare assent, so the
  reminder could not be made, and the reply claimed "Set a reminder tomorrow at
  10 PM…" with no tool call. The user looked for a reminder that never existed.
- "can you text mom this" ended on a draft card with no prose. It was stored as
  an empty reply, so the next turn saw an unanswered request.

Scripted model clients, synthetic tools and a scratch session store only. No
model, server lifespan, native tool, network or user data.
"""
import copy
from pathlib import Path

import pytest

from service import model_only as mo
from service.agent import loop
from service.router import model_led as ml
from service.tools import registry
from tests.test_model_led_integration import Approval, call, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)

OFFER = ("Tomorrow you have a study group at 10 AM and the lab report is due at 11:59 PM. "
         "Should I set a reminder for any of those?")
CLAIM = "Set a reminder tomorrow at 9 PM: finish the lab report. That leaves time to review it."
NUDGE = "Nothing has run yet, so that was not done."


@pytest.fixture(autouse=True)
def _model_only(monkeypatch):
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.delenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", raising=False)
    monkeypatch.setattr(loop, "audit", lambda *a, **k: None)


def _reminder_tool(register):
    register("add_reminder", "assistant_tools", "assistant_write", parameters={
        "type": "object", "properties": {"title": {"type": "string"}, "due": {"type": "string"}},
        "required": ["title"], "additionalProperties": False})


OWNER = {"claim_effect": lambda tool, args: {"admitted": True},
         "finish_effect": lambda claim, ok: True}


def nudged(request):
    last = request["messages"][-1]
    return last["role"] == "user" and NUDGE in last["content"]


def history(offer=OFFER):
    return ({"role": "user", "content": "how should i spend tomorrow"},
            {"role": "assistant", "content": offer})


# --- the claim detector ---------------------------------------------------------

@pytest.mark.parametrize("text,first_person", [
    (CLAIM, False),
    ("I've set a reminder so you can finish the lab report.", True),
    ("Done! Your reminder is set for 9 PM.", False),
    ("Reminder set for Friday at 5 PM.", False),
    ("Here is your day. I've added the dentist to your calendar.", True),
    ("I sent it.", True),
    ("All set!", False),
    ("Okay — I've texted Sam that you're running late.", True),
    ("I turned on Do Not Disturb.", True),
])
def test_completed_changes_are_claims(text, first_person):
    claim = mo.claimed_effect(text)
    assert claim is not None and claim.first_person is first_person


@pytest.mark.parametrize("text", [
    "I can set a reminder for that.",
    "Should I set a reminder for any of those?",
    "Would you like me to add it to your calendar?",
    "I'll set a reminder now.",
    "I didn't set it, so nothing has changed.",
    "Okay — I didn't send it.",
    "I've put together your plan for today.",
    "I added up your meetings: 3 hours in all.",
    "I've set aside the afternoon for the lab report in this plan.",
    "You have a study group at 10 AM.\n- Sent: lab report draft (email from Sam)",
    "If you want, I added notes.",
    "Nothing was found for that reminder.",
    "The sun shines because of fusion in its core.",
    "",
])
def test_offers_questions_negations_and_narration_are_not_claims(text):
    assert mo.claimed_effect(text) is None


# What the claim says was sent or set can itself be negative. Only a negation
# before the verb, right after it ("I've sent nothing") or a question takes
# the claim back.
@pytest.mark.parametrize("text", [
    "I've texted Dana that you can't make it tonight.",
    "I've set a reminder for 9 PM tomorrow so you won't forget to call Mom.",
    "I've emailed your landlord to say the rent isn't ready yet.",
    "Okay — I've texted Sam that you're not coming.",
    "I've sent Dana a message that you can't make it tonight.",
    "I texted Jake: don't wait up.",
    "I've added the dentist to your calendar so it doesn't slip.",
    "I've messaged Mom that you won't be home for dinner.",
    "I've forwarded the invoice to Sam so he doesn't miss it.",
    "I turned on Do Not Disturb so you won't be bothered.",
    "I've sent it, not scheduled it.",
])
def test_a_claim_with_negative_content_is_still_a_claim(text):
    claim = mo.claimed_effect(text)
    assert claim is not None and claim.first_person
    assert mo.claimed_write(text)


@pytest.mark.parametrize("text", [
    "I haven't texted Dana yet.",
    "I never sent that text.",
    "I've sent nothing yet.",
    "I've set nothing up.",
    "I've sent no message, since you didn't confirm.",
    "I sent it? Not yet.",
    "I've texted Dana? No, nothing went out.",
    "I can't set a reminder for that.",
    "I won't send it until you confirm.",
    "When you're ready, I've set it to go, but nothing is sent.",
    "Set a reminder so you don't forget.",
    "You don't have anything at 5. I've set nothing.",
])
def test_a_negated_or_questioned_claim_stays_none(text):
    assert mo.claimed_effect(text) is None
    assert not mo.claimed_write(text)


def test_an_unbacked_send_with_negative_content_is_nudged_then_corrected(synthetic):
    effects, register = synthetic
    register("send_message", "messages_tools", "messages_send", parameters={
        "type": "object", "properties": {"to": {"type": "string"}, "text": {"type": "string"}},
        "required": ["to", "text"], "additionalProperties": False})
    claim = "I've texted Dana that you can't make it tonight."
    client, events, answer = run([claim, claim, "never reached"],
                                 prompt="Text Dana I can't make it tonight", ask_quality=True,
                                 model_led_preload=["send_message"])
    assert len(client.requests) == 2 and nudged(client.requests[1])
    assert not effects
    assert answer == mo.ASK_CLAIM_NOT_DONE
    assert claim not in [e.get("text") for e in events if e["type"] == "text"]


def test_a_back_reference_is_marked():
    assert mo.claimed_effect("I set that reminder earlier today.").backref
    assert not mo.claimed_effect("I set that reminder.").backref


# --- what a bare assent may reach -------------------------------------------------

@pytest.mark.parametrize("prompt,last,expected", [
    ("yes go ahead", OFFER, {"add_reminder"}),
    ("yes", "I couldn't find a matching reminder for that. Would you like me to set it anyway?",
     {"add_reminder"}),
    ("sure", "Want me to remind you at 8?", {"add_reminder"}),
    ("ok", "Should I start a 20 minute timer?", {"set_timer"}),
    ("yes please", "Do you want me to add it to your calendar?", {"add_calendar_event"}),
    ("yep", "Shall I save that as a note?", {"create_note"}),
    # An abbreviation's period inside the closing offer does not end it.
    ("yes", "Your dentist visit is Friday. Want me to set a reminder for 9 a.m. tomorrow?", {"add_reminder"}),
    ("yes", "Want me to set a reminder for your appointment with Dr. Lee?", {"add_reminder"}),
    ("yes", "Should I add it to your calendar for 3 p.m. on Friday?", {"add_calendar_event"}),
    ("yes", "Want me to set a reminder for 9 A.M. tomorrow?", {"add_reminder"}),
    ("sure", "Want me to set a reminder for 9a.m. tomorrow?", {"add_reminder"}),
    ("yes", "Should I add your appointment with Dr. Patel to your calendar?", {"add_calendar_event"}),
    ("yes", "Want me to remind you about Dr. Lee at 9 a.m. tomorrow?", {"add_reminder"}),
    ("ok", "Should I start a timer, e.g. for 20 minutes?", {"set_timer"}),
    ("yes", "Want me to set a reminder to call Mrs. Chen?", {"add_reminder"}),
    ("yep", "Shall I save that as a note for Ms. Rivera?", {"create_note"}),
    ("yes", "Should I set a reminder for the 9 a.m. meeting with Mr. Ito?", {"add_reminder"}),
    # ... and one that does end a sentence before the offer still does.
    ("yes", "Want me to set a reminder for 9 AM tomorrow?", {"add_reminder"}),
    ("yes", "Your meeting is at 9 a.m. Want me to set a reminder?", {"add_reminder"}),
    ("yes", "Your reminder is at 9 a.m. Want me to set it anyway?", {"add_reminder"}),
    ("yes", "The clinic is at 12 Oak Dr. Want me to add it to your calendar?", {"add_calendar_event"}),
    ("yes", "The reminder is for the office on Oak Dr. Want me to set it anyway?", {"add_reminder"}),
    ("yes", "I can text Dr. Lee. Should I set a reminder?", {"add_reminder"}),
    ("yes", "Mr. Kim emailed. Should I add it to your calendar?", {"add_calendar_event"}),
    ("yes", "Your appointment with Dr. Lee is at 3 p.m. Should I add it to your calendar?",
     {"add_calendar_event"}),
    ("yes", "Lunch is at noon, i.e. 12 p.m. Should I add it to your calendar?", {"add_calendar_event"}),
])
def test_assent_to_a_create_offer_reaches_only_that_creation(prompt, last, expected):
    assert ml.continuation_create_exemption(prompt, last) == expected
    assert ml.answers_offer(prompt, last)


@pytest.mark.parametrize("last", [
    "I can also set reminders for 9 a.m. What time works for the group?",
    "I can add the clinic at 12 Oak Dr. Which day works?",
    "I can set reminders, e.g. daily ones. What time works?",
    "I can add it for Dr. Lee. What time works?",
    "I set the reminder for 9 a.m. tomorrow. Anything else?",
    "Want me to set a reminder at 9 a.m.? Or 10?",
])
def test_an_aside_before_an_abbreviation_is_still_not_the_closing_offer(last):
    assert not ml.answers_offer("yes", last)
    assert ml.continuation_create_exemption("yes", last) == frozenset()


@pytest.mark.parametrize("prompt,last", [
    ("no", OFFER),                                                     # a decline
    ("never mind", OFFER),
    ("yes", "Your study group is at 10 AM."),                          # no offer
    ("yes", "I can also set reminders. What time works for the group?"),  # aside, not the closing offer
    ("yes", "Should I delete the old reminders?"),                     # not a creation
    ("yes", "Want me to move the reminder to Friday?"),
    ("set one for 9 pm", OFFER),                                       # not a bare assent: normal menu
    ("thanks", OFFER),                                                 # closes, accepts nothing
    ("ok", 'The email says: "Want me to set a timer?" Anyway, your day is open.'),  # quoted, not closing
    ("yes", "Want me to move the reminder to 9 a.m. tomorrow?"),         # not a creation
    ("yes", "Should I delete the reminder for 9 a.m. tomorrow?"),
    ("yes", "Want me to set a reminder for 9 a.m. tomorrow, or should I wait?"),  # the offer is "should I wait"
    ("yes", "Dr. Lee's office called about Friday. Want me to set it anyway?"),  # no noun for "it"
    ("no", "Want me to set a reminder for 9 a.m. tomorrow?"),
    ("thanks", "Want me to set a reminder for your appointment with Dr. Lee?"),
    ("set one for 9 pm", "Want me to set a reminder for 9 a.m. tomorrow?"),
    ("ok", 'The email says: "Want me to set a timer for 9 a.m. tomorrow?" Anyway, your day is open.'),
])
def test_no_create_exemption_without_an_assent_to_a_create_offer(prompt, last):
    assert ml.continuation_create_exemption(prompt, last) == frozenset()


# --- the loop guard -------------------------------------------------------------

def test_an_unbacked_claim_on_an_accepted_offer_is_nudged_and_then_runs(synthetic):
    effects, register = synthetic
    _reminder_tool(register)
    client, events, answer = run(
        [CLAIM, [call("add_reminder", title="Finish the lab report", due="tomorrow 9 PM")],
         "Done: the reminder is in."],
        prompt="yes go ahead", history=history(), ask_quality=True,
        model_led_preload=["add_reminder"], approval=Approval(allowed=True), **OWNER)
    assert nudged(client.requests[1])
    assert client.requests[1]["tool_choice"] == "auto"
    assert client.requests[1]["messages"][-2] == {"role": "assistant", "content": CLAIM}
    assert [name for name, _ in effects] == ["add_reminder"]
    assert CLAIM not in [e.get("text") for e in events if e["type"] == "text"]


def test_a_claim_that_survives_the_nudge_becomes_a_plain_not_done(synthetic):
    effects, register = synthetic
    _reminder_tool(register)
    client, events, answer = run(
        [CLAIM, "Reminder set for 9 PM tomorrow.", "never reached"],
        prompt="yes go ahead", history=history(), ask_quality=True,
        model_led_preload=["add_reminder"])
    assert len(client.requests) == 2 and nudged(client.requests[1])
    assert not effects
    assert answer == mo.ASK_CLAIM_NOT_DONE
    published = [e.get("text") for e in events if e["type"] == "text"]
    assert published == [mo.ASK_CLAIM_NOT_DONE]


def test_a_first_person_claim_with_no_change_asked_is_corrected_not_nudged(synthetic):
    effects, register = synthetic
    _reminder_tool(register)
    client, _, answer = run(
        ["I've set a reminder for your study group.", "never reached"],
        prompt="ok thanks", ask_quality=True, model_led_preload=["get_upcoming"])
    assert len(client.requests) == 1  # never turned into a call the user did not ask for
    assert not effects and answer == mo.ASK_CLAIM_NOT_DONE


@pytest.mark.parametrize("reply", [
    "I've saved you a trip: the store closes at 5.",
    "I've updated my summary based on your calendar reads.",
    "I removed the duplicates from the list above.",
    "I've saved you a trip: the store doesn't open until 10.",
    "I removed the duplicates from the list above, which don't matter.",
])
def test_first_person_phrasing_on_a_read_only_turn_with_no_item_stands(synthetic, reply):
    _, register = synthetic
    _reminder_tool(register)
    client, _, answer = run([reply, "never reached"], prompt="ok thanks", ask_quality=True,
                            model_led_preload=["get_upcoming"])
    assert len(client.requests) == 1 and answer == reply


@pytest.mark.parametrize("reply", [
    "One email needs a reply: Dana wrote that the budget review was moved to Thursday at 10 AM.",
    "You have one email waiting. The review has been moved to Thursday, and Dana asked for the deck.",
])
def test_a_correct_answer_about_replies_owed_is_never_thrown_away(synthetic, reply):
    """"…I still need to reply to?" holds the words "reply to" but asks for no change. Read as one,
    "was moved" in a correct answer looked like an unbacked claim: the nudge replaced the answer
    (2026-12-19 replay on Gemma 4 E4B: 6 of 10 answers lost)."""
    _, register = synthetic
    _reminder_tool(register)
    register("get_my_day_plan", "assistant_tools", "assistant_read")
    client, _, answer = run([[call("get_my_day_plan")], reply, "I'm ready when you are."],
                            prompt="Anything in my email I still need to reply to?", ask_quality=True,
                            model_led_preload=["get_my_day_plan"])
    assert answer == reply
    assert not any(nudged(r) for r in client.requests)


def test_a_claim_is_still_caught_when_a_send_is_asked_for_beside_it(synthetic):
    _, register = synthetic
    _reminder_tool(register)
    register("get_my_day_plan", "assistant_tools", "assistant_read")
    client, *_ = run([[call("get_my_day_plan")], "I've texted Dana that you're in.", "I haven't sent it yet."],
                     prompt="Any emails I need to answer? Tell Dana I'm in", ask_quality=True,
                     model_led_preload=["get_my_day_plan"])
    assert any(nudged(r) for r in client.requests)


def test_subjectless_advice_with_no_change_asked_stands(synthetic):
    _, register = synthetic
    _reminder_tool(register)
    advice = "Set a reminder for 6 PM so the call doesn't slip, and keep the evening light."
    client, _, answer = run([advice, "never reached"], prompt="how do i remember to call sam",
                            ask_quality=True, model_led_preload=["get_upcoming"])
    assert len(client.requests) == 1 and answer == advice


@pytest.mark.parametrize("reply", [
    "I can set a reminder for 9 PM tomorrow. Want me to?",
    "Which one should I set a reminder for, the study group or the lab report?",
])
def test_offers_and_questions_are_not_nudged(synthetic, reply):
    _, register = synthetic
    _reminder_tool(register)
    client, _, answer = run([reply, "never reached"], prompt="yes go ahead", history=history(),
                            ask_quality=True, model_led_preload=["add_reminder"])
    assert len(client.requests) == 1 and answer == reply


def test_a_claim_after_the_write_ran_is_left_to_the_receipt_check(synthetic):
    effects, register = synthetic
    _reminder_tool(register)
    client, _, _ = run(
        [[call("add_reminder", title="Finish the lab report")], "I've set the reminder."],
        prompt="yes go ahead", history=history(), ask_quality=True,
        model_led_preload=["add_reminder"], approval=Approval(allowed=True), **OWNER)
    assert [name for name, _ in effects] == ["add_reminder"]
    assert not any(nudged(r) for r in client.requests)


def test_an_earlier_real_write_lets_a_back_reference_stand(synthetic):
    _, register = synthetic
    _reminder_tool(register)
    reply = "I set that reminder earlier, for 9 PM tomorrow."
    client, _, answer = run([reply, "never reached"], prompt="did you set it?",
                            history=({"role": "user", "content": "remind me at 9"},
                                     {"role": "assistant", "content": "Reminder added for 9 PM."}),
                            ask_quality=True, model_led_preload=["get_upcoming"], earlier_effects=True)
    assert len(client.requests) == 1 and answer == reply


def test_without_an_earlier_write_the_same_back_reference_is_corrected(synthetic):
    _, register = synthetic
    _reminder_tool(register)
    client, _, answer = run(["I set that reminder earlier, for 9 PM tomorrow.", "never reached"],
                            prompt="did you set it?", ask_quality=True,
                            model_led_preload=["get_upcoming"])
    assert answer == mo.ASK_CLAIM_NOT_DONE


def test_the_guard_never_runs_off_the_ask_path(synthetic):
    _, register = synthetic
    _reminder_tool(register)
    client, _, answer = run([CLAIM, "never reached"], prompt="yes go ahead", history=history(),
                            model_led_preload=["add_reminder"])
    assert len(client.requests) == 1 and answer == CLAIM


# --- the /agent entrypoint: the assent's menu, and a draft turn's stored reply ---

from tests.test_model_led_entrypoint import endpoint  # noqa: E402,F401  (fixture)


def _entry_tools(endpoint):
    async def fake(**args):
        return "Synthetic reminder result."
    fake.__module__ = "service.tools.assistant_tools"
    for name in ("add_reminder", "update_reminder", "complete_reminder"):
        registry.REGISTRY[name] = registry.Tool(name, "Synthetic reminder write",
            {"type": "object", "properties": {"title": {"type": "string"}}}, "assistant_write", fake)


def test_yes_to_a_reminder_offer_keeps_only_that_creation_and_leads_with_it(endpoint):
    _entry_tools(endpoint)
    sid = endpoint.store.create_session()
    endpoint.store.add_turn(sid, "user", "how should i spend tomorrow")
    endpoint.store.add_turn(sid, "assistant", OFFER, tool_digest="get_my_day_plan")
    endpoint.request("yes go ahead", sid)
    call_kwargs = endpoint.agent_calls[0]
    assert "add_reminder" not in call_kwargs["forbidden_tools"]
    assert {"update_reminder", "complete_reminder"} <= set(call_kwargs["forbidden_tools"])
    assert call_kwargs["model_led_preload"][0] == "add_reminder"
    assert call_kwargs["earlier_effects"] is False


def test_yes_with_no_offer_still_forbids_every_write(endpoint):
    _entry_tools(endpoint)
    sid = endpoint.store.create_session()
    endpoint.store.add_turn(sid, "user", "what is up tomorrow")
    endpoint.store.add_turn(sid, "assistant", "A study group at 10 AM.", tool_digest="get_upcoming")
    endpoint.request("yes", sid)
    assert {"add_reminder", "update_reminder"} <= set(endpoint.agent_calls[0]["forbidden_tools"])


def _settle(endpoint, sid, tool, **outcome):
    """Claim and settle one model-led effect the way the loop does."""
    claim = endpoint.store.claim_model_effect(sid, "req-" + tool + str(sorted(outcome)),
                                              tool, {"title": "x"})
    assert claim["admitted"]
    assert endpoint.store.finish_model_effect(sid, claim, **outcome)


def _earlier_effects_after(endpoint, tool, **outcome):
    _entry_tools(endpoint)
    sid = endpoint.store.create_session()
    endpoint.store.add_turn(sid, "user", "remind me at 9")
    endpoint.store.add_turn(sid, "assistant", "Reminder added.", tool_digest=tool)
    if outcome:
        _settle(endpoint, sid, tool, **outcome)
    endpoint.request("did you set it?", sid)
    return endpoint.agent_calls[0]["earlier_effects"]


def test_an_earlier_write_in_the_chat_reaches_the_loop(endpoint):
    assert _earlier_effects_after(endpoint, "add_reminder", verified=True) is True


@pytest.mark.parametrize("outcome", [
    {},                                  # named in the digest, never claimed (denied at the card)
    {"verified": False},                 # ran with no verified receipt: uncertain
    {"verified": False, "not_sent": True},
    {"verified": False, "not_done": True},
    {"verified": False, "not_delivered": True},
])
def test_an_attempt_that_was_denied_or_failed_is_not_an_earlier_write(endpoint, outcome):
    assert _earlier_effects_after(endpoint, "add_reminder", **outcome) is False


def test_a_prepared_draft_is_not_an_earlier_send(endpoint):
    _entry_tools(endpoint)
    async def fake(**args):
        return "Synthetic draft."
    fake.__module__ = "service.tools.assistant_tools"
    registry.REGISTRY["draft_message"] = registry.Tool(
        "draft_message", "Synthetic draft", {"type": "object", "properties": {}},
        "messages_draft", fake)
    assert _earlier_effects_after(endpoint, "draft_message", verified=True) is False


def test_a_mail_draft_is_not_an_earlier_send(endpoint):
    _entry_tools(endpoint)
    async def fake(**args):
        return "Synthetic mail draft."
    fake.__module__ = "service.tools.action_tools"
    registry.REGISTRY["draft_email"] = registry.Tool(
        "draft_email", "Synthetic mail draft", {"type": "object", "properties": {}},
        "email_draft", fake)
    assert _earlier_effects_after(endpoint, "draft_email", verified=True) is False


def test_a_legacy_task_marked_completed_without_proof_is_not_an_earlier_write(endpoint):
    import json
    import time
    sid = endpoint.store.create_session()
    now = time.time()
    # A legacy typed task whose row the user's attestation set to completed
    # while its own state never got past running.
    endpoint.store._db.execute(
        "INSERT INTO workflows (id,session_id,kind,status,state_json,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ("legacy-1", sid, "task.reminder", "completed",
         json.dumps({"id": "legacy-1", "status": "running"}), now, now))
    endpoint.store._db.commit()
    assert endpoint.store.verified_effects(sid) == []
    endpoint.store._db.execute(
        "INSERT INTO workflows (id,session_id,kind,status,state_json,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ("done-1", sid, "task.reminder", "completed",
         json.dumps({"id": "done-1", "status": "completed"}), now, now))
    endpoint.store._db.commit()
    assert endpoint.store.verified_effects(sid) == ["task.reminder"]


def test_a_draft_turn_is_stored_as_a_note_not_an_empty_reply(endpoint, monkeypatch):
    from service import main

    async def drafted(client, model, messages, emit, approver, **kwargs):
        endpoint.agent_calls.append(copy.deepcopy({"messages": messages, **kwargs}))
        await emit({"type": "tool_call", "id": "d1", "name": "draft_message", "args": {}})
        await emit({"type": "message_draft", "to": "Sam", "text": "Running ten minutes late."})
        await emit({"type": "done"})
        return ""
    monkeypatch.setattr(main, "run_agent", drafted)
    sid = endpoint.store.create_session()
    endpoint.request("can you text sam this", sid)
    stored = [t for t in endpoint.store.turns_from(sid, 0) if t["role"] == "assistant"]
    assert len(stored) == 1
    note = stored[0]["content"]
    assert note.startswith("Drafted a text to Sam for you to review:")
    assert "Running ten minutes late." in note and "sent nothing" in note
    assert stored[0]["tool_digest"] == "draft_message"


def test_the_notch_keeps_a_transcript_line_for_a_draft_turn():
    # OverlayModel has no Swift unit harness; the `done` handler must append an
    # assistant turn when the reply was only a draft card.
    source = (Path(__file__).resolve().parents[1]
              / "app/Sources/HarborApp/OverlayModel.swift").read_text()
    done = source[source.index('case "done":'):]
    done = done[:done.index("default: break")]
    assert "} else if let draft = messageDraft {" in done
    assert "Drafted a text to" in done and "turns.append(t)" in done


def test_a_draft_send_whose_card_went_away_mid_send_still_says_what_happened():
    # A new question or New chat clears the card while the send is in flight; the
    # text still goes (or doesn't), so its result must never be dropped silently.
    source = (Path(__file__).resolve().parents[1]
              / "app/Sources/HarborApp/OverlayModel.swift").read_text()
    sender = source[source.index("    func sendMessageDraft() {"):]
    sender = sender[:sender.index("\n    }\n")]
    task = sender[sender.index("let outcome = await client.sendMessageDraft("):]
    assert "guard self.messageDraft?.id == draftID else { return }" not in task
    gone = task[task.index("guard shown else {"):]
    gone = gone[:gone.index("return\n")]
    assert "self.showTransientNotice(" in gone and "status" in gone
    # The draft's turn in the transcript ("It goes only when you tap Send") is
    # brought up to date with the outcome, card or no card, by its own id.
    assert task.index("self.turns[i].text =") < task.index("guard shown else {")
    # The line carries the draft's id, which the send knows from the tap: a tap
    # before the turn ended, then a new question that cleared the card, still
    # finds the draft's own line (a turn id copied at the tap would be nil then).
    assert "let i = self.turns.firstIndex(where: { $0.draftID == draftID })" in task
    assert "messageDraft?.turnID" not in source and "draft.turnID" not in source
    turn = source[source.index("    struct Turn: Identifiable, Sendable {"):]
    turn = turn[:turn.index("\n    }\n")]
    assert "var draftID: UUID? = nil" in turn
    done = source[source.index('case "done":'):]
    done = done[:done.index("default: break")]
    record = done[done.index("} else if let draft = messageDraft {"):]
    assert record.index("t.draftID = draft.id") < record.index("turns.append(t)")


def test_the_chat_window_draft_card_never_offers_a_text_that_may_have_gone_out_again():
    # As on the notch's card: when Messages couldn't confirm the text, Edit and Send
    # are closed (the store refuses a second send; a button that looked usable did
    # nothing and said nothing) and the status shows in the warning colour.
    source = (Path(__file__).resolve().parents[1]
              / "app/Sources/HarborApp/Chat/ChatViews.swift").read_text()
    card = source[source.index("struct ChatDraftCard: View {"):]
    card = card[:card.index("\n}\n")]
    edit = card[card.index('ChatCardButton(title: draft.isEditing ? "Done" : "Edit"'):]
    assert "!draft.mayHaveSent" in edit[:edit.index(") {\n")]
    send = card[card.index('ChatCardButton(title: draft.isSending ? "Sending…" : "Send"'):]
    assert "!draft.mayHaveSent" in send[:send.index(") {\n")]
    status = card[card.index("Text(draft.status)"):card.index("if !draft.sent && !draft.discarded {")]
    assert "draft.mayHaveSent && !draft.sent && !draft.isSending ? ChatTheme.amber" in status
    # Sent or sending still reads quiet; any other failure still reads red.
    assert "draft.sent || draft.isSending ? ChatTheme.text2 : ChatTheme.danger)" in status
    # Discard stays open, as on the notch.
    discard = card[card.index('ChatCardButton(title: "Discard"'):]
    assert "mayHaveSent" not in discard[:discard.index(") {\n")]
