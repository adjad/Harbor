"""Google contacts through the People API (service/providers/contacts/google.py), against a handler
standing in for people.googleapis.com. Tokens come from a stand-in for service/gmail_source."""
from __future__ import annotations

import asyncio
import contextlib
import json

import httpx
import pytest

from service import gmail_source
from service.providers.contacts import google
from service.providers.contacts.base import ContactsError

RO = "https://www.googleapis.com/auth/contacts.readonly"
RW = "https://www.googleapis.com/auth/contacts"
ADDRESS = "me@example.org"
TOKEN = "access-token-for-tests-only"


def person(n: int, given: str, family: str = "", **extra) -> dict:
    return {"resourceName": f"people/c{n}", "etag": f"etag{n}",
            "names": [{"givenName": given, "familyName": family, "metadata": {"primary": True}}], **extra}


class FakePeople:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.people = {f"people/c{i}": person(i, f"P{i}", "Test", phoneNumbers=[{"value": f"555 010{i:02d}"}])
                       for i in range(1, 6)}
        self.version = 1
        self.expired = False
        self.fail: dict[str, tuple[int, dict]] = {}
        self.page = 3
        self.deleted: list[str] = []

    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.url.host != "people.googleapis.com":
            return httpx.Response(200, json={"access_token": TOKEN})
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        key = f"{request.method} {path}"
        if key in self.fail:
            status, body = self.fail.pop(key)
            return httpx.Response(status, json=body, headers={"Retry-After": "90"})
        q = request.url.params
        if path == "/v1/people/me/connections":
            if q.get("syncToken") and self.expired:
                return httpx.Response(400, json={"error": {"code": 400, "status": "FAILED_PRECONDITION",
                                                           "message": "Sync token is expired.",
                                                           "details": [{"reason": "EXPIRED_SYNC_TOKEN"}]}})
            if q.get("syncToken"):
                since = int(q["syncToken"].removeprefix("sync"))
                items = [dict(p) for p in self.people.values() if p.get("_v", 0) > since]
                items += [{"resourceName": r, "metadata": {"deleted": True}} for r in self.deleted]
                for item in items:
                    item.pop("_v", None)
                return httpx.Response(200, json={"connections": items, "nextSyncToken": f"sync{self.version}"})
            ordered = list(self.people.values())
            start = int(q.get("pageToken") or 0)
            chunk = [{k: v for k, v in p.items() if k != "_v"} for p in ordered[start:start + self.page]]
            body = {"connections": chunk, "totalPeople": len(ordered)}
            if start + self.page < len(ordered):
                body["nextPageToken"] = str(start + self.page)
            else:
                body["nextSyncToken"] = f"sync{self.version}"
            return httpx.Response(200, json=body)
        if request.method == "POST" and path == "/v1/people:createContact":
            body = json.loads(request.content)
            n = 100 + len(self.people)
            new = person(n, body["names"][0]["givenName"], body["names"][0].get("familyName", ""))
            self.people[new["resourceName"]] = new
            return httpx.Response(200, json=new)
        if request.method == "GET" and path.startswith("/v1/people/c"):
            found = self.people.get(path.removeprefix("/v1/"))
            return httpx.Response(200, json=found) if found else httpx.Response(404, json={})
        if request.method == "PATCH" and path.endswith(":updateContact"):
            resource = path.removeprefix("/v1/").removesuffix(":updateContact")
            body = json.loads(request.content)
            current = self.people[resource]
            if body.get("etag") != current["etag"]:
                return httpx.Response(400, json={"error": {"status": "FAILED_PRECONDITION", "message": "etag"}})
            field = q["updatePersonFields"]
            current[field] = body[field]
            current["etag"] += "x"
            return httpx.Response(200, json=current)
        return httpx.Response(404, json={})


