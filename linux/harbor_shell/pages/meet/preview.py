"""Invented scenes for the Meet page (kit/preview.py)."""
from __future__ import annotations

from ..settings.fixtures.scenes import short, whole

NOTES = {
    "id": "aaa", "title": "Launch plan", "status": "done", "started_at": 1797240600, "heard_s": 1860, "missed_s": 12,
    "transcript": "Maya: Shall we start with the date?\nSam: The fourteenth works for me.",
    "notes": {"summary": "Sam and Maya planned the launch for Monday 14 December and split the remaining work.",
              "decisions": ["Launch on Monday 14 December", "Keep the old page up for a week"],
              "action_items": [{"task": "Send the plan to everyone", "owner": "Maya", "due": "2026-12-14"},
                               {"task": "Book the room", "owner": "Sam", "due": "2026-12-12",
                                "reminder": "2026-12-12"}],
              "follow_up": "Hi both, the launch is on Monday. Maya sends the plan; Sam books the room."}}
PAST = {"meetings": [NOTES, {"id": "bbb", "title": "Book club", "status": "stopped", "started_at": 1797067800}],
        "audio_destination": None}


def _with(ctx, record: dict) -> None:
    ctx.api.reply("GET", "/meetings/record", {"audio_destination": None, "notes_destination": None, **record})
    ctx.api.reply("GET", "/meetings", PAST)
    ctx.api.reply("GET", "/meetings/aaa", NOTES)


def start(ctx):
    _with(ctx, {"state": "idle"})


def recording(ctx):
    _with(ctx, {"state": "recording", "id": "ccc", "seconds": 754, "level": 0.6, "mic": True, "system": True,
                "heard": "So the venue holds forty people, and we have thirty-two who said yes.", "missed_s": 0})


def recording_to_a_provider(ctx):
    _with(ctx, {"state": "recording", "id": "ccc", "seconds": 754, "level": 0.6, "mic": True, "system": False,
                "heard": "So the venue holds forty people.", "missed_s": 0, "audio_destination": "OpenRouter",
                "notes_destination": "OpenRouter"})


def words_to_a_provider(ctx):
    _with(ctx, {"state": "idle", "notes_destination": "OpenRouter"})


def unknown(ctx):
    _with(ctx, {"state": "idle", "audio_destination": ""})


def no_microphone(ctx):
    _with(ctx, {"state": "recording", "id": "ccc", "seconds": 4, "level": 0, "mic": False, "system": False,
                "heard": "", "missed_s": 0})


def notes(ctx):
    _with(ctx, {"state": "idle"})
    return lambda page: page.model.act(("open", "aaa"))


def delete(ctx):
    _with(ctx, {"state": "idle"})
    return lambda page: page.model.act(("ask", "delete:bbb"))


SCENES = {**whole({"start": start, "recording": recording, "recording-cloud": recording_to_a_provider,
                   "words-cloud": words_to_a_provider, "unknown": unknown, "no-microphone": no_microphone, "notes": notes, "delete": delete}), "notes-short": short(notes)}
