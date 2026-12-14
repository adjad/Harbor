"""Meetings on Linux, with a stand-in microphone, speaker and speech model: what is recorded,
what the person is told, where the words go, and what happens when the screen locks."""
from __future__ import annotations

import asyncio
import math
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import harbor_reset, hostplatform, meetings, meetings_api, voice
from service.assistant.hub import hub
from service.linux.voice import (api, audio, capture, engine, hearing, listening, lock, meeting, meeting_api, models, sign,
                                 speaking, tool)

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
                         (meeting, "_now"), (tool, "loop")):
        monkeypatch.setattr(module, name, None)
    monkeypatch.setattr(sign, "claimed", "")
    monkeypatch.setattr(lock, "_read", lambda: False)
    monkeypatch.setattr(lock, "_locked_at", None)
    monkeypatch.setattr(lock, "_announced_at", None)
    monkeypatch.setattr(lock, "since", None)
    monkeypatch.setattr(lock, "unseen", None)
    monkeypatch.setattr(lock, "EVERY_S", 0.02)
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

PLAYER = """
import sys, time
while piece := sys.stdin.buffer.read(960):      # 20 ms, at the speed it would be heard
    time.sleep(0.02)
    with open(sys.argv[1], "a") as out: out.write(f"{time.time()}\\n")
"""


@pytest.fixture
def desktop(monkeypatch):
    """Stands for service/linux/notify.py; what it was asked to show and to take away."""
    asked = []

    class Notify:
        @staticmethod
        async def send(title, body, *, key):
            asked.append((title, body, key))
            return True

        @staticmethod
        async def close(key):
            await asyncio.sleep(0.1)                # as the event goes out
            asked.append(key)
    import service.linux
    monkeypatch.setitem(sys.modules, "service.linux.notify", Notify)
    monkeypatch.setattr(service.linux, "notify", Notify, raising=False)
    return asked


def test_a_meeting_goes_on_when_the_screen_locks_and_says_so(screen, notes, computer, desktop, monkeypatch):
    monkeypatch.setattr(capture, "Recorder", Paced)
    monkeypatch.setattr(meeting, "_JUST_BEGUN_S", 0.0)
    Microphone.frames = [LOUD] * 9000

    async def work():
        await meeting.start(title="Secret plans")
        session = meeting._now
        signs = lambda: sum(bool(event.get("recording")) for event in computer.told)
        await asyncio.sleep(0.1)
        assert signs() == 1 and not desktop
        for times in (1, 2):
            screen.locked = True
            await until(lambda: len(desktop) == times)
            before = session.seconds
            await until(lambda: session.seconds > before + 2)
            assert meeting.status()["state"] == "recording" and sign.recording and signs() == times
            screen.locked = False
            await until(lambda: signs() == times + 1)
        await meeting.stop()
        await session.task
        await until(lambda: len(desktop) == 3)
        return await meetings.get(session.id)
    assert run(work())["heard_s"] > 2
    assert desktop == [(*meeting.STILL, "meeting-recording")] * 2 + ["meeting-recording"]
    assert "Secret" not in str(desktop) and "hello" not in str(desktop)


@pytest.mark.parametrize("why", ["just begun", "never shown", "lock not minded"])
def test_a_meeting_the_person_may_not_know_of_ends_when_the_screen_locks(screen, notes, desktop, monkeypatch, why):
    monkeypatch.setattr(capture, "Recorder", Paced)
    Microphone.frames = [LOUD] * 9000
    if why != "just begun":
        monkeypatch.setattr(meeting, "_JUST_BEGUN_S", 0.0)
    if why == "lock not minded":
        monkeypatch.setattr(lock, "until_locked", lambda: 1 / 0)

    async def work():
        await meeting.start()
        session = meeting._now
        if why == "never shown":                    # the window went away as the recording began
            monkeypatch.setattr(sign, "can_show", lambda: False)
            sign.shown = False
        await asyncio.sleep(0.1)
        screen.locked = True
        await asyncio.wait_for(session.task, 5)
        return meeting.status()
    after = run(work())
    assert after["detail"] == (meeting.PROBLEM if why == "lock not minded" else meeting.LOCKED_AT_ONCE)
    assert Microphone.open_now == 0 and sign.recording is None and not desktop


