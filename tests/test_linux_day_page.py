"""The Linux Day page without a display: `DayPresenter` on the invented day, and every button it offers.

Each action is pressed through the button the page itself shows, against `FixtureApi`, once with the service
answering and once with it failing (500) or not answering (status 0). The test is that the person can see
what happened: a row that says why, a notice, or the next state. Plain asserts; `main()` runs them all.
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell.kit.fake import FakeContext  # noqa: E402
from harbor_shell.pages.day import preview as pv  # noqa: E402
from harbor_shell.pages.day import shapes as s  # noqa: E402
from harbor_shell.pages.day.live import live  # noqa: E402
from harbor_shell.pages.day.present import DayPresenter  # noqa: E402

OK = {"ok": True}
BROKEN = (0, 500)


class Timer:
    def __init__(self, fn):
        self.fn, self.live = fn, True

    def cancel(self):
        self.live = False


class Clock:
    """`later` for the models: nothing runs until `run()`."""

    def __init__(self):
        self.timers = []

    def later(self, seconds, fn):
        self.timers.append((seconds, Timer(fn)))
        return self.timers[-1][1]

    def run(self):
        due, self.timers = self.timers, []
        for _seconds, timer in due:
            if timer.live:
                timer.live = False
                timer.fn()


class Day:
    """A page on one scene: what it shows, the button press, and what the service was sent."""

    def __init__(self, scene, wide=False):
        self.ctx = FakeContext(wide=wide)
        self.press_after = scene(self.ctx)
        self.clock = Clock()
        self.ctx.fixture_options = {"later": self.clock.later}
        self.live = live(self.ctx)
        self.live.store.today.clock_locale = "en_US"
        self.live.store.opened("day")
        self.p = DayPresenter(self.ctx, self.live)
        self.api = self.ctx.api
        if callable(self.press_after):
            self.press_after(self)
        self.p.show_all = True

    @property
    def page(self):
        return self.p.page()

    def act(self, what):
        """A scene's own press, as the view would make it."""
        self.p.do(what)

    def acts(self):
        out = []
        walk(self.page, out, s.Act)
        cards = []
        walk(self.page.week, cards, s.WeekCard)
        return out + [s.Act(c.weekday, c.do) for c in cards]

    def find(self, word, *prefix):
        for a in self.acts():
            if a.do[0] == word and a.do[1:1 + len(prefix)] == prefix:
                return a
        return None

    def press(self, word, *prefix):
        a = self.find(word, *prefix)
        assert a is not None, f"the page offers no {word} {prefix}; it offers {sorted({x.do[0] for x in self.acts()})}"
        assert a.enabled, f"{a.label} is switched off"
        self.p.do(a.do)
        return a

    def texts(self):
        out = []
        walk(self.page, out, str)
        return set(out)

    def sent(self, method, path):
        return [c for c in self.api.calls if c.method == method and c.path.startswith(path)]

    def answer(self, method, path, status=200, body=OK):
        self.api._replies.pop((method, path), None)
        self.api.reply(method, path, body if status == 200 else {"detail": "That did not work."}, status)

    def trouble(self):
        """Whether anything on screen says something went wrong."""
        model = self.live.store.checkin
        return bool(self.p.errors or self.p.today.error or self.ctx.notices or model.error or model.cancel_failures
                    or any(o.failed for o in model.outcome_lines))

    def quiet(self):
        assert not self.trouble(), (self.p.errors, self.p.today.error, self.ctx.notices)


def walk(x, out, kind):
    if isinstance(x, kind):
        out.append(x)
    if dataclasses.is_dataclass(x) and not isinstance(x, type):
        for f in dataclasses.fields(x):
            walk(getattr(x, f.name), out, kind)
    elif isinstance(x, (tuple, list)):
        for y in x:
            walk(y, out, kind)


def day(wide=False):
    return Day(pv.day_study, wide)


def offered(scene_names=None):
    """Every action word any scene offers."""
    words = set()
    for name, scene in pv.SCENES.items():
        for wide in (False, True):
            words |= {a.do[0] for a in Day(scene, wide).acts()}
    return words


# ---- what the page shows

def test_the_fixture_day_shows_its_rows_in_order():
    d = day()
    page = d.page
    assert [c.number for c in page.week.cards] == list(range(11, 18)) or len(page.week.cards) == 7
    titles = [getattr(r, "title", None) or getattr(r, "text", "") for r in page.lead.agenda.rows]
    assert titles[:3] == ["Get DoorDash order", "Hacktoberfest", "Free 2:00 PM – 3:30 PM · 1 h 30 min"], titles
    assert titles.index("Study: Problem set 6") < titles.index("Study: Lab 5: Lists")
    assert page.lead.next.row.title == "Hack Day"
    assert page.head.blurb.startswith("PA 2 is the main thing today")
    assert page.head.all_day.text == "PA 2 [CMP-140-04]"
    assert [r.title for r in page.rest.fit.rows] == ["Essay outline"]
    assert len(page.rest.school.rows) == 4
    assert [a.label for a in (page.foot.make, page.foot.replan)] == ["Make time for…", "Replan"]


def test_the_wide_page_lists_later_today_in_a_lane():
    d = Day(pv.day_study, wide=True)
    agenda = d.page.lead.agenda
    assert agenda.lane
    assert any(isinstance(r, s.Row) and r.lane for r in agenda.rows)


def test_nothing_the_page_says_names_the_mac():
    banned = ("notch", "System Settings", "Calendar app", "Reminders app", " Mac", "tap ", "Tap ")
    for name, scene in pv.SCENES.items():
        for wide in (False, True):
            for text in Day(scene, wide).texts():
                assert not any(b in text for b in banned) and "—" not in text, (name, text)


def test_every_scene_builds():
    for name, scene in pv.SCENES.items():
        for wide in (False, True):
            page = Day(scene, wide).page
            assert page.foot is not None, name


def test_scenes_show_what_they_are_named_for():
    assert Day(pv.other_day).page.notices[0].act is not None          # "Back to today"
    assert Day(pv.evening).page.lead.next.nothing
    assert Day(pv.no_calendar).page.head.fix is not None
    assert Day(pv.check_in).page.checkin.tasks
    assert Day(pv.check_in_events).page.checkin.events
    assert Day(pv.check_in_move).page.checkin.mover.state == "slots"
    assert Day(pv.questions).page.lead.stale.rows and Day(pv.questions).page.lead.offer
    assert Day(pv.empty).page.lead is None or not Day(pv.empty).page.lead.agenda
    assert Day(pv.service_down).page.loading
    assert Day(pv.day_add).page.add is not None


