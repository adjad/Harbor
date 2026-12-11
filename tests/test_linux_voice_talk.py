"""Ask by voice, read aloud and meetings on Linux, with a stand-in microphone, speaker and
speech model: what the person is told, what is shown while recording, and what is stopped."""
from __future__ import annotations

import asyncio
import base64
import json
import math
import struct
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import hostplatform, meetings, meetings_api, voice
from service.assistant.hub import hub
from service.linux.voice import (api, audio, capture, engine, hearing, listening, meeting, meeting_api, models, prefs,
                                 sign, speaking, tool)

LOUD = b"".join(struct.pack("<h", int(9000 * math.sin(i / 5))) for i in range(320))
QUIET = bytes(640)
STANDIN = f"""
import sys, json; sys.path.insert(0, {engine._ROOT!r})
from service.linux.voice import worker
class Ears:
    def __init__(self, model): pass
    def begin(self): return [0]
    def take(self, heard, pcm, live=True): heard[0] += any(pcm); return "hello" if heard[0] else ""
    def finish(self, heard): return "hello there" if heard[0] else ""
class Mouth:
    rate = 24000
    def __init__(self, model): pass
    def say(self, sentence, voice, speed): return bytes(4800)
worker.BUILDERS.update(moonshine=Ears, kokoro=Mouth)
worker.main()
"""


class Microphone:
    """Plays a list of 20 ms frames, then quiet. Made by `microphone(...)`."""
    frames: list = []
    system_frames: list = []
    open_now = 0
    fail: Exception | None = None

    def __init__(self, *, system=False):
        self.left = list(self.system_frames if system else self.frames)
        self.system = system

    async def __aenter__(self):
        if self.fail and not self.system:
            raise self.fail
        Microphone.open_now += 1
        self.here = True
        return self

    async def __aexit__(self, *_):
        await self.close()

    async def close(self):
        if getattr(self, "here", False):
            self.here = False
            Microphone.open_now -= 1

    async def read(self):
        await asyncio.sleep(0)
        if not getattr(self, "here", False):
            raise capture.CaptureError(capture.MIC_STOPPED)
        frame = self.left.pop(0) if self.left else QUIET
        if isinstance(frame, Exception):
            raise frame
        return frame