@pytest.mark.parametrize("how", ["not taken", "fails", "no notifier"])
def test_a_meeting_stops_when_the_person_cannot_be_told(screen, notes, desktop, monkeypatch, how):
    monkeypatch.setattr(capture, "Recorder", Paced)
    monkeypatch.setattr(meeting, "_JUST_BEGUN_S", 0.0)
    notify = sys.modules["service.linux.notify"]

    async def not_taken(*_args, **_options):
        return False
    if how == "not taken":
        monkeypatch.setattr(notify, "send", not_taken)
    elif how == "fails":
        monkeypatch.setattr(notify, "send", lambda *_, **__: 1 / 0)
    else:
        import service.linux
        monkeypatch.setitem(sys.modules, "service.linux.notify", None)
        monkeypatch.delattr(service.linux, "notify")
    Microphone.frames = [LOUD] * 9000

    async def work():
        await meeting.start()
        session = meeting._now
        screen.locked = True
        await asyncio.wait_for(session.task, 5)
        return meeting.status()["detail"]
    assert run(work()) == meeting.UNTOLD and Microphone.open_now == 0 and sign.recording is None


def test_just_begun_counts_from_when_the_lock_was_first_read(screen, notes, desktop, monkeypatch):
    """A slow reading that sees the lock counts from its start, not from when Harbor got the answer."""
    monkeypatch.setattr(capture, "Recorder", Paced)
    monkeypatch.setattr(meeting, "_JUST_BEGUN_S", 0.5)
    Microphone.frames = [LOUD] * 9000
    slow = []

    def reading():
        if screen.locked:
            slow.append(1)
            time.sleep(0.6)
        return screen.locked
    monkeypatch.setattr(lock, "_read", reading)

    async def work():
        await meeting.start()
        session = meeting._now
        await asyncio.sleep(0.2)
        screen.locked = True
        await asyncio.wait_for(session.task, 5)
        return meeting.status()["detail"]
    assert run(work()) == meeting.LOCKED_AT_ONCE and slow


def test_quitting_while_locked_takes_the_notification_away(screen, notes, desktop, monkeypatch):
    monkeypatch.setattr(capture, "Recorder", Paced)
    monkeypatch.setattr(meeting, "_JUST_BEGUN_S", 0.0)
    Microphone.frames = [LOUD] * 9000

    async def work():
        await meeting.start()
        session = meeting._now
        screen.locked = True
        await until(lambda: desktop)
        session.task.cancel()                       # what Harbor's shutdown does
        await asyncio.gather(session.task, return_exceptions=True)
        return list(desktop)                        # as it was the moment shutdown went on
    assert run(work()) == [(*meeting.STILL, "meeting-recording"), "meeting-recording"]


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



# --- the lock, the routes and the doctor, for meetings ------------------------------------


def test_no_meeting_starts_behind_a_locked_screen(client, screen, monkeypatch):
    opened = []
    monkeypatch.setattr(capture, "Recorder", lambda *_, **__: opened.append(1))
    screen.locked = True
    assert client.post("/meetings/record", json={}).json()["detail"] == meeting.LOCKED
    assert not opened and not sign.claimed


def test_the_lock_is_asked_about_last_for_a_meeting(screen, computer, notes, monkeypatch):
    """It locks after the first look, while the speech before is being ended."""
    opened, silence, stop = [], speaking._silence, speaking.stop
    monkeypatch.setattr(Microphone, "__aenter__", lambda _self: opened.append(1))

    async def locks_meanwhile(real):
        await real()
        screen.locked = True
    monkeypatch.setattr(speaking, "_silence", lambda: locks_meanwhile(silence))
    monkeypatch.setattr(speaking, "stop", lambda: locks_meanwhile(stop))

    async def work():
        with pytest.raises(meetings.MeetingError, match="locked"):
            await meeting.start()
    run(work())
    assert not opened and not computer.played.exists() and not sign.claimed
    assert not [event for event in computer.told if event.get("recording") or event.get("speaking")]


def test_with_the_speech_model_no_meeting_audio_leaves_this_computer():
    assert voice._resolve() == (hearing.EARS, models.ears_name()) and meetings_api.audio_destination() is None


