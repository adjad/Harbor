"""docs/linux/subsystems/inference-engine.md names files, flags and the engine pin; each must still
be what the code has. A file the page names as deleted or not written yet is the exception."""
from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DOC = (REPO / "docs" / "linux" / "subsystems" / "inference-engine.md").read_text(encoding="utf-8")
GONE = ("deleted", "not written")


def _named_paths() -> list[tuple[int, str]]:
    found = []
    for number, line in enumerate(DOC.splitlines(), 1):
        if any(word in line for word in GONE):
            continue
        for path in re.findall(r"`((?:service|linux)/[A-Za-z0-9_./*-]+)`", line):
            found.append((number, path.rstrip("/.").removesuffix("/*")))
    return found


def test_every_file_it_names_is_there():
    named = _named_paths()
    assert len(named) > 40
    missing = [f"line {number}: {path}" for number, path in named if not (REPO / path).exists()]
    assert missing == []


def test_it_names_the_pinned_engine():
    tag = json.loads((REPO / "linux" / "engine.lock.json").read_text(encoding="utf-8"))["engine"]["tag"]
    assert f"`{tag}`" in DOC
    stale = {found for found in re.findall(r"`(b1\d{4})`", DOC) if found != tag}
    assert stale == set()


def test_the_launch_flags_it_shows_are_the_ones_harbor_passes():
    code = "".join((REPO / "service" / "engine" / "linux" / name).read_text(encoding="utf-8")
                   for name in ("runtime.py", "process.py"))
    blocks = re.findall(r"```\n(<engine>/llama-server.*?|llama-server --model.*?)```", DOC, re.S)
    assert len(blocks) == 2
    flags = {flag for block in blocks for flag in re.findall(r"(?<![\w-])(--?[a-z][a-z-]*)", block)}
    assert {"--gpu-layers", "--parallel", "--embedding"} <= flags
    assert sorted(flag for flag in flags if f'"{flag}"' not in code) == []
