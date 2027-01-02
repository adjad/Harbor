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
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from service import gateway_link
from . import DEFAULT_PORT
from . import __main__ as cli
from . import icloud, tailscale, tls
from .store import DeviceStore, StoreError, clean_name, idle_expired, new_token, state_dir

router = APIRouter(prefix="/phone", tags=["phone-pairing"])

PAIR_TTL_SECONDS = 120.0
_TAILSCALE_CACHE_SECONDS = 10.0
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ALLOWED_TRANSPORTS = ("auto", "lan", "tailscale", "icloud")

_wall = time.time
_lock = threading.RLock()
# Non-secret metadata only: never store raw tokens or QR payloads here.
_active_pairing: dict[str, Any] | None = None
_pending_expirations: dict[str, float] = {}
_ts_cache: dict[str, Any] = {"at": 0.0, "status": None}


def reset_state_for_tests() -> None:
    """Clear in-memory pairing/status caches between isolated tests."""
    global _active_pairing
    with _lock:
        _active_pairing = None
        _pending_expirations.clear()
        _ts_cache["at"] = 0.0
        _ts_cache["status"] = None


def _detect_lan_ipv4() -> str | None:
    """Best-effort local RFC1918 IPv4 without making any outbound connection."""
    return tls.detect_lan_ipv4()


def _local_bonjour_hostname() -> str | None:
    """Best-effort sanitized `<LocalHostName>.local` hostname."""
    return tls.local_bonjour_hostname()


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
                    icloud.ICloudKeyStore(directory).revoke(device_id)
                except (StoreError, OSError):
                    continue
                _pending_expirations.pop(device_id, None)
                if _active_pairing and _active_pairing.get("device_id") == device_id:
                    _active_pairing = None
    return removed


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
    directory = state_dir(create=False)
    store = DeviceStore(directory)
    devices = store.devices()
    pairing = _pairing_snapshot(devices, now_ts)
    link_active = gateway_link.read_secret() is not None
    raw_lan_ip = _detect_lan_ipv4()
    lan_ip = raw_lan_ip if tls.is_private_lan_ipv4(raw_lan_ip) else None
    lan_available = lan_ip is not None
    lan_host = _local_bonjour_hostname() if lan_available else None
    ts_ready = ts.state == tailscale.READY and ts.ip is not None

    rt = cli.read_runtime(directory) if link_active else None
    rt_fp = rt.get("tls_fp") if isinstance(rt, dict) else None
    existing_fp = (
        rt_fp if tls.is_valid_tls_fingerprint(rt_fp) else tls.read_existing_fingerprint(directory)
    )
    rt_transport = rt.get("transport") if isinstance(rt, dict) and isinstance(rt.get("transport"), str) else None
    rt_scheme = rt.get("scheme") if isinstance(rt, dict) and isinstance(rt.get("scheme"), str) else None
    rt_host = rt.get("host") if isinstance(rt, dict) and isinstance(rt.get("host"), str) else None
    rt_port = rt.get("port") if isinstance(rt, dict) and isinstance(rt.get("port"), int) else None

    gw_transport = rt_transport or ("lan" if lan_available else ("tailscale" if ts_ready else None))
    gw_scheme = rt_scheme or ("https" if gw_transport in ("lan", "lan+tailscale") else "http")
    gw_host = rt_host or (lan_ip if lan_available else (ts.name or ts.ip if ts_ready else None))
    gw_port = rt_port or DEFAULT_PORT
    rt_listeners = rt.get("listeners") if isinstance(rt, dict) and isinstance(rt.get("listeners"), list) else None

    active_devices = [d for d in devices if not idle_expired(d, now=now_ts)]
    gateway_info: dict[str, Any] = {
        "running": link_active,
        "transport": gw_transport,
        "scheme": gw_scheme,
        "port": gw_port,
        "host": gw_host,
        "tls_fp": existing_fp if gw_transport in ("lan", "lan+tailscale") else None,
        "link_active": link_active,
    }
    if rt_listeners is not None:
        gateway_info["listeners"] = rt_listeners
    return {
        "gateway": gateway_info,
        "tailscale": {
            "state": ts.state,
            "message": ts.message,
            "ip": ts.ip,
            "name": ts.name,
        },
        "pairing": pairing,
        "lan": {
            "available": lan_available,
            "supported": True,
            "ip": lan_ip,
            "host": lan_host,
            "tls_fp": existing_fp,
            "note": (
                "Encrypted local Wi-Fi pairing with pinned TLS is ready. No Tailscale required."
                if lan_available
                else "Connect this Mac to Wi-Fi to pair over encrypted local Wi-Fi, or start Tailscale."
            ),
        },
        "icloud": icloud.icloud_relay_config(directory, store=store, now=now_ts),
        "can_pair": bool(lan_available or ts_ready),
        "devices_count": len(active_devices),
        "has_paired_devices": bool(active_devices),
    }


