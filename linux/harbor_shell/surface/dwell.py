"""Opening the card by resting the pointer at the top edge. Pure: times are arguments.

The X11 and Wayland sensors each find which screen the pointer is on, then hand `Dwell` what
happened. Port of HoverIntent in app/Sources/HarborApp/DisplayGeometry.swift.
"""
from __future__ import annotations

from typing import Hashable, NamedTuple, Sequence

HALF_WIDTH = 120
"""How far either side of the screen's middle the edge reaches, in pixels."""


class Rect(NamedTuple):
    x: int
    y: int
    w: int
    h: int

    @property
    def left(self) -> int:
        return self.x

    @property
    def top(self) -> int:
        return self.y

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def centre(self) -> float:
        return self.x + self.w / 2


def has_screen_above(index: int, screens: Sequence[Rect]) -> bool:
    """Whether another screen touches this one's top edge anywhere along its hot zone."""
    me = screens[index]
    low, high = me.centre - HALF_WIDTH, me.centre + HALF_WIDTH
    for i, other in enumerate(screens):
        if i != index and abs(other.bottom - me.top) <= 1 and other.left < high and other.right > low:
            return True
    return False


def edge_zone(x: float, y: float, screens: Sequence[Rect]) -> int | None:
    """The screen whose top-edge zone holds the pointer, or None."""
    for i, me in enumerate(screens):
        if not (me.left <= x < me.right and me.top <= y <= me.top + 1):
            continue
        if abs(x - me.centre) <= HALF_WIDTH and not has_screen_above(i, screens):
            return i
    return None


class Dwell:
    """Wants the pointer to rest in a zone for `dwell` seconds before the card opens.

    A pointer that stayed in the zone after the card closed does not open it again until it
    has left once (`armed`)."""

    DWELL = 0.2

    def __init__(self, dwell: float = DWELL) -> None:
        self.dwell = dwell
        self.armed = True
        self._since: float | None = None
        self._zone: Hashable | None = None

    def moved(self, now: float, zone: Hashable | None, buttons_down: bool, collapsed: bool) -> str:
        """"begin", "cancel" or "none". Call on every pointer report; `zone` is None outside."""
        if zone is None:
            self.armed = True
        if not (collapsed and zone is not None and self.armed and not buttons_down):
            self._since = None
            return "none" if zone is not None else "cancel"
        if self._since is None or zone != self._zone:
            self._zone, self._since = zone, now
        return "begin"

    def should_open(self, zone: Hashable | None, buttons_down: bool, collapsed: bool) -> bool:
        return collapsed and zone is not None and self.armed and not buttons_down

    def remaining(self, now: float) -> float | None:
        """Seconds until a pending dwell is up, or None when none is pending."""
        return None if self._since is None else max(self._since + self.dwell - now, 0.0)

    def due(self, now: float, zone: Hashable | None, buttons_down: bool, collapsed: bool) -> Hashable | None:
        """The zone to open, once, when the dwell is up and the pointer is still there."""
        if self._since is None or now < self._since + self.dwell or zone != self._zone:
            return None
        if not self.should_open(zone, buttons_down, collapsed):
            self._since = None
            return None
        self._since = None
        self.armed = False
        return zone

    def did_collapse(self, pointer_in_zone: bool) -> None:
        """Call when the card has closed."""
        self.armed = not pointer_in_zone
        self._since = None
