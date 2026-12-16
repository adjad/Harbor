"""Reading every mailbox that isn't Google's, behind service/gmail_source.py's own functions.

Nothing outside the mail code calls this module: gmail_source hands it the accounts it does
not know, so the Brief, search and the mail tools ask the same questions about any account
and get the same shapes back. Failures come back as GmailError, whose text is safe to show,
because that is what those callers already handle.
"""
from __future__ import annotations

import asyncio
import contextlib
import time

from service import gmail_source as G
from service.providers.mail import accounts, identity, publish, wording
from service.providers.mail.base import PARTS, Account, AuthError, MailError, Provider

SYNC_TIMEOUT_S = 60.0
SEARCH_TIMEOUT_S = 8.0

# account -> why its newest Inbox read failed ("" or missing when it worked).
errors: dict[str, str] = {}
_shut: dict[str, str] = {}            # address -> why its saved password can't be opened now
_locks: dict[tuple[str, str], asyncio.Lock] = {}


def _mine() -> dict[str, Account]:
    """The accounts read here. An address that is also connected through Google is Google's
    (accounts.everyone says the same), so no mail is read or counted twice."""
    found = accounts.own()
    google = G.connected_accounts() if found else {}
    return {address: account for address, account in found.items() if address not in google}


def connected() -> dict[str, dict]:
    """The accounts here, in the shape gmail_source.connected_accounts uses."""
    return {address: {"auth_expired": account.auth_expired, "provider": account.kind}
            for address, account in _mine().items()}


def locked() -> dict[str, str]:
    """address -> what to tell the person, for each account whose saved password or sign-in can't
    be opened now (the keyring is locked or missing). Google's accounts too: they aren't in
    connected_accounts() while that lasts. Only what is already known; reads no keyring."""
    mine = accounts.own()
    return {**G.locked_accounts(), **{address: text for address, text in _shut.items() if address in mine}}


def owns(account: str) -> bool:
    return str(account or "").strip().lower() in _mine()


def _advice(exc: MailError) -> str:
    """What the person can do about it, as a sentence, or "" when only waiting helps."""
    if isinstance(exc, AuthError) or exc.kind in ("signin_expired", "imap_auth_failed", "not_connected"):
        return wording.RECONNECT_HINT
    return str(exc) if exc.kind in ("secret_store_locked", "secret_store_unavailable") else ""


@contextlib.contextmanager
def _plain_errors():
    """MailError as GmailError. Its `advice` keeps a server that is only away from being
    reported as a sign-in to repair."""
    try:
        yield
    except MailError as exc:
        told = G.GmailError(str(exc))
        told.advice = _advice(exc)
        raise told from None


def _provider(account: str) -> Provider:
    """The provider to ask now. A refused password is not tried again until reconnected: a
    server may lock the account after a few."""
    address = str(account or "").strip().lower()
    item = accounts.own().get(address)
    if item is not None and item.auth_expired:
        raise AuthError("The mail server no longer accepts the saved password.")
    return accounts.provider(address)


# --- syncing -----------------------------------------------------------------------------

def _every() -> dict[str, float]:
    return {"headers": G.HEADERS_EVERY, "history": G.HISTORY_EVERY, "raw": G.RAW_EVERY, "sent": G.SENT_EVERY}


async def sync_part(address: str, part: str, timeout: float = SYNC_TIMEOUT_S) -> bool:
    """Read one part of one account now. Never raises but for cancellation."""
    async with _locks.setdefault((address, part), asyncio.Lock()):
        account = accounts.own().get(address)
        if account is None or account.auth_expired:
            return False                # a refused password is not tried again until reconnected
        generation = accounts.generation(address)
        with publish.syncing(address):
            shut = False
            try:
                await asyncio.wait_for(accounts.provider(address).sync(part), timeout)
                problem = ""
            except AuthError as exc:
                await asyncio.to_thread(accounts.mark_expired, address, generation)
                problem = str(exc)
            except MailError as exc:
                problem, shut = str(exc), exc.kind in ("secret_store_locked", "secret_store_unavailable")
            except (TimeoutError, asyncio.TimeoutError):
                problem = "The mail server took too long to answer; showing the last mail Harbor read"
            except Exception as exc:  # noqa: BLE001 - one account never stops the others
                print(f"[mail] {part} failed: {type(exc).__name__}", flush=True)
                problem = "Harbor couldn't read this mailbox; showing the last mail it read"
            if not publish.current(address):
                return False
            if shut:
                _shut[address] = problem
            else:
                _shut.pop(address, None)
            if part == "headers":
                errors[address] = problem
            if problem:
                publish.failed(address, part, problem)
            return not problem


def _due(address: str, part: str, age: float) -> bool:
    last = publish.last.get(address, {}).get(part, 0.0)
    return not last or not 0 <= time.time() - last <= age


async def refresh(parts: tuple[str, ...] = ("headers",), max_age: float = 60.0, timeout: float = 12.0) -> None:
    """Read the parts older than `max_age` seconds, each with its own time limit."""
    async def one(address: str, part: str) -> None:
        # A part already being read in the background is waited for no longer than one read
        # here may take. That read says for itself how it went.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(sync_part(address, part, timeout), timeout + 1.0)
    await asyncio.gather(*(one(address, part) for address in _mine() for part in parts if _due(address, part, max_age)))


