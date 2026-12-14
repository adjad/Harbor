"""Ask by voice and read aloud on Linux, with a stand-in microphone, speaker and
speech model: what the person is told, what is shown while recording, and what is stopped."""
from __future__ import annotations

import asyncio
import base64
import json
import math
import subprocess
import os
import shutil
import socket
import struct
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import harbor_reset, hostplatform, voice
from service.assistant.hub import hub
from service.linux.voice import api, audio, capture, engine, hearing, listening, lock, models, prefs, sign, speaking, tool

SIGN_CAN_SHOW = sign.can_show          # the real check, before any test stands in for it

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
    monkeypatch.setattr(harbor_reset, "caller_is_shell", lambda _request: True)      # the card asks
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
    monkeypatch.setattr(sign, "reported", None)
    monkeypatch.setattr(Microphone, "frames", [])
    monkeypatch.setattr(Microphone, "system_frames", [])
    monkeypatch.setattr(Microphone, "fail", None)
    Microphone.open_now = 0
    told: list = []
    monkeypatch.setattr(hub, "publish_sync", lambda event, **_: told.append(event) or event)
    for module, name in ((sign, "recording"), (sign, "speaking"), (listening, "_stop"), (speaking, "_task"),
                         (tool, "loop")):
        monkeypatch.setattr(module, name, None)
    monkeypatch.setattr(sign, "claimed", "")
    monkeypatch.setattr(lock, "_read", lambda: False)
    monkeypatch.setattr(lock, "_locked_at", None)
    monkeypatch.setattr(lock, "_announced_at", None)
    monkeypatch.setattr(lock, "since", None)
    monkeypatch.setattr(lock, "unseen", None)
    monkeypatch.setattr(lock, "EVERY_S", 0.02)
    monkeypatch.setattr(speaking, "_changing", asyncio.Lock())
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


@pytest.fixture
def recorded(monkeypatch):
    """Speech for a file, without a model."""
    async def sound(*_args):
        yield b"\x01\x00" * 2400
    monkeypatch.setattr(speaking, "_sound", sound)


def test_saved_speech_never_replaces_a_file(recorded, tmp_path, monkeypatch):
    run(speaking.save("Hello.", tmp_path / "new.wav"))
    assert (tmp_path / "new.wav").read_bytes()[:4] == b"RIFF"
    (tmp_path / "Report.wav").write_bytes(b"mine")
    (tmp_path / "link.wav").symlink_to(tmp_path / "elsewhere.wav")

    async def tool_call(name):
        tool.loop = asyncio.get_running_loop()
        return await asyncio.to_thread(tool.text_to_speech, "Hello.", "", str(tmp_path / name))
    for name in ("Report", "Report.wav", "Report.aiff", "link"):        # .aiff is what the Mac would write
        assert speaking.ALREADY_THERE in run(tool_call(name))
    assert (tmp_path / "Report.wav").read_bytes() == b"mine" and not (tmp_path / "elsewhere.wav").exists()
    monkeypatch.setattr(Path, "exists", lambda _self, **_: False)       # it appears while Harbor is at work
    with pytest.raises(speaking.SpeakError, match="already"):
        run(speaking.save("Hello.", tmp_path / "Report.wav"))
    assert (tmp_path / "Report.wav").read_bytes() == b"mine"


# --- a locked screen ------------------------------------------------------------------------

@pytest.fixture
def screen(monkeypatch):
    """The screen: set .locked to True, False, or None for a lock screen that says nothing."""
    state = type("Screen", (), {"locked": False})()
    monkeypatch.setattr(lock, "_read", lambda: state.locked)
    return state


class Paced(Microphone):
    """Sound at about a tenth of real time, so there is a middle."""
    async def read(self):
        await asyncio.sleep(0.002)
        return await super().read()


