"""A request that names the calculator is answered by the calculator.

"What is 48271 times 9173? Use the calculator." and "Use the calculate tool to
work out 48271 * 9173, then tell me the result." were answered from the small
model's head about two times in three, with a confident wrong product
(442,617,083; the right one is 442,789,883). Nothing made the tool run: the
rules path offered calculate among a dozen tools, or none at all, and a
model-led Ask turn only preloaded it.

Now the rules path forces calculate for a request that names the calculator
and holds one sum the tool reads, and on any path a final reply that skipped
the calculator is dropped: the host runs it once on the sum as written and the
answer comes from its result.

The keep table pins the requests that must route as they did before. Each was
run through the router before this change and returned the forced tool and
needs_tools recorded here.
"""
import asyncio

import pytest

from service.agent import loop
from service.router import common_claims
from service.router.router import route
from service.tools import conversions
from tests.test_model_led_integration import call, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)

RIGHT = "442,789,883"
WRONG_NUMBER = "442,617,083"
WRONG = f"48271 × 9173 = {WRONG_NUMBER}."
ANSWER = f"48271 × 9173 = {RIGHT}."
SMOKE = {
    "What is 48271 times 9173? Use the calculator.": "48271 times 9173",
    "Use the calculate tool to work out 48271 * 9173, then tell me the result.": "48271 * 9173",
}
ANNOUNCE_NUDGE = "nothing has run. Call the tool now"


@pytest.fixture(autouse=True)
def _model_only(monkeypatch):
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.delenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", raising=False)
    monkeypatch.setattr(loop, "audit", lambda *a, **k: None)


@pytest.fixture
def calc(synthetic):
    """The real arithmetic behind a synthetic registration."""
    effects, register = synthetic
    tool = register("calculate", "conversions", "compute", parameters={
        "type": "object", "properties": {"expression": {"type": "string"}},
        "required": ["expression"]})

    async def calculate(expression):
        effects.append(("calculate", {"expression": expression}))
        return conversions.calculate(expression)
    tool.func = calculate
    return effects


def shown(events):
    return [e.get("text") or "" for e in events if e["type"] == "text"]


def results(events):
    return [e.get("result") or "" for e in events if e["type"] == "tool_result"]


def sent(request):
    return " ".join(str(m.get("content") or "") for m in request["messages"])


# --- The bug: a product from the model's head ------------------------------------

@pytest.mark.parametrize("ask_quality", [True, False])
@pytest.mark.parametrize("prompt", SMOKE)
def test_a_model_led_reply_without_the_calculator_is_answered_from_it(calc, prompt, ask_quality):
    client, events, answer = run([WRONG, ANSWER], prompt=prompt, ask_quality=ask_quality,
                                 model_led_preload=["calculate"])
    assert calc == [("calculate", {"expression": SMOKE[prompt]})]
    assert RIGHT in results(events)
    assert len(client.requests) == 2
    # The wrong reply is never shown and never sent back to the model.
    assert not any(WRONG_NUMBER in text for text in shown(events))
    assert WRONG_NUMBER not in sent(client.requests[1]) and RIGHT in sent(client.requests[1])
    assert answer == ANSWER


@pytest.mark.parametrize("prompt", SMOKE)
def test_the_rules_path_forces_the_calculator(prompt):
    decision = asyncio.run(route(prompt, test_mode=True))
    assert decision.force_first_tool == "calculate"
    assert decision.tool_subset == ["calculate"] and decision.needs_tools


@pytest.mark.parametrize("prompt", SMOKE)
def test_a_forced_step_that_still_answers_from_its_head_is_answered_from_the_calculator(calc, prompt):
    client, events, answer = run([WRONG, WRONG, WRONG, ANSWER], prompt=prompt, model_led_discovery=False,
                                 tools=["calculate"], force_first_tool="calculate")
    # The force reaches the model: one tool, required, on all three attempts.
    assert [r["tool_choice"] for r in client.requests[:3]] == ["required"] * 3
    assert {s["function"]["name"] for s in client.requests[0]["tools"]} == {"calculate"}
    assert calc == [("calculate", {"expression": SMOKE[prompt]})]
    assert RIGHT in sent(client.requests[3])
    assert answer == ANSWER
    assert not any(WRONG_NUMBER in text for text in shown(events))


