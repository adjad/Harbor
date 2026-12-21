"""A voice note from the iPhone (POST /voice/note) is heard by the same voice path as the
notch's (service/voice.py) and kept as a reminder on today's Day; nothing acts on its words.
No model, no real store: the transcript and the store are stand-ins, every value invented."""
from __future__ import annotations

import asyncio
import os
import tempfile

os.environ.setdefault("HARBOR_HOME", tempfile.mkdtemp(prefix="harbor-voice-note-"))

import pytest
from fastapi import HTTPException

from service import main, voice


class Store:
    def __init__(self):
        self.added = []

    def add_manual(self, title, when_ts, kind="reminder", context=None, **_):
        self.added.append({"title": title, "when_ts": when_ts, "kind": kind, "context": context})
        return {"id": "c1", "title": title, "kind": kind}


class Hub:
    def __init__(self):
        self.events = []

    async def publish(self, event):
        self.events.append(event)


@pytest.fixture
def day(monkeypatch):
    store, hub = Store(), Hub()
    monkeypatch.setattr(main, "assistant_store", store)
    monkeypatch.setattr(main, "assistant_hub", hub)
    return store, hub


def _heard(monkeypatch, outcome):
    async def transcribe(audio, **_):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome
    monkeypatch.setattr(voice, "transcribe", transcribe)


def test_a_note_becomes_a_reminder_on_today(day, monkeypatch):
    store, hub = day
    _heard(monkeypatch, "  Pick up the   dry cleaning  ")
    reply = asyncio.run(main.voice_note({"audio": "UklGRg=="}))
    assert reply["ok"] is True and reply["text"] == "Pick up the dry cleaning"
    [added] = store.added
    assert added["title"] == "Pick up the dry cleaning" and added["kind"] == "reminder"
    assert added["context"] == "Voice note from iPhone: Pick up the dry cleaning"
    assert hub.events == [{"type": "changed"}]


def test_a_long_note_keeps_its_words_and_a_short_title(day, monkeypatch):
    store, _ = day
    words = "word " * 80
    _heard(monkeypatch, words)
    asyncio.run(main.voice_note({"audio": "UklGRg=="}))
    [added] = store.added
    assert len(added["title"]) == 120 and added["title"].endswith("…")
    assert added["context"].endswith(words.strip())


def test_a_note_never_starts_an_ask_turn(day, monkeypatch):
    called = []
    monkeypatch.setattr(main, "run_agent", lambda *a, **k: called.append(a))
    _heard(monkeypatch, "Email the landlord that I'm moving out")
    asyncio.run(main.voice_note({"audio": "UklGRg=="}))
    assert called == []


@pytest.mark.parametrize("outcome,status", [
    ("", 422), ("   ", 422),
    (voice.VoiceUnavailable("Voice needs a model that can hear."), 409),
    (ValueError("clip is too long"), 400),
    (TimeoutError("model busy"), 503),
    (RuntimeError("engine fell over"), 502),
])
def test_a_note_that_cannot_be_heard_adds_nothing(day, monkeypatch, outcome, status):
    store, hub = day
    _heard(monkeypatch, outcome)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(main.voice_note({"audio": "UklGRg=="}))
    assert caught.value.status_code == status
    assert store.added == [] and hub.events == []
