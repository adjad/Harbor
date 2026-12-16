"""Adversarial checks of the "has the Day changed?" marker (service/assistant/day_changes.py),
driven through the real write paths of every source the Day reads (invented data only).

The one rule that matters: a false "unchanged" must never happen, because new mail, a text or an
event would then be missing from the Day. A needless "changed" only costs power, but one on every
ordinary sync would make the check pointless. So each source is tried three ways:

  * new content            -> changed
  * the same content again, synced at a later clock time -> not changed
  * whatever happened      -> if the marker says "unchanged", a Day built afterwards must be the
                              same Day (the oracle, so a missed input shows up whatever its cause)

The sync handlers (service/main.py), email_tools, imessage_tools, notes_tools, the platform
store, the Google Tasks cache, the proactive store and the study store are written to the way the
app writes them. Nothing here touches the real ~/.moe, the Keychain, a model or the network."""
from __future__ import annotations

import json
import shutil
import threading
import time as _time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from tests.platform_test_home import require_isolated_harbor_home

require_isolated_harbor_home()

from service import gmail_source, google_tasks_source, main  # noqa: E402
from service.assistant import checkin, day_changes, mail_gists, today_api  # noqa: E402
from service.assistant import scheduler  # noqa: E402
from service.assistant.store import AssistantStore, assistant_store as _original_store  # noqa: E402
from service.paths import MOE_DIR  # noqa: E402
from service.platforms import registry, selection  # noqa: E402
from service.platforms import store as platform_store  # noqa: E402
from service.platforms.base import AdapterStatus, Channel  # noqa: E402
from service.platforms.slack import SlackAdapter  # noqa: E402
from service.platforms.store import ChatMessage  # noqa: E402
from service.proactive import store as proactive  # noqa: E402
from service.tools import email_tools, imessage_tools, notes_tools  # noqa: E402

ZONE = "America/Los_Angeles"
DAY = "2026-09-21"
NOW = datetime(2026, 9, 21, 8, tzinfo=ZoneInfo(ZONE)).timestamp()
HOUR, MINUTE = 3600, 60
OWNER_ID = "me@example.test"


class Clock:
    now = NOW

    def time(self):
        return self.now


class Connected(SlackAdapter):
    def status(self) -> AdapterStatus:
        return AdapterStatus(connected=True, state="connected", account_label="Example Team")


class World:
    """One Harbor, in process: the real app's routes over private stores and a movable clock."""

    def __init__(self, client, store, held, clock, tmp):
        self.client, self.store, self.held, self.clock, self.tmp = client, store, held, clock, tmp
        self.stamps: dict[str, float] = {}

    def stamp(self, lane: str) -> float:
        """A native read's start: later than the last one of its lane, never after the clock."""
        value = max(self.stamps.get(lane, 0.0) + 0.001, self.clock.now - 1.0)
        self.stamps[lane] = value
        return value

    # --- the Day and the check ------------------------------------------------------
    def build(self) -> dict:
        reply = self.client.get("/assistant/today", params={"day": DAY, "timezone": ZONE})
        assert reply.status_code == 200
        return reply.json()

    def changed(self, since, *, day=DAY) -> bool:
        reply = self.client.get("/assistant/today/changed", params={"day": day, "timezone": ZONE, "since": since})
        assert reply.status_code == 200
        return reply.json()["changed"]

    VOLATILE = frozenset({"trace_id", "marker", "generated_at", "last_sync"})

    @classmethod
    def content(cls, built):
        """The Day without what differs on every build: its trace id, marker and build times."""
        if isinstance(built, dict):
            return {k: cls.content(v) for k, v in built.items() if k not in cls.VOLATILE}
        if isinstance(built, list):
            return [cls.content(v) for v in built]
        return built

    @classmethod
    def differences(cls, before, after, path="") -> list[str]:
        before, after = cls.content(before), cls.content(after)
        if isinstance(before, dict) and isinstance(after, dict):
            return [d for k in sorted(set(before) | set(after))
                    for d in cls.differences(before.get(k), after.get(k), f"{path}/{k}")]
        if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
            return [d for i, (x, y) in enumerate(zip(before, after)) for d in cls.differences(x, y, f"{path}[{i}]")]
        return [] if before == after else [f"{path}: {str(before)[:60]!r} -> {str(after)[:60]!r}"]

    def settled(self) -> tuple[str, dict]:
        built = self.build()
        marker = built["marker"]
        assert marker and self.changed(marker) is False, "a fresh marker must read as unchanged"
        return marker, built

    def tick(self, seconds: float = 30):
        self.clock.now += seconds

    def observe(self, mutate):
        """(flagged, differs, after): did the check flag it, and did a Day built afterwards differ."""
        marker, before = self.settled()
        mutate()
        flagged = self.changed(marker)
        after = self.build()
        self.last_differences = self.differences(before, after)
        return flagged, bool(self.last_differences), after

    def must_notice(self, mutate, *, shown: str | None = None):
        flagged, differs, after = self.observe(mutate)
        if shown is not None:
            assert shown in json.dumps(after), f"{shown!r} never reached the Day, so this proves nothing"
        assert flagged, (f"FALSE UNCHANGED, the Day differs: {self.last_differences}" if differs else "not flagged")
        return after

    def must_not_miss(self, mutate):
        """Whatever it does, a check that says unchanged must have been right."""
        flagged, differs, _after = self.observe(mutate)
        assert flagged or not differs, f"FALSE UNCHANGED, the Day differs: {self.last_differences}"

    def must_not_flag(self, mutate):
        flagged, differs, _after = self.observe(mutate)
        assert not flagged, "needless change: nothing new, yet the check says changed"
        assert not differs, f"unchanged was right, yet the Day differs (a test mistake): {self.last_differences}"

    # --- the real write paths -----------------------------------------------------------
    def post(self, path: str, body: dict) -> dict:
        reply = self.client.post(path, json=body)
        assert reply.status_code == 200, reply.text
        return reply.json()

    def calendar(self, *events, source="calendar", reminders_undated=None, reminders_total=None,
                 diagnostics=None, harbor_events=None):
        """What CalendarReader / RemindersWriter post: a fresh snapshot time and a sliding window."""
        body = {"source": source, "events": list(events), "diagnostics": {
            "authorized": True, "snapshot_started_at": self.stamp(source),
            "coverage_start": self.clock.now - 30 * 86400, "coverage_end": self.clock.now + 30 * 86400,
            "calendar_count": 2, "events_found": len(events), **(diagnostics or {})}}
        if source == "calendar" and harbor_events is not None:
            body["harbor_events"] = harbor_events
        if source == "reminders":
            body["diagnostics"] = {"authorized": True, "count": len(events), "snapshot_started_at": self.stamp(source),
                                   **(diagnostics or {})}
            if reminders_undated is not None:
                body["undated"] = reminders_undated
                body["undated_total"] = len(reminders_undated) if reminders_total is None else reminders_total
        return self.post("/assistant/sync/calendar", body)

    def reminders(self, *items, undated=None, **kw):
        return self.calendar(*items, source="reminders", reminders_undated=undated if undated is not None else [], **kw)

    def texts(self, lines: str, *, diagnostics=None):
        return self.post("/assistant/sync/messages", {"lines": lines, "diagnostics": {
            "available": True, "count": lines.count("\n") + 1, "attempted": 1, "skipped": 0,
            **(diagnostics or {})}})

    def mail(self, headers=None, raw=None, *, coverage=None, diagnostics=None, **more):
        body = dict(more)
        if headers is not None:
            body["headers"] = headers
        if raw is not None:
            body["raw"] = raw
            body["raw_coverage"] = coverage or dict(MAIL_COVERAGE)
        body["diagnostics"] = {"available": True, "reason": "", "syncing": False, "read_source": "mail_app",
                               **(diagnostics or {})}
        return self.post("/assistant/sync/emails", body)

    def notes(self, *records, diagnostics=None):
        raw = "\x02".join("\x01".join([str(int(NOW - 3 * HOUR)), title, "Notes", body]) for title, body in records)
        return self.post("/assistant/sync/notes", {"raw": raw, "diagnostics": {
            "available": True, "reason": "", "snapshot_started_at": self.stamp("notes"), **(diagnostics or {})}})


