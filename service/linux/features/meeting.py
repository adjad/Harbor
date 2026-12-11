"""Meeting notes: recording in the service, transcripts on this computer (service/meetings.py)."""
from __future__ import annotations

AREA = "meeting"
TOOLS = {}


def tools() -> dict[str, str]:
    return {}


def doctor() -> list[tuple[str, str, str]]:
    from service.linux.voice import capture, hearing, models
    if not models.ears_ready():
        return [("meeting notes", "missing", hearing.NEEDS_MODEL)]
    if trouble := capture.known_problem():
        return [("meeting notes", "missing", str(trouble))]
    if (found := capture.known()) and not found.output:
        return [("meeting notes", "limited", "Harbor can hear the microphone but not this computer's own sound.")]
    return [("meeting notes", "ok", "Harbor can record the microphone and this computer's own sound.")]


def routers() -> list:
    from service.linux.voice.meeting_api import router
    return [router]
