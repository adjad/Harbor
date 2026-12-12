"""Repeating events: the RFC 5545 examples, clock changes, changed and cancelled
occurrences, and rules Harbor says no to rather than guess."""
from __future__ import annotations

import random
import time
from datetime import datetime, timedelta, timezone
from itertools import islice
from zoneinfo import ZoneInfo

import pytest

from service.providers.calendar import ical, recurrence
from service.providers.calendar.recurrence import Unsupported, expand, next_occurrence, parse_rule, series

NY = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def berlin(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def days(rule: str, start: str, count: int, zone=NY) -> list[str]:
    at = datetime.strptime(start, "%Y%m%dT%H%M")
    return [day.strftime("%Y-%m-%d") for day in islice(series(parse_rule(rule), at, zone=zone), count)]


def listed(text: str) -> list[str]:
    """ "1997-09 2 4 6 | 1997-10 1" as dates."""
    return [f"{part.split()[0]}-{int(day):02}" for part in text.split("|") for day in part.split()[1:]]


# The examples of RFC 5545 section 3.8.5.3 (the ones by the minute or hour aside).
@pytest.mark.parametrize("start, rule, expected", [
    ("19970902", "FREQ=DAILY;COUNT=10", "1997-09 2 3 4 5 6 7 8 9 10 11"),
    ("19970902", "FREQ=DAILY;INTERVAL=2", "1997-09 2 4 6 8 10 12 14 16 18 20 22 24 26 28 30 | 1997-10 2 4"),
    ("19970902", "FREQ=DAILY;INTERVAL=10;COUNT=5", "1997-09 2 12 22 | 1997-10 2 12"),
    ("19970902", "FREQ=WEEKLY;COUNT=10", "1997-09 2 9 16 23 30 | 1997-10 7 14 21 28 | 1997-11 4"),
    ("19970902", "FREQ=WEEKLY;UNTIL=19971224T000000Z",
     "1997-09 2 9 16 23 30 | 1997-10 7 14 21 28 | 1997-11 4 11 18 25 | 1997-12 2 9 16 23"),
    ("19970902", "FREQ=WEEKLY;INTERVAL=2;WKST=SU", "1997-09 2 16 30 | 1997-10 14 28 | 1997-11 11 25 | 1997-12 9 23"),
    ("19970902", "FREQ=WEEKLY;COUNT=10;WKST=SU;BYDAY=TU,TH", "1997-09 2 4 9 11 16 18 23 25 30 | 1997-10 2"),
    ("19970901", "FREQ=WEEKLY;INTERVAL=2;UNTIL=19971224T000000Z;WKST=SU;BYDAY=MO,WE,FR",
     "1997-09 1 3 5 15 17 19 29 | 1997-10 1 3 13 15 17 27 29 31 | 1997-11 10 12 14 24 26 28 | 1997-12 8 10 12 22"),
    ("19970902", "FREQ=WEEKLY;INTERVAL=2;COUNT=8;WKST=SU;BYDAY=TU,TH", "1997-09 2 4 16 18 30 | 1997-10 2 14 16"),
    ("19970905", "FREQ=MONTHLY;COUNT=10;BYDAY=1FR",
     "1997-09 5 | 1997-10 3 | 1997-11 7 | 1997-12 5 | 1998-01 2 | 1998-02 6 | 1998-03 6 | 1998-04 3 | 1998-05 1 | 1998-06 5"),
    ("19970907", "FREQ=MONTHLY;INTERVAL=2;COUNT=10;BYDAY=1SU,-1SU",
     "1997-09 7 28 | 1997-11 2 30 | 1998-01 4 25 | 1998-03 1 29 | 1998-05 3 31"),
    ("19970922", "FREQ=MONTHLY;COUNT=6;BYDAY=-2MO",
     "1997-09 22 | 1997-10 20 | 1997-11 17 | 1997-12 22 | 1998-01 19 | 1998-02 16"),
    ("19970928", "FREQ=MONTHLY;BYMONTHDAY=-3",
     "1997-09 28 | 1997-10 29 | 1997-11 28 | 1997-12 29 | 1998-01 29 | 1998-02 26"),
    ("19970902", "FREQ=MONTHLY;COUNT=10;BYMONTHDAY=2,15",
     "1997-09 2 15 | 1997-10 2 15 | 1997-11 2 15 | 1997-12 2 15 | 1998-01 2 15"),
    ("19970930", "FREQ=MONTHLY;COUNT=10;BYMONTHDAY=1,-1",
     "1997-09 30 | 1997-10 1 31 | 1997-11 1 30 | 1997-12 1 31 | 1998-01 1 31 | 1998-02 1"),
    ("19970910", "FREQ=MONTHLY;INTERVAL=18;COUNT=10;BYMONTHDAY=10,11,12,13,14,15",
     "1997-09 10 11 12 13 14 15 | 1999-03 10 11 12 13"),
    ("19970902", "FREQ=MONTHLY;INTERVAL=2;BYDAY=TU",
     "1997-09 2 9 16 23 30 | 1997-11 4 11 18 25 | 1998-01 6 13 20 27 | 1998-03 3 10 17 24 31"),
    ("19970610", "FREQ=YEARLY;COUNT=10;BYMONTH=6,7",
     "1997-06 10 | 1997-07 10 | 1998-06 10 | 1998-07 10 | 1999-06 10 | 1999-07 10 | 2000-06 10 | 2000-07 10 | 2001-06 10 | 2001-07 10"),
    ("19970310", "FREQ=YEARLY;INTERVAL=2;COUNT=10;BYMONTH=1,2,3",
     "1997-03 10 | 1999-01 10 | 1999-02 10 | 1999-03 10 | 2001-01 10 | 2001-02 10 | 2001-03 10 | 2003-01 10 | 2003-02 10 | 2003-03 10"),
    ("19970101", "FREQ=YEARLY;INTERVAL=3;COUNT=10;BYYEARDAY=1,100,200",
     "1997-01 1 | 1997-04 10 | 1997-07 19 | 2000-01 1 | 2000-04 9 | 2000-07 18 | 2003-01 1 | 2003-04 10 | 2003-07 19 | 2006-01 1"),
    ("19970519", "FREQ=YEARLY;BYDAY=20MO", "1997-05 19 | 1998-05 18 | 1999-05 17"),
    ("19970512", "FREQ=YEARLY;BYWEEKNO=20;BYDAY=MO", "1997-05 12 | 1998-05 11 | 1999-05 17"),
    ("19970313", "FREQ=YEARLY;BYMONTH=3;BYDAY=TH", "1997-03 13 20 27 | 1998-03 5 12 19 26 | 1999-03 4 11 18 25"),
    ("19970605", "FREQ=YEARLY;BYDAY=TH;BYMONTH=6,7,8",
     "1997-06 5 12 19 26 | 1997-07 3 10 17 24 31 | 1997-08 7 14 21 28 | 1998-06 4"),
    ("19980213", "FREQ=MONTHLY;BYDAY=FR;BYMONTHDAY=13", "1998-02 13 | 1998-03 13 | 1998-11 13 | 1999-08 13 | 2000-10 13"),
    ("19970913", "FREQ=MONTHLY;BYDAY=SA;BYMONTHDAY=7,8,9,10,11,12,13",
     "1997-09 13 | 1997-10 11 | 1997-11 8 | 1997-12 13 | 1998-01 10 | 1998-02 7 | 1998-03 7"),
    ("19961105", "FREQ=YEARLY;INTERVAL=4;BYMONTH=11;BYDAY=TU;BYMONTHDAY=2,3,4,5,6,7,8",
     "1996-11 5 | 2000-11 7 | 2004-11 2"),
    ("19970904", "FREQ=MONTHLY;COUNT=3;BYDAY=TU,WE,TH;BYSETPOS=3", "1997-09 4 | 1997-10 7 | 1997-11 6"),
    ("19970929", "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-2",
     "1997-09 29 | 1997-10 30 | 1997-11 27 | 1997-12 30 | 1998-01 29 | 1998-02 26 | 1998-03 30"),
    ("19970805", "FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST=MO", "1997-08 5 10 19 24"),
    ("19970805", "FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST=SU", "1997-08 5 17 19 31"),
    ("20070115", "FREQ=MONTHLY;BYMONTHDAY=15,30;COUNT=5", "2007-01 15 30 | 2007-02 15 | 2007-03 15 30"),
])
def test_the_examples_of_the_standard(start, rule, expected):
    wanted = listed(expected)
    # One more than listed: a rule with an end stops there.
    ends = "COUNT" in rule or "UNTIL" in rule
    got = days(rule, start + "T0900", len(wanted) + (1 if ends else 0))
    assert got == wanted


def test_the_january_example_both_ways():
    both = [days(rule, "19980101T0900", 200) for rule in (
        "FREQ=YEARLY;UNTIL=20000131T140000Z;BYMONTH=1;BYDAY=SU,MO,TU,WE,TH,FR,SA",
        "FREQ=DAILY;UNTIL=20000131T140000Z;BYMONTH=1")]
    assert both[0] == both[1] and len(both[0]) == 93 and both[0][-1] == "2000-01-31"


def test_times_of_day_in_a_daily_rule():
    at = list(islice(series(parse_rule("FREQ=DAILY;BYHOUR=9,10;BYMINUTE=0,20,40"), datetime(1997, 9, 2, 9)), 7))
    assert [when.strftime("%d %H:%M") for when in at] == [
        "02 09:00", "02 09:20", "02 09:40", "02 10:00", "02 10:20", "02 10:40", "03 09:00"]


@pytest.mark.parametrize("text", [
    "", "nonsense", "FREQ=SOMETIMES", "FREQ=DAILY;COUNT=0", "FREQ=DAILY;INTERVAL=0", "FREQ=DAILY;COUNT=x",
    "FREQ=MONTHLY;BYMONTHDAY=0", "FREQ=MONTHLY;BYMONTHDAY=32", "FREQ=WEEKLY;BYDAY=XX", "FREQ=DAILY;UNTIL=tomorrow",
    "FREQ=DAILY;COUNT=2;UNTIL=20260101", "FREQ=DAILY;FREQ=WEEKLY", "FREQ=DAILY;UNTIL=20261399", "BYDAY=MO"])
def test_a_bad_rule_is_a_value_error(text):
    with pytest.raises(ValueError):
        parse_rule(text)


@pytest.mark.parametrize("text", [
    "FREQ=DAILY;BYHOUR=" + ",".join(map(str, range(24))) + ";BYMINUTE=" + ",".join(map(str, range(60))),
    "FREQ=SECONDLY", "FREQ=MINUTELY;INTERVAL=5", "FREQ=HOURLY;BYHOUR=9", "FREQ=MONTHLY;RSCALE=HEBREW",
    "FREQ=MONTHLY;BYWEEKNO=3", "FREQ=WEEKLY;BYDAY=2MO", "FREQ=WEEKLY;BYMONTHDAY=3", "FREQ=DAILY;BYYEARDAY=1"])
def test_a_rule_harbor_does_not_follow_says_so(text):
    with pytest.raises(Unsupported):
        parse_rule(text)


# The next one -----------------------------------------------------------------------------

def test_next_is_strictly_after():
    start = datetime(2026, 1, 5, 9)
    assert next_occurrence("FREQ=DAILY", start, datetime(2026, 1, 5, 8)) == start
    assert next_occurrence("FREQ=DAILY", start, start) == datetime(2026, 1, 6, 9)
    assert next_occurrence("RRULE:FREQ=DAILY;COUNT=2", start, datetime(2026, 1, 6, 8)) == datetime(2026, 1, 6, 9)
    assert next_occurrence("FREQ=DAILY;COUNT=2", start, datetime(2026, 1, 6, 9)) is None
    assert next_occurrence("FREQ=DAILY;UNTIL=20260107", start, datetime(2026, 1, 6, 9)) == datetime(2026, 1, 7, 9)
    assert next_occurrence("FREQ=DAILY;UNTIL=20260107", start, datetime(2026, 1, 7, 9)) is None


def test_the_last_day_of_every_month():
    rule, at, got = "FREQ=MONTHLY;BYMONTHDAY=28,29,30,31;BYSETPOS=-1", datetime(2027, 12, 31, 9), []
    for _ in range(4):
        at = next_occurrence(rule, datetime(2026, 1, 31, 9), at)
        got.append(at)
    assert got == [datetime(2028, 1, 31, 9), datetime(2028, 2, 29, 9), datetime(2028, 3, 31, 9), datetime(2028, 4, 30, 9)]


def test_hours():
    start = datetime(2026, 1, 5, 9)
    assert next_occurrence("FREQ=HOURLY;INTERVAL=3", start, datetime(2026, 1, 5, 12)) == datetime(2026, 1, 5, 15)
    assert next_occurrence("FREQ=HOURLY;COUNT=3", start, datetime(2026, 1, 5, 10)) == datetime(2026, 1, 5, 11)
    assert next_occurrence("FREQ=HOURLY;COUNT=3", start, datetime(2026, 1, 5, 11)) is None
    assert next_occurrence("FREQ=HOURLY;UNTIL=20260105T100000", start, datetime(2026, 1, 5, 10)) is None
    # With a zone, an hour is an hour that passes.
    before = datetime(2026, 3, 8, 1, 30, tzinfo=NY)
    assert next_occurrence("FREQ=HOURLY", before, before) == datetime(2026, 3, 8, 3, 30, tzinfo=NY)


def test_rare_impossible_and_ancient_rules_end_quickly():
    began = time.monotonic()
    assert next_occurrence("FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29", datetime(2096, 2, 29), datetime(2096, 3, 1)) == datetime(2104, 2, 29)
    assert next_occurrence("FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29;BYDAY=SU", datetime(2004, 2, 29), datetime(2004, 3, 1)) == datetime(2032, 2, 29)
    assert next_occurrence("FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30", datetime(2026, 1, 1), datetime(2026, 1, 1)) is None
    assert next_occurrence("FREQ=YEARLY;BYWEEKNO=53;BYMONTH=6", datetime(2026, 1, 1), datetime(2026, 1, 1)) is None
    assert next_occurrence("FREQ=DAILY", datetime(1, 1, 1), datetime(2026, 1, 1)) == datetime(2026, 1, 2)
    assert next_occurrence("FREQ=DAILY", datetime(9999, 12, 31), datetime(9999, 12, 31)) is None
    with pytest.raises(Unsupported):
        next_occurrence("FREQ=DAILY;COUNT=999999999", datetime(1, 1, 1), datetime(2026, 1, 1))
    assert time.monotonic() - began < 5


def test_skipping_ahead_changes_nothing():
    for rule in ("FREQ=DAILY;INTERVAL=3", "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,SU;WKST=SU", "FREQ=MONTHLY;INTERVAL=5;BYDAY=-1FR",
                 "FREQ=YEARLY;INTERVAL=3;BYMONTH=2,11;BYMONTHDAY=-1", "FREQ=YEARLY;BYWEEKNO=1,-1;BYDAY=MO,SU"):
        start = datetime(2001, 5, 17, 9)
        whole = list(islice(series(parse_rule(rule), start), 400))
        floor = whole[200]
        skipped = [at for at in islice(series(parse_rule(rule), start, after=floor), 210) if at >= floor]
        assert skipped[:150] == whole[200:350], rule


# Events ---------------------------------------------------------------------------------------

def event(*rows: str, extra: tuple[str, ...] = ()) -> list[ical.Component]:
    text = ["BEGIN:VCALENDAR", "BEGIN:VEVENT", "UID:u", *rows, "END:VEVENT"]
    for block in extra:
        text += ["BEGIN:VEVENT", "UID:u", *block.split("|"), "END:VEVENT"]
    return ical.parse("\r\n".join([*text, "END:VCALENDAR", ""]).encode()).components("VEVENT")


def at(*parts: int, zone=NY) -> float:
    return datetime(*parts, tzinfo=zone).timestamp()


def spans(parts, start: float, end: float) -> list[tuple[str, float]]:
    return [(datetime.fromtimestamp(item.start, NY).strftime("%m-%d %H:%M"), (item.end - item.start) / 3600)
            for item in expand(parts, ical.Zones(), start, end)]


YEAR = (at(2026, 1, 1), at(2027, 1, 1))


def test_nine_stays_nine_across_a_clock_change():
    parts = event("DTSTART;TZID=America/New_York:20260306T090000", "DTEND;TZID=America/New_York:20260306T100000",
                  "RRULE:FREQ=DAILY;COUNT=4")
    items = expand(parts, ical.Zones(), *YEAR)
    assert [item.start for item in items] == [at(2026, 3, day, 9) for day in (6, 7, 8, 9)]
    assert items[2].start - items[1].start == 23 * 3600


def test_a_skipped_hour_is_moved_not_lost():
    parts = event("DTSTART;TZID=America/New_York:20260307T023000", "RRULE:FREQ=DAILY;COUNT=3")
    assert [row[0] for row in spans(parts, *YEAR)] == ["03-07 02:30", "03-08 03:30", "03-09 02:30"]


def test_lengths_of_repeats():
    night = event("DTSTART;TZID=America/New_York:20260306T230000", "DTEND;TZID=America/New_York:20260307T070000",
                  "RRULE:FREQ=DAILY;COUNT=3")
    assert {row[1] for row in spans(night, *YEAR)} == {8.0}
    day = event("DTSTART;TZID=America/New_York:20260307T120000", "DURATION:P1D", "RRULE:FREQ=DAILY;COUNT=2")
    assert [row[1] for row in spans(day, *YEAR)] == [23.0, 24.0]
    assert spans(event("DTSTART;TZID=America/New_York:20260307T120000"), *YEAR) == [("03-07 12:00", 0.0)]


def test_whole_days():
    berlin = ZoneInfo("Europe/Berlin")
    items = expand(event("DTSTART;VALUE=DATE:20260328", "DTEND;VALUE=DATE:20260330", "RRULE:FREQ=WEEKLY;COUNT=2",
                         "EXDATE;VALUE=DATE:20260404"), ical.Zones(), *YEAR)
    assert [(item.start, item.end, item.begins.all_day) for item in items] == [
        (at(2026, 3, 28, zone=berlin), at(2026, 3, 30, zone=berlin), True)]
    assert items[0].end - items[0].start == 47 * 3600
    one = expand(event("DTSTART;VALUE=DATE:20260329"), ical.Zones(), *YEAR)[0]
    assert one.end - one.start == 23 * 3600


def test_dates_added_and_taken_out():
    parts = event("DTSTART;TZID=America/New_York:20260601T090000", "DURATION:PT1H", "RRULE:FREQ=DAILY;COUNT=5",
                  "EXDATE;TZID=America/New_York:20260602T090000", "EXDATE:20260603T130000Z", "EXDATE;VALUE=DATE:20260604",
                  "RDATE;TZID=America/New_York:20260620T150000,20260601T090000",
                  "RDATE;VALUE=PERIOD:20260621T130000Z/PT3H,20260622T130000Z/20260622T133000Z")
    assert spans(parts, *YEAR) == [("06-01 09:00", 1), ("06-05 09:00", 1), ("06-20 15:00", 1), ("06-21 09:00", 3),
                                   ("06-22 09:00", .5)]


def test_a_changed_occurrence_replaces_its_own():
    base = ("DTSTART;TZID=America/New_York:20260601T090000", "DURATION:PT1H", "RRULE:FREQ=DAILY;COUNT=3")
    changed = "RECURRENCE-ID;TZID=America/New_York:20260602T090000|DTSTART;TZID=America/New_York:20260602T140000|DURATION:PT2H"
    assert spans(event(*base, extra=(changed,)), *YEAR) == [("06-01 09:00", 1), ("06-02 14:00", 2), ("06-03 09:00", 1)]
    items = expand(event(*base, extra=(changed,)), ical.Zones(), *YEAR)
    assert items[1].override and items[1].original.ts == at(2026, 6, 2, 9)
    # The same moment in UTC names the same occurrence, and one moved here from far away counts.
    far = "RECURRENCE-ID:20260602T130000Z|DTSTART;TZID=America/New_York:20261109T140000"
    assert spans(event(*base, extra=(far,)), at(2026, 11, 9), at(2026, 11, 10)) == [("11-09 14:00", 0)]
    assert len(spans(event(*base, extra=(far,)), at(2026, 6, 1), at(2026, 7, 1))) == 2


def test_an_invitation_to_one_occurrence_has_no_series():
    parts = event("RECURRENCE-ID:20260602T130000Z", "DTSTART:20260602T130000Z", "DTEND:20260602T140000Z")
    assert spans(parts, *YEAR) == [("06-02 09:00", 1)]


def test_the_window_takes_what_overlaps_it():
    parts = event("DTSTART:20260601T100000Z", "DTEND:20260601T120000Z", "RRULE:FREQ=DAILY")
    utc = timezone.utc
    assert len(expand(parts, ical.Zones(), at(2026, 6, 3, 11, zone=utc), at(2026, 6, 4, 10, zone=utc))) == 1
    assert len(expand(parts, ical.Zones(), at(2026, 6, 3, 12, zone=utc), at(2026, 6, 4, 10, zone=utc))) == 0
    assert len(expand(parts, ical.Zones(), at(2026, 6, 3, 12, zone=utc), at(2026, 6, 4, 10, 1, zone=utc))) == 1


@pytest.mark.parametrize("rows, extra", [
    (("DTSTART:20260601T100000Z", "RRULE:FREQ=HOURLY"), ()),
    (("DTSTART:20260601T100000Z", "RRULE:FREQ=SECONDLY"), ()),
    (("DTSTART:20260601T100000Z", "RRULE:FREQ=DAILY", "EXRULE:FREQ=WEEKLY"), ()),
    (("DTSTART:20260601T100000Z", "RRULE:FREQ=DAILY"),
     ("RECURRENCE-ID;RANGE=THISANDFUTURE:20260602T100000Z|DTSTART:20260602T110000Z",)),
    (("DTSTART:20260601T100000Z",), ("DTSTART:20260701T100000Z",))])
def test_what_is_not_followed_is_reported(rows, extra):
    with pytest.raises(Unsupported):
        expand(event(*rows, extra=extra), ical.Zones(), *YEAR)


def test_the_number_of_occurrences_is_bounded():
    parts = event("DTSTART:20260101T000000Z", "RRULE:FREQ=DAILY;BYHOUR=1,2,3,4,5,6;BYMINUTE=0,10,20,30,40,50")
    with pytest.raises(Unsupported):
        expand(parts, ical.Zones(), *YEAR, limit=1000)


def test_one_event_has_few_rules_and_a_share_of_the_read():
    rows = ["DTSTART:20260101T090000Z", *["RRULE:FREQ=DAILY"] * 10]
    assert len(expand(event(*rows), ical.Zones(), *YEAR)) == 365
    with pytest.raises(Unsupported, match="more repeat rules"):
        expand(event(*rows, "RRULE:FREQ=WEEKLY"), ical.Zones(), *YEAR)
    steps = recurrence.Steps(recurrence.READ_STEPS)
    with pytest.raises(recurrence.TooMuch):
        expand(event("DTSTART:19700101T090000Z", "RRULE:FREQ=DAILY;COUNT=99999;BYHOUR=1,2,3;BYMINUTE=1,2,3"),
               ical.Zones(), *YEAR, steps=steps)
    assert steps.left == recurrence.READ_STEPS - recurrence.EVENT_STEPS


@pytest.mark.parametrize("rows", [
    ["RRULE:FREQ=YEARLY;BYMONTH=2;BYYEARDAY=300"] * 3,                         # years looked through, no date in any
    ["RRULE:FREQ=MONTHLY;COUNT=500;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=1;BYHOUR=" + ",".join(map(str, range(24)))
     + ";BYMINUTE=0,5,10,15,20,25,30,35,40,45,50,55"]])                        # many times made, one kept
def test_work_that_names_no_date_counts_too(rows):
    with pytest.raises(recurrence.TooMuch):
        expand(event("DTSTART:20000101T090000Z", *rows), ical.Zones(), *YEAR)


def test_a_full_real_calendar_stays_well_within_the_budget():
    steps = recurrence.Steps(recurrence.READ_STEPS)
    for rule in ("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", "FREQ=MONTHLY;BYDAY=2TU", "FREQ=YEARLY", "FREQ=DAILY",
                 "FREQ=WEEKLY;COUNT=520", "FREQ=YEARLY;BYMONTH=11;BYDAY=4TH"):
        for _ in range(100):
            expand(event("DTSTART:20160101T090000Z", f"RRULE:{rule}"), ical.Zones(), *YEAR, steps=steps)
    assert steps.left > recurrence.READ_STEPS / 2


# Against another implementation ------------------------------------------------------------

def test_the_same_dates_as_dateutil():
    rrule = pytest.importorskip("dateutil.rrule")
    rng = random.Random(5545)
    names = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]

    def some(values, most):
        return ",".join(map(str, rng.sample(values, rng.randint(1, most))))

    checked = 0
    for _ in range(1500):
        freq = rng.choice(["DAILY", "WEEKLY", "MONTHLY", "YEARLY"])
        parts = {"FREQ": freq, "INTERVAL": str(rng.randint(1, 4))}
        if rng.random() < .4:
            parts["BYMONTH"] = some(range(1, 13), 4)
        if freq != "WEEKLY" and rng.random() < .4:
            parts["BYMONTHDAY"] = some([*range(1, 32), -1, -2, -5, -31], 4)
        if freq == "YEARLY" and rng.random() < .2:
            parts["BYYEARDAY"] = some([1, 60, 100, 200, 365, 366, -1, -100, -366], 4)
        if freq == "YEARLY" and rng.random() < .2:
            # dateutil reads a bare BYWEEKNO as all seven days; the standard, as the start's.
            parts["BYWEEKNO"] = some([1, 2, 20, 52, 53, -1, -2], 3)
            parts["BYDAY"] = some(names, 3)
        elif rng.random() < .5:
            ordinal = freq in ("MONTHLY", "YEARLY") and rng.random() < .5
            parts["BYDAY"] = ",".join(
                (str(rng.choice([1, 2, 3, 5, -1, -2])) if ordinal else "") + day for day in rng.sample(names, rng.randint(1, 4)))
        # dateutil counts BYSETPOS in a first week that begins at the start, not on WKST.
        if len(parts) > 2 and freq != "WEEKLY" and rng.random() < .3:
            parts["BYSETPOS"] = some([1, 2, 3, -1, -2], 2)
        if rng.random() < .4:
            parts["WKST"] = rng.choice(names)
        start = datetime(2000, 1, 1, 9) + timedelta(days=rng.randint(0, 9000))
        parts["UNTIL"] = (start + timedelta(days=3000)).strftime("%Y%m%dT%H%M%S")
        text = ";".join(f"{name}={value}" for name, value in parts.items())
        theirs = list(islice(rrule.rrulestr(text, dtstart=start).xafter(start, inc=False), 60))
        ours = list(islice((when for when in series(parse_rule(text), start) if when > start), 60))
        assert ours == theirs, (text, start)
        checked += bool(ours)
    assert checked > 900


def test_a_rule_for_every_second_of_the_day_is_refused_before_anything_is_built():
    import tracemalloc
    many = ",".join(map(str, range(60)))
    rule = f"FREQ=YEARLY;BYHOUR={','.join(map(str, range(24)))};BYMINUTE={many};BYSECOND={many}"
    tracemalloc.start()
    try:
        with pytest.raises(Unsupported):
            next_occurrence(rule, datetime(2026, 1, 5, 9), datetime(2026, 1, 5, 10))
        assert tracemalloc.get_traced_memory()[1] < 1_000_000
    finally:
        tracemalloc.stop()
    every_five = f"FREQ=DAILY;BYHOUR={','.join(map(str, range(24)))};BYMINUTE={','.join(map(str, range(0, 60, 5)))}"
    assert next_occurrence(every_five, datetime(2026, 1, 5, 9), datetime(2026, 1, 5, 10)) == datetime(2026, 1, 5, 10, 5)