def test_the_recording_state(client):
    assert client.get("/meetings/record").json()["state"] == "idle"


@pytest.mark.parametrize("path", ["/meetings/record", "/meetings/record/stop"])
def test_a_web_page_can_start_no_meeting(client, path):
    assert client.post(path, json={}, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert client.post(path, content="{}", headers={"Content-Type": "text/plain"}).status_code == 415


# Every route of meeting_api.py that changes something.
CHANGES = ["/meetings/record", "/meetings/record/stop"]


def test_another_program_or_account_can_start_no_meeting(monkeypatch):
    """Each needs the key only Harbor's window has, with or without the phone gateway's."""
    from service import credential_pipe
    from service.gateway_link import GATEWAY_KEY_HEADER, is_gateway_route
    from service.local_http import APP_KEY_HEADER, AppKeyGuard
    monkeypatch.setattr(credential_pipe, "_app_key", "a1" * 32)
    monkeypatch.setattr(credential_pipe, "_app_launch", True)
    app = FastAPI()
    app.include_router(meeting_api.router)
    app.add_middleware(AppKeyGuard)
    assert {route.path for route in meeting_api.router.routes if route.methods != {"GET"}} == set(CHANGES)
    with TestClient(app) as outside:
        for path in CHANGES:
            for headers in ({}, {APP_KEY_HEADER: "b2" * 32}, {GATEWAY_KEY_HEADER: "b2" * 32}):
                assert outside.post(path, json={}, headers=headers).status_code == 403
    assert not any(is_gateway_route("POST", path) for path in CHANGES)      # nor with its right key


def test_saying_whether_meetings_work_opens_none_of_the_persons_data(tmp_path):
    code = """if True:
        import sqlite3
        from service import hostplatform
        hostplatform.IS_LINUX = True
        sqlite3.connect = lambda *_a, **_k: 1 / 0
        from service.linux.features import meeting
        meeting.doctor(), meeting.tools()
    """
    home = tmp_path / "data"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          cwd=Path(__file__).parents[1], env={**os.environ, "HARBOR_HOME": str(home)})
    assert done.returncode == 0, done.stderr[-500:]
    assert not home.exists()


def test_what_is_wrong_with_meetings_is_never_about_a_mac(monkeypatch):
    from service.linux.features import meeting as meeting_feature
    monkeypatch.setattr(capture, "known_problem", lambda: capture.CaptureError(capture.NO_MICROPHONE))
    for ready in (True, False):
        monkeypatch.setattr(models, "ears_ready", lambda: ready)
        rows = meeting_feature.doctor()
        assert all(state in ("ok", "limited", "missing") and text.endswith(".") for _, state, text in rows)
        assert not any(word in text for _, _, text in rows for word in ("Mac", "notch", "System Settings"))


@pytest.mark.parametrize("check", ["unproven", "fails"])
def test_only_the_card_may_start_a_meeting(client, monkeypatch, check):
    """The app key is not enough: the kernel must show the card itself asked. A check that
    can't tell is a refusal. Stopping needs no proof."""
    def proof(_request):
        if check == "fails":
            raise OSError("the socket table could not be read")
        return False
    monkeypatch.setattr(harbor_reset, "caller_is_shell", proof)
    opened = []
    monkeypatch.setattr(capture, "Recorder", lambda *_, **__: opened.append(1))
    refused = client.post("/meetings/record", json={})
    assert refused.status_code == 403 and refused.json()["detail"] == api.NOT_THE_CARD
    assert not opened and not sign.claimed and sign.recording is None
    assert client.post("/meetings/record/stop", json={}).status_code == 200


# --- where the notes are written, as the person was told ------------------------------------


