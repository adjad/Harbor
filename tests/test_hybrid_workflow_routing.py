"""P2.1 — Hybrid workflow routing for E2B / 2B local models under model_only.

When running a 2B local model (e.g. Gemma 4 E2B) under `model_only: true`,
Harbor re-enables:
  1. Cross-source read-and-deliver workflows (`workflows/engine.py` + `executor.py`)
  2. Bounded personal reads (`workflow20.personal_read`)
while larger local models (E4B, 8B, etc.) and cloud-everything keep pure
model-only behavior intact.
"""
from __future__ import annotations

import json
import os
import tempfile

os.environ.setdefault("HARBOR_HOME", tempfile.mkdtemp(prefix="harbor-hybrid-wf-"))

import pytest  # noqa: E402

import service.model_only as mo  # noqa: E402
from service.workflows import engine as wf_engine  # noqa: E402
from service.workflows import workflow20  # noqa: E402


@pytest.mark.parametrize("model,expected", [
    ("gemma-4-E2B-it-oQ4e-mtp", True),
    ("gemma-4-2b-it-qat", True),
    ("gemma-harbor-2b-v9", True),
    ("gemma-4-E4B-it-oQ4e-mtp", False),
    ("Qwen3-8B-4bit", False),
    ("Ling-3.0-tiny-Wisp-V3-merged-oQ4e", False),
    ("claude-sonnet-4", False),
])
def test_hybrid_workflows_enabled_matches_only_2b_models_under_model_only(monkeypatch, model, expected):
    monkeypatch.delenv("HARBOR_HYBRID_WORKFLOWS", raising=False)
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.setenv("HARBOR_LOCAL_OMLX_KEY", "test-local-key")
    monkeypatch.setattr("service.inference.remote_policy.cloud_everything_active", lambda: False)
    assert mo.hybrid_workflows_enabled(model) is expected


def test_hybrid_workflows_respects_model_only_and_env_override(monkeypatch):
    monkeypatch.setattr("service.inference.remote_policy.cloud_everything_active", lambda: False)

    # Disabled when model_only is OFF (unless explicitly overridden via env var)
    monkeypatch.delenv("HARBOR_HYBRID_WORKFLOWS", raising=False)
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "0")
    assert mo.hybrid_workflows_enabled("gemma-4-E2B-it-oQ4e-mtp") is False

    # Explicit env override wins
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.setenv("HARBOR_HYBRID_WORKFLOWS", "0")
    assert mo.hybrid_workflows_enabled("gemma-4-E2B-it-oQ4e-mtp") is False

    monkeypatch.setenv("HARBOR_HYBRID_WORKFLOWS", "1")
    assert mo.hybrid_workflows_enabled("gemma-4-E4B-it-oQ4e-mtp") is True

    # Cloud-everything always disables hybrid local workflow routing
    monkeypatch.setattr("service.inference.remote_policy.cloud_everything_active", lambda: True)
    assert mo.hybrid_workflows_enabled("gemma-4-E2B-it-oQ4e-mtp") is False


def _parse_sse(raw: str) -> list[dict]:
    events = []
    for line in raw.splitlines():
        if line.startswith("data: "):
            try:
                events.append(json.loads(line[6:]))
            except json.JSONDecodeError:
                pass
    return events


def test_e2b_model_only_re_enables_cross_source_workflow_while_e4b_bypasses(monkeypatch, tmp_path):
    """Integration: on /agent under model_only=1, E2B routes cross-source delivery
    prompts through workflows/engine.py while E4B keeps bypassing prepare_turn."""
    from fastapi.testclient import TestClient
    from service import main as service_main
    from service.config.endpoints import Endpoint, Target
    from service.memory.store import SessionStore

    monkeypatch.delenv("HARBOR_HYBRID_WORKFLOWS", raising=False)
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.setenv("HARBOR_LOCAL_OMLX_KEY", "test-local-key")
    monkeypatch.setattr("service.inference.remote_policy.cloud_everything_active", lambda: False)
    monkeypatch.setattr("service.inference.remote_policy.remote_only_profile", lambda: None)

    mem_store = SessionStore(tmp_path / "hybrid.db")
    monkeypatch.setattr(service_main, "store", mem_store)

    class _DummyClient:
        base_url = "http://127.0.0.1:8000"

    monkeypatch.setattr(service_main, "client", _DummyClient(), raising=False)
    monkeypatch.setattr(service_main, "_managed_local_agent", lambda *a, **kw: True)

    prepare_calls: list[dict] = []
    real_prepare = wf_engine.prepare_turn

    def spy_prepare(store, sid, prompt, **kwargs):
        prepare_calls.append({"prompt": prompt, **kwargs})
        return real_prepare(store, sid, prompt, **kwargs)

    monkeypatch.setattr(service_main, "prepare_turn", spy_prepare)

    async def fake_run_agent(client, model, messages, emit, approver, **kwargs):
        await emit({"type": "text", "text": f"model_led={kwargs.get('model_led_discovery')} tools={kwargs.get('tools')}"})
        await emit({"type": "done"})
        return "ok"

    monkeypatch.setattr(service_main, "run_agent", fake_run_agent)
    monkeypatch.setattr(service_main, "ensure_omlx", lambda *a, **kw: None)

    def make_target(model_id: str) -> Target:
        return Target(role="agent",
                      endpoint=Endpoint(name="local", base_url="http://127.0.0.1:8000",
                                        credential_ref="local_omlx", managed=True),
                      model=model_id)

    http = TestClient(service_main.app)

    # 1. E2B model -> calls prepare_turn(owner_only=False) for cross-source delivery!
    monkeypatch.setattr(service_main, "role_target", lambda role="agent": make_target("gemma-4-E2B-it-oQ4e-mtp"))
    monkeypatch.setattr(service_main, "role_to_model", lambda role="agent": "gemma-4-E2B-it-oQ4e-mtp")
    prepare_calls.clear()
    resp_e2b = http.post("/agent", json={
        "prompt": "check my calendar for tomorrow and send it to Mom",
        "test_mode": True,
    })
    assert resp_e2b.status_code == 200
    events_e2b = _parse_sse(resp_e2b.text)
    assert len(prepare_calls) == 1
    assert prepare_calls[0].get("owner_only") is False
    assert any(e.get("type") == "workflow" for e in events_e2b), events_e2b

    # 2. E4B model -> still bypasses prepare_turn under model_only=1!
    monkeypatch.setattr(service_main, "role_target", lambda role="agent": make_target("gemma-4-E4B-it-oQ4e-mtp"))
    monkeypatch.setattr(service_main, "role_to_model", lambda role="agent": "gemma-4-E4B-it-oQ4e-mtp")
    prepare_calls.clear()
    resp_e4b = http.post("/agent", json={
        "prompt": "check my calendar for tomorrow and send it to Mom",
        "test_mode": True,
    })
    assert resp_e4b.status_code == 200
    events_e4b = _parse_sse(resp_e4b.text)
    assert prepare_calls == []
    assert not any(e.get("type") == "workflow" for e in events_e4b)


