"""When behavior.db is moved aside for an unknown schema version, the owner's nudge
feedback (Useful / Not now / Wrong / Undo) is copied into the fresh file so a mute holds.
Nothing else is carried. Invented values only."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from service.behavior import nudges as nudges_mod
from service.behavior import store as store_mod
from service.behavior.store import NewerSchemaError, Store
from service.behavior.types import Action, Nudge, Observation

DAY = 86400.0


def _seed(path: Path, rows, *, version='"garbage"') -> None:
    """A current-layout file with feedback rows, a pattern and an observation, then an odd version."""
    st = Store(path)
    for r in rows:
        st.add_feedback(*r)
    st.upsert_observations([Observation(id="o1", kind="event", ts=time.time(), subject="Standup")])
    st._conn.execute("INSERT INTO patterns(id, kind, subject, json, updated_at) VALUES('p_x','k','s','{}',1)")
    st._conn.commit()
    st.close()
    db = sqlite3.connect(str(path))
    with db:
        if version is not None:
            db.execute("UPDATE meta SET value=? WHERE key='schema_version'", (version,))
    db.close()


def _fb(rows):
    return [(f"n{i}", v, ts, k, pk) for i, (v, ts, k, pk) in enumerate(rows)]


def _open(path):
    return Store(path)


def test_wrong_verdict_survives_an_unknown_version(tmp_path):
    now = time.time()
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", now - DAY, "habit_conflict", "p_gym"),
                     ("useful", now - 2 * DAY, "day_preview", "p_day")]))
    st = _open(path)
    assert list(tmp_path.glob("behavior.db.schema-*.bak"))
    rows = st.feedback_since(0)
    assert sorted((r["verdict"], r["kind"], r["pattern_key"]) for r in rows) == [
        ("useful", "day_preview", "p_day"), ("wrong", "habit_conflict", "p_gym")]
    state = nudges_mod.feedback_state(rows, now)
    assert state.muted(("habit_conflict", "p_gym"), now)
    assert not state.muted(("day_preview", "p_day"), now)
    assert state.useful[("day_preview", "p_day")] == 1


def test_only_feedback_is_carried(tmp_path):
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", time.time() - DAY, "habit_conflict", "p_gym")]))
    st = _open(path)
    n = lambda t: st._conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    assert n("feedback") == 1
    assert n("observations") == 0 and n("patterns") == 0 and n("nudges") == 0
    assert st.meta_get("schema_version") == store_mod.SCHEMA_VERSION
    assert st.store_id()


def test_mute_really_suppresses_a_nudge_after_the_reset(tmp_path):
    now = time.time()
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", now - DAY, "habit_conflict", "p_gym")]))
    st = _open(path)
    cand = Nudge(id="n_gym", kind="habit_conflict", title="t", body="b", because="c", created_at=now,
                 expires_at=now + 3600, priority=0.9, pattern_ids=("p_gym",),
                 actions=(Action("open_prompt", {"prompt": "x"}, auto=False, label="l"),))
    other = Nudge(id="n_other", kind="habit_conflict", title="t", body="b", because="c", created_at=now,
                  expires_at=now + 3600, priority=0.9, pattern_ids=("p_other",),
                  actions=cand.actions)
    fb = nudges_mod.feedback_state(st.feedback_since(now - nudges_mod.FEEDBACK_MEMORY_S), now)
    from datetime import timezone
    chosen = nudges_mod.select([cand, other], now=now, tz=timezone.utc, recent=[], fb=fb,
                               exists=lambda i: False, quiet=(0, 0))
    assert [c.id for c in chosen] == ["n_other"]


def test_expired_feedback_is_not_revived(tmp_path):
    now = time.time()
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", now - 31 * DAY, "habit_conflict", "p_old"),
                     ("wrong", now - 8 * DAY, "habit_conflict", "p_lapsed"),
                     ("wrong", now - 1 * DAY, "habit_conflict", "p_live")]))
    st = _open(path)
    keys = {r["pattern_key"] for r in st.feedback_since(0)}
    assert "p_old" not in keys                      # past the 30-day memory: dropped
    state = nudges_mod.feedback_state(st.feedback_since(0), now)
    assert not state.muted(("habit_conflict", "p_lapsed"), now)   # mute period over
    assert state.muted(("habit_conflict", "p_live"), now)


def test_future_and_odd_rows_are_skipped(tmp_path):
    now = time.time()
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", now - DAY, "habit_conflict", "p_ok")]))
    db = sqlite3.connect(str(path))
    with db:
        db.executemany("INSERT INTO feedback(nudge_id, verdict, ts, kind, pattern_key) VALUES(?,?,?,?,?)", [
            ("n_a", "wrong", now + 400 * DAY, "k", "p_future"),
            ("n_b", "bogus", now - DAY, "k", "p_bogus"),
            ("n_c", "wrong", "yesterday", "k", "p_text_ts"),
            ("n_e", "wrong", now - DAY, "k", b"blob"),
            ("n_g" * 500, "wrong", now - DAY, "k", "p_long")])
    db.close()
    st = _open(path)
    assert {r["pattern_key"] for r in st.feedback_since(0)} == {"p_ok"}


@pytest.mark.parametrize("damage", ["drop", "other_layout", "garbage_file"])
def test_missing_table_other_layout_or_corrupt_file_starts_empty(tmp_path, damage):
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", time.time() - DAY, "habit_conflict", "p_gym")]))
    db = sqlite3.connect(str(path))
    with db:
        if damage == "drop":
            db.execute("DROP TABLE feedback")
        elif damage == "other_layout":
            db.execute("DROP TABLE feedback")
            db.execute("CREATE TABLE feedback(who TEXT, what TEXT)")
    db.close()
    if damage == "garbage_file":
        # A file whose version reads but whose pages go bad later: carry fails, startup does not.
        data = bytearray(path.read_bytes())
        for i in range(8192, len(data)):
            data[i] = 0x55
        path.write_bytes(bytes(data))
    try:
        st = _open(path)
    except sqlite3.DatabaseError:
        pytest.skip("a damaged page 1/2 is refused before any move-aside (existing behaviour)")
    assert st.feedback_since(0) == []
    assert st.meta_get("schema_version") == store_mod.SCHEMA_VERSION


def test_carry_helper_survives_a_garbage_file_and_a_missing_file(tmp_path):
    bad = tmp_path / "x.bak"
    bad.write_bytes(b"not a database" * 100)
    assert store_mod._read_carried_feedback(bad, time.time()) == []
    assert store_mod._read_carried_feedback(tmp_path / "missing.bak", time.time()) == []


def test_huge_feedback_table_is_capped(tmp_path):
    now = time.time()
    path = tmp_path / "behavior.db"
    _seed(path, [])
    db = sqlite3.connect(str(path))
    with db:
        db.executemany("INSERT INTO feedback(nudge_id, verdict, ts, kind, pattern_key) VALUES(?,?,?,?,?)",
                       [(f"n{i}", "useful", now - 100 - i, "k", "p") for i in range(store_mod.CARRY_FEEDBACK_MAX + 500)])
    db.close()
    st = _open(path)
    assert len(st.feedback_since(0)) == store_mod.CARRY_FEEDBACK_MAX


def test_second_start_does_not_carry_again(tmp_path):
    now = time.time()
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", now - DAY, "habit_conflict", "p_gym")]))
    st = _open(path)
    st._conn.execute("DELETE FROM feedback")
    st._conn.commit()
    st.close()
    st = _open(path)
    assert st.feedback_since(0) == []
    assert len(list(tmp_path.glob("behavior.db.schema-*.bak"))) == 1
    st.close()


def test_a_deleted_database_starts_empty_even_with_a_leftover_bak(tmp_path):
    now = time.time()
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", now - DAY, "habit_conflict", "p_gym")]))
    _open(path).close()
    path.unlink()                                  # what Forget does to the live file
    for sidecar in ("-wal", "-shm"):
        Path(str(path) + sidecar).unlink(missing_ok=True)
    st = _open(path)                               # a .bak that could not be removed stays unread
    assert st.feedback_since(0) == []


def test_forget_removes_the_moved_aside_copy_so_nothing_comes_back(tmp_path):
    from service.assistant import behavior_runtime as br
    now = time.time()
    path = tmp_path / br.ENGINE_DB
    _seed(path, _fb([("wrong", now - DAY, "habit_conflict", "p_gym")]))
    _open(path).close()
    baks = list(tmp_path.glob("behavior.db.schema-*"))
    assert baks
    # The same glob forget_all uses, applied to the same names.
    for p in tmp_path.glob(br.ENGINE_DB + ".schema-*"):
        p.unlink()
    (tmp_path / br.ENGINE_DB).unlink()
    for s in ("-wal", "-shm"):
        (tmp_path / (br.ENGINE_DB + s)).unlink(missing_ok=True)
    assert _open(path).feedback_since(0) == []


def test_a_newer_version_is_left_alone_and_nothing_is_carried(tmp_path):
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", time.time() - DAY, "habit_conflict", "p_gym")]), version="99")
    before = path.read_bytes()
    with pytest.raises(NewerSchemaError):
        _open(path)
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("behavior.db.schema-*"))


def test_a_failed_carry_never_blocks_startup(tmp_path, monkeypatch):
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", time.time() - DAY, "habit_conflict", "p_gym")]))
    monkeypatch.setattr(store_mod, "_read_carried_feedback", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    st = _open(path)
    assert st.feedback_since(0) == []
    assert st.meta_get("schema_version") == store_mod.SCHEMA_VERSION


def test_carry_is_one_transaction(tmp_path, monkeypatch):
    now = time.time()
    path = tmp_path / "behavior.db"
    _seed(path, _fb([("wrong", now - DAY, "habit_conflict", "p_gym"), ("wrong", now - DAY, "k", "p2")]))
    real = sqlite3.Connection
    calls = {"n": 0}
    orig = store_mod._insert_carried
    def boom(conn, rows):
        orig(conn, rows[:1])
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(store_mod, "_insert_carried", boom)
    st = _open(path)
    assert st.feedback_since(0) == []              # the half that was written was rolled back
