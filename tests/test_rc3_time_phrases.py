"""Spoken reminder times on the rules path: noon and midnight as clock times,
and a named day kept when a part-of-day word is said with it."""
from __future__ import annotations

from datetime import datetime

import pytest

from service.reminder_intent import resolve_alert_datetime
from service.tasks.temporal import resolve_named_time

# Tuesday, 10 November 2026, 10:30.
NOW = datetime(2026, 11, 10, 10, 30)


@pytest.mark.parametrize("text, expected", [
    ("remind me at noon to call", datetime(2026, 11, 10, 12, 0)),
    ("remind me at midnight to stretch", datetime(2026, 11, 11, 0, 0)),
    ("remind me tomorrow noon to call", datetime(2026, 11, 11, 12, 0)),
    ("remind me tomorrow at noon to call", datetime(2026, 11, 11, 12, 0)),
    ("remind me friday noon to call", datetime(2026, 11, 13, 12, 0)),
    ("remind me tomorrow midnight to stretch", datetime(2026, 11, 11, 0, 0)),
    ("remind me tomorrow at midnight to stretch", datetime(2026, 11, 11, 0, 0)),
    ("remind me tonight at midnight to stretch", datetime(2026, 11, 11, 0, 0)),
    # Digit clocks are untouched.
    ("remind me tomorrow at 9am to call", datetime(2026, 11, 11, 9, 0)),
    ("remind me at 6pm to call", datetime(2026, 11, 10, 18, 0)),
])
def test_noon_and_midnight_resolve_on_both_reminder_paths(text, expected):
    assert resolve_alert_datetime(text, now=NOW) == expected
    assert resolve_named_time(text, now=NOW) == (expected, "")


def test_a_named_date_keeps_its_day_at_noon():
    # The date was already kept for "sept 28 at 7pm"; "at noon" asked instead.
    assert resolve_named_time("remind me nov 28 at noon to call", now=NOW) == (
        datetime(2026, 11, 28, 12, 0), "")
    assert resolve_named_time("remind me nov 28 at 7pm to call", now=NOW) == (
        datetime(2026, 11, 28, 19, 0), "")


@pytest.mark.parametrize("text, expected", [
    # A part of day said with a day is that day's.
    ("remind me friday evening to call mom", datetime(2026, 11, 13, 18, 0)),
    ("remind me monday morning", datetime(2026, 11, 16, 9, 0)),
    ("remind me tomorrow night", datetime(2026, 11, 11, 20, 0)),
    ("remind me tomorrow in the evening to call", datetime(2026, 11, 11, 18, 0)),
    ("remind me friday evening at 7 to call", datetime(2026, 11, 13, 19, 0)),
    ("remind me tomorrow morning at 7", datetime(2026, 11, 11, 7, 0)),
    ("remind me tonight at 9", datetime(2026, 11, 10, 21, 0)),
    ("remind me to call mom friday evening", datetime(2026, 11, 13, 18, 0)),
    # On its own it is still the next one, today when it has not passed.
    ("remind me this evening", datetime(2026, 11, 10, 18, 0)),
    ("remind me in the evening", datetime(2026, 11, 10, 18, 0)),
    ("remind me in the morning", datetime(2026, 11, 11, 9, 0)),
    ("remind me next morning", datetime(2026, 11, 11, 9, 0)),
    ("remind me this afternoon to call", datetime(2026, 11, 10, 15, 0)),
    # A day word elsewhere in the sentence does not move "this evening".
    ("remind me this evening about friday's meeting", datetime(2026, 11, 10, 18, 0)),
    ("remind me this evening about the friday night party", datetime(2026, 11, 10, 18, 0)),
    ("remind me tonight", datetime(2026, 11, 10, 20, 0)),
    ("remind me tomorrow", datetime(2026, 11, 11, 9, 0)),
])
def test_a_part_of_day_said_with_a_day_keeps_that_day(text, expected):
    assert resolve_alert_datetime(text, now=NOW) == expected


# Tuesday, 10 November 2026, 14:00, for the typed-task resolver.
AFTERNOON = datetime(2026, 11, 10, 14, 0)


