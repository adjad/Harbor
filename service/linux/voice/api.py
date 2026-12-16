"""The voice routes Harbor's window uses on Linux (linux-voice-interface.md in the plan's notes).

Every one opens the microphone, makes sound or changes a setting, so each refuses a web
page: a request with an Origin header, or a write that isn't JSON. Those that open the
microphone, make sound or change a setting also need the kernel's proof that the card itself
asked (`from_the_card`), on top of the app key the service checks for every route.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from service.linux.voice import capture, engine, hearing, listening, lock, models, prefs, sign, speaking


def app_only(request: Request) -> None:
    if "origin" in request.headers:
        raise HTTPException(403, "Use Harbor's own window for this.")
    if request.method != "GET":
        media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if media != "application/json":
            raise HTTPException(415, "Content-Type must be application/json.")


NOT_THE_CARD = "Use Harbor's own window for this."


def from_the_card(request: Request) -> None:
    """Proven by the kernel, on a connection the card itself opened (service/linux/peers.py).
    Not being able to tell is a refusal."""
    try:
        from service.harbor_reset import caller_is_shell
        proven = caller_is_shell(request) is True
    except Exception:  # noqa: BLE001 - unproven is refused
        proven = False
    if not proven or "origin" in request.headers:
        raise HTTPException(403, NOT_THE_CARD)


router = APIRouter(prefix="/voice", dependencies=[Depends(app_only)])
_CARD = [Depends(from_the_card)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Speak(Body):
    text: StrictStr = Field(max_length=200_000)
    asked_by_voice: StrictBool = False
    force: StrictBool = False


class Sample(Body):
    voice: StrictStr = Field(max_length=80)


class Choices(Body):
    voice: StrictStr | None = Field(default=None, max_length=80)
    rate: float | None = Field(default=None, ge=prefs.RATES[0], le=prefs.RATES[1])
    replies: Literal["afterVoice", "always", "off"] | None = None


class Shown(Body):
    tray: StrictBool
    card: StrictBool


class Events(StreamingResponse):
    """Closes its events when the caller goes away, and so the microphone, without waiting
    for Python to notice that nobody reads them."""

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()


@router.post("/listen", dependencies=_CARD)
async def listen(_body: Body) -> StreamingResponse:
    async def lines():
        async with aclosing(listening.listen()) as events:
            async for event in events:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    return Events(lines(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


@router.post("/listen/stop")
async def listen_stop(_body: Body) -> dict:
    return {"stopped": listening.stop()}


_warming: set[asyncio.Task] = set()


@router.post("/warm")
async def warm(_body: Body) -> dict:
    task = asyncio.create_task(listening.warm(), name="warm the speech model")
    _warming.add(task)
    task.add_done_callback(_warming.discard)
    return {"warming": models.ears_ready()}


@router.post("/speak", dependencies=_CARD)
async def speak(body: Speak) -> dict:
    return await speaking.start(body.text, asked_by_voice=body.asked_by_voice, force=body.force)


@router.post("/speak/stop")
async def speak_stop(_body: Body) -> dict:
    await speaking.stop()
    return {"speaking": False}


def _speech() -> dict:
    if models.ears_ready():
        return {"state": "ready", "model": models.ears_name(), "detail": ""}
    download = models.EARS_DOWNLOAD
    if download.state == "getting":
        return {"state": "getting", "model": "", "detail": ""}
    if listening._cloud():
        return {"state": "cloud", "model": "", "detail": "Your cloud model hears your questions."}
    return {"state": "absent", "model": "", "detail": download.problem or hearing.NEEDS_MODEL}


@router.get("/state")
async def state() -> dict:
    trouble = await asyncio.to_thread(capture.problem)
    found = await asyncio.to_thread(capture.devices)
    return {"recording": sign.recording, "speaking": sign.speaking,
            "mic": {"ok": trouble is None, "name": found.microphone, "detail": str(trouble or ""),
                    "fix": trouble.fix if trouble else ""},
            "speech": _speech(),
            # For each speech process, a sentence when it runs without Harbor's sandbox, else "":
            # the listening sign says so while the microphone is open.
            "unsealed": engine.unsealed()}


def _voices() -> dict:
    return {"voices": speaking.voices(), "using": speaking.using(), **prefs.load()}


@router.get("/voices")
async def voices() -> dict:
    """With `lock`: lock.UNSEEN when Harbor can't see this computer's lock screen, for Settings
    to say so beside the voice choices, else ""."""
    unseen = await asyncio.to_thread(lock.look)
    return _voices() | {"lock": lock.UNSEEN if unseen else ""}


@router.post("/settings", dependencies=_CARD)
async def settings(body: Choices) -> dict:
    if body.voice is not None and body.voice not in {"auto", "system", *(v["id"] for v in models.VOICES)}:
        raise HTTPException(400, "Harbor doesn't have that voice.")
    prefs.save(voice=body.voice, rate=body.rate, replies=body.replies)
    return _voices()


@router.post("/sign", dependencies=_CARD)
async def where_the_sign_is(body: Shown) -> dict:
    """The card: whether its tray icon has somewhere to show, and whether it is open. Sent when
    it connects and when either changes. With neither, nothing records (sign.can_show)."""
    sign.report(body.tray, body.card)
    return {}


@router.post("/sample", dependencies=_CARD)
async def sample(body: Sample) -> dict:
    return await speaking.sample(body.voice)
