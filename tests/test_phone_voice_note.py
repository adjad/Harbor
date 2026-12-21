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


LOCAL = object()


@pytest.fixture
def day(monkeypatch):
    monkeypatch.setattr(voice, "local_ears", lambda: (LOCAL, "local-model"))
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


def test_a_note_is_heard_by_the_local_model(day, monkeypatch):
    seen = []

    async def transcribe(audio, *, client=None, model=None):
        seen.append((client, model))
        return "water the plants"
    monkeypatch.setattr(voice, "transcribe", transcribe)
    asyncio.run(main.voice_note({"audio": "UklGRg=="}))
    assert seen == [(LOCAL, "local-model")]


class Cloud:
    managed = False


def test_a_cloud_ask_model_never_hears_a_note(monkeypatch):
    from service.inference import remote_policy
    monkeypatch.setattr(voice, "_linux_ears", lambda: None)
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: object())
    with pytest.raises(voice.VoiceUnavailable) as caught:
        voice.local_ears()
    assert "only on this Mac" in str(caught.value)
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: None)
    monkeypatch.setattr(voice, "_resolve", lambda: (Cloud(), "cloud-model"))
    with pytest.raises(voice.VoiceUnavailable):
        voice.local_ears()


def test_the_route_refuses_without_local_ears_and_sends_nothing(monkeypatch):
    def refuse():
        raise voice.VoiceUnavailable(voice.PHONE_NOTE_LOCAL_ONLY)
    sent = []

    async def transcribe(*a, **k):
        sent.append(a)
        return "x"
    monkeypatch.setattr(voice, "local_ears", refuse)
    monkeypatch.setattr(voice, "transcribe", transcribe)
    store = Store()
    monkeypatch.setattr(main, "assistant_store", store)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(main.voice_note({"audio": "UklGRg=="}))
    assert caught.value.status_code == 409 and sent == [] and store.added == []


def test_the_backend_caps_a_note_body_at_the_clip_limit():
    from starlette.testclient import TestClient
    from service import local_http
    reached = []

    async def app(scope, receive, send):
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})
    limit = local_http._LIMITED_PATHS["/voice/note"]
    # A full 30.5 s clip as base64 fits; well beyond it does not.
    assert (voice._MAX_BYTES * 4) // 3 + 1024 < limit < 2 * 1024 * 1024
    client = TestClient(local_http.BodyLimit(app))
    assert client.post("/voice/note", content=b"x" * ((voice._MAX_BYTES * 4) // 3)).status_code == 200
    too_big = client.post("/voice/note", content=b"x" * (limit + 1))
    assert too_big.status_code == 413 and "30 seconds" in too_big.json()["detail"]
    assert reached == ["/voice/note"]