MAIL_COVERAGE = {"version": 2, "account_inventory": [{"id": "acct-home", "label": "Home"}],
                 "successful_account_ids": ["acct-home"], "failed_account_ids": [], "accounts": ["Home"],
                 "failed_accounts": [], "complete": True, "decode_complete": True, "failure_diagnostics": []}


def header(ts, subject, sender="Ivy Rowe", address="ivy@friends.example", unread="U"):
    return "\x01".join(["H2", str(int(ts)), unread, "Home", "acct-home", sender, address,
                        f"<{subject[:8].replace(' ', '')}{int(ts)}@friends.example>", subject, f"db:{int(ts)}"])


def raw_row(ts, subject, body="Could you send the signed form by Friday?"):
    return "\x01".join([str(int(ts)), "U", "Home", "acct-home", "Ivy Rowe <ivy@friends.example>",
                        OWNER_ID, subject, f"<{subject[:8].replace(' ', '')}{int(ts)}@friends.example>", body, ""]) + "\x02"


def event(title="Made-up seminar", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, sid="e1", **more):
    return dict(source_id=sid, title=title, kind="event", when_ts=start, end_ts=end, all_day=False,
                context="Work", account="iCloud", **more)


def reminder(title="Buy tape", due=NOW + 5 * HOUR, sid="r1", **more):
    return dict(source_id=sid, title=title, kind="reminder", when_ts=due, all_day=False, **more)


def text_line(ts, who, body, chat=1, unread="U"):
    return f"V2 | {int(ts)} | {unread} | chat:{chat} | {who} | {who}: {body}"


ASK = "can you send the budget numbers by Friday?"


