"""Microsoft contacts through Graph (service/providers/contacts/microsoft.py), against the address
book in tests/fakes/microsoft.py. Everything is invented."""
from __future__ import annotations

import asyncio
import copy
import json

import httpx
import pytest

from service.providers.contacts import microsoft as contacts
from service.providers.contacts.base import ContactsError
from service.providers.mail import accounts
from tests.fakes import microsoft as fake
from tests.fakes.microsoft import ME, contact


@pytest.fixture
def box(monkeypatch, tmp_path):
    made = fake.install(monkeypatch, tmp_path)
    fake.connect(made, "contacts")
    made.contacts = {"C1": contact(
        "C1", displayName="Dana R. (work)", givenName="Dana", middleName="Q", surname="Reyes", nickName="Dee",
        companyName="Acme", birthday="1990-05-17T11:59:00Z", spouseName="Anna Reyes", children=["Mia", "Leo"],
        manager="Kim Ray", mobilePhone="+1 555 010 0100", homePhones=["555 010 0101"], businessPhones=["555 010 0102"],
        emailAddresses=[{"name": "Dana at home", "address": "Dana@Example.org"},
                        {"name": "Dana at work", "address": "dana@work.example"}])}
    return made


def run(coro):
    return asyncio.run(coro)


def source():
    [found] = contacts.sources()
    return found


def patches(box):
    return [json.loads(r.content) for r in box.requests if r.method == "PATCH"]


def test_reading_everyone(box):
    box.contacts["C2"] = contact("C2", companyName="Sprouts")
    box.contacts["C3"] = contact("C3")
    box.contacts["bad/id"] = contact("bad/id", displayName="Evil")
    box.contacts["C4"] = contact("C4", displayName="Lee\r\nBcc: x", birthday="not a date", homePhones=None,
                                 emailAddresses=[{"address": "not one"}, {"address": None}, "x"])
    box.page = 2
    made = source()
    assert (made.id, made.title, made.writable) == (f"microsoft:{ME}", f"Microsoft ({ME})", True)
    people = run(made.read())
    assert [p.name for p in people] == ["Dana Reyes", "Lee Bcc: x", "Sprouts"]
    dana = people[0]
    assert (dana.given, dana.middle, dana.family, dana.nicknames, dana.organization, dana.birthday) == (
        "Dana", "Q", "Reyes", ["Dee"], "Acme", "05-17")
    assert dana.phones == ["+1 555 010 0100", "555 010 0101", "555 010 0102"]
    assert dana.emails == ["Dana@Example.org", "dana@work.example"] and dana.writable
    assert dana.relations == ["Spouse: Anna Reyes", "Child: Mia", "Child: Leo", "Manager: Kim Ray"]


def test_adding_an_address_keeps_every_detail_of_the_others(box):
    before = copy.deepcopy(box.contacts["C1"])
    made = source()
    [dana] = run(made.read())
    run(made.add_email(dana, "dana@new.example"))
    assert patches(box) == [{"displayName": "Dana R. (work)", "emailAddresses": [
        *before["emailAddresses"], {"address": "dana@new.example"}]}]
    after = box.contacts["C1"]
    changed = {k for k in after if after[k] != before[k]}
    assert changed == {"emailAddresses", "changeKey", "@odata.etag"}


@pytest.mark.parametrize("held, change", [
    ({"mobilePhone": None}, {"mobilePhone": "555 010 0199"}),
    ({}, {"homePhones": ["555 010 0101", "555 010 0199"]}),
    ({"homePhones": ["555 010 0101", "555 010 0103"]}, {"businessPhones": ["555 010 0102", "555 010 0199"]})])
def test_adding_a_number_keeps_every_other_number(box, held, change):
    box.contacts["C1"].update(held)
    before = copy.deepcopy(box.contacts["C1"])
    made = source()
    [dana] = run(made.read())
    run(made.add_phone(dana, "555 010 0199"))
    assert patches(box) == [{**change, "displayName": "Dana R. (work)"}]
    assert {k for k in before if box.contacts["C1"][k] != before[k]} == {*change, "changeKey", "@odata.etag"}


def test_what_is_there_already_is_not_added_again(box):
    made = source()
    [dana] = run(made.read())
    run(made.add_phone(dana, "(555) 010-0102"))
    run(made.add_email(dana, "DANA@example.ORG"))
    assert patches(box) == []


def test_a_full_card_is_left_alone(box):
    box.contacts["C1"].update(homePhones=["1111", "2222"], businessPhones=["3333", "4444"])
    box.contacts["C1"]["emailAddresses"].append({"name": "x", "address": "x@example.org"})
    made = source()
    [dana] = run(made.read())
    for call in (made.add_phone(dana, "555 010 0199"), made.add_email(dana, "y@example.org")):
        with pytest.raises(ContactsError, match="no room"):
            run(call)
    assert patches(box) == []


