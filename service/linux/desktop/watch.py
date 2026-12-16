"""What works on this desktop, kept ready.

A feature's tools() and doctor() must answer at once, but finding out means asking programs
and the D-Bus. So the answers are found in the background when the service starts, looked at
again now and then (a package installed, an extension turned on), and only read in between.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

log = logging.getLogger(__name__)
AGAIN_SECONDS = 300.0
CHECKING = "Harbor is still checking what works on this desktop. Try again in a moment."


@dataclass(frozen=True)
class Found:
    tools: dict[str, str] = field(default_factory=dict)
    rows: list[tuple[str, str, str]] = field(default_factory=list)


class Watch:
    def __init__(self, area: str, names: tuple[str, ...], probe: Callable[[], Found]):
        self.area, self._names, self._probe = area, names, probe
        self._found: Found | None = None

    def refresh(self) -> bool:
        """Look now. True when an answer changed. May take a few seconds: not on the event loop."""
        found = self._probe()
        before, self._found = self._found, found
        return found != before

    def tools(self) -> dict[str, str]:
        return dict(self._found.tools) if self._found else dict.fromkeys(self._names, CHECKING)

    def rows(self) -> list[tuple[str, str, str]]:
        """For `harbor doctor`, which also runs in a process where start() never did: there it
        looks first."""
        if self._found is None:
            self.refresh()
        return list(self._found.rows)

    async def _keep(self) -> None:
        from service.linux import capabilities
        while True:
            try:
                if await asyncio.to_thread(self.refresh):
                    await asyncio.to_thread(capabilities.changed, self.area)
            except Exception:  # noqa: BLE001 - a failed look is tried again, never fatal
                log.exception("checking what works (%s) failed", self.area)
            await asyncio.sleep(AGAIN_SECONDS)

    def start(self) -> None:
        from service.linux import capabilities
        capabilities.background(self._keep(), f"desktop-{self.area}")
