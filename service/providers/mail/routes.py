"""Mail's own Settings routes on Linux: finishing a Google sign-in from a pasted address, and the
other addresses ("aliases") each account sends and receives as.

Mounted on Linux only (service/linux/features/mail.py's routers()). Every route needs the launch's
app key (service/local_http.py), and every change must also be the app's own JSON request.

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
MAX_BODY = 16 * 1024
MOST_ALIASES = 20
NOT_CONNECTED = "That account isn't connected."
NOT_ADDRESS = "One of those isn't an email address."
TOO_MANY = f"An account can have at most {MOST_ALIASES} other addresses."
TAKEN = "{alias} is already one of your other connected accounts' addresses."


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

@router.post("/google/pasted", dependencies=[Depends(native_only)])
async def google_pasted(request: Request) -> dict[str, Any]:
    """Finish the Google sign-in now waiting, from the address of the page Google sent the browser
    to. {"url": "http://127.0.0.1:<port>/?state=...&code=..."} -> {"ok": true, "account": address}.
    409: the sign-in is over (start it again). 400: not this sign-in's address (it keeps waiting).
    502: Google's answer didn't connect the account; the detail says why."""
    from service import gmail_source as G
    body = await _body(request, {"url"})
    url = body.get("url")
    if not isinstance(url, str):
        raise HTTPException(400, BAD)
    try:
        account = await G.complete_from_pasted_url(url)
    except G.GmailError as exc:
        message = str(exc)
        status = 409 if message == G.SIGNIN_OVER else 400 if message == G.WRONG_PAGE else 502
        raise HTTPException(status, message) from None
    except Exception as exc:  # noqa: BLE001 - its text could quote the address, code included
        log.warning("mail: a pasted Google sign-in failed (%s)", type(exc).__name__)
        raise HTTPException(502, G.SIGNIN_NOT_SAVED) from None
    return {"ok": True, "account": account}


# --- other addresses an account sends and receives as -----------------------------------------

def _aliases() -> dict[str, Any]:
    from service.providers.mail import accounts
    from service.providers.mail.base import SEND
    rows = [{"account": address, "aliases": list(account.aliases),
             "can_send": SEND in account.capabilities and not account.auth_expired}
            for address, account in sorted(accounts.everyone().items())]
    return {"accounts": rows, "most": MOST_ALIASES}


@router.get("/aliases")
async def get_aliases() -> dict[str, Any]:
    """Each connected account with its other addresses, and whether it can send now."""
    return await asyncio.to_thread(_aliases)


def _set_aliases(account: str, typed: list[str]) -> dict[str, Any]:
    from service.providers.mail import accounts
    from service.providers.mail.base import MailError
    address = accounts.clean_address(account)
    everyone = accounts.everyone()
    if address not in everyone:
        raise HTTPException(404, NOT_CONNECTED)
    cleaned = [accounts.clean_address(value) for value in typed]
    if not all(cleaned):
        raise HTTPException(400, NOT_ADDRESS)
    wanted = list(dict.fromkeys(value for value in cleaned if value != address))
    if len(wanted) > MOST_ALIASES:
        raise HTTPException(400, TOO_MANY)
    # One address belongs to one account: an approved email names its sender by address, so an
    # address two accounts claimed could leave from the wrong one.
    others = {identity.casefold() for other, item in everyone.items() if other != address
              for identity in item.identities}
    if taken := next((value for value in wanted if value.casefold() in others), None):
        raise HTTPException(409, TAKEN.format(alias=taken))
    try:
        accounts.update(address, aliases=wanted)
    except MailError as exc:
        raise HTTPException(404 if exc.kind == "not_connected" else 400, str(exc)) from None
    try:
        from service.linux import capabilities
        capabilities.changed("mail")
    except ImportError:
        pass
    return _aliases()


@router.put("/aliases/{account}", dependencies=[Depends(native_only)])
async def put_aliases(account: str, request: Request) -> dict[str, Any]:
    """Replace one account's other addresses. {"aliases": ["me@example.org", ...]} -> the same as
    GET. 404: not connected. 400: not an address, or too many. 409: another account's address."""
    body = await _body(request, {"aliases"})
    typed = body.get("aliases")
    if not isinstance(typed, list) or not all(isinstance(value, str) for value in typed) \
            or len(typed) > 4 * MOST_ALIASES:
        raise HTTPException(400, BAD)
    return await asyncio.to_thread(_set_aliases, account, typed)