@pytest.mark.parametrize("text, expected", [
    ("tomorrow 7pm", datetime(2026, 11, 11, 19, 0)),
    ("tomorrow at 7", datetime(2026, 11, 11, 19, 0)),
    ("tomorrow at 7:30", datetime(2026, 11, 11, 19, 30)),
    ("friday at 7", datetime(2026, 11, 13, 19, 0)),
    ("tomorrow morning at 8", datetime(2026, 11, 11, 8, 0)),
    ("at 7pm on friday", datetime(2026, 11, 13, 19, 0)),
    ("at 7 tomorrow", datetime(2026, 11, 11, 19, 0)),
    ("nov 15 at 5", datetime(2026, 11, 15, 17, 0)),
    ("nov 15 at 17:30", datetime(2026, 11, 15, 17, 30)),
    ("friday night at 12", datetime(2026, 11, 14, 0, 0)),
    # Unchanged forms.
    ("friday at 7pm", datetime(2026, 11, 13, 19, 0)),
    ("7pm friday", datetime(2026, 11, 13, 19, 0)),
    ("nov 15 at 5pm", datetime(2026, 11, 15, 17, 0)),
    ("tomorrow at noon", datetime(2026, 11, 11, 12, 0)),
])
def test_a_clock_said_with_a_day_is_that_clock(text, expected):
    assert resolve_named_time(text, now=AFTERNOON) == (expected, "")


@pytest.mark.parametrize("text, expected", [
    ("tomorrow", (datetime(2026, 11, 11, 9, 0), "morning")),
    ("nov 15", (datetime(2026, 11, 15, 9, 0), "morning")),
    ("tonight", (datetime(2026, 11, 10, 20, 0), "tonight")),
    ("tomorrow evening", (datetime(2026, 11, 11, 18, 0), "evening")),
    # Digits that are not a clock leave the day default alone.
    ("tomorrow 3 pages", (datetime(2026, 11, 11, 9, 0), "morning")),
])
def test_a_day_without_a_clock_keeps_its_default(text, expected):
    assert resolve_named_time(text, now=AFTERNOON) == expected


@pytest.mark.parametrize("text", [
    "the day after tomorrow",
    "on the 15th at 6pm",
    "on the 15th",
    # A clock the day phrase did not take is not replaced by 9 AM.
    "tomorrow to at 7pm",
    "tomorrow at 7 a.m.",
    "this evening at 7",
])
def test_a_time_it_cannot_place_is_not_guessed(text):
    assert resolve_named_time(text, now=AFTERNOON) == (None, "")


@pytest.mark.parametrize("text", [
    # A day it does not compute, said with the clock, is not the next clock.
    "next week at 10am",
    "at 10am next week",
    "at noon on thanksgiving",
    "on christmas eve at 8pm",
    "in two weeks at 9am",
    "at 9am in 3 days",
    "next month at 9am",
    "on the first at 9am",
    "next week in the morning",
])
def test_a_day_it_cannot_compute_is_not_read_as_the_next_clock(text):
    assert resolve_named_time(text, now=AFTERNOON) == (None, "")


@pytest.mark.parametrize("text, expected", [
    ("at 9am", datetime(2026, 11, 11, 9, 0)),
    ("tomorrow at 9am to plan next week", datetime(2026, 11, 11, 9, 0)),
    ("at 9am to plan next week", datetime(2026, 11, 11, 9, 0)),
    ("at 9am to plan for next week", datetime(2026, 11, 11, 9, 0)),
    ("next week monday at 9am", datetime(2026, 11, 16, 9, 0)),
    ("in the morning", datetime(2026, 11, 11, 9, 0)),
])
def test_a_supported_day_or_a_title_day_keeps_its_clock(text, expected):
    assert resolve_named_time(text, now=AFTERNOON)[0] == expected


