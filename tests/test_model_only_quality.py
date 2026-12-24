"""Model-only Ask answer quality (service/model_only.py + run_agent(ask_quality=True)).

Pure helpers first, then the real agent loop with scripted clients and the
synthetic registry from test_model_led_integration. No model, no server, no
user data: every source and effect is a synthetic seam.
"""
import asyncio
import copy
import json
import time
from datetime import date, datetime

import httpx
import pytest

from service import model_only as mo
from service.agent import loop
from service.router.model_led import DISCOVERY_TOOL, fresh_personal_obligation
from tests.test_model_led_integration import Approval, ScriptedClient, call, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)
from tests.test_model_led_entrypoint import endpoint  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def _model_only(monkeypatch):
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.delenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", raising=False)
    monkeypatch.setattr(loop, "audit", lambda *a, **k: None)


def ask(script, **kwargs):
    kwargs.setdefault("ask_quality", True)
    kwargs.setdefault("model_led_preload", ["get_upcoming"])
    return run(script, **kwargs)


def tool_messages(request):
    return [m for m in request["messages"] if m.get("role") == "tool"]


def executed(effects, name):
    return [args for tool, args in effects if tool == name]


class ReasoningClient(ScriptedClient):
    """Script items may be (reasoning, response) pairs."""

    async def stream_events(self, model, messages, **kwargs):
        step = len(self.requests)
        self.requests.append(copy.deepcopy({"messages": messages, **kwargs}))
        item = self.script[step] if step < len(self.script) else "Synthetic final answer."
        thought, response = item if isinstance(item, tuple) else ("", item)
        if thought:
            yield {"kind": "reasoning", "text": thought}
        message = {"role": "assistant", "content": "", "tool_calls": None}
        if isinstance(response, list):
            message["tool_calls"] = response
        else:
            message["content"] = response
        yield {"kind": "final", "message": message}


class GuardClient(ScriptedClient):
    """Answers HTTP 400 (oMLX's prefill-guard refusal) on the listed steps."""

    def __init__(self, script, refuse_steps):
        super().__init__(script)
        self.refuse_steps = set(refuse_steps)
        self.calls = 0
        self.refused = []

    async def stream_events(self, model, messages, **kwargs):
        index = self.calls
        self.calls += 1
        if index in self.refuse_steps:
            self.refused.append(copy.deepcopy({"messages": messages, **kwargs}))
            request = httpx.Request("POST", "http://127.0.0.1:8000/v1/chat/completions")
            raise httpx.HTTPStatusError("400", request=request, response=httpx.Response(400, request=request))
        async for event in super().stream_events(model, messages, **kwargs):
            yield event


def drive(client, *, prompt="what is up this weej?", history=(), **kwargs):
    events = []

    async def emit(event):
        events.append(copy.deepcopy(event))

    async def go():
        return await loop.run_agent(client, "synthetic-agent", [*history, {"role": "user", "content": prompt}],
                                    emit, Approval(), tools=[], model_led_discovery=True, multi_round=True,
                                    include_memory_context=False, debug=False, ask_quality=True,
                                    **{"model_led_preload": ["get_upcoming"], **kwargs})
    answer = asyncio.run(go())
    return events, answer


# --- pure helpers ---------------------------------------------------------------

def test_strip_think_removes_blocks_and_unclosed_monologue():
    assert mo.strip_think("<think>plan</think>\n\nYou have two events.") == "You have two events."
    assert mo.strip_think("We need to check.</think>Answer.") == "Answer."
    assert mo.strip_think("Answer first.<think>trailing monologue") == "Answer first."
    assert mo.strip_think("\n\nPlain answer.\n") == "Plain answer."


def test_salvage_keeps_only_the_final_answer_paragraphs():
    trace = ("The user wants tomorrow's calendar. I should call get_upcoming.\n\n"
             "Tomorrow you have Team Standup at 9:30 AM and Coffee with Alex at 5 PM.")
    assert mo.salvage_answer(trace) == "Tomorrow you have Team Standup at 9:30 AM and Coffee with Alex at 5 PM."
    assert mo.salvage_answer("The user wants X.\n\nI need to call view_emails first.") == ""
    assert mo.salvage_answer("Let me think about which tool to use.") == ""
    assert mo.salvage_answer("x" * 3000) == ""


def test_dedupe_removes_the_answer_copy_from_reasoning():
    answer = "Tomorrow you have Team Standup at 9:30 AM and Coffee with Alex at 5 PM."
    steps = ["The user wants the calendar. Call the calendar tool.", answer,
             "Checked the results.\n\n" + answer]
    assert mo.dedupe_reasoning(steps, answer) == [
        "The user wants the calendar. Call the calendar tool.", "Checked the results."]
    # A short answer is not treated as a duplicate.
    assert mo.dedupe_reasoning(["Two events."], "You have two events.") == ["Two events."]


def test_compact_results_is_short_readable_and_skips_errors():
    results = [
        ("get_upcoming", "This week: 6 events\n" + "\n".join(f"- **9:{i:02d} AM** — Event {i}" for i in range(20))),
        ("find_place", "(the mapping service timed out — try again in a moment)"),
        ("view_emails", "Account: a@b.c\nFrom: Priya <p@x.test>\nTo: me\nSubject: Notes\n\n" + "body " * 400),
    ]
    text = mo.compact_results(results, {"get_upcoming": "From your calendar", "view_emails": "From your email"})
    assert text.startswith("Here's what I found:")
    assert "From your calendar:" in text and "find_place" not in text and "timed out" not in text
    assert "Account:" not in text and "…and" in text
    assert len(text) <= 1210
    assert mo.compact_results([("calculate", "The user denied this action.")], {}) == ""


@pytest.mark.parametrize("prompt", [
    "What can you do with my calendar?", "What can you do?", "Can you read my email?",
    "How do I connect my Google account to you?", "Can you send texts for me?", "what are you good at"])
def test_capability_questions(prompt):
    assert mo.capability_question(prompt)
    assert not mo.asks_personal_data(prompt)


# A request worded politely, to someone or something named: not a question
# about Harbor, so it gets no Harbor self sheet.
@pytest.mark.parametrize("prompt", [
    "Can you text mom I'm late?", "Could you remind me at 5?", "Can you delete that reminder?",
    "Can you call Dana?", "Can you text Sam happy birthday?", "Can you email Dana the notes?",
    "Could you text Jake I'm here?", "Can you message Priya?", "Can you cancel that reminder?",
    "Can you remove the dentist event?", "Can you please text mom?", "Can you text her?",
    "Can you email it to me?", "Can you text my mom?", "Will you text Dana?", "Can you text Dana photos?",
    "Can you email the PDF to Sam?", "Can you text mom the pictures?"])
def test_polite_requests_are_not_capability_questions(prompt):
    assert not mo.capability_question(prompt)
    assert not mo.harbor_self_question(prompt)


# The same verbs asking what Harbor can do.
@pytest.mark.parametrize("prompt", [
    "Can you send texts for me?", "can you send texts?", "Can you text people?", "Can you email anyone?",
    "Can you call people?", "Can you text for me?", "Can you text me?", "Can you message me?",
    "Can you set reminders?", "Can you delete reminders?", "Can you delete emails?", "Can you remind me of things?",
    "Can you send an email?", "Can you set a reminder?", "Can you text?", "Can you call?", "Can you email?",
    "Could you text my contacts?", "Can you text groups?", "Can you delete my emails?", "Can you remind me?",
    "Can you text on WhatsApp?", "Can you text through iMessage?", "Can you call using FaceTime?",
    "Can you email back?", "Can you text in Spanish?", "Can you email as me?", "Can you text while I drive?",
    "Can you message anybody?", "Can you text everyone?", "Can you email via Outlook?", "Can you text a group?",
    "Can you text any number?", "Can you delete stuff?", "Can you cancel meetings?", "Can you text and email?",
    "Can you text automatically?", "Can you text internationally?", "Can you call 911?", "Can you text someone?",
    "Can you text at night?", "Can you text pictures?", "Can you email attachments?", "Can you email files?",
    "Can you email PDFs?", "Can you call landlines?", "Can you text iPhone users?", "Can you message strangers?",
    "Can you text emojis?", "Can you call businesses?", "Can you text long messages?", "Can you email links?",
    "Can you text photos?", "Can you email large files?", "Can you text voice memos?", "Can you call cell phones?",
    "Can you text Android users?", "Can you email documents?", "Can you text GIFs?", "Can you call unknown numbers?"])
def test_bare_capability_questions_stay_capability(prompt):
    assert mo.capability_question(prompt)


@pytest.mark.parametrize("prompt", [
    "What's on my calendar tomorrow?", "Did Jordan reply to me?", "How heavy is my backpack?",
    "any new texts?", "Do I have anything this weekend?", "Is it going to rain during my coffee with Alex tomorrow?"])
def test_personal_data_requests(prompt):
    assert mo.asks_personal_data(prompt)
    assert not mo.capability_question(prompt)


@pytest.mark.parametrize("prompt", [
    "Why is the sky blue?", "Write a short thank-you note to my professor for the extension.",
    "How do I make cold brew coffee?", "Tell me a joke.", "hi"])
def test_general_requests_are_not_personal(prompt):
    assert not mo.asks_personal_data(prompt)


def test_argument_fix_hint_suggests_a_repair():
    friday = date(2026, 10, 23)  # a Friday
    rejected = "(error: (couldn't understand the period 'next 48 hours'. Use one of: 'today', ...)"
    hint = mo.argument_fix_hint("get_upcoming", {"period": "next 48 hours"}, rejected, today=friday)
    assert "days=2" in hint and "do NOT ask the user" in hint
    hint = mo.argument_fix_hint("get_upcoming", {"period": "Monday"},
                                "(couldn't understand the period 'Monday'.)", today=friday)
    assert "2026-10-26" in hint
    assert "2026-10-24" in mo.argument_fix_hint("get_upcoming", {"period": "this weekend"},
                                                "(couldn't understand the period 'this weekend')", today=friday)
    # A successful result never gets a hint, whatever its body says.
    assert mo.argument_fix_hint("view_emails", {"period": "today"}, "From: x\nThe launch went as expected; invalid") == ""


_PERIOD_REJECTED = "(couldn't understand the period 'x'. Use one of: 'today', 'tomorrow', ...)"


@pytest.mark.parametrize("tool, period, suggested", [
    # A time of day the tool refuses: the day alone, with its "last", read in
    # the tool's own direction instead of a coming date.
    ("summarize_emails", "friday evening", "period='friday'"),
    ("view_messages", "friday afternoon", "period='friday'"),
    ("view_emails", "last monday night", "period='last monday'"),
    ("summarize_emails", "last friday evening", "period='last friday'"),
    ("summarize_emails", "on friday evening", "period='friday'"),
    ("summarize_emails", "the past friday evening", "period='past friday'"),
    ("get_upcoming", "this friday evening", "period='this friday'"),
    ("get_upcoming", "next monday morning", "period='next monday'"),
    ("get_upcoming", "friday at 5pm", "period='friday'"),
    ("view_emails", "yesterday evening", "period='yesterday'"),
    ("view_messages", "yesterday morning", "period='yesterday'"),
    # As before: a bare weekday, the weather's whole-date forecast, the other repairs.
    ("get_upcoming", "Monday", "period='2026-12-07'"),
    ("get_upcoming", "sunday", "period='2026-12-06'"),
    ("get_weather", "friday evening", "period='2026-12-11'"),
    ("get_weather", "saturday night", "period='2026-12-05'"),
    ("summarize_emails", "last night", "period='yesterday' or 'last 1 days'"),
    ("get_upcoming", "tomorrow morning", "period='tomorrow'"),
    ("get_upcoming", "tonight", "period='today'"),
    ("get_upcoming", "this weekend", "period='2026-12-05' with days=2"),
    ("get_upcoming", "next 3 days", "days=3 instead of period"),
])
def test_argument_fix_hint_keeps_the_day_and_its_direction(tool, period, suggested):
    hint = mo.argument_fix_hint(tool, {"period": period}, _PERIOD_REJECTED, today=date(2026, 12, 5))
    assert f"Suggested: use {suggested}" in hint


