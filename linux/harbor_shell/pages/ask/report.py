"""Report a problem: a small file the person reviews, saves and passes on themselves.

It holds how a reply was made, never what was said: no question, answer or tool result."""
from __future__ import annotations

import json
import os
import platform
import re
import tempfile
from typing import Any, Mapping

ISSUES = "https://github.com/adjad/Harbor/issues/new"
MAX_NOTE = 4000


def system_version(environ: Mapping[str, str] = os.environ) -> str:
    try:
        name = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:
        name = "Linux"
    parts = [name, environ.get("XDG_CURRENT_DESKTOP", ""), environ.get("XDG_SESSION_TYPE", "")]
    return ", ".join(p for p in parts if p)


def payload(turn: Any, note: str, *, system: str, version: str) -> dict:
    d = turn.details
    result: dict[str, Any] = {
        "schema_version": 1, "expected_result": note.strip()[:MAX_NOTE], "details_included": False,
        "os_version": system, "app_version": version, "surface": "ask",
        "failed": bool(turn.error), "stopped": bool(turn.stopped), "answer_characters": len(turn.text),
        # Names only. A line that starts with an arrow is what a tool returned.
        "tools": [line for line in turn.activity
                  if re.fullmatch(r"[a-z][a-z0-9_]{0,63}(?: \((?:ok|needs ok|blocked)\))?", line)]}
    if re.fullmatch(r"[a-f0-9]{32}", turn.trace):
        result["trace_id"] = turn.trace
    if d is not None:
        result.update(model=d.model, route_role=d.role, route_source=d.source, heartbeats=d.beats)
        if d.finished and d.started:
            result["duration_seconds"] = round(d.finished - d.started, 2)
        if d.first_token and d.started:
            result["first_token_seconds"] = round(d.first_token - d.started, 2)
    return result


def text(body: dict) -> str:
    return json.dumps(body, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def save(path: str, content: str) -> str:
    """"" when it worked, else one sentence. Nobody else on this computer can read the file."""
    temporary = ""
    try:
        fd, temporary = tempfile.mkstemp(prefix=".harbor-report-", dir=os.path.dirname(path) or ".")
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(content)
        os.replace(temporary, path)
    except OSError:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
        return "Couldn't save the report there. Pick another folder."
    return ""
