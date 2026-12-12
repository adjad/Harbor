"""Engine crashes in tests, without a real crash on a Mac.

On macOS every core-dump signal (SEGV, ABRT, BUS, ILL, FPE, TRAP, QUIT, SYS) makes ReportCrash
write a "Python quit unexpectedly" report, and maybe show a dialog, for each test run. So there a
stand-in engine that is to crash exits with CRASH_EXIT instead, and the wrappers below report that
to the code under test as the crash it stands for: the same `-signal.SIGSEGV` it would see on
Linux. On Linux the stand-ins deliver the real signal, so the true path stays tested.

tests/test_linux_crash_seam.py fails if any test sends a core-dump signal another way."""
from __future__ import annotations

import signal
import subprocess
import sys

REAL = sys.platform.startswith("linux")
CRASH_EXIT = 86                       # a stand-in engine's "I crashed" on a Mac
CRASHED = -signal.SIGSEGV             # what the code under test is told


def shell_crash() -> str:
    """The shell line a stand-in engine script crashes with."""
    return "kill -SEGV $$" if REAL else f"exit {CRASH_EXIT}"   # real crash: Linux only


def _mapped(code):
    return CRASHED if code == CRASH_EXIT and not REAL else code


class _Crashed:
    """A Popen whose CRASH_EXIT reads as the crash it stands for."""

    def __init__(self, process: subprocess.Popen):
        self._process = process

    @property
    def returncode(self):
        return _mapped(self._process.returncode)

    def poll(self):
        return _mapped(self._process.poll())

    def wait(self, timeout=None):
        return _mapped(self._process.wait(timeout))

    def __getattr__(self, name):
        return getattr(self._process, name)


def spawner(real_spawn):
    """process._spawn, with a Mac stand-in's CRASH_EXIT reported as SIGSEGV."""
    if REAL:
        return real_spawn
    return lambda **kwargs: _Crashed(real_spawn(**kwargs))


def run(*args, **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run, likewise."""
    done = subprocess.run(*args, **kwargs)
    done.returncode = _mapped(done.returncode)
    return done