@pytest.fixture
def world(tmp_path, monkeypatch):
    clock = Clock()
    store = AssistantStore(tmp_path / "assistant.db")
    held = proactive.ProactiveStore(tmp_path / "proactive")
    # Every module that bound the shared store by name now holds this one.
    import sys
    for module in list(sys.modules.values()):
        if getattr(module, "assistant_store", None) is _original_store:
            monkeypatch.setattr(module, "assistant_store", store)
    monkeypatch.setattr(proactive, "store", lambda: held)
    monkeypatch.setattr(_time, "time", clock.time)
    monkeypatch.setattr(mail_gists, "_PATH", tmp_path / "cache" / "mail_gists.json")
    monkeypatch.setattr(mail_gists, "_cache", None)
    monkeypatch.setattr(google_tasks_source, "CACHE_PATH", tmp_path / "gt" / "tasks.json")
    monkeypatch.setattr(google_tasks_source, "SETTINGS_PATH", tmp_path / "gt" / "settings.json")
    monkeypatch.setattr(google_tasks_source, "_cache", None)
    monkeypatch.setattr(checkin, "STATE_PATH", tmp_path / "checkins.json")
    monkeypatch.setattr(scheduler, "_sync_status", {})
    # Nothing reaches disk but the private folders above; the real cache files stay where they are.
    monkeypatch.setattr(email_tools.cache_store, "save", lambda *a, **k: None)
    for name, value in (("_headers", ""), ("_history", ""), ("_raw_emails", ""), ("_swift_headers", ""),
                        ("_swift_history", ""), ("_swift_raw", ""), ("_swift_folders", ""), ("_swift_junk", ""),
                        ("_headers_at", 0.0), ("_history_at", 0.0), ("_raw_emails_at", 0.0),
                        ("_swift_folders_at", 0.0), ("_swift_junk_at", 0.0), ("_native_headers_at", 0.0),
                        ("_native_raw_at", 0.0), ("_native_history_at", 0.0), ("_mail_live_at", 0.0),
                        ("_external_accounts", {}), ("_header_lane", None), ("_raw_lane", None),
                        ("_raw_mail_snapshot", None), ("_raw_reference_scan", {}), ("_email_available", None),
                        ("_email_reason", ""), ("_email_reason_kind", ""), ("_email_read_source", ""),
                        ("_identity_emails", []), ("_swift_identity", [])):
        monkeypatch.setattr(email_tools, name, value)
    for name, value in (("_lines", ""), ("_available", False), ("_unavailable_reason", ""),
                        ("_unavailable_kind", ""), ("_sync_completed", False), ("_lane_receipt", None),
                        ("_stale_since", 0.0), ("_stale_reason", ""), ("_records_memo", None),
                        ("_digits_blob", (None, "")), ("_contacts", {})):
        monkeypatch.setattr(imessage_tools, name, value)
    for name, value in (("_notes", ""), ("_notes_at", 0.0), ("_available", None), ("_notes_origin", "none"),
                        ("_snapshot_at", 0.0), ("_snapshot_started_at", 0.0), ("_received_at", 0.0),
                        ("_receipt_started", 0.0), ("_receipt_available", None), ("_issued_snapshot", None)):
        monkeypatch.setattr(notes_tools, name, value)
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    shutil.rmtree(MOE_DIR / "study", ignore_errors=True)
    platform_store._reset_for_tests()
    selection._reset_for_tests()
    registry.adapters()
    adapters = dict(registry._adapters)
    # Same name for the owner whatever the Mac says; no real `id -F`.
    from service.memory import identity
    monkeypatch.setattr(identity, "user_name", lambda: "Robin Vale")
    client = TestClient(main.app)          # never `with`: that would start the app's workers
    world = World(client, store, held, clock, tmp_path)
    # The workspace routes admit only the app on loopback: the same ASGI app, in process, asked as it.
    world.local = TestClient(main.app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
    yield world
    registry._adapters.clear()
    registry._adapters.update(adapters)
    platform_store._reset_for_tests()
    selection._reset_for_tests()
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    shutil.rmtree(MOE_DIR / "study", ignore_errors=True)
    store._db.close()


# --- calendar and reminders -----------------------------------------------------------

def test_calendar_new_event_then_the_same_again_a_minute_later(world):
    world.calendar()
    world.must_notice(lambda: world.calendar(event()), shown="Made-up seminar")

    def again():
        world.tick(60)
        world.calendar(event())          # a later snapshot time and a window that slid with the clock
    world.must_not_flag(again)


@pytest.mark.parametrize("field,value", [
    ("title", "Renamed seminar"), ("start", NOW + 2 * HOUR + 600), ("end", NOW + 4 * HOUR),
    ("context", "Home"), ("account", "Work account"), ("location", "Room 9"), ("organizer", "Dana Quill"),
    ("invitee_count", 6), ("organizer_is_user", True), ("calendar_writable", False), ("all_day", True),
])
def test_every_field_of_an_event_that_the_day_reads_is_noticed(world, field, value):
    base = event(location="Room 1", invitee_count=2, organizer_is_user=False, calendar_writable=True)
    world.calendar(base)
    changed = dict(base)
    changed["when_ts" if field == "start" else "end_ts" if field == "end" else field] = value
    world.must_not_miss(lambda: world.calendar(changed))


def test_a_cancelled_event_and_a_whole_calendar_going_away_are_noticed(world):
    world.calendar(event(), event("Another", NOW + 4 * HOUR, NOW + 5 * HOUR, sid="e2"))
    world.must_notice(lambda: world.calendar(event()), shown="Made-up seminar")
    world.must_notice(lambda: world.calendar())


def test_a_reminder_is_new_then_resynced_then_completed(world):
    world.reminders()
    world.must_notice(lambda: world.reminders(reminder()), shown="Buy tape")

    def later():
        world.tick(90)
        world.reminders(reminder())
    world.must_not_flag(later)
    world.must_notice(lambda: world.reminders())      # completed in Reminders: absent from the next read


def test_undated_reminders_appear_change_and_disappear(world):
    world.reminders(undated=[])
    mine = {"source_id": "u1", "title": "Sort the garage", "context": "Home", "created_ts": NOW - 2 * 86400}
    world.must_notice(lambda: world.reminders(undated=[mine]), shown="Sort the garage")

    def later():
        world.tick(120)
        world.reminders(undated=[dict(mine)])
    world.must_not_flag(later)
    world.must_notice(lambda: world.reminders(undated=[{**mine, "title": "Sort the shed"}]), shown="Sort the shed")
    world.must_notice(lambda: world.reminders(undated=[]))
    # More undated reminders than the list holds is a different read, too.
    world.must_not_miss(lambda: world.reminders(undated=[mine], reminders_total=40))


def test_a_reminder_gaining_a_due_date_moves_from_undated_to_dated(world):
    mine = {"source_id": "u1", "title": "Sort the garage", "context": "Home"}
    world.reminders(undated=[mine])
    world.must_notice(lambda: world.reminders(reminder("Sort the garage", sid="u1"), undated=[]),
                      shown="Sort the garage")


@pytest.mark.parametrize("lane", ["calendar", "reminders"])
def test_a_source_going_from_ready_to_unavailable_and_back(world, lane):
    item = event() if lane == "calendar" else reminder()
    post = world.calendar if lane == "calendar" else world.reminders
    post(item)

    def denied():
        world.tick(60)
        body = {"source": lane, "events": [], "diagnostics": {
            "authorized": False, "reason": "Access was turned off", "reason_kind": "permission_denied",
            "snapshot_started_at": world.stamp(lane)}}
        world.post("/assistant/sync/calendar", body)
    world.must_notice(denied)

    def syncing():
        world.tick(60)
        world.post("/assistant/sync/calendar", {"source": lane, "events": [], "diagnostics": {
            "authorized": True, "syncing": True, "snapshot_started_at": world.stamp(lane)}})
    world.must_not_miss(syncing)

    def recovered():
        world.tick(60)
        post(item)
    world.must_notice(recovered)


def test_harbors_own_calendar_blocks_are_not_a_change_but_a_meeting_is(world):
    world.calendar(event())
    own = dict(source_id="h1", title="Focus block", kind="event", when_ts=NOW + 6 * HOUR, end_ts=NOW + 7 * HOUR,
               all_day=False)

    def own_block_arrives():
        world.tick(60)
        world.calendar(event(), own, harbor_events=[{"source_id": "h1", "when_ts": own["when_ts"]}])
    world.must_not_miss(own_block_arrives)


# --- texts ---------------------------------------------------------------------------------

def test_a_new_text_is_noticed_and_the_same_read_again_is_not(world):
    first = text_line(NOW - 600, "Ann Example", ASK)
    world.texts(first)

    def newer():
        world.tick(30)
        world.texts(first + "\n" + text_line(NOW - 20, "Cy Person", "are you coming tonight? call me", chat=2))
    world.must_notice(newer, shown="Cy Person")

    def again():
        world.tick(30)
        world.texts(first + "\n" + text_line(NOW - 20, "Cy Person", "are you coming tonight? call me", chat=2))
    world.must_not_flag(again)


def test_the_app_saying_unchanged_is_not_a_change(world):
    from service.tools.sync_lanes import lane_hash
    lines = text_line(NOW - 600, "Ann Example", ASK)
    world.texts(lines)

    def replay():
        world.tick(30)
        reply = world.post("/assistant/sync/unchanged", {"lane": "messages", "hash": lane_hash([("lines", lines)]),
                                                         "diagnostics": {"available": True}})
        assert reply["applied"] is True
    world.must_not_flag(replay)


def test_a_text_marked_read_or_answered_is_noticed(world):
    lines = text_line(NOW - 600, "Ann Example", ASK)
    world.texts(lines)
    world.must_not_miss(lambda: world.texts(text_line(NOW - 600, "Ann Example", ASK, unread="R")))
    answered = text_line(NOW - 600, "Ann Example", ASK) + "\n" + text_line(NOW - 100, "Me", "sending it now")
    world.must_not_miss(lambda: world.texts(answered))


def test_messages_failing_and_recovering_are_noticed(world):
    lines = text_line(NOW - 600, "Ann Example", ASK)
    world.texts(lines)

    def blocked():
        world.tick(30)
        world.texts("", diagnostics={"available": False, "reason": "Full Disk Access is off",
                                     "reason_kind": "full_disk_access"})
    world.must_notice(blocked)
    world.must_notice(lambda: world.texts(lines))


def test_a_transient_read_failure_that_keeps_the_last_good_texts_is_not_a_change(world):
    lines = text_line(NOW - 600, "Ann Example", ASK)
    world.texts(lines)

    def hiccup():
        world.tick(30)
        world.texts("", diagnostics={"available": False, "reason": "database is locked",
                                     "reason_kind": "transient"})
    world.must_not_miss(hiccup)       # the Day still shows the same texts; either answer is fine if so


def test_contacts_arriving_rename_the_people_in_the_day(world):
    lines = text_line(NOW - 600, "+15555550101", ASK)
    world.texts(lines)

    def contacts():
        world.tick(30)
        world.post("/assistant/sync/messages", {"contacts": {"+15555550101": "Ann Example"}, "birthdays": {},
                                                "contacts_enabled": True, "contacts_available": True})
    world.must_not_miss(contacts)


# --- mail ------------------------------------------------------------------------------

def mail_world(world):
    """A Mail that has read once: one header and its body, both from the last few minutes."""
    headers = header(NOW - 600, "Signed form needed") + "\n"
    world.mail(headers, raw_row(NOW - 600, "Signed form needed"))
    return headers


def test_new_mail_headers_are_noticed_and_the_same_headers_synced_later_are_not(world):
    """Headers alone (no body scan yet): the Day lists recent attention mail from them."""
    headers = header(NOW - 600, "Signed form needed") + "\n"
    world.mail(headers)
    newer = headers + header(NOW - 30, "Lease renewal question", "Sam Okafor", "sam@friends.example") + "\n"
    world.must_notice(lambda: world.mail(newer), shown="Lease renewal question")

    def same_later():
        world.tick(5 * MINUTE)
        world.mail(newer)
    world.must_not_flag(same_later)


def test_new_headers_beside_a_body_scan_are_noticed_even_when_the_day_will_not_show_them_yet(world):
    headers = mail_world(world)
    newer = headers + header(NOW - 30, "Lease renewal question", "Sam Okafor", "sam@friends.example") + "\n"
    world.must_not_miss(lambda: world.mail(newer))


def test_new_mail_bodies_through_the_raw_lane(world):
    mail_world(world)
    both = raw_row(NOW - 600, "Signed form needed") + raw_row(NOW - 20, "Parking permit due Thursday")
    world.must_notice(lambda: world.mail(None, both), shown="Parking permit due Thursday")

    def same_later():
        world.tick(5 * MINUTE)
        world.mail(None, both)
    world.must_not_flag(same_later)


def test_a_scan_that_reports_a_different_coverage_for_the_same_mail(world):
    """The same raw text, but the scan now says one account's bodies were incomplete: then every
    header of that account counts (email_tools._incomplete_body_accounts). The Day can differ."""
    mail_world(world)
    raw = raw_row(NOW - 600, "Signed form needed")
    newer = header(NOW - 60, "Please send the lease") + "\n"
    world.mail(newer + header(NOW - 600, "Signed form needed") + "\n", raw)
    partial = {**MAIL_COVERAGE, "account_status": [{"id": "acct-home", "state": "partial", "complete": False}]}
    world.must_notice(lambda: world.mail(None, raw, coverage=partial))


def test_mail_availability_flipping_is_noticed(world):
    mail_world(world)
    world.must_not_miss(lambda: world.mail(diagnostics={"available": False, "reason": "Mail is not running",
                                                         "reason_kind": "mail_not_running"}))
    world.must_not_miss(lambda: world.mail(diagnostics={"available": True}))
    world.must_not_miss(lambda: world.mail(diagnostics={"available": False, "reason": "Needs permission",
                                                         "reason_kind": "full_disk_access"}))


def test_the_app_saying_mail_is_unchanged_is_not_a_change(world):
    from service.tools.sync_lanes import lane_hash
    headers = header(NOW - 600, "Signed form needed") + "\n"
    world.mail(headers)
    diag = {"available": True, "reason": "", "syncing": False, "read_source": "mail_app"}

    def replay():
        world.tick(5 * MINUTE)
        reply = world.post("/assistant/sync/unchanged", {"lane": "email_headers", "hash": lane_hash([("headers", headers)]),
                                                         "diagnostics": diag})
        assert reply["applied"] is True
    world.must_not_flag(replay)


def test_folder_and_junk_mail_a_rule_moved_is_noticed(world):
    headers = mail_world(world)
    folder = "\x01".join(header(NOW - 100, "Statement ready", "Lake Bank", "alerts@lakebank.example").split("\x01")
                         + ["Finance"]) + "\n"
    world.must_not_miss(lambda: world.mail(headers, folder_headers=folder))
    world.must_not_miss(lambda: world.mail(headers, junk_headers=folder))


def test_a_google_account_arriving_with_its_mail_and_going_away(world):
    mail_world(world)
    account = "pat.rowe@example.test"
    email_tools.configure_external_accounts({account: {}})
    ghost = header(NOW - 60, "Tasks overdue at the clinic", "Clinic", "desk@clinic.example") + "\n"

    def arrives():
        email_tools.cache_external_emails(account=account, headers=ghost)
    world.must_not_miss(arrives)

    def same_later():
        world.tick(5 * MINUTE)
        email_tools.cache_external_emails(account=account, headers=ghost)
    world.must_not_flag(same_later)

    def error():
        email_tools.external_email_error(account, "headers", "Google refused the read")
    world.must_not_miss(error)

    def disconnected():
        email_tools.configure_external_accounts({})
    world.must_not_miss(disconnected)


def test_a_google_accounts_folder_mail_is_noticed(world):
    mail_world(world)
    account = "pat.rowe@example.test"
    email_tools.configure_external_accounts({account: {}})
    email_tools.cache_external_emails(account=account, headers="")
    folder = "\x01".join(header(NOW - 100, "Clinic bill", "Clinic", "desk@clinic.example").split("\x01")
                         + ["Bills"]) + "\n"
    world.must_notice(lambda: email_tools.cache_external_emails(account=account, folders=folder),
                      shown="Clinic bill")


def test_a_google_accounts_junk_mail_never_misleads_the_check(world):
    mail_world(world)
    account = "pat.rowe@example.test"
    email_tools.configure_external_accounts({account: {}})
    email_tools.cache_external_emails(account=account, headers="")
    junk = "\x01".join(header(NOW - 100, "Clinic bill", "Clinic", "desk@clinic.example").split("\x01")
                       + ["Junk"]) + "\n"
    world.must_not_miss(lambda: email_tools.cache_external_emails(account=account, junk=junk))


# --- notes -----------------------------------------------------------------------------------

def test_a_new_note_task_is_noticed_and_the_same_notes_synced_later_are_not(world):
    world.notes(("Errands", "- [ ] Call the plumber"))
    world.must_notice(lambda: world.notes(("Errands", "- [ ] Call the plumber\n- [ ] Renew the parking permit")),
                      shown="Renew the parking permit")

    def same_later():
        world.tick(5 * MINUTE)
        world.notes(("Errands", "- [ ] Call the plumber\n- [ ] Renew the parking permit"))
    world.must_not_flag(same_later)


def test_notes_going_stale_after_twenty_minutes_is_noticed(world):
    world.notes(("Errands", "- [ ] Call the plumber"))
    marker, before = world.settled()
    world.tick(21 * MINUTE)
    assert world.differences(before, world.build()), "notes older than 20 minutes leave the Day"
    assert world.changed(marker) is True


# --- Google Tasks -------------------------------------------------------------------------------

@pytest.fixture
def tasks(world, monkeypatch):
    """One connected Google account whose Tasks cache is written the way refresh_account writes it."""
    account = "pat.rowe@example.test"
    accounts = {account: {"auth_expired": False}}
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: accounts)
    monkeypatch.setattr(gmail_source, "granted_scopes", lambda acct, item=None: {google_tasks_source.TASKS_SCOPE})

    class Tasks:
        def write(self, *titles, due=None):
            entries = [{"id": f"t{i}", "list_id": "L1", "title": title, "notes": "", "due": due,
                        "updated": "2026-09-20T10:00:00.000Z", "parent": ""} for i, title in enumerate(titles)]
            with google_tasks_source._lock:
                google_tasks_source._load()["accounts"][account] = {
                    "lists": [{"id": "L1", "title": "Home"}], "tasks": entries, "synced_at": world.clock.now}
                google_tasks_source._save()
    holder = Tasks()
    holder.accounts, holder.account = accounts, account
    return holder


