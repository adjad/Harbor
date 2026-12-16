"""Day's old-reminder questions and working-hours offer on Linux (logic/day_stale.py), the same cases as
tests/StaleReminderChecks.swift and tests/UserHoursChecks.swift. The service is a fake."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell.logic.day_stale import (HoursMoveOffer, HoursOfferModel, StaleReminderAsk,  # noqa: E402
                                          StaleRemindersModel)

BOTH = ["keep", "delete"]


class Timer:
    cancelled = False

    def cancel(self):
        self.cancelled = True


class Api:
    """Replies come from `answer(method, path, body)`; None leaves the request waiting."""

    def __init__(self, answer):
        self.answer, self.sent, self.waiting, self.timers = answer, [], [], []

    def later(self, seconds, fn):
        self.timers.append((seconds, fn, Timer()))
        return self.timers[-1][2]

    def _call(self, method, path, body, done):
        self.sent.append(f"{method} {path}")
        reply = self.answer(method, path, body)
        self.waiting.append(done) if reply is None else done(*reply)

    def get(self, path, body=None, done=None):
        self._call("GET", path, body, done)

    def post(self, path, body=None, done=None):
        self._call("POST", path, body, done)


def asks(*rows):
    return {"asks": [{"title": "Old errand", "actions": BOTH, **r} for r in rows]}


def service(listed, outcome):
    """A service holding `listed` ids; `outcome` is what a delete answers."""
    def answer(_method, path, body):
        if path.endswith("/keep"):
            listed.remove(body["source_id"])
            return 200, {"ok": True}
        if path.endswith("/delete"):
            if outcome[0] == 200:
                listed.remove(body["source_id"])
            return None if outcome[0] is None else (outcome[0], {"detail": outcome[1]})
        return 200, asks(*({"source_id": i} for i in listed))
    return Api(answer)


def test_the_reply_and_row_details():
    rows = StaleReminderAsk.parse(asks(
        {"source_id": "r1", "context": "Errands", "age_days": 9}, {"source_id": "r2", "age_days": 1},
        {"source_id": ""}, {"source_id": "r3", "actions": ["keep"]},
        {"source_id": "o1", "reason": "overdue", "context": "Home", "age_days": 8},
        {"source_id": "o2", "reason": "overdue"}, {"source_id": "u1"},
        {"source_id": "p1", "reason": "overdue", "age_days": 5, "passed_date": "10/30", "context": "School"},
        {"source_id": "p2", "age_days": 9, "passed_date": None}))
    assert [(a.source_id, a.detail) for a in rows] == [
        ("r1", "Added 9 days ago · Errands"), ("r2", "Added 1 day ago"), ("o1", "8 days overdue · Home"),
        ("o2", "Overdue"), ("u1", "No date"), ("p1", "10/30 has passed · School"), ("p2", "Added 9 days ago")]
    assert StaleReminderAsk.parse({"detail": "x"}) is None
    assert StaleReminderAsk.parse(None) is None


def test_an_uncertain_delete_stays_and_cannot_be_sent_twice():
    api = service(["r1", "r2"], [409, "It isn't known whether it was deleted."])
    model = StaleRemindersModel(api, api.later)
    model.refresh()
    model.delete(model.asks[0])
    assert model.failures == {"r1": "It isn't known whether it was deleted."} and len(model.asks) == 2
    count = len(api.sent)
    model.delete(model.asks[0])
    assert len(api.sent) == count and model.answering is None
    model.keep(model.asks[0])
    assert [a.source_id for a in model.asks] == ["r2"] and not model.failures


def test_no_reply_to_a_delete_is_unknown():
    api = service(["r1"], [None])
    model = StaleRemindersModel(api, api.later)
    model.refresh()
    model.delete(model.asks[0])
    assert model.answering == "r1"
    count = len(api.sent)
    model.keep(model.asks[0])
    assert len(api.sent) == count, "a second answer waits for the first"
    seconds, expire, _ = api.timers[-1]
    expire()
    assert seconds == 30 and "may or may not be deleted" in model.failures["r1"]
    assert model.delete_blocked == {"r1"} and model.answering is None
    api.waiting[0](200, {"ok": True})
    assert len(model.asks) == 1, "an answer after giving up changes nothing"


def test_a_confirmed_delete_removes_the_row_and_a_404_says_so():
    outcome = [200, ""]
    api = service(["r1", "r2"], outcome)
    model = StaleRemindersModel(api, api.later)
    model.refresh()
    model.delete(model.asks[0])
    assert [a.source_id for a in model.asks] == ["r2"] and model.answering is None
    outcome[:] = [404, "Gone."]
    model.delete(model.asks[0])
    assert model.failures == {"r2": "Gone."} and model.delete_blocked == {"r2"}


def test_keep_all_stops_at_the_first_failure():
    def answer(_method, path, body):
        if path.endswith("/keep"):
            return (500, None) if body["source_id"] == "r2" else (200, {})
        return 200, asks(*({"source_id": i} for i in ("r2", "r3")))
    api = Api(answer)
    model = StaleRemindersModel(api, api.later)
    model.asks = StaleReminderAsk.parse(asks(*({"source_id": i} for i in ("r1", "r2", "r3"))))
    finished = []
    model.keep_all(lambda: finished.append(True))
    assert finished == [True] and model.failures == {"r2": "Couldn't keep it. Try again."}
    assert sum("keep" in s for s in api.sent) == 2


def test_a_failed_read_keeps_what_was_shown():
    api = Api(lambda *_: (0, None))
    model = StaleRemindersModel(api, api.later)
    model.asks = StaleReminderAsk.parse(asks({"source_id": "r1"}))
    model.refresh()
    assert len(model.asks) == 1


def test_failures_never_claim_a_delete_did_not_happen():
    unknown = "Harbor couldn't confirm whether it was deleted. Check your reminders before trying again."
    assert StaleReminderAsk.failure(500, "Server error", True) == unknown
    assert StaleReminderAsk.failure(409, None, True) == unknown
    assert StaleReminderAsk.failure(500, None, False) == "Couldn't keep it. Try again."


OFFER = {"id": "abc", "title": "Thesis\n“review”", "source_id": "EK-1", "when_ts": 1000.0, "duration_minutes": 45,
         "side": "after", "slot": {"start_ts": 2000.0, "label": "Tue 9:00 AM"}}


def test_the_move_offer_is_parsed_strictly_and_names_the_event():
    offer = HoursMoveOffer.from_json(OFFER)
    assert offer.line("7:30 PM") == \
        "“Thesis 'review'” is at 7:30 PM, after your working hours. Tue 9:00 AM is free."
    assert offer.move_request(lambda t: "Tuesday, Nov 10" if t == 2000 else "Monday, Nov 9",
                              lambda t: "9:00 AM" if t == 2000 else "7:30 PM") == \
        ("Move this calendar event to Tuesday, Nov 10 at 9:00 AM, keeping it 45 minutes: "
         "“Thesis 'review'” on Monday, Nov 9 at 7:30 PM [calendar event EK-1]")
    assert HoursMoveOffer.from_json({**OFFER, "slot": {}}) is None
    assert HoursMoveOffer.from_json({k: v for k, v in OFFER.items() if k != "source_id"}) is None
    assert HoursMoveOffer.from_json({**OFFER, "side": "before"}).is_before


def test_an_answered_offer_never_comes_back_and_reads_are_spaced():
    clock = [0.0]
    api = Api(lambda _m, path, _b: (200, {"offer": OFFER}) if path.endswith("/offer") else (200, {}))
    model = HoursOfferModel(api, lambda: clock[0], api.later, lambda: "UTC")
    model.refresh()
    model.refresh()
    assert model.offer.id == "abc" and api.sent == ["POST /assistant/hours/offer"]
    model.keep()
    assert model.offer is None and api.sent[-1] == "POST /assistant/hours/offer/abc/dismiss"
    clock[0] = 900
    model.refresh()
    assert model.offer is None and len(api.sent) == 3


def test_a_service_still_starting_is_asked_again():
    replies = [(0, None), (200, {"offer": OFFER})]
    api = Api(lambda *_: replies.pop(0))
    model = HoursOfferModel(api, lambda: 0.0, api.later, lambda: "UTC")
    model.refresh()
    assert model.offer is None
    model.refresh()
    assert model.offer is not None
