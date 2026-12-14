"""Microphone, speakers and system voice on a real PipeWire with pretend devices. No models.

Only .github/workflows/linux-voice.yml runs these (LINUX_VOICE_DEVICES=1), which installs the
sound system. Everywhere else, the required Linux jobs and the Mac included, every test skips.
"""
from __future__ import annotations

import asyncio
import math
import os
import struct
import subprocess
import time
import wave

import pytest

from service.linux.voice import audio, capture, speaking
from tests.linux.harness import Child, wait_for

# Each test skips, rather than the module, as the other live files do: a module that skips as a
# whole collects nothing, and the regression gate counts that as a failure.
pytestmark = pytest.mark.skipif(os.environ.get("LINUX_VOICE_DEVICES") != "1",
                                reason="needs the pretend sound devices; linux-voice.yml runs it")


def tone(path, hertz, seconds=4, rate=48_000):
    with wave.open(str(path), "wb") as file:
        file.setparams((1, 2, rate, 0, "NONE", ""))
        file.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * hertz * i / rate)))
                                  for i in range(rate * seconds)))
    return path


def crossings(pcm):
    """The pitch of a pure tone, from how often it passes zero."""
    values = audio.samples(pcm)
    return sum(a < 0 <= b for a, b in zip(values, values[1:])) / audio.seconds(pcm)


async def record(*, system, seconds=1.5):
    async with capture.Recorder(system=system) as recorder:
        sound = bytearray()
        while audio.seconds(sound) < seconds:
            sound += await recorder.read()
    return bytes(sound)


def test_the_devices_are_found_by_name(sound):
    found = capture.devices(fresh=True)
    assert found == capture.Devices(True, "Pretend microphone", "Pretend speakers")
    assert capture.problem() is None


def test_the_microphone_hears_what_is_played_into_it(sound, tmp_path):
    player = sound.say(tone(tmp_path / "a.wav", 440))
    try:
        heard = asyncio.run(record(system=False))
    finally:
        player.kill()
        player.wait()
    assert audio.level(heard[len(heard) // 2:]) > -25
    assert abs(crossings(heard[len(heard) // 2:]) - 440) < 15


def test_the_computers_own_sound_is_not_the_microphone(sound, tmp_path):
    player = sound.play(tone(tmp_path / "b.wav", 660), "harbor-speakers")
    try:
        async def both():
            return await asyncio.gather(record(system=True), record(system=False))
        computer, microphone = asyncio.run(both())
    finally:
        player.kill()
        player.wait()
    assert abs(crossings(computer[len(computer) // 2:]) - 660) < 20
    assert audio.level(microphone) < -70


def test_the_microphone_is_not_in_the_computers_own_sound(sound, tmp_path):
    player = sound.say(tone(tmp_path / "c.wav", 440))
    try:
        assert audio.level(asyncio.run(record(system=True))) < -70
    finally:
        player.kill()
        player.wait()


def test_what_harbor_plays_comes_out_of_the_speakers(sound):
    argv = capture.player(24_000)
    assert argv is not None
    pcm = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 500 * i / 24_000))) for i in range(72_000))

    async def go():
        player = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE)
        hearing = asyncio.create_task(record(system=True))
        player.stdin.write(pcm)
        player.stdin.close()
        heard = await hearing
        return heard, await player.wait()
    heard, ended = asyncio.run(go())
    assert ended == 0 and abs(crossings(heard[len(heard) // 2:]) - 500) < 15


def test_no_recorder_is_left_behind(sound):
    asyncio.run(record(system=False, seconds=0.2))
    left = subprocess.run(["pgrep", "-f", "pw-record.*--rate|parec.*--rate"], capture_output=True, text=True)
    assert left.stdout == ""


def test_the_system_voice_is_heard_and_stops_when_asked(sound, tmp_path):
    """The no-download choice: speech-dispatcher, with whichever voice the distribution gives it."""
    log = tmp_path / "speechd.log"
    service = Child(["speech-dispatcher", "--run-single", "--timeout", "0"], log=log)
    try:
        wait_for(lambda: list(sound.runtime.glob("speech-dispatcher/speechd.sock")), "speech-dispatcher",
                 service.process, log)
        assert speaking.using() == "system"

        async def go():
            hearing = asyncio.create_task(record(system=True, seconds=4))
            saying = asyncio.create_task(speaking._by_system("This is a test of the system voice. " * 8))
            heard = await hearing
            saying.cancel()
            await asyncio.gather(saying, return_exceptions=True)
            stopped = time.monotonic()
            while audio.level(await record(system=True, seconds=0.3)) > -70:
                assert time.monotonic() - stopped < 5, log.read_text(errors="replace")[-2000:]
            return heard, time.monotonic() - stopped
        heard, quiet_after = asyncio.run(go())
        print(f"quiet {quiet_after:.2f} s after it was told to stop")
        assert audio.level(heard[len(heard) // 2:]) > -45, log.read_text(errors="replace")[-2000:]
        assert quiet_after < 2
    finally:
        service.stop()
