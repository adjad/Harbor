"""A main-model reply that claims an app action no tool made (service/screen/claim.py,
service/agent/loop.py). Live test 2026-12-19 on the installed preview (real E4B, real
TextEdit): after instant turns stored as short receipts, the model answered
"make a new document in TextEdit using the File menu" with the text 'Called use_app
with "..."' and "make this text bold" with "Made the selected text bold in TextEdit.",
calling nothing. Scripted model, synthetic tools; values are invented."""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from service.agent import loop
from service.router import instant
from service.screen import claim, settings
from service.screen.turn import started_here
from service.tools import registry
from tests.test_model_led_integration import Approval, synthetic  # noqa: F401
from tests.test_screen_handoff import LocalClient, app_tool  # noqa: F401

APPS = frozenset({"TextEdit", "Notes", "Preview"})
HISTORY_ONE = [
    {"role": "user", "content": 'type "Harbor test one"'}, {"role": "assistant", "content": "Typed in TextEdit."},
    {"role": "user", "content": "File > New"}, {"role": "assistant", "content": "Chose File > New in TextEdit."},
    {"role": "user", "content": "open the Format menu"},
    {"role": "assistant", "content": "Opened the Format menu in TextEdit."},
]
HISTORY_TWO = [
    {"role": "user", "content": 'type "Bold me"'}, {"role": "assistant", "content": "Typed in TextEdit."},
    {"role": "user", "content": "Edit > Select All"}, {"role": "assistant", "content": "Chose Edit > Select All in TextEdit."},
]
NEW_DOC = "make a new document in TextEdit using the File menu"
CALLED_TEXT = f'Called use_app with "{NEW_DOC}".'
BOLD_TEXT = "Made the selected text bold in TextEdit."


@pytest.fixture
def app(app_tool, monkeypatch):  # noqa: F811
    calls = []

    async def use_app(task):
        calls.append(task)
        return f"Done: did {task} in TextEdit."
    use_app.__module__ = "service.screen.tools"
    monkeypatch.setattr(app_tool, "func", use_app)
    monkeypatch.setattr(instant, "installed_app_names", lambda: APPS)
    return calls


def call(task):
    return [{"id": "c1", "type": "function", "function": {"name": "use_app", "arguments": json.dumps({"task": task})}}]


def ask(prompt, script, *, history=(), here=True):
    events, owned = [], []
    client = LocalClient(list(script))

    async def emit(event):
        events.append(copy.deepcopy(event))

    async def go():
        with started_here(here):
            return await loop.run_agent(client, "synthetic-agent",
                                        [*copy.deepcopy(list(history)), {"role": "user", "content": prompt}],
                                        emit, Approval(), tools=[], model_led_discovery=True, multi_round=True,
                                        include_memory_context=False, debug=True,
                                        claim_effect=lambda tool, args: (owned.append(tool.name)
                                                                         or {"admitted": True}),
                                        finish_effect=lambda claimed, ok, **refusal: True)
    text = asyncio.run(go())
    return text, events, client


# -- the six steps --------------------------------------------------------------------------------

def test_step_4_a_written_use_app_call_runs_use_app_with_the_persons_words(app):
    text, events, client = ask(NEW_DOC, [CALLED_TEXT], history=HISTORY_ONE)
    assert app == [NEW_DOC] and len(client.requests) == 1          # no second model call
    assert text == f"Did {NEW_DOC} in TextEdit." and "use_app" not in text
    assert any(e.get("type") == "tool_call" and e.get("name") == "use_app" for e in events)


def test_step_5_a_real_call_keeps_its_own_result(app):
    text, _, client = ask(NEW_DOC, [call("File > New"), "Made a new document in TextEdit."])
    assert app == ["File > New"]                                    # the model's call, not a second one


def test_step_6_a_false_bold_receipt_runs_use_app(app):
    text, _, client = ask("make this text bold", [BOLD_TEXT], history=HISTORY_ONE + HISTORY_TWO)
    assert app == ["make this text bold"] and len(client.requests) == 1
    assert text == "Did make this text bold in TextEdit." and text != BOLD_TEXT


def test_step_6_now_takes_the_instant_route_after_harbor_has_spoken():
    found = instant.match("make this text bold", tools={"use_app"}, app_control=True, known_apps=APPS,
                          conversation=True)
    assert found is not None and found.tool == "use_app"


@pytest.mark.parametrize("text", [CALLED_TEXT, BOLD_TEXT, "Typed in TextEdit.", "Chose File > New in TextEdit.",
                                  "Opened the Format menu in TextEdit.", "Pressed Save in TextEdit.",
                                  "I've made the text bold in this document.",
                                  "The selected text has been made bold in TextEdit.",
                                  "Done! I turned on Bold in TextEdit.", "use_app(task='bold')"])
def test_receipts_are_claims(text):
    assert claim.claims_app_action(text, APPS)


# -- must not change -------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "TextEdit can do that from the Format menu.",
    "Choose Format > Font > Bold in TextEdit.",
    "You can make text bold by choosing Format > Font > Bold in TextEdit.",
    "Open the Format menu in TextEdit and pick Bold.",
    "I made a list of three ideas for the trip.",
    "Made with love in Lisbon.",
])
def test_advice_and_talk_about_apps_are_not_claims(text):
    assert not claim.claims_app_action(text, APPS)


def test_a_how_to_question_answered_in_words_is_untouched(app):
    answer = "Choose Format > Font > Bold in TextEdit."
    text, _, _ = ask("how do I make text bold in TextEdit?", [answer], history=HISTORY_ONE)
    assert text == answer and app == []


def test_a_question_with_a_false_receipt_gets_the_plain_sentence(app):
    text, _, _ = ask("how do I make text bold in TextEdit?", [BOLD_TEXT], history=HISTORY_ONE)
    assert text == claim.NOT_DONE == "I didn't do that in the app, so nothing was changed there."
    assert app == []


def test_an_answer_that_mentions_an_app_is_untouched(app):
    answer = "TextEdit can do that from the Format menu."
    text, _, _ = ask("make the heading bigger", [answer], history=HISTORY_ONE)
    assert text == answer and app == []


def test_app_control_off_changes_nothing(app, monkeypatch):
    monkeypatch.setattr(settings, "enabled", lambda: False)
    registry.REGISTRY["use_app"].unavailable_reason = settings.OFF_REASON
    text, _, _ = ask("make this text bold", [BOLD_TEXT], history=HISTORY_ONE)
    assert app == [] and text != claim.NOT_DONE


def test_a_paired_phone_turn_changes_nothing(app):
    text, _, _ = ask("make this text bold", [BOLD_TEXT], history=HISTORY_ONE, here=False)
    assert app == [] and text != claim.NOT_DONE


@pytest.mark.parametrize("prompt,order", [
    ("make this text bold", True), (NEW_DOC, True), ("can you sort this by date?", True),
    ("how do I make text bold in TextEdit?", False), ("what does File > New do?", False),
    ("don't make it bold", False), ("make it bold and then save", False),
])
def test_what_counts_as_an_order(prompt, order):
    assert claim.is_order(prompt) is order
