"""Writes the blocks Day plans into a calendar the person picked, through a calendar provider.

The I/O half of Day's calendar sync (the rules are day_plan.py, ported from the Mac app). When the
person has turned it on, today's blocks are turned into what to create, move and remove and applied
to the calendar they chose.

Rules:
- IMPORTANT: off until the person says yes. While it is off a run does nothing at all: no calendar
  read, no write. The one removal of Harbor's upcoming events runs when the choice goes from on to
  off, and only if Harbor wrote any (`wrote_events`).
- IMPORTANT: only an event carrying THIS install's marker is ever changed, checked on the snapshot
  and again on the event just before the write. Another install's event, one with the older marker
  and the person's own are never touched, and neither is any event with invitees or a repeat.
- IMPORTANT: a write whose outcome is unknown is remembered (`pending`, saved before the create is
  sent) and never repeated blindly: the next run looks the event up by its uid first, and a block
  with a lookup that failed is not created again until the lookup works.
- IMPORTANT: one run at a time, and at most one every MIN_GAP seconds.
- IMPORTANT: a calendar that was not read completely holds the run back: Harbor's events in the part
  not read would look missing, and every block would be written again.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from service import paths
from service.linux import executors
from service.providers.calendar import day_plan, rules
from service.providers.calendar.base import (CalendarProvider, Found, NewEvent, NotWritten,
                                             ProviderError)

log = logging.getLogger(__name__)

MIN_GAP = 30.0
# How much of the calendar is read: from the start of yesterday, this far ahead.
WINDOW_DAYS = 60
# Writes in one run; the rest wait for the next one.
MAX_WRITES = 60
MARKER_PREFIX = "harbor-day://block/"

PROBLEM_PARTIAL = "Your calendar wasn't read completely, so Harbor added nothing this time."
PROBLEM_CHOSEN = "The calendar you chose can't be changed. Pick another one in settings."
PROBLEM_ACCOUNT = "The calendar account you picked isn't connected. Connect it again in settings."
PROBLEM_READ_ONLY = "That calendar account can't be changed from this computer. Pick another one in settings."
PROBLEM_ZONE = "Harbor can't tell which time zone this computer uses, so it added nothing to your calendar."
PROBLEM_DAY = "Harbor couldn't read today's plan, so it added nothing to your calendar."
PROBLEM_SOME = "Some of Harbor's blocks could not be added to your calendar."
PROBLEM_UNSURE = ("Harbor isn't sure every change reached your calendar. "
                  "It will check before it changes anything more.")
PROBLEM_LEFT = "Harbor can't reach the calendar it added blocks to, so they are still there."
PROBLEM_BROKEN = "Something went wrong while adding blocks to your calendar."

# The server refused, or Harbor is quitting (executors.unwaited): nothing was written, and the next
# run tries again.
_NOTHING_WRITTEN = (NotWritten, executors.NotNow)


class Hold(Exception):
    """A run that does nothing; ``str(exc)`` is the sentence for the settings screen."""


@dataclass
class PlanInputs:
    """Day's blocks for one day, as the sync reads them."""
    inputs: list[day_plan.Input] = field(default_factory=list)
    # The stretch of the plan's day, in its own time zone.
    scope: tuple[float, float] | None = None
    # Whether the plan is whole enough to remove a block's event for being absent from it.
    can_remove: bool = False
    # IANA name of this computer's zone, put on the events written.
    time_zone: str = ""


@dataclass
class SyncResult:
    created: int = 0
    moved: int = 0
    removed: int = 0
    # Events left alone because a rule refused them (invitees, a repeat, changed since read).
    left: int = 0
    failed: int = 0
    unknown: int = 0
    problem: str = ""
    # Why nothing ran: "busy", "paced", "day over", "off".
    skipped: str = ""

    @property
    def changed(self) -> bool:
        return bool(self.created or self.moved or self.removed)


def _default_state() -> dict:
    return {"enabled": False, "account_key": "", "calendar_id": "", "install": "", "written": {},
            "wrote_events": False, "pending": {}, "cleanup": [], "problem": "", "last_run": 0.0,
            "last": {}}


def _settings_path():
    return paths.MOE_DIR / "calendar" / "day_plan.json"


