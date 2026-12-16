"""Clear, Mark done and Later on Linux (logic/brief_needs.py): the app's Swift answers for the pure parts
(tests/linux/vectors/needs_you_actions.json, from tests/NeedsYouActionChecks.swift), and every assertion of
that check program for the stateful model, against a fake service and fake timers."""
from __future__ import annotations

import json as jsonlib
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harbor_shell.logic.brief_needs import (HoursWindow, NeedsYouActionsModel, NeedsYouSnooze,  # noqa: E402
                                            NeedsYouSnoozeStore, UserHours)
from harbor_shell.logic.brief_summary import BriefDetailLine, BriefTiles  # noqa: E402
from harbor_shell.logic.day_types import DayCalendar, NeedsYouRow, NeedsYouRowAction  # noqa: E402
from linux_vectors import run  # noqa: E402

CLEAR, MARK_DONE, LATER = NeedsYouRowAction.CLEAR, NeedsYouRowAction.MARK_DONE, NeedsYouRowAction.LATER


# ---- the recorded cases -------------------------------------------------------------------------------

def _hours_from_json(json: str) -> UserHours:
    return UserHours.from_json(jsonlib.loads(json))


def _quiet_is_off(self_: UserHours) -> bool:
    return self_.quiet_is_off


PORTS = {
    "NeedsYouSnooze.until": NeedsYouSnooze.until,
    "NeedsYouSnooze.morningMinute": NeedsYouSnooze.morning_minute,
    "NeedsYouSnooze.isInside": NeedsYouSnooze.is_inside,
    "NeedsYouSnooze.isSnoozed": NeedsYouSnooze.is_snoozed,
    "NeedsYouSnooze.pruned": NeedsYouSnooze.pruned,
    "NeedsYouSnooze.carriedOver": NeedsYouSnooze.carried_over,
    "NeedsYouSnooze.carriedKey": NeedsYouSnooze.carried_key,
    "NeedsYouActionsModel.failure": NeedsYouActionsModel.failure,
    "UserHours.fromJSON": _hours_from_json,
    "UserHours.quietIsOff": _quiet_is_off,
}


def test_vectors_hold():
    ran = run("needs_you_actions", PORTS, types=("NeedsYouSnooze", "NeedsYouActionsModel", "UserHours"),
              linux_words={"Check Reminders.": "Check your reminders."})
    assert ran > 250


# ---- the fake service and timers ----------------------------------------------------------------------

class Timer:
    def __init__(self, seconds, fn):
        self.seconds, self.fn, self.cancelled = seconds, fn, False

    def cancel(self):
        self.cancelled = True


class Service:
    """The service as NeedsYouActionChecks.swift fakes it. `hold` leaves requests waiting until `release`."""

    def __init__(self):
        self.requests: list[tuple[str, str | None]] = []
        self.waits: dict[str, float] = {}
        self.status = 200
        self.throws = False
        self.hold = False
        self.hours_reply: dict = {}
        self.clock = 1_788_000_000.0
        self.timers: list[Timer] = []
        self.held: list = []
        self.changes = 0

    # What the model is given.
    def later(self, seconds, fn):
        self.timers.append(Timer(seconds, fn))
        return self.timers[-1]

    def get(self, path, body, done):
        self._call("GET", path, body, done)

    def post(self, path, body, done):
        self._call("POST", path, body, done)

    def delete(self, path, body, done):
        self._call("DELETE", path, body, done)

    def now(self):
        return self.clock

    def _call(self, method, path, body, done):
        self.requests.append((f"{method} {path}", body.get("fingerprint") if isinstance(body, dict) else None))
        self.waits[path.rsplit("/", 1)[-1]] = self.timers[-1].seconds
        if self.hold:
            self.held.append((path, done))
        else:
            self._answer(path, done)

    def _answer(self, path, done):
        if self.throws:
            done(0, None)
        elif path == "/assistant/hours":
            done(200, self.hours_reply)
        else:
            done(self.status, {"ok": True} if self.status == 200
                 else {"detail": "Native completion was not verified." if self.status == 502 else "Gone."})

    def release(self):
        self.hold = False
        held, self.held = self.held, []
        for path, done in held:
            self._answer(path, done)

    def paths(self):
        return [r[0] for r in self.requests]


