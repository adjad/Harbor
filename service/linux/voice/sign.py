"""What Harbor is recording or saying now, told to every window, card and tray icon.

Harbor never records without showing it. A recording starts only while something that can
draw the sign is connected to /assistant/events and, once the card has said where the sign can
be drawn (POST /voice/sign: its tray icon has a host, or the card is open), while one of those is
so. That report holds only for the connections it was made on: when one connects or the last
leaves, it is forgotten until the card says again. A question stops when the card says neither;
a meeting ends when neither has been so for SIGHT_S (service/linux/voice/meeting.py checks).

One thing records at a time. It claims the microphone before its first await and shows the sign
before it opens it, so nothing else can record, speak or take the sign down meanwhile.
"""
from __future__ import annotations

import time

SIGHT_S = 90.0
NOT_SHOWN = ("Harbor can't show that it is listening right now, so it didn't start. "
             "Open Harbor's window and try again.")

claimed = ""                    # "ask" or "meeting" from the claim to the release
recording: dict | None = None
speaking: dict | None = None
shown = False                   # something that draws the sign was connected during this recording
_seen_at = 0.0
reported: dict | None = None    # the card's last {"tray", "card"}; None until it says
_reported_with: frozenset = frozenset()     # who was connected to /assistant/events when it said


def _hub():
    # Only when it is needed: importing it opens the person's data, and `harbor doctor` mustn't.
    from service.assistant.hub import hub
    return hub


def _connected() -> frozenset:
    # The hub keeps no record of who connects and leaves; its subscriber queues are who is
    # connected now. Read only, never changed.
    return frozenset(getattr(_hub(), "_subs", ()))


def _report() -> dict | None:
    """The card's report, while the connections it was made on are the ones still here."""
    global reported
    if reported is not None and _connected() != _reported_with:
        reported = None             # a window came or the last went: what it said no longer holds
    return reported


def can_show() -> bool:
    """Something that draws the sign is connected now and, if the card has said, it can be
    drawn: the tray icon has a host or the card is open."""
    if not _hub().has_subscribers:
        return False
    said = _report()
    return said is None or bool(said["tray"] or said["card"])


def said_unseen() -> bool:
    """The card has said the sign can be drawn nowhere: stop a question at once."""
    said = _report()
    return said is not None and not (said["tray"] or said["card"])


def report(tray: bool, card: bool) -> None:
    """The card says whether its tray icon has a host, and whether it is open. Sent after it
    connects to /assistant/events, and when either changes."""
    global reported, _reported_with
    reported, _reported_with = {"tray": bool(tray), "card": bool(card)}, _connected()


def out_of_sight(now: float | None = None) -> bool:
    """Nothing has been connected for SIGHT_S. Ask about once a second while recording."""
    global _seen_at, shown
    now = time.monotonic() if now is None else now
    if can_show():
        _seen_at, shown = now, True
    return now - _seen_at > SIGHT_S


def claim(kind: str) -> bool:
    """Take the one right to record. False when something else has it."""
    global claimed
    if claimed:
        return False
    claimed = kind
    return True


def release() -> None:
    """The owner of the claim is done, its microphone closed."""
    global claimed
    record_over()
    claimed = ""


def record(kind: str, *, system: bool = False) -> None:
    global claimed, recording, shown, _seen_at
    claimed = kind
    _seen_at, shown = time.monotonic(), can_show()
    recording = {"kind": kind, "since": time.time(), "system": system}
    _tell("recording", recording)


def show_again() -> None:
    """Tell everything that draws the sign once more, as after the screen was locked."""
    if recording is not None:
        _tell("recording", recording)


def microphone_only() -> None:
    """The computer's own sound turned out not to be recorded."""
    global recording
    if recording is not None and recording["system"]:
        recording = {**recording, "system": False}
        _tell("recording", recording)


def record_over() -> None:
    """The microphone is closed. The claim stays until release()."""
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
    _hub().publish_sync({"type": what, what: value}, durable=False)
