"""Where first-run setup got to on Linux, so it can stop and go on later.

Kept in Harbor's own folder as {"finished", "step", "done"}. A missing or damaged file
means setup has not been done; it is never a reason not to start.
"""
from __future__ import annotations

import json
import os
from typing import Any

from service import paths

STEPS = ("model", "computer", "accounts", "about", "tabs", "howto", "extras")
FILE = "linux_setup.json"


def _path():
    return paths.MOE_DIR / FILE


def read() -> dict[str, Any]:
    try:
        with open(_path(), encoding="utf-8") as handle:
            saved = json.loads(handle.read(4096))
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    step = saved.get("step")
    done = saved.get("done")
    return {"finished": saved.get("finished") is True,
            "step": step if step in STEPS else STEPS[0],
            "done": [s for s in STEPS if isinstance(done, list) and s in done],
            "steps": list(STEPS)}


def update(*, step: str | None = None, done: str | None = None,
           finished: bool | None = None) -> dict[str, Any]:
    now = read()
    if step is not None:
        if step not in STEPS:
            raise ValueError("unknown step")
        now["step"] = step
    if done is not None:
        if done not in STEPS:
            raise ValueError("unknown step")
        now["done"] = [s for s in STEPS if s in now["done"] or s == done]
    if finished is not None:
        now["finished"] = finished
    data = {key: now[key] for key in ("finished", "step", "done")}
    paths.private_write_bytes(_path(), json.dumps(data).encode("utf-8"))
    return now


def forget() -> None:
    try:
        os.unlink(_path())
    except FileNotFoundError:
        pass
