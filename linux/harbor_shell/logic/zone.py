"""This computer's time zone by name, the way the service finds it
(service/attention/detectors.py): $TZ, where /etc/localtime points, then /etc/timezone, which
is all there is where /etc/localtime is a copy of the zone file and not a link to it."""
from __future__ import annotations

import os
from zoneinfo import ZoneInfo


def _loads(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ValueError, OSError, LookupError):
        return False
    return True


def system_zone(localtime: str = "/etc/localtime", named: str = "/etc/timezone") -> str:
    """The IANA name ("Europe/Berlin"), or "" when nothing on this computer says."""
    found = os.environ.get("TZ", "").lstrip(":")
    if found and not found.startswith("/") and _loads(found):
        return found
    try:
        found = os.path.realpath(localtime).partition("zoneinfo/")[2].removeprefix("posix/")
    except OSError:
        found = ""
    if found and _loads(found):
        return found
    try:
        with open(named, encoding="utf-8") as handle:
            found = handle.readline().strip()
    except (OSError, ValueError):
        return ""
    return found if found and not found.startswith("/") and _loads(found) else ""
