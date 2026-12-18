"""The microphone, and the sound this computer plays, through PipeWire or PulseAudio.

Harbor opens no audio library of its own: it runs the sound system's recorder
(`pw-record`, else `parec`) and reads raw samples from its output. Neither is told which
device to use, so the sound system keeps the stream on the person's default device and
moves it when a headset connects.

The recorder is this process's child and writes to a pipe. If Harbor dies, the pipe
closes and the recorder ends with it, so a microphone is never left open.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass

from service.linux.voice import audio

NO_SOUND_SYSTEM = ("Harbor couldn't reach this computer's sound system. "
                   "Voice needs PipeWire or PulseAudio to be running.")
NO_RECORDER = ("Harbor needs a recorder to hear you. Install the package pipewire-bin "
               "(pipewire-utils on Fedora), then try again.")
NO_MICROPHONE = "No microphone is connected."
MIC_STOPPED = "The microphone stopped."
_PROBE_S = 3.0
_PROBE_KEPT_S = 2.0
_START_S = 5.0
_STALL_S = 3.0                  # a microphone delivers sound all the time, silence too


class CaptureError(Exception):
    """Sound can't be recorded; the message is a sentence for the person."""

    def __init__(self, message: str, fix: str = "") -> None:
        super().__init__(message)
        self.fix = fix


@dataclass(frozen=True)
class Devices:
    """What the sound system offers now: the default microphone's and output's names."""
    reachable: bool
    microphone: str = ""
    output: str = ""


_seen: tuple[float, Devices] | None = None


def _run(*argv: str) -> str | None:
    try:
        # In English whatever the system speaks: pactl translates "Default Source".
        done = subprocess.run(argv, capture_output=True, text=True, timeout=_PROBE_S, stdin=subprocess.DEVNULL,
                              env={**os.environ, "LC_ALL": "C", "LANGUAGE": "C"})
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
        return None
    return done.stdout if done.returncode == 0 else None


def parse_dump(dump: str) -> Devices:
    """Devices from `pw-dump`, which lists every PipeWire object as JSON."""
    try:
        objects = json.loads(dump)
    except ValueError:
        return Devices(False)
    if not isinstance(objects, list):
        return Devices(False)
    names: dict[str, dict[str, str]] = {"source": {}, "sink": {}}
    default = {}
    for item in objects:
        if not isinstance(item, dict):
            continue
        props = (item.get("info") or {}).get("props") or {}
        kind = str(props.get("media.class") or "")
        name = str(props.get("node.name") or "")
        label = str(props.get("node.description") or props.get("node.nick") or name)
        if name and kind.startswith("Audio/Source"):
            names["source"][name] = label
        elif name and kind in ("Audio/Sink", "Audio/Duplex"):
            names["sink"][name] = label
            if kind == "Audio/Duplex":
                names["source"][name] = label
        for entry in item.get("metadata") or []:
            if isinstance(entry, dict) and entry.get("key") in ("default.audio.source", "default.audio.sink"):
                value = entry.get("value")
                default[entry["key"].rsplit(".", 1)[1]] = value.get("name") if isinstance(value, dict) else None

    def chosen(kind: str) -> str:
        known = names[kind]
        return known.get(default.get(kind) or "") or next(iter(known.values()), "")
    return Devices(True, chosen("source"), chosen("sink"))


def parse_pactl(info: str, sources: str) -> Devices:
    """Devices from `pactl info` and `pactl list short sources`, where there is no PipeWire."""
    fields = dict(line.split(": ", 1) for line in info.splitlines() if ": " in line)
    listed = [line.split("\t")[1] for line in sources.splitlines() if line.count("\t") >= 1]
    microphones = [name for name in listed if not name.endswith(".monitor")]
    default = fields.get("Default Source", "")
    return Devices(True, default if default in microphones else next(iter(microphones), ""),
                   fields.get("Default Sink", ""))


def devices(*, fresh: bool = False) -> Devices:
    """Asks the sound system, at most every two seconds. Blocks briefly: call it off the loop."""
    global _seen
    now = time.monotonic()
    if not fresh and _seen is not None and now - _seen[0] < _PROBE_KEPT_S:
        return _seen[1]
    found = Devices(False)
    if shutil.which("pw-dump") and (dump := _run("pw-dump")):
        found = parse_dump(dump)
    if not found.reachable and shutil.which("pactl") and (info := _run("pactl", "info")):
        found = parse_pactl(info, _run("pactl", "list", "short", "sources") or "")
    _seen = (now, found)
    return found