NEW_YORK = DayCalendar("America/New_York")


def make(service, store=None, calendar=NEW_YORK):
    def changed():
        service.changes += 1
    return NeedsYouActionsModel(api=service, now=service.now, later=service.later, changed=changed,
                                snooze_store=store if store is not None else NeedsYouSnoozeStore.memory(), calendar=calendar)


def do(model, action, row):
    """perform, to its answer: (taken up, confirmed or None while waiting)."""
    out = {"confirmed": None}
    taken = model.perform(action, row, lambda ok: out.__setitem__("confirmed", ok))
    return taken, out


def at(calendar, y, m, d, h, minute=0):
    return calendar.date_from(y, m, d, h, minute)


def wall(calendar, ts):
    p = calendar.components(ts)
    return [p.month, p.day, p.hour, p.minute]


REMINDER = NeedsYouRow(id="reminders:aaaaaaaaaaaaaaaaaaaaaaaa", label="OVERDUE", text="Harbor verification timed 2113",
                       overdue=True, fingerprint="bbbbbbbbbbbbbbbbbbbbbbbb", can_complete=True)
MAIL = NeedsYouRow(id="email:cccccccccccccccccccccccc", label="MAIL", text="“Thesis” from Advisor", overdue=False,
                   fingerprint="dddddddddddddddddddddddd")


# ---- Clear and Mark done ------------------------------------------------------------------------------