@pytest.mark.parametrize("text, expected", [
    ("remind me tomorrow 7pm to call mom", "2026-11-11T19:00"),
    ("remind me to call mom tomorrow at 7:30", "2026-11-11T19:30"),
    ("remind me to call mom at 7pm on friday", "2026-11-13T19:00"),
    ("remind me to pay rent on nov 15 at 5", "2026-11-15T17:00"),
    ("remind me to call mom tomorrow morning at 8", "2026-11-11T08:00"),
    ("remind me to call mom tomorrow", "2026-11-11T09:00"),
])
def test_typed_reminder_uses_the_stated_clock(text, expected):
    from service.tasks.compiler import compile_reminder_create
    plan = compile_reminder_create(text, now=AFTERNOON)
    assert plan is not None and plan.status == "ready"
    assert plan.temporal.absolute_iso == expected


@pytest.mark.parametrize("text", [
    "remind me to call mom on the 15th at 6pm",
    "remind me the day after tomorrow to renew the passport",
    "remind me tomorrow to call mom at 7pm",
])
def test_typed_reminder_does_not_file_an_unplaced_time(text):
    from service.tasks.compiler import compile_reminder_create
    plan = compile_reminder_create(text, now=AFTERNOON)
    assert plan is None or (plan.status != "ready" and not plan.temporal.absolute_iso)


@pytest.mark.parametrize("text", [
    # A clock only inside the quoted title is title text, not the alert.
    'remind me tomorrow to "review at 6pm"',
    # Digits after "at" that are not a clock.
    "remind me tomorrow to look at 3 houses",
])
def test_a_clock_that_is_title_text_keeps_the_day_default(text):
    from service.tasks.compiler import compile_reminder_create
    plan = compile_reminder_create(text, now=AFTERNOON)
    assert plan is not None and plan.status == "ready"
    assert plan.temporal.absolute_iso == "2026-11-11T09:00"


@pytest.mark.parametrize("text, expected", [
    # A part of day said with its own clock is that clock, not the default hour.
    ("remind me this evening at 8", datetime(2026, 11, 10, 20, 0)),
    ("remind me this evening at 8pm to call", datetime(2026, 11, 10, 20, 0)),
    ("remind me this evening at 8:30", datetime(2026, 11, 10, 20, 30)),
    ("remind me this afternoon at 3", datetime(2026, 11, 10, 15, 0)),
    ("remind me later this evening at 9", datetime(2026, 11, 10, 21, 0)),
    # Already past today: the next one, as the bare part of day already does.
    ("remind me in the morning at 7", datetime(2026, 11, 11, 7, 0)),
    ("remind me next evening at 8", datetime(2026, 11, 11, 20, 0)),
    # The clock may come before the word.
    ("yes remind me at 8pm this evening", datetime(2026, 11, 10, 20, 0)),
    ("remind me at 8 this evening", datetime(2026, 11, 10, 20, 0)),
    ("remind me at 3pm this afternoon", datetime(2026, 11, 10, 15, 0)),
])
def test_a_part_of_day_with_its_own_clock_is_that_clock(text, expected):
    assert resolve_alert_datetime(text, now=NOW) == expected