@pytest.fixture
def switch(monkeypatch):
    """Cloud-everything that can be turned on mid-meeting; what the notes writer was asked."""
    from service.inference import remote_policy
    profile = type("Profile", (), {"base_url": "https://openrouter.ai", "provider": "openai-compatible",
                                   "model_id": "example/writes"})()
    now = {"cloud": False}
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: profile if now["cloud"] else None)
    monkeypatch.setattr(remote_policy, "remote_parity", lambda: True)
    monkeypatch.setattr(remote_policy, "remote_input_modalities", lambda _model: ("audio",))
    from service.tools import imessage_tools
    provider = type("Provider", (), {"managed": False})()
    monkeypatch.setattr(imessage_tools, "_c", lambda: provider)
    heard_away, ask = [], voice._ask_model

    async def asked_to_hear(data, client, model, deadline):
        if client is not provider:
            return await ask(data, client, model, deadline)
        heard_away.append(len(data))
        return "Heard far away."
    monkeypatch.setattr(voice, "_ask_model", asked_to_hear)
    asked: list[str] = []

    async def write(text, **_):
        asked.append(text)
        return {"title": "Plans", "summary": text, "decisions": [], "action_items": [], "follow_up": ""}
    monkeypatch.setattr(meetings, "write_notes", write)
    monkeypatch.setattr(voice, "writer", lambda: (None, "chat"))
    monkeypatch.setattr(meetings, "_cloud_notes", lambda client: False)
    return type("Switch", (), {"now": now, "asked": asked, "heard_away": heard_away})


async def _turned_on_midway(switch, monkeypatch, *, ears: bool):
    """Record a little here, then turn cloud-everything on (and the speech model off when
    not `ears`), and let the meeting end."""
    await meeting.start(told=None)
    session = meeting._now
    await until(lambda: session.heard)
    switch.now["cloud"] = True
    if not ears:
        monkeypatch.setattr(models, "ears_ready", lambda: False)
    await meeting.stop()
    await session.task
    return session, await meetings.get(session.id)


@pytest.mark.parametrize("ears", [True, False], ids=["notes-only", "cloud-everything"])
def test_notes_are_not_sent_where_the_person_was_not_told(switch, monkeypatch, ears):
    """Begun with everything here, the notes are not written by a provider turned on later:
    the transcript stays on this computer and the meeting says why."""
    Microphone.frames = [LOUD] * 400
    session, kept = run(_turned_on_midway(switch, monkeypatch, ears=ears))
    assert not switch.asked and not switch.heard_away and kept["status"] == "stopped" and kept["error"] == meetings.NOTES_MOVED
    assert kept["notes"] is None and kept["heard_s"] > 0 and "hello there" in meetings.transcript(
        meetings._load(session.id))
    assert session.detail in (meetings.NOTES_MOVED, meeting.MOVED) and Microphone.open_now == 0


def test_notes_go_where_they_went_at_the_start_or_back_here(switch, monkeypatch):
    Microphone.frames = [LOUD] * 400

    async def work(cloud_at_start: bool, cloud_at_end: bool):
        switch.now["cloud"] = cloud_at_start
        await meeting.start()
        session = meeting._now
        await until(lambda: session.heard)
        switch.now["cloud"] = cloud_at_end
        await meeting.stop()
        await session.task
        return await meetings.get(session.id)
    for start, end in ((True, True), (True, False), (False, False)):
        assert run(work(start, end))["status"] == "done"
    assert len(switch.asked) == 3


def test_the_check_comes_after_the_notes_model_is_chosen(switch, monkeypatch):
    """Choosing the model is what could change where the words go: nothing between the two."""
    Microphone.frames = [LOUD] * 400

    def chosen():
        switch.now["cloud"] = True
        return None, "chat"
    monkeypatch.setattr(voice, "writer", chosen)

    async def work():
        await meeting.start(told=None)
        session = meeting._now
        await until(lambda: session.heard)
        await meeting.stop()
        await session.task
        return await meetings.get(session.id)
    assert run(work())["error"] == meetings.NOTES_MOVED and not switch.asked


# --- the Mac app's own meeting routes, on Linux ---------------------------------------------


@pytest.mark.parametrize("path", ["/meetings", "/meetings/abc/windows"])
def test_the_mac_apps_way_of_recording_is_refused_here(client, monkeypatch, path):
    """Linux records in the service (/meetings/record); nothing may feed it windows."""
    began = []
    monkeypatch.setattr(meetings, "start", lambda *_a, **_k: began.append(1))
    monkeypatch.setattr(meetings, "add_window", lambda *_a, **_k: began.append(1))
    body = {"seq": 0, "audio": ""} if path.endswith("windows") else {}
    refused = client.post(path, json=body)
    assert refused.status_code == 403 and refused.json()["detail"] == meetings_api.RECORDED_HERE and not began


