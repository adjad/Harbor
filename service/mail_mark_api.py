"""The "Mark mail drafted by Harbor" switch (service/mail_mark.py).

IMPORTANT rules:
- The write is the app's own JSON request, never a browser page's: a web page must not be able
  to take the line off Harbor's mail.
- The reply is the switch alone.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool

from service import mail_mark
from service.attachment_api import _native_only

router = APIRouter()


class DraftedLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("/assistant/mail/drafted-line")
async def get_drafted_line() -> dict:
    return await asyncio.to_thread(mail_mark.status)


@router.put("/assistant/mail/drafted-line", dependencies=[Depends(_native_only)])
async def set_drafted_line(body: DraftedLine) -> dict:
    await asyncio.to_thread(mail_mark.set_enabled, body.enabled)
    return await asyncio.to_thread(mail_mark.status)