@pytest.mark.parametrize("text, expected", [
    # "at <clock> at night" and "at <clock> tonight" keep the said clock.
    ("remind me at 10 at night to lock the door", datetime(2026, 11, 10, 22, 0)),
    ("remind me at 11 at night", datetime(2026, 11, 10, 23, 0)),
    ("remind me at 9 at night", datetime(2026, 11, 10, 21, 0)),
    ("remind me at 10pm at night", datetime(2026, 11, 10, 22, 0)),
    ("remind me at 10:30 at night", datetime(2026, 11, 10, 22, 30)),
    ("remind me at 12 at night", datetime(2026, 11, 11, 0, 0)),
    ("remind me at 1 at night", datetime(2026, 11, 11, 1, 0)),
    ("remind me at 10 tonight", datetime(2026, 11, 10, 22, 0)),
    ("remind me at 10pm tonight", datetime(2026, 11, 10, 22, 0)),
    ("remind me 10pm tonight", datetime(2026, 11, 10, 22, 0)),
    ("remind me at 9 tonight to call", datetime(2026, 11, 10, 21, 0)),
    ("remind me at 12 tonight", datetime(2026, 11, 11, 0, 0)),
    # Unchanged neighbours.
    ("remind me at 9 in the evening", datetime(2026, 11, 10, 21, 0)),
    ("remind me at 7 in the morning", datetime(2026, 11, 11, 7, 0)),
    ("remind me at 3 in the afternoon", datetime(2026, 11, 10, 15, 0)),
    ("remind me at night", datetime(2026, 11, 10, 20, 0)),
    ("remind me at night to lock the door", datetime(2026, 11, 10, 20, 0)),
    ("remind me later at night", datetime(2026, 11, 10, 20, 0)),
    ("remind me tonight at 10", datetime(2026, 11, 10, 22, 0)),
    ("remind me at 10pm today", datetime(2026, 11, 10, 22, 0)),
    ("remind me at 7pm tomorrow", datetime(2026, 11, 11, 19, 0)),
    ("remind me to buy 3 tonight", datetime(2026, 11, 10, 20, 0)),
    ("remind me at 8 at the night market", datetime(2026, 11, 10, 20, 0)),
    ("remind me tonight at 9 about the 10 tonight show", datetime(2026, 11, 10, 21, 0)),
    ("remind me to look at 3 at night", None),
    # A tonight in the title does not beat the day and clock the user said.
    ("remind me tomorrow at 9am to review the show at 10 tonight",
     datetime(2026, 11, 11, 9, 0)),
    ("remind me friday at 5pm about the game at 7 tonight", datetime(2026, 11, 13, 17, 0)),
    ("remind me at 9am tomorrow that the meeting at 6 tonight moved",
     datetime(2026, 11, 11, 9, 0)),
    ("remind me today at 5pm about the show at 10 tonight", datetime(2026, 11, 10, 17, 0)),
    ("remind me about the show at 10 tonight, 9am tomorrow", datetime(2026, 11, 11, 9, 0)),
    ("remind me tonight at 9 about the show at 10 tonight", datetime(2026, 11, 10, 21, 0)),
    ("remind me at 9 tonight about the show at 10 tonight", datetime(2026, 11, 10, 21, 0)),
])
def test_a_clock_said_before_night_is_that_clock(text, expected):
    assert resolve_alert_datetime(text, now=NOW) == expected


@pytest.mark.parametrize("text, clock", [
    ("remind me at 10 at night to lock the door", "T22:00"),
    ("remind me at 10 tonight to lock the door", "T22:00"),
    ("remind me tomorrow at 9am to review the show at 10 tonight", "T09:00"),
    ("remind me friday at 5pm about the game at 7 tonight", "T17:00"),
])
def test_the_route_binds_the_clock_said_before_night(text, clock):
    import asyncio
    from service.router.router import route
    decision = asyncio.run(route(text, test_mode=True))
    assert decision.force_first_tool == "add_reminder"
    assert decision.tool_argument_bindings["add_reminder"]["when_iso"].endswith(clock)


@pytest.mark.parametrize("text, expected", [
    ("remind me on September 15 at 3pm to renew the permit", datetime(2027, 9, 15, 15, 0)),
    ("yes remind me on September 15 at 3pm", datetime(2027, 9, 15, 15, 0)),
    ("remind me nov 28 at 7pm to call", datetime(2026, 11, 28, 19, 0)),
    ("remind me on dec 3 at 5", datetime(2026, 12, 3, 17, 0)),
    ("remind me at 3pm on September 15", datetime(2027, 9, 15, 15, 0)),
])
def test_a_named_date_is_kept_on_the_rules_path(text, expected):
    assert resolve_alert_datetime(text, now=NOW) == expected
    assert resolve_named_time(text, now=NOW) == (expected, "")


