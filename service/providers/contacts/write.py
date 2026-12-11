"""What the manage_contacts tool does on Linux: make a card, add a number, add an address.

New cards go to Harbor's own store (store.py), and the receipt says so. A person is found the way
the Mac's AppleScript found them: the exact full name first, then names that contain it; none or
several is a refusal with a question, never a guess. Unlike the Mac, a person can be saved in a
place Harbor can only read (a phone's cards, a read-only CardDAV book, a Google account that did
not allow edits). Then nothing is written, no second card is made, and the answer names the place.

Everything returns a `WriteResult`; a write that fails raises ContactsError (a short sentence).
"""
from __future__ import annotations

from dataclasses import dataclass

from service.providers.contacts import store, sync
from service.providers.contacts.base import (ContactsError, Person, clean_address, clean_phone, clean_text,
                                             normalize_handle)

HARBOR_ONLY = "Saved in Harbor only. It will not appear in your phone or other apps."


@dataclass(frozen=True)
class WriteResult:
    done: bool
    who: str = ""               # the person's name
    where: str = ""             # the title of the source that holds the card
    harbor_only: bool = False   # the card is in Harbor's own store
    message: str = ""           # not done: what is wrong (a sentence for the model)
    question: str = ""          # not done: what to ask the person


def _key(text: str) -> str:
    return " ".join(str(text or "").casefold().split())


def _groups(hits: list[Person]) -> list[list[Person]]:
    """The same name sharing a number or address is one person saved in two places."""
    groups: list[tuple[str, set, list[Person]]] = []
    for person in hits:
        handles = {h for h in (normalize_handle(x) for x in (*person.phones, *person.emails)) if h}
        for key, held, members in groups:
            if key == _key(person.name) and not held.isdisjoint(handles):
                held.update(handles)
                members.append(person)
                break
        else:
            groups.append((_key(person.name), handles, [person]))
    return [members for _, _, members in groups]


def _find(who: str, people: list[Person]) -> list[list[Person]]:
    query = _key(who)
    hits = [p for p in people if _key(p.name) == query] or [p for p in people if query and query in _key(p.name)]
    return _groups(hits)


async def create(name: str, value: str = "") -> WriteResult:
    """A card with this name in Harbor's own store. `value` is never saved here: the tool's
    receipt tells the model to add it with its own action."""
    who = clean_text(name, 200)
    if not who:
        return WriteResult(False, message="(error: manage_contacts needs a `name`.)",
                           question="What's the contact's name?")
    source = store.StoreSource()
    person = await source.create(who)
    sync.notify_changed()
    return WriteResult(True, who=person.name, where=source.title, harbor_only=True)


async def add_phone(name: str, value: str) -> WriteResult:
    number = clean_phone(value)
    if not number:
        return WriteResult(False, message="That doesn't look like a phone number, so nothing was added.",
                           question="That doesn't look like a phone number. What number should I add?")
    return await _add("phone", name, number)


async def add_email(name: str, value: str) -> WriteResult:
    address = clean_address(value)
    if not address:
        return WriteResult(False, message="That doesn't look like an email address, so nothing was added.",
                           question="That doesn't look like an email address. What address should I add?")
    return await _add("email", name, address)


async def _add(kind: str, name: str, value: str) -> WriteResult:
    who = clean_text(name, 200)
    holder = sync.instance()
    groups = _find(who, await holder.people())
    if not groups:
        return WriteResult(False, message=f"No contact matches {who!r}. Use action='create' to add one.",
                           question=f"I couldn't find a contact matching “{who}”, so nothing was added. "
                                    "Should I create a new one?")
    if len(groups) > 1:
        titles = {p.source: _title(p.source, holder) for g in groups for p in g}
        names = [g[0].name for g in groups]
        lines = [f"  - {g[0].name}" + (f" ({titles[g[0].source]})" if names.count(g[0].name) > 1 else "")
                 for g in groups[:8]]
        listed = "\n".join(lines)
        return WriteResult(False, message=f"Several contacts match {who!r} — which one?\n{listed}",
                           question=f"Several contacts match “{who}”, so nothing was added. Which one?\n{listed}")
    members = groups[0]
    by_id = {s.id: s for s in holder._source_list()}
    able = [p for p in members if p.writable and p.source in by_id and by_id[p.source].writable]
    able.sort(key=lambda p: p.source != store.SOURCE_ID)
    if not able:
        places = " and ".join(dict.fromkeys(_title(p.source, holder) for p in members))
        return WriteResult(False, who=members[0].name, where=places,
                           message=f"{members[0].name} is saved in {places}, which Harbor can only read, "
                                   "so nothing was added.",
                           question=f"{members[0].name} is saved in {places}, and Harbor can't edit contacts "
                                    "there, so nothing was added. You can add it there yourself.")
    target = able[0]
    source = by_id[target.source]
    try:
        await (source.add_phone if kind == "phone" else source.add_email)(target, value)
    except ContactsError as exc:
        if exc.kind == "conflict":
            sync.notify_changed()               # read it again before the next try
        raise
    sync.notify_changed()
    return WriteResult(True, who=target.name, where=source.title, harbor_only=source.id == store.SOURCE_ID)


def _title(source_id: str, holder: sync.Sync) -> str:
    for source in holder._source_list():
        if source.id == source_id:
            return source.title
    return "another contacts source"