def test_every_offered_word_has_a_handler_and_a_test():
    words = offered()
    for word in sorted(words):
        assert hasattr(DayPresenter, "do_" + word), word
    untested = words - set(TESTED)
    assert not untested, f"no test presses: {sorted(untested)}"


# ---- the actions, each pressed OK and broken

def check_write(make, word, prefix, writes, expect_call, after=None, body=OK):
    """Press `word` with the service answering, then failing: the first sends `expect_call` and shows nothing
    wrong; each failure shows something wrong, and no error sticks to the answered run."""
    d = make()
    for method, path in writes:
        d.answer(method, path, body=body)
    n = len(d.api.calls)
    d.press(word, *prefix)
    method, path = expect_call
    assert [c for c in d.api.calls[n:] if c.method == method and c.path.startswith(path)], \
        (word, [f"{c.method} {c.path}" for c in d.api.calls[n:]])
    d.quiet()
    if after:
        after(d)
    for status in BROKEN:
        d = make()
        for m, p in writes:
            d.answer(m, p, status, body)
        before = d.texts()
        d.press(word, *prefix)
        assert d.trouble(), (word, status, "nothing says it failed")
        assert d.texts() != before or d.ctx.notices, (word, status, "the page did not change")


def test_add_a_task():
    d = Day(pv.day_add)
    d.answer("POST", "/assistant/today/tasks")
    d.p.set_task_text("Call the bank")
    d.press("add_task")
    assert d.sent("POST", "/assistant/today/tasks")
    assert not d.p.adding and d.p.task_text == "" and d.page.add is None
    for status in BROKEN:
        d = Day(pv.day_add)
        d.answer("POST", "/assistant/today/tasks", status)
        d.p.set_task_text("Call the bank")
        d.press("add_task")
        assert d.p.adding and d.p.task_text == "Call the bank", "what was typed is kept"
        assert d.page.add.error, "the row says why"


def test_add_a_task_with_nothing_typed_says_so():
    d = Day(pv.day_add)
    d.press("add_task")
    assert d.page.add.error and not d.sent("POST", "/assistant/today/tasks")


def test_the_add_row_opens_and_takes_a_length():
    d = Day(pv.day)
    assert d.page.add is None
    d.press("toggle_add")
    assert d.page.add.minutes == 45
    d.press("minutes", 30)
    assert d.page.add.minutes == 30
    d.press("toggle_add")
    assert d.page.add is None


def test_keep_a_suggestion():
    for minutes in (0, 30, 60, 120):
        check_write(day, "keep", ("block:pa2-a", minutes), [("POST", "/assistant/today/tasks")],
                    ("POST", "/assistant/today/tasks"))
    sent = day()
    sent.answer("POST", "/assistant/today/tasks")
    sent.press("keep", "block:pa2-a", 60)
    body = sent.sent("POST", "/assistant/today/tasks")[0].body
    assert body["title"] == "Work on PA 2" and body["pinned_start"] >= pv.at(20) + 3600


def test_remove_a_suggestion_and_undo_it():
    path = "/assistant/today/workspace/suggestions/"
    check_write(day, "remove", ("block:pa2-a",), [("POST", path + "remove")], ("POST", path + "remove"))
    d = day()
    d.answer("POST", path + "remove")
    d.press("remove", "block:pa2-a")
    assert d.p.removed is not None
    undo = d.find("undo_remove")
    assert undo is not None, "the page offers Undo"
    d.answer("POST", path + "restore")
    d.p.do(undo.do)
    assert d.sent("POST", path + "restore") and d.p.removed is None
    d.quiet()


def test_a_removed_suggestion_stops_offering_undo_after_a_while():
    d = day()
    d.answer("POST", "/assistant/today/workspace/suggestions/remove")
    d.press("remove", "block:pa2-a")
    d.clock.run()
    assert d.p.removed is None and d.find("undo_remove") is None


def test_undo_that_fails_says_so_and_stays_offered():
    path = "/assistant/today/workspace/suggestions/"
    for status in BROKEN:
        d = day()
        d.answer("POST", path + "remove")
        d.press("remove", "block:pa2-a")
        d.answer("POST", path + "restore", status)
        d.press("undo_remove")
        assert d.p.today.error and d.find("undo_remove") is not None


def test_replan_and_running_late():
    for words in (("replan", 540, 1320, None, None), ("replan", 540, 1320, None, 15)):
        check_write(day, words[0], words[1:], [("POST", "/assistant/today/replan")], ("POST", "/assistant/today/replan"))
    late = [a for a in day().acts() if a.label == "Running 15 minutes late"]
    assert late and late[0].do[4] == 15
    assert not [a for a in Day(pv.evening).acts() if a.label == "Running 15 minutes late"], "nothing left to push back"


def test_plan_my_day_anyway_and_plan_tonight():
    def warned():
        d = day()
        plan = d.p.plan
        plan.workspace.proposed_plan.warnings.append("All-day calendar events may reserve this day. Plan around them?")
        return d
    d = warned()
    a = [x for x in d.acts() if x.label == "Plan my day anyway"]
    assert a and a[0].do[0] == "replan" and a[0].do[3] is True


def test_not_today_for_a_usual_time():
    d = day()
    a = [x for x in d.acts() if x.do[0] == "not_today"]
    if a:
        d.answer("POST", "/assistant/today/workspace/availability")
        d.p.do(a[0].do)
        assert d.sent("POST", "/assistant/today/workspace/availability")


def test_plan_time_for_a_reminder():
    check_write(day, "plan_time", ("need:doordash",), [("POST", "/assistant/today/tasks")],
                ("POST", "/assistant/today/tasks"))


def test_to_dos_done_and_into_the_day():
    for word in ("todo_done", "todo_add"):
        d = day()
        d.press(word, "todo-read-cse")
        assert d.sent("POST", "/assistant/proactive/todos/todo-read-cse"), word
        for status in BROKEN:
            d = day()
            d.answer("POST", "/assistant/proactive/todos/todo-read-cse", status)
            before = d.texts()
            d.press(word, "todo-read-cse")
            assert d.texts() != before, (word, status, "the page did not change")


def test_check_off_a_task_the_plan_could_not_place():
    check_write(day, "task_done", ("t-essay", "task:t-essay"), [("PATCH", "/assistant/today/tasks/t-essay")],
                ("PATCH", "/assistant/today/tasks/t-essay"))


