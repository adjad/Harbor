"""Google contacts through the People API, with the Google sign-in Harbor already holds.

The tokens come from service/gmail_source.py (`bound_account`, `access_token`): this file never
sees a refresh token. Reading needs the contacts.readonly or contacts scope; creating a card and
adding a number or an address need the account to have granted https://www.googleapis.com/auth/contacts.
Until then the account is read only and Harbor's own cards are where new contacts go.

A first read pages through every connection (1000 a page) and keeps the sync token Google returns
on the last page. Later reads send it and change only what Google reports; when Google says the
token has expired (after about a week) the next read is a full one. What was read is kept in
memory only, so a restart reads everything again.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import re
import threading

import httpx

from service.providers.contacts.base import (ContactSource, ContactsError, Person, clean_address, clean_phone,
                                             clean_text, normalize_handle, read_body)

BASE = "https://people.googleapis.com/v1"
READ_SCOPES = ("https://www.googleapis.com/auth/contacts.readonly", "https://www.googleapis.com/auth/contacts")
WRITE_SCOPE = "https://www.googleapis.com/auth/contacts"
FIELDS = "names,phoneNumbers,emailAddresses,birthdays,relations,nicknames,organizations"
MAX_PAGES = 60
MAX_BODY = 16 * 1024 * 1024
_RESOURCE = re.compile(r"people/[A-Za-z0-9_-]{1,64}")


def _json(body: bytes) -> dict:
    try:
        value = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeError):
        raise ContactsError("Google's answer wasn't something Harbor could read.", "invalid") from None
    return value if isinstance(value, dict) else {}


def _reason(body: bytes) -> str:
    """Google's own status and reason words for an error (never shown), upper case."""
    try:
        error = _json(body).get("error")
    except ContactsError:
        return ""
    if not isinstance(error, dict):
        return ""
    words = [str(error.get("status") or ""), str(error.get("message") or "")]
    for detail in error.get("details") or []:
        if isinstance(detail, dict):
            words.append(str(detail.get("reason") or ""))
    return " ".join(words).upper()


def _month_day(entry) -> str:
    date = entry.get("date") if isinstance(entry, dict) else None
    if not isinstance(date, dict):
        return ""
    month, day = date.get("month"), date.get("day")
    if type(month) is not int or type(day) is not int:
        return ""
    try:
        datetime.date(2000, month, day)
    except ValueError:
        return ""
    return f"{month:02d}-{day:02d}"


def _values(item: dict, key: str) -> list[dict]:
    value = item.get(key)
    return [v for v in value if isinstance(v, dict)][:30] if isinstance(value, list) else []


_ENTRY_KEYS = ("value", "type", "displayName")     # what Google lets a client write in a number or address


def _on_card(entry: dict) -> bool:
    """Whether a number or address is the contact card's own, not the person's Google profile's."""
    meta = entry.get("metadata")
    source = meta.get("source") if isinstance(meta, dict) else None
    return not isinstance(source, dict) or source.get("type", "CONTACT") == "CONTACT"


def _label(entry: dict) -> str:
    text = clean_text(entry.get("formattedType") or entry.get("type") or "", 40)
    return text.replace("_", " ").title() if text.islower() else text


def person_from(item: dict, source: str, writable: bool) -> Person | None:
    """One People API resource as a Person, or None when it is not a usable person."""
    resource = item.get("resourceName")
    if not isinstance(resource, str) or not _RESOURCE.fullmatch(resource):
        return None
    names = _values(item, "names")
    primary = next((n for n in names if isinstance(n.get("metadata"), dict) and n["metadata"].get("primary")),
                   names[0] if names else {})
    person = Person(uid=resource, source=source, name="", given=clean_text(primary.get("givenName"), 100),
                    middle=clean_text(primary.get("middleName"), 100),
                    family=clean_text(primary.get("familyName"), 100),
                    etag=str(item.get("etag") or "")[:200], writable=writable)
    for entry in _values(item, "phoneNumbers"):
        number = clean_text(entry.get("value"), 64)
        if any(c.isdigit() for c in number) and number not in person.phones:
            person.phones.append(number)
    for entry in _values(item, "emailAddresses"):
        address = clean_address(entry.get("value"))
        if address and address.lower() not in {e.lower() for e in person.emails}:
            person.emails.append(address)
    person.nicknames = [n for n in (clean_text(e.get("value"), 100) for e in _values(item, "nicknames")) if n]
    organizations = [clean_text(e.get("name"), 120) for e in _values(item, "organizations")]
    person.organization = next((o for o in organizations if o), "")
    person.birthday = next((d for d in map(_month_day, _values(item, "birthdays")) if d), "")
    for entry in _values(item, "relations"):
        who, label = clean_text(entry.get("person"), 120), _label(entry)
        if who:
            person.relations.append(f"{label}: {who}" if label else who)
    full = " ".join(p for p in (person.given, person.family) if p)
    fallback = clean_text(primary.get("displayName"), 200)
    person.name = full or fallback or (person.nicknames[0] if person.nicknames else "") or person.organization
    return person if person.name or person.phones or person.emails else None


