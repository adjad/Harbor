"""Move Harbor's per-store SQLite files into three consolidated files, crash-safely.

Before this, ~/.moe held one SQLite file per store (sessions.db, facts.db, assistant.db,
research.db, attention/ledger.db, mail_memory/mail_memory.db, daily-workspace/state.sqlite3,
cache/attachment_text.db). Their tables now live in three files (service/paths.py):

    harbor_core.db    sessions, assistant, daily_workspace, research, attention_ledger
    harbor_memory.db  facts, mail_memory
    harbor_cache.db   attachment_text (rebuildable)

Every store keeps its own table names; the groups were chosen so no two stores in one
file share a table, index or trigger name (tests/test_sqlite_consolidation.py checks it).
behavior.db and behavior_runtime.db are not moved yet: the behavior engine works on its
files as whole files (moves one aside on a schema it cannot read, deletes them to forget,
reads a newer build's version from the file), and none of that may happen to a file that
also holds remembered facts or chats.

The move, per legacy file, never loses a row whatever step a crash interrupts:

1. Claim the legacy file: fold a WAL file back into a rollback-journal file (SQLite
   refuses while any other connection, in any process, has it open: an older Harbor still
   running keeps its file and the move waits for a later start), run
   ``PRAGMA quick_check``, and hold a shared lock on it until it is retired, so no other
   process can write to it in between. A file that fails stays where it is and in use.
2. Copy, in ONE transaction on the consolidated file: create the tables, copy every row
   (rowids kept; full-text indexes copied through their shadow tables, so an index's
   ``secure-delete`` setting comes along), then indexes, views and triggers. Each table's
   row count is compared with the legacy file's; any difference rolls the whole copy
   back. The same transaction writes the legacy file's row in ``_harbor_consolidation``,
   so "copied" and "recorded as copied" commit together or not at all.
3. Durability: the copy commits with ``synchronous=FULL`` and ``fullfsync`` (macOS's
   fsync alone leaves data in the drive's cache), then the file and its folder get
   F_FULLFSYNC.
4. Only then is the legacy file retired: its sidecars, then the file itself, are renamed
   into ``~/.moe/.migrated-legacy/<run>/`` and the folders fsync-ed. A later start removes
   that archive once every consolidated file passes ``quick_check`` and still holds the
   record of each archived file, and the archived file is the one that was copied
   (prune_archive); a record that did not survive puts the file back instead. So a
   forgotten fact's words do not outlive the next start in an old copy, and the archive
   is never removed while it is the only copy.

The consolidated files keep SQLite's rollback journal, as the per-store files had: in WAL
mode a forgotten fact's or deleted chat's words would stay readable in older WAL frames
until a checkpoint, which ``secure_delete`` does not cover.

Only the backend the app launched migrates (enable(), from service/main.py); a script or
test importing a store only finds files (locate) and never moves anything.

Re-running after a crash at any step is safe: an unrecorded copy was rolled back (step 2
starts again from nothing), a recorded one is not copied twice and only its retirement
is finished. Until a legacy file is recorded as copied, the store that owns it keeps
opening the legacy file (resolve / locate), so a migration that fails or is interrupted
never shows the owner an empty store and never leaves new rows in a file the later copy
would collide with. A legacy file that changed after it was copied (an older Harbor ran
in between) is moved to ``.migrated-legacy/changed-<run>/``, kept there (never pruned)
and logged: its later rows are not merged, but nothing is deleted.

Nothing here leaves the Mac or reports anywhere: the log lines carry table names and
counts, never row contents.
"""
from __future__ import annotations

import calendar
import contextlib
import dataclasses
import errno
import fcntl
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
from pathlib import Path

from service import paths

log = logging.getLogger(__name__)

RECORD_TABLE = "_harbor_consolidation"
# Archive folders holding a legacy file that changed after its copy: never pruned.
CHANGED_PREFIX = "changed-"
# How long a changed-<run> folder is kept before it is securely erased at a start.
CHANGED_KEEP_SECONDS = 30 * 24 * 3600
LOCK_NAME = ".consolidate.lock"
# How long a store sharing a consolidated file waits for another store's write lock.
BUSY_TIMEOUT_S = 30.0
_SIDECARS = ("-wal", "-shm", "-journal")
# FTS shadow-table suffixes, for a SQLite too old for PRAGMA table_list's 'shadow' type.
_SHADOW_SUFFIXES = ("_data", "_idx", "_content", "_docsize", "_config",       # fts5
                    "_segments", "_segdir", "_stat")                            # fts3/4
_WITHOUT_ROWID = re.compile(r"\)\s*(?:STRICT\s*,\s*)?WITHOUT\s+ROWID\s*(?:,\s*STRICT\s*)?;?\s*$",
                            re.IGNORECASE)

_lock = threading.RLock()
_running = threading.local()
_ensured: set[str] = set()
_enabled: set[str] = set()
_held_back: set[str] = set()          # homes whose pending erase could not be read
_run_id = f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{os.getpid()}-{os.urandom(3).hex()}"


class SourceConflict(Exception):
    """The consolidated file already holds a name the legacy file would create."""


class CountMismatch(Exception):
    """A copied table's row count differs from the legacy file's."""


@dataclasses.dataclass
class Report:
    copied: dict[str, dict[str, int]] = dataclasses.field(default_factory=dict)
    retired: list[str] = dataclasses.field(default_factory=list)
    kept: dict[str, str] = dataclasses.field(default_factory=dict)       # source -> why
    pruned: list[str] = dataclasses.field(default_factory=list)


def _crash_point(step: str, source: str = "") -> None:
    """A seam for tests/test_sqlite_consolidation.py to stop the migrator at `step`."""


# --- where a store opens -----------------------------------------------------------

def _target_name(source: str) -> str:
    return paths.LEGACY_DBS[source][1]


def _home_key(home: Path) -> str:
    return os.path.realpath(home)


