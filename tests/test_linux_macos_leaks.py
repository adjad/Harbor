"""Regression tests for macOS leaks on Linux across backend routes, prompts, and helpers.

Every test exercises both Linux and macOS branches with synthetic stubs so macOS
behavior stays unchanged while Linux never invokes macOS binaries or surfaces
oMLX/notch/Apple-only wording.
"""
from __future__ import annotations

import asyncio
import json
import locale
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from service import hostplatform
from service.inference.inference_errors import ModelLoadError, ModelNotDownloadedError
from service.setup import catalog, guide
from service.setup.hardware import Hardware


@pytest.fixture
def as_linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)


@pytest.fixture
def as_macos(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)


def _request_with_headers(headers: dict[str, str]) -> Request:
    raw_headers = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": "POST", "path": "/", "headers": raw_headers})


def _check(status: dict, check_id: str) -> dict:
    return next(c for c in status["checks"] if c["id"] == check_id)


def _roles(model: str, endpoint: str = "local") -> dict[str, dict[str, str]]:
    return {r: {"model": model, "endpoint": endpoint} for r in guide.TEXT_ROLES}


# ---------------------------------------------------------------------------
# 1. POST /setup/start-engine & GET /setup/status (service/main.py, guide.py)
# ---------------------------------------------------------------------------

def test_setup_start_engine_on_linux_never_spawns_omlx_or_mentions_omlx(as_linux, monkeypatch):
    import service.main as main

    monkeypatch.delenv("HARBOR_ENGINE_OWNER", raising=False)
    monkeypatch.setattr(main, "is_bundled", lambda: False)
    monkeypatch.setattr(
        main, "_start_existing_omlx",
        lambda: (_ for _ in ()).throw(AssertionError("must not invoke _start_existing_omlx on Linux")),
    )

    calls = []

    async def ok_ensure():
        calls.append("ensure")

    async def ok_status():
        return {"ready": True, "linux_engine": {"running": True}}

    monkeypatch.setattr(main, "ensure_omlx", ok_ensure)
    monkeypatch.setattr(main, "setup_status", ok_status)

    # Both automatic=True and automatic=False route through ensure_omlx, never _start_existing_omlx.
    assert asyncio.run(main.setup_start_engine({"automatic": True})) == {
        "ready": True, "linux_engine": {"running": True},
    }
    assert asyncio.run(main.setup_start_engine({"automatic": False})) == {
        "ready": True, "linux_engine": {"running": True},
    }
    assert calls == ["ensure", "ensure"]


@pytest.mark.parametrize("managed,err,expected_fragment", [
    (True, ModelLoadError("oMLX leaked error"), "llama-server"),
    (True, ModelNotDownloadedError(), "Settings"),
    (False, ModelLoadError("Harbor's local AI engine (llama.cpp) isn't answering."), "llama.cpp"),
    (False, ModelLoadError("The local oMLX CLI is unavailable"), "llama-server"),
])
def test_setup_start_engine_errors_on_linux_are_linux_appropriate(
    as_linux, monkeypatch, managed, err, expected_fragment,
):
    import service.main as main

    if managed:
        monkeypatch.setenv("HARBOR_ENGINE_OWNER", "service")
    else:
        monkeypatch.delenv("HARBOR_ENGINE_OWNER", raising=False)

    async def fail():
        raise err

    monkeypatch.setattr(main, "ensure_omlx", fail)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.setup_start_engine({"automatic": True}))
    assert exc.value.status_code == 503
    detail = exc.value.detail
    assert "omlx" not in detail.lower()
    assert "Open the oMLX app" not in detail
    assert "/Applications/oMLX.app" not in detail
    assert expected_fragment in detail


def test_setup_start_engine_on_macos_stays_unchanged(as_macos, monkeypatch):
    import service.main as main

    monkeypatch.setattr(main, "is_bundled", lambda: False)
    called = []

    async def fake_start_existing():
        called.append("existing")
        raise ModelLoadError("The local oMLX CLI is unavailable")

    monkeypatch.setattr(main, "_start_existing_omlx", fake_start_existing)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.setup_start_engine({"automatic": True}))
    assert called == ["existing"]
    assert exc.value.status_code == 503
    assert exc.value.detail == "oMLX could not be started. Open the oMLX app, then try again."


