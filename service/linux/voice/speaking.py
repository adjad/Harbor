"""Read aloud: Harbor's own downloaded voices, or the system voice (speech-dispatcher).

Sound starts with the first sentence while the rest is still being made. One thing is said
at a time: a new one replaces the last. Opening the microphone stops it, and nothing is
said while a meeting is recorded, so Harbor never ends up in its own notes.

Harbor's voices speak English only. Text in another language goes to the system voice.
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
import shutil
from contextlib import aclosing
from pathlib import Path

from service.linux.voice import audio, capture, engine, models, prefs, sign, spoken

log = logging.getLogger(__name__)

SAMPLE = "Hi, I'm Harbor. This is how I'll read your answers."
IN_MEETING = "Harbor doesn't speak while it is recording a meeting."
LISTENING = "Harbor doesn't speak while it is listening."
NO_VOICE = ("This computer has no voice Harbor can use. Download Harbor's voices in Settings, "
            "or install the speech-dispatcher package.")
NO_PLAYER = "Harbor needs a player to speak. Install the package pipewire-bin (pipewire-utils on Fedora)."
FAILED = "Harbor couldn't read that aloud."
SAVE_NEEDS_VOICES = "Saving speech to a file needs Harbor's own voices. Download them in Settings."
ENGLISH_ONLY = "Harbor can save only English speech to a file."
_SYSTEM_S = 600.0

_task: asyncio.Task | None = None


class SpeakError(Exception):
    """The message is a sentence for the person."""


# --- which voice ------------------------------------------------------------------------

def system_voice() -> bool:
    return shutil.which("spd-say") is not None


def voices() -> list[dict]:
    """Every voice that can be chosen. Harbor's own are listed before they are downloaded."""
    ready = models.voices_ready()
    found = [{"id": v["id"], "name": v["name"], "language": v["language"], "gender": v["gender"],
              "tier": "natural", "engine": "harbor", "installed": ready} for v in models.VOICES]
    if system_voice():
        found.append({"id": "system", "name": "System voice", "language": "", "gender": "",
                      "tier": "basic", "engine": "system", "installed": True})
    return found


def using(choice: str | None = None) -> str:
    """The voice that would speak: the chosen one while it is there, otherwise the first of
    Harbor's own (the best English male voice, as on a Mac), otherwise the system's. "" for none."""
    choice = choice or prefs.load()["voice"]
    if choice == "system" and system_voice():
        return "system"
    if models.voices_ready():
        return choice if any(v["id"] == choice for v in models.VOICES) else models.VOICES[0]["id"]
    return "system" if system_voice() else ""


_COMMON = {
    "en": "the and is to of you your that it for on with have this are was be will not",
    "es": "el la los las de que y en un una es por con para su no se del al lo",
    "fr": "le la les de des et est un une que pour dans vous ce pas sur au du avec il",
    "de": "der die das und ist ein eine zu den mit von nicht auf für im dem sie es ich auch",
    "it": "il la di che e un una per in non sono con del della le si da al come ho",
    "pt": "o a os as de que e um uma para com não em do da no na se por é",
}
_COMMON_SETS = {code: set(words.split()) for code, words in _COMMON.items()}


def language(text: str) -> str:
    """"en", another common language's code, or "" for one Harbor's voices can't read."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "en"
    if sum(ord(c) > 0x24F for c in letters) > len(letters) * 0.3:
        return ""
    found = re.findall(r"[^\W\d_]+", text.lower())
    score = {code: sum(word in known for word in found) for code, known in _COMMON_SETS.items()}
    best = max(score, key=lambda code: (score[code], code == "en"))
    return best if score[best] >= max(2, score["en"] + 2) else "en"


# --- saying it ----------------------------------------------------------------------------

def _player() -> list[str] | None:
    return capture.player(models.VOICE_RATE)


async def start(markdown: str, *, asked_by_voice: bool = False, force: bool = False) -> dict:
    """Begin reading a reply aloud. {"speaking": true, "id"} or {"speaking": false, "detail"}."""
    mode = prefs.load()["replies"]
    if not force and (mode == "off" or (mode == "afterVoice" and not asked_by_voice)):
        return {"speaking": False, "detail": ""}
    text = spoken.plain(markdown)
    if not text:
        return {"speaking": False, "detail": "There is nothing to read aloud."}
    return await _begin(text)


async def warm() -> None:
    """Load Harbor's voice for an answer that is coming to a spoken question. Never fails."""
    if prefs.load()["replies"] == "off" or using() in ("", "system"):
        return
    try:
        await engine.mouth.warm(models.mouth())
    except engine.VoiceFailed as error:
        log.info("voice: could not warm up the voice (%s)", error)


async def sample(voice: str) -> dict:
    return await _begin(SAMPLE, voice)


