"""App control's hand-off from Harbor's main model (service/agent/loop.py).

Real-app run of 2026-12-19: on a model-led turn use_app was a name-only stub, the
model reasoned that no tool could choose a menu item and refused "File > New". With
app control on and the turn asked on this Mac, the model now gets use_app's full
schema from the first step and one rule line; off, or for a phone turn, nothing about
app control reaches the prompt. Synthetic tools and a scripted client only."""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from service.agent import loop
from service.screen import settings
from service.screen.turn import started_here
from service.tools import registry
from tests.test_model_led_integration import Approval, ScriptedClient, synthetic  # noqa: F401

RULE = "`use_app` acts inside the app in front"


class LocalClient(ScriptedClient):
    base_url = "http://127.0.0.1:8016/v1"


@pytest.fixture
def app_tool(synthetic, monkeypatch):
    effects, register = synthetic
    tool = register("use_app", "assistant_tools", "screen_control", parameters={
        "type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]})
    # The real description, which is what the model reads.
    from service.screen import tools as screen_tools
    tool.description = screen_tools.DESCRIPTION
    tool.func.__module__ = "service.screen.tools"
    monkeypatch.setattr(settings, "enabled", lambda: True)
    return tool


def turn(prompt, *, here=True, on=True, client_cls=LocalClient, monkeypatch=None, **kwargs):
    if monkeypatch is not None and not on:
        monkeypatch.setattr(settings, "enabled", lambda: False)
        monkeypatch.setattr(registry.REGISTRY["use_app"], "unavailable_reason", settings.OFF_REASON)
    client = client_cls(["Synthetic answer."])

    async def emit(event):
        pass

    async def go():
        with started_here(here):
            return await loop.run_agent(client, "synthetic-agent", [{"role": "user", "content": prompt}],
                                        emit, Approval(), tools=[], model_led_discovery=True,
                                        multi_round=True, include_memory_context=False, debug=True,
                                        **kwargs)
    asyncio.run(go())
    return client.requests[0]


def offered(request):
    return {s["function"]["name"]: s for s in request.get("tools") or []}


def system_text(request):
    return "\n".join(m["content"] for m in request["messages"] if m.get("role") == "system")


def test_on_and_asked_here_the_model_sees_the_full_schema_and_one_rule(app_tool):
    request = turn("File > New")
    schema = offered(request)["use_app"]["function"]
    assert "menu" in schema["description"].lower() and "task" in schema["parameters"]["properties"]
    assert system_text(request).count(RULE) == 1


def test_it_is_offered_whatever_the_lexical_preload_picked(app_tool):
    request = turn("make a new document in TextEdit", model_led_preload=["get_upcoming", "view_emails"])
    tools = offered(request)
    assert "description" in tools["use_app"]["function"]
    assert "description" in tools["get_upcoming"]["function"]


def test_off_nothing_about_app_control_is_in_the_prompt(app_tool, monkeypatch):
    request = turn("File > New", on=False, monkeypatch=monkeypatch)
    assert "use_app" not in offered(request)
    assert RULE not in system_text(request)
    assert "use_app" not in json.dumps(request["messages"])


def test_a_phone_turn_is_never_offered_it_even_as_a_stub(app_tool):
    request = turn("File > New", here=False)
    assert "use_app" not in offered(request)
    assert "use_app" not in json.dumps(request["messages"])      # not named in the index either


def test_a_model_that_is_not_this_macs_engine_is_never_offered_it(app_tool):
    request = turn("File > New", client_cls=ScriptedClient)      # no loopback base_url
    assert "use_app" not in offered(request)
    assert "use_app" not in json.dumps(request["messages"])


def test_a_forbidden_use_app_stays_forbidden(app_tool):
    request = turn("File > New", forbidden_tools=frozenset({"use_app"}))
    assert "use_app" not in offered(request)


def test_prompt_cost_when_on_is_small(app_tool, monkeypatch):
    """What app control adds to the prompt when on: the schema and the rule, measured
    with the repo's own estimate (about four characters a token)."""
    from service.memory.context import estimate_tokens
    on = turn("File > New")
    schema = json.dumps(offered(on)["use_app"])
    assert loop.APP_CONTROL_RULE in system_text(on)
    # About 90 for the schema and 141 for the rule (the deictic and how-to lines).
    assert estimate_tokens(schema) + estimate_tokens(loop.APP_CONTROL_RULE) < 250


def test_the_rule_is_not_a_system_block_that_could_ride_on_every_turn():
    """A SYSTEM block whose tool is not registered reads as cross-cutting."""
    assert "`use_app`" not in loop.SYSTEM


@pytest.mark.parametrize("prompt", [
    "write 'Packing' as the title of this note",
    "write hello in the search box",
])
def test_writing_into_the_window_keeps_app_control(prompt):
    from service.model_only import ask_forbidden_tools
    reg = {"use_app": registry.Tool("use_app", "x", {}, "screen_control", lambda: None),
           "create_note": registry.Tool("create_note", "x", {}, "notes_write", lambda: None)}
    assert "use_app" not in ask_forbidden_tools(prompt, reg)


@pytest.mark.parametrize("prompt", ["Write a short thank-you note to my professor", "write a poem in French"])
def test_plain_writing_still_withholds_app_control(prompt):
    from service.model_only import ask_forbidden_tools
    reg = {"use_app": registry.Tool("use_app", "x", {}, "screen_control", lambda: None)}
    assert "use_app" in ask_forbidden_tools(prompt, reg)


def test_rule_teaches_this_means_the_app_in_front_and_how_to_is_words():
    rule = loop.APP_CONTROL_RULE
    for word in ('"this"', '"the document"', '"the selection"', '"this song"', "never ask which"):
        assert word in rule
    assert "how-to" in rule and "in words" in rule
    from service.screen import tools as screen_tools
    assert '"this"' in screen_tools.DESCRIPTION
