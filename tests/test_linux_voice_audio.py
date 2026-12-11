"""End of speech, WAV and mixing (the Mac's VoiceCaptureChecks), and capture with a fake recorder."""
from __future__ import annotations

import asyncio
import json
import os
import struct
import sys

import pytest

from service import voice
from service.linux.voice import audio, capture
from service.linux.voice.audio import Endpointer


def run(end: Endpointer, decibels: float, length: float) -> str:
    for _ in range(round(length / 0.1)):
        if (outcome := end.feed(decibels, 0.1)) != Endpointer.LISTENING:
            return outcome
    return Endpointer.LISTENING


def test_a_question_then_a_pause_ends_the_clip():
    end = Endpointer()
    assert run(end, -58, 0.3) == Endpointer.LISTENING
    assert run(end, -22, 1.5) == Endpointer.LISTENING
    assert run(end, -57, 1.0) == Endpointer.LISTENING
    assert run(end, -24, 1.0) == Endpointer.LISTENING
    assert run(end, -57, 1.5) == Endpointer.FINISHED


def test_silence_gives_up_and_a_click_is_not_speech():
    quiet = Endpointer()
    assert run(quiet, -60, 10) == Endpointer.NO_SPEECH
    assert quiet.elapsed <= Endpointer.NO_SPEECH_TIMEOUT + 0.15
    click = Endpointer()
    run(click, -58, 0.3)
    run(click, -15, 0.1)
    assert not click.heard_speech
    assert run(click, -58, 3) == Endpointer.LISTENING


def test_a_noisy_room_raises_the_bar_and_thirty_seconds_is_the_limit():
    cafe = Endpointer()
    run(cafe, -36, 0.3)
    assert run(cafe, -35, 3) == Endpointer.LISTENING and not cafe.heard_speech
    assert run(cafe, -12, 1) == Endpointer.LISTENING and cafe.heard_speech
    assert run(cafe, -35, 2) == Endpointer.FINISHED
    long = Endpointer()
    run(long, -58, 0.3)
    assert run(long, -20, 31) == Endpointer.LIMIT


def test_level_and_meter():
    assert audio.meter(-80) == 0 and audio.meter(0) == 1 and audio.meter(-35) == 0.5
    assert audio.level(bytes(320)) == -80 == audio.level(b"")
    assert abs(audio.level(struct.pack("<h", 16384) * 160) + 6.02) < 0.1


def test_wav_is_what_the_service_reads():
    pcm = struct.pack("<h", 5) * audio.RATE
    data = audio.wav(pcm)
    assert len(data) == 44 + 32_000 and voice.wav_seconds(data) == 1.0
    assert audio.wav_pcm(data) == pcm
    for bad in (b"", b"RIFF", data[:30], data.replace(struct.pack("<I", 16000), struct.pack("<I", 8000), 1)):
        with pytest.raises(ValueError):
            audio.wav_pcm(bad)


def test_mix_lines_up_with_the_end_and_clamps():
    def pcm(*values):
        return struct.pack(f"<{len(values)}h", *values)
    assert audio.mix(pcm(1, 2, 3), pcm(10, 20)) == pcm(1, 12, 23)
    assert audio.mix(pcm(1), pcm(7, 8, 9)) == pcm(10)
    assert audio.mix(pcm(30000, -30000), pcm(30000, -30000)) == pcm(32767, -32768)
    assert audio.mix(pcm(1, 2), b"") == pcm(1, 2)


