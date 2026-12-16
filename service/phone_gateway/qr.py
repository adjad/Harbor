"""Terminal QR rendering.

On a Mac a small Swift script (qr.swift, CoreImage's CIQRCodeGenerator) produces the
module matrix, with no package needed. On Linux the `segno` package does, imported
only when a code is drawn. This module turns the matrix into half-block characters. The code is
drawn dark-on-light (black modules on a white field, with a quiet zone) so a
phone can scan it off a dark terminal.
"""
from __future__ import annotations

import importlib
import re
import subprocess
from pathlib import Path

from service import hostplatform

SCRIPT = Path(__file__).with_name("qr.swift")
QUIET_ZONE = 4
_FG_BLACK_BG_WHITE = "\x1b[38;5;16;48;5;231m"
_RESET = "\x1b[0m"


def matrix_from_output(text: str) -> list[list[bool]] | None:
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    if not rows or any(not re.fullmatch(r"[01]+", r) for r in rows):
        return None
    if len({len(r) for r in rows}) != 1 or len(rows) != len(rows[0]):
        return None
    matrix = [[c == "1" for c in r] for r in rows]
    # CoreImage pads the symbol with a light border; we add our own quiet zone.
    while len(matrix) > 1 and not any(matrix[0]) and not any(matrix[-1]) \
            and not any(r[0] for r in matrix) and not any(r[-1] for r in matrix):
        matrix = [r[1:-1] for r in matrix[1:-1]]
    return matrix


def render_halfblocks(matrix: list[list[bool]], quiet: int = QUIET_ZONE, color: bool = True) -> str:
    """Two module rows per text line. True = dark module."""
    size = len(matrix) + 2 * quiet
    grid = [[False] * size for _ in range(quiet)]
    for row in matrix:
        grid.append([False] * quiet + list(row) + [False] * quiet)
    grid += [[False] * size for _ in range(quiet)]
    if len(grid) % 2:
        grid.append([False] * size)
    lines = []
    for y in range(0, len(grid), 2):
        top, bottom = grid[y], grid[y + 1]
        chars = []
        for x in range(size):
            t, b = top[x], bottom[x]
            if color:  # black glyph on a white cell
                chars.append("█" if t and b else "▀" if t else "▄" if b else " ")
            else:  # no colour available: light modules are the filled glyphs
                chars.append(" " if t and b else "▄" if t else "▀" if b else "█")
        line = "".join(chars)
        lines.append(f"{_FG_BLACK_BG_WHITE}{line}{_RESET}" if color else line)
    return "\n".join(lines)


def unavailable_reason() -> str:
    """Why a code can't be drawn here, as one sentence."""
    if hostplatform.IS_LINUX:
        return "The QR code can't be drawn because the segno package isn't installed."
    return "The QR code can't be drawn because the Swift toolchain wasn't found."


def _segno_matrix(text: str) -> list[list[bool]] | None:
    try:
        segno = importlib.import_module("segno")
    except ImportError:
        return None
    try:
        code = segno.make(text, error="m", micro=False)
        return [[bool(cell) for cell in row] for row in code.matrix]
    except Exception:  # noqa: BLE001 — a code that can't be made is just "unavailable"
        return None


def _matrix(text: str, timeout: float = 60.0) -> list[list[bool]] | None:
    if hostplatform.IS_LINUX:
        return _segno_matrix(text)
    try:
        proc = subprocess.run(
            ["/usr/bin/xcrun", "swift", str(SCRIPT)], input=text + "\n",
            capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return matrix_from_output(proc.stdout)


def matrix_text(text: str) -> str | None:
    """The code as rows of 0 and 1 joined by newlines (1 = dark), with no quiet border,
    or None when it can't be drawn. The text holds a phone's secret: nothing here logs
    it or writes it to a file."""
    matrix = _matrix(text)
    if not matrix:
        return None
    return "\n".join("".join("1" if cell else "0" for cell in row) for row in matrix)


def render_qr(text: str, *, color: bool = True, timeout: float = 60.0) -> str | None:
    """The QR as terminal text, or None when it can't be drawn (see unavailable_reason)."""
    matrix = _matrix(text, timeout)
    return render_halfblocks(matrix, color=color) if matrix else None
