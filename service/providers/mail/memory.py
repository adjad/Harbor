"""What service/mail_memory/bridge.py answers on Linux, from the connected accounts.

On a Mac the app reads these from Mail's own files. Here each account's provider lists its
Inbox and Sent headers and hands over one message at a time. The rows have the same fields,
and a message's `rowid` is a number made from its account and its id there, so it stays the
same between runs.
"""
from __future__ import annotations

import asyncio
import hashlib
import time

from service import gmail_source as G
from service.mail_memory.bridge import SENT_DAYS_MAX, BridgeError
from service.providers.mail import accounts
from service.providers.mail.base import MailError, MessageGone

INDEX_LIMIT = 4000              # messages per account
SENT_LIMIT = 4000               # sent messages per account, within SENT_DAYS_MAX days
MAX_BODY_BYTES = 8 * 1024 * 1024
INDEX_FRESH_S = 120.0           # several readers ask within the same minute

_known: dict[int, tuple[str, str]] = {}                 # rowid -> (account, id at the provider)
_cache: dict[str, tuple[float, int, int, list[dict], bool]] = {}   # account -> (read at, generation, days, rows, capped)
_locks: dict[str, asyncio.Lock] = {}
_erased: set[str] = set()       # disconnected since Harbor started


def _number(*parts: str) -> int:
    return int.from_bytes(hashlib.sha256("\x00".join(parts).encode("utf-8", "replace")).digest()[:7], "big") or 1


def _bulk(payload: dict) -> bool:
    """Mail sent to many people at once, by its own headers."""
    if G._header(payload, "List-Unsubscribe") or G._header(payload, "List-Id"):
        return True
    return G._header(payload, "Precedence").strip().casefold() in ("bulk", "list", "junk")


def _row(account: str, message: dict) -> dict | None:
    labels = set(message.get("labelIds") or [])
    box = "inbox" if "INBOX" in labels else "sent" if "SENT" in labels else ""
    meta = G.parse_metadata(message)
    if not box or not meta["id"] or meta["ts"] <= 0:
        return None
    payload = message.get("payload") or {}
    root = (G._header(payload, "References").split() or G._header(payload, "In-Reply-To").split()
            or [meta["message_id"]])[0]
    rowid = _number(account, meta["id"])
    _known[rowid] = (account, meta["id"])
    return {"rowid": rowid, "account": account[:80], "box": box, "ts": float(meta["ts"]), "sent_ts": float(meta["ts"]),
            "message_id": meta["message_id"][:300], "conversation_id": _number(account, root) if root else 0,
            "subject": meta["subject"][:300], "sender": (meta.get("sender_address") or "")[:200],
            "sender_name": meta["name"][:200], "bulk": _bulk(payload), "category": -1,
            "rfc_message_id": meta["message_id"][:300], "_to": meta.get("to") or ""}


async def _account_index(address: str, days: int) -> tuple[list[dict], bool]:
    async with _locks.setdefault(address, asyncio.Lock()):
        generation = accounts.generation(address)
        held = _cache.get(address)
        if held and held[1] == generation and held[2] >= days and 0 <= time.time() - held[0] < INDEX_FRESH_S:
            return held[3], held[4]
        messages, capped = await accounts.provider(address).index(days, INDEX_LIMIT)
        if accounts.generation(address) != generation:
            raise MailError("That account was disconnected.", "not_connected")
        rows = [row for message in messages if (row := _row(address, message))]
        _cache[address] = (time.time(), generation, days, rows, capped)
        return rows, capped


async def _index(days: int, timeout: float) -> tuple[list[dict], bool]:
    """Every account's rows of the last `days`. When one can't be read, the others' rows are
    returned, marked as cut short."""
    everyone, locked = accounts.everyone(), accounts.locked()
    if not everyone:
        raise BridgeError("signin_locked" if locked else "no_mail_account")
    usable = [address for address, account in everyone.items() if not account.auth_expired]
    if not usable:
        raise BridgeError("signin_expired")

    async def one(address: str):
        try:
            return await asyncio.wait_for(_account_index(address, days), timeout)
        except (TimeoutError, asyncio.TimeoutError):
            return BridgeError("index_timeout")
        except MailError as exc:
            return BridgeError(exc.kind[:40])
    answers = await asyncio.gather(*map(one, usable))
    problems = [a for a in answers if isinstance(a, BridgeError)]
    found = [a for a in answers if not isinstance(a, BridgeError)]
    if not found:
        raise problems[0]
    oldest = time.time() - days * 86400
    rows = [row for part, _capped in found for row in part if row["ts"] >= oldest]
    return sorted(rows, key=lambda row: row["ts"], reverse=True), (
        # An account left out (offline, locked, or its sign-in expired) makes this an incomplete read.
        # mail_memory.runner forgets an account it misses in several complete ones.
        len(found) < len(everyone) or bool(locked - everyone.keys()) or any(capped for _part, capped in found))


