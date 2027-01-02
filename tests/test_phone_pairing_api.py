"""Tests for the Mac-app-only phone pairing & device management API.

Hermetic: uses temporary HARBOR_HOME, synthetic AppKeyGuard & gateway keys,
mocked Tailscale status, and in-process FastAPI TestClient. Never touches
real ~/.moe, Keychain, or real Tailscale.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import credential_pipe, gateway_link
from service.gateway_link import GATEWAY_KEY_HEADER, is_gateway_route
from service.local_http import APP_KEY_HEADER, AppKeyGuard
from service.phone_gateway import pairing_api, tailscale
from service.phone_gateway.app import create_app as create_gateway_app
from service.phone_gateway.store import DeviceStore, hash_token, state_dir

APP_KEY = "a7" * 32  # synthetic test key


def _build_guarded_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(AppKeyGuard)
    app.include_router(pairing_api.router)

    @app.post("/agent/approve")
    async def _stub_approve():
        return {"ok": True}

    return app


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    monkeypatch.setattr(credential_pipe, "_app_key", APP_KEY)
    monkeypatch.setattr(credential_pipe, "_app_launch", True)
    pairing_api.reset_state_for_tests()

    now = [1_700_000_000.0]
    monkeypatch.setattr(pairing_api, "_wall", lambda: now[0])
    from service.phone_gateway import store as store_mod
    monkeypatch.setattr(store_mod, "_wall", lambda: now[0])
    monkeypatch.setattr(pairing_api.cli, "_computer_name", lambda: "Harbor Test Mac")
    monkeypatch.setattr(pairing_api, "_detect_lan_ipv4", lambda: "192.168.1.42")

    ts_state = [
        tailscale.TailscaleStatus(
            tailscale.READY,
            "Tailscale is ready.",
            ip="100.64.10.25",
            name="harbor-mac.tail1234.ts.net",
        )
    ]
    monkeypatch.setattr(tailscale, "status", lambda timeout=8.0: ts_state[0])

    app = _build_guarded_app()
    gw_key = gateway_link.start_secret()
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield {
            "client": client,
            "app_headers": {APP_KEY_HEADER: APP_KEY},
            "gw_headers": {GATEWAY_KEY_HEADER: gw_key},
            "now": now,
            "ts_state": ts_state,
            "moe": tmp_path / "moe",
        }
    pairing_api.reset_state_for_tests()


# ---- Security invariants: AppKeyGuard vs Phone Gateway Key -----------------

@pytest.mark.parametrize("method,path", [
    ("GET", "/phone/pair/status"),
    ("POST", "/phone/pair/start"),
    ("GET", "/phone/devices"),
    ("DELETE", "/phone/devices/deadbeef"),
    ("GET", "/phone/icloud/keys"),
    ("POST", "/phone/icloud/mark_seen/deadbeef"),
])
def test_phone_gateway_key_strictly_rejected_with_403(env, method, path):
    assert not is_gateway_route(method, path)
    r = env["client"].request(method, path, headers=env["gw_headers"])
    assert r.status_code == 403


@pytest.mark.parametrize("method,path", [
    ("GET", "/phone/pair/status"),
    ("POST", "/phone/pair/start"),
    ("GET", "/phone/devices"),
    ("DELETE", "/phone/devices/deadbeef"),
    ("GET", "/phone/icloud/keys"),
    ("POST", "/phone/icloud/mark_seen/deadbeef"),
])
def test_missing_app_key_strictly_rejected_with_403(env, method, path):
    r = env["client"].request(method, path)
    assert r.status_code == 403


def test_gateway_key_still_cannot_grant_always_approvals(env):
    r = env["client"].post(
        "/agent/approve",
        headers=env["gw_headers"],
        json={"session_id": "s1", "action_id": "a1", "approved": True, "scope": "always"},
    )
    assert r.status_code == 403
    r_once = env["client"].post(
        "/agent/approve",
        headers=env["gw_headers"],
        json={"session_id": "s1", "action_id": "a1", "approved": True, "scope": "once"},
    )
    assert r_once.status_code == 200


# ---- Pairing flow, QR contract, TTL, and instant revocation ----------------

def test_status_returns_gateway_tailscale_pairing_and_lan(env):
    r = env["client"].get("/phone/pair/status", headers=env["app_headers"])
    assert r.status_code == 200
    body = r.json()
    assert body["gateway"]["running"] is True
    assert body["gateway"]["port"] == 8799
    # Idle precedence checks LAN before Tailscale (matching pair_start & serve --transport auto).
    assert body["gateway"]["transport"] == "lan"
    assert body["gateway"]["scheme"] == "https"
    assert body["gateway"]["host"] == "192.168.1.42"
    assert body["tailscale"]["state"] == "ready"
    assert body["tailscale"]["ip"] == "100.64.10.25"
    assert body["tailscale"]["name"] == "harbor-mac.tail1234.ts.net"
    assert body["pairing"]["active"] is False
    assert body["lan"]["ip"] == "192.168.1.42"
    assert body["lan"]["available"] is True
    assert body["lan"]["supported"] is True
    assert body["can_pair"] is True
    assert body["devices_count"] == 0
    assert body["has_paired_devices"] is False


def test_status_idle_precedence_falls_back_to_tailscale_when_lan_unavailable(env, monkeypatch):
    monkeypatch.setattr(pairing_api, "_detect_lan_ipv4", lambda: None)
    r = env["client"].get("/phone/pair/status", headers=env["app_headers"])
    assert r.status_code == 200
    body = r.json()
    assert body["gateway"]["transport"] == "tailscale"
    assert body["gateway"]["scheme"] == "http"
    assert body["gateway"]["host"] == "harbor-mac.tail1234.ts.net"
    assert body["gateway"]["tls_fp"] is None
    assert body["lan"]["available"] is False
    assert body["can_pair"] is True


def test_start_pairing_returns_harborphonekit_qr_and_keeps_secret_in_memory_only(env):
    r = env["client"].post(
        "/phone/pair/start",
        headers=env["app_headers"],
        json={"name": "Adi's iPhone"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["name"] == "Adi's iPhone"
    assert data["expires_in"] == 120
    assert data["qr_payload"] == data["url"]
    assert data["transport"] == "lan+tailscale"
    assert data["scheme"] == "https"

    # Verify exact HarborPhoneKit v2 MacPairing.parse contract (LAN TLS + Tailscale fallback)
    parsed = urlparse(data["qr_payload"])
    assert parsed.scheme == "harbor-pair"
    assert parsed.netloc == "v2"
    qs = parse_qs(parsed.query)
    assert qs["lan_ip"] == ["192.168.1.42"]
    assert len(qs["tls_fp"][0]) == 64
    assert qs["host"] == ["harbor-mac.tail1234.ts.net"]
    assert qs["ip"] == ["100.64.10.25"]
    assert qs["port"] == ["8799"]
    assert qs["mac"] == ["Harbor Test Mac"]
    assert qs["device_id"] == [data["device_id"]]
    token = qs["token"][0]
    assert len(token) >= 32 and len(token) <= 256

    # Raw token must NOT appear on disk or in subsequent status / devices responses
    devices_json = (state_dir(create=False) / "devices.json").read_text("utf-8")
    assert token not in devices_json
    assert hash_token(token) in devices_json

    status = env["client"].get("/phone/pair/status", headers=env["app_headers"]).json()
    assert status["pairing"]["active"] is True
    assert status["pairing"]["device_id"] == data["device_id"]
    assert status["pairing"]["claimed"] is False
    assert token not in str(status)

    listed = env["client"].get("/phone/devices", headers=env["app_headers"]).json()
    assert len(listed["devices"]) == 1
    row = listed["devices"][0]
    assert row["id"] == data["device_id"]
    assert row["name"] == "Adi's iPhone"
    assert row["waiting"] is True
    assert "token_sha256" not in row
    assert token not in str(listed)


def test_tailscale_transport_emits_v1_and_fails_409_when_tailscale_not_ready(env):
    r_v1 = env["client"].post(
        "/phone/pair/start",
        headers=env["app_headers"],
        json={"name": "TS iPhone", "transport": "tailscale"},
    )
    assert r_v1.status_code == 200
    parsed = urlparse(r_v1.json()["qr_payload"])
    assert parsed.scheme == "harbor-pair"
    assert parsed.netloc == "v1"
    qs = parse_qs(parsed.query)
    assert qs["host"] == ["harbor-mac.tail1234.ts.net"]
    assert qs["ip"] == ["100.64.10.25"]

    env["ts_state"][0] = tailscale.TailscaleStatus(
        tailscale.NOT_INSTALLED,
        "Tailscale isn't installed.",
    )
    r = env["client"].post(
        "/phone/pair/start",
        headers=env["app_headers"],
        json={"name": "iPhone", "transport": "tailscale"},
    )
    assert r.status_code == 409
    assert "Tailscale" in r.json()["detail"]


def test_pairing_succeeds_without_tailscale_on_lan_and_fails_409_when_neither_ready(env, monkeypatch):
    env["ts_state"][0] = tailscale.TailscaleStatus(
        tailscale.NOT_INSTALLED,
        "Tailscale isn't installed.",
    )
    for mode in ("auto", "lan"):
        r = env["client"].post(
            "/phone/pair/start",
            headers=env["app_headers"],
            json={"name": f"WiFi-{mode}", "transport": mode},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["transport"] == "lan"
        assert body["scheme"] == "https"
        parsed = urlparse(body["qr_payload"])
        assert parsed.scheme == "harbor-pair"
        assert parsed.netloc == "v2"
        qs = parse_qs(parsed.query)
        assert qs["lan_ip"] == ["192.168.1.42"]
        assert len(qs["tls_fp"][0]) == 64
        assert "host" not in qs and "ip" not in qs

    # When both Wi-Fi and Tailscale are absent, auto and lan return 409.
    monkeypatch.setattr(pairing_api, "_detect_lan_ipv4", lambda: None)
    r_none = env["client"].post("/phone/pair/start", headers=env["app_headers"], json={"name": "Offline"})
    assert r_none.status_code == 409
    assert "Wi-Fi" in r_none.json()["detail"]


def test_unclaimed_pairing_expires_after_120s_ttl(env):
    r = env["client"].post("/phone/pair/start", headers=env["app_headers"], json={"name": "Short-Lived"})
    assert r.status_code == 200
    token = parse_qs(urlparse(r.json()["qr_payload"]).query)["token"][0]

    # Before 120s: device authenticates on the phone gateway
    store = DeviceStore(state_dir(create=False))
    assert store.match(hash_token(token), now=env["now"][0] + 60) is not None

    # After 120s without being claimed: rejected and swept
    env["now"][0] += 121.0
    assert store.match(hash_token(token), now=env["now"][0]) is None

    listed = env["client"].get("/phone/devices", headers=env["app_headers"]).json()
    assert listed["devices"] == []
    status = env["client"].get("/phone/pair/status", headers=env["app_headers"]).json()
    assert status["pairing"]["active"] is False


def test_revoked_device_immediately_gets_401_on_phone_gateway(env):
    r = env["client"].post("/phone/pair/start", headers=env["app_headers"], json={"name": "Work iPhone"})
    assert r.status_code == 200
    device_id = r.json()["device_id"]
    token = parse_qs(urlparse(r.json()["qr_payload"]).query)["token"][0]

    # Stand up an in-process phone gateway sharing the same HARBOR_HOME state dir
    def fake_upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/mode":
            return httpx.Response(200, json={"mode": "production"})
        return httpx.Response(404)

    gw_app = create_gateway_app(
        state=state_dir(create=False),
        transport=httpx.MockTransport(fake_upstream),
        mac_name="Harbor Test Mac",
    )
    with TestClient(gw_app) as gw_client:
        auth = {"Authorization": f"Bearer {token}"}
        # First call succeeds and claims the single-use pairing (sets last_seen)
        hello_ok = gw_client.get("/phone/v1/hello", headers=auth)
        assert hello_ok.status_code == 200

        # Status now sees the pairing as claimed and clears the active QR window
        status = env["client"].get("/phone/pair/status", headers=env["app_headers"]).json()
        assert status["pairing"]["active"] is False
        assert status["pairing"]["claimed"] is True

        # Paired devices list shows last_seen populated
        devices = env["client"].get("/phone/devices", headers=env["app_headers"]).json()["devices"]
        assert len(devices) == 1
        assert devices[0]["id"] == device_id
        assert devices[0]["last_seen"] is not None
        assert devices[0]["waiting"] is False

        # 1-click revoke via DELETE /phone/devices/{id}
        rev = env["client"].delete(f"/phone/devices/{device_id}", headers=env["app_headers"])
        assert rev.status_code == 200
        assert rev.json() == {"revoked": True, "device_id": device_id, "remaining": 0}

        # Very next request to the phone gateway with that device's token immediately gets 401
        hello_revoked = gw_client.get("/phone/v1/hello", headers=auth)
        assert hello_revoked.status_code == 401

        # Second delete returns 404
        rev_again = env["client"].delete(f"/phone/devices/{device_id}", headers=env["app_headers"])
        assert rev_again.status_code == 404
