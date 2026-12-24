"""A final reply that only announces a tool call and makes none.

"I should call `calculate` with ..." ended a turn as Harbor's answer: the
model said which tool it would call and called nothing. The loop now sends one
host note to make the call or answer; a reply that is still only the plan is
treated as an empty reply, so the existing fallbacks answer instead.

The table below pins the replies that must stay as they were. Each one was run
through the loop before this change and returned the result recorded here.
"""
import pytest

from service import model_only as mo
from service.agent import loop
from tests.test_model_led_integration import call, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)

PROMPT = "what is 15% of 80?"
SMOKE = "I should call `calculate` with expression `0.15 * 80`."
NUDGE = "nothing has run. Call the tool now"
SECOND = "SECOND REPLY."


@pytest.fixture(autouse=True)
def _model_only(monkeypatch):
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.delenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", raising=False)
    monkeypatch.setattr(loop, "audit", lambda *a, **k: None)


@pytest.fixture
def calc(synthetic):
    effects, register = synthetic
    register("calculate", "conversions", "compute", parameters={
        "type": "object", "properties": {"expression": {"type": "string"}},
        "required": ["expression"]})
    return effects


def nudged(request):
    last = request["messages"][-1]
    return last["role"] == "user" and NUDGE in last["content"]


def shown(events):
    return [e.get("text") for e in events if e["type"] == "text"]


# --- The bug: a plan published as the answer ---------------------------------------

ANNOUNCED = [
    SMOKE,
    "I should call `calculate` with ...",
    'I should call the `calculate` tool with the expression "0.15*80".',
    "Let me call `calculate(expression='0.15*80')`.",
    'I need to use calculate(expression="15/100*80").',
    "The user wants 15% of 80. I should call `calculate`.",
    "To find 15% of 80, I'll use the `calculate` tool.",
    "I will call `calculate` with the expression 0.15 * 80 and then report the result.",
    "Okay, I'll call `calculate` now.",
    "I'm going to call calculate with expression=0.15*80.",
    "I should call calculate.",
    "Let me use `calculate` to compute 15% of 80.\nThen I'll give you the answer.",
    "I'll use `calculate` for this.",
    "The user wants 15% of 80, so I should call `calculate` with `0.15 * 80`.",
    'I should call `calculate` with {"expression": "0.15*80"}.',
    "Sure! I'll call `calculate` for you with 0.15 * 80.",
    "I’ll call `calculate` with `0.15 * 80`.",
    "Let's call `calculate` with 0.15*80.",
    # Numbers in the arithmetic, a keyword "=", and "the result" named but not
    # stated are still only a plan.
    "The user is asking for 15% of 80. I should call `calculate`.",
    "I'll call `calculate` to get 15% of 80.",
    "Let me call `calculate(expression = \"0.15 * 80\")`.",
    "I should call `calculate` with expression `15/100*80` and then report the result.",
]


@pytest.mark.parametrize("ask_quality", [True, False])
@pytest.mark.parametrize("reply", ANNOUNCED)
def test_an_announced_call_is_nudged_once_and_the_tool_result_answers(calc, reply, ask_quality):
    client, events, answer = run(
        [reply, [call("calculate", expression="0.15*80")], "15% of 80 is 12."],
        prompt=PROMPT, ask_quality=ask_quality, model_led_preload=["calculate"])
    assert len(client.requests) == 3
    assert nudged(client.requests[1])
    assert "calculate" in client.requests[1]["messages"][-1]["content"]
    assert client.requests[1]["tool_choice"] == "auto"  # call the tool OR answer
    assert calc == [("calculate", {"expression": "0.15*80"})]
    assert answer == "15% of 80 is 12."
    assert reply not in shown(events)


def test_the_nudged_reply_may_answer_without_a_tool(calc):
    client, _, answer = run([SMOKE, "15% of 80 is 12."], prompt=PROMPT, ask_quality=True,
                            model_led_preload=["calculate"])
    assert len(client.requests) == 2 and nudged(client.requests[1])
    assert not calc
    assert answer == "15% of 80 is 12."