def test_setup_status_on_linux_managed_reports_linux_engine_and_gguf_without_omlx(
    as_linux, monkeypatch, tmp_path,
):
    import service.main as main
    from service.engine.linux import api as linux_api, layout as linux_layout

    monkeypatch.setenv("HARBOR_ENGINE_OWNER", "service")
    monkeypatch.setattr(main, "_omlx_installed", lambda: pytest.fail("must not check /Applications/oMLX.app"))
    monkeypatch.setattr(main, "_omlx_model_dir", lambda: pytest.fail("must not read oMLX model dir"))
    monkeypatch.setattr(main, "_omlx_admin_url", lambda: pytest.fail("must not build oMLX admin URL"))
    monkeypatch.setattr(main, "current_hardware", lambda: Hardware("AMD Ryzen 7", 16))
    monkeypatch.setattr(main, "_setup_roles", lambda: _roles("gemma-4-E2B-it-qat-q4_0"))
    monkeypatch.setattr("service.config.setup_configuration_token", lambda: "tok-linux")
    monkeypatch.setattr("service.config.tool_capable_models", lambda: ["gemma-4-E2B-it-qat-q4_0"])

    async def no_externals():
        return []

    monkeypatch.setattr(main, "detect_external_engines", no_externals)
    monkeypatch.setattr(linux_layout, "models_dir", lambda: tmp_path / "models")
    monkeypatch.setattr(linux_api, "view", lambda: {
        "local": True,
        "no_local_reason": "",
        "recommended": {"model": "gemma-4-E4B-it-qat-q4_0", "why": "Fits comfortably."},
        "models": [
            {"id": "gemma-4-E2B-it-qat-q4_0", "label": "Gemma 4 E2B", "size_gb": 4.3,
             "installed": True, "in_use": True, "fits": True, "recommended": False, "reads_pictures": True},
            {"id": "gemma-4-E4B-it-qat-q4_0", "label": "Gemma 4 E4B", "size_gb": 6.1,
             "installed": False, "in_use": False, "fits": True, "recommended": True, "reads_pictures": True},
        ],
        "device": {"state": "ok", "name": "Radeon 780M", "kind": "gpu", "tokens_per_second": 28.0,
                   "detail": "", "recommend": "local", "why": ""},
        "loaded": True,
        "search_model": {"installed": True, "size_gb": 0.6},
    })

    status = asyncio.run(main.setup_status())
    dumped = json.dumps(status)
    assert "omlx" not in dumped.lower()
    assert "/Applications/oMLX.app" not in dumped
    assert "Gemma-Wisp" not in dumped
    assert "Gemma-Harbor-v9" not in dumped
    assert "mlx-community" not in dumped
    assert "No model fits this Mac" not in dumped
    assert status["ready"] is True
    assert status["linux_engine"]["managed"] is True
    assert status["linux_engine"]["loaded"] is True
    assert status["linux_engine"]["model_dir"] == str(tmp_path / "models")
    assert status["models"]["recommended"] == "gemma-4-E4B-it-qat-q4_0"
    assert status["models"]["use"] == "gemma-4-E2B-it-qat-q4_0"
    assert status["engines"][0]["id"] == "llama-server"
    assert _check(status, "engine")["state"] == "ok"
    assert _check(status, "model")["state"] == "ok"
    assert _check(status, "search")["state"] == "ok"
    assert status["configuration_token"] == "tok-linux"