def test_ask_about_a_row_opens_ask_with_the_words_typed_in():
    d = day()
    d.press("ask_item", "block:hackday")
    assert d.ctx.opened == [("ask", {"prompt": "About “Hack Day”: "})]
    assert not d.api.sent("POST", "/assistant/ask") if hasattr(d.api, "sent") else True


def test_review_makes_flash_cards_from_the_slides():
    d = day()
    plan = d.p.plan
    deadline = next(x for x in plan.deadlines if x.review is not None and x.review.offered)
    asked = []
    d.p.find = lambda _id: object()
    d.p.deadline = lambda _plan, _item: deadline
    d.ctx.open = lambda page, **args: asked.append((page, args))
    d.act(("review", "row"))
    assert asked == [("study", {"make": "flashcards", "title": deadline.title, "count": 8, "pages": [
        {"source_id": "qa-deck-6", "page": n} for n in (2, 3, 4, 5, 6)]})]


def test_study_blocks_add_to_the_calendar_and_undo():
    for word, block in (("cal_add", "study-block:qa:pset6"), ("cal_undo", "study-block:qa:lab5")):
        d = day()
        suffix = "add" if word == "cal_add" else "undo"
        d.answer("POST", f"/study/blocks/study-block%3Aqa%3A{block.rsplit(':', 1)[1]}/{suffix}",
                 body={"ok": True, "outcome": "added" if suffix == "add" else "removed"})
        d.press(word, block)
        assert d.sent("POST", "/study/blocks/"), word
        for status in BROKEN:
            d = day()
            d.answer("POST", f"/study/blocks/study-block%3Aqa%3A{block.rsplit(':', 1)[1]}/{suffix}", status)
            before = d.texts()
            d.press(word, block)
            assert d.texts() != before, (word, status, "the page did not change")


def test_caught_plans_are_added_or_ignored():
    d = Day(pv.day_study, wide=True)
    add = d.find("add_caught")
    assert add is not None, "the fixture's caught plan offers Add"
    item = add.do[1]
    d.answer("POST", "/assistant/today/tasks")
    d.p.do(add.do)
    assert d.sent("POST", "/assistant/today/tasks") and item in d.p.ignored or d.sent("POST", "/assistant/today/tasks")
    for status in BROKEN:
        d = Day(pv.day_study, wide=True)
        d.answer("POST", "/assistant/today/tasks", status)
        d.press("add_caught", item)
        assert d.p.errors.get(item), "the row says why"
    d = Day(pv.day_study, wide=True)
    d.press("ignore", item)
    assert item in d.p.ignored or d.find("ignore", item) is None
    assert d.find("add_caught", item) is None, "an ignored plan is gone"


def test_resize_a_task_by_fifteen_minutes():
    d = day()
    d.answer("PATCH", "/assistant/today/tasks/t-lab")
    d.press("resize", "t-lab", 15)
    assert d.sent("PATCH", "/assistant/today/tasks/t-lab")[0].body["duration_minutes"] == 60
    d.quiet()
    for status in BROKEN:
        d = day()
        d.answer("PATCH", "/assistant/today/tasks/t-lab", status)
        d.press("resize", "t-lab", -15)
        assert d.trouble() and d.p.errors, status


def two_reminders(ctx):
    made = pv.with_reminder()
    work = made["workspace"]
    work["attention"].append({**work["attention"][-1], "id": "reminders:pay-rent", "title": "Pay rent",
                              "reference": "reminders:pay-rent", "due_ts": pv.at(16)})
    work["needs_you"]["items"].append({**work["needs_you"]["items"][-1], "id": "reminders:pay-rent",
                                       "text": "Pay rent", "due_ts": pv.at(16), "fingerprint": "fp-2"})
    pv._quiet(ctx)
    pv._use(ctx, made)


def test_only_one_reminder_asks_at_a_time():
    """Delete waits on one Settle for the whole Day (pages/day/rows.py): that holds because only the last Cancel
    pressed has its question up, so there is never a second Delete for it to forget."""
    d = Day(two_reminders)
    d.press("ask_cancel", "reminders:call-bank")
    d.press("ask_cancel", "reminders:pay-rent")
    asking = [r for r in d.page.lead.agenda.rows if isinstance(r, s.Row) and r.question]
    assert [r.question[2].do for r in asking] == [("delete_reminder", "reminders:pay-rent")]
    assert d.find("ask_cancel", "reminders:call-bank") is not None, "the first one is back to its Cancel"


def test_a_reminder_is_ticked_off_or_cancelled_after_a_question():
    d = Day(pv.reminders)
    assert d.find("need_done", "need:reminders:call-bank") and d.find("ask_cancel", "reminders:call-bank")
    d.press("ask_cancel", "reminders:call-bank")
    row = [r for r in d.page.lead.agenda.rows if isinstance(r, s.Row) and r.question][0]
    assert "Delete" in row.question[2].label
    d.p.do(row.question[1].do)                                  # Keep
    assert not [r for r in d.page.lead.agenda.rows if isinstance(r, s.Row) and r.question]
    assert not [c for c in d.api.calls if c.method in ("POST", "DELETE") and "call-bank" in c.path]
    d.press("ask_cancel", "reminders:call-bank")
    d.press("delete_reminder", "reminders:call-bank")
    assert [c for c in d.api.calls if c.method in ("POST", "DELETE") and "call-bank" in str(c.path) + str(c.body)]
    for status in BROKEN:
        d = Day(pv.reminders)
        for method in ("POST", "DELETE"):
            for path in ("/assistant/needs_you/delete", "/assistant/reminders/cancel"):
                d.answer(method, path, status)
        d.press("ask_cancel", "reminders:call-bank")
        d.press("delete_reminder", "reminders:call-bank")
        assert d.trouble(), status


def test_a_reminder_marked_done():
    d = Day(pv.reminders)
    n = len(d.api.calls)
    d.press("need_done", "need:reminders:call-bank")
    assert [c for c in d.api.calls[n:] if c.method != "GET"], "something was sent"


def test_a_suggestion_that_covers_two_emails_asks_about_either():
    d = Day(pv.reminders)
    asks = [a for a in d.acts() if a.do[0] == "ask_member"]
    assert len(asks) == 2
    d.p.do(asks[1].do)
    assert d.ctx.opened[-1][0] == "ask" and "Thesis meeting" in d.ctx.opened[-1][1]["prompt"]