def test_nothing_is_said_or_heard_behind_a_locked_screen(client, screen, computer, monkeypatch):
    opened = []
    monkeypatch.setattr(capture, "Recorder", lambda *_, **__: opened.append(1))
    screen.locked = True
    assert client.post("/voice/speak", json={"text": "Private words.", "force": True}).json() == {
        "speaking": False, "detail": speaking.LOCKED}
    assert client.post("/voice/sample", json={"voice": "system"}).json()["detail"] == speaking.LOCKED
    events = client.post("/voice/listen", json={}).text
    assert events.count("data:") == 1 and listening.LOCKED in json.loads(events[6:])["detail"]
    assert not opened and not sign.claimed and not computer.played.exists()

    async def tool_call():
        tool.loop = asyncio.get_running_loop()
        return await asyncio.to_thread(tool.text_to_speech, "Private words.")
    assert speaking.LOCKED in run(tool_call())


@pytest.mark.parametrize("by", ["harbor", "system"])
def test_locking_the_screen_stops_what_is_being_said(screen, monkeypatch, by):
    quiet = []

    async def for_ever(*_args):
        try:
            await asyncio.sleep(30)
        finally:
            quiet.append(True)
    monkeypatch.setattr(speaking, "_by_" + by, for_ever)
    if by == "system":
        monkeypatch.setattr(models, "voices_ready", lambda: False)
        monkeypatch.setattr(speaking, "system_voice", lambda: True)

    async def work():
        assert (await speaking.start("A long private answer.", force=True))["speaking"]
        await asyncio.sleep(0.1)
        assert sign.speaking and not quiet
        screen.locked = True
        await until(lambda: sign.speaking is None, 2)
        assert quiet == [True]
        screen.locked = False
        assert (await speaking.start("And again.", force=True))["speaking"]
        await speaking.stop()
    run(work())


@pytest.mark.parametrize("here", [True, False])
def test_locking_the_screen_ends_a_question_and_drops_its_sound(screen, cloud, monkeypatch, here):
    monkeypatch.setattr(capture, "Recorder", Paced)
    monkeypatch.setattr(models, "ears_ready", lambda: here)
    Microphone.frames = [LOUD] * 5000

    async def work():
        events = []
        async for event in listening.listen():
            events.append(event)
            screen.locked = screen.locked or event["type"] == "level"
        return events
    began = time.monotonic()
    events = run(work())
    assert time.monotonic() - began < 2             # at once, not when the question would have ended
    assert events[-1] == {"type": "error", "detail": listening.LOCKED, "fix": ""}
    assert not cloud and Microphone.open_now == 0 and sign.recording is None and not sign.claimed


def test_a_question_finished_as_the_screen_locks_is_dropped(screen, cloud, monkeypatch):
    """The last look is taken after the microphone closes, before the sound goes anywhere."""
    monkeypatch.setattr(models, "ears_ready", lambda: False)
    monkeypatch.setattr(lock, "EVERY_S", 60)
    Microphone.frames = [QUIET] * 20 + [LOUD] * 60 + [QUIET] * 200
    over = sign.record_over
    monkeypatch.setattr(sign, "record_over", lambda: (setattr(screen, "locked", True), over()))
    assert run(all_events())[-1]["detail"] == listening.LOCKED and not cloud


PLAYER = """
import sys, time
while piece := sys.stdin.buffer.read(960):      # 20 ms, at the speed it would be heard
    time.sleep(0.02)
    with open(sys.argv[1], "a") as out: out.write(f"{time.time()}\\n")
"""


