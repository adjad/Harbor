"""The check-in card and the one-tap Cancel with its Undo window.

The stateless Cancel logic is held to what the app answered (CheckInCancelChecks, vector file
"checkin_cancel"); the Undo queue and the model are driven here with a fake clock and a fake api,
asserting what CheckInCancelChecks asserts of the Swift queue and what the model's comments promise."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harbor_shell.logic import day_checkin  # noqa: E402
from harbor_shell.logic.day_checkin import (CancelFailure, CheckInCancel, CheckInCancelQueue, CheckInCard,  # noqa: E402
                                            CheckInEvent, CheckInModel, CheckInTask, CheckInText, Failure, GoalPulse,
                                            MoveSlot, PendingCancel, calendar_event, day_label, describe_event,
                                            goal_pulse_line, move_request, other_time_disabled, plain_title)
from linux_vectors import load, reword, run  # noqa: E402


# -- vectors ------------------------------------------------------------------------------------

def is_uncertain(self_: Failure) -> bool:
    return self_.is_uncertain


def can_retry(self_: Failure) -> bool:
    return self_.can_retry


PORTS = {
    "CheckInCancel.undoLabel": CheckInCancel.undo_label,
    "CheckInCancel.doneLabel": CheckInCancel.done_label,
    "CheckInCancel.blockedReason": CheckInCancel.blocked_reason,
    "CheckInCancel.blockedControl": CheckInCancel.blocked_control,
    "CheckInCancel.menuEntries": CheckInCancel.menu_entries,
    "CheckInCancel.reconcilesTimeline": CheckInCancel.reconciles_timeline,
    "CheckInCancel.cancelLabel": CheckInCancel.cancel_label,
    "CheckInCancel.requestBody": CheckInCancel.request_body,
    "CheckInCancel.failure": CheckInCancel.failure,
    "CheckInCancel.changed": CheckInCancel.changed,
    "CheckInCancel.notifiedCount": CheckInCancel.notified_count,
    "CheckInCancel.Failure.isUncertain": is_uncertain,
    "CheckInCancel.Failure.canRetry": can_retry,
}

# The Mac's words for its Calendar app, in a computer's.
LINUX_WORDS = {
    "cancel it in Calendar.": "cancel it in your calendar.",
    "Check Calendar before trying again.": "Check your calendar before trying again.",
    "Check Calendar: it may": "Check your calendar: it may",
}


def test_vectors_match_the_app():
    assert run("checkin_cancel", PORTS, linux_words=LINUX_WORDS) > 80


BANNED = re.compile(r"\bMac\b|macOS|notch|System Settings|⌘|\bCalendar\b|Apple")


def test_nothing_the_cancel_says_names_an_app():
    strings: list[str] = []

    def walk(v):
        if isinstance(v, str):
            strings.append(v)
        elif isinstance(v, list):
            for i in v:
                walk(i)
        elif isinstance(v, dict):
            for i in v.values():
                walk(i)

    for case in load("checkin_cancel"):
        walk(reword(case["result"], LINUX_WORDS))
    assert strings and not [s for s in strings if BANNED.search(s)]
    texts = [v for k, v in vars(CheckInText).items() if isinstance(v, str) and not k.startswith("_")]
    assert len(texts) > 30 and not [t for t in texts if BANNED.search(t)]


def test_the_constants_the_checks_compare():
    assert CheckInCancel.UNDO_WINDOW == 5, "the user confirmed a 5-second Undo"
    assert CheckInCancel.REQUEST_TIMEOUT >= 60, "the service may wait 8 s + 45 s before answering"
    assert CheckInCancel.blocked_reason("").count("calendar") == 1


# -- the Undo queue (CheckInCancelChecks.queueChecks) ------------------------------------------------

class FakeTimer:
    def __init__(self, seconds, fn, due):
        self.seconds, self.fn, self.due, self.cancelled = seconds, fn, due, False

    def cancel(self):
        self.cancelled = True

    def fire(self):
        """Fires even a cancelled one: a timer that was ending while Undo landed."""
        self.fn()


class FakeClock:
    def __init__(self):
        self.t = 1_000.0
        self.timers: list[FakeTimer] = []

    def now(self):
        return self.t

    def later(self, seconds, fn):
        timer = FakeTimer(seconds, fn, self.t + seconds)
        self.timers.append(timer)
        return timer

    def advance(self, seconds):
        """Moves time on and fires what is due and was not cancelled, as a real timer would."""
        self.t += seconds
        for timer in sorted(self.timers, key=lambda t: t.due):
            if timer.due <= self.t and not timer.cancelled and timer not in self.fired:
                self.fired.append(timer)
                timer.fire()

    fired: list[FakeTimer] = []

    def __post_init__(self):
        pass


def clock() -> FakeClock:
    c = FakeClock()
    c.fired = []
    return c


class Harness:
    """Drives the queue with timers the test fires."""

    def __init__(self, hold_commits=False):
        self.clock = clock()
        self.committed: list[str] = []
        self.in_flight_seen: list[str] = []
        self.changes = 0
        self.held: dict[str, object] = {}
        self.hold_commits = hold_commits
        self.by_id: dict[str, list[FakeTimer]] = {}
        self.queue = CheckInCancelQueue(commit=self._commit, later=self._later, window=5, now=self.clock.now)
        self.queue.on_change = self._changed
        self.current = ""

    def _changed(self):
        self.changes += 1

    def _later(self, seconds, fn):
        timer = self.clock.later(seconds, fn)
        self.by_id.setdefault(self.current, []).append(timer)
        return timer

    def _commit(self, id, done):
        self.committed.append(id)
        self.in_flight_seen.extend(sorted(self.queue.in_flight))
        if self.hold_commits:
            self.held[id] = done
        else:
            done()

    def begin(self, id):
        self.current = id
        return self.queue.begin(id)

    def elapse(self, id):
        timers = self.by_id[id]
        timers.pop(0).fire()

    @property
    def slept(self):
        return [t.seconds for t in self.clock.timers]


def test_undo_inside_the_window_sends_nothing():
    h = Harness()
    assert h.queue.is_empty
    assert h.begin("a")
    assert "a" in h.queue.pending and h.queue.is_active("a")
    assert h.slept == [5], "the wait is the full Undo window"
    assert h.queue.undo("a")
    assert "a" not in h.queue.pending and not h.queue.is_active("a")
    assert h.committed == [], "Undo sends nothing"
    h.elapse("a")  # the old timer ending late must not send either
    assert h.committed == [], "a timer that ends after Undo sends nothing"
    assert not h.queue.undo("a"), "nothing left to undo"


def test_two_windows_side_by_side_each_send_once_and_the_first_is_never_hurried():
    h = Harness()
    h.begin("a")  # the first window, undone
    h.queue.undo("a")
    assert h.begin("a")
    assert h.begin("b")
    assert not h.begin("a"), "a second Cancel on a pending row is refused"
    assert h.slept == [5, 5, 5]
    assert h.committed == [], "opening b does not send a"
    h.by_id["a"].pop(0)  # the undone window's timer is not the one that matters
    h.elapse("b")
    assert h.committed == ["b"], "b ran out first; a is still waiting"
    assert h.in_flight_seen == ["b"], "b was in flight while its commit ran"
    assert "a" in h.queue.pending and "b" not in h.queue.pending and not h.queue.is_active("b")
    h.elapse("a")
    assert h.committed == ["b", "a"]
    assert h.queue.is_empty
    assert h.changes > 0, "the model is told about every change"


def test_a_commit_in_flight_blocks_a_new_window_until_it_returns():
    h = Harness(hold_commits=True)
    assert h.begin("c")
    h.elapse("c")
    assert h.committed == ["c"] and "c" in h.queue.in_flight
    assert not h.begin("c"), "no second request while the first is unanswered"
    assert not h.queue.undo("c"), "too late to undo once sent"
    h.held.pop("c")()
    assert h.queue.is_empty, "the id frees once the service answered"
    assert h.begin("c"), "and may be cancelled again after that"
    assert h.queue.undo("c")
    h.elapse("c")  # tidy the undone timer
    assert h.committed == ["c"], "the undone window sent nothing more"


def test_an_old_timer_never_hurries_a_newer_window_for_the_same_id():
    h = Harness()
    h.begin("a")
    h.queue.undo("a")
    assert h.begin("a")  # a fresh window, 5 seconds from now
    h.by_id["a"][0].fire()  # the undone one ends now
    assert h.committed == [] and "a" in h.queue.pending
    h.by_id["a"][1].fire()
    assert h.committed == ["a"]


def test_a_cancelled_timer_is_never_fired_by_a_real_clock():
    h = Harness()
    h.begin("a")
    h.clock.advance(3)
    assert h.queue.undo("a")
    h.clock.advance(10)
    assert h.committed == []
    h.begin("a")
    h.clock.advance(4.9)
    assert h.committed == []
    h.clock.advance(0.2)
    assert h.committed == ["a"]


def test_done_called_twice_cannot_free_a_later_window():
    h = Harness(hold_commits=True)
    h.begin("a")
    h.elapse("a")
    done = h.held.pop("a")
    done()
    assert h.begin("a")
    done()  # a stale second call
    assert h.queue.is_active("a") and "a" in h.queue.pending


def test_a_commit_that_raises_leaves_the_id_in_flight():
    clk = clock()

    def boom(id, done):
        raise RuntimeError("down")

    q = CheckInCancelQueue(commit=boom, later=clk.later)
    q.begin("a")
    with pytest.raises(RuntimeError):
        clk.timers[0].fire()
    assert "a" in q.in_flight and not q.begin("a"), "a request that may have gone out is never sent again"


def test_the_start_time_is_the_one_given_or_now():
    clk = clock()
    q = CheckInCancelQueue(commit=lambda i, d: d(), later=clk.later, now=clk.now)
    q.begin("a")
    q.begin("b", now=42.0)
    assert q.pending["a"].started_at == 1000.0 and q.pending["b"].started_at == 42.0


# -- the card's types -------------------------------------------------------------------------------

def row(**over):
    base = {"id": "e1", "title": "Sync", "when_ts": 1_900_000_000, "end_ts": 1_900_003_600, "all_day": False,
            "source_id": "cal-1", "invitee_count": 2, "organizer_is_user": True, "calendar_writable": True,
            "cancel_blocked": "", "move_blocked": ""}
    base.update(over)
    return base


def test_event_rows_are_read_leniently():
    e = CheckInEvent.parse(row(), 0)
    assert e is not None and e.can_cancel and e.can_move and e.duration_minutes == 60
    assert CheckInEvent.parse({"id": "x"}, 0) is None, "a title is required"
    assert CheckInEvent.parse({"title": "T"}, 3).id == "event-3"
    old = CheckInEvent.parse({"title": "T", "cancel_blocked": "why"}, 0)
    assert old.move_blocked == "why" and not old.can_move and old.cancel_body is None and old.cancel_reason == "why"
    assert CheckInEvent.parse(row(all_day=True), 0).can_move is False
    assert CheckInEvent.parse(row(calendar_writable=False), 0).can_cancel is False
    assert CheckInEvent.parse(row(invitee_count=None), 0).cancel_body is None, "not synced: no Cancel"
    assert CheckInEvent.parse(row(end_ts=None), 0).duration_minutes == 60
    assert CheckInEvent.parse(row(end_ts=1_900_000_000), 0).duration_minutes == 60
    assert CheckInEvent.parse(row(end_ts=1_900_000_119), 0).duration_minutes == 1, "the minutes cut off, not rounded"
    assert CheckInEvent.parse(row(move_blocked="x"), 0).can_move is False
    assert CheckInEvent.parse(row(cancel_blocked="x", move_blocked=""), 0).can_move is True


def test_tasks_slots_and_pulses():
    assert CheckInTask.parse({"id": "t", "title": "A", "carried_from": "Mon"}) == CheckInTask("t", "A", "Mon")
    assert CheckInTask.parse({"id": "", "title": "A"}) is None and CheckInTask.parse({"id": "t"}) is None
    slot = MoveSlot.parse({"start_ts": 5, "end_ts": 6, "label": "Tue 9 AM"})
    assert slot == MoveSlot(5.0, 6.0, "", "Tue 9 AM", "") and slot.id == 5.0
    assert MoveSlot.parse({"start_ts": 5, "label": "x"}) is None
    assert GoalPulse.parse({"goal": "Ship it", "status": "behind"}) == GoalPulse("Ship it", "behind")
    assert GoalPulse.parse({"goal": ""}) is None and GoalPulse.parse("x") is None and GoalPulse.parse(None) is None
    assert goal_pulse_line(GoalPulse("g", "behind")) == "You said behind last time."
    assert goal_pulse_line(GoalPulse("g", None)) == "On track?"


def card_json(day="2031-03-04", **over):
    base = {"day": day, "due": True, "completed": False, "planned": 3, "done": 1,
            "tasks": [{"id": "t1", "title": "Write", "carried_from": None}],
            "tomorrow": {"day": "2031-03-05", "events": [row()]}, "goal_pulse": {"goal": "Ship", "status": None}, "first": False}
    base.update(over)
    return base


def test_the_card_reads_and_words_itself():
    card = CheckInCard.parse(card_json())
    assert card is not None and card.day == "2031-03-04" and card.tomorrow_day == "2031-03-05"
    assert len(card.tasks) == 1 and len(card.events) == 1 and card.goal_pulse == GoalPulse("Ship", None)
    assert card.headline == "You planned 3 things today, 1 done." and card.shows_check_in and not card.tasks_settled
    assert CheckInCard.parse({"due": True}) is None
    plain = CheckInCard.parse({"day": "d"})
    assert plain == CheckInCard(day="d") and plain.headline == "" and not plain.shows_check_in
    one = CheckInCard.parse(card_json(planned=1, done=0))
    assert one.headline == "You planned 1 thing today."
    assert one.settled_footer == "That's the day. Anything you moved is on tomorrow's plan."
    assert CheckInCard(day="d").settled_footer == "Keep leaves an event as it is."
    assert not CheckInCard.parse(card_json(completed=True)).shows_check_in
    assert not CheckInCard.parse(card_json(due=False)).shows_check_in
    # An event row that can't be read keeps its place in the numbering of the ones after it.
    odd = CheckInCard.parse(card_json(tomorrow={"day": "d", "events": [{"id": "x"}, {"title": "Second"}]}))
    assert [e.id for e in odd.events] == ["event-1"]
    assert CheckInCard.parse(card_json(tasks="no", tomorrow="no")).tasks == []
    assert CheckInCard.FIRST_EXPLANATION.startswith("Each evening Harbor asks")


def test_titles_are_flattened_and_cut():
    assert plain_title("  A\n“B” \"C\"\t D ") == "A 'B' 'C' D"
    assert plain_title("x" * 80) == "x" * 80
    assert plain_title("x" * 81) == "x" * 79 + "…"
    assert plain_title("\U0001F469‍\U0001F4BB" * 81) == "\U0001F469‍\U0001F4BB" * 79 + "…"


def test_a_timeline_block_becomes_an_event_only_when_the_service_described_it():
    block = SimpleNamespace(kind="calendar", id="b1", title="Sync", start=5.0, end=6.0, all_day=None, source_id="c",
                            invitee_count=0, organizer_is_user=True, calendar_writable=True, cancel_blocked="",
                            move_blocked=None)
    e = calendar_event(block)
    assert e == CheckInEvent("b1", "Sync", 5.0, 6.0, False, "c", 0, True, True, "", "")
    assert calendar_event(SimpleNamespace(**{**vars(block), "cancel_blocked": None})) is None
    assert calendar_event(SimpleNamespace(**{**vars(block), "kind": "task"})) is None
    assert calendar_event(SimpleNamespace(**{**vars(block), "cancel_blocked": "why", "move_blocked": None})).move_blocked == "why"


def test_the_move_request_names_the_event_for_the_agent():
    clock_ = lambda ts: "9:00 AM"
    e = CheckInEvent.parse(row(title="Sync \"A\"\nB"), 0)
    label = lambda ts: day_label(ts, "UTC")
    assert day_label(1_900_000_000, "UTC") == "Sunday, Mar 17"
    assert day_label(1_900_000_000, "Pacific/Auckland") == "Monday, Mar 18"
    assert describe_event(e, label, clock_) == "“Sync 'A' B” on Sunday, Mar 17 at 9:00 AM [calendar event cal-1]"
    allday = CheckInEvent.parse(row(all_day=True, source_id=None), 0)
    assert describe_event(allday, label, clock_).endswith("(all day) [calendar event e1]")
    assert move_request(e, 1_900_090_000, label, clock_) == (
        "Move this calendar event to Monday, Mar 18 at 9:00 AM, keeping it 60 minutes: " + describe_event(e, label, clock_))
    assert other_time_disabled(e, 1_900_000_059) and not other_time_disabled(e, 1_900_000_060)


def test_the_undo_bar_and_its_countdown():
    e = CheckInEvent.parse(row(invitee_count=3), 0)
    assert CheckInText.undo_bar(e) == "Cancelled · its 3 invitees will be notified ·"
    assert CheckInText.undo_bar(CheckInEvent.parse(row(invitee_count=None), 0)) == "Cancelled ·"
    assert CheckInText.undo_accessibility(e) == "Undo cancelling “Sync”; 5 seconds"
    assert CheckInText.countdown_left(100, 100) == 1 and CheckInText.countdown_left(100, 102.5) == 0.5
    assert CheckInText.countdown_left(100, 200) == 0
    assert CheckInText.event_time(CheckInEvent.parse(row(all_day=True), 0), str) == "All day"
    assert CheckInText.event_time(e, lambda t: "9 AM") == "9 AM"
    assert CheckInText.decline_accessibility(e).startswith("Decline in your calendar. ")


# -- the model ----------------------------------------------------------------------------------------

class Call:
    def __init__(self, method, path, body, done):
        self.method, self.path, self.body, self.done = method, path, body, done
        self.answered = False


class FakeApi:
    def __init__(self):
        self.calls: list[Call] = []

    def get(self, path, body, done):
        self.calls.append(Call("GET", path, body, done))

    def post(self, path, body, done):
        self.calls.append(Call("POST", path, body, done))

    def delete(self, path, body, done):
        self.calls.append(Call("DELETE", path, body, done))

    def sent(self, method, path):
        return [c for c in self.calls if c.method == method and c.path == path]

    def answer(self, call, status, json=None):
        assert not call.answered, "answered twice"
        call.answered = True
        call.done(status, json)


class Rig:
    def __init__(self):
        self.clock = clock()
        self.api = FakeApi()
        self.changes = 0
        self.said: list[str] = []
        self.model = CheckInModel(self.api, self.clock.now, self.clock.later, changed=self.bump, announce=self.said.append)

    def bump(self):
        self.changes += 1

    def loaded(self, **over):
        self.model.load("2031-03-04", "Europe/Lisbon")
        call = self.api.calls[-1]
        self.api.answer(call, 200, card_json(**over))
        return self.model

    def cancels(self):
        return self.api.sent("POST", "assistant/checkin/cancel_event")


def event(**over):
    return CheckInEvent.parse(row(**over), 0)


def test_load_reads_the_card_and_resets_a_new_days_answers():
    rig = Rig()
    m = rig.loaded()
    call = rig.api.calls[0]
    assert (call.method, call.path, call.body) == ("GET", "assistant/checkin", {"day": "2031-03-04", "timezone": "Europe/Lisbon"})
    assert m.card.day == "2031-03-04" and m.error == "" and rig.changes > 0
    m.kept.add("e1")
    m.goal_answered = True
    m.cancelled["x"] = "done"
    m.load("2031-03-05", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 200, card_json(day="2031-03-05"))
    assert m.kept == set() and not m.goal_answered and m.cancelled == {}
    # An answer that is not a card changes nothing.
    m.load("2031-03-05", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 500, {"detail": "x"})
    m.load("2031-03-05", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 200, {"no": "day"})
    m.load("2031-03-05", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 0, None)
    assert m.card.day == "2031-03-05"


def test_cancel_waits_out_the_window_then_sends_once_then_reloads():
    rig = Rig()
    m = rig.loaded()
    ev = m.card.events[0]
    m.begin_cancel(ev, "Europe/Lisbon")
    assert "e1" in m.pending_cancels and m.has_card_cancel_activity and m.shows_section("2031-03-04")
    assert m.pending_cancels["e1"].started_at == rig.clock.now() and m.cancel_from_card == {"e1": True}
    rig.clock.advance(4.9)
    assert rig.cancels() == [], "nothing is sent inside the window"
    m.begin_cancel(ev, "Europe/Lisbon")  # a second tap
    rig.clock.advance(0.2)
    (call,) = rig.cancels()
    assert call.body == {"source_id": "cal-1", "expected_start_ts": 1_900_000_000, "expected_invitees": 2}
    assert "e1" in m.cancelling and "e1" not in m.pending_cancels and m.has_card_cancel_activity
    m.undo_cancel(ev)  # too late
    assert "e1" in m.cancelling
    m.begin_cancel(ev, "Europe/Lisbon")
    assert len(rig.cancels()) == 1, "no second request while the first is unanswered"
    rig.api.answer(call, 200, {"ok": True, "invitee_count": 3})
    assert m.cancelled["e1"] == "“Sync” cancelled · 3 invitees notified"
    assert rig.said == ["“Sync” cancelled · 3 invitees notified"]
    reload = rig.api.calls[-1]
    assert (reload.method, reload.path, reload.body) == ("GET", "assistant/checkin", {"day": "2031-03-04", "timezone": "Europe/Lisbon"})
    assert "e1" in m.cancelling, "in flight until the card has been reloaded"
    rig.api.answer(reload, 200, card_json(tomorrow={"day": "2031-03-05", "events": []}))
    assert m.cancelling == set() and m.cancel_details == {} and m.cancel_queue.is_empty
    assert [l.text for l in m.outcome_lines] == ["“Sync” cancelled · 3 invitees notified"]
    assert len(rig.cancels()) == 1, "sent once"


def test_undo_inside_the_window_sends_nothing_and_clears_the_row():
    rig = Rig()
    m = rig.loaded()
    ev = m.card.events[0]
    m.begin_cancel(ev, "Europe/Lisbon")
    rig.clock.advance(3)
    m.undo_cancel(ev)
    assert m.pending_cancels == {} and m.cancel_details == {} and m.cancel_from_card == {} and not m.has_card_cancel_activity
    rig.clock.advance(60)
    assert rig.cancels() == []
    # And a new window afterwards runs its own full five seconds.
    m.begin_cancel(ev, "Europe/Lisbon")
    rig.clock.advance(4)
    assert rig.cancels() == []
    rig.clock.advance(1.5)
    assert len(rig.cancels()) == 1


def test_a_row_that_cannot_be_cancelled_never_opens_a_window():
    rig = Rig()
    m = rig.loaded()
    for ev in (event(cancel_blocked="why"), event(calendar_writable=False), event(invitee_count=None), event(source_id=None)):
        m.begin_cancel(ev, "Europe/Lisbon")
    assert m.pending_cancels == {} and m.cancel_queue.is_empty
    rig.clock.advance(60)
    assert rig.cancels() == []


def finish_cancel(rig, answer_status, answer_json, reload_json=None):
    rig.clock.advance(5.1)
    (call,) = rig.cancels()
    rig.api.answer(call, answer_status, answer_json)
    return call


@pytest.mark.parametrize("status,json,outcome,uncertain,retry", [
    (0, None, "no_answer", True, False),
    (0, {"transport": "timedOut"}, "no_answer", True, False),
    (0, {"transport": "networkConnectionLost"}, "no_answer", True, False),
    (0, {"transport": "cannotConnectToHost"}, "unreachable", False, True),
    (409, {"detail": {"outcome": "not_current", "message": "Moved."}}, "not_current", False, True),
    (409, {"detail": {"outcome": "unknown", "message": "Check."}}, "unknown", True, False),
    (404, {"detail": {"outcome": "not_found", "message": "Gone."}}, "not_found", False, False),
    (500, None, "unknown", True, False),
    (422, {"detail": [{"msg": "x"}]}, "invalid", False, False),
    (200, {"ok": False}, "unknown", True, False),
])
def test_every_answer_is_shown_as_what_it_is(status, json, outcome, uncertain, retry):
    rig = Rig()
    m = rig.loaded()
    m.begin_cancel(m.card.events[0], "Europe/Lisbon")
    finish_cancel(rig, status, json)
    failure = m.cancel_failures["e1"].failure
    assert failure.outcome == outcome and failure.is_uncertain is uncertain and failure.can_retry is retry
    assert rig.said[0].startswith("Cancel of “Sync” unconfirmed. " if uncertain else "Not cancelled: ")
    assert "e1" not in m.cancelled
    rig.api.answer(rig.api.calls[-1], 200, card_json())  # the reload; the row is still on the card
    assert m.cancelling == set() and "e1" in m.cancel_failures
    if retry:
        m.begin_cancel(m.card.events[0], "Europe/Lisbon")  # Try again opens a fresh window and clears the failure
        assert "e1" in m.pending_cancels and "e1" not in m.cancel_failures
        rig.clock.advance(5.1)
        assert len(rig.cancels()) == 2


def test_the_count_said_is_the_services_else_the_rows():
    rig = Rig()
    m = rig.loaded()
    m.begin_cancel(m.card.events[0], "Europe/Lisbon")
    finish_cancel(rig, 200, {"ok": True})
    assert m.cancelled["e1"].endswith("2 invitees notified")


def test_a_reload_that_changes_the_row_drops_the_cancel_before_it_is_sent():
    rig = Rig()
    m = rig.loaded()
    m.begin_cancel(m.card.events[0], "Europe/Lisbon")
    rig.clock.advance(2)
    m.load("2031-03-04", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 200, card_json(tomorrow={"day": "d", "events": [row(when_ts=1_900_000_600)]}))
    assert m.pending_cancels == {} and m.cancel_failures["e1"].failure == CheckInCancel.changed("Sync")
    rig.clock.advance(60)
    assert rig.cancels() == [], "never sent"


def test_a_reload_that_loses_the_row_says_so():
    rig = Rig()
    m = rig.loaded()
    m.begin_cancel(m.card.events[0], "Europe/Lisbon")
    m.load("2031-03-04", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 200, card_json(tomorrow={"day": "d", "events": []}))
    failure = m.cancel_failures["e1"].failure
    assert failure.outcome == "changed" and failure.message == "“Sync” is no longer on tomorrow's list; nothing was cancelled."
    rig.clock.advance(60)
    assert rig.cancels() == []


def test_a_reload_with_the_same_row_leaves_the_window_alone():
    rig = Rig()
    m = rig.loaded()
    m.begin_cancel(m.card.events[0], "Europe/Lisbon")
    m.load("2031-03-04", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 200, card_json())
    assert "e1" in m.pending_cancels and m.cancel_failures == {}
    rig.clock.advance(5.1)
    assert len(rig.cancels()) == 1


def test_a_timeline_cancel_is_the_timelines_to_reconcile():
    rig = Rig()
    m = rig.loaded()
    ev = event(id="b1")
    m.begin_cancel(ev, "Europe/Lisbon", from_card=False, day="2031-03-04")
    assert m.cancel_from_card == {"b1": False} and not m.has_card_cancel_activity
    assert not m.shows_section("2031-03-04") or m.card.shows_check_in
    # A card reload says nothing about it.
    m.load("2031-03-04", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 200, card_json())
    assert "b1" in m.pending_cancels
    # Another day's plan, or another zone's, leaves it alone.
    m.reconcile_timeline_cancels([], "2031-03-05", "Europe/Lisbon")
    m.reconcile_timeline_cancels([], "2031-03-04", "Asia/Tokyo")
    assert "b1" in m.pending_cancels
    # A plan of that day that still has the same block leaves it alone too.
    m.reconcile_timeline_cancels([ev], "2031-03-04", "Europe/Lisbon")
    assert "b1" in m.pending_cancels
    # One that lost it drops it, and says so.
    m.reconcile_timeline_cancels([], "2031-03-04", "Europe/Lisbon")
    assert m.pending_cancels == {} and m.cancel_from_card == {"b1": False}
    assert m.cancel_failures["b1"].failure.message == "“Sync” is no longer on the timeline; nothing was cancelled."
    rig.clock.advance(60)
    assert rig.cancels() == []


def test_a_timeline_block_that_changed_drops_its_cancel():
    rig = Rig()
    m = rig.loaded()
    ev = event(id="b1")
    m.begin_cancel(ev, "Europe/Lisbon", from_card=False, day="2031-03-04")
    m.reconcile_timeline_cancels([event(id="b1", invitee_count=5)], "2031-03-04", "Europe/Lisbon")
    assert m.cancel_failures["b1"].failure == CheckInCancel.changed("Sync")
    rig.clock.advance(60)
    assert rig.cancels() == []


def test_a_cancel_without_a_day_is_left_to_the_service():
    rig = Rig()
    m = rig.loaded()
    ev = event(id="b1")
    m.begin_cancel(ev, "Europe/Lisbon", from_card=False)
    m.reconcile_timeline_cancels([], "2031-03-04", "Europe/Lisbon")
    assert "b1" in m.pending_cancels


def test_two_events_have_their_own_windows():
    rig = Rig()
    m = rig.loaded(tomorrow={"day": "d", "events": [row(), row(id="e2", source_id="cal-2", title="Other")]})
    a, b = m.card.events
    m.begin_cancel(a, "Europe/Lisbon")
    rig.clock.advance(3)
    m.begin_cancel(b, "Europe/Lisbon")
    rig.clock.advance(2.1)
    assert [c.body["source_id"] for c in rig.cancels()] == ["cal-1"], "the second Cancel never hurries the first, nor is hurried"
    rig.clock.advance(3)
    assert [c.body["source_id"] for c in rig.cancels()] == ["cal-1", "cal-2"]


def test_the_card_stays_up_while_a_cancel_is_active_or_unread():
    rig = Rig()
    m = rig.loaded(tomorrow={"day": "d", "events": []}, tasks=[], planned=0, goal_pulse=None)
    assert not m.card.shows_check_in and not m.shows_section("2031-03-04")
    m.card.events.append(event())
    m.begin_cancel(m.card.events[0], "Europe/Lisbon")
    assert m.shows_section("2031-03-04") and not m.shows_section("2031-03-05")
    assert m.footer_line == "A cancel is under way. Undo is on its row."
    rig.clock.advance(5.1)
    rig.api.answer(rig.cancels()[0], 200, {"ok": True})
    rig.api.answer(rig.api.calls[-1], 200, card_json(tomorrow={"day": "d", "events": []}, tasks=[], planned=0))
    assert m.has_card_cancel_outcomes and m.shows_section("2031-03-04"), "the outcome is still to be read"
    assert m.footer_line == "Keep leaves an event as it is."
    m.complete("2031-03-04", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 200, card_json(completed=True))
    assert m.cancelled == {} and not m.has_card_cancel_outcomes and m.cancel_from_card == {}


def test_complete_keeps_the_timelines_outcomes():
    rig = Rig()
    m = rig.loaded()
    m.cancelled = {"card": "x", "line": "y"}
    m.cancel_failures = {"card": CancelFailure("a", Failure("failed", "m"))}
    m.cancel_from_card = {"line": False}
    m.complete("2031-03-04", "Europe/Lisbon")
    call = rig.api.calls[-1]
    assert (call.method, call.path, call.body) == ("POST", "assistant/checkin/complete", {"day": "2031-03-04", "timezone": "Europe/Lisbon"})
    assert m.busy
    rig.api.answer(call, 200, card_json(completed=True))
    assert not m.busy and m.cancelled == {"line": "y"} and m.cancel_failures == {} and m.cancel_from_card == {"line": False}
    # A failed Complete keeps every outcome.
    m.cancelled = {"card": "x"}
    m.complete("2031-03-04", "Europe/Lisbon")
    rig.api.answer(rig.api.calls[-1], 500, {"detail": "Nope."})
    assert m.error == "Nope." and m.cancelled == {"card": "x"}


def test_decide_and_the_errors_a_post_can_show():
    rig = Rig()
    m = rig.loaded()
    m.decide(m.card.tasks[0], "tomorrow", "2031-03-04", "Europe/Lisbon")
    call = rig.api.calls[-1]
    assert (call.path, call.body) == ("assistant/checkin/tasks/t1", {"decision": "tomorrow", "day": "2031-03-04", "timezone": "Europe/Lisbon"})
    rig.api.answer(call, 200, card_json(tasks=[]))
    assert m.card.tasks == [] and m.error == "" and not m.busy and m.card.tasks_settled
    for status, json, error in [(0, None, "Harbor's service didn't answer."), (500, {"detail": "Broken."}, "Broken."),
                                (500, None, "Couldn't save that."), (200, {"no": "day"}, "Couldn't save that."),
                                (200, {"day": "d"}, "")]:
        m.decide(CheckInTask("t", "x", None), "done", "d", "z")
        rig.api.answer(rig.api.calls[-1], status, json)
        assert m.error == error and not m.busy


def test_the_goal_answer():
    rig = Rig()
    m = rig.loaded()
    m.answer_goal("Ship", "behind")
    call = rig.api.calls[-1]
    assert (call.path, call.body) == ("assistant/checkin/goal", {"goal": "Ship", "status": "behind"}) and m.busy
    rig.api.answer(call, 0, None)
    assert m.error == "Couldn't save that. Is Harbor's service running?" and m.card.goal_pulse is not None and not m.busy
    m.answer_goal("Ship", "done")
    rig.api.answer(rig.api.calls[-1], 200, {})
    assert m.goal_answered and m.card.goal_pulse is None and m.error == ""


def test_move_suggestions():
    rig = Rig()
    m = rig.loaded()
    got: list = []
    m.move_suggestions(m.card.events[0], "2031-03-05", "Europe/Lisbon", got.append)
    call = rig.api.calls[-1]
    assert (call.method, call.path, call.body) == ("GET", "assistant/checkin/move_suggestions",
                                                   {"event_id": "e1", "day": "2031-03-05", "timezone": "Europe/Lisbon"})
    rig.api.answer(call, 200, {"suggestions": [{"start_ts": 1, "end_ts": 2, "label": "A"}, {"label": "no times"}]})
    assert got == [[MoveSlot(1.0, 2.0, "", "A", "")]]
    for status, json, want in [(200, {}, []), (200, {"suggestions": "x"}, []), (500, {}, None), (0, None, None), (200, [1], None)]:
        got.clear()
        m.move_suggestions(m.card.events[0], "d", "z", got.append)
        rig.api.answer(rig.api.calls[-1], status, json)
        assert got == [want]


def test_outcome_lines_are_the_cards_own_and_off_the_list():
    rig = Rig()
    m = rig.loaded()
    m.cancelled = {"gone": "Done.", "e1": "On the list.", "line": "Timeline."}
    m.cancel_failures = {"bad": CancelFailure("Sync", Failure("failed", "It failed."))}
    m.cancel_from_card = {"line": False}
    assert [(l.id, l.text, l.failed) for l in m.outcome_lines] == [("gone", "Done.", False), ("bad", "“Sync”: It failed.", True)]
    assert m.events_line == "Tomorrow has 1 event. Anything to move?"


def test_changes_are_announced_to_the_view():
    rig = Rig()
    m = rig.loaded()
    before = rig.changes
    m.keep(m.card.events[0])
    assert "e1" in m.kept and rig.changes > before
    before = rig.changes
    m.begin_cancel(m.card.events[0], "Europe/Lisbon")
    assert rig.changes > before


def test_a_model_without_callbacks_works():
    clk = clock()
    api = FakeApi()
    m = CheckInModel(api, clk.now, clk.later)
    m.load("d", "z")
    api.answer(api.calls[-1], 200, card_json(day="d"))
    m.begin_cancel(m.card.events[0], "z")
    clk.advance(5.1)
    api.answer(api.calls[-1], 200, {"ok": True})