@pytest.mark.parametrize("ask_quality", [True, False])
def test_no_step_left_still_answers_with_the_calculators_number(calc, ask_quality):
    prompt = next(iter(SMOKE))
    client, events, answer = run([WRONG, ANSWER], prompt=prompt, ask_quality=ask_quality,
                                 model_led_preload=["calculate"], max_steps=1)
    assert calc == [("calculate", {"expression": "48271 times 9173"})]
    assert RIGHT in answer and WRONG_NUMBER not in answer
    assert not any(WRONG_NUMBER in text for text in shown(events))


SKIPPED = [
    WRONG,
    "The product is about 442.6 million.",
    "I should call `calculate` with `48271 * 9173`.",
    'calculate(expression="48271*9173")',
    "I can't use a calculator, but it's roughly 442 million.",
    RIGHT,
]


@pytest.mark.parametrize("reply", SKIPPED, ids=[r[:30] for r in SKIPPED])
def test_every_reply_that_skipped_the_calculator_gets_one_host_run_and_no_nudge(calc, reply):
    client, events, answer = run([reply, ANSWER, "never reached"], prompt=next(iter(SMOKE)),
                                 ask_quality=True, model_led_preload=["calculate"])
    assert len(client.requests) == 2
    assert calc == [("calculate", {"expression": "48271 times 9173"})]
    assert not any(ANNOUNCE_NUDGE in sent(r) for r in client.requests)
    assert answer == ANSWER


def test_the_models_own_call_is_not_repeated(calc):
    client, _, answer = run([[call("calculate", expression="48271*9173")], ANSWER, "never reached"],
                            prompt=next(iter(SMOKE)), ask_quality=True, model_led_preload=["calculate"])
    assert calc == [("calculate", {"expression": "48271*9173"})]
    assert len(client.requests) == 2 and answer == ANSWER


def test_the_host_runs_it_once_and_never_loops(calc):
    client, _, answer = run([WRONG, "I should call `calculate` with 48271*9173.", ANSWER, "never reached"],
                            prompt=next(iter(SMOKE)), ask_quality=True, model_led_preload=["calculate"])
    assert calc == [("calculate", {"expression": "48271 times 9173"})]
    # The plan after the host's run gets the ordinary one announce nudge.
    assert len(client.requests) == 3 and ANNOUNCE_NUDGE in sent(client.requests[2])
    assert answer == ANSWER


def test_test_mode_keeps_the_plan(calc):
    client, _, answer = run([WRONG, "never reached"], prompt=next(iter(SMOKE)), ask_quality=True,
                            model_led_preload=["calculate"], test_mode=True)
    assert len(client.requests) == 1 and not calc and answer == WRONG


def test_a_turn_that_withholds_the_calculator_is_left_alone(calc):
    reply = "I can't run the calculator here."
    client, _, answer = run([reply, "never reached"], prompt=next(iter(SMOKE)), ask_quality=True,
                            model_led_preload=["calculate"], forbidden_tools=frozenset({"calculate"}))
    assert len(client.requests) == 1 and not calc and answer == reply


@pytest.mark.parametrize("prompt", [
    "What is 48271 times 9173?",                      # a bare sum: the model may answer it
    "how do I use the calculator on my Mac?",
    "Don't use the calculator, what's 48271 * 9173?",
    "What is 48271 times 9173? Use the calculator and email the answer to Sam.",
])
def test_a_request_that_does_not_name_the_calculator_for_one_sum_keeps_the_reply(calc, prompt):
    client, _, answer = run([ANSWER, "never reached"], prompt=prompt, ask_quality=True,
                            model_led_preload=["calculate"])
    assert len(client.requests) == 1 and not calc and answer == ANSWER


# --- Which requests name the calculator for one sum ------------------------------

