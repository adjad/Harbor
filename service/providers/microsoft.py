"""Microsoft accounts on Linux: the sign-in, and the one way Harbor asks Microsoft Graph anything.

Mail (providers/mail/graph.py) and contacts (providers/contacts/microsoft.py) share this.

Hidden until it can work: a sign-in needs the id of an app registered with Microsoft, which only
Harbor's owner can make. It is read from service/microsoft_client.json, {"client_id": "..."}. Without
it there is no Microsoft row in Settings, a saved Microsoft account is left out everywhere
(accounts.own), and nothing here makes a request. The id is public; Harbor is a public client and
has no secret to keep.

The sign-in is the authorization code flow with PKCE, in the person's own browser, back to a
listener on this computer. Only the refresh token is kept, and only in service/linux/secrets.py.
Microsoft issues a new refresh token with most access tokens: it is stored and read back before that
access token is used, and when the store refuses, the access token is dropped unused.

Errors are MailError with Harbor's own sentences: never an answer's text, a token or a code.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import re
import threading
import time
import weakref
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx

from service import hostplatform
from service.providers.mail.base import MODIFY, READ, SEND, Account, AuthError, MailError

CLIENT_PATH = Path(__file__).resolve().parents[1] / "microsoft_client.json"
_CLIENT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

# "common": work, school and personal accounts.
AUTHORIZE_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
GRAPH = "https://graph.microsoft.com/v1.0"

# --- what is asked for --------------------------------------------------------------------

PROFILE = "User.Read"                       # whose mailbox this is
MAIL_READ, MAIL_WRITE, MAIL_SEND = "Mail.Read", "Mail.ReadWrite", "Mail.Send"
CALENDAR_WRITE = "Calendars.ReadWrite"
CONTACTS_READ, CONTACTS_WRITE = "Contacts.Read", "Contacts.ReadWrite"
OFFLINE = "offline_access"                  # a refresh token; never listed in an answer
# Sending also needs Mail.ReadWrite: the message is made as a draft and read back before it goes,
# because a message sent in one step leaves nothing to check and no id (graph.py).
ACCESS_SCOPES: dict[str, tuple[str, ...]] = {
    "read": (MAIL_READ, CONTACTS_READ),
    "send": (MAIL_WRITE, MAIL_SEND, CONTACTS_READ),
    "contacts": (MAIL_READ, CONTACTS_WRITE),
    "full": (MAIL_WRITE, MAIL_SEND, CONTACTS_WRITE),
    # For the calendar. Settings doesn't offer it until Harbor reads Microsoft calendars.
    "calendar": (MAIL_READ, CONTACTS_READ, CALENDAR_WRITE),
}
_KNOWN = {s.lower(): s for s in (PROFILE, MAIL_READ, MAIL_WRITE, MAIL_SEND, CALENDAR_WRITE, CONTACTS_READ,
                                 CONTACTS_WRITE)}
_COVERS = {MAIL_WRITE: MAIL_READ, CONTACTS_WRITE: CONTACTS_READ}

HIDDEN = "This build of Harbor can't connect Microsoft accounts."
EXPIRED = "Microsoft sign-in expired. Reconnect in Settings."
UNREACHABLE = "Microsoft couldn't be reached."
GONE = "That account isn't connected."
CHANGED = "That account was just disconnected or signed in again."
CANCELLED = "The Microsoft sign-in was cancelled. Nothing changed."
NEEDS_ADMIN = ("Your organization doesn't let you connect apps like Harbor yourself. Its administrator has to allow "
               "it first. Nothing changed.")
NOT_FINISHED = "Microsoft didn't finish the sign-in. Try again."
NO_MAILBOX = ("Harbor couldn't open a mailbox with that Microsoft account. Check that it has Outlook mail, "
              "then try again.")
CONNECTED = "Microsoft connected. You can close this tab and return to Harbor."

TOKEN_TIMEOUT_S = 15.0
SIGNIN_TIMEOUT_S = 300.0
MAX_TOKEN_ANSWER = 128 * 1024
MAX_JSON = 32 * 1024 * 1024
CONCURRENT = 4                              # Microsoft's limit for one mailbox
_LIFE_S = 120.0                             # the least an access token must still last


def client_id() -> str:
    """The registered app's id, or "" when this build has none. "" on a Mac, always."""
    if not hostplatform.IS_LINUX:
        return ""
    try:
        data = json.loads(CLIENT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    value = data.get("client_id") if isinstance(data, dict) else None
    value = value.strip().lower() if isinstance(value, str) else ""
    return value if _CLIENT_ID.fullmatch(value) else ""


def _client_id() -> str:
    found = client_id()
    if not found:
        raise MailError(HIDDEN, "not_connected")
    return found


# --- what an account may do -----------------------------------------------------------------

def scopes_of(account: Account | None) -> set[str]:
    """What the person allowed this account, reading included where writing was allowed."""
    held = account.detail.get("scopes") if account is not None and account.kind == "graph" else None
    found = {s for s in (held if isinstance(held, list) else []) if isinstance(s, str)}
    return found | {_COVERS[s] for s in found if s in _COVERS}


def account(address: str) -> Account | None:
    from service.providers.mail import accounts
    found = accounts.own().get(str(address or "").strip().lower())
    return found if found is not None and found.kind == "graph" else None


def _least(scopes) -> list[str]:
    """Without the read permissions that a write one already covers."""
    found = set(scopes)
    return sorted(found - {_COVERS[s] for s in found if s in _COVERS})


def _capabilities(scopes: set[str]) -> frozenset:
    return frozenset({READ} | ({MODIFY} if MAIL_WRITE in scopes else set())
                     | ({SEND} if {MAIL_WRITE, MAIL_SEND} <= scopes else set()))


def _granted(answer: dict, asked: list[str]) -> set[str]:
    """What Microsoft granted of what was asked. It may list more (an earlier consent): what the
    person didn't choose now isn't used."""
    wanted = {*asked, *(_COVERS[s] for s in asked if s in _COVERS)}
    listed = answer.get("scope")
    if not isinstance(listed, str):
        return wanted                       # left out when it is exactly what was asked
    names = {_KNOWN.get(s.rsplit("/", 1)[-1].lower(), "") for s in listed.split()}
    names |= {_COVERS[s] for s in names if s in _COVERS}
    return wanted & names


# --- the token endpoint ------------------------------------------------------------------------

async def _bounded(response: httpx.Response, limit: int) -> bytes:
    data = bytearray()
    async for chunk in response.aiter_bytes():
        data += chunk
        if len(data) > limit:
            raise MailError("Microsoft's answer was too large.", "too_large")
    return bytes(data)


def _object(data: bytes) -> dict:
    try:
        value = json.loads(data) if data else {}
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


async def _token_request(form: dict[str, str]) -> tuple[int, dict]:
    try:
        async with asyncio.timeout(TOKEN_TIMEOUT_S):
            async with httpx.AsyncClient(timeout=TOKEN_TIMEOUT_S, follow_redirects=False) as http:
                async with http.stream("POST", TOKEN_URL, data=form,
                                       headers={"Accept": "application/json"}) as response:
                    return response.status_code, _object(await _bounded(response, MAX_TOKEN_ANSWER))
    except (httpx.HTTPError, TimeoutError):
        raise MailError(UNREACHABLE) from None


def _text(answer: dict, key: str) -> str:
    value = answer.get(key)
    return value if isinstance(value, str) and value and not any(c.isspace() for c in value) else ""


# address -> {token, expires, generation}. Memory only.
_access: dict[str, dict] = {}
_locks: dict[str, threading.Lock] = {}
_tasks: set[asyncio.Task] = set()


def forget_access(address: str) -> None:
    """Microsoft refused this access token: get another for the next request."""
    _access.pop(address, None)


def _held(address: str, generation: int, life: float) -> str:
    held = _access.get(address)
    return held["token"] if held and held["generation"] == generation and held["expires"] - time.time() > life else ""


async def access_token(address: str, life: float = _LIFE_S) -> str:
    """An access token good for `life` more seconds. AuthError when the person must sign in again;
    MailError when there can't be one now."""
    from service.providers.mail import accounts
    _client_id()
    found = account(address)
    if found is None:
        raise MailError(GONE, "not_connected")
    if found.auth_expired:
        raise AuthError(EXPIRED)
    generation = accounts.generation(address)
    if token := _held(address, generation, life):
        return token
    # On its own: a caller that stops waiting must not lose the refresh token just issued.
    task = asyncio.ensure_future(_refresh(address, found, generation, life))
    _tasks.add(task)

    def done(finished: asyncio.Task) -> None:
        _tasks.discard(finished)
        if not finished.cancelled():
            finished.exception()
    task.add_done_callback(done)
    return await asyncio.shield(task)


async def _refresh(address: str, found: Account, generation: int, life: float) -> str:
    from service.providers.mail import accounts
    lock = _locks.setdefault(address, threading.Lock())     # callers may be on different event loops
    while not lock.acquire(blocking=False):
        await asyncio.sleep(0.02)
    try:
        if token := _held(address, generation, life):
            return token
        saved = await asyncio.to_thread(accounts.secret, address, "graph")
        if accounts.generation(address) != generation:
            raise MailError(CHANGED, "not_connected")
        status, answer = await _token_request({
            "client_id": _client_id(), "grant_type": "refresh_token", "refresh_token": saved,
            "scope": " ".join([*found.detail.get("scopes", []), OFFLINE])})
        token = _text(answer, "access_token")
        if status != 200 or not token:
            if status in (400, 401) and answer.get("error") in ("invalid_grant", "interaction_required",
                                                                "consent_required", "login_required"):
                await asyncio.to_thread(accounts.mark_expired, address, generation)
                raise AuthError(EXPIRED)
            if status == 429:
                raise MailError("Microsoft asked Harbor to slow down. Try again in a few minutes.",
                                "provider_rate_limited")
            raise MailError("Microsoft didn't accept Harbor's request to sign in. Try again later.")
        renewed = _text(answer, "refresh_token")
        if renewed and renewed != saved:
            # Stored and read back first. If that fails nothing from this answer is used.
            await asyncio.to_thread(accounts.renew_secret, address, "graph", renewed, generation)
        if accounts.generation(address) != generation:
            raise MailError(CHANGED, "not_connected")
        seconds = answer.get("expires_in")
        seconds = float(seconds) if isinstance(seconds, (int, float)) and 0 < seconds < 10 ** 6 else 0.0
        if seconds <= life:
            raise MailError("Microsoft's sign-in ran out too soon.")
        _access[address] = {"token": token, "expires": time.time() + seconds, "generation": generation}
        return token
    finally:
        lock.release()


# --- Microsoft Graph -----------------------------------------------------------------------------

_gates: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()     # event loop -> {address: Semaphore}
_slow_until: dict[str, float] = {}                                  # address -> when reads may go on


def _gate(address: str) -> asyncio.Semaphore:
    return _gates.setdefault(asyncio.get_running_loop(), {}).setdefault(address, asyncio.Semaphore(CONCURRENT))


def segment(value: str) -> str:
    """An id as one part of a path, whatever is in it."""
    return quote(value, safe="")


def _retry_after(headers) -> float:
    try:
        return min(max(float(headers.get("retry-after", "30")), 1.0), 3600.0)
    except ValueError:
        return 30.0


def refusal(status: int, answer: dict) -> MailError:
    """What an answer other than success means, in Harbor's words. `kind`: signin_expired,
    refused, not_found, conflict, too_large, provider_rate_limited or unreachable."""
    error = answer.get("error")
    code = str(error.get("code") or "") if isinstance(error, dict) else ""
    if status == 401:
        return AuthError(EXPIRED)
    if status == 404:
        if code in ("MailboxNotEnabledForRESTAPI", "MailboxNotSupportedForRESTAPI"):
            return MailError(NO_MAILBOX, "refused")
        return MailError("Microsoft no longer has that.", "not_found")
    if status in (409, 412):
        return MailError("That changed at Microsoft in the meantime. Try again.", "conflict")
    if status == 413:
        return MailError("Microsoft says this is too large.", "too_large")
    if status == 429:
        return MailError("Microsoft asked Harbor to slow down. Try again in a few minutes.", "provider_rate_limited")
    if status == 403:
        return MailError("Microsoft didn't allow that for this account. Your organization may not permit it.",
                         "refused")
    if 400 <= status < 500 and status != 408:
        return MailError("Microsoft didn't accept that request.", "refused")
    return MailError("Microsoft had a problem. Try again in a minute.")


class Graph:
    """Requests for one account: `async with Graph(address) as graph`. Reads are asked again once
    with a fresh access token when Microsoft refuses the one used; a change never is."""

    def __init__(self, address: str, *, timeout: float = 30.0):
        self.address = address
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(timeout, 15.0)),
                                       follow_redirects=False)

    async def __aenter__(self) -> Graph:
        return self

    async def __aexit__(self, *_exc) -> None:
        await self._http.aclose()

    def _url(self, where: str) -> str:
        """A path below GRAPH, or a next-page link of Graph's own. The token goes nowhere else."""
        if where.startswith("/"):
            return GRAPH + where
        if not where.startswith(GRAPH + "/") or urlsplit(where).fragment:
            raise MailError("Microsoft's answer couldn't be read.")
        return where

    async def _once(self, method: str, url: str, limit: int, **request) -> tuple[int, bytes, httpx.Headers]:
        token = await access_token(self.address)
        headers = {"Authorization": f"Bearer {token}", "Prefer": 'IdType="ImmutableId"', **request.pop("headers", {})}
        try:
            async with _gate(self.address), self._http.stream(method, url, headers=headers, **request) as response:
                # An error's text is only looked at for its code.
                most = limit if response.status_code < 300 else MAX_TOKEN_ANSWER
                return response.status_code, await _bounded(response, most), response.headers
        except httpx.HTTPError:
            raise MailError(UNREACHABLE) from None

    async def _read(self, where: str, params: dict | None, limit: int) -> bytes:
        if (wait := _slow_until.get(self.address, 0.0) - time.monotonic()) > 0 and wait <= 3600:
            raise refusal(429, {})
        url = self._url(where)
        for again in (False, True):
            status, data, headers = await self._once("GET", url, limit, **({"params": params} if params else {}))
            if status == 200:
                return data
            if status == 401:
                forget_access(self.address)
                if not again:
                    continue
            if status in (429, 503):
                _slow_until[self.address] = time.monotonic() + _retry_after(headers)
            raise refusal(status, _object(data))
        raise AssertionError

    async def get(self, where: str, params: dict | None = None, *, limit: int = MAX_JSON) -> dict:
        answer = _object(await self._read(where, params, limit))
        if not answer:
            raise MailError("Microsoft's answer couldn't be read.")
        return answer

    async def get_bytes(self, where: str, limit: int) -> bytes:
        return await self._read(where, None, limit)

    async def pages(self, where: str, params: dict | None = None, *, most: int = 1000):
        """Each page's whole answer, until the last or `most` pages."""
        seen = set()
        for _ in range(most):
            answer = await self.get(where, params)
            yield answer
            where, params = answer.get("@odata.nextLink"), None
            if not isinstance(where, str) or not where:
                return
            if where in seen:
                raise MailError("Microsoft's answer couldn't be read.")
            seen.add(where)

    async def change(self, method: str, path: str, *, body: dict | None = None, text: bytes | None = None,
                     headers: dict | None = None) -> dict:
        """One request that changes something, made once. The object Graph answered, or {}."""
        extra = dict(headers or {})
        if text is not None:
            request = {"content": text, "headers": {"Content-Type": "text/plain", **extra}}
        elif body is not None:
            request = {"json": body, "headers": extra}
        else:
            request = {"headers": extra}
        status, data, _headers = await self._once(method, self._url(path), MAX_JSON, **request)
        if status in (200, 201, 202, 204):
            return _object(data)
        if status == 401:
            forget_access(self.address)
            raise MailError("Microsoft didn't accept this sign-in. Try again.", "unreachable")
        raise refusal(status, _object(data))


