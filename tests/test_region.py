"""Numbers and dates written the local way are read for the person's own country."""
from datetime import date

import pytest

from service import region
from service.school_hosts import is_school_domain


@pytest.fixture
def here(monkeypatch):
    def put(code):
        for name in ("HARBOR_REGION", "LC_ALL", "LC_CTYPE", "LANG"):
            monkeypatch.delenv(name, raising=False)
        if code:
            monkeypatch.setenv("HARBOR_REGION", code)
    return put


@pytest.mark.parametrize("code,saved,full", [
    ("US", "(555) 010-0142", "+1 555 010 0142"), ("", "(555) 010-0142", "+1 555 010 0142"),
    ("CA", "1 555 010 0142", "+1 555 010 0142"), ("IN", "98765 43210", "+91 98765 43210"),
    ("IN", "098765 43210", "+91 98765 43210"), ("IN", "91987 65432", "+91 91987 65432"),
    ("IN", "919876543210", "+91 98765 43210"), ("GB", "07946 095812", "+44 7946 095812"),
    ("FR", "06 12 34 56 78", "+33 6 12 34 56 78"), ("FR", "33612345678", "+33 6 12 34 56 78"),
    ("IT", "06 1234 5678", "+39 06 1234 5678"), ("BR", "55 98765 4321", "+55 55 98765 4321"),
    ("DE", "0151 23456789", "+49 151 23456789"), ("GB", "0044 7946 095812", "+44 7946 095812"),
])
def test_a_number_saved_without_its_country_code_is_the_same_number(here, code, saved, full):
    here(code)
    assert region.phone_key(saved) == region.phone_key(full)


def test_numbers_of_other_countries_and_short_codes_are_left_alone(here):
    here("IN")
    assert region.phone_key("+1 555 010 0142") == "15550100142"
    assert region.phone_key("56767") == "56767"
    here("KE")                                       # a region Harbor has no code for guesses none
    assert region.phone_key("712 345 6789") == "7123456789"
    here("GB")
    assert region.phone_key("Pat@Example.com ") == "pat@example.com"


def test_every_phone_key_is_the_same_rule(here):
    from service.providers.contacts.base import normalize_handle
    from service.tools.imessage_tools import _norm_handle
    here("IN")
    assert normalize_handle("98765 43210") == _norm_handle("98765 43210") == "919876543210"


def test_the_swift_table_is_the_same_table():
    import pathlib
    import re
    source = (pathlib.Path(__file__).resolve().parents[1] / "app/Sources/HarborApp/ContactsReader.swift").read_text()
    table = source.split("static let callingCodes", 1)[1].split("\n    ]", 1)[0]
    assert dict(re.findall(r'"([A-Z]{2})": "(\d+)"', table)) == region.CALLING_CODES


def test_a_text_card_survives_a_contact_saved_the_local_way(here):
    from service.proactive.cycle import resolve_handle
    here("IN")
    item = {"handle": "+919876543210", "ref": {"label": "Asha Rao"}}
    found = lambda name: [{"name": "Asha Rao", "handles": ["98765 43210"]}]  # noqa: E731
    assert resolve_handle(item, find_contacts=found) == "+919876543210"
    here("US")
    assert resolve_handle(item, find_contacts=found) is None


def test_a_number_typed_the_local_way_was_typed(here):
    from service.tools import self_send
    here("IN")
    self_send.begin_turn("text 98765 43210 that I'm late") if hasattr(self_send, "begin_turn") else \
        self_send._turn_text.set("text 98765 43210 that I'm late")
    assert self_send.typed_this_turn("+919876543210")
    assert not self_send.typed_this_turn("+919876543211")
    self_send._turn_text.set("")


@pytest.mark.parametrize("code,text,day", [
    ("US", "free on 3/4?", date(2026, 3, 4)), ("", "free on 3/4?", date(2026, 3, 4)),
    ("GB", "free on 3/4?", date(2026, 4, 3)), ("IN", "free on 3/4?", date(2026, 4, 3)),
    ("US", "free on 25/12?", date(2026, 12, 25)), ("GB", "free on 12/25?", date(2026, 12, 25)),
    ("US", "free on 13/13?", None),
])
def test_the_delegate_reads_slash_dates_the_owners_way(here, code, text, day):
    from service.delegate.parse import find_day
    here(code)
    assert find_day(text, date(2026, 2, 1))[0] == day


@pytest.mark.parametrize("host,ok", [
    ("example.edu", True), ("cs.example.ac.uk", True), ("example.ac.in", True), ("example.edu.au", True),
    ("example.kent.sch.uk", True), ("district.k12.or.us", True), ("ac.uk", False), ("edu.au", False),
    ("example.ac.com", False), ("notedu.com", False), ("example.edu.evil.net", False), ("", False),
])
def test_schools_in_any_country(host, ok):
    assert is_school_domain(host) is ok


def test_school_mail_from_outside_the_us_is_school_mail():
    from service.proactive.sources import _school_sender
    assert _school_sender({"sender": "Registry", "sender_address": "registry@example.ac.uk"})
    assert not _school_sender({"sender": "Shop", "sender_address": "hi@example.co.uk"})


def test_mail_that_names_no_sender_groups_by_company_for_any_company():
    from service.assistant import brief
    a = {"sender": "orders@gadgethub.example", "sender_address": "orders@gadgethub.example", "subject": "Your GadgetHub receipt"}
    b = {"sender": "", "sender_address": "no-reply@gadgethub.example", "subject": "Welcome"}
    assert brief._mail_group(a, 0) == brief._mail_group(b, 1) == "gadgethub.example"
    assert brief._mail_source(a) == "GadgetHub" and brief._mail_source(b) == "gadgethub"
    named = {**a, "sender": "Gadget Orders"}
    assert brief._mail_group(named, 0) == "orders@gadgethub.example"
    friends = [{"sender": x, "sender_address": x, "subject": ""} for x in ("ann@gmail.com", "bob@gmail.com")]
    assert brief._mail_group(friends[0], 0) != brief._mail_group(friends[1], 1)


@pytest.mark.parametrize("code", ["GB", "IN", "FR", "AU"])
def test_a_us_number_saved_with_its_one_stays_a_us_number_abroad(here, code):
    here(code)
    for saved in ("1-415-555-0123", "1 (415) 555-0123", "14155550123"):
        assert region.phone_key(saved) == region.phone_key("+1 415 555 0123") == "14155550123"


def test_an_eleven_digit_national_number_is_not_taken_for_a_us_one(here):
    here("CN")
    assert region.phone_key("138 5550 0123") == "8613855500123"
    here("BR")
    assert region.phone_key("11 98765 4321") == "5511987654321"
    here("GB")                                       # not written the North American way
    assert region.phone_key("1 123 555 0123") == "4411235550123"


def test_a_longer_typed_number_does_not_vouch_for_a_shorter_one(here):
    from service.tools import self_send
    here("IN")
    try:
        self_send._turn_text.set("text 1298765432109 that I'm late")
        assert not self_send.typed_this_turn("+919876543210")
        self_send._turn_text.set("ask 98765 43210 and 020 5550 0142")
        assert self_send.typed_this_turn("+919876543210")
        here("GB")
        self_send._turn_text.set("text 07946 095812 now")
        assert self_send.typed_this_turn("+447946095812")
        assert not self_send.typed_this_turn("+44794609581")
    finally:
        self_send._turn_text.set("")