@pytest.mark.parametrize("text, expected, now", [
    # Midnight on a date still ahead is the start of that date, as "friday at
    # midnight" is; it was read as the midnight that ends it, a day late.
    ("remind me dec 4 at midnight to pay rent", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me to pay rent on december 4 at midnight", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me to pay rent dec 4th at midnight", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me to pay rent at midnight on dec 4", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me to pay rent midnight dec 4", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me to pay rent dec 4 at 12am", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me to pay rent dec 4 at 12:00 am", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me at 12am on dec 4 to pay rent", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me to pay rent 2026-12-04 at midnight", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me on friday dec 4 at midnight to pay rent", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me jan 1 at midnight to call mom", datetime(2027, 1, 1, 0, 0), NOW),
    ("remind me dec 4 at midnight to pay rent", datetime(2026, 12, 4, 0, 0),
     datetime(2026, 12, 3, 23, 30)),
    # Unchanged neighbours: other clocks on the date, and a night said anywhere
    # keeps the midnight that ends it.
    ("remind me to pay rent dec 4 at 12:30 am", datetime(2026, 12, 4, 0, 30), NOW),
    ("remind me to pay rent dec 4 at 1am", datetime(2026, 12, 4, 1, 0), NOW),
    ("remind me to pay rent dec 4 at noon", datetime(2026, 12, 4, 12, 0), NOW),
    ("remind me to pay rent dec 4 at 12", datetime(2026, 12, 4, 12, 0), NOW),
    ("remind me to pay rent dec 4 at 0:00", datetime(2026, 12, 4, 0, 0), NOW),
    ("remind me to pay rent dec 4 at 11:59pm", datetime(2026, 12, 4, 23, 59), NOW),
    ("remind me to pay rent dec 4 at 12 at night", datetime(2026, 12, 5, 0, 0), NOW),
    ("pay rent friday night dec 4 at midnight", datetime(2026, 12, 5, 0, 0), NOW),
    ("remind me to pay rent friday night dec 4 at midnight", datetime(2026, 12, 5, 0, 0), NOW),
    ("remind me about the friday night get-together dec 4 at midnight",
     datetime(2026, 12, 5, 0, 0), NOW),
    ("remind me on new year's eve dec 31 at midnight to call mom", datetime(2027, 1, 1, 0, 0), NOW),
    ("remind me the night of dec 4 at midnight to pay rent", datetime(2026, 12, 5, 0, 0), NOW),
    ("remind me dec 4 evening at midnight to pay rent", datetime(2026, 12, 5, 0, 0), NOW),
    ("remind me tonight dec 4 at midnight to pay rent", datetime(2026, 12, 5, 0, 0),
     datetime(2026, 12, 4, 10, 0)),
    # Said on the date itself, its start has passed: the coming midnight.
    ("remind me dec 4 at midnight to pay rent", datetime(2026, 12, 5, 0, 0),
     datetime(2026, 12, 4, 10, 0)),
    ("remind me dec 4 2025 at midnight to pay rent", datetime(2025, 12, 5, 0, 0), NOW),
    # No named date: unchanged.
    ("remind me friday at midnight to pay rent", datetime(2026, 11, 13, 0, 0), NOW),
    ("remind me friday night at midnight to pay rent", datetime(2026, 11, 14, 0, 0), NOW),
    ("remind me at midnight to pay rent", datetime(2026, 11, 11, 0, 0), NOW),
])
def test_midnight_on_a_named_date_is_the_start_of_that_date(text, expected, now):
    assert resolve_named_time(text, now=now) == (expected, "")


@pytest.mark.parametrize("text, expected", [
    # Noon and midnight attached to a named date keep that date on the rules
    # path too; they became the next noon or midnight from now.
    ("remind me on dec 4 at noon to pay rent", datetime(2026, 12, 4, 12, 0)),
    ("remind me dec 4 at midnight to pay rent", datetime(2026, 12, 4, 0, 0)),
    ("remind me at midnight on dec 4 to pay rent", datetime(2026, 12, 4, 0, 0)),
    ("remind me at noon on 2026-12-04", datetime(2026, 12, 4, 12, 0)),
    ("remind me to pay rent dec 4 at 12am", datetime(2026, 12, 4, 0, 0)),
    ("remind me the night of dec 4 at midnight to pay rent", datetime(2026, 12, 5, 0, 0)),
    # Unchanged: a date in the title, and a clock not attached to the date.
    ("remind me at noon about the oct 30 form", datetime(2026, 11, 10, 12, 0)),
    ("remind me friday at noon about the oct 30 form", datetime(2026, 11, 13, 12, 0)),
])
def test_noon_and_midnight_on_a_named_date_keep_it_on_the_rules_path(text, expected):
    assert resolve_alert_datetime(text, now=NOW) == expected


