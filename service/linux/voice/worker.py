"""The process that holds one speech model: either ears (sound to words) or a mouth (words to
sound). Started by service/linux/voice/engine.py on first use and ended when idle, which is
how a model's memory is given back.

It talks over its own stdin and stdout in frames: one letter (J for a JSON object, A for
16-bit sound), a four-byte length, the body. It opens no device, network connection or
file other than the model's, and it ends when its stdin closes, so it can't outlive Harbor.

    load   {"op": "load", "model": {...}}             -> {"ready": true, "rate": 24000}
    listen {"op": "listen"}  A A A {"op": "end"}      -> {"partial": "..."} ... {"final": "..."}
    hear   {"op": "hear"} A                           -> {"final": "..."}
    speak  {"op": "speak", "sentences", "voice", "speed"}  -> A A A {"end": true}
    stop   {"op": "stop"}    ends listen or speak early   -> {"end": true}

A failure is answered with {"error": "<kind of error>"}, never with words that were said.
"""
from __future__ import annotations

import json
import os
import queue
import struct
import sys
import threading
import time
from array import array
from pathlib import Path
from typing import BinaryIO

_HEAD = struct.Struct(">cI")
MAX_FRAME = 8 << 20
_TAIL_S = 0.8               # silence after the last word, so a streaming model says it


def write_frame(out: BinaryIO, kind: bytes, body: bytes) -> None:
    out.write(_HEAD.pack(kind, len(body)) + body)
    out.flush()


def _read_exactly(source: BinaryIO, size: int) -> bytes:
    data = source.read(size)
    if data is None or len(data) < size:
        raise EOFError
    return data


def read_frame(source: BinaryIO) -> tuple[bytes, bytes]:
    kind, size = _HEAD.unpack(_read_exactly(source, _HEAD.size))
    if size > MAX_FRAME:
        raise EOFError
    return kind, _read_exactly(source, size)


def _floats(pcm: bytes) -> list[float]:
    values = array("h")
    values.frombytes(pcm[:len(pcm) & ~1])
    if sys.byteorder == "big":
        values.byteswap()
    return [value / 32768 for value in values]


def _pcm(samples) -> bytes:
    values = array("h", [max(-32768, min(32767, round(value * 32767))) for value in samples])
    if sys.byteorder == "big":
        values.byteswap()
    return values.tobytes()


# --- the models -------------------------------------------------------------------------

class StreamingEars:
    """A model that hears while the person talks."""

    def __init__(self, model: dict) -> None:
        import sherpa_onnx
        self._language = model.get("language") or ""
        self._recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
            encoder=model["encoder"], decoder=model["decoder"], joiner=model["joiner"], tokens=model["tokens"],
            num_threads=model["threads"])

    def begin(self):
        stream = self._recognizer.create_stream()
        if self._language:
            stream.set_option("language", self._language)
        return stream

    def take(self, stream, pcm: bytes, *, live: bool = True) -> str:
        stream.accept_waveform(16000, _floats(pcm))
        while self._recognizer.is_ready(stream):
            self._recognizer.decode_stream(stream)
        return self._recognizer.get_result(stream).strip()

    def finish(self, stream) -> str:
        stream.accept_waveform(16000, [0.0] * int(16000 * _TAIL_S))
        stream.input_finished()
        while self._recognizer.is_ready(stream):
            self._recognizer.decode_stream(stream)
        return self._recognizer.get_result(stream).strip()


class _Clip:
    """What one job has heard: sentences that are settled, and the sound since."""

    def __init__(self) -> None:
        self.settled: list[str] = []
        self.sound = bytearray()
        self.text, self.upto, self.cost = "", 0, 0.0


class WholeEars:
    """A model that hears a finished clip. It is far faster than speech, so while the person
    talks it hears the clip so far again every moment, and the words still appear live."""

    WINDOW_S = 25.0             # longer sound is heard in pieces cut at quiet places
    _EVERY_S = 0.6
    _SHARE = 4                  # at most a quarter of the time goes to words not yet final

    def __init__(self, model: dict) -> None:
        import sherpa_onnx
        self._moonshine = model["kind"] == "moonshine"
        if self._moonshine:
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_moonshine_v2(
                encoder=model["encoder"], decoder=model["decoder"], tokens=model["tokens"],
                num_threads=model["threads"])
        else:
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=model["encoder"], decoder=model["decoder"], joiner=model["joiner"], tokens=model["tokens"],
                num_threads=model["threads"], model_type="nemo_transducer")

    def begin(self) -> _Clip:
        return _Clip()

    def _words(self, pcm: bytes) -> str:
        stream = self._recognizer.create_stream()
        stream.accept_waveform(16000, _floats(pcm))
        self._recognizer.decode_stream(stream)
        text = stream.result.text.strip()
        if self._moonshine:
            text = text.removeprefix("1. ")                 # it sometimes begins a list by itself
        return text if any(c.isalnum() for c in text) else ""       # a hum can come out as notes

    def take(self, clip: _Clip, pcm: bytes, *, live: bool = True) -> str:
        clip.sound += pcm
        self._settle(clip)
        new = (len(clip.sound) - clip.upto) / 32000
        if live and new >= max(self._EVERY_S, self._SHARE * clip.cost):
            began = time.monotonic()
            clip.text, clip.upto = self._words(bytes(clip.sound)), len(clip.sound)
            clip.cost = time.monotonic() - began
        return " ".join(filter(None, [*clip.settled, clip.text]))

    def _settle(self, clip: _Clip) -> None:
        from service.linux.voice import audio
        while len(clip.sound) > self.WINDOW_S * 32000:
            at = audio.quiet_cut(bytes(clip.sound), self.WINDOW_S)
            clip.settled.append(self._words(bytes(clip.sound[:at])))
            del clip.sound[:at]
            clip.text, clip.upto = "", 0

    def finish(self, clip: _Clip) -> str:
        last = self._words(bytes(clip.sound)) if clip.sound else ""
        return " ".join(filter(None, [*clip.settled, last]))