async def read_index(days: int, timeout: float) -> tuple[list[dict], bool]:
    rows, capped = await _index(max(1, int(days)), timeout)
    return [{k: v for k, v in row.items() if k != "_to"} for row in rows], capped


async def read_body(rowid: int, timeout: float) -> tuple[bytes | None, str]:
    """None is final for that message (callers count it as read): it is gone, or too large.
    Anything that may work later raises."""
    where = _known.get(int(rowid))
    if where is None or where[0] not in accounts.everyone():
        raise BridgeError("unknown_row")    # not listed since Harbor started: the next index names it
    try:
        data = await asyncio.wait_for(accounts.provider(where[0]).raw(where[1], MAX_BODY_BYTES), timeout)
    except MessageGone:
        return None, "not_on_disk"
    except (TimeoutError, asyncio.TimeoutError):
        raise BridgeError("body_timeout") from None
    except MailError as exc:
        if exc.kind == "too_large":
            return None, "too_large"
        raise BridgeError("body_failed") from None
    return data, ""


async def read_sent(days: int, timeout: float) -> tuple[list[dict], bool]:
    """Every account's Sent, asked of its server now and never kept, or a BridgeError. Callers
    take an answer that isn't here as "you never replied", so one account that can't be read in
    full (offline, expired, locked) fails the whole read. Never cut short: the flag is False."""
    from email.utils import getaddresses
    days = max(1, min(int(days), SENT_DAYS_MAX))
    everyone, locked = accounts.everyone(), accounts.locked()
    if locked - everyone.keys():
        raise BridgeError("signin_locked")
    if not everyone:
        raise BridgeError("no_mail_account")
    if any(account.auth_expired for account in everyone.values()):
        raise BridgeError("signin_expired")

    async def one(address: str) -> list[dict]:
        generation = accounts.generation(address)
        messages = await accounts.provider(address).sent(days, SENT_LIMIT)
        if accounts.generation(address) != generation:
            raise MailError("That account was disconnected.", "not_connected")
        # A copy to oneself carries both labels; here it is sent mail.
        rows = [_row(address, {**message, "labelIds": ["SENT"]}) for message in messages]
        if None in rows:
            raise MailError("Some of your sent mail couldn't be read.", "sent_incomplete")
        return rows
    try:
        answers = await asyncio.wait_for(asyncio.gather(*map(one, everyone)), timeout)
    except (TimeoutError, asyncio.TimeoutError):
        raise BridgeError("sent_timeout") from None
    except MailError as exc:
        raise BridgeError(exc.kind[:40]) from None
    if accounts.everyone().keys() != everyone.keys():
        raise BridgeError("accounts_changed")
    out = []
    for row in sorted((row for part in answers for row in part), key=lambda row: row["ts"], reverse=True):
        to = [address for _name, address in getaddresses([row["_to"]]) if "@" in address]
        out.append({"ts": row["ts"], "account": row["account"], "subject": row["subject"],
                    "rfc_message_id": row["rfc_message_id"], "to": [a[:200] for a in to[:5]], "recipients": len(to)})
    return out, False


def forget(address: str) -> None:
    _cache.pop(address, None)
    for rowid in [r for r, (account, _id) in _known.items() if account == address]:
        _known.pop(rowid, None)


def erase(address: str, *, archives: bool = True) -> str:
    """Delete what mail memory kept and learned from one disconnected account. Blocks.

    With `archives`, the same erase reaches the older copies the storage move archived
    (gmail_source.erase_account_data passes False: it erases them itself, for every store
    an account's rows can be in)."""
    from service.mail_memory import profile_facts
    from service.mail_memory.store import store
    from service.storage.consolidate import account_cleaners, erase_archives, locate
    from service.memory.facts import store as facts
    forget(address)
    _erased.add(address)
    if locate("mail_memory").exists():
        memory = store()
        profile_facts.forget_accounts(memory, facts, {address})
        done = f"erased {memory.erase_account(address)}"
    else:
        done = "erased 0"
    if not archives:
        return done
    archived = erase_archives(wipe=frozenset(), clean=account_cleaners(address))
    return done if archived.ok else f"{done}; archived copies {archived.summary()}"


def erase_returned(memory) -> None:
    """Erase again what a listing begun before a disconnect wrote back after it. Only
    accounts erase() was called for: an account list that can't be read erases nothing."""
    for address in sorted(_erased - set(accounts.everyone())):
        memory.erase_account(address)


async def recognize_text(jpeg: bytes, timeout: float) -> tuple[str, float]:
    """Read by the on-device text reader (service/linux/voice/ocr.py), when it is installed."""
    try:
        from service.linux.voice import ocr
    except ImportError:
        raise BridgeError("recognize_unavailable") from None
    try:
        return await ocr.recognize(jpeg, timeout)
    except ocr.OcrError as exc:
        raise BridgeError(str(getattr(exc, "code", "") or exc)[:40]) from None