def test_google_tasks_new_then_read_again_later_then_completed(world, tasks):
    tasks.write("Book the dentist")
    world.must_not_miss(lambda: tasks.write("Book the dentist", "Return the library books"))

    def read_later():
        world.tick(5 * MINUTE)
        tasks.write("Book the dentist", "Return the library books")      # only synced_at moved
    world.must_not_flag(read_later)
    world.must_notice(lambda: tasks.write("Book the dentist"), shown="Book the dentist")


def test_google_tasks_with_a_due_date_and_an_expired_sign_in(world, tasks):
    tasks.write("Book the dentist", due="2026-09-21")
    world.must_not_miss(lambda: tasks.accounts[tasks.account].update(auth_expired=True))
    world.must_not_miss(lambda: tasks.accounts[tasks.account].update(auth_expired=False))


def test_google_tasks_account_switched_off_or_disconnected(world, tasks):
    tasks.write("Book the dentist")
    world.settled()
    world.must_not_miss(lambda: google_tasks_source.set_account(tasks.account, enabled=False))
    tasks.write("Book the dentist")
    google_tasks_source.set_account(tasks.account, enabled=True)
    world.must_not_miss(lambda: tasks.accounts.clear())


# --- the proactive store (cards, to-dos, threads, decisions) --------------------------------------------------

TODO = {"id": "todo:1", "title": "Send the signed form", "fingerprints": ["fp-1"], "asks": ["ask-1"],
        "source": "mail", "kind": "task", "due_ts": None}


def test_a_cycle_that_finds_nothing_new_is_not_a_change(world):
    """What cycle.run writes after a pass over the same mail: bookkeeping only."""
    world.held.save_state(as_of=NOW - 900, timezone=ZONE, accounts=["me"], cards=[], todos=[], notes=[], threads=[],
                          model=True, model_as_of=NOW - 900, build_at=NOW - 900, seen={}, stats={"me": {"read": 3}},
                          judged={}, summaries={}, debug={})

    def another_pass():
        world.tick(15 * MINUTE)
        world.held.save_state(as_of=world.clock.now, timezone=ZONE, accounts=["me"], cards=[], todos=[], notes=[],
                              threads=[], model=True, model_as_of=world.clock.now, build_at=world.clock.now,
                              seen={}, stats={"me": {"read": 3}}, judged={"x": {"at": world.clock.now}},
                              summaries={}, debug={})
    marker, before = world.settled()
    another_pass()
    assert world.changed(marker) is False
    # The Day does show when the Brief was last checked; that time alone is not worth a build.
    assert all("/as_of:" in line for line in world.differences(before, world.build()))


def test_the_first_cycle_ever_turns_the_brief_from_unavailable_to_ready(world):
    """With no cycle yet the Brief says it hasn't read your mail; the first one, finding nothing, changes that."""
    world.must_not_miss(lambda: world.held.save_state(as_of=NOW, timezone=ZONE, accounts=["me"], cards=[], todos=[],
                                                      notes=[], threads=[], model=True))


def test_a_new_to_do_thread_and_card_from_a_cycle_are_noticed(world):
    world.held.save_state(as_of=NOW - 900, timezone=ZONE, accounts=["me"], cards=[], todos=[], notes=[], threads=[])
    world.must_not_miss(lambda: world.held.save_state(as_of=NOW, todos=[{**TODO, "account": "me", "done": False}]))