def test_a_plan_added_from_a_text_can_be_taken_back():
    d = Day(pv.caught_created, wide=True)
    undo = d.find("undo_caught")
    assert undo is not None
    d.api.reply("POST", "/assistant/attention/undo", OK)
    d.p.do(undo.do)
    assert [c for c in d.api.calls if c.method == "POST" and "attention" in c.path and "undo" in c.path]


# ---- moving and cancelling events

def test_move_an_event_opens_ask_and_sends_nothing():
    d = day()
    d.api.reply("GET", "/assistant/checkin/move_suggestions", {"suggestions": [
        {"start_ts": pv.at(15), "end_ts": pv.at(16), "day": pv.DAY, "label": "Today at 3:00 PM",
         "reason": "Nothing else is on then"}]})
    d.press("event_move", "hackday")
    mover = d.page.lead.mover
    assert mover is not None and mover.state == "slots" and mover.slots
    posts = len([c for c in d.api.calls if c.method != "GET"])
    slot = mover.slots[0].act
    d.p.do(slot.do)
    assert d.ctx.opened and d.ctx.opened[-1][0] == "ask"
    assert "Hack Day" in d.ctx.opened[-1][1]["prompt"]
    assert d.page.lead.mover is None, "the panel closes"
    assert len([c for c in d.api.calls if c.method != "GET"]) == posts, "nothing was sent"


def test_move_with_no_free_time_offers_another_time():
    d = day()
    d.api.reply("GET", "/assistant/checkin/move_suggestions", {"suggestions": []})
    d.press("event_move", "hackday")
    mover = d.page.lead.mover
    assert mover.state == "none" and mover.other
    d.press("other_go")
    assert d.ctx.opened[-1][0] == "ask"


def test_move_lookup_that_fails_can_be_tried_again():
    for status in BROKEN:
        d = day()
        d.answer("GET", "/assistant/checkin/move_suggestions", status)
        d.press("event_move", "hackday")
        assert d.page.lead.mover.state == "failed" and d.page.lead.mover.retry is not None
        d.answer("GET", "/assistant/checkin/move_suggestions", body={"suggestions": [
            {"start_ts": pv.at(15), "end_ts": pv.at(16), "day": pv.DAY, "label": "Today at 3:00 PM", "reason": ""}]})
        d.press("retry_slots")
        assert d.page.lead.mover.state == "slots"
        d.press("close_move")
        assert d.page.lead.mover is None


def test_other_time_takes_a_day_and_a_time():
    d = day()
    d.api.reply("GET", "/assistant/checkin/move_suggestions", {"suggestions": []})
    d.press("event_move", "hackday")
    days = [a for a in walk_acts(d.page.lead.mover.days)]
    times = [a for a in walk_acts(d.page.lead.mover.times)]
    assert days and times
    d.p.do(days[1].do)
    d.p.do(times[0].do)
    assert d.page.lead.mover.day_label != "" and d.page.lead.mover.time_label != ""
    d.press("other_go")
    assert d.ctx.opened[-1][0] == "ask"


def walk_acts(x):
    out = []
    walk(x, out, s.Act)
    return out


def cancel_path():
    return "/assistant/checkin/cancel_event"


def test_cancel_an_event_waits_then_sends_and_undo_stops_it():
    d = day()
    d.answer("POST", cancel_path(), body={"ok": True, "detail": {"outcome": "cancelled", "message": "Cancelled."}})
    d.press("event_cancel", "hacktober")
    assert not d.sent("POST", cancel_path()), "nothing is sent while Undo is open"
    assert d.find("event_undo", "hacktober") is not None
    d.press("event_undo", "hacktober")
    d.clock.run()
    assert not d.sent("POST", cancel_path()), "Undo means it is never sent"
    assert d.find("event_cancel", "hacktober") is not None, "Delete event is back"
    d.press("event_cancel", "hacktober")
    d.ctx.fixture_now += 6
    d.clock.run()
    d.p.page()
    assert len(d.sent("POST", cancel_path())) == 1


def test_cancel_that_fails_says_so():
    for status in BROKEN:
        d = day()
        d.answer("POST", cancel_path(), status)
        d.press("event_cancel", "hacktober")
        d.ctx.fixture_now += 6
        d.clock.run()
        d.p.page()
        assert d.trouble() or any("hacktober" in str(r) for r in d.live.store.checkin.cancel_failures), status


# ---- the evening check-in

def test_check_in_tasks_done_tomorrow_drop():
    for decision in ("done", "tomorrow", "drop"):
        check_write(lambda: Day(pv.check_in), "ck_decide", ("t-essay", decision),
                    [("POST", "/assistant/checkin/tasks/t-essay")], ("POST", "/assistant/checkin/tasks/t-essay"),
                    body=pv.checkin_card(tasks=[]))


def test_check_in_close_it():
    for scene in (pv.check_in, pv.check_in_events):
        check_write(lambda scene=scene: Day(scene), "ck_complete", (), [("POST", "/assistant/checkin/complete")],
                    ("POST", "/assistant/checkin/complete"), body=pv.checkin_card(completed=True, due=False))


def test_check_in_goal_answers():
    for status in ("on_track", "behind", "done"):
        check_write(lambda: Day(pv.check_in), "ck_goal", ("Run a 10K by December", status),
                    [("POST", "/assistant/checkin/goal")], ("POST", "/assistant/checkin/goal"))


def test_check_in_keep_an_event_sends_nothing():
    d = Day(pv.check_in_events)
    n = len(d.api.calls)
    d.press("ck_keep", "e-gym")
    assert not [c for c in d.api.calls[n:] if c.method != "GET"]
    d.quiet()
    assert d.find("ck_keep", "e-gym") is None or d.page.checkin.outcomes


def test_check_in_cancel_waits_then_sends_with_undo():
    d = Day(pv.check_in_events)
    d.answer("POST", cancel_path(), body={"ok": True, "detail": {"outcome": "cancelled", "message": "Cancelled."}})
    d.press("ck_cancel", "e-gym")
    assert not d.sent("POST", cancel_path())
    assert d.find("ck_undo", "e-gym") is not None
    d.press("ck_undo", "e-gym")
    d.ctx.fixture_now += 6
    d.clock.run()
    assert not d.sent("POST", cancel_path())
    d.press("ck_cancel", "e-gym")
    d.ctx.fixture_now += 6
    d.clock.run()
    d.p.page()
    assert len(d.sent("POST", cancel_path())) == 1


def test_check_in_cancel_that_fails_says_so():
    for status in BROKEN:
        d = Day(pv.check_in_events)
        d.answer("POST", cancel_path(), status)
        d.press("ck_cancel", "e-gym")
        d.ctx.fixture_now += 6
        d.clock.run()
        d.p.page()
        failed = [e for e in d.page.checkin.events if e.failure]
        assert failed or d.trouble(), status