@pytest.mark.parametrize("by", ["lock", "stop", "microphone"])
def test_the_sound_ends_at_once_while_the_model_is_in_a_long_sentence(screen, tmp_path, monkeypatch, by):
    """The model can't be interrupted in a sentence. What was already made must not play on meanwhile."""
    slow = STANDIN.replace("return bytes(4800)", "time.sleep(0 if sentence.startswith('One') else 3); return bytes(96000)"
                           ).replace("import sys, json;", "import sys, json, time;")
    monkeypatch.setattr(engine, "mouth", engine.Engine("speaking", command=[sys.executable, "-I", "-c", slow]))
    heard = tmp_path / "heard"
    monkeypatch.setattr(speaking, "_player", lambda: [sys.executable, "-c", PLAYER, str(heard)])
    asking = []

    async def work():
        assert (await speaking.start("One is said. Two takes the model a long time.", force=True))["speaking"]
        await until(lambda: heard.exists() and heard.read_text().count("\n") > 10)
        ended = time.time()
        if by == "lock":
            screen.locked = True
            await until(lambda: sign.speaking is None)
            assert engine.mouth.busy                # the model really was in the middle of it
        elif by == "stop":
            await speaking.stop()
            assert engine.mouth.busy
        else:
            Microphone.frames = [LOUD] * 60
            async for event in listening.listen():
                asking.append((event, time.time()))
                assert event.get("state") != "listening" or engine.mouth.busy
            listening_at = next(at for event, at in asking if event.get("state") == "listening")
            assert listening_at - ended < 1, "the microphone waited for the model"
        await until(lambda: not engine.mouth.busy)     # and the model is done before the next test
        return ended
    ended = run(work())
    last = float(heard.read_text().splitlines()[-1])
    assert last - ended < 0.5, f"the sound went on for {last - ended:.1f} s"


def test_an_announced_lock_is_acted_on_at_once(screen, monkeypatch):
    """Before the next look, and before the other sources have caught up."""
    from service.linux import signals
    monkeypatch.setattr(lock, "EVERY_S", 60)
    monkeypatch.setattr(lock, "_SETTLE_S", 0.3)
    before = list(signals._lock_callbacks)

    async def for_ever(*_args):
        await asyncio.sleep(30)
    monkeypatch.setattr(speaking, "_by_harbor", for_ever)

    async def work():
        assert (await speaking.start("A long private answer.", force=True))["speaking"]
        await asyncio.sleep(0.1)
        assert sign.speaking
        signals._on_session("", "", "Lock", ())
        await until(lambda: sign.speaking is None, 1)
        assert (await speaking.start("At once again.", force=True))["detail"] == speaking.LOCKED
        assert signals._lock_callbacks == before
        await asyncio.sleep(0.3)
        assert (await speaking.start("Nothing locked after all.", force=True))["speaking"]
        signals._on_session("", "", "Lock", ())
        await until(lambda: sign.speaking is None, 1)
        screen.locked = True
        assert await lock.locked()
        screen.locked = False                       # read as locked since, so this is the unlocking
        assert not await lock.locked()
        assert (await speaking.start("Unlocked.", force=True))["speaking"]
        await speaking.stop()
        assert signals._lock_callbacks == before
    run(work())



def test_settings_and_doctor_say_plainly_when_the_lock_screen_cant_be_seen(client, screen):
    """Harbor still speaks and listens then, since the person sees the sign; so it says so."""
    from service.linux.features import voice as feature
    rows = lambda: {name: (state, text) for name, state, text in feature.doctor()}      # noqa: E731
    assert client.get("/voice/voices").json()["lock"] == "" and rows()["lock screen"][0] == "ok"
    screen.locked = None
    assert client.get("/voice/voices").json()["lock"] == lock.UNSEEN
    assert rows()["lock screen"] == ("limited", lock.UNSEEN)
    screen.locked = True
    assert client.get("/voice/voices").json()["lock"] == "" and rows()["lock screen"][0] == "ok"

def test_a_lock_screen_that_says_nothing_counts_as_unlocked(screen, monkeypatch):
    async def work():
        screen.locked = None
        assert not await lock.locked()
        screen.locked = True
        assert await lock.locked()
        screen.locked = None                        # a busy bus right after "locked" is no unlock
        assert await lock.locked()
        monkeypatch.setattr(lock, "_REMEMBER_S", 0.0)
        assert not await lock.locked()
    run(work())


def test_no_answer_counts_as_locked(monkeypatch):
    async def work():
        monkeypatch.setattr(lock, "_read", lambda: 1 / 0)
        assert await lock.locked()
        monkeypatch.setattr(lock, "_ANSWER_S", 0.05)
        monkeypatch.setattr(lock, "_read", lambda: time.sleep(0.3))
        assert await lock.locked()
        monkeypatch.setattr(lock, "_read", lambda: False)
        assert not await lock.locked()
    run(work())