@pytest.fixture
def api(monkeypatch):
    scopes = {"value": {RO}}

    @contextlib.contextmanager
    def bound(account):
        assert account == ADDRESS
        yield

    async def access_token(http):
        return TOKEN

    monkeypatch.setattr(gmail_source, "bound_account", bound)
    monkeypatch.setattr(gmail_source, "access_token", access_token)
    monkeypatch.setattr(gmail_source, "granted_scopes", lambda account, item=None: set(scopes["value"]))
    fakeapi = FakePeople()
    fakeapi.scopes = scopes
    return fakeapi


def make(api):
    return google.GoogleSource(ADDRESS, transport=api.transport())


def run(coro):
    return asyncio.run(coro)


def test_full_read_pages_through_everyone_with_the_documented_parameters(api):
    people = run(make(api).read())
    assert [p.uid for p in people] == [f"people/c{i}" for i in range(1, 6)]
    calls = [r for r in api.requests if r.url.path == "/v1/people/me/connections"]
    assert len(calls) == 2
    first = calls[0].url.params
    assert first["pageSize"] == "1000" and first["requestSyncToken"] == "true" and "syncToken" not in first
    assert first["personFields"] == "names,phoneNumbers,emailAddresses,birthdays,relations,nicknames,organizations"
    assert calls[1].url.params["pageToken"] == "3"


def test_every_field_is_read_the_way_the_mac_reads_it(api):
    api.people = {"people/c9": person(9, "Dana", "Reyes", **{
        "names": [{"givenName": "Dana", "familyName": "Reyes", "middleName": "Q", "metadata": {"primary": True}}],
        "phoneNumbers": [{"value": "+1 555 010 0100"}, {"value": "no digits"}],
        "emailAddresses": [{"value": "Dana@Example.org"}, {"value": "not an address"}],
        "birthdays": [{"text": "May"}, {"date": {"month": 5, "day": 17}}],
        "relations": [{"person": "Anna Reyes", "type": "spouse", "formattedType": "Spouse"},
                      {"person": "Mia", "type": "mother"}],
        "nicknames": [{"value": "Dee"}], "organizations": [{"name": "Acme"}]})}
    [p] = run(make(api).read())
    assert (p.name, p.given, p.middle, p.family) == ("Dana Reyes", "Dana", "Q", "Reyes")
    assert p.phones == ["+1 555 010 0100"] and p.emails == ["Dana@Example.org"]
    assert p.birthday == "05-17" and p.nicknames == ["Dee"] and p.organization == "Acme"
    assert p.relations == ["Spouse: Anna Reyes", "Mother: Mia"] and not p.writable


def test_a_birthday_with_a_year_and_a_bad_one(api):
    api.people = {"people/c1": person(1, "A", birthdays=[{"date": {"year": 1990, "month": 2, "day": 30}}]),
                  "people/c2": person(2, "B", birthdays=[{"date": {"year": 1990, "month": 2, "day": 28}}]),
                  "people/c3": person(3, "C", birthdays=[{"date": {"month": "5", "day": 1}}])}
    assert [p.birthday for p in run(make(api).read())] == ["", "02-28", ""]


def test_a_person_with_only_a_nickname_or_organization_keeps_a_name(api):
    api.people = {"people/c1": {"resourceName": "people/c1", "nicknames": [{"value": "Moe"}]},
                  "people/c2": {"resourceName": "people/c2", "organizations": [{"name": "Sprouts"}]},
                  "people/c3": {"resourceName": "people/c3"}, "../evil": {"resourceName": "../evil"}}
    assert [p.name for p in run(make(api).read())] == ["Moe", "Sprouts"]


def test_the_next_read_sends_the_sync_token_and_applies_only_the_changes(api):
    src = make(api)
    run(src.read())
    api.version += 1
    api.people["people/c2"] = {**person(2, "Renamed", "Two"), "_v": 2}
    api.people["people/c7"] = {**person(7, "New", "Seven"), "_v": 2}
    del api.people["people/c5"]
    api.deleted = ["people/c5"]
    api.requests.clear()
    people = run(src.read())
    assert [p.name for p in people] == ["New Seven", "P1 Test", "P3 Test", "P4 Test", "Renamed Two"]
    [call] = [r for r in api.requests if r.url.path == "/v1/people/me/connections"]
    assert call.url.params["syncToken"] == "sync1" and call.url.params["requestSyncToken"] == "true"
    assert call.url.params["personFields"].startswith("names,")


