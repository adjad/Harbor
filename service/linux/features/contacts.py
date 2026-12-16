"""Contacts on Linux: the contact tools, the sync that feeds them, and their Settings rows.

Harbor always has its own list of contacts, so the tools work with nothing connected;
accounts and folders add to it (service/providers/contacts).
"""
from __future__ import annotations

import logging

AREA = "contacts"
TOOLS = {"lookup_contact": (), "list_contacts": (), "contact_dates": (), "manage_contacts": ()}
log = logging.getLogger(__name__)


def tools() -> dict[str, str]:
    return dict.fromkeys(TOOLS, "")


def doctor() -> list[tuple[str, str, str]]:
    from service.providers.contacts import sync
    rows = sync.instance().status()
    broken = [row for row in rows if not row["ok"]]
    people = sum(row["count"] for row in rows)
    read = f"{people} contact{'s' if people != 1 else ''} read"
    if broken:
        return [("Contacts", "limited", f"{read}. " + " ".join(f"{row['title']}: {row['error']}" for row in broken))]
    return [("Contacts", "ok", f"{read}." if rows else "Not read yet.")]


def start(app) -> None:
    from service.linux import capabilities
    from service.providers.contacts import sync
    capabilities.background(sync.instance().run(), "contacts sync")
    try:
        from service.providers.contacts import connect
        connect.register()
    except Exception:  # noqa: BLE001 - without their Settings rows, connected contacts still work
        log.exception("the contacts rows in Settings could not be added")