def resolve(source: str, path: str | os.PathLike[str]) -> Path:
    """The file the store for `source` should open, given the path it was configured with.

    A path that is not the consolidated file for `source` (a test's temp file, an explicit
    legacy path) comes back unchanged. For the consolidated file the migrator runs first
    (once per home folder and process); then the consolidated file is returned unless
    `source`'s legacy file is still there unrecorded (its migration failed or is still to
    come), in which case the store keeps using the legacy file."""
    path = Path(path)
    if path.name != _target_name(source):
        return path
    home = path.parent
    if _home_key(home) in _enabled:
        ensure(home)
    return locate(source, home)


def enable(home: str | os.PathLike[str] | None = None) -> Report | None:
    """Let this process migrate `home` (default: the Harbor home), and migrate it now.

    Called once by the backend the app launched, before any store opens. Any other
    process (a script, a test, a second backend) only finds files."""
    home = Path(home) if home is not None else paths.moe_dir()
    _enabled.add(_home_key(home))
    started = time.monotonic()
    report = ensure(home)
    if _home_key(home) in _held_back:
        _notify_held_back()
    if report is not None and (report.copied or report.retired or report.kept or report.pruned):
        log.warning("storage consolidation: copied %d, retired %d, kept %d, pruned %d in %d ms",
                    len(report.copied), len(report.retired), len(report.kept),
                    len(report.pruned), int((time.monotonic() - started) * 1000))
    return report


HELD_BACK_NOTICE = ("Some of your older Harbor data is held back and not shown: a record of what "
                    "to erase from it could not be read, so Harbor won't use it. Resetting Harbor "
                    "in Settings removes it.")


def _notify_held_back() -> None:
    """The owner sees it (a notch notification, durable, once), not only the log."""
    try:
        from service.assistant.hub import hub
        hub.publish_sync({"type": "urgent_notice", "notice": "storage:held-back",
                          "body": HELD_BACK_NOTICE}, dedupe_key="storage:held-back")
    except Exception as exc:  # noqa: BLE001 — the log line stands
        log.error("storage consolidation: could not show the held-back notice (%s)",
                  type(exc).__name__)


def locate(source: str, home: str | os.PathLike[str] | None = None) -> Path:
    """Where `source`'s tables are right now, without migrating anything (read-only readers)."""
    home = Path(home) if home is not None else paths.moe_dir()
    target = home / _target_name(source)
    legacy = paths.legacy_db(source, home)
    if not _is_regular(legacy):
        return target
    try:
        recorded = _recorded_sources(target)
    except sqlite3.Error:
        # Could not read the record (locked past the wait). The legacy file is still in
        # place, so it is the one that holds this store's rows for certain: opening the
        # consolidated file would create empty tables there, strand the legacy rows
        # behind them and make the later copy refuse (SourceConflict) for good.
        return legacy
    return target if source in recorded else legacy