def values(answer: dict) -> list[dict]:
    """A list answer's items."""
    items = answer.get("value")
    if not isinstance(items, list):
        raise MailError("Microsoft's answer couldn't be read.")
    return [item for item in items if isinstance(item, dict)]


# --- signing in ----------------------------------------------------------------------------------

_flow: dict | None = None               # the one sign-in now waiting; its verifier is kept nowhere else


def _store_ready() -> None:
    """Before the person is sent to Microsoft: what comes back must have somewhere to go."""
    from service.linux import secrets
    state = secrets.status(fresh=True)
    if state.get("state") != "ready":
        kind = "secret_store_locked" if state.get("state") == "locked" else "secret_store_unavailable"
        raise MailError(str(state.get("detail") or secrets.NO_STORE), kind)


def scopes_to_ask(access: str, known: Account | None) -> list[str]:
    """The chosen set, and what a connected account already has: a new sign-in never takes away."""
    if access not in ACCESS_SCOPES:
        raise MailError("Harbor doesn't know that kind of Microsoft access.", "invalid")
    return _least({PROFILE, *ACCESS_SCOPES[access], *scopes_of(known)})


async def begin(access: str = "read", address: str = "") -> str:
    """Start the listener and return the page to open. `address` is the account to reconnect, or a
    hint for a new one. A sign-in already waiting is dropped."""
    global _flow
    app = _client_id()
    address = str(address or "").strip().lower()
    known = account(address) if address else None
    asked = scopes_to_ask(access, known)
    await asyncio.to_thread(_store_ready)
    verifier, state = token_urlsafe(64), token_urlsafe(32)
    flow = {"app": app, "verifier": verifier, "state": state, "asked": asked, "used": False,
            "expected": address if known else "", "done": asyncio.Event()}
    try:
        server = await asyncio.start_server(lambda r, w: _callback(flow, r, w), "127.0.0.1", 0)
    except OSError:
        raise MailError("Harbor couldn't start the Microsoft sign-in. Try again.") from None
    cancel()                                # the one before this, if it is still waiting
    # Microsoft ignores the port only for the name "localhost", not for 127.0.0.1.
    flow.update(server=server, redirect=f"http://localhost:{server.sockets[0].getsockname()[1]}")
    _flow = flow

    async def expire() -> None:
        try:
            await asyncio.wait_for(flow["done"].wait(), SIGNIN_TIMEOUT_S)
        except TimeoutError:
            pass
        _end(flow)
    task = asyncio.ensure_future(expire())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return AUTHORIZE_URL + "?" + urlencode({
        "client_id": app, "response_type": "code", "redirect_uri": flow["redirect"], "response_mode": "query",
        "scope": " ".join([*asked, OFFLINE]), "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256", **({"login_hint": address} if address else {"prompt": "select_account"})})


