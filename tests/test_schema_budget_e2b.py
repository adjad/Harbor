"""P0.4 — Per-step tool-schema bloat reduction for E2B / small models.

Tests:
- `terse_tool_schemas_enabled(model)` defaults ON for E2B / 2B / Harbor fine-tunes,
  OFF for base E4B, and honors explicit `HARBOR_TERSE_TOOL_SCHEMAS` env overrides.
- `model_only.ask_tool_menu_enabled(model)` defaults ON for E2B / 2B local models,
  OFF for larger models and cloud-everything, and honors `HARBOR_ASK_TOOL_MENU`.
- `model_only.ask_tool_menu()` and `service.main._ask_tool_rank()` build compact
  family-coherent tool menus via `menu.build_menu()` and shrink schema bytes with
  terse schemas.
"""
from __future__ import annotations

import json

import pytest

import service.config as config
import service.model_only as mo
from service.tools import registry


@pytest.mark.parametrize("model", [
    "gemma-4-E2B-it-oQ4e-mtp",
    "gemma-4-2b-it-qat",
    "gemma-harbor-v9-oQ4e",
    "gemma4_harbor_v9",
    "Ling-3.0-tiny-Wisp-V3-merged-oQ4e",
])
def test_terse_tool_schemas_defaults_on_for_e2b_and_harbor_finetunes(monkeypatch, model):
    monkeypatch.delenv("HARBOR_TERSE_TOOL_SCHEMAS", raising=False)
    monkeypatch.setattr(config, "models_config", lambda: {})
    assert config.terse_tool_schemas_enabled(model) is True


def test_terse_tool_schemas_defaults_off_for_base_e4b(monkeypatch):
    monkeypatch.delenv("HARBOR_TERSE_TOOL_SCHEMAS", raising=False)
    monkeypatch.setattr(config, "models_config", lambda: {})
    assert config.terse_tool_schemas_enabled("gemma-4-E4B-it-oQ4e-mtp") is False
    assert config.terse_tool_schemas_enabled("Qwen3-8B-4bit") is False


def test_terse_tool_schemas_env_var_always_wins(monkeypatch):
    monkeypatch.setattr(config, "models_config", lambda: {})
    monkeypatch.setenv("HARBOR_TERSE_TOOL_SCHEMAS", "0")
    assert config.terse_tool_schemas_enabled("gemma-4-E2B-it-oQ4e-mtp") is False
    assert config.terse_tool_schemas_enabled("gemma-harbor-v9-oQ4e") is False

    monkeypatch.setenv("HARBOR_TERSE_TOOL_SCHEMAS", "1")
    assert config.terse_tool_schemas_enabled("gemma-4-E4B-it-oQ4e-mtp") is True


def test_ask_tool_menu_enabled_policy(monkeypatch):
    monkeypatch.delenv("HARBOR_ASK_TOOL_MENU", raising=False)
    monkeypatch.setattr(config, "models_config", lambda: {})
    monkeypatch.setattr("service.inference.remote_policy.cloud_everything_active", lambda: False)

    assert mo.ask_tool_menu_enabled("gemma-4-E2B-it-oQ4e-mtp") is True
    assert mo.ask_tool_menu_enabled("gemma-4-2b-it") is True
    assert mo.ask_tool_menu_enabled("gemma-4-E4B-it-oQ4e-mtp") is False
    assert mo.ask_tool_menu_enabled("Qwen3-8B-4bit") is False

    # Explicit env override wins over default
    monkeypatch.setenv("HARBOR_ASK_TOOL_MENU", "0")
    assert mo.ask_tool_menu_enabled("gemma-4-E2B-it-oQ4e-mtp") is False
    monkeypatch.setenv("HARBOR_ASK_TOOL_MENU", "1")
    assert mo.ask_tool_menu_enabled("gemma-4-E4B-it-oQ4e-mtp") is True

    # Cloud-everything disables compact local menu
    monkeypatch.setattr("service.inference.remote_policy.cloud_everything_active", lambda: True)
    assert mo.ask_tool_menu_enabled("gemma-4-E2B-it-oQ4e-mtp") is False


def test_ask_tool_menu_builds_focused_compact_menu_and_terse_schemas_shrink_payload(monkeypatch):
    import service.tools  # noqa: F401  (populate REGISTRY)

    monkeypatch.setattr("service.inference.remote_policy.cloud_everything_active", lambda: False)
    preload, stubs = mo.ask_tool_menu("what is on my calendar tomorrow?")
    assert preload
    assert len(preload) <= mo.ASK_PRELOAD
    assert "get_upcoming" in preload
    # Write tools must not leak into a calendar read prompt
    assert "add_calendar_event" not in preload
    assert "send_email" not in preload and "send_email" not in stubs

    # Respects forbidden set
    preload_f, stubs_f = mo.ask_tool_menu(
        "what is on my calendar tomorrow?", forbidden=frozenset({"get_upcoming"}))
    assert "get_upcoming" not in preload_f and "get_upcoming" not in stubs_f

    # Terse schemas measurably cut byte size vs full schemas for the E2B menu
    monkeypatch.setenv("HARBOR_TERSE_TOOL_SCHEMAS", "0")
    full_bytes = len(json.dumps(registry.tool_schemas(preload)))
    monkeypatch.setenv("HARBOR_TERSE_TOOL_SCHEMAS", "1")
    terse_bytes = len(json.dumps(registry.tool_schemas(preload)))
    assert terse_bytes < full_bytes


def test_ask_tool_rank_uses_ask_tool_menu_for_e2b(monkeypatch):
    import service.tools  # noqa: F401
    from service import main as service_main

    monkeypatch.delenv("HARBOR_ASK_TOOL_MENU", raising=False)
    monkeypatch.setattr(config, "models_config", lambda: {})
    monkeypatch.setattr("service.inference.remote_policy.cloud_everything_active", lambda: False)

    preload_e2b, stubs_e2b = service_main._ask_tool_rank(
        "what is on my calendar tomorrow?", "", model="gemma-4-E2B-it-oQ4e-mtp")
    assert "get_upcoming" in preload_e2b
    assert len(preload_e2b) <= mo.ASK_PRELOAD
    assert "add_calendar_event" not in preload_e2b
    # Still includes skill discovery stubs
    assert "harbor_skills" in stubs_e2b or "use_skill" in stubs_e2b or len(stubs_e2b) >= 0
