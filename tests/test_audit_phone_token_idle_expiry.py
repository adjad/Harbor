"""A paired phone's token expires after 90 days unused (2026-11 security review).

The token used to be valid forever. Now DeviceStore.match refuses a device whose
last_seen (or created_at, for a phone never used) is more than IDLE_EXPIRY_S old, and
ping offers no proof for it, so the phone asks to be paired again. Every authenticated
request refreshes last_seen, so a phone in use stays paired, and a record without a
readable time counts as used now: no phone is signed out by the upgrade itself.
"""
from __future__ import annotations

import hashlib
import json
import time

from service.phone_gateway import store as S
from service.phone_gateway.store import DeviceStore, new_token
from tests.test_phone_gateway import NONCE, make_env

DAY = 24 * 3600.0


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def rewrite(store: DeviceStore, **fields) -> None:
    devices = json.loads(store.path.read_text())
    for device in devices:
        for key, value in fields.items():
            if value is ...:
                device.pop(key, None)
            else:
                device[key] = value
    store.path.write_text(json.dumps(devices))


def paired(tmp_path):
    store = DeviceStore(tmp_path / "pg")
    token = new_token()
    store.add("Phone", token)
    return store, hashlib.sha256(token.encode()).hexdigest()


def test_a_token_unused_for_90_days_matches_nothing(tmp_path):
    store, digest = paired(tmp_path)
    now = time.time()
    rewrite(store, last_seen=iso(now - 89 * DAY))
    assert store.match(digest, now) is not None
    assert store.ping_proofs(NONCE, now)
    rewrite(store, last_seen=iso(now - 91 * DAY))
    assert store.match(digest, now) is None
    assert store.ping_proofs(NONCE, now) == []


def test_a_phone_never_used_expires_from_when_it_was_paired(tmp_path):
    store, digest = paired(tmp_path)
    now = time.time()
    assert store.match(digest, now) is not None          # just paired, last_seen is null
    rewrite(store, created_at=iso(now - 91 * DAY), last_seen=None)
    assert store.match(digest, now) is None


def test_a_record_without_a_readable_time_counts_as_used_now(tmp_path):
    store, digest = paired(tmp_path)
    rewrite(store, created_at=..., last_seen=...)
    assert store.match(digest, time.time() + 400 * DAY) is not None
    rewrite(store, created_at="sometime", last_seen=17)
    assert store.match(digest, time.time() + 400 * DAY) is not None


def test_a_phone_in_use_stays_paired_and_an_idle_one_is_refused(tmp_path, monkeypatch):
    now = [time.time()]
    monkeypatch.setattr(S, "_wall", lambda: now[0])
    with make_env(tmp_path, monkeypatch) as env:
        for _ in range(4):                       # used every 60 days: always refreshed
            assert env.client.get("/phone/v1/hello", headers=env.auth).status_code == 200
            assert S.idle_expired(env.store.devices()[0], now[0]) is False
            rewrite(env.store, last_seen=iso(now[0]))
            now[0] += 60 * DAY
        now[0] += 31 * DAY                       # then 91 days without a request
        assert env.client.get("/phone/v1/hello", headers=env.auth).status_code == 401
        assert env.client.get("/phone/v1/ping", params={"nonce": NONCE}).json()["proofs"] == []
