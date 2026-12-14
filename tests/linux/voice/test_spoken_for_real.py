"""Ask by voice, read aloud, meetings and text in pictures with the real models, on pretend devices.

Only .github/workflows/linux-voice.yml runs these (LINUX_VOICE_DEVICES=1, LINUX_VOICE_MODELS=1), on a
GitHub runner; everywhere else every test skips. They
download about a gigabyte, through Harbor's own downloads, each pinned by SHA-256. All speech is made by
Harbor's own voice. What was measured goes to LINUX_VOICE_OUT.

Nothing is stood in for on the way: a window is listening on /assistant/events and the card has said its
sign can be drawn (sign.report, as POST /voice/sign does), and each speech process runs in
sandbox.speech with the helpers' cleaned environment, which the tests check.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import resource
import subprocess
import time
from pathlib import Path

import pytest

from service import documents, meetings, paths
from service.assistant.hub import hub
from service.linux import capabilities, sandbox
from service.linux.voice import audio, capture, engine, hearing, listening, meeting, models, ocr, sign, speaking, \
    spoken

# Each test skips, rather than the module, as the other live files do: a module that skips as a
# whole collects nothing, and the regression gate counts that as a failure. A skipped test sets up
# no fixture, so nothing is downloaded.
pytestmark = pytest.mark.skipif(
    os.environ.get("LINUX_VOICE_DEVICES") != "1" or os.environ.get("LINUX_VOICE_MODELS") != "1",
    reason="downloads the real speech models onto pretend devices; linux-voice.yml runs it")

QUESTION = "What is on my calendar tomorrow afternoon, and is there time for a walk?"
ANSWER = "You have two meetings tomorrow. The first is at ten o'clock with the garden club, and the second is a short call."
PAGE = ["Riverside Garden Club", "The spring meeting is on Tuesday 14 April at 6:30 pm.",
        "Please bring seeds to swap and a chair.", "Membership costs 12.50 for the year."]


def words(text):
    text = re.sub(r"[^a-z' ]", " ", spoken.english(text).lower()).replace("'", "")
    return text.replace("o clock", "oclock").split()


def wrong(said, heard):
    """The share of words that were missed, added or changed, in percent."""
    a, b = words(said), words(heard)
    row = list(range(len(b) + 1))
    for i, one in enumerate(a, 1):
        before, row[0] = row[0], i
        for j, two in enumerate(b, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (one != two))
    return round(100 * row[-1] / len(a), 1)


def note(**numbers):
    print(json.dumps(numbers))
    if out := os.environ.get("LINUX_VOICE_OUT"):
        path = Path(out)
        path.write_text(json.dumps({**(json.loads(path.read_text()) if path.exists() else {}), **numbers}, indent=1))


def used_mb(started):
    """The most memory a speech process has used."""
    status = Path(f"/proc/{started._process.pid}/status").read_text()
    return round(int(re.search(r"VmHWM:\s+(\d+)", status).group(1)) / 1024)


@pytest.fixture(scope="module", autouse=True)
def downloaded():
    async def fetch():
        for name, download in (("speech", models.EARS_DOWNLOAD), ("voices", models.MOUTH_DOWNLOAD),
                               ("ocr", ocr.DOWNLOAD)):
            # capabilities hears of it in the app; here there is no feature list.
            download._changed = lambda: None
            began = time.monotonic()
            await download.get()
            await download.wait()
            assert download.state == "ready", f"{name}: {download.problem}"
            note(**{f"{name}_download_mb": round(download.pack.size / 1e6, 1),
                    f"{name}_download_s": round(time.monotonic() - began, 1)})
    asyncio.run(fetch())


@pytest.fixture(autouse=True)
def engines(monkeypatch):
    # An Engine belongs to one event loop, and each test runs its own.
    monkeypatch.setattr(engine, "ears", engine.Engine("hearing"))
    monkeypatch.setattr(engine, "mouth", engine.Engine("speaking"))
    monkeypatch.setattr(capabilities, "changed", lambda _area=None: None)      # no feature list here
    # A window listening on /assistant/events, whose card says the tray icon has somewhere to show.
    monkeypatch.setattr(sign, "reported", None)
    window = hub.subscribe()
    sign.report(tray=True, card=False)
    assert sign.can_show()
    try:
        yield
    finally:
        hub.unsubscribe(window)


# Never in a speech process's environment: the session bus, the display, Python's own settings,
# and anything named like a key, a token, a password or a proxy.
NEVER = {"DBUS_SESSION_BUS_ADDRESS", "DBUS_STARTER_ADDRESS", "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY",
         "SSH_AUTH_SOCK", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "LD_PRELOAD", "LD_LIBRARY_PATH"}
SECRET = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|PROXY", re.IGNORECASE)


def jailed(started) -> dict:
    """What the speech process was started as: in sandbox.speech, with the helpers' cleaned
    environment. Only the names are read, from the running process, and never printed."""
    names = {entry.split(b"=", 1)[0].decode() for entry in
             Path(f"/proc/{started._process.pid}/environ").read_bytes().split(b"\0") if entry}
    assert not started.bare and started.unsealed() == "", "the speech process ran without the sandbox"
    assert not names & NEVER and not any(SECRET.search(name) for name in names), "a name it mustn't have"
    state, form = sandbox.known()
    assert state == "ready" and form is not None
    return {"sandbox": form.name}


def run(work):
    async def all_of_it():
        try:
            return await asyncio.wait_for(work, 240)
        finally:
            await speaking.stop()
            await engine.ears.close()
            await engine.mouth.close()
    return asyncio.run(all_of_it())


def page_picture():
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 34)
    picture = Image.new("RGB", (1240, 700), "white")
    draw = ImageDraw.Draw(picture)
    for i, line in enumerate(PAGE):
        draw.text((90, 90 + i * 90), line, font=font, fill="#222222")
    out = io.BytesIO()
    picture.rotate(0.6, fillcolor="white").save(out, "JPEG", quality=85)
    return out.getvalue()


# First, while no other child of this process has used any memory.
def test_a_picture_of_text_is_read_in_the_jail(on_linux):
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    began = time.monotonic()
    text, confidence = asyncio.run(ocr.recognize(page_picture(), 60))
    took = time.monotonic() - began
    first = time.monotonic()
    asyncio.run(ocr.recognize(page_picture(), 60))
    note(ocr_first_s=round(took, 2), ocr_s=round(time.monotonic() - first, 2), ocr_wrong_words=wrong(" ".join(PAGE), text),
         ocr_confidence=round(confidence, 2),
         ocr_mb=round(max(before, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss) / 1024))
    assert wrong(" ".join(PAGE), text) < 10 and confidence > 0.7


def test_an_empty_picture_has_no_text(on_linux):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (600, 400), "#eeeeee").save(out, "JPEG")
    assert asyncio.run(ocr.recognize(out.getvalue(), 60)) == ("", 0.0)


def test_a_clip_gives_frames_in_the_jail(on_linux, tmp_path):
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=10", "-f", "lavfi",
                    "-i", "sine=frequency=440:duration=3", "-c:v", "mpeg4", "-c:a", "aac", str(clip)], check=True)
    began = time.monotonic()
    found = asyncio.run(documents.run_attachment_child("video", "clip.mp4", clip.read_bytes(), timeout=60))
    note(video_s=round(time.monotonic() - began, 2))
    print({k: (v if not isinstance(v, (str, list)) else len(v)) for k, v in found.items()})
    assert found


def test_an_old_word_document_is_read_in_the_jail(on_linux, tmp_path):
    (tmp_path / "club.rtf").write_text(r"{\rtf1\ansi " + r"\par ".join(PAGE) + "}")
    subprocess.run(["soffice", f"-env:UserInstallation=file://{tmp_path}/profile", "--headless", "--convert-to", "doc",
                    "--outdir", str(tmp_path), str(tmp_path / "club.rtf")], check=True, capture_output=True)
    began = time.monotonic()
    text, _cut = asyncio.run(documents.extract_async("club.doc", (tmp_path / "club.doc").read_bytes(), timeout=60))
    note(doc_s=round(time.monotonic() - began, 2))
    assert all(line in text for line in PAGE)


def test_an_answer_is_read_aloud(sound):
    async def go():
        async with capture.Recorder(system=True) as speakers:
            await speakers.read()
            began, first, heard = time.monotonic(), None, bytearray()
            saying = asyncio.create_task(speaking.say(ANSWER))
            while not saying.done():
                frame = await speakers.read()
                if first is None and audio.level(frame) > -45:
                    first = time.monotonic() - began
                heard += frame
            await saying
            took = time.monotonic() - began
            for _ in range(25):
                heard += await speakers.read()
        memory, how = used_mb(engine.mouth), jailed(engine.mouth)
        text = await hearing.words(audio.wav(bytes(heard)))
        return first, took, memory, text, how
    first, took, memory, text, how = run(go())
    note(read_first_sound_s=round(first, 2), read_whole_s=round(took, 2), voice_mb=memory, voice_sandbox=how["sandbox"],
         read_wrong_words=wrong(ANSWER, text), read_heard=text)
    assert wrong(ANSWER, text) < 15


def test_a_question_is_heard(sound, tmp_path):
    async def go():
        await speaking.save(QUESTION, tmp_path / "question.wav")
        length = audio.seconds((tmp_path / "question.wav").read_bytes()) * audio.RATE / models.VOICE_RATE
        await engine.mouth.close()
        player, spoke, events = None, 0.0, []
        async for event in listening.listen():
            events.append((time.monotonic(), event))
            if event == {"type": "state", "state": "listening"}:
                player, spoke = sound.say(tmp_path / "question.wav"), time.monotonic()
        await asyncio.to_thread(player.wait)
        return events, spoke + length, used_mb(engine.ears), jailed(engine.ears)
    events, ended, memory, how = run(go())
    at, last = events[-1]
    partials = [(t, e["text"]) for t, e in events if e["type"] == "partial"]
    assert last["type"] == "done", last
    note(ask_wait_after_speech_s=round(at - ended, 2), ask_words_shown_while_talking=len(partials), speech_mb=memory,
         speech_sandbox=how["sandbox"],
         ask_wrong_words=wrong(QUESTION, last["text"]), ask_heard=last["text"])
    assert partials and last["reason"] == "pause" and wrong(QUESTION, last["text"]) < 15
    assert sign.recording is None


def test_a_silent_room_gives_no_words(sound):
    async def go():
        return [event async for event in listening.listen()]
    assert run(go())[-1] == {"type": "nothing", "detail": listening.NO_SOUND}


def test_a_question_stops_when_the_card_says_its_sign_cant_be_drawn(sound, tmp_path):
    async def go():
        await speaking.save(QUESTION, tmp_path / "question.wav")
        await engine.mouth.close()
        player, events = None, []
        async for event in listening.listen():
            events.append(event)
            if event == {"type": "state", "state": "listening"}:
                player = sound.say(tmp_path / "question.wav")
                await asyncio.sleep(0.5)
                sign.report(tray=False, card=False)
        if player is not None:
            player.kill()
            await asyncio.to_thread(player.wait)
        return events
    events = run(go())
    assert events[-1] == {"type": "error", "detail": sign.NOT_SHOWN, "fix": ""}
    assert not any(event["type"] == "done" for event in events) and sign.recording is None


MINE = "I will send the seed list to everyone before Friday."
THEIRS = "Good. Then I will book the hall for the fourteenth of April."


@pytest.mark.parametrize("both", [True, False])
def test_a_meeting_is_written_down(sound, tmp_path, monkeypatch, both):
    async def notes(_text, **_options):
        return {"title": "Garden club", "summary": "Seeds and the hall.", "decisions": [], "actions": []}
    monkeypatch.setattr(meetings, "write_notes", notes)

    async def go():
        await speaking.save(MINE, tmp_path / "mine.wav")
        await speaking.save(THEIRS, tmp_path / "theirs.wav", "kokoro-emma")
        await engine.mouth.close()
        started = await meeting.start("Garden club", system_audio=both)
        assert started["state"] == "recording" and sign.recording["kind"] == "meeting"
        refused = await speaking.start("Hello", force=True)
        assert refused == {"speaking": False, "detail": speaking.IN_MEETING}
        await asyncio.to_thread(sound.say(tmp_path / "mine.wav").wait)
        await asyncio.to_thread(sound.play(tmp_path / "theirs.wav", "harbor-speakers").wait)
        await asyncio.sleep(0.5)
        assert meeting.status()["system"] is both
        ended = time.monotonic()
        await meeting.stop()
        while meeting.status()["state"] != "idle":
            await asyncio.sleep(0.05)
        return await meetings.get(started["id"]), time.monotonic() - ended
    saved, took = run(go())
    said = MINE + " " + THEIRS if both else MINE
    name = "meeting_both_sides" if both else "meeting_microphone"
    note(**{f"{name}_wrong_words": wrong(said, saved["transcript"]), f"{name}_after_stop_s": round(took, 2),
            f"{name}_heard": saved["transcript"]})
    assert meeting.status()["detail"] == "" and sign.recording is None
    assert wrong(said, saved["transcript"]) < 20
    # No sound is kept.
    assert [p for p in paths.moe_dir().rglob("*") if p.suffix in (".wav", ".pcm", ".raw")] == []
