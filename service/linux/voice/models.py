"""The speech models and voices Harbor offers on Linux, pinned by revision, size and SHA-256.

Chosen by measurement on a hosted 4-core CPU; the numbers and the licences are in
docs/linux/voice.md. None is in the package: each is a download the person starts.
"""
from __future__ import annotations

from service.linux.voice import engine, packs
from service.linux.voice.packs import File, Pack

_HUB = "https://huggingface.co"


def _hub(repo: str, revision: str, *files: tuple[str, int, str]) -> tuple[File, ...]:
    return tuple(File(name, size, digest, f"{_HUB}/{repo}/resolve/{revision}/{name}") for name, size, digest in files)


# NVIDIA Nemotron 3.5 ASR streaming 0.6B, 8-bit, in 320 ms steps.
EARS = Pack("voice/nemotron-3.5-asr-320ms", _hub(
    "csukuangfj2/sherpa-onnx-nemotron-3.5-asr-streaming-0.6b-320ms-int8-2026-06-11",
    "424ce58898995b713f84341f2e1492f9207a26aa",
    ("encoder.int8.onnx", 657601518, "f79c3fcc149f268b54b7d5754bdc2ba5c47c16b1fc70d15728a56f6efbf60ca5"),
    ("decoder.int8.onnx", 14978075, "19f9c98fc6d0a2c33a65a43b36fdb2e914c26c0aa9764be3aebc502a1e982fb0"),
    ("joiner.int8.onnx", 9504438, "4101c7c679a0bc30483794b27a059e34e79232aa2068d78d51231a22c8b0d7ce"),
    ("tokens.txt", 131440, "729cc103155bafa785f9cd45746cd41cabe97eab7182fc04d594129587958f8a")))
EARS_NAME = "Nemotron 3.5 speech"

# Kokoro 82M v1.0, 8-bit (Apache-2.0), with its American and British word lists. The same
# repository's espeak-ng folder is GPL and is never fetched.
MOUTH = Pack("voice/kokoro-1.0", _hub(
    "csukuangfj/kokoro-int8-multi-lang-v1_0", "57adb37fc0e8d4bd430cfc1b8f8c2294945b9af2",
    ("model.int8.onnx", 114202993, "75635ea3b85a32d00094dcdd61a258aba87c160f7c264c304a7b3ae9d734195e"),
    ("voices.bin", 28200960, "1c5a5b983d3d50d8586d437a51f3faa2da7919ce76a013c081e65671a3447c29"),
    ("tokens.txt", 687, "6ebb6bb288f20f3ae8d004d3c2ca27697da27c037d75e81a60e2a6a663f95425"),
    ("lexicon-us-en.txt", 5956885, "7daaab53a181be9885b853a8582bf1838186317e5dadacbcef9c426d6fa0da14"),
    ("lexicon-gb-en.txt", 6366635, "c4cbb37316f62210dff52718a7afcaae24f50c032cc75ab47ae67b831d1049e7")))
VOICE_RATE = 24_000


def _voice(sid: int, name: str, gender: str, accent: str = "us") -> dict:
    return {"id": f"kokoro-{name.lower()}", "name": name, "gender": gender, "accent": accent, "sid": sid,
            "language": "en-GB" if accent == "gb" else "en-US"}


# The first is the automatic one: an American male voice, as Harbor uses on a Mac.
VOICES = (_voice(16, "Michael", "male"), _voice(14, "Fenrir", "male"), _voice(3, "Heart", "female"),
          _voice(2, "Bella", "female"), _voice(26, "George", "male", "gb"), _voice(21, "Emma", "female", "gb"))


def ears_ready() -> bool:
    return EARS.ready


def voices_ready() -> bool:
    return MOUTH.ready


def ears() -> dict:
    """What the worker needs to load the hearing model."""
    return {"kind": "online", "threads": engine.threads(), "language": "auto",
            "encoder": str(EARS.path("encoder.int8.onnx")), "decoder": str(EARS.path("decoder.int8.onnx")),
            "joiner": str(EARS.path("joiner.int8.onnx")), "tokens": str(EARS.path("tokens.txt"))}


def mouth() -> dict:
    return {"kind": "kokoro", "threads": engine.threads(), "model": str(MOUTH.path("model.int8.onnx")),
            "voices": str(MOUTH.path("voices.bin")), "tokens": str(MOUTH.path("tokens.txt")),
            "lexicons": {"us": str(MOUTH.path("lexicon-us-en.txt")), "gb": str(MOUTH.path("lexicon-gb-en.txt"))}}


# --- their downloads --------------------------------------------------------------------

def _changed() -> None:
    from service import hostplatform
    if hostplatform.IS_LINUX:
        from service.linux import capabilities
        for area in ("voice", "meeting"):
            capabilities.changed(area)


EARS_DOWNLOAD = packs.Download(lambda: EARS, changed=_changed)
MOUTH_DOWNLOAD = packs.Download(lambda: MOUTH, changed=_changed)
