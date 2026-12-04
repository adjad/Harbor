"""Harbor's encrypted vault, as the service sees it.

When the vault is on, ~/.moe is the mount point of an AES-256 encrypted APFS
sparse bundle that the app unlocks at launch with a random 256-bit key kept in the
Keychain, and locks at quit (app/Sources/HarborApp/HarborVault.swift; design in
docs/vault.md). The service never touches the key or the image. It only:

- refuses to start while the vault is on but not unlocked, so nothing is ever
  written in plain text into the empty mount-point folder under the image
  (``require_unlocked_or_exit``, exit status ``LOCKED_EXIT``);
- finds the bundled engine (its models are tens of GB and not personal data),
  which lives outside the vault while it is on (``engine_dir``).

The state file sits outside ~/.moe so it can be read while the vault is locked:
``~/Library/Application Support/Harbor/Vault/vault.json``. The app writes it; the
service only reads it. A HARBOR_HOME override (tests, the QA sandbox) is never
the vault, so none of this applies to it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

SCHEMA_VERSION = 1
# service/harbor_reset.REFUSED_EXIT is 75; BackendManager.swift maps this one.
LOCKED_EXIT = 76
MARKER = ".harbor-vault"
_STATES = {"migrating", "active"}


def support_dir(user_home: Path | None = None) -> Path:
    return (user_home or Path.home()) / "Library" / "Application Support" / "Harbor" / "Vault"


def state_path(user_home: Path | None = None) -> Path:
    return support_dir(user_home) / "vault.json"


def read_state(user_home: Path | None = None) -> dict | None:
    """The app's vault record, or None when the vault is off (no file).

    A file that exists but cannot be read or does not parse is returned as
    ``{"state": "unreadable"}``: it must stop the service, never count as off."""
    path = state_path(user_home)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return {"state": "unreadable"}
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        return {"state": "unreadable"}
    if (not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION
            or value.get("state") not in _STATES or not isinstance(value.get("mountpoint"), str)):
        return {"state": "unreadable"}
    return value


def applies() -> bool:
    """The vault only ever holds the real ~/.moe, never a HARBOR_HOME override."""
    return not os.environ.get("HARBOR_HOME")


def is_unlocked(state: dict, user_home: Path | None = None) -> bool:
    """The vault's volume is mounted on ~/.moe and carries the vault's marker."""
    home = (user_home or Path.home()) / ".moe"
    if state.get("state") != "active" or Path(state["mountpoint"]) != home:
        return False
    try:
        return os.path.ismount(home) and (home / MARKER).is_file()
    except OSError:
        return False


def locked_reason(user_home: Path | None = None) -> str | None:
    """Why the service must not start now, or None."""
    if not applies():
        return None
    state = read_state(user_home)
    if state is None:
        return None
    if state["state"] == "unreadable":
        return "Harbor's vault record can't be read"
    if state["state"] == "migrating":
        return "Harbor is still moving its data into the vault"
    if not is_unlocked(state, user_home):
        return "Harbor's encrypted vault is locked"
    return None


def require_unlocked_or_exit(user_home: Path | None = None) -> None:
    """service/main.py's first check: never write user data outside an unlocked vault."""
    reason = locked_reason(user_home)
    if reason:
        print(f"Harbor's service is not starting: {reason}. Quit and reopen Harbor to unlock it.",
              file=sys.stderr, flush=True)
        raise SystemExit(LOCKED_EXIT)


def engine_dir(default: Path, user_home: Path | None = None) -> Path:
    """Where the bundled engine's data lives: outside the vault while it is on."""
    if not applies():
        return default
    state = read_state(user_home)
    engine = state.get("engine") if state else None
    if isinstance(engine, str) and engine.startswith("/") and state.get("state") == "active":
        return Path(engine)
    return default