def test_a_second_plan_falls_back_to_a_direct_answer_and_never_loops(calc):
    client, events, answer = run(
        [SMOKE, "Let me call `calculate(expression='0.15*80')`.", "15% of 80 is 12.", "never reached"],
        prompt=PROMPT, ask_quality=True, model_led_preload=["calculate"])
    # Second request is the one nudge; the third is the existing tool-free
    # direct answer for an empty reply. Never a second nudge.
    assert len(client.requests) == 3
    assert sum(nudged(r) for r in client.requests) == 1
    assert not client.requests[2].get("tools")
    assert answer == "15% of 80 is 12."
    assert not any("should call" in (t or "") or "Let me call" in (t or "") for t in shown(events))


def test_a_second_plan_on_the_rules_path_gets_the_empty_reply_message(calc):
    client, events, answer = run([SMOKE, SMOKE, "never reached"], prompt=PROMPT, ask_quality=False,
                                 model_led_preload=["calculate"])
    assert len(client.requests) == 2
    assert answer == loop._EMPTY_MESSAGE
    assert SMOKE not in shown(events)


def test_a_plan_after_a_tool_ran_is_answered_from_that_result(calc):
    client, _, answer = run(
        [[call("calculate", expression="0.15*80")], SMOKE, SMOKE, "never reached"],
        prompt=PROMPT, ask_quality=False, model_led_preload=["calculate"])
    assert len(client.requests) == 3 and nudged(client.requests[2])
    assert "Synthetic calculate result" in answer
    assert SMOKE not in answer


def test_the_last_allowed_step_drops_the_plan_without_a_nudge(calc):
    client, _, answer = run([SMOKE, "never reached"], prompt=PROMPT, ask_quality=False,
                            model_led_preload=["calculate"], max_steps=1)
    assert len(client.requests) == 1
    assert answer == loop._EMPTY_MESSAGE


def test_a_plan_after_the_stall_nudge_is_not_nudged_again(calc):
    stall = "It looks like you want a percentage! I'll look that up for you right now."
    client, _, answer = run([stall, SMOKE, "15% of 80 is 12.", "never reached"],
                            prompt=PROMPT, ask_quality=True, model_led_preload=["calculate"])
    assert len(client.requests) == 3
    assert "You said you would look" in client.requests[1]["messages"][-1]["content"]
    assert not any(nudged(r) for r in client.requests)
    assert answer == "15% of 80 is 12."


def test_test_mode_keeps_the_plan(calc):
    # A dry run asks the model to describe its plan: the plan is the answer.
    client, _, answer = run([SMOKE, "never reached"], prompt=PROMPT, ask_quality=True,
                            model_led_preload=["calculate"], test_mode=True)
    assert len(client.requests) == 1
    assert answer == SMOKE


def test_a_tool_that_is_not_offered_this_turn_is_not_an_announcement(calc):
    reply = "I should call `get_weather` for Paris."
    client, _, answer = run([reply, "never reached"], prompt=PROMPT, ask_quality=True,
                            model_led_preload=["calculate"])
    assert len(client.requests) == 1 and answer == reply


