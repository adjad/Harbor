"""Settings ▸ Brief ▸ "Text me" (service/text_me.py).

IMPORTANT rules:
- Every write is the app's own JSON request, never a browser page's: turning this on lets
  Harbor send texts without a card, so a web page must not be able to do it.
- The reply holds the switches, the handle the person typed, a suggestion from their own Mail
  accounts and counts; never an item's title or a text's words.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from service import text_me

router = APIRouter()


def _native_only(request: Request) -> None:
    """A dependency, so it refuses before the body is even parsed."""
    if "origin" in request.headers:
        raise HTTPException(403, "Change this from Harbor's settings.")
    media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Content-Type must be application/json.")


class Kinds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reminders: StrictBool | None = None
    deadlines: StrictBool | None = None
    events: StrictBool | None = None
    urgent: StrictBool | None = None


class TextMe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    handle: StrictStr = ""
    kinds: Kinds | None = None


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.get("/assistant/text-me")
async def get_text_me() -> dict:
    return await asyncio.to_thread(text_me.status)


@router.put("/assistant/text-me", dependencies=[Depends(_native_only)])
async def set_text_me(body: TextMe) -> dict:
    kinds = {k: v for k, v in (body.kinds.model_dump() if body.kinds else {}).items() if v is not None}
    try:
        await asyncio.to_thread(text_me.save, enabled=body.enabled, handle=body.handle, kinds=kinds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await asyncio.to_thread(text_me.status)


@router.post("/assistant/text-me/test", dependencies=[Depends(_native_only)])
async def send_test(body: Empty) -> dict:
    """Queue one test text; the scheduler's next tick sends it through the same gates. The key
    is the one GET's last_test reports once the gates and Messages have answered."""
    key = await asyncio.to_thread(text_me.offer_test)
    if not key:
        raise HTTPException(409, "Turn on Text me and save a number first.")
    return {"queued": True, "key": key}
