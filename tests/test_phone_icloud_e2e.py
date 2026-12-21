"""Tests for Option 2: iCloud Private DB E2E key store, v2 QR embedding, and loopback bridge routes.

Hermetic: uses temporary HARBOR_HOME, synthetic AppKeyGuard & phone gateway keys,
and in-process FastAPI TestClient. Never touches real ~/.moe, CloudKit, or Keychain.
"""
from __future__ import annotations

import base64
import os
import stat
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import credential_pipe, gateway_link
from service.gateway_link import GATEWAY_KEY_HEADER, is_gateway_route
from service.local_http import APP_KEY_HEADER, AppKeyGuard
from service.phone_gateway import icloud, pairing_api, tailscale
from service.phone_gateway.store import DeviceStore, state_dir

APP_KEY = "c9" * 32  # synthetic test key


def _build_guarded_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(AppKeyGuard)
    app.include_router(pairing_api.router)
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
    monkeypatch.setattr(pairing_api.cli, "_computer_name", lambda: "Harbor iCloud Mac")
    monkeypatch.setattr(pairing_api, "_detect_lan_ipv4", lambda: "192.168.1.42")
    monkeypatch.setattr(pairing_api, "_local_bonjour_hostname", lambda: "harbor-icloud.local")
    monkeypatch.setattr(
        tailscale,
        "status",
        lambda timeout=8.0: tailscale.TailscaleStatus(
            tailscale.NOT_INSTALLED,
            "Tailscale isn't installed.",
        ),
    )

    app = _build_guarded_app()
    gw_key = gateway_link.start_secret()
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield {
            "client": client,
            "app_headers": {APP_KEY_HEADER: APP_KEY},
            "gw_headers": {GATEWAY_KEY_HEADER: gw_key},
            "now": now,
            "moe": tmp_path / "moe",
        }
    pairing_api.reset_state_for_tests()


def test_icloud_key_store_permissions_and_mac_id_stability(tmp_path):
    directory = tmp_path / "phone_gateway"
    mac_id = icloud.ensure_mac_id(directory)
    assert icloud.is_valid_id(mac_id)
    assert icloud.ensure_mac_id(directory) == mac_id
    assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(directory / "icloud_identity.json").st_mode) == 0o600

    ks = icloud.ICloudKeyStore(directory)
    key = ks.create_key("dev01")
    assert len(key) == 43
    assert icloud.is_valid_ck_key(key)
    assert len(base64.urlsafe_b64decode(key + "=")) == 32
    assert stat.S_IMODE(os.stat(directory / "icloud_keys.json").st_mode) == 0o600
    assert ks.get_key("dev01") == key

    assert ks.revoke("dev01") is True
    assert ks.get_key("dev01") is None
    assert ks.revoke("dev01") is False


def test_v2_pairing_embeds_lan_and_icloud_e2e_and_revokes_key_on_delete(env):
    resp = env["client"].post(
        "/phone/pair/start",
        headers=env["app_headers"],
        json={"name": "Adi's iPhone"},
    )
    assert resp.status_code == 200
    body = resp.json()
    device_id = body["device_id"]
    assert body["icloud_enabled"] is True
    assert body["icloud_container"] == icloud.DEFAULT_ICLOUD_CONTAINER
    assert icloud.is_valid_id(body["icloud_mac_id"])

    parsed = urlparse(body["qr_payload"])
    assert parsed.scheme == "harbor-pair"
    assert parsed.netloc == "v2"
    qs = parse_qs(parsed.query)
    assert qs["lan_ip"] == ["192.168.1.42"]
    assert qs["lan_host"] == ["harbor-icloud.local"]
    assert len(qs["tls_fp"][0]) == 64
    assert qs["device_id"] == [device_id]
    assert qs["ck_container"] == [icloud.DEFAULT_ICLOUD_CONTAINER]
    assert qs["ck_mac_id"] == [body["icloud_mac_id"]]
    ck_key = qs["ck_key"][0]
    assert icloud.is_valid_ck_key(ck_key)

    # Status must include non-secret icloud metadata and NEVER expose ck_key.
    status = env["client"].get("/phone/pair/status", headers=env["app_headers"]).json()
    assert status["icloud"]["container"] == icloud.DEFAULT_ICLOUD_CONTAINER
    assert status["icloud"]["mac_id"] == body["icloud_mac_id"]
    assert status["icloud"]["zone"] == icloud.DEFAULT_ICLOUD_ZONE
    assert status["icloud"]["active_device_count"] == 1
    assert ck_key not in str(status)

    # AppKeyGuard-only GET /phone/icloud/keys returns the active key for native macOS relay.
    keys_resp = env["client"].get("/phone/icloud/keys", headers=env["app_headers"])
    assert keys_resp.status_code == 200
    keys_data = keys_resp.json()
    assert keys_data["container"] == icloud.DEFAULT_ICLOUD_CONTAINER
    assert keys_data["mac_id"] == body["icloud_mac_id"]
    assert keys_data["keys"] == {device_id: ck_key}
    assert keys_data["device_names"] == {device_id: "Adi's iPhone"}

    # Revoking the device immediately deletes BOTH devices.json entry AND icloud_keys.json key.
    rev = env["client"].delete(f"/phone/devices/{device_id}", headers=env["app_headers"])
    assert rev.status_code == 200
    assert icloud.ICloudKeyStore(state_dir(create=False)).get_key(device_id) is None

    keys_after = env["client"].get("/phone/icloud/keys", headers=env["app_headers"]).json()
    assert keys_after["keys"] == {}


