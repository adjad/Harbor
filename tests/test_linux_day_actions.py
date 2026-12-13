"""Cancel on a Day reminder, the held day, and the card refresh, ignored list and Study actions."""
from __future__ import annotations

import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harbor_shell.logic.day_actions import (  # noqa: E402
    DayCards, DayPlanHold, DayReminderCancel, IgnoredCaught, NoReply, ReminderCancelFlow, SchoolActions,
    StudyBlockAdds, StudySlideRef)
from harbor_shell.logic.day_study import (  # noqa: E402
    BlockOperation, SchoolPage, StudyBriefCardOpen, StudyBriefCardReview)
from linux_vectors import run  # noqa: E402


class Stored(NamedTuple):
    cache: Dict[str, int]
    order: List[str]


def plan_store(plan: int, key: str, cache: Dict[str, int], order: List[str]) -> Stored:
    out = DayPlanHold.store(plan, key, cache, order)
    return Stored(out, order)


PORTS = {
    "DayReminderCancel.isCancellable": DayReminderCancel.is_cancellable,
    "DayReminderCancel.failure": DayReminderCancel.failure,
    "DayReminderCancel.store": DayReminderCancel.store,
    "DayReminderCancel.question": DayReminderCancel.question,
    "DayReminderCancel.doneHelp": DayReminderCancel.done_help,
    "DayReminderCancel.opensRemindersApp": DayReminderCancel.opens_reminders_app,
    "DayReminderCancel.noReply": DayReminderCancel.no_reply,
    "DayPlanHold.key": DayPlanHold.key,
    "DayPlanHold.pick": DayPlanHold.pick,
    "DayPlanHold.store": plan_store,
}

# The Mac names its reminders app; here they are the person's reminders.
LINUX_WORDS = {
    "Delete from Reminders?": "Delete from your reminders?",
    "Reminders didn't confirm the delete": "Your reminders didn't confirm the delete",
    "Check it off in Reminders": "Check it off in your reminders",
    "Check Reminders.": "Check your reminders.",
}


def test_vectors_match_the_app():
    assert run("notch_day", dict(PORTS), types=("DayReminderCancel", "DayPlanHold"), linux_words=LINUX_WORDS) > 40


class FakeApi:
    """The shell's api: post(path, body, done), done(status, json) once. Replies wait until released."""

    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.pending: List[Any] = []

    def post(self, path: str, body: Any, done) -> None:
        self.calls.append((path, body))
        self.pending.append(done)

    def reply(self, status: int, body: Any = None) -> None:
        self.pending.pop(0)(status, body)


def test_send_confirms_a_delete_and_posts_to_the_cancel_route():
    api, got = FakeApi(), []
    DayReminderCancel.send(api, "reminders:abc", "Call", 1_800_000_000.0, "Reminders", got.append)
    assert api.calls == [("/assistant/needs_you/reminders:abc/cancel", {"title": "Call", "due_ts": 1_800_000_000.0})]
    assert got == []
    api.reply(200, {"ok": True})
    assert got == [None]


def test_send_reports_a_refusal_with_its_detail_and_a_missing_reply_as_uncertain():
    api, got = FakeApi(), []
    DayReminderCancel.send(api, "reminders:a", "T", 1.0, "Reminders", got.append)
    api.reply(409, {"detail": "That reminder changed; nothing was cancelled."})
    DayReminderCancel.send(api, "reminders:a", "T", 1.0, "Reminders", got.append)
    api.reply(500, None)
    DayReminderCancel.send(api, "reminders:a", "T", 1.0, "Google Tasks", got.append)
    api.reply(0, None)
    assert got[0] == NoReply("That reminder changed; nothing was cancelled.", False)
    assert got[1] == NoReply("Your reminders didn't confirm the delete (500).", False)
    assert got[2] == NoReply("Harbor didn't hear back, so it may or may not be deleted. Check Google Tasks.", True)


def test_the_words_name_no_mac_app():
    for reason, backend in (("", None), ("", "google_tasks")):
        for text in (DayReminderCancel.question(reason, backend), DayReminderCancel.done_help(reason, backend)):
            assert "Reminders" not in text and "Mac" not in text
    assert DayReminderCancel.no_reply(None, "Reminders").message.endswith("Check your reminders.")
    assert "Reminders" not in DayReminderCancel.failure_of(500, None)


def test_cancel_flow_is_one_question_and_one_delete_at_a_time():
    api = FakeApi()
    flow, spoken, refreshes, ended = ReminderCancelFlow(), [], [], []

    def refresh(done) -> None:
        refreshes.append(1)
        done()

    assert flow.can_start(False) and not flow.can_start(True)
    flow.ask("reminders:a")
    assert flow.asking == "reminders:a"
    assert flow.confirm(api, "reminders:a", "Call", 5.0, "Reminders", refresh, spoken.append, lambda: ended.append(1))
    assert flow.busy == "reminders:a" and not flow.can_start(False)
    assert not flow.confirm(api, "reminders:b", "Other", 5.0, "Reminders", refresh, spoken.append, lambda: None)
    assert len(api.calls) == 1
    api.reply(0)  # no reply: uncertain, so the day is read again, and the failure stays
    assert flow.busy is None and flow.asking is None and refreshes == [1] and ended == [1]
    assert spoken == ["Delete of Call unconfirmed. Harbor didn't hear back, so it may or may not be deleted. Check your reminders."]
    assert "reminders:a" in flow.failed
    flow.ask("reminders:a")
    assert flow.failed == {}
    assert flow.confirm(api, "reminders:a", "Call", 5.0, "Reminders", refresh, spoken.append, lambda: ended.append(2))
    api.reply(409, {"detail": "Changed."})  # a refusal: nothing was deleted, no re-read
    assert refreshes == [1] and spoken[-1] == "Not cancelled: Changed." and ended == [1, 2]
    assert flow.confirm(api, "reminders:a", "Call", 5.0, "Reminders", refresh, spoken.append, lambda: ended.append(3))
    api.reply(200, {})
    assert refreshes == [1, 1] and ended == [1, 2, 3]
    assert not flow.confirm(api, "reminders:c", "No due", None, "Reminders", refresh, spoken.append, lambda: None)


