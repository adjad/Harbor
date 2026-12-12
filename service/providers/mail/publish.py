"""One account's mail into the caches the Brief, search and the mail tools read.

The records are gmail_source's own (header_line, raw_record), so a message read through
IMAP or Graph is indistinguishable from one read through Gmail once it is cached.
What each message's server said about its sender is kept here too, per account, and judged
by that provider's rule only (service/mail_auth.py): never by Gmail's.
"""
from __future__ import annotations

import contextlib
import contextvars
import time

from service import gmail_source as G
from service.providers.mail import accounts

_FS, _RS = "\x01", "\x02"

# account -> part -> when it last succeeded (time.time()).
last: dict[str, dict[str, float]] = {}
# account -> its recent sent mail, newest first: {ts, to, subject, message_id, in_reply_to}.
_sent: dict[str, list[dict]] = {}
# (account, bare Message-ID) -> {provider_id, sender_address, auth_results}; None when two
# messages share that Message-ID (a sender chooses its own). As gmail_source._auth.
_auth: dict[tuple[str, str], dict | None] = G._Bounded(G.META_CACHE_MAX, keep=lambda value: value is None)


# (account, generation) of the sync this code runs in; threads it starts inherit it.
_running: contextvars.ContextVar[tuple[str, int] | None] = contextvars.ContextVar("mail_sync", default=None)


@contextlib.contextmanager
def syncing(account: str):
    """Everything published inside is dropped once the account is removed or signed in
    again, so a slow read can't bring back mail the person disconnected."""
    token = _running.set((account, accounts.generation(account)))
    try:
        yield
    finally:
        _running.reset(token)


def current(account: str) -> bool:
    started = _running.get()
    return started is None or started == (account, accounts.generation(account))


def remember_auth(account: str, message: dict) -> None:
    if not current(account):
        return
    meta = G.parse_metadata(message)
    key = (account.casefold(), G._mid_key(meta.get("message_id")))
    if not key[1] or not meta["id"]:
        return
    if key in _auth and (_auth[key] is None or _auth[key]["provider_id"] != meta["id"]):
        _auth[key] = None
        return
    _auth[key] = {"provider_id": meta["id"], "sender_address": meta["sender_address"],
                  "auth_results": list(meta["auth_results"])}


def auth_entry(account: str, message_id: str) -> dict | None:
    return _auth.get((str(account or "").casefold(), G._mid_key(message_id)))


async def _store(account: str, **parts: str) -> None:
    from service.tools import email_tools
    if not current(account):
        return
    async with email_tools.persistence_off_loop():
        if current(account):                # waiting for the lock takes time
            email_tools.cache_external_emails(account=account, **parts)


def _header_block(messages: list[dict], account: str, *, skipped: int, capped: bool) -> str:
    rows = []
    for message in messages:
        meta = G.parse_metadata(message)
        rows.append(G.header_line(meta, account, meta["unread"]))
    return "\n".join(rows) + (f"\nC2{_FS}{account}{_FS}{account}{_FS}{len(messages) + skipped}"
                              f"{_FS}{skipped}{_FS}{int(capped)}")


def _done(account: str, part: str) -> None:
    if not current(account):
        return
    last.setdefault(account, {})[part] = time.time()


async def headers(account: str, messages: list[dict], *, skipped: int = 0, capped: bool = False) -> None:
    """The Inbox's newest messages, newest first."""
    for message in messages:
        remember_auth(account, message)
    await _store(account, headers=_header_block(messages, account, skipped=skipped, capped=capped))
    _done(account, "headers")


async def history(account: str, messages: list[dict], *, skipped: int = 0, capped: bool = False) -> None:
    """Up to two years of Inbox headers, newest first. `capped`: older mail was left out."""
    await _store(account, history=_header_block(messages, account, skipped=skipped, capped=capped))
    _done(account, "history")


def record(account: str, message: dict) -> str:
    """One cached body record; a provider may keep these and pass them back to `raw`."""
    remember_auth(account, message)
    return G.raw_record(message, account)


def with_read_state(body_record: str, unread: bool) -> str:
    return G._with_read_state(body_record, unread)


async def raw(account: str, records: list[str]) -> None:
    """Recent Inbox bodies, from `record`, newest first."""
    await _store(account, raw=_RS.join(records))
    _done(account, "raw")


async def folders(account: str, messages: list[tuple[dict, str]], *, more: int = 0) -> None:
    """Unread mail of the last week that a filter moved to a folder: (message, folder name)."""
    rows = [G.header_line(G.parse_metadata(message), account, True) + _FS + G._clean(name)
            for message, name in messages]
    if more > 0:
        rows.append(_FS.join(["F2", account, account, str(more)]))
    await _store(account, folders="\n".join(rows))


async def junk(account: str, messages: list[dict]) -> None:
    """Unread Spam of the last week. Only rows from already known senders are ever used."""
    await _store(account, junk="\n".join(
        G.header_line(G.parse_metadata(message), account, True) + _FS + "Junk" for message in messages))


def sent(account: str, messages: list[dict]) -> None:
    """The last week of the person's own sent mail, headers only, kept in memory."""
    if not current(account):
        return
    metas = [G.parse_metadata(message) for message in messages]
    _sent[account] = [{k: meta.get(k, "") for k in ("ts", "to", "subject", "message_id", "in_reply_to")}
                      for meta in metas]
    _done(account, "sent")


def sent_rows() -> dict[str, list[dict]]:
    return {account: [dict(row) for row in rows] for account, rows in _sent.items()}


def failed(account: str, part: str, reason: str) -> None:
    from service.tools import email_tools
    if not current(account):
        return
    email_tools.external_email_error(account, part, reason)


def forget(account: str) -> None:
    """Drop everything kept here for a removed or re-added account."""
    last.pop(account, None)
    _sent.pop(account, None)
    for key in list(_auth):
        if key[0] == account.casefold():
            _auth.pop(key, None)
