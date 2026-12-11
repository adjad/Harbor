"""Opens the card when the pointer rests at the top edge of a screen, on X11."""
from __future__ import annotations

import time
from typing import Callable

from .dwell import Dwell, Rect, edge_zone
from .xlib import BUTTONS, Event, XDisplay

POLL_MS = 33
"""How often the pointer is read when XInput2 is missing."""


class EdgeSensorX11:
    """Calls `push(screen index)` once the pointer has rested in a screen's edge zone.

    `enabled()` says whether the card is closed and the edge may open it. Raw motion only
    prompts a look: the pointer is then read with XQueryPointer. Off while the active window
    is full screen."""

    def __init__(self, xdisplay: XDisplay, monitors: Callable[[], list[Rect]], push: Callable[[int], None],
                 enabled: Callable[[], bool] = lambda: True, clock: Callable[[], float] = time.monotonic) -> None:
        self.xd, self.monitors, self.push, self.enabled, self.clock = xdisplay, monitors, push, enabled, clock
        self.dwell = Dwell()
        self.polling = False
        self._timer = 0
        self._poll = 0
        self._unlisten: Callable[[], None] = lambda: None

    def start(self) -> None:
        from gi.repository import GLib
        self._unlisten = self.xd.listen(self._event)
        if not self.xd.select_raw_motion():
            self.polling = True
            self._poll = GLib.timeout_add(POLL_MS, self._tick)

    def stop(self) -> None:
        from gi.repository import GLib
        for source in (self._timer, self._poll):
            if source:
                GLib.source_remove(source)
        self._timer = self._poll = 0
        self._unlisten()

    def card_closed(self) -> None:
        """Call when the card has closed, so a pointer left at the edge does not reopen it."""
        self.dwell.did_collapse(self._look()[0] is not None)

    def _event(self, event: Event) -> None:
        if event.kind == "raw_motion":
            self._moved()

    def _tick(self) -> bool:
        self._moved()
        return True

    def _look(self) -> tuple[int | None, bool, bool]:
        """(screen under the edge zone, button held, card may open) now."""
        x, y, mask = self.xd.pointer()
        zone = edge_zone(x, y, self.monitors())
        allowed = self.enabled() and not (zone is not None and self.xd.is_fullscreen(self.xd.active_window()))
        return zone, bool(mask & BUTTONS), allowed

    def _moved(self) -> None:
        from gi.repository import GLib
        zone, buttons, allowed = self._look()
        if self.dwell.moved(self.clock(), zone, buttons, allowed) == "begin" and not self._timer:
            wait = self.dwell.remaining(self.clock()) or 0.0
            self._timer = GLib.timeout_add(int(wait * 1000) + 1, self._due)

    def _due(self) -> bool:
        from gi.repository import GLib
        self._timer = 0
        zone, buttons, allowed = self._look()
        opened = self.dwell.due(self.clock(), zone, buttons, allowed)
        if opened is not None:
            self.push(opened)
        elif self.dwell.remaining(self.clock()) is not None and zone is not None:
            self._timer = GLib.timeout_add(int((self.dwell.remaining(self.clock()) or 0) * 1000) + 1, self._due)
        return False
