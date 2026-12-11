"""Microphone, speakers and system voice on a real PipeWire with pretend devices. No models."""
from __future__ import annotations

import asyncio
import math
import shutil
import struct
import subprocess
import wave

from service.linux.voice import audio, capture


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
    help_text = subprocess.run(["pw-record", "--help"], capture_output=True, text=True).stdout
    print("recorder:", capture.command(system=False), "\n", help_text)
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


def test_the_programs_harbor_runs_are_here(sound):
    assert shutil.which("spd-say") and shutil.which("ffmpeg")
