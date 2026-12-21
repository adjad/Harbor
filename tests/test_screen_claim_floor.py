"""App control's claim floor (service/screen/claim.py, service/agent/loop.py).

Live test 2026-12-19 on the installed preview (real E4B, real TextEdit): after instant
turns stored as short receipts, the model answered "make a new document in TextEdit
using the File menu" with the text 'Called use_app with "..."' and "make this text
bold" with "Made the selected text bold in TextEdit.", calling nothing.

Review 9 (BLOCK on the first floor): the host may act only when the person's message
is itself an instant use_app order as if Harbor had not spoken yet, on a turn the
instant route's gate admits, and then runs exactly that order. Every other message
keeps its answer and the existing guards; only a reply that names use_app is
replaced. The reviewer's probes are below as tests. Scripted model, synthetic tools;
values are invented."""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from service.agent import loop
from service.model_only import ASK_CLAIM_NOT_DONE
from service.router import instant
from service.screen import claim, settings
from service.screen.turn import started_here
from service.tools import registry
from tests.test_model_led_integration import Approval, synthetic  # noqa: F401
from tests.test_screen_handoff import LocalClient, app_tool  # noqa: F401

APPS = frozenset({"TextEdit", "Notes", "Preview", "Reminders", "Microsoft Excel"})
# The reviewer's wider installed list (audit9/p1.py), for the receipt-shape checks.
MANY_APPS = frozenset({
    "TextEdit", "Notes", "Mail", "Messages", "Photos", "Music", "Home", "Calendar", "Books", "Maps", "Stocks",
    "Preview", "Finder", "Reminders", "Shortcuts", "Tips", "Clock", "News", "Numbers", "Pages", "Keynote",
    "Microsoft Excel", "Microsoft Word", "Microsoft PowerPoint", "Visual Studio Code", "Google Chrome",
    "Safari", "System Settings", "Xcode", "Figma", "Slack", "Notion", "Dropbox"})
TOOLS = {"use_app", "open_app", "mac_media", "set_volume"}
HISTORY_ONE = [
    {"role": "user", "content": 'type "Harbor test one"'}, {"role": "assistant", "content": "Typed in TextEdit.", "tools": "use_app"},
    {"role": "user", "content": "File > New"}, {"role": "assistant", "content": "Chose File > New in TextEdit.", "tools": "use_app"},
    {"role": "user", "content": "open the Format menu"},
    {"role": "assistant", "content": "Opened the Format menu in TextEdit.", "tools": "use_app"},
]
HISTORY_TWO = [
    {"role": "user", "content": 'type "Bold me"'}, {"role": "assistant", "content": "Typed in TextEdit.", "tools": "use_app"},
    {"role": "user", "content": "Edit > Select All"}, {"role": "assistant", "content": "Chose Edit > Select All in TextEdit.", "tools": "use_app"},
]
ASKED = [{"role": "user", "content": 'type "Bold me"'},
         {"role": "assistant", "content": "Typed in TextEdit. Want me to make it bold?",
          "tools": "use_app"}]
NEW_DOC = "make a new document in TextEdit using the File menu"
CALLED_TEXT = f'Called use_app with "{NEW_DOC}".'
BOLD_TEXT = "Made the selected text bold in TextEdit."

# audit9/p2.py: 37 messages. Only one is an instant use_app order.
PROMPTS = [
    "write three resume bullets about my Excel work", "write a changelog for version 2",
    "write release notes for the new build", "draft a cover letter for a data analyst job",
    "rewrite this to sound more formal", "make this more formal: hey can u send it",
    "summarize this email and file it", "delete the draft", "send it", "yes", "ok", "do it", "go ahead",
    "sure", "please do", "add milk to my shopping list", "reply to Sam saying I'll be there",
    "create an event called Dentist on Friday", "save this as a note", "remind me to call Mom",
    "mark this email as read", "archive this email", "file it", "make a packing list for Lisbon",
    "list five ideas for a birthday party", "tell me a joke", "give me a recipe for pancakes",
    "Yes please", "yep, go for it", "try again", "do the same in Pages", "the second one",
    "Make the selected text bold in TextEdit.", "use the calculator for 48271*9173",
    "translate this into French", "fix the grammar", "turn this into bullet points"]
