"""Settings ▸ App control (service/screen/settings.py).

IMPORTANT rules:
- Every write is the app's own JSON request, never a browser page's: turning this on
  lets Harbor press and type in other apps, so a web page must not be able to.
- The reply holds the switch and the apps allowed for good (bundle id and name);
  never anything read from a window.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool

from service.memory_saver_api import native_only
from service.screen import settings

router = APIRouter()


class AppControl(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("/assistant/app-control")
async def get_app_control() -> dict:
    return await asyncio.to_thread(settings.state)


@router.put("/assistant/app-control", dependencies=[Depends(native_only)])
async def set_app_control(body: AppControl) -> dict:
    return await asyncio.to_thread(settings.save, enabled=body.enabled)


@router.delete("/assistant/app-control/apps", dependencies=[Depends(native_only)])
async def forget_app_control_apps() -> dict:
    await asyncio.to_thread(settings.forget_apps)
    return await asyncio.to_thread(settings.state)