@pytest.mark.parametrize("what", ["speech", "question"])
def test_the_lock_is_asked_about_last(screen, computer, monkeypatch, what):
    """It locks after the first look, while the speech before is being ended."""
    opened, silence, stop = [], speaking._silence, speaking.stop
    monkeypatch.setattr(Microphone, "__aenter__", lambda _self: opened.append(1))

    async def locks_meanwhile(real):
        await real()
        screen.locked = True
    monkeypatch.setattr(speaking, "_silence", lambda: locks_meanwhile(silence))
    monkeypatch.setattr(speaking, "stop", lambda: locks_meanwhile(stop))

    async def work():
        if what == "speech":
            with pytest.raises(speaking.SpeakError, match="locked"):
                await speaking.say("Private words.")
        else:
            assert (await all_events())[-1]["detail"] == listening.LOCKED
    run(work())
    assert not opened and not computer.played.exists() and not sign.claimed
    assert not [event for event in computer.told if event.get("recording") or event.get("speaking")]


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


def test_a_window_that_disconnects_leaves_hearing_free(client, monkeypatch):
    """Over a real connection: the web server then cancels the request again and again."""
    import uvicorn
    if refused := _port_refused():
        pytest.skip(refused)
    monkeypatch.setattr(capture, "Recorder", Paced)
    Microphone.frames = [LOUD] * 9000

    async def work():
        server = uvicorn.Server(uvicorn.Config(client.app, log_level="critical", lifespan="off", ws="none"))
        with socket.socket() as place:
            place.bind(("127.0.0.1", 0))
            serving = asyncio.create_task(server.serve(sockets=[place]))
            try:
                await until(lambda: server.started)
                read, write = await asyncio.open_connection(*place.getsockname())
                write.write(b"POST /voice/listen HTTP/1.1\r\nHost: harbor\r\nContent-Type: application/json\r\n"
                            b"Content-Length: 2\r\n\r\n{}")
                await read.readuntil(b'"level"')
                assert Microphone.open_now == 1 and engine.ears.busy
                write.transport.abort()
                await until(lambda: not sign.claimed, 2)
                assert Microphone.open_now == 0 and sign.recording is None
                await until(lambda: not engine.ears.busy, 2)
                Microphone.frames = [LOUD] * 60
                assert (await all_events())[-1]["type"] == "done"
            finally:
                server.should_exit = True
                await serving
    run(work())


def _port_refused() -> str:
    try:
        with socket.socket() as place:
            place.bind(("127.0.0.1", 0))
    except PermissionError:
        return "this sandbox allows no local ports"
    return ""


@pytest.mark.parametrize("error, said", [
    (httpx.ConnectError("no route"), listening.NO_CLOUD), (httpx.ReadTimeout("late"), listening.NO_CLOUD),
    (voice.VoiceUnavailable("That model can't hear."), "That model can't hear."),
    (ValueError("clip is too long"), listening.FAILED), (KeyError("x"), listening.FAILED)])
def test_whatever_goes_wrong_far_away_is_said(cloud, monkeypatch, error, said):
    async def fail(*_args):
        raise error
    monkeypatch.setattr(models, "ears_ready", lambda: False)
    monkeypatch.setattr(voice, "_ask_model", fail)
    Microphone.frames = [QUIET] * 20 + [LOUD] * 60
    assert run(all_events())[-1] == {"type": "error", "detail": said, "fix": ""}
    assert Microphone.open_now == 0 and not sign.claimed


def test_a_press_too_short_to_hold_a_word_is_not_sent(cloud, monkeypatch):
    monkeypatch.setattr(models, "ears_ready", lambda: False)

    async def work():
        events = []
        async for event in listening.listen():
            events.append(event)
            if event.get("state") == "listening":
                listening.stop()
        return events
    assert run(work())[-1] == {"type": "nothing", "detail": listening.NO_WORDS} and not cloud


def test_only_one_thing_can_claim_the_microphone():
    assert sign.claim("ask") and not sign.claim("meeting") and not sign.claim("ask") and sign.claimed == "ask"
    sign.release()
    assert sign.claim("meeting") and sign.claimed == "meeting"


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
    assert voice._resolve() == (hearing.EARS, models.ears_name())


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