def test_clear_and_mark_done_follow_the_checks():
    s = Service()
    model = make(s)
    # The x clears at once; a reminder also offers its Mark done.
    assert MARK_DONE in model.actions(REMINDER)
    assert model.actions(MAIL) == [CLEAR, LATER]

    # Clear: one POST with the row's fingerprint, then the row hides.
    do(model, CLEAR, MAIL)
    assert s.paths() == ["POST /assistant/needs_you/email:cccccccccccccccccccccccc/clear"]
    assert s.requests[0][1] == MAIL.fingerprint
    assert model.is_hidden(MAIL) and model.failures == {}
    changed = NeedsYouRow(id=MAIL.id, label="MAIL", text="“Thesis v2” from Advisor", overdue=False,
                          fingerprint="eeeeeeeeeeeeeeeeeeeeeeee")
    assert not model.is_hidden(changed)

    # Mark done in flight says so and blocks a second answer.
    s.requests = []
    s.hold = True
    taken, waiting = do(model, MARK_DONE, REMINDER)
    assert taken and waiting["confirmed"] is None
    assert model.busy[REMINDER.id] is MARK_DONE and NeedsYouRowAction.MARK_DONE.progress == "Marking done…"
    assert not model.is_hidden(REMINDER)
    taken, answer = do(model, CLEAR, REMINDER)
    assert not taken and answer["confirmed"] is False
    assert len(s.requests) == 1
    s.release()
    assert waiting["confirmed"] is True and model.busy == {}
    assert model.is_hidden(REMINDER) and s.paths() == ["POST /assistant/needs_you/reminders:aaaaaaaaaaaaaaaaaaaaaaaa/done"]
    # The service may wait 8 s for the app to reconnect and 45 s for its verified answer, so Mark done
    # waits longer than that; Clear keeps its short wait.
    assert s.waits["done"] >= 60 and s.waits["done"] == NeedsYouActionsModel.COMPLETION_WAIT
    assert s.waits["clear"] == 15

    # A failed or unanswered Mark done keeps the row and offers no second try.
    other = NeedsYouRow(id="reminders:ffffffffffffffffffffffff", label="DUE", text="Pay rent", overdue=False,
                        fingerprint="111111111111111111111111", can_complete=True)
    s.status = 502
    do(model, MARK_DONE, other)
    assert not model.is_hidden(other) and model.failures[other.id] == "Native completion was not verified."
    assert model.actions(other) == [CLEAR, LATER]
    sent = len(s.requests)
    taken, _ = do(model, MARK_DONE, other)
    assert not taken and len(s.requests) == sent
    third = NeedsYouRow(id="reminders:222222222222222222222222", label="DUE", text="Call dentist", overdue=False,
                        fingerprint="333333333333333333333333", can_complete=True)
    s.throws = True
    do(model, MARK_DONE, third)
    assert "may or may not be done" in model.failures[third.id] and not model.is_hidden(third)
    assert "Check your reminders." in model.failures[third.id]
    s.throws = False
    s.status = 500
    do(model, CLEAR, third)
    assert model.failures[third.id] == "Couldn't clear it. Try again." and not model.is_hidden(third)

    # The proactive Brief's rows post to their own routes.
    s.status = 200
    s.requests = []
    todo = NeedsYouRow(id="todo:abc", label=None, text="Harbor verification timed 2113", overdue=False,
                       fingerprint="555555555555555555555555", can_complete=True, route=NeedsYouRow.TODO_ROUTE)
    thread = NeedsYouRow(id="thread:t1", label=None, text="Mom: Dinner?", overdue=False,
                         fingerprint="666666666666666666666666", route=NeedsYouRow.THREAD_ROUTE)
    do(model, MARK_DONE, todo)
    do(model, CLEAR, thread)
    assert s.paths() == ["POST /assistant/proactive/todos/todo:abc/done", "POST /assistant/proactive/threads/thread:t1/clear"]
    assert model.is_hidden(todo) and model.is_hidden(thread)
    assert thread.actions == [CLEAR]

    # A row from an older service (no fingerprint) offers nothing and sends nothing.
    bare = NeedsYouRow(id="reminders:444444444444444444444444", label="DUE", text="Old", overdue=False)
    before = len(s.requests)
    do(model, CLEAR, bare)
    assert len(s.requests) == before and bare.actions == [] and model.actions(bare) == []
    assert NeedsYouActionsModel.failure(404, None, CLEAR) == "That's no longer in Needs you."


def test_a_reply_that_never_comes_is_no_reply_after_the_wait():
    s = Service()
    s.hold = True
    model = make(s)
    taken, waiting = do(model, MARK_DONE, REMINDER)
    timer = s.timers[-1]
    assert timer.seconds == NeedsYouActionsModel.COMPLETION_WAIT and not timer.cancelled
    timer.fn()
    assert waiting["confirmed"] is False and model.busy == {}
    assert "may or may not be done" in model.failures[REMINDER.id] and REMINDER.id in model.done_blocked
    # The service answering after that changes nothing, and the row stays.
    s.release()
    assert not model.is_hidden(REMINDER) and waiting["confirmed"] is False


def test_a_reply_cancels_its_timer():
    s = Service()
    model = make(s)
    do(model, CLEAR, MAIL)
    assert s.timers[-1].cancelled


def test_a_clear_that_fails_with_the_services_own_words():
    s = Service()
    s.status = 409
    model = make(s)
    do(model, CLEAR, MAIL)
    assert model.failures[MAIL.id] == "Gone."
    assert not model.is_hidden(MAIL)
    s.status = 404
    do(model, MARK_DONE, REMINDER)
    # A 404 is a row that is already gone: no block on a second try elsewhere.
    assert REMINDER.id not in model.done_blocked and model.failures[REMINDER.id] == "Gone."


def test_changed_is_called_as_state_changes():
    s = Service()
    model = make(s)
    before = s.changes
    do(model, CLEAR, MAIL)
    assert s.changes >= before + 2  # busy, then the answer


# ---- Later: when the row comes back -------------------------------------------------------------------

def _hours(**changes) -> UserHours:
    h = UserHours()
    for key, value in changes.items():
        setattr(h, key, value)
    return h


