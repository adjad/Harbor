"""The contacts rows in Settings on Linux (service/setup/connections.py): a CardDAV account,
and a folder of .vcf files. Google contacts come with the Google account."""
from __future__ import annotations

import asyncio

from service.providers.contacts import sync
from service.providers.contacts.base import ContactsError


def _rows(c, kind: str) -> list:
    known = {row["id"]: row for row in sync.instance().status()}
    found = []
    for source_id, entry in sync._read_config().items():
        if entry.get("kind") != kind or not entry.get("enabled", True):
            continue
        row = known.get(source_id)
        state, detail = ("working", "Reading contacts for the first time.") if row is None else (
            ("ok", f"{row['count']} contact{'s' if row['count'] != 1 else ''}") if row["ok"] else ("error", row["error"]))
        label = entry.get("title") or entry.get("username") or entry.get("path") or "Contacts"
        found.append(c.Account(source_id, str(label), state, detail))
    return found


def register() -> None:
    from service.setup import connections as c

    async def carddav(values: dict[str, str], _account_id: str | None):
        try:
            await sync.connect_carddav(values.get("url", ""), values.get("username", ""), values.get("password", ""),
                                       values.get("title", ""))
        except ContactsError as exc:
            return c.Result("retry", str(exc))
        return c.Result("ok")

    async def folder(values: dict[str, str], _account_id: str | None):
        try:
            await asyncio.to_thread(sync.add_folder, values.get("path", ""), values.get("title", ""))
        except ContactsError as exc:
            return c.Result("retry", str(exc))
        return c.Result("ok")

    async def remove(source_id: str) -> None:
        try:
            await sync.disconnect(source_id)
        except ContactsError as exc:
            raise c.Refused(409, str(exc)) from None

    title = c.Field("title", "Name", optional=True, help="What to call it in Harbor.")
    c.register(c.Kind(
        id="carddav", title="Contacts (CardDAV)", detail="An address book on Nextcloud, Fastmail or another server.",
        order=50, connect="form", many=True, accounts=lambda: _rows(c, "carddav"), start=carddav, remove=remove,
        fields=(c.Field("url", "Address book address", "url", placeholder="https://"),
                c.Field("username", "User name"),
                c.Field("password", "Password", "password", help="Use an app password if your provider offers one."),
                title)))
    c.register(c.Kind(
        id="contacts_folder", title="Contacts folder", detail="A folder of .vcf files. Harbor only reads it.",
        order=51, connect="folder", many=True, accounts=lambda: _rows(c, "folder"), start=folder, remove=remove,
        action="Choose folder", fields=(c.Field("path", "Folder", "path"), title)))
