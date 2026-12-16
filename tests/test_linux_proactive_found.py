"""Found in your mail on Linux (logic/proactive_found.py), the same cases as MailMemory.swift: what a reply
makes of the rows, their date words, what Add and Dismiss say when answered, refused or not answered. The
service is a fake and the clock is a list of timers."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell.logic.proactive_found import (FoundModel, FoundSuggestion, FoundText, read_error,  # noqa: E402
                                                read_failed)

NOW = 1_792_000_000.0  # 2026-10-14 18:26 UTC
ZONE = "America/Los_Angeles"
BOTH = ["accept", "dismiss"]


def row(id_=1, **over):
    return {"id": id_, "what": "Send the form", "due": "2026-10-16", "precision": "day", "quote": "by Friday",
            "from": "Dana", "subject": "Form", "message_id": "<a@b>", "actions": BOTH, **over}


def reply(*rows, mode="live", **more):
    return {"mode": mode, "suggestions": list(rows), **more}


class Timer:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class World:
    """A service answering from `answer(method, path, body)`; None leaves a request waiting. Timers fire
    when the test says so."""

    def __init__(self, answer):
        self.answer, self.sent, self.waiting, self.timers, self.t = answer, [], [], [], NOW
        self.changes = 0

    def now(self):
        return self.t

    def later(self, seconds, fn):
        timer = Timer()
        self.timers.append((seconds, fn, timer))
        return timer

    def fire(self, index=-1):
        _s, fn, timer = self.timers[index]
        if not timer.cancelled:
            fn()

    def _call(self, method, path, body, done):
        self.sent.append(f"{method} {path}")
        out = self.answer(method, path, body)
        self.waiting.append(done) if out is None else done(*out)

    def get(self, path, body, done):
        self._call("GET", path, body, done)

    def post(self, path, body, done):
        self._call("POST", path, body, done)

    def model(self, **kw):
        kw.setdefault("over", lambda: False)
        return FoundModel(self, self.now, self.later, lambda: setattr(self, "changes", self.changes + 1),
                          lambda: ZONE, **kw)


def listing(rows, **more):
    return lambda m, p, b: (200, reply(*rows, **more))


def test_rows_need_an_id_words_a_real_date_and_both_answers():
    rows = [row(1), row(2, what="  "), row(3, due="2026-13-40"), row(4, actions=["accept"]), row(True),
            row(5, due="soon"), {"what": "no id", "due": "2026-10-16", "actions": BOTH}]
    assert [r.id for r in FoundSuggestion.items(rows)] == [1]
    assert FoundSuggestion.parse({"mode": "live"}) is None
    assert FoundSuggestion.parse("x") is None


def test_date_words():
    day = FoundSuggestion.items([row(due="2026-07-02")])[0]
    assert day.due_label(NOW, ZONE) == "Thu, Jul 2"
    assert FoundSuggestion.items([row(due="2027-07-02")])[0].due_label(NOW, ZONE) == "Fri, Jul 2, 2027"
    week = FoundSuggestion.items([row(due="2026-06-21", precision="week")])[0]
    assert week.due_label(NOW, ZONE) == "week of Jun 15"
    assert FoundSuggestion.items([row(due="2026-10-31", precision="month")])[0].due_label(NOW, ZONE) == "in October"


def test_detail_and_overdue_line():
    one = FoundSuggestion.items([row(**{"from": "you", "subject": ""})])[0]
    assert one.detail == "From your email"
    assert FoundSuggestion.items([row(**{"from": ""})])[0].detail == "From an email · “Form”"
    late = FoundSuggestion.items([row(overdue=True)])[0]
    assert FoundText.due_line(late, NOW, ZONE) == "Overdue · Fri, Oct 16"


def test_failure_words():
    assert FoundSuggestion.failure(409, "Already added.") == "Already added."
    assert FoundSuggestion.failure(500, "Boom") == FoundText.ADD_FAILED
    assert FoundSuggestion.failure(404, None) == FoundText.NO_LONGER_OPEN
    assert "reminders" in FoundSuggestion.confirmation({}, "x")
    assert "already" in FoundSuggestion.confirmation({"decision": "already_on_file"}, "x")
    assert "didn't take it" in FoundSuggestion.confirmation({"where": "harbor_only"}, "x")


def test_words_never_name_apple_apps():
    said = [FoundText.NO_REPLY_ADD, FoundText.CHECK_FAILED, FoundSuggestion.confirmation({}, "x"),
            FoundSuggestion.confirmation({"where": "harbor_only"}, "x"),
            *(read_error({"health": {"last_error": c}}) for c in
              ("no_mail_index", "unreadable", "unsupported_schema", "app_not_connected", "index_timeout",
               "body_timeout", "other", "unexpected:KeyError", "odd"))]
    for line in said:
        assert "Mail" not in line and "Reminders" not in line and "System Settings" not in line, line


def test_read_health():
    assert read_error({}) is None
    assert not read_failed({"health": {"last_error": "body_timeout"}})
    assert read_failed({"health": {"last_error": "no_mail_index"}})


def test_refresh_lists_rows_only_when_live_and_counts_the_notes():
    world = World(listing([row(1), row(2)], stats={"held_recent": 2, "unchecked": 1}))
    found = world.model()
    found.refresh()
    assert [s.id for s in found.rows] == [1, 2] and found.known
    assert (found.held_recent, found.unchecked, found.shows_notes) == (2, 1, True)
    quiet = World(lambda m, p, b: (200, reply(row(1), mode="shadow"))).model()
    quiet.refresh()
    assert quiet.rows == [] and not quiet.shows_notes


def test_refresh_failure_shows_the_check_note_only_with_nothing_found():
    for status in (0, 500):
        found = World(lambda m, p, b, s=status: (s, None)).model()
        found.mode = "live"
        found.refresh()
        assert found.fetch_failed and found.check_failed and found.shows_notes
    world = World(listing([], health={"last_error": "no_mail_index"}))
    found = world.model()
    found.refresh()
    assert found.mail_read_failed and found.shows_notes and found.read_error


def test_refresh_without_reply_ends_at_the_timeout():
    world = World(lambda m, p, b: None)
    found = world.model()
    done = []
    found.refresh(lambda: done.append(1))
    world.fire()
    assert found.fetch_failed and done == [1]
    world.waiting[0](200, reply(row(1)))
    assert done == [1] and found.suggestions == []


def test_a_slow_older_read_never_replaces_a_newer_one():
    world = World(lambda m, p, b: None)
    found = world.model()
    found.refresh()
    found.refresh()
    world.waiting[1](200, reply(row(2)))
    world.waiting[0](200, reply(row(1)))
    assert [s.id for s in found.suggestions] == [2]


def test_add_confirms_and_reads_again():
    def answer(method, path, body):
        if path.endswith("/accept"):
            return 200, {"decision": "accepted", "where": "apple_reminders"}
        return 200, reply(row(2))
    world = World(answer)
    found = world.model()
    found.suggestions, found.mode = FoundSuggestion.items([row(1), row(2)]), "live"
    found.accept(found.suggestions[0])
    assert world.sent == ["POST /assistant/mail_memory/accept", "GET /assistant/mail_memory"]
    assert found.confirmation == "Added “Send the form” to your reminders."
    assert [s.id for s in found.suggestions] == [2] and found.answering is None


def test_confirmation_goes_after_eight_seconds():
    world = World(lambda m, p, b: (200, {}) if m == "POST" else (200, reply()))
    found = world.model()
    found.mode = "live"
    found.accept(FoundSuggestion.items([row(1)])[0])
    assert found.confirmation is not None
    world.t += 9
    for index in range(len(world.timers)):
        world.fire(index)
    assert found.confirmation is None


def test_only_one_answer_at_a_time():
    world = World(lambda m, p, b: None)
    found = world.model()
    items = FoundSuggestion.items([row(1), row(2)])
    found.accept(items[0])
    found.dismiss(items[1])
    assert world.sent == ["POST /assistant/mail_memory/accept"] and found.answering == 1


def test_refused_and_unreachable_each_say_so_on_the_row():
    item = FoundSuggestion.items([row(1)])[0]
    for status, body, said in ((403, {"detail": "Reminders access is off."}, "Reminders access is off."),
                               (502, None, FoundText.ADD_FAILED), (0, None, FoundText.NO_REPLY_ADD)):
        found = World(lambda m, p, b, s=status, d=body: (s, d)).model()
        found.mode = "live"
        found.accept(item)
        assert found.failures[1] == said and found.answering is None and found.confirmation is None


def test_dismiss_unreachable_and_gone():
    item = FoundSuggestion.items([row(1)])[0]
    found = World(lambda m, p, b: (0, None)).model()
    found.dismiss(item)
    assert found.failures[1] == FoundText.NO_REPLY_DISMISS
    gone = World(lambda m, p, b: (404, None) if m == "POST" else (200, reply()))
    other = gone.model()
    other.dismiss(item)
    assert other.failures == {} and gone.sent[-1] == "GET /assistant/mail_memory"


def test_no_answer_in_time_is_unreachable():
    world = World(lambda m, p, b: None)
    found = world.model()
    found.accept(FoundSuggestion.items([row(1)])[0])
    world.fire(0)
    assert found.failures[1] == FoundText.NO_REPLY_ADD and found.answering is None
    assert world.timers[0][0] == 30.0


def test_held_list_loads_and_fails():
    held = [row(7, what="Maybe")]
    world = World(lambda m, p, b: (200, {"held": held}))
    found = world.model()
    found.load_held()
    assert found.held_load == "loaded" and [h.id for h in found.held] == [7]
    broken = World(lambda m, p, b: (500, None)).model()
    broken.load_held()
    assert broken.held_load == "failed"


def test_failures_for_rows_that_left_are_dropped():
    world = World(listing([row(1)]))
    found = world.model()
    found.failures = {1: "a", 9: "b"}
    found.refresh()
    assert found.failures == {1: "a"}


def test_open_email_only_with_a_link():
    opened = []
    item = FoundSuggestion.items([row(1)])[0]
    world = World(lambda m, p, b: None)
    assert not world.model().open_email(item)
    found = world.model(mail_link=lambda i: "https://mail.example/x", open_url=opened.append)
    assert found.can_open(item) and found.open_email(item) and opened == ["https://mail.example/x"]


# ---- after a reset (the page's ctx.api.over)

def _state(found):
    return (found.mode, found.known, [s.id for s in found.suggestions], found.held_load, found.answering,
            dict(found.failures), found.confirmation, found.fetch_failed)


def _broken():
    raise RuntimeError("can't tell")


def test_after_a_reset_nothing_is_asked_timed_or_changed():
    for over in (lambda: True, _broken):                         # an `over` that raises counts as over
        world = World(lambda m, p, b: (200, reply(row(1))))
        found = world.model(over=over)
        found.mode = "live"
        before = _state(found)
        item = FoundSuggestion.items([row(1)])[0]
        for act in (found.refresh, found.load_held, lambda: found.accept(item), lambda: found.dismiss(item)):
            act()
        assert world.sent == [] and world.timers == [] and world.changes == 0 and _state(found) == before


def test_what_was_under_way_at_a_reset_changes_nothing():
    """A read, an Add and its confirmation's timer, all out when Harbor is reset: their answers and timers
    land on a page that has ended, and do nothing."""
    ended = [False]
    world = World(lambda m, p, b: None)                          # every request waits
    found = world.model(over=lambda: ended[0])
    found.mode = "live"
    found.suggestions = FoundSuggestion.items([row(1), row(2)])
    found.refresh()
    found.accept(found.suggestions[0])
    sent, timers = list(world.sent), len(world.timers)
    ended[0] = True
    before, changes = _state(found), world.changes
    for done in world.waiting:
        done(200, {"decision": "accepted"} if done is world.waiting[-1] else reply(row(2)))
    for index in range(len(world.timers)):
        world.fire(index)
    assert world.sent == sent and len(world.timers) == timers
    assert _state(found) == before and world.changes == changes


def test_a_confirmation_timer_set_before_a_reset_does_nothing_after_it():
    ended = [False]
    world = World(lambda m, p, b: (200, {}) if m == "POST" else (200, reply()))
    found = world.model(over=lambda: ended[0])
    found.mode = "live"
    found.accept(FoundSuggestion.items([row(1)])[0])
    assert found.confirmation is not None
    ended[0], changes = True, world.changes
    world.t += 9
    for index in range(len(world.timers)):
        world.fire(index)
    assert found.confirmation is not None and world.changes == changes        # left as it was


def test_a_timer_of_this_model_runs_nothing_once_over():
    """`later` itself isn't wrapped by the page, so the model's own timers check first."""
    ended, ran = [False], []
    world = World(lambda m, p, b: None)
    found = world.model(over=lambda: ended[0])
    found._later(1, lambda: ran.append("before"))
    found._later(1, lambda: ran.append("after"))
    world.fire(0)
    ended[0] = True
    world.fire(1)
    assert ran == ["before"]


def test_once_over_the_page_hears_of_no_change():
    ended = [False]
    world = World(lambda m, p, b: None)
    found = world.model(over=lambda: ended[0])
    found._changed()
    ended[0] = True
    found._changed()
    assert world.changes == 1
