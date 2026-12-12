"""Running the desktop's own programs: argument lists only, bounded time and output."""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass

MAX_OUTPUT = 8 * 1024 * 1024


@dataclass(frozen=True)
class Result:
    code: int
    out: str = ""
    err: str = ""
    raw: bytes = b""

    @property
    def ok(self) -> bool:
        return self.code == 0

    @property
    def why(self) -> str:
        """One short line for a message: the program's own words, or its exit code."""
        line = next((ln.strip() for ln in (self.err or self.out).splitlines() if ln.strip()), "")
        return line[:200] or f"it stopped with code {self.code}"


def which(program: str) -> str:
    """The program's path, or "". Looked up each time: a package may be installed meanwhile."""
    return shutil.which(program) or ""


def run(argv: list[str], *, stdin: str | bytes | None = None, timeout: float = 10.0,
        env: dict | None = None) -> Result:
    """Run one program. Never raises for a missing program, a failure or a timeout."""
    data = stdin.encode() if isinstance(stdin, str) else stdin
    try:
        p = subprocess.run(argv, input=data, stdin=subprocess.DEVNULL if data is None else None,
                           capture_output=True, timeout=timeout,
                           env=None if env is None else {**os.environ, **env})
    except subprocess.TimeoutExpired:
        return Result(124, err=f"{os.path.basename(argv[0])} did not answer within {timeout:g} seconds")
    except (OSError, ValueError) as exc:     # missing, not executable, or a NUL in an argument
        return Result(127, err=str(exc))
    out = p.stdout[:MAX_OUTPUT]
    return Result(p.returncode, out.decode("utf-8", "replace"),
                  p.stderr[:65536].decode("utf-8", "replace"), out)


def serve(argv: list[str], *, stdin: str | bytes, timeout: float = 5.0) -> Result:
    """Run a program that stays behind to serve what it was given (wl-copy, xclip), so its
    output is not captured: the copy left running would hold a pipe open until it ends."""
    data = stdin.encode() if isinstance(stdin, str) else stdin
    try:
        p = subprocess.run(argv, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=timeout, start_new_session=True)
    except subprocess.TimeoutExpired:
        return Result(124, err=f"{os.path.basename(argv[0])} did not answer within {timeout:g} seconds")
    except (OSError, ValueError) as exc:
        return Result(127, err=str(exc))
    return Result(p.returncode)
