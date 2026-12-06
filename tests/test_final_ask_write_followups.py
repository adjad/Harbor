"""Ask writes that were claimed, misrouted or printed as text.

From a run in a 0.5.0 preview build (2026-11-13), described in synthetic words:
- "Add one more bullet to the Harbor test note" -> "What should it say?" ->
  "Demo point 4" -> the reply said four bullets were saved. Only a note search
  ran; the note was never changed.
- "Delete the Harbor test reminder" got a card for the bulk past-due clearer.
- An answer printed a tool call as text: `get_my_day_plan(day='tomorrow')`.

Scripted model clients and synthetic tools through the real loop. No model,
server lifespan, native tool, network or user data.
"""
import pytest

from service import model_only as mo
from tests.test_model_led_integration import Approval, call, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)

ASKED = "Add one more bullet to the Harbor test note"
QUESTION = "Sure. What should the new bullet say?"
ANSWER = "Demo point 4"
CLAIM = "The Harbor test note now has four bullets, and Demo point 4 is saved."
NUDGE = "Nothing has run yet, so that was not done."
OWNER = {"claim_effect": lambda tool, args: {"admitted": True},
         "finish_effect": lambda claim, ok: True}


def history():
    return ({"role": "user", "content": ASKED}, {"role": "assistant", "content": QUESTION})


def note_tools(register):
    register("search_notes", "notes_tools", "notes_read", parameters={
        "type": "object", "properties": {"query": {"type": "string"}}, "additionalProperties": False})
    register("append_note", "notes_write", "notes_write", parameters={
        "type": "object", "properties": {"title": {"type": "string"}, "text": {"type": "string"}},
        "required": ["title", "text"], "additionalProperties": False})


def published(events):
    return [e.get("text") for e in events if e["type"] == "text"]


# --- 1. the claim with no write behind it ---------------------------------------

def test_the_answer_to_harbors_own_question_keeps_the_request_open():
    assert mo.pending_write_request(ANSWER, ASKED, QUESTION) == ASKED
    assert mo.pending_write_request("Buy milk and eggs", ASKED, QUESTION) == ASKED
    for reply in ("no", "never mind", "what's on my calendar?", "delete it instead"):
        assert mo.pending_write_request(reply, ASKED, QUESTION) == ""
    assert mo.pending_write_request(ANSWER, ASKED, "Okay.") == ""                # no question was asked
    assert mo.pending_write_request(ANSWER, "what's in the note", QUESTION) == ""  # nothing to write
    assert ASKED in mo.pending_write_hint(ASKED)


def test_a_saved_claim_after_only_a_search_is_nudged_then_replaced(synthetic):
    effects, register = synthetic
    note_tools(register)
    client, events, answer = run(
        [[call("search_notes", query="Harbor test note")], CLAIM, CLAIM, "never reached"],
        prompt=ANSWER, history=history(), ask_quality=True,
        model_led_preload=["append_note", "search_notes"])
    assert [name for name, _ in effects] == ["search_notes"]
    assert NUDGE in client.requests[2]["messages"][-1]["content"]
    assert answer == mo.ASK_CLAIM_NOT_DONE and published(events)[-1] == mo.ASK_CLAIM_NOT_DONE


def test_the_follow_up_can_make_the_write_and_then_say_so(synthetic):
    effects, register = synthetic
    note_tools(register)
    client, events, answer = run(
        [CLAIM, [call("append_note", title="Harbor test note", text="- Demo point 4")],
         "Added Demo point 4 to the Harbor test note."],
        prompt=ANSWER, history=history(), ask_quality=True, approval=Approval(True),
        model_led_preload=["append_note", "search_notes"], **OWNER)
    assert ("append_note", {"title": "Harbor test note", "text": "- Demo point 4"}) in effects
    # The synthetic tool returns no real receipt, so only the call itself is checked here.
    assert len(client.requests) >= 2 and answer != mo.ASK_CLAIM_NOT_DONE


@pytest.mark.parametrize("text", [
    "The note now has four bullets.",
    "Demo point 4 was added to your Harbor test note.",
    "Your four bullets are saved.",
    "All four bullets have been saved to the note.",
    "I appended Demo point 4 to the note.",
    "Got it. The reminder has been deleted.",
    "I've added Demo point 4 to the Harbor test note.",
    "The email was sent to Dana.",
    "The event is now cancelled.",
])
def test_every_wording_of_done_counts_for_every_write_family(text):
    assert mo.claimed_write(text)


@pytest.mark.parametrize("text", [
    "What should the bullet say?",
    "I can add that to the note.",
    "I couldn't find a note called Harbor test.",
    "The note has three bullets.",
    "Nothing was added.",
    "I'll add it once you tell me the text.",
    "I found the note \"Harbor test note\".",
])
def test_questions_offers_and_plain_reads_are_not_claims(text):
    assert not mo.claimed_write(text)


def test_a_read_turn_that_narrates_a_change_is_left_alone(synthetic):
    effects, register = synthetic
    note_tools(register)
    said = "The Harbor test note has three bullets. It was updated yesterday."
    _, _, answer = run([[call("search_notes", query="Harbor test")], said],
                       prompt="what's in my Harbor test note", ask_quality=True,
                       model_led_preload=["search_notes"])
    assert answer == said


