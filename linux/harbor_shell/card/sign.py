"""Where Harbor's recording sign can be seen, told to the service (POST /voice/sign).

The service records only while the sign can be drawn somewhere: the tray icon has a host (or
GNOME's own button stands in for it), or the card is on the screen. It forgets what the card said
whenever a window connects to /assistant/events or the last one leaves, so the card says it again
once its own stream is open, after every reconnect, and whenever either changes. Said before the
stream opens, it would be wiped by the card's own subscribe.

The stream's first event, "hello", is sent just before the server subscribes it, so a report
posted on opening is said again after hello. That one wins in practice: its round trip is far
longer than the server's next step. Were it ever to lose, the service would fall back to its
earlier rule (any connected window counts) until the stream's next rotation, at most 25 s.

A report that fails (no answer, or not 2xx) is not counted as said: the next change or hello
says it again.

While something records and the sign has no icon to go on, the card is kept from closing by
itself. The person may still close it: then the service hears that nothing shows the sign.
"""
from __future__ import annotations

from typing import Any, Callable

PATH = "/voice/sign"


class Sign:
    """`post(path, body, done)` sends the report and calls `done(status, answer)`;
    `keep_open(bool)` holds the card open, or lets it go."""

    def __init__(self, post: Callable[[str, dict, Callable[[int, Any], Any]], Any],
                 keep_open: Callable[[bool], Any]):
        self._post, self._keep_open = post, keep_open
        self.tray = self.card = self.recording = False
        self._open = False              # the card's /assistant/events stream is open now
        self._said: dict | None = None  # what the service holds from this connection
        self._kept = False

    # ---- the stream

    def connected(self) -> None:
        """The stream has just opened, first or again: whatever was said before is forgotten."""
        self._open, self._said = True, None
        self._tell()

    def hello(self) -> None:
        """The stream's first event. The service subscribes it just after sending this, so it is
        said again here: a report that raced that subscribe would be gone."""
        if self._open:
            self._said = None
            self._tell()

    def down(self) -> None:
        """The service stopped, or the stream is gone until it reconnects."""
        self._open, self._said = False, None

    # ---- what changes

    def set_tray(self, hosted: bool) -> None:
        self.tray = bool(hosted)
        self._tell()
        self._hold()

    def set_card(self, shown: bool) -> None:
        self.card = bool(shown)
        self._tell()

    def set_recording(self, on: bool) -> None:
        self.recording = bool(on)
        self._hold()

    # ----

    def _tell(self) -> None:
        body = {"tray": self.tray, "card": self.card}
        if self._open and body != self._said:
            self._said = body
            self._post(PATH, body, lambda status, _answer: self._answered(body, status))

    def _answered(self, body: dict, status: int) -> None:
        if not 200 <= status < 300 and self._said is body:
            self._said = None           # not heard: said again on the next change or hello

    def _hold(self) -> None:
        kept = self.recording and not self.tray
        if kept != self._kept:
            self._kept = kept
            self._keep_open(kept)
