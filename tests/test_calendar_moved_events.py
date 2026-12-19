"""A Calendar event that moved keeps its row, its id and what hangs on that id. Scratch
stores and invented events only."""
from __future__ import annotations

import os
import tempfile
import time

import pytest

_scratch = tempfile.TemporaryDirectory(prefix="harbor-moved-events-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)

from service import google_calendar_source as C
from service.assistant.reminders import due_reminders
from service.assistant.store import AssistantStore

HOUR, DAY, WEEK = 3600.0, 86400.0, 7 * 86400.0
NOW = float(int(time.time() // 60) * 60)


def event(sid, title, when, context="Work", **extra):
    return {"source_id": sid, "kind": "meeting", "title": title, "when_ts": when, "end_ts": when + HOUR,
            "context": context, "account": "Example", "invitee_count": 2, "calendar_writable": True, **extra}


class World:
    """One store and the reads posted to it, each with the Mac app's sliding window."""

    def __init__(self, path, monkeypatch):
        self.store = AssistantStore(path / "assistant.db")
        self.clock = NOW
        monkeypatch.setattr(time, "time", lambda: self.clock)
        self.sync()             # a new install's first read counts past stages as sent

    def sync(self, *items, source="calendar", later=60.0, window=True, **diagnostics):
        self.clock += later
        seen = {"authorized": True, "snapshot_started_at": self.clock, **diagnostics}
        if window and source == "calendar":
            seen.update(coverage_start=self.clock - 365 * DAY, coverage_end=self.clock + 30 * DAY)
        self.store.sync_source(source, list(items), diagnostics=seen)

    def rows(self):
        with self.store.transaction(write=False) as db:
            return [dict(r) for r in db.execute("SELECT * FROM commitments ORDER BY when_ts, title")]

    def ids(self):
        return {(r["source_id"], r["when_ts"]): r["id"] for r in self.rows()}

    def count(self, table, cid):
        with self.store.transaction(write=False) as db:
            return db.execute(f"SELECT COUNT(*) FROM {table} WHERE commitment_id=?", (cid,)).fetchone()[0]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


SOON = NOW + 5 * HOUR


@pytest.mark.parametrize("title", ["Design review", "Design review, part two"])
@pytest.mark.parametrize("shift", [2 * HOUR, -2 * HOUR, 3 * DAY])
def test_a_moved_event_keeps_its_id_and_its_side_rows(world, title, shift):
    world.sync(event("ek-1", "Design review", SOON), event("ek-2", "Lunch", SOON + HOUR))
    before = world.ids()
    created = world.rows()[0]["created_at"]
    world.sync(event("ek-1", title, SOON + shift), event("ek-2", "Lunch", SOON + HOUR))
    assert world.ids() == {("ek-1", SOON + shift): before["ek-1", SOON],
                           ("ek-2", SOON + HOUR): before["ek-2", SOON + HOUR]}
    row = world.store.get(before["ek-1", SOON])
    assert row["title"] == title and row["status"] == "active" and row["created_at"] == created
    for table in ("calendar_event_ends", "calendar_event_invitees", "calendar_event_writable"):
        assert world.count(table, row["id"]) == 1


def test_repeated_reads_change_nothing_more(world):
    world.sync(event("ek-1", "Design review", SOON))
    world.sync(event("ek-1", "Design review", SOON + HOUR))
    ids, generation = world.ids(), world.store.reminder_generation(world.rows()[0]["id"])
    world.store.mark_notified(world.rows()[0]["id"], "T-30m")
    for _ in range(3):
        world.sync(event("ek-1", "Design review", SOON + HOUR))
    assert world.ids() == ids
    assert world.store.reminder_generation(world.rows()[0]["id"]) == generation
    assert world.store.already_notified(world.rows()[0]["id"], "T-30m")


def test_an_alert_sent_for_the_old_time_does_not_silence_the_new_one(world):
    start = NOW + 25 * 60
    world.sync(event("ek-1", "Design review", start))
    [first] = due_reminders(world.store, world.clock)
    world.store.acknowledge_event(first["event_id"], "reminder")
    assert due_reminders(world.store, world.clock) == []
    world.sync(event("ek-1", "Design review", start + 3 * HOUR))
    assert due_reminders(world.store, world.clock) == []                 # nothing is due yet
    world.sync(event("ek-1", "Design review", start))                    # and back again
    [again] = due_reminders(world.store, world.clock)
    assert again["commitment_id"] == first["commitment_id"] and again["when_ts"] == start


def test_an_alert_still_waiting_for_the_old_time_is_retired(world):
    start = NOW + 25 * 60
    world.sync(event("ek-1", "Design review", start))
    [waiting] = due_reminders(world.store, world.clock)
    world.sync(event("ek-1", "Design review", start + 3 * HOUR))
    with world.store.transaction(write=False) as db:
        state = db.execute("SELECT state FROM assistant_events WHERE id=?", (waiting["event_id"],)).fetchone()[0]
    assert state == "superseded"


def test_a_change_within_the_minute_does_not_alert_twice(world):
    start = NOW + 25 * 60
    world.sync(event("ek-1", "Design review", start))
    cid = world.rows()[0]["id"]
    world.store.mark_notified(cid, "T-30m")
    world.sync(event("ek-1", "Design review", start + 20))
    assert world.rows()[0]["id"] == cid and world.store.already_notified(cid, "T-30m")


def series(*weeks, moved=None):
    moved = moved or {}
    return [event("ek-series", "Weekly sync", SOON + w * WEEK + moved.get(w, 0)) for w in weeks]


def test_one_moved_occurrence_of_a_series_keeps_its_id_and_the_rest_are_untouched(world):
    world.sync(*series(-1, 0, 1, 2))
    before = world.ids()
    world.sync(*series(-1, 0, 1, 2, moved={1: DAY}))
    after = world.ids()
    assert after["ek-series", SOON + WEEK + DAY] == before["ek-series", SOON + WEEK]
    assert all(after["ek-series", SOON + w * WEEK] == before["ek-series", SOON + w * WEEK] for w in (-1, 0, 2))
    assert len(after) == 4


def test_several_moved_occurrences_are_not_guessed_at(world):
    world.sync(*series(0, 1, 2))
    before = world.ids()
    world.sync(*series(0, 1, 2, moved={1: HOUR, 2: HOUR}))
    after = world.ids()
    assert after["ek-series", SOON] == before["ek-series", SOON]
    assert not {after["ek-series", SOON + w * WEEK + HOUR] for w in (1, 2)} & set(before.values())
    assert len(after) == 3


def test_a_series_scrolling_through_the_window_is_not_a_move(world):
    first, last = NOW - 364 * DAY, NOW + 35 * DAY
    middle = event("ek-series", "Weekly sync", SOON)
    world.sync(event("ek-series", "Weekly sync", first), middle)
    before = world.ids()
    # A week off: the oldest left the window and a new one came into it.
    world.sync(middle, event("ek-series", "Weekly sync", last), later=WEEK)
    assert world.ids()["ek-series", last] not in before.values()


def test_a_removed_occurrence_is_not_paired_with_one_the_window_just_reached(world):
    last = NOW + 35 * DAY
    world.sync(*series(1, 2))
    before = world.ids()
    world.sync(*series(1), event("ek-series", "Weekly sync", last), later=WEEK)
    assert world.ids()["ek-series", last] not in before.values()
    assert len(world.ids()) == 2


def test_a_series_read_with_no_window_is_left_as_it_was(world):
    world.sync(*series(0, 1), window=False)
    before = world.ids()
    world.sync(*series(0, 1, moved={1: HOUR}), window=False)
    assert world.ids()["ek-series", SOON + WEEK + HOUR] not in before.values()


def test_two_events_that_swap_times_keep_their_own_ids(world):
    world.sync(event("ek-1", "Design review", SOON), event("ek-2", "Lunch", SOON + HOUR))
    before = world.ids()
    world.sync(event("ek-1", "Design review", SOON + HOUR), event("ek-2", "Lunch", SOON))
    assert world.ids() == {("ek-1", SOON + HOUR): before["ek-1", SOON], ("ek-2", SOON): before["ek-2", SOON + HOUR]}


def test_a_deletion_and_an_unrelated_new_event_share_nothing(world):
    world.sync(event("ek-1", "Design review", SOON))
    old = world.rows()[0]["id"]
    world.sync(event("ek-9", "Design review", SOON + HOUR))
    [row] = world.rows()
    assert row["source_id"] == "ek-9" and row["id"] != old


def test_a_partial_read_moves_only_what_it_read(world):
    world.sync(event("ek-1", "Design review", SOON), event("ek-2", "Dentist", SOON, context="Home"))
    before = world.ids()
    work_only = dict(partial=True, reported_calendars=[{"context": "Work", "account": "Example"}])
    world.sync(event("ek-1", "Design review", SOON + HOUR), **work_only)
    assert world.ids() == {("ek-1", SOON + HOUR): before["ek-1", SOON], ("ek-2", SOON): before["ek-2", SOON]}
    # A row on a calendar that was not read has not left.
    world.sync(event("ek-2", "Dentist", SOON + HOUR, context="Work"), **work_only)
    assert world.ids()["ek-2", SOON] == before["ek-2", SOON]
    assert world.ids()["ek-2", SOON + HOUR] != before["ek-2", SOON]


@pytest.mark.parametrize("finished", ["dismissed", "done"])
def test_a_finished_event_that_moves_is_shown_again(world, finished):
    """Dismissed or done is about the old time; a meeting put at a new one must not be hidden."""
    world.sync(event("ek-1", "Design review", SOON))
    old = world.rows()[0]["id"]
    if finished == "dismissed":
        world.store.set_status(old, finished)
        world.sync(event("ek-1", "Design review", SOON))
        assert world.rows()[0]["status"] == "dismissed"                  # not moved: stays dismissed
    world.store.set_status(old, finished)
    world.sync(event("ek-1", "Design review", SOON + HOUR))
    [row] = world.rows()
    assert row["status"] == "active" and row["id"] != old


def test_reminders_are_never_matched_by_a_new_due_time(world):
    """Ticking a repeating reminder off in Reminders.app reads exactly like a move."""
    pill = {"source_id": "rem-1", "kind": "reminder", "title": "Water the plants", "when_ts": SOON}
    world.sync(pill, source="reminders")
    old = world.rows()[0]["id"]
    world.sync({**pill, "when_ts": SOON + DAY}, source="reminders")
    [row] = world.rows()
    assert row["when_ts"] == SOON + DAY and row["id"] != old


def test_a_google_event_that_moved_keeps_its_id_on_the_mac(world):
    account = "pat@example.test"
    sid = C._prefix(account) + "g1"
    C.store_events(account, [event(sid, "Design review", SOON)], world.store)
    old = world.rows()[0]["id"]
    world.store.mark_notified(old, "T-30m")
    world.clock += 60
    for _ in range(2):
        C.store_events(account, [event(sid, "Design review", SOON + HOUR)], world.store)
        [row] = world.rows()
        assert row["id"] == old and row["when_ts"] == SOON + HOUR
    assert not world.store.already_notified(old, "T-30m") and world.count("calendar_event_ends", old) == 1


# What was checked off or cleared in the Brief is about the time it showed.

def brief_row(world, marks, title):
    from service.proactive import cycle, sources
    view = cycle.snapshot(now=world.clock, tz="UTC", store=marks, own="me@example.test", linked=set(),
                          schedule_fn=lambda n, z: sources.schedule(world.store, n, z, own="me@example.test",
                                                                    linked=set()))
    return next((t for t in view["todos"] if t["title"] == title), None)


@pytest.mark.parametrize("mark", ["done", "clear"])
def test_an_event_checked_off_or_cleared_in_the_brief_is_shown_again_once_it_moves(world, tmp_path, mark):
    from service.proactive.store import ProactiveStore
    marks = ProactiveStore(tmp_path / "proactive")
    world.sync(event("ek-1", "Design review", SOON), event("ek-2", "Lunch", SOON))
    shown = brief_row(world, marks, "Design review")
    if mark == "done":
        marks.set_todo_done(shown, True, now=world.clock)
        marks.set_todo_done(brief_row(world, marks, "Lunch"), True, now=world.clock)
    else:
        marks.clear_item(shown["id"], shown["fingerprint"], now=world.clock)

    def open_row():
        row = brief_row(world, marks, "Design review")
        return row if row and not row["done"] else None

    assert open_row() is None
    world.sync(event("ek-1", "Design review", SOON + 20), event("ek-2", "Lunch", SOON))
    assert open_row() is None                                            # the same minute: still handled
    world.sync(event("ek-1", "Design review", SOON + HOUR), event("ek-2", "Lunch", SOON))
    again = open_row()
    assert again and again["id"] == shown["id"] and again["due_ts"] == SOON + HOUR
    assert again["ask"] and again["ask"] != shown["ask"]                 # so the app's own check-off lapses too
    if mark == "done":
        assert brief_row(world, marks, "Lunch")["done"]                  # one that did not move stays checked
        marks.set_todo_done(again, True, now=world.clock)
        assert open_row() is None


# Two events, one title, one minute.

def test_two_events_with_one_title_and_start_are_stored_apart_and_listed_once(world):
    """Both rows and both times are kept. Lists and alerts fold them into one, as they do for one
    meeting on two accounts, which nothing stored tells from two meetings."""
    world.sync(event("ek-1", "Office hours", SOON), event("ek-2", "Office hours", SOON, context="Home"))
    assert len(world.rows()) == 2 and len(world.store.calendar_events_overlapping(SOON, SOON + 60)) == 2
    [listed] = world.store.upcoming(world.clock)
    assert {listed["id"], *listed["duplicate_ids"]} == set(world.ids().values())
    before = world.ids()
    world.sync(event("ek-1", "Office hours", SOON), event("ek-2", "Office hours", SOON + HOUR, context="Home"))
    assert world.ids()["ek-2", SOON + HOUR] == before["ek-2", SOON]
    assert len(world.store.upcoming(world.clock)) == 2
