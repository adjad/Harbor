"""The calendars of this computer's own calendar service (Evolution Data Server), read only.
Off until the person turns it on.

The library belongs to the desktop, so a small program run by the system's Python reads them
(eds_helper.py) and hands over iCalendar text; the rest is the code every calendar shares.
Its interface can't make a change only against the version that was read, so Harbor doesn't
write there: the same account connected to Harbor itself can be changed.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from service.providers.calendar import ical
from service.providers.calendar.base import CalendarInfo, ProviderError
from service.providers.calendar.ics import DAY, _ReadOnly

UNAVAILABLE = "eds_unavailable"
SYSTEM_PYTHON = "/usr/bin/python3"
HELPER = Path(__file__).with_name("eds_helper.py")
_SECONDS = 60
_MAX_ANSWER = 64 * 1024 * 1024
MISSING = ("This computer's calendar service isn't installed, or its Python support isn't. On Debian and Ubuntu "
           "that is gir1.2-ecal-2.0, on Fedora evolution-data-server and python3-gobject.")
# What the desktop's library needs. Harbor's own paths (its Python, its libraries) stay out.
_ENV = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TZ", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_DATA_DIRS", "XDG_CURRENT_DESKTOP")


async def ask(request: dict) -> list[dict]:
    """The calendars the helper answered with. ProviderError when it couldn't."""
    if not os.access(SYSTEM_PYTHON, os.X_OK):
        raise ProviderError(MISSING, UNAVAILABLE)
    process = None
    try:
        async with asyncio.timeout(_SECONDS):
            process = await asyncio.create_subprocess_exec(
                SYSTEM_PYTHON, "-I", "-X", "utf8", str(HELPER), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, cwd="/",
                env={"PATH": "/usr/bin:/bin", **{k: os.environ[k] for k in _ENV if k in os.environ}})
            process.stdin.write(json.dumps(request).encode())
            process.stdin.close()
            said = bytearray()
            while chunk := await process.stdout.read(1 << 16):
                said += chunk
                if len(said) > _MAX_ANSWER:
                    raise ValueError
            await process.wait()
        body = await asyncio.to_thread(json.loads, bytes(said))
        if body.get("ok") is True:
            return [entry for entry in body["calendars"] if isinstance(entry, dict) and entry.get("id")]
        missing = body.get("why") == "missing"
    except (OSError, ValueError, KeyError, AttributeError, TimeoutError):
        missing = False
    finally:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
    raise ProviderError(MISSING, UNAVAILABLE) if missing else ProviderError(
        "This computer's calendar service didn't answer. Harbor will try again.")


class EvolutionProvider(_ReadOnly):
    kind = "eds"
    prefix = "eds"

    def _info(self, entry: dict) -> CalendarInfo:
        name, owner = str(entry.get("name") or "Calendar"), str(entry.get("owner") or "")
        # Every account has a calendar called "Personal" or the like.
        return CalendarInfo(id=f"eds:{entry['id']}", name=(f"{name} ({owner})" if owner and owner != name else name)[:200],
                            writable=False)

    async def calendars(self) -> list[CalendarInfo]:
        return [self._info(entry) for entry in await ask({"do": "calendars"})]

    async def _load(self, start: float, end: float):
        answered = await ask({"do": "read", "start": start - DAY, "end": end + DAY})

        def parse():
            loaded, missing = [], []
            for entry in answered:
                info = self._info(entry)
                if entry.get("failed") or not isinstance(entry.get("events"), list):
                    missing.append(info.name)
                    continue
                # One event's changed occurrences come apart, and have to be read together.
                text = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + "".join(
                    part.strip() + "\r\n" for part in entry["events"]) + "END:VCALENDAR\r\n"
                try:
                    calendar = ical.parse(text.encode())
                except ical.ICalError:
                    missing.append(info.name)
                    continue
                self._mine[info.id] = {str(entry.get("me") or "").casefold()} - {""}
                loaded.append((info, [calendar]))
            return loaded, missing
        return await asyncio.to_thread(parse)
