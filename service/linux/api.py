"""GET /linux/capabilities: what works on this computer, for the shell and `harbor doctor`."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from service.linux import capabilities, local_port, notify, peers

router = APIRouter(prefix="/linux")


def _report() -> dict:
    states = capabilities.states()
    return {"tools": {name: {"available": not why, "reason": why} for name, why in sorted(states.items())},
            "checks": [{"name": name, "state": state, "text": text} for name, state, text in capabilities.doctor()]}


@router.get("/capabilities")
async def linux_capabilities() -> dict:
    """`tools`: every tool a feature file names. `checks`: the rows of `harbor doctor`."""
    return await asyncio.to_thread(_report)


@router.get("/signals")
async def linux_signals() -> dict:
    """Idle time, lock, power, memory pressure and the last wake, each with the source
    that gave it, for `harbor doctor`."""
    from service.linux import signals
    return await asyncio.to_thread(signals.snapshot)


class LocalPort(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: StrictBool


@router.get("/local_port")
async def local_port_status() -> dict:
    """Whether the service also listens on 127.0.0.1, who wants it, and any problem."""
    return await asyncio.to_thread(local_port.status)


@router.post("/local_port")
async def local_port_developer(request: Request, body: LocalPort) -> dict:
    """The developer setting. Opening it lets other programs reach this service, so only the
    card may; closing it is always allowed."""
    if body.on and not peers.is_shell(request):
        raise HTTPException(403, "Only the Harbor app can turn this on.")
    return await local_port.set_wanted("developer", body.on)


class Pressed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notice: str = Field(max_length=64)
    action: str = Field(max_length=64)


@router.post("/notify")
async def notification_pressed(request: Request, body: Pressed) -> dict:
    """A button on one of Harbor's notifications. Only the card shows them, so only the card
    may say one was pressed."""
    if not peers.is_shell(request):
        raise HTTPException(403, "Only the Harbor app can answer a notification.")
    try:
        return {"ok": notify.pressed(body.notice, body.action)}
    except notify.TooLate as late:
        return {"ok": False, "error": str(late)}
