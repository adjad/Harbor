"""Linux: a Day plan email whose try proved nothing was sent (not_attempted) is tried again on a
later tick of the same day, inside its delivery window, at most _MAX_TRIES times in all, and
every try stays in the store's history (service/assistant/day_plan_email.py). A Mac never
tries again. Invented addresses; the sender is a stand-in, so nothing is sent."""
from __future__ import annotations

import asyncio
import sqlite3
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from service import hostplatform
from service.assistant import day_plan_email as D
from service.assistant.day_plan_email import EmailStore, deliver_due
from service.assistant.day_plan_email import SelfIdentity

ZONE = "America/New_York"
DAY = "2026-10-14"
NOT_SENT = dict(ok=False, status="not_attempted", dispatch_started=False)
SENT = dict(ok=True, status="succeeded")


def at(day=14, hour=7, minute=0):
    return datetime(2026, 10, day, hour, minute, tzinfo=ZoneInfo(ZONE)).timestamp()


def identity(now):
    return SelfIdentity(("me@example.test",), now, True)


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)


@pytest.fixture
def store(linux, tmp_path):
    value = EmailStore(tmp_path / "private" / "email.sqlite3", process="test-process")
    yield value
    value.close()


def enable(store, now=None):
    now = at() if now is None else now
    preview = store.preview(dict(recipient="me@example.test", timezone=ZONE, minute=480),
                            "My day plan", "A complete preview", identity(now), now=now,
                            account="me@example.test")     # Linux sends from the account reviewed
    return store.enable(preview["token"], identity(now), confirmed=True, now=now)


def sweep(store, now, result):
    calls = []

    async def sender(operation, payload):
        calls.append(payload)
        return result
    said = asyncio.run(deliver_due(store, identity=lambda: identity(now),
        compose=lambda *a: dict(ready=True, subject="My day plan", body="Fresh plan"),
        sender=sender, policy_allows=lambda _r: True, now=now))
    return said, calls


def test_a_try_proven_not_sent_is_tried_again_and_each_try_is_kept(store):
    enable(store)
    said, calls = sweep(store, at(hour=8), NOT_SENT)
    assert said == "not_attempted" and len(calls) == 1
    assert store.occurrence(DAY)["detail"] == D._TRY_AGAIN
    said, calls = sweep(store, at(hour=8, minute=2), SENT)
    assert said == "submitted" and len(calls) == 1
    assert store.occurrence(DAY)["status"] == "submitted"
    assert [(t["try"], t["status"]) for t in store.history(DAY)] == [(1, "not_attempted"), (2, "submitted")]
    assert store.history(DAY)[0]["detail"] == D._TRY_AGAIN and store.history(DAY)[0]["finished_at"] is not None
    assert sweep(store, at(hour=8, minute=4), SENT) == ("submitted", []), "a sent email is never sent again"


def test_no_more_than_the_limit_of_tries(store):
    enable(store)
    for n in range(D._MAX_TRIES):
        said, calls = sweep(store, at(hour=8, minute=n), NOT_SENT)
        assert said == "not_attempted" and len(calls) == 1
    assert store.occurrence(DAY)["detail"] == D._TRIES_USED
    assert sweep(store, at(hour=8, minute=9), SENT) == ("not_attempted", [])
    assert [t["try"] for t in store.history(DAY)] == list(range(1, D._MAX_TRIES + 1))


@pytest.mark.parametrize("result,final", [
    (dict(ok=False, status="unknown"), "unknown"), (dict(ok=False), "unknown"),
    (dict(ok=False, status="not_attempted", dispatch_started=True), "unknown"), (SENT, "submitted")])
def test_anything_that_may_have_gone_stays_final(store, result, final):
    enable(store)
    assert sweep(store, at(hour=8), result)[0] == final
    assert sweep(store, at(hour=8, minute=1), SENT) == (final, [])
    assert len(store.history(DAY)) == 1


def test_no_try_once_the_window_has_closed(store):
    enable(store)
    sweep(store, at(hour=8), NOT_SENT)
    assert sweep(store, at(hour=8, minute=31), SENT) == ("missed", [])
    row = store.occurrence(DAY)
    assert (row["status"], row["detail"]) == ("missed", D._WINDOW_CLOSED), "what is saved matches the sweep"
    assert [t["status"] for t in store.history(DAY)] == ["not_attempted"], "the try stays as it ended"
    assert sweep(store, at(hour=8, minute=40), SENT) == ("missed", [])


def test_a_daylight_saving_gap_closes_the_tries_too(store, monkeypatch):
    enable(store)
    sweep(store, at(hour=8), NOT_SENT)

    def gap(*_args):
        raise ValueError("this minute doesn't exist today")
    monkeypatch.setattr(D, "wall_time", gap)
    assert sweep(store, at(hour=8, minute=1), SENT) == ("missed", [])
    assert (store.occurrence(DAY)["status"], store.occurrence(DAY)["detail"]) == ("missed", D._WINDOW_CLOSED)