def test_a_card_changed_elsewhere_is_not_overwritten(box):
    made = source()
    [dana] = run(made.read())
    fake.stamp(box.contacts["C1"], "newer")
    with pytest.raises(ContactsError) as caught:
        run(made.add_email(dana, "dana@new.example"))
    assert caught.value.kind == "conflict" and patches(box) == []
    [dana] = run(made.read())                                   # and between the look and the change
    real, box.fail["PATCH /me/contacts/C1"] = box.contacts["C1"], lambda: fake.error(412)
    with pytest.raises(ContactsError) as caught:
        run(made.add_email(dana, "dana@new.example"))
    assert caught.value.kind == "conflict" and len(real["emailAddresses"]) == 2
    assert [r.headers["if-match"] for r in box.requests if r.method == "PATCH"] == ['W/"newer"']


@pytest.mark.parametrize("odd", [None, "x", [1], {}])
def test_a_list_that_cannot_be_read_is_never_replaced(box, odd):
    made = source()
    [dana] = run(made.read())
    box.contacts["C1"].update(emailAddresses=odd, homePhones=odd)
    for call in (made.add_email(dana, "dana@new.example"), made.add_phone(dana, "555 010 0199")):
        with pytest.raises(ContactsError):
            run(call)
    assert patches(box) == []


def test_an_entry_microsoft_dropped_is_said(box):
    made = source()
    [dana] = run(made.read())
    box.fail["PATCH /me/contacts/C1"] = lambda: httpx.Response(200, json=contact(
        "C1", emailAddresses=[{"address": "dana@new.example"}]))
    with pytest.raises(ContactsError, match="Check the contact"):
        run(made.add_email(dana, "dana@new.example"))


def test_a_new_card(box):
    made = source()
    person = run(made.create("Lee  van Dam"))
    assert (person.name, person.given, person.family, person.source) == ("Lee van Dam", "Lee", "van Dam", made.id)
    assert json.loads(box.requests[-1].content)["displayName"] == "Lee  van Dam"
    run(made.add_phone(person, "555 010 0199"))
    assert box.contacts[person.uid]["mobilePhone"] == "555 010 0199"
    for call in (made.create(" "), made.add_phone(person, "abc"), made.add_email(person, "no")):
        with pytest.raises(ContactsError):
            run(call)


def test_read_only_until_the_person_allowed_more(box):
    fake.connect(box, "send")
    made = source()
    [dana] = run(made.read())
    assert not made.writable and not dana.writable
    for call in (made.create("Lee"), made.add_phone(dana, "555 010 0199"), made.add_email(dana, "a@example.org")):
        with pytest.raises(ContactsError) as caught:
            run(call)
        assert caught.value.kind == "scope_missing"
    assert all(r.method == "GET" for r in box.requests if r.url.host == "graph.microsoft.com")


def test_no_source_without_the_permission_the_account_or_a_client_id(box):
    account = accounts.own()[ME]
    account.detail["scopes"] = ["Mail.Read"]
    accounts.save(account, fake.OLD)
    assert contacts.sources() == []
    with pytest.raises(ContactsError) as caught:
        run(contacts.MicrosoftSource(ME).read())
    assert caught.value.kind == "scope_missing"
    fake.connect(box, "contacts")
    box.client_path.unlink()
    assert contacts.sources() == [] and box.requests == []


@pytest.mark.parametrize("status, kind", [(401, "signin_expired"), (403, "forbidden"), (404, "not_found"),
                                          (409, "conflict"), (429, "rate_limited"), (500, "unreachable")])
def test_errors_are_our_own_sentences(box, status, kind):
    box.fail["GET /me/contacts"] = lambda: fake.error(status)
    with pytest.raises(ContactsError) as caught:
        run(source().read())
    assert caught.value.kind == kind
    fake.clean(str(caught.value))


def test_a_change_is_asked_once_and_says_when_it_is_unsure(box):
    made = source()
    [dana] = run(made.read())

    def lost():
        raise httpx.ReadTimeout("invented")
    box.fail["PATCH /me/contacts/C1"] = lost
    with pytest.raises(ContactsError, match="Check the contact"):
        run(made.add_phone(dana, "555 010 0199"))
    assert sum(r.method == "PATCH" for r in box.requests) == 1


def test_a_locked_keyring_is_said(box):
    box.keyring.problem = box.keyring.SecretsLocked("Your keyring is locked.")
    with pytest.raises(ContactsError, match="keyring is locked"):
        run(source().read())


def test_the_account_feeds_contacts_sync_and_can_be_turned_off(box, monkeypatch, tmp_path):
    from service import gmail_source, paths
    from service.providers.contacts import sync
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path)
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: {})
    monkeypatch.setattr(sync, "_instances", {})
    mine = f"microsoft:{ME}"
    assert [s.id for s in sync.sources()] == ["harbor", mine]
    assert [p.name for p in run(sync.sources()[1].read())] == ["Dana Reyes"]
    sync.set_enabled(mine, False)
    assert [s.id for s in sync.sources()] == ["harbor"]
    assert json.loads(sync.config_path().read_text())["sources"][mine] == {"kind": "microsoft", "enabled": False}
    sync.set_enabled(mine, True)
    assert [s.id for s in sync.sources()] == ["harbor", mine]
    fake_path = tmp_path / "no_client.json"
    from service.providers import microsoft
    monkeypatch.setattr(microsoft, "CLIENT_PATH", fake_path)          # a build that can't sign in
    assert [s.id for s in sync.sources()] == ["harbor"]