CHANGED = [
    ("What is 48271 times 9173? Use the calculator.", "48271 times 9173"),
    ("Use the calculate tool to work out 48271 * 9173, then tell me the result.", "48271 * 9173"),
    ("Use the calculator to work out 48271 * 9173", "48271 * 9173"),
    ("Please use a calculator: 48271 x 9173", "48271 x 9173"),
    ("What's 48271 * 9173? Please use the calculator.", "48271 * 9173"),
    ("Work out 48271 times 9173 using the calculator.", "48271 times 9173"),
    ("What is 48271 times 9173 with a calculator?", "48271 times 9173"),
    ("Can you use the calculator for 48271 * 9173?", "48271 * 9173"),
    ("Using the calculator, what is 48271 times 9173?", "48271 times 9173"),
    ("Calculate 48271 * 9173 and tell me the result.", "48271 * 9173"),
    ("Use your calculator to compute 1234.5 / 6.7", "1234.5 / 6.7"),
    ("What is 18% of 64.50? Use the calculator.", "18% of 64.50"),
    ("Use the calculator. What is 48271 times 9173?", "48271 times 9173"),
    ("use calculate for 48,271 x 9,173", "48,271 x 9,173"),
    ("What's 15 percent of 80, using the calculator", "15 percent of 80"),
]
# Already forced to calculate before this change; the sum now also guards the reply.
ALREADY_FORCED = [
    ("calculate 48271 * 9173", "48271 * 9173"),
    ("Can you calculate 48271 times 9173?", "48271 times 9173"),
    ("calculate 15% of 80", "15% of 80"),
]
# (request, forced tool, needs_tools) as route() returned them before this change.
KEEP = [
    ("What is 48271 times 9173?", "calculate", True),
    ("what's 48271 * 9173", "calculate", True),
    ("What is 3 - 1?", "calculate", True),
    ("calculate my tax bracket from my emails", None, True),
    ("what's on my calendar, and use the calculator app icon", None, True),
    ("open Calculator", None, True),
    ("Open the Calculator app", None, True),
    ("how do I use the calculator on my Mac?", None, True),
    ("How do I use the calculator to work out 15 * 4 on my Mac?", None, True),
    ("calculate the tip on $48.50 at 18%", None, False),
    ("what is 9/11", None, True),
    ("calculate 9/11", None, False),
    ("Use the calculator to work out 9/11", None, True),
    ("What's 24/7 using the calculator?", None, True),
    ("Remind me at 12 times 3", None, True),
    ("Remind me at 12 times 3, use the calculator", None, False),
    ("Call 555-1234", None, True),
    ("What's 555-1234? Use the calculator.", None, True),
    ("Convert 5 miles to km using the calculator", None, True),
    ("convert 5 miles to km", "convert_units", True),
    ("What was the result of the calculation you just did?", None, True),
    ("Can you check that multiplication with the calculator?", None, True),
    ("Did you use the calculator for 48271 * 9173?", None, True),
    ("I used the calculator for 5 * 3, was that right?", None, True),
    ("Don't use the calculator, what's 48271 * 9173?", None, False),
    ("What is 48271 * 9173 without a calculator?", None, True),
    ("Use the calculator app to work out 48271 * 9173", None, True),
    ("What is 48271 times 9173? Use the calculator and email the answer to Sam.", None, True),
    ("Use the calculator to work out 48271 * 9173 and text it to Dana", None, True),
    ("What is the square root of 144? Use the calculator.", None, True),
    ("Use the calculator to work out $48.50 * 3", None, True),
    ("Is 48271 times 9173 bigger than a million? Use the calculator.", None, True),
    ("Use the calculator", None, True),
    ("What is 48271 times 9173 on the calculator app?", None, True),
    ("Use the calculator to work out 2 to the power of 10", None, True),
    ("What time is it? Use the calculator.", None, True),
    ("Add 5 + 3 to my shopping list, use the calculator", None, True),
    ("Calculate days between 3/4 and 5/6", None, True),
    ("Use the calculator to multiply 48271 by 9173", None, True),
    ("What is 2 + 2? Don't use the calculator.", None, False),
]


@pytest.mark.parametrize("prompt,expression", CHANGED + ALREADY_FORCED)
def test_a_named_calculator_with_one_sum_is_read(prompt, expression):
    assert common_claims.explicit_calculation(prompt) == expression
    assert conversions.calculate(expression)[:1].isdigit()
    decision = asyncio.run(route(prompt, test_mode=True))
    assert decision.force_first_tool == "calculate" and decision.tool_subset == ["calculate"]


@pytest.mark.parametrize("prompt,force,needs_tools", KEEP, ids=[k[0][:40] for k in KEEP])
def test_everything_else_routes_as_before(prompt, force, needs_tools):
    assert common_claims.explicit_calculation(prompt) == ""
    decision = asyncio.run(route(prompt, test_mode=True))
    assert decision.force_first_tool == force and decision.needs_tools is needs_tools
    assert "named calculator" not in decision.reason