def _socket_refused() -> bool:
    """Simulation QA's sandbox allows no sockets. The hosted Linux jobs do, and run these tests."""
    folder = tempfile.mkdtemp()
    try:
        with socket.socket(socket.AF_UNIX) as probe:
            probe.bind(f"{folder}/s")
    except OSError:
        return True
    finally:
        shutil.rmtree(folder)
    return False


@pytest.mark.parametrize("seconds", [0.05, 60])
def test_the_system_voice_speaks_and_stops_on_its_own_connection(monkeypatch, seconds):
    if _socket_refused():
        pytest.skip("needs Unix sockets (refused by this sandbox)")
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


def test_the_tool_says_when_the_speech_was_stopped(monkeypatch):
    async def for_ever(*_args):
        await asyncio.sleep(30)
    monkeypatch.setattr(speaking, "_by_harbor", for_ever)

    async def work():
        tool.loop = asyncio.get_running_loop()
        saying = asyncio.create_task(asyncio.to_thread(tool.text_to_speech, "A long text."))
        await until(lambda: sign.speaking)
        await speaking.stop()
        return await saying
    assert "stopped before its end" in run(work())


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



def test_the_tool_saves_where_the_safety_card_said(computer, tmp_path, monkeypatch):
    """The card that asks names policy.speech_output_path's file, so the tool writes exactly there."""
    from service.safety import policy
    folder, other = tmp_path / "Recordings", tmp_path / "Other"
    folder.mkdir()
    other.mkdir()
    monkeypatch.chdir(tmp_path)
    asked = [str(folder) + "/", str(other), "Recordings/reply.mp3"]

    async def work():
        tool.loop = asyncio.get_running_loop()
        return [await asyncio.to_thread(tool.text_to_speech, "Hello.", "", where) for where in asked]
    said = run(work())
    assert said == ["Saved speech to Speech.wav."] * 2 + ["Saved speech to reply.wav."]
    assert sorted(path.name for path in folder.iterdir()) == ["Speech.wav", "reply.wav"]
    assert [path.name for path in other.iterdir()] == ["Speech.wav"]
    assert [policy.speech_output_path(where) for where in asked[1:]] == [other / "Speech.wav", folder / "reply.wav"]

# --- the sign ---------------------------------------------------------------------------------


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
    app.include_router(api.router)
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


def test_the_state_and_the_choices(client):
    state = client.get("/voice/state").json()
    assert state["mic"] == {"ok": True, "name": "Webcam", "detail": "", "fix": ""}
    assert state["recording"] is None and state["speech"]["state"] == "ready"
    assert state["unsealed"] == {"hearing": "", "speaking": ""}
    changed = client.post("/voice/settings", json={"voice": "kokoro-emma", "rate": 1.25}).json()
    assert (changed["using"], changed["rate"], changed["replies"]) == ("kokoro-emma", 1.25, "afterVoice")
    assert client.get("/voice/voices").json() == changed | {"lock": ""}
    assert client.post("/voice/settings", json={"voice": "nobody"}).status_code == 400
    assert client.post("/voice/settings", json={"rate": 9}).status_code == 422


def test_listening_over_http(client):
    Microphone.frames = [QUIET] * 20 + [LOUD] * 60
    body = client.post("/voice/listen", json={}).text
    events = [json.loads(line[6:]) for line in body.split("\n\n") if line]
    assert events[-1]["type"] == "done"


@pytest.mark.parametrize("path", ["/voice/listen", "/voice/listen/stop", "/voice/warm", "/voice/speak",
                                  "/voice/speak/stop", "/voice/settings", "/voice/sample", "/voice/sign"])
