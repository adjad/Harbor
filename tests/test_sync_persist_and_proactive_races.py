"""Mail-cache writes leave the event loop, triage checkpoints are batched, proactive
readers get stable copies, day windows follow local midnights, the Sent read is
shared, and a Gmail token refresh is single-flight. Synthetic data only."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_scratch = tempfile.TemporaryDirectory(prefix="harbor-sync-persist-races-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)

import pytest  # noqa: E402

from service import gmail_source as G  # noqa: E402
from service.proactive import followups, sources  # noqa: E402
from service.proactive import store as store_module  # noqa: E402
from service.proactive.store import ProactiveStore  # noqa: E402
from service.tools import cache_store, email_tools as E  # noqa: E402

HEADER = "1793000000 | U | Native | Ada <ada@example.test> | Synthetic subject"


@pytest.fixture
def mail(monkeypatch, tmp_path):
    monkeypatch.setattr(cache_store, "CACHE_DIR", tmp_path / "cache")
    for name in ("_swift_headers", "_headers", "_headers_at", "_headers_sync_generation", "_external_accounts",
                 "_pending_persist", "_native_headers_at", "_native_source"):
        monkeypatch.setattr(E, name, getattr(E, name))
    monkeypatch.setattr(E, "_external_accounts", {})
    monkeypatch.setattr(E, "_pending_persist", None)
    return E


# --- 1. mail persistence off the loop --------------------------------------------------


def test_sync_updates_memory_at_once_and_writes_off_the_loop(mail, monkeypatch):
    writers = []
    real_save = cache_store.save

    def save(name, text):
        writers.append(threading.get_ident())
        real_save(name, text)
    monkeypatch.setattr(cache_store, "save", save)

    async def sync():
        loop_thread = threading.get_ident()
        async with E.persistence_off_loop():
            E.cache_emails(HEADER)
            assert "Synthetic subject" in E._headers          # readers see it now
            assert writers == []                               # nothing written on the loop
        return loop_thread
    loop_thread = asyncio.run(sync())
    assert writers and loop_thread not in writers
    assert "Synthetic subject" in cache_store.load("email_headers")
    assert "Synthetic subject" in cache_store.load("email_mail_headers")


def test_a_newer_snapshot_is_never_overwritten_by_an_older_one(mail):
    E._persist_deferred.set(True)
    try:
        E.cache_emails(HEADER.replace("Synthetic subject", "Older"))
        E.cache_emails(HEADER.replace("Synthetic subject", "Newer"))
    finally:
        E._persist_deferred.set(False)
    E._write_pending_persist()
    E._write_pending_persist()                                 # nothing left: a no-op
    assert "Newer" in cache_store.load("email_headers") and "Older" not in cache_store.load("email_headers")


def test_a_later_availability_stamp_keeps_the_display_data_of_the_pending_write(mail):
    E._persist_deferred.set(True)
    try:
        E.cache_emails(HEADER)
        E._native_headers_at = 1_793_000_123.0
        E._save_email_sources()                                # sources only: merged into the pending write
    finally:
        E._persist_deferred.set(False)
    E._write_pending_persist()
    assert "Synthetic subject" in cache_store.load("email_headers")
    assert json.loads(cache_store.load("email_sources"))["native_headers_at"] == 1_793_000_123.0


def test_an_unchanged_file_is_not_read_back(mail, monkeypatch):
    E.cache_emails(HEADER)
    reads = []
    real_load = cache_store.load
    monkeypatch.setattr(cache_store, "load", lambda name: reads.append(name) or real_load(name))
    E.cache_emails(HEADER)
    assert reads == []


def test_holds_is_false_once_the_file_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_store, "CACHE_DIR", tmp_path)
    cache_store.save("x", "one")
    assert cache_store.holds("x", "one") and not cache_store.holds("x", "two")
    cache_store._path("x").write_text("edited elsewhere")
    assert not cache_store.holds("x", "one")


# --- 2. triage checkpoints are batched -------------------------------------------------


def test_triage_puts_in_a_batch_write_once_and_on_exit(tmp_path, monkeypatch):
    store = ProactiveStore(tmp_path / "p")
    writes = []
    real = store._write
    monkeypatch.setattr(store, "_write", lambda name: writes.append(name) or real(name))
    now = time.time()
    with store.triage_batch():
        for n in range(5):
            store.triage_put(f"i{n}", "h", {"ok": True}, status="ok", now=now)
        assert writes == []
        assert store.triage_get("i4", "h")["status"] == "ok"       # visible before it is written
    assert writes == ["triage.json"]
    assert set(json.loads((tmp_path / "p" / "triage.json").read_text())) == {f"i{n}" for n in range(5)}


def test_a_batch_writes_every_k_puts_and_on_an_error(tmp_path, monkeypatch):
    store = ProactiveStore(tmp_path / "p")
    writes = []
    real = store._write
    monkeypatch.setattr(store, "_write", lambda name: writes.append(name) or real(name))
    now = time.time()
    with pytest.raises(RuntimeError):
        with store.triage_batch():
            for n in range(store_module._TRIAGE_FLUSH_PUTS + 3):
                store.triage_put(f"i{n}", "h", None, status="ok", now=now)
            raise RuntimeError("cycle failed")
    assert len(writes) == 2
    saved = json.loads((tmp_path / "p" / "triage.json").read_text())
    assert len(saved) == store_module._TRIAGE_FLUSH_PUTS + 3


def test_a_put_outside_a_batch_still_writes_and_prunes(tmp_path):
    store = ProactiveStore(tmp_path / "p")
    now = time.time()
    store.triage_put("old", "h", None, status="ok", now=now - store_module._KEEP_S - 60)
    store.triage_put("new", "h", None, status="ok", now=now)
    assert set(json.loads((tmp_path / "p" / "triage.json").read_text())) == {"new"}


# --- 3. readers get copies -------------------------------------------------------------


def test_readers_get_copies_and_writers_the_live_record(tmp_path):
    store = ProactiveStore(tmp_path / "p")
    store.save_state(cards=[{"id": "c1"}])
    store.mark_handled(["fp-1"], now=time.time())
    seen_state, seen = store.state(), store.decisions()
    store.save_state(cards=[], extra=1)
    store.mark_handled(["fp-2"], now=time.time())
    assert seen_state["cards"] == [{"id": "c1"}] and "extra" not in seen_state
    assert set(seen["suppressed"]) == {"fp-1"}                     # a reader's copy never changes under it
    assert set(store.decisions()["suppressed"]) == {"fp-1", "fp-2"}
    with store._lock:
        store.decisions()["dismissed"]["c9"] = 1.0                 # handled.py's writer pattern
        store._write("decisions.json")
    assert "c9" in json.loads((tmp_path / "p" / "decisions.json").read_text())["dismissed"]


def test_a_reader_thread_iterates_while_the_writer_adds(tmp_path):
    store = ProactiveStore(tmp_path / "p")
    stop, errors = threading.Event(), []

    def read():
        while not stop.is_set():
            try:
                for _ in store.decisions()["suppressed"].items():
                    pass
                store.done_todos()
            except RuntimeError as exc:
                errors.append(exc)
                return
    reader = threading.Thread(target=read)
    reader.start()
    try:
        for n in range(300):
            with store._lock:
                store.decisions()["suppressed"][f"fp-{n}"] = float(n)
    finally:
        stop.set()
        reader.join()
    assert errors == []


# --- 5. day windows follow local midnights -------------------------------------------


class _Calendar:
    def __init__(self, rows):
        self.rows, self.overlapping = rows, []

    def upcoming(self, since, days=16):
        return self.rows

    def hidden_commitment_ids(self, now):
        return set()

    def undated_reminders(self):
        return []

    def calendar_events_overlapping(self, start, end):
        self.overlapping.append((start, end))
        return []


def test_tomorrow_on_a_25_hour_day_reaches_the_real_midnight():
    tz = "America/New_York"                        # 2026-11-01 is 25 hours long there
    zone = ZoneInfo(tz)
    now = datetime(2026, 11, 1, 9, 0, tzinfo=zone).timestamp()
    late = datetime(2026, 11, 2, 23, 30, tzinfo=zone).timestamp()   # tomorrow, late evening
    store = _Calendar([{"id": "e1", "title": "Late synthetic call", "when_ts": late, "source": "calendar"}])
    out = sources.schedule(store, now, tz, own="me", linked=set())
    assert [r["id"] for r in out["calendar"]] == ["e1"]
    start, end = store.overlapping[0]
    assert end - start == 25 * 3600
    assert end == datetime(2026, 11, 2, 0, 0, tzinfo=zone).timestamp()


def test_the_day_after_tomorrow_is_not_tomorrow_on_a_23_hour_day():
    tz = "America/New_York"                        # 2026-03-08 is 23 hours long there
    zone = ZoneInfo(tz)
    now = datetime(2026, 3, 8, 9, 0, tzinfo=zone).timestamp()
    early = datetime(2026, 3, 10, 0, 30, tzinfo=zone).timestamp()   # past tomorrow's midnight
    store = _Calendar([{"id": "e2", "title": "Too far synthetic", "when_ts": early, "source": "calendar"}])
    assert sources.schedule(store, now, tz, own="me", linked=set())["calendar"] == []


# --- 6. one shared Sent read ---------------------------------------------------------


@pytest.fixture
def sent(monkeypatch):
    from service.mail_memory import bridge
    sources.forget_native_sent()
    monkeypatch.setattr(sources, "sent_rows", lambda: [])
    monkeypatch.setattr(G, "sent_rows", lambda: [])
    calls = {"n": 0, "fail": False}

    async def read_sent(days, timeout=8.0):
        calls["n"] += 1
        await asyncio.sleep(0.05)
        if calls["fail"]:
            raise bridge.BridgeError("app_not_connected")
        return [{"ts": time.time() - 60, "to": ["x@example.test"], "subject": "S"},
                {"ts": time.time() - 20 * 86400, "to": ["y@example.test"], "subject": "Old"}], False
    monkeypatch.setattr(bridge, "read_sent", read_sent)
    yield calls
    sources.forget_native_sent()


def test_concurrent_callers_share_one_read_and_none_gets_nothing(sent):
    async def both():
        return await asyncio.gather(followups.read_sent_fresh(), sources.all_sent_rows(), followups.read_sent_fresh())
    first, rows, third = asyncio.run(both())
    assert sent["n"] == 1
    assert len(first[0]) == 2 and first[1] is not None and third[:2] == first[:2]
    assert [r["subject"] for r in rows] == ["S"]                # all_sent_rows keeps its 8 days


def test_a_failed_read_retries_soon_and_keeps_the_last_good_list(sent, monkeypatch):
    now = time.time()
    asyncio.run(sources.all_sent_rows(now))
    sent["fail"] = True
    later = now + sources.NATIVE_SENT_EVERY_S + 1
    assert len(asyncio.run(sources.all_sent_rows(later))) == 1     # the last good list stands
    assert sent["n"] == 2
    asyncio.run(sources.all_sent_rows(later + 1))
    assert sent["n"] == 2                                          # backing off, briefly
    sent["fail"] = False
    asyncio.run(sources.all_sent_rows(later + sources.NATIVE_SENT_RETRY_S + 1))
    assert sent["n"] == 3                                          # not five minutes later


def test_followups_gets_no_rows_after_a_failed_read(sent, monkeypatch):
    sent["fail"] = True
    assert asyncio.run(followups.read_sent_fresh()) == ([], None, True)


# --- 7. a token refresh is single-flight per account ---------------------------------


class _Response:
    status_code = 200
    content = b"{}"

    def json(self):
        return {"access_token": "synthetic-access", "expires_in": 3600}


def test_concurrent_parts_refresh_the_token_once(monkeypatch):
    me = "ada@example.test"
    cfg = {"refresh_token": "synthetic-refresh", "client_id": "c", "client_secret": "s"}
    monkeypatch.setattr(G, "connected_accounts", lambda *a: {me: dict(cfg)})
    monkeypatch.setattr(G, "_epochs", {})
    monkeypatch.setattr(G, "_access", {})
    monkeypatch.setattr(G, "_token_locks", {})
    posts = []

    class Http:
        async def post(self, url, data=None):
            posts.append(url)
            await asyncio.sleep(0.05)
            return _Response()

    async def run():
        token = G._context.set((me, dict(cfg), 0))
        try:
            return await asyncio.gather(*(G._access_token(Http()) for _ in range(4)))
        finally:
            G._context.reset(token)
    assert asyncio.run(run()) == ["synthetic-access"] * 4
    assert len(posts) == 1
