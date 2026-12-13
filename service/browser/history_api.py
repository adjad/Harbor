"""Settings > Privacy > "Browser history" on Linux (service/browser/history_reader.py).

IMPORTANT rules:
- Every write is the app's own JSON request, never a browser page's: turning this on lets
  Harbor read the person's history files, so a web page must not be able to do it. Only
  Harbor's own window may change it, proven by the kernel on its socket (caller_is_shell);
  the app key alone, as on the optional 127.0.0.1 port, is not enough.
- The reply holds the switch, the state and, for each browser, its name, whether it was read
  and how many visits were kept; never a host, a path or a title.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from service.browser import history_reader
from service.text_me_api import _native_only

router = APIRouter()

NOT_HARBORS_WINDOW = "Only Harbor's own window can change this. Nothing was changed."


def _from_harbors_window(request: Request) -> None:
    """Refused unless the kernel proves Harbor's own window opened this connection. Not
    being able to tell is a refusal."""
    try:
        from service.harbor_reset import caller_is_shell
        proven = caller_is_shell(request) is True
    except Exception:  # noqa: BLE001 - unproven is refused
        proven = False
    if not proven or "origin" in request.headers:
        raise HTTPException(403, NOT_HARBORS_WINDOW)


class Switch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("/browser-history")
async def get_browser_history() -> dict:
    return history_reader.status()


@router.put("/browser-history", dependencies=[Depends(_native_only), Depends(_from_harbors_window)])
async def set_browser_history(body: Switch) -> dict:
    try:
        history_reader.set_enabled(body.enabled)     # on the event loop: it changes tool state
    except OSError as exc:
        raise HTTPException(500, "Harbor could not save this change. Try again.") from exc
    return history_reader.status()