@pytest.fixture(autouse=True)
def computer(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(models, "ears_ready", lambda: True)
    monkeypatch.setattr(models, "voices_ready", lambda: True)
    monkeypatch.setattr(capture, "Recorder", Microphone)
    monkeypatch.setattr(speaking, "system_voice", lambda: False)
    played = tmp_path / "played"
    monkeypatch.setattr(speaking, "_player", lambda: [
        sys.executable, "-c", f"import sys; open({str(played)!r}, 'ab').write(sys.stdin.buffer.read())"])
    command = [sys.executable, "-I", "-B", "-c", STANDIN]
    monkeypatch.setattr(engine, "ears", engine.Engine("hearing", command=command))
    monkeypatch.setattr(engine, "mouth", engine.Engine("speaking", command=command))
    monkeypatch.setattr(sign, "can_show", lambda: True)
    monkeypatch.setattr(Microphone, "frames", [])
    monkeypatch.setattr(Microphone, "system_frames", [])
    monkeypatch.setattr(Microphone, "fail", None)
    Microphone.open_now = 0
    told: list = []
    monkeypatch.setattr(hub, "publish_sync", lambda event, **_: told.append(event) or event)
    for module, name in ((sign, "recording"), (sign, "speaking"), (listening, "_stop"), (speaking, "_task"),
                         (meeting, "_now"), (tool, "loop")):
        monkeypatch.setattr(module, name, None)
    return type("Computer", (), {"told": told, "played": played})


def run(work):
    async def go():
        try:
            return await asyncio.wait_for(work, 30)
        finally:
            await speaking.stop()
            await engine.ears.close()
            await engine.mouth.close()
    return asyncio.run(go())


async def all_events():
    return [event async for event in listening.listen()]


# --- ask by voice ---------------------------------------------------------------------------

def test_a_question_becomes_words_and_the_microphone_closes(computer):
    Microphone.frames = [QUIET] * 20 + [LOUD] * 60
    events = run(all_events())
    assert [e for e in events if e["type"] == "state"] == [
        {"type": "state", "state": "loading"}, {"type": "state", "state": "listening"}]
    assert events[-1] == {"type": "done", "text": "hello there", "reason": "pause"}
    levels = [e["level"] for e in events if e["type"] == "level"]
    assert levels and max(levels) > 0.5 and all(0 <= level <= 1 for level in levels)
    assert Microphone.open_now == 0 and sign.recording is None
    assert [e["recording"] and e["recording"]["kind"] for e in computer.told] == ["ask", None]


@pytest.mark.parametrize("replies, voice, loads", [
    ("afterVoice", True, True), ("off", True, False), ("afterVoice", False, False)])
def test_the_voice_is_loaded_while_the_answer_is_written(monkeypatch, replies, voice, loads):
    monkeypatch.setattr(models, "voices_ready", lambda: voice)
    prefs.save(replies=replies)
    Microphone.frames = [LOUD] * 60

    async def go():
        await all_events()
        for _ in range(100):
            if engine.mouth.loaded:
                break
            await asyncio.sleep(0.02)
        return engine.mouth.loaded
    assert run(go()) is loads


def test_silence_is_said_and_nothing_is_sent():
    assert run(all_events())[-1] == {"type": "nothing", "detail": listening.NO_SOUND}


def test_stop_finishes_with_what_was_said():
    Microphone.frames = [QUIET] * 20 + [LOUD] * 5000

    async def work():
        events = []
        async for event in listening.listen():
            events.append(event)
            if len([e for e in events if e["type"] == "level"]) == 12:
                assert listening.stop()
        return events
    assert run(work())[-1] == {"type": "done", "text": "hello there", "reason": "stopped"}


def test_going_away_closes_the_microphone(computer):
    Microphone.frames = [LOUD] * 5000

    async def work():
        stream = listening.listen()
        async for event in stream:
            if event["type"] == "level":
                break
        assert Microphone.open_now == 1 and sign.recording["kind"] == "ask"
        await stream.aclose()
        assert Microphone.open_now == 0 and sign.recording is None and listening._stop is None
        assert (await all_events())[-1]["type"] != "error"          # and it can be used again
    run(work())


def test_every_reason_it_cannot_listen_has_a_sentence_and_a_fix(monkeypatch):
    Microphone.fail = capture.CaptureError(capture.NO_MICROPHONE, "sound_settings")
    assert run(all_events())[-1] == {"type": "error", "detail": capture.NO_MICROPHONE, "fix": "sound_settings"}
    monkeypatch.setattr(sign, "can_show", lambda: False)
    assert run(all_events()) == [{"type": "error", "detail": sign.NOT_SHOWN, "fix": ""}]
    monkeypatch.setattr(sign, "can_show", lambda: True)
    monkeypatch.setattr(models, "ears_ready", lambda: False)
    monkeypatch.setattr(listening, "_cloud", lambda: False)
    assert run(all_events()) == [{"type": "error", "detail": hearing.NEEDS_MODEL, "fix": "download_speech"}]


def test_a_model_that_fails_is_said_and_the_microphone_closes(monkeypatch):
    Microphone.frames = [LOUD] * 5000
    monkeypatch.setattr(engine, "ears", engine.Engine("hearing", command=[sys.executable, "-c", "pass"]))
    assert run(all_events())[-1] == {"type": "error", "detail": listening.FAILED, "fix": ""}
    assert Microphone.open_now == 0


def test_the_shared_voice_module_hears_on_this_computer():
    clip = base64.b64encode(audio.wav(LOUD * 50)).decode()
    assert run(voice.transcribe(clip)) == "hello there"
    assert voice._resolve() == (hearing.EARS, models.ears_name()) and meetings_api.audio_destination() is None


def test_without_the_speech_model_the_sentence_is_about_this_computer(monkeypatch):
    monkeypatch.setattr(models, "ears_ready", lambda: False)
    with pytest.raises(voice.VoiceUnavailable) as refused:
        run(voice.transcribe(base64.b64encode(audio.wav(LOUD * 50)).decode()))
    assert "speech model" in str(refused.value) and "Mac" not in str(refused.value)


# --- read aloud ------------------------------------------------------------------------------

async def _quiet():
    await asyncio.wait({speaking._task})


def test_a_reply_is_read_only_when_the_person_wants_it(computer):
    async def work():
        assert await speaking.start("Hello.") == {"speaking": False, "detail": ""}
        assert (await speaking.start("Hello. Again.", asked_by_voice=True))["speaking"]
        await _quiet()
        prefs.save(replies="off")
        assert not (await speaking.start("Hello.", asked_by_voice=True))["speaking"]
        assert (await speaking.start("Hello.", force=True))["speaking"]
        await _quiet()
    run(work())
    assert computer.played.stat().st_size == 4800 * 3
    assert [bool(e["speaking"]) for e in computer.told] == [True, False, True, False]


def test_opening_the_microphone_stops_speech(computer, monkeypatch):
    monkeypatch.setattr(speaking, "_player", lambda: [sys.executable, "-c", "import time; time.sleep(60)"])

    async def work():
        assert (await speaking.start("Hello.", force=True))["speaking"]
        await asyncio.sleep(0.1)
        await all_events()
        assert speaking._task is None and sign.speaking is None
    run(work())


def test_nothing_is_said_while_a_meeting_is_recorded():
    sign.record("meeting")
    assert run(speaking.start("Hello.", force=True)) == {"speaking": False, "detail": speaking.IN_MEETING}


def test_the_language_decides_who_reads():
    assert speaking.language("The meeting is at noon and the room is booked.") == "en"
    assert speaking.language("La reunión es a las tres y la sala está en el segundo piso.") == "es"
    assert speaking.language("Die Besprechung ist um drei und der Raum ist nicht frei.") == "de"
    assert speaking.language("会議は三時です") == "" and speaking.language("12:30") == "en"


def test_the_voice_that_is_used(monkeypatch):
    assert speaking.using() == models.VOICES[0]["id"] and models.VOICES[0]["gender"] == "male"
    assert speaking.using("kokoro-emma") == "kokoro-emma" and speaking.using("gone") == models.VOICES[0]["id"]
    monkeypatch.setattr(models, "voices_ready", lambda: False)
    assert speaking.using() == ""
    assert run(speaking.start("Hello.", force=True))["detail"] == speaking.NO_VOICE
    monkeypatch.setattr(speaking, "system_voice", lambda: True)
    assert speaking.using("kokoro-emma") == "system"


def test_the_tool_speaks_and_saves(computer, tmp_path):
    async def work():
        tool.loop = asyncio.get_running_loop()
        spoke = await asyncio.to_thread(tool.text_to_speech, "Hello.")
        saved = await asyncio.to_thread(tool.text_to_speech, "Hello. Again.", "Emma", str(tmp_path / "out.aiff"))
        sign.record("meeting")
        return spoke, saved, await asyncio.to_thread(tool.text_to_speech, "Hello.")
    spoke, saved, refused = run(work())
    assert spoke == "Spoken." and saved == "Saved speech to out.wav." and speaking.IN_MEETING in refused
    data = (tmp_path / "out.wav").read_bytes()
    assert len(data) == 44 + 9600 and struct.unpack_from("<I", data, 24)[0] == models.VOICE_RATE


# --- meetings --------------------------------------------------------------------------------

@pytest.fixture
def notes(monkeypatch):
    async def write(text, **_):
        return {"title": "Plans", "summary": text, "decisions": [], "action_items": [], "follow_up": ""}
    monkeypatch.setattr(meetings, "write_notes", write)
    monkeypatch.setattr(voice, "writer", lambda: (None, "chat"))
    monkeypatch.setattr(meetings, "_cloud_notes", lambda client: False)


async def _recorded(**options):
    """Start, wait for the frames to run out, stop, and wait for the notes."""
    await meeting.start(**options)
    session = meeting._now
    await asyncio.sleep(0.3)
    during = meeting.status()
    await meeting.stop()
    await session.task
    return during, meeting.status(), await meetings.get(session.id)


def test_a_meeting_is_heard_and_written_up(computer, notes):
    Microphone.frames = [LOUD] * 1600
    Microphone.system_frames = [LOUD] * 1600
    during, after, kept = run(_recorded(title="Weekly", system_audio=True))
    assert during["state"] == "recording" and during["mic"] and during["system"] and during["seconds"] > 0
    assert after["state"] == "idle" and after["heard"].startswith("hello there")
    assert kept["status"] == "done" and kept["title"] == "Weekly" and kept["notes"]["title"] == "Plans"
    assert kept["missed_s"] == 0 and Microphone.open_now == 0 and sign.recording is None
    assert computer.told[0]["recording"]["kind"] == "meeting" and computer.told[0]["recording"]["system"]


def test_a_meeting_stops_itself_when_nothing_shows_it(monkeypatch, notes):
    Microphone.frames = [LOUD] * 500
    monkeypatch.setattr(sign, "out_of_sight", lambda: True)

    async def work():
        await meeting.start()
        await meeting._now.task
        return meeting.status()
    assert run(work())["detail"] == meeting.UNSEEN and Microphone.open_now == 0


def test_the_time_limit_and_a_lost_microphone_keep_what_was_heard(monkeypatch, notes):
    async def work():
        await meeting.start()
        session = meeting._now
        await session.task
        return meeting.status()["detail"], (await meetings.get(session.id))["status"]
    with monkeypatch.context() as short:
        short.setattr(meetings, "MAX_MEETING_S", 11.0)
        Microphone.frames = [LOUD] * 1000
        assert run(work()) == (meeting.LIMIT, "done")
    monkeypatch.setattr(meeting, "_REOPEN_S", 0)
    Microphone.frames = [LOUD] * 20 + [capture.CaptureError(capture.MIC_STOPPED)]
    assert run(work()) == (meeting.MIC_LOST, "done")


def test_the_call_lines_up_with_the_microphone(monkeypatch):
    """Windows cut in quiet places still carry the call's sound from the same moment."""
    beat = struct.pack("<h", 100) * 320
    Microphone.frames = [beat] * 1400
    Microphone.system_frames = [beat] * 1400

    async def work():
        windows = asyncio.Queue()
        session = meeting.Session("x")
        mic = Microphone()
        await mic.__aenter__()
        recording = asyncio.create_task(meeting._record(session, mic, True, windows))
        while session.seconds < 27.9:
            await asyncio.sleep(0)
        session.stopping.set()
        await recording
        return [windows.get_nowait()[1] for _ in range(windows.qsize())]
    first, *_ = run(work())
    both = audio.samples(first)
    assert 20 * audio.RATE <= len(both) <= 25 * audio.RATE
    assert sum(value == 200 for value in both) > 0.95 * len(both)


def test_one_meeting_at_a_time_and_not_unseen(monkeypatch, notes):
    Microphone.frames = [LOUD] * 5000

    async def work():
        await meeting.start()
        with pytest.raises(meetings.MeetingError, match="already"):
            await meeting.start()
        assert (await all_events())[-1]["detail"] == listening.IN_MEETING
        await meeting.stop()
        await meeting._now.task
        monkeypatch.setattr(sign, "can_show", lambda: False)
        with pytest.raises(meetings.MeetingError) as refused:
            await meeting.start()
        assert str(refused.value) == sign.NOT_SHOWN and Microphone.open_now == 0
    run(work())


def test_the_sign_is_out_of_sight_only_after_a_while(monkeypatch):
    sign.record("meeting")
    began = sign._seen_at
    monkeypatch.setattr(sign, "can_show", lambda: False)
    assert not sign.out_of_sight(began + 80) and sign.out_of_sight(began + 91)
    monkeypatch.setattr(sign, "can_show", lambda: True)
    assert not sign.out_of_sight(began + 200)


# --- routes -----------------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(capture, "problem", lambda **_: None)
    monkeypatch.setattr(capture, "devices", lambda **_: capture.Devices(True, "Webcam", "Speakers"))
    app = FastAPI()
    for router in (api.router, meetings_api.router, meeting_api.router):
        app.include_router(router)
    with TestClient(app) as made:
        yield made


def test_the_state_and_the_choices(client):
    state = client.get("/voice/state").json()
    assert state["mic"] == {"ok": True, "name": "Webcam", "detail": "", "fix": ""}
    assert state["recording"] is None and state["speech"]["state"] == "ready"
    changed = client.post("/voice/settings", json={"voice": "kokoro-emma", "rate": 1.25}).json()
    assert (changed["using"], changed["rate"], changed["replies"]) == ("kokoro-emma", 1.25, "afterVoice")
    assert client.get("/voice/voices").json() == changed
    assert client.post("/voice/settings", json={"voice": "nobody"}).status_code == 400
    assert client.post("/voice/settings", json={"rate": 9}).status_code == 422
    assert client.get("/meetings/record").json()["state"] == "idle"


def test_listening_over_http(client):
    Microphone.frames = [QUIET] * 20 + [LOUD] * 60
    body = client.post("/voice/listen", json={}).text
    events = [json.loads(line[6:]) for line in body.split("\n\n") if line]
    assert events[-1]["type"] == "done"


@pytest.mark.parametrize("path", ["/voice/listen", "/voice/listen/stop", "/voice/warm", "/voice/speak",
                                  "/voice/speak/stop", "/voice/settings", "/voice/sample", "/meetings/record",
                                  "/meetings/record/stop"])
def test_a_web_page_can_use_none_of_it(client, path):
    assert client.post(path, json={}, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert client.post(path, content="{}", headers={"Content-Type": "text/plain"}).status_code == 415


def test_the_list_of_what_is_wrong_is_never_about_a_mac(monkeypatch):
    from service.linux.features import meeting as meeting_feature, voice as voice_feature
    monkeypatch.setattr(capture, "known_problem", lambda: capture.CaptureError(capture.NO_MICROPHONE))
    for ready in (True, False):
        monkeypatch.setattr(models, "ears_ready", lambda: ready)
        monkeypatch.setattr(models, "voices_ready", lambda: ready)
        rows = voice_feature.doctor() + meeting_feature.doctor()
        assert all(state in ("ok", "limited", "missing") and text.endswith(".") for _, state, text in rows)
        assert not any(word in text for _, _, text in rows for word in ("Mac", "notch", "System Settings"))
    assert voice_feature.tools() == {"text_to_speech": speaking.NO_VOICE}
