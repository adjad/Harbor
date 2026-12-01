"""A send the user described is written and sent, not handed back for wording.

From a 2026-12-01 Ask export (described here in synthetic words only): "remind me
Friday afternoon to return the part, and schedule send Sam a message to return it".
The reminder ran; schedule_send never did. The reply asked for "the **exact message**
you want me to send". The claim nudge on that turn was also worded as if the user
had said it, and the reply thanked them for it.

Scripted model clients, synthetic tools and a scratch session store only. No model,
server lifespan, native tool, network or user data.
"""
import pytest

from service.agent import loop
from tests.test_model_led_integration import Approval, call, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)

PROMPT = ("can you remind me on friday afternoon to return the spare part "
          "and schedule send sam a message to return it")
ASKS = ("Reminder set for Friday at 3:00 PM.\n\nFor the message to Sam, I just need the "
        "**exact message** you want me to send him.")
HOST_NOTE = "Host note, not from the user"


@pytest.fixture(autouse=True)
def _model_only(monkeypatch):
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.delenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", raising=False)
    monkeypatch.setattr(loop, "audit", lambda *a, **k: None)


OWNER = {"claim_effect": lambda tool, args: {"admitted": True},
         "finish_effect": lambda claim, ok: True}


def _receipt(tool, effects, text):
    async def fake(**args):
        effects.append((tool.name, dict(args)))
        return text
    fake.__module__ = tool.func.__module__
    tool.func = fake


def _tools(register, effects=None):
    reminder = register("add_reminder", "assistant_tools", "assistant_write", parameters={
        "type": "object", "properties": {"title": {"type": "string"}, "due": {"type": "string"}},
        "required": ["title"], "additionalProperties": False})
    send = register("schedule_send", "action_tools", "scheduled_send", parameters={
        "type": "object", "properties": {"to": {"type": "string"}, "text": {"type": "string"},
                                         "when": {"type": "string"}},
        "required": ["to", "text", "when"], "additionalProperties": False})
    if effects is not None:
        _receipt(reminder, effects, "Reminder set: \u201cReturn the spare part\u201d \u2014 Fri at 3:00 PM.")
        _receipt(send, effects, "Scheduled: message to Sam on Fri at 3:00 PM.")


def _send_nudged(request):
    last = request["messages"][-1]
    return (last["role"] == "user" and HOST_NOTE in last["content"]
            and "Do not ask them for the wording" in last["content"])


# --- the patterns ------------------------------------------------------------------

@pytest.mark.parametrize("prompt", [
    PROMPT,
    "text Sam that I'm running late",
    "email Priya about the deck tomorrow",
    "send mom a message saying happy birthday",
    "message the group asking who's driving",
])
def test_a_send_with_its_gist(prompt):
    assert loop._ASK_SEND_WITH_GIST.search(prompt)


@pytest.mark.parametrize("prompt", ["text dad", "send an email", "message sam"])
def test_a_bare_send_has_no_gist(prompt):
    assert not loop._ASK_SEND_WITH_GIST.search(prompt)


@pytest.mark.parametrize("reply", [
    ASKS,
    "What would you like me to say to Sam?",
    "What should the message say?",
    "Please provide the text you'd like to send.",
    "Could you share the specific wording?",
])
def test_replies_that_hand_back_the_wording(reply):
    assert loop._ASK_WANTS_WORDING.search(reply)


@pytest.mark.parametrize("reply", [
    "Scheduled for Friday at 3 PM: \"Hey Sam, can you return the part?\"",
    "Which Sam do you mean, Sam Lee or Sam Ortiz?",
    "I sent the message to Sam.",
])
def test_other_replies_do_not(reply):
    assert not loop._ASK_WANTS_WORDING.search(reply)


# --- the loop --------------------------------------------------------------------

def test_a_described_send_is_nudged_once_and_then_called(synthetic):
    effects, register = synthetic
    _tools(register, effects)
    client, _, _ = run(
        [[call("add_reminder", title="Return the spare part", due="Friday 3 PM")],
         ASKS,
         [call("schedule_send", to="Sam", text="Hey Sam, can you return the part?",
               when="Friday 3 PM")],
         "Done: reminder set and the message to Sam is scheduled."],
        prompt=PROMPT, ask_quality=True, model_led_preload=["add_reminder", "schedule_send"],
        approval=Approval(allowed=True), **OWNER)
    assert _send_nudged(client.requests[2])
    assert client.requests[2]["messages"][-2] == {"role": "assistant", "content": ASKS}
    assert len(client.requests) == 4
    assert [name for name, _ in effects][0] == "add_reminder"


def test_the_nudge_fires_only_once(synthetic):
    effects, register = synthetic
    _tools(register, effects)
    client, _, answer = run(
        [[call("add_reminder", title="Return the spare part", due="Friday 3 PM")],
         ASKS, ASKS, "never reached"],
        prompt=PROMPT, ask_quality=True, model_led_preload=["add_reminder", "schedule_send"],
        approval=Approval(allowed=True), **OWNER)
    assert sum(_send_nudged(r) for r in client.requests) == 1
    assert len(client.requests) == 3


def test_a_bare_send_may_ask_what_to_say(synthetic):
    effects, register = synthetic
    _tools(register, effects)
    client, _, answer = run(
        ["What would you like me to say to Sam?", "never reached"],
        prompt="text sam", ask_quality=True, model_led_preload=["schedule_send"],
        approval=Approval(allowed=True), **OWNER)
    assert len(client.requests) == 1
    assert answer == "What would you like me to say to Sam?"
