"""Consolidating ~/.moe's per-store SQLite files into harbor_core/memory/cache.db
(service/storage/consolidate.py): every row survives, a crash at any step is recovered by
the next run without loss or duplication, a store never sees an empty file while its
legacy file is still unmigrated, and the privacy invariants (0600 modes, FTS
secure-delete) hold in the new files. A temporary home folder only; invented rows."""
from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest

from service import paths
from service.storage import consolidate as C

MARK = "qwyxzorbel"            # an invented word nothing else shares


class Crash(BaseException):
    """Stands for the process dying at a step: not caught by the migrator's handlers."""


@pytest.fixture(autouse=True)
def _fresh_process():
    C._reset_for_tests()
    yield
    C._reset_for_tests()


def _close(*stores):
    for s in stores:
        db = getattr(s, "_db", None) or getattr(s, "_conn", None)
        if db is not None:
            db.close()


def _populate_legacy(home: Path) -> None:
    """A 0.2-era home: each store in its own file, made by the real stores, with rows."""
    from service.assistant.day_plan_email import EmailStore
    from service.assistant.outbound_queue import OutboundQueue
    from service.assistant.store import AssistantStore
    from service.attention.ledger import Ledger
    from service.mail_memory.store import Store as MailStore
    from service.memory.facts import FactStore
    from service.memory.store import SessionStore
    from service.research.store import ResearchStore
    from service import attachment_store

    sessions = SessionStore(home / "sessions.db")
    sid = sessions.create_session()
    sessions.add_turn(sid, "user", f"my bicycle is called {MARK}")
    sessions.add_turn(sid, "assistant", "Noted.")
    facts = FactStore(home / "facts.db")
    keep = facts.add(f"Owns a red bicycle named {MARK}")
    facts.add("Prefers tea over coffee")
    facts.add("Likes long walks")
    facts.delete(facts.add("Was briefly into kites")["id"])
    assistant = AssistantStore(home / "assistant.db")
    queue = OutboundQueue(home / "assistant.db")
    research = ResearchStore(home / "research.db")
    ledger = Ledger(home / "attention" / "ledger.db")
    ledger._db.execute("INSERT INTO actions(source_id,state,decided_at) VALUES ('fixture:1','shadow',1)")
    mail = MailStore(home / "mail_memory" / "mail_memory.db")
    mail._db.execute("INSERT INTO meta(name,value) VALUES ('last_index','7')")
    daily = EmailStore(home / "daily-workspace" / "state.sqlite3")
    paths.private_mkdirs(home / "cache")
    cache = sqlite3.connect(home / "cache" / "attachment_text.db", isolation_level=None)
    cache.executescript(attachment_store._SCHEMA)
    attachment_store._ensure_fts(cache)
    cache.execute("INSERT INTO meta(key,value) VALUES ('fixture', 1.0)")
    cache.close()
    _close(sessions, facts, assistant, queue, research, ledger, mail, daily)
    assert keep