def known() -> Devices | None:
    """The last answer, however old, without asking; None before the first."""
    return _seen[1] if _seen is not None else None


def _trouble(found: Devices | None) -> CaptureError | None:
    if not (shutil.which("pw-record") or shutil.which("parec")):
        return CaptureError(NO_RECORDER, "install_recorder")
    if found is None:
        return None
    if not found.reachable:
        return CaptureError(NO_SOUND_SYSTEM)
    if not found.microphone:
        return CaptureError(NO_MICROPHONE, "sound_settings")
    return None


def known_problem() -> CaptureError | None:
    """problem() from the last answer, for callers that must not wait."""
    return _trouble(known())


def problem(*, fresh: bool = False) -> CaptureError | None:
    """Why the microphone can't be used now, or None. Blocks briefly."""
    return _trouble(None) or _trouble(devices(fresh=fresh))


_raw_option: dict[str, list[str]] = {}


def _raw(program: str) -> list[str]:
    """What makes this pw-record or pw-play handle bare samples on "-". PipeWire 1.4 and
    later wants --raw; before it, bare samples were the only choice and there is no option."""
    if program not in _raw_option:
        said = _run(program, "--help")
        if said is None:                    # no answer this once: ask again next time
            return []
        _raw_option[program] = ["--raw"] if "--raw" in said else []
    return _raw_option[program]


def command(*, system: bool) -> list[str]:
    """The recorder for the microphone, or for what the computer plays. Blocks briefly."""
    recorder = shutil.which("pw-record")
    if recorder:
        argv = [recorder, *_raw(recorder), "--rate", str(audio.RATE), "--channels", "1", "--format", "s16",
                "--latency", "20ms"]
        if system:
            argv += ["-P", "{ stream.capture.sink = true }"]
        return [*argv, "-"]
    recorder = shutil.which("parec")
    if recorder:
        argv = [recorder, "--raw", f"--rate={audio.RATE}", "--channels=1", "--format=s16le", "--latency-msec=20",
                "--client-name=Harbor"]
        return [*argv, "--device=@DEFAULT_MONITOR@"] if system else argv
    raise CaptureError(NO_RECORDER, "install_recorder")


def player(rate: int) -> list[str] | None:
    """The program that plays 16-bit mono samples from its input, or None. Blocks briefly."""
    program = shutil.which("pw-play")
    if program:
        return [program, *_raw(program), "--rate", str(rate), "--channels", "1", "--format", "s16", "-"]
    program = shutil.which("pacat")
    if program:
        return [program, "--playback", "--raw", f"--rate={rate}", "--channels=1", "--format=s16le",
                "--client-name=Harbor"]
    return None


class Recorder:
    """One open recording. `async with Recorder() as r: frame = await r.read()`."""

    def __init__(self, *, system: bool = False) -> None:
        self.system = system
        self._process: asyncio.subprocess.Process | None = None
        self._started = False

    async def __aenter__(self) -> "Recorder":
        if not self.system and (why := await asyncio.to_thread(problem, fresh=True)):
            raise why
        argv = await asyncio.to_thread(command, system=self.system)
        try:
            self._process = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            raise CaptureError("Harbor couldn't start the microphone.", "sound_settings") from None
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.close()

    async def read(self) -> bytes:
        """The next 20 ms. Raises CaptureError when the recorder ended, never began, or
        a microphone went quiet altogether. What the computer plays may pause for any time."""
        if self._process is None or self._process.stdout is None:
            raise CaptureError(MIC_STOPPED)
        try:
            frame = self._process.stdout.readexactly(audio.FRAME_BYTES)
            limit = _START_S if not self._started else None if self.system else _STALL_S
            data = await asyncio.wait_for(frame, limit)
        except (asyncio.IncompleteReadError, TimeoutError):
            raise CaptureError(MIC_STOPPED if self._started else "Harbor couldn't start the microphone.",
                               "sound_settings") from None
        self._started = True
        return data

    async def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.returncode is None:
                process.kill()
        except ProcessLookupError:
            pass
        # Shielded: a cancelled request must still see the microphone closed.
        await asyncio.shield(process.wait())
