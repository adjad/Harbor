"""Microsoft contacts (Outlook.com, Microsoft 365) through Graph, with the sign-in Harbor's mail uses.

The sign-in and every request are service/providers/microsoft.py's: this file never sees a token.
Reading covers the account's main contacts folder. A card and an added number or address need the
account to have allowed Contacts.ReadWrite; until then it is read only and new contacts go to
Harbor's own cards.

Graph leaves alone what an edit doesn't name, but replaces a list it does name, so the whole list
goes back with the new entry added, each entry as it was. It may also write the shown name again
from the other names unless the edit repeats it, so every edit repeats it.
"""
from __future__ import annotations

import asyncio
import datetime

from service import gmail_source
from service.providers import microsoft
from service.providers.contacts.base import (ContactSource, ContactsError, Person, clean_address, clean_phone,
                                             clean_text, normalize_handle)
from service.providers.mail.base import AuthError, MailError

FIELDS = ("id,changeKey,displayName,givenName,middleName,surname,nickName,companyName,birthday,spouseName,children,"
          "manager,assistantName,emailAddresses,mobilePhone,homePhones,businessPhones")
MAX_PAGES = 60
READ_S = 240
# What a card has room for in Outlook. One more could push out one that is there.
MOST = {"homePhones": 2, "businessPhones": 2, "emailAddresses": 3}

_UNREADABLE = "Microsoft's answer wasn't something Harbor could read."
_KINDS = {"not_found": "not_found", "conflict": "conflict", "too_large": "too_large", "refused": "forbidden",
          "not_connected": "signin_expired", "signin_expired": "signin_expired"}


def _failed(exc: MailError, *, writing: bool = False) -> ContactsError:
    if isinstance(exc, AuthError):
        return ContactsError("The Microsoft sign-in ran out. Connect this account again.", "signin_expired")
    if exc.kind == "provider_rate_limited":
        return ContactsError("Microsoft asked Harbor to slow down. It will try again later.", "rate_limited", 60.0)
    if exc.kind == "not_found":
        return ContactsError("That contact is no longer in this Microsoft account.", "not_found")
    if writing and str(exc) == microsoft.UNREACHABLE:
        return ContactsError("Microsoft stopped answering. Check the contact before trying again.", "unreachable")
    return ContactsError(str(exc), _KINDS.get(exc.kind, "unreachable"))


def _strings(value) -> list[str]:
    return [v for v in value if isinstance(v, str)][:30] if isinstance(value, list) else []


def _month_day(value) -> str:
    try:
        return datetime.date.fromisoformat(str(value or "")[:10]).strftime("%m-%d")
    except ValueError:
        return ""


def person_from(item: dict, source: str, writable: bool) -> Person | None:
    """One Graph contact as a Person, or None when it is not a usable person."""
    uid = item.get("id")
    if not isinstance(uid, str) or not gmail_source._SAFE_ID.fullmatch(uid):
        return None
    person = Person(uid=uid, source=source, name="", given=clean_text(item.get("givenName"), 100),
                    middle=clean_text(item.get("middleName"), 100), family=clean_text(item.get("surname"), 100),
                    organization=clean_text(item.get("companyName"), 120), birthday=_month_day(item.get("birthday")),
                    etag=str(item.get("changeKey") or "")[:200], writable=writable)
    for value in (item.get("mobilePhone"), *_strings(item.get("homePhones")), *_strings(item.get("businessPhones"))):
        number = clean_text(value, 64)
        if any(c.isdigit() for c in number) and number not in person.phones:
            person.phones.append(number)
    held = item.get("emailAddresses")
    for entry in held[:30] if isinstance(held, list) else []:
        address = clean_address(entry.get("address")) if isinstance(entry, dict) else ""
        if address and address.lower() not in {e.lower() for e in person.emails}:
            person.emails.append(address)
    person.nicknames = [n for n in [clean_text(item.get("nickName"), 100)] if n]
    for label, names in (("Spouse", [item.get("spouseName")]), ("Child", _strings(item.get("children"))),
                         ("Manager", [item.get("manager")]), ("Assistant", [item.get("assistantName")])):
        person.relations += [f"{label}: {who}" for who in (clean_text(n, 120) for n in names) if who]
    full = " ".join(p for p in (person.given, person.family) if p)
    person.name = (full or clean_text(item.get("displayName"), 200)
                   or (person.nicknames[0] if person.nicknames else "") or person.organization)
    return person if person.name or person.phones or person.emails else None