@router.get("/pair/status")
async def pair_status(refresh: bool = False) -> dict[str, Any]:
    """Return gateway running state, Tailscale status, active pairing state, and LAN info."""
    return await asyncio.to_thread(_status_payload, refresh)


def _start_pairing_sync(
    name: str,
    transport: str = "auto",
    include_icloud: bool = True,
) -> dict[str, Any]:
    global _active_pairing
    try:
        clean = clean_name(name)
    except StoreError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if transport not in _ALLOWED_TRANSPORTS:
        raise HTTPException(
            status_code=422,
            detail="Transport must be 'auto', 'lan', 'tailscale', or 'icloud'.",
        )

    now_ts = _wall()
    sweep_expired(now=now_ts)

    raw_lan_ip = _detect_lan_ipv4()
    lan_ip = raw_lan_ip if tls.is_private_lan_ipv4(raw_lan_ip) else None
    lan_available = lan_ip is not None
    lan_host = _local_bonjour_hostname() if lan_available else None

    ts = _tailscale_status(refresh=(transport not in ("lan", "icloud")))
    ts_ready = ts.state == tailscale.READY and ts.ip is not None

    if transport == "tailscale":
        if not ts_ready:
            raise HTTPException(status_code=409, detail=ts.message)
        use_v2 = False
        use_lan_tls = False
        mint_icloud = False
    elif transport == "icloud":
        use_v2 = True
        use_lan_tls = False
        mint_icloud = True
    elif transport == "lan":
        if not lan_available:
            raise HTTPException(
                status_code=409,
                detail="Connect this Mac to Wi-Fi to pair over encrypted local Wi-Fi.",
            )
        use_v2 = True
        use_lan_tls = True
        mint_icloud = bool(include_icloud)
    else:  # auto
        if lan_available:
            use_v2 = True
            use_lan_tls = True
            mint_icloud = bool(include_icloud)
        elif ts_ready:
            use_v2 = False
            use_lan_tls = False
            mint_icloud = False
        else:
            raise HTTPException(
                status_code=409,
                detail="Connect this Mac to Wi-Fi (or start Tailscale) to pair an iPhone.",
            )

    token = new_token()
    expires_at = now_ts + PAIR_TTL_SECONDS
    tls_fp: str | None = None
    ck_key: str | None = None
    ck_mac_id: str | None = None
    ck_container: str | None = None
    try:
        with _lock:
            directory = state_dir(create=True)
            if use_lan_tls:
                _, _, tls_fp = tls.ensure_tls_identity(
                    directory,
                    lan_ip=lan_ip,
                    local_host=lan_host,
                )
            store = DeviceStore(directory)
            key_store = icloud.ICloudKeyStore(directory)
            # Replace any prior unclaimed active pairing from this UI so only one
            # short-lived code is live at a time.
            if _active_pairing is not None:
                prev_id = _active_pairing.get("device_id")
                if prev_id:
                    existing = {d["id"]: d for d in store.devices()}.get(prev_id)
                    if existing is not None and existing.get("last_seen") is None:
                        store.revoke(prev_id)
                        key_store.revoke(prev_id)
                    _pending_expirations.pop(prev_id, None)
            device = store.add(clean, token, claim_by=expires_at)
            if mint_icloud:
                ck_mac_id = icloud.ensure_mac_id(directory)
                ck_key = key_store.create_key(device["id"])
                ck_container = icloud.DEFAULT_ICLOUD_CONTAINER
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

    mac_name = cli._computer_name()
    if use_v2:
        if transport == "icloud":
            qr_payload = cli.build_pair_v2_url(
                port=DEFAULT_PORT,
                token=token,
                mac=mac_name,
                device_id=device["id"],
                ck_key=ck_key,
                ck_container=ck_container,
                ck_mac_id=ck_mac_id,
            )
            return {
                "device_id": device["id"],
                "name": device["name"],
                "qr_payload": qr_payload,
                "url": qr_payload,
                "expires_in": int(PAIR_TTL_SECONDS),
                "expires_at": expires_at,
                "transport": "icloud",
                "scheme": "icloud",
                "host": None,
                "ip": None,
                "icloud_enabled": True,
                "icloud_container": ck_container,
                "icloud_mac_id": ck_mac_id,
                "port": DEFAULT_PORT,
            }

        ts_host = (ts.name or ts.ip) if (transport == "auto" and ts_ready) else None
        ts_ip = ts.ip if (transport == "auto" and ts_ready) else None
        qr_payload = cli.build_pair_v2_url(
            port=DEFAULT_PORT,
            token=token,
            mac=mac_name,
            device_id=device["id"],
            host=ts_host,
            ip=ts_ip,
            lan_ip=lan_ip,
            lan_host=lan_host,
            tls_fp=tls_fp,
            bonjour=mac_name,
            ck_key=ck_key,
            ck_container=ck_container,
            ck_mac_id=ck_mac_id,
        )
        return {
            "device_id": device["id"],
            "name": device["name"],
            "qr_payload": qr_payload,
            "url": qr_payload,
            "expires_in": int(PAIR_TTL_SECONDS),
            "expires_at": expires_at,
            "transport": "lan+tailscale" if ts_host else "lan",
            "scheme": "https",
            "host": lan_ip or lan_host,
            "ip": lan_ip,
            "lan_ip": lan_ip,
            "lan_host": lan_host,
            "tls_fp": tls_fp,
            "tailscale_host": ts_host,
            "tailscale_ip": ts_ip,
            "icloud_enabled": bool(ck_key),
            "icloud_container": ck_container,
            "icloud_mac_id": ck_mac_id,
            "port": DEFAULT_PORT,
        }

    # Expiry is enforced immediately at the gateway via DeviceStore's `claim_by`
    # check and swept on the next status/devices/start call (no background Timer
    # writer thread needed).
    host = ts.name or ts.ip
    assert host is not None and ts.ip is not None
    qr_payload = cli.build_pair_url(
        host=host,
        ip=ts.ip,
        port=DEFAULT_PORT,
        token=token,
        mac=mac_name,
    )
    return {
        "device_id": device["id"],
        "name": device["name"],
        "qr_payload": qr_payload,
        "url": qr_payload,
        "expires_in": int(PAIR_TTL_SECONDS),
        "expires_at": expires_at,
        "transport": "tailscale",
        "scheme": "http",
        "host": host,
        "ip": ts.ip,
        "port": DEFAULT_PORT,
    }


