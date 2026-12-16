"""Which browsers are paired. The record (names, dates, Origins) is a private file; each key is
in the person's keyring or encrypted password file (service/linux/secrets.py), nowhere else.
Every function may block; the listener calls them from worker threads."""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, dataclass, replace

from service import paths

SERVICE = "com.harbor.browser-link"
UNUSED_S = 90 * 86400
MAX = 8
ORIGIN = re.compile(r"(?:chrome-extension://[a-p]{32}|moz-extension://[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")
_ID = re.compile(r"[0-9a-f]{32}")
_lock = threading.RLock()


@dataclass(frozen=True)
class Pairing:
    id: str
    name: str
    origin: str
    paired_at: float
    last_used: float


def _path():
    return paths.moe_dir() / "browser_link.json"


def _load() -> list[Pairing]:
    try:
        rows = json.loads(_path().read_text(encoding="utf-8"))
        found = [Pairing(str(r["id"]), str(r["name"]), str(r["origin"]), float(r["paired_at"]), float(r["last_used"]))
                 for r in rows]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [p for p in found if _ID.fullmatch(p.id) and ORIGIN.fullmatch(p.origin)]


def _save(rows: list[Pairing]) -> None:
    paths.private_write_bytes(_path(), json.dumps([asdict(p) for p in rows]).encode("utf-8"))


def _now() -> float:
    return time.time()


def listed() -> list[Pairing]:
    """The paired browsers, without those unused for 90 days (the listener removes them)."""
    with _lock:
        return [p for p in _load() if _now() - p.last_used < UNUSED_S]


def held() -> list[Pairing]:
    """Every record, also one that opens nothing any more but whose key may still be there."""
    with _lock:
        return _load()


def lapsed() -> list[Pairing]:
    with _lock:
        return [p for p in _load() if _now() - p.last_used >= UNUSED_S]


def add(pairing_id: str, name: str, origin: str, key: bytes) -> Pairing:
    """Keep a new pairing. The key first: a record without one would be a dead entry.
    Raises SecretsError, with a sentence, when neither store is usable."""
    from service.linux import secrets
    now = _now()
    made = Pairing(pairing_id, name, origin, now, now)
    with _lock:
        rows = _load()
        if len(rows) >= MAX:
            raise secrets.SecretsError("Too many browsers are connected. Remove one first.")
        secrets.set(SERVICE, pairing_id, key.hex(), "Harbor browser link")
        try:
            _save([*rows, made])
        except OSError:
            secrets.delete(SERVICE, pairing_id)
            raise
    return made


def key(pairing_id: str, origin: str) -> bytes | None:
    """The link key of a current pairing made from this Origin."""
    from service.linux import secrets
    if not any(p.id == pairing_id and p.origin == origin for p in listed()):
        return None
    value = secrets.get(SERVICE, pairing_id)
    return bytes.fromhex(value) if value and re.fullmatch(r"[0-9a-f]{64}", value) else None


def used(pairing_id: str) -> None:
    with _lock:
        rows = _load()
        if any(p.id == pairing_id and _now() - p.last_used > 3600 for p in rows):
            _save([replace(p, last_used=_now()) if p.id == pairing_id else p for p in rows])


def remove(pairing_id: str) -> None:
    """Forget a browser. It stops working first. If the key can't be deleted now, such as from a
    locked keyring, this raises and the lapsed record stays, so that it is tried again."""
    from service.linux import secrets
    with _lock:
        _save([replace(p, last_used=0.0) if p.id == pairing_id else p for p in _load()])
    secrets.delete(SERVICE, pairing_id)
    with _lock:
        _save([p for p in _load() if p.id != pairing_id])
