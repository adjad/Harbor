"""What the Brief shows on Linux (pages/brief/present.py) for an invented day, with no display."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell.kit.fake import FakeContext  # noqa: E402
from harbor_shell.logic import proactive_actions as pa  # noqa: E402
from harbor_shell.logic.day_types import DayCalendar, NeedsYouRowAction  # noqa: E402
from harbor_shell.logic.day_study import StudyDaySummary, due_short, slide_pages  # noqa: E402
from harbor_shell.pages.brief import preview, present  # noqa: E402
from harbor_shell.pages.day.live import live  # noqa: E402


class Timers(list):
    """Timers that run only when a test says so."""

    def __call__(self, seconds, fn):
        timer = type("Timer", (), {"cancel": lambda t: self.remove(entry) if entry in self else None})()
        entry = (seconds, fn)
        self.append(entry)
        return timer


def opened(day, now=preview.NOW, **others):
    ctx = FakeContext()
    api = preview.use(ctx, day, now, **others)
    timers = Timers()
    ctx.fixture_options = {"later": timers}
    store = live(ctx).store
    store.opened("brief")
    store.timers, store.ctx, store.fake = timers, ctx, api
    return store


def lists(store, side_by_side=False, scale=1.0):
    return present.lists(store, store.brief_plan, present.proactive_of(store), side_by_side, scale)


def busy(**options):
    return opened(preview.plan(preview.proactive_state(**options), study=True))


# ---- the top of the page

def test_header_and_a_quiet_status():
    store = busy()
    assert present.header(store).title == "Saturday, October 17"
    assert present.header(store).updated == "Updated 1:06 PM"
    assert present.header(store).ready and present.statuses(store) == []


def test_refresh_composes_and_says_so():
    store = busy()
    store.fake.hold = True
    store.feed.compose()
    assert present.header(store).refreshing and not present.header(store).ready
    assert present.Status("working", present.COMPOSING) in present.statuses(store)
    store.feed.compose()
    assert len(store.fake.sent("POST", "/assistant/daily_summary")) == 1


def test_a_building_brief_names_what_it_waits_for():
    store = opened(preview.variant("building"))
    (status,) = present.statuses(store)
    assert (status.kind, status.text) == ("working", "Building your Brief…")
    assert status.help == "Waiting for Mail, Messages and Calendar"
    shown = lists(store)
    assert shown.calendar == "Calendar is still coming in"


def test_a_service_that_does_not_answer_is_a_wait_not_an_error():
    ctx = FakeContext()
    preview.use(ctx, {})
    ctx.api.reply("GET", "/assistant/today", None, 0)
    ctx.fixture_options = {"later": Timers()}
    ctx.api.hold = True
    store = live(ctx).store
    store.opened("brief")
    assert store.brief_plan is None
    assert present.statuses(store) == [present.Status("working", present.LOADING)]


def test_finish_setup_counts_each_source_once_until_setup_is_done():
    store = opened(preview.variant("blocked"))
    unread = present.proactive_of(store).unread_sources(present.coverage(store.brief_plan))
    assert present.finish_setup(unread, False) == "Finish setup · 4"
    assert present.finish_setup(unread, True) is None
    assert present.finish_setup([], False) is None


# ---- YOUR LISTS

def test_the_lists_of_the_mac_picture():
    shown = lists(busy())
    assert shown.calendar == "All day: PA 2 [CMP-140-04] · 11:45 AM Hack Day · 12:00 PM Hacktoberfest"
    assert (shown.todo_heading, shown.todo_link) == ("TO-DOS · 6", "All 6")
    assert [(r.line.title, r.line.due) for r in shown.todos] == [("Readings", "5 PM"), ("Go to Trader Joe's", "5:30 PM")]
    assert shown.school_heading == "SCHOOL · 2 DUE TODAY"
    assert [(r.title, r.course, r.due) for r in shown.school] == [("Problem set 6", "MATH 110", "Today 5:00 PM"),
                                                                 ("Lab 5: Lists", "CS 101", "Today 11:59 PM")]
    assert shown.thread_heading == "NEEDS ATTENTION · 1 REPLY"
    assert [(r.who, r.reply, r.time) for r in shown.threads] == [("Jo Tanaka", True, "Fri"), ("Lee Park", False, "9:48 AM")]
    # Emails are the Emails tab's; only texts are listed here.
    assert all(r.icon == "message" for r in shown.threads)
    assert shown.split


def test_side_by_side_shows_one_more_and_large_text_takes_one_column():
    store = busy()
    assert len(lists(store, side_by_side=True).todos) == 3
    assert not lists(store, side_by_side=True).split and not lists(store, scale=1.3).split


def test_equal_values_need_no_redraw():
    store = busy()
    before = lists(store)
    assert lists(store) == before
    store.actions.show_all_todos = True
    after = lists(store)
    assert after != before and (len(after.todos), after.todo_link) == (6, "Fewer")


def test_later_hides_a_row_until_the_morning_and_the_next_one_takes_its_place():
    store = busy()
    row = lists(store).todos[0]
    assert [i.icon for i in row.controls.icons] == ["snooze", "check", "close"]
    assert store.needs.later(pa.brief_row_todo(row.todo))
    assert row.id not in [r.id for r in lists(store).todos] and len(lists(store).todos) == 2
    store.ctx.fixture_now += 24 * 3600
    assert not store.needs.is_hidden(pa.brief_row_todo(row.todo))


def test_clear_goes_to_the_row_s_own_route_and_a_failure_is_said_on_the_row():
    store = busy()
    row = lists(store).todos[0]
    path = "/" + pa.brief_row_todo(row.todo).route.strip("/") + "/" + row.id + "/clear"
    store.fake.reply("POST", path, {"detail": "no"}, 500)
    answers = []
    store.needs.perform(NeedsYouRowAction.CLEAR, pa.brief_row_todo(row.todo), answers.append)
    assert answers == [False] and store.fake.sent("POST", path)
    assert lists(store).todos[0].failure


def test_checking_off_goes_through_the_engine():
    store = busy()
    row = lists(store).todos[0]
    assert pa.check_route(row.todo) is pa.CheckRoute.ENGINE
    store.actions.toggle_done(row.todo, store.today)
    assert store.actions.is_done(row.todo)


def test_an_opened_text_shows_its_actions_and_takes_the_full_width():
    store = busy()
    jo = lists(store).threads[0]
    store.actions.expanded.add(jo.id)
    shown = lists(store)
    assert shown.threads[0].opened and not shown.split
    assert shown.threads[0].open_label == "Open your messages ↗"


def test_nothing_read_is_never_an_all_clear():
    shown = lists(opened(preview.variant("blocked")))
    assert shown.calendar.startswith("Harbor can't see your calendar yet")
    assert "No to-dos in what Harbor could read" in shown.calendar
    assert lists(opened(preview.variant("empty"))).calendar == "Nothing on your calendar today · No to-dos"


def test_skipped_newsletters_open_in_place():
    day = preview.plan(preview.proactive_state(), study=True)
    stats = day["workspace"]["proactive"]["stats"]
    stats.update(filtered=3, cut={"mail": 2, "reminders": 1},
                 filtered_rows=[{"id": "n1", "source": "mail", "sender": "Corner Shop <news@shop.example>", "title": "",
                                 "ts": preview.NOW - 3600}])
    store = opened(day)
    foot = lists(store).foot
    assert (foot.cut, foot.skipped_label, foot.skipped) == ("2 more not shown", "Skipped 3 newsletters · Show", ())
    assert lists(store).todo_cut == "1 more not shown"
    store.actions.show_skipped = True
    foot = lists(store).foot
    assert foot.skipped_label == "Hide skipped" and foot.not_listed == "+2 older not listed"
    assert (foot.skipped[0].text, foot.skipped[0].time) == ("Corner Shop · (no subject)", "9:32 AM")


# ---- one row's room

@pytest.mark.parametrize("width, title, fixed, extra, want", [
    (400, 100, 30, 80, (100, 30, 80)),      # everything fits whole
    (250, 100, 30, 200, (100, 30, 106)),    # who it is from is cut first
    (180, 100, 30, 200, (100, 30, 0)),      # and left out rather than cut to a sliver
    (160, 300, 30, 200, (150, 3, 0)),       # a long title keeps its least room
    (250, 300, 30, 200, (213, 30, 0)),      # and gives way to the due word past it
    (100, 60, None, None, (60, 0, 0))])
def test_row_widths(width, title, fixed, extra, want):
    assert present.row_widths(width, 7, title, fixed, extra, 150, 48) == want


# ---- words shared with Study

@pytest.mark.parametrize("pages, want", [([], ""), ([4], "p. 4"), ([4, 5, 6], "pp. 4–6"), ([5, 2, 7, 2, 0], "pp. 2, 5, 7"),
                                         ([1, 2, 3, 8], "pp. 1–3, 8")])
def test_slide_pages(pages, want):
    assert slide_pages(pages) == want


@pytest.mark.parametrize("hours, extra, want", [
    (23.5, {}, "Today 11:30 PM"), (36, {}, "Tomorrow 12:00 PM"), (36, {"all_day": True}, "Tomorrow"),
    (24 * 9, {}, "Mon, Oct 26"), (24 * 90 + 2, {}, "Fri, Jan 15, 2027"), (None, {}, "No date"),
    (9, {}, "Missing since Oct 17"), (9, {"status": "graded"}, "Graded"), (9, {"status": "submitted"}, "Submitted"),
    (None, {"status": "missing"}, "Missing"), (9, {"all_day": True}, "Today")])
def test_due_short(hours, extra, want):
    item = StudyDaySummary.Due(id="a", title="Essay", due_ts=None if hours is None else preview.at(hours), **extra)
    assert due_short(item, preview.NOW, DayCalendar(preview.ZONE), "en_US") == want


def test_buttons_go_on_to_a_new_line_only_without_room():
    sizes = [(100, 30), (60, 24), (80, 24)]
    assert present.wrap_lines(256, 8, sizes) == [[0, 1, 2]]
    assert present.wrap_lines(255, 8, sizes) == [[0, 1], [2]]
    assert present.wrap_lines(90, 8, sizes) == [[0], [1], [2]]      # one wider than the line still has its own
    assert present.wrap_lines(90, 8, []) == []


# ---- the cloud footnote

def test_the_cloud_footnote_shows_only_while_a_cloud_model_does_everything():
    from harbor_shell.logic.cloud_words import in_background
    on = preview.EVERYTHING
    assert present.cloud_note(on) == in_background("OpenRouter")
    assert present.cloud_note({**on, "provider": "gemini"}) == in_background("Gemini API")
    assert present.cloud_note({**on, "provider": "openai-compatible", "base_url": "https://models.example.test"}) \
        == in_background("models.example.test")
    for quiet in (preview.LOCAL_ONLY,                                           # Harbor on this computer
                  {**preview.LOCAL_ONLY, "enabled": True, "roles": ["reasoning", "coding"]},   # cloud for other work
                  {**on, "restart_required": True},                             # saved, not running yet
                  {**on, "everything": "yes"}, {"detail": "Not Found"}, None, []):
        assert present.cloud_note(quiet) is None, quiet


def test_turned_off_but_not_restarted_the_footnote_says_the_cloud_is_still_in_use():
    """`restart_required` means the running service differs from what is saved: Everything turned off but not
    restarted still sends to the cloud, and the Brief says so until Harbor restarts."""
    from harbor_shell.logic.cloud_words import until_restart
    still = {**preview.EVERYTHING, "everything": False, "restart_required": True}
    assert present.cloud_note(still) == until_restart("OpenRouter")
    assert present.cloud_note({**still, "provider": "gemini"}) == until_restart("Gemini API")
    words = until_restart("OpenRouter")
    assert "until Harbor restarts" in words and "quit Harbor from its tray icon and start it again" in words
    for unread in ({**still, "restart_required": "yes"}, {**still, "everything": None}, {"restart_required": True}):
        assert present.cloud_note(unread) is None, unread


@pytest.mark.parametrize("name", sorted(preview.SCENES))
def test_every_brief_preview_scene_sets_up_without_a_display(name):
    """Each scene's setup, as check_brief.py and the pictures run it: one that calls something its fixture
    hasn't got fails here, not only on a display."""
    preview.SCENES[name](FakeContext())


def test_every_day_preview_scene_sets_up_without_a_display():
    from harbor_shell.pages.day import preview as day_preview
    for name, scene in sorted(day_preview.SCENES.items()):
        scene(FakeContext())
