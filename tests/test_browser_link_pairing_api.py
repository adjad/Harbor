"""Tests for /browser/link/* native-only pairing API & sensitive-field browser guards."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service.browser.link import pairing_api, pairings, setup, tools, turn


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(pairing_api.router)
    return TestClient(app)


def test_status_returns_paired_devices(client):
    fake_pairing = pairings.Pairing(
        id="a" * 32,
        name="Safari",
        origin="safari-web-extension://A1B2C3D4-E5F6-4789-ABCD-0123456789EF",
        paired_at=100.0,
        last_used=200.0,
    )
    with patch.object(turn, "available", return_value=True), \
         patch.object(pairings, "listed", return_value=[fake_pairing]):
        r = client.get("/browser/pairing/status")
        assert r.status_code == 200
        data = r.json()
        assert data["available"] is True
        assert len(data["devices"]) == 1
        assert data["devices"][0]["name"] == "Safari"


def test_pair_rejects_origin_and_phone_gateway_and_mints_code(client):
    r_origin = client.post("/browser/pairing/pair", json={}, headers={"Origin": "https://evil.example"})
    assert r_origin.status_code == 403

    from service.gateway_link import GATEWAY_KEY_HEADER
    r_phone = client.post("/browser/pairing/pair", json={}, headers={GATEWAY_KEY_HEADER: "abc"})
    assert r_phone.status_code == 403

    fake_res = SimpleNamespace(state="pair", code="ABCD-EFGH-IJKL", expires_in=120.0, detail="Enter code")
    with patch.object(setup, "start", new=AsyncMock(return_value=fake_res)):
        r = client.post("/browser/pairing/pair", json={})
        assert r.status_code == 200
        assert r.json()["code"] == "ABCD-EFGH-IJKL"
        assert r.json()["expires_in"] == 120.0


def test_remove_validates_id_and_calls_setup_remove(client):
    r_bad = client.delete("/browser/pairing/devices/not-a-hex-id")
    assert r_bad.status_code == 400

    valid_id = "b" * 32
    with patch.object(setup, "remove", new=AsyncMock()) as rm:
        r = client.delete(f"/browser/pairing/devices/{valid_id}")
        assert r.status_code == 200
        assert r.json() == {"removed": True, "id": valid_id}
        rm.assert_awaited_once_with(valid_id)


def test_tools_clean_redacts_auth_headers():
    cleaned = tools._clean("Hello Authorization: Bearer sk-secret-999 and Cookie: sid=abc\nVisible")
    assert "sk-secret-999" not in cleaned
    assert "sid=abc" not in cleaned
    assert "Visible" in cleaned