def _end(flow: dict) -> None:
    global _flow
    flow["used"] = True
    flow["server"].close()
    flow["done"].set()
    if _flow is flow:
        _flow = None


def cancel() -> None:
    """Drop the sign-in now waiting, if any."""
    if _flow is not None:
        _end(_flow)


async def _callback(flow: dict, reader, writer) -> None:
    """The browser coming back. Anything but this sign-in's own answer is closed unanswered and
    leaves it waiting; the right one works once."""
    try:
        line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1").split(" ")
        target = urlsplit(line[1]) if len(line) == 3 and line[0] == "GET" else None
        if target is None or target.path not in ("", "/"):
            return
        query = parse_qs(target.query, max_num_fields=20)
        states, codes, errors = (query.get(k) or [] for k in ("state", "code", "error"))
        if (flow["used"] or len(states) != 1 or len(codes) > 1 or not (codes or errors)
                or not compare_digest(states[0].encode(), flow["state"].encode())):
            return
        flow["used"] = True
        message = await _settle(flow, codes[0] if codes else "", errors[0] if errors else "",
                                (query.get("error_description") or [""])[0])
        page = f"<html><body style='font-family:system-ui;padding:3em'>{html.escape(message)}</body></html>".encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n"
                     b"Referrer-Policy: no-referrer\r\nConnection: close\r\nContent-Length: "
                     + str(len(page)).encode() + b"\r\n\r\n" + page)
        await writer.drain()
    except (OSError, ValueError, TimeoutError):
        pass                                # an unreadable request, or a browser that left
    finally:
        writer.close()
        if flow["used"]:
            _end(flow)


