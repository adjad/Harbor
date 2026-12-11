"""The Brief on a real display: what a person reads and presses, with a fake service."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from page_driver import Opened, look  # noqa: E402

from harbor_shell.logic.day_types import NeedsYouRowAction  # noqa: E402
from harbor_shell.pages.brief import PAGE, preview  # noqa: E402
from harbor_shell.pages.brief.layout import Wrap  # noqa: E402


LATER = NeedsYouRowAction.LATER.help("")


@pytest.fixture
def brief(request):
    made = []

    def start(scene: str, **options) -> Opened:
        made.append(Opened(PAGE, preview.SCENES[scene], **options))
        return made[-1]
    yield start
    for page in made:
        page.close()


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("scene", list(preview.SCENES))
def test_every_scene_draws_and_keeps_drawing(brief, capfd, scene, wide):
    page = brief(scene, wide=wide)
    assert "October 17" in page.words()
    page.ctx.set_wide(not wide)
    page.settle()
    page.ctx.run_timers()
    page.settle()
    assert "Traceback" not in capfd.readouterr().err and look.css_errors == []


def test_the_lists_say_what_the_day_holds(brief):
    words = brief("ready").words()
    for part in ("Saturday, October 17", "TO-DOS · 6", "SCHOOL · 2 DUE TODAY", "NEEDS ATTENTION · 1 REPLY", "Readings",
                 "Jo Tanaka"):
        assert part in words, part


def test_later_takes_a_row_away_and_the_next_one_comes(brief):
    page = brief("ready")
    todos = page.page.lists
    # The Brief's big card has a Later of its own, so press the first one in the lists.
    first, second = [row.id for row in todos._shown.todos[:2]]
    later = [b for b in page.buttons(LATER) if b.is_ancestor(todos)]
    assert "TO-DOS · 6" in page.words(todos)
    later[0].emit("clicked")
    page.settle()
    # By id: the day has two to-dos with the same title, for different courses.
    shown = [row.id for row in todos._shown.todos]
    assert first not in shown and shown[0] == second and "TO-DOS · 5" in page.words(todos)
    assert len([b for b in page.buttons(LATER) if b.is_ancestor(todos)]) == len(later)


def test_every_to_do_shows_and_folds_again(brief):
    page = brief("ready")
    page.press("Show every to-do")
    assert "Fewer" in page.words()
    page.press("Show the first few")
    assert "Fewer" not in page.words()


def test_day_study_and_refresh_go_where_they_say(brief):
    page = brief("ready")
    page.press("The rest of today, hour by hour")
    page.press("Your school work")
    assert [name for name, _ in page.ctx.opened] == ["day", "study"]
    page.press("Compose a new brief and reload your day")
    assert page.ctx.api.sent("POST", "/assistant/daily_summary")


def test_a_tile_opens_its_list_and_closes_it(brief):
    page = brief("tiles")
    assert "TOP 3" in page.words().upper()
    tip = next(b.get_tooltip_text() for b in page.page.tiles._buttons.values())
    page.press(tip)
    assert page.page.tiles.open_tile is not None
    page.press(next(b.get_tooltip_text() for b in page.page.tiles._buttons.values()))
    assert page.page.tiles.open_tile is None


def test_unread_sources_offer_to_finish_setup(brief):
    page = brief("blocked")
    page.press("Finish setup · 4")
    assert page.ctx.opened == [("setup", {})]


def test_found_in_your_mail_is_under_the_tiles(brief):
    page = brief("tiles")
    page.ctx.run_timers()
    page.settle()
    assert "Found in your mail".upper() in page.words().upper() and page.buttons("Add?")


def test_the_emails_tab_has_the_page_to_itself(brief):
    page = brief("emails")
    words = page.words()
    assert "ACT NOW" in words and "TO-DOS" not in words


@pytest.mark.parametrize("scene", ["draft-open", "reply"])
def test_words_typed_into_a_draft_stay_while_the_page_redraws(brief, scene):
    page = brief(scene)
    page.settle()
    field = next(x for x in page.walk() if type(x).__name__ == "Field" and x.get_mapped())
    field.buffer.set_text("My own words")          # as typing does: the field tells the page
    page.settle()
    page.page.store.changed()
    page.settle()
    assert field.get_mapped() and field.text == "My own words"


def test_ask_about_the_summary_goes_on_in_its_own_chat(brief):
    page = brief("tiles")
    page.press("Continue from this in Ask")
    name, args = page.ctx.opened[-1]
    session = page.page.store.brief_session
    assert name == "ask"
    assert args == ({"session": session, "title": "Daily summary"} if session else args) and (session or args["prompt"])


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("scene", ["accounts", "ready", "reply", "tiles", "text-opened"])
def test_wrapping_buttons_stay_in_their_own_room(brief, scene, wide):
    page = brief(scene, wide=wide)
    wraps = [x for x in page.walk() if isinstance(x, Wrap) and x.get_mapped()]
    assert wraps
    for wrap in wraps:
        boxes = [part.compute_bounds(wrap)[1] for part in wrap.parts]
        for box in boxes:
            assert box.origin.y >= -1 and box.origin.y + box.size.height <= wrap.get_height() + 1
            assert box.origin.x + box.size.width <= wrap.get_width() + 1
        for one, two in zip(boxes, boxes[1:]):
            assert two.origin.y > one.origin.y + 1 or two.origin.x >= one.origin.x + one.size.width


def test_the_rows_titles_line_up(brief):
    page = brief("all-ready")
    starts = {round(column.get_next_sibling().compute_bounds(page.page)[1].origin.x)
              for column in page.page.ready.tags.get_widgets() if column.get_mapped()}
    assert len(starts) == 1
