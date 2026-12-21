"""Per-device end-to-end encryption keys & identity for iCloud Private DB relay.

Security invariants:
- `icloud_keys.json` and `icloud_identity.json` live inside the private `0o700`
  phone gateway directory with strict `0o600` atomic writes and flock serialization.
- Each paired device gets its own random 256-bit symmetric key (`ck_key`: 32 random
  bytes, base64url without padding, 43 ASCII chars).
- Keys are returned ONCE inside `harbor-pair://v2?...` QR codes and served ONLY on
  the AppKeyGuard-protected loopback endpoint `GET /phone/icloud/keys` (strictly
  403-blocked from phone gateway keys).
- Revoking a device (`DELETE /phone/devices/{id}`, CLI `revoke`, or unclaimed TTL
  expiry sweep) deletes its E2E key immediately.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from .store import (
    DeviceStore,
    StoreError,
    atomic_write_json,
    ensure_private_dir,
    idle_expired,
    new_token,
    now_iso,
)

DEFAULT_ICLOUD_CONTAINER = "iCloud.com.harbor.assistant"
DEFAULT_ICLOUD_ZONE = "HarborPhoneRelayZone"

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_IDENTITY_LOCK = threading.Lock()


def is_valid_ck_key(value: Any) -> bool:
    """True when `value` is a 43-char unpadded base64url encoding of exactly 32 bytes."""
    if not isinstance(value, str) or not _KEY_RE.fullmatch(value):
        return False
    try:
        raw = base64.urlsafe_b64decode(value + "=")
    except (ValueError, TypeError):
        return False
    return len(raw) == 32


def is_valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID_RE.fullmatch(value))


def _read_identity_file(path: Path) -> str | None:
    try:
        raw = json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    mac_id = raw.get("mac_id")
    return mac_id if is_valid_id(mac_id) else None


def read_mac_id(directory: Path) -> str | None:
    """Return the persisted `mac_id` if present, without creating any files."""
    return _read_identity_file(directory / "icloud_identity.json")


def ensure_mac_id(directory: Path) -> str:
    """Persist and return a stable UUIDv4 `mac_id` for this Mac in `icloud_identity.json` (0600)."""
    path = directory / "icloud_identity.json"
    with _IDENTITY_LOCK:
        ensure_private_dir(directory)
        fd = os.open(directory / "icloud_identity.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            existing = _read_identity_file(path)
            if existing is not None:
                return existing
            mac_id = str(uuid.uuid4())
            atomic_write_json(path, {"mac_id": mac_id, "created_at": now_iso()})
            return mac_id
        finally:
            os.close(fd)


class ICloudKeyStore:
    """Manages per-device 256-bit E2E keys in `icloud_keys.json` (0o600, flock-safe)."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.path = directory / "icloud_keys.json"
        self._lock = threading.Lock()

    def _read_file(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise StoreError(f"cannot read {self.path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise StoreError(f"{self.path} is not a JSON object")
        cleaned: dict[str, dict[str, Any]] = {}
        for dev_id, entry in raw.items():
            if not is_valid_id(dev_id) or not isinstance(entry, dict):
                continue
            key = entry.get("key")
            if is_valid_ck_key(key):
                cleaned[dev_id] = {
                    "key": key,
                    "created_at": entry.get("created_at") if isinstance(entry.get("created_at"), str) else None,
                }
        return cleaned

    def _save(self, entries: dict[str, dict[str, Any]]) -> None:
        ensure_private_dir(self.directory)
        atomic_write_json(self.path, entries)

    @contextlib.contextmanager
    def _exclusive(self):
        with self._lock:
            ensure_private_dir(self.directory)
            fd = os.open(self.directory / "icloud_keys.lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)

    def create_key(self, device_id: str) -> str:
        """Mint a fresh 32-byte base64url E2E key for `device_id`, persist with 0o600, and return it."""
        if not is_valid_id(device_id):
            raise StoreError("invalid device_id for iCloud key")
        key = new_token()
        with self._exclusive():
            entries = self._read_file()
            entries[device_id] = {"key": key, "created_at": now_iso()}
            self._save(entries)
        return key

    def get_key(
        self,
        device_id: str,
        *,
        store: DeviceStore | None = None,
        now: float | None = None,
    ) -> str | None:
        """Return the E2E key for a non-revoked, non-expired device, or None."""
        if not is_valid_id(device_id):
            return None
        try:
            with self._lock:
                entries = self._read_file()
        except StoreError:
            return None
        entry = entries.get(device_id)
        if not entry:
            return None
        key = entry.get("key")
        if not is_valid_ck_key(key):
            return None
        device_store = store
        if device_store is None and (self.directory / "devices.json").exists():
            device_store = DeviceStore(self.directory)
        if device_store is not None:
            by_id = {d["id"]: d for d in device_store.devices()}
            device = by_id.get(device_id)
            if device is None or idle_expired(device, now=now):
                return None
        return key

    def revoke(self, device_id: str) -> bool:
        """Immediately delete the E2E key for `device_id`."""
        if not is_valid_id(device_id):
            return False
        if not self.path.exists():
            return False
        with self._exclusive():
            try:
                entries = self._read_file()
            except StoreError:
                entries = {}
            if device_id not in entries:
                return False
            entries.pop(device_id, None)
            self._save(entries)
            return True

    def list_active_keys(
        self,
        store: DeviceStore,
        *,
        now: float | None = None,
    ) -> dict[str, str]:
        """Return `{device_id: ck_key}` for all active, non-expired paired devices."""
        try:
            with self._lock:
                entries = self._read_file()
        except StoreError:
            return {}
        active: dict[str, str] = {}
        for device in store.devices():
            if idle_expired(device, now=now):
                continue
            dev_id = device["id"]
            entry = entries.get(dev_id)
            if entry and is_valid_ck_key(entry.get("key")):
                active[dev_id] = entry["key"]
        return active


def icloud_relay_config(
    directory: Path,
    *,
    store: DeviceStore | None = None,
    now: float | None = None,
    container: str = DEFAULT_ICLOUD_CONTAINER,
) -> dict[str, Any]:
    """Return non-secret iCloud Private DB relay configuration and active device count."""
    device_store = store if store is not None else DeviceStore(directory)
    active = ICloudKeyStore(directory).list_active_keys(device_store, now=now)
    return {
        "container": container,
        "mac_id": read_mac_id(directory),
        "zone": DEFAULT_ICLOUD_ZONE,
        "active_device_count": len(active),
    }
