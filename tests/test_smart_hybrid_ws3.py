"""Workstream 3 (P1): Smart Hybrid Mode, empty-key /search fix, modern Keychain APIs,
cloud routing consistency, per-turn provenance SSE, and Retry with Cloud consent.

Offline, deterministic tests only: temporary HARBOR_HOME, synthetic HTTP/model replies,
no live network, no real Keychain, and no real local engine.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from service.config.endpoints import Endpoint, Target
from service.inference import providers, super_model
from service.safety import cloud_mask
from service.search import embedder, engine as search_engine, synth as search_synth

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app/Sources/HarborApp"


# ---------------------------------------------------------------------------
# 1. Empty-key /search regression (embedder.py & POST /search)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw_key", ["", "   ", "\t\n"])
def test_embedder_omits_authorization_header_when_key_empty_or_whitespace(monkeypatch, raw_key):
    """Empty or whitespace oMLX keys must omit Authorization instead of raising
    httpx.LocalProtocolError('Illegal header value b\"Bearer \"')."""
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        body = json.loads(request.content)
        data = [{"index": i, "embedding": [1.0, 0.5, 0.25]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": data})

    real_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        embedder.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    ep = Endpoint("local", "http://127.0.0.1:8000", "local_omlx", managed=True)
    monkeypatch.setattr("service.config.omlx_api_key", lambda: raw_key)
    target = Target("embedding", ep, "fixture-embedder")

    vecs = asyncio.run(embedder._embed_batches(["hello world"], timeout=5.0, target=target))
    assert vecs == [[1.0, 0.5, 0.25]]
    assert len(seen_headers) == 1
    assert "authorization" not in {k.lower() for k in seen_headers[0]}


def test_embedder_sends_trimmed_bearer_when_key_present(monkeypatch):
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.5, 0.5]}]})

    real_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        embedder.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    ep = Endpoint("local", "http://127.0.0.1:8000", "local_omlx", managed=True)
    monkeypatch.setattr("service.config.omlx_api_key", lambda: "  fixture-token  ")
    target = Target("embedding", ep, "fixture-embedder")

    vecs = asyncio.run(embedder._embed_batches(["hello"], timeout=5.0, target=target))
    assert vecs == [[0.5, 0.5]]
    assert seen_headers[0].get("authorization") == "Bearer fixture-token"


def test_post_search_without_omlx_api_key_never_raises_illegal_header_value(monkeypatch):
    """End-to-end POST /search SSE stream with an empty oMLX key succeeds cleanly."""
    from collections import OrderedDict
    from service import main

    monkeypatch.setattr(search_engine, "_docs", {})
    monkeypatch.setattr(embedder, "_cache", OrderedDict())
    monkeypatch.setattr(embedder, "_inflight", {})
    monkeypatch.setattr(embedder, "_cache_lock", asyncio.Lock())
    monkeypatch.setattr("service.config.omlx_api_key", lambda: "")

    ep = Endpoint("local", "http://127.0.0.1:8000", "local_omlx", managed=True)
    target = Target("embedding", ep, "fixture-embedder")
    monkeypatch.setattr(embedder, "embedding_target", lambda: target)
    monkeypatch.setattr(embedder, "embedding_model", lambda: "fixture-embedder")
    monkeypatch.setattr(search_synth, "no_thinking_kwargs", lambda *_a, **_k: {})

    async def fake_pick(_client):
        return ("fixture-model", False)

    monkeypatch.setattr(search_synth, "pick_model", fake_pick)

    seen_auth_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth_headers.append(request.headers.get("authorization"))
        body = json.loads(request.content)
        data = [{"index": i, "embedding": [1.0, 0.2, 0.3]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": data})

    real_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        embedder.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    class FakeModelClient:
        async def chat(self, _model, _messages, **_kwargs):
            return {"choices": [{"message": {"content": 'The code is "violet" [1].'}}]}

    monkeypatch.setattr(main, "client", FakeModelClient(), raising=False)

    async def run():
        response = await main.search({
            "text": "The launch code is violet. The review starts on Thursday.",
            "query": "launch code",
            "want_answer": False,
        })
        events = []
        async for chunk in response.body_iterator:
            line = chunk.decode() if isinstance(chunk, bytes) else chunk
            if line.startswith("data: "):
                events.append(json.loads(line.removeprefix("data: ").strip()))
        return events

    events = asyncio.run(run())
    assert seen_auth_headers and all(h is None for h in seen_auth_headers)
    assert not any(ev.get("event") == "error" for ev in events), events
    assert "Illegal header value" not in json.dumps(events)
    assert events[-1]["event"] == "done"


# ---------------------------------------------------------------------------
# 2. Modern Keychain APIs (PlatformCredentialStore.swift + SettingsLoader.swift)
# ---------------------------------------------------------------------------

def test_platform_credential_store_migrated_off_deprecated_seckeychain_apis():
    import re
    src = (APP / "PlatformCredentialStore.swift").read_text()
    for deprecated in ("SecTrustedApplicationCreateFromPath", "SecAccessCreate", "SecKeychain", "kSecAttrAccess"):
        assert re.search(rf"\b{deprecated}\b", src) is None, f"Deprecated Keychain API still present: {deprecated}"
    for modern in (
        "SecItemAdd",
        "SecItemCopyMatching",
        "SecItemUpdate",
        "SecItemDelete",
        "kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly",
        "kSecAttrSynchronizable as String] = false",
    ):
        assert modern in src, f"Missing modern Keychain API token: {modern}"

    loader = (APP / "SettingsLoader.swift").read_text()
    assert "PlatformCredentialStore.saveGenericPassword" in loader
    assert "PlatformCredentialStore.removeGenericPassword" in loader
    for preset_id in ('"openrouter"', '"gemini"', '"openai"', '"anthropic"'):
        assert preset_id in loader, f"Missing provider preset {preset_id} in SettingsLoader.swift"


# ---------------------------------------------------------------------------
# 3. laya_router_status() states + provider_label()
# ---------------------------------------------------------------------------

def test_laya_router_status_states(monkeypatch):
    monkeypatch.setattr(super_model, "_agent", None)
    monkeypatch.setattr(super_model, "_loading", False)
    monkeypatch.setattr(super_model, "_load_failed", False)
    monkeypatch.setattr(super_model, "_warm_task", None)
    monkeypatch.setattr(super_model, "_laya_package_available", lambda: True)
    assert super_model.laya_router_status() == "not_loaded"

    monkeypatch.setattr(super_model, "_loading", True)
    assert super_model.laya_router_status() == "warming"

    monkeypatch.setattr(super_model, "_loading", False)
    monkeypatch.setattr(super_model, "_warm_task", SimpleNamespace(done=lambda: False))
    assert super_model.laya_router_status() == "warming"

    monkeypatch.setattr(super_model, "_warm_task", SimpleNamespace(done=lambda: True))
    monkeypatch.setattr(super_model, "_load_failed", True)
    assert super_model.laya_router_status() == "unavailable"

    monkeypatch.setattr(super_model, "_load_failed", False)
    monkeypatch.setattr(super_model, "_laya_package_available", lambda: False)
    assert super_model.laya_router_status() == "unavailable"

    monkeypatch.setattr(super_model, "_agent", object())
    assert super_model.laya_router_status() == "ready"


def test_provider_label_identifies_all_four_frontier_providers():
    assert providers.provider_label("openrouter", "https://openrouter.ai") == "OpenRouter"
    assert providers.provider_label("gemini", "https://generativelanguage.googleapis.com") == "Gemini API"
    assert providers.provider_label("openai-compatible", "https://api.openai.com") == "OpenAI"
    assert providers.provider_label("openai-compatible", "https://api.anthropic.com") == "Anthropic"
    assert providers.provider_label("openai-compatible", "https://custom.example") == "OpenAI-compatible"
    assert providers.provider_label("omlx", "http://127.0.0.1:8000") == "Local"


# ---------------------------------------------------------------------------
# 4. Smart Hybrid privacy invariance + Provenance SSE + Cloud Retry Consent
# ---------------------------------------------------------------------------

def _collect_agent_events(main, body: dict) -> list[dict]:
    async def run():
        response = await main.agent(body)
        out = []
        async for item in response.body_iterator:
            line = item.decode() if isinstance(item, bytes) else item
            if line.startswith("data: "):
                out.append(json.loads(line.removeprefix("data: ").strip()))
        return out
    return asyncio.run(run())


@pytest.mark.parametrize("private_prompt", [
    "Summarize my latest emails from work.",
    "Check my unread messages and reply.",
    "Read /Users/example/private-notes.txt and explain it.",
    "My API key is sk-synthetic-example-token-123456, help me rotate it.",
    "Keep this local only and summarize my notes.",
])
def test_smart_hybrid_privacy_invariance_private_prompts_always_route_local(tmp_path, monkeypatch, private_prompt):
    """Even with Smart Hybrid enabled AND Laya mocked to zero risk, private prompts
    (emails, messages, local paths, secrets, local-only overrides) MUST stay local."""
    from service import main
    from service.memory.store import SessionStore
    from service.router.router import RouteDecision

    store = SessionStore(tmp_path / "privacy-invariance.db")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "client", object(), raising=False)
    monkeypatch.setattr(main, "cloud_super_model_enabled", lambda: True)
    monkeypatch.setattr(super_model, "_predict_with_laya", lambda _p: (0.0, 0.0, 0.0))

    routed = RouteDecision(
        role="general", model="local-gemma", needs_tools=False,
        source="default", reason="default route", route_source="default",
    )

    async def fake_route(*_a, **_k):
        return routed

    monkeypatch.setattr(main, "route", fake_route)
    monkeypatch.setattr(
        main,
        "local_role_target",
        lambda role: Target(role, Endpoint("local", "http://127.0.0.1:8000", "local_omlx", managed=True),
                            "gemma-4-e4b", context_window=16384),
    )

    events = _collect_agent_events(main, {
        "prompt": private_prompt,
        "test_mode": True,
        "session_id": store.create_session(),
    })
    route_event = next(ev for ev in events if ev.get("type") == "routed")
    assert route_event["route"] == "local"
    assert route_event["route_source"] == "super_model_local"
    assert route_event["laya_flagged_private"] is True
    assert route_event["masked_entities_count"] == 0
    assert route_event["provider_label"] == "Local"
    assert route_event["laya_reason"]


def test_smart_hybrid_cloud_turn_emits_provenance_and_masked_count(tmp_path, monkeypatch):
    from service import main
    from service.memory.store import SessionStore
    from service.router.router import RouteDecision

    cloud_mask.forget()
    store = SessionStore(tmp_path / "cloud-provenance.db")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "client", object(), raising=False)
    monkeypatch.setattr(main, "cloud_super_model_enabled", lambda: True)
    monkeypatch.setattr(super_model, "_predict_with_laya", lambda _p: (0.001, 0.002, 0.001))

    routed = RouteDecision(
        role="coding", model="local-gemma", needs_tools=False,
        source="default", reason="coding question", route_source="default",
    )

    async def fake_route(*_a, **_k):
        return routed

    cloud_target = Target(
        "coding",
        Endpoint("cloud", "https://api.anthropic.com", "keychain:cloud",
                 managed=False, provider="openai-compatible", api_prefix="/v1"),
        "claude-sonnet-4-20250514",
        context_window=65536,
    )
    monkeypatch.setattr(main, "route", fake_route)
    monkeypatch.setattr(main, "cloud_super_model_target", lambda _r: cloud_target)

    events = _collect_agent_events(main, {
        "prompt": "Write a Python regex to format +1 415 555 0134 and 415-555-0199 nicely.",
        "test_mode": True,
        "session_id": store.create_session(),
    })
    route_event = next(ev for ev in events if ev.get("type") == "routed")
    assert route_event["route"] == "cloud"
    assert route_event["route_source"] == "super_model_cloud"
    assert route_event["provider_label"] == "Anthropic"
    assert route_event["masked_entities_count"] == 2
    assert route_event["laya_flagged_private"] is False
    assert "standalone non-sensitive" in route_event["laya_reason"]


def test_unqualified_cloud_role_keeps_tool_turns_local(tmp_path, monkeypatch):
    """Audit fix: an unqualified cloud role receiving a needs_tools=True turn keeps
    tool execution on the qualified local model instead of raising EndpointConfigurationError."""
    from service import main
    from service.memory.store import SessionStore
    from service.router.router import RouteDecision

    store = SessionStore(tmp_path / "unqualified-cloud-role.db")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "client", object(), raising=False)
    monkeypatch.setattr(main, "cloud_super_model_enabled", lambda: False)
    monkeypatch.setattr(main, "_model_only_turn", lambda _get: False)

    routed = RouteDecision(
        role="coding", model="cloud-coder", needs_tools=True,
        source="rules", reason="coding with tools", route_source="rules",
        tool_subset=["read_file"],
    )

    async def fake_route(*_a, **_k):
        return routed

    cloud_target = Target(
        "coding",
        Endpoint("cloud", "https://api.openai.com", "keychain:cloud",
                 managed=False, provider="openai-compatible", api_prefix="/v1"),
        "gpt-4.1",
        context_window=65536,
        capabilities=(),
    )
    local_target = Target(
        "coding",
        Endpoint("local", "http://127.0.0.1:8000", "local_omlx", managed=True),
        "gemma-4-e4b",
        context_window=16384,
    )
    monkeypatch.setattr(main, "route", fake_route)
    monkeypatch.setattr(main, "role_target", lambda _r: cloud_target)
    monkeypatch.setattr(main, "local_role_target", lambda _r: local_target)
    monkeypatch.setattr(main, "models_config", lambda: {"inference": {"bindings": {"coding": {"endpoint": "cloud"}}}})

    async def fake_run_agent(_client, model, _messages, emit, _approver, **_kwargs):
        await emit({"type": "text", "text": f"Ran on {model}"})
        await emit({"type": "done"})
        return f"Ran on {model}"

    monkeypatch.setattr(main, "run_agent", fake_run_agent)

    events = _collect_agent_events(main, {
        "prompt": "Read the script and fix the bug",
        "test_mode": True,
        "session_id": store.create_session(),
    })
    route_event = next(ev for ev in events if ev.get("type") == "routed")
    assert route_event["route"] == "local"
    assert route_event["model"] == "gemma-4-e4b"
    assert "tool execution kept local" in route_event["reason"]


def test_preview_mask_and_retry_with_cloud_consent_enforcement(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from service import main
    from service.memory.store import SessionStore
    from service.router.router import RouteDecision

    cloud_mask.forget()
    monkeypatch.setattr(main, "cloud_provider_settings", lambda: {
        "enabled": True,
        "provider": "openrouter",
        "provider_label": "OpenRouter",
        "base_url": "https://openrouter.ai",
        "api_prefix": "/api/v1",
        "model_id": "anthropic/claude-sonnet-4",
        "context_window": 65536,
        "credential_name": "cloud",
        "roles": [],
        "super_model_enabled": True,
        "everything": False,
        "restart_required": False,
    })
    monkeypatch.setattr(super_model, "_predict_with_laya", lambda _p: (0.85, 0.01, 0.01))

    preview = asyncio.run(main.preview_cloud_mask({
        "prompt": "Explain this email from ada@example.com about my invoice.",
    }))
    assert preview["cloud_configured"] is True
    assert preview["provider_label"] == "OpenRouter"
    assert preview["masked_entities_count"] == 1
    assert "[EMAIL_1]" in preview["masked_prompt"]
    assert "ada@example.com" not in preview["masked_prompt"]
    assert preview["flagged_private"] is True

    # Retry with Cloud MUST fail closed if cloud_consent_confirmed is False.
    store = SessionStore(tmp_path / "retry-consent.db")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "client", object(), raising=False)
    monkeypatch.setattr(main, "cloud_super_model_enabled", lambda: True)
    monkeypatch.setattr(
        main,
        "local_role_target",
        lambda role: Target(role, Endpoint("local", "http://127.0.0.1:8000", "local_omlx", managed=True),
                            "gemma-4-e4b", context_window=16384),
    )
    cloud_target = Target(
        "general",
        Endpoint("cloud", "https://openrouter.ai", "keychain:cloud",
                 managed=False, provider="openrouter", api_prefix="/api/v1"),
        "anthropic/claude-sonnet-4",
        context_window=65536,
    )
    monkeypatch.setattr(main, "cloud_retry_target", lambda _r: cloud_target)

    async def fake_route(*_a, **_k):
        return RouteDecision(
            role="general", model="gemma-4-e4b", needs_tools=True,
            source="default", reason="default", route_source="default",
            tool_subset=["read_emails"],
        )

    monkeypatch.setattr(main, "route", fake_route)

    async def fake_run_agent(_client, model, _messages, emit, _approver, **_kwargs):
        await emit({"type": "text", "text": "local answer"})
        await emit({"type": "done"})
        return "local answer"

    monkeypatch.setattr(main, "run_agent", fake_run_agent)

    # Without explicit consent confirmation -> stays local!
    unconsented = _collect_agent_events(main, {
        "prompt": "Explain this email from ada@example.com",
        "force_cloud": True,
        "cloud_consent_confirmed": False,
        "test_mode": True,
        "session_id": store.create_session(),
    })
    unconsented_route = next(ev for ev in unconsented if ev.get("type") == "routed")
    assert unconsented_route["route"] == "local"

    # With explicit consent confirmation -> tool-free masked cloud retry!
    consented = _collect_agent_events(main, {
        "prompt": "Explain this email from ada@example.com",
        "force_cloud": True,
        "cloud_consent_confirmed": True,
        "test_mode": True,
        "session_id": store.create_session(),
    })
    consented_route = next(ev for ev in consented if ev.get("type") == "routed")
    assert consented_route["route"] == "cloud"
    assert consented_route["route_source"] == "cloud_retry"
    assert consented_route["needs_tools"] is False
    assert consented_route["masked_entities_count"] == 1
    assert consented_route["provider_label"] == "OpenRouter"
    assert consented_route["laya_reason"] == "user consented to cloud retry"

    # When no cloud provider is configured -> HTTP 400 cleanly.
    from service.config.endpoints import EndpointConfigurationError
    monkeypatch.setattr(
        main,
        "cloud_retry_target",
        lambda _r: (_ for _ in ()).throw(EndpointConfigurationError("No cloud provider is configured")),
    )
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(main.agent({
            "prompt": "Explain quantum computing",
            "force_cloud": True,
            "cloud_consent_confirmed": True,
            "test_mode": True,
        }))
    assert exc_info.value.status_code == 400


# ---------------------------------------------------------------------------
# 5. Onboarding, Settings, and Reply UI source-contract checks
# ---------------------------------------------------------------------------

def test_smart_hybrid_ui_and_provenance_wiring():
    models_view = (APP / "NotchSettings/NotchSettingsModels.swift").read_text()
    assert "SmartHybridModeCard(" in models_view

    first_run = (APP / "FirstRunSetupView.swift").read_text()
    assert "OnboardingSmartHybridCard(" in first_run

    setup_guide = (APP / "SetupGuideView.swift").read_text()
    assert "OnboardingSmartHybridCard(" in setup_guide

    smart_hybrid = (APP / "SmartHybridViews.swift").read_text()
    for token in (
        "100% Local (Default)",
        "Smart Hybrid (Recommended if you have an API key)",
        "LayaRouterDisplay",
        "TurnProvenancePill",
        "CloudRetryConsentCard",
        "Send to Cloud",
        "Keep Local",
    ):
        assert token in smart_hybrid, f"Missing UI token in SmartHybridViews.swift: {token}"

    overlay_view = (APP / "OverlayView.swift").read_text()
    assert "TurnProvenancePill(" in overlay_view
    assert "Retry with Cloud" in overlay_view
    assert "CloudRetryConsentCard(" in overlay_view

    chat_types = (APP / "Chat/ChatTypes.swift").read_text()
    assert "provenanceLabel" in chat_types
    assert "masked_entities_count" in chat_types
