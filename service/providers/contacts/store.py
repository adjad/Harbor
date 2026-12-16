"""Harbor's own contacts: one .vcf file per person, and any folder of .vcf files to read.

The folder is MOE_DIR/"contacts" (DESIGN.md keeps ~/.moe as the data root). Each card is a
version 3.0 file, mode 0600, written atomically, and named by a random id: a person's name is
never part of a file name, so a name can't point anywhere. Cards that arrive through
`import_vcf` are kept as they came, unknown lines included.

`FolderSource` reads a folder somebody else keeps (vdirsyncer, khard, the phone link's
cards). It never writes there.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

from service import paths
from service.providers.contacts import vcard
from service.providers.contacts.base import (ContactSource, ContactsError, Person, clean_address, clean_phone,
                                             clean_text, normalize_handle)

SOURCE_ID = "harbor"
MAX_FILES = 50_000
MAX_FILE = 2 * 1024 * 1024          # a card with its photo, read from somebody else's folder
MAX_DEPTH = 4
_STEM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,100}")
_lock = threading.RLock()


def directory() -> Path:
    return paths.MOE_DIR / "contacts"


def _etag(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:24]


def _files(root: Path, recursive: bool):
    """(relative name without .vcf, bytes) of each regular .vcf file below `root`: never
    through a link, never a file over MAX_FILE, never more than MAX_FILES."""
    found = 0
    if not root.is_dir() or root.is_symlink():
        return
    stack = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if recursive and depth < MAX_DEPTH:
                        stack.append((Path(entry.path), depth + 1))
                    continue
                if not entry.name.lower().endswith(".vcf") or not entry.is_file(follow_symlinks=False):
                    continue
                if entry.stat(follow_symlinks=False).st_size > MAX_FILE:
                    continue
                with open(entry.path, "rb") as handle:
                    raw = handle.read(MAX_FILE + 1)
            except OSError:
                continue
            if len(raw) > MAX_FILE:
                continue
            found += 1
            if found > MAX_FILES:
                return
            yield Path(entry.path).relative_to(root).with_suffix("").as_posix(), raw


def _people(root: Path, source: str, writable: bool, recursive: bool) -> list[Person]:
    people: list[Person] = []
    for stem, raw in _files(root, recursive):
        cards = vcard.parse(raw, source=source, writable=False)
        etag = _etag(raw)
        for index, person in enumerate(cards):
            person.uid = stem if len(cards) == 1 else f"{stem}#{index}"
            person.etag = etag
            person.writable = writable and len(cards) == 1 and bool(_STEM.fullmatch(stem))
            people.append(person)
    people.sort(key=lambda p: (p.name.casefold(), p.uid))
    return people


class FolderSource(ContactSource):
    """Cards in a folder someone else keeps. Read only."""

    writable = False

    def __init__(self, path: str | os.PathLike, source_id: str, title: str = "", recursive: bool = True):
        self.path = Path(path)
        self.id = source_id
        self.title = title or "Contacts folder"
        self.recursive = recursive

    async def read(self) -> list[Person]:
        if not self.path.is_dir():
            raise ContactsError("That contacts folder isn't there.", "not_found")
        return await asyncio.to_thread(_people, self.path, self.id, False, self.recursive)


class StoreSource(ContactSource):
    """Harbor's own cards."""

    id = SOURCE_ID
    title = "Harbor"
    writable = True

    async def read(self) -> list[Person]:
        return await asyncio.to_thread(self.read_now)

    def read_now(self) -> list[Person]:
        with _lock:
            return _people(directory(), self.id, True, False)

    async def create(self, name: str) -> Person:
        return await asyncio.to_thread(self._create, name)

    def _create(self, name: str) -> Person:
        who = clean_text(name, 200)
        if not who:
            raise ContactsError("A contact needs a name.", "invalid")
        given, _, family = who.partition(" ")
        stem = uuid.uuid4().hex
        raw = vcard.new_card(stem, given, family.strip())
        with _lock:
            paths.private_write_bytes(directory() / f"{stem}.vcf", raw)
        person = vcard.parse(raw, source=self.id)[0]
        person.uid, person.etag, person.writable = stem, _etag(raw), True
        return person

    async def add_phone(self, person: Person, value: str) -> None:
        number = clean_phone(value)
        if not number:
            raise ContactsError("That doesn't look like a phone number.", "invalid")
        await asyncio.to_thread(self._add, person, "TEL", number)

    async def add_email(self, person: Person, value: str) -> None:
        address = clean_address(value)
        if not address:
            raise ContactsError("That doesn't look like an email address.", "invalid")
        await asyncio.to_thread(self._add, person, "EMAIL", address)

    def _add(self, person: Person, name: str, value: str) -> None:
        stem = person.uid
        if not _STEM.fullmatch(stem):
            raise ContactsError("Harbor can't edit that card.", "unsupported")
        target = directory() / f"{stem}.vcf"
        with _lock:
            try:
                if target.is_symlink() or not target.is_file():
                    raise ContactsError("That contact is no longer in Harbor.", "not_found")
                with open(target, "rb") as handle:
                    raw = handle.read(MAX_FILE + 1)
            except OSError:
                raise ContactsError("Harbor couldn't open that contact.", "unreachable") from None
            if person.etag and _etag(raw) != person.etag:
                raise ContactsError("That contact changed. Try again.", "conflict")
            if len(vcard.split_cards(raw)[0]) != 1:
                raise ContactsError("Harbor can't edit that card.", "unsupported")
            held = vcard.parse(raw)
            known = {normalize_handle(h) for p in held for h in (*p.phones, *p.emails)}
            if normalize_handle(value) in known:
                return
            paths.private_write_bytes(target, vcard.add_property(raw, name, value))


# --- importing -----------------------------------------------------------------------------

@dataclass(frozen=True)
class ImportReport:
    added: int
    duplicates: int
    skipped: int


def _signature(person: Person) -> tuple:
    return (" ".join(person.name.casefold().split()),
            frozenset(normalize_handle(h) for h in (*person.phones, *person.emails) if normalize_handle(h)))


def import_vcf(source) -> ImportReport:
    """Add the cards of a .vcf file (a path, or the bytes) to Harbor's own. A person already
    saved with the same name and the same numbers and addresses is not added again. Blocks."""
    if isinstance(source, (bytes, bytearray)):
        data = bytes(source)
    else:
        try:
            with open(source, "rb") as handle:
                data = handle.read(vcard.MAX_BYTES + 1)
        except OSError:
            raise ContactsError("Harbor couldn't open that file.", "not_found") from None
    if len(data) > vcard.MAX_BYTES:
        raise ContactsError("That file is too big to import.", "too_large")
    cards, skipped = vcard.split_cards(data)
    if not cards and not skipped:
        raise ContactsError("That file has no contacts in it.", "invalid")
    added = duplicates = 0
    with _lock:
        seen = {_signature(p) for p in _people(directory(), SOURCE_ID, True, False)}
        for card in cards:
            held = vcard.parse(card)
            if not held:
                skipped += 1
                continue
            signature = _signature(held[0])
            if signature in seen:
                duplicates += 1
                continue
            seen.add(signature)
            paths.private_write_bytes(directory() / f"{uuid.uuid4().hex}.vcf", card)
            added += 1
    return ImportReport(added, duplicates, skipped)
