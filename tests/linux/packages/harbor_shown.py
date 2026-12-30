"""Is Harbor's window really on the screen? Compares the screen before Harbor opened and after.

    /usr/bin/python3 harbor_shown.py BEFORE.png AFTER.png

What changed is Harbor's window. It must be as large as a window and have text or controls in its
upper and its lower half: the desktop's wallpaper, its top bar or a blank window is not enough."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from typing import NamedTuple

TOP_BAR = 34                # a desktop's own clock may change between the two pictures
LEAST = (300, 100)          # pixels; the card is 640 wide, and its Search page 156 high, of which the top bar hides 26
EDGE = 28                   # shadows, rounded corners and a title bar's buttons are left out
COLOURS = 16                # smoothed text alone has more


class Picture(NamedTuple):
    width: int
    height: int
    channels: int
    stride: int
    data: bytes

    def row(self, y: int, left: int = 0, right: int | None = None) -> bytes:
        start = y * self.stride
        return self.data[start + left * self.channels:start + (self.width if right is None else right) * self.channels]

    def pixels(self, y: int, left: int, right: int) -> set[bytes]:
        row = self.row(y, left, right)
        return {row[i:i + 3] for i in range(0, len(row), self.channels)}


def _load_png_cairo(path: str) -> Picture:
    import cairo
    surface = cairo.ImageSurface.create_from_png(path)
    width, height, stride = surface.get_width(), surface.get_height(), surface.get_stride()
    raw = bytes(surface.get_data())
    # Cairo's ARGB32/RGB24 is 4 bytes per pixel in host-endian order (B, G, R, A on x86_64/arm64);
    # Picture.row/pixels only inspect the first 3 bytes per pixel for colour-count & diff checks.
    return Picture(width, height, 4, stride, raw)


def load(path: str) -> Picture:
    """Through ImageMagick, falling back to pycairo for PNGs (e.g. when a distro's ImageMagick
    policy or split coders refuse `ppm:-`)."""
    program = shutil.which("magick") or "convert"
    result = subprocess.run([program, path, "-alpha", "off", "-depth", "8", "ppm:-"], capture_output=True)
    if result.returncode == 0:
        return read_ppm(result.stdout)
    try:
        return _load_png_cairo(path)
    except Exception as exc:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"{program} failed ({result.returncode}): {detail}; cairo fallback: {exc}") from exc


def read_ppm(data: bytes) -> Picture:
    header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
    if header is None:
        raise ValueError("not a picture with 8 bits a colour")
    width, height = int(header[1]), int(header[2])
    pixels = data[header.end():]
    if len(pixels) != width * height * 3:
        raise ValueError("the picture is cut short")
    return Picture(width, height, 3, width * 3, pixels)


def changed(before: Picture, after: Picture) -> tuple[int, int, int, int] | None:
    """Left, top, right and bottom of what differs, the top bar left out."""
    rows, left, right = [], after.width, 0
    for y in range(TOP_BAR, after.height):
        old, new = before.row(y), after.row(y)
        if before.channels == after.channels and old == new:
            continue
        pairs = [(old[x * before.channels:x * before.channels + 3], new[x * after.channels:x * after.channels + 3])
                 for x in range(after.width)]
        where = [x for x, (one, other) in enumerate(pairs) if one != other]
        if where:
            rows.append(y)
            left, right = min(left, where[0]), max(right, where[-1] + 1)
    return (left, rows[0], right, rows[-1] + 1) if rows else None


def problem(before: Picture, after: Picture) -> str | None:
    """What is wrong with the picture, or None when Harbor's window is there with something in it."""
    if (before.width, before.height) != (after.width, after.height):
        return "the two pictures are not of the same screen"
    box = changed(before, after)
    if box is None:
        return "nothing appeared on the screen"
    left, top, right, bottom = box
    if right - left < LEAST[0] or bottom - top < LEAST[1]:
        return f"only {right - left} by {bottom - top} pixels changed, too little for Harbor's window"
    middle = (top + bottom) // 2
    for half, start, end in (("upper", top + EDGE, middle), ("lower", middle, bottom - EDGE)):
        colours = set().union(*(after.pixels(y, left + EDGE, right - EDGE) for y in range(start, end)))
        if len(colours) < COLOURS:
            return f"the {half} half of Harbor's window is blank ({len(colours)} colours)"
    return None


if __name__ == "__main__":
    wrong = problem(load(sys.argv[1]), load(sys.argv[2]))
    print(wrong or "Harbor's window is on the screen")
    raise SystemExit(1 if wrong else 0)
