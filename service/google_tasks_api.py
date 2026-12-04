"""Settings ▸ Privacy's Google Tasks controls: one account's switch and its list choice.

The status itself rides on GET /assistant/gmail/status (each account row's tasks_*
fields, google_tasks_source.account_status). Changes are the app's own JSON requests
only, as for the Brief's answers: any Origin header (a page) is refused, and so is a
body a browser could send without a preflight.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

router = APIRouter(prefix="/assistant/google/tasks", tags=["google"])


def _native_only(request: Request) -> None:
    if "origin" in request.headers:
        raise HTTPException(403, "Change this from Harbor's settings.")
    media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Content-Type must be application/json.")


class TasksSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str = Field(min_length=3, max_length=320)
    enabled: StrictBool | None = None
    list_id: str = Field(default="", max_length=300)
    list_on: StrictBool | None = None


@router.post("/settings")
async def tasks_settings(body: TasksSettings, request: Request) -> dict:
    _native_only(request)
    from service import google_tasks_source as T
    if body.enabled is None and not (body.list_id and body.list_on is not None):
        raise HTTPException(422, "Say what to change: enabled, or list_id with list_on.")
    result = T.set_account(body.account, enabled=body.enabled, list_id=body.list_id, list_on=body.list_on)
    if result.get("ok") and body.enabled:
        try:
            await T.refresh_account(body.account)
            result.update(T.account_status(body.account))
        except Exception:  # noqa: BLE001 — the background pass reads it next
            pass
    await T._publish_changed()
    return result