class Kokoro:
    """English voices. Harbor says how each word sounds (g2p), so no phoneme library is used."""

    def __init__(self, model: dict) -> None:
        import sherpa_onnx
        self._runtime = sherpa_onnx
        self._lists = model["lexicons"]             # "us" and "gb" -> a word list's path
        self._english: dict = {}
        config = sherpa_onnx.OfflineTtsModelConfig(num_threads=model["threads"], provider="cpu")
        config.kokoro = sherpa_onnx.OfflineTtsKokoroModelConfig(
            model=model["model"], voices=model["voices"], tokens=model["tokens"])
        self._tts = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(model=config))
        self.rate = self._tts.sample_rate

    def say(self, sentence: str, voice: dict, speed: float) -> bytes:
        from service.linux.voice import g2p
        accent = "gb" if voice.get("accent") == "gb" else "us"
        if accent not in self._english:
            self._english = {accent: g2p.English(g2p.load(Path(self._lists[accent])), british=accent == "gb")}
        sounds = self._english[accent].sentence(sentence)
        if not any(sound in g2p.VOWELS for sound in sounds):
            return b""
        options = self._runtime.GenerationConfig()
        options.sid, options.speed = int(voice["sid"]), speed
        options.phoneme_codepoints = [[ord(sound) for sound in sounds]]
        return _pcm(self._tts.generate(sentence, options).samples)


BUILDERS = {"online": StreamingEars, "nemo": WholeEars, "moonshine": WholeEars, "kokoro": Kokoro}


# --- the conversation with Harbor -----------------------------------------------------------

class Worker:
    def __init__(self, source: BinaryIO, out: BinaryIO, builders: dict | None = None) -> None:
        self._source, self._out, self._builders = source, out, builders or BUILDERS
        self._frames: queue.Queue = queue.Queue()
        self._stopped = threading.Event()
        self._model = None

    def _pump(self) -> None:
        """Reads ahead, so a stop is seen while a sentence is being made."""
        try:
            while True:
                kind, body = read_frame(self._source)
                message = json.loads(body) if kind == b"J" else body
                if isinstance(message, dict) and message.get("op") == "stop":
                    self._stopped.set()
                self._frames.put(message)
        except (EOFError, OSError, ValueError):
            self._stopped.set()
            self._frames.put(None)

    def _say(self, **message) -> None:
        write_frame(self._out, b"J", json.dumps(message).encode())

    def run(self) -> None:
        threading.Thread(target=self._pump, name="voice-worker-input", daemon=True).start()
        while (message := self._frames.get()) is not None:
            if not isinstance(message, dict) or message.get("op") in ("stop", "end"):
                continue                                # left over from something already over
            self._stopped.clear()
            try:
                getattr(self, "_" + {"load": "load", "listen": "listen", "hear": "hear",
                                     "speak": "speak"}[message["op"]])(message)
            except Exception as error:  # noqa: BLE001 - reported; Harbor then starts a new worker
                self._say(error=type(error).__name__)

    def _load(self, message: dict) -> None:
        model = message["model"]
        self._model = self._builders[model["kind"]](model)
        self._say(ready=True, rate=getattr(self._model, "rate", 16000))

    def _listen(self, _message: dict) -> None:
        stream, shown = self._model.begin(), ""
        while True:
            frame = self._frames.get()
            if isinstance(frame, bytes):
                # Sound that queued up while the model worked is taken in one piece.
                sound = bytearray(frame)
                while not self._frames.empty() and isinstance(self._frames.queue[0], bytes):
                    sound += self._frames.get()
                text = self._model.take(stream, bytes(sound))
                if text and text != shown:
                    shown = text
                    self._say(partial=text)
            elif frame is None or frame.get("op") == "stop":
                self._say(end=True)
                return
            elif frame.get("op") == "end":
                self._say(final=self._model.finish(stream))
                return

    def _hear(self, _message: dict) -> None:
        sound = self._frames.get()
        stream = self._model.begin()
        self._model.take(stream, sound if isinstance(sound, bytes) else b"", live=False)
        self._say(final=self._model.finish(stream))

    def _speak(self, message: dict) -> None:
        for sentence in message["sentences"]:
            if self._stopped.is_set():
                break
            sound = self._model.say(sentence, message["voice"], float(message["speed"]))
            for at in range(0, len(sound), 48_000):
                write_frame(self._out, b"A", sound[at:at + 48_000])
        self._say(end=True)


def main() -> None:
    # The protocol keeps the real stdout; anything a library prints goes to stderr.
    out = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    Worker(sys.stdin.buffer, out).run()
