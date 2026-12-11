"""Ask by voice: one spoken question, from opening the microphone to its words.

The sound is kept in memory for this one question and dropped with it. The microphone
closes before the last words are worked out, and closes at once when the caller goes away.
"""
from __future__ import annotations

import asyncio
import base64
import logging
from contextlib import aclosing
from typing import AsyncIterator

from service import idle
from service.linux import capabilities
from service.linux.voice import audio, capture, engine, hearing, models, sign, speaking
from service.linux.voice.audio import Endpointer

log = logging.getLogger(__name__)

NO_WORDS = "Didn't catch any words. Press the microphone and try again."
NO_SOUND = "Didn't hear anything. Press the microphone and try again."
BUSY = "Harbor is already listening."
IN_MEETING = "Harbor is recording a meeting. Stop it to ask by voice."
FAILED = "Harbor couldn't make out that recording. Try again, or type your question."
_LEVEL_EVERY = 5            # frames: ten a second
_HANDOFF_S = 3.0            # the words go to /agent at once, which then holds the gate itself

_stop: asyncio.Event | None = None


def stop() -> bool:
    """Finish the question now with what was said. False when nothing is listening."""
    if _stop is None:
        return False
    _stop.set()
    return True


async def warm() -> None:
    """Get ready for a question that is probably coming. Never fails."""
    try:
        if models.ears_ready():
            await engine.ears.warm(models.ears())
    except engine.VoiceFailed as error:
        log.info("voice: could not warm up (%s)", error)


def _cloud() -> bool:
    """The person chose a cloud model for everything, and it takes sound."""
    from service import voice
    try:
        client, _model = voice._resolve()
        return voice._is_cloud(client)
    except voice.VoiceUnavailable:
        return False


def _error(detail: str, fix: str = "") -> dict:
    return {"type": "error", "detail": detail, "fix": fix}


async def listen() -> AsyncIterator[dict]:
    """Events for POST /voice/listen (linux-voice-interface.md); ends with done, nothing or error."""
    global _stop
    if sign.recording is not None or _stop is not None:
        meeting = sign.recording is not None and sign.recording["kind"] == "meeting"
        yield _error(IN_MEETING if meeting else BUSY)
        return
    if not sign.can_show():
        yield _error(sign.NOT_SHOWN)
        return
    ours = models.ears_ready()
    if not ours and not _cloud():
        yield _error(hearing.NEEDS_MODEL, "download_speech")
        return
    _stop = stopped = asyncio.Event()
    idle.begin_foreground()
    heard = False
    try:
        async with aclosing(_question(stopped, ours)) as events:      # closes the microphone at once
            async for event in events:
                heard = heard or event["type"] == "done"
                yield event
    except capture.CaptureError as error:
        yield _error(str(error), error.fix)
    except (engine.VoiceFailed, RuntimeError, TimeoutError) as error:
        log.warning("voice: a question was not heard (%s)", type(error).__name__)
        yield _error(FAILED)
    finally:
        _stop = None
        if heard:
            capabilities.background(speaking.warm(), "load the voice")
            asyncio.get_running_loop().call_later(_HANDOFF_S, idle.end_foreground)
        else:
            idle.end_foreground()


async def _question(stopped: asyncio.Event, ours: bool) -> AsyncIterator[dict]:
    await speaking.stop()
    yield {"type": "state", "state": "loading"}
    clip = bytearray()
    pieces: asyncio.Queue[bytes | None] = asyncio.Queue()
    said = ""

    async def sound() -> AsyncIterator[bytes]:
        while (piece := await pieces.get()) is not None:
            yield piece

    def partial(text: str) -> None:
        nonlocal said
        said = text

    working = asyncio.create_task(hearing.stream(sound(), partial)) if ours else None
    try:
        end, shown, reason = Endpointer(), "", "stopped"
        try:
            async with capture.Recorder() as microphone:
                sign.record("ask")
                yield {"type": "state", "state": "listening"}
                batch = bytearray()
                while not stopped.is_set():
                    frame = await microphone.read()
                    batch += frame
                    outcome = end.feed(audio.level(frame), audio.seconds(frame))
                    if len(batch) >= audio.FRAME_BYTES * _LEVEL_EVERY:
                        yield {"type": "level", "level": round(audio.meter(audio.level(bytes(batch))), 3)}
                        if ours:
                            pieces.put_nowait(bytes(batch))
                        else:
                            clip += batch
                        batch.clear()
                    if said != shown:
                        shown = said
                        yield {"type": "partial", "text": shown}
                    if outcome == Endpointer.NO_SPEECH:
                        yield {"type": "nothing", "detail": NO_SOUND}
                        return
                    if outcome != Endpointer.LISTENING:
                        reason = "pause" if outcome == Endpointer.FINISHED else "limit"
                        break
                    if working is not None and working.done():
                        break                           # it failed: say so now, not after the question
                if ours:
                    pieces.put_nowait(bytes(batch))
                else:
                    clip += batch
        finally:
            sign.record_over()
        if ours:
            pieces.put_nowait(None)
            text = await working
        else:
            from service import voice
            text = await voice.transcribe(base64.b64encode(audio.wav(bytes(clip))).decode("ascii"))
        if text:
            yield {"type": "done", "text": text, "reason": reason}
        else:
            yield {"type": "nothing", "detail": NO_WORDS}
    finally:
        if working is not None and not working.done():
            working.cancel()
        if working is not None:
            await asyncio.gather(working, return_exceptions=True)
