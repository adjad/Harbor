"""Mail's own Settings routes on Linux: finishing a Google sign-in from a pasted address, and the
other addresses ("aliases") each account sends and receives as.

Mounted on Linux only (service/linux/features/mail.py's routers()). Every route needs the launch's
app key (service/local_http.py). Every change must also be the app's own JSON request, and come from
the card itself, proven by the kernel (harbor_reset.caller_is_shell); not being able to tell refuses.

IMPORTANT: request bodies are read by hand, not by a model, because FastAPI's own 422 answer quotes
the rejected input, and a pasted sign-in address carries Google's one-time code. That address is
never logged, returned or put in an error.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from service.memory_saver_api import native_only

router = APIRouter(prefix="/providers/mail", tags=["mail"])
log = logging.getLogger(__name__)

BAD = "Harbor couldn't read that request."
NOT_THE_CARD = "Only Harbor's own window can change this."
NOT_CONNECTED = "That account isn't connected."
# Google's own words in a failed exchange may quote its answer, which can carry the code.
NOT_FINISHED = "Google didn't finish the sign-in. Start it again."
_GOOGLE_WORDS = ("token exchange failed", "Google refused the Gmail profile request")
MAX_BODY = 16 * 1024
_STATUS = {"invalid": 400, "too_many": 400, "not_connected": 404, "taken": 409}


def from_the_card(request: Request) -> None:
    """A dependency: proven by the kernel, on a connection the card itself opened."""
    try:
        from service.harbor_reset import caller_is_shell
        proven = caller_is_shell(request) is True
    except Exception:  # noqa: BLE001 - unproven is refused
        proven = False
    if not proven:
        raise HTTPException(403, NOT_THE_CARD)


CHANGES = [Depends(native_only), Depends(from_the_card)]


async def _body(request: Request, allowed: set[str]) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise HTTPException(413, BAD)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise HTTPException(400, BAD) from None
    if not isinstance(body, dict) or set(body) - allowed:
        raise HTTPException(400, BAD)
    return body


# --- a Google sign-in whose browser can't reach this computer ----------------------------------

@router.post("/google/pasted", dependencies=CHANGES)
async def google_pasted(request: Request) -> dict[str, Any]:
    """Finish the Google sign-in now waiting, from the address of the page Google sent the browser
    to. {"url": "http://127.0.0.1:<port>/?state=...&code=..."} -> {"ok": true, "account": address}.
    409: the sign-in is over (start it again). 400: not this sign-in's address (it keeps waiting).
    502: Google's answer didn't connect the account; the detail says why in Harbor's words."""
    from service import gmail_source as G
    body = await _body(request, {"url"})
    url = body.get("url")
    if not isinstance(url, str):
        raise HTTPException(400, BAD)
    try:
        account = await G.complete_from_pasted_url(url)
    except G.GmailError as exc:
        message = str(exc)
        if message == G.SIGNIN_OVER or message == G.WRONG_PAGE:
            raise HTTPException(409 if message == G.SIGNIN_OVER else 400, message) from None
        if any(words in message for words in _GOOGLE_WORDS):
            log.warning("mail: a pasted Google sign-in wasn't finished (GmailError)")
            message = NOT_FINISHED
        raise HTTPException(502, message) from None
    except Exception as exc:  # noqa: BLE001 - its text could quote the address, code included
        log.warning("mail: a pasted Google sign-in failed (%s)", type(exc).__name__)
        raise HTTPException(502, G.SIGNIN_NOT_SAVED) from None
    return {"ok": True, "account": account}


# --- other addresses an account sends and receives as -----------------------------------------

def _aliases() -> dict[str, Any]:
    from service.providers.mail import accounts
    from service.providers.mail.base import SEND
    hidden = accounts.hidden_aliases()
    rows = [{"account": address, "aliases": list(account.aliases), "hidden": list(hidden.get(address, ())),
             "can_send": SEND in account.capabilities and not account.auth_expired}
            for address, account in sorted(accounts.everyone().items())]
    return {"accounts": rows, "most": accounts.MOST_ALIASES}


@router.get("/aliases")
async def get_aliases() -> dict[str, Any]:
    """Each connected account with its other addresses, and whether it can send now. `hidden`: ones
    saved earlier that no longer count, because another account was connected with that address."""
    return await asyncio.to_thread(_aliases)


def _set_aliases(account: str, typed: list[str]) -> dict[str, Any]:
    from service.providers.mail import accounts
    from service.providers.mail.base import MailError
    try:
        accounts.set_aliases(account, typed)
    except MailError as exc:
        raise HTTPException(_STATUS.get(exc.kind, 400), str(exc)) from None
    try:
        from service.linux import capabilities
        capabilities.changed("mail")
    except ImportError:
        pass
    return _aliases()


@router.put("/aliases/{account}", dependencies=CHANGES)
async def put_aliases(account: str, request: Request) -> dict[str, Any]:
    """Replace one account's other addresses. {"aliases": ["me@example.org", ...]} -> the same as
    GET. 404: not connected. 400: not an address, or too many. 409: another account's address."""
    body = await _body(request, {"aliases"})
    typed = body.get("aliases")
    if not isinstance(typed, list) or not all(isinstance(value, str) for value in typed) \
            or len(typed) > 80:
        raise HTTPException(400, BAD)
    return await asyncio.to_thread(_set_aliases, account, typed)
