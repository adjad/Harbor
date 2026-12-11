"""The Day's timeline and the Brief's lines on Linux (logic/day_timeline.py), held to what the app's own
Swift answered (tests/NotchDayChecks.swift through tests/LinuxVectors.swift)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import linux_vectors  # noqa: E402
from harbor_shell.logic import brief_summary, day_timeline  # noqa: E402
from harbor_shell.logic.day_sources import UncheckedMail  # noqa: E402
from harbor_shell.logic.day_timeline import (DayTimeline, NextTitle, SoonItem, SoonNothing,  # noqa: E402
                                             SoonUnknown)
from harbor_shell.logic.day_types import (DayBlockInput, DayCalendarState, DayDueState, DayItem,  # noqa: E402
                                          DayMember, DayNeedInput, DayStyle, DayTodoInput, NeedsYouInput, rounded)
from linux_vectors import run  # noqa: E402

# The checks' own clock: whole minutes from a midnight 20,000 days on, "H:MM" with C's truncating division.
DAY_START = 86400.0 * 20_000


def clock(t: float) -> str:
    minutes = rounded((t - DAY_START) / 60)
    quotient = abs(minutes) // 60 * (1 if minutes >= 0 else -1)
    return f"{quotient}:{minutes - quotient * 60:02d}"


def day_clock(t: float) -> str:
    return "earlier " + clock(t + 24 * 3600)


FUNCTIONS = {"clock": clock, "dayClock": day_clock}

# Swift calls it `agenda` twice (the instance method and the Next card's static one).
def agenda(self_: DayTimeline, now: float, is_today: bool):
    return self_.agenda(now, is_today)


PORTS = {
    "DayTimeline.nextUp": DayTimeline.next_up,
    "DayTimeline.nothingNextLine": DayTimeline.nothing_next_line,
    "DayTimeline.isOnNow": DayTimeline.is_on_now,
    "DayTimeline.nextLabel": DayTimeline.next_label,
    "DayTimeline.spokenNextLabel": DayTimeline.spoken_next_label,
    "DayTimeline.nowFreeLine": DayTimeline.now_free_line,
    "DayTimeline.nextTimeLine": DayTimeline.next_time_line,
    "DayTimeline.agendaWithout": DayTimeline.agenda_without,
    "DayTimeline.laterRows": DayTimeline.later_rows,
    "DayTimeline.moreLine": DayTimeline.more_line,
    "DayTimeline.laterTime": DayTimeline.later_time,
    "DayTimeline.durationFraction": DayTimeline.duration_fraction,
    "DayTimeline.laterDetail": DayTimeline.later_detail,
    "DayTimeline.rowsBeforeMore": DayTimeline.rows_before_more,
    "DayTimeline.trimLater": DayTimeline.trim_later,
    "DayTimeline.nextButtons": DayTimeline.next_buttons,
    "DayTimeline.build": DayTimeline.build,
    "DayTimeline.isPlaceholderEvent": DayTimeline.is_placeholder_event,
    "DayTimeline.eventTitle": DayTimeline.event_title,
    "DayTimeline.isTimed": DayTimeline.is_timed,
    "DayTimeline.happensAtTime": DayTimeline.happens_at_time,
    "DayTimeline.todoKey": DayTimeline.todo_key,
    "DayTimeline.isMessageSource": DayTimeline.is_message_source,
    "DayTimeline.isMessageReview": DayTimeline.is_message_review,
    "DayTimeline.messagesWaitingLine": DayTimeline.messages_waiting_line,
    "DayTimeline.sourceSymbol": DayTimeline.source_symbol,
    "DayTimeline.sourceName": DayTimeline.source_name,
    "DayTimeline.stillToFit": DayTimeline.still_to_fit,
    "DayTimeline.plannedTitles": DayTimeline.planned_titles,
    "DayTimeline.briefTasks": DayTimeline.brief_tasks,
    "DayTimeline.holdsTime": DayTimeline.holds_time,
    "DayTimeline.agenda": agenda,
    "DayTimeline.gutter": DayTimeline.gutter,
    "DayTimeline.agendaDetail": DayTimeline.agenda_detail,
    "DayTimeline.freeLine": DayTimeline.free_line,
    "DayTimeline.earlierLine": DayTimeline.earlier_line,
    "DayTimeline.length": DayTimeline.length,
    "DayTimeline.floorHour": DayTimeline.floor_hour,
    "DayTimeline.ceilHour": DayTimeline.ceil_hour,
    "DayTimeline.duration": DayTimeline.duration,
    "DayTimeline.isJunk": DayTimeline.is_junk,
    "DayTimeline.badgeCount": DayTimeline.badge_count,
    "DayTimeline.plainWarning": DayTimeline.plain_warning,
    "DayTimeline.afterHoursLine": DayTimeline.after_hours_line,
    "DayTimeline.plainReason": DayTimeline.plain_reason,
    "DayTimeline.count": DayTimeline.count,
    "DayTimeline.blurb": DayTimeline.blurb,
    "DayTimeline.isOnTheClock": DayTimeline.is_on_the_clock,
    "DayTimeline.isDueBy": DayTimeline.is_due_by,
    "DayTimeline.things": DayTimeline.things,
    "DayTimeline.clockAndDue": DayTimeline.clock_and_due,
    "DayTimeline.lede": DayTimeline.lede,
    "DayTimeline.needsYou": DayTimeline.needs_you,
    "DayTimeline.needsYouList": DayTimeline.needs_you_list,
    "DayTimeline.briefSource": DayTimeline.brief_source,
    "DayTimeline.briefLines": DayTimeline.brief_lines,
    "DayTimeline.removalIDs": DayTimeline.removal_ids,
    "DayTimeline.removedNotice": DayTimeline.removed_notice,
    "DayTimeline.bringBackLabel": DayTimeline.bring_back_label,
    "DayTimeline.undoFailedNotice": DayTimeline.undo_failed_notice,
    "DayTimeline.plannedTitle": DayTimeline.planned_title,
    "DayTimeline.planOrigin": DayTimeline.plan_origin,
    "DayTimeline.actionFailure": DayTimeline.action_failure,
    "DayTimeline.alreadyPlanned": DayTimeline.already_planned,
    "DayTimeline.mailNeedingYou": DayTimeline.mail_needing_you,
    "DayTimeline.isBulkMail": DayTimeline.is_bulk_mail,
}

# What the Mac's sentence says -> what Linux says.
LINUX_WORDS = {
    "open Reminders to see them": "open your reminders to see them",
    "added to Reminders": "added to your reminders",
    "Texts need Full Disk Access": "Texts need an account connected in Harbor's Settings",
    # Day's calendar sentence and the mail row, as the shared source helpers say them on Linux.
    "Harbor can't read your calendar. Open Allow… to let it. If Calendars is already on in System Settings, press Start over, then Allow.":
        "Harbor can't read your calendar yet. Connect a calendar account in Settings.",
    "Harbor reads Mail while Mail is open": "Harbor can't read your mail right now",
    "No Mail accounts on this Mac": "No mail accounts connected",
}

# Words a person on Linux must never read.
FORBIDDEN = ("Mac", "notch", "System Settings", "⌘", "Full Disk Access", "Apple", "iCloud")


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def test_every_recorded_case_matches_the_app(monkeypatch):
    answers = []
    real_same = linux_vectors.same
    monkeypatch.setattr(linux_vectors, "same", lambda got, want: answers.append(got) or real_same(got, want))
    ran = run("notch_day", PORTS, types=("DayTimeline",), functions=FUNCTIONS, linux_words=LINUX_WORDS)
    assert ran >= 400
    # What the port says to a person never names a Mac, the notch or its settings.
    said = [s for a in answers for s in strings(a)]
    assert said
    bad = [s for s in said if any(w in s for w in FORBIDDEN)]
    assert not bad, bad[:5]


# ---- What the vectors can't say ------------------------------------------------------------------------

def item(**kw) -> DayItem:
    base = dict(id="x", title="Thing", detail="", start=DAY_START + 9 * 3600, end=DAY_START + 10 * 3600,
                style=DayStyle.CALENDAR)
    return DayItem(**{**base, **kw})


def test_clock_helper_matches_the_checks_for_negative_times():
    assert clock(DAY_START - 5 * 60) == "0:-5"
    assert clock(DAY_START + 13 * 3600 + 7 * 60) == "13:07"


def test_day_style_orders_a_calendar_event_before_a_plan_block_before_a_caught_plan():
    at = DAY_START + 10 * 3600
    rows = [item(id="c", style=DayStyle.CAUGHT, begins=at, start=at, ends=at + 3600),
            item(id="t", style=DayStyle.TASK, begins=at, start=at, ends=at + 3600),
            item(id="e", style=DayStyle.CALENDAR, begins=at, start=at, ends=at + 3600)]
    assert DayTimeline.next_up(rows, DAY_START).id == "e"
    assert DayTimeline.next_up(rows[:2], DAY_START).id == "t"


def test_junk_rules_follow_swift_character_sets():
    assert DayTimeline.is_junk("   ") and DayTimeline.is_junk("a") and DayTimeline.is_junk("?!")
    assert not DayTimeline.is_junk("界")          # one CJK character can be a word
    assert DayTimeline.is_junk("N/A.") and DayTimeline.is_junk("  Nothing  ")
    assert not DayTimeline.is_junk("$5 rent")      # symbols are not punctuation
    assert not DayTimeline.is_placeholder_event("1:1") and DayTimeline.is_placeholder_event("TBD!")
    assert not DayTimeline.is_placeholder_event("") and not DayTimeline.is_placeholder_event("Untitled")


def test_todo_key_keeps_letters_marks_and_digits():
    assert DayTimeline.todo_key("Café 2: Ångström!") == "café2ångström"
    assert DayTimeline.todo_key("é") == "é"


def test_removed_notice_reads_signed_numbers_like_swift():
    members = [DayMember("a", "1"), DayMember("b", "2")]
    make = lambda title: item(title=title, members=members, style=DayStyle.SUGGESTED)
    assert DayTimeline.removed_notice(make("Review +3 notes")) == "Removed 2 notes from your day"
    assert DayTimeline.removed_notice(make("Review x emails")) == "Removed 2 items from your day"
    assert DayTimeline.removed_notice(make("Review 99999999999999999999 emails")) == "Removed 2 items from your day"


def test_lede_with_an_unchecked_account_names_it():
    text = DayTimeline.lede("Monday", True, None, [], [], None, unread=["email"],
                            unchecked_mail=UncheckedMail(reconnect=["a@example.com"]))
    assert text.startswith("It's Monday. ") and "a@example.com" in text


def test_a_blurb_on_another_day_says_that_day():
    empty = DayTimeline(from_=DAY_START, to=DAY_START + 4 * 3600, items=[], all_day=[])
    assert DayTimeline.blurb(empty, [], False, DAY_START + 86400, clock) == "Nothing is planned that day."
    one = DayNeedInput(id="r", title="Pay rent", source="reminders", due=DAY_START + 12 * 3600)
    assert DayTimeline.blurb(empty, [one], False, DAY_START + 86400, clock, day_start=DAY_START).startswith(
        "Pay rent is the main thing that day.")


def test_brief_lines_always_keep_their_four_rows():
    lines = DayTimeline.brief_lines(calendar=None, mail=None, texts=None, soon=SoonUnknown())
    assert [l.tag for l in lines] == ["CAL", "MAIL", "TEXTS", "SOON"]
    assert all(l.muted for l in lines)
    soon = DayTimeline.brief_lines(calendar=None, mail=None, texts=None, soon=SoonItem("Exam", "Fri", "manual"))
    assert soon[-1].source.name == "CALENDAR" and soon[-1].trailing == "Fri"
    assert DayTimeline.brief_lines(calendar=None, mail=None, texts=None, soon=SoonNothing())[-1].text == \
        "Nothing in the next week"


def test_the_day_is_free_to_read_as_a_value():
    # The nested names are on the namespace as in Swift.
    assert DayTimeline.BriefTask is day_timeline.BriefTask and DayTimeline.hour == 3600
    assert DayTimeline.next_buttons(True, True, False) == [DayTimeline.NextButton.OPEN, DayTimeline.NextButton.MOVE]
    assert NextTitle("a", "b").time == "b" and DayCalendarState.READ.is_read and DayDueState.READ.is_read
    assert DayTodoInput(id="t", title="x", source="mail").kind == "" and NeedsYouInput(kind="due", text="x").id is None
    assert DayBlockInput(id="b", title="t", start=0.0, kind="task").members == []
