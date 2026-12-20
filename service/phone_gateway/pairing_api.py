"""Mac-app-only pairing & paired-device management endpoints (AppKeyGuard-only).

Mounted in `service/main.py` on loopback `127.0.0.1:8765`.
These routes are strictly excluded from `service/gateway_link.py:GATEWAY_ROUTES`
(and explicitly denied in `is_gateway_route`), so a phone-gateway credential
always receives 403 here.

Security invariants:
- Pairing tokens (32 random bytes, base64url) are generated strictly in memory,
  returned ONCE from `POST /phone/pair/start` inside the `harbor-pair://v1?...`
  QR payload, and NEVER persisted, logged, or returned by `GET /phone/pair/status`.
- `DeviceStore` stores only the SHA-256 hash plus a 120-second `claim_by` TTL
  for unclaimed pairings; expired unclaimed pairings are rejected by the gateway
  immediately via `store.idle_expired()` and swept automatically.
- `DELETE /phone/devices/{device_id}` revokes the device in `devices.json`
  atomically; `DeviceStore.devices()` checks stat metadata on every request, so
  the phone gateway rejects the revoked token on the very next request.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from service import gateway_link
from . import DEFAULT_PORT
from . import __main__ as cli
from . import tailscale
from .store import DeviceStore, StoreError, clean_name, idle_expired, new_token, state_dir

router = APIRouter(prefix="/phone", tags=["phone-pairing"])

PAIR_TTL_SECONDS = 120.0
_TAILSCALE_CACHE_SECONDS = 10.0
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")

_wall = time.time
_lock = threading.RLock()
# Non-secret metadata only: never store raw tokens or QR payloads here.
_active_pairing: dict[str, Any] | None = None
_pending_expirations: dict[str, float] = {}
_ts_cache: dict[str, Any] = {"at": 0.0, "status": None}
_sweep_timer: threading.Timer | None = None


def reset_state_for_tests() -> None:
    """Clear in-memory pairing/status caches and cancel any pending sweep timer."""
    global _active_pairing, _sweep_timer
    with _lock:
        if _sweep_timer is not None:
            _sweep_timer.cancel()
            _sweep_timer = None
        _active_pairing = None
        _pending_expirations.clear()
        _ts_cache["at"] = 0.0
        _ts_cache["status"] = None


def _detect_lan_ipv4() -> str | None:
    """Best-effort local RFC1918 IPv4 without making any outbound connection."""
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return None
    for info in infos:
        raw = info[4][0]
        try:
            addr = ipaddress.IPv4Address(raw)
        except ValueError:
            continue
        if addr.is_loopback or addr.is_link_local or addr in _TAILSCALE_V4:
            continue
        if addr.is_private:
            return str(addr)
    return None


def _tailscale_status(*, refresh: bool = False) -> tailscale.TailscaleStatus:
    now = _wall()
    with _lock:
        cached = _ts_cache.get("status")
        at = float(_ts_cache.get("at") or 0.0)
        if not refresh and cached is not None and (now - at) < _TAILSCALE_CACHE_SECONDS:
            return cached
    fresh = tailscale.status()
    with _lock:
        _ts_cache["status"] = fresh
        _ts_cache["at"] = _wall()
    return fresh


def sweep_expired(now: float | None = None) -> int:
    """Revoke unclaimed pairings whose 120s TTL has elapsed."""
    global _active_pairing
    now_ts = _wall() if now is None else now
    removed = 0
    with _lock:
        directory = state_dir(create=False)
        store = DeviceStore(directory)
        devices = store.devices()
        by_id = {d["id"]: d for d in devices}

        # Check both in-memory pending map and on-disk claim_by records.
        candidates: dict[str, float] = dict(_pending_expirations)
        for device in devices:
            claim_by = device.get("claim_by")
            if (device.get("last_seen") is None
                    and isinstance(claim_by, (int, float))
                    and not isinstance(claim_by, bool)):
                candidates[device["id"]] = float(claim_by)

        for device_id, expires_at in list(candidates.items()):
            device = by_id.get(device_id)
            if device is None or device.get("last_seen") is not None:
                _pending_expirations.pop(device_id, None)
                continue
            if now_ts >= expires_at:
                try:
                    if store.revoke(device_id):
                        removed += 1
                except (StoreError, OSError):
                    continue
                _pending_expirations.pop(device_id, None)
                if _active_pairing and _active_pairing.get("device_id") == device_id:
                    _active_pairing = None
    return removed


def _arm_sweep_timer(delay: float) -> None:
    global _sweep_timer

    def _run() -> None:
        try:
            sweep_expired()
        except Exception:  # noqa: BLE001 — next API call sweeps again
            pass

    with _lock:
        if _sweep_timer is not None:
            _sweep_timer.cancel()
        timer = threading.Timer(max(1.0, delay), _run)
        timer.daemon = True
        _sweep_timer = timer
        timer.start()


def _pairing_snapshot(devices: list[dict[str, Any]], now_ts: float) -> dict[str, Any]:
    global _active_pairing
    with _lock:
        current = dict(_active_pairing) if _active_pairing else None
    if current is None:
        return {
            "active": False,
            "device_id": None,
            "name": None,
            "claimed": False,
            "expires_in": None,
            "expires_at": None,
        }
    device_id = current["device_id"]
    expires_at = float(current["expires_at"])
    by_id = {d["id"]: d for d in devices}
    device = by_id.get(device_id)
    if device is None:
        with _lock:
            if _active_pairing and _active_pairing.get("device_id") == device_id:
                _active_pairing = None
        return {
            "active": False,
            "device_id": None,
            "name": None,
            "claimed": False,
            "expires_in": None,
            "expires_at": None,
        }
    if device.get("last_seen") is not None:
        # Single-use pairing was claimed by the iPhone; mark complete and clear active state.
        with _lock:
            _pending_expirations.pop(device_id, None)
            if _active_pairing and _active_pairing.get("device_id") == device_id:
                _active_pairing = None
        return {
            "active": False,
            "device_id": device_id,
            "name": device.get("name"),
            "claimed": True,
            "expires_in": 0,
            "expires_at": expires_at,
        }
    remaining = max(0, int(round(expires_at - now_ts)))
    if remaining <= 0:
        return {
            "active": False,
            "device_id": None,
            "name": None,
            "claimed": False,
            "expires_in": 0,
            "expires_at": None,
        }
    return {
        "active": True,
        "device_id": device_id,
        "name": device.get("name"),
        "claimed": False,
        "expires_in": remaining,
        "expires_at": expires_at,
    }


def _safe_device_row(device: dict[str, Any], pending_ids: set[str], now_ts: float) -> dict[str, Any]:
    claim_by = device.get("claim_by")
    has_claim_window = (
        isinstance(claim_by, (int, float))
        and not isinstance(claim_by, bool)
        and device.get("last_seen") is None
        and now_ts < float(claim_by)
    )
    return {
        "id": device["id"],
        "name": device.get("name", ""),
        "created_at": device.get("created_at"),
        "last_seen": device.get("last_seen"),
        "waiting": (device["id"] in pending_ids or has_claim_window) and device.get("last_seen") is None,
        "unused_90_days": idle_expired(device, now=now_ts),
    }


def _status_payload(refresh: bool = False) -> dict[str, Any]:
    now_ts = _wall()
    sweep_expired(now=now_ts)
    ts = _tailscale_status(refresh=refresh)
    store = DeviceStore(state_dir(create=False))
    devices = store.devices()
    pairing = _pairing_snapshot(devices, now_ts)
    link_active = gateway_link.read_secret() is not None
    lan_ip = _detect_lan_ipv4()
    active_devices = [d for d in devices if not idle_expired(d, now=now_ts)]
    return {
        "gateway": {
            "running": link_active,
            "port": DEFAULT_PORT,
            "host": ts.name or ts.ip if ts.state == tailscale.READY else None,
            "link_active": link_active,
        },
        "tailscale": {
            "state": ts.state,
            "message": ts.message,
            "ip": ts.ip,
            "name": ts.name,
        },
        "pairing": pairing,
        "lan": {
            "ip": lan_ip,
            "supported": False,
            "note": (
                "Harbor pairs over Tailscale WireGuard so your Mac stays private even on shared Wi-Fi. "
                "Install Tailscale on both devices and sign in to the same account."
            ),
        },
        "devices_count": len(active_devices),
        "has_paired_devices": bool(active_devices),
    }


@router.get("/pair/status")
async def pair_status(refresh: bool = False) -> dict[str, Any]:
    """Return gateway running state, Tailscale status, active pairing state, and LAN info."""
    return await asyncio.to_thread(_status_payload, refresh)


def _start_pairing_sync(name: str) -> dict[str, Any]:
    global _active_pairing
    try:
        clean = clean_name(name)
    except StoreError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    now_ts = _wall()
    sweep_expired(now=now_ts)
    ts = _tailscale_status(refresh=True)
    if ts.state != tailscale.READY or ts.ip is None:
        raise HTTPException(status_code=409, detail=ts.message)

    token = new_token()
    expires_at = now_ts + PAIR_TTL_SECONDS
    try:
        with _lock:
            store = DeviceStore(state_dir(create=True))
            # Replace any prior unclaimed active pairing from this UI so only one
            # short-lived code is live at a time.
            if _active_pairing is not None:
                prev_id = _active_pairing.get("device_id")
                if prev_id:
                    existing = {d["id"]: d for d in store.devices()}.get(prev_id)
                    if existing is not None and existing.get("last_seen") is None:
                        store.revoke(prev_id)
                    _pending_expirations.pop(prev_id, None)
            device = store.add(clean, token, claim_by=expires_at)
            _pending_expirations[device["id"]] = expires_at
            _active_pairing = {
                "device_id": device["id"],
                "name": device["name"],
                "created_at": device.get("created_at"),
                "expires_at": expires_at,
            }
    except (StoreError, OSError):
        raise HTTPException(
            status_code=500,
            detail="Harbor couldn't save the new pairing. Check the permissions on Harbor's data folder.",
        ) from None

    _arm_sweep_timer(PAIR_TTL_SECONDS + 2.0)
    host = ts.name or ts.ip
    qr_payload = cli.build_pair_url(
        host=host,
        ip=ts.ip,
        port=DEFAULT_PORT,
        token=token,
        mac=cli._computer_name(),
    )
    return {
        "device_id": device["id"],
        "name": device["name"],
        "qr_payload": qr_payload,
        "url": qr_payload,
        "expires_in": int(PAIR_TTL_SECONDS),
        "expires_at": expires_at,
        "host": host,
        "ip": ts.ip,
        "port": DEFAULT_PORT,
    }


@router.post("/pair/start")
async def pair_start(request: Request) -> dict[str, Any]:
    """Start a 120s single-use pairing code and return the HarborPhoneKit QR payload once."""
    name = "My iPhone"
    raw = await request.body()
    if raw.strip():
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(status_code=422, detail="Body must be a JSON object.") from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=422, detail="Body must be a JSON object.")
        if "name" in body and body["name"] is not None:
            if not isinstance(body["name"], str):
                raise HTTPException(status_code=422, detail="Device name must be a string.")
            if body["name"].strip():
                name = body["name"]
    return await asyncio.to_thread(_start_pairing_sync, name)


def _list_devices_sync() -> dict[str, Any]:
    now_ts = _wall()
    sweep_expired(now=now_ts)
    with _lock:
        pending_ids = set(_pending_expirations)
    store = DeviceStore(state_dir(create=False))
    rows = [_safe_device_row(d, pending_ids, now_ts) for d in store.devices()]
    return {"devices": rows}


@router.get("/devices")
async def list_devices() -> dict[str, Any]:
    """List paired devices (without token hashes)."""
    return await asyncio.to_thread(_list_devices_sync)


def _revoke_device_sync(device_id: str) -> dict[str, Any]:
    global _active_pairing
    if not _DEVICE_ID_RE.fullmatch(device_id):
        raise HTTPException(status_code=422, detail="Invalid device id.")
    with _lock:
        store = DeviceStore(state_dir(create=False))
        try:
            removed = store.revoke(device_id)
        except (StoreError, OSError):
            raise HTTPException(status_code=500, detail="Harbor couldn't update its paired devices.") from None
        _pending_expirations.pop(device_id, None)
        if _active_pairing and _active_pairing.get("device_id") == device_id:
            _active_pairing = None
        remaining = len(store.devices())
    if not removed:
        raise HTTPException(status_code=404, detail="Paired device not found.")
    return {"revoked": True, "device_id": device_id, "remaining": remaining}


@router.delete("/devices/{device_id}")
async def revoke_device(device_id: str) -> dict[str, Any]:
    """Immediately revoke a paired device so its token is rejected on the next request."""
    return await asyncio.to_thread(_revoke_device_sync, device_id)