def test_done_dismissed_and_cleared_decisions_are_noticed(world):
    world.held.save_state(as_of=NOW - 900, timezone=ZONE, accounts=["me"], cards=[], threads=[],
                          todos=[{**TODO, "account": "me", "done": False}])
    world.must_notice(lambda: world.held.set_todo_done(TODO, True, now=world.clock.now))
    world.must_notice(lambda: world.held.set_todo_done(TODO, False, now=world.clock.now))
    card = {"id": "card:1", "title": "Reply to Ivy", "fingerprints": ["fp-9"], "asks": ["ask-9"],
            "action": {"method": "reply"}, "sources": [{"ref": "mail:1", "kind": "mail"}]}
    world.held.save_state(cards=[card])
    world.must_notice(lambda: world.held.dismiss_card(card, now=world.clock.now))
    world.must_notice(lambda: world.held.clear_item("todo:1", "fp-1", now=world.clock.now))


def test_pruning_old_decisions_each_cycle_is_not_a_change_when_nothing_expired(world):
    world.held.save_state(as_of=NOW - 900, timezone=ZONE, accounts=["me"], cards=[], threads=[],
                          todos=[{**TODO, "account": "me", "done": False}])
    world.held.set_todo_done(TODO, True, now=world.clock.now)

    def cycle_prunes():
        world.tick(15 * MINUTE)
        world.held.prune(world.clock.now)
    world.must_not_flag(cycle_prunes)


@pytest.mark.parametrize("key", ["model_as_of", "build_at"])
def test_the_times_a_cycle_stamps_on_every_pass_are_not_a_change(world, key):
    """cycle.run writes model_as_of and build_at (service/proactive/cycle.py, save_state) on every
    pass that used the model, with `now`. Nothing the Day shows moves with them, yet they are not in
    day_changes._STATE_BOOKKEEPING, so each such pass makes the check say changed."""
    base = dict(as_of=NOW - 900, timezone=ZONE, accounts=["me"], cards=[], todos=[], notes=[], threads=[],
                model=True, model_as_of=NOW - 900, build_at=NOW - 900, seen={}, stats={"me": {"read": 3}})
    world.held.save_state(**base)
    world.must_not_flag(lambda: world.held.save_state(**{key: NOW}))


def test_a_cycles_other_writes_that_change_what_the_day_shows_are_noticed(world):
    base = dict(as_of=NOW - 900, timezone=ZONE, accounts=["me"], cards=[], todos=[], notes=[], threads=[],
                model=True, seen={}, stats={"me": {"read": 3}})
    world.held.save_state(**base)
    world.must_notice(lambda: world.held.save_state(stats={"me": {"read": 4}}))
    world.must_notice(lambda: world.held.save_state(model=False))
    world.must_notice(lambda: world.held.save_state(timezone="UTC"))


def test_the_cycles_as_of_time_is_shown_by_the_day_but_is_not_watched(world):
    """workspace.proactive.as_of (and stats.as_of) change with every cycle and the Day shows them.
    day_changes leaves as_of out on purpose (a cycle that found nothing is not a change), so a Day
    built from the check's say-so keeps the older time up to the app's 5 minute full read."""
    world.held.save_state(as_of=NOW - 900, timezone=ZONE, accounts=["me"], cards=[], todos=[], threads=[])
    marker, before = world.settled()
    world.held.save_state(as_of=NOW)
    shown = world.differences(before, world.build())
    assert shown and all("as_of" in line for line in shown), shown
    assert world.changed(marker) is False          # by design: late by at most the app's full read


def test_a_disconnected_google_accounts_proactive_data_going_is_noticed(world):
    world.held.save_state(as_of=NOW - 900, timezone=ZONE, accounts=["me", "pat.rowe@example.test"], cards=[],
                          threads=[], todos=[{**TODO, "account": "pat.rowe@example.test", "done": False}])
    world.must_not_miss(lambda: world.held.erase_account("pat.rowe@example.test"))


# --- generated one-line overviews --------------------------------------------------------------------------------

def test_a_new_mail_gist_the_background_writer_made_is_noticed(world):
    mail_world(world)
    world.settled()

    def writer():
        mail_gists._load()
        mail_gists._cache["inbox"] = {"gist": "A form and a lease question", "at": world.clock.now, "key": "k"}
        mail_gists._save()
    world.must_not_miss(writer)


# --- chat apps (WhatsApp, Slack, Discord) ----------------------------------------------------------------

CHANNELS = [Channel("D300", "Jo Park", "dm", "T1", "Example Team"), Channel("C100", "#design", "channel", "T1", "Example Team")]


def chat(text, ago=300, mid=None, channel="D300", sender="Jo Park"):
    return ChatMessage(platform="slack", channel_id=channel, channel_label="Jo Park", channel_kind="dm",
                       sender_id="U" + sender[:3], sender_name=sender, direction="in", timestamp=NOW - ago,
                       text=text, message_id=mid or f"{channel}:{NOW - ago:.3f}", url="")


@pytest.fixture
def slack(world):
    registry._adapters["slack"] = Connected()
    selection.set_discovered("slack", CHANNELS)
    selection.set_selected("slack", ["D300"])
    platform_store.replace("slack", [chat("Can you review the onboarding deck before Friday?")])
    platform_store.flush()
    return world


def test_a_chat_app_reading_the_same_messages_again_is_not_a_change(slack):
    """A native reader's push (store.replace) rewrites messages.json with the same bytes."""
    def read_again():
        slack.tick(60)
        platform_store.replace("slack", [chat("Can you review the onboarding deck before Friday?")])
    slack.must_not_flag(read_again)


def test_a_new_chat_message_is_noticed_once_it_is_on_disk(slack):
    def arrives():
        platform_store.add(chat("Also can you send me the budget numbers by Friday?", ago=20))
        platform_store.flush()                      # the 2 second save delay (store.SAVE_DELAY_S), run out
    slack.must_notice(arrives, shown="budget numbers")


def test_a_new_chat_message_is_noticed_before_it_is_saved(slack):
    """store.add keeps a live message in memory and writes the file SAVE_DELAY_S later. The Day reads
    memory, so the check must too."""
    marker, before = slack.settled()
    platform_store.add(chat("Also can you send me the budget numbers by Friday?", ago=20))
    assert slack.differences(before, slack.build()), "the message is already on the Day"
    assert slack.changed(marker) is True
    platform_store.flush()
    assert slack.changed(marker) is True, "and still once saved"


def test_a_chat_app_that_finished_syncing_with_messages_restored_from_disk(slack):
    """After a relaunch the stored messages are not shown until this launch has read the app
    (sync_state ready). Becoming ready writes nothing."""
    platform_store._reset_for_tests()              # as a relaunch: the files stay, the read state does not
    slack.must_notice(lambda: platform_store.mark_ready("slack"), shown="onboarding deck")


def test_a_chat_app_that_stopped_answering(slack):
    slack.must_notice(lambda: platform_store.mark_unavailable("slack", "Slack is not answering", "auth"))


def test_a_chat_app_whose_connection_was_lost(slack):
    """registry.status(pid).connected decides whether the Day reads the app at all; the files do not move."""
    slack.must_notice(lambda: registry._adapters.__setitem__("slack", SlackAdapter()))     # not connected


def test_erasing_a_chat_app_is_noticed(slack):
    slack.must_notice(lambda: platform_store.erase("slack"))


def test_unpicking_a_chat_is_noticed(slack):
    slack.must_not_miss(lambda: selection.set_selected("slack", []))


# --- study ----------------------------------------------------------------------------------------------------

@pytest.fixture
def study(world):
    from service.study import store as study_store
    holder = study_store.study_store()
    course = {"id": "c1", "name": "Made-up Biology", "code": "BIO-101", "source": "canvas"}
    work = {"id": "a1", "course_id": "c1", "title": "Lab report 3", "kind": "assignment",
            "due_ts": NOW + 3 * HOUR, "status": "upcoming", "source": "canvas"}
    holder.import_rows([course], [work])
    holder.course, holder.work = course, work
    yield holder
    holder._db.close()
    study_store._STORE = None