def _read_state() -> dict:
    state = _default_state()
    try:
        data = json.loads(_settings_path().read_text())
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        for key, default in state.items():
            if isinstance(data.get(key), type(default)):
                state[key] = data[key]
    state["written"] = {k: float(v) for k, v in state["written"].items()
                        if isinstance(k, str) and isinstance(v, (int, float)) and math.isfinite(v)}
    state["pending"] = {k: v for k, v in state["pending"].items() if isinstance(v, dict)}
    return state


def _write_state(state: dict) -> None:
    paths.private_write_bytes(_settings_path(), json.dumps(state).encode("utf-8"))


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _fold(text: str) -> str:
    return " ".join(str(text).split())


def block_uid(install: str, block_id: str, calendar_id: str, start: float) -> str:
    """The same for the same block, calendar and start, so a second attempt at one create finds the
    first. A block carried to another time gets another uid, so it never collides with its old event."""
    raw = f"{install}\0{block_id}\0{calendar_id}\0{int(round(start))}".encode()
    return hashlib.sha256(raw).hexdigest()[:32] + "@harbor-day"


def _foreign_marker(found: Found, install: str) -> bool:
    """Whether the event itself shows a marker that is not this install's. An event whose facts show
    none is judged by the snapshot that listed it."""
    notes = found.facts.notes or ""
    for text in (found.facts.url or "", notes.split("\n", 1)[0]):
        at = text.find(MARKER_PREFIX)
        if at < 0:
            continue
        parts = (text[at + len(MARKER_PREFIX):].split() or [""])[0].split("/")
        if len(parts) != 2 or unquote(parts[0]) != install:
            return True
    return False


# --- Day's plan as the Day screen's route serves it ---

def _local_zone() -> str | None:
    from service.attention import detectors
    return detectors.local_timezone()


def _day_snapshot(day: str, timezone: str) -> dict:
    from service.assistant import today_api
    return today_api.snapshot(day, timezone)


def _day_scope(day: str, timezone: str) -> tuple[float, float] | None:
    try:
        zone = ZoneInfo(timezone)
        first = datetime.strptime(day, "%Y-%m-%d")
        lo = first.replace(tzinfo=zone).timestamp()
        hi = (first + timedelta(days=1)).replace(tzinfo=zone).timestamp()
    except (ValueError, KeyError, OSError):
        return None
    return (lo, hi)


def plan_inputs_from_day(result: dict) -> PlanInputs:
    """What the app passes the sync, from the Day plan the route returns: the workspace's proposed
    blocks (the plan's own blocks without one) plus the study blocks the plan carries beside them;
    a block is pinned when its task has a fixed start; the scope is the plan's day."""
    blocks = [b for b in (result.get("blocks") or []) if isinstance(b, dict)]
    workspace = result.get("workspace")
    proposed = workspace.get("proposed_plan") if isinstance(workspace, dict) else None
    planned = proposed.get("blocks") if isinstance(proposed, dict) else None
    if isinstance(planned, list):
        planned = [b for b in planned if isinstance(b, dict)]
        ids = {b.get("id") for b in planned}
        shown = planned + [b for b in blocks if b.get("kind") == "study" and b.get("id") not in ids]
    else:
        shown = blocks
    pinned: dict = {}
    for task in result.get("tasks") or []:
        if isinstance(task, dict):
            pinned.setdefault(task.get("id"), task.get("pinned_start") is not None)
    inputs = []
    for b in shown:
        if not isinstance(b.get("id"), str) or not isinstance(b.get("title"), str) or not _finite(b.get("start")):
            continue
        task_id = b.get("task_id") if isinstance(b.get("task_id"), str) else None
        inputs.append(day_plan.Input(
            id=b["id"], title=b["title"], start=float(b["start"]),
            end=float(b["end"]) if _finite(b.get("end")) else None,
            kind=str(b.get("kind") or ""), task_id=task_id, all_day=b.get("all_day") is True,
            pinned=bool(task_id and pinned.get(task_id)), added_elsewhere=b.get("added") is True,
            harbor_hold=b.get("harbor_hold") is True))
    timezone = str(result.get("timezone") or "")
    calendar = (result.get("sources") or {}).get("calendar")
    return PlanInputs(inputs=inputs, scope=_day_scope(str(result.get("day") or ""), timezone),
                      can_remove=isinstance(calendar, dict) and calendar.get("ready") is True,
                      time_zone=timezone)


