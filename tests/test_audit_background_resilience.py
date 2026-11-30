"""Background passes survive one bad row, a locked database and a reader on
another thread: reminders are isolated per row, chat writes roll back as a
unit, a failed retention pass is retried, store reads wait for an open write,
and the hub wakes a stream from any thread.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time

import pytest

from service.assistant.reminders import due_reminders
from service.assistant.store import FIRST_LAUNCH_KEY, AssistantStore


@pytest.fixture
def store(tmp_path):
    s = AssistantStore(tmp_path / "assistant.db")
    s.record_completion(FIRST_LAUNCH_KEY, "0")
    yield s
    s._db.close()


# --- reminders: one failing row ------------------------------------------------

def test_one_failing_reminder_does_not_hold_back_the_rest(store, monkeypatch, caplog):
    now = time.time()
    store.add_manual("Fixture first", now + 300, kind="meeting")
    store.add_manual("Fixture second", now + 360, kind="meeting")
    real = store.already_notified
    bad = {c["id"] for c in store.reminder_snapshot(now) if c["title"] == "Fixture first"}

    def flaky(cid, stage):
        if cid in bad:
            raise RuntimeError("fixture failure")
        return real(cid, stage)

    monkeypatch.setattr(store, "already_notified", flaky)
    with caplog.at_level(logging.WARNING, logger="service.assistant.reminders"):
        notes = due_reminders(store, now)
    assert [n["title"] for n in notes] == ["Fixture second"]
    assert any("could not be queued" in r.getMessage() for r in caplog.records)
    # The failed row is retried on the next pass once it stops failing.
    monkeypatch.setattr(store, "already_notified", real)
    assert [n["title"] for n in due_reminders(store, now)] == ["Fixture first"]


# --- session store: a failing multi-statement write ----------------------------

class _FailingConnection:
    """Forwards to a real connection, raising on the first statement that starts with `fail_on`."""

    def __init__(self, real, fail_on: str):
        self._real, self._fail_on = real, fail_on

    def execute(self, sql, *args):
        if self._fail_on and sql.lstrip().startswith(self._fail_on):
            self._fail_on = ""
            raise sqlite3.OperationalError("fixture failure")
        return self._real.execute(sql, *args)

    def __enter__(self):
        return self._real.__enter__()

    def __exit__(self, *exc):
        return self._real.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _sessions(tmp_path):
    from service.memory.store import SessionStore
    return SessionStore(tmp_path / "sessions.db")


def test_failed_add_turn_leaves_no_open_transaction(tmp_path):
    sessions = _sessions(tmp_path)
    real = sessions._db
    sid = sessions.create_session()
    sessions._db = _FailingConnection(real, "UPDATE sessions SET last_used")
    with pytest.raises(sqlite3.OperationalError):
        sessions.add_turn(sid, "user", "fixture words")
    sessions._db = real
    assert not real.in_transaction
    # The next unrelated writer commits nothing of the failed turn.
    sessions.set_title(sid, "Fixture title")
    assert sessions.turn_count(sid) == 0
    assert sessions.add_turn(sid, "user", "fixture words") == 0


def test_failed_delete_session_rolls_back_as_a_unit(tmp_path):
    sessions = _sessions(tmp_path)
    real = sessions._db
    sid = sessions.create_session()
    sessions.add_turn(sid, "user", "fixture words")
    sessions._db = _FailingConnection(real, "DELETE FROM sessions")
    with pytest.raises(sqlite3.OperationalError):
        sessions.delete_session(sid)
    sessions._db = real
    assert not real.in_transaction
    sessions.set_title(sid, "Fixture title")
    assert sessions.get_session(sid) is not None
    assert sessions.turn_count(sid) == 1


# --- behaviour retention: a failed pass is not a finished one ------------------

def test_failed_retention_pass_is_retried_sooner(monkeypatch, caplog):
    from service.assistant import behavior_runtime as br
    monkeypatch.setattr(br, "_last_age_out", None)
    monkeypatch.setattr(br, "_age_out_retry_at", None)
    monkeypatch.setattr(br, "_age_out_running", False)
    monkeypatch.setattr(br, "forgetting", lambda: False)
    clock = [1000.0]
    monkeypatch.setattr(br.time, "monotonic", lambda: clock[0])
    calls = []

    def locked(home=None):
        calls.append(home)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(br, "age_out", locked)
    with caplog.at_level(logging.WARNING, logger="harbor.behavior"):
        asyncio.run(br._maybe_age_out())
    assert len(calls) == 1 and br._last_age_out is None
    assert any("retention pass failed" in r.getMessage() for r in caplog.records)
    clock[0] += br.AGE_OUT_RETRY_S - 1
    asyncio.run(br._maybe_age_out())
    assert len(calls) == 1                       # not before the retry delay
    clock[0] += 2
    monkeypatch.setattr(br, "age_out", lambda home=None: calls.append(home) or {})
    asyncio.run(br._maybe_age_out())
    assert len(calls) == 2 and br._last_age_out == clock[0] and br._age_out_retry_at is None
    clock[0] += br.AGE_OUT_RETRY_S + 1
    asyncio.run(br._maybe_age_out())
    assert len(calls) == 2                       # a finished pass waits the full interval


def test_locked_database_is_transient_and_a_bad_file_is_not():
    from service.assistant.behavior_runtime import _transient
    assert _transient(sqlite3.OperationalError("database is locked"))
    assert _transient(sqlite3.OperationalError("database table is locked"))
    assert not _transient(sqlite3.DatabaseError("file is not a database"))
    assert not _transient(sqlite3.OperationalError("no such table: observations"))


# --- assistant store: reads wait for an open write -----------------------------

def test_store_read_waits_for_another_threads_open_write(store):
    now = time.time()
    held, release = threading.Event(), threading.Event()

    def writer():
        with store._lock:
            store._db.execute("BEGIN IMMEDIATE")
            store._db.execute(
                "INSERT INTO commitments (id, source, source_id, kind, title, when_ts, status, "
                "confidence, created_at, updated_at) VALUES ('fixture-uncommitted', 'manual', "
                "'fixture-uncommitted', 'reminder', 'Fixture', ?, 'active', 1.0, ?, ?)",
                (now + 600, now, now))
            held.set()
            release.wait(5)
            store._db.rollback()

    seen = {}
    t = threading.Thread(target=writer)
    t.start()
    assert held.wait(5)
    reader = threading.Thread(target=lambda: seen.update(
        row=store.get("fixture-uncommitted"),
        upcoming=[c["id"] for c in store.upcoming(now)]))
    reader.start()
    reader.join(0.3)
    assert reader.is_alive()                      # blocked behind the open write
    release.set()
    t.join(5)
    reader.join(5)
    assert seen == {"row": None, "upcoming": []}  # never saw the rolled-back row


# --- hub: publish from another thread -------------------------------------------

def test_publish_sync_from_another_thread_wakes_the_stream():
    from service.assistant.hub import Hub
    hub = Hub()
    loop = asyncio.new_event_loop()
    ready, got = threading.Event(), {}

    async def listen():
        q = hub.subscribe()
        ready.set()
        started = time.monotonic()
        got["event"] = await asyncio.wait_for(q.get(), 5)
        got["elapsed"] = time.monotonic() - started

    t = threading.Thread(target=lambda: loop.run_until_complete(listen()))
    t.start()
    try:
        assert ready.wait(5)
        time.sleep(0.05)                          # let get() start waiting
        hub.publish_sync({"type": "changed"}, durable=False)
        t.join(5)
    finally:
        loop.close()
    assert got["event"] == {"type": "changed"}
    assert got["elapsed"] < 2


def test_publish_sync_on_the_loop_queues_at_once():
    from service.assistant.hub import Hub
    hub = Hub()

    async def main():
        q = hub.subscribe()
        hub.publish_sync({"type": "changed"}, durable=False)
        return q.qsize()

    assert asyncio.run(main()) == 1
