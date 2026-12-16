"""One llama-server child on a private Unix socket.

The socket is in a 0700 folder and made under umask 077, the key is in a 0600 file and
never on a command line, and the child gets a fresh environment: llama-server reads
LLAMA_ARG_* variables, which could otherwise rebind it or replace the key.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import resource
import secrets
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from queue import SimpleQueue
from typing import Callable

import httpx

log = logging.getLogger(__name__)

STOP_TIMEOUT = 8.0
KILL_TIMEOUT = 5.0      # a process stuck inside a graphics driver can outlast even a kill
MAX_THREADS = 8
_PR_SET_PDEATHSIG = 1


class EngineStartError(RuntimeError):
    """The child ended, or never became ready. `status` is its exit status, if it ended."""

    def __init__(self, message: str, *, status: int | None = None, log: Path | None = None):
        super().__init__(message)
        self.status, self.log = status, log


class StillThere(EngineStartError):
    """An engine that even a kill didn't end, so its memory is still taken."""

    def __init__(self):
        super().__init__("An earlier run of Harbor's engine is stuck and can't be ended, so its memory is still "
                         "in use. Restart the computer, then try again.")


# Engines that outlasted a kill: (name, whether it is still there).
_unended: list[tuple[str, Callable[[], bool]]] = []
_unended_lock = threading.Lock()


def _note_unended(name: str, there: Callable[[], bool]) -> None:
    log.warning("an engine (%s) could not be ended", name)
    with _unended_lock:
        _unended.append((name, there))


def unended(name: str) -> bool:
    with _unended_lock:
        _unended[:] = [(held, there) for held, there in _unended if there()]
        return any(held == name for held, _ in _unended)


def engine_environment(environ=os.environ) -> dict:
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    # What the graphics drivers read: where their caches go, which driver or card to use.
    for name in ("HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "VK_ICD_FILENAMES", "VK_DRIVER_FILES",
                 "GGML_VK_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES", "MESA_SHADER_CACHE_DIR"):
        if environ.get(name):
            env[name] = environ[name]
    return env


def physical_cores(cpuinfo: str | None = None) -> int:
    """Physical cores, at most MAX_THREADS: two threads on one core slow llama.cpp down."""
    if cpuinfo is None:
        try:
            cpuinfo = Path("/proc/cpuinfo").read_text(errors="replace")
        except OSError:
            cpuinfo = ""
    cores, package = set(), "0"
    for line in cpuinfo.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "physical id":
            package = value.strip()
        elif key.strip() == "core id":
            cores.add((package, value.strip()))
    return max(1, min(MAX_THREADS, len(cores) or os.cpu_count() or 1))


# -- starting ----------------------------------------------------------------------------------

class _Spawner:
    """Starts every child from one thread that lives as long as the service.

    PR_SET_PDEATHSIG (the child ends if the service is killed outright) fires when the
    *thread* that started the child ends, so a worker thread must not start one."""

    def __init__(self):
        self._jobs: SimpleQueue = SimpleQueue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def __call__(self, **kwargs) -> subprocess.Popen:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="engine-spawner", daemon=True)
                self._thread.start()
        answer: SimpleQueue = SimpleQueue()
        self._jobs.put((kwargs, answer))
        child, error = answer.get()
        if error is not None:
            raise error
        return child

    def _run(self) -> None:
        while True:
            kwargs, answer = self._jobs.get()
            try:
                answer.put((subprocess.Popen(**kwargs), None))
            except BaseException as error:  # noqa: BLE001 - handed to the caller
                answer.put((None, error))


_spawn = _Spawner()