def test_typed_reminder_files_midnight_on_a_named_date_on_that_date():
    from service import model_only as mo
    assert mo.typed_reminder("remind me dec 4 at midnight to pay rent", now=NOW) == {
        "title": "pay rent", "when_iso": "2026-12-04T00:00", "kind": "reminder"}
    assert mo.typed_reminder("remind me to pay rent friday night dec 4 at midnight", now=NOW)[
        "when_iso"] == "2026-12-05T00:00"


@pytest.mark.parametrize("text, expected", [
    # A part of day after a named date's clock picks the half of the day.
    ("remind me on december 15 at 10 at night to lock the door", datetime(2026, 12, 15, 22, 0)),
    ("remind me on december 15 at 8 in the evening to call the plumber", datetime(2026, 12, 15, 20, 0)),
    ("dec 15 at 10 in the evening", datetime(2026, 12, 15, 22, 0)),
    ("dec 15 at 10:30 at night", datetime(2026, 12, 15, 22, 30)),
    ("dec 15, at 11 at night", datetime(2026, 12, 15, 23, 0)),
    ("dec 15 at 7 in the morning", datetime(2026, 12, 15, 7, 0)),
    ("remind me nov 15 at 5 in the morning", datetime(2026, 11, 15, 5, 0)),
    ("dec 15 at 3 in the afternoon", datetime(2026, 12, 15, 15, 0)),
    ("remind me on 2026-12-15 at 10 at night", datetime(2026, 12, 15, 22, 0)),
    # A night's 12 and small hours come after the midnight that ends that day.
    ("dec 15 at 12 at night", datetime(2026, 12, 16, 0, 0)),
    ("dec 15 at 1 at night", datetime(2026, 12, 16, 1, 0)),
    # Unchanged neighbours.
    ("dec 15 at 5 at night", datetime(2026, 12, 15, 17, 0)),
    ("dec 15 at 9 in the morning", datetime(2026, 12, 15, 9, 0)),
    ("dec 15 at 22 at night", datetime(2026, 12, 15, 22, 0)),
    ("dec 15 at 10pm at night", datetime(2026, 12, 15, 22, 0)),
    ("dec 15 at 10", datetime(2026, 12, 15, 10, 0)),
    ("dec 15 at 7", datetime(2026, 12, 15, 19, 0)),
    ("dec 15 at 12", datetime(2026, 12, 15, 12, 0)),
    ("dec 15 at 17:30", datetime(2026, 12, 15, 17, 30)),
    ("dec 15 at 10pm", datetime(2026, 12, 15, 22, 0)),
    ("dec 15 at 8 this evening", datetime(2026, 12, 15, 8, 0)),
    ("dec 15 at 8 for the night shift", datetime(2026, 12, 15, 8, 0)),
    ("remind me on dec 15 at 9 to plan the night out", datetime(2026, 12, 15, 9, 0)),
    ("remind me on dec 3 at 5", datetime(2026, 12, 3, 17, 0)),
])
def test_a_part_of_day_after_a_named_dates_clock_is_kept(text, expected):
    assert resolve_alert_datetime(text, now=NOW) == expected
    assert resolve_named_time(text, now=NOW) == (expected, "")


def test_the_route_binds_a_named_dates_clock_at_night():
    import asyncio
    from service.router.router import route
    decision = asyncio.run(route("remind me on december 15 at 10 at night to lock the door",
                                 test_mode=True))
    assert decision.force_first_tool == "add_reminder"
    assert decision.tool_argument_bindings["add_reminder"]["when_iso"].endswith("-12-15T22:00")