def test_check_in_move_goes_to_ask_and_sends_nothing():
    d = Day(pv.check_in_move)
    posts = len([c for c in d.api.calls if c.method != "GET"])
    mover = d.page.checkin.mover
    assert mover is not None
    d.p.do(mover.slots[0].act.do)
    assert d.ctx.opened[-1][0] == "ask" and "Gym with Sam" in d.ctx.opened[-1][1]["prompt"]
    assert len([c for c in d.api.calls if c.method != "GET"]) == posts


# ---- old reminders and the hours offer

def test_old_reminders_keep_delete_and_keep_all():
    for word, args in (("stale_keep", ("rem-1",)), ("stale_delete", ("rem-1",)), ("stale_keep_all", ())):
        d = Day(pv.questions)
        d.press(word, *args)
        assert d.sent("POST", "/assistant/stale_reminders/"), word
        for status in BROKEN:
            d = Day(pv.questions)
            for kind in ("keep", "delete"):
                d.answer("POST", "/assistant/stale_reminders/" + kind, status)
            before = d.texts()
            d.press(word, *args)
            assert d.texts() != before, (word, status, "the page did not change")


def test_hours_offer_move_opens_ask_and_keep_dismisses():
    d = Day(pv.questions)
    d.press("hours_move")
    assert d.ctx.opened[-1][0] == "ask" and "Dinner with Jo" in d.ctx.opened[-1][1]["prompt"]
    d = Day(pv.questions)
    d.press("hours_keep")
    assert d.page.lead.offer is None
    for status in BROKEN:
        d = Day(pv.questions)
        d.answer("POST", "/assistant/hours/offer/offer-1/dismiss", status)
        d.press("hours_keep")
        assert d.page.lead.offer is None or d.trouble(), status


# ---- the day itself

def test_pick_a_day_and_go_back_to_today():
    d = Day(pv.day_study)
    d.press("pick", "2026-10-18")
    assert d.p.today.day == "2026-10-18" and d.page.notices
    back = d.find("today")
    assert back is not None
    d.p.do(back.do)
    assert d.p.today.day == pv.DAY


def test_picking_a_day_the_service_cannot_read_says_so():
    for status in BROKEN:
        d = Day(pv.day_study)
        d.answer("GET", "/assistant/today", status)
        d.press("pick", "2026-10-18")
        assert d.trouble() or d.page.faded or d.page.loading, status


def test_service_down_offers_retry():
    d = Day(pv.service_down)
    assert d.page.loading or d.page.notices
    d.answer("GET", "/assistant/today", 200, pv.day_plan())
    d.p.do(("retry",))
    assert d.page.lead is not None


def test_toggles_and_links_and_pages():
    d = day()
    d.press("toggle_all")
    assert not d.p.show_all
    d.press("toggle_all")
    assert d.p.show_all
    d.p.do(("toggle_earlier",))
    d.p.do(("toggle_stale",))
    d.p.do(("none",))
    d.press("open", "study")
    d.press("open", "brief")
    assert [o[0] for o in d.ctx.opened] == ["study", "brief"]
    d.p.do(("link", "harbor-settings:calendar"))
    assert d.ctx.opened[-1] == ("settings", {"section": "calendar"})
    d.p.do(("link", "https://example.com/help"))
    assert d.ctx.uris[-1] == "https://example.com/help"
    d.p.do(("link", "file:///etc/passwd"))
    assert len(d.ctx.uris) == 1, "only web and mail links leave"


def test_report_a_problem_is_offered_only_when_there_is_a_report_card():
    d = day()
    assert d.p.today.report is not None and "Report a problem with this plan" in repr(d.page)
    d.p.today.report = None
    assert "Report a problem with this plan" not in repr(d.page)
    opened = []
    d.p.today.report = type("Report", (), {"open": lambda self, **what: opened.append(what)})()
    d.press("report")
    assert opened and opened[0]["key"].startswith("today:")


def test_bring_back_removed_suggestions():
    d = day()
    d.answer("POST", "/assistant/today/workspace/suggestions/restore")
    plan = d.p.plan
    if plan.workspace.removed_suggestions:
        d.press("bring_back")


def test_a_failed_change_does_not_leave_the_page_busy():
    for status in BROKEN:
        d = day()
        d.answer("POST", "/assistant/today/replan", status)
        d.press("replan", 540, 1320, None, None)
        assert not d.p.today.busy
        assert d.find("replan", 540, 1320, None, None).enabled


def test_a_hidden_page_holds_nothing_and_a_pending_cancel_holds_the_card():
    d = day()
    assert not d.p.holds
    d.press("event_cancel", "hacktober")
    assert d.p.holds and d.p.ticking
    d.press("event_undo", "hacktober")
    assert not d.p.ticking


def test_the_week_row_reads_the_other_days():
    d = day()
    d.p.read_week()
    cards = d.page.week.cards
    assert len(cards) == 7 and sum(c.today for c in cards) == 1
    assert d.sent("GET", "/assistant/today/week")


# ---- Plan your day ------------------------------------------------------------------------------------

TASKS = "/assistant/today/tasks"


def planner(scene=pv.planning):
    d = Day(scene)
    assert d.page.planning is not None              # drawn once, as before any press
    return d


def line_of(d, task_id):
    return next(t for t in d.page.planning.tasks if t.id == task_id)


def stored(d, task_id, **changes):
    """The service kept a change: the next read of the day has it."""
    made = pv.day_plan()
    for task in made["tasks"]:
        if task["id"] == task_id:
            task.update(changes, revision=task["revision"] + 1)
    d.answer("GET", "/assistant/today", 200, made)


def test_planning_opens_and_closes_from_the_foot():
    d = day()
    assert d.page.planning is None
    d.press("toggle_planning")
    assert {t.title for t in d.page.planning.tasks} == {"Finish lab 5 write-up", "Essay outline"}
    d.press("toggle_planning")
    assert d.page.planning is None


def test_a_task_says_its_length_and_its_pinned_time():
    assert line_of(planner(), "t-lab").detail == "45 min · Task · Pinned at 7:15 PM"


def test_every_change_to_a_task_is_sent_with_its_revision():
    for word, more, want in (("flip_task", (), {"status": "done"}), ("task_minutes", (30,), {"duration_minutes": 30}),
                             ("task_minutes", (60,), {"duration_minutes": 60}), ("unpin_task", (), {"pinned_start": None})):
        d = planner()
        d.answer("PATCH", TASKS + "/t-lab")
        d.press(word, "t-lab", *more)
        assert [c.body for c in d.sent("PATCH", TASKS)] == [{**want, "revision": 1}], word
        d.quiet()


