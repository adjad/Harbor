"""Weekdays, weekends and dates without a year, as people say them.

Found by a 1,040-question Ask run (2026-10-29): get_upcoming, find_free_time and
daily_brief rejected "Friday", "this weekend", "next Monday", "nov 3" and
"tonight". The model then gave up, asked the user, or answered "Sunday is clear"
from a call that only covered Saturday. Harbor resolves the words; a schedule
reads them forward ("what's on Friday" is the coming one), history backward
("emails from Friday" is the last one), and today counts as either.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from service.tools.timeranges import BadPeriod, BadWhen, resolve_period, resolve_span, resolve_when

THU = datetime(2026, 10, 29, 1, 30)   # the run's own date: Thursday
SAT = datetime(2026, 10, 31, 10, 0)


def day(period, *, now=THU, forward=False):
    s, e, label = resolve_span(period, now=now, forward=forward)
    return (f"{datetime.fromtimestamp(s):%a %m-%d}", f"{datetime.fromtimestamp(e):%a %m-%d}", label)


@pytest.mark.parametrize("period", ["friday", "Friday", "on Friday", "fri", "this friday", "Friday?"])
def test_a_schedule_reads_a_weekday_forward(period):
    assert day(period, forward=True) == ("Fri 10-30", "Sat 10-31", "Friday, October 30")


@pytest.mark.parametrize("period", ["friday", "on friday", "last friday"])
def test_history_reads_a_weekday_backward(period):
    assert day(period)[:2] == ("Fri 10-23", "Sat 10-24")


def test_today_is_either_way_and_last_or_next_skip_it():
    assert day("thursday", forward=True)[0] == day("thursday")[0] == "Thu 10-29"
    assert day("next thursday", forward=True)[0] == "Thu 11-05"
    assert day("last thursday")[0] == "Thu 10-22"
    assert day("next monday", forward=True)[0] == "Mon 11-02"


def test_weekends_run_saturday_to_monday():
    assert day("this weekend", forward=True)[:2] == ("Sat 10-31", "Mon 11-02")
    assert day("the weekend", forward=True)[:2] == ("Sat 10-31", "Mon 11-02")
    assert day("last weekend")[:2] == ("Sat 10-24", "Mon 10-26")
    assert day("over the weekend")[:2] == ("Sat 10-24", "Mon 10-26")
    # On a Saturday, "this weekend" is the one under way, both ways.
    assert day("this weekend", now=SAT, forward=True)[:2] == ("Sat 10-31", "Mon 11-02")
    assert day("weekend", now=SAT)[:2] == ("Sat 10-31", "Mon 11-02")
    assert day("next weekend", now=SAT, forward=True)[:2] == ("Sat 11-07", "Mon 11-09")


def test_parts_of_today_are_today():
    for p in ("tonight", "this evening", "this afternoon", "later today", "rest of the day"):
        assert day(p, forward=True) == ("Thu 10-29", "Fri 10-30", "today")


def test_dates_without_a_year():
    assert day("nov 3", forward=True)[:2] == ("Tue 11-03", "Wed 11-04")
    assert day("November 1st", forward=True)[0] == "Sun 11-01"
    assert day("3rd of november", forward=True)[0] == "Tue 11-03"
    assert day("the 3rd", forward=True)[0] == "Tue 11-03"     # said on the 29th: next month
    assert day("the 3rd")[0] == "Sat 10-03"                   # history: this month's
    assert day("oct 20")[0] == "Tue 10-20"
    # History a few days ahead stays this year; far ahead is last year's, and says so.
    assert day("nov 3")[0] == "Tue 11-03"
    assert day("december 25")[2] == "Thursday, December 25, 2025"
    assert day("oct 20", forward=True)[2] == "Wednesday, October 20, 2027"


# --- a bare day later than today, asked of history ---------------------------------------------
# "what did Sam text me on the 28th?" asked on Dec 4 means Nov 28, not a future
# date that can hold no history. Only a bare day that is the whole period moves.
# A day no later than today, a day named with its month, a schedule's day and
# each end of a range keep the reading they always had.
DEC4 = datetime(2026, 12, 4, 9)        # a Friday
DEC15 = datetime(2026, 12, 15, 9)
ZONE9 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone(timedelta(hours=9)))


def dates(period, now, *, call="span", forward=False, extended=True):
    resolve = resolve_span if call == "span" else resolve_period
    s, e, label = resolve(period, now=now, forward=forward, extended=extended)
    zone = now.tzinfo
    return (f"{datetime.fromtimestamp(s, zone):%Y-%m-%d}", f"{datetime.fromtimestamp(e, zone):%Y-%m-%d}", label)


@pytest.mark.parametrize("period,now,call,expected", [
    ("the 28th", DEC4, "span", ("2026-11-28", "2026-11-29", "Saturday, November 28")),
    ("on the 20th", DEC4, "span", ("2026-11-20", "2026-11-21", "Friday, November 20")),
    ("the 5th", DEC4, "span", ("2026-11-05", "2026-11-06", "Thursday, November 5")),
    ("28th", DEC4, "span", ("2026-11-28", "2026-11-29", "Saturday, November 28")),
    ("the 28th?", DEC4, "span", ("2026-11-28", "2026-11-29", "Saturday, November 28")),
    ("from the 28th", DEC4, "span", ("2026-11-28", "2026-11-29", "Saturday, November 28")),
    ("the 28th", datetime(2027, 1, 4, 9), "span",
     ("2026-12-28", "2026-12-29", "Monday, December 28, 2026")),
    ("the 31st", DEC4, "span", ("2026-10-31", "2026-11-01", "Saturday, October 31")),
    ("the 30th", datetime(2027, 3, 4, 9), "span", ("2027-01-30", "2027-01-31", "Saturday, January 30")),
    ("the 29th", datetime(2028, 3, 4, 9), "span", ("2028-02-29", "2028-03-01", "Tuesday, February 29")),
    ("the 16th", DEC15, "span", ("2026-11-16", "2026-11-17", "Monday, November 16")),
    ("the 2nd", datetime(2027, 1, 1, 9), "span",
     ("2026-12-02", "2026-12-03", "Wednesday, December 2, 2026")),
    # A notes or browser-history `day` goes straight to resolve_period.
    ("the 28th", DEC4, "period", ("2026-11-28", "2026-11-29", "Saturday, November 28")),
    ("on the 20th", DEC4, "period", ("2026-11-20", "2026-11-21", "Friday, November 20")),
    ("the 20th", ZONE9, "span", ("2026-10-20", "2026-10-21", "Tuesday, October 20")),
    ("The 5th", datetime(2026, 12, 4, 23, 59), "span",
     ("2026-11-05", "2026-11-06", "Thursday, November 5")),
    ("the 5th", datetime(2026, 12, 4, 0), "span", ("2026-11-05", "2026-11-06", "Thursday, November 5")),
    ("the 28", DEC4, "span", ("2026-11-28", "2026-11-29", "Saturday, November 28")),
    ("during the 28th", DEC4, "span", ("2026-11-28", "2026-11-29", "Saturday, November 28")),
    ("the 31st", datetime(2026, 12, 30, 9), "span", ("2026-10-31", "2026-11-01", "Saturday, October 31")),
    ("the 30th", THU, "span", ("2026-09-30", "2026-10-01", "Wednesday, September 30")),
])
def test_history_reads_a_later_bare_day_as_an_earlier_months(period, now, call, expected):
    assert dates(period, now, call=call) == expected


@pytest.mark.parametrize("period,now,forward,call,extended,expected", [
    # Ranges: each end keeps its old reading, wherever that lands.
    ("the 1st to the 5th", DEC4, False, "span", True,
     ("2026-12-01", "2026-12-06", "Tuesday, December 1 through Saturday, December 5")),
    ("the 1st through the 31st", DEC15, False, "span", True,
     ("2026-12-01", "2027-01-01", "Tuesday, December 1 through Thursday, December 31")),
    ("the 4th and the 3rd", DEC4, False, "span", True,
     ("2026-12-03", "2026-12-05", "Thursday, December 3 through Friday, December 4")),
    ("nov 20 to nov 10", DEC4, False, "span", True,
     ("2026-11-10", "2026-11-21", "Tuesday, November 10 through Friday, November 20")),
    ("this month and last month", DEC4, False, "span", True,
     ("2026-11-01", "2027-01-01", "November 2026 through December 2026")),
    ("today and yesterday", DEC4, False, "span", True,
     ("2026-12-03", "2026-12-05", "yesterday through today")),
    ("the 25th to the 3rd", DEC4, False, "span", True,
     ("2026-12-03", "2026-12-26", "Thursday, December 3 through Friday, December 25")),
    ("the 28th to the 30th", DEC4, False, "span", True,
     ("2026-12-28", "2026-12-31", "Monday, December 28 through Wednesday, December 30")),
    ("the 28th and the 29th", DEC4, False, "span", True,
     ("2026-12-28", "2026-12-30", "Monday, December 28 through Tuesday, December 29")),
    ("the 1st and the 2nd", DEC4, False, "span", True,
     ("2026-12-01", "2026-12-03", "Tuesday, December 1 through Wednesday, December 2")),
    ("the 3rd to today", DEC4, False, "span", True,
     ("2026-12-03", "2026-12-05", "Thursday, December 3 through today")),
    ("the 5th to the 28th", DEC4, False, "span", True,
     ("2026-12-05", "2026-12-29", "Saturday, December 5 through Monday, December 28")),
    ("the 28th through the 3rd", DEC4, False, "span", True,
     ("2026-12-03", "2026-12-29", "Thursday, December 3 through Monday, December 28")),
    ("yesterday and the 28th", DEC4, False, "span", True,
     ("2026-12-03", "2026-12-29", "yesterday through Monday, December 28")),
    ("the 3rd .. the 5th", DEC4, False, "span", True,
     ("2026-12-03", "2026-12-06", "Thursday, December 3 through Saturday, December 5")),
    ("the 5th and the 28th", DEC4, False, "span", True,
     ("2026-12-05", "2026-12-29", "Saturday, December 5 through Monday, December 28")),
    ("the 25th -- the 3rd", DEC4, False, "span", True,
     ("2026-12-03", "2026-12-26", "Thursday, December 3 through Friday, December 25")),
    ("nov 28 to the 3rd", DEC4, False, "span", True,
     ("2026-11-28", "2026-12-04", "Saturday, November 28 through Thursday, December 3")),
    ("the 28th to dec 31", DEC4, False, "span", True,
     ("2026-12-28", "2027-01-01", "Monday, December 28 through Thursday, December 31")),
    ("the 28th to the 30th", DEC4, True, "span", True,
     ("2026-12-28", "2026-12-31", "Monday, December 28 through Wednesday, December 30")),
    ("the 1st to the 5th", DEC4, True, "span", True,
     ("2026-12-05", "2027-01-02", "Saturday, December 5 through Friday, January 1, 2027")),
    ("the 2nd until the 4th", DEC4, False, "span", True,
     ("2026-12-02", "2026-12-05", "Wednesday, December 2 through Friday, December 4")),
    ("the 20th to the 10th", DEC15, False, "span", True,
     ("2026-12-10", "2026-12-21", "Thursday, December 10 through Sunday, December 20")),
    ("the 10th to the 20th", DEC15, False, "span", True,
     ("2026-12-10", "2026-12-21", "Thursday, December 10 through Sunday, December 20")),
    # A day no later than today stays this month's.
    ("the 3rd", DEC4, False, "span", True, ("2026-12-03", "2026-12-04", "Thursday, December 3")),
    ("the 4th", DEC4, False, "span", True, ("2026-12-04", "2026-12-05", "Friday, December 4")),
    ("the 1st", DEC4, False, "span", True, ("2026-12-01", "2026-12-02", "Tuesday, December 1")),
    ("on the 3rd", DEC4, False, "span", True, ("2026-12-03", "2026-12-04", "Thursday, December 3")),
    ("the 3rd", DEC4, False, "period", True, ("2026-12-03", "2026-12-04", "Thursday, December 3")),
    ("the 15th", DEC15, False, "span", True, ("2026-12-15", "2026-12-16", "Tuesday, December 15")),
    ("the 31st", datetime(2026, 12, 31, 9), False, "span", True,
     ("2026-12-31", "2027-01-01", "Thursday, December 31")),
    ("the 1st", datetime(2027, 1, 1, 9), False, "span", True,
     ("2027-01-01", "2027-01-02", "Friday, January 1")),
    ("the 19th", datetime(2026, 12, 20, 9), False, "span", True,
     ("2026-12-19", "2026-12-20", "Saturday, December 19")),
    ("the 4th", datetime(2026, 12, 4, 0), False, "span", True,
     ("2026-12-04", "2026-12-05", "Friday, December 4")),
    ("the 3rd", ZONE9, False, "span", True, ("2026-11-03", "2026-11-04", "Tuesday, November 3")),
    ("the 3rd", THU, False, "span", True, ("2026-10-03", "2026-10-04", "Saturday, October 3")),
    # A day this month lacks was already an earlier month's.
    ("the 31st", datetime(2027, 2, 20, 9), False, "span", True,
     ("2027-01-31", "2027-02-01", "Sunday, January 31")),
    ("the 31st", datetime(2026, 4, 2, 9), False, "span", True,
     ("2026-03-31", "2026-04-01", "Tuesday, March 31")),
    ("the 29th", datetime(2027, 2, 28, 9), False, "span", True,
     ("2027-01-29", "2027-01-30", "Friday, January 29")),
    # A day named with its month, or as a date, means that date.
    ("dec 28", DEC4, False, "span", True, ("2026-12-28", "2026-12-29", "Monday, December 28")),
    ("december 5th", DEC4, False, "span", True, ("2026-12-05", "2026-12-06", "Saturday, December 5")),
    ("28th of december", DEC4, False, "span", True, ("2026-12-28", "2026-12-29", "Monday, December 28")),
    ("nov 28", DEC4, False, "span", True, ("2026-11-28", "2026-11-29", "Saturday, November 28")),
    ("dec 5", DEC4, False, "span", True, ("2026-12-05", "2026-12-06", "Saturday, December 5")),
    ("2026-12-28", DEC4, False, "span", True, ("2026-12-28", "2026-12-29", "Monday, December 28")),
    # A schedule reads a bare day forward, as before.
    ("the 28th", DEC4, True, "span", True, ("2026-12-28", "2026-12-29", "Monday, December 28")),
    ("the 5th", DEC4, True, "span", True, ("2026-12-05", "2026-12-06", "Saturday, December 5")),
    ("the 3rd", DEC4, True, "span", True, ("2027-01-03", "2027-01-04", "Sunday, January 3, 2027")),
    ("the 4th", DEC4, True, "span", True, ("2026-12-04", "2026-12-05", "Friday, December 4")),
    ("the 28th", DEC4, True, "period", True, ("2026-12-28", "2026-12-29", "Monday, December 28")),
    ("the 29th", datetime(2027, 2, 20, 9), True, "span", True,
     ("2027-03-29", "2027-03-30", "Monday, March 29")),
    ("the 31st", datetime(2027, 2, 20, 9), True, "span", True,
     ("2027-03-31", "2027-04-01", "Wednesday, March 31")),
    ("the 3rd", ZONE9, True, "span", True, ("2026-12-03", "2026-12-04", "Thursday, December 3")),
    # Other words, and phrases that are not a period.
    ("friday", DEC4, False, "span", True, ("2026-12-04", "2026-12-05", "Friday, December 4")),
    ("last friday", DEC4, False, "span", True, ("2026-11-27", "2026-11-28", "Friday, November 27")),
    ("last month", DEC4, False, "span", True, ("2026-11-01", "2026-12-01", "November 2026")),
    ("this month", DEC4, False, "span", True, ("2026-12-01", "2027-01-01", "December 2026")),
    ("last 7 days", DEC4, False, "span", True, ("2026-11-28", "2026-12-05", "the last 7 days")),
    ("the 28th", DEC4, False, "span", False, BadPeriod),
    ("the 5th", DEC4, False, "span", False, BadPeriod),
    ("the 32nd", DEC4, False, "span", True, BadPeriod),
    ("the 0th", DEC4, False, "span", True, BadPeriod),
    ("28", DEC4, False, "span", True, BadPeriod),
    ("the 31st of november", DEC4, False, "span", True, BadPeriod),
])
def test_every_other_reading_of_a_day_is_unchanged(period, now, forward, call, extended, expected):
    if expected is BadPeriod:
        with pytest.raises(BadPeriod):
            dates(period, now, call=call, forward=forward, extended=extended)
    else:
        assert dates(period, now, call=call, forward=forward, extended=extended) == expected


# Priorities refuse a window that has ended, so for them "the 5th" said on the 4th
# is tomorrow, not last month's. With bare_day_this_month every period resolves
# exactly as it did before history stepped back.
FEB20 = datetime(2027, 2, 20, 9)


@pytest.mark.parametrize("period,start_date", [
    ("the 20th", "2026-10-20"), ("on the 31st", "2026-10-31"), ("the 13th", "2026-10-13"),
    ("the 12th", "2026-10-12"), ("tomorrow", "2026-10-13"),
    ("the 5th", None), ("yesterday", None), ("last week", None), ("friday", None)])
def test_priorities_keep_a_bare_later_day_and_still_refuse_an_ended_window(monkeypatch, period, start_date):
    # Asked on the 12th, "the 20th" is next week. History reads it as last month's,
    # a window that has ended, which priorities would refuse.
    import asyncio
    import json

    from service.tools import task_evidence as T

    def no_source(*args, **kwargs):
        raise AssertionError("every source is off")

    monkeypatch.setattr(T.time, "time", lambda: datetime(2026, 10, 12, 8).timestamp())
    monkeypatch.setattr(T, "_native_source", no_source)
    off = {f"include_{source}": False for source in T._SOURCES}
    result = asyncio.run(T.collect_task_evidence(period=period, **off))
    if start_date is None:
        assert result.startswith("(error: priorities need an ongoing/upcoming window")
    else:
        assert json.loads(result)["task_window"]["start_date"] == start_date


@pytest.mark.parametrize("period,now,forward,expected", [
    ("the 5th", DEC4, False, ("2026-12-05", "2026-12-06", "Saturday, December 5")),
    ("the 28th", DEC4, False, ("2026-12-28", "2026-12-29", "Monday, December 28")),
    ("on the 20th", DEC4, False, ("2026-12-20", "2026-12-21", "Sunday, December 20")),
    ("the 30th", DEC4, False, ("2026-12-30", "2026-12-31", "Wednesday, December 30")),
    ("the 31st", DEC4, False, ("2026-12-31", "2027-01-01", "Thursday, December 31")),
    ("28th", DEC4, False, ("2026-12-28", "2026-12-29", "Monday, December 28")),
    ("The 5th?", DEC4, False, ("2026-12-05", "2026-12-06", "Saturday, December 5")),
    ("the 28th", FEB20, False, ("2027-02-28", "2027-03-01", "Sunday, February 28")),
    ("the 20th", ZONE9, False, ("2026-11-20", "2026-11-21", "Friday, November 20")),
    # Unchanged: a day no later than today, a day this month lacks, a schedule's day.
    ("the 4th", DEC4, False, ("2026-12-04", "2026-12-05", "Friday, December 4")),
    ("the 3rd", DEC4, False, ("2026-12-03", "2026-12-04", "Thursday, December 3")),
    ("the 1st", DEC4, False, ("2026-12-01", "2026-12-02", "Tuesday, December 1")),
    ("the 31st", FEB20, False, ("2027-01-31", "2027-02-01", "Sunday, January 31")),
    ("the 29th", FEB20, False, ("2027-01-29", "2027-01-30", "Friday, January 29")),
    ("the 3rd", DEC4, True, ("2027-01-03", "2027-01-04", "Sunday, January 3, 2027")),
    ("the 5th", DEC4, True, ("2026-12-05", "2026-12-06", "Saturday, December 5")),
    # Unchanged: ranges and every other word.
    ("the 1st to the 5th", DEC4, False,
     ("2026-12-01", "2026-12-06", "Tuesday, December 1 through Saturday, December 5")),
    ("the 28th to the 30th", DEC4, False,
     ("2026-12-28", "2026-12-31", "Monday, December 28 through Wednesday, December 30")),
    ("friday", DEC4, False, ("2026-12-04", "2026-12-05", "Friday, December 4")),
    ("monday", DEC4, False, ("2026-11-30", "2026-12-01", "Monday, November 30")),
    ("yesterday", DEC4, False, ("2026-12-03", "2026-12-04", "yesterday")),
    ("last week", DEC4, False, ("2026-11-23", "2026-11-30", "last week")),
    ("dec 28", DEC4, False, ("2026-12-28", "2026-12-29", "Monday, December 28")),
    ("nov 28", DEC4, False, ("2026-11-28", "2026-11-29", "Saturday, November 28")),
    ("jan 5", DEC4, False, ("2026-01-05", "2026-01-06", "Monday, January 5")),
    ("the weekend", DEC4, False, ("2026-11-28", "2026-11-30", "the weekend of November 28")),
    ("today", DEC4, False, ("2026-12-04", "2026-12-05", "today")),
    ("tomorrow", DEC4, False, ("2026-12-05", "2026-12-06", "tomorrow")),
    ("this week", DEC4, False, ("2026-11-30", "2026-12-07", "this week")),
    ("this month", DEC4, False, ("2026-12-01", "2027-01-01", "December 2026")),
    ("last month", DEC4, False, ("2026-11-01", "2026-12-01", "November 2026")),
    ("the 32nd", DEC4, False, BadPeriod),
])
def test_a_window_that_must_not_have_ended_keeps_this_months_bare_day(period, now, forward, expected):
    def got():
        s, e, label = resolve_span(period, now=now, forward=forward, bare_day_this_month=True)
        zone = now.tzinfo
        return (f"{datetime.fromtimestamp(s, zone):%Y-%m-%d}", f"{datetime.fromtimestamp(e, zone):%Y-%m-%d}", label)
    if expected is BadPeriod:
        with pytest.raises(BadPeriod):
            got()
    else:
        assert got() == expected


# "next friday" is one day wherever it is said: the schedule a period reads, a
# reminder, a typed send and a scheduled send all take it as the coming Friday,
# and said on a Friday, the next week's. A scheduled send used to skip a week.
@pytest.mark.parametrize("now,expected", [
    (datetime(2026, 12, 7, 10, 0), "2026-12-11"),    # Monday
    (datetime(2026, 12, 9, 21, 43), "2026-12-11"),   # Wednesday night
    (datetime(2026, 12, 10, 8, 0), "2026-12-11"),    # Thursday
    (datetime(2026, 12, 11, 8, 0), "2026-12-18"),    # Friday, before the hour
    (datetime(2026, 12, 11, 10, 0), "2026-12-18"),   # Friday, after the hour
    (datetime(2026, 12, 13, 23, 30), "2026-12-18"),  # Sunday night
])
def test_next_friday_is_one_day_on_every_path(now, expected):
    from service.reminder_intent import resolve_alert_datetime
    from service.tasks.temporal import resolve_named_time
    from service.tools.timeranges import resolve_when

    start, _, _ = resolve_span("next friday", now=now, forward=True)
    assert f"{datetime.fromtimestamp(start):%Y-%m-%d}" == expected
    at_nine = f"{expected} 09:00"
    assert f"{resolve_when('next friday at 9am', now=now)[0]:%Y-%m-%d %H:%M}" == at_nine
    assert f"{resolve_alert_datetime('remind me next friday at 9am to call', now=now):%Y-%m-%d %H:%M}" == at_nine
    named, defaulted = resolve_named_time("text Sam next friday at 9am saying hi", now=now)
    assert (f"{named:%Y-%m-%d %H:%M}", defaulted) == (at_nine, "")


MON_EARLY = datetime(2026, 12, 7, 8, 0)     # a Monday, before 9
FRI_DAWN = datetime(2026, 12, 11, 7, 30)    # a Friday, before 9


@pytest.mark.parametrize("text,now,expected", [
    # Said on that weekday before the clock, "next" was dropped and the
    # reminder went off today.
    ("remind me next monday at 9am to call the bank", MON_EARLY, "2026-12-14T09:00"),
    ("remind me next friday at 5pm to pay rent", FRI_DAWN, "2026-12-18T17:00"),
    ("remind me to renew the passport next friday", FRI_DAWN, "2026-12-18T09:00"),
    ("remind me to pay rent next friday at 5pm", FRI_DAWN, "2026-12-18T17:00"),
    ("remind me next friday evening to call mom", FRI_DAWN, "2026-12-18T18:00"),
    ("remind me at 9am next friday to renew the passport", FRI_DAWN, "2026-12-18T09:00"),
    ("remind me 5pm next friday to pay rent", FRI_DAWN, "2026-12-18T17:00"),
    ("remind me at noon next friday to call mom", FRI_DAWN, "2026-12-18T12:00"),
    ("remind me to pay rent at 5pm next friday", FRI_DAWN, "2026-12-18T17:00"),
    ("set a reminder for next friday at 5pm to pay rent", FRI_DAWN, "2026-12-18T17:00"),
    # Unchanged: a bare weekday is today, "next" on another day is the coming
    # one, and a "next" that names no weekday.
    ("remind me friday at 5pm to pay rent", FRI_DAWN, "2026-12-11T17:00"),
    ("remind me this friday at 9am to renew the passport", FRI_DAWN, "2026-12-11T09:00"),
    ("remind me to renew the passport friday", FRI_DAWN, "2026-12-11T09:00"),
    ("remind me next friday at 9am to renew the passport", datetime(2026, 12, 10, 10, 0),
     "2026-12-11T09:00"),
    ("remind me next tuesday at 9 to call mom", MON_EARLY, "2026-12-08T09:00"),
    ("remind me to call the next door neighbor friday at 9am", FRI_DAWN, "2026-12-11T09:00"),
    ("remind me to book the next flight friday at 9am", FRI_DAWN, "2026-12-11T09:00"),
    ("remind me to pay rent next friday at 5pm", datetime(2026, 12, 11, 18, 30), "2026-12-18T17:00"),
])
def test_next_weekday_said_that_day_is_a_week_out_on_every_reminder_path(text, now, expected):
    from service import model_only as mo
    from service.reminder_intent import resolve_alert_datetime
    from service.tasks.temporal import resolve_named_time

    want = datetime.fromisoformat(expected)
    assert resolve_alert_datetime(text, now=now) == want
    assert resolve_named_time(text, now=now)[0] == want
    assert mo.typed_reminder(text, now=now)["when_iso"] == expected


MON = datetime(2026, 12, 7, 10, 0)
FRI_EARLY = datetime(2026, 12, 11, 8, 0)   # a Friday, before 9
FRI = datetime(2026, 12, 11, 10, 0)        # a Friday, after 9
SUN_LATE = datetime(2026, 12, 13, 23, 30)


@pytest.mark.parametrize("phrase,now,expected", [
    ("next friday", MON, datetime(2026, 12, 11, 9, 0)),
    ("next friday at 9am", MON, datetime(2026, 12, 11, 9, 0)),
    ("Next Friday at 9AM", MON, datetime(2026, 12, 11, 9, 0)),
    ("next  friday", MON, datetime(2026, 12, 11, 9, 0)),
    ("next friday at 9", MON, datetime(2026, 12, 11, 9, 0)),
    ("next friday morning", MON, datetime(2026, 12, 11, 9, 0)),
    ("next friday evening", MON, datetime(2026, 12, 11, 18, 0)),
    ("next friday at noon", MON, datetime(2026, 12, 11, 12, 0)),
    ("next friday at 12", MON, datetime(2026, 12, 11, 12, 0)),
    ("next friday night at 2", MON, datetime(2026, 12, 12, 2, 0)),
    ("next thursday", MON, datetime(2026, 12, 10, 9, 0)),
    ("next saturday at 10am", MON, datetime(2026, 12, 12, 10, 0)),
    ("next sunday", MON, datetime(2026, 12, 13, 9, 0)),
    ("next friday", datetime(2026, 12, 9, 21, 43), datetime(2026, 12, 11, 9, 0)),
    ("next friday", datetime(2026, 12, 10, 8, 0), datetime(2026, 12, 11, 9, 0)),
    ("next monday", SUN_LATE, datetime(2026, 12, 14, 9, 0)),
    ("next monday at 8am", SUN_LATE, datetime(2026, 12, 14, 8, 0)),
    # Said on that weekday it is a week out, before or after the hour, as before.
    ("next monday", MON, datetime(2026, 12, 14, 9, 0)),
    ("next monday at 8am", MON, datetime(2026, 12, 14, 8, 0)),
    ("next friday", FRI_EARLY, datetime(2026, 12, 18, 9, 0)),
    ("next friday at 9am", FRI_EARLY, datetime(2026, 12, 18, 9, 0)),
    ("next friday at 9am", FRI, datetime(2026, 12, 18, 9, 0)),
    ("next friday night at 2", FRI, datetime(2026, 12, 19, 2, 0)),
    # Unchanged: a weekday without "next", and the other day words.
    ("this friday", MON, datetime(2026, 12, 11, 9, 0)),
    ("friday", MON, datetime(2026, 12, 11, 9, 0)),
    ("friday at 9am", FRI_EARLY, datetime(2026, 12, 11, 9, 0)),
    ("friday at 9am", FRI, datetime(2026, 12, 18, 9, 0)),
    ("this friday at 9am", FRI, datetime(2026, 12, 18, 9, 0)),
    ("monday", MON, datetime(2026, 12, 14, 9, 0)),
    ("this monday", MON, datetime(2026, 12, 14, 9, 0)),
    ("thursday at 5pm", MON, datetime(2026, 12, 10, 17, 0)),
    ("sunday night", MON, datetime(2026, 12, 13, 20, 0)),
    ("tomorrow", MON, datetime(2026, 12, 8, 9, 0)),
    ("tonight", MON, datetime(2026, 12, 7, 20, 0)),
])
def test_a_send_reads_next_weekday_as_the_coming_one(phrase, now, expected):
    assert resolve_when(phrase, now=now)[0] == expected


@pytest.mark.parametrize("bad", ["next week", "next fri", "friday next", "this next friday"])
def test_a_send_still_rejects_what_is_not_a_next_weekday(bad):
    with pytest.raises(BadWhen):
        resolve_when(bad, now=MON)


def test_since_a_weekday_runs_to_the_end_of_today():
    assert day("since monday")[:2] == ("Mon 10-26", "Fri 10-30")


def test_wrappers_and_old_words_still_work():
    assert day("in the past 3 days")[:2] == ("Tue 10-27", "Fri 10-30")
    assert day("tomorrow", forward=True)[:2] == ("Fri 10-30", "Sat 10-31")
    assert day("this week and next week")[:2] == ("Mon 10-26", "Mon 11-09")
    assert day("2026-10-31")[0] == "Sat 10-31"


@pytest.mark.parametrize("bad", ["sometime", "feb 30", "the 31st of november", "blursday"])
def test_nonsense_still_teaches_the_vocabulary(bad):
    with pytest.raises(BadPeriod) as e:
        resolve_span(bad, now=THU)
    assert "weekday" in str(e.value) or "no " in str(e.value)


def test_get_upcoming_reads_periods_forward():
    import inspect

    from service.tools import assistant_tools
    assert "resolve_span(period, forward=True)" in inspect.getsource(assistant_tools.get_upcoming)


def test_free_time_and_the_brief_take_weekdays_forward():
    import datetime as dt
    import inspect

    from service.tools import everyday, schedule_extras
    now = dt.datetime(2026, 10, 29, 1, 30)
    assert schedule_extras._availability_days(now, 3, "friday") == [dt.date(2026, 10, 30)]
    assert schedule_extras._availability_days(now, 3, "this weekend") == [
        dt.date(2026, 10, 31), dt.date(2026, 11, 1)]
    assert schedule_extras._availability_days(now, 3, "tomorrow") == [dt.date(2026, 10, 30)]
    with pytest.raises(ValueError, match="weekday"):
        schedule_extras._availability_days(now, 3, "blursday")
    assert "resolve_span(period, now=now, forward=True)" in inspect.getsource(everyday.daily_brief)


# dev8 audit: year and month edges, a weekend asked on Sunday, DST days.
DEC30 = datetime(2026, 12, 30, 9, 0)


def test_dates_roll_over_new_year():
    assert day("jan 2", now=DEC30, forward=True)[:2] == ("Sat 01-02", "Sun 01-03")
    assert resolve_span("jan 2", now=DEC30, forward=True)[2].endswith("2027")
    assert day("next friday", now=DEC30, forward=True)[0] == "Fri 01-01"
    assert day("this weekend", now=DEC30, forward=True)[:2] == ("Sat 01-02", "Mon 01-04")
    s, _, label = resolve_span("dec 28", now=datetime(2027, 1, 3, 9))
    assert f"{datetime.fromtimestamp(s):%Y-%m-%d}" == "2026-12-28" and label.endswith("2026")


def test_february_29():
    assert day("feb 29", now=datetime(2028, 2, 20, 9), forward=True)[0] == "Tue 02-29"
    # Ahead from a non-leap February, the next Feb 29 is next year's.
    assert resolve_span("feb 29", now=datetime(2027, 2, 20, 9), forward=True)[2].endswith("2028")
    # dev8 delta review: outside a leap year, the nearest leap year's Feb 29 in the
    # direction asked (it used to be an error naming the wrong year), never Feb 28.
    assert resolve_span("feb 29", now=datetime(2027, 2, 20, 9))[2].endswith("2024")
    assert resolve_span("feb 29", now=datetime(2028, 3, 5, 9), forward=True)[2].endswith("2032")
    # Looking back, "the 31st" in February is January's.
    assert day("the 31st", now=datetime(2027, 2, 20, 9))[0] == "Sun 01-31"
    assert day("the 31st", now=datetime(2026, 4, 2, 9))[0] == "Tue 03-31"
    # "the 29th" in a short February is the next month that has one.
    assert day("the 29th", now=datetime(2027, 2, 20, 9), forward=True)[0] == "Mon 03-29"
    assert day("the 31st", now=datetime(2026, 4, 2, 9), forward=True)[0] == "Sun 05-31"


def test_a_weekend_asked_on_sunday():
    sun = datetime(2026, 11, 1, 10, 0)
    assert day("this weekend", now=sun, forward=True)[:2] == ("Sat 10-31", "Mon 11-02")
    assert day("next weekend", now=sun, forward=True)[:2] == ("Sat 11-07", "Mon 11-09")
    assert day("last weekend", now=sun)[:2] == ("Sat 10-24", "Mon 10-26")


def test_days_across_a_dst_change_end_at_local_midnight():
    """Nov 1 2026 and Mar 14 2027 are 25 and 23 hours long in US time zones; the
    window still runs midnight to midnight local, whatever the zone."""
    for period, now in (("sunday", datetime(2026, 10, 31, 10)), ("mar 14", datetime(2027, 3, 10, 10))):
        s, e, _ = resolve_span(period, now=now, forward=True)
        start, end = datetime.fromtimestamp(s), datetime.fromtimestamp(e)
        assert (start.hour, start.minute, end.hour, end.minute) == (0, 0, 0, 0)
        assert (end.date() - start.date()).days == 1


# --- an aware `now` keeps its zone on every branch ------------------------------------------

def _aware_now():
    from datetime import timedelta, timezone
    # A zone far from the test host's, so a dropped tzinfo shifts the window visibly.
    return datetime(2026, 11, 10, 12, 0, tzinfo=timezone(timedelta(hours=9)))


@pytest.mark.parametrize("period,start,end", [
    ("2026-12", "2026-12-01T00:00", "2027-01-01T00:00"),
    ("this month", "2026-11-01T00:00", "2026-12-01T00:00"),
    ("next month", "2026-12-01T00:00", "2027-01-01T00:00"),
    ("the 3rd", "2026-12-03T00:00", "2026-12-04T00:00"),
    ("nov 20", "2026-11-20T00:00", "2026-11-21T00:00"),
    ("2026-11-15", "2026-11-15T00:00", "2026-11-16T00:00"),
    ("this year", "2026-01-01T00:00", "2027-01-01T00:00"),
])
def test_an_aware_now_keeps_its_zone(period, start, end):
    now = _aware_now()
    s, e, _ = resolve_span(period, now=now, forward=True)
    zone = now.tzinfo
    got = (datetime.fromtimestamp(s, zone).strftime("%Y-%m-%dT%H:%M"),
           datetime.fromtimestamp(e, zone).strftime("%Y-%m-%dT%H:%M"))
    assert got == (start, end)


def test_an_iso_timestamp_keeps_its_clock_time():
    now = _aware_now()
    s, e, label = resolve_span("2026-11-15T14:30", now=now, forward=True)
    zone = now.tzinfo
    assert datetime.fromtimestamp(s, zone).strftime("%Y-%m-%dT%H:%M") == "2026-11-15T14:30"
    assert datetime.fromtimestamp(e, zone).strftime("%Y-%m-%dT%H:%M") == "2026-11-16T00:00"
    assert "2:30 PM" in label


# --- at night, a bare 1 to 4 is the small hours that follow, never the afternoon ---------------
# "remind me tonight at 1" used to fire at 1 PM the same day. A night's 1 to 4 is
# the morning after; 5 and later stay that evening, 12 stays midnight, and a pm,
# a 24-hour hour or a day said without a night keeps its old reading.
TUE = datetime(2026, 11, 10, 10, 30)       # a Tuesday morning
FRI_LATE = datetime(2026, 11, 13, 23, 0)   # late on a Friday
WED_SMALL = datetime(2026, 11, 11, 0, 30)  # just after midnight, Tuesday night
WED_3AM = datetime(2026, 11, 11, 3, 0)


@pytest.mark.parametrize("phrase,now,expected", [
    # Tuesday 10:30: the night that ends early on Wednesday.
    ("tonight at 1", TUE, datetime(2026, 11, 11, 1, 0)),
    ("tonight at 2", TUE, datetime(2026, 11, 11, 2, 0)),
    ("tonight at 1:30", TUE, datetime(2026, 11, 11, 1, 30)),
    ("tonight at 4", TUE, datetime(2026, 11, 11, 4, 0)),
    ("tonight at 4:45", TUE, datetime(2026, 11, 11, 4, 45)),
    ("today night at 2", TUE, datetime(2026, 11, 11, 2, 0)),
    ("tuesday night at 3", TUE, datetime(2026, 11, 11, 3, 0)),
    ("friday night at 2", TUE, datetime(2026, 11, 14, 2, 0)),
    ("this friday night at 2", TUE, datetime(2026, 11, 14, 2, 0)),
    ("tomorrow night at 1", TUE, datetime(2026, 11, 12, 1, 0)),
    ("tomorrow night at 3", TUE, datetime(2026, 11, 12, 3, 0)),
    # Said late on Friday, "friday night at 2" is a few hours away.
    ("friday night at 2", FRI_LATE, datetime(2026, 11, 14, 2, 0)),
    ("tonight at 1", FRI_LATE, datetime(2026, 11, 14, 1, 0)),
    # Unchanged: 5 and later are still that evening, 12 still midnight.
    ("tonight at 5", TUE, datetime(2026, 11, 10, 17, 0)),
    ("tonight at 6", TUE, datetime(2026, 11, 10, 18, 0)),
    ("tonight at 11", TUE, datetime(2026, 11, 10, 23, 0)),
    ("friday night at 5", TUE, datetime(2026, 11, 13, 17, 0)),
    ("tomorrow night at 10", TUE, datetime(2026, 11, 11, 22, 0)),
    ("tonight at 12:30", TUE, datetime(2026, 11, 11, 0, 30)),
    ("friday night at 12", TUE, datetime(2026, 11, 14, 0, 0)),
    # Unchanged: an explicit pm or 24-hour hour, and a day said without a night.
    ("tonight at 2pm", TUE, datetime(2026, 11, 10, 14, 0)),
    ("tonight at 13:00", TUE, datetime(2026, 11, 10, 13, 0)),
    ("tonight at 0:30", TUE, datetime(2026, 11, 10, 0, 30)),
    ("tomorrow at 2", TUE, datetime(2026, 11, 11, 14, 0)),
    ("friday at 4", TUE, datetime(2026, 11, 13, 16, 0)),
    ("tomorrow evening at 2", TUE, datetime(2026, 11, 11, 14, 0)),
    ("tomorrow afternoon at 2", TUE, datetime(2026, 11, 11, 14, 0)),
    ("tomorrow morning at 2", TUE, datetime(2026, 11, 11, 2, 0)),
    ("tonight evening at 2", TUE, datetime(2026, 11, 10, 14, 0)),
    ("tonight midnight at 2", TUE, datetime(2026, 11, 10, 14, 0)),
    ("at 2", TUE, datetime(2026, 11, 10, 14, 0)),
])
def test_a_small_hour_at_night_is_after_midnight(phrase, now, expected):
    assert resolve_when(phrase, now=now)[0] == expected


def test_a_small_hour_at_night_names_the_morning_after():
    assert resolve_when("tonight at 1", now=TUE)[1] == "Wednesday Nov 11 at 1:00 AM"


# "friday night at 1am" was Friday 01:00, the night before, a day early; "tonight at
# 1am" was this morning's, already past. 12am to 4:59am said after a night is the
# morning that ends it, as a bare 1 to 4 already was. "tonight" said in those small
# hours keeps a time still ahead, and every other am/pm reading is unchanged.
@pytest.mark.parametrize("phrase,now,expected", [
    ("friday night at 1am", TUE, datetime(2026, 11, 14, 1, 0)),
    ("this friday night at 1am", TUE, datetime(2026, 11, 14, 1, 0)),
    ("next friday night at 1am", TUE, datetime(2026, 11, 14, 1, 0)),
    ("friday night at 12am", TUE, datetime(2026, 11, 14, 0, 0)),
    ("tonight at 1am", TUE, datetime(2026, 11, 11, 1, 0)),
    ("tonight at 1 am", TUE, datetime(2026, 11, 11, 1, 0)),
    ("tonight at 12am", TUE, datetime(2026, 11, 11, 0, 0)),
    ("tonight at 12:30am", TUE, datetime(2026, 11, 11, 0, 30)),
    ("tonight at 4:59am", TUE, datetime(2026, 11, 11, 4, 59)),
    ("today night at 2am", TUE, datetime(2026, 11, 11, 2, 0)),
    ("tuesday night at 3am", TUE, datetime(2026, 11, 11, 3, 0)),
    ("tomorrow night at 2am", TUE, datetime(2026, 11, 12, 2, 0)),
    ("tomorrow night at 4am", TUE, datetime(2026, 11, 12, 4, 0)),
    ("tonight at 1am", FRI_LATE, datetime(2026, 11, 14, 1, 0)),
    ("friday night at 1am", FRI_LATE, datetime(2026, 11, 14, 1, 0)),
    ("tonight at 12am", WED_SMALL, datetime(2026, 11, 12, 0, 0)),
    ("tonight at 2am", WED_3AM, datetime(2026, 11, 12, 2, 0)),
    # Unchanged: "tonight" in the small hours while the time is still ahead.
    ("tonight at 1am", WED_SMALL, datetime(2026, 11, 11, 1, 0)),
    ("today night at 1am", WED_SMALL, datetime(2026, 11, 11, 1, 0)),
    ("tonight at 4am", WED_3AM, datetime(2026, 11, 11, 4, 0)),
    ("tonight at 1", WED_SMALL, datetime(2026, 11, 12, 1, 0)),
    ("tonight at midnight", WED_SMALL, datetime(2026, 11, 12, 0, 0)),
    # Unchanged: 5am and later, pm, and an am said without a night.
    ("tonight at 5am", TUE, datetime(2026, 11, 10, 5, 0)),
    ("friday night at 6am", TUE, datetime(2026, 11, 13, 6, 0)),
    ("tonight at 1pm", TUE, datetime(2026, 11, 10, 13, 0)),
    ("tonight at 9pm", TUE, datetime(2026, 11, 10, 21, 0)),
    ("friday night at 11pm", TUE, datetime(2026, 11, 13, 23, 0)),
    ("friday night at 12pm", TUE, datetime(2026, 11, 13, 12, 0)),
    ("tomorrow morning at 1am", TUE, datetime(2026, 11, 11, 1, 0)),
    ("tomorrow evening at 2am", TUE, datetime(2026, 11, 11, 2, 0)),
    ("tomorrow afternoon at 2am", TUE, datetime(2026, 11, 11, 2, 0)),
    ("tonight evening at 1am", TUE, datetime(2026, 11, 10, 1, 0)),
    ("tomorrow at 1am", TUE, datetime(2026, 11, 11, 1, 0)),
    ("tomorrow at 12am", TUE, datetime(2026, 11, 11, 0, 0)),
    ("today at 1am", TUE, datetime(2026, 11, 10, 1, 0)),
    ("friday at 2am", TUE, datetime(2026, 11, 13, 2, 0)),
    ("friday at 12am", TUE, datetime(2026, 11, 13, 0, 0)),
    ("friday morning at 2am", TUE, datetime(2026, 11, 13, 2, 0)),
    ("at 1am", TUE, datetime(2026, 11, 11, 1, 0)),
])
def test_a_night_said_with_am_is_the_morning_after(phrase, now, expected):
    assert resolve_when(phrase, now=now)[0] == expected


def test_a_night_said_with_am_names_the_morning_after():
    wed_late = datetime(2026, 12, 9, 22, 0)
    assert resolve_when("friday night at 1am", now=wed_late)[1] == "Saturday Dec 12 at 1:00 AM"


@pytest.mark.parametrize("text,expected", [
    ("remind me tonight at 1 to take my meds", "2026-11-11T01:00"),
    ("remind me friday night at 2 to check the oven", "2026-11-14T02:00"),
    ("remind me tonight at 9 to lock up", "2026-11-10T21:00"),
    ("remind me friday night at 1am to check the oven", "2026-11-14T01:00"),
    ("remind me tonight at 1am to take my meds", "2026-11-11T01:00"),
])
def test_a_reminder_at_night_is_not_twelve_hours_early(text, expected):
    from service.reminder_intent import resolve_alert_datetime
    from service.tasks.compiler import compile_task

    alert = resolve_alert_datetime(text, now=TUE)
    assert alert is not None and alert.isoformat(timespec="minutes") == expected
    plan = compile_task(text, now=TUE)
    assert plan and (plan.intent, plan.status, plan.temporal.absolute_iso) == (
        "reminder.create", "ready", expected)
