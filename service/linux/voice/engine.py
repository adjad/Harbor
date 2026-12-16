"""Runs the speech models in processes of their own (service/linux/voice/worker.py).

One process for hearing and one for speaking, each started on first use and ended after
IDLE_S without work: a speech model shares a 16 GB computer with the chat model, so it stays
only while it is being used. One job at a time per process; the next waits.

A process that fails or stops answering is killed and the job ends with VoiceFailed.
Nothing that was said or heard is logged.

On Linux each process runs in Harbor's sandbox (service/linux/sandbox.py, in whichever form
works here): it can read Python, Harbor's program and the model's own folder, write nothing
and reach no network. Where no form works it runs as it is, and `harbor doctor`, GET
/voice/state and the listening sign say so (NOT_SEALED, for each process): the person chose
to use their voice, and the process is given only sound and model files, never a key, a file
of theirs or a socket.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from service.linux.voice.worker import _HEAD, MAX_FRAME

log = logging.getLogger(__name__)

IDLE_S = 90.0
_LOAD_S = 60.0              # a cold 700 MB model from a slow disk
_REPLY_S = 45.0
_DRAIN_S = 8.0              # a stopped job may still be finishing one sentence
_ROOT = str(Path(__file__).resolve().parents[3])
_BOOT = ("import sys; sys.path.insert(0, %r); "
         "from service.linux.voice.worker import main; main()") % _ROOT


class VoiceFailed(Exception):
    """The speech process could not do it. Says what kind of error, never what was said."""


def threads() -> int:
    """Half the processor's threads, four at most. The other half of a pair adds nothing
    (measured: docs/linux/voice.md), and the chat model is using the same cores."""
    count = os.cpu_count() or 2
    return max(min(2, count), min(4, count // 2))


NOT_SEALED = {
    "hearing": ("The speech model that hears you runs without Harbor's sandbox on this computer, so it "
                "isn't sealed off from your files or the network. Installing the bubblewrap package may fix it."),
    "speaking": ("The voice that reads aloud runs without Harbor's sandbox on this computer, so it isn't "
                 "sealed off from your files or the network. Installing the bubblewrap package may fix it."),
}


def _model_folders(model: dict) -> list[str]:
    """The folders of every file the model names, which is all the process may read of Harbor's data."""
    found: list[str] = []

    def walk(value) -> None:
        if isinstance(value, dict):
            for each in value.values():
                walk(each)
        elif isinstance(value, str) and os.path.isabs(value):
            found.append(os.path.realpath(os.path.dirname(value)))
    walk(model)
    return list(dict.fromkeys(found))


REFUSED = "refused: the speech model is in a folder Harbor won't let it read"


def _launch(argv: list[str], model: dict) -> tuple[list[str], dict, bool]:
    """(the command line, what to hand it, whether it runs without the sandbox): on Linux
    `argv` in sandbox.speech, with no network and nothing to write; elsewhere, or where no
    sandbox works, `argv` itself. A model in a folder the sandbox won't show it (one that holds
    saved passwords or keys, or too wide) is never loaded, sandboxed or not: VoiceFailed.
    Proving the sandbox may take seconds: call it in a thread."""
    from service import hostplatform
    if not hostplatform.IS_LINUX:
        return argv, {}, False
    from service.linux import sandbox
    try:
        command = sandbox.speech(argv, read=_model_folders(model))
    except ValueError:
        log.warning("voice: a speech model was refused, because of the folder it is in")
        raise VoiceFailed(REFUSED) from None
    except sandbox.Unavailable:
        log.warning("voice: no sandbox works here, so a speech process runs without one")
        return argv, {}, True
    return command, command.given, False


_LOCALE = ("LANG", "LC_ALL", "LC_CTYPE")


def _environment() -> dict[str, str]:
    """What the worker needs, from the cleaned environment every Harbor helper starts from
    (proc.helper_env): the locale only. No keys, proxies, PYTHON* settings, session bus, home
    folder or display; it writes nothing, so it needs no TMPDIR either."""
    from service.linux.desktop import proc
    kept = {name: value for name, value in proc.helper_env().items() if name in _LOCALE and value}
    return {"PATH": "/usr/bin:/bin", "OMP_WAIT_POLICY": "PASSIVE"} | kept


class Job:
    """One exchange with a worker, from Engine.open()."""

    def __init__(self, process: asyncio.subprocess.Process, rate: int) -> None:
        self._process, self.rate = process, rate
        self.over = False

    async def send(self, message: dict) -> None:
        await self._write(b"J", json.dumps(message).encode())

    async def sound(self, pcm: bytes) -> None:
        await self._write(b"A", pcm)

    async def _write(self, kind: bytes, body: bytes) -> None:
        try:
            self._process.stdin.write(_HEAD.pack(kind, len(body)) + body)
            await self._process.stdin.drain()
        except (OSError, RuntimeError):
            raise VoiceFailed("ended") from None

    async def read(self, timeout: float = _REPLY_S) -> dict | bytes:
        """The next answer: an object, or sound. VoiceFailed on an error or the process's end."""
        out = self._process.stdout
        try:
            async with asyncio.timeout(timeout):
                kind, size = _HEAD.unpack(await out.readexactly(_HEAD.size))
                if size > MAX_FRAME:
                    raise VoiceFailed("frame")
                body = await out.readexactly(size)
        except (asyncio.IncompleteReadError, TimeoutError, OSError) as error:
            raise VoiceFailed(type(error).__name__) from None
        if kind != b"J":
            return body
        message = json.loads(body)
        if "error" in message:
            raise VoiceFailed(str(message["error"]))
        self.over = self.over or "final" in message or "end" in message
        return message