def test_a_new_school_deadline_is_noticed(study, world):
    world.must_not_miss(lambda: study.import_rows([study.course], [study.work, {
        **study.work, "id": "a2", "title": "Quiz 4", "due_ts": NOW + 4 * HOUR}]))


def test_importing_the_same_school_data_again_is_not_a_change(study, world):
    """The Canvas connector imports on a timer; import_rows rewrites every row with a new updated_at."""
    def again():
        world.tick(10 * MINUTE)
        study.import_rows([study.course], [study.work])
    world.must_not_flag(again)


def test_a_study_deadline_handed_in_is_noticed(study, world):
    world.must_not_miss(lambda: study.import_rows([study.course], [{**study.work, "status": "submitted"}]))


def test_building_the_day_with_study_data_does_not_change_the_marker(study, world):
    marker, _ = world.settled()
    for _ in range(3):
        world.tick(30)
        world.build()
        assert world.changed(marker) is False


# --- the check has no side effects ---------------------------------------------------------------------------------

def _dump(world) -> dict:
    """Everything the check could disturb: both databases, the proactive files, Harbor's folder."""
    files = {}
    for root in (world.tmp, MOE_DIR):
        if root.exists():
            for path in sorted(root.rglob("*")):
                if path.is_file() and not path.name.endswith(("-shm", ".lock")):
                    stat = path.stat()
                    files[str(path)] = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
    return {"db": list(world.store._db.iterdump()), "files": files,
            "proactive": json.dumps({n: world.held._read(n) for n in ("state.json", "decisions.json")}, sort_keys=True)}


def test_repeated_checks_change_nothing_on_disk_or_in_the_stores(world):
    world.calendar(event())
    world.reminders(reminder(), undated=[{"source_id": "u1", "title": "Sort the garage", "context": None}])
    world.texts(text_line(NOW - 600, "Ann Example", ASK))
    mail_world(world)
    world.notes(("Errands", "- [ ] Call the plumber"))
    world.held.save_state(as_of=NOW, timezone=ZONE, accounts=["me"], cards=[], todos=[], threads=[])
    marker, built = world.settled()
    before = _dump(world)
    for _ in range(25):
        assert world.changed(marker) is False
    assert _dump(world) == before
    assert world.content(world.build()) == world.content(built)


def test_a_check_does_not_revoke_a_notes_snapshot_another_reader_holds(world):
    """notes_tools.raw_notes_snapshot() stores what it returns as the one issued snapshot (a module
    global); prepare_publication_witness accepts only that very object. A reader that captured a
    snapshot and is about to prepare its witness loses it when the check runs in between."""
    world.notes(("Errands", "- [ ] Call the plumber"))
    marker, _ = world.settled()
    held = notes_tools.raw_notes_snapshot()
    assert notes_tools.prepare_publication_witness(held) is not None, "precondition: a witness can be made"
    held = notes_tools.raw_notes_snapshot()
    world.changed(marker)
    assert notes_tools.prepare_publication_witness(held) is not None, \
        "the Day check replaced the issued Notes snapshot, so another reader's witness was refused"


def test_a_check_does_not_set_or_clear_other_readers_state(world, tasks):
    from service.inference import use_log
    tasks.write("Book the dentist")
    marker, _ = world.settled()
    flags = (notes_tools._notes_generation, imessage_tools._snapshot_generation, email_tools._raw_snapshot_generation,
             email_tools._headers_sync_generation, imessage_tools._lane_receipt, email_tools._raw_lane)
    for _ in range(5):
        world.changed(marker)
    assert flags == (notes_tools._notes_generation, imessage_tools._snapshot_generation,
                     email_tools._raw_snapshot_generation, email_tools._headers_sync_generation,
                     imessage_tools._lane_receipt, email_tools._raw_lane)


def test_the_check_is_fast_with_a_big_mailbox_and_a_long_calendar(world):
    events = [event(f"Meeting {i}", NOW + i * 600, NOW + i * 600 + 300, sid=f"e{i}") for i in range(1500)]
    world.calendar(*events)
    rows = "".join(raw_row(NOW - 600 - i * 60, f"Subject {i}", "Plain text body. " * 300) for i in range(600))
    world.mail(None, rows)
    world.texts("\n".join(text_line(NOW - 600 - i * 30, f"Person {i % 40}", f"message number {i} " * 20, chat=i % 40 + 1)
                          for i in range(3000)))
    world.notes(*[(f"Note {i}", "Some plain text.\n" * 400 + "- [ ] item %d" % i) for i in range(450)])
    marker, _ = world.settled()
    began = _time.perf_counter()
    for _ in range(10):
        world.changed(marker)
    per_check = (_time.perf_counter() - began) / 10
    print(f"\nper check with a big mailbox, 1500 events, 3000 texts, 450 notes: {per_check * 1000:.0f} ms")
    assert per_check < 0.5


# --- stability over time ----------------------------------------------------------------------------------------------

def run_quiet_minutes(world, minutes, writes):
    """30 second ticks of the app's polling with nothing new anywhere; `writes` (tick, name, action)
    are the ordinary re-reads of unchanged sources. Returns the ticks the check said changed, with
    what had just been written, the way the app would see them (it rebuilds on every `true`)."""
    marker = world.build()["marker"]
    flaps = []
    for tick in range(1, int(minutes * 2) + 1):
        world.tick(30)
        wrote = [name for every, name, action in writes if tick % every == 0 and (action() or True)]
        if world.changed(marker):
            flaps.append((tick, wrote))
            marker = world.build()["marker"]
    return flaps


def ordinary_sources(world):
    """Every source the app re-reads on its own cadence, each posting exactly what it posted before."""
    from service.tools.sync_lanes import lane_hash
    headers = header(NOW - 3600, "Signed form needed") + "\n"
    raw = raw_row(NOW - 3600, "Signed form needed")
    lines = text_line(NOW - 3600, "Ann Example", ASK)
    account = "pat.rowe@example.test"
    email_tools.configure_external_accounts({account: {}})
    gmail_headers = header(NOW - 7200, "Clinic bill", "Clinic", "desk@clinic.example") + "\n"
    world.calendar(event())
    world.reminders(reminder(), undated=[{"source_id": "u1", "title": "Sort the garage", "context": "Home"}])
    world.texts(lines)
    world.mail(headers, raw)
    world.notes(("Errands", "- [ ] Call the plumber"))
    email_tools.cache_external_emails(account=account, headers=gmail_headers)
    return [
        (2, "calendar", lambda: world.calendar(event())),
        (2, "reminders", lambda: world.reminders(reminder(), undated=[{"source_id": "u1", "title": "Sort the garage", "context": "Home"}])),
        (1, "texts replay", lambda: world.post("/assistant/sync/unchanged", {
            "lane": "messages", "hash": lane_hash([("lines", lines)]), "diagnostics": {"available": True}})),
        (3, "texts full", lambda: world.texts(lines)),
        (2, "mail headers", lambda: world.mail(headers)),
        (10, "mail raw", lambda: world.mail(None, raw)),
        (10, "notes", lambda: world.notes(("Errands", "- [ ] Call the plumber"))),
        (10, "gmail headers", lambda: email_tools.cache_external_emails(account=account, headers=gmail_headers)),
        (10, "gmail tasks flow nothing", lambda: None),
    ]


def test_six_quiet_minutes_of_ordinary_syncs_never_say_changed(world):
    writes = ordinary_sources(world)
    assert run_quiet_minutes(world, 6, writes) == []


def test_six_quiet_minutes_with_a_cycle_every_five_never_say_changed(world):
    """The proactive cycle's own bookkeeping every 5 minutes (service/proactive/cycle.py save_state)."""
    writes = ordinary_sources(world)
    base = dict(timezone=ZONE, accounts=["me"], cards=[], todos=[], notes=[], threads=[], model=True,
                seen={}, stats={"me": {"read": 3}}, summaries={}, debug={})
    world.held.save_state(as_of=NOW, model_as_of=NOW, build_at=NOW, judged={}, **base)

    def cycle():
        world.held.save_state(as_of=world.clock.now, model_as_of=world.clock.now, build_at=world.clock.now,
                              judged={"x": {"at": world.clock.now}}, **base)
    writes.append((10, "cycle", cycle))
    assert run_quiet_minutes(world, 6, writes) == []


