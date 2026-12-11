"""Ask by voice, read aloud and meetings on Linux, with a stand-in microphone, speaker and
speech model: what the person is told, what is shown while recording, and what is stopped."""
from __future__ import annotations

import asyncio
import base64
import json
import math
import shutil
import struct
import sys
import tempfile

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
    monkeypatch.setattr(sign, "claimed", "")
    monkeypatch.setattr(speaking, "_changing", asyncio.Lock())
    monkeypatch.setattr(meetings, "_lock", asyncio.Lock())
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


async def until(true, seconds=10.0):
    async with asyncio.timeout(seconds):
        while not true():
            await asyncio.sleep(0.01)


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


def test_two_requests_to_speak_leave_one_that_can_be_stopped(monkeypatch):
    monkeypatch.setattr(speaking, "_player", lambda: [sys.executable, "-c", "import time; time.sleep(60)"])

    async def work():
        await speaking.start("Hello.", force=True)
        await asyncio.sleep(0.05)
        both = await asyncio.gather(*(speaking.start(f"Number {n}.", force=True) for n in range(3)))
        assert all(answer["speaking"] for answer in both)
        assert len(reading()) == 1
        await speaking.stop()
        assert not reading() and sign.speaking is None
    run(work())


def reading():
    return [task for task in asyncio.all_tasks() if task.get_name() == "read aloud" and not task.done()]


class Dispatcher:
    """Stands in for speech-dispatcher: answers as 0.12 does, and "speaks" until told to stop."""

    def __init__(self, seconds):
        self.seconds, self.told, self.spoken = seconds, [], ""

    async def __call__(self, reader, writer):
        def answer(text):
            writer.write(text.encode() + b"\r\n")
        ending = None
        while line := (await reader.readline()).decode().rstrip("\r\n"):
            self.told.append(line)
            if line == "SPEAK":
                answer("230 OK RECEIVING DATA")
                while (line := (await reader.readline()).decode().rstrip("\r\n")) != ".":
                    self.spoken += line
                answer("225-21\r\n225 OK MESSAGE QUEUED")
                ending = asyncio.get_running_loop().call_later(
                    self.seconds, answer, "702-21\r\n702-4\r\n702 END")
            elif line == "CANCEL SELF":
                ending.cancel()
                answer("703-21\r\n703-4\r\n703 CANCELED\r\n210 OK CANCELED")
            else:
                answer("208 OK")
        writer.close()


@pytest.mark.parametrize("seconds", [0.05, 60])
def test_the_system_voice_speaks_and_stops_on_its_own_connection(monkeypatch, seconds):
    folder = tempfile.mkdtemp()                     # short enough for a socket, unlike tmp_path
    monkeypatch.setenv("SPEECHD_ADDRESS", f"unix_socket:{folder}/s")
    monkeypatch.setattr(models, "voices_ready", lambda: False)
    monkeypatch.setattr(speaking, "system_voice", lambda: True)
    prefs.save(rate=1.25)
    service = Dispatcher(seconds)

    async def work():
        async with await asyncio.start_unix_server(service, f"{folder}/s"):
            saying = asyncio.create_task(speaking.say("Hallo, das ist\n.\nein Test und es ist nicht neu."))
            await until(lambda: service.spoken)
            if seconds > 1:
                await speaking.stop()
            await asyncio.wait_for(saying, 5)
    try:
        run(work())
    finally:
        shutil.rmtree(folder)
    assert service.spoken == " Hallo, das ist . ein Test und es ist nicht neu."
    assert "SET SELF RATE 25" in service.told and "SET SELF LANGUAGE de" in service.told
    assert ("CANCEL SELF" in service.told) is (seconds > 1) and sign.speaking is None


def test_no_speech_service_is_said_plainly(monkeypatch, tmp_path):
    monkeypatch.setenv("SPEECHD_ADDRESS", f"unix_socket:{tmp_path}/none")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(models, "voices_ready", lambda: False)
    monkeypatch.setattr(speaking, "system_voice", lambda: True)
    with pytest.raises(speaking.SpeakError, match="couldn't read that aloud"):
        run(speaking.say("Hello."))


