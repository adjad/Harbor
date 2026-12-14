"""Settings › General's voice section: what it says when Harbor can't see the lock screen."""
from __future__ import annotations

import pytest

from tests.linux.pages.fakes import check_words, nodes, press, said
from tests.linux.pages.test_settings import VOICES, control, shown
from harbor_shell.pages.settings import spec
from harbor_shell.pages.settings.general import GeneralPart

UNSEEN = "Invented: Harbor can't see the lock screen here, so it keeps speaking when it locks."


def notes(part) -> list[str]:
    return [node.text for node in nodes(part.view()) if isinstance(node, spec.Note)]


def test_the_lock_sentence_shows_word_for_word_in_the_voice_card():
    ctx, part = shown(GeneralPart, {"GET /voice/voices": {**VOICES, "lock": UNSEEN}})
    assert UNSEEN in notes(part) and UNSEEN in said(part)
    check_words(part)


@pytest.mark.parametrize("lock", ["", "   ", None, 7, ["x"]])
def test_no_lock_sentence_when_harbor_sees_the_lock_screen_or_says_nothing_readable(lock):
    ctx, part = shown(GeneralPart, {"GET /voice/voices": {**VOICES, "lock": lock}})
    assert notes(part) == [] and control(part, "general_voice") is not None


def test_the_lock_sentence_shows_beside_get_voices_when_no_voice_is_on_this_computer():
    bare = {**VOICES, "voices": [], "using": "", "lock": UNSEEN}
    ctx, part = shown(GeneralPart, {"GET /voice/voices": bare})
    assert UNSEEN in notes(part) and control(part, "general_get_voices") is not None


def test_saving_a_choice_keeps_the_lock_sentence_though_the_answer_leaves_it_out():
    saved = dict(VOICES)
    ctx, part = shown(GeneralPart, {"GET /voice/voices": {**VOICES, "lock": UNSEEN},
                                    "POST /voice/settings": lambda b: saved.update(b) or dict(saved)})
    press(part, "general_rate", value="1.3")
    assert control(part, "general_rate").chosen == "1.3" and UNSEEN in notes(part)


def test_without_a_voice_there_is_no_section_and_no_lock_sentence():
    ctx, part = shown(GeneralPart, {"GET /voice/voices": {"lock": UNSEEN}})
    assert notes(part) == [] and control(part, "general_voice") is None