def _child_hook():
    # Loaded before the fork, so the child only makes calls.
    prctl = ctypes.CDLL(None, use_errno=True).prctl if sys.platform.startswith("linux") else None
    parent = os.getpid()
    # No core file: it would hold the conversation. 1 and not 0, because Linux hands a core to
    # a crash reporter (systemd-coredump, apport) even at 0, and only 1 stops that too; no file
    # fits in one byte.
    core = min(1, most) if (most := resource.getrlimit(resource.RLIMIT_CORE)[1]) >= 0 else 1

    def hook() -> None:
        os.umask(0o077)
        resource.setrlimit(resource.RLIMIT_CORE, (core, core))
        if prctl is not None:
            prctl(_PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
            if os.getppid() != parent:
                os._exit(1)
    return hook


def write_private(path: Path, value: str) -> None:
    """Replace `path` with a new 0600 file, never through a link."""
    part = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "w") as sink:
            sink.write(value)
        os.replace(part, path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _open_log(path: Path):
    """A fresh log per start; the one before is kept as <name>.1."""
    if path.exists():
        os.replace(path, path.with_name(path.name + ".1"))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    return os.fdopen(fd, "wb", buffering=0)


def start_time(pid: int, proc: Path = Path("/proc")) -> str:
    """When `pid` started, in clock ticks since boot: with the pid it names one process.
    Empty when there is none, or only the entry of one that has ended."""
    try:
        # The command name, in parentheses, can hold spaces and parentheses.
        fields = (proc / str(pid) / "stat").read_text().rpartition(")")[2].split()
        return "" if fields[0] in ("Z", "X") else fields[19]
    except (OSError, IndexError):
        return ""


class Child:
    """A running llama-server. `arguments` is everything but the binary, socket and key."""

    def __init__(self, server: Path, arguments: list[str], *, name: str, socket: Path, log: Path,
                 label: str = "", spawn: Callable[..., subprocess.Popen] = None):
        self.name, self.socket, self.log, self.label = name, socket, log, label
        self.server = Path(server)
        self.key = secrets.token_hex(32)
        self.key_file = socket.with_suffix(".key")
        socket.unlink(missing_ok=True)      # a file left by an earlier engine blocks the bind
        write_private(self.key_file, self.key + "\n")
        command = [str(server), *arguments, "--host", str(socket), "--api-key-file", str(self.key_file),
                   "--no-webui", "--offline"]
        sink = _open_log(log)
        try:
            self.process = (spawn or _spawn)(
                args=command, stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT,
                env=engine_environment(), close_fds=True, start_new_session=True, preexec_fn=_child_hook())
        except OSError as error:
            raise EngineStartError(f"Harbor's engine couldn't start ({error.strerror or error}).", log=log) from None
        finally:
            sink.close()
        self.pid = self.process.pid
        self.started = start_time(self.pid)
        try:
            write_private(self.record, json.dumps({"pid": self.pid, "started": self.started,
                                                   "server": str(self.server)}))
        except BaseException:
            self.stop(0)
            raise
        try:
            # If memory runs out, the kernel should end the model before the person's programs.
            Path(f"/proc/{self.pid}/oom_score_adj").write_text("200")
        except OSError:
            pass

    @property
    def record(self) -> Path:
        return self.socket.with_suffix(".pid")

    def alive(self) -> bool:
        return self.process.poll() is None

    def client(self, timeout: float = 600.0) -> httpx.Client:
        """For Harbor's own checks; questions go through the service's checked transport."""
        return httpx.Client(transport=httpx.HTTPTransport(uds=str(self.socket)), base_url="http://engine",
                            timeout=httpx.Timeout(timeout, connect=5.0), trust_env=False,
                            headers={"Authorization": f"Bearer {self.key}"})

    def wait_ready(self, timeout: float, cancelled: Callable[[], bool] = lambda: False) -> float:
        """Seconds until it answered. Raises EngineStartError, with the child stopped."""
        began = time.monotonic()
        with self.client(5.0) as client:
            while True:
                if not self.alive():
                    raise EngineStartError(f"Harbor's engine stopped while starting ({self.how_it_ended()}).",
                                           status=self.process.returncode, log=self.log)
                try:
                    if client.get("/health").status_code == 200 and self.alive():
                        return time.monotonic() - began
                except httpx.HTTPError:
                    pass
                if cancelled():
                    self.stop()
                    raise EngineStartError("Cancelled.", log=self.log)
                if time.monotonic() - began > timeout:
                    self.stop()
                    raise EngineStartError(f"Harbor's engine wasn't ready after {int(timeout)} seconds.", log=self.log)
                time.sleep(0.1)

    def hung(self, limit: float, cancelled: Callable[[], bool] = lambda: False) -> bool:
        """Whether the engine has made no progress for `limit` seconds with a question in
        hand. Being answered is not enough: llama-server answers /slots from another thread
        while the model runs, so only the counters tell a slow step from a stuck one."""
        before, since = None, time.monotonic()
        with self.client(min(10.0, limit)) as client:
            while self.alive() and not cancelled():
                try:
                    reply = client.get("/slots")
                    if reply.status_code != 200:
                        return False
                    now = [(slot.get("id_task"), slot.get("n_prompt_tokens"), slot.get("n_prompt_tokens_processed"),
                            [part.get("n_decoded") for part in slot.get("next_token") or ()])
                           for slot in reply.json() if slot.get("is_processing")]
                    if not now:
                        return False
                    if now != before:
                        before, since = now, time.monotonic()
                except (httpx.HTTPError, ValueError, AttributeError, TypeError):
                    pass
                if time.monotonic() - since >= limit:
                    return True
                time.sleep(min(1.0, limit / 4))
        return False

    def how_it_ended(self) -> str:
        code = self.process.returncode
        if code is None:
            return "still running"
        if code >= 0:
            return f"exit code {code}"
        if code == -signal.SIGKILL:
            return "the computer probably ran out of memory"
        if code == -signal.SIGILL:
            # Each processor gets the engine's code for what it supports (libggml-cpu-*.so, from
            # plain x86-64 up); this means a part of it used an instruction this one lacks.
            return "this processor lacks an instruction the engine used"
        try:
            return f"signal {signal.Signals(-code).name}"
        except ValueError:
            return f"signal {-code}"

    def tail(self, lines: int = 40) -> str:
        try:
            with open(self.log, errors="replace") as source:
                return "".join(deque(source, maxlen=lines))
        except OSError:
            return ""

    def stop(self, grace: float = STOP_TIMEOUT) -> None:
        if self.alive():
            self.process.terminate()
            try:
                self.process.wait(grace)
            except subprocess.TimeoutExpired:
                self.process.kill()
                try:
                    self.process.wait(KILL_TIMEOUT)
                except subprocess.TimeoutExpired:
                    # Nothing more can be done. Its record stays, so that Harbor still knows
                    # about it after a restart, and no other chat model starts beside it.
                    _note_unended(self.name, self.alive)
                    for path in (self.socket, self.key_file):
                        path.unlink(missing_ok=True)
                    return
        else:
            self.process.wait()
        for path in (self.socket, self.key_file, self.record):
            path.unlink(missing_ok=True)


def reap_orphan(record: Path, proc: Path = Path("/proc")) -> bool:
    """Stop an engine an earlier service left behind. Only the very process recorded: the
    same pid, started at the same moment, still running the recorded program."""
    try:
        saved = json.loads(record.read_text())
        pid, started, server = int(saved["pid"]), str(saved["started"]), str(saved["server"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    stopped = False
    try:
        if (pid > 1 and started and start_time(pid, proc) == started
                and os.readlink(proc / str(pid) / "exe") == os.path.realpath(server)):
            for sent, limit in ((signal.SIGTERM, STOP_TIMEOUT), (signal.SIGKILL, KILL_TIMEOUT)):
                os.kill(pid, sent)
                deadline = time.monotonic() + limit
                while (there := start_time(pid, proc) == started) and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not there:
                    break
            else:
                _note_unended(record.stem, lambda: start_time(pid, proc) == started)
                return False
            stopped = True
    except OSError:
        pass
    for suffix in (".pid", ".key", ".sock"):
        record.with_suffix(suffix).unlink(missing_ok=True)
    return stopped