def test_a_web_page_can_use_none_of_it(client, path):
    assert client.post(path, json={}, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert client.post(path, content="{}", headers={"Content-Type": "text/plain"}).status_code == 415



CARD_ONLY = {"/voice/listen": {}, "/voice/speak": {"text": "Private words.", "force": True},
             "/voice/settings": {"voice": "kokoro-emma"}, "/voice/sample": {"voice": "system"},
             "/voice/sign": {"tray": False, "card": False}}


@pytest.mark.parametrize("check", ["unproven", "fails"])
def test_only_the_card_may_open_the_microphone_make_sound_or_change_a_choice(client, computer, monkeypatch, check):
    """The app key is not enough: the kernel must show the card itself asked. A check that
    can't tell is a refusal."""
    def proof(_request):
        if check == "fails":
            raise OSError("the socket table could not be read")
        return False
    monkeypatch.setattr(harbor_reset, "caller_is_shell", proof)
    opened = []
    monkeypatch.setattr(capture, "Recorder", lambda *_, **__: opened.append(1))
    before = prefs.load()
    for path, body in CARD_ONLY.items():
        refused = client.post(path, json=body)
        assert refused.status_code == 403 and refused.json()["detail"] == api.NOT_THE_CARD, path
    assert not opened and not computer.played.exists() and not sign.claimed and prefs.load() == before
    assert sign.reported is None
    assert client.post("/voice/speak/stop", json={}).status_code == 200        # making it quiet needs no proof
    assert client.get("/voice/state").status_code == 200

# Every route of this part that changes something.
CHANGES = ["/voice/listen", "/voice/listen/stop", "/voice/sample",
           "/voice/settings", "/voice/sign", "/voice/speak", "/voice/speak/stop", "/voice/warm"]


def test_another_program_or_account_can_use_none_of_it(monkeypatch):
    """Each needs the key only Harbor's window has, with or without the phone gateway's."""
    from service import credential_pipe
    from service.gateway_link import GATEWAY_KEY_HEADER, is_gateway_route
    from service.local_http import APP_KEY_HEADER, AppKeyGuard
    monkeypatch.setattr(credential_pipe, "_app_key", "a1" * 32)
    monkeypatch.setattr(credential_pipe, "_app_launch", True)
    app = FastAPI()
    app.include_router(api.router)
    app.add_middleware(AppKeyGuard)
    served = {route.path for route in api.router.routes if route.methods != {"GET"}}
    assert served == set(CHANGES)
    with TestClient(app) as outside:
        for path in CHANGES:
            for headers in ({}, {APP_KEY_HEADER: "b2" * 32}, {GATEWAY_KEY_HEADER: "b2" * 32}):
                assert outside.post(path, json={}, headers=headers).status_code == 403
        assert outside.post("/voice/listen/stop", json={}, headers={APP_KEY_HEADER: "a1" * 32}).status_code == 200
    assert not any(is_gateway_route("POST", path) for path in CHANGES)      # nor with its right key


def test_saying_what_works_opens_none_of_the_persons_data(tmp_path):
    """harbor doctor changes nothing, and it asks this file."""
    code = """if True:
        import sqlite3
        from service import hostplatform
        hostplatform.IS_LINUX = True
        sqlite3.connect = lambda *_a, **_k: 1 / 0
        from service.linux.features import voice
        voice.doctor(), voice.tools()
    """
    home = tmp_path / "data"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          cwd=Path(__file__).parents[1], env={**os.environ, "HARBOR_HOME": str(home)})
    assert done.returncode == 0, done.stderr[-500:]
    assert not home.exists()


def test_reading_aloud_refuses_exactly_when_its_tool_is_hidden(monkeypatch):
    from service.linux.features import voice as feature
    monkeypatch.setattr(models, "voices_ready", lambda: False)
    hidden = feature.tools()["text_to_speech"]
    assert hidden and run(speaking.start("Hello.", force=True)) == {"speaking": False, "detail": hidden}
    assert run(speaking.sample("system")) == {"speaking": False, "detail": hidden}


def test_the_list_of_what_is_wrong_is_never_about_a_mac(monkeypatch):
    from service.linux.features import voice as voice_feature
    monkeypatch.setattr(capture, "known_problem", lambda: capture.CaptureError(capture.NO_MICROPHONE))
    for ready in (True, False):
        monkeypatch.setattr(models, "ears_ready", lambda: ready)
        monkeypatch.setattr(models, "voices_ready", lambda: ready)
        rows = voice_feature.doctor()
        assert all(state in ("ok", "limited", "missing") and text.endswith(".") for _, state, text in rows)
        assert not any(word in text for _, _, text in rows for word in ("Mac", "notch", "System Settings"))
    assert voice_feature.tools() == {"text_to_speech": speaking.NO_VOICE}