@pytest.mark.parametrize("check", ["unproven", "fails"])
def test_only_the_card_may_write_up_a_meeting_again(client, monkeypatch, check):
    """Writing the notes again sends the transcript to the notes' model: the card's proof."""
    def proof(_request):
        if check == "fails":
            raise OSError("the socket table could not be read")
        return False
    written = []
    monkeypatch.setattr(meetings, "finish", lambda *a, **_k: written.append(a))
    monkeypatch.setattr(harbor_reset, "caller_is_shell", proof)
    refused = client.post("/meetings/abc/finish", json={})
    assert refused.status_code == 403 and refused.json()["detail"] == api.NOT_THE_CARD and not written


def test_the_card_may_write_up_a_meeting_again(client, monkeypatch):
    async def finish(meeting_id, **_):
        return {"id": meeting_id, "status": "done"}
    monkeypatch.setattr(meetings, "finish", finish)
    assert client.post("/meetings/abc/finish", json={}).json() == {"id": "abc", "status": "done"}


def test_on_a_mac_the_routes_and_their_words_are_unchanged(client, monkeypatch):
    """The Mac app records through POST /meetings and its windows, and its words name the notch."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(harbor_reset, "caller_is_shell", lambda _request: False)     # never asked on a Mac
    web = {"Origin": "https://example.invalid"}
    assert client.post("/meetings", json={}, headers=web).json()["detail"] == "Start meetings from the notch."
    assert client.delete("/meetings/abc", headers=web).json()["detail"] == "Delete meetings from the notch."

    async def start(title=""):
        return {"id": "m1", "title": title}

    async def finish(meeting_id, **_):
        return {"id": meeting_id, "status": "done"}
    monkeypatch.setattr(meetings, "start", start)
    monkeypatch.setattr(meetings, "finish", finish)
    assert client.post("/meetings", json={"title": "Weekly"}).json() == {"id": "m1", "title": "Weekly"}
    assert client.post("/meetings/abc/finish", json={}).json() == {"id": "abc", "status": "done"}


def test_the_mac_too_slow_words_name_the_mac(monkeypatch):
    """_TOO_SLOW is chosen when the module loads: a fresh one on a Mac names the Mac."""
    code = ("from service import hostplatform; hostplatform.IS_LINUX = False\n"
            "from service import meetings; print(meetings._TOO_SLOW)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          cwd=Path(__file__).parents[1])
    assert done.returncode == 0, done.stderr[-500:]
    assert done.stdout.startswith("This Mac couldn't finish the notes in time.")



def test_a_meeting_ends_when_the_card_says_its_sign_cant_be_drawn(monkeypatch, notes):
    """No tray icon host and the card closed, for SIGHT_S: as when nothing shows the sign.
    The sign's clock is a stand-in, moved on by hand."""
    Microphone.frames = [LOUD] * 20000
    clock = type("Clock", (), {"now": 1000.0, "monotonic": lambda self: self.now,
                               "time": staticmethod(time.time)})()
    monkeypatch.setattr(sign, "time", clock)
    monkeypatch.setattr(sign, "can_show", SIGN_CAN_SHOW)
    real = sign._hub()

    class Hub:                      # a window listening; everything else is the real hub's
        has_subscribers = True

        def __getattr__(self, name):
            return getattr(real, name)
    monkeypatch.setattr(sign, "_hub", Hub)

    async def work():
        sign.report(True, False)
        await meeting.start()
        session = meeting._now
        await until(lambda: session.seconds > 0.5)
        sign.report(False, False)
        clock.now += sign.SIGHT_S / 2
        await asyncio.sleep(0.05)
        assert session.state == "recording"                 # not yet: a while first
        clock.now += sign.SIGHT_S
        await session.task
        return meeting.status(), await meetings.get(session.id)
    status, kept = run(work())
    assert status["detail"] == meeting.UNSEEN and Microphone.open_now == 0 and sign.recording is None
    assert kept["status"] == "done"                     # what was heard is kept and written up