def test_until_follows_the_checks():
    ny = NEW_YORK
    weekdays = _hours(is_set=True, working=HoursWindow(9 * 60 + 30, 17 * 60))
    until = lambda now, hours: NeedsYouSnooze.until(now, hours, ny)  # noqa: E731
    # Wednesday 4 March 2026, 15:00.
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), None)) == [3, 5, 8, 0]
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), weekdays)) == [3, 5, 9, 30]
    unset = _hours(is_set=False, working=HoursWindow(9 * 60 + 30, 17 * 60))
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), unset)) == [3, 5, 8, 0]
    # Friday: Saturday isn't a working day.
    assert wall(ny, until(at(ny, 2026, 3, 6, 15), weekdays)) == [3, 7, 8, 0]
    sundays = _hours(is_set=True, working_days={6}, working=HoursWindow(10 * 60, 14 * 60))
    assert wall(ny, until(at(ny, 2026, 3, 7, 15), sundays)) == [3, 8, 10, 0]
    nights = _hours(is_set=True, working=HoursWindow(22 * 60, 6 * 60))
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), nights)) == [3, 5, 8, 0]
    # No working start that day: 8:00, unless quiet hours run past it.
    late_quiet = _hours(quiet=HoursWindow(23 * 60, 9 * 60))
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), late_quiet)) == [3, 5, 9, 0]
    assert wall(ny, until(at(ny, 2026, 3, 6, 15), _hours(is_set=True, quiet=late_quiet.quiet,
                                                         working=HoursWindow(9 * 60 + 30, 17 * 60)))) == [3, 7, 9, 0]
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), UserHours())) == [3, 5, 8, 0]
    quiet_off = _hours(quiet=HoursWindow(0, 0))
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), quiet_off)) == [3, 5, 8, 0]
    day_quiet = _hours(quiet=HoursWindow(6 * 60, 10 * 60 + 30))
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), day_quiet)) == [3, 5, 10, 30]
    to_midnight = _hours(quiet=HoursWindow(6 * 60, 1440))
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), to_midnight)) == [3, 5, 8, 0]
    early_work = _hours(is_set=True, quiet=late_quiet.quiet, working=HoursWindow(9 * 60 + 30, 17 * 60))
    assert wall(ny, until(at(ny, 2026, 3, 4, 15), early_work)) == [3, 5, 9, 30]
    assert NeedsYouSnooze.is_inside(23 * 60, late_quiet.quiet) and NeedsYouSnooze.is_inside(0, late_quiet.quiet)
    assert not NeedsYouSnooze.is_inside(9 * 60, late_quiet.quiet) and not NeedsYouSnooze.is_inside(22 * 60, late_quiet.quiet)
    # After midnight, "tomorrow" is the coming morning.
    assert wall(ny, until(at(ny, 2026, 3, 5, 0, 30), weekdays)) == [3, 5, 9, 30]
    assert wall(ny, until(at(ny, 2026, 3, 5, 3, 59), None)) == [3, 5, 8, 0]
    assert wall(ny, until(at(ny, 2026, 3, 5, 4, 0), None)) == [3, 6, 8, 0]
    assert wall(ny, until(at(ny, 2026, 3, 5, 23, 59), None)) == [3, 6, 8, 0]
    early = _hours(is_set=True, working=HoursWindow(3 * 60, 11 * 60))
    assert wall(ny, until(at(ny, 2026, 3, 5, 3, 30), early)) == [3, 6, 3, 0]
    # Daylight saving: the wall clock holds, not the interval.
    spring_eve = at(ny, 2026, 3, 7, 22)
    spring = until(spring_eve, None)
    assert wall(ny, spring) == [3, 8, 8, 0] and spring - spring_eve == 9 * 3600
    fall_eve = at(ny, 2026, 10, 31, 22)
    fall = until(fall_eve, None)
    assert wall(ny, fall) == [11, 1, 8, 0] and fall - fall_eve == 11 * 3600
    # A zone whose clocks skip midnight still finds its morning.
    santiago = DayCalendar("America/Santiago")
    skip_eve = at(santiago, 2026, 9, 5, 15)
    assert wall(santiago, NeedsYouSnooze.until(skip_eve, None, santiago)) == [9, 6, 8, 0]
    midnight_start = _hours(is_set=True, working_days=set(range(7)), working=HoursWindow(0, 8 * 60))
    gap = NeedsYouSnooze.until(skip_eve, midnight_start, santiago)
    assert gap > skip_eve and santiago.components(gap).day == 6 and santiago.components(gap).hour <= 1


