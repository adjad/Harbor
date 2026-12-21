"""Workstream 2 (P1): First-Class Google Desktop PKCE OAuth & WhatsApp 3-State Safe Tier.

Isolated tests (scratch HARBOR_HOME, no Keychain, no real network, no WhatsApp):
1. Built-in Desktop Google OAuth (PKCE S256, zero client_secret required) via
   HARBOR_GOOGLE_OAUTH_CLIENT_ID / google_oauth_client.json, RFC 8252 loopback
   redirect http://127.0.0.1:<port>/callback, token exchange & refresh omitting
   empty client_secret.
2. Incremental OAuth scopes: minimal read-only Gmail/Calendar first with
   include_granted_scopes=true, upgrading on demand to Drive/Workspace, Tasks,
   or Send.
3. Dual-copy persistent Google Limited Use latch in service/inference/use_log.py
   (google.json + .google-linked-once) triggered identically on built-in PKCE
   client-ID-only sign-ins.
4. WhatsApp 3-state capability model (off | read_only | read_and_send) across
   service/build_features.py, WhatsAppAdapter, and /platforms/whatsapp/mode.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.platform_test_home import require_isolated_harbor_home

require_isolated_harbor_home()

from service import build_features
from service import gmail_source as G
from service import google_workspace as W
from service.inference import use_log
from service.paths import MOE_DIR
from service.platforms import api as platforms_api
from service.platforms import registry, selection, store
from service.platforms import whatsapp as WA

ROOT = Path(__file__).resolve().parents[1]
FAKE_PKCE_ID = "fake-desktop-pkce.apps.googleusercontent.com"
ROBIN = "15550100001@s.whatsapp.net"
CHANNELS = [{"id": ROBIN, "label": "Robin Example", "kind": "dm"}]


def _reset_use_log():
    import threading
    for t in threading.enumerate():
        if t.name == "use-log-latch" and t.is_alive():
            t.join(timeout=3.0)
    use_log.close()
    use_log._latched = False
    use_log._latched_at = None
    use_log._latch_saved = True
    use_log._loaded = False
    use_log._scrubbed = None
    use_log._scrub_tried = False
    use_log._scrub_done = False
    use_log._checked = {}
    use_log._dir_ready = None
    use_log._closed = False
    shutil.rmtree(use_log.log_dir(), ignore_errors=True)
    use_log._anchor_path().unlink(missing_ok=True)
    shutil.rmtree(MOE_DIR / "use-log", ignore_errors=True)
    (MOE_DIR / use_log.ANCHOR_FILE).unlink(missing_ok=True)


@pytest.fixture
def isolated_google(tmp_path, monkeypatch):
    cfg_path = tmp_path / "gmail.json"
    builtin_path = tmp_path / "google_oauth_client.json"
    ws_cfg = tmp_path / "mcp.json"
    ws_creds = tmp_path / "google_workspace" / "credentials"
    monkeypatch.setattr(G, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(G, "BUILTIN_CLIENT_PATH", builtin_path)
    monkeypatch.setattr(W, "CONFIG_PATH", ws_cfg)
    monkeypatch.setattr(W, "CREDENTIALS_DIR", ws_creds)
    monkeypatch.setattr(W, "saved_credentials", lambda: ("", ""))
    monkeypatch.setattr(G, "_pending_flow", None)
    monkeypatch.setattr(G, "_flow_generation", 0)
    monkeypatch.setattr(G, "_authorization", {"state": "idle", "generation": 0, "error": ""})
    monkeypatch.setattr(G, "_access", {})
    monkeypatch.setattr(G, "_epochs", {})
    monkeypatch.setattr(G, "_last", {})
    monkeypatch.setattr(G, "_errors", {})
    monkeypatch.setattr(G, "_meta", {})
    monkeypatch.setattr(G, "_raw", {})
    monkeypatch.delenv(G.BUILTIN_CLIENT_ID_ENV, raising=False)
    return tmp_path, cfg_path, builtin_path


# --- 1. Built-in PKCE S256 OAuth (zero client_secret required) -----------------

def test_builtin_pkce_client_id_only_via_json_and_env(isolated_google, monkeypatch):
    _, _, builtin_path = isolated_google
    # Neither file nor env -> none.
    assert G.builtin_client() == ("", "")
    assert G.resolve_client() == ("", "", "none")

    # Source checkout env var HARBOR_GOOGLE_OAUTH_CLIENT_ID works with zero secret.
    monkeypatch.setenv(G.BUILTIN_CLIENT_ID_ENV, FAKE_PKCE_ID)
    assert G.builtin_client() == (FAKE_PKCE_ID, "")
    assert G.resolve_client() == (FAKE_PKCE_ID, "", "builtin")
    status = G.status()
    assert status["client_source"] == "builtin"
    assert status["builtin_client"] is True
    assert status["pkce_only"] is True
    assert status["client_id"] == ""          # built-in client ID never leaks as user's
    assert FAKE_PKCE_ID not in json.dumps(status)

    # Bundled google_oauth_client.json without client_secret works identically.
    monkeypatch.delenv(G.BUILTIN_CLIENT_ID_ENV, raising=False)
    builtin_path.write_text(json.dumps({"client_id": FAKE_PKCE_ID}), encoding="utf-8")
    assert G.builtin_client() == (FAKE_PKCE_ID, "")
    assert G.resolve_client() == (FAKE_PKCE_ID, "", "builtin")

    # BYO user client still takes precedence over built-in PKCE client.
    assert G.resolve_client(client_id="user-own.apps.googleusercontent.com",
                            client_secret="") == ("user-own.apps.googleusercontent.com", "", "user")


def test_pkce_s256_rfc8252_callback_and_token_exchange_omit_empty_secret(isolated_google, monkeypatch):
    _, _, builtin_path = isolated_google
    builtin_path.write_text(json.dumps({"client_id": FAKE_PKCE_ID}), encoding="utf-8")

    # Capture loopback handler and test real RFC 8252 /callback URL + S256 PKCE + no client_secret.
    handler_box = {}
    server = MagicMock()
    server.sockets = [MagicMock(getsockname=lambda: ("127.0.0.1", 54321))]

    async def fake_start_server(cb, host, port):
        assert host == "127.0.0.1" and port == 0
        handler_box["cb"] = cb
        return server

    posted_forms = []

    async def fake_post(self, url, *, data=None, **kwargs):
        posted_forms.append((url, dict(data or {})))
        if (data or {}).get("grant_type") == "authorization_code":
            return httpx.Response(200, json={
                "refresh_token": "pkce-refresh-token",
                "access_token": "pkce-access-token",
                "expires_in": 3600,
                "scope": f"{G.SCOPE} {G.CALENDAR_SCOPE}",
            })
        return httpx.Response(200, json={
            "access_token": "pkce-refreshed-token",
            "expires_in": 3600,
            "scope": f"{G.SCOPE} {G.CALENDAR_SCOPE}",
        })

    async def fake_get(self, url, **kwargs):
        return httpx.Response(200, json={"emailAddress": "pkce-user@example.test"})

    async def run():
        with patch.object(G.asyncio, "start_server", fake_start_server), \
             patch.object(httpx.AsyncClient, "post", fake_post), \
             patch.object(httpx.AsyncClient, "get", fake_get), \
             patch.object(G, "_after_connect", AsyncMock()), \
             patch.object(G, "_ensure_workspace", AsyncMock(return_value="existing")):
            receipt = await G.begin_authorization(
                FAKE_PKCE_ID, "", timeout=5.0, include_receipt=True,
                client_source="builtin", scope_tier="minimal",
            )
            parsed = urlparse(receipt["auth_url"])
            query = parse_qs(parsed.query)
            # RFC 8252 loopback redirect URI with /callback path
            assert query["redirect_uri"] == ["http://127.0.0.1:54321/callback"]
            assert query["code_challenge_method"] == ["S256"]
            assert query["include_granted_scopes"] == ["true"]
            assert query["scope"][0].split() == [G.SCOPE, G.CALENDAR_SCOPE]

            # Simulate browser redirect to /callback with valid state + code
            state = query["state"][0]
            reader = MagicMock()
            reader.readline = AsyncMock(
                return_value=f"GET /callback?state={state}&code=pkce-auth-code HTTP/1.1\r\n".encode()
            )
            writer = MagicMock()
            writer.drain = AsyncMock()
            await handler_box["cb"](reader, writer)
            await asyncio.sleep(0)

            # Verify code_challenge == BASE64URL(SHA256(code_verifier))
            assert len(posted_forms) == 1
            url, form = posted_forms[0]
            assert url == G.TOKEN_URL
            assert "client_secret" not in form
            assert form["client_id"] == FAKE_PKCE_ID
            assert form["redirect_uri"] == "http://127.0.0.1:54321/callback"
            expected_challenge = base64.urlsafe_b64encode(
                hashlib.sha256(form["code_verifier"].encode()).digest()
            ).rstrip(b"=").decode()
            assert expected_challenge == query["code_challenge"][0]

            # Verify token refresh also omits client_secret when empty
            acct = G.connected_accounts()["pkce-user@example.test"]
            token = G._context.set(("pkce-user@example.test", acct, G._epochs.get("pkce-user@example.test", 0)))
            try:
                async with httpx.AsyncClient() as http:
                    refreshed = await G._refresh_access_token(http, "pkce-user@example.test", acct)
                assert refreshed == "pkce-refreshed-token"
            finally:
                G._context.reset(token)
            assert len(posted_forms) == 2
            _, refresh_form = posted_forms[1]
            assert "client_secret" not in refresh_form
            assert refresh_form["client_id"] == FAKE_PKCE_ID
            assert refresh_form["grant_type"] == "refresh_token"

    asyncio.run(run())


# --- 2. Incremental Scopes & 3. Dual-Copy Google Limited Use Latch -------------

def test_incremental_scopes_minimal_then_upgrade_and_triggers_dual_copy_use_log_latch(isolated_google, monkeypatch):
    _reset_use_log()
    tmp_path, _, _ = isolated_google
    latch_dir = tmp_path / "latch-moe"
    latch_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(use_log, "log_dir", lambda: latch_dir / "use-log")
    monkeypatch.setattr(use_log, "_exclude_from_backup", lambda p: None)
    _reset_use_log()
    try:
        assert use_log.google_latched() is False
        assert not (latch_dir / "use-log" / use_log.GOOGLE_FILE).exists()
        assert not (latch_dir / use_log.ANCHOR_FILE).exists()

        # Step 1: Minimal read-only Gmail/Calendar sign-in via built-in PKCE (no secret).
        token = {"refresh_token": "min-refresh", "access_token": "tok",
                 "scope": f"{G.SCOPE} {G.CALENDAR_SCOPE}"}

        async def finish_minimal():
            with patch.object(httpx.AsyncClient, "post", AsyncMock(return_value=httpx.Response(200, json=token))), \
                 patch.object(httpx.AsyncClient, "get",
                              AsyncMock(return_value=httpx.Response(200, json={"emailAddress": "inc@example.test"}))), \
                 patch.object(G, "_after_connect", AsyncMock()), \
                 patch.object(G, "_ensure_workspace", AsyncMock()) as ensure_ws:
                email = await G._finish(
                    FAKE_PKCE_ID, "", "code-1", "verifier-1", "http://127.0.0.1:50000/callback",
                    generation=0, client_source="builtin", scope_tier="minimal",
                )
                await asyncio.sleep(0)
                ensure_ws.assert_not_called()
                return email

        email = asyncio.run(finish_minimal())
        assert email == "inc@example.test"

        # Account is cleanly connected in minimal tier (not forced into needs_reconnect).
        st = G.status()
        row = next(r for r in st["accounts"] if r["email"] == email)
        assert row["state"] == "connected"
        assert row["scope_tier"] == "minimal"
        assert row["workspace"] is False
        assert row["client_source"] == "builtin"

        # Persistent dual-copy Google Limited Use latch MUST be set in memory and on disk!
        assert use_log.google_latched() is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if ((latch_dir / "use-log" / use_log.GOOGLE_FILE).is_file()
                    and (latch_dir / use_log.ANCHOR_FILE).is_file()):
                break
            time.sleep(0.05)
        google_json = json.loads((latch_dir / "use-log" / use_log.GOOGLE_FILE).read_text())
        anchor_json = json.loads((latch_dir / use_log.ANCHOR_FILE).read_text())
        assert google_json["latched"] is True
        assert isinstance(anchor_json["latched_at"], (int, float))

        # Step 2: Upgrade incrementally to tasks, workspace, and send scopes.
        from service.google_tasks_source import TASKS_SCOPE
        assert G._consent_scopes("minimal") == (G.SCOPE, G.CALENDAR_SCOPE)
        assert G._consent_scopes("tasks") == (G.SCOPE, G.CALENDAR_SCOPE, TASKS_SCOPE)
        assert G._consent_scopes("workspace") == (G.SCOPE, G.CALENDAR_SCOPE, *W.WORKSPACE_SCOPES)
        assert G._consent_scopes("send") == (G.SCOPE, G.CALENDAR_SCOPE, G.SEND_SCOPE)
        assert G._consent_scopes("full") == (G.SCOPE, G.CALENDAR_SCOPE, *W.WORKSPACE_SCOPES, TASKS_SCOPE)

        # Invalid scope tier fails cleanly.
        with pytest.raises(G.GmailError):
            asyncio.run(G.begin_authorization(FAKE_PKCE_ID, scope_tier="invalid-tier"))

        # Upgrading to workspace requests include_granted_scopes=true and login_hint.
        server = MagicMock()
        server.sockets = [MagicMock(getsockname=lambda: ("127.0.0.1", 54322))]

        async def start_upgrade():
            with patch.object(G.asyncio, "start_server", AsyncMock(return_value=server)):
                return await G.begin_authorization(
                    FAKE_PKCE_ID, "", timeout=0.05, client_source="builtin",
                    login_hint=email, scope_tier="workspace",
                )

        upgrade_url = asyncio.run(start_upgrade())
        q = parse_qs(urlparse(upgrade_url).query)
        assert q["login_hint"] == [email]
        assert q["include_granted_scopes"] == ["true"]
        assert set(q["scope"][0].split()) == set((G.SCOPE, G.CALENDAR_SCOPE, *W.WORKSPACE_SCOPES))
    finally:
        _reset_use_log()


# --- 4. WhatsApp 3-State Capability Model (off | read_only | read_and_send) ----

def test_build_features_whatsapp_three_state_packaged_and_source(tmp_path):
    # Source checkout: env supports off / read_only / read_and_send.
    src = tmp_path / "checkout" / "service"
    src.mkdir(parents=True)
    assert build_features.decide_whatsapp_mode(src, {}) == "read_and_send"
    assert build_features.decide_whatsapp_mode(src, {"HARBOR_WHATSAPP": "0"}) == "off"
    assert build_features.decide_whatsapp_mode(src, {"HARBOR_WHATSAPP": "off"}) == "off"
    assert build_features.decide_whatsapp_mode(src, {"HARBOR_WHATSAPP": "read_only"}) == "read_only"
    assert build_features.decide_whatsapp_mode(src, {"HARBOR_WHATSAPP": "readonly"}) == "read_only"
    assert build_features.decide_whatsapp_mode(src, {"HARBOR_WHATSAPP": "read_and_send"}) == "read_and_send"
    assert build_features.decide_whatsapp(src, {"HARBOR_WHATSAPP": "read_only"}) is True

    # Packaged bundle: reads only build_features.json, ignores env completely.
    def bundle_with(info):
        base = tmp_path / f"b-{id(info)}"
        contents = base / "Harbor.app" / "Contents"
        svc = contents / "Resources" / "backend" / "service"
        svc.mkdir(parents=True)
        (contents / "Info.plist").write_bytes(b"<plist/>")
        if info is not None:
            (svc / build_features.FEATURES_FILE).write_text(json.dumps(info))
        return svc

    assert build_features.decide_whatsapp_mode(bundle_with({"whatsapp": False}), {"HARBOR_WHATSAPP": "1"}) == "off"
    assert build_features.decide_whatsapp_mode(
        bundle_with({"whatsapp": False, "whatsapp_mode": "read_only"}), {"HARBOR_WHATSAPP": "read_and_send"}
    ) == "read_only"
    assert build_features.decide_whatsapp_mode(bundle_with({"whatsapp": True}), {"HARBOR_WHATSAPP": "0"}) == "read_and_send"


def test_whatsapp_adapter_three_state_read_only_vs_read_and_send_vs_off(monkeypatch):
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    store._reset_for_tests()
    selection._reset_for_tests()
    registry.adapters()
    original = dict(registry._adapters)
    wa = WA.WhatsAppAdapter()
    registry._adapters["whatsapp"] = wa

    app = FastAPI()
    app.include_router(platforms_api.router)
    client = TestClient(app)

    sent_outbox = []

    async def fake_outbox(event_type, payload, *a, **k):
        sent_outbox.append((event_type, payload))
        return {"ok": True, "status": "succeeded", "delivery": "sent", "action_id": "a1"}

    monkeypatch.setattr("service.assistant.outbox.request", fake_outbox)
    try:
        # State 1: off
        assert wa.mode() == "off"
        assert not wa.status().connected

        # State 2: read_only safe tier (100% local SQLite reading, zero sending)
        r = client.post("/platforms/whatsapp/connect", json={"mode": "read_only"})
        assert r.status_code == 200 and r.json()["ok"] is True
        assert r.json()["mode"] == "read_only"
        assert r.json()["capabilities"]["can_read"] is True
        assert r.json()["capabilities"]["can_send"] is False
        assert wa.mode() == "read_only"

        # Reading & syncing local SQLite records works in read_only mode!
        sync = client.post("/platforms/whatsapp/sync", json={"records": [], "channels": CHANNELS})
        assert sync.json()["connected"] is True
        selection.set_selected("whatsapp", [ROBIN])
        msg = {"platform": "whatsapp", "channel_id": ROBIN, "message_id": "w1",
               "timestamp": time.time() - 30, "text": "Coffee at 3?",
               "channel_label": "Robin Example", "channel_kind": "dm",
               "direction": "in", "sender_name": "Robin Example"}
        sync2 = client.post("/platforms/whatsapp/sync", json={"records": [msg], "channels": CHANNELS})
        assert sync2.json()["stored"] == 1
        assert "100% locally" in wa.status().detail

        # Sending MUST be refused before anything leaves Harbor in read_only mode!
        res = asyncio.run(wa.send(ROBIN, "See you at 3"))
        assert res.status == "not_sent" and res.dispatch_started is False
        assert "read-only" in res.error.lower()
        assert sent_outbox == []

        # State 3: explicit opt-in to read_and_send via /platforms/whatsapp/mode
        m = client.post("/platforms/whatsapp/mode", json={"mode": "read_and_send"})
        assert m.status_code == 200 and m.json()["ok"] is True
        assert m.json()["mode"] == "read_and_send"
        assert m.json()["capabilities"]["can_send"] is True
        res2 = asyncio.run(wa.send(ROBIN, "See you at 3"))
        assert res2.status == "sent" and len(sent_outbox) == 1

        # In a read_only build (build_features.whatsapp_send_enabled() == False),
        # opting into read_and_send is refused and existing flag clamps to read_only!
        monkeypatch.setattr(build_features, "whatsapp_send_enabled", lambda: False)
        assert wa.mode() == "read_only"
        assert wa.capabilities.can_send is False
        denied = client.post("/platforms/whatsapp/mode", json={"mode": "read_and_send"})
        assert denied.status_code == 200 and denied.json()["ok"] is False
        assert "read-only" in denied.json()["error"].lower()
        res3 = asyncio.run(wa.send(ROBIN, "Blocked by build"))
        assert res3.status == "not_sent" and res3.dispatch_started is False
        assert len(sent_outbox) == 1

        # Turning back off via /mode
        monkeypatch.setattr(build_features, "whatsapp_send_enabled", lambda: True)
        off_r = client.post("/platforms/whatsapp/mode", json={"mode": "off"})
        assert off_r.status_code == 200 and off_r.json()["ok"] is True
        assert wa.mode() == "off" and not wa.status().connected
    finally:
        registry._adapters.clear()
        registry._adapters.update(original)
        store._reset_for_tests()
        selection._reset_for_tests()
        shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
        registry.sync_tool_availability()