# --- Replies that must stay as they were ----------------------------------------
# (reply, requests, answer) as the loop returned them before this change, on the
# model-led Ask path; SAME is the reply itself. On the rules path every one of
# them was returned unchanged after one request.
SAME = object()
KEEP = [
    # Ordinary finals from the scripted-model tests.
    ("RAM holds what running apps are using.", 1, SAME),
    ("RAM is short-term memory for running apps.", 1, SAME),
    ("Workshop tomorrow at 14:00. I'll check again later if you like.", 2, SECOND),
    ("A hash table stores values in slots picked by hashing their keys.", 1, SAME),
    ("Tomorrow: Office Hours 10–11 AM.", 1, SAME),
    ("Nothing new since this morning.", 1, SAME),
    ("Let me know if you want more detail on Office Hours.", 1, SAME),
    ("Rayleigh scattering.", 1, SAME),
    ("Tomorrow starts with Office Hours at 10 AM.", 1, SAME),
    ("Your locker code is 4817.", 1, SAME),
    ("What would you like me to say to Sam?", 1, SAME),
    ("I couldn't send that.", 1, SAME),
    ("Both are on.", 1, SAME),
    ("I didn't send it.", 1, SAME),
    ("Which Dana?", 1, SAME),
    ("Which number should I use?", 1, SAME),
    ("I could not look that up.", 1, SAME),
    ("I did not do that.", 1, SAME),
    ("Which channel should I check?", 1, SAME),
    ("Mom said a stale thing.", 1, SAME),
    ("Synthetic agenda.", 1, SAME),
    ("Please clarify the source.", 1, SAME),
    ("Please use a valid date range.", 1, SAME),
    ("No action ran.", 1, SAME),
    ("You have a workshop tomorrow at 2 PM.", 1, SAME),
    ("I can read your agenda, find free time and add events.", 1, SAME),
    ("I don't have anything that records that.", 1, SAME),
    ("Study in short blocks and test yourself.", 1, SAME),
    ("Finance says the W-9 is due Friday.", 1, SAME),
    ("I couldn't confirm that.", 1, SAME),
    ("The Dodgers won.", 1, SAME),
    ("Leaves drift down.", 1, SAME),
    ("I'm running Gemma on this Mac.", 1, SAME),
    ("Bitcoin is about $70,000.", 1, SAME),
    ("I can't look that up.", 1, SAME),
    ("AAPL: 100 USD", 1, SAME),
    ("Let me take a look at how you're feeling: I'm glad you said hi!", 2, SECOND),
    ("Added all three.", 1, SAME),
    ("I'll remind you at 5 PM.", 1, SAME),
    # Stalled non-personal reply gets nudged via ask_stall_nudge (not
    # ask_personal_reprompt), so the follow-up answer is kept instead of being
    # overwritten with ASK_UNKNOWN_MESSAGE.
    ("Let me check that for you, one moment!", 2, SECOND),
    # Near misses: a tool named, but not an unmade call.
    ("15% of 80 is 12.", 1, SAME),
    ("I used `calculate`: 15% of 80 is 12.", 1, SAME),
    ("I can use `calculate` for exact arithmetic if you'd like.", 1, SAME),
    ("Harbor uses `calculate` for exact arithmetic.", 1, SAME),
    ("I'll use `calculate` to work it out: 0.15 × 80 = 12.", 1, SAME),
    ("15% of 80 is 12. I'll call `calculate` to double-check.", 1, SAME),
    ("I should not call `calculate` for something this simple: 15% of 80 is 12.", 1, SAME),
    ("I won't call `calculate` for this; 15% of 80 is 12.", 1, SAME),
    ("Which numbers? I'll call `calculate` once you tell me.", 1, SAME),
    ("I'll call `calculate` once you give me the numbers.", 1, SAME),
    ("If you'd like, I'll use `calculate` to check that.", 1, SAME),
    ("You can ask me to call `calculate` any time.", 1, SAME),
    ("Next time, I'll use `calculate` for this.", 1, SAME),
    ("Here's how it looks in Python:\n```python\nresult = calculate('0.15*80')\n```", 1, SAME),
    ("I should call `calculate` with 0.15 * 80, which gives 12.", 1, SAME),
    ("Let me call `calculate`... Actually, 15% of 80 is 12.", 1, SAME),
    ("Sure! 15% of 80 is 12. Let me know if you want me to run `calculate` too.", 1, SAME),
    ("I will use `calculate` whenever you need exact numbers.", 1, SAME),
    ("Let me run `calculate` again if that looks off?", 1, SAME),
    ("I'll call `calculate`, and 15% of 80 is 12.", 1, SAME),
    ("I called `calculate` and got 12.", 1, SAME),
    ("To check it I would use `calculate`, but 15% of 80 is simply 12.", 1, SAME),
    ("I'd call `calculate` for anything harder; 15% of 80 is 12.", 1, SAME),
    ("Calling `calculate` isn't needed: 15% of 80 is 12.", 1, SAME),
    # A name that is not a tool this turn.
    ("I'll call you Hollis.", 1, SAME),
    ("I'll call tonight.", 1, SAME),
    ("I should call `get_weather` for Paris.", 1, SAME),
    ("Let me use `send_email` to send it.", 1, SAME),
    ("I'll use the idea-refine skill for that.", 1, SAME),
    ("I need to call my mom later.", 1, SAME),
    ("Let me use a calculator: 15% of 80 is 12.", 1, SAME),
    ("I should call Calculate with 0.15 * 80.", 1, SAME),
    ("I'll run the numbers: 15% of 80 is 12.", 1, SAME),
    ("Let me try that again: 15% of 80 is 12.", 1, SAME),
]
# A plan that also states the result is an answer: the user already has 12.
STATED = [
    "I'll call `calculate` with 0.15*80 and the answer is 12.",
    "I'll call `calculate` with 0.15*80 which is 12.",
    "I'll call `calculate` with 0.15*80 (that's 12).",
    "I'll call `calculate` with 0.15*80 (12).",
    "I'll call `calculate` with 0.15*80 — it should be 12.",
    "I'll call `calculate` with 0.15*80 - it should be 12.",
    "I'll call `calculate` with 0.15*80 → 12.",
    "I'll call `calculate` with 0.15*80 -> 12.",
    "I'll call `calculate` with 0.15*80 ≈ 12.",
    "I'll call `calculate` with 0.15*80 to get 12.",
    "I'll call `calculate` with `0.15 * 80 = 12`.",
    "I'll call `calculate` with 0.15*80 which gives 12.",
    "I'll call `calculate` with 0.15*80 and get 12.",
    "I'll call `calculate` with 0.15*80 and it's 12.",
    "I'll call `calculate` with 0.15*80 which equals 12.",
    "I'll call `calculate` with 0.15*80 which comes to 12.",
    "I'll call `calculate` with 0.15*80 and expect 12.",
    "I'll call `calculate` with 0.15*80 and report 12.",
    "I'll call `calculate` with 0.15*80 and you'll get 12.",
    "I'll call `calculate` with 0.15*80 and I got 12.",
    "I'll call `calculate` with 0.15 × 80 which is twelve.",
    "I should call `calculate` with 0.15 * 80 to get twelve.",
    "I'll call `calculate` with 0.15*80 so result=12.",
    "Let me call `calculate(0.15*80 = 12)`.",
    "Let me call `calculate(expression='0.15*80')` — that's 12.",
    "The user wants 15% of 80, which is 12.",
    "The user wants 15% of 80, which is 12. I should call `calculate`.",
    "The user wants 15% of 80 = 12. I should call `calculate`.",
    "The user wants 15% of 80 (that's 12). I should call `calculate`.",
    "Let me think: 15% of 80 is 12. I'll call `calculate`.",
    "I'll call `calculate`. Then I'll tell you it's 12.",
    "I'll call `calculate`. Then I'll say 12.",
]
KEEP += [(reply, 1, SAME) for reply in STATED]


