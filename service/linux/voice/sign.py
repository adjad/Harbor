"""What Harbor is recording or saying now, told to every window, card and tray icon.

Harbor never records without showing it. A recording starts only while something that can
draw the sign is connected to /assistant/events, and a meeting ends when nothing has been
for SIGHT_S (service/linux/voice/meeting.py checks).
"""
from __future__ import annotations

import time

from service.assistant.hub import hub

SIGHT_S = 90.0
NOT_SHOWN = ("Harbor can't show that it is listening right now, so it didn't start. "
             "Open Harbor's window and try again.")

recording: dict | None = None
speaking: dict | None = None
_seen_at = 0.0


def can_show() -> bool:
    """Something that draws the sign is connected now."""
    return hub.has_subscribers


def out_of_sight(now: float | None = None) -> bool:
    """Nothing has been connected for SIGHT_S. Ask about once a second while recording."""
    global _seen_at
    now = time.monotonic() if now is None else now
    if can_show():
        _seen_at = now
    return now - _seen_at > SIGHT_S


def record(kind: str, *, system: bool = False) -> None:
    global recording, _seen_at
    _seen_at = time.monotonic()
    recording = {"kind": kind, "since": time.time(), "system": system}
    _tell("recording", recording)


def record_over() -> None:
    global recording
    if recording is not None:
        recording = None
        _tell("recording", None)


def speak(speech_id: str) -> None:
    global speaking
    speaking = {"id": speech_id}
    _tell("speaking", speaking)


def speak_over(speech_id: str) -> None:
    global speaking
    if speaking is not None and speaking["id"] == speech_id:
        speaking = None
        _tell("speaking", None)


def _tell(what: str, value: dict | None) -> None:
    hub.publish_sync({"type": what, what: value}, durable=False)
