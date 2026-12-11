"""Does a device give right answers, and how fast is it with the real model?

Two steps, because neither is enough alone:

1. `check`: a 19 MB story model answers a fixed prompt. A broken driver crashes here or
   writes nonsense, before gigabytes are downloaded for it. Its speed says nothing: a
   model that small is quickest on any processor.
2. `measure`: the real model reads a page of text and answers from it. This gives the
   speeds Harbor chooses by and sizes its time limits with.
"""
from __future__ import annotations

import re
import signal
import subprocess
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from .choose import Speed
from .process import Child, EngineStartError

CHECK_START_TIMEOUT = 120       # includes the driver's first shader compilation
MEASURE_START_TIMEOUT = 600
CHECK_PROMPT = "Once upon a time"
# What the story model writes next on every correct device (greedy, so it never varies).
CHECK_EXPECTED = ("little girl named Lily", "there was a little")

_PAGE = ("The harbour office keeps a short record of each boat. The Marigold is a blue fishing boat "
         "that belongs to Petra and leaves at six. The Osprey is a white ferry that carries forty people "
         "across the bay twice a day. The Tern is a small grey rowing boat kept behind the shed. ")
MEASURE_PROMPT = _PAGE * 9 + "\n\nQuestion: what colour is the boat called the Marigold? Answer in a full sentence."
MEASURE_EXPECTED = "blue"
MEASURE_TOKENS = 48
_FULL = re.compile(r"OutOf(?:Device|Host)Memory|out of (?:device |host )?memory|failed to allocate", re.I)
ASK_TIMEOUT = 900.0             # without a sign of life: the slowest processors read for minutes
# The same for a graphics device the person is waiting for. It includes compiling shaders.
FIRST_ANSWER_TIMEOUT = 180.0


@dataclass(frozen=True)
class Result:
    ok: bool
    reason: str = ""
    speed: Speed | None = None
    start_s: float = 0.0
    # The device's own doing (wrong answers, a crash, a hang), so it isn't used again until
    # its driver changes. Anything else, such as a card that is full just now, may pass later.
    fault: bool = False


def crashed(status: int | None, log: Path | None = None) -> bool:
    """Whether the device's driver ended the engine. Being ended for memory, or by us, is
    not that, and neither is an engine that gave up because the card was full."""
    if status is None or status >= 0 or -status in (signal.SIGKILL, signal.SIGTERM):
        return False
    try:
        return not _FULL.search(log.read_text(errors="replace")[-20_000:]) if log else True
    except OSError:
        return True


def _stopped(child: Child, error: Exception) -> Result:
    if isinstance(error, httpx.TimeoutException):
        return Result(False, "It stopped answering in a test.", fault=True)
    if not isinstance(error, httpx.TransportError):
        return Result(False, "It didn't answer a test properly.")
    try:
        status = child.process.wait(5)          # its connection closes a moment before it ends
    except subprocess.TimeoutExpired:
        status = None
    return Result(False, "It stopped during a test.", fault=crashed(status, child.log))


def check(start: Callable[[], Child], cancelled: Callable[[], bool] = lambda: False) -> Result:
    child = None
    try:
        child = start()
        seconds = child.wait_ready(CHECK_START_TIMEOUT, cancelled)
        with stopped_when(cancelled, child), child.client(120.0) as client:
            answer = client.post("/completion", json={"prompt": CHECK_PROMPT, "n_predict": 24, "temperature": 0,
                                                      "cache_prompt": False})
        answer.raise_for_status()
        text = str(answer.json().get("content", ""))
        if not any(expected in text for expected in CHECK_EXPECTED):
            return Result(False, "It gave wrong answers in a test.", start_s=seconds, fault=True)
        return Result(True, start_s=seconds)
    except EngineStartError as error:
        return Result(False, str(error), fault=crashed(error.status, error.log))
    except (httpx.HTTPError, ValueError) as error:
        return _stopped(child, error)
    finally:
        if child is not None:
            child.stop()


def ask(child: Child, *, cancelled: Callable[[], bool] = lambda: False, timeout: float = ASK_TIMEOUT) -> Result:
    """One measured question to a running engine, with its prompt cache off."""
    try:
        with child.client(timeout) as client:
            # Streamed, so that a question from the person can cut this short.
            read = write = 0.0
            words: list[str] = []
            body = {"messages": [{"role": "user", "content": MEASURE_PROMPT}], "max_tokens": MEASURE_TOKENS,
                    "temperature": 0, "stream": True, "cache_prompt": False, "timings_per_token": True,
                    "chat_template_kwargs": {"enable_thinking": False}}
            with client.stream("POST", "/v1/chat/completions", json=body) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if cancelled():
                        return Result(False, "Cancelled.")
                    if not line.startswith("data: {"):
                        continue
                    part = httpx.Response(200, content=line[6:]).json()
                    for choice in part.get("choices") or ():
                        words.append((choice.get("delta") or {}).get("content") or "")
                    timings = part.get("timings") or {}
                    read = float(timings.get("prompt_per_second") or read)
                    write = float(timings.get("predicted_per_second") or write)
    except (httpx.HTTPError, ValueError, TypeError) as error:
        return _stopped(child, error)
    if MEASURE_EXPECTED not in "".join(words).lower():
        return Result(False, "It gave wrong answers in a test.", fault=True)
    if read <= 0 or write <= 0:
        return Result(False, "It didn't report its speed.")
    return Result(True, speed=Speed(round(read, 1), round(write, 1)))


@contextmanager
def stopped_when(cancelled: Callable[[], bool], child: Child):
    """End the child as soon as `cancelled`: while it reads a prompt it sends nothing, so
    the question that cancels would otherwise wait for the whole page."""
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.1):
            if cancelled():
                child.process.terminate()
                if not done.wait(2.0):
                    child.process.kill()        # stuck: it would keep the question waiting
                return
    watcher = threading.Thread(target=watch, name="engine-measure-watch", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()


def measure(start: Callable[[], Child], *, warm_up: bool,
            cancelled: Callable[[], bool] = lambda: False) -> Result:
    """Start the real model on one device, ask, stop. `warm_up`: ask once first, so that
    compiling shaders (graphics devices, first run only) is not counted as speed."""
    child = None
    try:
        child = start()
        seconds = child.wait_ready(MEASURE_START_TIMEOUT, cancelled)
        with stopped_when(cancelled, child):
            result = ask(child, cancelled=cancelled)
            if warm_up and result.ok:
                result = ask(child, cancelled=cancelled)
        return Result(result.ok, result.reason, result.speed, seconds, result.fault)
    except EngineStartError as error:
        return Result(False, str(error), fault=crashed(error.status, error.log))
    finally:
        if child is not None:
            child.stop()


def check_arguments(model_path: Path, device) -> list[str]:
    return ["--model", str(model_path), "--device", device.id, "--gpu-layers", "0" if device.id == "none" else "all",
            "--ctx-size", "256", "--parallel", "1"]
