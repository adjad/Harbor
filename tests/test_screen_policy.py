"""The `screen_control` category (use_app) in every access mode, and every list that
keeps it where it belongs: off the menu while the switch is off, away from remote and
cloud models, out of workflow skills and pure writing requests.

Modelled on tests/test_always_confirm_grants.py. Every value is invented; grants and the
switch live in a tmp folder."""
from __future__ import annotations

import asyncio
import inspect

import pytest

import service.main  # noqa: F401 - registers every tool
from service.safety import grants, policy
from service.screen import settings
from service.tools.registry import REGISTRY, classify_tool_outcome, routable_tool_names

TASK = {"task": "click Export"}
PREVIEW = "com.example.preview"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(grants, "GRANTS_PATH", tmp_path / "grants.json")
    monkeypatch.setattr(grants, "_CACHE", {})
    monkeypatch.setattr(policy, "_FULL_ACCESS", False, raising=False)
    monkeypatch.setattr(policy, "_READ_ONLY", False, raising=False)
    monkeypatch.setattr(REGISTRY["use_app"], "unavailable_reason", REGISTRY["use_app"].unavailable_reason)


def _mode(monkeypatch, mode):
    monkeypatch.setattr(policy, "_FULL_ACCESS", mode == "full")
    monkeypatch.setattr(policy, "_READ_ONLY", mode == "view")


def _decide(args=TASK):
    return policy.decide("screen_control", args, tool="use_app")


def test_the_tool_is_registered_in_its_own_category():
    tool = REGISTRY["use_app"]
    assert tool.category == "screen_control"
    assert tool.parameters == {"type": "object", "properties": {"task": {"type": "string"}},
                               "required": ["task"]}
    assert tool.func.__module__ == "service.screen.tools"
    assert "screen_control" not in policy.ALWAYS_CONFIRM_CATEGORIES


@pytest.mark.parametrize("mode", ["default", "full"])
def test_on_it_runs_at_the_tool_level_in_default_and_full_access(monkeypatch, mode):
    settings.save(enabled=True)
    _mode(monkeypatch, mode)
    decision = _decide()
    assert decision.tier is policy.Tier.ALLOW
    assert "unclassified" not in decision.reason


@pytest.mark.parametrize("mode", ["default", "full", "view"])
def test_off_it_is_refused_with_a_plain_reason(monkeypatch, mode):
    _mode(monkeypatch, mode)
    decision = _decide()
    assert decision.tier is policy.Tier.DENY
    expected = "view-only mode: app control is disabled" if mode == "view" else settings.OFF_REASON
    assert decision.reason == expected


def test_view_only_refuses_it_even_when_on(monkeypatch):
    settings.save(enabled=True)
    _mode(monkeypatch, "view")
    assert _decide().tier is policy.Tier.DENY


def test_a_review_run_never_runs_it(monkeypatch):
    settings.save(enabled=True)
    _mode(monkeypatch, "full")
    with policy.review_scope():
        decision = _decide()
    assert decision.tier is policy.Tier.DENY


def test_a_picture_turn_never_runs_it(monkeypatch):
    settings.save(enabled=True)
    _mode(monkeypatch, "full")

    async def in_a_picture_turn():
        policy.mark_picture_turn()
        return _decide()
    assert asyncio.run(in_a_picture_turn()).tier is policy.Tier.DENY
    assert _decide().tier is policy.Tier.ALLOW       # the mark ended with that turn's task


@pytest.mark.parametrize("mode", ["view", "off"])
def test_a_standing_grant_lifts_neither_view_only_nor_the_switch(monkeypatch, mode):
    if mode == "view":
        settings.save(enabled=True)
        _mode(monkeypatch, "view")
    assert grants.grant("use_app", {"bundle_id": PREVIEW}, decision="allow")["ok"]
    for args in (TASK, {"bundle_id": PREVIEW}, {}):
        assert _decide(args).tier is policy.Tier.DENY


@pytest.mark.parametrize("mode", ["default", "full"])
def test_after_an_untrusted_read_the_call_itself_asks_and_names_the_task(monkeypatch, mode):
    settings.save(enabled=True)
    _mode(monkeypatch, mode)
    assert policy.turn_reads_untrusted("use_app", "screen_control", TASK)
    decision = policy.after_untrusted_read_decision("use_app", "screen_control", TASK, _decide())
    assert decision.tier is policy.Tier.CONFIRM
    assert "“click Export”" in decision.reason
    # A refusal stays a refusal.
    denied = policy.Decision(policy.Tier.DENY, "x")
    assert policy.after_untrusted_read_decision("use_app", "screen_control", TASK, denied) is denied