def test_e2b_model_only_re_enables_workflow20_personal_read_while_e4b_stays_model_led(monkeypatch, tmp_path):
    """Integration: bounded personal read (`workflow20.personal_read`) activates for
    E2B under model_only=1 (setting model_led_discovery=False with bounded tools),
    while E4B remains pure model_led_discovery=True."""
    from fastapi.testclient import TestClient
    from service import main as service_main
    from service.config.endpoints import Endpoint, Target
    from service.memory.store import SessionStore

    prompt = "Show me all unread email and messages."
    assert workflow20.personal_read(prompt) is not None

    monkeypatch.delenv("HARBOR_HYBRID_WORKFLOWS", raising=False)
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.setenv("HARBOR_LOCAL_OMLX_KEY", "test-local-key")
    monkeypatch.setattr("service.inference.remote_policy.cloud_everything_active", lambda: False)
    monkeypatch.setattr("service.inference.remote_policy.remote_only_profile", lambda: None)

    mem_store = SessionStore(tmp_path / "hybrid_read.db")
    monkeypatch.setattr(service_main, "store", mem_store)

    class _DummyClient:
        base_url = "http://127.0.0.1:8000"

    monkeypatch.setattr(service_main, "client", _DummyClient(), raising=False)
    monkeypatch.setattr(service_main, "_managed_local_agent", lambda *a, **kw: True)
    monkeypatch.setattr(service_main, "ensure_omlx", lambda *a, **kw: None)

    captured_calls: list[dict] = []

    async def spy_run_agent(client, model, messages, emit, approver, **kwargs):
        captured_calls.append({
            "model": model,
            "model_led_discovery": kwargs.get("model_led_discovery"),
            "tools": kwargs.get("tools"),
            "direct_calls": kwargs.get("direct_calls"),
        })
        await emit({"type": "text", "text": "Unread items checked."})
        await emit({"type": "done"})
        return "Unread items checked."

    monkeypatch.setattr(service_main, "run_agent", spy_run_agent)

    def make_target(model_id: str) -> Target:
        return Target(role="agent",
                      endpoint=Endpoint(name="local", base_url="http://127.0.0.1:8000",
                                        credential_ref="local_omlx", managed=True),
                      model=model_id)

    http = TestClient(service_main.app)

    # 1. E2B uses workflow20.personal_read (bounded tools + direct_calls, model_led_discovery=False)
    monkeypatch.setattr(service_main, "role_target", lambda role="agent": make_target("gemma-4-E2B-it-oQ4e-mtp"))
    monkeypatch.setattr(service_main, "role_to_model", lambda role="agent": "gemma-4-E2B-it-oQ4e-mtp")
    captured_calls.clear()
    resp_e2b = http.post("/agent", json={"prompt": prompt, "test_mode": True})
    assert resp_e2b.status_code == 200
    assert len(captured_calls) == 1
    assert captured_calls[0]["model_led_discovery"] is False
    assert captured_calls[0]["direct_calls"] == [
        ("view_emails", {"unread": True}),
        ("view_messages", {"unread": True}),
    ]

    # 2. E4B stays pure model_led_discovery=True
    monkeypatch.setattr(service_main, "role_target", lambda role="agent": make_target("gemma-4-E4B-it-oQ4e-mtp"))
    monkeypatch.setattr(service_main, "role_to_model", lambda role="agent": "gemma-4-E4B-it-oQ4e-mtp")
    captured_calls.clear()
    resp_e4b = http.post("/agent", json={"prompt": prompt, "test_mode": True})
    assert resp_e4b.status_code == 200
    assert len(captured_calls) == 1
    assert captured_calls[0]["model_led_discovery"] is True