async def _settle(flow: dict, code: str, error: str, detail: str) -> str:
    """Finish the sign-in; what to tell the person."""
    if not code:
        # AADSTS90094, 90095: an administrator must approve. 65004: the person declined.
        if re.search(r"AADSTS9009[0-9]\b", detail):
            return NEEDS_ADMIN
        return CANCELLED if error == "access_denied" else NOT_FINISHED
    try:
        await _finish(flow, code)
        return CONNECTED
    except MailError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 - its text could quote Microsoft's answer
        print(f"[microsoft] sign-in failed: {type(exc).__name__}", flush=True)
        return NOT_FINISHED


async def _profile(token: str) -> dict:
    """Whose sign-in this is, once it is known to open a mailbox."""
    answers = []
    async with httpx.AsyncClient(timeout=TOKEN_TIMEOUT_S, follow_redirects=False) as http:
        for path in ("/me?$select=mail,userPrincipalName,displayName", "/me/mailFolders/inbox?$select=id"):
            try:
                async with http.stream("GET", GRAPH + path, headers={"Authorization": f"Bearer {token}"}) as response:
                    status, answer = response.status_code, _object(await _bounded(response, MAX_TOKEN_ANSWER))
            except httpx.HTTPError:
                raise MailError(UNREACHABLE + " Nothing was connected. Try again.") from None
            if status != 200:
                raise MailError(NO_MAILBOX if status in (401, 403, 404) else NOT_FINISHED, "refused")
            answers.append(answer)
    return answers[0]