@router.post("/pair/start")
async def pair_start(request: Request) -> dict[str, Any]:
    """Start a 120s single-use pairing code and return the HarborPhoneKit QR payload once."""
    name = "My iPhone"
    transport = "auto"
    include_icloud = True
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
        if "transport" in body and body["transport"] is not None:
            if not isinstance(body["transport"], str):
                raise HTTPException(status_code=422, detail="Transport must be a string.")
            transport = body["transport"].strip().lower() or "auto"
        if "include_icloud" in body and body["include_icloud"] is not None:
            if not isinstance(body["include_icloud"], bool):
                raise HTTPException(status_code=422, detail="include_icloud must be a boolean.")
            include_icloud = body["include_icloud"]
    return await asyncio.to_thread(_start_pairing_sync, name, transport, include_icloud)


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
        directory = state_dir(create=False)
        store = DeviceStore(directory)
        try:
            removed = store.revoke(device_id)
            icloud.ICloudKeyStore(directory).revoke(device_id)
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
    """Immediately revoke a paired device so its token and iCloud E2E key are rejected immediately."""
    return await asyncio.to_thread(_revoke_device_sync, device_id)


def _icloud_keys_sync() -> dict[str, Any]:
    now_ts = _wall()
    sweep_expired(now=now_ts)
    directory = state_dir(create=False)
    store = DeviceStore(directory)
    keys = icloud.ICloudKeyStore(directory).list_active_keys(store, now=now_ts)
    devices_by_id = {d["id"]: d for d in store.devices()}
    device_names = {
        dev_id: str(devices_by_id[dev_id].get("name") or "iPhone")
        for dev_id in keys
        if dev_id in devices_by_id
    }
    mac_id = icloud.ensure_mac_id(directory) if keys else icloud.read_mac_id(directory)
    return {
        "container": icloud.DEFAULT_ICLOUD_CONTAINER,
        "zone": icloud.DEFAULT_ICLOUD_ZONE,
        "mac_id": mac_id,
        "mac_name": cli._computer_name(),
        "keys": keys,
        "device_names": device_names,
    }


@router.get("/icloud/keys")
async def icloud_keys() -> dict[str, Any]:
    """Return active per-device iCloud E2E keys to the native Mac app (AppKeyGuard-only)."""
    return await asyncio.to_thread(_icloud_keys_sync)


def _icloud_mark_seen_sync(device_id: str) -> dict[str, Any]:
    if not _DEVICE_ID_RE.fullmatch(device_id):
        raise HTTPException(status_code=422, detail="Invalid device id.")
    now_ts = _wall()
    sweep_expired(now=now_ts)
    with _lock:
        directory = state_dir(create=False)
        store = DeviceStore(directory)
        devices_by_id = {d["id"]: d for d in store.devices()}
        device = devices_by_id.get(device_id)
        if device is None or idle_expired(device, now=now_ts):
            raise HTTPException(status_code=404, detail="Paired device not found.")
        try:
            touched = store.touch(device_id)
        except (StoreError, OSError):
            raise HTTPException(status_code=500, detail="Harbor couldn't update device activity.") from None
        _pending_expirations.pop(device_id, None)
    return {"ok": True, "device_id": device_id, "claimed": bool(touched or device.get("last_seen") is not None)}


@router.post("/icloud/mark_seen/{device_id}")
async def icloud_mark_seen(device_id: str) -> dict[str, Any]:
    """Record activity / claim pairing when a device connects over iCloud E2E relay (AppKeyGuard-only)."""
    return await asyncio.to_thread(_icloud_mark_seen_sync, device_id)
