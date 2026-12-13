"""On-disk state for the gateway: the state directory and the paired-device list.

Everything here is private to the user: directory 0700, files 0600, and every
write goes through a temp file plus os.replace so a crash never leaves a half
written devices.json. Only the SHA-256 of a device token is ever stored.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from service.paths import moe_dir


class StoreError(Exception):
    """A state-directory problem the CLI should report plainly."""


def state_dir(create: bool = True) -> Path:
    # Beside the link key (service/gateway_link.py) and under the folder the tool
    # sandbox and safety policy guard: HARBOR_HOME, else ~/.moe.
    path = moe_dir() / "phone_gateway"
    if create:
        ensure_private_dir(path)
    return path


def ensure_private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write `data` to `path` atomically with mode 0600."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_bytes(path, (json.dumps(value, indent=2, sort_keys=True) + "\n").encode())


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


PING_PROOF_LABEL = b"harbor-phone-ping-v1:"


def ping_proof(token_sha256: str, nonce: str) -> str:
    """HMAC-SHA256 over the ping nonce, keyed by the raw SHA-256 of the device token.

    The phone computes the same value from its token, so a gateway that answers
    with it proves it holds the pairing without ever seeing the token.
    """
    key = bytes.fromhex(token_sha256)
    return hmac.new(key, PING_PROOF_LABEL + nonce.encode("ascii"), hashlib.sha256).hexdigest()


def new_token() -> str:
    """32 random bytes, base64url without padding (43 characters)."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


MAX_NAME_LEN = 64
LAST_SEEN_INTERVAL_S = 60.0
# A paired phone that has not been used for this long must be paired again. Each
# authenticated request refreshes last_seen, so a phone in use never expires.
IDLE_EXPIRY_S = 90 * 24 * 3600.0
_wall = time.time


def _parse_iso(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def idle_expired(device: dict[str, Any], now: float | None = None) -> bool:
    """Whether the device's token has gone unused for IDLE_EXPIRY_S: judged on
    last_seen, or created_at for a phone never used. A record with neither
    readable counts as used now, so no phone is signed out by a file it predates.
    A phone paired from a settings screen also has `claim_by`: one that never connected
    by then is refused, whether or not anything came to remove it."""
    claim_by = device.get("claim_by")
    if (device.get("last_seen") is None and isinstance(claim_by, (int, float))
            and not isinstance(claim_by, bool) and (_wall() if now is None else now) > claim_by):
        return True
    seen = _parse_iso(device.get("last_seen"))
    if seen is None:
        seen = _parse_iso(device.get("created_at"))
    if seen is None:
        return False
    return (_wall() if now is None else now) - seen > IDLE_EXPIRY_S


def clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME_LEN or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise StoreError(f"device name must be 1..{MAX_NAME_LEN} printable characters")
    return name


class DeviceStore:
    """devices.json: a list of {id, name, token_sha256, created_at, last_seen}.

    The CLI and the running server share the file, so reads re-check the file's
    stat signature and reload when another process changed it (a revoke takes
    effect on the next request without restarting the server).
    """

    def __init__(self, directory: Path):
        self.directory = directory
        self.path = directory / "devices.json"
        self._lock = threading.Lock()
        self._sig: tuple[int, int] | None = None
        self._cache: list[dict[str, Any]] = []
        self._touched: dict[str, float] = {}

    # -- reading ----------------------------------------------------------
    def _read_file(self) -> list[dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise StoreError(f"cannot read {self.path}: {exc}") from exc
        if not isinstance(raw, list):
            raise StoreError(f"{self.path} is not a JSON list")
        return [item for item in raw
                if isinstance(item, dict) and isinstance(item.get("id"), str)
                and isinstance(item.get("token_sha256"), str)]

    def devices(self) -> list[dict[str, Any]]:
        with self._lock:
            try:
                st = self.path.stat()
                sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
            except FileNotFoundError:
                sig = None
            if sig is None or sig != self._sig:
                try:
                    self._cache = self._read_file()
                except StoreError:
                    # A corrupt file fails closed: nobody authenticates.
                    self._cache = []
                self._sig = sig
            return [dict(d) for d in self._cache]

    def match(self, token_hash: str, now: float | None = None) -> dict[str, Any] | None:
        """Constant-time compare against every stored hash (no early exit). A token
        unused for IDLE_EXPIRY_S matches nothing."""
        found = None
        probe = token_hash.encode("ascii")
        for device in self.devices():
            stored = str(device.get("token_sha256", "")).encode("utf-8", "replace")
            if hmac.compare_digest(probe, stored) and found is None:
                found = device
        if found is not None and idle_expired(found, now):
            return None
        return found

    def ping_proofs(self, nonce: str, now: float | None = None) -> list[str]:
        """One proof per paired device still in use, sorted so the order says nothing
        about pairing order."""
        proofs = []
        for device in self.devices():
            if idle_expired(device, now):
                continue
            try:
                proofs.append(ping_proof(device["token_sha256"], nonce))
            except ValueError:  # a hand-edited, non-hex hash simply proves nothing
                continue
        return sorted(proofs)

    # -- writing ----------------------------------------------------------
    def _save(self, devices: list[dict[str, Any]]) -> None:
        ensure_private_dir(self.directory)
        atomic_write_json(self.path, devices)
        self._sig = None  # force a reload on the next read

    @contextlib.contextmanager
    def _exclusive(self):
        """Thread lock plus an flock on a sibling lock file, so the server and the CLI
        (`pair`, `revoke`) never interleave a read-modify-write of devices.json."""
        with self._lock:
            ensure_private_dir(self.directory)
            fd = os.open(self.directory / "devices.lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)

    def add(self, name: str, token: str, *, claim_by: float | None = None) -> dict[str, Any]:
        name = clean_name(name)
        with self._exclusive():
            devices = self._read_file()
            used = {d["id"] for d in devices}
            device_id = secrets.token_hex(4)
            while device_id in used:
                device_id = secrets.token_hex(4)
            device = {"id": device_id, "name": name, "token_sha256": hash_token(token),
                      "created_at": now_iso(), "last_seen": None}
            if claim_by is not None:
                device["claim_by"] = claim_by
            devices.append(device)
            self._save(devices)
            return dict(device)

    def revoke(self, device_id: str) -> bool:
        with self._exclusive():
            devices = self._read_file()
            kept = [d for d in devices if d["id"] != device_id]
            if len(kept) == len(devices):
                return False
            self._save(kept)
            return True

    def due_for_touch(self, device_id: str, clock=time.monotonic) -> bool:
        with self._lock:
            last = self._touched.get(device_id)
            return last is None or clock() - last >= LAST_SEEN_INTERVAL_S

    def touch(self, device_id: str, clock=time.monotonic) -> bool:
        """Record last_seen, at most once a minute per device. True if written."""
        now = clock()
        with self._exclusive():
            last = self._touched.get(device_id)
            if last is not None and now - last < LAST_SEEN_INTERVAL_S:
                return False
            self._touched[device_id] = now
            devices = self._read_file()  # fresh read: never resurrect a revoked device
            for device in devices:
                if device["id"] == device_id:
                    device["last_seen"] = now_iso()
                    self._save(devices)
                    return True
            return False