def test_snoozed_and_pruned():
    assert NeedsYouSnooze.is_snoozed("a", {"a": 1_001}, 1_000) and not NeedsYouSnooze.is_snoozed("a", {"a": 1_000}, 1_000)
    assert not NeedsYouSnooze.is_snoozed("b", {"a": 1_001}, 1_000)
    assert NeedsYouSnooze.pruned({"a": 999, "b": 1_000, "c": 1_001}, 1_000) == {"c": 1_001}


def test_hours_are_read_leniently():
    h = UserHours.from_json({})
    assert h == UserHours() and h.working_days == {0, 1, 2, 3, 4} and not h.is_set and h.offer_moves
    h = UserHours.from_json({"working": {"start_minute": 570, "end_minute": 1020, "days": [6, 9, -1, True, "x"]},
                             "quiet": {"start_minute": 0, "end_minute": 0}, "brief_times": [600, 60, 600, 5000],
                             "is_set": True, "offer_moves": False, "max_brief_times": 3})
    assert h.working == HoursWindow(570, 1020) and h.working_days == {6, 1} and h.quiet_is_off
    assert h.brief_times == [60, 600] and h.max_brief_times == 3 and h.is_set and not h.offer_moves
    # A bool is not a minute; out of range falls back to the default.
    assert UserHours.from_json({"working": {"start_minute": True, "end_minute": 20}}).working == HoursWindow(540, 1020)
    assert UserHours.from_json({"quiet": {"start_minute": 1441, "end_minute": 5}}).quiet == HoursWindow(1320, 480)


# ---- Later on the model -------------------------------------------------------------------------------