class Engine:
    def __init__(self, name: str, *, command: list[str] | None = None, idle_s: float = IDLE_S) -> None:
        self.name, self.idle_s = name, idle_s
        self._given_command = command is not None      # a test's stand-in runs as it is
        self.bare = False           # the process now running, or the last one, runs without the sandbox
        self._command = command or [sys.executable, "-I", "-B", "-c", _BOOT]
        self._process: asyncio.subprocess.Process | None = None
        self._model: dict | None = None
        self._rate = 16000
        self._lock = asyncio.Lock()
        self._waiting = 0
        self._timer: asyncio.TimerHandle | None = None
        self._stopping: asyncio.Task | None = None
        self._closing: set[asyncio.Task] = set()

    def unsealed(self) -> str:
        """NOT_SEALED's sentence for this process when it runs, or would run, without the
        sandbox, else "". From what is already known: it never waits."""
        from service import hostplatform
        if not hostplatform.IS_LINUX:
            return ""
        from service.linux import sandbox
        return NOT_SEALED.get(self.name, "") if self.bare or sandbox.known()[0] == "missing" else ""

    @property
    def loaded(self) -> bool:
        return self._process is not None and self._process.returncode is None and self._model is not None

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    async def warm(self, model: dict) -> None:
        """Load the model now, so the next job starts at once."""
        async with self._turn():
            await self._ready(model)

    @asynccontextmanager
    async def open(self, model: dict) -> AsyncIterator[Job]:
        """The worker with `model` loaded, for one job. Leaving early stops the job."""
        async with self._turn():
            await self._ready(model)
            job = Job(self._process, self._rate)
            try:
                yield job
            except VoiceFailed:
                await self._end()
                raise
            finally:
                if self._process is not None and not job.over:
                    self._stopping = asyncio.create_task(self._stop(job))
                    await asyncio.shield(self._stopping)

    @asynccontextmanager
    async def _turn(self) -> AsyncIterator[None]:
        self._waiting += 1
        try:
            await self._lock.acquire()
        except BaseException:
            self._waiting -= 1
            raise
        try:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            yield
        finally:
            # Cancelled twice (a closed web request does that), the job may still be stopping:
            # the next one waits for it, or both would read the same answers.
            if self._stopping is not None and not self._stopping.done():
                self._stopping.add_done_callback(lambda _done: self._turn_over())
            else:
                self._turn_over()

    def _turn_over(self) -> None:
        self._stopping = None
        self._lock.release()
        self._waiting -= 1
        if self._process is not None and not self._waiting:
            self._timer = asyncio.get_running_loop().call_later(self.idle_s, self._idle)

    def _idle(self) -> None:
        self._timer = None
        if not self._waiting:
            task = asyncio.get_running_loop().create_task(self.close())
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    async def close(self) -> None:
        """End the process and free its memory, after the job it is doing."""
        async with self._lock:
            await self._end()

    async def _ready(self, model: dict) -> None:
        if self.loaded and self._model == model:
            return
        await self._end()
        if self._given_command:
            command, given = self._command, {}
        else:
            command, given, self.bare = await asyncio.to_thread(_launch, self._command, model)
        try:
            self._process = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, env=_environment(), cwd="/", **given)
        except OSError as error:
            raise VoiceFailed(type(error).__name__) from None
        job = Job(self._process, 0)
        try:
            await job.send({"op": "load", "model": model})
            answer = await job.read(_LOAD_S)
        except BaseException:
            await self._end()
            if given:
                from service.linux import sandbox
                sandbox.settle(command)     # a sandbox that ran nothing is proven again
            raise
        self._rate, self._model = int(answer.get("rate") or 16000), model
        log.info("voice: %s model loaded", self.name)

    async def _stop(self, job: Job) -> None:
        try:
            await job.send({"op": "stop"})
            async with asyncio.timeout(_DRAIN_S):
                while not job.over:
                    await job.read(_DRAIN_S)
        except (VoiceFailed, TimeoutError):
            await self._end()

    async def _end(self) -> None:
        process, self._process, self._model = self._process, None, None
        if process is None:
            return
        try:
            if process.returncode is None:
                process.kill()
        except ProcessLookupError:
            pass
        await asyncio.shield(process.wait())


ears = Engine("hearing")
mouth = Engine("speaking")


def unsealed() -> dict[str, str]:
    """For each process, NOT_SEALED's sentence when it isn't in the sandbox, else ""."""
    return {"hearing": ears.unsealed(), "speaking": mouth.unsealed()}