def test_giving_up_on_speech_ends_it(monkeypatch):
    monkeypatch.setattr(speaking, "_player", lambda: [sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(tool, "_MAX_S", 0.5)

    async def work():
        tool.loop = asyncio.get_running_loop()
        said = await asyncio.to_thread(tool.text_to_speech, "Hello.")
        assert "was stopped" in said
        await until(lambda: not reading())
    run(work())


def test_the_tool_reads_all_of_a_long_text(monkeypatch):
    given = []

    async def say(text, voice=None):
        given.append(text)
    monkeypatch.setattr(speaking, "say", say)

    async def work():
        tool.loop = asyncio.get_running_loop()
        await asyncio.to_thread(tool.text_to_speech, "A sentence of **this** text. " * 120)
    run(work())
    assert given[0].count("A sentence of this text.") == 120 and "on screen" not in given[0]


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


class Slow(Microphone):
    """Takes a moment to open, as a real one does, and knows whether the sign was up by then."""
    shown: list = []

    async def __aenter__(self):
        Slow.shown.append(sign.recording is not None)
        await asyncio.sleep(0.1)
        return await super().__aenter__()


@pytest.mark.parametrize("first", ["ask", "meeting"])
def test_a_question_and_a_meeting_never_record_together(monkeypatch, notes, first):
    monkeypatch.setattr(capture, "Recorder", Slow)
    monkeypatch.setattr(Slow, "shown", [])
    Microphone.frames = [LOUD] * 5000

    async def work():
        if first == "ask":
            asking = asyncio.create_task(all_events())
            await until(lambda: sign.claimed)
            with pytest.raises(meetings.MeetingError, match="question"):
                await meeting.start()
            listening.stop()
            assert (await asking)[-1]["type"] in ("done", "nothing")
        else:
            starting = asyncio.create_task(meeting.start())
            await until(lambda: sign.claimed)
            assert (await all_events())[-1]["detail"] == listening.IN_MEETING
            assert (await speaking.start("Hello.", force=True))["detail"] == speaking.IN_MEETING
            await starting
            assert sign.recording["kind"] == "meeting"
            await meeting.stop()
            await meeting._now.task
        assert sign.recording is None and not sign.claimed and Microphone.open_now == 0
    run(work())
    assert Slow.shown == [True]                 # the sign was up before the microphone opened


def test_a_start_that_fails_takes_the_sign_down(monkeypatch, notes):
    async def refuse(title=""):
        raise voice.VoiceUnavailable("No model.")
    monkeypatch.setattr(meetings, "start", refuse)

    async def work():
        with pytest.raises(voice.VoiceUnavailable):
            await meeting.start()
        assert sign.recording is None and not sign.claimed and Microphone.open_now == 0
    run(work())


def test_a_live_meeting_is_not_taken_for_an_abandoned_one(monkeypatch, notes):
    """The computer slept for longer than a window may take; then the list was opened."""
    Microphone.frames = [LOUD] * 3000

    async def work():
        await meeting.start()
        session = meeting._now
        with monkeypatch.context() as slept:
            slept.setattr(meetings, "_STALE_RECORDING_S", -1)
            assert (await meetings.listing())[0]["status"] == "recording"
        await until(lambda: session.heard)
        await meeting.stop()
        await session.task
        assert (await meetings.listing())[0]["status"] == "done" and not meetings.recorded_here
    run(work())


def test_a_meeting_deleted_while_recording_stops_the_recording(notes):
    async def work():
        await meeting.start()
        session = meeting._now
        await meetings.delete(session.id)
        await asyncio.wait_for(session.task, 10)        # ends by itself once a window can't be kept
        assert session.detail and Microphone.open_now == 0 and sign.recording is None
        Microphone.frames = [LOUD] * 100
        await meeting.start()                           # and the next one can begin
        await meeting.stop()
        await meeting._now.task
    run(work())


def test_a_full_disk_costs_one_window_not_the_meeting(monkeypatch, notes):
    Microphone.frames = [LOUD] * 4500
    monkeypatch.setattr(meeting, "_SAVE_AGAIN_S", 0)
    save, failing = meetings._save, [0]

    def sometimes(made):
        if made["segments"] and failing[0] < meeting._SAVES:
            failing[0] += 1
            raise OSError(28, "No space left on device")
        save(made)
    monkeypatch.setattr(meetings, "_save", sometimes)

    async def work():
        await meeting.start()
        session = meeting._now
        await until(lambda: session.heard)
        during = session.missed_s
        await meeting.stop()
        await session.task
        return during, session, await meetings.get(session.id)
    during, session, kept = run(work())
    assert during > 10 and session.detail == meeting.NOT_SAVED
    assert kept["status"] == "done" and kept["missed_s"] == pytest.approx(during) and kept["heard_s"] > 0


@pytest.mark.parametrize("heard_in_time", [True, False])
def test_quitting_keeps_or_counts_everything_that_was_recorded(monkeypatch, notes, heard_in_time):
    Microphone.frames = [LOUD] * 2000

    async def never(*_args, **_options):
        await asyncio.sleep(60)
    if not heard_in_time:
        monkeypatch.setattr(voice, "transcribe_wav", never)
        monkeypatch.setattr(meeting, "_QUIT_S", 0.05)

    async def work():
        await meeting.start()
        session = meeting._now
        await until(lambda: session.seconds > 30 and (session.heard or not heard_in_time))
        session.task.cancel()
        await asyncio.gather(session.task, return_exceptions=True)
        return session, await meetings.get(session.id)
    session, kept = run(work())
    assert kept["status"] == "stopped" and kept["error"] == meetings._CUT_SHORT
    assert kept["heard_s"] + kept["missed_s"] == pytest.approx(session.seconds, abs=0.1)
    assert (kept["missed_s"] == 0) is heard_in_time and Microphone.open_now == 0 and not sign.claimed


def test_the_next_meeting_can_start_while_notes_are_written(monkeypatch, notes):
    Microphone.frames = [LOUD] * 100
    writing, go = asyncio.Event(), asyncio.Event()

    async def slowly(text, **_):
        writing.set()
        await go.wait()
        return {"title": "Plans", "summary": text, "decisions": [], "action_items": [], "follow_up": ""}
    monkeypatch.setattr(meetings, "write_notes", slowly)

    async def work():
        await meeting.start()
        first = meeting._now
        await until(lambda: first.seconds > 2)
        await meeting.stop()
        await asyncio.wait_for(writing.wait(), 10)
        await meeting.start()
        second = meeting._now
        assert second is not first and meeting.status()["state"] == "recording"
        go.set()
        await first.task
        assert meeting.status()["state"] == "recording" and sign.recording
        await until(lambda: second.seconds > 2)
        await meeting.stop()
        await second.task
        return [m["status"] for m in await meetings.listing()]
    assert run(work()) == ["done", "done"]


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


@pytest.fixture
def cloud(monkeypatch):
    """Cloud-everything mode with a provider that takes audio; the calls it was sent."""
    from service.inference import remote_policy
    from service.tools import imessage_tools
    profile = type("Profile", (), {"base_url": "https://openrouter.ai", "provider": "openai-compatible",
                                   "model_id": "example/hears"})()
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: profile)
    monkeypatch.setattr(remote_policy, "remote_parity", lambda: True)
    monkeypatch.setattr(remote_policy, "remote_input_modalities", lambda _model: ("audio",))
    provider = type("Provider", (), {"managed": False})()
    monkeypatch.setattr(imessage_tools, "_c", lambda: provider)
    sent, ask = [], voice._ask_model

    async def asked(data, client, model, deadline):
        if client is not provider:
            return await ask(data, client, model, deadline)
        sent.append(len(data))
        return "Heard far away."
    monkeypatch.setattr(voice, "_ask_model", asked)
    return sent


def test_where_the_words_go_is_always_said(client, cloud, monkeypatch):
    idle = client.get("/meetings/record").json()
    assert idle["state"] == "idle" and idle["audio_destination"] is None    # heard here,
    assert idle["notes_destination"] == "OpenRouter"                        # but written up there
    monkeypatch.setattr(models, "ears_ready", lambda: False)
    assert client.get("/meetings/record").json()["audio_destination"] == "OpenRouter"
    from service.inference import remote_policy
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: None)
    alone = client.get("/meetings/record").json()
    assert alone["audio_destination"] is None and alone["notes_destination"] is None