def test_later_reads_the_hours_posts_nothing_and_keeps_it():
    s = Service()
    store = NeedsYouSnoozeStore.memory()
    model = make(s, store)
    s.clock = at(NEW_YORK, 2026, 3, 4, 15)
    s.hours_reply = {"working": {"start_minute": 570, "end_minute": 1020, "days": [0, 1, 2, 3, 4]}, "is_set": True}
    later = NeedsYouRow(id="email:777777777777777777777777", label="MAIL", text="“Budget” from Sam", overdue=False,
                        fingerprint="888888888888888888888888")
    taken, answer = do(model, LATER, later)
    back = at(NEW_YORK, 2026, 3, 5, 9, 30)
    assert taken and answer["confirmed"] is True and s.paths() == ["GET /assistant/hours"]
    assert s.waits["hours"] == 3
    assert model.is_hidden(later) and model.snoozed[later.snooze_key] == back and store.load()[later.snooze_key] == back
    assert model.busy == {} and later.id not in model.failures
    reworded = NeedsYouRow(id=later.id, label="MAIL", text="“Budget v2” from Sam", overdue=False,
                           fingerprint="999999999999999999999999")
    assert not model.is_hidden(reworded)
    s.clock = back - 60
    assert model.is_hidden(later)
    s.clock = back
    assert not model.is_hidden(later)
    # A new launch drops what has come back.
    relaunched = make(s, store)
    assert relaunched.snoozed == {} and store.load() == {}
    # Kept across launches while it runs.
    s.clock = at(NEW_YORK, 2026, 3, 4, 15)
    do(model, LATER, later)
    assert make(s, store).is_hidden(later)
    # The service doesn't answer: the hours last read, and Later still works.
    s.throws = True
    quiet = NeedsYouRow(id="thread:t9", label=None, text="Alex: Lunch?", overdue=False,
                        fingerprint="121212121212121212121212", route=NeedsYouRow.THREAD_ROUTE)
    _, answer = do(model, LATER, quiet)
    assert answer["confirmed"] is True and model.snoozed[quiet.snooze_key] == back
    # Never read at all: 8:00.
    unread = make(s, NeedsYouSnoozeStore.memory())
    _, answer = do(unread, LATER, quiet)
    s.throws = False
    assert answer["confirmed"] is True and unread.snoozed[quiet.snooze_key] == at(NEW_YORK, 2026, 3, 5, 8)

    # The row's own control: gone at once, no spinner, then the time settles.
    instant = make(s)
    s.hold = True
    s.requests = []
    settled = {"done": False}
    assert instant.later(later, lambda: settled.__setitem__("done", True)) is True
    assert instant.is_hidden(later) and instant.busy == {} and instant.snoozed[later.snooze_key] == at(NEW_YORK, 2026, 3, 5, 8)
    assert not settled["done"]
    s.release()
    assert settled["done"] and instant.snoozed[later.snooze_key] == back and s.paths() == ["GET /assistant/hours"]
    assert instant.later(NeedsYouRow(id="needs-you-1", label=None, text="x", overdue=False)) is False

    # Put off again before the hours arrive: the later answer doesn't undo it.
    racing = make(s)
    s.hold = True
    assert racing.later(quiet)
    s.clock += 13 * 3600
    assert racing.later(quiet)
    second_at = racing.snoozed[quiet.snooze_key]
    s.release()
    assert second_at == at(NEW_YORK, 2026, 3, 6, 8) and racing.snoozed[quiet.snooze_key] == at(NEW_YORK, 2026, 3, 6, 9, 30)
    s.clock = at(NEW_YORK, 2026, 3, 4, 15)

    # Hours read ahead (as the Brief appears): a Later whose own read fails is still timed by them.
    ahead = make(s)
    s.hours_reply = {"quiet": {"start_minute": 23 * 60, "end_minute": 9 * 60}, "is_set": False}
    s.throws = True
    ahead.load_hours_if_needed()
    assert ahead.known_hours is None
    s.throws = False
    s.requests = []
    ahead.load_hours_if_needed()
    assert ahead.known_hours.quiet == HoursWindow(23 * 60, 9 * 60) and s.paths() == ["GET /assistant/hours"]
    s.requests = []
    finished = []
    ahead.load_hours_if_needed(lambda: finished.append(True))
    assert s.requests == [] and finished == [True]
    s.throws = True
    do(ahead, LATER, quiet)
    s.throws = False
    assert ahead.snoozed[quiet.snooze_key] == at(NEW_YORK, 2026, 3, 5, 9)
    s.hours_reply = {"working": {"start_minute": 570, "end_minute": 1020, "days": [0, 1, 2, 3, 4]}, "is_set": True}

    # A Day reminder's snooze from build 174, keyed on its id and due minute, still hides it after the
    # update, under either key.
    carried_store = NeedsYouSnoozeStore.memory({
        "later:assistant/needs_you/reminders:a9@29800000": back,
        "later:assistant/proactive/todos/todo:b@29800000": back,
        "email:x#y": back,
    })
    upgraded = make(s, carried_store)
    assert upgraded.snoozed == {"later-id:assistant/needs_you/reminders:a9": back,
                                "later:assistant/proactive/todos/todo:b@29800000": back, "email:x#y": back}
    assert carried_store.load() == upgraded.snoozed
    a9 = NeedsYouRow(id="reminders:a9", label="DUE", text="Invented chore", overdue=False,
                     fingerprint="676767676767676767676767", can_complete=True)
    assert upgraded.is_hidden(a9) and upgraded.is_hidden(a9.later_tied(1))
    assert not upgraded.is_hidden(NeedsYouRow(id="reminders:a10", label=None, text="Invented chore", overdue=False,
                                              fingerprint="676767676767676767676767"))
    s.clock = back
    assert not upgraded.is_hidden(a9)
    s.clock = at(NEW_YORK, 2026, 3, 4, 15)
    assert NeedsYouRowAction.LATER.title == "Later" and NeedsYouRowAction.LATER.path == ""

    # Later hides from the Brief only: Day's Done reads was_cleared, which a snooze never sets.
    assert model.is_hidden(later) and not model.was_cleared(later)
    mail_model = make(s)
    do(mail_model, CLEAR, MAIL)
    assert mail_model.was_cleared(MAIL) and mail_model.is_hidden(MAIL)
    assert later.snooze_key == later.dismissal_key
    top_row = NeedsYouRow(id="reminders:a7", label="DUE", text="Invented errand", overdue=False,
                          fingerprint="454545454545454545454545", can_complete=True)
    list_row = NeedsYouRow(id="reminders:a7", label=None, text="Invented errand", overdue=False,
                           fingerprint="454545454545454545454545", can_complete=True).later_tied(1_788_000_000)
    assert list_row.snooze_key == top_row.snooze_key
    do(model, LATER, list_row)
    assert model.is_hidden(top_row) and model.is_hidden(list_row)

    # A proactive thread's Later is tied to its id and last message, not its model-written title.
    stamp = s.clock - 3_600

    def tied(text, fingerprint, at_):
        return NeedsYouRow(id="thread:t5", label=None, text=text, overdue=False, fingerprint=fingerprint,
                           route=NeedsYouRow.THREAD_ROUTE).later_tied(at_)

    asked = tied("Jo: Rent this month?", "343434343434343434343434", stamp)
    untied = NeedsYouRow(id="thread:t5", label=None, text="Jo: Rent this month?", overdue=False,
                         fingerprint="343434343434343434343434", route=NeedsYouRow.THREAD_ROUTE)
    assert asked.dismissal_key == untied.dismissal_key and asked.snooze_key != asked.dismissal_key
    _, answer = do(model, LATER, asked)
    assert answer["confirmed"] is True and model.is_hidden(asked)
    assert asked.snooze_key in model.snoozed and asked.dismissal_key not in model.snoozed
    assert model.is_hidden(tied("Jo: Rent due soon", "565656565656565656565656", stamp + 30))
    assert not model.is_hidden(tied("Jo: Rent this month?", "787878787878787878787878", stamp + 120))
    assert not model.is_hidden(NeedsYouRow(id="thread:t6", label=None, text="Jo: Rent this month?", overdue=False,
                                           fingerprint="343434343434343434343434", route=NeedsYouRow.THREAD_ROUTE).later_tied(stamp))
    assert (NeedsYouRow.later_key_for(NeedsYouRow.TODO_ROUTE, "todo:a", None)
            == NeedsYouRow.later_key_for(NeedsYouRow.TODO_ROUTE, "todo:a", float("nan"))
            and NeedsYouRow.later_key_for(NeedsYouRow.TODO_ROUTE, "todo:a", 120)
            != NeedsYouRow.later_key_for(NeedsYouRow.THREAD_ROUTE, "todo:a", 120))