def test_day_cards_single_flight_and_once_a_minute():
    started: List[Any] = []
    names: List[str] = []

    def source(name: str):
        def run_it(done) -> None:
            names.append(name)
            started.append(done)
        return run_it

    cards = DayCards([source("attention"), source("stale")])
    finished: List[str] = []
    cards.refresh(now=100.0, done=lambda: finished.append("first"))
    cards.refresh(now=101.0, done=lambda: finished.append("joined"))  # inside a minute, in flight: joins
    assert names == ["attention"]
    started.pop(0)()
    started.pop(0)()
    assert names == ["attention", "stale"] and finished == ["first", "joined"]
    cards.refresh(now=130.0, done=lambda: finished.append("skipped"))  # under a minute since the last read
    assert finished[-1] == "skipped" and names == ["attention", "stale"]
    # A forced call during a read asks for exactly one more read, however many ask.
    cards.refresh(force=True, now=131.0, done=lambda: finished.append("a"))
    cards.refresh(force=True, now=131.5, done=lambda: finished.append("b"))
    cards.refresh(force=True, now=131.6)
    started.pop(0)()
    started.pop(0)()
    assert names[-1] == "attention" and finished[-1] == "skipped"  # the one more read has begun
    started.pop(0)()
    started.pop(0)()
    assert names[-1] == "stale" and finished[-2:] == ["a", "b"] and not started
    cards.refresh(force=True, now=140.0)  # a fresh read starts once the last has stopped
    assert names[-1] == "attention"


def test_ignored_caught_keeps_the_newest_200(tmp_path):
    gone = IgnoredCaught(tmp_path / "sub" / "ignored.json", lambda: True)
    gone.add("id0")
    assert gone.load() == {"id0"} and not (tmp_path / "sub").exists(), "a missing folder is never created"
    (tmp_path / "sub").mkdir()
    ignored = IgnoredCaught(tmp_path / "sub" / "ignored.json", lambda: True)
    assert ignored.load() == set()
    for i in range(205):
        ignored.add(f"id{i}")
    ignored.add("id204")
    ignored.add("id10")
    again = IgnoredCaught(tmp_path / "sub" / "ignored.json", lambda: True)
    assert len(again.load()) == 200 and "id10" in again.load() and "id0" not in again.load() and "id204" in again.load()
    assert stat.S_IMODE((tmp_path / "sub" / "ignored.json").stat().st_mode) == 0o600, "owner-only"
    assert [p.name for p in (tmp_path / "sub").iterdir()] == ["ignored.json"], "no temporary file is left"
    memory = IgnoredCaught()
    memory.add("a")
    assert memory.load() == {"a"}
    (tmp_path / "bad.json").write_text("{not json")
    assert IgnoredCaught(tmp_path / "bad.json", lambda: True).load() == set()


class FakeStudy:
    def __init__(self, state=None) -> None:
        self.state = state
        self.log: List[tuple] = []
        self.showing_connector = False
        self.loaded = None

    def open(self, id: str) -> None:
        self.log.append(("open", id))

    def refresh(self, done) -> None:
        self.log.append(("refresh",))
        self.loaded = done

    def make(self, kind: str, course: Any, assignment: Any, topic: Any) -> None:
        self.log.append(("make", kind, course, assignment.id, topic))

    def make_from_pages(self, kind: str, pages: Any, count: int, title: str) -> None:
        self.log.append(("pages", kind, pages, count, title))


class Model:
    tab = "brief"


class Obj:
    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


def test_school_actions():
    model, study = Model(), FakeStudy()
    SchoolActions.run(StudyBriefCardOpen("m1"), model, study)
    assert model.tab == "study" and study.log == [("open", "m1")]
    model.tab = "brief"
    pages = [SchoolPage("s", p) for p in range(1, 50)]
    SchoolActions.run(StudyBriefCardReview(pages, "Limits"), model, study)
    kind, refs, count, title = study.log[-1][1:]
    assert model.tab == "study" and len(refs) == 40 and refs[0] == StudySlideRef("s", 1) and (count, title) == (8, "Limits")
    model.tab = "brief"
    SchoolActions.review([], "x", model, study)
    assert model.tab == "brief"


def test_make_guide_waits_for_study_and_opens_the_key_card_when_it_is_not_ready():
    assignment = Obj(id="a1", course_id="c1")
    state = Obj(assignments=[assignment], connector=Obj(ready=False), course=lambda cid: f"course-{cid}")
    study, model = FakeStudy(), Model()
    SchoolActions.make_guide("a1", model, study)
    assert study.log == [("refresh",)] and model.tab == "study"
    study.state = state
    study.loaded()
    assert study.showing_connector and study.log == [("refresh",)]
    state.connector.ready = True
    SchoolActions.make_guide("a1", model, study)
    assert study.log[-1] == ("make", "guide", "course-c1", "a1", None)
    SchoolActions.make_guide("missing", model, study)
    assert len(study.log) == 2


def test_study_block_adds_tells_its_observers():
    adds = StudyBlockAdds.shared()
    assert StudyBlockAdds.shared() is adds
    seen: List[bool] = []
    adds.observers.append(lambda ledger: seen.append(ledger.route_missing))
    assert adds.update(lambda ledger: ledger.begin(BlockOperation.ADD, "study-block:x")) is True
    assert seen == [False]
