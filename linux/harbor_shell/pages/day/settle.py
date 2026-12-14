"""A button whose press can't be taken back waits until it has been in sight for a moment, so a press meant for
what was there before it ("Reply", pressed twice, over the Send that takes its place) sends nothing.
"""
from __future__ import annotations

import time
from typing import Any, Callable

from gi.repository import Gtk

from ...kit import widgets as w
from .. import SETTLE_SECONDS


class Settle:
    """Watches one button at a time. It waits again when the card says the page moved."""

    def __init__(self, ctx: Any, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._button: Gtk.Widget | None = None
        self._since: float | None = None
        self._stop: Callable[[], None] = lambda: None
        ctx.events.on("moved", lambda _event: self._wait())

    @property
    def over(self) -> bool:
        """Whether a press counts."""
        return self._since is not None and self._now() - self._since >= SETTLE_SECONDS

    def only(self, do: Callable[..., Any]) -> Callable[..., Any]:
        """`do`, which does nothing while the button waits."""
        return lambda *args: do(*args) if self.over else None

    def watch(self, button: Gtk.Widget | None) -> None:
        self._button = button
        self._wait()

    def _wait(self) -> None:
        self._stop()
        self._stop, self._since = (lambda: None), None
        if self._button is not None:
            self._stop = w.when_settled(self._button, [self._button], SETTLE_SECONDS, self._seen)

    def _seen(self) -> None:
        self._since = self._now()
