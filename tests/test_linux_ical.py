"""Reading and editing iCalendar files: nothing Harbor doesn't know is lost, time zones
resolve however a program names them, and a damaged or oversized file is refused."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from service.providers.calendar import ical

NOW = datetime(2026, 3, 2, 12, tzinfo=timezone.utc).timestamp()


@pytest.fixture(autouse=True)
def berlin(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def lines(*rows: str) -> bytes:
    return "\r\n".join(rows).encode() + b"\r\n"


EVENT = lines(
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Someone//Else//EN", "X-WR-CALNAME:Wörk",
    "BEGIN:VEVENT", "UID:a-1", "DTSTAMP:20260101T000000Z", "SEQUENCE:3",
    "DTSTART;X-ODD=1;TZID=America/New_York:20260310T090000", "DTEND;TZID=America/New_York:20260310T100000",
    "SUMMARY:Plan\\, then\\; do", 'ATTENDEE;CN="Lee, Robin";PARTSTAT=ACCEPTED:mailto:robin@example.org',
    "X-VENDOR-THING;A=\"x:y\":keep  me ", "DESCRIPTION:a long line that its program folded in an odd",
    "  place\\nand a second line", "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-PT15M", "X-INNER:1", "END:VALARM",
    "END:VEVENT", "END:VCALENDAR")


def test_a_file_written_back_unchanged_is_the_same_bytes():
    assert ical.parse(EVENT).to_bytes() == EVENT


def test_an_edit_changes_only_the_lines_it_names():
    calendar = ical.parse(EVENT)
    event = calendar.components("VEVENT")[0]
    moved = datetime(2026, 3, 11, 9, tzinfo=ZoneInfo("America/New_York")).timestamp()
    ical.set_time(event, "DTSTART", moved, ical.Zones(calendar))
    ical.touch(event, NOW)
    before, after = EVENT.split(b"\r\n"), calendar.to_bytes().split(b"\r\n")
    assert [row for row in before if row not in after] == [
        b"DTSTAMP:20260101T000000Z", b"SEQUENCE:3", b"DTSTART;X-ODD=1;TZID=America/New_York:20260310T090000"]
    assert [row for row in after if row not in before] == [
        b"DTSTAMP:20260302T120000Z", b"SEQUENCE:4", b"DTSTART;X-ODD=1;TZID=America/New_York:20260311T090000",
        b"LAST-MODIFIED:20260302T120000Z"]
    assert len(after) == len(before) + 1


def test_text_parameters_and_folds_are_read():
    event = ical.parse(EVENT).components("VEVENT")[0]
    assert event.text("SUMMARY") == "Plan, then; do"
    assert event.text("DESCRIPTION") == "a long line that its program folded in an odd place\nand a second line"
    assert event.line("ATTENDEE").params == {"CN": "Lee, Robin", "PARTSTAT": "ACCEPTED"}
    assert event.line("X-VENDOR-THING").params == {"A": "x:y"}


@pytest.mark.parametrize("text", ["a,b;c\\d\ne", "\\n is not a new line", "é" * 90, "x" * 74 + "😀" + "y" * 80,
                                  "trailing\\", ""])
def test_text_survives_writing_and_reading(text):
    line = ical.Line.build("SUMMARY", ical.escape(text))
    rows = line.raw.split(b"\r\n")
    assert all(len(row) <= 75 for row in rows)
    for row in rows:
        row.decode("utf-8")                      # no character is split
    assert ical.unescape(ical.Line.read(rows).value) == text


def test_a_fold_inside_a_character_is_still_read():
    data = "SUMMARY:caf".encode() + b"\xc3\r\n \xa9"
    assert ical.Line.read(data.split(b"\r\n")).value == "café"


def test_a_title_cannot_add_a_line():
    data = ical.build_event("u", "one\r\nATTENDEE:mailto:x@example.org\rSTATUS:CANCELLED", start=0, end=60, now=NOW)
    event = ical.parse(data).components("VEVENT")[0]
    assert event.text("SUMMARY") == "one\nATTENDEE:mailto:x@example.org\nSTATUS:CANCELLED"
    assert not event.lines("ATTENDEE") and not event.lines("STATUS")
    with pytest.raises(ical.ICalError):
        ical.Line.build("URL", "https://example.org\r\nX:1")


def test_parameter_values_are_quoted_and_read_back():
    for value in ('a "quoted" name', "Lee, Robin", "a^b", "two\nlines"):
        line = ical.Line.build("X-A", "1", {"CN": value})
        assert ical.Line.read(line.raw.split(b"\r\n")).params["CN"] == value


@pytest.mark.parametrize("data", [
    b"", b"hello", EVENT[:-20], EVENT.replace(b"END:VALARM\r\n", b""),
    lines("BEGIN:VCALENDAR", *["BEGIN:X"] * 20, *["END:X"] * 20, "END:VCALENDAR"),
    lines("BEGIN:VCALENDAR", *["BEGIN:X", "END:X"] * (ical.MAX_COMPONENTS + 1), "END:VCALENDAR"),
    EVENT + b" " * ical.MAX_BYTES])
def test_damaged_and_oversized_files_are_refused(data):
    with pytest.raises(ical.ICalError):
        ical.parse_all(data)


@pytest.mark.parametrize("tzid, name", [
    ("Europe/Berlin", "Europe/Berlin"), ("/mozilla.org/20050126_1/America/New_York", "America/New_York"),
    ("/freeassociation.sourceforge.net/America/Argentina/Buenos_Aires", "America/Argentina/Buenos_Aires"),
    ("W. Europe Standard Time", "Europe/Berlin"), ("Eastern Standard Time", "America/New_York"),
    ("UTC", "UTC"), ("India Standard Time", "Asia/Kolkata"), ("../../etc/passwd", None), ("America", None),
    ("localtime", None), ("Nowhere/Land", None), ("", None)])
def test_zone_names(tzid, name):
    assert ical.named_zone(tzid) == name


def test_every_windows_name_means_a_real_zone():
    assert len(ical._WINDOWS) > 130
    for name in ical._WINDOWS:
        assert ical.named_zone(name), name


DESCRIBED = lines(
    "BEGIN:VCALENDAR", "BEGIN:VTIMEZONE", "TZID:Office", "BEGIN:STANDARD", "DTSTART:16011104T020000",
    "RRULE:FREQ=YEARLY;BYDAY=1SU;BYMONTH=11", "TZOFFSETFROM:-0400", "TZOFFSETTO:-0500", "END:STANDARD",
    "BEGIN:DAYLIGHT", "DTSTART:16010311T020000", "RRULE:FREQ=YEARLY;BYDAY=2SU;BYMONTH=3", "TZOFFSETFROM:-0500",
    "TZOFFSETTO:-0400", "END:DAYLIGHT", "END:VTIMEZONE", "END:VCALENDAR")


def test_a_zone_the_file_describes_follows_its_own_rules():
    zone, name, known = ical.Zones(ical.parse(DESCRIBED)).get("Office")
    real = ZoneInfo("America/New_York")
    assert (name, known) == ("Office", True)
    # Every hour of a year, both ways, the skipped and repeated hours included.
    at = datetime(2026, 1, 1)
    while at.year == 2026:
        for fold in (0, 1):
            wall = at.replace(fold=fold)
            assert wall.replace(tzinfo=zone).utcoffset() == wall.replace(tzinfo=real).utcoffset(), wall
        moment = at.replace(tzinfo=timezone.utc)
        ours, theirs = moment.astimezone(zone), moment.astimezone(real)
        assert (ours.replace(tzinfo=None), ours.fold) == (theirs.replace(tzinfo=None), theirs.fold)
        at += timedelta(minutes=30)


def test_an_unknown_zone_is_floating_and_says_so():
    zones = ical.Zones(ical.parse(DESCRIBED))
    at = ical.when_text("20260310T090000", {"TZID": "Nowhere/Land"}, zones)
    assert (at.zone, at.zone_name, at.known) == (None, "floating", False)
    assert at.ts == datetime(2026, 3, 10, 9, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()


def test_dates_and_floating_times_use_this_computers_zone():
    zones = ical.Zones()
    berlin = ZoneInfo("Europe/Berlin")
    day = ical.when_text("20260310", {"VALUE": "DATE"}, zones)
    assert day.all_day and day.ts == datetime(2026, 3, 10, tzinfo=berlin).timestamp()
    assert ical.when_text("20260310T090000", {}, zones).ts == datetime(2026, 3, 10, 9, tzinfo=berlin).timestamp()
    assert ical.when_text("20260310T090000Z", {}, zones).ts == datetime(2026, 3, 10, 9, tzinfo=timezone.utc).timestamp()
    for bad in ("20261301", "2026031", "20260310T25", "x", "20260310T250000", "٢٠٢٦٠٣١٠"):
        with pytest.raises(ical.ICalError):
            ical.when_text(bad, {}, zones)


def test_lengths():
    assert ical.duration("P1DT2H") == (1, 7200)
    assert ical.duration("-PT15M") == (0, -900)
    assert ical.duration("P2W") == (14, 0)
    for bad in ("P", "PT", "1H", "P1H", ""):
        with pytest.raises(ical.ICalError):
            ical.duration(bad)


def test_a_time_the_clock_says_twice_is_not_written_wrongly():
    line = ical.Component("VEVENT", [ical.Line.build("DTSTART", "20261001T090000", {"TZID": "Europe/Berlin"})])
    second = datetime(2026, 10, 25, 2, 30, fold=1, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()
    with pytest.raises(ical.ICalError):
        ical.set_time(line, "DTSTART", second, ical.Zones())


def test_a_new_event_describes_its_zone():
    start = datetime(2026, 7, 1, 9, tzinfo=ZoneInfo("America/New_York")).timestamp()
    data = ical.build_event("u@x", "Lunch", start=start, end=start + 1800, time_zone="America/New_York",
                            location="Room 4", notes="one\ntwo", now=NOW)
    calendar = ical.parse(data)
    event, zones = calendar.components("VEVENT")[0], ical.Zones(calendar)
    assert event.line("DTSTART").raw == b"DTSTART;TZID=America/New_York:20260701T090000"
    assert ical.when(event.line("DTEND"), zones).ts == start + 1800
    assert (event.text("LOCATION"), event.text("DESCRIPTION")) == ("Room 4", "one\ntwo")
    # The description alone gives the same times, for a program that doesn't know the name.
    renamed = ical.parse(data.replace(b"America/New_York", b"Made Up"))
    for moment in (start, start + 180 * 86400):
        zone = ical.Zones(renamed).get("Made Up")[0]
        assert datetime.fromtimestamp(moment, zone).utcoffset() == datetime.fromtimestamp(
            moment, ZoneInfo("America/New_York")).utcoffset()


def test_a_new_event_in_the_repeated_hour_is_written_in_utc():
    start = datetime(2026, 10, 25, 2, 30, fold=1, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()
    event = ical.parse(ical.build_event("u", "x", start=start, end=start + 60, time_zone="Europe/Berlin",
                                        now=NOW)).components("VEVENT")[0]
    assert event.value("DTSTART") == "20261025T013000Z"


def test_a_new_whole_day_event_ends_the_next_day():
    event = ical.parse(ical.build_event("u", "Trip", date_text="2026-02-28", now=NOW)).components("VEVENT")[0]
    assert event.line("DTSTART").raw == b"DTSTART;VALUE=DATE:20260228"
    assert event.line("DTEND").raw == b"DTEND;VALUE=DATE:20260301"
    with pytest.raises(ical.ICalError):
        ical.build_event("u", "Trip", date_text="2026-02-30", now=NOW)


# To-dos ---------------------------------------------------------------------------------

TODO = lines(
    "BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VTODO", "UID:t-1", "DTSTAMP:20260101T000000Z",
    "CREATED:20251201T080000Z", "SUMMARY:Pay rent", "DESCRIPTION:to Robin", "DUE;TZID=Europe/Berlin:20260305T180000",
    "PRIORITY:1", "X-APPLE-SORT-ORDER:12", "STATUS:NEEDS-ACTION", "END:VTODO", "END:VCALENDAR")


def test_a_todo_is_read():
    todo = ical.parse_todo(ical.parse(TODO))
    assert (todo.uid, todo.summary, todo.description, todo.priority, todo.status, todo.done) == (
        "t-1", "Pay rent", "to Robin", 1, "NEEDS-ACTION", False)
    assert todo.due_ts == datetime(2026, 3, 5, 18, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()
    assert todo.due_date == "" and todo.created == datetime(2025, 12, 1, 8, tzinfo=timezone.utc).timestamp()


def test_a_todo_due_on_a_day_has_no_time():
    todo = ical.parse_todo(ical.parse(TODO.replace(b"DUE;TZID=Europe/Berlin:20260305T180000",
                                                   b"DUE;VALUE=DATE:20260305")))
    assert (todo.due_ts, todo.due_date) == (None, "2026-03-05")


def test_completing_changes_only_what_says_so():
    calendar = ical.parse(TODO)
    assert ical.complete_todo(calendar, now=NOW) is True
    todo = ical.parse_todo(calendar)
    assert todo.done and todo.status == "COMPLETED" and todo.completed == NOW
    lost = [row for row in TODO.split(b"\r\n") if row not in calendar.to_bytes().split(b"\r\n")]
    assert lost == [b"DTSTAMP:20260101T000000Z", b"STATUS:NEEDS-ACTION"]


def test_renaming_and_a_new_due():
    calendar = ical.parse(TODO)
    ical.rename_todo(calendar, "Pay rent, again", now=NOW)
    ical.set_due(calendar, due_ts=NOW, now=NOW)
    todo = calendar.components("VTODO")[0]
    assert todo.line("DUE").raw == b"DUE;TZID=Europe/Berlin:20260302T130000"
    assert todo.text("SUMMARY") == "Pay rent, again" and todo.value("X-APPLE-SORT-ORDER") == "12"
    ical.set_due(calendar, due_date="2026-04-01", now=NOW)
    assert todo.line("DUE").raw == b"DUE;VALUE=DATE:20260401"
    ical.set_due(calendar, due_ts=NOW, time_zone="Europe/Berlin", now=NOW)
    assert ical.parse_todo(ical.parse(calendar.to_bytes())).due_ts == NOW
    assert len(calendar.components("VTIMEZONE")) == 1
    ical.set_due(calendar, now=NOW)
    assert ical.parse_todo(calendar).due is None


def test_a_start_never_ends_up_after_its_due():
    calendar = ical.parse(TODO.replace(b"PRIORITY:1", b"DTSTART;TZID=Europe/Berlin:20260304T180000"))
    ical.set_due(calendar, due_ts=NOW, now=NOW)
    todo = calendar.components("VTODO")[0]
    assert todo.value("DTSTART") == todo.value("DUE") == "20260302T130000"


def test_a_repeating_todo_moves_on_until_its_last_time():
    data = ical.build_todo("r-1", "Bins", due_date="2026-01-31", rrule="FREQ=WEEKLY;COUNT=3", now=NOW)
    calendar = ical.parse(data)
    assert ical.complete_todo(calendar, now=NOW) is False
    todo = ical.parse_todo(calendar)
    assert (todo.due_date, todo.rrule, todo.done) == ("2026-02-07", "FREQ=WEEKLY;COUNT=2", False)
    assert calendar.components("VTODO")[0].value("DTSTART") == "20260207"
    assert ical.complete_todo(calendar, now=NOW) is False
    assert ical.complete_todo(calendar, now=NOW) is True
    assert ical.parse_todo(calendar).done


def test_a_new_todo_reads_back():
    due = datetime(2026, 8, 3, 9, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()
    todo = ical.parse_todo(ical.parse(ical.build_todo(
        "n-1", "Call Robin", description="about x; y", due_ts=due, time_zone="Europe/Berlin", priority=5, now=NOW)))
    assert (todo.uid, todo.summary, todo.description, todo.due_ts, todo.priority, todo.created) == (
        "n-1", "Call Robin", "about x; y", due, 5, NOW)
    assert ical.parse_todo(ical.parse(ical.build_todo("n-2", "Someday", now=NOW))).due is None


def test_a_costly_time_zone_is_a_to_do_that_could_not_be_read(monkeypatch):
    from service.providers.calendar import caldav, recurrence
    costly = DESCRIBED.replace(b"BEGIN:STANDARD", b"BEGIN:STANDARD\r\nRRULE:FREQ=YEARLY;BYYEARDAY="
                               + b",".join(b"%d" % n for n in range(1, 367)))
    todo = lines("BEGIN:VTODO", "UID:t-1", "SUMMARY:Pay", "DUE;TZID=Office:20260305T180000", "END:VTODO", "END:VCALENDAR")
    data = costly.replace(b"END:VCALENDAR\r\n", b"") + todo
    steps = recurrence.Steps(recurrence.READ_STEPS)
    with pytest.raises(ical.ICalError):
        ical.parse_todo(ical.parse(data), steps)
    assert steps.left == recurrence.READ_STEPS - recurrence.EVENT_STEPS
    page = caldav._todos([caldav._Resource(None, "", data)], True, "list")
    assert page.todos == [] and page.complete is False
    # A list of them shares one budget, so the last ones aren't worked out at all.
    taken, take = [], recurrence.Steps.take
    monkeypatch.setattr(recurrence.Steps, "take", lambda self, number: (taken.append(number), take(self, number)))
    caldav._todos([caldav._Resource(None, "", data)] * 30, True, "list")
    assert sum(taken) < 1.5 * recurrence.READ_STEPS


def test_a_time_zone_is_worked_out_once():
    from service.providers.calendar import recurrence
    steps = recurrence.Steps(recurrence.READ_STEPS)
    calendar = ical.parse(DESCRIBED.replace(b"TZID:Office", b"TZID:Only here"))
    assert ical.Zones(calendar, steps).get("Only here")[2] is True
    left = steps.left
    assert left < recurrence.READ_STEPS and ical.Zones(calendar, steps).get("Only here")[2] is True
    assert steps.left == left