def test_a_window_is_cut_in_the_quiet_not_in_a_word():
    loud, quiet = struct.pack("<h", 8000), struct.pack("<h", 5)
    pcm = loud * (audio.RATE * 22) + quiet * (audio.RATE // 2) + loud * (audio.RATE * 5)
    cut = audio.quiet_cut(pcm, 25.0)
    assert 22.0 < cut / audio.BYTES_PER_SECOND < 22.5 and cut % 2 == 0
    assert audio.quiet_cut(loud * 10, 25.0) == 20


DUMP = json.dumps([
    {"id": 40, "info": {"props": {"media.class": "Audio/Sink", "node.name": "out1", "node.description": "Speakers"}}},
    {"id": 41, "info": {"props": {"media.class": "Audio/Source", "node.name": "in1", "node.description": "Webcam"}}},
    {"id": 42, "info": {"props": {"media.class": "Audio/Source", "node.name": "in2", "node.description": "Headset"}}},
    {"id": 43, "info": None},
    {"id": 30, "metadata": [{"key": "default.audio.source", "value": {"name": "in2"}},
                            {"key": "default.audio.sink", "value": {"name": "out1"}}]},
])


def test_devices_come_from_the_sound_system():
    assert capture.parse_dump(DUMP) == capture.Devices(True, "Headset", "Speakers")
    assert capture.parse_dump("[]") == capture.Devices(True)
    assert capture.parse_dump("oops") == capture.Devices(False) == capture.parse_dump("{}")
    info = "Server Name: pulseaudio\nDefault Sink: out\nDefault Source: out.monitor\n"
    assert capture.parse_pactl(info, "0\tout.monitor\tx\n1\tmic\tx\n") == capture.Devices(True, "mic", "out")
    assert capture.parse_pactl(info, "0\tout.monitor\tx\n").microphone == ""


@pytest.fixture
def programs(tmp_path, monkeypatch):
    """A PATH holding only the fakes a test writes."""
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(capture, "_seen", None)
    monkeypatch.setattr(capture, "_raw_option", {})

    def add(name: str, body: str) -> None:
        path = tmp_path / name
        path.write_text(f"#!{sys.executable}\nimport os, sys, time\n{body}\n")
        path.chmod(0o755)
    (tmp_path / "dump.json").write_text(DUMP)
    add("pw-dump", f"print(open({str(tmp_path / 'dump.json')!r}).read())")
    return add


_PW = """
if '--help' in sys.argv: print('  -a, --raw  RAW mode'); sys.exit()
assert sys.argv[-1] == '-'
sys.stdout.buffer.write(bytes([1, 0]) * 640); sys.stdout.flush()
"""


def test_recording_reads_frames_and_says_when_the_microphone_stops(programs):
    programs("pw-record", _PW)

    async def go():
        async with capture.Recorder() as recorder:
            frames = [await recorder.read(), await recorder.read()]
            with pytest.raises(capture.CaptureError, match="stopped"):
                await recorder.read()
            return frames
    frames = asyncio.run(go())
    assert [len(f) for f in frames] == [audio.FRAME_BYTES] * 2


def test_closing_ends_the_recorder_even_when_cancelled(programs, tmp_path):
    programs("pw-record", _PW + f"open({str(tmp_path / 'pid')!r}, 'w').write(str(os.getpid())); time.sleep(60)")

    async def go():
        async def listen():
            async with capture.Recorder() as recorder:
                while True:
                    await recorder.read()
        task = asyncio.create_task(listen())
        while not ((tmp_path / "pid").exists() and (tmp_path / "pid").read_text()):
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "pid").read_text()), 0)


def test_a_microphone_that_goes_dead_is_noticed(programs, monkeypatch):
    """Nothing arrives and the recorder doesn't end, as when the only microphone is unplugged."""
    programs("pw-record", """
if '--help' in sys.argv: sys.exit()
sys.stdout.buffer.write(bytes(640)); sys.stdout.flush(); time.sleep(60)""")
    monkeypatch.setattr(capture, "_STALL_S", 0.2)

    async def go():
        async with capture.Recorder() as recorder:
            await recorder.read()
            with pytest.raises(capture.CaptureError, match="stopped"):
                await recorder.read()
        async with capture.Recorder(system=True) as computer:       # it may just be playing nothing
            await computer.read()
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(computer.read(), 0.6)
    asyncio.run(go())


def test_each_missing_piece_has_its_own_sentence(programs, tmp_path):
    assert str(capture.problem()) == capture.NO_RECORDER
    programs("pw-record", _PW)
    assert capture.problem() is None
    (tmp_path / "dump.json").write_text("[]")
    assert str(capture.problem(fresh=True)) == capture.NO_MICROPHONE
    (tmp_path / "pw-dump").unlink()
    assert str(capture.problem(fresh=True)) == capture.NO_SOUND_SYSTEM


def test_the_recorder_is_chosen_by_what_it_can_do(programs):
    with pytest.raises(capture.CaptureError):
        capture.command(system=False)
    assert capture.player(24_000) is None
    programs("parec", "")
    programs("pacat", "")
    assert capture.command(system=True)[-1] == "--device=@DEFAULT_MONITOR@"
    assert not any("device" in part for part in capture.command(system=False))
    assert "--raw" in capture.player(24_000)
    # PipeWire before 1.4 (Ubuntu 24.04, Debian 12) has no --raw, and would refuse it.
    programs("pw-record", "print('no such option')")
    programs("pw-play", "print('no such option')")
    for argv in (capture.command(system=False), capture.player(24_000)):
        assert "/pw-" in argv[0] and "--raw" not in argv and argv[-1] == "-"
    capture._raw_option.clear()
    programs("pw-record", _PW)
    assert "{ stream.capture.sink = true }" in capture.command(system=True) and "--raw" in capture.command(system=True)
    assert "-P" not in capture.command(system=False)
