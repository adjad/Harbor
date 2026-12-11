"""People the person has written to or heard from, built from the mail Harbor already cached.

This is a separate list on purpose. It is never mixed into the contacts snapshot
(service/providers/contacts/sync.py): a name on a piece of mail was chosen by whoever sent it,
and a saved contact is a person the user chose to keep. It exists for one question, "who did
they mean by 'Sam'?" when a message is to be sent and no saved contact matches.

Addresses are read the strict way (service/mail_sender.py): the real address of a From or To
entry, never one found inside a display name, and a name that dresses up as an address is
dropped so the address stands alone. `find` only answers with addresses the person has already
sent mail to, and only by the name their own sent mail used for that address (not the name a
stranger put on mail to them). It returns every match: the caller refuses an ambiguous one.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from email.utils import getaddresses

from service import mail_sender
from service.providers.contacts.base import clean_text

MAX_ROWS = 20_000


@dataclass(frozen=True)
class Correspondent:
    address: str            # casefolded, the real one
    name: str               # how they are shown: the name on the mail, or ""
    count: int              # messages sent to them plus received from them
    last_seen: float        # newest of those, epoch seconds
    sent_count: int         # messages the person sent to this address
    sent_name: str = ""     # the name the person's own sent mail gave this address


def _name(value: str, address: str) -> str:
    text = " ".join(clean_text(value, 120).strip("\"' ").split())
    return "" if text.casefold() == address else text


def _received_rows() -> list[tuple[float, str, str]]:
    """(when, From display name, From address field) of recent mail the person received."""
    from service.tools import email_tools
    rows: list[tuple[float, str, str]] = []
    try:
        for row in [*email_tools._history_records(), *email_tools._parse_header_records(email_tools._headers)]:
            rows.append((float(row.get("ts") or 0), str(row.get("sender") or ""), str(row.get("sender_address") or "")))
        for row in email_tools._parse_raw():
            rows.append((float(row.get("ts") or 0), str(row.get("sender") or ""), ""))
    except Exception:  # noqa: BLE001 - a cache that can't be read is no correspondents
        return []
    return rows[:MAX_ROWS]


def _sent_rows() -> list[tuple[float, str]]:
    """(when, To header) of mail the person sent, from every provider."""
    from service import gmail_source
    from service.providers.mail import publish
    rows: list[tuple[float, str]] = []
    try:
        for kept in (*publish.sent_rows().values(), gmail_source.sent_rows()):
            for row in kept:
                rows.append((float(row.get("ts") or 0), str(row.get("to") or "")))
    except Exception:  # noqa: BLE001
        return []
    return rows[:MAX_ROWS]


def _identities() -> set[str]:
    try:
        from service.providers.mail import accounts
        return {i.casefold() for i in accounts.identities()}
    except Exception:  # noqa: BLE001
        return set()


def correspondents(*, mine: set[str] | None = None) -> list[Correspondent]:
    """Everyone the person has mail with, most in touch first. Their own addresses are left out."""
    own = {m.casefold() for m in mine} if mine is not None else _identities()
    seen: dict[str, dict] = {}

    def note(address: str, when: float, name: str, *, sent: bool) -> None:
        if not address or address in own:
            return
        entry = seen.setdefault(address, {"count": 0, "last": 0.0, "sent": 0, "name": "", "name_at": -1.0,
                                          "sent_name": "", "sent_at": -1.0})
        entry["count"] += 1
        entry["last"] = max(entry["last"], when)
        if name and when >= entry["name_at"]:
            entry["name"], entry["name_at"] = name, when
        if sent:
            entry["sent"] += 1
            if name and when >= entry["sent_at"]:
                entry["sent_name"], entry["sent_at"] = name, when

    for when, sender, field in _received_rows():
        address = mail_sender.real_address(sender, field)
        if address:
            note(address, when, "" if mail_sender.is_odd(sender, field) else _name(sender, address), sent=False)
    for when, header in _sent_rows():
        try:
            pairs = getaddresses([header])
        except Exception:  # noqa: BLE001
            continue
        for name, field in pairs[:50]:
            address = mail_sender.real_address(name, field)
            if address:
                note(address, when, "" if mail_sender.is_odd(name, field) else _name(name, address), sent=True)
    out = [Correspondent(a, e["name"] or e["sent_name"], e["count"], e["last"], e["sent"], e["sent_name"])
           for a, e in seen.items()]
    out.sort(key=lambda c: (-c.count, c.address))
    return out


def find(name: str, *, mine: set[str] | None = None) -> list[Correspondent]:
    """Addresses the person has sent mail to under this name: the exact name if any has it, else
    a whole-word match, else a partial one. Every match of the first tier that has any."""
    query = " ".join(str(name or "").casefold().split())
    if not query:
        return []
    pool = [c for c in correspondents(mine=mine) if c.sent_count and c.sent_name]
    word = re.compile(rf"(?<!\w){re.escape(query)}(?!\w)")
    exact = [c for c in pool if " ".join(c.sent_name.casefold().split()) == query]
    whole = [c for c in pool if c not in exact and word.search(c.sent_name.casefold())]
    partial = [c for c in pool if c not in exact and c not in whole and query in c.sent_name.casefold()]
    return exact or whole or partial
