"""The Day on a real display: what a person reads and presses, with a fake service."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from page_driver import Opened, look  # noqa: E402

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
