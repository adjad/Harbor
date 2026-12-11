"""The person's read-aloud choices: which voice, how fast, and when replies are read."""
from __future__ import annotations

import json
import math

from service import paths

REPLIES = ("afterVoice", "always", "off")
RATES = (0.75, 1.5)
DEFAULT = {"voice": "auto", "rate": 1.0, "replies": "afterVoice"}


def _path():
    return paths.moe_dir() / "voice.json"


def _clean(raw: dict) -> dict:
    out = dict(DEFAULT)
    if isinstance(raw.get("voice"), str) and 0 < len(raw["voice"]) <= 80:
        out["voice"] = raw["voice"]
    rate = raw.get("rate")
    if type(rate) in (int, float) and math.isfinite(rate) and rate > 0:
        out["rate"] = min(RATES[1], max(RATES[0], float(rate)))
    if raw.get("replies") in REPLIES:
        out["replies"] = raw["replies"]
    return out


def load() -> dict:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    return _clean(raw if isinstance(raw, dict) else {})


def save(**changes) -> dict:
    """Keep the given choices; ones left None stay as they are."""
    now = _clean(load() | {name: value for name, value in changes.items() if value is not None})
    paths.private_mkdirs(_path().parent)
    paths.private_write_bytes(_path(), json.dumps(now).encode())
    return now