def test_an_expired_sync_token_is_a_full_read_again(api):
    src = make(api)
    run(src.read())
    api.expired = True
    api.version = 4
    del api.people["people/c1"]
    api.requests.clear()
    people = run(src.read())
    assert [p.uid for p in people] == [f"people/c{i}" for i in range(2, 6)]
    tokens = [r.url.params.get("syncToken") for r in api.requests if r.url.path == "/v1/people/me/connections"]
    assert tokens[0] == "sync1" and tokens[1:] == [None, None]
    api.expired = False
    api.requests.clear()
    run(src.read())
    assert [r.url.params["syncToken"] for r in api.requests] == ["sync4"]


def test_a_failed_read_keeps_what_was_read_before(api):
    src = make(api)
    run(src.read())
    api.fail["GET /v1/people/me/connections"] = (500, {})
    with pytest.raises(ContactsError):
        run(src.read())
    assert len(run(src.read())) == 5


def test_without_a_contacts_scope_nothing_is_asked(api):
    api.scopes["value"] = {"https://www.googleapis.com/auth/gmail.readonly"}
    src = make(api)
    with pytest.raises(ContactsError) as exc:
        run(src.read())
    assert exc.value.kind == "scope_missing" and api.requests == [] and not src.writable


def test_writes_need_the_full_contacts_scope(api):
    src = make(api)
    [first, *_] = run(src.read())
    assert not src.writable
    for call in (src.create("New Person"), src.add_phone(first, "555 0100"), src.add_email(first, "a@example.org")):
        with pytest.raises(ContactsError) as exc:
            run(call)
        assert exc.value.kind == "scope_missing"
    assert not [r for r in api.requests if r.method != "GET"]
    api.scopes["value"] = {RW}
    assert src.writable and run(src.read())[0].writable


def test_create_and_add_use_the_etag_and_name_the_one_field(api):
    api.scopes["value"] = {RW}
    src = make(api)
    created = run(src.create("Eve Ito"))
    assert created.name == "Eve Ito" and created.writable
    post = [r for r in api.requests if r.method == "POST"][0]
    assert json.loads(post.content) == {"names": [{"givenName": "Eve", "familyName": "Ito"}]}
    [first] = [p for p in run(src.read()) if p.uid == "people/c1"]
    api.requests.clear()
    run(src.add_phone(first, "+1 555 010 9999"))
    patch = [r for r in api.requests if r.method == "PATCH"][0]
    body = json.loads(patch.content)
    assert patch.url.params["updatePersonFields"] == "phoneNumbers" and body["etag"] == first.etag
    assert [e["value"] for e in body["phoneNumbers"]] == ["555 01001", "+1 555 010 9999"]
    assert api.people[first.uid]["phoneNumbers"][-1]["value"] == "+1 555 010 9999"


def test_adding_keeps_every_detail_the_card_had_and_copies_none_from_the_profile(api):
    """Google replaces the whole field, so anything left out of the request is lost."""
    api.scopes["value"] = {RW}
    card = {"source": {"type": "CONTACT", "id": "c1"}}
    api.people["people/c1"]["emailAddresses"] = [
        {"value": "work@example.org", "type": "Invented label", "formattedType": "Invented label",
         "displayName": "Pat at work", "metadata": card},
        {"value": "own@example.org", "metadata": {"source": {"type": "PROFILE", "id": "9"}}},
        *({"value": f"a{i}@example.org", "metadata": card} for i in range(40))]
    src = make(api)
    [first] = [p for p in run(src.read()) if p.uid == "people/c1"]
    api.requests.clear()
    run(src.add_email(first, "own@example.org"))
    assert not [r for r in api.requests if r.method == "PATCH"], "already known, from the profile"
    run(src.add_email(first, "new@example.org"))
    sent = json.loads([r for r in api.requests if r.method == "PATCH"][0].content)["emailAddresses"]
    assert sent == [{"value": "work@example.org", "type": "Invented label", "displayName": "Pat at work"},
                    *({"value": f"a{i}@example.org"} for i in range(40)),
                    {"value": "new@example.org", "type": "other"}]


