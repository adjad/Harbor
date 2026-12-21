"""Tests for Item 2: macOS paired browser-link support and approval-gated browser_policy."""
from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from service import build_features, hostplatform, paths
from service.browser.link import pairings, turn
from service.safety import browser_policy


def test_turn_available_and_opened_on_macos_when_enabled(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setenv("HARBOR_BROWSER_LINK", "1")
    build_features.reset_for_tests()
    try:
        assert turn.available() is True
        with turn.opened(by_person=True):
            assert turn._turn.get() is not None
            assert turn._turn.get().open is True
        assert turn._turn.get() is None
    finally:
        build_features.reset_for_tests()


def test_turn_disabled_when_flag_unset(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.delenv("HARBOR_BROWSER_LINK", raising=False)
    build_features.reset_for_tests()
    try:
        assert turn.available() is False
        with turn.opened(by_person=True):
            assert turn._turn.get() is None
    finally:
        build_features.reset_for_tests()


def test_safari_web_extension_origin_and_macos_key_store(monkeypatch, tmp_path):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(paths, "moe_dir", lambda: tmp_path)

    safari_origin = "safari-web-extension://A1B2C3D4-E5F6-4789-ABCD-0123456789EF"
    assert pairings.ORIGIN.fullmatch(safari_origin) is not None
    assert pairings.secrets_status()["state"] == "ready"

    pid = "a" * 32
    raw_key = bytes.fromhex("11" * 32)
    added = pairings.add(pid, "Safari", safari_origin, raw_key)
    assert added.origin == safari_origin
    assert pairings.key(pid, safari_origin) == raw_key

    keys_file = tmp_path / "browser_link_keys.json"
    assert keys_file.is_file()
    assert (os.stat(keys_file).st_mode & 0o777) == 0o600

    pairings.remove(pid)
    assert pairings.key(pid, safari_origin) is None
    assert pairings.listed() == []


@pytest.mark.parametrize("bad_url", [
    "file:///etc/passwd",
    "chrome://settings",
    "safari-web-extension://1234",
    "http://127.0.0.1:8765/mode",
    "http://localhost:8000/v1/models",
    "http://[::1]:8765/",
    "http://[::ffff:127.0.0.1]:8765/",
    "http://192.168.1.8:8000/",
    "http://169.254.169.254/latest/meta-data/",
    "https://user:pass@example.com/",
    "https://internal.local/admin",
])
def test_browser_policy_blocks_local_and_private_urls(bad_url):
    assert browser_policy.is_public_http_url(bad_url) is False
    v_read = browser_policy.evaluate_browser_call("read_browser_page", {"url": bad_url})
    assert v_read.tier == "deny"
    v_act = browser_policy.evaluate_browser_call("browser_action", {"do": "open", "url": bad_url})
    assert v_act.tier == "deny"


def test_browser_policy_taints_reads_and_gates_commits_and_passwords():
    # Reading a public page is allowed and taints the turn as untrusted.
    v_read = browser_policy.evaluate_browser_call("read_browser_page", {"url": "https://example.com/article"})
    assert v_read.tier == "allow"
    assert v_read.taints_untrusted is True

    # Navigating after a private read always requires non-grantable CONFIRM.
    v_nav = browser_policy.evaluate_browser_call(
        "browser_action",
        {"do": "open", "url": "https://example.com/?q=leak"},
        private_read_in_turn=True,
    )
    assert v_nav.tier == "confirm"
    assert v_nav.grantable is False

    # Typing into password / OTP fields is denied outright.
    v_pw = browser_policy.evaluate_browser_call(
        "browser_action",
        {"do": "type", "field_type": "password", "label": "Account Password", "text": "hunter2"},
    )
    assert v_pw.tier == "deny"

    v_otp = browser_policy.evaluate_browser_call(
        "browser_action",
        {"do": "type", "label": "6-digit 2FA OTP code", "text": "123456"},
    )
    assert v_otp.tier == "deny"

    # Submit / Purchase / Login clicks always require non-grantable CONFIRM.
    v_buy = browser_policy.evaluate_browser_call(
        "browser_action",
        {"do": "click", "label": "Complete Purchase", "submits": True},
    )
    assert v_buy.tier == "confirm"
    assert v_buy.grantable is False


def test_redact_browser_snapshot_strips_passwords_and_auth_headers():
    snap = {
        "text": "Debug output Authorization: Bearer sk-secret-123 and Cookie: sid=xyz\nNormal text",
        "elements": [
            {"ref": "e1", "kind": "field", "input_type": "password", "label": "Password", "value": "topsecret"},
            {"ref": "e2", "kind": "field", "input_type": "text", "label": "Search", "value": "weather"},
        ],
    }
    redacted = browser_policy.redact_browser_snapshot(snap)
    assert "sk-secret-123" not in redacted["text"]
    assert "sid=xyz" not in redacted["text"]
    assert "Normal text" in redacted["text"]
    assert "value" not in redacted["elements"][0]
    assert redacted["elements"][0]["redacted"] is True
    assert redacted["elements"][1]["value"] == "weather"