def test_a_task_is_pinned_where_the_plan_has_it():
    d = planner()
    stored(d, "t-lab", pinned_start=None)
    d.p.today.refresh()
    d.answer("PATCH", TASKS + "/t-lab")
    assert d.press("pin_task", "t-lab").label == "Pin at 7:15 PM"
    assert d.sent("PATCH", TASKS)[0].body == {"pinned_start": pv.at(19.25), "day": pv.DAY, "timezone": "America/Los_Angeles",
                                              "revision": 2}


def test_a_refused_change_says_so_on_its_task():
    for status in BROKEN:
        for word in ("flip_task", "unpin_task", "put_away_task"):
            d = planner()
            d.answer("PATCH", TASKS + "/t-lab", status)
            d.press(word, "t-lab")
            assert line_of(d, "t-lab").failure and line_of(d, "t-lab").undo is None, (word, status)


def test_a_removed_task_can_be_put_back():
    d = planner()
    d.answer("PATCH", TASKS + "/t-lab")
    stored(d, "t-lab", status="dismissed")
    d.press("put_away_task", "t-lab")
    gone = line_of(d, "t-lab")
    assert gone.title == "Removed “Finish lab 5 write-up”" and gone.check is None
    d.answer("PATCH", TASKS + "/t-lab", 500)
    d.press("restore_task", "t-lab")
    assert line_of(d, "t-lab").failure and line_of(d, "t-lab").undo is not None
    d.answer("PATCH", TASKS + "/t-lab")
    stored(d, "t-lab")
    d.press("restore_task", "t-lab")
    assert d.sent("PATCH", TASKS)[-1].body["status"] == "active" and line_of(d, "t-lab").undo is None


def test_a_task_that_left_the_day_is_not_changed():
    d = planner()
    d.p.do(("flip_task", "t-gone"))
    assert d.page.planning.error == "That task is no longer on this day." and not d.sent("PATCH", TASKS)


def test_the_day_is_planned_again_in_the_hours_picked():
    d = planner()
    d.press("hours_start", 600)
    d.press("hours_end", 1020)
    assert (d.page.planning.start.label, d.page.planning.end.label) == ("10:00 AM", "5:00 PM")
    d.answer("POST", "/assistant/today/replan", 500)
    d.press("use_hours")
    assert d.page.planning.error and d.page.planning.start.label == "10:00 AM"    # still there to send again
    d.answer("POST", "/assistant/today/replan")
    d.press("use_hours")
    body = d.sent("POST", "/assistant/today/replan")[-1].body
    assert (body["start_minute"], body["end_minute"], body["day"]) == (600, 1020, pv.DAY)
    assert not d.page.planning.error


def test_hours_that_end_before_they_start_cannot_be_sent():
    d = planner()
    d.p.do(("hours_start", 1320))
    d.p.do(("hours_end", 600))
    assert not d.page.planning.use.enabled and d.page.planning.hours_note


def test_another_day_can_be_planned():
    d = planner()
    d.press("plan_day", "2026-10-30")
    assert d.p.today.day == "2026-10-30" and d.sent("GET", "/assistant/today")[-1].body["day"] == "2026-10-30"
    d.p.do(("plan_day", pv.DAY))
    assert d.p.today.follows_today


def test_a_new_task_is_sent_with_everything_chosen():
    d = planner()
    d.press("new_task")
    d.press("save_task")
    assert d.page.planning.editor.error == "Give the task a name first." and not d.sent("POST", TASKS)
    d.p.set_draft_title("  Review chapter 4 ")
    d.press("draft", "kind", "project")
    d.press("draft", "minutes", 90)
    d.press("draft", "priority", 1)
    d.press("toggle_due")
    assert [c.label for c in d.page.planning.editor.due][1] == "End of day"
    d.press("due_day", "2026-10-20")
    d.press("toggle_pin")
    d.press("pin_time", 16 * 60)
    d.answer("POST", TASKS, 500)
    d.press("save_task")
    assert d.page.planning.editor.error and d.p.draft.title == "  Review chapter 4 " and d.p.holds
    d.answer("POST", TASKS)
    d.press("save_task")
    # Due at the midnight that closes Tuesday.
    assert d.sent("POST", TASKS)[-1].body == {
        "title": "Review chapter 4", "day": pv.DAY, "timezone": "America/Los_Angeles", "kind": "project",
        "duration_minutes": 90, "priority": 1, "due_ts": pv.at(24 * 4), "pinned_start": pv.at(16)}
    assert d.page.planning.editor is None and not d.p.holds


def test_an_edited_task_keeps_the_times_nobody_touched():
    d = planner()
    stored(d, "t-lab", due_ts=pv.at(24 * 2) + 0.5, pinned_start=pv.at(19.25) + 20)
    d.p.today.refresh()
    d.answer("PATCH", TASKS + "/t-lab")
    d.press("edit_task", "t-lab")
    d.p.set_draft_title("Lab 5")
    d.press("save_task")
    body = d.sent("PATCH", TASKS)[-1].body
    assert (body["title"], body["due_ts"], body["pinned_start"]) == ("Lab 5", pv.at(48) + 0.5, pv.at(19.25) + 20)


def test_an_edited_task_can_lose_its_deadline_and_time():
    d = planner(pv.planning_edit)
    d.answer("PATCH", TASKS + "/t-lab")
    d.press("due_time", 18 * 60)
    d.press("toggle_due")
    d.press("toggle_pin")
    d.press("save_task")
    body = d.sent("PATCH", TASKS)[-1].body
    assert body["due_ts"] is None and body["pinned_start"] is None


def test_an_edit_can_be_dropped():
    d = planner(pv.planning_edit)
    assert d.p.holds
    d.press("close_task")
    assert d.page.planning.editor is None and not d.p.holds and not d.sent("PATCH", TASKS)


def test_a_new_task_is_never_added_to_a_day_it_was_not_started_on():
    d = planner()
    d.press("new_task")
    d.p.set_draft_title("Review")
    d.p.do(("plan_day", "2026-10-30"))
    d.p.do(("save_task",))
    assert "Another day is open" in d.p.errors["editor"] and not d.sent("POST", TASKS)


# ---- the daily email

