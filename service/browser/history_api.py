"""Settings > Privacy > "Browser history" on Linux (service/browser/history_reader.py).

IMPORTANT rules:
- Every write is the app's own JSON request, never a browser page's: turning this on lets
  Harbor read the person's history files, so a web page must not be able to do it.
- The reply holds the switch, the state and, for each browser, its name, whether it was read
  and how many visits were kept; never a host, a path or a title.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool

from service.browser import history_reader
from service.text_me_api import _native_only

router = APIRouter()


class Switch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("/browser-history")
async def get_browser_history() -> dict:
    return history_reader.status()


@router.put("/browser-history", dependencies=[Depends(_native_only)])
async def set_browser_history(body: Switch) -> dict:
    try:
        history_reader.set_enabled(body.enabled)     # on the event loop: it changes tool state
    except OSError as exc:
        raise HTTPException(500, "Harbor could not save this change. Try again.") from exc
    return history_reader.status()
