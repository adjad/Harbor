"""0.2.2 Ask multi-turn fixes: schedule words out of titles, the "as well" follow-up
hint, the voice rules, and the multi-turn eval's own scoring.

Invented values only; no model, no server, no user store.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from service.memory import subject
from service.schedule_title import strip_schedule_words
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)


TODAY = date(2026, 12, 9)  # a Wednesday


def _strip(title, when, user_text=""):
    return strip_schedule_words(title, user_text, when, today=TODAY)


@pytest.mark.parametrize("title,when,want", [
    ("text dad after he lands at 2PM tmrow", "2026-12-10T14:00", "text dad after he lands"),
    ("call grandma at 5pm", "2026-12-09T17:00", "call grandma"),
    ("pack my gym bag tonight at 9", "2026-12-09T21:00", "pack my gym bag"),
    ("submit lab 4 writeup next monday morning", "2026-12-14T09:00", "submit lab 4 writeup"),
    ("Pay rent by Friday", "2026-12-11T09:00", "Pay rent"),
    ("Dentist on Dec 10th at 9:30 am", "2026-12-10T09:30", "Dentist"),
    ("study for the bio quiz tomorrow afternoon", "2026-12-10T14:00", "study for the bio quiz"),
    ("Prepare tomorrow's slides at 3pm", "2026-12-10T15:00", "Prepare tomorrow's slides"),
    ("tomorrow call mom", "2026-12-10T09:00", "call mom"),
])
def test_schedule_words_leave_the_title(title, when, want):
    assert _strip(title, when) == want


@pytest.mark.parametrize("title,when", [
    # Auditor cases: real words that look like schedule words.
    ("Meeting at Noon Cafe", "2026-12-10T12:00"),
    ("Call Tuesday Smith", "2026-12-15T10:00"),
    ("Read Tomorrow and Tomorrow", "2026-12-10T10:00"),
    ("Tonight Show", "2026-12-09T23:00"),
    ("Midnight Mass", "2026-12-25T00:00"),
    ("Team sync every Monday", "2026-12-14T10:00"),
    ("Standup each friday", "2026-12-11T09:00"),
    ("Sunday Service", "2026-12-13T10:00"),
    ("Monday Motivation", "2026-12-14T08:00"),
    # A phrase that names another moment than when_iso stays.
    ("call grandma at 5pm", "2026-12-09T09:00"),
    ("pay rent friday", "2026-12-12T09:00"),
    ("study tomorrow", "2026-12-12T09:00"),
    ("gym in the morning", "2026-12-10T18:00"),
    # No usable when_iso: nothing to compare with.
    ("call grandma at 5pm", ""),
])
def test_schedule_words_stay_unless_they_match_when_iso_at_an_edge(title, when):
    assert _strip(title, when) == title


@pytest.mark.parametrize("title", [
    "Study for the stats homework", "Finish HIST-210 final essay", "Put on sun cream",
    "Morning run", "Read chapter 4", "Room 2",
])
def test_titles_without_schedule_words_are_unchanged(title):
    assert _strip(title, "2026-12-10T09:00") == title


def test_a_title_the_user_spelled_out_is_kept():
    assert _strip("Tomorrow at half six", "2026-12-10T18:30", 'remind me titled "Tomorrow at half six"') \
        == "Tomorrow at half six"
    assert _strip("Lunch at noon", "2026-12-11T12:00", 'add "Lunch at noon" to friday') == "Lunch at noon"


def test_a_title_that_is_only_schedule_words_is_kept():
    assert _strip("tomorrow at 3pm", "2026-12-10T15:00") == "tomorrow at 3pm"


def test_loop_cleans_only_create_titles_with_a_time_and_audits_the_original(monkeypatch):
    from service.agent import loop
    seen = []
    monkeypatch.setattr(loop, "audit", lambda event, **kw: seen.append((event, kw)))
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    args = {"title": "text dad at 2PM tmrow", "when_iso": f"{tomorrow}T14:00"}
    assert loop._schedule_title_clean("add_reminder", args, "remind me to text dad at 2PM tmrow")["title"] \
        == "text dad"
    assert seen[-1] == ("title_cleaned", {"tool": "add_reminder", "original_title": "text dad at 2PM tmrow",
                                          "title": "text dad", "when_iso": f"{tomorrow}T14:00"})
    assert loop._schedule_title_clean("add_calendar_event", dict(args), "")["title"] == "text dad"
    # No time parsed: the words may be all the user gave, so keep them.
    assert loop._schedule_title_clean("add_reminder", {"title": "text dad at 2PM tmrow"}, "")["title"] \
        == "text dad at 2PM tmrow"
    # Other tools are never touched.
    assert loop._schedule_title_clean("update_event", dict(args), "") == args


def test_a_date_only_when_iso_keeps_the_clock_time_from_the_title_or_request():
    from service.agent.loop import _schedule_title_clean
    got = _schedule_title_clean("add_reminder", {"title": "Call dentist at 3pm", "when_iso": "2026-12-10"},
                                "remind me to call the dentist thursday")
    assert got["when_iso"] == "2026-12-10T15:00" and "all_day" not in got
    # A clock only in the request may belong to something else: no guess, no all-day.
    rent = {"title": "Pay rent", "when_iso": "2026-12-27"}
    assert _schedule_title_clean("add_reminder", dict(rent),
                                 "remind me on the 27th to pay rent, the office closes at 5pm") == rent
    # The title's clock wins over another one in the request.
    got = _schedule_title_clean("add_reminder", {"title": "Call dentist at 3pm", "when_iso": "2026-12-10"},
                                "remind me to call the dentist at 3pm, they close at 5pm")
    assert got["when_iso"] == "2026-12-10T15:00"
    # Two different times: neither guess, nor all-day, nor a stripped title.
    two = {"title": "Gym at 6pm or 7pm", "when_iso": "2026-12-10"}
    assert _schedule_title_clean("add_reminder", dict(two), "gym at 6pm or 7pm") == two


def test_added_event_makes_the_next_as_well_a_new_block_on_that_day():
    rec = subject.build([{"name": "add_calendar_event",
                          "args": {"title": "Study for the bio quiz", "when_iso": "2026-12-10T14:00",
                                   "duration_min": 60}}])
    assert rec["event"] == {"title": "Study for the bio quiz", "when": "2026-12-10T14:00", "minutes": 60,
                            "added": True}
    line = subject.hint(rec)
    assert "at 2026-12-10T14:00 for 60 min" in line
    assert "'as well'" in line and "same day" in line and "no notes or reminders search" in line


def test_added_reminder_keeps_its_time_in_the_subject():
    rec = subject.build([{"name": "add_reminder", "args": {"title": "Call the pharmacy",
                                                           "when_iso": "2026-12-09T16:00"}}])
    assert rec["reminder"] == {"title": "Call the pharmacy", "when": "2026-12-09T16:00", "added": True}
    assert "ADDED that reminder" in subject.hint(rec)


def test_a_read_or_a_move_gives_no_add_another_hint():
    moved = subject.build([{"name": "update_event", "args": {"title": "Dentist", "when_iso": "2026-12-10T16:30"}}])
    assert "ADDED" not in subject.hint(moved)
    assert "ADDED" not in subject.hint({"person": {"name": "Sam", "channel": "messages"}})


def test_voice_rules_forbid_emoji_and_filler():
    from service.agent import loop
    from service.model_only import ASK_DAY_PLAN_HINT, ASK_STYLE_HINT
    src = " ".join(v for v in vars(loop).values() if isinstance(v, str) and "YOUR VOICE" in v)
    assert "- No emoji" in src and "Emoji sparingly" not in src
    assert "Let me know if" in src          # named as what NOT to write
    assert "No emoji" in ASK_STYLE_HINT and "closing offers" in ASK_STYLE_HINT
    assert "not commitments" in ASK_DAY_PLAN_HINT and "Name each item once" in ASK_DAY_PLAN_HINT


def test_stale_notes_miss_does_not_invite_a_question():
    from service.tools import notes_tools
    text = notes_tools._strict_miss("'clni'", {"status": "stale", "reason": "Notes did not answer in time"}, 0)
    assert "offer to try again" not in text
    assert "do not ask about the note" in text


# ------------------------------------------------------------- the eval's own scoring

def test_eval_style_labels():
    from scripts.run_multiturn_eval import style_labels
    clean = "Added Study for the bio quiz tomorrow, 2 to 3 PM."
    assert style_labels(clean, acted=True, allow_question=False, tool_results=[]) == []
    assert "emoji" in style_labels("Done 😊", acted=False, allow_question=False, tool_results=[])
    assert "filler" in style_labels("That's all set for you! Added it.", acted=True, allow_question=False,
                                    tool_results=[])
    assert "needless_question" in style_labels("Which day should I use?", acted=True, allow_question=False,
                                               tool_results=[])
    assert style_labels("Which day?", acted=True, allow_question=True, tool_results=[]) == []
    assert "table" in style_labels("| a | b |\n|---|---|\n| 1 | 2 |", acted=False, allow_question=False,
                                   tool_results=[])
    line = "- 2 pm · Study for the stats homework (calendar) and a long tail so it passes eighty chars"
    assert "raw_tool_text" in style_labels(f"Here:\n{line}", acted=False, allow_question=False,
                                           tool_results=[{"name": "get_my_day_plan", "result": line}])
    # A write receipt may be relayed.
    assert style_labels(line, acted=False, allow_question=False,
                        tool_results=[{"name": "add_reminder", "result": line}]) == []


def test_eval_conversations_load_and_history_carries_calls():
    from scripts.run_multiturn_eval import history_turn, load_conversations, turn_case
    convs = load_conversations()
    assert 25 <= len(convs) <= 40
    assert all(2 <= len(c["turns"]) <= 5 for c in convs)
    conv = next(c for c in convs if c["id"] == "study_blocks_as_well")
    calls = [{"name": "add_calendar_event", "args": {"title": "Study", "when_iso": "2026-12-10T14:00"},
              "result": "Added"}]
    turn = history_turn("add time tomorrow", {"final": "Added Study."}, calls)
    assert turn == {"user": "add time tomorrow", "assistant": "Added Study.", "tools": "add_calendar_event",
                    "calls": calls}
    case = turn_case(conv, 1, (turn,))
    assert case.history == (turn,) and case.expect[0].tools == ("add_calendar_event",)
    assert "search_notes" in case.forbid


def test_date_only_reminder_becomes_all_day():
    from service.agent.loop import _schedule_title_clean
    got = _schedule_title_clean("add_reminder", {"title": "Pay the Chase bill", "when_iso": "2026-12-27"},
                                "remind me to pay it on the 27th")
    assert got["all_day"] is True and got["when_iso"] == "2026-12-27"
    timed = _schedule_title_clean("add_reminder", {"title": "Pay", "when_iso": "2026-12-27T09:00"}, "")
    assert "all_day" not in timed


def test_style_hint_gives_part_of_day_defaults():
    from service.model_only import ASK_STYLE_HINT
    assert "afternoon 2 PM" in ASK_STYLE_HINT and "60 minutes" in ASK_STYLE_HINT


# --- a draft request never reaches a send (eval: "draft a reply to dad" -> send_message)

@pytest.mark.parametrize("prompt,want", [
    ("draft a reply to dad saying yes, I'll be there at six", "draft_message"),
    ("can you draft a text to Mira about tonight", "draft_message"),
    ("write it but don't send it", "draft_message"),
    ("reply to Owen, let me see it first", "draft_message"),
    ("text Mira I'm running late", None),
    ("draft it and send it to Owen", None),
    ("draft an email to Priya and send it", None),
    ("write it but don’t send it", "draft_message"),
    ("dont send it yet, draft it", "draft_message"),
    # Auditor cases: a send that mentions a draft is a send.
    ("send the draft I made to Sam", None),
    ("send my first draft to Bob", None),
    ("draft it, then send", None),
    ("don't send it late, send now", None),
    ("don’t send it late, send now", None),
    # The user sends it themselves: a draft.
    ("draft the reply, I'll send it myself", "draft_message"),
    ("draft the reply, I’ll send it myself", "draft_message"),
    ("write the text to Owen, I will send it", "draft_message"),
    ("reply to Mira, I can send it later", "draft_message"),
])
def test_draft_request_turns_a_send_into_its_draft(prompt, want):
    from service.agent.loop import _draft_instead_of_send
    got = _draft_instead_of_send("send_message", {"to": "Dad", "text": "Yes"}, prompt)
    assert (got[0] if got else None) == want
    if want:
        assert got[1] == {"to": "Dad", "text": "Yes"}


def test_draft_request_maps_email_sends_and_refuses_thread_replies():
    from service.agent.loop import _draft_instead_of_send
    name, args = _draft_instead_of_send("send_email", {"to": "a@example.com", "subject": "Hi", "body": "B"},
                                        "draft an email to the landlord")
    assert name == "draft_email" and args == {"to": "a@example.com", "subject": "Hi", "body": "B"}
    name, reason = _draft_instead_of_send("reply_to_email", {"message_id": "m1", "body": "B"},
                                          "draft a reply to the landlord")
    assert name == "" and "Not sent" in reason and "draft_email" in reason


def test_a_draft_turn_runs_the_draft_and_never_the_send(synthetic):
    from tests.test_model_led_integration import Approval, call, run
    effects, register = synthetic
    params = {"type": "object", "properties": {"to": {"type": "string"}, "text": {"type": "string"}},
              "required": ["to", "text"], "additionalProperties": False}
    register("send_message", "action_tools", "messages_send", parameters=params)
    register("draft_message", "action_tools", "messages_draft", parameters=params)
    client, events, _ = run([[call("send_message", to="Dad", text="Yes, I'll be there at six.")],
                             "Drafted it for you to check."],
                            prompt="draft a reply to dad saying yes I'll be there at six",
                            approval=(approval := Approval(allowed=True)),
                            model_led_preload=["send_message", "draft_message"],
                            claim_effect=lambda tool, args: {"admitted": True},
                            finish_effect=lambda claim, ok: True)
    assert [n for n, _ in effects] == ["draft_message"]
    assert [c["tool"] for c in approval.calls] == ["draft_message"]
    assert [e["name"] for e in events if e["type"] == "tool_call"] == ["draft_message"]
    assert effects[0][1] == {"to": "Dad", "text": "Yes, I'll be there at six."}


def test_a_draft_turn_with_no_draft_tool_offered_sends_nothing(synthetic):
    from tests.test_model_led_integration import Approval, call, run
    effects, register = synthetic
    register("send_message", "action_tools", "messages_send", parameters={
        "type": "object", "properties": {"to": {"type": "string"}, "text": {"type": "string"}},
        "required": ["to", "text"], "additionalProperties": False})
    client, _, _ = run([[call("send_message", to="Dad", text="Yes")], "ok"],
                       prompt="draft a reply to dad saying yes", approval=Approval(allowed=True),
                       model_led_preload=["send_message"],
                       claim_effect=lambda tool, args: {"admitted": True},
                       finish_effect=lambda claim, ok: True)
    assert effects == []
    tool_msgs = [m for m in client.requests[-1]["messages"] if m.get("role") == "tool"]
    refusal = next(m["content"] for m in tool_msgs if "Not sent" in m["content"])
    assert "can't send from here" in refusal and "show them the text" in refusal
    assert "draft_message" not in refusal


def test_reminder_description_treats_part_of_day_as_a_time():
    from service.tools.registry import REGISTRY
    import service.tools.assistant_tools  # noqa: F401  (registers add_reminder)
    desc = REGISTRY["add_reminder"].description
    assert "morning 09:00" in desc and "ask for an unspecified alert time" not in desc


def test_style_hint_keeps_brainstorming_off_tools():
    from service.model_only import ASK_STYLE_HINT
    assert "Brainstorming" in ASK_STYLE_HINT and "no web_search" in ASK_STYLE_HINT


@pytest.mark.parametrize("tool", ["schedule_send", "forward_email", "send_chat"])
def test_other_sends_on_a_draft_request_are_refused_with_the_text_shown(tool):
    from service.agent.loop import _draft_instead_of_send
    name, reason = _draft_instead_of_send(tool, {"to": "Sam"}, "draft a note to Sam about Friday")
    assert name == "" and "can't send from here" in reason
    assert _draft_instead_of_send(tool, {"to": "Sam"}, "send Sam a note about Friday") is None