# --- 2. one named reminder ------------------------------------------------------

@pytest.mark.parametrize("prompt,one", [
    ("Delete the Harbor test reminder", True),
    ("delete my dentist reminder", True),
    ("Remove the reminder to call mom", True),
    ("clear my overdue reminders", False),
    ("delete all my reminders", False),
    ("Delete the old reminder about taxes", False),
    ("cancel the reminders for today", False),
    ("delete the Harbor test note", False),
])
def test_one_named_reminder_is_told_from_many(prompt, one):
    assert mo.single_reminder_delete(prompt) is one


def test_a_single_delete_leads_with_cancel_event_and_cannot_reach_a_bulk_clearer(synthetic):
    effects, register = synthetic
    for name in ("cancel_event", "clear_past_reminders", "clear_reminders"):
        register(name, "assistant_tools", "calendar_write", parameters={
            "type": "object", "properties": {"title": {"type": "string"}, "query": {"type": "string"},
                                             "scope": {"type": "string"}}, "additionalProperties": False})
    from service.tools import registry
    prompt = "Delete the Harbor test reminder"
    forbidden = mo.ask_forbidden_tools(prompt, registry.REGISTRY)
    assert forbidden == mo.BULK_REMINDER_CLEARERS
    assert not mo.ask_forbidden_tools("clear my overdue reminders", registry.REGISTRY)
    approval = Approval(True)
    client, events, _ = run(
        [[call("clear_past_reminders", query="Harbor test")], [call("cancel_event", title="Harbor test")],
         "Cancelled it."],
        prompt=prompt, ask_quality=True, approval=approval, forbidden_tools=forbidden,
        model_led_preload=["cancel_event"], **OWNER)
    assert [name for name, _ in effects] == ["cancel_event"]
    assert [a["tool"] for a in approval.calls] == ["cancel_event"]      # the single delete's own card
    offered = {s["function"]["name"] for s in client.requests[0].get("tools") or []}
    assert "cancel_event" in offered and not offered & mo.BULK_REMINDER_CLEARERS
    assert "clear_reminders" not in forbidden      # its card lists exactly the matching reminder


def test_the_real_head_start_puts_the_single_delete_first():
    import service.tools  # noqa: F401  (registers the real tools)
    from service import main
    from service.tools.registry import REGISTRY
    assert main._ask_tool_rank("Delete the Harbor test reminder", "")[0][0] == "cancel_event"
    assert main._ask_tool_rank("clear my overdue reminders", "")[0][0] == "clear_past_reminders"
    assert main._ask_tool_rank(ASKED, "")[0][0] == "append_note"        # what the follow-up now leads with
    assert mo.ask_forbidden_tools("Delete the Harbor test reminder", REGISTRY) == mo.BULK_REMINDER_CLEARERS


# --- 7. a tool call printed in the answer ---------------------------------------

def test_the_exact_leaked_call_is_stripped_from_the_answer(synthetic):
    effects, register = synthetic
    register("get_my_day_plan", "assistant_tools")
    leaked = "Tomorrow you have lunch at noon.\n\n`get_my_day_plan(day='tomorrow')`"
    _, events, answer = run([[call("get_my_day_plan")], leaked], prompt="What's on my calendar tomorrow?", ask_quality=True,
                            model_led_preload=["get_my_day_plan"])
    assert answer == "Tomorrow you have lunch at noon."
    assert "get_my_day_plan" not in "".join(published(events))


def test_only_registered_tool_names_with_call_brackets_are_removed():
    names = ["get_my_day_plan", "get_upcoming", "web_search"]
    assert mo.strip_call_text("`get_my_day_plan(day='tomorrow')`", names) == ""
    assert mo.strip_call_text("get_my_day_plan(day='tomorrow')", names) == ""
    assert mo.strip_call_text("You have 2 events. `get_upcoming()`", names) == "You have 2 events."
    assert mo.strip_call_text("```tool_code\nprint(get_my_day_plan(day='tomorrow'))\n```\nLunch at noon.",
                              names) == "Lunch at noon."
    for kept in ("Use f(x) = max_value(3) in math.", "Call web_search to look (it finds pages).",
                 "Lunch (with Dana) at noon."):
        assert mo.strip_call_text(kept, names) == kept


_CODE_NAMES = ["get_my_day_plan", "get_upcoming", "web_search", "read_file", "write_file", "send_email",
               "get_weather", "set_timer", "list_dir", "add_reminder"]
_READ_FILE_ANSWER = ('Here is a function:\n\n```python\ndef read_file(path):\n    with open(path) as f:\n'
                     '        return f.read()\n\ntext = read_file("notes.txt")\nprint(len(text))\n```\n\n'
                     'Call `read_file("notes.txt")` to load it.')


