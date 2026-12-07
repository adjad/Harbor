"""GET/POST /settings/advanced: Settings › Models › Advanced (service/advanced_settings.py).

The model menus themselves stay on POST /config (Settings' General use and Coding
menus); this route lists the models the engine finds in every configured folder so
those menus can offer them.

IMPORTANT rules:
- The write is the app's own JSON request, never a browser page's (as /power):
  the GPU caps throttle the whole Mac's GPU and the folders decide what the engine loads.
- Everything in one request is checked first; a bad value saves nothing and the
  400's detail is a plain sentence the notch shows as is.
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from service import advanced_settings
from service.inference import power_tier

router = APIRouter()

_GPU_KEYS = {"battery_w": power_tier.BATTERY, "background_w": power_tier.LOW}


def _native_only(request: Request) -> None:
    if "origin" in request.headers:
        raise HTTPException(403, "Change this from Harbor's notch.")
    media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Content-Type must be application/json.")


def _bundled() -> bool:
    from service.engine.mode import is_bundled
    return is_bundled()


def _state() -> dict[str, Any]:
    caps = power_tier.cap_watts_state()
    low_t, high_t = advanced_settings.TEMPERATURE_RANGE
    low_k, high_k = advanced_settings.TOP_K_RANGE
    return {
        "sampling": advanced_settings.sampling(),
        "gpu": {"battery_w": caps[power_tier.BATTERY], "background_w": caps[power_tier.LOW],
                "save_power": power_tier.save_when_away(), "applies": power_tier.capping_engine()},
        "model_folders": {
            "custom": advanced_settings.custom_folders() is not None,
            # The person's own oMLX app keeps its own folder list; these are the built-in engine's.
            "applies": _bundled(),
            "folders": advanced_settings.folder_listing(),
            "restart_required": _restart_required(),
        },
        "limits": {
            "temperature": [low_t, high_t], "top_p": list(advanced_settings.TOP_P_RANGE),
            "top_k": [low_k, high_k], "gpu_w": [power_tier._MIN_W, power_tier._MAX_W],
            "folders": advanced_settings.MAX_FOLDERS,
        },
    }


def _restart_required() -> bool:
    """The built-in engine is running with other folders than the ones now chosen."""
    from service.engine import runtime
    engine = runtime._manager
    if not _bundled() or engine is None or not engine.running() or engine.prepared_dirs is None:
        return False
    return engine.prepared_dirs != [str(d) for d in engine.model_dirs()]


@router.get("/settings/advanced")
async def get_advanced() -> dict[str, Any]:
    # Listing folders touches the disk; keep it off the event loop.
    return await asyncio.to_thread(_state)


def _apply(body: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(body) - {"sampling", "model_folders", "gpu"})
    if unknown:
        raise ValueError(f"Unknown setting: {unknown[0]}.")
    gpu = body.get("gpu")
    caps: dict[str, int | None] = {}
    if gpu is not None:
        if not isinstance(gpu, dict):
            raise ValueError("GPU limits must be a set of values.")
        extra = sorted(set(gpu) - set(_GPU_KEYS))
        if extra:
            raise ValueError(f"Unknown GPU setting: {extra[0]}.")
        caps = {_GPU_KEYS[key]: value for key, value in gpu.items()}
        for cap, value in caps.items():
            if value is not None:
                power_tier.check_cap_watts(cap, value)
    changes = {key: body[key] for key in ("sampling", "model_folders") if key in body}
    if "sampling" in changes:
        advanced_settings.check_sampling(changes["sampling"])
    if changes.get("model_folders") is not None:
        advanced_settings.check_folders(changes["model_folders"], own=advanced_settings.own_folder(),
                                        saved=advanced_settings.custom_folders() or [])
    # Everything checked: now save.
    if changes:
        advanced_settings.save(changes)
    if caps:
        power_tier.set_cap_watts(caps)
    if "model_folders" in changes:
        _refresh_engine_folders()
    return _state()


def _refresh_engine_folders() -> None:
    """The built-in engine's next start lists the new folders (it reads them when it starts)."""
    from service.engine import runtime
    if runtime._manager is not None:
        runtime._manager.extra_model_dirs = advanced_settings.engine_folders(
            own=runtime._manager.layout.models_dir)
        runtime._manager.find_folders = None       # just found: the next prepare() keeps these


@router.post("/settings/advanced", dependencies=[Depends(_native_only)])
async def set_advanced(body: dict[str, Any]) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_apply, body)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
