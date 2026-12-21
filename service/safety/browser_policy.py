"""Dedicated policy rules for Harbor's paired browser (service/browser/link).

Kept as an isolated submodule so browser-action safety checks stay cleanly
separated from the core policy engine:
- Read-only page reads are allowed and always taint the active turn as untrusted.
- Navigation to non-public / loopback / private addresses is denied.
- Navigation after a private read in the same turn requires CONFIRM (blocking
  URL-query exfiltration of Mail/Messages/local files).
- Stateful actions (click/type/select/submit) ALWAYS require CONFIRM with
  grantable=False; typing into password or credential fields is denied outright.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

_SENSITIVE_FIELD_RE = re.compile(
    r"\b(?:password|passwd|passcode|pin|otp|2fa|mfa|totp|cvv|cvc|card\s*number|"
    r"credit\s*card|ssn|social\s*security|routing\s*number|secret\s*key|api\s*key)\b",
    re.I,
)

_COMMIT_LABEL_RE = re.compile(
    r"\b(?:submit|send|post|publish|buy|order|pay|purchase|checkout|check\s*out|"
    r"book|confirm|delete|remove|cancel\s*subscription|transfer|donate|subscribe|"
    r"approve|authorize|authorise|log\s*in|login|sign\s*in|sign\s*up|register|grant)\b",
    re.I,
)

_PRIVATE_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
    ".lan",
    ".intranet",
)

_HEADER_SECRET_RE = re.compile(
    r"(?i)\b(authorization\s*:\s*(?:bearer|basic)\s+[^\s,;\"']+|"
    r"(?:set-)?cookie\s*:\s*[^\r\n]+)"
)


@dataclass(frozen=True)
class BrowserPolicyVerdict:
    tier: str               # "allow" | "confirm" | "deny"
    reason: str
    grantable: bool = False
    taints_untrusted: bool = False


def is_public_http_url(url: str) -> bool:
    """Return True iff `url` is an http(s) URL pointing to a public hostname (no loopback/private IP)."""
    if not isinstance(url, str) or not url or len(url) > 4000:
        return False
    if any(ord(c) <= 0x20 or c in ("\x7f", "\\") for c in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    if "@" in parts.netloc:
        return False
    host = (parts.hostname or "").rstrip(".").lower()
    if not host or host == "localhost" or host.endswith(_PRIVATE_SUFFIXES):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            if not ip.ipv4_mapped.is_global:
                return False
    except ValueError:
        if "." not in host:
            return False
    return True


def is_sensitive_field(args: dict[str, Any]) -> bool:
    """Detect password/OTP/payment/secret inputs by field type or label."""
    field_type = str(args.get("field_type") or args.get("input_type") or "").strip().lower()
    if field_type == "password":
        return True
    label = str(args.get("label") or args.get("field") or args.get("target") or "")
    return bool(_SENSITIVE_FIELD_RE.search(label))


def is_commit_action(args: dict[str, Any]) -> bool:
    """Detect submit/purchase/auth/delete actions by flag or visible label."""
    if args.get("submits") is True:
        return True
    label = str(args.get("label") or args.get("target") or "")
    return bool(_COMMIT_LABEL_RE.search(label))


def evaluate_browser_call(
    tool_name: str,
    args: dict[str, Any] | None = None,
    *,
    private_read_in_turn: bool = False,
    untrusted_read_in_turn: bool = False,
) -> BrowserPolicyVerdict:
    """Evaluate a paired-browser tool call under Harbor's approval-gated rules."""
    a = args if isinstance(args, dict) else {}

    if tool_name == "read_browser_page":
        url = a.get("url")
        if isinstance(url, str) and url.strip() and not is_public_http_url(url.strip()):
            return BrowserPolicyVerdict(
                tier="deny",
                reason="Harbor only reads public http(s) pages in the paired browser.",
                grantable=False,
                taints_untrusted=False,
            )
        return BrowserPolicyVerdict(
            tier="allow",
            reason="reading a page in your paired browser",
            grantable=False,
            taints_untrusted=True,
        )

    if tool_name == "browser_action":
        action = str(a.get("do") or a.get("action") or "").strip().lower()
        url = a.get("url")
        if isinstance(url, str) and url.strip() and not is_public_http_url(url.strip()):
            return BrowserPolicyVerdict(
                tier="deny",
                reason="That address is local or private; Harbor refuses to open it in the browser.",
                grantable=False,
            )
        if action in ("type", "fill", "enter") and is_sensitive_field(a):
            return BrowserPolicyVerdict(
                tier="deny",
                reason="Harbor never types into password, OTP, or payment fields; enter it by hand.",
                grantable=False,
            )
        if action in ("open", "navigate", "goto"):
            if private_read_in_turn:
                return BrowserPolicyVerdict(
                    tier="confirm",
                    reason="Confirm opening this URL after reading private information in this turn.",
                    grantable=False,
                )
            if untrusted_read_in_turn:
                return BrowserPolicyVerdict(
                    tier="confirm",
                    reason="Confirm navigating to a URL suggested after reading untrusted content.",
                    grantable=False,
                )
            return BrowserPolicyVerdict(
                tier="confirm",
                reason="Confirm opening this page in your browser.",
                grantable=False,
            )
        if is_commit_action(a):
            return BrowserPolicyVerdict(
                tier="confirm",
                reason="Confirm this browser commit action (submit/purchase/auth/delete).",
                grantable=False,
            )
        return BrowserPolicyVerdict(
            tier="confirm",
            reason="Confirm this action in your paired browser.",
            grantable=False,
        )

    return BrowserPolicyVerdict(
        tier="confirm",
        reason="Confirm browser tool action.",
        grantable=False,
    )


def redact_browser_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Defense-in-depth scrubbing of password field values and auth/cookie headers."""
    out = dict(snapshot)
    if isinstance(out.get("text"), str):
        out["text"] = _HEADER_SECRET_RE.sub("[REDACTED_CREDENTIAL_HEADER]", out["text"])
    elements = out.get("elements")
    if isinstance(elements, list):
        cleaned = []
        for elem in elements:
            if not isinstance(elem, dict):
                continue
            item = dict(elem)
            if str(item.get("input_type") or item.get("field_type") or "").lower() == "password":
                item.pop("value", None)
                item["redacted"] = True
            elif isinstance(item.get("value"), str) and is_sensitive_field(item):
                item["value"] = "[REDACTED]"
                item["redacted"] = True
            cleaned.append(item)
        out["elements"] = cleaned
    return out