def test_the_untrusted_turn_card_offers_no_always_allow():
    from service.agent.approver import InteractiveApprover
    assert not grants.is_grantable("use_app", TASK)
    events = []

    async def card():
        async def emit(event):
            events.append(event)
        approver = InteractiveApprover(emit)
        waiting = asyncio.create_task(approver.confirm({"id": "c1", "tool": "use_app", "args": TASK,
                                                         "reason": "x"}))
        while not events:
            await asyncio.sleep(0)
        assert approver.resolve("c1", True, "always")
        return await waiting
    assert asyncio.run(card()) is True
    assert events[0]["type"] == "confirm" and events[0]["grantable"] is False
    assert grants.all_grants() == {}                 # the "always" became a one-time answer


def test_no_reason_is_unclassified_in_any_mode(monkeypatch):
    for enabled in (False, True):
        settings.save(enabled=enabled)
        for mode in ("default", "full", "view"):
            _mode(monkeypatch, mode)
            assert not _decide({}).reason.startswith("unclassified")


def test_not_offered_while_off():
    settings.sync_availability()
    assert REGISTRY["use_app"].unavailable_reason == settings.OFF_REASON
    assert "use_app" not in routable_tool_names()
    assert not [s for s in __import__("service.tools.registry", fromlist=["x"]).tool_schemas()
                if s["function"]["name"] == "use_app"]
    settings.save(enabled=True)
    assert "use_app" in routable_tool_names()


def test_excluded_from_remote_models_and_never_a_cloud_tool():
    from service.agent import loop
    from service.inference import remote_policy, super_model
    assert not remote_policy.remote_tool_allowed("use_app")
    assert "use_app" not in loop._CLOUD_PUBLIC_READ_TOOLS
    assert "use_app" not in getattr(super_model, "_PUBLIC_CLOUD_TOOLS", frozenset())
    # A turn whose model is not this Mac's own engine is never offered it.
    source = inspect.getsource(loop.run_agent)
    at = source.index("def _admit(")
    assert 'if not _meeting_local_client(client) or not _screen_on_this_mac():' in source[at:at + 1500]
    assert '!= "use_app"' in source[at:at + 1500]


def test_a_remote_only_build_refuses_it(monkeypatch):
    from service.inference import remote_policy
    settings.save(enabled=True)
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: object())
    assert _decide().tier is policy.Tier.DENY


def test_a_workflow_skill_step_may_never_call_it(tmp_path):
    from service.skills import Skill, contracts
    assert "screen_control" in contracts._FORBIDDEN_CATEGORIES
    skill = Skill(name="invented", description="invented", body="", path=tmp_path,
                  contract={"grants": "none", "confirms": ["use_app"],
                            "steps": [{"tool": "use_app", "args": {"task": "click Export"}}]})
    assert any("category screen_control is not allowed" in p for p in contracts.validate(skill))


@pytest.mark.parametrize("prompt", ["Write a haiku about rain", "Draft a thank-you note to my professor"])
def test_not_offered_for_a_pure_writing_request(prompt):
    from service.model_only import ask_forbidden_tools
    assert "use_app" in ask_forbidden_tools(prompt, REGISTRY)


def test_an_ordinary_request_keeps_it():
    from service.model_only import ask_forbidden_tools
    assert "use_app" not in ask_forbidden_tools("click Export in Preview", REGISTRY)


def test_routing_tables_know_the_category():
    from service.router import model_led
    assert model_led.needs_effect_owner("screen_control")
    assert not model_led.opaque_effect("screen_control")
    spec = model_led.registry_specs({"use_app": REGISTRY["use_app"]})[0]
    assert model_led.family_for(spec) == "apps_media"
    assert model_led.EFFECT_RECEIPTS["use_app"] == ("done: ",)


@pytest.mark.parametrize("text,status", [
    ("Done: pressed Export in Preview.", "succeeded"),
    ("Needs an answer: Which account?", "needs_input"),
    ("One step taken: I pressed Forward in Mail. I have not checked that the request is finished.", "succeeded"),
    ("I pressed Forward in Mail. One step taken: all of it.", "failed"),        # the lead must lead
    ("(could not finish in Preview: There is no Export button here.)", "failed"),
    ("(stopped in Mail: you said no.)", "failed"),
    ("Pressed Export, all done.", "failed"),        # no host lead words: never success
    ("done: lower case is not the host's", "failed"),
])
def test_only_the_hosts_lead_words_are_an_outcome(text, status):
    assert classify_tool_outcome("use_app", text).status == status


def test_a_receipt_is_trusted_only_after_done():
    from service.router.model_led import has_effect_contract, trusted_effect_receipt
    tool = REGISTRY["use_app"]
    assert has_effect_contract(tool, classify_tool_outcome("use_app", ""))
    good = "Done: pressed Export in Preview."
    assert trusted_effect_receipt(tool, classify_tool_outcome("use_app", good), good)
    asked = "Needs an answer: Which account? (1 step(s) already ran.)"
    assert not trusted_effect_receipt(tool, classify_tool_outcome("use_app", asked), asked)


def test_mac_only_and_dropped_on_linux():
    from service import hostplatform
    assert "use_app" in hostplatform.MAC_ONLY_TOOLS and "use_app" in hostplatform.DROPPED_TOOLS
