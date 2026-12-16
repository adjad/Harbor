"""Reads every connected calendar and posts one snapshot to the service, the way the Mac
app posts what it reads, so Day, the Brief and Ask see no difference.

Rules:
- A read that overlapped one of Harbor's own changes is thrown away and made again: it
  could bring back an event just cancelled, or drop one just added.
- An account that failed leaves its events as they were and makes the snapshot partial,
  so Day never calls the calendar current. One that is no longer connected has none.
- With no account, or with none that answered, the calendar is reported unavailable with
  the reason, never as empty.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from service.providers.calendar.base import (NOT_CONNECTED, SCOPE_MISSING, CalendarInfo, CalendarProvider,
                                             ProviderError, Snapshot)

_log = logging.getLogger(__name__)

# Day calls a source old after three minutes.
EVERY_S = 90.0
READ_S = 75.0
# A server's list can trail a change it just made.
SETTLE_S = 2.0
# The Mac app's own window: a year back for "when did I last…", a month ahead.
DAYS_BACK, DAYS_AHEAD = 365, 30
NONE_CONNECTED = "No calendar account is connected. Connect one in Settings."


@dataclass
class _Account:
    calendars: list[CalendarInfo] = field(default_factory=list)
    error: str = ""
    kind: str = ""
    read_at: float | None = None


_accounts: dict[str, _Account] = {}
_wake: asyncio.Event | None = None
_loop: asyncio.AbstractEventLoop | None = None
_writes = 0               # changes of Harbor's own under way
_generation = 0           # and how many have started or ended
_last_started = 0.0


def refresh_soon() -> None:
    """Read again now. Safe from any thread; does nothing before `run` has started."""
    wake, loop = _wake, _loop
    if wake is None or loop is None or loop.is_closed():
        return
    loop.call_soon_threadsafe(wake.set)


@contextlib.asynccontextmanager
async def writing():
    """Around every change Harbor makes to a calendar (see the first rule above)."""
    global _writes, _generation
    _writes, _generation = _writes + 1, _generation + 1
    try:
        yield
    finally:
        _writes, _generation = _writes - 1, _generation + 1
        if _loop is not None and not _loop.is_closed():
            _loop.call_later(SETTLE_S, refresh_soon)


def forget(key: str) -> None:
    _accounts.pop(key, None)


def state(key: str) -> tuple[str, str, float | None]:
    """(what is wrong with this account or "", its reason_kind, when it was last read)."""
    known = _accounts.get(key)
    return (known.error, known.kind, known.read_at) if known else ("", "", None)


def known_calendars(key: str) -> list[CalendarInfo]:
    """The account's calendars as last read, for a screen that must not wait."""
    known = _accounts.get(key)
    return list(known.calendars) if known else []


def window(now: float) -> tuple[float, float]:
    """Whole days, so it stays the same all day and an unchanged calendar isn't read again."""
    day = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return ((day - timedelta(days=DAYS_BACK)).timestamp(), (day + timedelta(days=DAYS_AHEAD + 1)).timestamp())


async def _read_one(provider: CalendarProvider, lo: float, hi: float) -> Snapshot | None:
    """One account's events, or None when it could not be read at all."""
    known = _accounts.setdefault(provider.key, _Account())
    try:
        async with asyncio.timeout(READ_S):
            snapshot = await provider.read(lo, hi)
    except TimeoutError:
        known.error, known.kind = f"{provider.label} took too long to answer. Harbor will try again.", ""
        return None
    except ProviderError as exc:
        known.error, known.kind = str(exc), exc.kind
        return None
    except Exception as exc:  # noqa: BLE001 - one broken account never hides the others
        _log.warning("a calendar account could not be read (%s)", type(exc).__name__)
        known.error, known.kind = f"Harbor couldn't read {provider.label}. It will try again.", ""
        return None
    known.calendars, known.read_at, known.error, known.kind = list(snapshot.calendars), time.time(), "", ""
    if snapshot.missing:
        known.error = "Some events couldn't be read from " + ", ".join(snapshot.missing[:5]) + "."
    return snapshot


def _rank(item: dict) -> tuple:
    """Of one meeting on two calendars, the copy Harbor can change stands for both."""
    return (item.get("calendar_writable") is not True, item.get("organizer_is_user") is not True)


