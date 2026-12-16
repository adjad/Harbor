"""Stand-ins for a Linux desktop and its accounts, for tests only.

Standard library only, so the same helpers work under the suite's Python and under the
distribution's python3 (the one with ``gi``). tests/linux/README.md says how to use them.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
import time

# Set in the CI job that installs every program below. There a missing program fails the
# test; anywhere else the test skips and says which program it wanted.
LIVE = os.environ.get("LINUX_LIVE") == "1"
SYSTEM_PYTHON = "/usr/bin/python3"


def need(*programs: str) -> None:
    """Skip (or, in the live job, fail) unless every program is installed."""
    import pytest

    missing = [name for name in programs if shutil.which(name) is None]
    if not missing:
        return
    message = "not installed here: " + ", ".join(missing)
    if LIVE:
        pytest.fail(message)
    pytest.skip(message)


def need_loopback() -> None:
    """Skip where no program may listen on 127.0.0.1, as in Simulation QA; the Linux
    workflow runs these tests for real."""
    import pytest

    try:
        free_port()
    except PermissionError:
        if LIVE:
            raise
        pytest.skip("no program may listen on 127.0.0.1 here")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_for(ready, what: str, process: subprocess.Popen | None = None,
             log: Path | None = None, timeout: float = 20.0):
    """Poll ready() until it returns something true; explain a failure with the log's end."""
    end = time.monotonic() + timeout
    while True:
        value = ready()
        if value:
            return value
        died = process is not None and process.poll() is not None
        if died or time.monotonic() > end:
            tail = log.read_text(errors="replace")[-3000:] if log and log.exists() else ""
            why = f"exited with {process.returncode}" if died else f"not ready in {timeout:g} s"
            raise RuntimeError(f"{what} {why}\n{tail}")
        time.sleep(0.05)


def port_open(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        return True
    except OSError:
        return False


class Child:
    """A program started for one test, its output in a log file, stopped at the end."""

    def __init__(self, argv, *, log: Path, env: dict | None = None, **popen):
        self.log = log
        with open(log, "ab") as out:
            self.process = subprocess.Popen([str(part) for part in argv], stdout=out, stderr=out,
                                            stdin=subprocess.DEVNULL, env=env, **popen)

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(5)
