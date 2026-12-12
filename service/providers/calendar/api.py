"""HTTP surface for calendar accounts: what is connected, connect, change, disconnect,
and Day's own sync into a calendar. Nothing here returns a password or an .ics address."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, SecretStr

from service.providers.calendar import accounts, day_writer, hub
from service.providers.calendar.base import ProviderError

router = APIRouter(prefix="/providers/calendar")


class CaldavBody(BaseModel):
    server: str = ""
    username: str = ""
    password: SecretStr


class AddressBody(BaseModel):
    address: SecretStr


class FolderBody(BaseModel):
    path: str


class ChoiceBody(BaseModel):
    account_key: str
    calendar_id: str
    hidden: bool | None = None


class DayBody(BaseModel):
    enabled: bool | None = None
    account_key: str | None = None
    calendar_id: str | None = None


def summary() -> dict:
    """What is known now: no network, so a screen can ask for it at any time."""
    chosen = accounts.default()
    rows = []
    for provider in accounts.providers():
        error, kind, read_at = hub.state(provider.key)
        hidden = accounts.hidden(provider.key)
        rows.append({
            "key": provider.key, "kind": provider.kind, "label": provider.label, "writes": provider.writes,
            "state": "error" if error else "ok" if read_at else "reading", "reason": error, "reason_kind": kind,
            "last_read": read_at, "calendars": [
                {"id": c.id, "name": c.name, "writable": c.writable, "primary": c.primary,
                 "holidays": c.holidays, "color": c.color, "hidden": c.id in hidden}
                for c in hub.known_calendars(provider.key)]})
    return {"accounts": rows, "default": {"account_key": chosen[0], "calendar_id": chosen[1]} if chosen else None}


async def _connected(work) -> dict:
    try:
        await work
    except accounts.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return await asyncio.to_thread(summary)


@router.get("")
async def listed() -> dict:
    return await asyncio.to_thread(summary)


@router.post("/caldav")
async def connect_caldav(body: CaldavBody) -> dict:
    return await _connected(accounts.connect_caldav(body.server, body.username, body.password.get_secret_value()))


@router.post("/address")
async def connect_address(body: AddressBody) -> dict:
    return await _connected(accounts.connect_address(body.address.get_secret_value()))


@router.post("/folder")
async def connect_folder(body: FolderBody) -> dict:
    return await _connected(accounts.connect_folder(body.path))


@router.post("/evolution")
async def connect_evolution() -> dict:
    """Turn on the calendars of this computer's own calendar app. Harbor only reads them."""
    return await _connected(accounts.connect_evolution())


@router.delete("/accounts/{key}")
async def disconnect(key: str) -> dict:
    try:
        if not await accounts.disconnect(key):
            raise HTTPException(status_code=404, detail="That account isn't connected here.")
    except accounts.AccountError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return await asyncio.to_thread(summary)


@router.post("/default")
async def choose_default(body: ChoiceBody) -> dict:
    """Where new events go. Checked live, so a read-only calendar can't be chosen."""
    provider = next((p for p in await asyncio.to_thread(accounts.providers) if p.key == body.account_key), None)
    try:
        info = next((c for c in await provider.calendars() if c.id == body.calendar_id), None) if provider else None
    except ProviderError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    if info is None or not info.writable:
        raise HTTPException(status_code=400, detail="Harbor can't add events to that calendar.")
    await asyncio.to_thread(accounts.set_default, body.account_key, body.calendar_id)
    return await asyncio.to_thread(summary)


@router.post("/shown")
async def choose_shown(body: ChoiceBody) -> dict:
    await asyncio.to_thread(accounts.set_hidden, body.account_key, body.calendar_id, body.hidden is True)
    return await asyncio.to_thread(summary)


@router.get("/day")
async def day_sync() -> dict:
    """Writing Day's blocks into a calendar: the choice, how it went, and what can be picked."""
    return {**await day_writer.status(),
            **await day_writer.choices(await asyncio.to_thread(accounts.providers))}


@router.post("/day")
async def set_day_sync(body: DayBody) -> dict:
    result = await day_writer.configure(enabled=body.enabled, account_key=body.account_key,
                                        calendar_id=body.calendar_id)
    hub.refresh_soon()
    return result
