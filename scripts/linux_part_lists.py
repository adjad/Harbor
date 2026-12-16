"""The lists every part of the Linux build adds to, as one small file per part, so that
branches built side by side never edit the same lines. Besides simqa.txt, which
run_simulation_qa.py reads, a part's folder tests/linux/<part>/ may hold:

    sockets.txt   tests with branches that skip in Simulation QA's sandbox (a real socket, a
                  tool it may not run) and so must also run outside it. One path a line.
    threads.txt   threads service/ starts by name that a test's teardown need not wait for.
    timers.txt    files in service/ that start a threading.Timer, for the same reason.

threads.txt and timers.txt say why on the same line:

    harbor-invented-probe: reads the idle time; writes no file

A # starts a comment.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _lines(name: str, root: Path) -> list[tuple[Path, str]]:
    found = []
    for path in sorted((root / "tests" / "linux").glob(f"*/{name}")):
        lines = (line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
        found.extend((path, line) for line in lines if line)
    return found


def sockets(root: Path = ROOT) -> frozenset[str]:
    return frozenset(line for _path, line in _lines("sockets.txt", root))


def reasons(name: str, root: Path = ROOT) -> dict[str, str]:
    """threads.txt or timers.txt of every part: what it names, and why."""
    found: dict[str, str] = {}
    for path, line in _lines(name, root):
        what, _, why = (piece.strip() for piece in line.partition(":"))
        if not what or not why:
            raise ValueError(f"{path}: {line!r} needs a name, a colon and the reason")
        if found.setdefault(what, why) != why:
            raise ValueError(f"{path}: {what} already has another reason in another part's file")
    return found
