"""Settings' and first-run setup's routes on Linux: accounts, extras, progress, computer.

Mounted on Linux only (service/linux/features/accounts.py). Every route needs the launch's app key
(service/local_http.py), and every change must also be the app's own JSON request.

IMPORTANT: request bodies are read by hand, not by a model, because FastAPI's own 422
answer quotes the rejected input, and these bodies carry passwords.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from service.memory_saver_api import native_only

from . import connections, extras, progress

router = APIRouter(prefix="/setup", tags=["setup"])

BAD = "Harbor couldn't read that request."
MAX_BODY = 64 * 1024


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


def _accounts() -> dict[str, Any]:
    return {"kinds": connections.listing()}


@router.get("/accounts")
async def get_accounts() -> dict[str, Any]:
    return await asyncio.to_thread(_accounts)


@router.post("/accounts/{kind}", dependencies=[Depends(native_only)])
async def connect_account(kind: str, request: Request) -> dict[str, Any]:
    body = await _body(request, {"values", "account"})
    account = body.get("account")
    if account is not None and not isinstance(account, str):
        raise HTTPException(400, BAD)
    try:
        result = await connections.start(kind, body.get("values", {}), account)
    except connections.Refused as error:
        raise HTTPException(error.status, str(error)) from None
    return {"result": result, **await asyncio.to_thread(_accounts)}


@router.post("/accounts/{kind}/{account}/option", dependencies=[Depends(native_only)])
async def change_option(kind: str, account: str, request: Request) -> dict[str, Any]:
    body = await _body(request, {"id", "value"})
    if not isinstance(body.get("id"), str):
        raise HTTPException(400, BAD)
    try:
        await connections.set_option(kind, account, body["id"], body.get("value"))
    except connections.Refused as error:
        raise HTTPException(error.status, str(error)) from None
    return await asyncio.to_thread(_accounts)


@router.delete("/accounts/{kind}/{account}", dependencies=[Depends(native_only)])
async def remove_account(kind: str, account: str) -> dict[str, Any]:
    try:
        await connections.remove(kind, account)
    except connections.Refused as error:
        raise HTTPException(error.status, str(error)) from None
    return await asyncio.to_thread(_accounts)


@router.get("/extras")
async def get_extras() -> dict[str, Any]:
    return {"extras": await asyncio.to_thread(extras.listing)}


@router.post("/extras/{extra}", dependencies=[Depends(native_only)])
async def change_extra(extra: str, request: Request) -> dict[str, Any]:
    body = await _body(request, {"action"})
    if not isinstance(body.get("action"), str):
        raise HTTPException(400, BAD)
    try:
        await extras.act(extra, body["action"])
    except extras.Refused as error:
        raise HTTPException(error.status, str(error)) from None
    return await get_extras()


@router.get("/progress")
async def get_progress() -> dict[str, Any]:
    return await asyncio.to_thread(progress.read)


@router.put("/progress", dependencies=[Depends(native_only)])
async def put_progress(request: Request) -> dict[str, Any]:
    body = await _body(request, {"step", "done", "finished"})
    if any(body.get(k) is not None and not isinstance(body[k], t)
           for k, t in (("step", str), ("done", str), ("finished", bool))):
        raise HTTPException(400, BAD)
    try:
        return await asyncio.to_thread(lambda: progress.update(
            step=body.get("step"), done=body.get("done"), finished=body.get("finished")))
    except ValueError:
        raise HTTPException(400, BAD) from None
    except OSError:
        raise HTTPException(500, "Harbor couldn't save that. Check that your disk isn't full.") from None


@router.get("/computer")
async def get_computer() -> dict[str, Any]:
    """This computer, and what works on it: `harbor doctor`'s rows."""
    from service.linux import capabilities
    from .hardware import current_hardware
    machine, rows = await asyncio.to_thread(lambda: (current_hardware(), capabilities.doctor()))
    return {"hardware": {"chip": machine.chip, "ram_gb": machine.ram_gb, "tier": machine.tier},
            "checks": [{"name": name, "state": state, "text": text} for name, state, text in rows]}