@pytest.mark.parametrize("here, told", [(False, None), (True, "OpenRouter"), (False, "the Gemini API")])
def test_a_start_is_refused_when_the_person_was_told_something_else(client, cloud, monkeypatch, here, told):
    monkeypatch.setattr(models, "ears_ready", lambda: here)
    opened = []
    monkeypatch.setattr(capture, "Recorder", lambda *_, **__: opened.append(1))
    refused = client.post("/meetings/record", json={"audio_destination": told})
    assert refused.status_code == 409 and refused.json()["detail"] == meetings.DESTINATION_CHANGED
    assert not opened and not sign.claimed and sign.recording is None and meeting._now is None


def test_a_start_goes_ahead_when_it_is_as_told(cloud, notes, monkeypatch):
    Microphone.frames = [LOUD] * 100

    async def work(told):
        during = await meeting.start(told=told)
        await until(lambda: meeting._now.seconds > 1)
        await meeting.stop()
        await meeting._now.task
        return during
    assert run(work(None))["audio_destination"] is None and not cloud
    monkeypatch.setattr(models, "ears_ready", lambda: False)
    assert run(work("OpenRouter"))["audio_destination"] == "OpenRouter" and cloud


def test_removing_the_speech_model_mid_meeting_sends_nothing_away(cloud, notes, monkeypatch):
    """The next window would otherwise go to the provider, unsaid."""
    Microphone.frames = [LOUD] * 6000

    async def work():
        await meeting.start(told=None)
        session = meeting._now
        await until(lambda: session.heard)
        monkeypatch.setattr(models, "ears_ready", lambda: False)
        await session.task
        return session, await meetings.get(session.id)
    session, kept = run(work())
    assert not cloud and session.detail == meeting.MOVED and Microphone.open_now == 0
    assert sign.recording is None and kept["heard_s"] > 0
    assert kept["missed_s"] == pytest.approx(session.missed_s) and kept["missed_s"] > 0


