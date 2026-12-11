"""The arithmetic of recorded sound: when a question has ended, WAV files, mixing, windows.

`Endpointer` and the WAV writer are the Mac app's, with the same numbers
(app/Sources/HarborApp/VoiceCapture.swift); `mix` is MeetingRecorder.mix from
MeetingNotes.swift. Sound is always 16 kHz mono 16-bit little-endian PCM. Pure: no
device, process or file. Standard library only.
"""
from __future__ import annotations

import math
import struct
import sys
from array import array

RATE = 16_000
BYTES_PER_SECOND = RATE * 2
FRAME_BYTES = BYTES_PER_SECOND // 50          # 20 ms


def samples(pcm: bytes) -> array:
    out = array("h")
    out.frombytes(pcm[:len(pcm) & ~1])
    if sys.byteorder == "big":
        out.byteswap()
    return out


def level(pcm: bytes) -> float:
    """Loudness in dBFS, -80 for silence."""
    values = samples(pcm)
    if not values:
        return -80.0
    total = sum(v * v for v in values) / len(values)
    return max(-80.0, 10 * math.log10(total / 32768 ** 2)) if total else -80.0


def meter(decibels: float) -> float:
    """0...1 for the listening meter."""
    return min(1.0, max(0.0, (decibels + 60) / 50))


def seconds(pcm: bytes) -> float:
    return len(pcm) / BYTES_PER_SECOND


def wav(pcm: bytes, rate: int = RATE) -> bytes:
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(pcm)) + pcm)


def wav_pcm(data: bytes) -> bytes:
    """The samples of a 16 kHz mono 16-bit WAV, or ValueError for any other sound."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    offset, right_kind = 12, False
    while offset + 8 <= len(data):
        chunk, size = data[offset:offset + 4], struct.unpack_from("<I", data, offset + 4)[0]
        body = offset + 8
        if chunk == b"fmt " and size >= 16 and body + 16 <= len(data):
            right_kind = struct.unpack_from("<HHIIHH", data, body) == (1, 1, RATE, BYTES_PER_SECOND, 2, 16)
        elif chunk == b"data":
            if not right_kind:
                raise ValueError("WAV must be 16 kHz mono 16-bit PCM")
            return data[body:body + min(size, len(data) - body) // 2 * 2]
        offset = body + size + (size & 1)
    raise ValueError("WAV has no audio data")


class Endpointer:
    """Decides, from the clip's loudness, when the person has finished talking.

    Talking starts the clip, a pause after it ends the clip, and silence from the start
    gives up. The quiet level is learned from the room in the first moments, so a fan or
    a café doesn't count as speech.
    """

    LISTENING, FINISHED, NO_SPEECH, LIMIT = "listening", "finished", "no_speech", "limit"
    MAX_SECONDS = 30.0
    END_PAUSE = 1.3             # long enough for "um", short enough to feel quick
    NO_SPEECH_TIMEOUT = 7.0
    MIN_SPEECH = 0.18           # so a cough or click doesn't count
    SETTLE = 0.25               # the first moments only learn the room's level

    def __init__(self) -> None:
        self.elapsed = self.speech = self.silence = 0.0
        self.noise_floor = -55.0

    @property
    def heard_speech(self) -> bool:
        return self.speech >= self.MIN_SPEECH - 1e-9

    @property
    def threshold(self) -> float:
        """Louder than this counts as speech: well above the room, never below a whisper."""
        return max(self.noise_floor + 14, -48.0)

    def feed(self, decibels: float, length: float) -> str:
        self.elapsed += length
        if self.elapsed <= self.SETTLE + 1e-9:
            self.noise_floor = min(max(decibels, -80.0), -30.0)
            return self.LISTENING
        if decibels >= self.threshold:
            self.speech += length
            self.silence = 0.0
        else:
            # The room level drifts down to quieter chunks; never up toward speech.
            if decibels < self.noise_floor + 6:
                self.noise_floor = self.noise_floor * 0.95 + max(decibels, -80.0) * 0.05
            if self.heard_speech:
                self.silence += length
        if self.elapsed >= self.MAX_SECONDS - 1e-9:
            return self.LIMIT if self.heard_speech else self.NO_SPEECH
        if self.heard_speech and self.silence >= self.END_PAUSE - 1e-9:
            return self.FINISHED
        if not self.heard_speech and self.elapsed >= self.NO_SPEECH_TIMEOUT - 1e-9:
            return self.NO_SPEECH
        return self.LISTENING


def mix(window: bytes, call: bytes) -> bytes:
    """`window` of microphone sound with the call's added. The call's samples are the most
    recent ones, so they line up with the window's end. Sums are clamped, never wrapped."""
    take = min(len(window), len(call)) & ~1
    if not take:
        return window
    mic, other = samples(window[len(window) - take:]), samples(call[len(call) - take:])
    both = array("h", [max(-32768, min(32767, a + b)) for a, b in zip(mic, other)])
    if sys.byteorder == "big":
        both.byteswap()
    return window[:len(window) - take] + both.tobytes()


def quiet_cut(pcm: bytes, longest: float, search: float = 5.0) -> int:
    """Where to end a window of at most `longest` seconds: the middle of the quietest 0.2 s
    in its last `search` seconds, so a word is not cut in two. A byte offset into `pcm`."""
    end = min(len(pcm), int(longest * RATE) * 2)
    step = FRAME_BYTES * 5                                   # 0.1 s
    first = max(0, end - int(search * RATE) * 2)
    blocks = [(level(pcm[at:at + step * 2]), at) for at in range(first, end - step * 2 + 1, step)]
    if not blocks:
        return end
    quietest = min(loudness for loudness, _ in blocks)
    # Among equally quiet places the latest, so windows stay long.
    return max(at for loudness, at in blocks if loudness <= quietest + 0.5) + step
