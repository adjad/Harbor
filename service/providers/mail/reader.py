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
from service.providers.mail import accounts, publish
from service.providers.mail.base import PARTS, AuthError, MailError

SYNC_TIMEOUT_S = 60.0
SEARCH_TIMEOUT_S = 8.0

# account -> why its newest Inbox read failed ("" or missing when it worked).
errors: dict[str, str] = {}
_shut: dict[str, str] = {}            # address -> why its saved password can't be opened now
_locks: dict[tuple[str, str], asyncio.Lock] = {}


def connected() -> dict[str, dict]:
    """The accounts here, in the shape gmail_source.connected_accounts uses."""
    return {address: {"auth_expired": account.auth_expired, "provider": account.kind}
            for address, account in accounts.own().items()}


def locked() -> dict[str, str]:
    """address -> what to tell the person, for each account whose saved password or sign-in can't
    be opened now (the keyring is locked or missing). Google's accounts too: they aren't in
    connected_accounts() while that lasts. Only what is already known; reads no keyring."""
    mine = accounts.own()
    return {**G.locked_accounts(), **{address: text for address, text in _shut.items() if address in mine}}


def owns(account: str) -> bool:
    return str(account or "").strip().lower() in accounts.own()


@contextlib.contextmanager
def _plain_errors():
    try:
        yield
    except MailError as exc:
        raise G.GmailError(str(exc)) from None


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
    await asyncio.gather(*(sync_part(address, part, timeout) for address in accounts.own()
                           for part in parts if _due(address, part, max_age)))


async def run() -> None:
    """Keep every account here current. Accounts and parts never wait for each other."""
    from service.tools import email_tools
    busy: dict[tuple[str, str], asyncio.Task] = {}
    try:
        while True:
            try:
                async with email_tools.persistence_off_loop():
                    email_tools.configure_external_accounts(G.connected_accounts())
                for address in accounts.own():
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
    here = accounts.own()
    return [{**row, "account": address} for address, rows in publish.sent_rows().items() if address in here
            for row in rows]


async def search_all_mail(terms: list[str], *, start: float | None, end: float | None, limit: int,
                          wanted: set[str] | None) -> list[dict]:
    """As gmail_source.search_all_mail: an account that can't be read is left out."""
    async def one(address: str) -> list[dict]:
        try:
            found = await asyncio.wait_for(
                accounts.provider(address).search(terms, start=start, end=end, limit=limit), SEARCH_TIMEOUT_S)
        except (MailError, TimeoutError, asyncio.TimeoutError):
            return []
        except Exception as exc:  # noqa: BLE001 - one unreadable account never fails the search
            print(f"[mail] search failed: {type(exc).__name__}", flush=True)
            return []
        rows = []
        for message in found[:limit]:
            labels = set(message.get("labelIds") or [])
            if labels & G._HIDDEN_LABELS or ("SENT" in labels and "INBOX" not in labels):
                continue
            rows.append({"account": address, "record": publish.record(address, message), "in_inbox": "INBOX" in labels})
        return rows
    chosen = [a for a, item in accounts.own().items() if not item.auth_expired and (wanted is None or a in wanted)]
    return [row for rows in await asyncio.gather(*map(one, chosen)) for row in rows]


async def search_attachments(account: str, terms: list[str], start: float | None, end: float | None,
                             limit: int) -> list[dict]:
    with _plain_errors():
        found = await accounts.provider(account).search(terms, start=start, end=end, limit=limit, attachments_only=True)
    rows = [row for message in found[:limit] if (row := G._attachment_message(account.lower(), message))]
    return sorted(rows, key=lambda row: row["ts"], reverse=True)


async def find_by_rfc_id(account: str, rfc_id: str) -> dict | None:
    with _plain_errors():
        message = await accounts.provider(account).find(rfc_id)
    return G._attachment_message(account.lower(), message) if message else None


async def attachment_bytes(account: str, message_id: str, attachment_id: str) -> bytes:
    with _plain_errors():
        return await accounts.provider(account).attachment(message_id, attachment_id, G.MAX_ATTACHMENT_BYTES)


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