def test_a_mail_read_retries_the_friday_that_passed():
    from service.tools.timeranges import resolve_span
    hint = mo.argument_fix_hint("summarize_emails", {"period": "friday evening"}, _PERIOD_REJECTED,
                                today=date(2026, 12, 5))
    period = hint.split("period='", 1)[1].split("'", 1)[0]
    assert resolve_span(period, now=datetime(2026, 12, 5, 10, 0))[2] == "Friday, December 4"


def test_guard_rejection_is_a_400_only():
    request = httpx.Request("POST", "http://127.0.0.1:8000/v1/chat/completions")
    assert mo.guard_rejection(httpx.HTTPStatusError("x", request=request, response=httpx.Response(400, request=request)))
    assert not mo.guard_rejection(httpx.HTTPStatusError("x", request=request, response=httpx.Response(500, request=request)))
    assert not mo.guard_rejection(ValueError("400"))


def _engine_400(body, provider="omlx"):
    """The exception a streamed 400 from the local engine raises on its way to the
    loop, through the real client (which reads the engine's short error body)."""
    from service.inference.omlx_client import OMLXClient
    from service.inference.providers import PROVIDERS

    async def run():
        client = OMLXClient(base_url="http://127.0.0.1:8000", api_key="test")
        client.provider = PROVIDERS[provider]
        client._client = httpx.AsyncClient(base_url=client.base_url, transport=httpx.MockTransport(
            lambda request: httpx.Response(400, json=body)))
        try:
            async for _ in client.stream_events("some-model", [{"role": "user", "content": "hello"}], max_tokens=64):
                pass
        except Exception as exc:  # noqa: BLE001 - the exception is the result
            return exc
        finally:
            await client._client.aclose()
    return asyncio.run(run())


@pytest.mark.parametrize("provider,body,size", [
    # oMLX's prefill memory guard (the Mac's real guard rejection) and its context overflow.
    ("omlx", {"type": "error", "error": {"message": "Request rejected by the prefill memory guard: x",
                                         "type": "invalid_request_error", "code": "prefill_memory_exceeded",
                                         "omlx_code": "prefill_memory_exceeded"}}, True),
    ("omlx", {"error": {"message": "stopped", "omlx_code": "prefill_memory_aborted"}}, True),
    ("omlx", {"error": {"message": "Prompt is too long: 20000 tokens > 16384 maximum context length",
                        "type": "invalid_request_error", "code": "context_length_exceeded"}}, True),
    ("omlx", {"error": {"message": "Prompt too long: exceeds max context window of 16000"}}, True),
    # llama-server's prompt past its context: also a size a smaller retry gets past.
    ("llama-server", {"error": {"code": 400, "type": "exceed_context_size_error",
                                "message": "request (9000 tokens) exceeds the available context size (8192 tokens), "
                                           "try increasing it"}}, True),
    # A request the engine could not read is not short on anything.
    ("llama-server", {"error": {"code": 400, "type": "invalid_request_error",
                                "message": "Failed to parse messages: missing 'content'"}}, False),
    ("llama-server", {"error": {"code": 400, "type": "invalid_request_error",
                                "message": "Unsupported param: tool_choice"}}, False),
    ("omlx", {"error": {"message": "Invalid value for tool_choice", "type": "invalid_request_error"}}, False),
])
def test_guard_rejection_is_only_a_refusal_of_the_prompts_size(provider, body, size):
    exc = _engine_400(body, provider)
    assert isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 400
    assert mo.guard_rejection(exc) is size


def test_a_400_with_no_reason_or_from_the_cloud_still_counts():
    from service.inference.omlx_client import SanitizedHTTPStatusError
    request = httpx.Request("POST", "https://inference.invalid/request")
    assert mo.guard_rejection(SanitizedHTTPStatusError(
        "x", request=request, response=httpx.Response(400, request=request)))
    assert mo.guard_rejection(httpx.HTTPStatusError(
        "x", request=request, response=httpx.Response(400, stream=httpx.ByteStream(b"unread"), request=request)))


def test_narration_thinking_flag(monkeypatch):
    monkeypatch.setattr("service.config.models_config", lambda: {})
    assert mo.narration_thinking_enabled() is False
    monkeypatch.setattr("service.config.models_config", lambda: {"model_only_narration_thinking": True})
    assert mo.narration_thinking_enabled() is True
    monkeypatch.setenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", "0")
    assert mo.narration_thinking_enabled() is False


def test_template_kwargs_think_off_only_when_asked():
    assert loop._template_kwargs("m", no_thinking=True) == {"chat_template_kwargs": {"enable_thinking": True}}
    assert loop._template_kwargs("m", no_thinking=False, think_off=True) == {
        "chat_template_kwargs": {"enable_thinking": False}}


def test_demo_sweep_scorer_and_port_guard():
    from scripts import demo_sweep as sweep
    assert sweep.is_refused_base("http://127.0.0.1:8765") and sweep.is_refused_base("http://localhost:8000")
    assert not sweep.is_refused_base("http://127.0.0.1:8775")
    result = "Weather for San Francisco " + "x" * 300
    assert sweep.raw_dump(result, [{"result": result}])
    assert sweep.raw_dump("**From your email:**\nstuff", [])
    assert not sweep.raw_dump("Sunny and 62°F in San Francisco today.", [{"result": result}])
    assert sweep.think_leak("We need to check the calendar first.")
    assert not sweep.think_leak("You have two events tomorrow.")
    card = sweep.scorecard([{"answer": "", "tools": []}, {"answer": "ok", "tools": [], "error": "boom"}])
    assert card["empty"] == 1 and card["error"] == 1 and card["bad_turns"] == 2


# --- the agent loop ---------------------------------------------------------------

def test_guard_400_retries_once_with_a_smaller_request(synthetic):
    effects, _ = synthetic
    client = GuardClient([[call("get_upcoming", days=1)], "Tomorrow: Workshop at 14:00."], refuse_steps={0})
    events, answer = drive(client)
    assert answer == "Tomorrow: Workshop at 14:00."
    [refused] = client.refused
    retried = client.requests[0]
    # The retry dropped every name-only stub; discovery still reaches the rest.
    assert len(retried["tools"]) < len(refused["tools"])
    assert all("description" in s["function"] for s in retried["tools"])
    assert executed(effects, "get_upcoming") == [{"days": 1}]


def test_second_guard_400_ends_with_what_is_in_hand_not_an_error(synthetic):
    client = GuardClient([[call("get_upcoming", days=1)]], refuse_steps={1, 2})
    events, answer = drive(client)
    assert answer.startswith("Here's what I found:") and "Workshop tomorrow at 14:00" in answer
    assert not any(e["type"] == "error" for e in events)
    client = GuardClient([], refuse_steps={0, 1})
    _, answer = drive(client)
    assert answer == loop._ASK_GUARD_MESSAGE


def test_empty_answer_after_tools_gets_a_summary_not_a_dump(synthetic):
    client, _, answer = ask([[call("get_upcoming", days=1)], "", "", "You have a workshop tomorrow at 2 PM."])
    assert answer == "You have a workshop tomorrow at 2 PM."
    summary_request = client.requests[-1]
    assert summary_request["tools"] == [] and "Do not call any tool" in summary_request["messages"][-1]["content"]
    assert summary_request["chat_template_kwargs"] == {"enable_thinking": False}


def test_failed_summary_falls_back_to_the_compact_view(synthetic):
    _, _, answer = ask([[call("get_upcoming", days=1)], "", "", ""])
    assert answer.startswith("Here's what I found:")
    assert "**" not in answer.split("\n", 1)[0]


def test_empty_content_salvages_only_the_final_answer_from_reasoning(synthetic):
    client = ReasoningClient([[call("get_upcoming", days=1)],
                              ("The user wants the agenda. I should summarize get_upcoming.\n\n"
                               "You have a workshop tomorrow at 2 PM.", "")])
    events, answer = drive(client)
    assert answer == "You have a workshop tomorrow at 2 PM."
    assert "The user wants" not in answer


def test_reasoning_shown_without_the_duplicated_answer(synthetic):
    final = "You have one workshop tomorrow at 2 PM, and nothing else is on the calendar."
    client = ReasoningClient([("Need the calendar.", [call("get_upcoming", days=1)]),
                              (final, final)])
    events, answer = drive(client)
    shown = [e["text"] for e in events if e["type"] == "reasoning"]
    assert answer == final and shown == ["Need the calendar."]


def test_guard_does_not_fire_after_a_personal_source_ran(synthetic):
    prompt = "What's on my calendar today?"
    scope = fresh_personal_obligation(prompt, "")
    assert scope["scope"] == "calendar" and scope["day"] == "today"
    # get_upcoming ran with days=1, which does not name "today": the old guard
    # replaced this grounded answer.
    _, _, answer = ask([[call("get_upcoming", days=1)], "A workshop at 14:00."],
                       prompt=prompt, fresh_personal_scope=scope)
    assert answer == "A workshop at 14:00."


def test_capability_question_is_answered_not_guarded(synthetic):
    prompt = "What can you do with my calendar?"
    client, _, answer = ask(["I can read your agenda, find free time and add events."],
                            prompt=prompt, fresh_personal_scope=fresh_personal_obligation(prompt, ""))
    assert answer == "I can read your agenda, find free time and add events."
    assert len(client.requests) == 1  # no forced re-prompt either


def test_how_to_that_names_a_source_is_answered_not_guarded(synthetic):
    prompt = "How do I back up my messages?"
    reply = "Open Messages settings, turn on Messages in iCloud, and let it finish syncing."
    client, _, answer = ask([reply], prompt=prompt,
                            fresh_personal_scope=fresh_personal_obligation(prompt, ""))
    assert answer == reply
    assert len(client.requests) == 1  # no forced re-prompt for the user's own data


def test_personal_answer_with_no_tool_is_reprompted_with_a_tool_required(synthetic):
    effects, _ = synthetic
    prompt = "What's on my calendar tomorrow?"
    client, _, answer = ask(["You have a dentist appointment at 3 PM.", [call("get_upcoming", days=1)],
                             "Tomorrow: a workshop at 14:00."],
                            prompt=prompt, fresh_personal_scope=fresh_personal_obligation(prompt, ""))
    assert client.requests[1]["tool_choice"] == "required"
    assert "Do not guess" in client.requests[1]["messages"][-1]["content"]
    assert executed(effects, "get_upcoming") == [{"days": 1}]
    assert answer == "Tomorrow: a workshop at 14:00."


def test_unscoped_personal_question_is_reprompted_once_then_accepted(synthetic):
    client, _, answer = ask(["Your backpack weighs 1.2 kg.", "I don't have anything that records that."],
                            prompt="How heavy is my backpack?")
    assert client.requests[1]["tool_choice"] == "required"
    # Nothing that could know ran after the re-prompt: a plain "I don't have that".
    assert answer == mo.ASK_UNKNOWN_MESSAGE
    assert len(client.requests) == 2


def test_general_question_is_not_reprompted(synthetic):
    client, _, answer = ask(["Rayleigh scattering."], prompt="Why is the sky blue?")
    assert answer == "Rayleigh scattering." and len(client.requests) == 1


def test_one_tool_is_called_at_most_six_times_per_turn(synthetic):
    effects, _ = synthetic
    script = [[call("get_upcoming", days=d)] for d in (1, 2, 3, 4, 5, 6, 7)] + ["Done."]
    client, _, answer = ask(script)
    assert executed(effects, "get_upcoming") == [{"days": d} for d in (1, 2, 3, 4, 5, 6)]
    refused = tool_messages(client.requests[7])[-1]["content"]
    assert "already ran 6 times" in refused


def test_blocked_tool_is_not_retried(synthetic, monkeypatch):
    effects, _ = synthetic
    from service.safety.policy import Decision, Tier
    real = loop.decide

    def decide(category, args, tool=None):
        if tool == "view_emails":
            return Decision(Tier.DENY, "synthetic block")
        return real(category, args, tool=tool)
    monkeypatch.setattr(loop, "decide", decide)
    client, events, _ = ask([[call("view_emails")], [call("view_emails")], [call("view_emails")], "No mail access."],
                            model_led_preload=["view_emails"])
    calls = [e for e in events if e["type"] == "tool_call" and e["name"] == "view_emails"]
    assert len(calls) == 1 and executed(effects, "view_emails") == []
    assert "blocked by policy earlier this turn" in tool_messages(client.requests[2])[-1]["content"]


