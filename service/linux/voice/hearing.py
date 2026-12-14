"""Sound to words with the downloaded speech model, on this computer only."""
from __future__ import annotations

import asyncio
from typing import AsyncIterator, Callable

from service.linux.voice import audio, engine, models

NEEDS_MODEL = "To hear you, Harbor needs its speech model. Download it in Settings, under Voice."


class LocalEars:
    """Stands where service/voice.py expects the model client. It is never asked to chat."""
    managed = True


EARS = LocalEars()


def local() -> tuple[LocalEars, str] | None:
    """(client, model name) when the speech model is downloaded."""
    return (EARS, models.ears_name()) if models.ears_ready() else None


async def words(wav: bytes, deadline: float | None = None) -> str:
    """The words in a 16 kHz mono WAV clip. TimeoutError("model busy") past `deadline`
    (the event loop's clock, time.monotonic); RuntimeError when the model fails."""
    pcm = audio.wav_pcm(wav)
    try:
        async with asyncio.timeout_at(deadline):
            async with engine.ears.open(models.ears()) as job:
                await job.send({"op": "hear"})
                await job.sound(pcm)
                while not job.over:
                    answer = await job.read()
                return " ".join(str(answer.get("final", "")).split())
    except TimeoutError:
        raise TimeoutError("model busy") from None
    except engine.VoiceFailed as error:
        raise RuntimeError(f"speech model: {error}") from None


async def stream(sound: AsyncIterator[bytes], partial: Callable[[str], None]) -> str:
    """The words in `sound`, which ends when the person stopped talking. `partial` gets the
    words so far each time they change. VoiceFailed when the model can't do it."""
    async with engine.ears.open(models.ears()) as job:
        async def talk() -> None:
            async for piece in sound:
                await job.sound(piece)
            await job.send({"op": "end"})
        await job.send({"op": "listen"})
        talking = asyncio.create_task(talk())
        try:
            while True:
                # Between two words the person may say nothing for as long as a clip lasts.
                answer = await job.read(audio.Endpointer.MAX_SECONDS + 30)
                if "final" in answer:
                    return " ".join(str(answer["final"]).split())
                if answer.get("partial"):
                    partial(" ".join(str(answer["partial"]).split()))
        finally:
            talking.cancel()
            await asyncio.gather(talking, return_exceptions=True)