async def todays_plan_inputs(now: float) -> PlanInputs:
    """Today's blocks from the one function the Day screen's route reads (today_api.snapshot)."""
    zone = await asyncio.to_thread(_local_zone)
    if not zone:
        raise Hold(PROBLEM_ZONE)
    try:
        day = datetime.fromtimestamp(now, ZoneInfo(zone)).strftime("%Y-%m-%d")
        result = await asyncio.to_thread(_day_snapshot, day, zone)
        return plan_inputs_from_day(result)
    except Exception:  # noqa: BLE001 - any failure to plan holds the run, never fatal
        log.debug("Day's plan could not be read for the calendar", exc_info=True)
        raise Hold(PROBLEM_DAY)


# --- the writer ---

class DayCalendarWriter:
    def __init__(self) -> None:
        self._state: dict | None = None
        self._lock = asyncio.Lock()
        self._last_started: float | None = None

    # state

    async def _load(self) -> dict:
        if self._state is None:
            state = await asyncio.to_thread(_read_state)
            if not state["install"]:
                state["install"] = str(uuid.uuid4())
                await asyncio.to_thread(_write_state, state)
            self._state = state
        return self._state

    async def _save(self) -> None:
        if self._state is not None:
            await asyncio.to_thread(_write_state, self._state)

    async def configure(self, *, enabled: bool | None = None, account_key: str | None = None,
                        calendar_id: str | None = None) -> dict:
        """The person's choices. A calendar chosen is kept when it is turned off. Moving to another
        account leaves the old one's events to be removed the next time that account is reachable."""
        state = await self._load()
        if account_key is not None and account_key != state["account_key"]:
            wrote = state["wrote_events"] or state["pending"]        # a block whose answer was lost may be there
            if state["account_key"] and wrote and state["account_key"] not in state["cleanup"]:
                state["cleanup"].append(state["account_key"])
            state.update(account_key=account_key, written={}, wrote_events=False, pending={})
        if calendar_id is not None:
            state["calendar_id"] = calendar_id
        if enabled is not None:
            state["enabled"] = bool(enabled)
            self._last_started = None
        state["problem"] = ""
        await self._save()
        return await self.status()

    async def status(self) -> dict:
        """What the settings screen shows."""
        state = await self._load()
        return {"enabled": state["enabled"], "account_key": state["account_key"],
                "calendar_id": state["calendar_id"], "problem": state["problem"] or None,
                "last_run": state["last_run"] or None, "last": dict(state["last"]),
                "waiting": bool(state["pending"]), "wrote_events": state["wrote_events"],
                "cleanup_waiting": bool(state["cleanup"])}

    async def choices(self, providers) -> dict:
        """The writable calendars of every connected account, grouped by account, for the picker."""
        state = await self._load()
        groups, unavailable = [], []
        for provider in _providers(providers):
            if not provider.writes:
                continue
            try:
                calendars = await provider.calendars()
            except ProviderError:
                unavailable.append(provider.label)
                continue
            options = [day_plan.Choice(id=c.id, title=c.name, account=provider.label, writable=c.writable,
                                       is_default=c.primary) for c in calendars]
            for group in day_plan.groups(options):
                groups.append({"account_key": provider.key, "account": group.account,
                               "selected": day_plan.selection(options, state["calendar_id"]
                                                              if provider.key == state["account_key"] else None),
                               "calendars": [{"id": c.id, "name": c.title, "default": c.is_default}
                                             for c in group.choices]})
        groups.sort(key=lambda g: g["account"].casefold())
        return {"groups": groups, "unavailable": unavailable}

    # running

    def _paced(self, now: float) -> bool:
        return self._last_started is not None and 0 <= now - self._last_started < MIN_GAP

    async def run_if_due(self, providers, *, now: float | None = None) -> SyncResult | None:
        """What the parent's loop calls. Does nothing, cheaply, while the sync is off and has nothing
        to remove, while a run is under way, or inside the pacing gap."""
        now = time.time() if now is None else now
        if self._lock.locked():
            return None
        state = await self._load()
        if self._paced(now):
            return None
        available = {p.key: p for p in _providers(providers)}
        if state["cleanup"]:
            await self._cleanup(available, now)
        if not state["enabled"] and not state["wrote_events"] and not state["pending"]:
            return None
        provider = available.get(state["account_key"])
        if provider is None:
            if state["problem"] != PROBLEM_ACCOUNT:
                state["problem"] = PROBLEM_ACCOUNT
                await self._save()
            return None
        inputs = PlanInputs()
        if state["enabled"]:
            try:
                inputs = await todays_plan_inputs(now)
            except Hold as hold:
                state["problem"] = str(hold)
                state["last_run"] = now
                await self._save()
                return None
        return await self.sync(inputs, provider, now=now)

    async def sync(self, plan_inputs: PlanInputs, provider: CalendarProvider, *, now: float) -> SyncResult:
        if self._lock.locked():
            return SyncResult(skipped="busy")
        async with self._lock:
            state = await self._load()
            if self._paced(now):
                return SyncResult(skipped="paced")
            self._last_started = now
            try:
                result = await (self._apply(plan_inputs, provider, now) if state["enabled"]
                                else self._turn_off(provider, now))
            except Hold as hold:
                result = SyncResult(problem=str(hold))
            except Exception as exc:  # noqa: BLE001 - never fatal, and never logs what an event says
                log.warning("Day calendar sync failed (%s)", type(exc).__name__)
                result = SyncResult(problem=PROBLEM_BROKEN)
            state["problem"] = result.problem
            if not result.skipped:
                state["last_run"] = now
                state["last"] = {k: getattr(result, k) for k in ("created", "moved", "removed", "left",
                                                                 "failed", "unknown")}
            await self._save()
            return result

    # reading

    async def _read_own(self, provider: CalendarProvider, install: str, now: float):
        """(this install's events, as the plan reads them; their snapshot rows by event id; the snapshot)."""
        day = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        start = (day - timedelta(days=1)).timestamp()
        try:
            snapshot = await provider.read(start, start + WINDOW_DAYS * 86400)
        except ProviderError as exc:
            raise Hold(str(exc)) from exc
        if snapshot.missing:
            raise Hold(PROBLEM_PARTIAL)
        marked = [i for i in snapshot.items if isinstance(i, dict) and isinstance(i.get("harbor_block"), dict)]
        counts: dict = {}
        for item in marked:
            counts[item.get("source_id")] = counts.get(item.get("source_id"), 0) + 1
        existing, rows = [], {}
        for item in marked:
            mark = item["harbor_block"]
            source_id, block_id = item.get("source_id"), mark.get("block")
            if (mark.get("install") != install or not isinstance(block_id, str) or not block_id
                    or not isinstance(source_id, str) or counts[source_id] != 1 or item.get("all_day")
                    or not _finite(item.get("when_ts")) or not _finite(item.get("end_ts"))):
                continue
            rows[source_id] = item
            existing.append(day_plan.Existing(
                event_id=source_id, block_id=block_id, title=_fold(item.get("title") or ""),
                start=float(item["when_ts"]), end=float(item["end_ts"]),
                calendar_id=str(item.get("calendar_id") or ""), install_id=install))
        return existing, rows, snapshot

    async def _resolve_pending(self, provider: CalendarProvider, state: dict):
        """Looks up every create of an earlier run whose outcome was unknown. Returns the blocks that
        did land and the ids of blocks whose lookup failed (not created again until it works)."""
        landed: list[day_plan.Block] = []
        blocked: set[str] = set()
        for uid, entry in list(state["pending"].items()):
            if entry.get("account_key") != provider.key:
                continue
            block = entry.get("block") or {}
            try:
                found = await provider.find_uid(str(entry.get("calendar_id") or ""), uid)
            except ProviderError:
                blocked.add(str(block.get("id")))
                continue
            state["pending"].pop(uid)
            if found is not None and all(_finite(block.get(k)) for k in ("start", "end")):
                landed.append(day_plan.Block(id=str(block.get("id")), title=str(block.get("title") or ""),
                                             start=block["start"], end=block["end"],
                                             floating=bool(block.get("floating"))))
        return landed, blocked

    # one event

    async def _live(self, provider, row: dict, install: str) -> Found | None | str:
        """The event as the server holds it now, if it is still the one read and safe to change;
        None when it is gone; else the word for why it is left alone."""
        try:
            found = await provider.find(row["source_id"], float(row["when_ts"]))
        except ProviderError:
            return "failed"
        if found is None:
            return None
        if (found.invitees > 0 or found.recurring or _foreign_marker(found, install)
                or not rules.same_title(found.facts.title, row.get("title") or "")
                or not abs(found.facts.start - float(row["when_ts"])) < 1):
            return "left"
        return found

    async def _remove(self, provider, row: dict, install: str) -> str:
        found = await self._live(provider, row, install)
        if found is None:
            return "gone"
        if isinstance(found, str):
            return found
        if rules.delete_refusal(found):
            return "left"
        try:
            with executors.unwaited():
                await provider.remove(found)
        except _NOTHING_WRITTEN:
            return "failed"
        except Exception:  # noqa: BLE001 - anything else may have gone through
            return "unknown"
        try:
            after = await provider.find(row["source_id"], float(row["when_ts"]))
        except ProviderError:
            return "unknown"
        return "unknown" if after is not None else "ok"

    async def _move(self, provider, row: dict, update: day_plan.Update, install: str) -> str:
        found = await self._live(provider, row, install)
        if found is None:
            return "gone"
        if isinstance(found, str):
            return found
        block = update.block
        renamed = block.title != _fold(row.get("title") or "")
        if rules.move_refusal(found, title=row.get("title") or "", start=float(row["when_ts"]),
                              invitees=found.invitees, start_taken=False, notifies=provider.notifies_invitees):
            return "left"
        try:
            with executors.unwaited():
                await provider.move(found, block.start, block.end, title=block.title if renamed else None)
        except _NOTHING_WRITTEN:
            return "failed"
        except Exception:  # noqa: BLE001
            return "unknown"
        try:
            after = await provider.find(row["source_id"], block.start)
        except ProviderError:
            return "unknown"
        expected = dataclasses.replace(found.facts, title=block.title) if renamed else found.facts
        if after is None or rules.mismatch(expected, after.facts, block.start, block.end):
            return "unknown"
        return "ok"

    async def _create(self, provider, state: dict, calendar_id: str, block: day_plan.Block, time_zone: str,
                      confirm: bool = False) -> str:
        """Saves the intent first, so a create that dies half way is looked up, not repeated."""
        install = state["install"]
        uid = block_uid(install, block.id, calendar_id, block.start)
        state["pending"][uid] = {"account_key": provider.key, "calendar_id": calendar_id,
                                 "block": dataclasses.asdict(block)}
        await self._save()
        event = NewEvent(uid=uid, title=block.title, start=block.start, end=block.end, time_zone=time_zone,
                         block=(install, block.id))
        try:
            with executors.unwaited():
                await provider.create(calendar_id, event)
        except _NOTHING_WRITTEN:
            state["pending"].pop(uid, None)
            return "failed"
        except Exception:  # noqa: BLE001 - the pending entry stays: the next run looks it up
            return "unknown"
        if confirm:
            try:
                if await provider.find_uid(calendar_id, uid) is None:
                    return "unknown"
            except ProviderError:
                return "unknown"
        state["pending"].pop(uid, None)
        return "ok"

    # a run

    async def _apply(self, inputs: PlanInputs, provider: CalendarProvider, now: float) -> SyncResult:
        state = self._state
        if not provider.writes:
            raise Hold(PROBLEM_READ_ONLY)
        if provider.key != state["account_key"]:
            raise Hold(PROBLEM_ACCOUNT)
        if inputs.scope is not None and inputs.scope[1] <= now:
            return SyncResult(skipped="day over")   # a day that is over is history
        install = state["install"]
        landed, blocked = await self._resolve_pending(provider, state)
        existing, rows, snapshot = await self._read_own(provider, install, now)
        calendars = snapshot.calendars or await provider.calendars()
        by_id = {c.id: c for c in calendars}
        chosen = by_id.get(state["calendar_id"]) if state["calendar_id"] else (
            next((c for c in calendars if c.primary and c.writable), None)
            or next((c for c in calendars if c.writable), None))
        if chosen is None or not chosen.writable:
            raise Hold(PROBLEM_CHOSEN)
        blocks = day_plan.wanted(inputs.inputs)
        for block in blocks:
            block.title = _fold(block.title)
        gone_by_person = day_plan.removed_by_person(state["written"], existing, install, now)
        made = day_plan.plan(blocks, existing, inputs.scope, inputs.can_remove, chosen.id, now, install,
                             removed_by_person=gone_by_person)
        made.creates = [b for b in made.creates if b.id not in blocked]
        result = SyncResult()
        created, updated, removed = list(landed), [], []
        budget = MAX_WRITES

        def tally(outcome: str) -> None:
            if outcome in ("failed", "unknown", "left"):
                setattr(result, outcome, getattr(result, outcome) + 1)

        for block in made.creates:
            if budget <= 0:
                break
            budget -= 1
            outcome = await self._create(provider, state, chosen.id, block, inputs.time_zone)
            if outcome == "ok":
                created.append(block)
                result.created += 1
                state["wrote_events"] = True
            tally(outcome)
        for update in made.updates:
            row = rows.get(update.event_id)
            if row is None or budget <= 0:
                continue
            budget -= 1
            if update.move_calendar:
                # Another calendar: the new event first and read back, then the old one goes.
                live = await self._live(provider, row, install)
                if live is None:
                    continue
                if isinstance(live, str) or rules.delete_refusal(live):
                    tally(live if isinstance(live, str) else "left")
                    continue
                outcome = await self._create(provider, state, chosen.id, update.block, inputs.time_zone,
                                             confirm=True)
                tally(outcome)
                if outcome != "ok":
                    continue
                created.append(update.block)
                result.created += 1
                state["wrote_events"] = True
                outcome = await self._remove(provider, row, install)
                tally(outcome)
                if outcome == "ok":
                    removed.append(update.event_id)
                    result.removed += 1
                continue
            outcome = await self._move(provider, row, update, install)
            if outcome == "ok":
                updated.append(update)
                result.moved += 1
            tally(outcome)
        for event_id in made.deletes:
            row = rows.get(event_id)
            if row is None or budget <= 0:
                continue
            budget -= 1
            outcome = await self._remove(provider, row, install)
            if outcome == "ok":
                removed.append(event_id)
                result.removed += 1
            tally(outcome)
        if landed:
            state["wrote_events"] = True
        state["written"] = day_plan.written(state["written"], existing, install, now, created, updated, removed)
        result.problem = PROBLEM_UNSURE if result.unknown else PROBLEM_SOME if result.failed else ""
        return result

    # off

    async def _remove_all(self, provider: CalendarProvider, state: dict, now: float) -> SyncResult:
        """Removes every event of this install's still ahead: the one removal when the sync goes off."""
        install = state["install"]
        await self._resolve_pending(provider, state)
        existing, rows, _ = await self._read_own(provider, install, now)
        result = SyncResult()
        for event_id in day_plan.plan_removing_all(existing, now, install).deletes:
            outcome = await self._remove(provider, rows[event_id], install)
            if outcome == "ok":
                result.removed += 1
            elif outcome in ("failed", "unknown", "left"):
                setattr(result, outcome, getattr(result, outcome) + 1)
        return result

    async def _turn_off(self, provider: CalendarProvider, now: float) -> SyncResult:
        state = self._state
        if day_plan.off_action(False, state["wrote_events"] or bool(state["pending"])) != "remove_once":
            return SyncResult(skipped="off")
        if provider.key != state["account_key"]:
            raise Hold(PROBLEM_LEFT)
        result = await self._remove_all(provider, state, now)
        # Cleared only once the removal went through, so a later run tries again.
        if not (result.failed or result.unknown or result.left):
            state["wrote_events"] = False
            state["written"] = {}
            state["pending"] = {k: v for k, v in state["pending"].items()
                                if v.get("account_key") != provider.key}
        else:
            result.problem = PROBLEM_UNSURE if result.unknown else PROBLEM_SOME
        return result

    async def _cleanup(self, available: dict, now: float) -> None:
        """Removes what was written to an account the person has since moved away from."""
        async with self._lock:
            state = self._state
            self._last_started = now
            for key in list(state["cleanup"]):
                provider = available.get(key)
                if provider is None:
                    continue
                try:
                    result = await self._remove_all(provider, state, now)
                except (Hold, ProviderError):
                    continue
                if not (result.failed or result.unknown or result.left):
                    state["cleanup"].remove(key)
            await self._save()


def _providers(providers) -> list[CalendarProvider]:
    return list(providers.values()) if isinstance(providers, dict) else list(providers)


writer = DayCalendarWriter()
status = writer.status
configure = writer.configure
choices = writer.choices
sync = writer.sync
run_if_due = writer.run_if_due