def test_setup_status_on_linux_launcher_mode_and_unfit_managed_mode(as_linux, monkeypatch):
    import service.main as main
    from service.engine.linux import api as linux_api

    monkeypatch.delenv("HARBOR_ENGINE_OWNER", raising=False)
    monkeypatch.setattr(main, "_omlx_installed", lambda: pytest.fail("must not check /Applications/oMLX.app"))
    monkeypatch.setattr(main, "_omlx_model_dir", lambda: pytest.fail("must not read oMLX model dir"))
    monkeypatch.setattr(main, "_omlx_admin_url", lambda: pytest.fail("must not build oMLX admin URL"))
    monkeypatch.setattr(main, "current_hardware", lambda: Hardware("Intel Core i5", 16))
    monkeypatch.setattr(main, "_setup_roles", lambda: _roles(hostplatform.LINUX_GENERAL_MODEL))
    monkeypatch.setattr("service.config.setup_configuration_token", lambda: "tok-launcher")
    monkeypatch.setattr("service.config.tool_capable_models", lambda: [hostplatform.LINUX_GENERAL_MODEL])

    class FakeClient:
        managed = True

        async def models(self):
            return [hostplatform.LINUX_GENERAL_MODEL]

    async def no_externals():
        return []

    monkeypatch.setattr(main, "client", FakeClient(), raising=False)
    monkeypatch.setattr(main, "detect_external_engines", no_externals)
    monkeypatch.setattr(main, "_should_probe_local_models", lambda _c: True)

    status = asyncio.run(main.setup_status())
    dumped = json.dumps(status)
    assert "omlx" not in dumped.lower()
    assert "Gemma-Wisp" not in dumped
    assert "Gemma-Harbor-v9" not in dumped
    assert status["ready"] is True
    assert status["linux_engine"]["managed"] is False
    assert status["linux_engine"]["running"] is True
    assert status["models"]["use"] == hostplatform.LINUX_GENERAL_MODEL

    # Service-managed mode when nothing local fits this computer.
    monkeypatch.setenv("HARBOR_ENGINE_OWNER", "service")
    monkeypatch.setattr(linux_api, "view", lambda: {
        "local": False,
        "no_local_reason": "This computer has 4.0 GB of memory. Connect a cloud provider in Settings instead.",
        "recommended": None,
        "models": [],
        "device": {"state": "untested", "name": "Processor", "kind": "cpu", "tokens_per_second": None,
                   "detail": "", "recommend": "cloud", "why": ""},
        "loaded": False,
        "search_model": {"installed": False, "size_gb": 0.6},
    })
    unfit = asyncio.run(main.setup_status())
    unfit_dump = json.dumps(unfit)
    assert "omlx" not in unfit_dump.lower()
    assert "No model fits this Mac" not in unfit_dump
    assert unfit["ready"] is False
    assert unfit["models"]["fits"] is False
    assert _check(unfit, "model")["title"] == "No model fits this computer"


@pytest.mark.parametrize("ram,running,installed", [
    (4, True, []),
    (0, True, []),
    (16, False, []),
    (8, True, []),
])
def test_guide_build_status_on_linux_has_zero_omlx_or_mac_leaks(as_linux, monkeypatch, ram, running, installed):
    monkeypatch.delenv("HARBOR_ENGINE_OWNER", raising=False)
    status = guide.build_status(
        hardware=Hardware("Intel Core i5", ram),
        omlx=guide.OmlxState(False, running, None, ""),
        installed=installed,
        models_source="live" if running else "saved",
        roles=_roles(hostplatform.LINUX_GENERAL_MODEL),
        externals=[],
        tool_capable=[],
    )
    dumped = json.dumps(status)
    assert "omlx" not in dumped.lower()
    assert "/Applications/oMLX.app" not in dumped
    assert "Gemma-Wisp" not in dumped
    assert "Gemma-Harbor-v9" not in dumped
    assert "mlx-community" not in dumped
    assert "No model fits this Mac" not in dumped
    assert "this Mac" not in dumped
    assert status["models"]["recommended"] in ("gemma-4-E2B-it-qat-q4_0", "gemma-4-E4B-it-qat-q4_0")
    if ram in (0, 4):
        assert status["models"]["fits"] is False
        assert _check(status, "model")["title"] == "No model fits this computer"


def test_guide_build_status_on_macos_stays_unchanged(as_macos, monkeypatch):
    monkeypatch.setattr(guide, "host_macos_major", lambda: 26)
    low = guide.build_status(
        hardware=Hardware("Apple M1", 4),
        omlx=guide.OmlxState(True, True, "/models"),
        installed=[],
        models_source="live",
        roles=_roles(catalog.GEMMA_E4B_HARBOR.id),
        externals=[],
        tool_capable=[],
    )
    assert "omlx" in low
    assert _check(low, "model")["title"] == "No model fits this Mac"
    big = guide.build_status(
        hardware=Hardware("Apple M4", 24),
        omlx=guide.OmlxState(True, True, "/models"),
        installed=[],
        models_source="live",
        roles=_roles(catalog.GEMMA_E4B_HARBOR.id),
        externals=[],
        tool_capable=[],
    )
    assert big["models"]["recommended"] == catalog.GEMMA_E4B_HARBOR.id


# ---------------------------------------------------------------------------
# 2. service/power_api.py & service/memory_saver_api.py
# ---------------------------------------------------------------------------

def test_power_and_memory_saver_origin_error_never_says_notch_on_linux(as_linux, monkeypatch):
    from service import memory_saver_api, power_api

    req = _request_with_headers({"origin": "https://example.invalid", "content-type": "application/json"})
    for dep in (power_api._native_only, memory_saver_api.native_only):
        with pytest.raises(HTTPException) as exc:
            dep(req)
        assert exc.value.status_code == 403
        assert "notch" not in exc.value.detail.lower()

    # Also verify hostplatform.say() is consulted.
    monkeypatch.setattr(hostplatform, "say", lambda text: text.replace("Harbor's notch", "Harbor's window"))
    for dep in (power_api._native_only, memory_saver_api.native_only):
        with pytest.raises(HTTPException) as exc:
            dep(req)
        assert exc.value.detail == "Change this from Harbor's window."


