"""What the status icon shows, and the words for it.

The order is the Mac app's `MenuBarStatus`, with recording put first: working, then ready,
then the due count (unless setup is set aside), then setup not finished, then nothing.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Status:
    """`setup_needed` only adds a menu item; the icon follows `setup_aside`, as on the Mac."""

    working: bool = False
    ready: bool = False
    due: int = 0
    setup_needed: bool = False
    setup_aside: bool = False
    download: float | None = None  # 0 to 1, None when nothing is downloading
    recording: bool = False

    @property
    def kind(self) -> str:
        """One of recording, working, ready, due, setup, none."""
        if self.recording:
            return "recording"
        if self.working:
            return "working"
        if self.ready:
            return "ready"
        if not self.setup_aside and self.due > 0:
            return "due"
        if self.setup_aside:
            return "setup"
        return "none"

    @property
    def percent(self) -> int | None:
        if self.download is None:
            return None
        return round(min(1.0, max(0.0, self.download)) * 100)

    @property
    def label(self) -> str:
        """The tooltip and spoken text."""
        said = {
            "recording": "Recording",
            "working": "Working",
            "ready": "Ready",
            "due": f"{self.due} due",
            "setup": "Not set up yet",
        }.get(self.kind)
        if self.percent is None:
            return said or "Harbor"
        loading = f"Downloading the model, {self.percent}%"
        return f"{said}. {loading}" if said else loading
