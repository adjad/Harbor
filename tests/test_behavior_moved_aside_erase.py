"""Erasing a calendar account (and Forget) also deletes the moved-aside behavior.db copies
(behavior.db.schema-*), which hold that account's events and are never read again."""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from service.assistant import behavior_runtime as br
from service.behavior.engine import BehaviorEngine
from service.behavior.types import Observation

ACCOUNT = "someone@example.test"
PREFIX = f"{br.GOOGLE_CALENDAR_PREFIX}{ACCOUNT}:"


def _bak(home: Path, stamp="20261219-100000", sidecars=True) -> list[Path]:
    names = [f"behavior.db.schema-garbage-{stamp}.bak"]
    if sidecars:
        names += [names[0] + "-wal", names[0] + "-shm"]
    out = []
    for n in names:
        (home / n).write_bytes(b"old calendar data")
        out.append(home / n)
    return out


def _live(home: Path) -> BehaviorEngine:
    engine = BehaviorEngine(home / br.ENGINE_DB)
    now = time.time()
    engine.observe_snapshot("calendar", [Observation(id=f"cal:{PREFIX}x:1", kind="event", ts=now + 3600,
                                                     subject="Coffee", source="calendar", source_id=f"{PREFIX}x")],
                            window_start=now - 86400, window_end=now + 86400 * 7, taken_at=now - 10)
    return engine


@pytest.fixture(autouse=True)
def _no_runtime(monkeypatch):
    monkeypatch.setattr(br, "_runtime", None)


def test_erase_with_a_loaded_runtime_deletes_the_copies(tmp_path, monkeypatch):
    baks = _bak(tmp_path)
    calls = []
    monkeypatch.setattr(br, "_runtime", SimpleNamespace(
        home=tmp_path, _local_engine=object(), purge_google_calendar=lambda p: calls.append(p) or 3))
    assert br.erase_calendar_rows(PREFIX) == 3
    assert calls == [PREFIX]
    assert not any(p.exists() for p in baks)


def test_erase_without_a_live_database_still_deletes_the_copies(tmp_path):
    baks = _bak(tmp_path)
    assert br.erase_google_calendar_account(ACCOUNT, home=tmp_path) == 0
    assert not any(p.exists() for p in baks)


def test_erase_with_a_live_database_purges_rows_and_copies(tmp_path):
    engine = _live(tmp_path)
    engine._store.close()
    baks = _bak(tmp_path)
    assert br.erase_google_calendar_account(ACCOUNT, home=tmp_path) > 0
    assert not any(p.exists() for p in baks)
    assert (tmp_path / br.ENGINE_DB).exists()          # the live (possibly newer-build) file is never deleted


def test_erase_never_touches_behavior_db_itself_or_other_files(tmp_path):
    live = tmp_path / br.ENGINE_DB
    live.write_bytes(b"newer build's file")           # not a database: Store would refuse it
    other = tmp_path / "behavior.db.schema-notes.txt.keep"
    _bak(tmp_path)
    with pytest.raises(Exception):
        br.erase_calendar_rows(PREFIX, home=tmp_path)    # the live file cannot be purged ...
    assert live.read_bytes() == b"newer build's file"    # ... and is left exactly as it was
    assert not list(tmp_path.glob("behavior.db.schema-garbage-*"))   # the copies are still deleted
    assert not other.exists()


def test_plain_purge_and_a_calendar_switched_off_keep_the_copies(tmp_path):
    engine = _live(tmp_path)
    baks = _bak(tmp_path)
    br.purge_google_calendar_rows(engine._store, PREFIX)      # what a disconnect that keeps data does
    br.purge_google_calendar_rows(engine._store, br.GOOGLE_CALENDAR_PREFIX)   # a feed switched off
    assert all(p.exists() for p in baks)


def test_an_undeletable_copy_is_reported_not_swallowed(tmp_path, monkeypatch, caplog):
    baks = _bak(tmp_path)
    real = Path.unlink

    def unlink(self, *a, **k):
        if self.name.endswith(".bak-wal"):
            raise PermissionError("no")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", unlink)
    with caplog.at_level("WARNING"), pytest.raises(OSError) as err:
        br.erase_google_calendar_account(ACCOUNT, home=tmp_path)
    assert ".bak-wal" in str(err.value)
    assert baks[1].exists() and not baks[0].exists() and not baks[2].exists()   # the rest still went
    assert any("could not be deleted" in r.message for r in caplog.records)


def test_the_undeletable_copy_reaches_the_account_erase_report(tmp_path, monkeypatch):
    from service import google_calendar_source as C
    _bak(tmp_path)
    monkeypatch.setattr(br, "_home", lambda: tmp_path)
    monkeypatch.setattr(C, "_erase_rows", lambda *a, **k: 0)
    monkeypatch.setattr(C, "_store", lambda: None)
    real = Path.unlink
    monkeypatch.setattr(Path, "unlink", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError("no"))
                        if "schema-" in self.name else real(self, *a, **k))
    with pytest.raises(RuntimeError, match="behavior history purge failed: OSError"):
        C._erase_stored(ACCOUNT)


def test_repeated_erase_is_harmless(tmp_path):
    _bak(tmp_path)
    br.erase_google_calendar_account(ACCOUNT, home=tmp_path)
    assert br.erase_google_calendar_account(ACCOUNT, home=tmp_path) == 0
    assert not list(tmp_path.glob("behavior.db.schema-*"))


def test_forget_all_deletes_the_copies_with_its_shared_glob(tmp_path):
    from service.assistant.store import AssistantStore
    store = AssistantStore(tmp_path / "assistant.db")
    _live(tmp_path)._store.close()
    baks = _bak(tmp_path)
    result = br.forget_all(store, home=tmp_path)
    assert not result["files_failed"]
    assert not any(p.exists() for p in baks) and not (tmp_path / br.ENGINE_DB).exists()
    assert br.moved_aside_names(tmp_path) == []


@pytest.mark.parametrize("kind", ["caldav", "ics", "eds"])
def test_erase_of_another_calendar_account_removes_only_its_rows(tmp_path, kind):
    """Linux: disconnecting a CalDAV, folder or desktop calendar used to raise here, after the
    account was gone, and left what was learned from it (providers/calendar/accounts.disconnect)."""
    engine = BehaviorEngine(tmp_path / br.ENGINE_DB)
    now = time.time()
    kept = [f"{kind}:k10:b", f"{PREFIX}c"]          # a longer key, and a Google account
    engine.observe_snapshot("calendar", [
        Observation(id=f"cal:{sid}:1", kind="event", ts=now + 3600, subject="Coffee", source="calendar", source_id=sid)
        for sid in [f"{kind}:k1:a", *kept]], window_start=now - 86400, window_end=now + 86400 * 7, taken_at=now - 10)
    engine._store.close()
    assert br.erase_calendar_rows(f"{kind}:k1:", home=tmp_path) == 1
    engine = BehaviorEngine(tmp_path / br.ENGINE_DB)
    rows = engine._store._conn.execute("SELECT source_id FROM observations").fetchall()
    assert sorted(r[0] for r in rows) == sorted(kept)
    assert sorted(i["source_id"] for i in engine._store.get_snapshot("calendar")["items"]) == sorted(kept)
    engine._store.close()


@pytest.mark.parametrize("prefix", ["", ":", "caldav:", "caldav::", "caldav:k1", "study-block"])
def test_an_erase_that_names_no_single_account_is_refused(tmp_path, prefix):
    BehaviorEngine(tmp_path / br.ENGINE_DB)._store.close()
    with pytest.raises(ValueError):
        br.erase_calendar_rows(prefix, home=tmp_path)