@pytest.mark.parametrize("reply,requests,expected", KEEP, ids=[r[:40] for r, _, _ in KEEP])
def test_answers_and_near_misses_keep_their_old_result(calc, reply, requests, expected):
    client, _, answer = run([reply, SECOND], prompt=PROMPT, ask_quality=True,
                            model_led_preload=["calculate"])
    assert len(client.requests) == requests
    assert answer == (reply if expected is SAME else expected)
    assert not any(nudged(r) for r in client.requests)


@pytest.mark.parametrize("reply", [r for r, _, _ in KEEP], ids=[r[:40] for r, _, _ in KEEP])
def test_answers_and_near_misses_are_unchanged_on_the_rules_path(calc, reply):
    client, _, answer = run([reply, SECOND], prompt=PROMPT, ask_quality=False,
                            model_led_preload=["calculate"])
    assert len(client.requests) == 1 and answer == reply


@pytest.mark.parametrize("reply", STATED, ids=[r[:40] for r in STATED])
def test_a_stated_result_on_the_last_step_is_still_the_answer(calc, reply):
    # With no step left a plan is dropped; an answer must never be.
    client, _, answer = run([reply, SECOND], prompt=PROMPT, ask_quality=False,
                            model_led_preload=["calculate"], max_steps=1)
    assert len(client.requests) == 1
    assert answer == reply


def test_a_capability_answer_that_names_a_tool_is_kept(calc):
    reply = "I'll use `calculate` for exact arithmetic."
    client, _, answer = run([reply, SECOND], prompt="what can you do with numbers?",
                            ask_quality=True, model_led_preload=["calculate"])
    assert len(client.requests) == 1 and answer == reply
