"""Tests for zero-Tailscale same-Wi-Fi pinned ECDSA TLS phone gateway & pairing.

Hermetic: uses temporary HARBOR_HOME, local loopback HTTPS socket only, mocked
LAN/Tailscale state, and in-process FastAPI apps. Never touches real ~/.moe,
Keychain, or external network addresses.
"""
from __future__ import annotations

import hashlib
import os
import socket
import ssl
import stat
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import credential_pipe, gateway_link
from service.gateway_link import GATEWAY_KEY_HEADER, is_gateway_route
from service.local_http import APP_KEY_HEADER, AppKeyGuard
from service.phone_gateway import __main__ as cli
from service.phone_gateway import pairing_api, tailscale, tls
from service.phone_gateway.app import create_app as create_gateway_app
from service.phone_gateway.store import DeviceStore, hash_token, new_token, ping_proof

APP_KEY = "b8" * 32  # synthetic test key


# ---- TLS identity generation, permissions, reuse, and openssl cross-check --

def test_ensure_tls_identity_generates_0600_ecdsa_cert_and_reuses_it(tmp_path):
    directory = tmp_path / "phone_gateway"
    cert_path, key_path, fp = tls.ensure_tls_identity(
        directory,
        lan_ip="192.168.1.42",
        local_host="harbor-mac.local",
    )
    assert cert_path == directory / "tls.crt"
    assert key_path == directory / "tls.key"
    assert cert_path.is_file() and key_path.is_file()
    assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(cert_path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600
    assert tls.is_valid_tls_fingerprint(fp)

    # Pure-Python DER SHA-256 fingerprint MUST match `openssl x509 -outform DER` byte-for-byte.
    der = subprocess.run(
        ["/usr/bin/openssl", "x509", "-in", str(cert_path), "-outform", "DER"],
        capture_output=True,
        check=True,
    ).stdout
    assert fp == hashlib.sha256(der).hexdigest()

    # Verify ECDSA P-256 key and X.509v3 SAN entries.
    text = subprocess.run(
        ["/usr/bin/openssl", "x509", "-in", str(cert_path), "-noout", "-text"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "prime256v1" in text or "id-ecPublicKey" in text
    assert "DNS:localhost" in text
    assert "DNS:harbor-mac.local" in text
    assert "IP Address:127.0.0.1" in text
    assert "IP Address:192.168.1.42" in text

    # Subsequent call (even with a different DHCP LAN IP!) reuses the exact same cert & pin.
    cert_before = cert_path.read_bytes()
    key_before = key_path.read_bytes()
    cert2, key2, fp2 = tls.ensure_tls_identity(directory, lan_ip="192.168.1.99", local_host="other.local")
    assert (cert2, key2, fp2) == (cert_path, key_path, fp)
    assert cert_path.read_bytes() == cert_before
    assert key_path.read_bytes() == key_before


# ---- Strict RFC1918 LAN IPv4 validation ------------------------------------

@pytest.mark.parametrize("ip", [
    "10.0.0.1",
    "10.255.255.254",
    "172.16.0.1",
    "172.31.255.254",
    "192.168.0.1",
    "192.168.1.42",
])
def test_is_private_lan_ipv4_accepts_rfc1918(ip):
    assert tls.is_private_lan_ipv4(ip) is True


@pytest.mark.parametrize("ip", [
    "",
    None,
    "0.0.0.0",
    "::",
    "::1",
    "127.0.0.1",
    "169.254.1.1",
    "100.64.0.1",
    "100.127.255.254",
    "172.15.0.1",
    "172.32.0.1",
    "8.8.8.8",
    "1.1.1.1",
    "224.0.0.251",
    "192.168.01.1",
    "192.168.1.42 ",
    "not-an-ip",
])
def test_is_private_lan_ipv4_rejects_non_rfc1918(ip):
    assert tls.is_private_lan_ipv4(ip) is False


# ---- CLI serve transport binding guards ------------------------------------

def test_serve_lan_and_auto_refuse_wildcard_and_public_hosts(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    started = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, *a, **k: started.append(self.config.host))
    for transport in ("lan", "auto"):
        for bad_host in ("0.0.0.0", "::", "8.8.8.8", "192.168.1.50"):
            assert cli.main(["serve", "--transport", transport, "--host", bad_host]) == 2
    assert started == []


def test_serve_auto_binds_private_lan_with_tls_when_tailscale_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    monkeypatch.setattr(tls, "detect_lan_ipv4", lambda: "192.168.1.77")
    monkeypatch.setattr(tls, "local_bonjour_hostname", lambda: "harbor-mac.local")
    monkeypatch.setattr(tailscale, "tailscale_ipv4", lambda: None)
    monkeypatch.setattr(cli, "_computer_name", lambda: "Test Mac")

    captured = {}

    class FakeListener:
        def close(self):
            pass

    monkeypatch.setattr(socket, "create_server", lambda addr, **kw: (captured.setdefault("bound", addr), FakeListener())[1])

    def fake_run(self, *args, **kwargs):
        captured["host"] = self.config.host
        captured["port"] = self.config.port
        captured["ssl_certfile"] = self.config.ssl_certfile
        captured["ssl_keyfile"] = self.config.ssl_keyfile
        captured["runtime"] = cli.read_runtime()

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    assert cli.main(["serve", "--transport", "auto", "--port", "18799"]) == 0
    assert captured["bound"] == ("192.168.1.77", 18799)
    assert captured["host"] == "192.168.1.77"
    assert captured["ssl_certfile"].endswith("tls.crt")
    assert captured["ssl_keyfile"].endswith("tls.key")
    assert captured["runtime"]["transport"] == "lan"
    assert captured["runtime"]["scheme"] == "https"
    assert captured["runtime"]["host"] == "192.168.1.77"
    assert tls.is_valid_tls_fingerprint(captured["runtime"]["tls_fp"])
    # Runtime metadata is cleaned up on exit.
    assert cli.read_runtime() is None


# ---- Live HTTPS end-to-end handshake + pinned cert + HMAC ping + Bearer ----

def test_live_https_gateway_pinned_cert_ping_proof_and_hello(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    directory = tmp_path / "moe" / "phone_gateway"
    cert_path, key_path, expected_fp = tls.ensure_tls_identity(
        directory,
        lan_ip="192.168.1.42",
        local_host="harbor-mac.local",
    )

    store = DeviceStore(directory)
    token = new_token()
    store.add("Live TLS iPhone", token)

    def fake_upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/mode":
            return httpx.Response(200, json={"mode": "production"})
        return httpx.Response(404)

    gw_app = create_gateway_app(
        state=directory,
        transport=httpx.MockTransport(fake_upstream),
        mac_name="Live TLS Mac",
    )

    # Bind an ephemeral loopback port so there is zero chance of port collision.
    # Simulation QA's no-network sandbox refuses the bind; the regression gate runs
    # this file unsandboxed (UNSANDBOXED_SOCKET_TESTS in scripts/test_replay_failure_fixes.py).
    try:
        sock = socket.create_server(("127.0.0.1", 0), family=socket.AF_INET)
    except PermissionError as error:
        pytest.skip(f"loopback sockets unavailable here: {error}")
    port = sock.getsockname()[1]

    config = uvicorn.Config(
        gw_app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        proxy_headers=False,
        server_header=False,
        ws="none",
        ssl_keyfile=str(key_path),
        ssl_certfile=str(cert_path),
        ssl_version=ssl.PROTOCOL_TLS_SERVER,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()

    try:
        # Wait until the TLS listener accepts connections.
        deadline = time.monotonic() + 5.0
        peer_der = None
        probe_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        probe_ctx.check_hostname = False
        probe_ctx.verify_mode = ssl.CERT_NONE
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1.0) as raw:
                    with probe_ctx.wrap_socket(raw, server_hostname="localhost") as tls_sock:
                        peer_der = tls_sock.getpeercert(binary_form=True)
                        break
            except OSError:
                time.sleep(0.05)

        assert peer_der is not None, "TLS gateway did not accept a connection in time"
        # Verify exact leaf DER SHA-256 certificate pin!
        assert hashlib.sha256(peer_der).hexdigest() == expected_fp

        # Verify HTTPS requests using the pinned cert as trust anchor (like iOS PinnedTLSDelegate).
        client_ctx = ssl.create_default_context(cafile=str(cert_path))
        with httpx.Client(verify=client_ctx, base_url=f"https://127.0.0.1:{port}", timeout=5.0) as client:
            nonce = "0123456789abcdef" * 2
            ping = client.get("/phone/v1/ping", params={"nonce": nonce})
            assert ping.status_code == 200
            assert ping_proof(hash_token(token), nonce) in ping.json()["proofs"]

            unauth = client.get("/phone/v1/hello")
            assert unauth.status_code == 401

            hello = client.get("/phone/v1/hello", headers={"Authorization": f"Bearer {token}"})
            assert hello.status_code == 200
            body = hello.json()
            assert body["mac_name"] == "Live TLS Mac"
            assert body["backend"]["reachable"] is True
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        sock.close()


# ---- Pairing API LAN-only (no Tailscale) + strict 403 gateway-key guard ----

def test_pairing_api_lan_v2_without_tailscale_and_gateway_key_403(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    monkeypatch.setattr(credential_pipe, "_app_key", APP_KEY)
    monkeypatch.setattr(credential_pipe, "_app_launch", True)
    pairing_api.reset_state_for_tests()
    monkeypatch.setattr(pairing_api.cli, "_computer_name", lambda: "Adi's MacBook")
    monkeypatch.setattr(pairing_api, "_detect_lan_ipv4", lambda: "10.0.0.15")
    monkeypatch.setattr(pairing_api, "_local_bonjour_hostname", lambda: "adis-macbook.local")
    monkeypatch.setattr(
        tailscale,
        "status",
        lambda timeout=8.0: tailscale.TailscaleStatus(
            tailscale.NOT_INSTALLED,
            "Tailscale isn't installed.",
        ),
    )

    app = FastAPI()
    app.add_middleware(AppKeyGuard)
    app.include_router(pairing_api.router)
    gw_key = gateway_link.start_secret()
    app_headers = {APP_KEY_HEADER: APP_KEY}
    gw_headers = {GATEWAY_KEY_HEADER: gw_key}

    try:
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            status = client.get("/phone/pair/status", headers=app_headers).json()
            assert status["can_pair"] is True
            assert status["lan"]["available"] is True
            assert status["lan"]["ip"] == "10.0.0.15"
            assert status["lan"]["host"] == "adis-macbook.local"
            assert status["tailscale"]["state"] == "not_installed"

            for transport in ("auto", "lan"):
                resp = client.post(
                    "/phone/pair/start",
                    headers=app_headers,
                    json={"name": f"Phone-{transport}", "transport": transport},
                )
                assert resp.status_code == 200
                data = resp.json()
                assert data["transport"] == "lan"
                assert data["scheme"] == "https"
                assert tls.is_valid_tls_fingerprint(data["tls_fp"])
                parsed = urlparse(data["qr_payload"])
                assert parsed.scheme == "harbor-pair"
                assert parsed.netloc == "v2"
                qs = parse_qs(parsed.query)
                assert qs["lan_ip"] == ["10.0.0.15"]
                assert qs["lan_host"] == ["adis-macbook.local"]
                assert qs["tls_fp"] == [data["tls_fp"]]
                assert qs["device_id"] == [data["device_id"]]
                assert "host" not in qs and "ip" not in qs

            # Phone gateway key MUST remain strictly 403-rejected on all pairing/device routes.
            for method, path in (
                ("GET", "/phone/pair/status"),
                ("POST", "/phone/pair/start"),
                ("GET", "/phone/devices"),
                ("DELETE", "/phone/devices/deadbeef"),
            ):
                assert not is_gateway_route(method, path)
                assert client.request(method, path, headers=gw_headers).status_code == 403
    finally:
        pairing_api.reset_state_for_tests()