async def _begin(text: str, voice: str | None = None) -> dict:
    global _task
    try:
        chosen = _usable(text, voice)
    except SpeakError as error:
        return {"speaking": False, "detail": str(error)}
    await stop()
    speech_id = secrets.token_hex(6)
    _task = asyncio.create_task(_spoken(speech_id, text, chosen), name="read aloud")
    _task.add_done_callback(lambda done: done.cancelled() or done.exception())   # already said so
    return {"speaking": True, "id": speech_id}


def _usable(text: str, voice: str | None = None) -> str:
    """The voice for `text`, or SpeakError saying why it can't be said now."""
    if sign.recording is not None:
        raise SpeakError(IN_MEETING if sign.recording["kind"] == "meeting" else LISTENING)
    chosen = using(voice)
    if chosen and chosen != "system" and language(text) != "en" and system_voice():
        chosen = "system"
    if not chosen:
        raise SpeakError(NO_VOICE)
    if chosen != "system" and _player() is None:
        raise SpeakError(NO_PLAYER)
    return chosen


async def stop() -> None:
    """Stop whatever is being said, and wait until it is quiet."""
    global _task
    task, _task = _task, None
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def say(text: str, voice: str | None = None) -> None:
    """Say `text` and wait for its end. SpeakError when it can't be said; stopped early is fine."""
    chosen = _usable(text, voice)
    await stop()
    global _task
    _task = task = asyncio.create_task(_spoken(secrets.token_hex(6), text, chosen), name="read aloud")
    await asyncio.wait({task})
    if not task.cancelled() and (error := task.exception()):
        raise error


async def _spoken(speech_id: str, text: str, voice: str) -> None:
    sign.speak(speech_id)
    try:
        await (_by_system(text) if voice == "system" else _by_harbor(text, voice))
    except (engine.VoiceFailed, OSError):
        raise SpeakError(FAILED) from None
    finally:
        sign.speak_over(speech_id)


async def _sound(text: str, voice: str, speed: float):
    """The speech as pieces of 16-bit sound at models.VOICE_RATE."""
    sentences = spoken.sentences(spoken.english(text))
    chosen = next(v for v in models.VOICES if v["id"] == voice)
    async with engine.mouth.open(models.mouth()) as job:
        await job.send({"op": "speak", "sentences": sentences, "speed": speed,
                        "voice": {"sid": chosen["sid"], "accent": chosen["accent"]}})
        while not job.over:
            piece = await job.read()
            if isinstance(piece, bytes):
                yield piece


async def _by_harbor(text: str, voice: str) -> None:
    player = await asyncio.create_subprocess_exec(
        *_player(), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        async with aclosing(_sound(text, voice, prefs.load()["rate"])) as pieces:
            async for piece in pieces:
                player.stdin.write(piece)
                await player.stdin.drain()
        player.stdin.close()
        if await player.wait() != 0:
            raise SpeakError(FAILED)
    finally:
        await _ended(player)


async def _by_system(text: str) -> None:
    rate = prefs.load()["rate"]
    # speech-dispatcher's rate runs from -100 to 100; 100 is about twice the normal speed.
    slower_or_faster = round((rate - 1) * (100 if rate >= 1 else 200))
    speaker = await asyncio.create_subprocess_exec(
        "spd-say", "--wait", "--application-name", "Harbor", "--rate", str(slower_or_faster),
        *(["--language", code] if (code := language(text)) else []), "--", text,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(_SYSTEM_S):
            if await speaker.wait() != 0:
                raise SpeakError(FAILED)
    except TimeoutError:
        raise SpeakError(FAILED) from None
    except asyncio.CancelledError:
        # Ending spd-say does not silence the speech service; asking it to stop does.
        quiet = await asyncio.create_subprocess_exec(
            "spd-say", "--stop", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        await asyncio.shield(_within(quiet, 2.0))
        raise
    finally:
        await _ended(speaker)


async def _within(process: asyncio.subprocess.Process, seconds: float) -> None:
    try:
        async with asyncio.timeout(seconds):
            await process.wait()
    except TimeoutError:
        await _ended(process)


async def _ended(process: asyncio.subprocess.Process) -> None:
    try:
        if process.returncode is None:
            process.kill()
    except ProcessLookupError:
        pass
    await asyncio.shield(process.wait())


async def save(text: str, target: Path, voice: str | None = None) -> None:
    """Write the speech to a WAV file."""
    chosen = using(voice)
    if not models.voices_ready():
        raise SpeakError(SAVE_NEEDS_VOICES)
    if language(text) != "en":
        raise SpeakError(ENGLISH_ONLY)
    if chosen in ("", "system"):
        chosen = models.VOICES[0]["id"]
    sound = bytearray()
    try:
        async with aclosing(_sound(text, chosen, prefs.load()["rate"])) as pieces:
            async for piece in pieces:
                sound += piece
    except engine.VoiceFailed:
        raise SpeakError(FAILED) from None
    data = audio.wav(bytes(sound), models.VOICE_RATE)
    await asyncio.to_thread(target.write_bytes, data)
