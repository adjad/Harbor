#!/usr/bin/env python3
"""Measure candidate speech models on this computer's CPU, for choosing Harbor's Linux voices.

Run by hand or by the "bench" job of .github/workflows/linux-voice.yml; it is not part of
Harbor. Every sentence is invented and every recording is generated here by a speech model,
so a word error rate below compares recognisers on the same clean, synthetic speech. It says
nothing about how well one hears a real person in a real room.

Each measurement runs in a process of its own, so its peak memory is that model's alone.
Needs: sherpa-onnx and numpy. Models are pinned by SHA-256 and deleted after use.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from service.linux.voice import spoken  # noqa: E402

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
    "kokoro": ("kokoro-int8-multi-lang-v1_0",
               "72c347230107ef8a31098ec4d468a605244beef5f1ed00db97efa13518800653", (16, 21, 3)),
    "supertonic": ("sherpa-onnx-supertonic-3-tts-int8-2026-05-11",
                   "82fa96f91c4ef8abaae3a14a3f4153facf88bed821d1f7331cec2700f432c427", (0, 6)),
    "kitten": ("kitten-mini-en-v0_8",
               "518f9b130320f690d5b5476df77bde4215fca67773cda16710318e5081234b9d", (0, 1)),
}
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


# --- one model in this process ------------------------------------------------------

def make_tts(kind: str, folder: Path, threads: int):
    import sherpa_onnx as so
    f = {p.name: str(p) for p in folder.iterdir()}
    model = so.OfflineTtsModelConfig(num_threads=threads, provider="cpu")
    if kind == "kokoro":
        model.kokoro = so.OfflineTtsKokoroModelConfig(
            model=f["model.int8.onnx"], voices=f["voices.bin"], tokens=f["tokens.txt"],
            lexicon=f["lexicon-us-en.txt"])
    elif kind == "supertonic":
        model.supertonic = so.OfflineTtsSupertonicModelConfig(
            duration_predictor=f["duration_predictor.int8.onnx"], text_encoder=f["text_encoder.int8.onnx"],
            vector_estimator=f["vector_estimator.int8.onnx"], vocoder=f["vocoder.int8.onnx"],
            tts_json=f["tts.json"], unicode_indexer=f["unicode_indexer.bin"], voice_style=f["voice.bin"])
    else:
        onnx = next(path for name, path in f.items() if name.endswith(".onnx"))
        lexicon = next((path for name, path in f.items() if name.startswith("lexicon")), "")
        model.kitten = so.OfflineTtsKittenModelConfig(
            model=onnx, voices=f["voices.bin"], tokens=f["tokens.txt"], lexicon=lexicon)
    return so.OfflineTts(so.OfflineTtsConfig(model=model))


def run_tts(kind: str, folder: Path, threads: int, out: Path) -> dict:
    import numpy as np
    import sherpa_onnx as so
    began = time.perf_counter()
    tts = make_tts(kind, folder, threads)
    load = time.perf_counter() - began
    took = heard = 0.0
    first = []
    for sid in TTS[kind][2]:
        for i, text in enumerate(SENTENCES):
            config = so.GenerationConfig()
            config.sid, config.speed = sid, 1.0
            if kind == "supertonic":
                config.num_steps = 8
                config.extra["lang"] = "en"
            began = time.perf_counter()
            audio = tts.generate(spoken.english(text), config)
            spent = time.perf_counter() - began
            samples = np.asarray(audio.samples, dtype=np.float32)
            if not len(samples):
                raise SystemExit(f"{kind}: nothing said for {text!r}")
            took += spent
            heard += len(samples) / audio.sample_rate
            first.append(spent)
            save(out / f"{kind}-{sid}-{i:02d}.wav", resample(samples, audio.sample_rate))
    return {"load_s": round(load, 2), "rtf": round(took / heard, 3), "sentence_s": round(sorted(first)[len(first) // 2], 2),
            "peak_mb": peak_mb()}


def resample(samples, rate: int):
    """To 16 kHz by cutting the spectrum: exact for these short clips."""
    import numpy as np
    size = int(len(samples) * 16000 / rate)
    spectrum = np.fft.rfft(samples)[:size // 2 + 1]
    return np.fft.irfft(spectrum, size) * (size / len(samples))


def save(path: Path, samples) -> None:
    import numpy as np
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(16000)
        file.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


def load_wav(path: Path):
    import numpy as np
    with wave.open(str(path)) as file:
        return np.frombuffer(file.readframes(file.getnframes()), "<i2").astype(np.float32) / 32768


def make_asr(kind: str, folder: Path, threads: int):
    import sherpa_onnx as so
    f = {p.name: str(p) for p in folder.iterdir()}

    def pick(part: str) -> str:
        return next(path for name, path in sorted(f.items()) if part in name and name.endswith((".onnx", ".ort")))
    if kind == "moonshine":
        return so.OfflineRecognizer.from_moonshine_v2(
            encoder=pick("encoder"), decoder=pick("decoder"), tokens=f["tokens.txt"], num_threads=threads)
    parts = dict(encoder=pick("encoder"), decoder=pick("decoder"), joiner=pick("joiner"), tokens=f["tokens.txt"],
                 num_threads=threads)
    if kind == "online":
        return so.OnlineRecognizer.from_transducer(**parts)
    return so.OfflineRecognizer.from_transducer(**parts, model_type="nemo_transducer")


def hear(recognizer, online: bool, samples) -> tuple[str, float, float]:
    """(text, seconds of work, seconds of work left after the last sound)."""
    import numpy as np
    began = time.perf_counter()
    stream = recognizer.create_stream()
    if not online:
        stream.accept_waveform(16000, samples)
        recognizer.decode_stream(stream)
        spent = time.perf_counter() - began
        return stream.result.text.strip(), spent, spent
    for start in range(0, len(samples), 1600):
        stream.accept_waveform(16000, samples[start:start + 1600])
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
    last = time.perf_counter()
    stream.accept_waveform(16000, np.zeros(16000, dtype=np.float32))     # the model looks ahead of the last word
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


def run_asr(name: str, folder: Path, threads: int, clips: Path) -> dict:
    import numpy as np
    kind = ASR[name][0]
    online = kind == "online"
    began = time.perf_counter()
    recognizer = make_asr(kind, folder, threads)
    load = time.perf_counter() - began
    rng = np.random.default_rng(7)
    out: dict = {"load_s": round(load, 2)}
    took = length = 0.0
    tails, misses = [], []
    by_voice: dict[str, list[int]] = {}
    for condition in ("clean", "noisy", "quiet"):
        wrong = total = 0
        for path in sorted(clips.glob("*.wav")):
            samples = load_wav(path)
            level = float(np.sqrt(np.mean(samples ** 2)))
            if condition == "noisy":                        # 10 dB below the voice
                samples = samples + rng.normal(0, level * 10 ** (-10 / 20), len(samples))
            elif condition == "quiet":
                samples = np.round(samples * 0.02 * 32768) / 32768 + rng.normal(0, 1 / 32768, len(samples))
            samples = samples.astype(np.float32)
            text, spent, tail = hear(recognizer, online, samples)
            took, length = took + spent, length + len(samples) / 16000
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
    # What it makes of no speech at all.
    silent = {"silence": np.zeros(16000 * 6, np.float32),
              "hiss": rng.normal(0, 0.01, 16000 * 6).astype(np.float32),
              "hum": (0.05 * np.sin(2 * np.pi * 60 * np.arange(16000 * 6) / 16000)).astype(np.float32)}
    out["invented"] = {k: text for k, v in silent.items() if (text := hear(recognizer, online, v)[0])}
    # A meeting window: sentences back to back, 25 s at a time.
    joined = np.concatenate([np.concatenate([load_wav(p), np.zeros(6400, np.float32)])
                             for p in sorted(clips.glob("kokoro-16-*.wav"))])
    began = time.perf_counter()
    text = " ".join(hear(recognizer, online, joined[i:i + 400000])[0] for i in range(0, len(joined), 400000))
    out["rtf_25s_windows"] = round((time.perf_counter() - began) / (len(joined) / 16000), 3)
    said = words(" ".join(SENTENCES))
    out["wer_25s_windows"] = round(100 * errors(said, words(text)) / len(said), 1)
    out.update(rtf=round(took / length, 3), wait_after_speech_s=round(sorted(tails)[len(tails) // 2], 2),
               peak_mb=peak_mb(), by_voice={k: round(100 * a / b, 1) for k, (a, b) in by_voice.items()}, misses=misses)
    return out


# --- all of them ----------------------------------------------------------------------

def child(*argv: str) -> dict:
    done = subprocess.run([sys.executable, __file__, *argv], capture_output=True, text=True, timeout=1800)
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"failed": (done.stderr or done.stdout)[-600:]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=Path("voice-bench"))
    parser.add_argument("--threads", type=int, default=min(4, os.cpu_count() or 2))
    parser.add_argument("--only", nargs="*", default=[])
    parser.add_argument("--one", nargs=2, metavar=("KIND", "NAME"), help=argparse.SUPPRESS)
    parser.add_argument("--folder", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    clips = args.work / "clips"
    clips.mkdir(parents=True, exist_ok=True)
    if args.one:
        kind, name = args.one
        run = run_tts if kind == "tts" else run_asr
        print(json.dumps(run(name, args.folder, args.threads, clips)))
        return
    results: dict = {"cpu": cpu_name(), "threads": args.threads, "tts": {}, "asr": {}}
    for group, tag, table in (("tts", "tts-models", TTS), ("asr", "asr-models", ASR)):
        for name, entry in table.items():
            if group == "asr" and args.only and name not in args.only:
                continue
            archive, digest = entry[:2] if group == "tts" else entry[1:]
            folder = fetch(args.work, tag, archive, digest)
            row = {"download_mb": megabytes(folder), "files": sorted(p.name for p in folder.iterdir())}
            row.update(child("--one", group, name, "--folder", str(folder), "--work", str(args.work),
                             "--threads", str(args.threads)))
            results[group][name] = row
            print(name, json.dumps(row), flush=True)
            shutil.rmtree(folder)
    (args.work / "results.json").write_text(json.dumps(results, indent=1))
    (args.work / "results.md").write_text(table_of(results))


def cpu_name() -> str:
    match = re.search(r"model name\s*:\s*(.+)", Path("/proc/cpuinfo").read_text())
    return f"{match.group(1) if match else 'unknown CPU'}, {os.cpu_count()} threads"


def table_of(results: dict) -> str:
    lines = [f"CPU: {results['cpu']}; {results['threads']} threads used. Generated speech only.", ""]
    for group, columns in (
            ("tts", ("download_mb", "load_s", "rtf", "sentence_s", "peak_mb")),
            ("asr", ("download_mb", "load_s", "rtf", "wait_after_speech_s", "peak_mb", "wer_clean", "wer_noisy",
                     "wer_quiet", "rtf_25s_windows", "wer_25s_windows", "by_voice", "invented"))):
        lines += [f"| {group} | " + " | ".join(columns) + " |", "|---" * (len(columns) + 1) + "|"]
        for name, row in results[group].items():
            cells = [str(row.get(c, "-")) for c in columns] if "failed" not in row else ["failed"]
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
