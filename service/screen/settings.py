"""The app-control switch, and the names of the apps Harbor may use.

Off by default. On, Harbor offers `use_app` to the local model; off, the tool is
not offered at all and refuses if it is called anyway.

The file is `<Harbor home>/app_control/settings.json`, owner-only and replaced
atomically. Reads are strict: only a real JSON `true` turns it on, so a
hand-edited "true" string, a 1 or a broken file all read as off.

Which apps Harbor may use is not kept here. The first-use card's "Always allow"
is a standing grant for `use_app` scoped to the app's bundle id
(service/safety/grants.py), so Settings' permission list shows and removes it like
any other. This file only remembers each allowed app's display name, for the
settings card. Turning the switch off forgets every allowed app.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from service import paths

TOOL = "use_app"
OFF_REASON = "App control is off. Turn it on in Settings."


def _path() -> Path:
    return paths.moe_dir() / "app_control" / "settings.json"


def _read() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(value: dict) -> None:
    """Atomic and owner-only: a reader sees the old file or the new one."""
    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    paths.private_write_bytes(path, json.dumps(value).encode("utf-8"))


def enabled() -> bool:
    return _read().get("enabled") is True


def _names() -> dict[str, str]:
    stored = _read().get("names")
    if not isinstance(stored, dict):
        return {}
    return {k: v for k, v in stored.items() if isinstance(k, str) and isinstance(v, str)}


def _allowed_scopes() -> list[str]:
    """The bundle ids a standing "Always allow" for use_app covers, in the order given."""
    from service.safety import grants
    entry = grants.all_grants().get(TOOL) or {}
    rules = entry.get("allow") if isinstance(entry, dict) else None
    scopes: list[str] = []
    for rule in rules or ():
        scope = rule.get("scope") if isinstance(rule, dict) else None
        if isinstance(scope, str) and scope and scope not in scopes:
            scopes.append(scope)
    return scopes


def app_verdict(bundle_id: str) -> str | None:
    """"allow" when the person said "Always allow" for this app, "deny" when they
    blocked it (or blocked use_app as a whole), else None. Only an exact
    per-app allow counts; nothing tool-wide can allow every app."""
    from service.safety import grants
    if grants.check(TOOL, {"bundle_id": bundle_id}) == "deny":
        return "deny"
    return "allow" if bundle_id and bundle_id in _allowed_scopes() else None


def remember_name(bundle_id: str, name: str) -> None:
    """Keep the display name of an app the person allowed for good."""
    if not bundle_id or not name:
        return
    data = _read()
    names = _names()
    if names.get(bundle_id) == name:
        return
    names[bundle_id] = name[:80]
    _write({"enabled": data.get("enabled") is True, "names": names})


def apps() -> list[dict[str, str]]:
    names = _names()
    return [{"bundle_id": scope, "name": names.get(scope) or scope} for scope in _allowed_scopes()]


def forget_apps() -> None:
    """Forget every app allowed for good. A block the person set stays."""
    from service.safety import grants
    for scope in _allowed_scopes():
        grants.revoke(TOOL, scope)
    data = _read()
    if data.get("names"):
        _write({"enabled": data.get("enabled") is True, "names": {}})


def save(*, enabled: bool) -> dict:
    """Turn app control on or off. Off forgets every allowed app."""
    if type(enabled) is not bool:
        raise ValueError("enabled must be true or false")
    if not enabled:
        forget_apps()
    _write({"enabled": enabled, "names": _names() if enabled else {}})
    sync_availability()
    return state()


def state() -> dict:
    return {"enabled": enabled(), "apps": apps()}


def unavailable_reason() -> str:
    return "" if enabled() else OFF_REASON


def sync_availability() -> str:
    """Hide or offer use_app at once, so the switch needs no restart. On Linux it
    stays hidden whatever the switch says."""
    from service import hostplatform
    from service.tools.registry import REGISTRY
    reason = unavailable_reason()
    tool = REGISTRY.get(TOOL)
    if tool is not None:
        tool.unavailable_reason = hostplatform.mac_only_reason(TOOL) or reason
    return reason