def merge(snapshots: list[tuple[CalendarProvider, Snapshot]]) -> tuple[list[dict], list[dict]]:
    """(events, the events Harbor wrote for Day), each meeting once."""
    from service.providers.calendar import accounts
    kept: dict[tuple, dict] = {}
    blocks: dict[tuple, dict] = {}
    for provider, snapshot in snapshots:
        hide = accounts.hidden(provider.key)
        for item in snapshot.items:
            identity = (item.get("uid") or item["source_id"], round(float(item["when_ts"])))
            if (block := item.get("harbor_block")):
                blocks.setdefault(identity, {
                    "block_id": str(block.get("block") or ""), "title": item.get("title") or "",
                    "when_ts": item["when_ts"], "end_ts": item.get("end_ts"), "calendar": item.get("context") or ""})
                continue
            if item.get("calendar_id") in hide:
                continue
            held = kept.get(identity)
            if held is None or _rank(item) < _rank(held):
                kept[identity] = item
    events = [{k: v for k, v in item.items() if k not in ("uid", "ical_uid", "calendar_id", "harbor_block")}
              for identity, item in kept.items() if identity not in blocks]
    for event in events:
        # Just read from the server: no attendee list means nobody is invited. In the store
        # "none" would mean "not known yet", and Harbor won't move such an event.
        if event.get("invitee_count") is None:
            event["invitee_count"] = 0
    return sorted(events, key=lambda e: float(e["when_ts"])), list(blocks.values())


async def _post(body: dict) -> None:
    from service.providers import ingest
    await ingest.ingest_calendar({"source": "calendar", "events": [], **body})


async def read_now() -> bool:
    """Read again before something is decided on it. A read that fails is posted as that, so
    whoever asked sees a calendar that isn't current. False when changes kept overlapping it."""
    for _ in range(3):
        if await read_and_post():
            return True
    return False


async def read_and_post() -> bool:
    """One read of everything. False when it has to be made again (a change of Harbor's
    own overlapped it)."""
    global _last_started
    from service.providers.calendar import accounts
    started = _last_started = max(time.time(), _last_started + 0.001)
    generation = _generation
    providers = await asyncio.to_thread(accounts.providers)
    for gone in set(_accounts) - {p.key for p in providers}:
        forget(gone)
    await asyncio.to_thread(_tools_follow, providers)
    if not providers:
        await _post({"diagnostics": {"authorized": False, "available": False, "reason": NONE_CONNECTED,
                                     "reason_kind": NOT_CONNECTED, "snapshot_started_at": started}})
        return True
    lo, hi = window(started)
    results = await asyncio.gather(*(_read_one(p, lo, hi) for p in providers))
    if _writes or generation != _generation:
        return False
    read = [(p, s) for p, s in zip(providers, results) if s is not None]
    failed = [p for p, s in zip(providers, results) if s is None]
    for provider in failed:
        if _accounts[provider.key].kind in (NOT_CONNECTED, SCOPE_MISSING):
            # Harbor may no longer see this calendar, so it keeps none of it.
            await asyncio.to_thread(_drop, provider)
    if not read:
        first = _accounts[failed[0].key]
        await _post({"diagnostics": {"authorized": True, "available": False, "reason": first.error,
                                     "reason_kind": first.kind, "snapshot_started_at": started}})
        return True
    events, blocks = merge(read)
    diagnostics: dict = {"authorized": True, "snapshot_started_at": started, "coverage_start": lo,
                         "coverage_end": hi, "calendar_count": sum(len(s.calendars) for _, s in read),
                         "events_found": len(events), "harbor_events": len(blocks)}
    if failed or any(s.missing for _, s in read):
        diagnostics["partial"] = True
        diagnostics["reported_calendars"] = [
            {"context": c.name, "account": p.label} for p, s in read for c in s.calendars
            if c.name not in s.missing]
    await _post({"events": events, "harbor_events": blocks, "diagnostics": diagnostics})
    return True


def _tools_follow(providers: list[CalendarProvider]) -> None:
    """Google sign-ins happen outside this part: when a read finds the accounts allow other
    than the tools were last told, they are told again (also what executors.ready sees)."""
    from service.linux import capabilities
    from service.linux.features import calendar as feature
    if feature.stale(providers):
        capabilities.changed("calendar")


def _drop(provider: CalendarProvider) -> None:
    if provider.kind != "google":
        return                       # another kind is dropped when it is disconnected
    from service import google_calendar_source as C
    C.drop_rows(provider.label)


async def run() -> None:
    """The background loop: read, let Day's own sync run, wait for a change or the clock."""
    global _wake, _loop
    _wake, _loop = asyncio.Event(), asyncio.get_running_loop()
    from service.providers import readback
    from service.providers.calendar import accounts, day_writer, executor
    unsettled = 1
    try:
        while True:
            _wake.clear()
            wait = EVERY_S
            try:
                if unsettled:
                    unsettled = await readback.settle(executor.KINDS, executor.look_up)
            except Exception as exc:  # noqa: BLE001 - looked up again next time
                _log.warning("unconfirmed calendar changes could not be looked up (%s)", type(exc).__name__)
            try:
                if not await read_and_post():
                    wait = SETTLE_S
                await accounts.close_stale()
            except Exception as exc:  # noqa: BLE001 - one failed read must not end the loop
                _log.warning("the calendars could not be posted (%s)", type(exc).__name__)
            try:
                await day_writer.run_if_due(await asyncio.to_thread(accounts.providers))
            except Exception as exc:  # noqa: BLE001
                _log.warning("Day's blocks could not be written (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(_wake.wait(), wait)
            except asyncio.TimeoutError:
                pass
    finally:
        _wake = _loop = None
