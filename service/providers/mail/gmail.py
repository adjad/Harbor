"""Gmail through Google's API: one connected Google account.

Reading is service/gmail_source.py's: the same sign-in, request helper, search rules and
attachment download, so nothing here keeps a token or a cache of its own. Sending is new:
one request to messages/send, made once, and only with an account whose owner allowed it
(gmail_source.ACCESS_SCOPES).

Google's answer decides what is said about a send (`_outcome`). A refusal that proves the
message wasn't taken is `not_attempted`; an answer that proves nothing is `unknown`. After
a success the sent message is read back, and one that went to anyone but the approved
people, or from another address, is `unknown` too: never "sent as you approved".
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import math
import time
from email.utils import getaddresses

import httpx

from service import gmail_source as G
from service.providers.mail.base import (MOST_COPIES, PARTS, SUCCEEDED, AuthError, Commit, MailError, MessageGone, Outgoing,
                                         Provider, SendResult, not_attempted, unknown)
from service.providers.mail.domains import to_ascii

SEND_URL = f"{G.API}/messages/send"
# The whole of `send`, token and read-back included. Under executor.SEND_TIMEOUT_S, so the
# answer is this module's and not the caller's "unknown".
TOTAL_S = 57.0
SEND_TIMEOUT_S = 50.0
# Well under SEND_TIMEOUT_S: a connection that was never made proves nothing was sent, and
# only if it is this that runs out.
CONNECT_TIMEOUT_S = 15.0
TOKEN_TIMEOUT_S = 15.0
READ_BACK_TIMEOUT_S = 8.0
# The access token must outlive the request it goes with.
TOKEN_LIFE_S = SEND_TIMEOUT_S + 60.0
READ_TIMEOUT_S = 20.0
_SENT_BATCH = 50                # kept after each, so a first read that is cut off isn't lost
MAX_ANSWER_BYTES = 64 * 1024
# Gmail's own tabs left out of mail memory, as gmail_source.tab_message_ids names them.
TABS = ("promotions", "social", "forums")
INDEX_HEADERS = ("From", "To", "Cc", "Subject", "Date", "Message-ID", "In-Reply-To", "References", "List-Id",
                 "List-Unsubscribe", "Precedence", "Auto-Submitted", "Authentication-Results")

NO_TRIAGE = "Harbor can't change mail in a Gmail account. Open the email in Gmail to do that."
EXPIRED = "Google sign-in expired. Reconnect in Settings."
UNREACHABLE = "Google couldn't be reached."
NOTHING_SENT = ", so nothing was sent."


def _refused(sentence: str, reason: str) -> SendResult:
    """not_attempted for a sentence written for reading too: it must also say nothing was sent."""
    return not_attempted(sentence if "nothing was sent" in sentence else f"{sentence} Nothing was sent.", reason)


def _thread(value) -> str:
    return value if isinstance(value, str) and G._SAFE_ID.fullmatch(value) else ""


class GmailProvider(Provider):
    kind = "gmail"

    def __init__(self, account) -> None:
        super().__init__(account)
        self._sent: dict[str, dict] = {}        # Sent headers already read, by message id

    # --- the account ------------------------------------------------------------------

    def _unusable(self) -> tuple[str, str]:
        """(why this account can't be used now, its reason), or ("", "")."""
        item = G.connected_accounts().get(self.address)
        if item is None:
            locked = G.locked_accounts().get(self.address)
            if locked:
                return locked, "signin_expired" if locked in G.NEEDS_RECONNECT else "secret_store_locked"
            return "That Google account isn't connected.", "not_connected"
        return (EXPIRED, "signin_expired") if item.get("auth_expired") else ("", "")

    @contextlib.asynccontextmanager
    async def _reading(self, timeout: float = READ_TIMEOUT_S):
        """An HTTP client bound to this account. Whatever goes wrong inside leaves as a
        MailError in Harbor's own words."""
        error, reason = self._unusable()
        if error:
            raise AuthError(error) if reason == "signin_expired" else MailError(error, reason)
        try:
            with G.bound_account(self.address):
                async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as http:
                    yield http
        except MailError:
            raise
        except G.GmailMessageGone:
            raise MessageGone() from None
        except G.GmailError:
            error, reason = self._unusable()
            if reason == "signin_expired":
                raise AuthError(error) from None
            raise MailError(error or "Google didn't answer this request. Try again in a minute.",
                            reason or "unreachable") from None
        except httpx.HTTPError:
            raise MailError(UNREACHABLE) from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise MailError("Google's answer couldn't be read.") from None

    async def check(self) -> None:
        async with self._reading() as http:
            profile = await G._get(http, "profile")
            if str(profile.get("emailAddress") or "").strip().lower() != self.address:
                raise AuthError("This sign-in belongs to another Google account. Reconnect in Settings.")

    # --- reading ----------------------------------------------------------------------

    async def sync(self, part: str) -> None:
        if part not in PARTS:
            raise ValueError(f"not a sync part: {part!r}")
        error, reason = self._unusable()
        if error:
            raise AuthError(error) if reason == "signin_expired" else MailError(error, reason)
        if await G._sync_account(self.address, (part,)):     # it publishes and records errors itself
            return
        error, reason = self._unusable()
        if reason == "signin_expired":
            raise AuthError(error)
        raise MailError(error or "Gmail couldn't be refreshed.", reason or "unreachable")

    async def _messages(self, http, ids: list[str], params: list[tuple[str, str]]) -> tuple[list[dict], int]:
        """(the messages, how many couldn't be read). One deleted since the listing is skipped."""
        gate = asyncio.Semaphore(G.FETCH_CONCURRENCY)
        failed: list[Exception] = []

        async def one(message_id: str) -> dict | None:
            async with gate:
                try:
                    message = await G._get(http, f"messages/{message_id}", params)
                    return message if isinstance(message, dict) and message.get("id") else None
                except G.GmailMessageGone:
                    return None
                except Exception as exc:  # noqa: BLE001 - only one message's own failure is kept
                    if not G._one_message_failed(exc):
                        raise
                    failed.append(exc)
                    return None

        found = [m for m in await asyncio.gather(*(one(i) for i in ids)) if m is not None]
        if failed and len(failed) == len(ids):
            raise failed[0]
        return found, len(failed)

    @staticmethod
    def _ids(listed: list) -> list[str]:
        return [i for i in listed if isinstance(i, str) and G._SAFE_ID.match(i)]

    async def search(self, terms: list[str], *, start: float | None, end: float | None,
                     limit: int, attachments_only: bool = False) -> list[dict]:
        query = [w for w in (G._search_word(t) for t in terms or []) if w]
        if attachments_only:
            query.append("has:attachment")
        for word, when in (("after", start), ("before", end)):
            if when and math.isfinite(when) and when > 0:
                query.append(f"{word}:{int(when)}")
        if not query:
            return []
        limit = max(1, min(int(limit), 50))
        async with self._reading() as http:
            ids = self._ids(await G._list_ids(http, limit, query=" ".join([*query, "-in:drafts"]), label=""))
            found, _ = await self._messages(http, ids, [("format", "full")])
        return G._noted(_newest(m for m in found if not G._HIDDEN_LABELS & set(m.get("labelIds") or [])))

    async def find(self, rfc_id: str) -> dict | None:
        bare = str(rfc_id or "").strip().strip("<>").strip()
        # Only what can stand in a search without being read as an operator.
        if not bare or len(bare) > 900 or any(c.isspace() or c in '"(){}' or not c.isprintable() for c in bare):
            return None
        async with self._reading() as http:
            ids = self._ids(await G._list_ids(http, 5, query=f"rfc822msgid:{bare}", label=""))
            for message_id in ids:
                try:
                    message = await G._get(http, f"messages/{message_id}", [("format", "full")])
                except G.GmailMessageGone:
                    continue
                found = G._header(message.get("payload") or {}, "Message-ID").strip().strip("<>").strip()
                if found.casefold() == bare.casefold() and not G._HIDDEN_LABELS & set(message.get("labelIds") or []):
                    return G._noted(message)
        return None

    async def copies(self, rfc_id: str) -> list[str]:
        bare = str(rfc_id or "").strip().strip("<>").strip()
        if not bare or len(bare) > 900 or any(c.isspace() or c in '"(){}' or not c.isprintable() for c in bare):
            return []
        found = []
        async with self._reading() as http:
            for message_id in self._ids(await G._list_ids(http, MOST_COPIES + 1, query=f"rfc822msgid:{bare}", label="")):
                try:
                    message = await G._get(http, f"messages/{message_id}", [
                        ("format", "metadata"), ("metadataHeaders", "Message-ID")])
                except G.GmailMessageGone:
                    continue
                same = G._header(message.get("payload") or {}, "Message-ID").strip().strip("<>").strip()
                if same.casefold() == bare.casefold() and not G._HIDDEN_LABELS & set(message.get("labelIds") or []):
                    found.append(message_id)
        return found

    async def raw(self, message_id: str, limit: int) -> bytes:
        if not _thread(message_id):
            raise MessageGone()
        async with self._reading(60.0) as http:
            size = (await G._get(http, f"messages/{message_id}", [("format", "minimal")])).get("sizeEstimate")
            if isinstance(size, int) and size > limit:
                raise MailError("That email is too large.", "too_large")
            text = (await G._get(http, f"messages/{message_id}", [("format", "raw")]))["raw"]
            data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        if len(data) > limit:
            raise MailError("That email is too large.", "too_large")
        return G._noted(data)

    async def attachment(self, message_id: str, attachment_id: str, limit: int) -> bytes:
        if not _thread(message_id) or not _thread(attachment_id):
            raise MailError("That attachment reference is not valid.", "not_found")
        async with self._reading():
            data = await G.attachment_bytes(self.address, message_id, attachment_id)
        if len(data) > limit:
            raise MailError("That attachment is too large to read.", "too_large")
        return data

    async def index(self, days: int, limit: int) -> tuple[list[dict], bool]:
        days, limit = max(1, int(days)), max(1, int(limit))
        recent = f"newer_than:{days}d"
        async with self._reading() as http:
            # One past the limit says whether more was there.
            inbox = self._ids(await G._list_ids(http, limit + 1, label="INBOX",
                                                query=" ".join([recent, *(f"-category:{t}" for t in TABS)])))
            sent = self._ids(await G._list_ids(http, limit + 1, label="SENT", query=recent))
            ids = list(dict.fromkeys([*inbox[:limit], *sent[:limit]]))
            found, failed = await self._messages(
                http, ids, [("format", "metadata"), *(("metadataHeaders", h) for h in INDEX_HEADERS)])
        capped = len(inbox) > limit or len(sent) > limit or len(found) > limit or bool(failed)
        return G._noted(_newest(found)[:limit]), capped

    async def sent(self, days: int, limit: int) -> list[dict]:
        """The list is Gmail's own now. Headers never change under an id, so those read before
        are kept: a first read cut off by its caller's time limit goes on from there."""
        async with self._reading() as http:
            ids = self._ids(await G._list_ids(http, limit + 1, label="SENT", query=f"newer_than:{max(1, int(days))}d"))
            if len(ids) > limit:
                raise MailError("There is too much sent mail to read.", "sent_incomplete")
            self._sent = {i: self._sent[i] for i in ids if i in self._sent}
            failed = 0
            missing = [i for i in ids if i not in self._sent]
            for start in range(0, len(missing), _SENT_BATCH):
                found, bad = await self._messages(http, missing[start:start + _SENT_BATCH], [
                    ("format", "metadata"), *(("metadataHeaders", h) for h in INDEX_HEADERS)])
                failed += bad
                self._sent.update({m["id"]: m for m in found})
        if failed:
            raise MailError("Some of your sent mail couldn't be read.", "sent_incomplete")
        return _newest(self._sent.values())

    # --- sending ----------------------------------------------------------------------

    async def send(self, outgoing: Outgoing, commit: Commit) -> SendResult:
        clock = asyncio.get_running_loop().time
        end = clock() + TOTAL_S
        payload = await self._ready(outgoing)
        if isinstance(payload, SendResult):
            return payload
        body, token = payload
        status, answer = 0, {}
        try:
            async with asyncio.timeout_at(min(end, clock() + SEND_TIMEOUT_S)):
                # No retry, no redirect, and a connection of its own: a reused one could
                # drop the request after Google had read it.
                async with httpx.AsyncClient(timeout=httpx.Timeout(SEND_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
                                             follow_redirects=False) as http:
                    if not commit.begin():
                        return not_attempted("Sending was cancelled" + NOTHING_SENT, "cancelled")
                    async with http.stream("POST", SEND_URL, content=body, headers={
                            "Authorization": f"Bearer {token}", "Content-Type": "application/json"}) as response:
                        status = response.status_code
                        answer = await _answer(response)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            return not_attempted("Google couldn't be reached" + NOTHING_SENT, "unreachable", never_left=True)
        except Exception:  # noqa: BLE001 - only `commit` knows whether the request began
            if not commit.begun:
                return not_attempted("Harbor couldn't send this email" + NOTHING_SENT, "failed")
            if status in (0, 200):
                return unknown()
            # Any other status is the whole answer; its body, cut off here, only picks the words.
        result = self._outcome(status, answer)
        if result.status != SUCCEEDED:
            return result
        return result if await self._as_approved(outgoing, result.provider_id, end) else unknown(
            "Gmail sent this email differently from what you approved. Check your Sent mail.")

    async def _ready(self, outgoing: Outgoing) -> SendResult | tuple[bytes, str]:
        """Everything that can be refused before the point of no return: (request body, access
        token), or why nothing was sent. Nothing here can send."""
        from service.providers.mail import compose
        try:
            error, reason = self._unusable()
            if error:
                return _refused(error, reason)
            if error := G.missing_access(self.address, "send"):
                return _refused(error, "scope_missing_send")
            if outgoing.account != self.address:
                return not_attempted("That email belongs to another account" + NOTHING_SENT, "invalid")
            if outgoing.thread_id and not _thread(outgoing.thread_id):
                return not_attempted("Harbor couldn't find that conversation" + NOTHING_SENT, "invalid")
            try:
                data = await asyncio.to_thread(compose.wire_bytes, outgoing)
            except compose.ComposeError as exc:
                return not_attempted(str(exc), "too_large" if "larger" in str(exc) else "invalid")
            if len(data) > compose.MAX_SEND_BYTES:
                return not_attempted("This email is larger than 25 MB" + NOTHING_SENT, "too_large")
            # Gmail delivers to whoever the headers name, so they must be the approved people.
            seen = compose.seen_by_server(data)
            if (seen["bcc"] or {*seen["to"], *seen["cc"]} != {r.casefold() for r in outgoing.recipients}
                    or seen["from"] != [outgoing.sender.casefold()]):
                return not_attempted("This email doesn't match what you approved" + NOTHING_SENT, "invalid")
            message = {"raw": base64.urlsafe_b64encode(data).decode("ascii")}
            if outgoing.thread_id:
                message["threadId"] = outgoing.thread_id
            return json.dumps(message).encode("ascii"), await self._token()
        except MailError as exc:
            if exc.kind != "unreachable":
                return _refused(str(exc), exc.kind)
            return not_attempted("Google couldn't be reached" + NOTHING_SENT, "unreachable")
        except TimeoutError:
            return not_attempted("Google couldn't be reached" + NOTHING_SENT, "unreachable")
        except Exception:  # noqa: BLE001 - before the request, whatever failed sent nothing
            return not_attempted("Harbor couldn't prepare this email" + NOTHING_SENT, "failed")

    async def _token(self) -> str:
        """An access token that will outlive the request."""
        cached = G._access.get(self.address)
        if cached and cached.get("expires", 0) - time.time() < TOKEN_LIFE_S:
            G._access.pop(self.address, None)
        async with asyncio.timeout(TOKEN_TIMEOUT_S), self._reading(TOKEN_TIMEOUT_S) as http:
            token = await G.access_token(http)
            if G._access.get(self.address, {}).get("expires", 0) - time.time() < TOKEN_LIFE_S:
                raise MailError("Google's sign-in ran out too soon.")
            if not G.still_connected():
                raise MailError("That Google account was just disconnected.", "not_connected")
            return token

    def _outcome(self, status: int, answer: dict) -> SendResult:
        if status == 200:
            sent = _thread(answer.get("id"))
            return SendResult(SUCCEEDED, provider_id=sent) if sent else unknown()
        if status == 401:
            G._access.pop(self.address, None)
            return not_attempted("Google didn't accept this sign-in" + NOTHING_SENT + " Try again, or reconnect "
                                 "in Settings.", "signin_expired")
        if status == 403:
            reasons = _reasons(answer)
            if reasons & {"insufficientpermissions", "access_token_scope_insufficient"}:
                return _refused(G._NEEDS["send"][1].format(account=self.address), "scope_missing_send")
            if reasons & (G._RATE_LIMIT_REASONS | {"rate_limit_exceeded"}):
                status = 429
        if status == 429:
            return not_attempted("Gmail's sending limit was reached" + NOTHING_SENT + " Try again later.",
                                 "provider_rate_limited")
        if status == 413:
            return not_attempted("Gmail says this email is too large" + NOTHING_SENT, "too_large")
        if status in (400, 403, 404):
            return not_attempted("Gmail refused this email" + NOTHING_SENT, "refused")
        return unknown()                 # 408, any 5xx, a redirect, anything unforeseen

    async def _as_approved(self, outgoing: Outgoing, message_id: str, end: float) -> bool:
        """False only when the sent message was read back and differs from the approved one.
        One that can't be read back was still accepted: that stays a success."""
        try:
            limit = min(end, asyncio.get_running_loop().time() + READ_BACK_TIMEOUT_S)
            async with asyncio.timeout_at(limit), self._reading(READ_BACK_TIMEOUT_S) as http:
                message = await G._get(http, f"messages/{message_id}", [
                    ("format", "metadata"), *(("metadataHeaders", h) for h in ("From", "To", "Cc", "Bcc", "Subject"))])
            payload = message.get("payload")
            if not isinstance(payload, dict) or not payload.get("headers"):
                return True
            approved = outgoing.message
            same = (_addresses(payload, "From") == _wire({outgoing.sender})
                    and all(_addresses(payload, name) == _wire({a for _n, a in getaddresses(
                        [str(v) for v in approved.get_all(name, [])]) if a}) for name in ("To", "Cc", "Bcc"))
                    and _words(G._decode(G._header(payload, "Subject"))) == _words(str(approved.get("Subject", ""))))
            return same and (not outgoing.thread_id or message.get("threadId") == outgoing.thread_id)
        except Exception:  # noqa: BLE001 - not read back, so nothing learned
            return True

    async def triage(self, rfc_id: str, operation: str, on: bool) -> None:
        raise MailError(NO_TRIAGE, "scope_missing_modify")


# --- small helpers -----------------------------------------------------------------------

def _newest(messages) -> list[dict]:
    def when(message: dict) -> int:
        try:
            return int(message.get("internalDate") or 0)
        except (TypeError, ValueError):
            return 0
    return sorted(messages, key=when, reverse=True)


async def _answer(response: httpx.Response) -> dict:
    """The JSON object Google answered, or {} when it is too big or isn't one."""
    data = bytearray()
    async for chunk in response.aiter_bytes():
        data += chunk
        if len(data) > MAX_ANSWER_BYTES:
            return {}
    try:
        answer = json.loads(bytes(data))
    except (ValueError, RecursionError):
        return {}
    return answer if isinstance(answer, dict) else {}


def _reasons(answer: dict) -> set[str]:
    error = answer.get("error")
    found = set()
    for key in ("errors", "details") if isinstance(error, dict) else ():
        items = error.get(key)
        found |= {str(i.get("reason") or "").lower() for i in (items if isinstance(items, list) else [])
                  if isinstance(i, dict)}
    return found


def _wire(addresses: set[str]) -> set[str]:
    """Lower case, with an international domain in its ASCII form, so one address is one text."""
    out = set()
    for address in addresses:
        local, _, domain = address.strip().casefold().rpartition("@")
        with contextlib.suppress(UnicodeError):
            domain = to_ascii(domain)
        out.add(f"{local}@{domain}")
    return out


def _addresses(payload: dict, name: str) -> set[str]:
    """Every address in this header, however often it appears, read before names are decoded."""
    values = [str(h.get("value") or "") for h in payload.get("headers") or []
              if isinstance(h, dict) and str(h.get("name") or "").lower() == name.lower()]
    return _wire({a for _n, a in getaddresses(values) if a})


def _words(text: str) -> str:
    return " ".join(text.split())