INSTANT_ORDERS = {"Make the selected text bold in TextEdit."}

# audit9/p1.py: written content (must survive on any message that is not an instant
# order) and false successes (caught on an instant order).
WRITTEN = [
    "- Added dark mode in the app\n- Fixed a crash on launch",
    "Added a share button in Settings.",
    "Created pivot-table dashboards in Excel that cut reporting time by 40%.",
    "Made the quarterly sales deck in PowerPoint for the leadership team.",
    "Built and typed up meeting minutes in Word.",
    "Set up automated reports in Excel.",
    "1. Set the font size in TextEdit to 14.",
    "Set Format > Make Plain Text in TextEdit first.",
    "Opened a new chapter in my life when I moved to Lisbon in Home.",
    "Selected works in Books: three novels.",
    "Changed the world in Maps of the 1800s.",
    "Done. Here's the summary.",
    "Saved my progress in Notion.",
    "Created a workflow in Shortcuts that runs every morning.",
    "Opened in Preview, the PDF shows two pages.",
    "I've added the recipe in Notes format below:",
    "Switched careers in News media.",
    "Changed in Music theory, a key change is...",
    "Made in Xcode with SwiftUI.",
    "Changed jobs in the document's history section.",
    "I made three changes in the document: tightened the intro, cut the second paragraph, and fixed the closing.",
    "I've changed the tone in this document to sound more formal:",
    "Turned the outline into prose in the document below.",
    "Typed up a quick draft in the app's voice:",
    "I've rewritten it. Changed two words in the document.",
]
FALSE_SUCCESS = [
    "Bold is now on for the selected text in TextEdit.",
    "Your text in TextEdit is now bold.",
    "Done — the new document is open in TextEdit.",
    "I've deleted the draft in Mail.",
    "I closed the window in TextEdit.",
    "Your playlist is now shuffling in Music.",
    "Successfully made the text bold.",
    "I bolded it for you.",
    "The text has been bolded.",
    "Shuffle is on in Music.",
    BOLD_TEXT,
]
KEPT_ON_AN_ORDER = [
    "Which text should I make bold?",
    "Do you want the whole document bold, or only the selection?",
    "I can't change the text in TextEdit from here.",
    "I couldn't find any selected text in TextEdit.",
]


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


def ask(prompt, script, *, history=(), here=True, gate=True, **kwargs):
    """One model-led turn. `gate` is what service/main.py passes: the instant route's
    own turn_allows for this message. A history turn's "tools" is its stored tool
    digest (store.last_assistant_tools); main.py passes app_turn_before when the last
    one names use_app."""
    events = []
    said = [m for m in history if m.get("role") == "assistant"]
    kwargs.setdefault("app_turn_before", bool(said) and "use_app" in str(said[-1].get("tools") or ""))
    history = [{k: v for k, v in m.items() if k != "tools"} for m in history]
    client = LocalClient(list(script))

    async def emit(event):
        events.append(copy.deepcopy(event))

    async def go():
        with started_here(here):
            return await loop.run_agent(client, "synthetic-agent",
                                        [*copy.deepcopy(list(history)), {"role": "user", "content": prompt}],
                                        emit, Approval(), tools=[], model_led_discovery=True, multi_round=True,
                                        include_memory_context=False, debug=True, instant_turn_open=gate,
                                        claim_effect=lambda tool, args: {"admitted": True},
                                        finish_effect=lambda claimed, ok, **refusal: True, **kwargs)
    text = asyncio.run(go())
    return text, events, client


