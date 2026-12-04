"""HTTP surface for Ideate, consumed by IdeateModel.swift.

IMPORTANT rules (the same as meetings_api / study):
- Every write is the app's own JSON request (`native_only`), never a web page's: a start
  spends the person's model time. The service-wide LocalOriginGuard and AppKeyGuard apply too.
- Reads carry no secrets: events hold what the person wrote and what Ideate answered.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator

from service.ideate import config, runner, store
from service.memory_saver_api import native_only

router = APIRouter(prefix="/ideate", tags=["ideate"])


def _require_words(value: str) -> str:
    """Blank text would reach the model as no prompt at all."""
    if not value.strip():
        raise ValueError("needs some words")
    return value


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: StrictStr = Field(min_length=1, max_length=config.PROMPT_CHARS)
    kind: StrictStr = config.DEFAULT_KIND
    name: StrictStr | None = Field(default=None, max_length=80)

    @field_validator("prompt")
    @classmethod
    def has_words(cls, value: str) -> str:
        return _require_words(value)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr = Field(min_length=1, max_length=config.PROMPT_CHARS)
    kind: StrictStr | None = None

    @field_validator("text")
    @classmethod
    def has_words(cls, value: str) -> str:
        return _require_words(value)


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _refuse(error: Exception) -> HTTPException:
    if isinstance(error, runner.NotFound):
        return HTTPException(404, "That idea isn't here any more.")
    if isinstance(error, (runner.Busy, runner.Unavailable)):
        return HTTPException(409, str(error))
    return HTTPException(400, "Ideate couldn't do that. Try again.")


async def _status(manager: runner.Manager) -> dict:
    try:
        info = await manager.model_info()
    except Exception:  # noqa: BLE001 - a status read never fails
        info = {"available": False, "reason": "Harbor's model isn't ready yet. Try again in a moment."}
    return {"available": bool(info.get("available")), "reason": str(info.get("reason") or ""),
            "model": str(info.get("model") or ""), "on_device": bool(info.get("on_device", True)),
            "busy": manager.busy_with() is not None, "kinds": list(store.KINDS)}


async def _require_available(manager: runner.Manager) -> None:
    current = await _status(manager)
    if not current["available"]:
        raise HTTPException(409, current["reason"] or "Ideate isn't available right now.")


@router.get("/status")
async def status() -> dict:
    return await _status(runner.manager())


@router.get("/ideas")
async def list_ideas() -> dict:
    return {"ideas": await asyncio.to_thread(runner.manager().store.list)}


@router.post("/ideas", dependencies=[Depends(native_only)])
async def start_idea(body: Start) -> dict:
    manager = runner.manager()
    if body.kind not in store.KINDS:
        raise HTTPException(400, "Unknown kind of idea.")
    await _require_available(manager)
    try:
        idea = await manager.start_new(body.prompt.strip(), body.kind, body.name)
        return await asyncio.to_thread(manager.view, idea.id, 0)
    except (runner.Busy, runner.Unavailable, runner.NotFound) as exc:
        raise _refuse(exc) from None


@router.get("/ideas/{idea_id}")
async def get_idea(idea_id: str, after: int = Query(0, ge=0)) -> dict:
    try:
        return await asyncio.to_thread(runner.manager().view, idea_id, after)
    except runner.NotFound as exc:
        raise _refuse(exc) from None


@router.post("/ideas/{idea_id}/message", dependencies=[Depends(native_only)])
async def message(idea_id: str, body: Message) -> dict:
    manager = runner.manager()
    if body.kind is not None and body.kind not in store.KINDS:
        raise HTTPException(400, "Unknown kind of idea.")
    await _require_available(manager)
    try:
        await manager.message(idea_id, body.text.strip(), body.kind)
        return await asyncio.to_thread(manager.view, idea_id, 0)
    except (runner.Busy, runner.Unavailable, runner.NotFound) as exc:
        raise _refuse(exc) from None


@router.post("/ideas/{idea_id}/cancel", dependencies=[Depends(native_only)])
async def cancel(idea_id: str, body: Empty) -> dict:
    manager = runner.manager()
    try:
        await manager.cancel(idea_id)
        return await asyncio.to_thread(manager.view, idea_id, 0)
    except runner.NotFound as exc:
        raise _refuse(exc) from None