@pytest.mark.parametrize("stop", [RuntimeError("the outbox broke"), asyncio.CancelledError()], ids=["raises", "cancelled"])
def test_a_second_try_that_stops_midway_is_unknown_and_never_tried_a_third_time(store, stop):
    enable(store)
    sweep(store, at(hour=8), NOT_SENT)
    calls = []

    async def sender(_operation, payload):
        calls.append(payload)
        raise stop
    with pytest.raises(type(stop)):
        asyncio.run(deliver_due(store, identity=lambda: identity(at(hour=8, minute=1)),
            compose=lambda *a: dict(ready=True, subject="My day plan", body="Fresh plan"),
            sender=sender, policy_allows=lambda _r: True, now=at(hour=8, minute=1)))
    assert len(calls) == 1
    assert store.occurrence(DAY)["status"] == "unknown"
    assert [(t["try"], t["status"]) for t in store.history(DAY)] == [(1, "not_attempted"), (2, "unknown")]
    assert sweep(store, at(hour=8, minute=3), SENT) == ("unknown", [])
    assert len(store.history(DAY)) == 2


def test_purged_days_take_their_tries_and_a_reused_day_can_send(store):
    """A row older than 90 days is purged with its tries. A clock set back can reach a day key
    whose tries outlived it (a store from before this rule): try 1 still goes."""
    enable(store)
    sweep(store, at(hour=8), NOT_SENT)
    sweep(store, at(hour=8, minute=1), SENT)
    assert len(store.history(DAY)) == 2
    later = at(day=14, hour=8) + 100 * 86400
    with store._lock, store._db:            # what a store purged before this rule could hold
        store._db.execute("DELETE FROM occurrences WHERE day=?", (DAY,))
    assert store.claim(store.settings(), "2027-01-22", later, "Plan", "Body", now=later)
    assert store.history(DAY) == [], "tries without their row are purged"
    with store._lock, store._db:
        store._db.execute("INSERT INTO occurrence_tries VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (DAY, 1, "submitted", 0.0, 0.0, "old", 0, "me@example.test", "Old", "x", ""))
    assert store.claim(store.settings(), DAY, at(hour=8), "Plan", "Body", now=later + 30 * 3600)
    assert [(t["try"], t["subject"]) for t in store.history(DAY)] == [(1, "Plan")]


def test_a_stale_count_or_status_never_claims(store):
    config = enable(store)
    sweep(store, at(hour=8), NOT_SENT)
    assert not store.reclaim(config, DAY, at(hour=8), "Plan", "Body", now=at(hour=8, minute=1), tries=2)
    assert not store.reclaim(config, DAY, at(hour=8), "Plan", "Body", now=at(hour=8, minute=1), tries=0)
    assert store.reclaim(config, DAY, at(hour=8), "Plan", "Body", now=at(hour=8, minute=1), tries=1)
    assert not store.reclaim(config, DAY, at(hour=8), "Plan", "Body", now=at(hour=8, minute=1), tries=1), \
        "it is submitting now, not not_attempted"
    assert [t["status"] for t in store.history(DAY)] == ["not_attempted", "submitting"]


def test_two_processes_never_both_claim_the_same_try(store):
    config = enable(store)
    sweep(store, at(hour=8), NOT_SENT)
    others = [EmailStore(store.path, process=f"process-{n}") for n in range(4)]
    start, won = threading.Barrier(len(others)), []

    def go(other):
        start.wait(5)
        if other.reclaim(config, DAY, at(hour=8), "Plan", "Body", now=at(hour=8, minute=1), tries=1):
            won.append(other.process)
    threads = [threading.Thread(target=go, args=(o,)) for o in others]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    try:
        assert len(won) == 1, won
        assert [(t["try"], t["process"]) for t in store.history(DAY)] == [(1, "test-process"), (2, won[0])]
    finally:
        for other in others:
            other.close()


def test_a_try_cut_off_by_a_restart_is_unknown_in_the_history_too(store):
    config = enable(store)
    sweep(store, at(hour=8), NOT_SENT)
    assert store.reclaim(config, DAY, at(hour=8), "Plan", "Body", now=at(hour=8, minute=1), tries=1)
    again = EmailStore(store.path, process="after-restart")
    try:
        assert again.occurrence(DAY)["status"] == "unknown"
        assert [t["status"] for t in again.history(DAY)] == ["not_attempted", "unknown"]
        assert sweep(again, at(hour=8, minute=3), SENT) == ("unknown", [])
    finally:
        again.close()


def test_a_row_from_before_the_history_counts_as_one_try(store):
    config = enable(store)
    sweep(store, at(hour=8), NOT_SENT)
    with store._lock, store._db:
        store._db.execute("DELETE FROM occurrence_tries")
    assert store.tries(DAY) == 1
    assert sweep(store, at(hour=8, minute=1), SENT)[0] == "submitted"
    assert [t["try"] for t in store.history(DAY)] == [2]
    assert config["enabled"] is True


def test_a_mac_never_tries_again_and_keeps_its_store(tmp_path, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    mac = EmailStore(tmp_path / "private" / "email.sqlite3", process="test-process")
    try:
        preview = mac.preview(dict(recipient="me@example.test", timezone=ZONE, minute=480),
                              "My day plan", "A complete preview", identity(at()), now=at())
        mac.enable(preview["token"], identity(at()), confirmed=True, now=at())
        assert sweep(mac, at(hour=8), NOT_SENT)[0] == "not_attempted"
        assert mac.occurrence(DAY)["detail"] == "Mail submission did not start. No automatic retry today."
        assert sweep(mac, at(hour=8, minute=1), SENT) == ("not_attempted", [])
        assert mac.history(DAY) == [] and not mac.reclaim(
            mac.settings(), DAY, at(hour=8), "Plan", "Body", now=at(hour=8, minute=2), tries=1)
    finally:
        mac.close()
    tables = {r[0] for r in sqlite3.connect(tmp_path / "private" / "email.sqlite3").execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "occurrence_tries" not in tables
