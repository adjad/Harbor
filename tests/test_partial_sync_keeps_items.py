"""A partial or failed read never deletes events it did not read. Scratch store, invented events."""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_scratch = tempfile.TemporaryDirectory(prefix="harbor-partial-sync-")
os.environ["HARBOR_HOME"] = _scratch.name

from service import gmail_source as G
from service import google_calendar_source as C
from service.assistant.store import AssistantStore

ACCOUNT = "pat@example.test"
SOON = time.time() + 3 * 3600


def event(sid, title, hours, context, account="iCloud"):
    return {"source_id": sid, "kind": "meeting", "title": title, "when_ts": SOON + hours * 3600,
            "context": context, "account": account}


WORK = event("ek-work", "Design review", 0, "Work")
HOME = event("ek-home", "Dentist", 2, "Home")
SHARED = event("ek-shared", "Book club", 4, "Home", account="Google")


def full(started):
    return {"authorized": True, "snapshot_started_at": started}


def partial(started, *calendars):
    return {**full(started), "partial": True,
            "reported_calendars": [{"context": c, "account": a} for c, a in calendars]}


class PartialCalendarSync(unittest.TestCase):
    def setUp(self):
        root = Path(_scratch.name) / self._testMethodName
        root.mkdir(parents=True, exist_ok=True)
        self.store = AssistantStore(root / "assistant.db")
        self.started = time.time() - 60
        self.store.sync_source("calendar", [WORK, HOME, SHARED], diagnostics=full(self.started))
        self.ids = {r["title"]: r["id"] for r in self.rows()}
        for cid in self.ids.values():
            self.store.mark_notified(cid, "soon")

    def sync(self, items, diagnostics):
        self.started += 1
        diagnostics["snapshot_started_at"] = self.started
        return self.store.sync_source("calendar", items, diagnostics=diagnostics)

    def rows(self):
        with self.store.transaction(write=False) as db:
            return [dict(r) for r in db.execute(
                "SELECT id, title, context, account FROM commitments WHERE source='calendar' ORDER BY when_ts")]

    def notified(self, cid):
        with self.store.transaction(write=False) as db:
            return [r[0] for r in db.execute("SELECT stage FROM notify_log WHERE commitment_id=?", (cid,))]

    def test_a_partial_report_keeps_the_calendars_it_did_not_read(self):
        # Just after wake only Work has loaded: Home's events are unknown, not gone.
        self.sync([WORK], partial(0, ("Work", "iCloud")))
        self.assertEqual([r["title"] for r in self.rows()], ["Design review", "Dentist", "Book club"])
        for title in ("Dentist", "Book club"):
            self.assertEqual(self.notified(self.ids[title]), ["soon"], "its alert history stays")

    def test_a_same_named_calendar_in_another_account_is_not_covered(self):
        self.sync([WORK, HOME], partial(0, ("Work", "iCloud"), ("Home", "iCloud")))
        self.assertIn("Book club", [r["title"] for r in self.rows()], "Home on Google did not report")

    def test_an_event_deleted_from_a_calendar_that_reported_still_goes(self):
        self.sync([WORK], partial(0, ("Work", "iCloud"), ("Home", "iCloud")))
        titles = [r["title"] for r in self.rows()]
        self.assertNotIn("Dentist", titles)
        self.assertIn("Book club", titles)
        self.assertEqual(self.notified(self.ids["Dentist"]), [])

    def test_partial_with_no_calendar_list_deletes_nothing(self):
        self.sync([], {"authorized": True, "partial": True})
        self.assertEqual(len(self.rows()), 3)

    def test_a_full_report_still_deletes_a_removed_event(self):
        self.sync([WORK, SHARED], full(0))
        self.assertEqual([r["title"] for r in self.rows()], ["Design review", "Book club"])
        self.assertEqual(self.notified(self.ids["Dentist"]), [])
        self.assertEqual(self.notified(self.ids["Design review"]), ["soon"], "a kept row keeps its history")


class FailedGoogleMerge(unittest.TestCase):
    def setUp(self):
        root = Path(_scratch.name) / self._testMethodName
        root.mkdir(parents=True, exist_ok=True)
        self.store = AssistantStore(root / "assistant.db")
        self.enterContext(patch.object(C, "_store_override", self.store))
        self.accounts = {ACCOUNT: {"client_id": "synthetic", "refresh_token": "invented"}}
        self.enterContext(patch.object(G, "connected_accounts", lambda cfg=None: dict(self.accounts)))
        prefix = f"gcal:{ACCOUNT}:"
        C.store_events(ACCOUNT, [
            {"source_id": prefix + "standup", "kind": "meeting", "title": "Standup", "when_ts": SOON},
            {"source_id": prefix + "lunch", "kind": "meeting", "title": "Team lunch", "when_ts": SOON + 7200},
        ], self.store)

    def google_titles(self):
        with self.store.transaction(write=False) as db:
            return sorted(r[0] for r in db.execute(
                "SELECT title FROM commitments WHERE source='calendar' AND source_id LIKE 'gcal:%'"))

    def native_sync(self):
        native = [event("ek-1", "Dentist", 1, "Home")]
        self.store.sync_source("calendar", C.merge_native_items(native),
                               diagnostics={"authorized": True, "snapshot_started_at": time.time()})

    def test_a_failed_merge_keeps_the_google_rows(self):
        def broken(cfg=None):
            raise OSError("account list unreadable")
        with patch.object(G, "connected_accounts", broken):
            self.native_sync()
        self.assertEqual(self.google_titles(), ["Standup", "Team lunch"])

    def test_a_good_merge_is_unchanged(self):
        self.native_sync()
        self.assertEqual(self.google_titles(), ["Standup", "Team lunch"])
        self.accounts.clear()
        self.native_sync()
        self.assertEqual(self.google_titles(), [], "a disconnected account's rows still go on a good merge")


if __name__ == "__main__":
    unittest.main()
