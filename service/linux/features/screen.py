"""Screenshots, and the pictures the shell's Look shows the model."""
from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from service.linux.desktop.watch import Found, Watch

log = logging.getLogger(__name__)
AREA = "screen"
TOOLS = {"screen_capture": ()}

# image_id -> (path, expires). The id is the only way to a picture, and it expires with it.
_pictures: dict[str, tuple[str, float]] = {}
_lock = threading.Lock()


class Wanted(BaseModel):
    region: str = Field(default="screen", max_length=20)


def _state() -> dict[str, str]:
    from service.linux.desktop import screen
    try:
        return screen.available()
    except Exception:  # noqa: BLE001 - interface 1: tools() never raises
        log.exception("the screenshot probe failed")
        broken = "Harbor couldn't check whether screenshots work here. `harbor doctor` shows why."
        return {"screen_capture": broken, "look": broken}


def _look_for() -> Found:
    state = _state()
    titles = {"screen_capture": "Screenshots", "look": "Looking at the screen"}
    return Found({"screen_capture": state["screen_capture"]},
                 [(title, "missing" if state[key] else "ok", state[key] or "Works on this desktop.")
                  for key, title in titles.items()])


watch = Watch(AREA, tuple(TOOLS), _look_for)
tools, doctor = watch.tools, watch.rows


def start(app) -> None:
    watch.start()


def _forget_expired() -> None:
    from service.linux.desktop import screen
    now = time.monotonic()
    with _lock:
        gone = [key for key, (_, expires) in _pictures.items() if expires <= now]
        paths = [_pictures.pop(key)[0] for key in gone]
    for path in paths:
        screen.discard(path)


def _look(region: str) -> dict:
    from service.linux import capabilities
    from service.linux.desktop import screen
    # The same picture as screen_capture: never while that tool is hidden, whatever hid it.
    if hidden := capabilities.reason("screen_capture"):
        return {"ok": False, "reason": hidden}
    _forget_expired()
    found = screen.look(region)
    if found.blocked or not found.image:
        return {"ok": False, "reason": found.blocked or "Harbor couldn't take the picture."}
    image_id = secrets.token_urlsafe(24)
    with _lock:
        _pictures[image_id] = (found.image, time.monotonic() + screen.LOOK_SECONDS)
    return {"ok": True, "image_id": image_id, "label": found.label, "warning": found.warning,
            "must_confirm": found.must_confirm}


async def look(body: Wanted) -> dict:
    """{"ok", "image_id", "label", "warning", "must_confirm"}, or {"ok": false, "reason"}."""
    answer = await asyncio.to_thread(_look, body.region)
    if answer["ok"]:            # a picture nobody removed goes when its time is up
        from service.linux.desktop import screen
        asyncio.get_running_loop().call_later(screen.LOOK_SECONDS + 1, _forget_expired)
    return answer


def _held(image_id: str) -> str:
    with _lock:
        found = _pictures.get(image_id)
    if found is None or found[1] <= time.monotonic():       # reading one never removes it
        raise HTTPException(404, "That picture is gone.")
    return found[0]


def _read(image_id: str) -> bytes:
    path = _held(image_id)
    try:
        with open(path, "rb") as file:
            return file.read()
    except OSError:
        raise HTTPException(404, "That picture is gone.") from None


async def picture(image_id: str) -> Response:
    data = await asyncio.to_thread(_read, image_id)
    return Response(data, media_type="image/png", headers={"Cache-Control": "no-store"})


def _drop(image_id: str) -> dict:
    from service.linux.desktop import screen
    with _lock:
        found = _pictures.pop(image_id, None)
    if found is not None:
        screen.discard(found[0])
    return {"ok": found is not None}


async def drop(image_id: str) -> dict:
    return await asyncio.to_thread(_drop, image_id)


def routers() -> list[APIRouter]:
    router = APIRouter()
    router.post("/desktop/look")(look)
    router.get("/desktop/look/{image_id}")(picture)
    router.delete("/desktop/look/{image_id}")(drop)
    return [router]
