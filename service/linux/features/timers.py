"""Timers, alarms and the sleep timer on Linux: the same schedule as on a Mac
(service/tools/timers_alarms.py), rung as desktop notifications."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime

AREA = "timers"
TOOLS = {"set_timer": (), "manage_timers": ()}
_log = logging.getLogger(__name__)

SNOOZE_S = 600.0
MISSED_WITHIN_S = 24 * 3600.0
_TRIES, _RETRY_S = 3, 5.0
_MPRIS = "org.mpris.MediaPlayer2"
_PLAYER = "org.mpris.MediaPlayer2.Player"


def tools() -> dict[str, str]:
    return dict.fromkeys(TOOLS, "")


def doctor() -> list[tuple[str, str, str]]:
    return [("Timers and alarms", "ok", "They ring while Harbor is running and the computer is awake.")]


def start(app) -> None:
    from service.tools import timers_alarms
    from service.tools.registry import REGISTRY
    tool = REGISTRY["set_timer"]
    kind = tool.parameters["properties"]["kind"]
    kind["description"] = ("timer = countdown (default); alarm = clock time; "
                           "sleep = pause music and video after a delay.")
    try:
        from service.linux import signals
    except ImportError:
        return                      # each timer also looks at the clock every 30 seconds
    signals.on_resume(timers_alarms.resume)


async def ring(tid: str, kind: str, label: str) -> bool:
    from service.providers.tasks import notices
    from service.tools import timers_alarms
    body, actions = "Time's up", [("stop", "Stop"), ("snooze", "10 more minutes")]
    if kind == "alarm":
        body = "Alarm"
    elif kind == "sleep":
        paused = await asyncio.to_thread(pause_media)
        body = ("Playback paused" if paused else
                "Harbor found nothing playing that it can pause")
        actions = []

    def clicked(action: str) -> None:
        if action == "snooze":
            timers_alarms.ring_again(kind, label, SNOOZE_S)
    for attempt in range(_TRIES):
        # A timer is gone once it has rung, so one refused notification is not the end of it.
        if attempt:
            await asyncio.sleep(_RETRY_S)
        if await notices.show(label, body, key=f"timer:{tid}:{int(time.time())}",
                              urgency="normal" if kind == "sleep" else "critical",
                              sound="" if kind == "sleep" else "alarm",
                              actions=actions, on_action=clicked):
            return True
    _log.error("a %s could not be shown as a notification", kind)
    return False


async def missed(entries: list[dict]) -> None:
    """Say, without a sound, what came due while the computer was asleep or Harbor was
    closed. An alarm hours late must not ring, but it must not vanish either."""
    from service.providers.tasks import notices
    now = time.time()
    lines = []
    for entry in sorted(entries, key=lambda item: item["deadline"]):
        if entry.get("kind") == "sleep" or now - entry["deadline"] > MISSED_WITHIN_S:
            continue
        name = entry.get("label") or ("Alarm" if entry["kind"] == "alarm" else "Timer")
        lines.append(f"{name} ({datetime.fromtimestamp(entry['deadline']).strftime('%-I:%M %p')})")
    if lines:
        await notices.show("Missed while the computer was off or asleep", "\n".join(lines),
                           key=f"timer-missed:{int(now)}")


_waiting: set[asyncio.Task] = set()


def missed_soon(entries: list[dict]) -> None:
    task = asyncio.get_running_loop().create_task(missed(entries))
    _waiting.add(task)
    task.add_done_callback(_waiting.discard)


def pause_media() -> int:
    """Pause every player that is playing, over MPRIS. Blocking. Returns how many."""
    try:
        from service.linux import bus as dbus
    except ImportError:
        return 0
    paused = 0
    try:
        with dbus.connect("session") as bus:
            for name in bus.names():
                if not name.startswith(_MPRIS + "."):
                    continue
                try:
                    if bus.get(name, "/org/mpris/MediaPlayer2", _PLAYER, "PlaybackStatus") == "Playing":
                        bus.call(name, "/org/mpris/MediaPlayer2", _PLAYER, "Pause")
                        paused += 1
                except dbus.BusError:
                    continue            # one player that doesn't answer never stops the rest
    except dbus.BusError:
        _log.info("playback could not be paused: no session bus")
    return paused