def test_six_quiet_minutes_with_a_chat_app_reading_every_two_minutes(slack):
    def read():
        platform_store.replace("slack", [chat("Can you review the onboarding deck before Friday?")])
    assert run_quiet_minutes(slack, 6, [(4, "chat app read", read)]) == []


def test_six_quiet_minutes_with_school_data_imported_every_five(study, world):
    def importing():
        study.import_rows([study.course], [study.work])
    assert run_quiet_minutes(world, 6, [(10, "study import", importing)]) == []


def test_a_day_with_an_event_ending_soon_turns_exactly_when_the_plan_does(world):
    world.calendar(event(start=NOW + 4 * MINUTE, end=NOW + 9 * MINUTE))
    marker, _ = world.settled()
    flagged_at = None
    for tick in range(1, 25):
        world.tick(30)
        world.calendar(event(start=NOW + 4 * MINUTE, end=NOW + 9 * MINUTE))
        if world.changed(marker):
            flagged_at = world.clock.now - NOW
            marker = world.build()["marker"]
            break
    assert flagged_at is not None and flagged_at <= 4 * MINUTE + 30     # at the start of the event, not later


# --- concurrency -----------------------------------------------------------------------------------------------------------

def test_checks_while_every_kind_of_writer_runs_never_fail_to_compare(world):
    """Writers on their own threads (a cycle, mail, texts, notes, a chat app, an account) while the check
    runs: it must never come back "not comparable" (digest None), which would make it say changed."""
    world.calendar(event())
    mail_world(world)
    world.texts(text_line(NOW - 600, "Ann Example", ASK))
    world.notes(("Errands", "- [ ] Call the plumber"))
    account = "pat.rowe@example.test"
    email_tools.configure_external_accounts({account: {}})
    registry._adapters["slack"] = Connected()
    selection.set_discovered("slack", CHANNELS)
    selection.set_selected("slack", ["D300"])
    stop, failures = threading.Event(), []

    def writer(work):
        index = 0
        while not stop.is_set():
            index += 1
            try:
                work(index)
            except Exception as exc:  # noqa: BLE001
                failures.append(("writer", repr(exc)))
                return
            stop.wait(0.005)            # a busy writer, not a spinning one (the GIL is shared with the check)

    writers = [
        lambda i: world.held.save_state(cards=[{"id": f"c{i}", "title": "x", "action": {"method": "reply"}}] * (i % 7),
                                        threads=[{"id": f"t{i}", "title": "y"}] * (i % 5)),
        lambda i: email_tools.cache_external_emails(account=account, headers=header(NOW - 60 - i, f"Bill {i}") + "\n"),
        lambda i: email_tools.configure_external_accounts({account: {}, f"x{i % 3}@example.test": {}}),
        lambda i: imessage_tools.cache_messages(text_line(NOW - 600, "Ann Example", ASK + " " * (i % 4)), available=True),
        lambda i: notes_tools.cache_notes("\x01".join([str(int(NOW)), "T", "Notes", f"- [ ] item {i}"]),
                                          snapshot_started_at=NOW - 1),
        lambda i: platform_store.add(chat(f"message number {i}", ago=60 + i, mid=f"m{i}")),
        lambda i: world.held.set_todo_done({"id": f"todo:{i % 3}", "fingerprints": [f"f{i % 3}"], "asks": []}, i % 2 == 0,
                                           now=NOW),
    ]
    threads = [threading.Thread(target=writer, args=(w,), daemon=True) for w in writers]
    for thread in threads:
        thread.start()
    unknown = 0
    try:
        for _ in range(60):
            if day_changes.digest(world.store, DAY, ZONE, NOW) is None:
                unknown += 1
    finally:
        stop.set()
        for thread in threads:
            thread.join(10)
    platform_store._reset_for_tests()
    assert not failures, failures
    assert unknown == 0, f"{unknown} of 60 checks could not compare while writers ran"


def test_a_cycle_that_writes_while_the_day_is_being_built_is_still_a_change(world, monkeypatch):
    real = today_api.snapshot

    def slow(*args, **kwargs):
        result = real(*args, **kwargs)
        world.held.save_state(todos=[{**TODO, "account": "me", "done": False}])        # lands mid-build
        return result
    monkeypatch.setattr(today_api, "snapshot", slow)
    marker = world.build()["marker"]
    monkeypatch.setattr(today_api, "snapshot", real)
    assert world.changed(marker) is True


def test_an_old_text_leaving_the_window_waits_for_the_full_read(world):
    """Nothing new arrived and nothing is hidden: an old text stays up to DayRefreshPace.fullRead longer."""
    world.texts(text_line(NOW - 6.9 * 86400, "Ann Example", ASK))
    marker, before = world.settled()
    world.tick(0.2 * 86400)
    assert world.differences(before, world.build()), "the text should have aged out of the Day"
    assert world.changed(marker) is False


# --- what the person does in the Day --------------------------------------------------------------------------------------

def test_the_persons_own_answers_in_the_day_are_noticed(world):
    from service.assistant.daily_workspace import needs_you_fingerprint
    world.reminders(reminder("Buy tape", due=NOW + HOUR), reminder("Ancient chore", due=NOW - 10 * 86400, sid="old"))
    world.texts(text_line(NOW - 600, "Ann Example", ASK))

    task = {"title": "Pack the car", "day": DAY, "timezone": ZONE, "duration_minutes": 30}
    created = {}

    def new_task():
        reply = world.client.post("/assistant/today/tasks", json=task)
        assert reply.status_code == 201
        created.update(reply.json())
    world.must_notice(new_task, shown="Pack the car")
    world.must_notice(lambda: assert_ok(world.client.patch(f"/assistant/today/tasks/{created['id']}", json={
        "revision": created["revision"], "title": "Pack the van"})), shown="Pack the van")

    def replan():
        revision = world.build()["revision"]
        assert_ok(world.client.post("/assistant/today/replan", json={
            "day": DAY, "timezone": ZONE, "revision": revision, "start_minute": 600, "end_minute": 1080}))
    world.must_not_miss(replan)

    world.must_not_miss(lambda: assert_ok(world.client.post("/assistant/stale_reminders/keep", json={"source_id": "old"})))
    world.must_not_miss(lambda: assert_ok(world.local.post("/assistant/today/workspace/availability", json={
        "day": DAY, "timezone": ZONE, "window": "09:00-10:00", "ignored": True})))

    built = world.build()
    item = next(i for i in built["workspace"]["needs_you"]["items"] if "Buy tape" in json.dumps(i))
    fingerprint = needs_you_fingerprint("Buy tape", NOW + HOUR)
    world.must_notice(lambda: assert_ok(world.client.post(f"/assistant/needs_you/{item['id']}/clear",
                                                          json={"fingerprint": fingerprint})))
    evidence = next(i["id"] for i in world.build()["workspace"]["needs_you"]["items"] if "Ann Example" in json.dumps(i))
    world.must_not_miss(lambda: assert_ok(world.local.post("/assistant/today/workspace/suggestions/remove",
                                                            json={"evidence_ids": [evidence]})))


def assert_ok(reply):
    assert reply.status_code in (200, 201), reply.text
    return reply


def test_a_notes_reader_that_loses_access_is_noticed(world):
    world.notes(("Errands", "- [ ] Call the plumber"))
    world.must_notice(lambda: world.post("/assistant/sync/notes", {"raw": "", "diagnostics": {
        "available": False, "reason": "Notes access is off", "reason_kind": "permission_denied",
        "snapshot_started_at": world.stamp("notes")}}))


def test_building_the_day_with_tasks_and_held_times_writes_nothing_the_check_watches(world):
    for title in ("Pack the car", "Write the report"):
        assert_ok(world.client.post("/assistant/today/tasks", json={
            "title": title, "day": DAY, "timezone": ZONE, "duration_minutes": 45}))
    world.calendar(event())
    marker = world.build()["marker"]
    for _ in range(3):
        world.tick(30)
        assert world.build()["marker"] is not None
        assert world.changed(marker) is False