def _dump(path: Path) -> dict[str, list[tuple]]:
    """Every row of every ordinary and shadow table (not the virtual tables themselves)."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        out = {}
        for name, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'"):
            if name.startswith("sqlite_") or name == C.RECORD_TABLE:
                continue
            if sql and sql.upper().startswith("CREATE VIRTUAL"):
                continue
            q = C._q(name)
            out[name] = sorted(map(repr, conn.execute(f"SELECT * FROM {q}")))
        return out
    finally:
        conn.close()


def _legacy_dumps(home: Path) -> dict[str, dict]:
    return {s: _dump(paths.legacy_db(s, home)) for s in paths.LEGACY_DBS}


def _assert_all_rows_in_targets(home: Path, before: dict[str, dict]) -> None:
    for source, tables in before.items():
        target = _dump(home / paths.LEGACY_DBS[source][1])
        for name, rows in tables.items():
            assert target.get(name) == rows, f"{source}.{name}"


def _sqlite_files(home: Path) -> list[Path]:
    found = []
    for path in home.rglob("*"):
        if paths.MIGRATED_LEGACY_DIR_NAME in path.parts or not path.is_file():
            continue
        if path.read_bytes()[:16] == b"SQLite format 3\x00":
            found.append(path)
    return found


# --- grouping ------------------------------------------------------------------------

def test_no_two_stores_in_one_file_share_a_name(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    names: dict[str, dict[str, str]] = {}
    for source, (_legacy, target) in paths.LEGACY_DBS.items():
        conn = sqlite3.connect(paths.legacy_db(source, home))
        own = {name for (name,) in conn.execute("SELECT name FROM sqlite_master")
               if not name.startswith("sqlite_")}
        conn.close()
        group = names.setdefault(target, {})
        for name in own:
            if name in group and group[name] != paths.LEGACY_DBS[source][0]:
                # assistant's two stores share assistant.db already; anything else collides
                pytest.fail(f"{name} in both {group[name]} and {paths.LEGACY_DBS[source][0]}")
            group[name] = paths.LEGACY_DBS[source][0]


# --- the move ------------------------------------------------------------------------

def test_migrating_a_populated_home_keeps_every_row_and_retires_the_old_files(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    before = _legacy_dumps(home)
    assert sum(len(rows) for tables in before.values() for rows in tables.values()) > 10

    report = C.migrate(home)

    assert sorted(report.copied) == sorted(paths.LEGACY_DBS)
    assert sorted(report.retired) == sorted(paths.LEGACY_DBS)
    assert not report.kept
    _assert_all_rows_in_targets(home, before)
    for source in paths.LEGACY_DBS:
        assert not paths.legacy_db(source, home).exists()
        archived = home / paths.MIGRATED_LEGACY_DIR_NAME / C._run_id / paths.LEGACY_DBS[source][0]
        assert archived.is_file()
    files = _sqlite_files(home)
    assert sorted(p.name for p in files) == sorted(paths.CONSOLIDATED_DB_NAMES)
    for p in files:
        assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
        conn = sqlite3.connect(p)
        # rollback journal, as before: no deleted words left in older WAL frames
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        conn.close()


def test_the_stores_read_their_rows_from_the_new_files(tmp_path):
    from service.memory.facts import FactStore
    from service.memory.store import SessionStore
    from service.mail_memory.store import Store as MailStore

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.enable(home)                                          # what service/main.py does
    facts = FactStore(home / paths.MEMORY_DB_NAME)
    sessions = SessionStore(home / paths.CORE_DB_NAME)
    mail = MailStore(home / paths.MEMORY_DB_NAME)
    try:
        assert facts.path == home / paths.MEMORY_DB_NAME
        assert any(MARK in f["text"] for f in facts.search(MARK))
        assert sessions._db.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 2
        assert mail.meta("last_index") == "7"
        assert not (home / "facts.db").exists()
    finally:
        _close(facts, sessions, mail)


def test_a_fresh_start_makes_at_most_three_private_database_files(tmp_path):
    from service.assistant.day_plan_email import EmailStore
    from service.assistant.outbound_queue import OutboundQueue
    from service.assistant.store import AssistantStore
    from service.attention.ledger import Ledger
    from service.mail_memory.store import Store as MailStore
    from service.memory.facts import FactStore
    from service.memory.store import SessionStore
    from service.research.store import ResearchStore

    home = tmp_path / "home"
    home.mkdir()
    core, memory = home / paths.CORE_DB_NAME, home / paths.MEMORY_DB_NAME
    stores = [SessionStore(core), AssistantStore(core), OutboundQueue(core), ResearchStore(core),
              Ledger(core), EmailStore(core), FactStore(memory), MailStore(memory)]
    paths.private_sqlite_file(home / paths.CACHE_DB_NAME)
    try:
        files = _sqlite_files(home)
        assert len(files) <= 3
        assert {p.name for p in files} <= set(paths.CONSOLIDATED_DB_NAMES)
        for p in home.iterdir():
            if p.is_file() and p.name.startswith("harbor_"):
                assert stat.S_IMODE(os.stat(p).st_mode) == 0o600, p.name
        assert not (home / paths.MIGRATED_LEGACY_DIR_NAME).exists()
    finally:
        _close(*stores)


# --- crash safety --------------------------------------------------------------------

CRASH_POINTS = [("before_record", "facts"), ("before_commit", "facts"), ("after_commit", "facts"),
                ("before_checkpoint", ""), ("after_move-journal", "sessions"),
                ("after_move_main", "sessions"),
                ("after_move_main", "attachment_text")]


@pytest.mark.parametrize("step,source", CRASH_POINTS)
def test_a_crash_at_any_step_loses_and_duplicates_nothing(tmp_path, monkeypatch, step, source):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    # An empty (not hot) journal beside sessions.db, so a sidecar move is exercised too.
    (home / "sessions.db-journal").touch(mode=0o600)
    before = _legacy_dumps(home)

    def crash(at, at_source=""):
        if at == step and (not source or at_source == source):
            raise Crash(at)

    monkeypatch.setattr(C, "_crash_point", crash)
    with pytest.raises(Crash):
        C.migrate(home)
    monkeypatch.setattr(C, "_crash_point", lambda *a: None)

    # Meanwhile the stores see either the legacy file or a complete copy, never a gap.
    for s in paths.LEGACY_DBS:
        located = C.locate(s, home)
        if located == paths.legacy_db(s, home):
            assert _dump(located) == before[s]

    report = C.migrate(home)                                # the next start
    assert not report.kept
    _assert_all_rows_in_targets(home, before)
    for s in paths.LEGACY_DBS:
        assert not paths.legacy_db(s, home).exists(), s
        for suffix in ("-wal", "-shm", "-journal"):
            assert not Path(str(paths.legacy_db(s, home)) + suffix).exists(), (s, suffix)
        assert C.locate(s, home) == home / paths.LEGACY_DBS[s][1]
    # Each source recorded exactly once, rows not doubled.
    for name in paths.CONSOLIDATED_DB_NAMES:
        conn = sqlite3.connect(home / name)
        rows = conn.execute(f"SELECT source FROM {C.RECORD_TABLE}").fetchall()
        conn.close()
        assert len(rows) == len(set(rows))


def test_an_unrecorded_legacy_file_stays_in_use_until_its_copy_is_recorded(tmp_path, monkeypatch):
    from service.memory.facts import FactStore

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)

    def fail(at, at_source=""):
        if at == "before_commit" and at_source == "facts":
            raise sqlite3.OperationalError("disk full")      # an ordinary failure, caught

    monkeypatch.setattr(C, "_crash_point", fail)
    C.enable(home)
    facts = FactStore(home / paths.MEMORY_DB_NAME)
    try:
        assert facts.path == home / "facts.db"                 # still the legacy file
        assert any(MARK in f["text"] for f in facts.search(MARK))
        facts.add("Learned while the move was pending")
    finally:
        _close(facts)
    assert (home / "facts.db").exists()
    monkeypatch.setattr(C, "_crash_point", lambda *a: None)
    C._reset_for_tests()
    C.enable(home)                                             # the next start moves it
    facts = FactStore(home / paths.MEMORY_DB_NAME)
    try:
        assert facts.path == home / paths.MEMORY_DB_NAME
        texts = [f["text"] for f in facts.all()]
        assert "Learned while the move was pending" in texts
        assert any(MARK in t for t in texts)
    finally:
        _close(facts)


def test_a_corrupt_legacy_file_is_kept_and_still_used(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    legacy = home / "research.db"
    data = bytearray(legacy.read_bytes())
    data[100:4096] = b"\xff" * (4096 - 100)               # wreck the first page past the header
    legacy.write_bytes(bytes(data))
    report = C.migrate(home)
    assert "research" in report.kept
    assert legacy.exists()
    assert C.locate("research", home) == legacy
    assert "sessions" in report.retired                    # the others still moved


def test_a_legacy_file_changed_after_its_copy_is_left_in_place(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)

    def crash(at, at_source=""):
        if at == "after_commit" and at_source == "facts":
            raise Crash(at)

    monkeypatch.setattr(C, "_crash_point", crash)
    with pytest.raises(Crash):
        C.migrate(home)
    monkeypatch.setattr(C, "_crash_point", lambda *a: None)
    conn = sqlite3.connect(home / "facts.db")                # an older Harbor wrote to it
    conn.execute("INSERT INTO memory_settings(name, value) VALUES ('downgrade', '1')")
    conn.commit()
    conn.close()
    report = C.migrate(home)
    assert report.kept.get("facts") == "changed-after-copy"
    kept = home / paths.MIGRATED_LEGACY_DIR_NAME / f"{C.CHANGED_PREFIX}{C._run_id}" / "facts.db"
    assert kept.is_file()                                   # moved aside, nothing deleted
    assert C.locate("facts", home) == home / paths.MEMORY_DB_NAME
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    C.migrate(home)
    assert kept.is_file()                                   # never pruned


def test_a_name_already_in_the_new_file_is_never_overwritten(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    conn = sqlite3.connect(home / paths.MEMORY_DB_NAME)
    conn.execute("CREATE TABLE facts(id TEXT)")
    conn.execute("INSERT INTO facts VALUES ('already here')")
    conn.commit()
    conn.close()
    report = C.migrate(home)
    assert report.kept.get("facts") == "SourceConflict"
    assert (home / "facts.db").exists()
    conn = sqlite3.connect(home / paths.MEMORY_DB_NAME)
    assert conn.execute("SELECT * FROM facts").fetchall() == [("already here",)]
    conn.close()


def test_running_again_changes_nothing(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    after = {n: _dump(home / n) for n in paths.CONSOLIDATED_DB_NAMES}
    report = C.migrate(home)
    assert not report.copied and not report.retired and not report.kept
    assert {n: _dump(home / n) for n in paths.CONSOLIDATED_DB_NAMES} == after


# --- privacy -------------------------------------------------------------------------

def test_forgetting_after_the_move_still_scrubs_the_search_index(tmp_path):
    from service.memory.facts import FactStore

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.enable(home)
    facts = FactStore(home / paths.MEMORY_DB_NAME)
    try:
        config = dict(facts._db.execute("SELECT k, v FROM memory_fact_fts_config"))
        assert config.get("secure-delete") == 1                # carried over with the index
        for f in facts.search(MARK):
            facts.delete(f["id"])
        assert not facts.search(MARK)
        facts._db.commit()
    finally:
        _close(facts)
    blob = (home / paths.MEMORY_DB_NAME).read_bytes()
    wal = home / (paths.MEMORY_DB_NAME + "-wal")
    if wal.exists():
        blob += wal.read_bytes()
    conn = sqlite3.connect(home / paths.MEMORY_DB_NAME)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    assert MARK.encode() not in (home / paths.MEMORY_DB_NAME).read_bytes()


def test_the_archive_is_removed_at_the_next_start(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    archive = home / paths.MIGRATED_LEGACY_DIR_NAME
    assert any(archive.iterdir())
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    report = C.migrate(home)
    assert report.pruned
    assert not any(archive.iterdir())


def test_the_new_files_are_protected_like_the_old_ones():
    from service.skills import sandbox
    from service.safety import policy

    for name in paths.CONSOLIDATED_DB_NAMES:
        assert f"~/.moe/{name}" in sandbox._NEVER_READ
        assert name in sandbox._NEVER_READ_HARBOR
        assert name in policy._MOE_PROTECTED_NAMES
    assert paths.MIGRATED_LEGACY_DIR_NAME in policy._MOE_PROTECTED_NAMES


def test_only_an_enabled_process_migrates(tmp_path):
    from service.memory.facts import FactStore

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    facts = FactStore(home / paths.MEMORY_DB_NAME)          # a script or test importing a store
    try:
        assert facts.path == home / "facts.db"
        assert not (home / paths.MEMORY_DB_NAME).exists()
    finally:
        _close(facts)


def test_a_legacy_file_another_process_has_open_is_left_for_a_later_start(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    research = home / "research.db"
    other = sqlite3.connect(research)                       # an older Harbor still running
    other.execute("PRAGMA journal_mode=WAL")
    other.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    try:
        report = C.migrate(home)
        assert report.kept.get("research") == "LegacyBusy"
        assert research.exists()
        assert C.locate("research", home) == research
    finally:
        other.close()
    C._reset_for_tests()
    monkey_run = C._run_id
    report = C.migrate(home)
    assert "research" in report.retired
    assert C._run_id == monkey_run


def test_a_record_lost_after_the_move_puts_the_file_back(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    before = _legacy_dumps(home)
    C.migrate(home)
    # A power cut lost the copy: the record (committed with the rows) is gone.
    conn = sqlite3.connect(home / paths.MEMORY_DB_NAME)
    conn.execute(f"DELETE FROM {C.RECORD_TABLE} WHERE source='facts'")
    conn.commit()
    conn.close()
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    report = C.migrate(home)
    assert not report.pruned                                # the archive is not removed
    assert (home / "facts.db").is_file()                    # the file is back in place
    assert _dump(home / "facts.db") == before["facts"]
