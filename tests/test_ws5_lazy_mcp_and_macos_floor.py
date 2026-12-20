"""WS-5 unit tests: lazy-start workspace-mcp + idle shutdown, macOS floor
compatibility reporting (Option A), GET /models isolation, and uv pin sync.

Synthetic/isolated temp homes only — never touches ~/.moe or real processes.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import types
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1. Lazy-start workspace-mcp + idle shutdown + use_log decoupling
# ---------------------------------------------------------------------------


def test_workspace_mcp_is_not_spawned_at_boot_when_unlinked(tmp_path, monkeypatch):
    """Unlinked installs must not spawn workspace-mcp at backend boot."""
    from service import mcp as mcp_mod
    from service import google_workspace

    cfg = tmp_path / "mcp.json"
    cfg.write_text(json.dumps({
        "servers": {
            "google_workspace": {
                "command": "sh",
                "args": ["-c", "exit 0"],
                "enabled": True,
            }
        }
    }))
    cfg.chmod(0o600)
    monkeypatch.setattr(mcp_mod, "CONFIG_PATH", cfg)
    monkeypatch.setattr(mcp_mod, "TOOL_CACHE_DIR", tmp_path / "mcp-cache")
    monkeypatch.setattr(google_workspace, "enabled_accounts", lambda: [])

    spawned = []

    async def fake_start(self):
        spawned.append(self.name)
        return True

    monkeypatch.setattr(mcp_mod.MCPServer, "start", fake_start)

    mgr = mcp_mod.MCPManager(idle_timeout_s=0.2)
    try:
        status = asyncio.run(mgr.start())
        assert spawned == [], "workspace-mcp must not spawn eagerly at boot"
        entry = next(s for s in status["servers"] if s["name"] == "google_workspace")
        assert entry["running"] is False
        assert entry["lazy"] is True
        assert entry["tools"] == []
        # Must never create ~/.moe/google_workspace when unlinked (use_log latch invariant).
        assert not (tmp_path / "google_workspace").exists()
    finally:
        asyncio.run(mgr.stop())


def test_workspace_mcp_starts_on_demand_from_cache_and_stops_on_idle(tmp_path, monkeypatch):
    """Linked installs register cached tools at boot with zero subprocesses,
    spawn workspace-mcp on first tool call, and stop it cleanly after idle timeout."""
    from service import mcp as mcp_mod
    from service import google_workspace
    from service.tools.registry import REGISTRY

    cfg = tmp_path / "mcp.json"
    cfg.write_text(json.dumps({
        "servers": {
            "google_workspace": {
                "command": "sh",
                "args": ["-c", "echo should-not-run"],
                "enabled": True,
                "trusted_read_only": ["search_drive_files"],
            }
        }
    }))
    cfg.chmod(0o600)

    cache_dir = tmp_path / "mcp-cache"
    cache_dir.mkdir(mode=0o700)
    cached_tools = [{
        "name": "search_drive_files",
        "description": "Search Google Drive files",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "user_google_email": {"type": "string"},
            },
        },
    }]
    (cache_dir / "google_workspace.json").write_text(json.dumps(cached_tools))

    monkeypatch.setattr(mcp_mod, "CONFIG_PATH", cfg)
    monkeypatch.setattr(mcp_mod, "TOOL_CACHE_DIR", cache_dir)
    monkeypatch.setattr(google_workspace, "enabled_accounts", lambda: ["alice@example.com"])

    events: list[str] = []

    class FakeProc:
        returncode = None

        def terminate(self):
            self.returncode = 0

        async def wait(self):
            return 0

    async def fake_start(self):
        events.append("start")
        self.proc = FakeProc()
        self.tools = list(cached_tools)
        self.touch()
        return True

    async def fake_stop(self):
        if self.proc is not None:
            events.append("stop")
            self.proc = None

    async def fake_call_tool(self, tool_name, args):
        events.append(f"call:{tool_name}:{args.get('user_google_email')}")
        self.touch()
        return "drive-result-ok"

    monkeypatch.setattr(mcp_mod.MCPServer, "start", fake_start)
    monkeypatch.setattr(mcp_mod.MCPServer, "stop", fake_stop)
    monkeypatch.setattr(mcp_mod.MCPServer, "call_tool", fake_call_tool)

    async def run():
        mgr = mcp_mod.MCPManager(idle_timeout_s=600.0)
        try:
            await mgr.start()
            assert events == [], "boot must not spawn workspace-mcp even when linked"
            local_name = "mcp_google_workspace_search_drive_files"
            assert local_name in REGISTRY, "cached workspace tools must be discoverable before spawn"
            assert mgr.servers["google_workspace"].running is False

            # First tool call wakes workspace-mcp on demand.
            result = await REGISTRY[local_name].func(query="budget")
            assert "drive-result-ok" in str(result)
            assert events == ["start", "call:search_drive_files:alice@example.com"]
            assert mgr.servers["google_workspace"].running is True

            # Before idle timeout, reap_idle leaves it running.
            server = mgr.servers["google_workspace"]
            stopped_early = await mgr.reap_idle(now=server.last_used_at + 100.0)
            assert stopped_early == []
            assert server.running is True

            # After 10 minutes idle, reap_idle cleanly stops the subprocess while
            # keeping the tool registered for transparent re-wake.
            stopped = await mgr.reap_idle(now=server.last_used_at + 601.0)
            assert stopped == ["google_workspace"]
            assert server.running is False
            assert local_name in REGISTRY
            assert events == ["start", "call:search_drive_files:alice@example.com", "stop"]

            # Next tool call transparently wakes it again.
            result2 = await REGISTRY[local_name].func(query="roadmap")
            assert "drive-result-ok" in str(result2)
            assert events[-2:] == ["start", "call:search_drive_files:alice@example.com"]
        finally:
            await mgr.stop()

    asyncio.run(run())


def test_use_log_google_latch_is_decoupled_from_mcp_running_state(tmp_path, monkeypatch):
    """Google Limited Use latch detection must depend on account/data markers,
    never on whether workspace-mcp is currently running."""
    from service import gmail_source, google_calendar_source, google_tasks_source, google_workspace
    from service.inference import use_log

    moe = tmp_path / "moe"
    moe.mkdir(mode=0o700)
    monkeypatch.setattr(gmail_source, "CONFIG_PATH", moe / "gmail.json")
    monkeypatch.setattr(google_workspace, "CONFIG_PATH", moe / "mcp.json")
    monkeypatch.setattr(google_workspace, "CREDENTIALS_DIR", moe / "google_workspace" / "credentials")
    monkeypatch.setattr(google_tasks_source, "CACHE_PATH", moe / "google_tasks" / "cache.json")
    monkeypatch.setattr(use_log, "_gmail_rows_cached", lambda: False)
    monkeypatch.setattr(google_tasks_source, "has_stored_rows", lambda: False)
    monkeypatch.setattr(google_calendar_source, "has_stored_rows", lambda: False)

    # Tool cache outside ~/.moe/google_workspace must NOT trigger Google presence.
    cache_dir = moe / "mcp-cache"
    cache_dir.mkdir(mode=0o700)
    (cache_dir / "google_workspace.json").write_text("[]")
    assert use_log._google_present() is False

    # Presence of gmail.json DOES trigger Google presence even with zero MCP subprocesses.
    (moe / "gmail.json").write_text('{"accounts": {}}')
    assert use_log._google_present() is True


# ---------------------------------------------------------------------------
# 2. macOS 26.2+ vs 14.0 floor (Option A) + GET /models isolation
# ---------------------------------------------------------------------------


def test_simulated_macos_15_6_reports_bundled_engine_unsupported(tmp_path, monkeypatch):
    """Simulated host_macos=15.6 with a 26.2+ engine cleanly reports
    host_macos, engine_minimum_macos, and bundled_engine_supported=False."""
    from service.engine import mode
    from service.setup import guide
    from service.setup.hardware import Hardware

    (tmp_path / "py" / "bin").mkdir(parents=True)
    (tmp_path / "py" / "bin" / "python3").write_text("placeholder")
    (tmp_path / "ENGINE.json").write_text(json.dumps({"minimum_macos": "26.2"}))

    monkeypatch.setattr(mode, "engine_code_root", lambda: tmp_path)
    monkeypatch.setenv("HARBOR_SIMULATED_MACOS_VERSION", "15.6")
    monkeypatch.setattr(guide, "main_engine_profile", lambda: guide.OMLX)
    monkeypatch.setattr(guide.platform, "machine", lambda: "arm64")

    status = guide.build_status(
        hardware=Hardware("Apple M3", 16),
        omlx=guide.OmlxState(installed=False, running=False),
        installed=[],
        models_source="saved",
        roles={r: {"model": "Gemma-Wisp", "endpoint": "local"} for r in guide.TEXT_ROLES},
        externals=[],
        tool_capable=[],
    )

    assert status["host_macos"] == "15.6"
    assert status["engine_minimum_macos"] == "26.2"
    assert status["bundled_engine_supported"] is False
    assert status["bundled_engine"]["available"] is False
    assert status["bundled_engine"]["minimum_macos"] == "26.2"
    engine_check = next(c for c in status["checks"] if c["id"] == "engine")
    assert engine_check["action"] == "unsupported_macos"
    assert "Ollama" in engine_check["detail"]


def test_get_models_does_not_probe_port_8000_in_unconfigured_external_fallback(monkeypatch):
    """GET /models must NOT probe an unrelated user server on :8000 when Harbor
    fell back to external mode without an explicit external-omlx choice or oMLX.app."""
    from service import main
    from service.engine import mode
    from service.inference.omlx_client import OMLXClient

    probed = []
    real_client = object.__new__(OMLXClient)
    real_client.base_url = "http://127.0.0.1:8000"
    real_client.managed = True

    async def fail_if_called():
        probed.append(True)
        return ["unrelated-user-model"]

    real_client.models = fail_if_called

    monkeypatch.setattr(main, "client", real_client, raising=False)
    monkeypatch.setattr(main, "remote_only_profile", lambda: None)
    monkeypatch.setattr(main, "models_config", lambda: {"roles": {"fast": {}, "general": {}}})
    monkeypatch.setattr(main, "role_target", lambda role: types.SimpleNamespace(model=f"saved-{role}"))
    monkeypatch.setattr(mode, "is_unconfigured_external_fallback", lambda: True)

    out = asyncio.run(main.models())
    assert probed == [], "GET /models must not probe unrelated :8000 server"
    assert out == {
        "installed": [],
        "roles": {"fast": "saved-fast", "general": "saved-general"},
        "available": False,
    }

    # Once external-omlx is explicitly configured (or oMLX.app installed), probing is allowed.
    monkeypatch.setattr(mode, "is_unconfigured_external_fallback", lambda: False)
    monkeypatch.setattr(main, "save_installed_models", lambda _: None)
    out2 = asyncio.run(main.models())
    assert probed == [True]
    assert out2["available"] is True
    assert out2["installed"] == ["unrelated-user-model"]


# ---------------------------------------------------------------------------
# 3. Single source of truth for uv toolchain version
# ---------------------------------------------------------------------------


def test_uv_toolchain_and_bundled_uv_tool_share_single_version():
    """build-support/toolchain.json and build-support/uv_tool.py must stay synced."""
    sys.path.insert(0, str(ROOT / "build-support"))
    import uv_tool

    toolchain = json.loads((ROOT / "build-support" / "toolchain.json").read_text(encoding="utf-8"))
    assert toolchain["uv"] == uv_tool.UV_VERSION == "0.12.23"
    assert toolchain["uv_archive_sha256"] == uv_tool.UV_SHA256
    assert toolchain["uv_archive_url"] == uv_tool.UV_URL
    assert toolchain["uv_archive_size"] == uv_tool.UV_SIZE
    assert toolchain["minimum_macos"] == "14.0"