def test_the_audio_may_come_back_to_this_computer_mid_meeting(cloud, notes, monkeypatch):
    Microphone.frames = [LOUD] * 6000
    monkeypatch.setattr(models, "ears_ready", lambda: False)

    async def work():
        await meeting.start(told="OpenRouter")
        session = meeting._now
        await until(lambda: session.heard)
        before = len(cloud)
        monkeypatch.setattr(models, "ears_ready", lambda: True)
        session.heard = ""
        await until(lambda: session.heard)
        await meeting.stop()
        await session.task
        return session, before
    session, _before = run(work())
    assert session.detail != meeting.MOVED and session.missed_s == 0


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


# Every route of this part that changes something.
CHANGES = ["/meetings/record", "/meetings/record/stop", "/voice/listen", "/voice/listen/stop", "/voice/sample",
           "/voice/settings", "/voice/speak", "/voice/speak/stop", "/voice/warm"]


def test_another_program_or_account_can_use_none_of_it(monkeypatch):
    """Each needs the key only Harbor's window has, with or without the phone gateway's."""
    from service import credential_pipe
    from service.gateway_link import GATEWAY_KEY_HEADER, is_gateway_route
    from service.local_http import APP_KEY_HEADER, AppKeyGuard
    monkeypatch.setattr(credential_pipe, "_app_key", "a1" * 32)
    monkeypatch.setattr(credential_pipe, "_app_launch", True)
    app = FastAPI()
    for router in (api.router, meeting_api.router):
        app.include_router(router)
    app.add_middleware(AppKeyGuard)
    served = {route.path for route in (*api.router.routes, *meeting_api.router.routes) if route.methods != {"GET"}}
    assert served == set(CHANGES)
    with TestClient(app) as outside:
        for path in CHANGES:
            for headers in ({}, {APP_KEY_HEADER: "b2" * 32}, {GATEWAY_KEY_HEADER: "b2" * 32}):
                assert outside.post(path, json={}, headers=headers).status_code == 403
        assert outside.post("/voice/listen/stop", json={}, headers={APP_KEY_HEADER: "a1" * 32}).status_code == 200
    assert not any(is_gateway_route("POST", path) for path in CHANGES)      # nor with its right key


def test_reading_aloud_refuses_exactly_when_its_tool_is_hidden(monkeypatch):
    from service.linux.features import voice as feature
    monkeypatch.setattr(models, "voices_ready", lambda: False)
    hidden = feature.tools()["text_to_speech"]
    assert hidden and run(speaking.start("Hello.", force=True)) == {"speaking": False, "detail": hidden}
    assert run(speaking.sample("system")) == {"speaking": False, "detail": hidden}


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
