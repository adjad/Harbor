"""0.2.2 Ask multi-turn fixes: schedule words out of titles, the "as well" follow-up
hint, the voice rules, and the multi-turn eval's own scoring.

Invented values only; no model, no server, no user store.
"""
from __future__ import annotations

import pytest

from service.memory import subject
from service.schedule_title import strip_schedule_words


@pytest.mark.parametrize("title,want", [
    ("text dad after he lands at 2PM tmrow", "text dad after he lands"),
    ("call grandma at 5pm", "call grandma"),
    ("pack my gym bag tonight at 9", "pack my gym bag"),
    ("submit lab 4 writeup next monday morning", "submit lab 4 writeup"),
    ("Pay rent by Friday", "Pay rent"),
    ("Dentist on Dec 10th at 9:30 am", "Dentist"),
    ("study for the bio quiz tomorrow afternoon", "study for the bio quiz"),
    ("Prepare tomorrow's slides at 3pm", "Prepare tomorrow's slides"),
])
def test_schedule_words_leave_the_title(title, want):
    assert strip_schedule_words(title) == want


@pytest.mark.parametrize("title", [
    "Study for the stats homework", "Finish HIST-210 final essay", "Put on sun cream",
    "Morning run", "Read chapter 4", "Room 2",
])
def test_titles_without_schedule_words_are_unchanged(title):
    assert strip_schedule_words(title) == title


def test_a_title_the_user_spelled_out_is_kept():
    assert strip_schedule_words("Tomorrow at half six", 'remind me friday titled "Tomorrow at half six"') \
        == "Tomorrow at half six"
    assert strip_schedule_words("Lunch at noon", 'add "Lunch at noon" to friday') == "Lunch at noon"


def test_a_title_that_is_only_schedule_words_is_kept():
    assert strip_schedule_words("tomorrow at 3pm") == "tomorrow at 3pm"


def test_loop_cleans_only_create_titles_with_a_time():
    from service.agent.loop import _schedule_title_clean
    args = {"title": "text dad at 2PM tmrow", "when_iso": "2026-12-10T14:00"}
    assert _schedule_title_clean("add_reminder", args, "remind me to text dad at 2PM tmrow")["title"] == "text dad"
    assert _schedule_title_clean("add_calendar_event", dict(args), "")["title"] == "text dad"
    # No time parsed: the words may be all the user gave, so keep them.
    assert _schedule_title_clean("add_reminder", {"title": "text dad at 2PM tmrow"}, "")["title"] \
        == "text dad at 2PM tmrow"
    # Other tools are never touched.
    assert _schedule_title_clean("update_event", dict(args), "") == args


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
