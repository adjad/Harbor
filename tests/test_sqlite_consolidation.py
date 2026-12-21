"""Consolidating ~/.moe's per-store SQLite files into harbor_core/memory/cache.db
(service/storage/consolidate.py): every row survives, a crash at any step is recovered by
the next run without loss or duplication, a store never sees an empty file while its
legacy file is still unmigrated, and the privacy invariants (0600 modes, FTS
secure-delete) hold in the new files. A temporary home folder only; invented rows."""
from __future__ import annotations

import os
import sqlite3
import stat
import time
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


# --- review fixes: the archive and erases, locate's fallback, backups, shared locks ---

def _bytes_under(folder: Path) -> bytes:
    out = b""
    for item in sorted(folder.rglob("*")):
        if item.is_file() and not item.is_symlink():
            out += item.read_bytes()
    return out


def test_erase_archives_overwrites_and_removes_every_archived_copy(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    archive = home / paths.MIGRATED_LEGACY_DIR_NAME
    changed = archive / f"{C.CHANGED_PREFIX}{C._run_id}"
    paths.private_mkdirs(changed)
    (changed / "facts.db").write_bytes(f"older rows naming {MARK}".encode() * 50)
    assert MARK.encode() in _bytes_under(archive)
    seen_before_unlink = []
    real_rmtree = C.shutil.rmtree

    def rmtree(folder, *a, **k):                 # what is still readable when it is unlinked
        seen_before_unlink.append(_bytes_under(Path(folder)))
        return real_rmtree(folder, *a, **k)

    monkeypatch.setattr(C.shutil, "rmtree", rmtree)
    result = C.erase_archives(home)
    assert result.ok and C._run_id in result.erased and changed.name in result.erased
    assert not archive.exists()
    assert seen_before_unlink and all(MARK.encode() not in b for b in seen_before_unlink)
    _assert_all_rows_in_targets(home, {})        # the live files are untouched
    assert C.locate("facts", home) == home / paths.MEMORY_DB_NAME


def test_erase_archives_puts_back_an_archive_whose_copy_was_lost(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    before = _legacy_dumps(home)
    C.migrate(home)
    conn = sqlite3.connect(home / paths.MEMORY_DB_NAME)
    conn.execute(f"DELETE FROM {C.RECORD_TABLE} WHERE source='facts'")
    conn.commit()
    conn.close()
    result = C.erase_archives(home, wipe=frozenset(), targeted=[])
    assert result.ok and result.restored == ["facts.db"]
    assert _dump(home / "facts.db") == before["facts"]      # outside the erase: put back
    assert not (home / paths.MIGRATED_LEGACY_DIR_NAME).exists()


def test_erase_archives_with_no_archive_creates_nothing(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    result = C.erase_archives(home)
    assert result.ok and result.erased == []
    assert list(home.iterdir()) == []


def test_mail_erase_fact_forget_and_reset_erase_the_archive(tmp_path, monkeypatch):
    from service.memory import api as memory_api
    from service.providers.mail import memory as mail_memory
    from service import harbor_reset

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)                               # every source recorded: archives are duplicates
    monkeypatch.setenv("HARBOR_HOME", str(home))
    archive = home / paths.MIGRATED_LEGACY_DIR_NAME

    def archived():
        folder = archive / "20260101T000000-1-abcdef" / "mail_memory"
        paths.private_mkdirs(folder)
        (folder / "mail_memory.db").write_bytes(MARK.encode() * 10)

    # Mail erase on an account disconnect (no live mail memory here: "erased 0").
    archived()
    monkeypatch.setattr(C, "locate", lambda *a, **k: home / "absent.db")
    assert mail_memory.erase("someone@example.invalid") == "erased 0"
    assert not archive.exists()
    monkeypatch.undo()
    monkeypatch.setenv("HARBOR_HOME", str(home))

    # Forget one memory.
    archived()

    class Facts:
        def delete_unchanged(self, fid, expect):
            return True

    monkeypatch.setattr(memory_api, "facts", Facts())
    monkeypatch.setattr(memory_api.markdown_mirror, "after_change", lambda *_: None)
    assert memory_api.delete_fact(1) == {"ok": True}
    assert not archive.exists()

    # Reset: overwritten first (everything may go whole), then the reset's own delete.
    archived()
    calls = []
    real_erase = C.erase_archives

    def spy(h=None, **kw):
        calls.append((Path(h), kw))
        return real_erase(h, **kw)

    monkeypatch.setattr(C, "erase_archives", spy)
    monkeypatch.setattr(harbor_reset, "checked_home", lambda h, u: Path(h))
    monkeypatch.setattr(harbor_reset, "_erase_engine", lambda *a, **k: None)
    monkeypatch.setattr(harbor_reset, "_erase_kept", lambda *a, **k: None)
    out = harbor_reset.erase_home(home, tmp_path)
    assert calls == [(home, {})]                  # the default: wipe every store
    assert not archive.exists() and "archive_not_overwritten" not in out


def test_a_reset_reports_an_archive_it_could_not_overwrite(tmp_path, monkeypatch):
    from service import harbor_reset

    home = tmp_path / "home"
    home.mkdir()
    paths.private_mkdirs(home / paths.MIGRATED_LEGACY_DIR_NAME / "x")
    monkeypatch.setattr(C, "erase_archives",
                        lambda *a, **k: C.EraseResult(ok=False, reason="storage move in progress"))
    monkeypatch.setattr(harbor_reset, "checked_home", lambda h, u: Path(h))
    monkeypatch.setattr(harbor_reset, "_erase_engine", lambda *a, **k: None)
    monkeypatch.setattr(harbor_reset, "_erase_kept", lambda *a, **k: None)
    out = harbor_reset.erase_home(home, tmp_path)
    assert out["archive_not_overwritten"] == "storage move in progress"
    assert not (home / paths.MIGRATED_LEGACY_DIR_NAME).exists()     # still deleted


def test_the_mail_erase_and_gmail_erase_report_a_failed_archive_erase(monkeypatch):
    from service import gmail_source
    from service.providers.mail import memory as mail_memory

    failed = C.EraseResult(ok=False, reason="storage move in progress")
    seen = []
    monkeypatch.setattr(C, "erase_archives", lambda *a, **k: seen.append(k) or failed)
    monkeypatch.setattr(C, "locate", lambda *a, **k: Path("/nonexistent/absent.db"))
    assert mail_memory.erase("a@example.invalid") == (
        "erased 0; archived copies failed: storage move in progress; retried at next start")
    assert gmail_source._erase_archived_copies("a@example.invalid") == (
        "failed: storage move in progress; retried at next start")
    # Both erase one account's rows only: nothing is wiped whole.
    assert all(k["wipe"] == frozenset() and k["targeted"] == [C.account_erase("a@example.invalid")]
               for k in seen)
    assert mail_memory.erase("a@example.invalid", archives=False) == "erased 0"
    assert len(seen) == 2


def test_changed_copies_are_erased_after_thirty_days(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    archive = home / paths.MIGRATED_LEGACY_DIR_NAME
    old = archive / f"{C.CHANGED_PREFIX}20250101T000000-1-abcdef"
    recent = archive / f"{C.CHANGED_PREFIX}{C._run_id}"
    for folder in (old, recent):
        paths.private_mkdirs(folder)
        (folder / "facts.db").write_bytes(b"x" * 100)
    report = C.Report()
    C.prune_archive(home, report)
    assert old.name in report.pruned and not old.exists()
    assert recent.is_dir()


def test_locate_keeps_to_the_legacy_file_when_the_record_cannot_be_read(tmp_path, monkeypatch):
    from service.memory.facts import FactStore

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    before = _legacy_dumps(home)
    target = home / paths.MEMORY_DB_NAME
    sqlite3.connect(target).close()                   # a consolidated file exists...

    def busy(_target):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(C, "_recorded_sources", busy)   # ...but its record cannot be read
    assert C.locate("facts", home) == home / "facts.db"
    store = FactStore(target)
    assert store.path == home / "facts.db"             # the legacy file, not empty new tables
    store.add("Invented: kept in the legacy file")
    _close(store)
    conn = sqlite3.connect(target)
    assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []
    conn.close()
    monkeypatch.undo()
    report = C.migrate(home)                           # the move still happens later
    assert "facts" in report.copied and "facts" not in report.kept
    assert len(_dump(target)["facts"]) == len(before["facts"]["facts"]) + 1


def test_recovery_backups_of_the_new_files_are_protected():
    import re
    from service.skills import sandbox
    from service.safety import policy

    moe = paths.MOE_DIR
    roots = {str(p) for p in policy._credential_roots()}
    for name in (*paths.CONSOLIDATED_DB_NAMES, "assistant.db"):
        backup = f"{name}.recovery-backup"
        for sidecar in ("", "-wal", "-shm", "-journal"):
            assert f"~/.moe/{backup}{sidecar}" in sandbox._NEVER_READ
            assert f"{backup}{sidecar}" in sandbox._NEVER_READ_HARBOR
            assert any(re.search(p, f"cat ~/.moe/{backup}{sidecar}") for p in policy._SHELL_SECRET)
            assert any(re.search(p, f"cp {backup}{sidecar} /tmp/x") for p in policy._SHELL_SECRET)
            assert str(moe / (backup + sidecar)) in roots
        assert backup in policy._MOE_PROTECTED_NAMES


def test_stores_sharing_a_file_wait_for_each_other(tmp_path):
    import threading
    import time as _time
    from service.attention.ledger import Ledger
    from service.mail_memory.store import Store as MailStore
    from service.memory.facts import FactStore

    home = tmp_path / "home"
    home.mkdir()
    memory_db = home / paths.MEMORY_DB_NAME
    mail = MailStore(memory_db)
    facts = FactStore(memory_db)
    ledger = Ledger(home / paths.CORE_DB_NAME)
    assert mail._db.execute("PRAGMA busy_timeout").fetchone()[0] >= 30000
    assert ledger._db.execute("PRAGMA busy_timeout").fetchone()[0] >= 30000

    rows = [{"rowid": i, "account": "", "box": "INBOX", "ts": 1.0e9 + i, "subject": f"invented {i}",
             "sender": "a@example.invalid", "sender_name": "A", "bulk": False, "category": -1,
             "rfc_message_id": f"<{i}@example.invalid>", "conversation_id": 0, "sent_ts": 0}
            for i in range(3000)]
    errors: list[BaseException] = []
    waits: list[float] = []

    def merge():
        try:
            mail.upsert_index(rows, lambda _row: 1)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def remember():
        try:
            for n in range(20):
                started = _time.monotonic()
                facts.add(f"Invented fact number {n}")
                waits.append(_time.monotonic() - started)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=merge), threading.Thread(target=remember)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors
    # Never starved behind the merge: far under the 30 s wait even on a slow CI machine.
    assert len(waits) == 20 and max(waits) < 20
    assert mail._db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3000
    _close(mail, facts, ledger)


def _lose_the_facts_record(home: Path) -> None:
    conn = sqlite3.connect(home / paths.MEMORY_DB_NAME)
    conn.execute(f"DELETE FROM {C.RECORD_TABLE} WHERE source='facts'")
    conn.commit()
    conn.close()


def test_a_full_erase_removes_an_unrecorded_copy_so_nothing_comes_back(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    _lose_the_facts_record(home)                 # the only copy of facts.db is the archive's
    result = C.erase_archives(home, wipe={"facts"})
    assert result.ok and result.removed == ["facts.db"] and result.restored == []
    assert not (home / "facts.db").exists()
    assert not (home / paths.MIGRATED_LEGACY_DIR_NAME).exists()
    after_erase = _dump(home / paths.MEMORY_DB_NAME)
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    report = C.migrate(home)                       # a later start has nothing to bring back
    assert "facts" not in report.copied and not (home / "facts.db").exists()
    assert _dump(home / paths.MEMORY_DB_NAME) == after_erase


def _lose_the_copies(home: Path, *names: str) -> None:
    """A power cut lost these consolidated files' copies: they are gone, so every legacy
    file moved into them is unrecorded and its archived copy is the only one."""
    for name in names:
        for suffix in ("", "-journal", "-wal", "-shm"):
            (home / (name + suffix)).unlink(missing_ok=True)


def _rows(path, sql, *args):
    conn = sqlite3.connect(path)
    try:
        return [r[0] for r in conn.execute(sql, args)]
    finally:
        conn.close()


def _facts_with_mark(home: Path) -> tuple[int, set[str]]:
    archived = next((home / paths.MIGRATED_LEGACY_DIR_NAME).iterdir()) / "facts.db"
    target = _rows(archived, "SELECT id FROM facts WHERE text LIKE ?", f"%{MARK}%")[0]
    others = set(_rows(archived, "SELECT text FROM facts WHERE status='active' AND id<>?", target))
    assert others
    return target, others


def test_forgetting_one_fact_keeps_every_other_fact_in_an_unrecorded_copy(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    _lose_the_copies(home, paths.MEMORY_DB_NAME)
    target, others = _facts_with_mark(home)
    result = C.erase_archives(home, wipe=frozenset(), targeted=[C.forget_facts_erase([target])])
    assert result.ok and result.cleaned == ["facts.db"] and result.removed == []
    assert "mail_memory/mail_memory.db" in result.restored          # not part of this erase
    assert set(_rows(home / "facts.db", "SELECT text FROM facts WHERE status='active'")) == others
    assert MARK.encode() not in (home / "facts.db").read_bytes()   # secure-delete, not hidden
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    report = C.migrate(home)                       # the next move copies the cleaned file in
    assert "facts" in report.copied and not report.kept
    assert not (home / "facts.db").exists()
    assert set(_rows(home / paths.MEMORY_DB_NAME,
                     "SELECT text FROM facts WHERE status='active'")) == others
    for item in home.rglob("*"):
        if item.is_file() and not item.name.startswith(paths.CORE_DB_NAME):
            assert MARK.encode() not in item.read_bytes(), item   # the chat (core) still says it


def test_a_cleaner_that_fails_keeps_the_copy_archived_and_the_next_start_finishes(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    _lose_the_copies(home, paths.MEMORY_DB_NAME)
    target, others = _facts_with_mark(home)
    real_apply = C._apply

    def broken(spec, source, path):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(C, "_apply", broken)
    result = C.erase_archives(home, wipe=frozenset(), targeted=[C.forget_facts_erase([target])])
    assert not result.ok and "kept in the archive" in result.reason
    assert not (home / "facts.db").exists()          # never put back with the fact in it
    assert C._read_pending(home) == (frozenset(), [C.forget_facts_erase([target])])
    monkeypatch.setattr(C, "_apply", real_apply)
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    report = C.migrate(home)                         # the pending erase runs first, then the move
    assert "facts" in report.copied
    assert set(_rows(home / paths.MEMORY_DB_NAME,
                     "SELECT text FROM facts WHERE status='active'")) == others
    assert not (home / C.ERASE_PENDING_NAME).exists()
    assert MARK.encode() not in (home / paths.MEMORY_DB_NAME).read_bytes()


def test_a_targeted_erase_that_times_out_is_finished_before_the_next_restore(tmp_path, monkeypatch):
    import fcntl

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    _lose_the_copies(home, paths.MEMORY_DB_NAME)
    target, others = _facts_with_mark(home)
    monkeypatch.setattr(C, "ERASE_LOCK_WAIT_S", 0.2)
    holder = os.open(home / C.LOCK_NAME, os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        result = C.erase_archives(home, wipe=frozenset(), targeted=[C.forget_facts_erase([target])])
    finally:
        fcntl.flock(holder, fcntl.LOCK_UN)
        os.close(holder)
    assert not result.ok and C._read_pending(home)[1] == [C.forget_facts_erase([target])]
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    report = C.migrate(home)                         # erase first: prune would have restored it
    assert "facts" in report.copied
    assert set(_rows(home / paths.MEMORY_DB_NAME,
                     "SELECT text FROM facts WHERE status='active'")) == others
    assert MARK.encode() not in (home / paths.MEMORY_DB_NAME).read_bytes()


def test_disconnecting_account_a_keeps_account_b_in_an_unrecorded_copy(tmp_path, monkeypatch):
    from service.assistant.store import AssistantStore
    from service.mail_memory.store import Store as MailStore
    from service.memory.facts import FactStore
    from service.mail_memory import profile_facts

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    a, b = "alice@example.invalid", "bob@example.invalid"
    mail = MailStore(home / "mail_memory" / "mail_memory.db")
    mail.upsert_index([{"rowid": i, "account": acct, "box": "INBOX", "ts": 1.0e9 + i,
                        "subject": f"invented {acct}", "sender": "x@example.invalid",
                        "sender_name": "X", "bulk": False, "category": -1, "conversation_id": 0,
                        "sent_ts": 0, "rfc_message_id": f"<{i}@example.invalid>"}
                       for i, acct in enumerate((a, b))], lambda _row: 1)
    _close(mail)
    facts = FactStore(home / "facts.db")
    for acct, word in ((a, "Zorbapple"), (b, "Quillmint")):
        facts.add(f"Works at {word}", "fact", origin="mail", evidence=[{
            "source_type": profile_facts.SOURCE_TYPE, "source_id": profile_facts.source_id(acct, "m1"),
            "quote": f"I work at {word}", "observed_at": 1.0}])
    _close(facts)
    cache = sqlite3.connect(home / "cache" / "attachment_text.db")
    for n, acct in enumerate((a, b)):
        digest = f"{n + 1:064x}"
        cache.execute("INSERT INTO texts(digest,version,kind,text,cut,note,how,bytes,created,last_used) "
                      "VALUES (?,1,'pdf',?,0,'','x',9,1,1)", (digest, f"attachment of {acct}"))
        cache.execute("INSERT INTO owners(digest, account) VALUES (?,?)", (digest, acct))
    cache.commit()
    cache.close()
    assistant = AssistantStore(home / "assistant.db")
    for n, (acct, title) in enumerate(((a, "Plinkerton review"), (b, "Brambleworth sync"))):
        cid = f"c{n}"
        assistant._db.execute(
            "INSERT INTO commitments(id, source, source_id, kind, title, account, when_ts, "
            "created_at, updated_at) VALUES (?, 'calendar', ?, 'event', ?, ?, ?, 1, 1)",
            (cid, f"gcal:{acct}:evt{n}", title, acct, 2.0e9 + n))
        assistant._db.execute("INSERT INTO assistant_schedule_versions VALUES (?, 'v1')", (cid,))
    assistant._db.commit()
    for acct, cid in ((a, "c0"), (b, "c1")):          # events about each account's rows
        assistant.enqueue_event({"type": "invented_event", "commitment_id": cid, "title": f"about {cid}"})
        assistant.enqueue_event({"type": "invented_event", "source_id": f"gcal:{acct}:other", "title": "by source"})
    _close(assistant)
    C.migrate(home)
    _lose_the_copies(home, paths.CORE_DB_NAME, paths.MEMORY_DB_NAME, paths.CACHE_DB_NAME)
    result = C.erase_archives(home, wipe=frozenset(), targeted=[C.account_erase(a)])
    assert result.ok, result.reason
    assert sorted(result.cleaned) == ["assistant.db", "cache/attachment_text.db", "facts.db",
                                      "mail_memory/mail_memory.db"]
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    report = C.migrate(home)                         # the cleaned copies move into fresh files
    assert {"assistant", "facts", "mail_memory", "attachment_text"} <= set(report.copied)
    assert not report.kept
    core, memory, cache_db = (home / paths.CORE_DB_NAME, home / paths.MEMORY_DB_NAME,
                              home / paths.CACHE_DB_NAME)
    assert _rows(memory, "SELECT account FROM messages") == [b]
    active = _rows(memory, "SELECT text FROM facts WHERE status='active'")
    assert "Works at Quillmint" in active and "Works at Zorbapple" not in active
    assert _rows(cache_db, "SELECT account FROM owners") == [b]
    assert _rows(core, "SELECT title FROM commitments WHERE source='calendar'") == ["Brambleworth sync"]
    assert _rows(core, "SELECT commitment_id FROM assistant_schedule_versions") == ["c1"]
    payloads = _rows(core, "SELECT payload FROM assistant_events WHERE kind='invented_event'")
    assert len(payloads) == 2 and all('"c1"' in p or f"gcal:{b}:" in p for p in payloads), payloads
    for item in (cache_db, core):
        assert a.encode() not in item.read_bytes(), item
    assert b"Plinkerton" not in core.read_bytes()
    # facts.db keeps, as the live store does, only the suppression of A's source ids (so that
    # mail is never learned again), never the fact's words; mail memory likewise its meta.
    assert b"Zorbapple" not in memory.read_bytes()
    assert _rows(memory, "SELECT kind || ':' || value FROM memory_suppression "
                         "WHERE value LIKE '%alice%'") == [f"source:mail:{a}|m1"]


def test_an_unreadable_pending_marker_keeps_the_older_copies_untouched(tmp_path, monkeypatch, caplog):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    _lose_the_copies(home, paths.MEMORY_DB_NAME)
    (home / C.ERASE_PENDING_NAME).write_text("{not json")
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    with caplog.at_level("ERROR"):
        C.migrate(home)
    assert "could not be read" in caplog.text
    assert not (home / "facts.db").exists()             # neither put back nor wiped on a guess
    assert list((home / paths.MIGRATED_LEGACY_DIR_NAME).rglob("facts.db"))
    assert (home / C.ERASE_PENDING_NAME).exists()


def test_an_erase_that_cannot_finish_says_so_and_finishes_at_the_next_start(tmp_path, monkeypatch):
    import fcntl

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    monkeypatch.setattr(C, "ERASE_LOCK_WAIT_S", 0.2)
    holder = os.open(home / C.LOCK_NAME, os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)           # a storage move holds the folder
    try:
        result = C.erase_archives(home, wipe={"facts"})
    finally:
        fcntl.flock(holder, fcntl.LOCK_UN)
        os.close(holder)
    assert not result.ok and "in progress" in result.reason
    assert result.summary() == "failed: storage move in progress; retried at next start"
    assert (home / paths.MIGRATED_LEGACY_DIR_NAME).exists()
    assert C._read_pending(home) == (frozenset({"facts"}), [])
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    C.migrate(home)                                # the next start finishes it first
    assert not (home / paths.MIGRATED_LEGACY_DIR_NAME).exists()
    assert not (home / C.ERASE_PENDING_NAME).exists()


def test_a_failed_archive_erase_is_reported_by_forget(monkeypatch):
    from service.memory import api as memory_api

    failed = C.EraseResult(ok=False, reason="storage move in progress")
    monkeypatch.setattr(C, "erase_archives", lambda *a, **k: failed)

    class Facts:
        def delete_unchanged(self, fid, expect):
            return True

    monkeypatch.setattr(memory_api, "facts", Facts())
    monkeypatch.setattr(memory_api.markdown_mirror, "after_change", lambda *_: None)
    assert memory_api.delete_fact(1)["archived_copies"].startswith("failed:")


def test_a_damaged_new_file_keeps_the_archive(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    monkeypatch.setattr(C, "_quick_check_ok", lambda path: path.name != paths.MEMORY_DB_NAME)
    result = C.erase_archives(home)
    assert not result.ok and "quick_check" in result.reason
    assert any((home / paths.MIGRATED_LEGACY_DIR_NAME).iterdir())
    assert (home / C.ERASE_PENDING_NAME).exists()


def test_a_hard_linked_file_is_never_overwritten(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"someone else's bytes")
    folder = tmp_path / "archive"
    folder.mkdir()
    os.link(outside, folder / "facts.db")
    assert C._scrub_tree(folder)
    assert outside.read_bytes() == b"someone else's bytes"


@pytest.mark.skipif(not os.environ.get("RUN_STORAGE_TIMING"),
                    reason="slow: set RUN_STORAGE_TIMING=1 to time a large move")
def test_moving_a_large_home_finishes_within_the_apps_health_wait(tmp_path):
    """Times the move of a large invented home (temp folder only) against the app's 20 s wait.

    Sizes: STORAGE_TIMING_MESSAGES mail-memory rows (default 1,000,000) and
    STORAGE_TIMING_TEXTS attachment texts of about 12 KB (default 40,000)."""
    import random
    import string
    import time as _time

    n_msg = int(os.environ.get("STORAGE_TIMING_MESSAGES", 1_000_000))
    n_txt = int(os.environ.get("STORAGE_TIMING_TEXTS", 40_000))
    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    rnd = random.Random(7)
    words = ["".join(rnd.choices(string.ascii_lowercase, k=rnd.randint(3, 9))) for _ in range(5000)]
    mail = sqlite3.connect(home / "mail_memory" / "mail_memory.db")
    mail.executemany(
        "INSERT INTO messages(key,rowid,account,box,ts,subject,sender,sender_name,tier,note,"
        "rfc_message_id,updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ((f"k{i}", i, "a@example.invalid", "INBOX", 1.0e9 + i, " ".join(rnd.choices(words, k=8)),
          f"s{i % 900}@example.invalid", "Invented Sender", i % 4, " ".join(rnd.choices(words, k=20)),
          f"<{i}@example.invalid>", 1.0) for i in range(n_msg)))
    mail.commit()
    mail.close()
    cache = sqlite3.connect(home / "cache" / "attachment_text.db")
    for i in range(n_txt):
        body = " ".join(rnd.choices(words, k=12 * 160))
        cache.execute("INSERT INTO texts(digest,version,kind,text,cut,note,how,bytes,created,last_used) "
                      "VALUES (?,1,'pdf',?,0,'','x',?,1,1)", (f"{i:064x}", body, len(body)))
        cache.execute("INSERT INTO ft(rowid, body) VALUES (?,?)", (i + 1, body))
    cache.commit()
    cache.close()
    size = sum(p.stat().st_size for p in home.rglob("*") if p.is_file())
    started = _time.monotonic()
    report = C.enable(home)
    took = _time.monotonic() - started
    print(f"\nmoved {size / 1e6:.0f} MB ({n_msg} messages, {n_txt} texts) in {took:.2f} s")
    assert report is not None and not report.kept and len(report.copied) == len(paths.LEGACY_DBS)
    assert took < 20, f"{took:.1f} s: past the app's 20 s health wait"


# --- concurrent erases and the pending marker -------------------------------------------

def test_an_erase_that_times_out_while_a_move_holds_the_folder_is_not_overtaken(tmp_path, monkeypatch):
    """migrate holds the folder lock (pruning) while a Forget times out on it: the prune must
    not put the older copy back with the forgotten fact, and the next start finishes it."""
    import threading

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    _lose_the_copies(home, paths.MEMORY_DB_NAME)
    target, others = _facts_with_mark(home)
    monkeypatch.setattr(C, "ERASE_LOCK_WAIT_S", 0.3)
    in_prune, erase_done = threading.Event(), threading.Event()
    real_prune = C.prune_archive

    def slow_prune(h, report=None):
        in_prune.set()
        assert erase_done.wait(10)                 # the erase gave up while we held the folder
        return real_prune(h, report)

    monkeypatch.setattr(C, "prune_archive", slow_prune)
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    mover = threading.Thread(target=C.migrate, args=(home,))
    mover.start()
    assert in_prune.wait(10)
    result = C.erase_archives(home, wipe=frozenset(), targeted=[C.forget_facts_erase([target])])
    erase_done.set()
    mover.join(20)
    assert not result.ok and "in progress" in result.reason
    assert not (home / "facts.db").exists()          # the prune did not put it back
    monkeypatch.setattr(C, "prune_archive", real_prune)
    monkeypatch.setattr(C, "_run_id", "the-start-after")
    report = C.migrate(home)
    assert "facts" in report.copied
    assert set(_rows(home / paths.MEMORY_DB_NAME,
                     "SELECT text FROM facts WHERE status='active'")) == others
    assert MARK.encode() not in (home / paths.MEMORY_DB_NAME).read_bytes()
    assert not (home / C.ERASE_PENDING_NAME).exists()


def test_two_overlapping_erases_never_drop_each_others_entry(tmp_path, monkeypatch):
    """Forget B holds the folder while Forget A times out and records itself: B finishing
    must remove only its own entry, and A's is then finished; both facts go, the rest stay."""
    import threading

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    C.migrate(home)
    _lose_the_copies(home, paths.MEMORY_DB_NAME)
    first, others = _facts_with_mark(home)
    archived = next((home / paths.MIGRATED_LEGACY_DIR_NAME).iterdir()) / "facts.db"
    second = _rows(archived, "SELECT id FROM facts WHERE text = 'Prefers tea over coffee'")[0]
    monkeypatch.setattr(C, "ERASE_LOCK_WAIT_S", 0.3)
    in_b, a_done = threading.Event(), threading.Event()
    real_apply = C._apply

    def slow_apply(spec, source, path):
        if spec == C.forget_facts_erase([second]) and not in_b.is_set():
            in_b.set()
            assert a_done.wait(10)
        return real_apply(spec, source, path)

    monkeypatch.setattr(C, "_apply", slow_apply)
    results = {}
    b = threading.Thread(target=lambda: results.setdefault("b", C.erase_archives(
        home, wipe=frozenset(), targeted=[C.forget_facts_erase([second])])))
    b.start()
    assert in_b.wait(10)
    results["a"] = C.erase_archives(home, wipe=frozenset(), targeted=[C.forget_facts_erase([first])])
    a_done.set()
    b.join(20)
    assert not results["a"].ok                       # A waited out the folder lock...
    assert results["b"].ok                           # ...B finished,
    assert C._read_pending(home) == (frozenset(), [C.forget_facts_erase([first])])   # A stays
    assert not (home / "facts.db").exists()          # and the copy waits for A, not put back
    monkeypatch.setattr(C, "_run_id", "a-later-start")
    report = C.migrate(home)
    assert "facts" in report.copied
    left = set(_rows(home / paths.MEMORY_DB_NAME, "SELECT text FROM facts WHERE status='active'"))
    assert left == others - {"Prefers tea over coffee"}
    assert MARK.encode() not in (home / paths.MEMORY_DB_NAME).read_bytes()
    assert not (home / C.ERASE_PENDING_NAME).exists()


def test_a_stale_temp_marker_goes_at_the_next_start(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / C.ERASE_PENDING_TMP).write_text('{"wipe": [], "targeted": [{"kind": "account", '
                                            '"account": "a@example.invalid"}]}')
    C.migrate(home)
    assert not (home / C.ERASE_PENDING_TMP).exists()


def test_an_unreadable_marker_tells_the_owner(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / C.ERASE_PENDING_NAME).write_text("{not json")
    shown = []
    monkeypatch.setattr(C, "_notify_held_back", lambda: shown.append(True))
    C.enable(home)
    assert shown == [True]


def test_account_erase_ignores_case():
    assert C.account_erase(" Alice@Example.Invalid ") == C.account_erase("alice@example.invalid")


def test_the_pending_marker_and_its_temp_and_lock_are_protected():
    import re
    from service.skills import sandbox
    from service.safety import policy

    names = (C.ERASE_PENDING_NAME, C.ERASE_PENDING_TMP, C.ERASE_PENDING_LOCK)
    assert names == (".migrated-legacy-erase-pending", ".migrated-legacy-erase-pending.tmp",
                     ".migrated-legacy-erase-pending.lock")
    roots = {str(p) for p in policy._credential_roots()}
    for name in names:
        assert f"~/.moe/{name}" in sandbox._NEVER_READ
        assert name in sandbox._NEVER_READ_HARBOR
        assert name in policy._MOE_PROTECTED_NAMES
        assert str(paths.MOE_DIR / name) in roots
        for command in (f"cat ~/.moe/{name}", f"cat {name}", f"cp {name} /tmp/x"):
            assert any(re.search(p, command) for p in policy._SHELL_SECRET), command
        assert policy._HARBOR_PROTECTED_TAIL.match(name)


def test_an_erase_during_the_first_move_reaches_the_copy_it_archives(tmp_path, monkeypatch):
    """A Forget that arrives while the first move holds the folder, with facts.db copied but
    not yet archived, must still reach that archived copy once the move lets go."""
    import threading

    home = tmp_path / "home"
    home.mkdir()
    _populate_legacy(home)
    target = _rows(home / "facts.db", "SELECT id FROM facts WHERE text LIKE ?", f"%{MARK}%")[0]
    real_retire, results, started = C._retire, {}, threading.Event()

    def retire_with_an_erase_waiting(h, source, identity):
        if source == "facts" and not started.is_set():
            started.set()
            eraser = threading.Thread(target=lambda: results.setdefault("r", C.erase_archives(
                h, wipe=frozenset(), targeted=[C.forget_facts_erase([target])])))
            eraser.start()
            results["thread"] = eraser
            deadline = time.monotonic() + 10
            while not (h / C.ERASE_PENDING_NAME).exists():   # recorded, now waiting on us
                assert time.monotonic() < deadline
                time.sleep(0.01)
        return real_retire(h, source, identity)

    monkeypatch.setattr(C, "_retire", retire_with_an_erase_waiting)
    C.migrate(home)
    results["thread"].join(40)
    assert results["r"].ok, results["r"].reason
    assert not (home / C.ERASE_PENDING_NAME).exists()
    for item in (home / paths.MIGRATED_LEGACY_DIR_NAME).rglob("*") if (
            home / paths.MIGRATED_LEGACY_DIR_NAME).exists() else ():
        assert not (item.is_file() and MARK.encode() in item.read_bytes()), item


def test_the_held_back_notice_says_what_it_means():
    words = C.HELD_BACK_NOTICE.lower()
    assert "held back" in words and "not shown" in words and "reset" in words and "removes" in words