@pytest.mark.parametrize("text, expected", [
    # A date inside the title is not the alert day: the said day wins.
    ("yes remind me friday at 3pm about the oct 30 form", datetime(2026, 11, 13, 15, 0)),
    ("yes remind me tomorrow at 9am about the nov 15 deadline", datetime(2026, 11, 11, 9, 0)),
    ("remind me tonight at 9 about the dec 3 filing", datetime(2026, 11, 10, 21, 0)),
    # A date with no clock attached to it is title text too.
    ("remind me at 3pm about the oct 30 form", datetime(2026, 11, 10, 15, 0)),
])
def test_a_date_in_the_title_is_not_the_alert_day(text, expected):
    assert resolve_alert_datetime(text, now=NOW) == expected


@pytest.mark.parametrize("text, expected", [
    # A clock said before "on <day>" is that day's time.
    ("remind me at 10pm on friday", datetime(2026, 11, 13, 22, 0)),
    ("remind me at 10pm on friday to call Mom", datetime(2026, 11, 13, 22, 0)),
    ("remind me to call Mom at 10pm on friday", datetime(2026, 11, 13, 22, 0)),
    ("remind me at 6 pm on wednesday to call Mom", datetime(2026, 11, 11, 18, 0)),
    ("remind me 6pm on friday to call Mom", datetime(2026, 11, 13, 18, 0)),
    ("remind me at 7am on monday to call Mom", datetime(2026, 11, 16, 7, 0)),
    ("remind me at 5pm on next friday to call Mom", datetime(2026, 11, 13, 17, 0)),
    ("remind me at noon on friday", datetime(2026, 11, 13, 12, 0)),
    ("remind me at noon on monday to pay rent", datetime(2026, 11, 16, 12, 0)),
    # An am/pm clock right after the day needs no "at".
    ("set a reminder for tomorrow 7pm", datetime(2026, 11, 11, 19, 0)),
    ("remind me tomorrow 7:30pm to call Mom", datetime(2026, 11, 11, 19, 30)),
    ("remind me tomorrow 7 am to call Mom", datetime(2026, 11, 11, 7, 0)),
    ("remind me friday 5 pm to call Mom", datetime(2026, 11, 13, 17, 0)),
    ("remind me to water plants friday 8am", datetime(2026, 11, 13, 8, 0)),
    ("remind me wednesday 2pm", datetime(2026, 11, 11, 14, 0)),
    ("remind me today 6pm to call Mom", datetime(2026, 11, 10, 18, 0)),
    ("remind me tonight 9pm to lock the door", datetime(2026, 11, 10, 21, 0)),
    ("remind me friday evening 7pm to call Mom", datetime(2026, 11, 13, 19, 0)),
    # Unchanged neighbours.
    ("remind me friday at 5pm to call Mom", datetime(2026, 11, 13, 17, 0)),
    ("remind me at 5pm friday to call Mom", datetime(2026, 11, 13, 17, 0)),
    ("remind me tomorrow at 7pm", datetime(2026, 11, 11, 19, 0)),
    ("remind me at 9pm tonight", datetime(2026, 11, 10, 21, 0)),
    ("remind me tomorrow 7 apples", datetime(2026, 11, 11, 9, 0)),
    ("remind me on friday to call Mom about the 10pm on friday party",
     datetime(2026, 11, 13, 9, 0)),
    ("remind me tomorrow about the 7pm on friday show", datetime(2026, 11, 11, 9, 0)),
])
def test_a_clock_said_before_on_a_day_or_without_at_is_that_clock(text, expected):
    assert resolve_alert_datetime(text, now=NOW) == expected


@pytest.mark.parametrize("text", [
    "remind me at 5pm on friday the 13th",
    "remind me at 5pm on friday, the 13th",
    "remind me at 5pm on friday nov 13",
    "remind me at noon on friday nov 13",
])
def test_a_clock_on_a_day_with_a_date_keeps_that_date(text):
    # Said on Friday 6 November: "on friday" is not read as today's Friday
    # when the user also gave the 13th.
    assert resolve_alert_datetime(text, now=datetime(2026, 11, 6, 10, 0)).date() == (
        datetime(2026, 11, 13).date())
