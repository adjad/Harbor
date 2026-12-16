"""The Day on a real display: what a person reads and presses, with a fake service."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from page_driver import Gtk, Opened, look  # noqa: E402

from harbor_shell.kit import widgets as w  # noqa: E402
from harbor_shell.pages.day import PAGE, preview  # noqa: E402


@pytest.fixture
def day():
    made = []

    def start(scene: str, **options) -> Opened:
        made.append(Opened(PAGE, preview.SCENES[scene], **options))
        return made[-1]
    yield start
    for page in made:
        page.close()


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("scene", list(preview.SCENES))
def test_every_scene_draws_and_keeps_drawing(day, capfd, scene, wide):
    page = day(scene, wide=wide)
    assert len(page.words()) > 20
    page.ctx.set_wide(not wide)
    page.settle()
    page.ctx.run_timers()
    page.settle()
    assert "Traceback" not in capfd.readouterr().err and look.css_errors == []


def test_the_day_shows_what_is_on_and_what_is_still_to_fit(day):
    page = day("day")
    page.press("Show 2 more")                       # the evening is folded away, as on the Mac
    words = page.words()
    assert "Finish lab 5 write-up" in words and "Essay outline" in words


def test_a_task_typed_in_is_added(day):
    page = day("day_add")
    page.page.p.set_task_text("Water the plants")
    page.page.act(("add_task",))
    page.settle()
    assert any("Water the plants" in str(call) for call in page.ctx.api.sent("POST", "/assistant/today/tasks"))


def test_coming_back_shows_the_day_again(day, capfd):
    page = day("day")
    before = page.words()
    page.ctx.hide()
    page.ctx.show()
    page.settle()
    assert page.words() == before and "Traceback" not in capfd.readouterr().err


def test_a_task_is_written_in_the_planner_and_keeps_its_words_while_the_day_is_read(day):
    page = day("day")
    page.press("Plan your day")
    page.press("New task")
    field = next(x for x in page.walk() if isinstance(x, w.Field) and x.get_mapped())
    field.view.set_text("Review chapter 4")
    page.page.p.today.refresh()
    page.settle()
    assert field.get_mapped() and field.text == "Review chapter 4"        # the same field, not a new one
    page.press("Add to day")
    sent = page.ctx.api.sent("POST", "/assistant/today/tasks")
    assert sent and sent[-1]["title"] == "Review chapter 4"


def test_opening_a_task_does_not_select_its_title(day):
    page = day("planning_edit")
    field = next(x for x in page.walk() if isinstance(x, w.Field) and x.get_mapped())
    start, end = (field.view.get_selection_bounds() or (0, 0))[-2:]
    assert field.text == "Finish lab 5 write-up" and start == end


def test_the_daily_email_is_turned_on_only_after_its_example(day):
    page = day("planning_email")
    words = page.words()
    assert "from ada@mail.example" in words and "Your plan for Saturday" in words
    assert not page.ctx.api.sent("POST", preview.EMAIL + "/enable")
    body = next(x for x in page.walk() if isinstance(x, Gtk.Label) and x.get_text() == preview.EXAMPLE["body"])
    assert body.get_height() >= body.measure(Gtk.Orientation.VERTICAL, body.get_width())[0]      # every line of it
    assert body.get_ancestor(Gtk.ScrolledWindow) is None
    page.ready("Turn on daily email")
    page.ctx.events.emit("moved")
    page.buttons("Turn on daily email")[0].emit("clicked")      # not in sight long enough to have been read
    page.settle()
    assert not page.ctx.api.sent("POST", preview.EMAIL + "/enable")
    page.press("Turn on daily email")
    assert page.ctx.api.sent("POST", preview.EMAIL + "/enable")


def test_cancel_pressed_twice_on_a_reminder_deletes_nothing(day):
    """Delete comes up about where Cancel was. Cancel is pressed on the page itself, so it is there to press."""
    page = day("reminders")
    cancels = [b for b in page.buttons("Cancel") if (b.get_tooltip_text() or "").startswith("Delete this reminder")]
    assert cancels, "no Cancel on a reminder"
    cancels[0].emit("clicked")
    page.settle()
    changed = lambda: [c for c in page.ctx.api.calls  # noqa: E731
                       if c.method in ("POST", "DELETE") and "call-bank" in f"{c.path} {c.body}"]
    before = len(changed())
    page.ready("Delete")
    page.ctx.events.emit("moved")
    [delete] = page.buttons("Delete")
    assert delete.has_css_class("waiting")
    delete.emit("clicked")
    page.settle()
    assert len(changed()) == before
    page.press("Delete")
    assert len(changed()) > before


def test_a_problem_report_shows_what_it_saves_and_saves_it(day, tmp_path):
    """Report a problem opens a card under the Day: the preview is the exact text Save writes, typing a note
    keeps the card (and the field) and updates the preview, and after a save the issue link appears."""
    page = day("day")
    page.page.act(("report",))
    page.settle()
    assert "Report a problem with this plan" in page.words()
    [field] = [x for x in page.walk() if isinstance(x, Gtk.TextView) and x.get_mapped()][-1:]
    field.get_buffer().set_text("Lunch should have stayed at noon")
    page.settle()
    still = [x for x in page.walk() if isinstance(x, Gtk.TextView) and x.get_mapped()][-1]
    assert still is field, "typing doesn't rebuild the card"
    preview = page.page.p.report_view().preview
    assert "Lunch should have stayed at noon" in preview and preview in page.words()
    assert not page.buttons("Open an issue on GitHub")
    page.ctx.save_path = str(tmp_path / "report.json")
    page.press("Save report…")
    assert (tmp_path / "report.json").read_text(encoding="utf-8") == preview
    page.ready("Open an issue on GitHub")
    # The card's own Done: a reminder's row has a Done (check it off) too.
    [done] = [b for b in page.buttons("Done") if b.is_ancestor(page.page.report_box)]
    done.emit("clicked")
    page.settle()
    assert not page.page.report_box.get_visible() and page.page.p.report_view() is None
