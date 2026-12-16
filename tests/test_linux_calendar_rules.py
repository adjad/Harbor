"""The cases of tests/CalendarMoveChecks.swift that apply to service/providers/calendar/rules.py.

Left out because rules.py does not have them: the ical:// link (showURL), the structured location
field, and the result builders (savedResult, cancelledResult, deletedResult), which live in
executor.py. Added: the refusal for invitees that a calendar may not tell.
"""
import dataclasses
import math

from service.providers.calendar import rules
from service.providers.calendar.base import Facts, Found

START = 1_900_000_000.0

EVENT = Facts(title="Dentist", start=START, end=START + 3600, all_day=False, calendar_id="cal-home",
              time_zone="America/Los_Angeles", notes="Bring card", url="https://example.invalid/visit",
              location="Main St", attendees=(), alarms=("relative:-900.0",), availability="0")


def found(facts=EVENT, *, writable=True, invitees=0, organizer=None):
    return Found(facts=facts, writable=writable, invitees=invitees, organizer_is_user=organizer,
                 recurring=False)


def refusal(facts=EVENT, *, title="Dentist", start=START, writable=True, invitees=0, expected=None,
            organizer=None, taken=False, notifies=True):
    # `expected` is the count the card stated; rules.py compares it with the event's own count.
    stated = invitees if expected is None else expected
    return rules.move_refusal(found(facts, writable=writable, invitees=invitees, organizer=organizer),
                              title=title, start=start, invitees=stated, start_taken=taken, notifies=notifies)


def test_move_plain_event_may_move():
    assert refusal() is None


def test_whitespace_is_how_the_backend_stores_titles():
    assert refusal(title="  Dentist ") is None
    assert rules.same_title("Den  tist\n", "Den tist")


def test_renamed_or_moved_event_is_not_the_one_asked_about():
    assert refusal(title="Dentist appt") is not None
    assert refusal(start=START + 60) is not None


def test_calendar_that_cannot_be_changed():
    assert "can't be changed" in refusal(writable=False)


def test_invitees_and_organizer_rules():
    assert refusal(invitees=3, organizer=True) is None
    assert "Only the organizer" in refusal(invitees=3, organizer=False)
    assert "Only the organizer" in refusal(invitees=0, organizer=False), "someone else's 1:1 invitation"
    assert "who organizes" in refusal(invitees=3, organizer=None)
    assert refusal(invitees=0, organizer=None) is None, "no invitees: no organizer needed"
    assert "changed" in refusal(invitees=4, expected=3, organizer=True)


def test_start_taken_and_all_day_and_unknown_start():
    assert "already starts" in refusal(taken=True)
    assert refusal(dataclasses.replace(EVENT, all_day=True)) is not None
    assert refusal(dataclasses.replace(EVENT, start=math.nan)) is not None, "an unknown start never matches"


def test_added_rule_invitees_a_calendar_may_not_tell_are_never_moved():
    assert refusal(invitees=3, organizer=True, notifies=True) is None
    message = refusal(invitees=3, organizer=True, notifies=False)
    assert "may not tell them" in message and "nothing was changed" in message
    assert refusal(invitees=0, notifies=False) is None
    # An unknown organizer is refused first, with its own words, whatever the calendar can tell.
    assert "who organizes" in refusal(invitees=3, organizer=None, notifies=False)


def test_new_end_keeps_the_length_unless_one_is_asked_for():
    assert rules.new_end(EVENT, 1_900_086_400, None) == 1_900_090_000
    assert rules.new_end(EVENT, 1_900_086_400, 30) == 1_900_088_200
    assert rules.new_end(dataclasses.replace(EVENT, end=START - 10), 100.0, None) == 100.0


NEW_START, NEW_END = 1_900_086_400.0, 1_900_090_000.0
MOVED = dataclasses.replace(EVENT, start=NEW_START, end=NEW_END)


def test_read_back_of_exactly_the_move_is_verified():
    assert rules.mismatch(EVENT, MOVED, NEW_START, NEW_END) is None


def test_read_back_with_any_other_change_names_the_field():
    changes = [("notes", dict(notes="")), ("URL", dict(url="<none>")), ("location", dict(location="Elm St")),
               ("time zone", dict(time_zone="floating")), ("attendees", dict(attendees=("mailto:a@example.invalid",))),
               ("alerts", dict(alarms=())), ("calendar", dict(calendar_id="cal-work")),
               ("availability", dict(availability="1")), ("title", dict(title="Dentist!")),
               ("all-day", dict(all_day=True))]
    for field, change in changes:
        after = dataclasses.replace(MOVED, **change)
        assert rules.mismatch(EVENT, after, NEW_START, NEW_END) == field
    wrong = dataclasses.replace(MOVED, start=NEW_START + 3600)
    assert "start" in rules.mismatch(EVENT, wrong, NEW_START, NEW_END)
    assert rules.mismatch(EVENT, dataclasses.replace(MOVED, end=NEW_END + 60), NEW_START, NEW_END) == "end"


def cancel(facts=EVENT, *, invitees=0, expected=None, organizer=None, writable=True, notifies=True):
    stated = invitees if expected is None else expected
    return rules.cancel_refusal(found(facts, writable=writable, invitees=invitees, organizer=organizer),
                                title="Dentist", start=START, invitees=stated, notifies=notifies)


def test_cancel_rules():
    assert cancel() is None
    assert cancel(dataclasses.replace(EVENT, all_day=True)) is None, "an all-day event may be cancelled"
    assert cancel(dataclasses.replace(EVENT, start=math.nan)) is not None
    assert cancel(writable=False) is not None
    assert cancel(invitees=2, organizer=True) is None
    assert "Only the organizer can cancel" in cancel(invitees=2, organizer=False)
    assert "Only the organizer can cancel" in cancel(invitees=0, organizer=False)
    assert "who organizes" in cancel(invitees=2, organizer=None)
    assert "changed" in cancel(invitees=3, expected=2, organizer=True)
    assert "may not tell them" in cancel(invitees=2, organizer=True, notifies=False)


def delete(*, invitees=0, organizer=None, writable=True):
    return rules.delete_refusal(found(writable=writable, invitees=invitees, organizer=organizer))


def test_delete_rules():
    assert delete() is None and delete(organizer=True) is None, "the user's own event with nobody invited"
    assert "can't be changed" in delete(writable=False)
    assert "Only the organizer can delete" in delete(organizer=False)
    assert "invitees" in delete(invitees=1, organizer=True), "invitees would be notified without having been told"
    assert delete(invitees=1, organizer=None) is not None


# Where rules.py answers differently from Swift (reported to the owner of rules.py):

def test_difference_delete_with_invitees_and_unknown_organizer_gives_the_organizer_words():
    """Swift says the event has invitees; rules.py checks the organizer first and says Calendar doesn't
    say who organizes it. Both refuse; only the sentence differs."""
    message = delete(invitees=1, organizer=None)
    assert "who organizes" in message and "invitees" not in message


def test_an_endless_length_becomes_zero():
    endless = dataclasses.replace(EVENT, end=math.inf)
    assert rules.new_end(endless, 100.0, None) == 100.0
