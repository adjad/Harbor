"""No test delivers a core-dump signal on a Mac, where each one writes a crash report.

Every line in tests/ that could send SEGV, ABRT, BUS, ILL, FPE, TRAP, QUIT or SYS (by name or by
number), or abort the process, must be marked `real crash: Linux only`, and its file must take
the Linux branch only (tests/linux_crash_seam.py). Elsewhere a stand-in engine exits with
linux_crash_seam.CRASH_EXIT and the test maps it to the crash it stands for."""
from __future__ import annotations

import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tests import linux_crash_seam

TESTS = Path(__file__).resolve().parent
CORE = "SEGV|ABRT|IOT|BUS|ILL|FPE|TRAP|QUIT|SYS|EMT"
NUMBERS = "3|4|5|6|7|8|10|11|12|31"          # their numbers on Linux and macOS
SENDS = re.compile(
    rf"(?:os\.kill|os\.killpg|signal\.raise_signal|signal\.pthread_kill|\.send_signal)\s*\(.*?\b(?:signal\.)?SIG(?:{CORE})\b"
    rf"|(?:os\.kill|os\.killpg|\.send_signal)\s*\(.*?,\s*(?:{NUMBERS})\s*\)"
    rf"|(?:\b|\\n)kill\s+-(?:s\s+)?(?:SIG)?(?:{CORE}|{NUMBERS})\b"
    rf"|\bos\.abort\s*\(|faulthandler\._(?:sigsegv|sigabrt|sigfpe|fatal_error)|ctypes\.string_at\(\s*0\b")
MARK = "real crash: Linux only"
LINUX_ONLY = re.compile(r"""sys\.platform\.startswith\(["']linux["']\)|linux_crash_seam\.REAL|^REAL = sys\.platform""", re.M)


def _senders():
    for path in sorted(TESTS.rglob("*")):
        if path.suffix not in (".py", ".sh") or not path.is_file() or path == Path(__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            if SENDS.search(line):
                yield path, number, line, text


def test_no_test_sends_a_core_dump_signal_outside_the_linux_branch():
    wrong = [f"{path.relative_to(TESTS.parent)}:{number}: {line.strip()}"
             for path, number, line, text in _senders()
             if MARK not in line or not LINUX_ONLY.search(text)]
    assert not wrong, "a core-dump signal on a Mac writes a crash report; use tests/linux_crash_seam.py:\n" + \
        "\n".join(wrong)


@pytest.mark.parametrize("line", [
    "os.kill(os.getpid(), signal.SIGSEGV)", "os.kill(pid, signal.SIGABRT)", "signal.raise_signal(signal.SIGBUS)",
    "child.send_signal(signal.SIGILL)", "os.kill(pid, 11)", "os.kill(os.getpid(), 6)", "kill -SEGV $$", "kill -s ABRT $$", "kill -11 $$",
    "kill -SIGQUIT 1", r'"#!/bin/sh\nkill -SEGV $$\n"', "os.abort()", "faulthandler._sigsegv()", "ctypes.string_at(0)"])
def test_the_check_sees_every_way_to_send_one(line):
    assert SENDS.search(line)


@pytest.mark.parametrize("line", ["os.kill(pid, signal.SIGTERM)", "os.kill(pid, 9)", "kill -0 $$", "kill -INT $x",
                                  "selftest.crashed(-signal.SIGSEGV)", "os.kill(pid, 0)"])
def test_the_check_leaves_other_signals_alone(line):
    assert not SENDS.search(line)


def test_a_stand_in_crash_reads_as_sigsegv_everywhere(tmp_path):
    crash = tmp_path / "engine"
    crash.write_text(f"#!/bin/sh\n{linux_crash_seam.shell_crash()}\n")
    crash.chmod(0o755)
    assert linux_crash_seam.run([str(crash)]).returncode == -signal.SIGSEGV
    child = linux_crash_seam.spawner(lambda **kw: subprocess.Popen(**kw))(args=[str(crash)])
    assert child.wait(10) == -signal.SIGSEGV and child.returncode == child.poll() == -signal.SIGSEGV
    if sys.platform == "darwin":
        assert "kill" not in linux_crash_seam.shell_crash()
