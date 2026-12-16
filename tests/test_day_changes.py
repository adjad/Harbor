"""The Day is rebuilt only when something it is built from changed (invented data only).

A missed change would leave mail, a text or an event off the Day, so most of these check
that each source is noticed; the rest, that reading the same things again is not."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service.assistant import day_changes, today_api
from service.assistant.store import AssistantStore
from service.tools import email_tools, imessage_tools

ZONE = "America/Los_Angeles"
DAY = "2026-09-21"
NOW = datetime(2026, 9, 21, 8, tzinfo=ZoneInfo(ZONE)).timestamp()
HOUR = 3600
COVER = dict(coverage_start=NOW - 86400 * 30, coverage_end=NOW + 86400 * 30)


class Clock:
    now = NOW

    def time(self):
        return self.now


@pytest.fixture
def day(tmp_path, monkeypatch):
    from service.proactive import store as proactive
    clock = Clock()
    store = AssistantStore(tmp_path / "assistant.db")
    held = proactive.ProactiveStore(tmp_path / "proactive")
    monkeypatch.setattr(today_api, "assistant_store", store)
    monkeypatch.setattr(proactive, "store", lambda: held)
    monkeypatch.setattr(today_api.time, "time", clock.time)     # the one time module everything reads
    for name in ("_headers", "_history", "_raw_emails", "_swift_folders", "_swift_junk"):
        monkeypatch.setattr(email_tools, name, "")
    monkeypatch.setattr(imessage_tools, "_lines", "")
    app = FastAPI()
    app.include_router(today_api.router)
    with TestClient(app) as client:
        yield Day(client, store, held, clock)
    store._db.close()


class Day:
    def __init__(self, client, store, held, clock):
        self.client, self.store, self.held, self.clock = client, store, held, clock

    def build(self):
        reply = self.client.get("/assistant/today", params={"day": DAY, "timezone": ZONE})
        assert reply.status_code == 200
        return reply.json()

    def changed(self, since, zone=ZONE):
        reply = self.client.get("/assistant/today/changed", params={"day": DAY, "timezone": zone, "since": since})
        assert reply.status_code == 200
        return reply.json()["changed"]

    def settled(self):
        """A marker nothing has changed since."""
        marker = self.build()["marker"]
        assert marker and self.changed(marker) is False
        return marker

    def calendar(self, *events):
        self.store.sync_source("calendar", list(events), diagnostics=COVER)


def event(title="Made-up seminar", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR):
    return dict(id="e1", source_id="e1", source="calendar", title=title, kind="event",
                when_ts=start, end_ts=end, all_day=False)


def test_building_the_day_is_not_itself_a_change(day):
    day.calendar(event())
    marker = day.settled()
    assert day.build()["marker"] == marker


def test_a_sync_that_brings_the_same_events_is_not_a_change(day):
    day.calendar(event())
    marker = day.settled()
    day.clock.now += 60
    day.calendar(event())
    assert day.changed(marker) is False


def test_a_new_moved_or_renamed_event_is_a_change(day):
    marker = day.settled()
    day.calendar(event())
    assert day.changed(marker) is True
    marker = day.settled()
    day.calendar(event(end=NOW + 4 * HOUR))
    assert day.changed(marker) is True
    marker = day.settled()
    day.calendar(event(title="Another seminar", end=NOW + 4 * HOUR))
    assert day.changed(marker) is True
    marker = day.settled()
    day.calendar()
    assert day.changed(marker) is True


def test_a_task_a_dismissal_and_a_removal_are_changes(day):
    marker = day.settled()
    task = dict(title="Buy tape", day=DAY, timezone=ZONE, duration_minutes=30)
    assert day.client.post("/assistant/today/tasks", json=task).status_code == 201
    assert day.changed(marker) is True
    for sql in ("INSERT INTO assistant_needs_you_dismissals VALUES ('x','y',1)",
                "INSERT INTO assistant_removed_suggestions VALUES ('x',1)"):
        marker = day.settled()
        with day.store._db:
            day.store._db.execute(sql)
        assert day.changed(marker) is True


@pytest.mark.parametrize("name", ["_headers", "_history", "_raw_emails", "_swift_folders", "_swift_junk"])
def test_new_mail_is_a_change_and_the_same_mail_again_is_not(day, monkeypatch, name):
    monkeypatch.setattr(email_tools, name, "made-up line one")
    marker = day.settled()
    monkeypatch.setattr(email_tools, name, "".join(["made-up ", "line one"]))    # equal, another object
    assert day.changed(marker) is False
    monkeypatch.setattr(email_tools, name, "made-up line one\nmade-up line two")
    assert day.changed(marker) is True


def test_a_new_text_through_the_real_handler_is_a_change(day):
    line = "V2 | 1 | U | chat:1 | Ann | Ann: hi"
    imessage_tools.cache_messages(line, available=True)
    marker = day.settled()
    imessage_tools.cache_messages(line, available=True)
    assert day.changed(marker) is False
    imessage_tools.cache_messages(line + "\nV2 | 2 | U | chat:1 | Ann | Ann: are you free?", available=True)
    assert day.changed(marker) is True


def test_a_new_card_is_a_change_and_a_cycle_that_found_nothing_is_not(day):
    day.held.save_state(cards=[], as_of=1.0)
    marker = day.settled()
    day.held.save_state(cards=[], as_of=2.0, judged={"a": {"at": 2.0}}, idle_refresh_at=2.0)
    assert day.changed(marker) is False
    day.held.save_state(notes=[{"id": "n1", "title": "Made-up", "account": "", "who": "", "hash": "h"}])
    assert day.changed(marker) is True


def test_google_tasks_and_small_files_are_changes(day, monkeypatch):
    from service import google_tasks_source
    from service.paths import moe_dir
    marker = day.settled()
    with monkeypatch.context() as patch:
        patch.setattr(google_tasks_source, "rows", lambda accounts=None: [dict(
            id="t1", title="Made-up", when_ts=None, due_date=None, list_title="")])
        assert day.changed(marker) is True
    marker = day.settled()
    path = moe_dir() / "profile.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    try:
        assert day.changed(marker) is True
    finally:
        path.unlink()


def test_a_block_starting_or_ending_is_a_change(day):
    day.calendar(event())
    marker = day.settled()
    day.clock.now = NOW + 2 * HOUR - 1
    # The readers' age out meanwhile, so compare only the plan's own turn.
    assert int(marker.split(".")[2]) == int(NOW + 2 * HOUR)
    day.clock.now = NOW + 2 * HOUR
    assert day.changed(marker) is True


def test_something_arriving_during_a_build_is_still_a_change(day, monkeypatch):
    build = today_api.snapshot

    def slow(*args, **kwargs):
        result = build(*args, **kwargs)
        day.calendar(event())          # too late for this build
        return result

    monkeypatch.setattr(today_api, "snapshot", slow)
    marker = day.build()["marker"]
    monkeypatch.setattr(today_api, "snapshot", build)
    assert day.changed(marker) is True


def test_anything_unclear_is_a_change(day, monkeypatch):
    marker = day.settled()
    version, digest, turn = marker.split(".")
    for since in ("", "nonsense", f"0.{digest}.{turn}", f"{version}.{'0' * 32}.", f"{version}.{digest}.soon",
                  f"{version}.é."):
        assert day.changed(since) is True
    assert day.changed(marker, zone="America/New_York") is True
    monkeypatch.setattr(imessage_tools, "messages_sync_state", lambda: 1 / 0)
    assert day.changed(marker) is True
    assert day.build()["marker"] is None          # no marker: the app rebuilds, as before


def test_the_marker_says_nothing_about_what_is_behind_it(day, monkeypatch):
    marker = day.settled()
    monkeypatch.setattr(day_changes, "_KEY", b"another launch")
    monkeypatch.setattr(day_changes, "_texts", {})
    assert day.changed(marker) is True