# --- smaller inputs --------------------------------------------------------------------------------------------------------

def test_the_persons_profile_naming_someone_important_is_noticed(world):
    from service.memory import profile
    world.texts(text_line(NOW - 600, "Ann Example", ASK))
    world.texts(text_line(NOW - 600, "Ann Example", ASK) + "\n" + text_line(NOW - 500, "Bo Sample", ASK, chat=2))
    original = profile.load()
    try:
        world.must_not_miss(lambda: profile.update({"name": "Robin Vale", "people": [{"name": "Bo Sample", "relation": "friend"}]}))
    finally:
        profile._write({**original})


def test_the_users_own_addresses_arriving_are_noticed(world):
    """identity_emails decide which mail is the person's own (service/memory/identity.user_emails)."""
    own = "me@mail.example.test"
    row = "\x01".join([str(int(NOW - 300)), "U", "Home", "acct-home", f"Robin Vale <{own}>", own,
                       "Note to self about the form", "<self1@mail.example.test>", "Remember to send the signed form by Friday", ""]) + "\x02"
    world.mail(header(NOW - 300, "Note to self about the form", "Robin Vale", own) + "\n", row)
    world.must_not_miss(lambda: world.mail(identity_emails=[own]))


def test_the_native_mail_account_addresses_arriving_are_noticed(world):
    mail_world(world)
    world.must_not_miss(lambda: world.mail(account_addresses={"acct-home": "robin@home.example.test"}))


def test_the_proactive_cycle_starting_and_finishing_is_shown_by_the_day(world):
    """workspace.proactive.state / progress ("working", 3 of 9) come from the running cycle's memory,
    not from a file: while it runs the Day shows it and the check cannot know."""
    from service.proactive import cycle
    world.held.save_state(as_of=NOW - 900, timezone=ZONE, accounts=["me"], cards=[], todos=[], threads=[])

    def starts():
        cycle._status.update(state="working", phase="reading", progress={"done": 3, "total": 9})
        cycle._running = True
    try:
        world.must_not_miss(starts)
        world.must_not_miss(lambda: cycle._status.update(progress={"done": 6, "total": 9}))
    finally:
        cycle._running = False
        cycle._status.update(state="idle", phase="", progress={"done": 0, "total": 0})


def test_a_new_gmail_account_connecting_is_noticed(world, monkeypatch):
    mail_world(world)
    accounts = {}
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: accounts)
    account = "pat.rowe@example.test"

    def connect():
        accounts[account] = {"auth_expired": False}
        email_tools.configure_external_accounts({account: {}})
    world.must_not_miss(connect)


@pytest.fixture
def gmail(world, monkeypatch):
    """One connected Google account as gmail.json holds it, which proactive.cycle.google_mail_status reads."""
    path = world.tmp / "gmail.json"
    monkeypatch.setattr(gmail_source, "CONFIG_PATH", path)
    monkeypatch.setattr(gmail_source, "_errors", {})
    account = "pat.rowe@example.test"

    class Config:
        email = account

        def write(self, **item):
            path.write_text(json.dumps({"client_id": "cid", "accounts": {account: {"refresh_token": "t", **item}}}))
    holder = Config()
    holder.write()
    mail_world(world)
    email_tools.configure_external_accounts({account: {}})
    email_tools.cache_external_emails(account=account, headers=header(NOW - 60, "Clinic bill") + "\n")
    return holder


def test_a_google_sign_in_expiring_is_noticed(world, gmail):
    _, before = world.settled()
    assert before["workspace"]["proactive"]["mail_read_by"] == [gmail.email], "the account counts as read"
    world.must_notice(lambda: gmail.write(auth_expired=True))


def test_a_google_sign_in_expired_then_reconnected_is_noticed(world, gmail):
    gmail.write(auth_expired=True)
    _, before = world.settled()
    assert before["workspace"]["proactive"]["mail_unread_by"] == [gmail.email]
    world.must_notice(lambda: gmail.write(auth_expired=False))


def test_a_google_mail_error_is_noticed(world, gmail):
    world.must_not_miss(lambda: gmail_source._errors.__setitem__(gmail.email, "Google said invalid_grant"))


def test_the_mail_read_source_changing_changes_which_accounts_count_as_read(world, gmail):
    world.must_not_miss(lambda: world.mail(diagnostics={"read_source": "local_index"}))
    world.must_not_miss(lambda: world.mail(diagnostics={"read_source": "mail_app"}))


# --- found by the independent review --------------------------------------------------------------

def _address_row(row: str, address: str) -> str:
    return row.replace("\x01Home\x01", f"\x01{address}\x01")


def test_mail_apps_newer_copy_of_a_mailbox_also_linked_to_google_is_noticed(world):
    """While Google's copy is the one shown, the composed caches leave Mail.app's rows out; the Day reads them."""
    address = "pat.rowe@example.test"
    coverage = {**MAIL_COVERAGE, "account_inventory": [{"id": "acct-home", "label": address}], "accounts": [address]}
    old_header = _address_row(header(NOW - 900, "Signed form"), address) + "\n"
    old = _address_row(raw_row(NOW - 900, "Signed form"), address)
    email_tools.configure_external_accounts({address: {}})
    world.mail(old_header, old, coverage=coverage)
    email_tools.cache_external_emails(account=address, headers=old_header, raw=old)
    new_header = _address_row(header(NOW - 30, "Urgent lease question"), address) + "\n"
    new = _address_row(raw_row(NOW - 30, "Urgent lease question"), address)
    world.must_notice(lambda: world.mail(new_header + old_header, new + old, coverage=coverage),
                      shown="Urgent lease question")


def test_a_source_turning_unreadable_or_saying_why_is_noticed(world):
    def notes(reason, kind):
        return lambda: world.post("/assistant/sync/notes", {"raw": "", "diagnostics": {
            "available": False, "reason": reason, "reason_kind": kind, "snapshot_started_at": world.stamp("notes")}})
    world.must_notice(notes("timed out", ""))
    world.must_notice(notes("Notes automation is off", "automation_denied"))
    world.mail(diagnostics={"available": False, "reason": "Mail is busy"})
    world.must_notice(lambda: world.mail(diagnostics={"available": False, "reason": "Mail is closed"}))
    world.calendar(event(), diagnostics={"authorized": False, "reason": "off"})
    world.must_notice(lambda: world.calendar(diagnostics={"authorized": False, "reason": "other words"}))


def test_a_suggested_slot_that_has_started_is_noticed(world):
    world.held.save_state(as_of=NOW, timezone=ZONE, accounts=["me"], todos=[], threads=[], cards=[
        {"id": "c1", "title": "Hold time", "account": "me", "sources": [],
         "action": {"method": "block_time", "slot": {"start": NOW + 60, "end": NOW + 1860}}}])
    marker, _ = world.settled()
    world.tick(59)
    assert world.changed(marker) is False
    world.tick(2)
    assert world.changed(marker) is True


def test_suggestions_removed_again_as_one_group_are_noticed(world):
    world.texts("\n".join(text_line(NOW - 600 + 100 * n, name, ASK, chat=n + 1)
                          for n, name in enumerate(("Ann Example", "Bo Sample", "Cy Third"))))
    ids = [item["id"] for item in world.build()["workspace"]["attention"]]
    world.store.remove_suggestions(ids[:1])
    world.store.remove_suggestions(ids[1:2])
    world.must_notice(lambda: world.store.remove_suggestions(ids[:2]))


def test_a_disconnected_accounts_mail_is_not_kept_by_the_check(world):
    address = "pat.rowe@example.test"
    email_tools.configure_external_accounts({address: {}})
    email_tools.cache_external_emails(account=address, headers=header(NOW - 60, "Bill") + "\n",
                                      folders="made-up folder mail", junk="made-up junk mail")
    marker, _ = world.settled()
    assert any(address in name for name in day_changes._texts)
    email_tools.configure_external_accounts({})
    assert world.changed(marker) is True
    assert not any(address in name for name in day_changes._texts)