class GoogleSource(ContactSource):
    """One connected Google account's contacts."""

    def __init__(self, address: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.address = address.lower()
        self.id = f"google:{self.address}"
        self.title = f"Google ({self.address})"
        self._transport = transport
        self._people: dict[str, Person] = {}
        self._token = ""
        self._guard = threading.Lock()

    # --- what this account may do --------------------------------------------------------

    def _scopes(self) -> set[str]:
        from service import gmail_source
        return gmail_source.granted_scopes(self.address)

    @property
    def writable(self) -> bool:                                       # type: ignore[override]
        return WRITE_SCOPE in self._scopes()

    def can_read(self) -> bool:
        return any(scope in self._scopes() for scope in READ_SCOPES)

    # --- plumbing -------------------------------------------------------------------------

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, timeout=httpx.Timeout(30.0, connect=10.0),
                                 follow_redirects=False, trust_env=False)

    async def _call(self, client, method: str, path: str, *, params: dict | None = None, body: dict | None = None):
        from service import gmail_source
        try:
            with gmail_source.bound_account(self.address):
                token = await gmail_source.access_token(client)
        except gmail_source.GmailError as exc:
            text = str(exc).lower()
            if "expired" in text or "sign-in" in text:
                raise ContactsError("The Google sign-in ran out. Connect this account again.",
                                    "signin_expired") from None
            raise ContactsError("Harbor couldn't sign in to this Google account.", "unreachable") from None
        except httpx.HTTPError:
            raise ContactsError("Harbor couldn't reach Google.", "unreachable") from None
        try:
            async with client.stream(method, BASE + path, params=params, json=body,
                                     headers={"Authorization": f"Bearer {token}", "User-Agent": "Harbor"}) as response:
                data = await read_body(response, MAX_BODY)
                status, headers = response.status_code, response.headers
        except httpx.HTTPError:
            raise ContactsError("Harbor couldn't reach Google.", "unreachable") from None
        if 200 <= status < 300:
            return _json(data)
        reason = _reason(data)
        if status == 400 and "EXPIRED_SYNC_TOKEN" in reason:
            raise ContactsError("The saved contact list is out of date.", "expired_token")
        if status == 401:
            raise ContactsError("The Google sign-in ran out. Connect this account again.", "signin_expired")
        if status == 403:
            raise ContactsError("Google didn't give Harbor access to this account's contacts. "
                                "Connect it again to allow that.", "scope_missing")
        if status == 404:
            raise ContactsError("That contact is no longer in Google.", "not_found")
        if status == 409 or (status == 400 and "FAILED_PRECONDITION" in reason) or status == 412:
            raise ContactsError("That contact changed in Google. Try again.", "conflict")
        if status == 429:
            try:
                wait = min(max(float(headers.get("retry-after", "60")), 1.0), 86400.0)
            except ValueError:
                wait = 60.0
            raise ContactsError("Google asked Harbor to slow down. It will try again later.", "rate_limited", wait)
        if status == 400:
            raise ContactsError("Google didn't accept that.", "invalid")
        raise ContactsError("Google had a problem. Harbor will try again later.", "unreachable")

    # --- reading --------------------------------------------------------------------------

    async def _pages(self, client, token: str) -> tuple[list[dict], str]:
        params = {"personFields": FIELDS, "pageSize": "1000", "requestSyncToken": "true"}
        if token:
            params["syncToken"] = token
        items: list[dict] = []
        page = ""
        for _ in range(MAX_PAGES):
            body = await self._call(client, "GET", "/people/me/connections",
                                    params={**params, **({"pageToken": page} if page else {})})
            items.extend(c for c in (body.get("connections") or []) if isinstance(c, dict))
            page = str(body.get("nextPageToken") or "")
            if not page:
                return items, str(body.get("nextSyncToken") or "")
        raise ContactsError("That Google account has more contacts than Harbor reads.", "too_large")

    async def read(self) -> list[Person]:
        if not self.can_read():
            raise ContactsError("Harbor wasn't given access to this Google account's contacts. "
                                "Connect it again to allow that.", "scope_missing")
        writable = self.writable
        try:
            async with asyncio.timeout(240):
                async with self._client() as client:
                    with self._guard:
                        token, known = self._token, dict(self._people)
                    try:
                        items, new = await self._pages(client, token)
                    except ContactsError as exc:
                        if exc.kind != "expired_token":
                            raise
                        token, known = "", {}
                        items, new = await self._pages(client, "")
        except TimeoutError:
            raise ContactsError("Google took too long to answer.", "unreachable") from None
        people = known if token else {}
        for item in items:
            resource = item.get("resourceName")
            meta = item.get("metadata")
            if isinstance(resource, str) and isinstance(meta, dict) and meta.get("deleted") is True:
                people.pop(resource, None)
                continue
            person = person_from(item, self.id, writable)
            if person is not None:
                people[person.uid] = person
            elif isinstance(resource, str):
                people.pop(resource, None)
        for person in people.values():
            person.writable = writable
        with self._guard:
            self._people, self._token = people, new
        return sorted(people.values(), key=lambda p: (p.name.casefold(), p.uid))

    # --- writing --------------------------------------------------------------------------

    def _need_write(self) -> None:
        if not self.writable:
            raise ContactsError("Harbor can only read this Google account's contacts.", "scope_missing")

    async def create(self, name: str) -> Person:
        self._need_write()
        who = clean_text(name, 200)
        if not who:
            raise ContactsError("A contact needs a name.", "invalid")
        given, _, family = who.partition(" ")
        async with self._client() as client:
            body = await self._call(client, "POST", "/people:createContact", params={"personFields": FIELDS},
                                    body={"names": [{"givenName": given, **({"familyName": family.strip()}
                                                                              if family.strip() else {})}]})
        person = person_from(body, self.id, True)
        if person is None:
            raise ContactsError("Google's answer wasn't something Harbor could read.", "invalid")
        return person

    async def add_phone(self, person: Person, value: str) -> None:
        number = clean_phone(value)
        if not number:
            raise ContactsError("That doesn't look like a phone number.", "invalid")
        await self._add(person, "phoneNumbers", number)

    async def add_email(self, person: Person, value: str) -> None:
        address = clean_address(value)
        if not address:
            raise ContactsError("That doesn't look like an email address.", "invalid")
        await self._add(person, "emailAddresses", address)

    async def _add(self, person: Person, field: str, value: str) -> None:
        self._need_write()
        if not _RESOURCE.fullmatch(person.uid):
            raise ContactsError("Harbor can't edit that card.", "unsupported")
        async with self._client() as client:
            fresh = await self._call(client, "GET", f"/{person.uid}", params={"personFields": f"names,{field}"})
            etag = str(fresh.get("etag") or "")
            if not etag or (person.etag and etag != person.etag):
                raise ContactsError("That contact changed in Google. Try again.", "conflict")
            every = fresh.get(field) or []
            if not isinstance(every, list) or not all(isinstance(e, dict) for e in every):
                raise ContactsError("Google's answer wasn't something Harbor could read.", "invalid")
            # Google replaces the whole field, so every entry the card holds goes back as it was.
            # One from the person's own Google profile isn't the card's, and isn't copied into it.
            held = [{k: v for k, v in e.items() if k in _ENTRY_KEYS} for e in every if _on_card(e)]
            if normalize_handle(value) in {normalize_handle(str(e.get("value") or "")) for e in every}:
                return
            await self._call(client, "PATCH", f"/{person.uid}:updateContact",
                             params={"updatePersonFields": field, "personFields": field},
                             body={"etag": etag, field: held + [{"value": value, "type": "other"}]})
