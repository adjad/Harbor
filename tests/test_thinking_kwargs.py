"""Explicit think-block policy for the Harbor-merged Ling models.

Background (2026-10-13): Ling-3.0-tiny-Wisp-V3-merged-oQ4e was fine-tuned
thinking-off, emits no reasoning under its default template, and only thinks
when `enable_thinking=True` is sent. Harbor used to send `False` or nothing, so
its "thinking" paths inherited the oMLX admin profile's toggle. These tests pin
the explicit policy and, just as importantly, that no other model's kwargs
changed.
"""
from __future__ import annotations

import inspect

import pytest

import service.config as config
from service.agent import loop

V3 = "Ling-3.0-tiny-Wisp-V3-merged-oQ4e"
V2 = "Ling-3.0-tiny-Wisp-V2-merged-oQ4e"
OLD_LING = "Ling-3.0-tiny-oQ4e"          # no_thinking_capable, not explicit
A1 = "Agents-A1-4B-oQe6"                 # no_thinking_capable, not explicit
OTHER = "some-other-model"               # neither

ON = {"chat_template_kwargs": {"enable_thinking": True}}
OFF = {"chat_template_kwargs": {"enable_thinking": False}}


@pytest.fixture(autouse=True)
def _roster(monkeypatch):
    monkeypatch.setattr(config, "explicit_thinking_models", lambda: [V2, V3])
    monkeypatch.setattr(config, "no_thinking_capable", lambda: [A1, OLD_LING])


def test_packaged_roster_lists_the_merged_models():
    cfg = config.models_config()
    assert set(cfg.get("explicit_thinking", [])) >= {V2, V3, "Ling-3.0-tiny-Wisp-V3-merged"}


def test_explicit_models_state_both_directions():
    assert config.thinking_kwargs(V3, on=True) == ON
    assert config.thinking_kwargs(V3, on=False) == OFF
    assert config.no_thinking_kwargs(V3) == OFF


def test_other_models_are_byte_identical_to_before():
    # The False form only for models verified to honor it; "on" stays an omission.
    assert config.no_thinking_kwargs(A1) == OFF
    assert config.no_thinking_kwargs(OLD_LING) == OFF
    assert config.no_thinking_kwargs(OTHER) == {}
    assert config.thinking_kwargs(A1, on=True) == {}
    assert config.thinking_kwargs(OLD_LING, on=True) == {}
    assert config.thinking_kwargs(OTHER, on=True) == {}
    assert config.thinking_kwargs(OTHER, on=False) == {}


def test_user_facing_summaries_think_explicitly_on_v3_only():
    assert config.user_facing_summary_kwargs(V3) == ON
    assert config.user_facing_summary_kwargs(OLD_LING) == {}       # unchanged exemption
    assert config.user_facing_summary_kwargs(A1) == OFF            # unchanged optimization


def test_summary_budget_grows_only_with_an_explicit_think_block():
    assert config.user_facing_summary_budget(V3, 512) == 1800
    assert config.user_facing_summary_budget(V3, 2500) == 2500     # never shrinks
    assert config.user_facing_summary_budget(OLD_LING, 512) == 512
    assert config.user_facing_summary_budget(A1, 600) == 600


def test_loop_step_kwargs_follow_the_policy(monkeypatch):
    # This is the rules-path policy. Since 0.5.0-rc3 model_only is on by
    # default and states thinking ON for every agent step instead
    # (tests/test_model_only_switch.py); the policy below still applies with
    # HARBOR_MODEL_ONLY=false and on turns that cannot be model-led.
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "0")
    # Explicit model: narration/selection distinction is irrelevant, think_on decides.
    assert loop._template_kwargs(V3, no_thinking=True, think_on=False) == OFF
    assert loop._template_kwargs(V3, no_thinking=False, think_on=False) == OFF
    assert loop._template_kwargs(V3, no_thinking=False, think_on=True) == ON
    # Other models: exactly the old behavior, think_on ignored.
    assert loop._template_kwargs(A1, no_thinking=True) == OFF
    assert loop._template_kwargs(A1, no_thinking=False) == {}
    assert loop._template_kwargs(A1, no_thinking=False, think_on=True) == {}
    assert loop._template_kwargs(OTHER, no_thinking=True) == {}


def test_loop_turns_thinking_on_only_after_an_outstanding_failure():
    src = inspect.getsource(loop.run_agent)
    assert "step_think_on = bool(failed_tools - tools_answered)" in src
    assert "think_on=step_think_on" in src
    assert "experiment(" not in src