def test_later_through_perform_refuses_a_row_with_nothing_to_offer():
    s = Service()
    model = make(s)
    bare = NeedsYouRow(id="needs-you-1", label=None, text="x", overdue=False, fingerprint="f")
    taken, answer = do(model, LATER, bare)
    assert not taken and answer["confirmed"] is False and s.requests == []


def test_the_top_three_leaves_out_what_is_put_off():
    picked = [NeedsYouRow(id=f"email:{n}", label="MAIL", text=f"Invented ask {n}", overdue=False, fingerprint=str(n) * 24)
              for n in range(1, 5)]
    todo = BriefDetailLine(id="todo-1", leading="", text="Invented to-do")
    nxt = BriefDetailLine(id="next-1", leading="3 PM", text="Invented standup")
    import sys as _sys
    candidates = BriefTiles.top(picked, [todo], nxt, limit=_sys.maxsize)
    assert [c.id for c in candidates] == ["top-email:1", "top-email:2", "top-email:3", "top-email:4", "todo-1", "next-1"]
    assert NeedsYouSnooze.shown(candidates, lambda _row: False) == BriefTiles.top(picked, [todo], nxt)
    away = {r.dismissal_key for r in picked[:3]}
    assert [c.id for c in NeedsYouSnooze.shown(candidates, lambda row: row.dismissal_key in away)] == \
        ["top-email:4", "todo-1", "next-1"]
    assert [c.id for c in NeedsYouSnooze.shown(candidates, lambda _row: True)] == ["todo-1", "next-1"]
    assert len(NeedsYouSnooze.shown(candidates, lambda _row: False, limit=5)) == 5