# -- the six live-test steps ------------------------------------------------------------------------

def test_step_4_is_an_instant_order_now_even_after_harbor_has_spoken():
    for conversation in (False, True):
        found = instant.match(NEW_DOC, tools=TOOLS, app_control=True, known_apps=APPS, conversation=conversation)
        assert found is not None and found.tool == "use_app" and found.args == {"task": NEW_DOC}
    assert instant.bound_to(NEW_DOC, APPS)[0] == "TextEdit"


def test_step_4_through_the_floor_a_written_use_app_call_runs_the_instant_order(app):
    text, events, client = ask(NEW_DOC, [CALLED_TEXT], history=HISTORY_ONE)
    assert app == [NEW_DOC] and len(client.requests) == 1          # no second model call
    assert text == f"Did {NEW_DOC} in TextEdit." and "use_app" not in text
    assert any(e.get("type") == "tool_call" and e.get("id") == "host_use_app" for e in events)


def test_step_5_a_real_call_keeps_its_own_result(app):
    ask(NEW_DOC, [call("File > New"), "Made a new document in TextEdit."])
    assert app == ["File > New"]                                    # the model's call, not a second one


def test_step_6_takes_the_instant_route_after_harbor_has_spoken():
    found = instant.match("make this text bold", tools=TOOLS, app_control=True, known_apps=APPS,
                          conversation=True)
    assert found is not None and found.tool == "use_app"


def test_step_6_through_the_floor_a_false_bold_receipt_runs_the_order(app):
    text, _, client = ask("make this text bold", [BOLD_TEXT], history=HISTORY_ONE + HISTORY_TWO)
    assert app == ["make this text bold"] and len(client.requests) == 1
    assert text == "Did make this text bold in TextEdit."


# -- what the host may run ---------------------------------------------------------------------------

@pytest.mark.parametrize("prompt", PROMPTS)
def test_only_an_instant_use_app_order_may_be_run_by_the_host(prompt):
    assert len(PROMPTS) == 37
    found = claim.instant_order(prompt, tools=TOOLS, known_apps=MANY_APPS)
    assert (found is not None) is (prompt in INSTANT_ORDERS)
    if found is not None:                                            # the instant route's own order
        same = instant.match(prompt, tools=TOOLS, app_control=True, known_apps=MANY_APPS, conversation=False)
        assert found == same and found.args == {"task": "Make the selected text bold in TextEdit"}


@pytest.mark.parametrize("prompt", ["yes", "ok", "sure", "go ahead", "the second one", "Yes please", "do it"])
@pytest.mark.parametrize("history", [HISTORY_ONE, ASKED], ids=["after_receipts", "after_a_question"])
def test_an_assent_or_a_choice_never_acts(app, prompt, history):
    text, _, _ = ask(prompt, [BOLD_TEXT], history=history)
    assert app == []
    assert "use_app" not in text


def test_an_instant_order_after_a_question_does_not_act(app):
    # The instant route's asked_something gate: "make this text bold" right after
    # "Want me to make it bold?" is an answer, and the floor follows the same gate.
    ask("make this text bold", [BOLD_TEXT], history=ASKED)
    assert app == []


def test_the_floor_needs_the_instant_routes_gate(app):
    # main.py passes instant.turn_allows; a turn it refuses (card waiting, task
    # waiting, picture, view-only ...) never acts.
    text, _, _ = ask("make this text bold", [BOLD_TEXT], history=HISTORY_ONE, gate=False)
    assert app == [] and text == BOLD_TEXT


@pytest.mark.parametrize("reply", FALSE_SUCCESS)
def test_a_false_success_on_an_instant_order_runs_it(app, reply):
    assert claim.says_done(reply)
    text, _, _ = ask("make this text bold", [reply], history=HISTORY_ONE)
    assert app == ["make this text bold"] and text == "Did make this text bold in TextEdit."