@pytest.mark.parametrize("model", [
    "gemma-4-E2B-it-oQ4e-mtp",
    "GEMMA-4-E4B-IT-oQ4e-mtp",
    "gemma4_harbor_v9_q4",
    "Gemma-Harbor-v9-oQ4e",
])
def test_gemma4_family_prefixes_match_all_capabilities(model):
    assert config.is_tool_capable(model)
    assert config.no_thinking_kwargs(model) == OFF
    assert config.thinking_after_tool_required(model)


def test_template_kwargs_forces_thinking_after_tool_result_on_gemma4(monkeypatch):
    e2b = "gemma-4-E2B-it-oQ4e-mtp"
    for model_only_val in ("0", "1"):
        monkeypatch.setenv("HARBOR_MODEL_ONLY", model_only_val)
        assert loop._template_kwargs(e2b, no_thinking=False, think_off=True, has_tool_result=True) == ON
        assert loop._template_kwargs("gemma-harbor-v9", no_thinking=False, think_off=True, has_tool_result=True) == ON
        # Without a tool result, think_off=True stays OFF even on Gemma 4.
        assert loop._template_kwargs(e2b, no_thinking=False, think_off=True, has_tool_result=False) == OFF
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "0")
    assert loop._template_kwargs(A1, no_thinking=True, has_tool_result=True) == OFF


def test_summary_budget_raises_when_thinking_forced_on_gemma4():
    e2b = "gemma-4-E2B-it-oQ4e-mtp"
    assert config.user_facing_summary_budget(e2b, 700) == 700
    assert config.user_facing_summary_budget(e2b, 700, thinking_on=True) == 1800
    assert config.user_facing_summary_budget(e2b, 2200, thinking_on=True) == 2200
    assert config.user_facing_summary_budget(OTHER, 700) == 700


def test_retry_for_empty_enables_thinking_and_clamps_temperature(monkeypatch):
    import asyncio
    from service.tools.registry import REGISTRY, Tool

    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.setattr(loop, "_BLOCKS_CACHE", None)
    saved = REGISTRY.get("fake_empty_retry_read")
    REGISTRY["fake_empty_retry_read"] = Tool(
        "fake_empty_retry_read", "fake read",
        {"type": "object", "properties": {}}, "system_read",
        lambda: "Meeting with Dana at 3pm.")

    requests: list[dict] = []

    class RetryClient:
        async def ensure_only(self, *args, **kwargs):
            return None

        async def stream_events(self, model, messages, *, tools=None, **kwargs):
            requests.append({"model": model, "kwargs": dict(kwargs)})
            idx = len(requests)
            if idx == 1:
                yield {"kind": "final", "message": {
                    "role": "assistant", "content": "",
                    "tool_calls": [{"id": "c1", "function": {
                        "name": "fake_empty_retry_read", "arguments": "{}"}}]}}
            elif idx == 2:
                # 0-token empty reply triggers retry_for_empty
                yield {"kind": "final", "message": {
                    "role": "assistant", "content": "", "tool_calls": None}}
            else:
                yield {"kind": "content", "text": "You have a meeting with Dana at 3pm."}
                yield {"kind": "final", "message": {
                    "role": "assistant", "content": "You have a meeting with Dana at 3pm.",
                    "tool_calls": None}}

    class Approver:
        async def confirm(self, action):
            return True

    async def emit(_event):
        return None

    try:
        answer = asyncio.run(loop.run_agent(
            RetryClient(), "gemma-4-E2B-it-oQ4e-mtp",
            [{"role": "user", "content": "check my schedule"}],
            emit, Approver(), tools=["fake_empty_retry_read"],
            include_memory_context=False, model_led_discovery=False,
            temperature=0.6))
    finally:
        if saved is None:
            REGISTRY.pop("fake_empty_retry_read", None)
        else:
            REGISTRY["fake_empty_retry_read"] = saved

    assert "Dana" in answer
    assert len(requests) >= 3
    # Step 2 (narrating after tool result on Gemma 4) forces thinking ON.
    assert requests[1]["kwargs"].get("chat_template_kwargs") == {"enable_thinking": True}
    # Step 3 (retry_for_empty) keeps thinking ON and clamps temperature <= 1.0 (0.6 + 0.7 -> 1.0).
    assert requests[2]["kwargs"].get("chat_template_kwargs") == {"enable_thinking": True}
    assert requests[2]["kwargs"].get("temperature") == 1.0