def _is_regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _recorded_sources(target: Path) -> dict[str, dict]:
    """The legacy files recorded as copied into `target`, read-only; {} if there is no
    file or no record table. Any other error (a lock held past the wait) is raised."""
    if not _is_regular(target):
        return {}
    conn = sqlite3.connect(f"{target.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        rows = conn.execute(f"SELECT source, identity FROM {RECORD_TABLE}").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return {}
        raise
    finally:
        conn.close()
    out = {}
    for source, identity in rows:
        try:
            out[source] = json.loads(identity or "{}")
        except ValueError:
            out[source] = {}
    return out


# --- the run ------------------------------------------------------------------------

def ensure(home: str | os.PathLike[str] | None = None) -> Report | None:
    """Run the migrator for `home` (default: the Harbor home) once in this process.

    Never raises: a failure is logged, the legacy files stay in use and the next start
    tries again. Re-entrant: the stores' own open path calls back in here (through
    resolve) while the migrator is opening the consolidated files, and returns at once."""
    home = Path(home) if home is not None else paths.moe_dir()
    key = _home_key(home)
    if key in _ensured or getattr(_running, "active", False):
        return None
    with _lock:
        if key in _ensured:
            return None
        _running.active = True
        try:
            return migrate(home)
        except Exception as exc:          # noqa: BLE001 — startup never stops on this
            log.warning("storage consolidation failed (%s); the older files stay in use",
                        type(exc).__name__)
            return None
        finally:
            _running.active = False
            _ensured.add(key)


def migrate(home: str | os.PathLike[str]) -> Report:
    """Copy, verify, record and retire every legacy file under `home`; prune old archives.

    Holds an exclusive lock file in `home` for the whole run, so two processes never
    migrate the same folder at once. Raises only on a lock or folder problem; a legacy
    file that cannot be moved is reported in Report.kept and left in use."""
    home = Path(home)
    report = Report()
    try:
        info = os.lstat(home)
    except FileNotFoundError:
        return report
    if not stat.S_ISDIR(info.st_mode):
        return report
    with _folder_lock(home):
        _clear_stale_temp(home)
        pending = _read_pending(home)
        erase_unfinished = False
        if pending is not None:
            if _UNKNOWN in pending[1]:
                _held_back.add(_home_key(home))
            # An erase the owner asked for did not finish last time: before any restore or
            # copy runs, so an older copy is never put back with the erased rows in it.
            finished = _erase_archives_locked(home, *pending)
            if finished.ok:
                _remove_pending(home, *pending)    # only these: one added meanwhile stays
            else:
                erase_unfinished = True
                log.warning("storage consolidation: pending archive erase still not finished (%s)",
                            finished.reason)
        groups: dict[str, list[str]] = {}
        for source, (_legacy, target_name) in paths.LEGACY_DBS.items():
            groups.setdefault(target_name, []).append(source)
        for target_name, sources in groups.items():
            target = home / target_name
            present = [s for s in sources if _is_regular(paths.legacy_db(s, home))]
            if not present:
                continue                   # a fresh install: the stores create the file
            _migrate_target(home, target, present, report)
        if not erase_unfinished:          # else the archive waits, untouched, for that erase
            prune_archive(home, report)
    return report


@contextlib.contextmanager
def _folder_lock(home: Path):
    fd = os.open(home / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _open_target(target: Path) -> sqlite3.Connection:
    paths.private_sqlite_file(target)
    conn = sqlite3.connect(target.resolve().as_uri(), uri=True, timeout=30, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=30000")
    mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    if str(mode).lower() != "delete":
        log.warning("storage consolidation: %s stays in %s journal mode", target.name, mode)
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA fullfsync=ON")
    conn.execute("PRAGMA checkpoint_fullfsync=ON")
    conn.execute("PRAGMA secure_delete=ON")
    conn.execute(f"CREATE TABLE IF NOT EXISTS {RECORD_TABLE} ("
                 "source TEXT PRIMARY KEY, legacy_path TEXT NOT NULL, counts TEXT NOT NULL, "
                 "identity TEXT NOT NULL, copied_at REAL NOT NULL)")
    return conn


def _migrate_target(home: Path, target: Path, present: list[str], report: Report) -> None:
    guards: dict[str, sqlite3.Connection] = {}
    try:
        _copy_and_retire(home, target, present, report, guards)
    finally:
        for guard in guards.values():
            _release(guard)


def _copy_and_retire(home: Path, target: Path, present: list[str], report: Report,
                     guards: dict[str, sqlite3.Connection]) -> None:
    conn = _open_target(target)
    try:
        recorded = {row[0]: row[1] for row in
                    conn.execute(f"SELECT source, identity FROM {RECORD_TABLE}")}
        for source in present:
            legacy = paths.legacy_db(source, home)
            try:
                if source in recorded:
                    guards[source] = _hold(legacy)     # copied before; only retiring is left
                    continue
                guard, identity = _claim(legacy)
                guards[source] = guard
                counts = _copy(conn, source, legacy, identity)
            except Exception as exc:      # noqa: BLE001 — this file stays in use; try again later
                report.kept[source] = type(exc).__name__
                log.warning("storage consolidation: %s stays in %s (%s)", source,
                            paths.LEGACY_DBS[source][0], type(exc).__name__)
                _release(guards.pop(source, None))
                continue
            recorded[source] = json.dumps(identity)
            report.copied[source] = counts
            log.info("storage consolidation: %s copied into %s (%d tables, %d rows)", source,
                     target.name, len(counts), sum(counts.values()))
        _crash_point("before_checkpoint")
        _fsync_file(target)
        _fsync_dir(target.parent)
    finally:
        conn.close()
    for source in present:
        if source not in recorded or source not in guards:
            continue
        try:
            identity = json.loads(recorded[source] or "{}")
        except ValueError:
            identity = {}
        if _retire(home, source, identity):
            report.retired.append(source)
        else:
            report.kept.setdefault(source, "changed-after-copy")


def _hold(legacy: Path) -> sqlite3.Connection:
    """A connection holding a shared lock on `legacy` (rollback journal: no other
    connection can commit a write while it is held)."""
    guard = sqlite3.connect(f"{legacy.resolve().as_uri()}?mode=rw", uri=True, timeout=5,
                            isolation_level=None)
    try:
        guard.execute("BEGIN")
        guard.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except BaseException:
        guard.close()
        raise
    return guard


def _release(guard: sqlite3.Connection | None) -> None:
    if guard is None:
        return
    try:
        guard.execute("ROLLBACK")
    except sqlite3.Error:
        pass
    guard.close()


def _identity(path: Path) -> dict:
    info = os.lstat(path)
    return {"dev": info.st_dev, "ino": info.st_ino, "size": info.st_size,
            "mtime_ns": info.st_mtime_ns}


class LegacyBusy(Exception):
    """Another connection (an older Harbor still running) has the legacy file open."""


def _claim(legacy: Path) -> tuple[sqlite3.Connection, dict]:
    """Make `legacy` a checked rollback-journal file and hold it (see _hold).

    A WAL file is checkpointed and switched to the rollback journal; SQLite does that only
    when no other connection has the file open, so a file another process still uses
    raises LegacyBusy and is left to a later start. Returns the held connection and the
    file's identity, taken while it is held."""
    conn = sqlite3.connect(f"{legacy.resolve().as_uri()}?mode=rw", uri=True, timeout=5,
                           isolation_level=None)
    try:
        mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        if mode == "wal":
            busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if not busy or busy[0] != 0:
                raise LegacyBusy("checkpoint")
            try:
                mode = str(conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]).lower()
            except sqlite3.OperationalError as exc:
                raise LegacyBusy(str(exc)) from None
            if mode != "delete":
                raise LegacyBusy(mode)
        result = conn.execute("PRAGMA quick_check").fetchone()
        if not result or result[0] != "ok":
            raise sqlite3.DatabaseError("quick_check failed")
        conn.execute("BEGIN")
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except BaseException:
        conn.close()
        raise
    return conn, _identity(legacy)


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _copy(conn: sqlite3.Connection, source: str, legacy: Path, identity: dict) -> dict[str, int]:
    """Copy every object of `legacy` into the connection's main file in one transaction."""
    conn.execute("ATTACH DATABASE ? AS legacy", (f"{legacy.resolve().as_uri()}?mode=ro",))
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            counts = _copy_objects(conn)
            _crash_point("before_record", source)
            conn.execute(f"INSERT INTO {RECORD_TABLE}(source, legacy_path, counts, identity, copied_at) "
                         "VALUES (?,?,?,?,?)",
                         (source, paths.LEGACY_DBS[source][0], json.dumps(counts),
                          json.dumps(identity), time.time()))
            _crash_point("before_commit", source)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        _crash_point("after_commit", source)
        return counts
    finally:
        conn.execute("DETACH DATABASE legacy")


def _shadow_names(conn: sqlite3.Connection, virtual: list[str], tables: list[str]) -> set[str]:
    try:
        rows = conn.execute("PRAGMA legacy.table_list").fetchall()
        return {row[1] for row in rows if row[0] == "legacy" and row[2] == "shadow"}
    except sqlite3.Error:
        shadows = set()
        for vt in virtual:
            shadows.update(t for t in tables if any(t == vt + s for s in _SHADOW_SUFFIXES))
        return shadows


def _copy_objects(conn: sqlite3.Connection) -> dict[str, int]:
    objects = conn.execute(
        "SELECT type, name, tbl_name, sql FROM legacy.sqlite_master ORDER BY rowid").fetchall()
    existing = {row[0] for row in conn.execute("SELECT name FROM main.sqlite_master")}
    tables = [name for kind, name, _t, _s in objects if kind == "table"]
    virtual = [name for kind, name, _t, sql in objects
               if kind == "table" and sql and sql.lstrip().upper().startswith("CREATE VIRTUAL")]
    shadows = _shadow_names(conn, virtual, tables)
    internal = {name for name in tables if name.startswith("sqlite_")}
    for kind, name, _tbl, sql in objects:
        if name.startswith("sqlite_") or name == RECORD_TABLE:
            continue
        if name in existing:
            raise SourceConflict(f"{kind} {name}")
    # Tables first (a virtual table makes its own shadow tables), rows next, then the
    # indexes, views and triggers, so no trigger fires on the copied rows.
    for kind, name, _tbl, sql in objects:
        if kind == "table" and name not in internal and name not in shadows and sql:
            conn.execute(sql)
    counts: dict[str, int] = {}
    for kind, name, _tbl, sql in objects:
        if kind != "table" or name in internal or name in virtual:
            continue
        counts[name] = _copy_rows(conn, name, sql or "")
    if "sqlite_sequence" in internal:
        for name, seq in conn.execute("SELECT name, seq FROM legacy.sqlite_sequence").fetchall():
            updated = conn.execute("UPDATE main.sqlite_sequence SET seq=max(seq, ?) WHERE name=?",
                                   (seq, name)).rowcount
            if not updated:
                conn.execute("INSERT INTO main.sqlite_sequence(name, seq) VALUES (?,?)", (name, seq))
    for kind, name, _tbl, sql in objects:
        if kind in ("index", "view", "trigger") and sql and not name.startswith("sqlite_"):
            conn.execute(sql)
    for name, expected in counts.items():
        found = conn.execute(f"SELECT COUNT(*) FROM main.{_q(name)}").fetchone()[0]
        if found != expected:
            raise CountMismatch(f"{name}: {found} != {expected}")
    return counts


def _copy_rows(conn: sqlite3.Connection, name: str, sql: str) -> int:
    columns = [row[1] for row in conn.execute(f"PRAGMA legacy.table_xinfo({_q(name)})")
               if row[6] == 0]                     # hidden 2/3: generated columns
    cols = ", ".join(_q(c) for c in columns)
    rowid = not _WITHOUT_ROWID.search(sql or "")
    lowered = {c.lower() for c in columns}
    if rowid and lowered & {"rowid", "_rowid_", "oid"} == {"rowid", "_rowid_", "oid"}:
        rowid = False                              # every rowid alias is a real column
    alias = next((a for a in ("rowid", "_rowid_", "oid") if a not in lowered), "rowid")
    conn.execute(f"DELETE FROM main.{_q(name)}")   # a shadow table's rows its CREATE wrote
    if rowid:
        conn.execute(f"INSERT INTO main.{_q(name)}({alias}, {cols}) "
                     f"SELECT {alias}, {cols} FROM legacy.{_q(name)}")
    else:
        conn.execute(f"INSERT INTO main.{_q(name)}({cols}) SELECT {cols} FROM legacy.{_q(name)}")
    return conn.execute(f"SELECT COUNT(*) FROM legacy.{_q(name)}").fetchone()[0]


# --- durability ----------------------------------------------------------------------

def _full_sync(fd: int) -> None:
    """fsync, and on macOS F_FULLFSYNC: fsync alone leaves the data in the drive's cache."""
    if hasattr(fcntl, "F_FULLFSYNC"):
        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError:
            pass                          # a filesystem without it: plain fsync below
    os.fsync(fd)


def _fsync_file(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        _full_sync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        _full_sync(fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EBADF):
            raise
    finally:
        os.close(fd)


# --- retiring and pruning ------------------------------------------------------------

def _archive_root(home: Path) -> Path:
    return home / paths.MIGRATED_LEGACY_DIR_NAME


def _retire(home: Path, source: str, identity: dict) -> bool:
    """Move a recorded legacy file and its sidecars into this run's archive folder.

    True when nothing of it is left in place. A legacy file that is not the one that was
    copied (different inode, size or modification time) is left alone and False returned."""
    relative = paths.LEGACY_DBS[source][0]
    legacy = home / relative
    main_there = _is_regular(legacy)
    changed = main_there and identity and _identity(legacy) != identity
    folder = f"{CHANGED_PREFIX}{_run_id}" if changed else _run_id
    destination = _archive_root(home) / folder / relative
    moved_any = False
    for suffix in (*_SIDECARS, ""):              # the main file last
        item = legacy.with_name(legacy.name + suffix)
        if not _is_regular(item):
            continue
        paths.private_mkdirs(destination.parent)
        os.replace(item, destination.with_name(destination.name + suffix))
        moved_any = True
        _crash_point("after_move" + (suffix or "_main"), source)
    if moved_any:
        _fsync_dir(destination.parent)
        _fsync_dir(legacy.parent)
    if changed:
        log.warning("storage consolidation: %s changed after it was copied; kept in %s/%s",
                    relative, paths.MIGRATED_LEGACY_DIR_NAME, folder)
        return False
    if moved_any:
        log.info("storage consolidation: %s retired into %s", relative,
                 paths.MIGRATED_LEGACY_DIR_NAME)
    return True


def prune_archive(home: str | os.PathLike[str], report: Report | None = None) -> list[str]:
    """Remove archive folders an earlier run left, once nothing in them is still needed.

    The archive only guards the step between the copy and the first start that uses the
    new files; it holds the owner's old rows (and words a later forget removed from the
    new file), so it is not kept past that. A run's folder goes only when every
    consolidated file passes quick_check and, for each legacy file in it, the target still
    holds that file's record (committed with its rows, so its presence proves the rows
    survived) and the archived file is the one that was copied. A record that is gone (a
    power cut lost the copy) puts the file back where it was, for the next start to move
    again; an archived file written to after the move is kept."""
    home = Path(home)
    root = _archive_root(home)
    try:
        if not stat.S_ISDIR(os.lstat(root).st_mode):
            return []
    except OSError:
        return []
    pruned = _erase_old_changed(root)
    stale = [entry for entry in os.scandir(root)
             if entry.name != _run_id and not entry.name.startswith(CHANGED_PREFIX)]
    if not stale:
        if report is not None:
            report.pruned.extend(pruned)
        return pruned
    records: dict[str, dict[str, dict]] = {}
    for name in paths.CONSOLIDATED_DB_NAMES:
        target = home / name
        if not _is_regular(target):
            records[name] = {}
            continue
        try:
            conn = sqlite3.connect(f"{target.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
            try:
                result = conn.execute("PRAGMA quick_check").fetchone()
            finally:
                conn.close()
            records[name] = _recorded_sources(target)
        except sqlite3.Error:
            result = None
        if not result or result[0] != "ok":
            log.warning("storage consolidation: %s did not pass quick_check; archive kept", name)
            return pruned
    for entry in stale:
        if not entry.is_dir(follow_symlinks=False):
            continue
        run = Path(entry.path)
        keep = False
        for source, (relative, target_name) in paths.LEGACY_DBS.items():
            archived = run / relative
            if not _is_regular(archived):
                continue
            identity = records.get(target_name, {}).get(source)
            if identity is None:
                keep = True
                if not os.path.lexists(home / relative):
                    _restore_unless_pending(run, home, relative, source)
                continue
            if identity and _identity(archived) != identity:
                keep = True
                log.warning("storage consolidation: archived %s changed after the move; kept",
                            relative)
        if keep:
            continue
        if _scrub_tree(run):
            pruned.append(entry.name)
    if report is not None:
        report.pruned.extend(pruned)
    return pruned


def _run_started(name: str) -> float | None:
    """When the run named `name` (a _run_id, maybe with CHANGED_PREFIX) started, or None."""
    stamp = name.removeprefix(CHANGED_PREFIX).split("-", 1)[0]
    try:
        return float(calendar.timegm(time.strptime(stamp, "%Y%m%dT%H%M%S")))   # _run_id is UTC
    except (ValueError, OverflowError):
        return None


def _erase_old_changed(root: Path) -> list[str]:
    """Securely erase changed-<run> folders older than CHANGED_KEEP_SECONDS (by the run's
    own time; a name that carries no time counts from the folder's modification time).

    They hold rows an older Harbor wrote after the copy, kept so nothing vanished at once;
    they must not keep mail-derived or forgotten words for ever."""
    erased = []
    now = time.time()
    for entry in os.scandir(root):
        if not entry.name.startswith(CHANGED_PREFIX) or not entry.is_dir(follow_symlinks=False):
            continue
        started = _run_started(entry.name)
        if started is None:
            try:
                started = entry.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue
        if now - started >= CHANGED_KEEP_SECONDS and _scrub_tree(Path(entry.path)):
            erased.append(entry.name)
    return erased


def _overwrite(path: Path) -> None:
    """Write zeros over a regular file's bytes and sync them, never following a link.

    A file with another hard link is left as it is (its unlink below removes only this
    name): its bytes belong to that other name too, which may be anything.
    Best effort against reading the old bytes back from the disk: an SSD or a file-system
    snapshot can still hold an earlier copy, which only FileVault's encryption covers."""
    fd = os.open(path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            return
        block = b"\0" * (1 << 20)
        left = info.st_size
        while left > 0:
            left -= os.write(fd, block[:min(left, len(block))])
        _full_sync(fd)
    finally:
        os.close(fd)


def _scrub_tree(folder: Path) -> bool:
    """Overwrite every regular file under `folder`, then remove the folder. Links are
    removed, never followed. True when the folder is gone."""
    try:
        for dirpath, _dirs, files in os.walk(folder, followlinks=False):
            for name in files:
                item = Path(dirpath) / name
                with contextlib.suppress(OSError):
                    if stat.S_ISREG(os.lstat(item).st_mode):
                        _overwrite(item)
        shutil.rmtree(folder)
        _fsync_dir(folder.parent)
        return True
    except OSError as exc:
        log.warning("storage consolidation: could not erase an old archive (%s)",
                    type(exc).__name__)
        return False


ALL_SOURCES = frozenset(paths.LEGACY_DBS)
# An erase that could not finish leaves this file (owner-only, beside the stores that hold
# the same data): which stores may be wiped whole and the targeted erases (fact ids, an
# account address) still to apply. The next start of the app-launched backend finishes it
# before any restore or copy.
ERASE_PENDING_NAME = ".migrated-legacy-erase-pending"
ERASE_PENDING_TMP = ERASE_PENDING_NAME + ".tmp"
ERASE_PENDING_LOCK = ERASE_PENDING_NAME + ".lock"
ERASE_LOCK_WAIT_S = 30.0
# The lock files an erase or a move takes in the Harbor home: bookkeeping, never data.
BOOKKEEPING_NAMES = frozenset({LOCK_NAME, ERASE_PENDING_LOCK})


@dataclasses.dataclass
class EraseResult:
    ok: bool                                   # nothing in the archive still holds erased rows
    erased: list[str] = dataclasses.field(default_factory=list)       # archive folders
    removed: list[str] = dataclasses.field(default_factory=list)      # unrecorded files, wiped
    cleaned: list[str] = dataclasses.field(default_factory=list)      # unrecorded, erase applied
    restored: list[str] = dataclasses.field(default_factory=list)     # unrecorded, put back
    reason: str = ""                           # why not ok (no contents)

    def summary(self) -> str:
        return "erased" if self.ok else f"failed: {self.reason or 'unknown'}; retried at next start"


@contextlib.contextmanager
def _folder_lock_within(home: Path, seconds: float):
    """_folder_lock, but give up (TimeoutError) after `seconds` instead of waiting for ever."""
    fd = os.open(home / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        deadline = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("storage move in progress") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# --- targeted erases: one Forget or one account, applied to an older copy -------------
# A spec is plain data, so an erase that cannot finish now can be recorded and finished by
# the next start: {"kind": "facts", "ids": [..]}, {"kind": "account", "account": ".."},
# {"kind": "mail_facts"}.

def forget_facts_erase(fact_ids) -> dict:
    return {"kind": "facts", "ids": sorted({int(i) for i in fact_ids})}


def account_erase(account: str) -> dict:
    return {"kind": "account", "account": str(account).strip().lower()}


def mail_facts_erase() -> dict:
    return {"kind": "mail_facts"}


# Forget-all of mail: mail memory and attachment text hold only mail and go whole.
MAIL_ONLY_SOURCES = frozenset({"mail_memory", "attachment_text"})


def _valid_spec(spec) -> bool:
    if not isinstance(spec, dict):
        return False
    kind = spec.get("kind")
    if kind == "facts":
        return isinstance(spec.get("ids"), list) and all(isinstance(i, int) for i in spec["ids"])
    if kind == "account":
        return isinstance(spec.get("account"), str) and bool(spec["account"])
    return kind == "mail_facts"


def _spec_sources(spec: dict) -> frozenset[str]:
    return {"facts": frozenset({"facts"}),
            "account": frozenset({"mail_memory", "facts", "attachment_text", "assistant"}),
            "mail_facts": frozenset({"facts"})}[spec["kind"]]


def _closing(store) -> None:
    db = getattr(store, "_db", None)
    if db is not None:
        with contextlib.suppress(sqlite3.Error):
            db.close()


def _vacuum(path: Path) -> None:
    """Rewrite a cleaned older copy so no freed page keeps an erased row's bytes (not every
    store sets secure_delete), then sync it."""
    conn = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_S, isolation_level=None)
    try:
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("VACUUM")
    finally:
        conn.close()
    _fsync_file(path)


def _attachment_erase(path: Path, body) -> None:
    from service import attachment_store
    conn = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_S, isolation_level=None)
    try:
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            body(conn)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        if attachment_store.FTS5:
            with contextlib.suppress(sqlite3.Error):
                attachment_store._ensure_fts(conn)
    finally:
        conn.close()


def _apply(spec: dict, source: str, path: Path) -> None:
    """Apply one targeted erase to `source`'s older copy at `path`, through the store's own
    code, as the live erase does it. Raises on any failure."""
    from service.mail_memory import profile_facts
    kind = spec["kind"]
    if source == "facts":
        from service.memory.facts import FactStore
        store = FactStore(path)
        try:
            if kind == "facts":
                for fid in spec["ids"]:
                    store.delete(fid)             # the family, secure-delete, suppression
            elif kind == "account":
                store.forget_source(profile_facts.SOURCE_TYPE,
                                    prefix=profile_facts.source_id(spec["account"], ""))
            else:
                store.forget_source(profile_facts.SOURCE_TYPE,
                                    forget_reviewed=profile_facts.learned_from_mail)
        finally:
            _closing(store)
    elif source == "mail_memory" and kind == "account":
        from service.mail_memory.store import Store
        store = Store(path)
        try:
            store.clear_candidates(account=spec["account"])
            store.erase_account(spec["account"])
        finally:
            _closing(store)
    elif source == "attachment_text" and kind == "account":
        from service import attachment_store
        _attachment_erase(path, attachment_store._account_body(attachment_store._account(spec["account"])))
    elif source == "assistant" and kind == "account":
        # As gmail_source.erase_account_data: the account's Google Calendar rows (commitments,
        # schedule versions, events about them) and the notices held for it.
        from service import google_calendar_source as calendar
        from service.assistant.store import AssistantStore
        account = spec["account"]
        store = AssistantStore(path)
        try:
            calendar._erase_rows(store, calendar._prefix(account),
                                 lambda db: calendar._account_row_ids(db, account))
            store.erase_held_for_account(account)
        finally:
            _closing(store)
    else:
        return
    _vacuum(path)                                  # deleted rows' bytes leave the file too


_marker_local = threading.local()
_marker_thread_lock = threading.RLock()


@contextlib.contextmanager
def _marker_lock(home: Path):
    """The pending marker's own short lock (never held while waiting for the folder lock):
    every read-modify-write of the marker, and every restore of an older copy, holds it, so
    an erase recorded by another thread or process is never lost or overtaken by a restore.
    Re-entrant within a thread."""
    with _marker_thread_lock:
        depth = getattr(_marker_local, "depth", 0)
        if depth:
            _marker_local.depth = depth + 1
            try:
                yield
            finally:
                _marker_local.depth = depth
            return
        fd = os.open(home / ERASE_PENDING_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            _marker_local.depth = 1
            try:
                yield
            finally:
                _marker_local.depth = 0
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


_UNKNOWN = {"kind": "unknown"}


def _read_pending(home: Path) -> tuple[frozenset[str], list[dict]] | None:
    """(stores to wipe whole, targeted erases) of the pending erases; None when none is.

    A marker (or an entry) that cannot be read becomes the "unknown" entry, logged as an
    error: the narrowest safe reading. Nothing is wiped on a guess, and no unrecorded older
    copy is put back while it stands (it may hold erased rows); the owner is told
    (_held_back) and a reset clears it."""
    try:
        with open(home / ERASE_PENDING_NAME, encoding="utf-8") as fh:
            doc = json.load(fh)
        if not isinstance(doc, dict):
            raise ValueError("not an object")
        wipe = frozenset(n for n in doc.get("wipe", []) if n in ALL_SOURCES)
        targeted = []
        for t in doc.get("targeted", []):
            spec = t if _valid_spec(t) else _UNKNOWN
            if spec not in targeted:
                targeted.append(spec)
        if _UNKNOWN in targeted:
            log.error("storage consolidation: a pending archive erase could not be read; "
                      "the older copies stay in the archive untouched until a reset")
        return wipe, targeted
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        log.error("storage consolidation: the pending archive erase could not be read (%s); "
                  "the older copies stay in the archive untouched until a reset", type(exc).__name__)
        return frozenset(), [_UNKNOWN]


def _write_pending(home: Path, wipe: frozenset[str], targeted: list[dict]) -> None:
    """With the marker lock held: write the marker (or remove it when empty)."""
    if not wipe and not targeted:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(home / ERASE_PENDING_NAME)
            _fsync_dir(home)
        return
    temp = home / ERASE_PENDING_TMP
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, json.dumps({"wipe": sorted(wipe), "targeted": targeted}).encode())
        _full_sync(fd)
    finally:
        os.close(fd)
    os.replace(temp, home / ERASE_PENDING_NAME)
    _fsync_dir(home)


def _add_pending(home: Path, wipe: frozenset[str], targeted: list[dict]) -> None:
    with _marker_lock(home):
        earlier = _read_pending(home) or (frozenset(), [])
        merged = list(earlier[1]) + [t for t in targeted if t not in earlier[1]]
        _write_pending(home, frozenset(wipe) | earlier[0], merged)


def _remove_pending(home: Path, wipe: frozenset[str], targeted: list[dict]) -> None:
    """Remove only the entries this run finished; an entry another erase added meanwhile,
    and the "unknown" entry, stay."""
    with _marker_lock(home):
        current = _read_pending(home)
        if current is None:
            return
        left = [t for t in current[1] if t == _UNKNOWN or t not in targeted]
        _write_pending(home, current[0] - frozenset(wipe), left)


def _covers(spec: dict, source: str) -> bool:
    return spec == _UNKNOWN or (_valid_spec(spec) and source in _spec_sources(spec))


def _restore_unless_pending(run: Path, home: Path, relative: str, source: str,
                            done: list[dict] = ()) -> bool:
    """Put an unrecorded older copy back in use, unless a pending erase (other than those
    in `done`, already applied to it) still covers its store: then it stays archived. The
    check and the restore happen under the marker lock, so an erase recorded at the same
    moment is never overtaken. True when it was put back."""
    with _marker_lock(home):
        pending = _read_pending(home)
        if pending is not None and (source in pending[0] or any(
                _covers(t, source) and t not in done for t in pending[1])):
            return False
        _restore(run, home, relative)
        return True


def _clear_stale_temp(home: Path) -> None:
    """A temp marker exists only while one is written under the marker lock: one found
    with that lock held was left by a crash, and goes."""
    if not os.path.lexists(home / ERASE_PENDING_TMP):
        return
    with _marker_lock(home):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(home / ERASE_PENDING_TMP)


def _live_unrecorded(home: Path, sources) -> list[str]:
    out = []
    for source in sources:
        relative, target_name = paths.LEGACY_DBS[source]
        if _is_regular(home / relative):
            try:
                recorded = _recorded_sources(home / target_name)
            except sqlite3.Error:
                recorded = {}
            if source not in recorded:
                out.append(source)
    return out


def erase_archives(home: str | os.PathLike[str] | None = None, *,
                   wipe: frozenset[str] | set[str] = ALL_SOURCES,
                   targeted: list[dict] | None = None) -> EraseResult:
    """Securely erase the archived legacy files under `home` (default: the Harbor home).

    For an erase the owner asked for (Forget, mail erase, account disconnect, reset): the
    archive may hold Gmail-derived rows and forgotten words the live files no longer have.
    Every archived copy whose move is recorded is a duplicate and is overwritten and removed,
    changed-<run> folders too. A copy whose move has no record (the copy did not survive)
    is the only copy of its store, so:

    - in `wipe` (stores the erase covers whole: a reset; mail memory and attachment text
      for a forget-all of mail) it is overwritten and removed with the rest;
    - when a `targeted` erase (forget_facts_erase, account_erase, mail_facts_erase) covers
      its store, that erase is applied to it IN the archive through the store's own code,
      and only then is it put back in use: other rows stay, erased ones never come back.
      If the erase fails it stays in the archive, untouched, and its folder is kept;
    - otherwise it is put back in use as it is (prune_archive does the same).

    Before anything is removed, every consolidated file must pass quick_check: a damaged
    one keeps the archive. Never raises; the result says whether the erase finished. One
    that did not is recorded in ERASE_PENDING_NAME (wipe set and targeted erases) and
    finished by the next start before any restore or copy."""
    home = Path(home) if home is not None else paths.moe_dir()
    wipe = frozenset(wipe)
    targeted = [t for t in (targeted or []) if _valid_spec(t)]
    # Nothing to erase only when no legacy file is left at home and nothing is archived.
    # Not "no unrecorded file": a first move may hold the folder with a file copied and
    # recorded but not yet archived (a retire is one rename, so the file is always in
    # one of the two places); that copy is reached once the move lets go.
    if not _is_dir(_archive_root(home)) and not any(
            os.path.lexists(home / relative) for relative, _ in paths.LEGACY_DBS.values()):
        return EraseResult(ok=True)
    try:
        # Recorded first, before waiting for the folder: a run holding it (a storage move)
        # then sees this erase before it restores anything (_restore_unless_pending).
        _add_pending(home, wipe, targeted)
    except OSError as exc:
        return EraseResult(ok=False, reason=f"could not record the erase ({type(exc).__name__})")
    try:
        with _folder_lock_within(home, ERASE_LOCK_WAIT_S):
            pending = _read_pending(home) or (frozenset(), [])
            all_wipe = wipe | pending[0]
            all_targeted = pending[1] + [t for t in targeted if t not in pending[1]]
            result = _erase_archives_locked(home, all_wipe, all_targeted)
            if result.ok:
                _remove_pending(home, all_wipe, all_targeted)
    except TimeoutError:
        return _erase_failed("storage move in progress")
    except Exception as exc:  # noqa: BLE001 — an erase reports, never stops on this
        return _erase_failed(type(exc).__name__)
    if not result.ok:
        return _erase_failed(result.reason, result)
    return result


def _erase_failed(reason: str, result: EraseResult | None = None) -> EraseResult:
    """The erase stays recorded in the marker (added before it began) for the next start."""
    log.warning("storage consolidation: archive erase not finished (%s); retried at next start",
                reason)
    result = result or EraseResult(ok=False)
    result.ok, result.reason = False, reason
    return result


def _quick_check_ok(path: Path) -> bool:
    if not _is_regular(path):
        return True
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return bool(row) and row[0] == "ok"


def _erase_archives_locked(home: Path, wipe: frozenset[str], targeted: list[dict]) -> EraseResult:
    """erase_archives with the folder lock held (also run by migrate for a pending erase)."""
    result = EraseResult(ok=True)
    root = _archive_root(home)
    for name in paths.CONSOLIDATED_DB_NAMES:
        if not _quick_check_ok(home / name):
            result.ok, result.reason = False, f"{name} did not pass quick_check; archive kept"
            return result
    unknown = any(not _valid_spec(t) for t in targeted)
    targeted = [t for t in targeted if _valid_spec(t)]
    records = {name: _recorded_sources(home / name) for name in paths.CONSOLIDATED_DB_NAMES}
    # A live legacy file that is still unrecorded (its move failed or was put back) is in
    # use: the targeted erase reaches it too, so no later move can carry erased rows in.
    for source in _live_unrecorded(home, {s for t in targeted for s in _spec_sources(t)}):
        for spec in [t for t in targeted if source in _spec_sources(t)]:
            try:
                _apply(spec, source, home / paths.LEGACY_DBS[source][0])
            except Exception as exc:  # noqa: BLE001 — reported, retried at the next start
                result.ok = False
                result.reason = (f"could not apply the erase to {paths.LEGACY_DBS[source][0]} "
                                 f"({type(exc).__name__})")
    if not _is_dir(root):
        return result
    for entry in list(os.scandir(root)):
        if not entry.is_dir(follow_symlinks=False):
            continue
        run = Path(entry.path)
        keep_folder = False
        if not entry.name.startswith(CHANGED_PREFIX):
            for source, (relative, target_name) in paths.LEGACY_DBS.items():
                archived = run / relative
                if not _is_regular(archived) or source in records.get(target_name, {}):
                    continue
                if source in wipe:
                    result.removed.append(relative)
                    log.warning("storage consolidation: erased the only copy of %s with the "
                                "erase it was part of", relative)
                    continue                       # overwritten with its folder below
                if os.path.lexists(home / relative):
                    continue                       # a live file is there: this one is older
                if unknown:
                    keep_folder = True             # an erase it cannot name: never put back
                    continue
                specs = [t for t in targeted if source in _spec_sources(t)]
                try:
                    for spec in specs:
                        _apply(spec, source, archived)   # in the archive, before any restore
                except Exception as exc:  # noqa: BLE001 — reported; the copy stays archived
                    keep_folder = True
                    result.ok = False
                    result.reason = (f"could not apply the erase to the older copy of {relative} "
                                     f"({type(exc).__name__}); kept in the archive")
                    continue
                if not _restore_unless_pending(run, home, relative, source, done=specs):
                    keep_folder = True             # another erase still has to reach it
                    continue
                (result.cleaned if specs else result.restored).append(relative)
        if keep_folder:
            if unknown:
                result.ok, result.reason = False, "a pending erase could not be read; archive kept"
            continue
        if _scrub_tree(run):
            result.erased.append(entry.name)
        else:
            result.ok, result.reason = False, "an archive folder could not be removed"
    with contextlib.suppress(OSError):
        if not os.listdir(root):
            os.rmdir(root)
            _fsync_dir(home)
    return result


def _is_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _restore(run: Path, home: Path, relative: str) -> None:
    """Put an archived legacy file (main file first) back where its store will find it."""
    legacy = home / relative
    paths.private_mkdirs(legacy.parent)
    for suffix in ("", *_SIDECARS):
        archived = run / (relative + suffix)
        if _is_regular(archived) and not os.path.lexists(legacy.with_name(legacy.name + suffix)):
            os.replace(archived, legacy.with_name(legacy.name + suffix))
    _fsync_dir(legacy.parent)
    log.warning("storage consolidation: the copy of %s was not in the new file; "
                "put the file back to move it again", relative)


def _reset_for_tests() -> None:
    """Forget which homes this process already migrated (tests only)."""
    with _lock:
        _ensured.clear()
        _enabled.clear()
        _held_back.clear()


def has_table(path: str | os.PathLike[str], table: str) -> bool:
    """Whether the SQLite file at `path` holds `table`, read-only. The file may be shared
    by several stores, so its existence alone no longer says a store is new there."""
    path = Path(path)
    try:
        if not path.exists() or path.stat().st_size == 0:
            return False
        # A plain path (not a ?mode=ro URI: the offline pilot, scripts/run_workflow20_model_pilot.py,
        # refuses every URI connection a turn makes), made read-only on the connection.
        conn = sqlite3.connect(str(path), timeout=5)
        conn.execute("PRAGMA query_only=ON")
    except (OSError, sqlite3.Error):
        return True                    # unreadable: not "made by this build"
    try:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                            (table,)).fetchone() is not None
    except sqlite3.Error:
        return True
    finally:
        conn.close()