# ---- the store ----------------------------------------------------------------------------------------

def test_the_file_store_keeps_snoozes_between_launches(tmp_path):
    path = tmp_path / "state" / "later.json"
    gone = NeedsYouSnoozeStore.file(path, lambda: True)
    gone.save({"a": 1.0})
    assert not path.parent.exists(), "a missing folder is never created (it may be Harbor's erased home)"
    path.parent.mkdir()
    store = NeedsYouSnoozeStore.file(path, lambda: True)
    assert store.load() == {}
    store.save({"a": 1_788_000_000.0, "b": 5})
    assert NeedsYouSnoozeStore.file(path, lambda: True).load() == {"a": 1_788_000_000.0, "b": 5.0}
    assert [p.name for p in path.parent.iterdir()] == ["later.json"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600, "owner-only"
    store.save({})
    assert not path.exists() and store.load() == {}
    store.save({})  # nothing to remove is no error
    path.write_text("not json")
    assert store.load() == {}
    path.write_text(jsonlib.dumps({"ok": 3, "bool": True, "text": "x", "nan": None}))
    assert store.load() == {"ok": 3.0}
    path.write_text("[1]")
    assert store.load() == {}


def test_a_model_on_a_file_store_survives_a_relaunch(tmp_path):
    s = Service()
    s.clock = at(NEW_YORK, 2026, 3, 4, 15)
    path = tmp_path / "later.json"
    model = make(s, NeedsYouSnoozeStore.file(path, lambda: True))
    do(model, LATER, MAIL)
    assert make(s, NeedsYouSnoozeStore.file(path, lambda: True)).is_hidden(MAIL)


def test_a_store_that_cannot_write_does_not_stop_later(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x")
    store = NeedsYouSnoozeStore.file(blocked / "inside" / "later.json", lambda: True)
    s = Service()
    model = make(s, store)
    taken, answer = do(model, LATER, MAIL)
    assert taken and answer["confirmed"] is True and model.is_hidden(MAIL)


# ---- the words ----------------------------------------------------------------------------------------

FORBIDDEN = ("Mac", "notch", "System Settings", "⌘", "Reminders")


def test_no_mac_words_in_any_failure_or_action_text():
    texts = [NeedsYouActionsModel.failure(status, detail, action)
             for status in (0, 200, 404, 409, 500, 502) for detail in (None, "") for action in NeedsYouRowAction]
    texts += [a.progress for a in NeedsYouRowAction] + [a.title for a in NeedsYouRowAction]
    s = Service()
    s.throws = True
    model = make(s)
    do(model, MARK_DONE, REMINDER)
    texts.append(model.failures[REMINDER.id])
    for text in texts:
        for word in FORBIDDEN:
            assert word not in text, (word, text)
    assert "Check your reminders." in texts[0] or any("Check your reminders." in t for t in texts)


def test_the_model_takes_the_documented_constructor():
    with pytest.raises(TypeError):
        NeedsYouActionsModel()  # api, now and the timer are required
