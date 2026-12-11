#!/usr/bin/env python3
"""Measure candidate speech models on this computer's CPU, for choosing Harbor's Linux voices.

Run by .github/workflows/linux-voice.yml, one job per model; it is not part of Harbor. Every sentence is invented and every recording is generated here by a speech model,
so a word error rate below compares recognisers on the same clean, synthetic speech. It says
nothing about how well one hears a real person in a real room.

Each measurement runs in a process of its own, so its peak memory is that model's alone.
Needs: sherpa-onnx. Models are pinned by SHA-256 and deleted after use.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import wave
from array import array
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from service.linux.voice import spoken, worker  # noqa: E402

_RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
ASR = {
    "nemotron-3.5-320ms": ("online", "sherpa-onnx-nemotron-3.5-asr-streaming-0.6b-320ms-int8-2026-06-11",
                           "5f311142337a5c161e92d49f7a3009d8607d3836f39d610bff5307c74d1d2c53"),
    "nemotron-3.5-560ms": ("online", "sherpa-onnx-nemotron-3.5-asr-streaming-0.6b-560ms-int8-2026-06-11",
                           "c6bf5e0df765f9d5b43bc9e0536d4b4b3e7d40bdf5ecf13e45f134c51c05ae3a"),
    "parakeet-unified-en-560ms": ("online", "sherpa-onnx-nemo-parakeet-unified-en-0.6b-int8-streaming-560ms",
                                  "dd2c2698f102eafbf0ee54bdfd7cd842ec00fa6cf2475cbbb048887f794ff52e"),
    "fastconformer-en-480ms": ("online", "sherpa-onnx-nemo-streaming-fast-conformer-transducer-en-480ms-int8",
                               "da93061cbf7b708b6b65976f70b29f519be29df750d8cdcabf98c65645930f13"),
    "parakeet-v3": ("nemo", "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8",
                    "1495e91b59d7fc53ddca91f3431758ec99f8fa253fdb0e1e851be0f72b14b0f9"),
    "parakeet-redux": ("nemo", "sherpa-onnx-nemo-parakeet-tdt-0.6b-redux-int8",
                       "6f76c0ff70de59cc4f23fa046a7449e6d7448ac6473496e923b2a65afe4dba32"),
    "parakeet-110m-en": ("nemo", "sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8",
                         "f628312e9fdf8686374cb01a69425c41732529d540860311f16f37cbc32cfe9b"),
    "moonshine-base-en": ("moonshine", "sherpa-onnx-moonshine-base-en-quantized-2026-02-27",
                          "43232c1d13013d37317163baec3135bd771a186a4356f28c889bab453bb0e891"),
    "moonshine-tiny-en": ("moonshine", "sherpa-onnx-moonshine-tiny-en-quantized-2026-02-27",
                          "9ec31b342d8fa3240c3b81b8f82e1cf7e3ac467c93ca5a999b741d5887164f8d"),
}
TTS = {
    "kokoro-int8": ("kokoro-int8-multi-lang-v1_0",
                    "72c347230107ef8a31098ec4d468a605244beef5f1ed00db97efa13518800653", "model.int8.onnx"),
    "kokoro-full": ("kokoro-multi-lang-v1_0",
                    "60703707bc05ccd48d60e1eb723f38b07d6e474795a0b6a588d7220400e0f7a4", "model.onnx"),
    "supertonic": ("sherpa-onnx-supertonic-3-tts-int8-2026-05-11",
                   "82fa96f91c4ef8abaae3a14a3f4153facf88bed821d1f7331cec2700f432c427", ""),
}
VOICES = (("michael", 16, "us"), ("heart", 3, "us"), ("emma", 21, "gb"), ("george", 26, "gb"))
SENTENCES = [
    "What is on my calendar tomorrow afternoon?",
    "Remind me to call the dentist at 2:30 PM on Friday.",
    "Move the design review to Thursday and tell everyone.",
    "Write a short email to my landlord about the broken heater.",
    "How much is 15% of $84.50?",
    "Add milk, eggs, bread and two onions to the shopping list.",
    "The train leaves at 9:05 from platform 12.",
    "Summarize the last three messages from my manager.",
    "Do I have any free time between lunch and 4 PM?",
    "Set a timer for 25 minutes.",
    "The quarterly report is due on December 18, 2026.",
    "Please book a table for six people near the station.",
    "Turn the volume down and pause the music.",
    "What did we decide about the budget last week?",
    "My flight lands at 6:40 in the morning, so wake me at 5.",
    "Open the folder with the tax documents from 2025.",
    "Is it going to rain this weekend in Chicago?",
    "She said the package weighs 3.5 kg and costs 42 euros to ship.",
    "Find the paper about coral reefs that I was reading yesterday.",
    "Reply that I agree, but ask for one more week.",
    "The password reset link expired before I could use it.",
    "Cancel my gym membership and confirm it in writing.",
    "We need four chairs, a projector and a long extension cord.",
    "Thanks, that is everything for today.",
]


def fetch(folder: Path, tag: str, name: str, digest: str) -> Path:
    target = folder / name
    if target.is_dir():
        return target
    archive = folder / f"{name}.tar.bz2"
    with urllib.request.urlopen(f"{_RELEASES}/{tag}/{name}.tar.bz2", timeout=120) as reply, archive.open("wb") as out:
        shutil.copyfileobj(reply, out, 1 << 20)
    with archive.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != digest:
            raise SystemExit(f"{name}: wrong SHA-256")
    with tarfile.open(archive) as tar:
        tar.extractall(folder, filter="data")
    archive.unlink()
    return target


def megabytes(folder: Path) -> float:
    """What Harbor would have to download: no samples, no GPL phoneme data, no Chinese dictionaries."""
    skip = ("test_wavs", "espeak-ng-data", "dict", "README", "LICENSE")
    return round(sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()
                     and not any(part.startswith(skip) for part in f.relative_to(folder).parts)
                     and f.suffix not in (".fst", ".wav")) / 1e6, 1)


def peak_mb() -> float:
    status = Path("/proc/self/status").read_text()
    return round(int(re.search(r"VmHWM:\s+(\d+)", status).group(1)) / 1024, 1)


def middle(values: list[float]) -> float:
    return round(sorted(values)[len(values) // 2], 2)


# --- one model in this process ------------------------------------------------------

class Supertonic:
    def __init__(self, folder: Path, threads: int) -> None:
        import sherpa_onnx as so
        self.runtime = so
        f = {p.name: str(p) for p in folder.iterdir()}
        config = so.OfflineTtsModelConfig(num_threads=threads, provider="cpu")
        config.supertonic = so.OfflineTtsSupertonicModelConfig(
            duration_predictor=f["duration_predictor.int8.onnx"], text_encoder=f["text_encoder.int8.onnx"],
            vector_estimator=f["vector_estimator.int8.onnx"], vocoder=f["vocoder.int8.onnx"],
            tts_json=f["tts.json"], unicode_indexer=f["unicode_indexer.bin"], voice_style=f["voice.bin"])
        self.tts = so.OfflineTts(so.OfflineTtsConfig(model=config))
        self.rate = self.tts.sample_rate

    def say(self, sentence: str, voice: dict, speed: float) -> bytes:
        options = self.runtime.GenerationConfig()
        options.sid, options.speed, options.num_steps = voice["sid"] % 2 * 6, speed, 5
        options.extra["lang"] = "en"
        return worker._pcm(self.tts.generate(sentence, options).samples)


def run_tts(name: str, folder: Path, threads: int, out: Path, few: bool) -> dict:
    began = time.perf_counter()
    if name == "supertonic":
        mouth = Supertonic(folder, threads)
    else:
        mouth = worker.Kokoro({
            "threads": threads, "model": str(folder / TTS[name][2]), "voices": str(folder / "voices.bin"),
            "tokens": str(folder / "tokens.txt"),
            "lexicons": {"us": str(folder / "lexicon-us-en.txt"), "gb": str(folder / "lexicon-gb-en.txt")}})
    load = time.perf_counter() - began
    spent, length = [], 0.0
    for voice, sid, accent in VOICES[:1] if few else VOICES:
        for i, text in enumerate(SENTENCES[:8] if few else SENTENCES):
            began = time.perf_counter()
            pcm = mouth.say(spoken.english(text), {"sid": sid, "accent": accent}, 1.0)
            spent.append(time.perf_counter() - began)
            if not pcm:
                raise SystemExit(f"{name}: nothing said for {text!r}")
            length += len(pcm) / 2 / mouth.rate
            if not few:
                with wave.open(str(out / f"{name}-{voice}-{i:02d}.wav"), "wb") as file:
                    file.setparams((1, 2, mouth.rate, 0, "NONE", ""))
                    file.writeframes(pcm)
    return {"load_s": round(load, 2), "rtf": round(sum(spent) / length, 3), "sentence_s": middle(spent),
            "peak_mb": peak_mb()}


def load_wav(path: Path) -> tuple[int, list[float]]:
    with wave.open(str(path)) as file:
        values = array("h")
        values.frombytes(file.readframes(file.getnframes()))
        return file.getframerate(), [v / 32768 for v in values]


def make_asr(kind: str, folder: Path, threads: int):
    f = {p.name: str(p) for p in folder.iterdir()}

    def pick(part: str) -> str:
        return next((path for name, path in sorted(f.items())
                     if part in name and name.endswith((".onnx", ".ort"))), "")
    model = {"kind": kind, "threads": threads, "tokens": f["tokens.txt"],
             "encoder": pick("encoder"), "decoder": pick("decoder"), "joiner": pick("joiner")}
    return worker.BUILDERS[kind](model)._recognizer


def hear(recognizer, online: bool, rate: int, samples: list[float]) -> tuple[str, float, float]:
    """(text, seconds of work, seconds of work left after the last sound)."""
    began = time.perf_counter()
    stream = recognizer.create_stream()
    if not online:
        stream.accept_waveform(rate, samples)
        recognizer.decode_stream(stream)
        spent = time.perf_counter() - began
        return stream.result.text.strip(), spent, spent
    for start in range(0, len(samples), rate // 10):
        stream.accept_waveform(rate, samples[start:start + rate // 10])
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
    last = time.perf_counter()
    stream.accept_waveform(rate, [0.0] * int(rate * worker._TAIL_S))
    stream.input_finished()
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)
    done = time.perf_counter()
    return recognizer.get_result(stream).strip(), done - began, done - last


def words(text: str) -> list[str]:
    text = re.sub(r"[^a-z' ]", " ", spoken.english(text).lower()).replace("'", "")
    return text.replace("o clock", "oclock").split()


def errors(said: list[str], heard: list[str]) -> int:
    row = list(range(len(heard) + 1))
    for i, a in enumerate(said, 1):
        before, row[0] = row[0], i
        for j, b in enumerate(heard, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (a != b))
    return row[-1]


def run_asr(name: str, folder: Path, threads: int, clips: Path, few: bool) -> dict:
    kind = ASR[name][0]
    online = kind == "online"
    began = time.perf_counter()
    recognizer = make_asr(kind, folder, threads)
    out: dict = {"load_s": round(time.perf_counter() - began, 2)}
    noise = random.Random(7)
    work = length = 0.0
    tails, misses = [], []
    files = sorted(clips.glob("*.wav"))
    files = [f for f in files if "michael" in f.name][:8] if few else files
    by_voice: dict[str, list[int]] = {}
    for condition in ("clean",) if few else ("clean", "noisy", "quiet"):
        wrong = total = 0
        # Every voice clean; one American and one British voice under the worse conditions.
        for path in files if condition == "clean" else [f for f in files if re.search("michael|emma", f.name)]:
            rate, samples = load_wav(path)
            if condition == "noisy":                        # 10 dB below the voice
                loud = math.sqrt(sum(v * v for v in samples) / len(samples)) * 10 ** (-10 / 20)
                samples = [v + noise.gauss(0, loud) for v in samples]
            elif condition == "quiet":
                samples = [round(v * 0.02 * 32768) / 32768 + noise.gauss(0, 1 / 32768) for v in samples]
            text, spent, tail = hear(recognizer, online, rate, samples)
            work, length = work + spent, length + len(samples) / rate
            tails.append(tail)
            said = words(SENTENCES[int(path.stem[-2:])])
            count = errors(said, words(text))
            wrong, total = wrong + count, total + len(said)
            if condition == "clean":
                entry = by_voice.setdefault(path.stem[:-3], [0, 0])
                entry[0], entry[1] = entry[0] + count, entry[1] + len(said)
                if count and len(misses) < 12:
                    misses.append([path.stem, SENTENCES[int(path.stem[-2:])], text])
        out[f"wer_{condition}"] = round(100 * wrong / total, 1)
    out.update(rtf=round(work / length, 3), wait_after_speech_s=middle(tails))
    if few:
        return out | {"peak_mb": peak_mb()}
    # What it makes of no speech at all.
    silent = {"silence": [0.0] * 96000, "hiss": [noise.gauss(0, 0.01) for _ in range(96000)],
              "hum": [0.05 * math.sin(2 * math.pi * 60 * i / 16000) for i in range(96000)]}
    out["invented"] = {k: text for k, v in silent.items() if (text := hear(recognizer, online, 16000, v)[0])}
    # A meeting window: sentences back to back, 25 s at a time.
    joined: list[float] = []
    for path in files:
        if "michael" in path.name:
            rate, samples = load_wav(path)
            joined += samples + [0.0] * (rate * 2 // 5)
    began = time.perf_counter()
    text = " ".join(hear(recognizer, online, rate, joined[i:i + 25 * rate])[0] for i in range(0, len(joined), 25 * rate))
    out["rtf_25s_windows"] = round((time.perf_counter() - began) / (len(joined) / rate), 3)
    said = words(" ".join(SENTENCES))
    out["wer_25s_windows"] = round(100 * errors(said, words(text)) / len(said), 1)
    out.update(peak_mb=peak_mb(), by_voice={k: round(100 * a / b, 1) for k, (a, b) in by_voice.items()}, misses=misses)
    return out


# --- one model, at two thread counts ------------------------------------------------------

def child(*argv: str) -> dict:
    try:
        done = subprocess.run([sys.executable, __file__, *argv], capture_output=True, text=True, timeout=1500)
        return json.loads(done.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        return {"failed": "not finished in 25 minutes"}
    except (IndexError, ValueError):
        return {"failed": (done.stderr or done.stdout)[-600:]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=[*TTS, *ASR])
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--clips", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--few", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    group, tag = ("tts", "tts-models") if args.name in TTS else ("asr", "asr-models")
    archive, digest = TTS[args.name][:2] if group == "tts" else ASR[args.name][1:]
    args.clips.mkdir(parents=True, exist_ok=True)
    if args.threads:
        run = run_tts if group == "tts" else run_asr
        print(json.dumps(run(args.name, args.work / archive, args.threads, args.clips, args.few)))
        return
    args.work.mkdir(parents=True, exist_ok=True)
    folder = fetch(args.work, tag, archive, digest)
    fixed = (args.name, "--work", str(args.work), "--clips", str(args.clips))
    speeds = {n: child(*fixed, "--threads", str(n), "--few") for n in (1, 2, 4)}
    best = min(speeds, key=lambda n: speeds[n].get("rtf", 99))
    result = {"name": args.name, "cpu": cpu_name(), "download_mb": megabytes(folder),
              "rtf_by_threads": {n: row.get("rtf", row.get("failed")) for n, row in speeds.items()},
              "threads": best, **child(*fixed, "--threads", str(best))}
    (args.work / f"{args.name}.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))


def cpu_name() -> str:
    match = re.search(r"model name\s*:\s*(.+)", Path("/proc/cpuinfo").read_text())
    return f"{match.group(1) if match else 'unknown CPU'}, {os.cpu_count()} threads"


if __name__ == "__main__":
    main()
