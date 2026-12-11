"""Optional downloads offered on setup's "Voice and extras" page and in Settings.

Voice, text reading and the NVIDIA engine pack each register one Extra. The screen says
what it is for and how big it is before anything is downloaded. Nothing here starts a
download by itself.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

STATES = ("absent", "getting", "ready", "failed")


@dataclass(frozen=True)
class Status:
    state: str = "absent"
    progress: float | None = None       # 0 to 1 while getting; None when unknown
    detail: str = ""


def _always() -> str:
    return ""


@dataclass(frozen=True)
class Extra:
    id: str
    title: str
    detail: str
    order: int
    size_mb: Callable[[], int]
    status: Callable[[], Status]                     # fast: no network
    get: Callable[[], Awaitable[None]]               # starts it and returns
    stop: Callable[[], Awaitable[None]]
    remove: Callable[[], Awaitable[None]]
    available: Callable[[], str] = _always           # "" shows it; else why it is left out


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


_EXTRAS: dict[str, Extra] = {}
ACTIONS = {"get": ("absent", "failed"), "stop": ("getting",), "remove": ("ready", "failed")}


def register(extra: Extra) -> None:
    _EXTRAS[extra.id] = extra


def unregister(extra_id: str) -> None:
    _EXTRAS.pop(extra_id, None)


def _status(extra: Extra) -> Status:
    try:
        found = extra.status()
        return found if found.state in STATES else Status("failed")
    except Exception as error:  # noqa: BLE001
        log.warning("extras: %s status failed (%s)", extra.id, type(error).__name__)
        return Status("failed", detail="Harbor couldn't check this.")


def _describe(extra: Extra) -> dict[str, Any] | None:
    try:
        if extra.available():
            return None
        size = int(extra.size_mb())
    except Exception as error:  # noqa: BLE001
        log.warning("extras: %s check failed (%s)", extra.id, type(error).__name__)
        return None
    now = _status(extra)
    progress = None if now.progress is None else min(1.0, max(0.0, float(now.progress)))
    return {"id": extra.id, "title": extra.title, "detail": extra.detail, "size_mb": size,
            "state": now.state, "progress": progress, "note": now.detail}


def listing() -> list[dict[str, Any]]:
    ordered = sorted(_EXTRAS.values(), key=lambda extra: (extra.order, extra.id))
    return [row for extra in ordered if (row := _describe(extra)) is not None]


async def act(extra_id: str, action: str) -> None:
    extra = _EXTRAS.get(extra_id)
    if extra is None or _describe(extra) is None:
        raise Refused(404, "That download isn't available on this computer.")
    if action not in ACTIONS:
        raise Refused(400, "Harbor couldn't read that request.")
    if _status(extra).state not in ACTIONS[action]:
        return      # already so: a second click changes nothing
    try:
        await {"get": extra.get, "stop": extra.stop, "remove": extra.remove}[action]()
    except Exception as error:  # noqa: BLE001
        log.warning("extras: %s %s failed (%s)", extra.id, action, type(error).__name__)
        raise Refused(502, "That didn't work. Check your connection and try again.") from None
