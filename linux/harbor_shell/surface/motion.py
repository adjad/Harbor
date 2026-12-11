"""How the card opens and closes: the Mac app's springs (NotchSpring and RevealMotion in
OverlayPanel.swift), as plain arithmetic. Times are in seconds, sizes in logical pixels."""
from __future__ import annotations

import math
from dataclasses import dataclass

STEP = 1.0 / 120
OPEN_OVERSHOOT = 1.0
CLOSE_SETTLE = 0.002
START_WIDTH, START_HEIGHT, START_RADIUS = 240.0, 6.0, 3.0
VEIL_DELAY, VEIL_FADE = 0.07, 0.16
"""The content comes in just behind the shape."""
CLOSE_FADE = 0.05
SHRINK_WAIT = 0.4
"""The window follows a page that got shorter only after its own movement is over."""


@dataclass(frozen=True)
class Spring:
    response: float
    damping: float

    @property
    def overshoot(self) -> float:
        if self.damping >= 1:
            return 0.0
        return math.exp(-math.pi * self.damping / math.sqrt(1 - self.damping ** 2))

    def capped(self, limit: float) -> "Spring":
        """Damped just enough to swing no further than `limit`, a fraction of the travel."""
        if limit >= self.overshoot:
            return self
        if limit <= 0:
            return Spring(self.response, 1)
        l = math.log(limit)
        return Spring(self.response, min(-l / math.sqrt(math.pi ** 2 + l * l), 1))

    def position(self, t: float) -> float:
        if t <= 0:
            return 0.0
        w = 2 * math.pi / self.response
        if self.damping >= 1:
            return 1 - (1 + w * t) * math.exp(-w * t)
        root = math.sqrt(1 - self.damping ** 2)
        wd = w * root
        return 1 - math.exp(-self.damping * w * t) * (math.cos(wd * t) + self.damping / root * math.sin(wd * t))

    def settle_time(self, tolerance: float) -> float:
        w = 2 * math.pi / self.response
        left = min(max(tolerance, 1e-4), 0.5)
        if self.damping >= 1:
            low, high = 0.0, 24.0
            for _ in range(48):
                mid = (low + high) / 2
                if (1 + mid) * math.exp(-mid) > left:
                    low = mid
                else:
                    high = mid
            return high / w
        root = math.sqrt(1 - self.damping ** 2)
        return max(math.log(1 / (left * root)) / (self.damping * w), 0.0)


OPEN = Spring(0.5 / 1.2, 0.7)
CLOSE = Spring(0.35, 1)


def opening(reach: float) -> list[float]:
    """How far along an opening is every 1/120 s, when its furthest edge travels `reach`."""
    reach = max(reach, 1.0)
    spring = OPEN.capped(OPEN_OVERSHOOT / reach)
    end = spring.settle_time(1 / reach)
    path, t = [], 0.0
    while t < end:
        along = spring.position(t)
        if along >= 1:
            break
        path.append(along)
        t += STEP
    return path + [1.0]


def closing() -> list[float]:
    end = CLOSE.settle_time(CLOSE_SETTLE)
    path, t = [], 0.0
    while t < end:
        path.append(CLOSE.position(t))
        t += STEP
    return path + [1.0]


def at(path: list[float], elapsed: float) -> float:
    """Where a path is after `elapsed` seconds, between its steps too."""
    place = max(elapsed, 0.0) / STEP
    i = int(place)
    if i >= len(path) - 1:
        return path[-1]
    return path[i] + (path[i + 1] - path[i]) * (place - i)


def duration(path: list[float]) -> float:
    return max(len(path) - 1, 1) * STEP


@dataclass(frozen=True)
class Shape:
    """What can be seen of the card: centred, hanging from its top edge."""

    width: float
    height: float
    radius: float

    def toward(self, other: "Shape", along: float) -> "Shape":
        mix = lambda a, b: a + (b - a) * along  # noqa: E731
        return Shape(mix(self.width, other.width), mix(self.height, other.height), mix(self.radius, other.radius))


def closed(width: float) -> Shape:
    return Shape(min(START_WIDTH, width), START_HEIGHT, START_RADIUS)


def veil(elapsed: float) -> float:
    """How much of the content shows while the card opens, 0 to 1."""
    return min(max((elapsed - VEIL_DELAY) / VEIL_FADE, 0.0), 1.0)