async def _finish(flow: dict, code: str) -> str:
    from service.providers.mail import accounts, connect
    status, answer = await _token_request({
        "client_id": flow["app"], "grant_type": "authorization_code", "code": code,
        "redirect_uri": flow["redirect"], "code_verifier": flow["verifier"],
        "scope": " ".join([*flow["asked"], OFFLINE])})
    token, refresh = _text(answer, "access_token"), _text(answer, "refresh_token")
    if status != 200 or not token or not refresh:
        raise MailError(NOT_FINISHED)
    scopes = _granted(answer, flow["asked"])
    if not scopes & {MAIL_READ, MAIL_WRITE}:
        raise MailError("Microsoft didn't let Harbor read this mailbox, so nothing was connected. "
                        "Accept everything it asks for, then try again.", "refused")
    me = await _profile(token)
    address = next((a for a in map(accounts.clean_address, (me.get("mail"), me.get("userPrincipalName"))) if a), "")
    if not address:
        raise MailError(NO_MAILBOX, "refused")
    if flow["expected"] and address != flow["expected"]:
        raise MailError(f"You signed in with {address}. Sign in with {flow['expected']} to reconnect it, or add the "
                        "other address as a new account. Nothing changed.", "identity_changed")
    before = accounts.own().get(address)
    if before is not None and before.kind != "graph":
        raise MailError("This address is already connected another way. Remove it in Settings first.",
                        "already_connected")
    if scopes_of(before) - scopes:
        raise MailError("This account is already connected and can do more than you chose, so nothing changed. "
                        "Connect again and enter its address, and Harbor keeps what it can do.", "already_connected")
    if _flow is not flow:
        raise MailError(CANCELLED, "cancelled")
    name = before.name if before else re.sub(r"[\x00-\x1f\x7f]+", " ", str(me.get("displayName") or "")).strip()[:120]
    made = Account(address, "graph", _capabilities(scopes), name=name, aliases=before.aliases if before else (),
                   detail={"scopes": _least(scopes)})
    await asyncio.to_thread(accounts.save, made, refresh)       # the token first, read back, then the list
    await connect.added(address)
    return address