class MicrosoftSource(ContactSource):
    """One connected Microsoft account's contacts."""

    def __init__(self, address: str):
        self.address = address.lower()
        self.id = f"microsoft:{self.address}"
        self.title = f"Microsoft ({self.address})"

    def _scopes(self) -> set[str]:
        return microsoft.scopes_of(microsoft.account(self.address))

    @property
    def writable(self) -> bool:                                       # type: ignore[override]
        return microsoft.CONTACTS_WRITE in self._scopes()

    def can_read(self) -> bool:
        return microsoft.CONTACTS_READ in self._scopes()

    async def read(self) -> list[Person]:
        if not self.can_read():
            raise ContactsError("Harbor wasn't given access to this Microsoft account's contacts. "
                                "Connect it again to allow that.", "scope_missing")
        writable, people, more = self.writable, {}, False
        try:
            async with asyncio.timeout(READ_S), microsoft.Graph(self.address) as graph:
                async for answer in graph.pages("/me/contacts", {"$select": FIELDS, "$top": "500"}, most=MAX_PAGES):
                    for item in microsoft.values(answer):
                        person = person_from(item, self.id, writable)
                        if person is not None:
                            people[person.uid] = person
                    more = bool(answer.get("@odata.nextLink"))
        except TimeoutError:
            raise ContactsError("Microsoft took too long to answer.", "unreachable") from None
        except MailError as exc:
            raise _failed(exc) from None
        if more:
            raise ContactsError("That Microsoft account has more contacts than Harbor reads.", "too_large")
        return sorted(people.values(), key=lambda p: (p.name.casefold(), p.uid))

    # --- writing --------------------------------------------------------------------------

    def _need_write(self) -> None:
        if not self.writable:
            raise ContactsError("Harbor can only read this Microsoft account's contacts.", "scope_missing")

    async def create(self, name: str) -> Person:
        self._need_write()
        who = clean_text(name, 200)
        if not who:
            raise ContactsError("A contact needs a name.", "invalid")
        given, _, family = who.partition(" ")
        body = {"givenName": given, "displayName": who, **({"surname": family.strip()} if family.strip() else {})}
        try:
            async with microsoft.Graph(self.address) as graph:
                made = await graph.change("POST", "/me/contacts", body=body)
        except MailError as exc:
            raise _failed(exc, writing=True) from None
        person = person_from(made, self.id, True)
        if person is None:
            raise ContactsError(_UNREADABLE, "invalid")
        return person

    async def add_phone(self, person: Person, value: str) -> None:
        number = clean_phone(value)
        if not number:
            raise ContactsError("That doesn't look like a phone number.", "invalid")
        await self._add(person, number, email=False)

    async def add_email(self, person: Person, value: str) -> None:
        address = clean_address(value)
        if not address:
            raise ContactsError("That doesn't look like an email address.", "invalid")
        await self._add(person, address, email=True)

    async def _add(self, person: Person, value: str, *, email: bool) -> None:
        self._need_write()
        if not gmail_source._SAFE_ID.fullmatch(person.uid):
            raise ContactsError("Harbor can't edit that card.", "unsupported")
        path = f"/me/contacts/{microsoft.segment(person.uid)}"
        try:
            async with microsoft.Graph(self.address) as graph:
                fresh = await graph.get(path, {"$select": FIELDS})
                etag = fresh.get("@odata.etag")
                if (not isinstance(etag, str) or not etag
                        or (person.etag and str(fresh.get("changeKey") or "") != person.etag)):
                    raise ContactsError("That contact changed at Microsoft. Try again.", "conflict")
                change = _with_email(fresh, value) if email else _with_phone(fresh, value)
                if change is None:
                    return                  # already on the card
                if isinstance(fresh.get("displayName"), str) and fresh["displayName"]:
                    change["displayName"] = fresh["displayName"]
                kept = await graph.change("PATCH", path, body=change, headers={"If-Match": etag})
        except MailError as exc:
            raise _failed(exc, writing=True) from None
        if not _holds(kept, change):
            raise ContactsError("Microsoft didn't save that as asked. Check the contact in Outlook.", "invalid")


def _room(field: str, held: list) -> bool:
    return len(held) < MOST[field]


def _with_phone(card: dict, number: str) -> dict | None:
    """The change that adds this number, or None when the card has it."""
    mobile, lists = card.get("mobilePhone"), {f: card.get(f) for f in ("homePhones", "businessPhones")}
    if not isinstance(mobile, (str, type(None))) or not all(
            isinstance(held, list) and all(isinstance(n, str) for n in held) for held in lists.values()):
        raise ContactsError(_UNREADABLE, "invalid")
    if normalize_handle(number) in {normalize_handle(n) for n in (mobile or "", *lists["homePhones"],
                                                                  *lists["businessPhones"])}:
        return None
    if not (mobile or "").strip():
        return {"mobilePhone": number}
    for field, held in lists.items():
        if _room(field, held):
            return {field: [*held, number]}
    raise ContactsError("That contact has no room for another phone number at Microsoft.", "unsupported")


def _with_email(card: dict, address: str) -> dict | None:
    held = card.get("emailAddresses")
    if not isinstance(held, list) or not all(isinstance(e, dict) for e in held):
        raise ContactsError(_UNREADABLE, "invalid")
    if normalize_handle(address) in {normalize_handle(str(e.get("address") or "")) for e in held}:
        return None
    if not _room("emailAddresses", held):
        raise ContactsError("That contact has no room for another email address at Microsoft.", "unsupported")
    return {"emailAddresses": [*({k: v for k, v in e.items() if not k.startswith("@")} for e in held),
                               {"address": address}]}


def _holds(card: dict, change: dict) -> bool:
    """Whether the card Microsoft answered with has everything that was sent."""
    def keys(field: str, value) -> set[str]:
        items = value if isinstance(value, list) else [value]
        return {normalize_handle(str((i.get("address") if isinstance(i, dict) else i) or "")) for i in items}
    return all(keys(field, value) <= keys(field, card.get(field))
               for field, value in change.items() if field != "displayName")


def sources() -> list[MicrosoftSource]:
    """One for each connected Microsoft account that allowed contacts. None without a client id."""
    from service.providers.mail import accounts
    made = [MicrosoftSource(address) for address, account in sorted(accounts.own().items()) if account.kind == "graph"]
    return [source for source in made if source.can_read()]
