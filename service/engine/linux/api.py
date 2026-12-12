"""Routes for the Models part of Settings and setup on Linux.

GET    /engine/linux                 everything the page shows (below); starts nothing
POST   /engine/linux/choice          {"model": id|"auto", "device": key|"auto", "layers": "auto"|"all"|n,
                                      "context": 0|tokens}, any of them; the config file
                                      (~/.config/harbor/engine.json) wins over these
POST   /engine/linux/download        {"model": id}
POST   /engine/linux/download/stop   {"id": download id}
POST   /engine/linux/test            test every device again
POST   /engine/linux/unload          free the model's memory now
DELETE /engine/linux/models/{id}     delete a downloaded model

Every change answers with the same body as GET.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException

from . import choose, cuda, downloads, layout, runtime
from .devices import CPU, CPU_KIND
from .state import AUTO

log = logging.getLogger(__name__)
router = APIRouter(prefix="/engine/linux", tags=["engine"])

SLOW_TURN_S = 25.0      # reading and answering a usual question, once Harbor's instructions are read


def _gb(size: int) -> float:
    return round(size / 1e9, 1)


def device_view() -> dict[str, Any]:
    """Where the model runs, how fast, and whether a local model is a good idea here."""
    engine = runtime.current()
    plans = engine.ladder()
    running = engine.engine()
    plan = running.plan if running is not None else plans[0] if plans else engine.recommended()
    if plan is None:
        return {"state": "untested", "name": "Processor", "kind": "cpu", "tokens_per_second": None, "detail": "",
                "recommend": "cloud", "why": runtime.no_room_text(engine._read_memory())}
    speed = engine._speed_of(plan)
    chosen = engine.state.choice()
    refused = engine.state.results.get(chosen.device, {})
    view = {"name": plan.device.label, "kind": "cpu" if plan.device.kind == CPU_KIND else "gpu",
            "tokens_per_second": round(speed.write_tps, 1) if speed else None, "detail": "",
            "recommend": "local", "why": plan.reason}
    short = engine.short
    if running is not None and short is not None and short.model != plan.model:
        names = {model.id: model.label for model in layout.lock().models}
        view["detail"] = (f"There wasn't enough free memory for {names[short.model]}, "
                          f"so Harbor is using {names[plan.model]}.")
    if engine.testing:
        view.update(state="testing", detail=f"Testing {engine.testing}.")
    elif lacking := engine.lacks_memory():
        view.update(state="failed", detail=lacking)
    elif engine.last_error:
        view.update(state="failed", detail=engine.last_error)
    elif speed is None:
        view.update(state="untested")
    elif speed.turn_seconds > SLOW_TURN_S:
        view.update(state="slow", recommend="cloud",
                    why="A model runs here, but answers will be slow. A cloud provider would be quicker.")
    else:
        view.update(state="ok")
    if chosen.device != AUTO and refused.get("ok") is False:
        view["detail"] = f"The device you chose didn't pass its test: {refused.get('reason', '')}"
    return view


def view() -> dict[str, Any]:
    engine, pinned = runtime.current(), layout.lock()
    found, memory = engine.devices(), engine._read_memory()
    here, recommended, running = engine.installed(), engine.recommended(), engine.engine()
    speeds, results = engine.state.speeds(), engine.state.known()
    current = engine.model()[0]
    models = []
    for model in pinned.models:
        size = model.file.size + (model.projector.size if model.projector else 0)
        fits = any(choose.fits(model, device, memory) for device in (*found, CPU))
        models.append({"id": model.id, "label": model.label, "size_gb": _gb(size), "installed": model.id in here,
                       "in_use": model.id in here and model.id == current, "fits": fits,
                       "recommended": recommended is not None and recommended.model == model.id,
                       "reads_pictures": model.id in engine._readers})
    devices = []
    for device in (*found, CPU):
        result = results.get(device.key)
        speed = speeds.get(device.key)
        devices.append({"key": device.key, "label": device.label, "kind": "cpu" if device.kind == CPU_KIND else "gpu",
                        "memory_gb": round(device.total_mb / 1024, 1) or None,
                        "state": "untested" if result is None else "ok" if result["ok"] else "failed",
                        "detail": result.get("reason", "") if result else "",
                        "tokens_per_second": round(speed.write_tps, 1) if speed else None})
    return {
        "local": recommended is not None or bool(here),
        "no_local_reason": "" if recommended is not None or here else runtime.no_room_text(memory),
        "choice": {**vars(engine.state.choice()), "set_in_file": engine.state.set_by_file()[0],
                   "file": str(engine.state.config)},
        "recommended": {"model": recommended.model, "why": recommended.reason} if recommended else None,
        "models": models, "devices": devices, "no_device_reason": engine._no_device_reason,
        "device": device_view(), "loaded": running is not None,
        "search_model": {"installed": layout.installed(pinned.embedding.file), "size_gb": _gb(pinned.embedding.file.size)},
        "memory_gb": round(memory.total_mb / 1024, 1),
        # Where models go; a download also leaves `spare_gb` of it alone.
        "free_gb": round(downloads.free_bytes(layout.models_dir()) / 1e9, 1),
        "spare_gb": round(downloads.SPARE_BYTES / 1e9, 1),
        "downloads": engine.downloads.view(),
    }


async def _view() -> dict[str, Any]:
    return await asyncio.to_thread(view)


def _text(body: dict[str, Any], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value or len(value) > 300:
        raise HTTPException(422, f"Send {name} as text.")
    return value


async def _change(call, *args, **kwargs) -> dict[str, Any]:
    try:
        await asyncio.to_thread(call, *args, **kwargs)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from None
    except OSError as error:
        log.warning("an engine change failed (%s)", type(error).__name__)
        raise HTTPException(409, "Harbor couldn't change its files. Check that the disk isn't full, "
                                 "then try again.") from None
    return await _view()


@router.get("")
async def status() -> dict[str, Any]:
    return await _view()


@router.post("/choice")
async def choice(body: dict[str, Any]) -> dict[str, Any]:
    values = {name: _text(body, name) for name in ("model", "device") if name in body}
    values.update({name: body[name] for name in ("layers", "context") if name in body})
    if not values:
        raise HTTPException(422, "Send a model, a device, layers or a context.")
    return await _change(runtime.current().choose, **values)


@router.post("/download")
async def download(body: dict[str, Any]) -> dict[str, Any]:
    return await _change(runtime.current().download, _text(body, "model"))


@router.post("/download/stop")
async def stop(body: dict[str, Any]) -> dict[str, Any]:
    return await _change(runtime.current().downloads.cancel, _text(body, "id"))


@router.post("/test")
async def test() -> dict[str, Any]:
    """Forgets the results. The tests then run when no question is being answered."""
    return await _change(runtime.current().test_again)


@router.post("/unload")
async def unload() -> dict[str, Any]:
    return await _change(runtime.current().unload)


@router.delete("/models/{model_id}")
async def remove(model_id: str) -> dict[str, Any]:
    return await _change(runtime.current().remove_model, model_id)


# -- the NVIDIA engine, as one of setup's optional downloads -----------------------------------------

def register_cuda() -> None:
    """A row in setup's "Extras", only on a computer whose NVIDIA card can use it."""
    try:
        from service.setup import extras
    except ImportError:
        return

    def job() -> dict | None:
        return next((job for job in runtime.current().downloads.view() if job["id"] == "cuda"), None)

    def state() -> extras.Status:
        now = job()
        if now and now["state"] in ("waiting", "downloading", "checking"):
            return extras.Status("getting", now["done_bytes"] / max(1, now["total_bytes"]))
        if cuda.server() is not None:
            return extras.Status("ready", detail="Harbor uses it if it is faster on this card.")
        if now and now["state"] == "failed":
            return extras.Status("failed", detail=now["error"])
        return extras.Status("absent")

    async def get() -> None:
        await asyncio.to_thread(runtime.current().download_cuda)

    async def halt() -> None:
        await asyncio.to_thread(runtime.current().downloads.cancel, "cuda")

    async def drop() -> None:
        await asyncio.to_thread(runtime.current().remove_cuda)

    extras.register(extras.Extra(
        id="cuda", title="Faster answers on NVIDIA cards",
        detail="An engine made for your NVIDIA card. Harbor already uses the card without it.", order=40,
        size_mb=lambda: sum(asset.size for asset, _ in cuda.files()) // 10**6,
        status=state, get=get, stop=halt, remove=drop, available=cuda.available))