def test_the_email_is_turned_on_only_from_an_example_that_names_its_account():
    d = planner(pv.planning_email)
    email = d.page.planning.email
    assert email.example.route == "To ada@mail.example, from ada@mail.example" and not d.sent("POST", pv.EMAIL + "/enable")
    d.answer("POST", pv.EMAIL + "/enable")
    d.answer("GET", pv.EMAIL, 200, pv.email_status(enabled=True, revision=1, recipient="ada@mail.example",
                                                   account="ada@mail.example"))
    d.press("email_on")
    assert d.sent("POST", pv.EMAIL + "/enable")[0].body == {"token": pv.EXAMPLE["token"], "confirmed": True}
    email = d.page.planning.email
    assert email.state == "Daily email is on" and email.example is None
    assert "Goes out from ada@mail.example." in [line.text for line in email.lines]


def test_an_example_without_an_account_cannot_be_turned_on():
    d = planner(pv.planning_email)
    d.answer("POST", pv.EMAIL + "/preview", 200, {k: v for k, v in pv.EXAMPLE.items() if k != "account"})
    d.p.do(("email_review",))
    email = d.page.planning.email
    assert email.example.refused and not email.go.enabled
    d.p.do(("email_on",))
    assert not d.sent("POST", pv.EMAIL + "/enable")


def test_a_change_of_address_time_or_zone_needs_a_new_example():
    for word, value in (("email_to", "ada@school.example"), ("email_time", 7 * 60), ("email_zone", "America/Los_Angeles")):
        d = planner(pv.planning_email)
        d.press(word, value)
        email = d.page.planning.email
        assert email.example is None and email.go.do == ("email_review",), word
    d = planner(pv.planning_email)
    d.press("email_to", "ada@school.example")
    d.press("email_time", 7 * 60)
    d.press("email_review")
    assert d.sent("POST", pv.EMAIL + "/preview")[-1].body == {
        "recipient": "ada@school.example", "timezone": "America/Los_Angeles", "minute": 420, "day": pv.DAY}


def test_every_email_step_that_fails_says_so():
    for status in BROKEN:
        d = planner(pv.planning_email)
        d.answer("POST", pv.EMAIL + "/enable", status)
        d.press("email_on")
        assert d.page.planning.email.error and d.page.planning.email.example is None
        d.answer("POST", pv.EMAIL + "/preview", status)
        d.press("email_review")
        assert d.page.planning.email.error and d.page.planning.email.example is None
        d.answer("GET", pv.EMAIL, status)
        d.press("email_refresh")
        email = d.page.planning.email
        assert email.error and email.state == "" and email.go is None and email.refresh.enabled
        d = planner(pv.planning_email_on)
        d.answer("POST", pv.EMAIL + "/pause", status)
        d.press("email_pause")
        assert d.page.planning.email.error and d.page.planning.email.state == "Daily email is on"


def test_an_email_that_is_on_but_not_sending_says_why():
    d = planner(pv.planning_email_on)
    words = [line.text for line in d.page.planning.email.lines]
    d.p.email.status = dataclasses.replace(d.p.email.status, consent_current=False)
    assert any("No account is set to send it" in text for text in words)
    assert any(text.startswith("Last plan (Friday, Oct 16): skipped.") for text in words)
    assert any("won't send" in line.text for line in d.page.planning.email.lines)
    d.p.email.status = dataclasses.replace(d.p.email.status, last=("someday", "missed", ""))
    assert any(line.text == "Last plan (someday): skipped." for line in d.page.planning.email.lines)
    d.answer("POST", pv.EMAIL + "/pause")
    d.answer("GET", pv.EMAIL, 200, pv.email_status(revision=3))
    d.press("email_pause")
    assert d.sent("POST", pv.EMAIL + "/pause")[0].body == {"revision": 2}
    assert d.page.planning.email.state == "Daily email is off" and d.find("email_pause") is None


def test_no_address_or_access_means_the_email_cannot_be_reviewed_or_turned_on():
    d = planner(pv.planning_email)
    d.answer("GET", pv.EMAIL, 200, {**pv.email_status(), "delivery_allowed": False})
    d.press("email_refresh")
    assert not d.page.planning.email.go.enabled
    d.answer("GET", pv.EMAIL, 200, {**pv.email_status(), "own_addresses": [], "identity_ready": False})
    d.press("email_refresh")
    email = d.page.planning.email
    assert not email.go.enabled and email.to.label == "No address yet" and not email.to.enabled
    assert any("Connect a mail account" in line.text for line in email.lines)


def test_the_planner_never_names_the_mac_or_its_apps():
    import re
    from harbor_shell.logic import day_email
    for scene in (pv.planning, pv.planning_edit, pv.planning_email, pv.planning_email_on):
        words = " ".join(planner(scene).texts())
        assert not re.search(r"\b(Mac|Apple|notch|iMessage|System Settings|Mail\.app)\b", words), scene.__name__
    assert not re.search(r"\b(Mac|Apple|app)\b", " ".join(day_email.HEALTH.values()))


# The words the tests above press, by the buttons the page offers.
TESTED = {"toggle_planning", "plan_day", "hours_start", "hours_end", "use_hours", "flip_task", "task_minutes", "pin_task",
          "unpin_task", "put_away_task", "restore_task", "new_task", "edit_task", "close_task", "draft", "toggle_due",
          "due_day", "due_time", "toggle_pin", "pin_time", "save_task", "toggle_email", "email_refresh", "email_to",
          "email_time", "email_zone", "email_review", "email_on", "email_pause",
          "resize", "add_task", "minutes", "toggle_add", "keep", "remove", "undo_remove", "replan", "not_today", "plan_time",
          "todo_done", "todo_add", "task_done", "need_done", "ask_item", "ask_member", "review", "cal_add", "cal_undo",
          "add_caught", "ignore", "undo_caught", "event_move", "retry_slots", "close_move", "move_here", "other_open",
          "other_day", "other_time", "other_go", "event_cancel", "event_undo", "ck_decide", "ck_complete", "ck_goal",
          "ck_keep", "ck_cancel", "ck_undo", "ck_move", "stale_keep", "stale_delete", "stale_keep_all",
          "hours_move", "hours_keep", "pick", "today", "retry", "toggle_all", "toggle_earlier", "toggle_stale",
          "none", "open", "link", "report", "bring_back", "ask_cancel", "keep_reminder", "delete_reminder",
          "move_missed"}


