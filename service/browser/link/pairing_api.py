"""Native-only HTTP surface for pairing and managing Chrome/Safari browser extensions
from Harbor's macOS Settings › Accounts › Browser extension pane.

All write routes enforce `_native_only` (rejecting browser `Origin` headers,
non-JSON payloads, and phone-gateway keys) so neither a web page nor a paired
phone can mint browser pairings or disconnect browsers.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from service.browser.link import pairings, setup, turn
from service.browser.link.listener import LINK

router = APIRouter(prefix="/browser/pairing", tags=["browser-pairing"])

_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _native_only(request: Request) -> None:
    if "origin" in request.headers:
        raise HTTPException(403, "Manage browser extensions from Harbor's Settings.")
    from service.gateway_link import GATEWAY_KEY_HEADER
    if GATEWAY_KEY_HEADER in request.headers:
        raise HTTPException(403, "Browser pairing can only be changed on this Mac.")
    if request.method in ("POST", "PUT", "PATCH"):
        media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if media and media != "application/json":
            raise HTTPException(415, "Content-Type must be application/json.")


@router.get("/status")
async def browser_link_status() -> dict[str, Any]:
    """Return availability, active loopback port, and paired Chrome/Safari/Firefox browsers."""
    avail = turn.available()
    rows = await asyncio.to_thread(pairings.listed if avail else pairings.held)
    devices = [
        {
            "id": p.id,
            "name": p.name,
            "origin": p.origin,
            "connected": p.id in LINK.sessions,
            "paired_at": p.paired_at,
            "last_used": p.last_used,
        }
        for p in rows
    ]
    return {
        "available": avail,
        "port": LINK.port,
        "reason": "" if avail else turn.NOT_IN_BUILD,
        "how": setup.HOW,
        "devices": devices,
    }


@router.post("/pair", dependencies=[Depends(_native_only)])
async def browser_link_pair() -> dict[str, Any]:
    """Open the loopback listener and mint a short-lived 12-char pairing code."""
    res = await setup.start({})
    if res.state != "pair":
        raise HTTPException(409, res.detail or "Could not start browser pairing.")
    return {
        "state": res.state,
        "code": res.code,
        "expires_in": res.expires_in,
        "detail": res.detail,
        "port": LINK.port,
    }


@router.delete("/devices/{device_id}", dependencies=[Depends(_native_only)])
async def browser_link_remove(device_id: str) -> dict[str, Any]:
    """Disconnect a paired browser extension and delete its stored link key."""
    if not _ID_RE.fullmatch(device_id):
        raise HTTPException(400, "Invalid browser device id.")
    await setup.remove(device_id)
    return {"removed": True, "id": device_id}
