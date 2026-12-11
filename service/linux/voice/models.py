"""The speech models and voices Harbor offers on Linux, pinned by revision, size and SHA-256.

Chosen by measurement on a hosted 4-core CPU; the numbers and the licences are in
docs/linux/voice.md. None is in the package: each is a download the person starts.
"""
from __future__ import annotations

import locale

from service.linux.voice import engine, packs
from service.linux.voice.packs import File, Pack

_HUB = "https://huggingface.co"


def _hub(repo: str, revision: str, *files: tuple[str, int, str]) -> tuple[File, ...]:
    return tuple(File(name, size, digest, f"{_HUB}/{repo}/resolve/{revision}/{name}") for name, size, digest in files)


# Moonshine v2 base, English (MIT). Moonshine's other languages are under a non-commercial
# licence, so they are not offered.
ENGLISH = Pack("voice/moonshine-base-en", _hub(
    "csukuangfj2/sherpa-onnx-moonshine-base-en-quantized-2026-02-27", "8f4d6c58c03d40bcea40043bb7120a878f2bbef6",
    ("encoder_model.ort", 31326816, "7c66495948d0d08ec1af454cd4b5514862ae6511e94712a60e6d83eaec8dc8cf"),
    ("decoder_model_merged.ort", 109424400, "d9d7b333af34bc552580576ddcf248a1c6c839e0d3b43b09afb9376ed009899d"),
    ("tokens.txt", 549350, "2870d843e14c1e187bf1913a521562a63b53933814bd7f2145120468f494a049")))

# NVIDIA Parakeet TDT 0.6B v3, 8-bit (CC-BY-4.0): English and 24 other European languages,
# told apart by itself.
EUROPEAN = Pack("voice/parakeet-v3", _hub(
    "csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8", "ed5d745623472f97cfc2e6c2916ee248798fc5a8",
    ("encoder.int8.onnx", 652282294, "1afbe69c1ffdabee94755f42e4daf1d93549131a3da11356bda84fcef0f2c479"),
    ("decoder.int8.onnx", 11845274, "0222a86147299d4dee90edf95b6d13827edb42ad8b7c9cf0b2582f030937c0b5"),
    ("joiner.int8.onnx", 6355277, "cbd02f3696e9944970111fb439d9c3fd365a80374565f13f2b9c7007d253fc98"),
    ("tokens.txt", 93939, "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d")))
EUROPEAN_LANGUAGES = frozenset("bg cs da de el es et fi fr hr hu it lt lv mt nl pl pt ro ru sk sl sv uk".split())


def ears_pack() -> Pack:
    """The one that understands this computer's language. English where neither does."""
    language = (locale.getlocale()[0] or "").split("_")[0].lower()
    return EUROPEAN if language in EUROPEAN_LANGUAGES else ENGLISH


def ears_name() -> str:
    return "Moonshine speech" if ears_pack() is ENGLISH else "Parakeet speech"


# Kokoro 82M v1.0 (Apache-2.0), with its American and British word lists. The same repository's
# espeak-ng folder is GPL and is never fetched. The 8-bit version is a third of the size but five
# times slower: it only just keeps up with speech on a 4-thread computer.
MOUTH = Pack("voice/kokoro-1.0", _hub(
    "csukuangfj/kokoro-multi-lang-v1_0", "f7b96bb6bef5c5da4d3aa4f4e0498fbbf62dc78b",
    ("model.onnx", 325560556, "b40f62b166ac8164b0627ef48a0b358eda0985e272fb03ef5252e7206305da11"),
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
    return ears_pack().ready


def voices_ready() -> bool:
    return MOUTH.ready


def ears() -> dict:
    """What the worker needs to load the hearing model."""
    pack = ears_pack()
    files = (("encoder", "encoder_model.ort"), ("decoder", "decoder_model_merged.ort")) if pack is ENGLISH else (
        ("encoder", "encoder.int8.onnx"), ("decoder", "decoder.int8.onnx"), ("joiner", "joiner.int8.onnx"))
    return {"kind": "moonshine" if pack is ENGLISH else "nemo", "threads": engine.threads(),
            "tokens": str(pack.path("tokens.txt"))} | {part: str(pack.path(name)) for part, name in files}


def mouth() -> dict:
    return {"kind": "kokoro", "threads": engine.threads(), "model": str(MOUTH.path("model.onnx")),
            "voices": str(MOUTH.path("voices.bin")), "tokens": str(MOUTH.path("tokens.txt")),
            "lexicons": {"us": str(MOUTH.path("lexicon-us-en.txt")), "gb": str(MOUTH.path("lexicon-gb-en.txt"))}}


# --- their downloads --------------------------------------------------------------------

def _changed() -> None:
    from service import hostplatform
    if hostplatform.IS_LINUX:
        from service.linux import capabilities
        for area in ("voice", "meeting"):
            capabilities.changed(area)


EARS_DOWNLOAD = packs.Download(ears_pack, changed=_changed)
MOUTH_DOWNLOAD = packs.Download(lambda: MOUTH, changed=_changed)