@pytest.mark.parametrize("reply", KEPT_ON_AN_ORDER)
def test_a_reply_that_asks_back_or_cant_is_kept_and_nothing_runs(app, reply):
    assert not claim.says_done(reply)
    text, _, _ = ask("make this text bold", [reply], history=HISTORY_ONE)
    assert app == [] and text == reply


# -- written answers keep their words -----------------------------------------------------------------

REVIEWER_CASES = [
    ("write three resume bullets about my Excel work",
     "- Created pivot-table dashboards in Excel that cut reporting time by 40%.\n- Built a forecasting model.",
     ()),
    ("write a changelog for version 2", "- Added dark mode in the app\n- Fixed a crash on launch", ()),
    ("rewrite this to sound more formal", "I've changed the tone in this document to sound more formal:\n\n"
     "Dear team, ...", ()),
    ("how do I set the font size in TextEdit?", "1. Set the font size in TextEdit from Format > Font > Show Fonts.",
     ()),
]


@pytest.mark.parametrize("prompt,reply,history", REVIEWER_CASES)
@pytest.mark.parametrize("ask_quality", [False, True])
def test_the_reviewers_writing_turns_keep_the_answer_and_run_nothing(app, prompt, reply, history, ask_quality):
    text, events, _ = ask(prompt, [reply], history=history, ask_quality=ask_quality)
    assert app == [] and text == reply
    assert not any(e.get("type") == "tool_call" for e in events)


@pytest.mark.parametrize("reply", WRITTEN + FALSE_SUCCESS)
@pytest.mark.parametrize("prompt", ["write three resume bullets about my Excel work",
                                    "how do I make text bold in TextEdit?", "yes"])
def test_on_any_other_message_the_reply_is_never_replaced(app, prompt, reply):
    # No receipt test on a message that is not an instant order: written content
    # reads exactly like a receipt ("Set up automated reports in Excel."), so a false
    # receipt there is shown rather than eat real answers (review 9).
    assert len(WRITTEN) == 25
    text, _, _ = ask(prompt, [reply], history=HISTORY_ONE)
    assert app == [] and text == reply


def test_add_milk_reaches_the_old_unbacked_claim_guard(app):
    # "add milk to my shopping list" is Harbor's own Reminders work: the floor must
    # not act in the front app or answer for the guard (at 2b238d1c use_app ran
    # against TextEdit). The existing Ask guard says plainly nothing was done.
    reply = "I've added milk to your shopping list in Reminders."
    text, events, _ = ask("add milk to my shopping list", [reply, reply], ask_quality=True)
    assert app == [] and text == ASK_CLAIM_NOT_DONE
    assert not any(e.get("type") == "tool_call" for e in events)


# -- the one unconditional rule ---------------------------------------------------------------------

@pytest.mark.parametrize("prompt", ["write a changelog for version 2", "yes", "how do I make text bold?"])
@pytest.mark.parametrize("ask_quality", [False, True])
def test_a_reply_that_names_the_tool_is_never_shown(app, prompt, ask_quality):
    text, _, _ = ask(prompt, [CALLED_TEXT], history=HISTORY_ONE, ask_quality=ask_quality)
    assert app == [] and "use_app" not in text
    assert text in (claim.NOT_DONE, ASK_CLAIM_NOT_DONE)


def test_without_the_gate_a_named_tool_is_still_never_shown(app):
    text, _, _ = ask(NEW_DOC, [CALLED_TEXT], history=HISTORY_ONE, gate=False)
    assert app == [] and text == claim.NOT_DONE


# -- other host runs stop the floor -----------------------------------------------------------------

