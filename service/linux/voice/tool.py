"""The text_to_speech tool on Linux. Tools run on a worker thread; the speech runs on the
service's event loop, which start() in features/voice.py hands over."""
from __future__ import annotations

import asyncio
import concurrent.futures
from pathlib import Path

from service.linux.voice import models, speaking, spoken

_MAX_S = 600.0
loop: asyncio.AbstractEventLoop | None = None


def _named(voice: str) -> str | None:
    """A voice's id from its name or id, or None for the person's own choice."""
    wanted = voice.strip().lower()
    return next((v["id"] for v in models.VOICES if wanted in (v["id"], v["name"].lower())), None) if wanted else None


def _target(save_to: str) -> Path:
    path = Path(save_to.strip()).expanduser()
    if save_to.strip().endswith("/") or path.is_dir():
        path = path / "Speech.wav"
    return path if path.suffix.lower() == ".wav" else path.with_suffix(".wav")


def text_to_speech(text: str, voice: str = "", save_to: str = "") -> str:
    if loop is None or not loop.is_running():
        return "(could not speak the text: Harbor is still starting. Try again in a moment.)"
    path = _target(save_to) if save_to.strip() else None
    plain = spoken.plain(text, whole=True) or text
    work = speaking.save(plain, path, _named(voice)) if path else speaking.say(plain, _named(voice))
    future = asyncio.run_coroutine_threadsafe(work, loop)
    try:
        future.result(_MAX_S)
    except concurrent.futures.TimeoutError:
        future.cancel()
        return "(speech did not finish in time and was stopped. Tell the user; do not speak it again.)"
    except speaking.SpeakError as error:
        return f"(could not speak the text: {error})"
    except OSError as error:
        return f"(could not save the speech: {error.strerror or 'the file could not be written'})"
    return f"Saved speech to {path.name}." if path else "Spoken."