async def run() -> None:
    """Keep every account here current. Accounts and parts never wait for each other."""
    from service.tools import email_tools
    busy: dict[tuple[str, str], asyncio.Task] = {}
    try:
        while True:
            try:
                async with email_tools.persistence_off_loop():
                    email_tools.configure_external_accounts(G.connected_accounts())
                identity.publish()          # the Day plan email's own addresses, kept fresh
                for address in _mine():
                    for part in PARTS:
                        running = busy.get((address, part))
                        if (running is None or running.done()) and _due(address, part, _every()[part] - 1):
                            busy[(address, part)] = asyncio.create_task(sync_part(address, part))
            except Exception as exc:  # noqa: BLE001 - the loop must keep running
                print(f"[mail] sync pass failed: {type(exc).__name__}", flush=True)
            await asyncio.sleep(60)
    finally:
        for task in busy.values():
            task.cancel()


# --- what gmail_source's functions answer for these accounts --------------------------------

def sent_rows() -> list[dict]:
    here = _mine()
    return [{**row, "account": address} for address, rows in publish.sent_rows().items() if address in here
            for row in rows]


async def search_all_mail(terms: list[str], *, start: float | None, end: float | None, limit: int,
                          wanted: set[str] | None, missing: dict[str, str] | None = None) -> list[dict]:
    """As gmail_source.search_all_mail: an account that can't be read is left out, and
    `missing` gets {account: why}."""
    async def pages(address: str, rows: list[dict]) -> None:
        """Adds matches to `rows` until there are `limit`. Sent-only mail takes up places in what
        the server found, so more is asked for, older each time, until enough is left."""
        provider, seen, until = _provider(address), set(), end
        while len(rows) < limit:
            found = await provider.search(terms, start=start, end=until, limit=limit)
            if not publish.current(address):
                rows.clear()
                return
            fresh = []
            for message in found:
                rfc_id = G._mid_key(G._header(message.get("payload") or {}, "Message-ID"))
                keys = {message.get("id"), (rfc_id, message.get("internalDate")) if rfc_id else message.get("id")}
                if not keys & seen:
                    fresh.append(message)
                seen |= keys
            for message in fresh:
                labels = set(message.get("labelIds") or [])
                if labels & G._HIDDEN_LABELS or ("SENT" in labels and "INBOX" not in labels):
                    continue
                rows.append({"account": address, "record": publish.record(address, message),
                             "in_inbox": "INBOX" in labels})
            if len(found) < limit or not fresh:
                return
            # The oldest second again: the last page may have ended in the middle of it.
            until = min(int(message["internalDate"]) // 1000 for message in found) + 1

    async def one(address: str) -> list[dict]:
        rows: list[dict] = []
        why = ""
        with publish.syncing(address):
            try:
                await asyncio.wait_for(pages(address, rows), SEARCH_TIMEOUT_S)
            except MailError as exc:
                why = str(exc) if not isinstance(exc, AuthError) else f"{exc} {wording.RECONNECT_HINT}"
            except TimeoutError:
                why = "The mail server took too long to answer."
            except Exception as exc:  # noqa: BLE001 - one unreadable account never fails the search
                print(f"[mail] search failed: {type(exc).__name__}", flush=True)
                why = "Harbor couldn't search this mailbox."
            if not publish.current(address):
                return []               # removed or signed in again meanwhile
        if why and missing is not None:
            missing[address] = why          # also when some older mail is all that is missing
        return rows[:limit]
    chosen = [a for a in _mine() if wanted is None or a in wanted]
    return [row for rows in await asyncio.gather(*map(one, chosen)) for row in rows]


async def search_attachments(account: str, terms: list[str], start: float | None, end: float | None,
                             limit: int) -> list[dict]:
    with _plain_errors():
        found = await _provider(account).search(terms, start=start, end=end, limit=limit, attachments_only=True)
    rows = [row for message in found[:limit] if (row := G._attachment_message(account.lower(), message))]
    return sorted(rows, key=lambda row: row["ts"], reverse=True)


async def find_by_rfc_id(account: str, rfc_id: str) -> dict | None:
    with _plain_errors():
        message = await _provider(account).find(rfc_id)
    return G._attachment_message(account.lower(), message) if message else None


async def attachment_bytes(account: str, message_id: str, attachment_id: str) -> bytes:
    with _plain_errors():
        return await _provider(account).attachment(message_id, attachment_id, G.MAX_ATTACHMENT_BYTES)


def auth_results_for(account: str, message_id: str) -> list[str] | None:
    entry = publish.auth_entry(account, message_id)
    return list(entry["auth_results"]) if entry else None


def authenticated_for(account: str, message_id: str, from_address: str) -> tuple[bool, str] | None:
    """Never by Gmail's rule: in another provider's mailbox anyone could have written a
    header that claims to be Google's. A provider with no rule of its own proves nothing."""
    entry = publish.auth_entry(account, message_id)
    if not entry:
        return None
    if not entry["sender_address"] or str(from_address or "").strip().casefold() != entry["sender_address"]:
        return False, "sender differs from the fetched message"
    return False, "this mail provider's checks aren't known to Harbor"