def test_icloud_only_pairing_works_without_lan_or_tailscale_and_mark_seen_claims_pairing(env, monkeypatch):
    monkeypatch.setattr(pairing_api, "_detect_lan_ipv4", lambda: None)

    resp = env["client"].post(
        "/phone/pair/start",
        headers=env["app_headers"],
        json={"name": "Cellular iPhone", "transport": "icloud"},
    )
    assert resp.status_code == 200
    body = resp.json()
    device_id = body["device_id"]
    assert body["transport"] == "icloud"
    assert body["scheme"] == "icloud"
    assert body["icloud_enabled"] is True

    parsed = urlparse(body["qr_payload"])
    assert parsed.scheme == "harbor-pair"
    assert parsed.netloc == "v2"
    qs = parse_qs(parsed.query)
    assert "lan_ip" not in qs and "lan_host" not in qs and "host" not in qs and "ip" not in qs
    assert qs["device_id"] == [device_id]
    assert icloud.is_valid_ck_key(qs["ck_key"][0])
    assert qs["ck_container"] == [icloud.DEFAULT_ICLOUD_CONTAINER]
    assert qs["ck_mac_id"] == [body["icloud_mac_id"]]

    # Initially pending / unclaimed.
    before = env["client"].get("/phone/pair/status", headers=env["app_headers"]).json()
    assert before["pairing"]["active"] is True
    assert before["pairing"]["claimed"] is False

    # Native Mac iCloud relay marks the device seen -> transitions pairing to claimed!
    seen = env["client"].post(f"/phone/icloud/mark_seen/{device_id}", headers=env["app_headers"])
    assert seen.status_code == 200
    assert seen.json() == {"ok": True, "device_id": device_id, "claimed": True}

    after = env["client"].get("/phone/pair/status", headers=env["app_headers"]).json()
    assert after["pairing"]["active"] is False
    assert after["pairing"]["claimed"] is True
    assert after["pairing"]["device_id"] == device_id

    devices = env["client"].get("/phone/devices", headers=env["app_headers"]).json()["devices"]
    assert len(devices) == 1
    assert devices[0]["last_seen"] is not None
    assert devices[0]["waiting"] is False


def test_expired_unclaimed_pairing_sweeps_icloud_key(env):
    resp = env["client"].post("/phone/pair/start", headers=env["app_headers"], json={"name": "Expiring"})
    assert resp.status_code == 200
    device_id = resp.json()["device_id"]

    env["now"][0] += 121.0
    keys = env["client"].get("/phone/icloud/keys", headers=env["app_headers"]).json()["keys"]
    assert keys == {}
    assert icloud.ICloudKeyStore(state_dir(create=False)).get_key(device_id) is None


@pytest.mark.parametrize("method,path", [
    ("GET", "/phone/icloud/keys"),
    ("POST", "/phone/icloud/mark_seen/deadbeef"),
])
def test_phone_gateway_key_and_unauthenticated_requests_strictly_403_on_icloud_routes(env, method, path):
    assert not is_gateway_route(method, path)
    assert env["client"].request(method, path, headers=env["gw_headers"]).status_code == 403
    assert env["client"].request(method, path).status_code == 403
