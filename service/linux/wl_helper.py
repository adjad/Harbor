"""Idle time on Wayland desktops other than GNOME, from harbor-wl-helper.

The helper is a small native program in the package (linux/wl-helper/README.md has the
contract). It listens to the compositor and writes one JSON object a line. This service
starts it, keeps it running, and gives its answer to signals.idle_seconds(). The window in
front is left off: nothing here uses it, so nothing here may learn it.

It says when the person has been idle for AFTER_S and when they are back, with no count in
between. So the answer is 0 while they are here, AFTER_S plus the time since once they are
not, and None whenever the helper is not running or cannot tell.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from pathlib import Path

from service.linux import signals

log = logging.getLogger(__name__)

AFTER_S = 60                        # shorter than any wait in Harbor that asks about idle time
RETRY_S = (5.0, 30.0, 120.0, 300.0)     # then given up, until the service starts again
STEADY_S = 600.0                    # a run this long makes the next failure a first one
STOP_S = 2.0
_LINE = 4096
NO_DISPLAY = 3                      # the helper's exit code


def program() -> Path | None:
    """lib/harbor/harbor-wl-helper beside this service, in a built Harbor only."""
    from service import build_features
    found = Path(__file__).resolve().parents[3] / "harbor-wl-helper"
    return found if build_features.packaged() and os.access(found, os.X_OK) else None


class Idle:
    """What the helper has said so far. Read from probe threads, written on the event loop."""

    def __init__(self) -> None:
        self._state: tuple[str, float] = ("unknown", 0.0)

    def seconds(self) -> float | None:
        state, since = self._state
        if state == "away":
            return AFTER_S + max(time.monotonic() - since, 0.0)
        return 0.0 if state == "here" else None

    def forget(self) -> None:
        self._state = ("unknown", 0.0)

    def hear(self, line: bytes) -> bool | None:
        """Take one line. True or False for "ready": whether idle time is on offer."""
        try:
            said = json.loads(line)
        except ValueError:
            return None
        event = said.get("event") if isinstance(said, dict) else None
        if event == "ready":
            offered = said.get("idle") is True
            self._state = ("here", 0.0) if offered else ("unknown", 0.0)
            return offered
        if self._state[0] != "unknown":             # nothing counts before "ready"
            if event == "idle":
                self._state = ("away", time.monotonic())
            elif event == "active":
                self._state = ("here", 0.0)
        return None


def _environment() -> dict[str, str]:
    return {key: os.environ[key] for key in ("WAYLAND_DISPLAY", "XDG_RUNTIME_DIR") if os.environ.get(key)}


async def _once(helper: Path, idle: Idle) -> bool:
    """Run the helper until it ends. False when there is no use in starting it again."""
    child = await asyncio.create_subprocess_exec(
        str(helper), "--idle", str(AFTER_S), "--no-windows", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=_environment(), limit=_LINE)
    try:
        while line := await child.stdout.readline():    # ValueError: a line no helper writes
            if idle.hear(line) is False:
                return False
        return await child.wait() != NO_DISPLAY
    finally:
        idle.forget()
        child.stdin.close()                             # its sign to end
        try:
            # Its timeout stays here: it must not take the place of a cancellation under way.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(child.wait(), STOP_S)
        finally:
            if child.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    child.kill()


async def run(helper: Path) -> None:
    """Keep the helper running, and its answer in signals, until Harbor quits."""
    idle, failures = Idle(), 0
    signals.set_idle_source(idle.seconds)
    try:
        while True:
            began, again = time.monotonic(), True
            try:
                again = await _once(helper, idle)
            except (OSError, ValueError) as error:
                log.info("the Wayland helper failed: %s", type(error).__name__)
            if time.monotonic() - began >= STEADY_S:
                failures = 0
            if not again or failures == len(RETRY_S):
                log.info("the Wayland helper gives no idle time in this session")
                return
            await asyncio.sleep(RETRY_S[failures])
            failures += 1
    finally:
        signals.set_idle_source(None)


def start() -> None:
    """Call once, on the service's event loop. Does nothing outside a Wayland session, or
    where the helper isn't installed."""
    helper = program() if os.environ.get("WAYLAND_DISPLAY") else None
    if helper:
        from service.linux import capabilities
        capabilities.background(run(helper), "linux-wayland-helper")
