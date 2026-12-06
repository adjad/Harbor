"""The "Learn from my use" switch and its history (service/inference/use_log.py).

IMPORTANT rules:
- Writes are the app's own JSON request, never a browser page's, like "Save memory".
- Nothing here returns recorded content: only the switch, a size, a count and
  "google_paused" (the Google latch: while it is set the log keeps no content).
- Every route works off the event loop: reading the state takes the log's files.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool

from service.inference import use_log
from service.memory_saver_api import native_only

router = APIRouter()


class LearnFromUse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


def _state() -> dict:
    return {"enabled": use_log.enabled(), **use_log.usage()}


def _pruned_state() -> dict:
    # Days past the age cap go even when nothing is written.
    use_log.prune_now()
    return _state()


@router.get("/use_log")
async def get_use_log() -> dict:
    return await asyncio.to_thread(_pruned_state)


@router.post("/use_log", dependencies=[Depends(native_only)])
async def set_use_log(body: LearnFromUse) -> dict:
    # Off the event loop: switching prunes and may run the one-time scrub, which
    # rewrites day files under the log's file lock.
    await asyncio.to_thread(use_log.set_enabled, body.enabled)
    return await asyncio.to_thread(_state)


@router.post("/use_log/delete", dependencies=[Depends(native_only)])
async def delete_use_log() -> dict:
    freed = await asyncio.to_thread(use_log.delete_all)
    return {"deleted_bytes": freed, **await asyncio.to_thread(_state)}