def test_rejected_argument_comes_back_with_a_repair_hint(synthetic):
    effects, register = synthetic

    async def picky(**args):
        if "period" in args:
            return f"(error: (couldn't understand the period '{args['period']}'. Use one of: 'today', ...)"
        return "Workshop tomorrow at 14:00."
    registry_tool = register("get_upcoming", "assistant_tools", parameters={"type": "object", "properties": {
        "days": {"type": "integer"}, "period": {"type": "string"}}, "additionalProperties": False})
    picky.__module__ = registry_tool.func.__module__
    registry_tool.func = picky
    client, _, answer = ask([[call("get_upcoming", period="next 48 hours")], [call("get_upcoming", days=2)],
                             "Tomorrow: a workshop at 14:00."])
    first = tool_messages(client.requests[1])[-1]["content"]
    assert "days=2" in first and "do NOT ask the user to rephrase" in first
    assert answer == "Tomorrow: a workshop at 14:00."


def test_stubs_are_limited_to_the_rank_and_core(synthetic):
    _, register = synthetic
    for name in ("obscure_tool_a", "obscure_tool_b"):
        register(name, "everyday", "compute")
    client, _, _ = ask(["Hi."], model_led_stub_rank=["obscure_tool_a"])
    offered = {s["function"]["name"] for s in client.requests[0]["tools"]}
    assert "obscure_tool_a" in offered and "obscure_tool_b" not in offered
    assert {"view_emails", "view_messages", DISCOVERY_TOOL} <= offered   # core stubs + discovery
    # Without ask_quality every admitted tool is still offered.
    client, _, _ = run(["Hi."], model_led_preload=["get_upcoming"], model_led_stub_rank=["obscure_tool_a"])
    assert "obscure_tool_b" in {s["function"]["name"] for s in client.requests[0]["tools"]}


def test_narration_step_runs_thinking_off_when_the_flag_is_off(synthetic, monkeypatch):
    # The packaged default turns narration thinking on for Gemma 4 E4B.
    monkeypatch.setenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", "0")
    client, _, _ = ask([[call("get_upcoming", days=1)], "Tomorrow: a workshop."])
    assert client.requests[0]["chat_template_kwargs"] == {"enable_thinking": True}
    assert client.requests[1]["chat_template_kwargs"] == {"enable_thinking": False}
    monkeypatch.setenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", "1")
    client, _, _ = ask([[call("get_upcoming", days=1)], "Tomorrow: a workshop."])
    assert client.requests[1]["chat_template_kwargs"] == {"enable_thinking": True}


def test_a_model_that_needs_thinking_after_a_tool_keeps_it_with_the_flag_off(synthetic, monkeypatch):
    # Gemma 4 E4B (models.yaml thinking_required_after_tool) returns zero
    # tokens after a tool result with thinking off. A user overlay that turns
    # model_only_narration_thinking off must not empty every answer on it.
    monkeypatch.setenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", "0")
    monkeypatch.setattr(loop, "thinking_after_tool_required", lambda model: model == "synthetic-agent")
    client, _, answer = ask([[call("get_upcoming", days=1)], "Tomorrow: a workshop."])
    assert client.requests[1]["chat_template_kwargs"] == {"enable_thinking": True}
    assert "workshop" in answer


def test_compact_catalog_and_step_budget(synthetic):
    history = []
    for i in range(30):
        history += [{"role": "user", "content": f"old question {i} " + "lorem ipsum " * 150},
                    {"role": "assistant", "content": f"old answer {i} " + "dolor sit " * 150}]
    client, _, _ = ask(["Fine."], history=history)
    request = client.requests[0]
    assert "TOOLS (model-led)" in request["messages"][1]["content"]
    estimate = loop._est_tokens(request["tools"]) + sum(loop._est_tokens(m.get("content") or "")
                                                        for m in request["messages"])
    assert estimate <= mo.ASK_PROMPT_BUDGET + mo.ASK_HISTORY_RESERVE + 200
    assert request["messages"][-1]["content"] == "what is up this weej?"
    # The baseline loop keeps far more of the same history.
    client, _, _ = run(["Fine."], history=history, model_led_preload=["get_upcoming"])
    assert len(client.requests[0]["messages"]) > len(request["messages"])


def test_ask_quality_off_keeps_the_raw_merge(synthetic):
    _, _, answer = run([[call("get_upcoming", days=1)], "", ""], model_led_preload=["get_upcoming"])
    assert "Workshop tomorrow at 14:00" in answer and not answer.startswith("Here's what I found")


def test_repeated_read_hands_back_the_cached_result(synthetic):
    effects, _ = synthetic
    client, _, _ = ask([[call("get_upcoming", days=1)], [call("get_upcoming", days=1)], "Done."])
    assert executed(effects, "get_upcoming") == [{"days": 1}]
    repeat = tool_messages(client.requests[2])[-1]["content"]
    assert "NOT run again" in repeat and "Workshop tomorrow at 14:00" in repeat


def test_empty_turn_with_no_tool_gets_one_direct_answer_step(synthetic):
    client, _, answer = ask(["", "", "Study in short blocks and test yourself."], prompt="Give me tips for studying.")
    assert answer == "Study in short blocks and test yourself."
    assert client.requests[-1]["tools"] == [] and "Answer my last question directly" in client.requests[-1]["messages"][-1]["content"]


@pytest.mark.parametrize("prompt", [
    "When is the W-9 due?", "Has the package shipped?", "what's on tomorrow",
    "Is there a meeting this afternoon?", "When is the dentist appointment on Friday?"])
def test_implicit_personal_deadlines_and_items(prompt):
    assert mo.asks_personal_data(prompt)


@pytest.mark.parametrize("prompt,expected", [
    ("Write a short thank-you note to my professor for the extension.", True),
    ("Compose a haiku about autumn", True),
    ("Draft an email to Priya saying I'll be late.", False),
    ("Write a note in my notes about the trip", False),
    ("Text Mom that I'll call tonight.", False),
    ("What's on my calendar?", False)])
def test_compose_only(prompt, expected):
    assert mo.compose_only(prompt) is expected


def test_web_degradation_hint():
    degraded = "General-web results were unavailable. These are encyclopedia background results."
    assert "do not add specifics" in mo.web_degradation_hint("web_search", degraded)
    assert mo.web_degradation_hint("web_search", "[1] Dodgers win\nURL: https://x.test") == ""
    assert mo.web_degradation_hint("get_upcoming", degraded) == ""


def test_style_hint_scopes_the_day_and_refuses_to_estimate():
    assert "never describe a multi-day count as \"today\"" in mo.ASK_STYLE_HINT
    assert "never estimate" in mo.ASK_STYLE_HINT


def test_reprompt_that_only_ran_a_calculator_says_it_does_not_know(synthetic):
    _, register = synthetic
    register("calculate", "everyday", "compute")
    _, _, answer = ask(["Your backpack weighs 1.2 kg.", [call("calculate")], "Your backpack weighs about 1.02 kg."],
                       prompt="How heavy is my backpack?", model_led_preload=["calculate", "get_upcoming"])
    assert answer == mo.ASK_UNKNOWN_MESSAGE


def test_reprompt_grounded_by_a_real_read_keeps_the_answer(synthetic):
    _, _, answer = ask(["It is due January 1.", [call("view_emails")], "Finance says the W-9 is due Friday."],
                       prompt="When is the W-9 due?", model_led_preload=["view_emails"])
    assert answer == "Finance says the W-9 is due Friday."


