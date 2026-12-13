"""What a Linux settings screen calls to set up the phone link. No HTTP in here.

Plain functions that return plain data. Some run programs (tailscale, systemctl), so
call refresh(), start_pairing(), devices() and revoke() off the event loop, for
example with asyncio.to_thread. status() never does: it reads the answer the last
refresh() left, and the small files in Harbor's own folder.

Pairing:
- start_pairing() checks Tailscale first, and writes and starts nothing if it is not
  ready. Then it adds the phone, sets up the service unit (unit.py) and returns the
  link for the QR code.
- That link holds the phone's secret. It is returned once, to the caller, and never
  logged or stored here; store.py keeps only its hash. Nothing can return it again.
- A phone that never connects does not stay paired. A new pairing is good for
  PAIR_WINDOW_S; the person scans a code that is on the screen right now, so a few
  minutes is plenty, and a longer window only leaves a secret lying around. The
  record store.py keeps of the first use (last_seen) says whether the phone came. If
  it did not, the device is removed when the window ends, and the service is turned
  off if it was the last one. Only pairings made here are removed this way; a phone
  paired from the command line is left alone.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import threading
import time
from typing import Any

from . import DEFAULT_PORT
from . import __main__ as cli
from . import tailscale, unit
from .backend import check_unix_socket, default_backend, linux_problem, parse_backend
from .store import DeviceStore, StoreError, atomic_write_json, clean_name, ensure_private_dir, \
    idle_expired, new_token, state_dir

PAIR_WINDOW_S = 600.0
_STALE_AFTER_S = 30.0
_PENDING_FILE = "pairing-pending.json"   # {device id: when its window ends}; no secrets

_wall = time.time
_lock = threading.RLock()
_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"at": None, "tailscale": None, "unit": None}


class SetupError(Exception):
    """Something the person can act on; the message is one plain sentence."""


# -- the list of pairings still waiting for their phone ----------------------

@contextlib.contextmanager
def _locked():
    with _lock:
        directory = state_dir()
        fd = os.open(directory / "pairing.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield directory
        finally:
            os.close(fd)


def _load_pending(directory) -> dict[str, float]:
    import json
    try:
        raw = json.loads((directory / _PENDING_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: float(v) for k, v in raw.items()
            if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)}


def _save_pending(directory, pending: dict[str, float]) -> None:
    ensure_private_dir(directory)
    atomic_write_json(directory / _PENDING_FILE, pending)


def _read_pending() -> dict[str, float]:
    return _load_pending(state_dir(create=False))


def _arm_timer() -> None:
    timer = threading.Timer(PAIR_WINDOW_S + 5.0, _timer_sweep)
    timer.daemon = True
    timer.start()


def _timer_sweep() -> None:
    try:
        sweep()
    except Exception:  # noqa: BLE001 — the next call to devices() or start_pairing() sweeps again
        pass


def _turn_off_if_empty(store: DeviceStore) -> unit.UnitResult | None:
    if store.devices():
        return None
    if unit.is_installed() or unit.systemd_available():
        return unit.remove()
    return None


def sweep(now: float | None = None) -> int:
    """Remove pairings made here whose window ended with no phone connecting. Returns
    how many were removed. May run systemctl."""
    now = _wall() if now is None else now
    removed = 0
    with _locked() as directory:
        pending = _load_pending(directory)
        if not pending:
            return 0
        store = DeviceStore(directory)
        known = {d["id"]: d for d in store.devices()}
        for device_id, ends in list(pending.items()):
            device = known.get(device_id)
            if device is None or device.get("last_seen") is not None:
                del pending[device_id]          # gone, or the phone came: nothing to wait for
            elif now >= ends:
                try:
                    store.revoke(device_id)
                except (StoreError, OSError):
                    continue
                del pending[device_id]
                removed += 1
        _save_pending(directory, pending)
        if removed:
            _turn_off_if_empty(store)
    return removed


# -- what the screen shows ----------------------------------------------------

def refresh() -> dict[str, Any]:
    """Ask Tailscale and systemd, remember the answers, return status(). Runs programs."""
    ts = tailscale.status()
    state = unit.state() if unit.is_installed() else "not installed"
    with _cache_lock:
        _cache.update(at=_wall(), tailscale=ts, unit=state)
    return status()


def status() -> dict[str, Any]:
    """The phone link's state. Fast: no network and no program is run. Tailscale and
    service answers come from the last refresh(); `stale` says how old they are."""
    with _cache_lock:
        at, ts, state = _cache["at"], _cache["tailscale"], _cache["unit"]
    try:
        devices = DeviceStore(state_dir(create=False)).devices()
        waiting = sum(1 for d in devices if d["id"] in _read_pending() and d.get("last_seen") is None)
    except (StoreError, OSError):
        devices, waiting = [], 0
    systemd = unit.systemd_available()
    if ts is None:
        message = "Checking the phone link."
    elif ts.state != tailscale.READY:
        message = ts.message
    elif not systemd:
        message = "systemd isn't available, so Harbor can't keep the phone link running."
    elif not devices:
        message = "Ready to pair a phone."
    elif state == "active":
        message = "The phone link is running."
    else:
        message = "A phone is paired, but the phone link isn't running."
    return {
        "ready": bool(ts is not None and ts.state == tailscale.READY and systemd),
        "message": message,
        "tailscale": None if ts is None else {"state": ts.state, "message": ts.message, "name": ts.name},
        "systemd": systemd,
        "service": {"installed": unit.is_installed(), "state": state},
        "devices": len(devices),
        "waiting": waiting,
        "checked_at": at,
        "stale": at is None or _wall() - at > _STALE_AFTER_S,
    }


def devices() -> list[dict[str, Any]]:
    """The paired phones. Never a secret or a hash. May run systemctl (see sweep)."""
    sweep()
    return saved_devices()


def saved_devices() -> list[dict[str, Any]]:
    """The same list as it stands in Harbor's folder. Runs nothing, so a screen may ask for
    it on every drawing."""
    pending = _read_pending()
    out = []
    for d in DeviceStore(state_dir(create=False)).devices():
        out.append({
            "id": d["id"],
            "name": d.get("name", ""),
            "created_at": d.get("created_at"),
            "last_seen": d.get("last_seen"),
            "waiting": d["id"] in pending and d.get("last_seen") is None,
            "unused_90_days": idle_expired(d),
        })
    return out


def start_pairing(name: str, *, backend: str | None = None) -> dict[str, Any]:
    """Pair a phone. Returns {"url", "expires_in", "device_id", "name", "service",
    "service_ok"}. `url` is the text for the QR code and holds the phone's secret: show
    it, do not keep it. Raises SetupError. Runs programs."""
    if problem := linux_problem():
        raise SetupError(problem)
    backend = backend or default_backend()
    try:
        clean = clean_name(name)
        target = parse_backend(backend)
        if target.socket_path is not None:
            check_unix_socket(target.socket_path, allow_missing=True)
    except (StoreError, ValueError) as exc:
        raise SetupError(str(exc)) from None
    with _lock:
        sweep()
        ts = tailscale.status()
        if ts.state != tailscale.READY or ts.ip is None:
            raise SetupError(ts.message)
        token = new_token()
        directory = state_dir()
        store = DeviceStore(directory)
        try:
            with _locked() as held:
                ends = _wall() + PAIR_WINDOW_S
                device = store.add(clean, token, claim_by=ends)   # the gateway refuses it after this
                pending = _load_pending(held)
                pending[device["id"]] = ends
                _save_pending(held, pending)
        except (StoreError, OSError):
            raise SetupError("Harbor couldn't save the new phone. Check the space and permissions "
                             "of its data folder.") from None
        result = unit.install(backend)
        if not result.ok and unit.systemd_available():
            _undo(store, device["id"])
            raise SetupError(result.message)
        _arm_timer()
        url = cli.build_pair_url(host=ts.name or ts.ip, ip=ts.ip, port=DEFAULT_PORT, token=token,
                                 mac=cli._computer_name())
    return {"url": url, "expires_in": int(PAIR_WINDOW_S), "device_id": device["id"],
            "name": device["name"], "service": result.message, "service_ok": result.ok}


def _undo(store: DeviceStore, device_id: str) -> None:
    with contextlib.suppress(StoreError, OSError):
        store.revoke(device_id)
        with _locked() as directory:
            pending = _load_pending(directory)
            pending.pop(device_id, None)
            _save_pending(directory, pending)
        _turn_off_if_empty(store)


def revoke(device_id: str) -> dict[str, Any]:
    """Remove a phone. When it was the last one the service is stopped, disabled and
    deleted. Runs programs."""
    if not isinstance(device_id, str) or not device_id:
        raise SetupError("Say which phone to remove.")
    with _lock:
        store = DeviceStore(state_dir())
        try:
            removed = store.revoke(device_id)
            with _locked() as directory:
                pending = _load_pending(directory)
                if pending.pop(device_id, None) is not None:
                    _save_pending(directory, pending)
        except (StoreError, OSError):
            raise SetupError("Harbor couldn't update its list of phones.") from None
        off = _turn_off_if_empty(store) if (removed or unit.is_installed()) else None
    return {"revoked": removed, "service": off.message if off else None,
            "service_ok": off.ok if off else True}