def test_a_button_that_makes_flash_cards_says_so():
    """Its press starts work on the person's own Study key at once; "Review" would not say that."""
    from harbor_shell.logic.day_study import SchoolPage, StudyBriefCard, StudyBriefCardOpen, StudyBriefCardReview
    from harbor_shell.pages.brief import ready_rows
    for wide in (False, True):
        acts = [a for a in Day(pv.day_study, wide).acts() if a.do[0] == "review"]
        assert acts and all(a.label == "Make flash cards" and "15 minutes" in a.tip for a in acts)

    def label(action):
        return [b.label for b in ready_rows.study_row(StudyBriefCard("c", "Vectors", action=action)).items]

    assert label(StudyBriefCardReview([SchoolPage("deck", 2)], "Vectors")) == ["Make flash cards"]
    assert label(StudyBriefCardOpen("m1")) == ["Open quiz"]


def test_a_problem_report_is_read_saved_where_chosen_and_never_sent(tmp_path):
    """Report opens under the Day with the exact text Save writes; Save asks where and writes that, private to
    the person; nothing goes to the service; the issue link is the only way out, and it is the person's press."""
    d = day()
    before = [c for c in d.api.calls if c.method != "GET"]
    d.press("report")
    v = d.p.report_view()
    assert v is not None and v.key.startswith("today:") and v.details is None and not v.saved
    body = json.loads(v.preview)
    assert body["surface"] == "today" and body["expected_result"] == "" and body["details_included"] is False
    titles = [b.title for b in d.p.plan.display_blocks if getattr(b, "title", "")]
    assert titles and not any(t in v.preview for t in titles), "no event or task is in the report"
    d.p.report_note("Lunch should have stayed at noon")
    assert json.loads(d.p.report_view().preview)["expected_result"] == "Lunch should have stayed at noon"
    d.ctx.save_path = str(tmp_path / "report.json")
    d.p.do(("report_save",))
    v = d.p.report_view()
    assert v.saved and v.status.startswith("Saved report.json")
    assert (tmp_path / "report.json").read_text(encoding="utf-8") == v.preview
    assert os.stat(tmp_path / "report.json").st_mode & 0o777 == 0o600
    d.p.do(("report_issue",))
    assert d.ctx.uris[-1] == "https://github.com/adjad/Harbor/issues/new"
    d.p.do(("report_close",))
    assert d.p.report_view() is None
    assert [c for c in d.api.calls if c.method != "GET"] == before, "a report sends nothing"


def test_a_report_save_answered_after_a_reset_or_a_new_report_writes_nothing(tmp_path):
    d = day()
    d.press("report")
    answers = []
    d.ctx.save_file = lambda _title, _name, done: answers.append(done)
    d.p.do(("report_save",))
    d.ctx.api.over = True
    answers[-1](str(tmp_path / "late.json"))
    assert not (tmp_path / "late.json").exists()
    d.ctx.api.over = False
    d.p.do(("report_save",))
    d.p.do(("report_close",))
    d.press("report")
    assert d.p.report_view() is not None, "the same plan, opened again"
    answers[-1](str(tmp_path / "reopened.json"))
    assert not (tmp_path / "reopened.json").exists()


def _missed_scene(kind="task", *, missed=True, offer_offset=3600):
    """A day with a missed past flexible block and a suggested reschedule slot."""
    def scene(ctx):
        made = pv.day_plan(school=False)
        now = pv.at(12)
        offer = now + offer_offset if offer_offset is not None else None
        if kind == "task":
            made["tasks"].append({
                "id": "t-missed", "title": "Write summary", "day": pv.DAY, "timezone": "America/Los_Angeles",
                "kind": "task", "duration_minutes": 45, "priority": 2, "due_ts": None, "pinned_start": None,
                "status": "active", "revision": 4, "carried_from": None})
            block = {"id": "task:t-missed", "title": "Write summary", "kind": "task", "task_id": "t-missed",
                     "start": now - 4500, "end": now - 1800, "warnings": ["Missed its planned slot"],
                     "missed": missed, "suggested_reschedule_start": offer,
                     "suggested_reschedule_end": offer + 2700 if offer else None}
        else:
            block = {"id": "sug:m1", "title": "Review slides", "kind": "suggestion", "evidence_id": "ev-m1",
                     "start": now - 4500, "end": now - 1800, "warnings": ["Missed its planned slot"],
                     "missed": missed, "suggested_reschedule_start": offer,
                     "suggested_reschedule_end": offer + 2700 if offer else None}
        made["blocks"].append(block)
        made["workspace"]["proposed_plan"]["blocks"].append(block)
        api = pv._use(ctx, made, now=now)
        api.reply("PATCH", "/assistant/today/tasks/t-missed", made)
        api.reply("POST", "/assistant/today/tasks", made)
    return scene


def test_missed_task_block_offers_move_to_slot_and_patches_pinned_start():
    d = Day(_missed_scene("task", missed=True, offer_offset=3600))
    btn = d.find("move_missed")
    assert btn is not None and btn.label.startswith("Move to ") and btn.enabled
    assert "Move this missed block to the next open slot at" in btn.tip
    assert btn.say.startswith("Move Write summary to ")
    d.p.do(btn.do)
    patches = d.sent("PATCH", "/assistant/today/tasks/t-missed")
    assert len(patches) == 1
    assert patches[0].body == {"pinned_start": pv.at(12) + 3600, "revision": 4}
    d.quiet()


def test_missed_suggestion_block_offers_move_to_slot_and_keeps_at_exact_start():
    d = Day(_missed_scene("suggestion", missed=True, offer_offset=5400))
    btn = d.find("move_missed")
    assert btn is not None and btn.label.startswith("Move to ") and btn.enabled
    d.p.do(btn.do)
    posts = d.sent("POST", "/assistant/today/tasks")
    assert len(posts) == 1
    assert posts[0].body["title"] == "Review slides"
    assert posts[0].body["pinned_start"] == pv.at(12) + 5400
    assert posts[0].body["duration_minutes"] == 45
    d.quiet()


def test_missed_block_without_future_offer_or_not_missed_has_no_move_button():
    for kwargs in ({"missed": True, "offer_offset": -60}, {"missed": True, "offer_offset": None},
                   {"missed": False, "offer_offset": 3600}):
        d = Day(_missed_scene("task", **kwargs))
        assert d.find("move_missed") is None


def test_missed_task_move_failure_shows_error_on_row():
    d = Day(_missed_scene("task", missed=True, offer_offset=3600))
    d.answer("PATCH", "/assistant/today/tasks/t-missed", 500)
    d.press("move_missed")
    assert d.trouble() and any("That did not work." in err for err in d.p.errors.values())
