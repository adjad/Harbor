"""What shared code says on Linux: never a Mac, the notch or an Apple app, and on a Mac the
very same text as before. Runs in its own process, because much of it is built on import."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from service import hostplatform

ROOT = Path(__file__).resolve().parents[1]
APPLE = r"\b(Mac|macOS|notch|Apple|iMessage|Finder|Spotlight|Keychain|System Settings|AppleScript|osascript|(?:Reminders|Calendar|Mail)\.app)\b"

_CHILD = """
import asyncio, json, re, sys
sys.path.insert(0, ".")
from service import hostplatform
hostplatform.IS_LINUX = sys.argv[1] == "linux"
hostplatform.IS_MACOS = not hostplatform.IS_LINUX
hostplatform.IS_INTEL_MAC = False
import service.skills.tools, service.tools
from service import documents, local_http, main, model_only
from service.agent import loop
from service.inference.inference_errors import *
from service.inference import inference_errors
from service.tools.registry import REGISTRY, tool_schemas
hostplatform.hide_mac_only_tools()
if hostplatform.IS_LINUX:             # as the reminder and calendar parts do when they start
    from service.providers.calendar import tools as calendar_tools
    from service.providers.tasks import tools as reminder_tools
    calendar_tools.install()
    reminder_tools.install()
from starlette.datastructures import Headers
offered = {schema["function"]["name"] for schema in tool_schemas()}
memory = next(kind for kind in vars(inference_errors).values()
              if isinstance(kind, type) and getattr(kind, "reason", "") == "model_memory_limit")
print(json.dumps({
    "fast": main.ROLE_SYSTEM["fast"], "general": main.ROLE_SYSTEM["general"],
    "system": loop.build_system(offered), "every rule": loop.build_system(set(REGISTRY)), "knowledge": model_only.ASK_KNOWLEDGE_HINT,
    "voice": main._VOICE_TOO_SLOW, "picture": main.PICTURE_LOCAL_ONLY_NOTICE,
    "document": documents.TOO_SLOW_TO_ANSWER, "memory": str(memory()),
    "origin": local_http.browser_request_problem("GET", Headers({"host": "invented.example"})),
    "clock": loop._CALENDAR_BATCH_STALE_MESSAGE,
    **{"tool " + s["function"]["name"]: s["function"]["description"] for s in tool_schemas()}}))
"""


def said(system: str, home) -> dict[str, str]:
    done = subprocess.run([sys.executable, "-c", _CHILD, system], cwd=ROOT, capture_output=True, text=True,
                          env={**os.environ, "HARBOR_HOME": str(home)}, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_shared_text_names_no_apple_thing_on_linux(tmp_path):
    import re
    found = {name: sorted(set(re.findall(APPLE, text))) for name, text in said("linux", tmp_path).items()}
    assert {name: words for name, words in found.items() if words} == {}


def test_a_mac_still_reads_the_same_sentences(tmp_path):
    text = said("mac", tmp_path)
    assert text["fast"].startswith("You are Harbor, a gentle, calm assistant on the user's Mac. Answer kindly")
    assert "assistant on the user's Mac. Give full, specific answers" in text["general"]
    assert "than this Mac could hear" in text["voice"] and "this Mac's own address" in text["origin"]
    assert "directory on the user's Mac" in text["tool list_dir"]
    assert text["system"].startswith("You are Harbor, a private assistant running locally on the user's Mac.")


@pytest.mark.parametrize("linux", [True, False])
def test_say_changes_only_linux(monkeypatch, linux):
    monkeypatch.setattr(hostplatform, "IS_LINUX", linux)
    text = "Your Mac, this Mac's clock, and a file named Mac notes."
    assert hostplatform.say(text) == (
        "Your computer, this computer's clock, and a file named Mac notes." if linux else text)