# Code written for the user keeps a function that shares a tool's name.
@pytest.mark.parametrize("code", [
    _READ_FILE_ANSWER,
    "In Python, `write_file(path, data)` would overwrite it.",
    '```python\nresult = web_search("cats")\n```',
    "```python\ndef send_email(to, subject, body):\n    smtp.send(to, subject, body)\n```",
    "Define it with `def set_timer(seconds):` and then call `set_timer(30)`.",
    "```js\nfunction get_weather(city) {\n  return fetch(url + city);\n}\nget_weather('Paris');\n```",
    "Use `self.send_email(msg)` inside the class.",
    'files = list_dir("/tmp")',
    "```python\nfor name in list_dir('.'):\n    print(name)\n```",
    "    data = read_file(path)\n    return data",
    "The helper `read_file(path)` returns the file's text.",
    "```python\ndef read_file(path):\n    return open(path).read()",
    "```python\nimport os\nprint(os.listdir('.'))\n```",
])
def test_code_that_names_a_tool_is_kept(code):
    assert mo.strip_call_text(code, _CODE_NAMES) == code


# A tool call the model wrote as text still goes, in a sentence, on its own
# line or in a block that holds only calls.
@pytest.mark.parametrize("leak, plain", [
    ("`get_my_day_plan(day='tomorrow')`", ""),
    ("You have 2 events. `get_upcoming()`", "You have 2 events."),
    ("Tomorrow you have lunch at noon.\n\n`get_my_day_plan(day='tomorrow')`", "Tomorrow you have lunch at noon."),
    ("```python\nprint(get_upcoming(period='tomorrow'))\n```", ""),
    ("```\nget_upcoming(period='tomorrow')\n```\nYou have nothing tomorrow.", "You have nothing tomorrow."),
    ("```tool_call\nweb_search(query='weather Paris')\n```", ""),
    ("```json\nget_weather(location='Paris')\n```", ""),
    ("```python\nget_weather('Paris')\n```\nIt will be sunny.", "It will be sunny."),
    ("```python\n# check the calendar\nprint(get_upcoming(period='today'))\n```", "# check the calendar"),
    ("```tool_code\nprint(web_search(query='x'))\nprint(get_upcoming(period='today'))\n```", ""),
    ('Sure!\n\n```tool_code\nget_weather(location="Paris", period="tomorrow")\n```', "Sure!"),
    ("```get_upcoming(period='x')```\nYou're free.", "You're free."),
    ("Calling: get_upcoming(period='today')", ""),
    ("- get_upcoming(period='today')", ""),
    ("Let me check. `get_upcoming(period=\"tomorrow\")`", "Let me check."),
    ('web_search("weather in Paris")', ""),
    ('`web_search("weather in Paris")`', ""),
    ("print(web_search('cats'))", ""),
    ("I'll look that up: web_search(query='cats')", "I'll look that up:"),
    ("Let me search for that.\nweb_search('best pizza near me')", "Let me search for that."),
    ("Done.`get_upcoming(period='today')`", "Done."),
    ("`get_upcoming(period='tomorrow')`\nYou're free tomorrow.", "You're free tomorrow."),
    # A call with a value in it is a call, even when a sentence goes on after.
    ('get_weather("Paris") It is sunny in Paris.', "It is sunny in Paris."),
    ('Let me check. web_search("best pizza nyc") Here are some spots.', "Let me check. Here are some spots."),
    ('Sure! add_reminder("Call Sam", "5pm") Reminder set for 5.', "Sure! Reminder set for 5."),
    ('I will run get_weather("Paris") now.', "I will run now."),
    ("Sure!\nget_upcoming(period='today')\nYou're free.", "Sure!\nYou're free."),
    # default_api.<tool>(...) is the tool call, not a method in code.
    ('```tool_code\nprint(default_api.get_weather(city="Paris"))\n```', ""),
    ('```tool_code\nprint(default_api.get_weather(city="Paris"))\n```\nIt will be sunny.', "It will be sunny."),
    ('```python\nprint(default_api.web_search(query="cats"))\n```', ""),
    ('print(default_api.get_weather(city="Paris"))', ""),
    # A call that ends a sentence leaves no space before the punctuation.
    ('Let me check get_weather(city="Paris").', "Let me check."),
    ("Let me look that up web_search(query='cats')!", "Let me look that up!"),
    ("Here you go get_upcoming(period='today'):", "Here you go:"),
    ('Let me check get_weather(city="Paris"), then answer.', "Let me check, then answer."),
    ('Is it sunny get_weather(city="Paris")?', "Is it sunny?"),
    ('Let me check get_weather(city="Paris") (soon).', "Let me check (soon)."),
    ('Okay get_weather(city="Paris") — sunny.', "Okay — sunny."),
    ('Done get_weather(city="Paris") 5 minutes ago.', "Done 5 minutes ago."),
])
def test_a_call_written_as_text_is_still_removed(leak, plain):
    assert mo.strip_call_text(leak, _CODE_NAMES) == plain


def test_a_coding_answer_reaches_the_user_whole(synthetic):
    _, register = synthetic
    register("read_file", "fs_tools", "fs_read")
    _, events, answer = run([_READ_FILE_ANSWER], prompt="Write a Python function that reads a file",
                            ask_quality=True)
    assert answer == _READ_FILE_ANSWER