def test_power_and_memory_saver_origin_error_unchanged_on_macos(as_macos):
    from service import memory_saver_api, power_api

    req = _request_with_headers({"origin": "https://example.invalid", "content-type": "application/json"})
    for dep in (power_api._native_only, memory_saver_api.native_only):
        with pytest.raises(HTTPException) as exc:
            dep(req)
        assert exc.value.status_code == 403
        assert exc.value.detail == "Change this from Harbor's notch."


# ---------------------------------------------------------------------------
# 3. service/agent/loop.py (SYSTEM prompt leaks & _ask_window_setting)
# ---------------------------------------------------------------------------

def test_agent_system_prompt_adapts_macos_terms_on_linux_and_keeps_macos(monkeypatch):
    import service.tools  # noqa: F401
    from service.agent import loop
    from service.tools.registry import REGISTRY

    all_tools = set(REGISTRY)

    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    linux_prompt = loop.build_system(all_tools)
    linux_delta = loop.system_rules_delta(set(), all_tools)
    for text in (linux_prompt, linux_delta):
        assert "Mail/Messages" not in text
        assert "pbpaste" not in text and "pbcopy" not in text
        assert "pmset" not in text
        assert "'open Safari'" not in text
        assert "wl-copy/xclip" in text
        assert "systemctl/loginctl" in text
        assert "your mail/messages app" in text

    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)
    mac_prompt = loop.build_system(all_tools)
    assert "Mail/Messages" in mac_prompt
    assert "pbpaste/pbcopy" in mac_prompt
    assert "run_shell/pmset" in mac_prompt
    assert "'open Safari'" in mac_prompt


def test_ask_window_setting_handles_linux_cloud_managed_and_launcher(monkeypatch):
    from service.agent import loop

    cloud_client = SimpleNamespace(target=SimpleNamespace(profile="remote-only"))
    local_client = SimpleNamespace(target=SimpleNamespace(profile="local"))

    # Linux + cloud model -> cloud settings guidance
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.delenv("HARBOR_ENGINE_OWNER", raising=False)
    assert loop._ask_window_setting(cloud_client) == "Harbor's cloud model settings (Context window)"
    # Linux + launcher-managed -> pinned ("")
    assert loop._ask_window_setting(local_client) == ""
    # Linux + service-managed -> Settings › Models (no oMLX)
    monkeypatch.setenv("HARBOR_ENGINE_OWNER", "service")
    setting = loop._ask_window_setting(local_client)
    assert "Settings › Models" in setting and "omlx" not in setting.lower()
    # Linux + service-managed + cloud -> still cloud settings
    assert loop._ask_window_setting(cloud_client) == "Harbor's cloud model settings (Context window)"

    # macOS unchanged
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert loop._ask_window_setting(local_client) == "oMLX's model settings"
    assert loop._ask_window_setting(cloud_client) == "Harbor's cloud model settings (Context window)"


# ---------------------------------------------------------------------------
# 4. _uses_24_hour() in service/assistant/brief.py
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("t_fmt,want", [
    ("%H:%M:%S", True),
    ("%k:%M:%S", True),
    ("%T", True),
    ("%R", True),
    ("%I:%M:%S %p", False),
    ("%l:%M %p", False),
    ("%r", False),
    ("", False),
])
def test_brief_uses_24_hour_reads_locale_on_linux_not_macos_plist(as_linux, monkeypatch, t_fmt, want):
    from service.assistant import brief

    monkeypatch.setattr(brief, "_clock_pref", (0.0, False))
    monkeypatch.setattr(locale, "nl_langinfo", lambda item: t_fmt)
    monkeypatch.setattr(locale, "T_FMT", 12345, raising=False)
    monkeypatch.setattr(
        plistlib, "load",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("must not read macOS plist on Linux")),
    )
    assert brief._uses_24_hour() is want


def test_brief_uses_24_hour_falls_back_safely_on_linux_errors(as_linux, monkeypatch):
    from service.assistant import brief

    monkeypatch.setattr(brief, "_clock_pref", (0.0, False))
    monkeypatch.setattr(locale, "nl_langinfo", lambda _item: (_ for _ in ()).throw(OSError("no locale")))
    assert brief._uses_24_hour() is False