# --- where the card says the sign can be drawn ----------------------------------------------

def _connected(monkeypatch, connected=True):
    """The real check, with a window (or none) listening on /assistant/events."""
    monkeypatch.setattr(sign, "can_show", SIGN_CAN_SHOW)
    real = sign._hub()

    class Hub:                      # a window listening, or none; everything else is the real hub's
        has_subscribers = connected

        def __getattr__(self, name):
            return getattr(real, name)
    monkeypatch.setattr(sign, "_hub", Hub)


def test_the_sign_counts_only_where_the_card_says_it_can_be_drawn(monkeypatch):
    _connected(monkeypatch)
    assert sign.can_show()                                  # nothing said yet: as before
    for tray, card, shown in ((False, False, False), (True, False, True), (False, True, True), (True, True, True)):
        sign.report(tray, card)
        assert sign.can_show() is shown, (tray, card)
    _connected(monkeypatch, connected=False)
    assert not sign.can_show()                              # and never without a window listening


def test_the_card_says_where_the_sign_is_and_then_nothing_records_unseen(client, monkeypatch):
    _connected(monkeypatch)
    assert client.post("/voice/sign", json={"tray": False, "card": False}).json() == {}
    assert sign.reported == {"tray": False, "card": False}
    opened = []
    monkeypatch.setattr(capture, "Recorder", lambda *_, **__: opened.append(1))
    events = [json.loads(line[6:]) for line in client.post("/voice/listen", json={}).text.split("\n\n") if line]
    assert events == [{"type": "error", "detail": sign.NOT_SHOWN, "fix": ""}] and not opened
    assert client.post("/voice/sign", json={"tray": True, "card": False}).json() == {} and sign.can_show()


@pytest.mark.parametrize("body", [{}, {"tray": True}, {"tray": True, "card": False, "more": 1},
                                  {"tray": "yes", "card": False}, {"tray": 1, "card": 0}])
def test_the_card_must_say_both_plainly(client, body):
    assert client.post("/voice/sign", json=body).status_code == 422 and sign.reported is None


def test_what_the_card_said_is_forgotten_when_a_window_comes_or_the_last_goes(monkeypatch):
    """Card A had a tray and said so, then quit. Card B, with no tray, connects: until B says,
    A's word counts for nothing."""
    from service.assistant.hub import Hub
    fresh = Hub(store=object())
    monkeypatch.setattr(sign, "can_show", SIGN_CAN_SHOW)
    monkeypatch.setattr(sign, "_hub", lambda: fresh)
    a = fresh.subscribe()
    sign.report(True, False)
    assert sign.reported == {"tray": True, "card": False} and sign.can_show()
    fresh.unsubscribe(a)
    b = fresh.subscribe()
    assert sign._report() is None and sign.reported is None             # A's claim is gone
    sign.report(False, False)
    assert not sign.can_show() and sign.said_unseen()                   # B's own word
    other = fresh.subscribe()                                           # another window comes
    assert sign._report() is None and not sign.said_unseen()
    sign.report(False, True)
    fresh.unsubscribe(b)
    fresh.unsubscribe(other)                                            # the last one goes
    assert sign._report() is None and not sign.can_show()


def test_a_question_stops_when_the_card_says_its_sign_cant_be_drawn(computer):
    """At once, and what was heard is thrown away, as when the screen locks."""
    Microphone.frames = [LOUD] * 3000

    async def work():
        asking = asyncio.create_task(all_events())
        await until(lambda: sign.recording)
        sign.report(False, False)
        return await asking
    events = run(work())
    assert events[-1] == {"type": "error", "detail": sign.NOT_SHOWN, "fix": ""}
    assert not any(e["type"] == "done" for e in events)
    assert Microphone.open_now == 0 and sign.recording is None and not sign.claimed