def test_a_changed_contact_is_a_conflict_not_an_overwrite(api):
    api.scopes["value"] = {RW}
    src = make(api)
    [first, *_] = run(src.read())
    api.people[first.uid]["etag"] = "someone-else"
    api.requests.clear()
    with pytest.raises(ContactsError) as exc:
        run(src.add_email(first, "a@example.org"))
    assert exc.value.kind == "conflict" and not [r for r in api.requests if r.method == "PATCH"]
    [first, *_] = [p for p in run(src.read()) if p.uid == first.uid]
    api.fail[f"PATCH /v1/{first.uid}:updateContact"] = (400, {"error": {"status": "FAILED_PRECONDITION"}})
    with pytest.raises(ContactsError) as exc:
        run(src.add_email(first, "a@example.org"))
    assert exc.value.kind == "conflict"


def test_adding_what_is_there_changes_nothing_and_odd_ids_are_refused(api):
    api.scopes["value"] = {RW}
    src = make(api)
    [first, *_] = run(src.read())
    api.requests.clear()
    run(src.add_phone(first, "555 01001"))
    assert not [r for r in api.requests if r.method == "PATCH"]
    first.uid = "people/../../v1/other"
    with pytest.raises(ContactsError):
        run(src.add_phone(first, "555 0100"))


@pytest.mark.parametrize("status, kind", [(401, "signin_expired"), (403, "scope_missing"), (404, "not_found"),
                                          (429, "rate_limited"), (500, "unreachable"), (409, "conflict"),
                                          (400, "invalid")])
def test_each_status_is_one_of_our_sentences(api, status, kind):
    api.fail["GET /v1/people/me/connections"] = (status, {"error": {"message": f"secret {TOKEN} detail"}})
    with pytest.raises(ContactsError) as exc:
        run(make(api).read())
    assert exc.value.kind == kind and TOKEN not in str(exc.value) and "secret" not in str(exc.value)
    assert (exc.value.retry_after == 90) == (kind == "rate_limited")


def test_sign_in_problems_from_the_token_layer_are_ours(api, monkeypatch):
    async def expired(http):
        raise gmail_source.GmailError("Google sign-in expired; reconnect this account in Settings ▸ Privacy")

    async def other(http):
        raise gmail_source.GmailError("refresh_token=abc")
    monkeypatch.setattr(gmail_source, "access_token", expired)
    with pytest.raises(ContactsError) as exc:
        run(make(api).read())
    assert exc.value.kind == "signin_expired" and "Settings" not in str(exc.value)
    monkeypatch.setattr(gmail_source, "access_token", other)
    with pytest.raises(ContactsError) as exc:
        run(make(api).read())
    assert "abc" not in str(exc.value)


def test_a_hostile_response_is_bounded_and_never_trusted(api, monkeypatch):
    class Big(FakePeople):
        def handle(self, request):
            if request.url.host == "people.googleapis.com":
                return httpx.Response(200, content=b"x" * 5000)
            return super().handle(request)
    monkeypatch.setattr(google, "MAX_BODY", 1000)
    with pytest.raises(ContactsError) as exc:
        run(google.GoogleSource(ADDRESS, transport=Big().transport()).read())
    assert exc.value.kind == "too_large"
    api.people = {"people/c1": {"resourceName": "people/c1", "names": "nope", "phoneNumbers": [1, None, "x"],
                                "emailAddresses": {"a": 1}, "birthdays": [[]], "relations": [{"person": 5}]},
                  "people/c2": person(2, "Eve\r\nBcc: x@example.org", "Ito")}
    names = [p.name for p in run(make(api).read())]
    assert names == ["Eve Bcc: x@example.org Ito"]