def test_brief_uses_24_hour_reads_global_preferences_on_macos(as_macos, monkeypatch, tmp_path):
    from service.assistant import brief

    prefs_path = tmp_path / "Library" / "Preferences" / ".GlobalPreferences.plist"
    prefs_path.parent.mkdir(parents=True)
    prefs_path.write_bytes(plistlib.dumps({"AppleICUForce24HourTime": True}))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(brief, "_clock_pref", (0.0, False))
    assert brief._uses_24_hour() is True

    prefs_path.write_bytes(plistlib.dumps({"AppleICUForce12HourTime": True, "AppleLocale": "de_DE"}))
    monkeypatch.setattr(brief, "_clock_pref", (0.0, False))
    assert brief._uses_24_hour() is False


# ---------------------------------------------------------------------------
# 5. Guard macOS-only commands & paths on Linux
# ---------------------------------------------------------------------------

def test_throughput_never_calls_sysctl_on_linux(monkeypatch):
    from service.inference import throughput as tp

    tp._reset_for_tests()
    monkeypatch.delenv("HARBOR_PERF_CLASS", raising=False)
    monkeypatch.delenv("HARBOR_ENGINE_OWNER", raising=False)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail(f"unexpected subprocess: {a}"))

    assert tp._brand() == ""
    assert tp.perf_class() == tp._LINUX_UNMEASURED

    # Service-managed Linux engine uses its own speed measurement, still no sysctl.
    monkeypatch.setenv("HARBOR_ENGINE_OWNER", "service")
    from service.engine.linux import runtime as linux_runtime
    fake_speed = SimpleNamespace(read_tps=500.0, write_tps=45.0)
    monkeypatch.setattr(linux_runtime, "current", lambda: SimpleNamespace(speed=lambda: fake_speed))
    pc = tp.perf_class()
    assert pc.name == "linux" and pc.prefill_tps == 500.0 and pc.decode_tps == 45.0

    # macOS still uses sysctl brand string.
    tp._reset_for_tests()
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    seen = []
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: (seen.append(cmd), SimpleNamespace(stdout="Apple M4 Pro\n"))[1],
    )
    assert tp.perf_class().name == "m4_pro"
    assert seen == [["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"]]
    tp._reset_for_tests()


def test_use_log_skips_tmutil_on_linux_and_keeps_it_on_macos(monkeypatch, tmp_path):
    from service.inference import use_log

    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail(f"unexpected subprocess: {a}"))
    use_log._exclude_from_backup(tmp_path)

    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.append(cmd))
    use_log._exclude_from_backup(tmp_path)
    assert seen == [["/usr/bin/tmutil", "addexclusion", str(tmp_path)]]


def test_followups_mail_app_started_skips_pgrep_on_linux(monkeypatch):
    from service.proactive import followups

    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail(f"unexpected subprocess: {a}"))
    assert followups.mail_app_started() is None

    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    seen = []
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: (seen.append(cmd), SimpleNamespace(returncode=1, stdout=""))[1],
    )
    assert followups.mail_app_started() is None
    assert seen == [["/usr/bin/pgrep", "-x", "-U", str(os.getuid()), "Mail"]]


def test_accuracy_check_does_not_probe_macos_mail_or_messages_on_linux(monkeypatch, tmp_path):
    from service.proactive import accuracy_check as ac

    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    # Even if ~/Library/Mail exists and os.listdir would fail, Linux never probes it.
    mail_root = tmp_path / "Library" / "Mail"
    mail_root.mkdir(parents=True)

    monkeypatch.setattr(sys, "platform", "linux")
    paths = ac.Paths.default()
    assert paths.brief_dir == tmp_path / "moe" / "proactive"
    assert paths.out_dir == tmp_path / "moe" / "diagnostics"
    assert paths.mail_index is None
    assert paths.chat_db is None
    monkeypatch.setattr(os, "listdir", lambda p: (_ for _ in ()).throw(PermissionError("denied")))
    assert ac.access_problems(paths) == []

    # macOS still resolves ~/Library/Mail and ~/Library/Messages/chat.db and checks access.
    monkeypatch.setattr(sys, "platform", "darwin")
    mac_paths = ac.Paths.default()
    assert mac_paths.chat_db == tmp_path / "Library" / "Messages" / "chat.db"
    assert ac.access_problems(mac_paths) == ["Mail", "Messages"]