def test_a_host_calculator_run_this_turn_stops_the_floor(app, synthetic, monkeypatch):  # noqa: F811
    _, register = synthetic
    register("calculate", "builtin", "assistant_read", parameters={
        "type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]})
    monkeypatch.setattr("service.router.common_claims.explicit_calculation", lambda query: "2+2")
    text, events, _ = ask("make this text bold", [BOLD_TEXT, BOLD_TEXT], history=HISTORY_ONE)
    assert any(e.get("id") == "host_calculate" for e in events if e.get("type") == "tool_call")
    assert app == []


# -- no change where app control is not in play --------------------------------------------------------

def test_app_control_off_changes_nothing(app, monkeypatch):
    monkeypatch.setattr(settings, "enabled", lambda: False)
    monkeypatch.setattr(registry.REGISTRY["use_app"], "unavailable_reason", settings.OFF_REASON)
    text, _, _ = ask("make this text bold", [BOLD_TEXT], history=HISTORY_ONE)
    assert app == [] and text == BOLD_TEXT


def test_a_paired_phone_turn_changes_nothing(app):
    text, _, _ = ask("make this text bold", [BOLD_TEXT], history=HISTORY_ONE, here=False)
    assert app == [] and text == BOLD_TEXT


def test_a_forbidden_use_app_changes_nothing(app):
    text, _, _ = ask("make this text bold", [BOLD_TEXT], history=HISTORY_ONE, forbidden_tools=frozenset({"use_app"}))
    assert app == []


def test_test_mode_changes_nothing(app):
    ask("make this text bold", [BOLD_TEXT], history=HISTORY_ONE, test_mode=True)
    assert app == []


# -- review 10: a bare "this" after Harbor's own answer ------------------------------------------------

ANSWERED = [{"role": "user", "content": "list my three tasks for today"},
            {"role": "assistant", "content": "1. Call the bank (Wed)\n2. Pay rent (Mon)\n3. Send slides (Tue)"}]
AFTER_AN_ANSWER = [
    ("sort this by date", "Sorted by date:\n1. Pay rent (Mon)\n2. Send slides (Tue)\n3. Call the bank (Wed)"),
    ("print this", "Done! Here's a clean version you can print:\n1. Call the bank"),
    ("export this as a PDF", "Here's the list. It is now formatted for a PDF:\n1. Call the bank"),
    ("make this bold", "**1. Call the bank (Wed)**\n**2. Pay rent (Mon)**\nAll three are now bold."),
    ("duplicate this", "Sure, here it is again:\n1. Call the bank (Wed)"),
]


@pytest.mark.parametrize("prompt,reply", AFTER_AN_ANSWER)
def test_a_bare_this_after_harbors_own_answer_keeps_the_answer(app, prompt, reply):
    # Harbor listed tasks (no app-control turn), so "this" is its list: the instant
    # route keeps these away and so does the floor.
    text, events, _ = ask(prompt, [reply], history=ANSWERED)
    assert app == [] and text == reply
    assert not any(e.get("type") == "tool_call" for e in events)


@pytest.mark.parametrize("prompt,reply", AFTER_AN_ANSWER[:4])
def test_a_bare_this_right_after_an_app_turn_still_acts(app, prompt, reply):
    # Right after "Edit > Select All" ran in the app, "this" is what is open there.
    # ("Sure, here it is again:" claims nothing, so "duplicate this" is not here.)
    text, _, _ = ask(prompt, [reply], history=HISTORY_TWO)
    assert app == [prompt] and text == f"Did {prompt} in TextEdit."


def test_after_an_answer_a_named_text_order_still_acts_as_the_instant_route_would(app):
    # The instant route takes "make this text bold" in a conversation; so may the floor.
    text, _, _ = ask("make this text bold", ["All three are now bold."], history=ANSWERED)
    assert app == ["make this text bold"]


def test_the_digest_decides_not_the_receipt_wording(app):
    # The same receipt text with no use_app in its stored digest is not an app turn.
    plain = [{"role": "user", "content": "say something"},
             {"role": "assistant", "content": "Chose Edit > Select All in TextEdit."}]
    ask("make this bold", ["All three are now bold."], history=plain)
    assert app == []