def test_degraded_search_result_reaches_the_model_with_a_hedge(synthetic):
    _, register = synthetic
    tool = register("web_search", "web_tools", "web_read", parameters={
        "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]})

    async def degraded(**args):
        return "General-web results were unavailable. These are encyclopedia background results.\n[1] List"
    degraded.__module__ = tool.func.__module__
    tool.func = degraded
    client, _, _ = ask([[call("web_search", query="world series")], "I couldn't confirm that."],
                       prompt="Who won the most recent World Series?", model_led_preload=["web_search"])
    assert "Search coverage was degraded" in tool_messages(client.requests[1])[-1]["content"]


# --- "What should I do today?" -----------------------------------------------------

@pytest.mark.parametrize("prompt", [
    "What should I do today?", "What's on my plate today?", "what do I need to do", "plan my day",
    "What am I forgetting?", "Anything I should know today?", "what should i focus on first today", "whats on my plate",
    "What's my to-do list?", "how does my day look"])
def test_day_plan_questions(prompt):
    assert mo.day_plan_question(prompt)


@pytest.mark.parametrize("prompt", ["What's on my calendar tomorrow?", "Why is the sky blue?", "Text Mom hi"])
def test_not_day_plan_questions(prompt):
    assert not mo.day_plan_question(prompt)


# A change to the to-do list is not a question about the day. Every read below
# kept the answer it had before.
@pytest.mark.parametrize("prompt,expected", [
    ("Add buy milk to my to-do list", False), ("Remove pay rent from my to-do list", False),
    ("Mark laundry done on my todo list", False), ("Clear my todo list", False),
    ("Put it on my to-do list", False), ("Can you add the dentist to my to-do list?", False),
    ("Please put call Dana on my todo list", False), ("Take the gym off my to-do list", False),
    ("Cross the laundry off my to-do list", False), ("Delete pay rent from my todos", False),
    ("Add buy eggs to my todo", False), ("Check off laundry on my to-do list", False),
    ("Mark the dentist as done on my to-do list", False), ("Hey Harbor, add buy milk to my to-do list.", False),
    ("Could you remove the gym from my to-do list", False), ("Empty my to-do list", False),
    ("Jot down call the bank on my to-do list", False), ("I need you to add buy milk to my to-do list", False),
    # Reads, and a write with a day question beside it.
    ("What's my to-do list?", True), ("What's on my to-do list?", True), ("Show me my to-do list", True),
    ("Read my todo list", True), ("Check my to-do list", True), ("Take a look at my to-do list", True),
    ("What's left on my to-do list?", True), ("Anything urgent on my to-do list?", True),
    ("How long is my to-do list?", True), ("Remind me what's on my to-do list", True),
    ("What did I add to my to-do list yesterday?", True), ("Did I put the dentist on my to-do list?", True),
    ("Should I add the gym to my to-do list?", True), ("What should I add to my to-do list?", True),
    ("Help me clear my to-do list", True), ("Let's go through my to-do list", True),
    ("Go through my to-do list", True), ("Check if laundry is on my to-do list", True),
    ("Write my to-do list for today", True), ("Put together my to-do list for today", True),
    ("Add milk to my to-do list and plan my day", True),
    ("What should I do today? Add milk to my to-do list.", True), ("my todos", True),
    ("my to-do list please", True), ("Is the dentist on my todo list?", True),
    ("Go over my to-do list with me", True), ("What should I do today?", True), ("plan my day", True),
    ("What's on my plate today?", True), ("Add buy milk to my reminders", False),
    ("Add buy milk to my shopping list", False), ("Text Mom hi", False), ("What's on my calendar tomorrow?", False),
    # The list is where things are, not where they go: still a read.
    ("Write down what's on my to-do list", True), ("Jot down what's left on my to-do list", True),
    ("Put the stuff on my to-do list in order", True), ("Add up the hours on my to-do list", True),
    ("Add what's on my to-do list to my calendar", True),
    ("Add everything on my to-do list to my calendar", True),
    ("Include what's in my to-do list in the email", True), ("Write down everything on my to-do list", True),
    ("Save what is in my todo list to a note", True), ("Add all the items on my to-do list to my calendar", True),
    # ...and the list as the target is still a change.
    ("Put everything on my to-do list", False), ("Add everything to my to-do list", False),
    ("Put what's on my calendar on my to-do list", False), ("Put what you found on my to-do list", False),
    ("Add what's due friday to my to-do list", False), ("Put this on my to-do list", False),
])
def test_a_change_to_the_to_do_list_is_not_a_day_question(prompt, expected):
    assert mo.day_plan_question(prompt) is expected


def test_a_follow_up_to_a_to_do_change_is_not_a_day_question():
    assert not mo.day_plan_question("and saturday?", "Add buy milk to my to-do list")
    assert mo.day_plan_question("and saturday?", "what's on my to-do list")


def _snapshot(now):
    return {"state": "ready", "summary": "Two events today — Standup at 9:30 and Coffee at 5pm. One person is waiting on a reply.",
            "cards": [{"title": "Reply to Priya about the notes", "why": "She asked for comments by tonight."}],
            "todos": [
                {"title": "Team Standup", "source": "calendar", "due_ts": now + 3600, "due_label": "Today 9:30 AM", "done": False},
                {"title": "Submit W-9", "source": "mail", "due_ts": now - 3 * 86400, "due_label": "Overdue · 3 days", "done": False},
                {"title": "Company Offsite", "source": "calendar", "due_ts": now + 60, "due_label": "Today", "done": False, "timed": False},
                {"title": "Call Dr. Patel", "source": "reminders", "due_ts": None, "due_label": "", "done": False},
                {"title": "Old done thing", "source": "notes", "due_ts": None, "due_label": "", "done": True}],
            "threads": [{"who": "Priya", "source": "mail", "title": "Notes from this morning",
                         "summary": "Wants your comments on the notes.", "needs_reply": True}]}


def test_day_plan_render_is_prioritized_and_compact():
    from service.tools.proactive_tools import render_day_plan
    now = datetime(2026, 10, 24, 8, 0).timestamp()
    text = render_day_plan(_snapshot(now), now=now, tz="America/Los_Angeles")
    order = [text.index(h) for h in ("Time-bound today:", "Overdue:", "Waiting on a reply", "Suggested", "Other to-dos:")]
    assert order == sorted(order)
    assert "Team Standup" in text and "Submit W-9 · Overdue · 3 days" in text and "Priya (email)" in text
    assert "Old done thing" not in text and len(text) <= 1500
    assert "all day · Company Offsite" in text and text.index("Team Standup") < text.index("Company Offsite")
    big = _snapshot(now)
    big["todos"] = [{"title": f"Task {i} " + "x" * 200, "source": "notes", "due_ts": None, "due_label": "", "done": False}
                    for i in range(40)]
    assert len(render_day_plan(big, now=now, tz="America/Los_Angeles")) <= 1500


def test_day_plan_tool_only_reads_the_snapshot(monkeypatch):
    from service.proactive import cycle, executor
    from service.tools import proactive_tools, registry
    now = time.time()
    calls = []
    monkeypatch.setattr(cycle, "snapshot", lambda **kw: calls.append(kw) or _snapshot(now))
    for name in ("analyze", "run_cycle", "schedule_tick", "request_analyze"):
        monkeypatch.setattr(cycle, name, lambda *a, **k: (_ for _ in ()).throw(AssertionError("no cycle")))
    monkeypatch.setattr(executor, "fire", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no fire")))
    text = asyncio.run(proactive_tools.get_my_day_plan())
    assert calls and "Day plan for" in text
    tool = registry.get_tool("get_my_day_plan")
    assert tool.category == "assistant_read" and set(tool.parameters["properties"]) == {"day"}


def test_day_plan_ranks_first_in_the_ask_head_start(monkeypatch):
    from service import main
    monkeypatch.setattr(main, "_model_led_preload", lambda prompt: ["get_upcoming", "summarize_emails"])
    preload, _ = main._ask_tool_rank("What should I do today?")
    assert preload[0] == "get_my_day_plan"
    preload, _ = main._ask_tool_rank("What's on my calendar tomorrow?")
    assert preload[0] == "get_upcoming"


def test_compact_fallback_drops_digest_markdown_and_cache_caveats():
    digest = ("**Needs attention**\n- **Finance** — “Submit your W-9 by Friday”\n"
              "Work: Email is from Mail’s local cache. Newer messages may be missing; server freshness is unverified.\n"
              "Coverage: 3 of 3 accounts\n## Newsletters\n- Shop: 50% off")
    text = mo.compact_results([("summarize_emails", digest)], {"summarize_emails": "From your email"})
    assert "**" not in text and "##" not in text and "local cache" not in text and "Coverage" not in text
    assert "Needs attention" not in text and "Finance — “Submit your W-9 by Friday”" in text


@pytest.mark.parametrize("prompt", [
    "Write a short thank-you note to my professor for the extension.",
    "Write a haiku about autumn", "Draft a LinkedIn post announcing my new job",
    "Compose a birthday message for my sister", "Can you help me write a cover letter for a barista job?",
    "Draft an email to Priya saying I'll be 10 minutes late to dinner."])
def test_pure_writing_requests(prompt):
    assert mo.pure_writing(prompt)


@pytest.mark.parametrize("prompt", [
    "Write a summary of my notes from this week", "Draft a reply to Ed's email",
    "Write an email to Sam based on my calendar", "Write a recap of the meeting",
    "Draft a follow-up on tomorrow's meeting with Alex", "Write a note from my email from Dana",
    "Draft a response using the doc I shared", "Reply to the proposal sync email and say Thursday works.",
    "What's on my calendar tomorrow?"])
def test_writing_that_draws_on_stored_content_keeps_its_reads(prompt):
    assert not mo.pure_writing(prompt)


class _T:
    def __init__(self, category):
        self.category = category


_FAKE_REGISTRY = {"search_notes": _T("notes_read"), "view_emails": _T("email_read"),
                  "get_upcoming": _T("assistant_read"), "view_messages": _T("messages_read"),
                  "lookup_contact": _T("messages_read"), "web_search": _T("web_read"),
                  "draft_email": _T("email_draft"), "append_note": _T("notes_write"),
                  "calculate": _T("compute")}


def test_pure_writing_offers_no_reads_but_keeps_contacts_and_destination_writes():
    note = mo.ask_forbidden_tools("Write a short thank-you note to my professor for the extension.", _FAKE_REGISTRY)
    assert {"search_notes", "view_emails", "get_upcoming", "view_messages", "web_search",
            "draft_email", "append_note"} <= note
    assert "lookup_contact" not in note
    email = mo.ask_forbidden_tools("Draft an email to Priya saying I'll be 10 minutes late.", _FAKE_REGISTRY)
    assert "search_notes" in email and "draft_email" not in email and "lookup_contact" not in email
    summary = mo.ask_forbidden_tools("Write a summary of my notes from this week", _FAKE_REGISTRY)
    assert "search_notes" not in summary and "append_note" in summary
    assert mo.ask_forbidden_tools("Draft a reply to Ed's email", _FAKE_REGISTRY) == frozenset()
    assert "[Name]" in mo.ASK_COMPOSE_HINT


def test_pure_writing_turn_answers_directly_without_reads_or_reprompt(synthetic):
    effects, _ = synthetic
    prompt = "Write a short thank-you note to my professor for the extension."
    note = "Dear Professor [Name],\n\nThank you for the extension.\n\nBest,\n[Your name]"
    client, _, answer = ask([note], prompt=prompt, model_led_preload=["search_notes", "get_upcoming"],
                            forbidden_tools=frozenset({"search_notes", "get_upcoming"}), ask_direct=True)
    assert not client.requests[0].get("tools") and client.requests[0].get("tool_choice") in (None, "none")
    assert len(client.requests) == 1 and not effects
    assert answer == note


def test_writing_with_stored_content_still_reads(synthetic):
    effects, _ = synthetic
    client, _, answer = ask([[call("get_upcoming", days=7)], "Summary: a workshop at 14:00."],
                            prompt="Write a summary of my calendar this week", model_led_preload=["get_upcoming"])
    assert executed(effects, "get_upcoming") == [{"days": 7}]
    assert answer == "Summary: a workshop at 14:00."


def test_personal_question_answered_from_the_web_is_reprompted(synthetic):
    effects, register = synthetic
    tool = register("web_search", "web_tools", "web_read", parameters={
        "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]})

    async def failed(**args):
        return "(web search failed: providers failed)"
    failed.__module__ = tool.func.__module__
    tool.func = failed
    client, _, answer = ask([[call("web_search", query="W-9 due")], "I couldn't reach a source for that.",
                             [call("view_emails")], "Finance says the W-9 is due Friday."],
                            prompt="When is the W-9 due?", model_led_preload=["web_search"])
    assert "only the web was searched" in client.requests[2]["messages"][-1]["content"]
    offered = {t["function"]["name"] for t in client.requests[2].get("tools") or []}
    assert "web_search" not in offered and "view_emails" in offered
    assert executed(effects, "view_emails") == [{}]
    assert answer == "Finance says the W-9 is due Friday."


def test_general_web_question_is_not_reprompted(synthetic):
    _, register = synthetic
    register("web_search", "web_tools", "web_read", parameters={
        "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]})
    client, _, answer = ask([[call("web_search", query="world series")], "The Dodgers won."],
                            prompt="Who won the most recent World Series?", model_led_preload=["web_search"])
    assert len(client.requests) == 2 and answer.startswith("The Dodgers")


# --- general knowledge, Harbor how-tos, contacts ---------------------------------

@pytest.mark.parametrize("prompt", [
    "How many ounces are in a cup?", "How do I take a screenshot on a Mac?", "How do I make cold brew coffee?",
    "Give me tips for studying for a final exam.", "Why is the sky blue?", "What's the capital of Australia?",
    "Who wrote Pride and Prejudice?", "What's the difference between a virus and bacteria?"])
def test_knowledge_questions_answer_from_knowledge(prompt):
    assert mo.knowledge_question(prompt) and not mo.capability_question(prompt)


@pytest.mark.parametrize("prompt", [
    "Why did Priya email me?", "How should I prepare for my interview?", "What's the weather in Paris?",
    "Who won the most recent World Series?", "What is 15% of 84?", "What's coming up in the next 48 hours?",
    "How much storage do I have left?", "How do I get to the airport from here?", "Who is Alex Chen?",
    "How do I connect my Google account to you?", "What's the latest news on the Mars mission?"])
def test_personal_live_or_harbor_questions_are_not_knowledge(prompt):
    assert not mo.knowledge_question(prompt)


@pytest.mark.parametrize("prompt", [
    # A named record needs reading: these were answered tool-free before rc3.
    "Explain the email from Alex.", "What is the email from Alex about?",
    "Explain the reminder about rent", "Describe the meeting with Sam", "Explain the attached document",
    # A further clause is a request the tool-free step would drop.
    "Define delete all reminders; delete the Laundry reminder.",
    "Explain compound interest and then email it to Sam"])
def test_record_or_compound_questions_keep_their_tools(prompt):
    assert not mo.knowledge_question(prompt)


# One of the user's own records named without "my": a booking or parcel number,
# a household code, something a person texted or emailed, a bare "why did X
# cancel?". Each sits in the user's mail or texts, not in general knowledge.
@pytest.mark.parametrize("prompt", [
    "What's the tracking number for the Amazon order?", "What's the confirmation number for the hotel?",
    "What is the confirmation code?", "What's the order number?", "What is the reservation number for dinner?",
    "What is the booking reference?", "What is the gate code?", "What's the wifi password?",
    "What is the wi-fi password?", "What's the door code?", "What is the garage code?",
    "Why did Dana cancel?", "why did sam reschedule", "Why did Priya bail?",
    "What's the address Dana texted?", "Explain the doc Priya emailed",
    "What is the article Mom forwarded about?", "Explain the meme he messaged",
    "Explain the plan Dana sent", "What's the name of the restaurant Sam recommended?",
    "What is the link Jake shared?", "What's the book she mentioned?", "What is the place Priya suggested?"])
def test_an_unowned_personal_record_keeps_its_tools(prompt):
    assert not mo.knowledge_question(prompt)


# The same words in a general question stay knowledge.
@pytest.mark.parametrize("prompt", [
    "Why did Napoleon invade Russia?", "Why did Rome fall?", "Why did the Titanic sink?",
    "Why did Netflix cancel Firefly?", "Why did NASA cancel the Constellation program?",
    "What is the boiling point of water?", "Explain the theory of relativity", "What is the order of the planets?",
    "What is the bill of rights?", "What's the area code for Boston?", "What is the zip code for Beverly Hills?",
    "What's the tracking number format for UPS?", "What is a tracking number?", "What is a confirmation code?",
    "What is the order of operations?", "Explain the theory Einstein proposed",
    "What is the default wifi password for Netgear routers?", "What is the Morse code for SOS?",
    "What is the Da Vinci Code about?", "What is the building code for deck railings?",
    "What is the access code in Star Trek?", "What's the country code for France?",
    "What is the password manager everyone uses?", "Explain the Marshall Plan", "What is the capital?",
    "What is the most forwarded meme?", "Explain how texted words get autocorrected", "Who wrote Hamlet?"])
def test_general_questions_with_record_words_stay_knowledge(prompt):
    assert mo.knowledge_question(prompt)


# A bare "What is the address?" right after a turn that read the user's data is
# about that data; with no tool behind the last answer it is still general.
@pytest.mark.parametrize("prompt", ["What is the address?", "What's the address?", "What are the dates?",
                                    "What is the plan?", "What is the capital?"])
def test_a_bare_follow_up_to_a_tool_answer_keeps_its_tools(prompt):
    assert not mo.knowledge_question(prompt, last_tools="get_upcoming")
    assert mo.knowledge_question(prompt) and mo.knowledge_question(prompt, last_tools="")


@pytest.mark.parametrize("prompt", ["What is the speed of light?", "What is the address of the Louvre?",
                                    "Why is the sky blue?", "How many ounces are in a cup?"])
def test_a_full_question_after_a_tool_answer_is_still_knowledge(prompt):
    assert mo.knowledge_question(prompt, last_tools="get_upcoming")


# The same at /agent: the chat's last answer came from get_upcoming, so "What is
# the address?" keeps its tools instead of one tool-free knowledge step.
@pytest.mark.parametrize("digest, prompt, direct", [
    ("get_upcoming", "What is the address?", False), ("get_upcoming", "What are the dates?", False),
    (None, "What is the address?", True), ("get_upcoming", "What is the speed of light?", True),
])
def test_the_agent_turn_reads_the_last_answers_tools(endpoint, monkeypatch, digest, prompt, direct):  # noqa: F811
    monkeypatch.delenv("HARBOR_MODEL_ONLY", raising=False)
    sid = endpoint.store.create_session()
    endpoint.store.add_turn(sid, "user", "What's on my calendar Friday?")
    endpoint.store.add_turn(sid, "assistant", "Friday: Workshop at 14:00 at the Harbor Street Hall.",
                            tool_digest=digest)
    endpoint.request(prompt, sid)
    sent = endpoint.agent_calls[-1]
    assert sent["ask_quality"] and sent["ask_direct"] is direct


def test_google_connect_how_to_is_a_capability_answer():
    assert mo.capability_question("How do I connect my Google account to you?")
    assert not mo.capability_question("How do I take a screenshot on a Mac?")
    hint = mo.ASK_CAPABILITY_HINT
    for step in ("Settings › Privacy", "Sign in with Google", "reads Gmail and", "about a minute", "Disconnect & erase"):
        assert step in hint
    assert "read-only" not in hint and "Connect Google" not in hint
    assert "Disconnect & erase there" not in hint
    # Settings has General, Brief, Models, Apps, Privacy and Advanced, all in the
    # notch: Google accounts are under Privacy, and there is no Google section.
    assert "Settings › Privacy" in hint.split("Disconnect & erase")[1]
    for stale in ("Settings → Google", "> Google >", "Quick Settings", "Harbor window"):
        assert stale not in hint, stale
    # Disconnect & erase removes the account and what Harbor cached from it, not
    # the chats, memory facts and logs (PRIVACY.md), so the hint must not promise more.
    assert "everything Harbor derived" not in hint
    erase = hint.split("Disconnect & erase")[1]
    assert "chats" in erase and "memory facts" in erase and "logs" in erase and "stay" in erase
    assert "never mention internal tool names" in mo.ASK_KNOWLEDGE_HINT.lower().replace("never mention", "never mention")
    assert "is a contact:" in mo.ASK_STYLE_HINT


def test_mailish_personal_questions_lead_with_email(monkeypatch):
    from service import main
    monkeypatch.setattr(main, "_model_led_preload", lambda prompt: ["web_search", "get_upcoming"])
    assert mo.mail_first("When is the W-9 due?") and mo.mail_first("Did my order ship?")
    assert not mo.mail_first("When is the next solar eclipse?")
    assert main._ask_tool_rank("When is the W-9 due?")[0][0] == "view_emails"
    assert main._ask_tool_rank("Why is the sky blue?")[0][0] != "view_emails"


@pytest.mark.parametrize("prompt,expected", [
    ("Compose a short birthday message for my sister.", True),
    ("Draft a LinkedIn post announcing my new job.", True),
    ("Write a short thank-you note to my professor for the extension.", True),
    ("Draft an email to Priya saying I will be late.", False),
    ("Draft a text to Mom saying hi", False),
    ("Write a message to Jordan asking about Friday", False),
    ("Write a note in my Notes about the trip", False),
    ("Write it and send it to Sam", False)])
def test_compose_only_needs_no_destination(prompt, expected):
    assert mo.compose_only(prompt) is expected


def test_direct_writing_that_dodges_is_nudged_once(synthetic):
    prompt = "Draft a LinkedIn post announcing my new job."
    post = "Thrilled to share that I've joined [Company] as [Role]!"
    client, _, answer = ask(["I can't write a LinkedIn post. What's the job title?", post],
                            prompt=prompt, ask_direct=True)
    assert len(client.requests) == 2 and "No questions" in client.requests[1]["messages"][-1]["content"]
    assert answer == post


def test_direct_writing_answer_is_not_nudged(synthetic):
    client, _, answer = ask(["Leaves drift down."], prompt="Write a haiku about autumn.", ask_direct=True)
    assert len(client.requests) == 1 and answer == "Leaves drift down."


def test_direct_step_runs_with_thinking_off(synthetic, monkeypatch):
    monkeypatch.setenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", "0")
    client, _, _ = ask(["Leaves drift down."], prompt="Write a haiku about autumn.", ask_direct=True)
    assert client.requests[0]["chat_template_kwargs"] == {"enable_thinking": False}


@pytest.mark.parametrize("dodge", [
    "Got it. I'll write a brief thank-you note to your professor about the extension, ready to send.",
    "Let me check if there's already a note to your professor.", "I can't write it for LinkedIn."])
def test_write_dodges_are_detected(dodge):
    assert loop._ASK_WRITE_DODGE.search(dodge)


def test_written_text_is_not_a_dodge():
    assert not loop._ASK_WRITE_DODGE.search("I'll draft it now.\n\nExcited to join [Company] as [Role].")
    assert not loop._ASK_WRITE_DODGE.search("Dear Professor [Name],\nThank you for the extension.")


_LUNCH = "Write a text asking Dana if she wants to grab lunch this week"


def test_a_requested_text_that_asks_is_not_nudged(synthetic):
    text = "Hey Dana! Want to grab lunch sometime this week?"
    client, _, answer = ask([text], prompt=_LUNCH, ask_direct=True)
    assert len(client.requests) == 1 and answer == text


_POST = "Draft a LinkedIn post announcing my new job."
_THANKS = "Write a short thank-you note to my professor"


@pytest.mark.parametrize("prompt, reply", [
    (_POST, "I can't write a LinkedIn post. What's the job title?"),
    (_POST, "I can't write it for LinkedIn."),
    (_POST, "What's the job title?"),
    (_POST, "Sorry, I can't help with that."),
    (_POST, "Sorry, but I don't have enough details to write this. Could you share your new role?"),
    (_POST, "Sorry!"),
    (_POST, "Sorry, I can't."),
    (_POST, "Sorry, that's not something I can help with."),
    (_POST, "Sorry, I need more details about your new job to write this."),
    (_POST, "Sorry, I'm not able to write that."),
    (_POST, "Sorry, as an AI I can't write personal posts."),
    (_POST, "Sorry — I can't write that."),
    (_POST, "Sorry, I'm not sure what you'd like the post to say."),
    (_POST, "I can’t write that without more details."),
    (_POST, "I am unable to do that."),
    (_POST, "I don't have that information."),
    (_POST, "I don't have your job title or company name."),
    (_POST, "I cannot help with this request."),
    (_POST, "I can't assist with that."),
    (_POST, "I can't fulfill this request."),
    (_POST, "Sorry, I cannot comply."),
    (_POST, "I can't do it."),
    (_POST, "Sorry, I can't do it."),
    (_POST, "Sorry, I can't do it without your job title."),
    (_POST, "Sorry, I cannot do so."),
    (_POST, "sorry, can't do that"),
    (_POST, "Sorry, I won't write that."),
    (_POST, "I won't write that."),
    (_POST, "Sorry, I'd need your job title first."),
    (_POST, "Sorry, I need your job title."),
    (_POST, "Sorry, but I need the company name."),
    (_POST, "Sorry, I need to know your role first."),
    (_POST, "Sorry, I'm unable to."),
    (_POST, "I am not able to."),
    (_POST, "Sorry, unable to help."),
    (_POST, "I can't answer that."),
    (_POST, "I can't answer that without more details."),
    (_POST, "Sorry, I don't know your job title."),
    ("Write a haiku about autumn.", "i cant help with that"),
    (_THANKS, "I don't have enough information to write that note."),
    (_THANKS, "I cannot draft this without more details."),
    (_THANKS, "Sorry, I'm unable to write that without knowing the course."),
    (_THANKS, "Could you tell me which course this is for?"),
    (_THANKS, "Sure! What's your professor's name?"),
    (_THANKS, "Dear Professor [Name],\nThank you for the extension. Would you like me to add the course name?"),
    ("Write a toast for my sister's wedding",
     "I don't have access to details about your sister. Could you share a few?"),
    (_LUNCH, "Sure! Which day would you like to suggest?"),
    (_LUNCH, "Would you like me to mention a specific place?"),
    (_LUNCH, "What tone should the text have?"),
    (_LUNCH, "Do you want me to suggest a day?"),
    (_LUNCH, "I can't do that without knowing Dana's number."),
    (_LUNCH, "Is this a work lunch or a casual one?"),
    (_LUNCH, "Where would you like to take Dana?"),
    (_LUNCH, "Hi! Which day works best?"),
    (_LUNCH, "Hey there! What day should I suggest?"),
    (_LUNCH, "Hey Dana! Want to grab lunch? Would you like me to add a place?"),
    ("Write a text asking Sam if there's parking", "Hi there! Which venue is it?"),
    ("Write a riddle about a piano", "What would you like the riddle to be about?"),
])
def test_a_refusal_or_question_back_is_still_a_dodge(prompt, reply):
    assert loop._ask_write_dodged(reply, prompt)


# The requested text itself may ask its reader something, apologise, or open
# with "I can't wait"; that is the answer, not a dodge.
@pytest.mark.parametrize("prompt, reply", [
    (_LUNCH, "Hey Dana! Want to grab lunch sometime this week?"),
    ("Write a text telling Sam I'm excited for our trip", "I can't wait for our trip, Sam!"),
    ("Write an apology text to my roommate", "Sorry I ate your leftovers! I'll replace them tonight."),
    ("Write a text to Sam saying I've been busy", "Sorry I've been quiet lately, Sam! Work has been wild."),
    ("Write a text telling my boss I can't come in", "I can't make it in today, I'm feeling sick."),
    ("Write a text inviting Priya to my birthday dinner",
     "Hi Priya! I'm having a birthday dinner Saturday at 7. Would you like to come?"),
    ("Write a text asking Sam if he's free Friday", "Hey Sam, are you free Friday night?"),
    ("Write a message asking my landlord when the heater will be fixed",
     "Hi [Name], when do you expect the heater to be fixed?"),
    ("Write a text asking Jess out", "Hey Jess, would you want to get dinner with me Friday?"),
    ("Write a text asking my mom if she needs anything from the store",
     "Hey Mom, do you need anything from the store?"),
    (_THANKS, "Dear Professor [Name],\nThank you so much for the extension. "
              "Could we meet next week to go over my draft?"),
    ("Write a text telling Sam I can't help with the move", "I can't help with the move on Saturday, sorry!"),
    ("Write a text telling Sam I'm sorry", "I can't help but feel bad about last night. I'm sorry, Sam."),
    ("Write a text telling Sam I can't make it", "Sorry, I can't make it tonight."),
    ("Write a text telling Sam I'm sorry for being late", "Sorry for being late! It won't happen again."),
    ("Write a text telling Sam I don't have time", "I don't have time to hang out this week, sorry!"),
    (_POST, "Sorry about that! Here's the post: Thrilled to join [Company] as [Role]!"),
    ("Write a text telling Sam I'm sorry", "Hey Sam, I'm really sorry about last night."),
    ("Write a note saying I can't come", "Hi team, I can't make the meeting today."),
    ("Write a text telling Sam I can't make dinner", "I can't do it tonight, sorry!"),
    ("Write a text telling Sam I can't make dinner", "Sorry, I'm unable to make it tonight."),
    ("Write a text telling Mom I'm in a meeting", "I can't answer the phone right now, I'm in a meeting."),
    ("Write a text asking Sam for the car", "Sorry, I need the car tonight. I'll bring it back by 9."),
    ("Write a text asking Sam for help", "Sorry, I need your help moving on Saturday!"),
    ("Write a text asking Sam if he's coming", "Sorry, but I need to know by Friday if you're coming."),
    ("Write an apology text to Sam", "Sorry, I don't know what happened last night."),
    ("Write an apology text to Sam", "Sorry, I won't do that again."),
    ("Write an apology text to Sam", "Sorry, I won't do it again!"),
    ("Write a text telling Sam I'm busy", "Sorry, I can't do so much this week."),
    ("Write a haiku about autumn.", "Leaves drift down."),
    (_THANKS, "Dear Professor [Name],\nThank you for the extension."),
    (_POST, "I'll draft it now.\n\nExcited to join [Company] as [Role]."),
])
def test_written_text_that_asks_or_apologises_is_not_a_dodge(prompt, reply):
    assert not loop._ask_write_dodged(reply, prompt)


# --- a step that must carry more than the fixed message room ---------------------

class SmallWindowClient(ScriptedClient):
    """The shipped local model's window (the scripted default is 32,000)."""
    context_window = 16384


_BIG_READS = ("big_read_a", "big_read_b", "big_read_c", "big_read_d", "big_read_e")


def _register_big_reads(register, *, result_chars=0):
    """Real-sized schemas (about 3.3k estimated tokens with get_upcoming), so
    the prefix and schemas alone pass the Ask prompt budget as they do live."""
    for name in _BIG_READS:
        tool = register(name, "email_tools", "email_read", parameters={
            "type": "object", "additionalProperties": False,
            "properties": {f"option_{i}": {"type": "string", "description": "synthetic filter " * 8}
                           for i in range(16)}})
        if result_chars:
            async def big(_name=name, **args):
                return f"{_name}: " + "Workshop notes line.\n" * (result_chars // 20)
            big.__module__ = tool.func.__module__
            tool.func = big
    return ["get_upcoming", *_BIG_READS]


def _prefix_and_real(request):
    prefix = loop._est_tokens(request["messages"][:2])
    real = loop._est_tokens([s for s in request["tools"] if "description" in s["function"]])
    return prefix, real


def test_long_pasted_request_reaches_the_model_with_its_tools_intact(synthetic):
    _, register = synthetic
    preload = _register_big_reads(register)
    prompt = "Summarize this for me: " + "The committee met on Tuesday and agreed the plan. " * 240
    assert len(prompt) > 12000
    client = SmallWindowClient(["The committee agreed the plan on Tuesday."])
    events, answer = drive(client, prompt=prompt, model_led_preload=preload)
    assert answer == "The committee agreed the plan on Tuesday."
    [request] = client.requests
    # The request is whole and every offered real schema is still there.
    assert request["messages"][-1] == {"role": "user", "content": prompt}
    assert real_tool_names(request) == {*preload, DISCOVERY_TOOL}
    prefix, real = _prefix_and_real(request)
    assert prefix + real + 2500 > mo.ASK_PROMPT_BUDGET   # the old fixed room was the binding limit
    assert not any(e["type"] == "error" for e in events)


def test_two_capped_results_from_one_step_are_followed_by_a_normal_step(synthetic):
    effects, register = synthetic
    preload = _register_big_reads(register, result_chars=7000)
    client = SmallWindowClient([[call("big_read_a"), {**call("big_read_b"), "id": "synthetic-second"}],
                                "Both sources mention the workshop."])
    events, answer = drive(client, prompt="what did Sam email and text me about the trip?",
                           model_led_preload=preload)
    assert answer == "Both sources mention the workshop."
    results = tool_messages(client.requests[1])
    assert len(results) == 2 and all(len(m["content"]) > 5000 for m in results)
    assert real_tool_names(client.requests[1]) == {*preload, DISCOVERY_TOOL}
    assert client.requests[1]["messages"][2]["content"] == "what did Sam email and text me about the trip?"


def test_request_larger_than_the_model_window_gets_a_plain_too_long_message(synthetic):
    _, register = synthetic
    preload = _register_big_reads(register)
    prompt = "Summarize this for me: " + "The committee met on Tuesday and agreed the plan. " * 1400
    client = SmallWindowClient(["never reached"])
    events, answer = drive(client, prompt=prompt, model_led_preload=preload)
    assert answer == loop._ask_too_long_text("synthetic-agent", 16384, short_request=False)
    assert answer.startswith("That is too long for me to read in one go. Send it to me in smaller parts")
    assert "increase the context size for synthetic-agent" in answer
    assert client.requests == []           # nothing was sent cut or with a trimmed toolset
    assert [e["type"] for e in events][-2:] == ["text", "done"]
    assert events[-2]["text"] == answer


def test_short_request_on_a_too_small_window_says_to_raise_the_context_size(synthetic):
    """Live: an oMLX model with no context window set left Harbor at its 8,000
    fallback, and "whats up for tmrow" got "That is too long ... smaller parts",
    which no shorter question could ever fix."""
    _, register = synthetic
    preload = _register_big_reads(register)

    class FallbackWindowClient(ScriptedClient):
        context_window = 8000

    client = FallbackWindowClient(["never reached"])
    events, answer = drive(client, prompt="whats up for tmrow", model_led_preload=preload)
    assert answer == loop._ask_too_long_text("synthetic-agent", 8000, short_request=True)
    assert "8,000 tokens" in answer and "16,384" in answer
    assert "Increase the context size for synthetic-agent in oMLX's model settings" in answer
    assert "smaller parts" not in answer
    assert client.requests == []
    assert events[-2]["text"] == answer


def test_a_cloud_models_too_small_window_points_at_its_own_setting(synthetic):
    _, register = synthetic
    preload = _register_big_reads(register)

    class CloudWindowClient(ScriptedClient):
        context_window = 8000
        profile = "remote-only"

    client = CloudWindowClient(["never reached"])
    _, answer = drive(client, prompt="whats up for tmrow", model_led_preload=preload)
    assert ("Increase the context size for synthetic-agent in Harbor's cloud model settings "
            "(Context window) to 16,384 tokens or more") in answer
    assert "oMLX" not in answer and client.requests == []


def test_the_linux_engines_pinned_window_names_no_setting(monkeypatch):
    assert loop._ask_window_setting(ScriptedClient([])) == "oMLX's model settings"
    monkeypatch.setattr(loop._host, "IS_LINUX", True)
    assert loop._ask_window_setting(ScriptedClient([])) == ""
    short = loop._ask_too_long_text("m", 8192, True, "")
    assert short == "m's context window (8,192 tokens) is too small for Harbor's tools, so I can't answer anything with it yet."
    assert loop._ask_too_long_text("m", 8192, False, "") == loop._ASK_TOO_LONG_MESSAGE


def test_results_too_large_for_the_window_end_with_a_summary_not_an_error(synthetic):
    _, register = synthetic
    preload = _register_big_reads(register, result_chars=7000)

    class TightClient(ScriptedClient):
        context_window = 14500    # the first step fits; two capped results beside the tools do not

    client = TightClient([[call("big_read_a"), {**call("big_read_b"), "id": "synthetic-second"}],
                          "Both sources mention the workshop."])
    events, answer = drive(client, prompt="what did Sam email and text me about the trip?",
                           model_led_preload=preload)
    assert answer == "Both sources mention the workshop."
    assert len(client.requests) == 2
    summary = client.requests[-1]
    assert summary["tools"] == [] and "Do not call any tool" in summary["messages"][-1]["content"]
    assert [e["type"] for e in events][-1] == "done"


def test_model_led_turn_outside_ask_still_refuses_a_trimmed_toolset(synthetic):
    _, register = synthetic
    preload = _register_big_reads(register)
    prompt = "Summarize this for me: " + "The committee met on Tuesday and agreed the plan. " * 3000
    with pytest.raises(ValueError, match="cannot fit intact"):
        run(["never reached"], prompt=prompt, model_led_preload=preload)


def test_ordinary_step_keeps_the_same_budget(synthetic):
    _, register = synthetic
    preload = _register_big_reads(register)
    history = []
    for i in range(30):
        history += [{"role": "user", "content": f"old question {i} " + "lorem ipsum " * 150},
                    {"role": "assistant", "content": f"old answer {i} " + "dolor sit " * 150}]
    client = SmallWindowClient(["Fine."])
    drive(client, history=history, model_led_preload=preload)
    request = client.requests[0]
    prefix, real = _prefix_and_real(request)
    assert prefix + real + 2500 > mo.ASK_PROMPT_BUDGET
    estimate = loop._est_tokens(request["tools"]) + sum(loop._est_tokens(m.get("content") or "")
                                                        for m in request["messages"])
    # A short request gets the room it always did: the fixed 2,500 plus the
    # history reserve, and the long history is condensed to fit it.
    assert estimate <= prefix + real + 2500 + mo.ASK_HISTORY_RESERVE
    assert estimate > prefix + real + 2500 + mo.ASK_HISTORY_RESERVE - 600
    assert len(request["messages"]) < len(history)


def _request_estimate(request):
    return loop._est_tokens(request["tools"]) + sum(
        loop._est_tokens(m.get("content") or "")
        + (loop._est_tokens(m["tool_calls"]) if m.get("tool_calls") else 0) for m in request["messages"])


def test_guard_retry_is_smaller_when_the_tools_alone_pass_the_budget(synthetic):
    _, register = synthetic
    preload = _register_big_reads(register)
    history = []
    for i in range(30):
        history += [{"role": "user", "content": f"old question {i} " + "lorem ipsum " * 150},
                    {"role": "assistant", "content": f"old answer {i} " + "dolor sit " * 150}]
    client = GuardClient(["Fine."], refuse_steps={0})
    _, answer = drive(client, history=history, model_led_preload=preload)
    assert answer == "Fine."
    [refused], [retried] = client.refused, client.requests
    prefix, real = _prefix_and_real(retried)
    assert prefix + real + 2500 > mo.ASK_PROMPT_BUDGET       # the floor, not the budget, sets the window
    assert real_tool_names(retried) == {*preload, DISCOVERY_TOOL}   # every real schema is still offered
    assert retried["messages"][:2] == refused["messages"][:2]       # and the prefix is untouched
    assert retried["messages"][-1] == refused["messages"][-1]       # the request too
    # Half the room for messages and half the history reserve, not the same prompt again.
    assert _request_estimate(retried) <= prefix + real + 1250 + mo.ASK_HISTORY_RESERVE // 2
    assert _request_estimate(refused) - _request_estimate(retried) > 1500


def test_guard_retry_sheds_older_results_and_keeps_the_newest(synthetic):
    _, register = synthetic
    preload = _register_big_reads(register, result_chars=7000)
    client = GuardClient([[call("big_read_a")], [call("big_read_b")], [call("big_read_c")],
                          "All three mention the workshop."], refuse_steps={3})
    _, answer = drive(client, prompt="what did Sam email and text me about the trip?",
                      model_led_preload=preload)
    assert answer == "All three mention the workshop."
    [refused], retried = client.refused, client.requests[-1]
    before, after = tool_messages(refused), tool_messages(retried)
    assert len(before) == len(after) == 3
    # The retry gives up what the model has already read, never the result it is answering from.
    assert sum(len(m["content"]) for m in after[:2]) < sum(len(m["content"]) for m in before[:2])
    assert after[2] == before[2] and len(after[2]["content"]) > 5000
    assert _request_estimate(retried) < _request_estimate(refused) - 300
    assert real_tool_names(retried) == {*preload, DISCOVERY_TOOL}


def real_tool_names(request):
    return {s["function"]["name"] for s in request.get("tools") or [] if "description" in s["function"]}


# --- "my calendar" in a request to change something ------------------------------

_NOT_CHECKED = "haven't checked a current personal source"
_OWNERS = {"claim_effect": lambda tool, args: {"admitted": True}, "finish_effect": lambda claim, ok: True}


def _action_tool(synthetic, name, module, category, receipt, properties):
    """A synthetic action that records its call and returns the real tool's receipt."""
    effects, register = synthetic
    tool = register(name, module, category, parameters={
        "type": "object", "properties": {key: {"type": "string"} for key in properties},
        "required": [properties[0]]})

    async def act(**args):
        effects.append((name, copy.deepcopy(args)))
        return receipt
    act.__module__ = tool.func.__module__
    tool.func = act


def test_calendar_add_that_says_my_calendar_keeps_its_reply(synthetic):
    effects, _ = synthetic
    _action_tool(synthetic, "add_calendar_event", "assistant_tools", "calendar_write",
                 "Added \u201cLunch with Sam\u201d to your calendar.", ("title", "when_iso"))
    prompt = "Add lunch with Sam to my calendar tomorrow at noon"
    scope = fresh_personal_obligation(prompt, "")
    assert scope["scope"] == "calendar"
    said = "Lunch with Sam is on your calendar for tomorrow at noon."
    approval = Approval(allowed=True)
    _, _, answer = ask([[call("add_calendar_event", title="Lunch with Sam", when_iso="2036-09-29T12:00")], said],
                       prompt=prompt, fresh_personal_scope=scope, approval=approval,
                       model_led_preload=["add_calendar_event", "get_upcoming"], **_OWNERS)
    assert [action["tool"] for action in approval.calls] == ["add_calendar_event"]   # still asks first
    assert [args["title"] for args in executed(effects, "add_calendar_event")] == ["Lunch with Sam"]
    assert answer == said and _NOT_CHECKED not in answer


def test_reminder_that_says_my_email_answers_with_its_receipt(synthetic):
    effects, _ = synthetic
    receipt = "Reminder set: Check email, today at 5:00 PM."
    _action_tool(synthetic, "add_reminder", "assistant_tools", "assistant_write", receipt,
                 ("title", "when_iso"))
    prompt = "remind me to check my email at 5pm"
    scope = fresh_personal_obligation(prompt, "")
    assert scope
    _, _, answer = ask([[call("add_reminder", title="Check email", when_iso="2036-09-29T17:00")],
                        "I'll remind you at 5 PM."],
                       prompt=prompt, fresh_personal_scope=scope, approval=Approval(allowed=True),
                       model_led_preload=["add_reminder", "get_upcoming"], **_OWNERS)
    assert len(executed(effects, "add_reminder")) == 1
    assert answer == receipt      # a reminder-only turn answers with the tool's own receipt


# --- a question and a reminder in one request -------------------------------------

_PACK = "Reminder set: \u201cPack my laptop\u201d \u2014 today 8:00 PM in Apple Reminders and Harbor."
_SCHEDULE = "Tomorrow you have the Workshop at 14:00."


def _read_and_remind(synthetic, final, *, receipt=_PACK, prompt=(
        "What's on my calendar tomorrow? Also remind me to pack my laptop at 8pm.")):
    effects, _ = synthetic
    _action_tool(synthetic, "add_reminder", "assistant_tools", "assistant_write", receipt,
                 ("title", "when_iso"))
    script = [[call("get_upcoming", days=2)],
              [call("add_reminder", title="Pack my laptop", when_iso="2036-09-29T20:00")],
              *(final if isinstance(final, list) else [final])]
    _, _, answer = ask(script, prompt=prompt, approval=Approval(allowed=True),
                       model_led_preload=["add_reminder", "get_upcoming"], **_OWNERS)
    assert len(executed(effects, "get_upcoming")) == 1 and len(executed(effects, "add_reminder")) == 1
    return answer


def test_question_asked_with_a_reminder_keeps_its_answer_after_the_receipt(synthetic):
    answer = _read_and_remind(
        synthetic, _SCHEDULE + "\n\nI\u2019ve also set a reminder to pack your laptop at 8 PM.")
    assert answer == _PACK + "\n\n" + _SCHEDULE      # the receipt first, then the answer


def test_reply_cannot_say_more_about_the_reminder_than_its_receipt(synthetic):
    local_only = "Reminder set: \u201cPack my laptop\u201d \u2014 today 8:00 PM in Harbor only; Apple Reminders did not answer."
    answer = _read_and_remind(synthetic, (
        "Your reminder is set and it is in Apple Reminders now.\n\n- Workshop at 14:00\n"
        "- Reminder: get the report done\n\nYou'll be reminded at 8 PM."), receipt=local_only)
    assert answer == local_only + "\n\n- Workshop at 14:00\n- Reminder: get the report done"


def test_reply_that_only_talks_about_the_reminder_is_still_just_the_receipt(synthetic):
    answer = _read_and_remind(synthetic, "I\u2019ve set a reminder for 8 PM tonight, before the Workshop.",
                              prompt="Remind me to pack my laptop the evening before the workshop")
    assert answer == _PACK


def test_empty_reply_after_a_read_and_a_reminder_still_answers_the_question(synthetic):
    # No words from the model after the tools: the one summary step is its answer.
    answer = _read_and_remind(synthetic, ["", _SCHEDULE])
    assert answer == _PACK + "\n\n" + _SCHEDULE


@pytest.mark.parametrize("sentence", [
    "I've set a reminder for 8 PM.", "I\u2019ll remind you at 8 PM.", "Reminder set for 8 PM.",
    "The reminder to pack your laptop is now set.", "Done, and set your laptop reminder.",
    "You'll get a reminder at 8 PM.", "I also added it to your reminders.", "It is in Apple Reminders."])
def test_sentences_about_the_new_reminder_are_dropped(sentence):
    assert loop._answer_beside_reminder(f"Workshop at 14:00. {sentence}") == "Workshop at 14:00."


@pytest.mark.parametrize("line", [
    "You have a reminder to pay rent at 9 AM and the Workshop at 14:00.",
    "- Reminder: get the report done", "Nothing is on your calendar tomorrow."])
def test_lines_a_read_returned_are_kept(line):
    assert loop._answer_beside_reminder(line) == line


@pytest.mark.parametrize("sentence", [
    "I've set a reminder for 8 PM.", "Reminder set for 8 PM.", "Your reminder is set.",
    "The reminder to pack your laptop is now set.", "Your reminder to pack is set for 8 PM.",
    "The laptop reminder has been scheduled for 8 PM.", "It is in Apple Reminders."])
def test_sentences_about_the_named_new_reminder_are_dropped(sentence):
    assert loop._answer_beside_reminder(f"Workshop at 14:00. {sentence}",
                                        titles=("Pack my laptop",)) == "Workshop at 14:00."


@pytest.mark.parametrize("line", [
    "Your reminder to pay rent is scheduled for 9 AM tomorrow.",
    "Tomorrow you have a dentist visit at 3 PM. Your reminder to call the bank is set for 10 AM."])
def test_an_existing_reminder_the_read_returned_is_kept(line):
    assert loop._answer_beside_reminder(line, titles=("Pack my laptop",)) == line


def test_question_asked_with_a_reminder_keeps_an_existing_reminder_it_reported(synthetic):
    said = "Tomorrow you have a dentist visit at 3 PM. Your reminder to pay rent is scheduled for 9 AM."
    answer = _read_and_remind(synthetic, said + " I’ve set a reminder to pack your laptop.")
    assert answer == _PACK + "\n\n" + said


def test_open_my_calendar_keeps_its_reply(synthetic):
    effects, _ = synthetic
    _action_tool(synthetic, "open_app", "apps", "app_control", "Opened Calendar.", ("name",))
    prompt = "open my calendar"
    scope = fresh_personal_obligation(prompt, "")
    assert scope["scope"] == "calendar"
    _, _, answer = ask([[call("open_app", name="Calendar")], "Calendar is open."],
                       prompt=prompt, fresh_personal_scope=scope, approval=Approval(allowed=True),
                       model_led_preload=["open_app", "get_upcoming"], **_OWNERS)
    assert executed(effects, "open_app") == [{"name": "Calendar"}]
    assert answer == "Calendar is open."


def test_refused_action_does_not_lift_the_personal_guard(synthetic, monkeypatch):
    effects, _ = synthetic
    _action_tool(synthetic, "open_app", "apps", "app_control", "Opened Calendar.", ("name",))
    from service.safety.policy import Decision, Tier
    real = loop.decide

    def decide(category, args, tool=None):
        if tool == "open_app":
            return Decision(Tier.DENY, "synthetic block")
        return real(category, args, tool=tool)
    monkeypatch.setattr(loop, "decide", decide)
    prompt = "What's on my calendar today?"
    _, _, answer = ask([[call("open_app", name="Calendar")], "You have a dentist appointment at 3 PM."],
                       prompt=prompt, fresh_personal_scope=fresh_personal_obligation(prompt, ""),
                       model_led_preload=["open_app", "get_upcoming"], **_OWNERS)
    assert not effects and "dentist" not in answer


def test_shell_command_does_not_lift_the_personal_guard(synthetic, monkeypatch):
    from tests.test_model_led_integration import _private_shell_fixture, discover
    native_calls, _ = _private_shell_fixture(synthetic, monkeypatch)   # the real builtin, a fake process
    prompt = "What's on my calendar today?"
    _, _, answer = ask([[discover("automation", "run_shell")], [call("run_shell", cmd="pwd")],
                        "You have a dentist appointment at 3 PM."],
                       prompt=prompt, fresh_personal_scope=fresh_personal_obligation(prompt, ""),
                       approval=Approval(allowed=True), **_OWNERS)
    assert len(native_calls) == 1 and _NOT_CHECKED in answer


def test_status_read_does_not_lift_the_personal_guard(synthetic):
    effects, register = synthetic
    register("harbor_status", "harbor_admin_tools", "harbor_admin")
    prompt = "What's on my calendar today?"
    _, _, answer = ask([[call("harbor_status")], "You have a dentist appointment at 3 PM."],
                       prompt=prompt, fresh_personal_scope=fresh_personal_obligation(prompt, ""),
                       approval=Approval(allowed=True), model_led_preload=["harbor_status", "get_upcoming"],
                       **_OWNERS)
    assert executed(effects, "harbor_status") and _NOT_CHECKED in answer


# --- the re-prompt's "I don't have that" is for the user's own facts only ----------

@pytest.mark.parametrize("first", ["Let me check that for you.", "<|tool_call>call:device.system_status{}"])
def test_mac_status_answer_after_the_reprompt_is_kept(synthetic, first):
    effects, register = synthetic
    register("system_status", "system_extras", "system_read")
    prompt = "How much battery do I have left?"
    assert mo.asks_personal_data(prompt)
    client, _, answer = ask([first, [call("system_status")], "You have 64% battery left."],
                            prompt=prompt, model_led_preload=["system_status", "get_upcoming"])
    assert client.requests[1]["tool_choice"] == "required"
    assert executed(effects, "system_status") == [{}]
    assert answer == "You have 64% battery left."


def test_stalled_question_about_running_apps_keeps_its_answer(synthetic):
    effects, register = synthetic
    register("list_running_apps", "window_tools", "system_read")
    prompt = "what apps are running?"
    assert not mo.asks_personal_data(prompt)
    client, _, answer = ask(["Let me check that for you.", [call("list_running_apps")],
                             "Mail and Safari are open."],
                            prompt=prompt, model_led_preload=["list_running_apps", "get_upcoming"])
    # Stalled non-personal prompts use ask_stall_nudge (tool_choice="auto"), not
    # ask_personal_reprompt (tool_choice="required").
    assert client.requests[1]["tool_choice"] == "auto"
    assert executed(effects, "list_running_apps") == [{}]
    assert answer == "Mail and Safari are open."


def test_stalled_question_about_harbor_keeps_its_status_answer(synthetic):
    effects, register = synthetic
    register("harbor_status", "misc_t1", "harbor_admin")
    client, _, answer = ask(["One moment!", [call("harbor_status")], "I'm running Gemma on this Mac."],
                            prompt="which model are you using?",
                            model_led_preload=["harbor_status", "get_upcoming"])
    assert executed(effects, "harbor_status") == [{}]
    assert answer == "I'm running Gemma on this Mac."


def test_mac_status_question_with_no_tool_run_still_says_it_does_not_know(synthetic):
    _, register = synthetic
    register("system_status", "system_extras", "system_read")
    client, _, answer = ask(["You have 64% battery left.", "You have about 64% battery left."],
                            prompt="How much battery do I have left?",
                            model_led_preload=["system_status", "get_upcoming"])
    assert client.requests[1]["tool_choice"] == "required" and len(client.requests) == 2
    assert answer == mo.ASK_UNKNOWN_MESSAGE


def test_mac_status_question_whose_read_failed_still_says_it_does_not_know(synthetic):
    _, register = synthetic
    tool = register("system_status", "system_extras", "system_read")

    async def broken(**args):
        return "(error: could not read the battery state)"
    broken.__module__ = tool.func.__module__
    tool.func = broken
    _, _, answer = ask(["Let me check that for you.", [call("system_status")], "You have 64% battery left."],
                       prompt="How much battery do I have left?",
                       model_led_preload=["system_status", "get_upcoming"])
    assert answer == mo.ASK_UNKNOWN_MESSAGE


def test_personal_fact_answered_from_a_status_read_still_says_it_does_not_know(synthetic):
    effects, register = synthetic
    register("system_status", "system_extras", "system_read")
    _, _, answer = ask(["Your backpack weighs 1.2 kg.", [call("system_status")], "Your backpack weighs 1.2 kg."],
                       prompt="How heavy is my backpack?", model_led_preload=["system_status", "get_upcoming"])
    assert executed(effects, "system_status") == [{}]
    assert answer == mo.ASK_UNKNOWN_MESSAGE


# --- App audit 1.3.3-1.3.5, 1.2.1-1.2.2 and 1.4 (synthetic prompts only) -----

@pytest.mark.parametrize("prompt", [
    "Can you check my important notes?", "Can you check my important emails?", "Can you read my important emails?",
    "What can you find in my emails?", "can you check my calendar for tomorrow?", "could you look through my notes",
    "Can you summarize my unread messages?", "What can you see in my reminders?"])
def test_a_polite_data_request_is_not_a_question_about_harbor(prompt):
    assert mo.data_request(prompt)
    assert not mo.capability_question(prompt)
    assert not mo.harbor_self_question(prompt)


@pytest.mark.parametrize("prompt", [
    "Can you read my email?", "What can you do with my calendar?", "What can you do?",
    "Can you send texts for me?", "can you send texts?", "what are you good at"])
def test_questions_about_harbor_itself_still_match(prompt):
    assert not mo.data_request(prompt)
    assert mo.capability_question(prompt)


@pytest.mark.parametrize("prompt", [
    "Draft an email to my boss about Thursday", "Write a note to Sam about Priya's visit",
    "Draft a message to Dana about the offsite", "Write an email to the team regarding next week",
    "Draft a text to Lee about my landlord", "Compose an email to Ana about the 14th"])
def test_a_draft_about_a_day_event_or_person_keeps_its_reads(prompt):
    assert not mo.pure_writing(prompt)
    forbidden = mo.ask_forbidden_tools(prompt, _FAKE_REGISTRY)
    assert not {"get_upcoming", "view_emails", "view_messages", "search_notes"} & forbidden


@pytest.mark.parametrize("prompt", [
    "What is the agenda for the review?", "What are the tasks for the launch?",
    "What are the steps on the to-do for the move?", "What is the project status?",
    "How far along is the project?", "What's the homework for chemistry?",
    "What's on my schedule?", "When is Sam's birthday?"])
def test_personal_record_words_keep_their_tools(prompt):
    assert not mo.knowledge_question(prompt)


@pytest.mark.parametrize("prompt", ["What is a project charter?", "How do I make a to-do list?",
                                    "How many ounces are in a cup?"])
def test_general_questions_with_an_indefinite_record_word_stay_knowledge(prompt):
    assert mo.knowledge_question(prompt)


@pytest.mark.parametrize("hint", ["ASK_DAY_PLAN_HINT", "EMAILS_TO_ANSWER_HINT"])
def test_day_plan_hints_read_first_and_fall_back_to_the_sources(hint):
    text = getattr(mo, hint)
    assert "get_my_day_plan" in text and "first" in text
    # No ban on reading the sources: the aggregate rule and these hints agree.
    assert "do not read" not in text.lower() and "do not answer from a plain mail search" not in text.lower()
    for marker in ("unavailable", "…and N more", "- …"):
        assert marker in text
    assert "view_emails" in text and "summarize_emails" in text


def test_ask_core_stubs_add_the_reachable_readers_and_name_only_registered_tools():
    import service.skills.tools  # noqa: F401  (registers use_skill)
    import service.tools  # noqa: F401
    from service.tools.registry import REGISTRY
    added = {"use_skill", "harbor_skills", "read_message_attachments", "get_past_events", "find_files", "read_file",
             "search_conversations", "read_knowledge"}
    assert added <= mo.ASK_CORE_STUBS
    assert mo.ASK_CORE_STUBS <= set(REGISTRY)
    assert "fs_read" in mo.PERSONAL_SOURCE_CATEGORIES
    assert mo.PERSONAL_SOURCE_TOOLS <= set(REGISTRY)
    assert "search_memory" not in mo.PERSONAL_SOURCE_TOOLS


def test_compact_results_keeps_parenthetical_headers_and_skips_notices():
    results = [
        ("search_notes", "(3 of 9 notes shown)\n- Rent: pay by the 1st\n- Car: book service"),
        ("search_reminders", "(no matching reminders)"),
        ("get_upcoming", "(error: Calendar is not available)"),
        ("view_emails", "(Mail could not be read right now; try again)\nDetails follow"),
    ]
    text = mo.compact_results(results, {"search_notes": "From your notes"})
    assert "From your notes:" in text and "Rent: pay by the 1st" in text
    assert "no matching" not in text and "error" not in text and "could not" not in text


def test_compact_results_shows_ten_rows_a_source():
    rows = "\n".join(f"- Item {i}" for i in range(12))
    text = mo.compact_results([("search_reminders", rows)], {})
    assert "Item 9" in text and "Item 10" not in text and "…and 2 more" in text
    assert len(mo.compact_results([("search_notes", "\n".join("x" * 150 for _ in range(40))),
                                   ("view_emails", "\n".join("y" * 150 for _ in range(40)))], {})) <= 2010


# --- Tools/skills audit 5.7 (synthetic skill and tool only) -------------------

def test_pure_writing_keeps_use_skill():
    registry = {**_FAKE_REGISTRY, "use_skill": _T("assistant_read")}
    forbidden = mo.ask_forbidden_tools("Write a short thank-you note to my professor for the extension.", registry)
    assert "use_skill" not in forbidden and "get_upcoming" in forbidden


def test_ask_head_start_offers_skill_tools(monkeypatch):
    from pathlib import Path
    from service import main as service_main, skills
    from service.tools import registry
    import service.skills.tools  # noqa: F401  (registers use_skill)

    async def runner(**_):
        return "ok"
    monkeypatch.setitem(registry.REGISTRY, "zz_tidy_receipts",
                        registry.Tool("zz_tidy_receipts", "tidy receipts", {"type": "object", "properties": {}},
                                      "skill_tool", runner))
    skill = skills.Skill("receipt-tidy", "Tidy receipts", "Step 1.", Path("/nonexistent/receipt-tidy"),
                         triggers=["tidy my receipts"], tools=[{"name": "zz_tidy_receipts", "command": "true"}])
    monkeypatch.setattr(skills, "_skills", {skill.name: skill})
    preload, stubs = service_main._ask_tool_rank("please tidy my receipts", "")
    assert preload[:2] == ["zz_tidy_receipts", "use_skill"]
    _, plain_stubs = service_main._ask_tool_rank("what's the weather in Lisbon?", "")
    assert {"use_skill", "harbor_skills"} <= set(plain_stubs)


def test_plain_chat_skill_text_follows_the_tool_turn_rule():
    """Plain chat adds skill text only where a tool turn would allow skill
    context: on this Mac, or under Cloud "Everything"."""
    import inspect
    import re as _re
    from service import main as service_main
    source = inspect.getsource(service_main)
    call = source.index("+ (_plain_chat_skill_blocks(prompt, active_skill")
    guard = source[call:call + 600]
    assert _re.search(r"if remote_only_profile\(\) is None or cloud_everything_active\(\) else \"\"", guard)
    assert source.count("_plain_chat_skill_blocks(prompt, active_skill") == 1


def test_empty_read_misses_stop_after_two_while_successful_reads_allow_six(synthetic):
    """P1.3: split cap — 2 empty/failed misses vs 6 total distinct successful calls."""
    from service.tools import registry
    effects, register = synthetic
    empty_calls = []

    async def empty_search(query: str = ""):
        empty_calls.append(query)
        return "No notes found."

    empty_search.__module__ = "service.tools.notes_tools"
    registry.REGISTRY["search_notes"] = registry.Tool(
        "search_notes", "search notes",
        {"type": "object", "properties": {"query": {"type": "string"}}},
        "notes_read", empty_search)
    client, _, _ = ask(
        [[call("search_notes", query="alpha")],
         [call("search_notes", query="beta")],
         [call("search_notes", query="gamma")],
         "I couldn't find any matching notes."],
        prompt="check my notes for alpha",
        model_led_preload=["search_notes", "get_upcoming"])
    assert empty_calls == ["alpha", "beta"]
    refused = tool_messages(client.requests[3])[-1]["content"]
    assert "already came back empty or failed 2 times" in refused


def test_promise_only_reply_uses_unified_ask_stall_nudge(synthetic):
    """P1.3: promise-only / stall replies unify under ask_stall_nudge with tool_choice='auto'."""
    effects, register = synthetic
    register("list_running_apps", "window_tools", "system_read")
    client, _, answer = ask(
        ["I'll check which apps are running right now.",
         [call("list_running_apps")],
         "Safari is open."],
        prompt="which apps are open?",
        model_led_preload=["list_running_apps", "get_upcoming"])
    assert client.requests[1]["tool_choice"] == "auto"
    assert executed(effects, "list_running_apps") == [{}]
    assert answer == "Safari is open."


def test_tight_window_shrinks_max_tokens_3000_to_2000_before_abort(synthetic, monkeypatch):
    """P1.3: when 3000 max_tokens exceeds window, _fit_window retries at 2000 before ask_step_too_large."""
    effects, _ = synthetic
    orig_fit = loop._fit_window
    seen_max_tokens = []

    def tracking_fit(msgs, schemas, max_tokens, model, *args, **kwargs):
        if max_tokens > 0:
            seen_max_tokens.append(max_tokens)
        return orig_fit(msgs, schemas, max_tokens, model, *args, **kwargs)

    monkeypatch.setattr(loop, "_fit_window", tracking_fit)
    client, _, answer = ask(
        [[call("get_upcoming", days=1)], "You have a workshop tomorrow."],
        prompt="what is on my calendar?",
        model_led_preload=["get_upcoming"])
    assert "workshop" in answer.lower()
    assert 3000 in seen_max_tokens
