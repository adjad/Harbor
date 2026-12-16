"""Which of Day's blocks Harbor writes to a calendar, and what to create, move and remove.

The pure half, ported from app/Sources/HarborApp/DayCalendarSync.swift with the same names in
snake_case. No file, no network and no clock but the ``now`` it is given; day_writer.py is the half
that talks to a calendar. tests/test_linux_day_calendar.py runs the Swift checks against it.

Rules:
- IMPORTANT: only Harbor's own blocks are written: a study block, and a block that comes from a
  task the person kept or one they tapped Harbor to hold. Never an event already on the calendar,
  never an unaccepted suggestion, never time Harbor only guesses is busy, and never a hold Harbor
  made on its own (its words say it stays in Harbor only).
- IMPORTANT: the plan only names events carrying THIS install's marker. A person's own event, an
  event another install wrote, and one with the older marker that has no install id are left
  alone: never updated, never removed.
- IMPORTANT: idempotent. A block with an event is updated in place (matched by block id), never
  created again; a second event for one block is removed.
- IMPORTANT: an event that ended before now is history and is never moved; an event already under
  way is never removed: only one that starts after now is.
- IMPORTANT: a block Harbor keeps re-planning around the clock ("floating") does not move its event
  for a small shift, and is not written while it starts within minutes.
- IMPORTANT: an event of Harbor's the person deleted stays deleted: its block is not written again
  until the time that event had is over (`written`, `removed_by_person`).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable

# A floating block that starts within this long is not written yet: its start moves with the clock.
FLOATING_LEAD = 15 * 60.0
# A floating block's event keeps its time through a shift this small.
FLOATING_TOLERANCE = 5 * 60.0
# A floating block's event that starts within this long stays put when the block slides later the same
# day. Day re-plans an unstarted block with the clock, and every move re-arms the calendar's own alert.
FLOATING_SETTLE = 60 * 60.0
# Any other block's event is moved for a shift of a minute or more.
EXACT_TOLERANCE = 60.0
# Study blocks carry this id prefix (service/study/blocks_api.py).
STUDY_PREFIX = "study-block:"
TITLE_LIMIT = 200

_NEWLINES = re.compile("[\n\r\v\f\x85  ]+")


@dataclass
class Input:
    """A block as Day's plan hands it over."""
    id: str
    title: str
    start: float
    end: float | None
    # The planner's kind: "study", "project", "task" (kept work), "suggestion", "calendar", ...
    kind: str
    task_id: str | None = None
    all_day: bool = False
    # The task has a fixed start the person (or a kept suggestion) set. Study blocks have none.
    pinned: bool = False
    # The service already booked this study block on the calendar; that event stands.
    added_elsewhere: bool = False
    # A time Harbor held on its own: it stays in Harbor.
    harbor_hold: bool = False


@dataclass
class Block:
    """One block to keep on the calendar."""
    id: str
    title: str
    start: float
    end: float
    # Re-planned from the clock: its start can drift.
    floating: bool


@dataclass
class Existing:
    """An event Harbor wrote earlier (its marker named `block_id`)."""
    event_id: str
    block_id: str
    title: str
    start: float
    end: float
    calendar_id: str
    # The install that wrote it (the marker's install part); None for the older marker.
    install_id: str | None = None


@dataclass
class Update:
    event_id: str
    block: Block
    # Also moves the event to the chosen calendar.
    move_calendar: bool


@dataclass
class Plan:
    creates: list[Block] = field(default_factory=list)
    updates: list[Update] = field(default_factory=list)
    # Event ids of Harbor's own events to remove.
    deletes: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.creates or self.updates or self.deletes)


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _same_local_day(a: float, b: float) -> bool:
    return datetime.fromtimestamp(a).date() == datetime.fromtimestamp(b).date()


# --- which blocks are Harbor's own ---

def wanted(inputs: list[Input]) -> list[Block]:
    """The blocks to keep on the calendar, from everything Day shows. Duplicate ids keep the first."""
    seen: set[str] = set()
    out: list[Block] = []
    for item in inputs:
        made = block_from(item)
        if made is None or made.id in seen:
            continue
        seen.add(made.id)
        out.append(made)
    return out


def block_from(item: Input) -> Block | None:
    if (item.all_day or not item.id or not _finite(item.start) or not _finite(item.end)
            or item.end <= item.start or item.added_elsewhere or item.harbor_hold):
        return None
    study = item.kind == "study" and item.id.startswith(STUDY_PREFIX)
    kept = item.task_id is not None and item.kind in ("study", "project", "task")
    if not (study or kept):
        return None
    title = " ".join(part for part in _NEWLINES.split(item.title) if part).strip()
    if not title:
        return None
    return Block(id=item.id, title=title[:TITLE_LIMIT], start=item.start, end=item.end,
                 floating=study or not item.pinned)


# --- what to do on the calendar ---

def plan(wanted: list[Block], existing: list[Existing], scope: tuple[float, float] | None, can_remove: bool,
         calendar_id: str, now: float, install_id: str, removed_by_person: set[str] | frozenset[str] = frozenset(),
         same_day: Callable[[float, float], bool] = _same_local_day) -> Plan:
    """What to create, move and remove.

    `wanted` are the blocks of the plan being synced; `existing` Harbor's own events in the calendar
    over the whole range read; `scope` the stretch the plan covers (its day): a block of Harbor's no
    longer in the plan is removed only when its event lies in the scope, and only with `can_remove`
    (False while the plan can't be trusted to be whole); `removed_by_person` the blocks whose event
    the person deleted: none is written again."""
    result = Plan()
    mine = [event for event in existing if event.install_id == install_id]
    by_block: dict[str, list[Existing]] = {}
    for event in mine:
        if event.block_id:
            by_block.setdefault(event.block_id, []).append(event)
    wanted_ids = {block.id for block in wanted}

    for block in wanted:
        # The one kept: in the chosen calendar, not over yet, nearest the block's time.
        events = sorted(by_block.get(block.id, []), key=lambda e: (
            0 if e.calendar_id == calendar_id else 1, 1 if e.end <= now else 0,
            abs(e.start - block.start), e.event_id))
        if not events:
            if block.end <= now:
                continue
            if block.floating and block.start < now + FLOATING_LEAD:
                continue
            if block.id in removed_by_person:
                continue
            result.creates.append(block)
            continue
        keep = events[0]
        # A second event for the same block is a duplicate: it goes, unless it is history.
        for extra in events[1:]:
            if extra.start > now:
                result.deletes.append(extra.event_id)
        if keep.end <= now:
            # Over: history stays. A block carried to a later day gets an event of its own there, and so
            # does a pinned block the person moved to a new start.
            carried = (not same_day(keep.start, block.start)
                       or (not block.floating and abs(keep.start - block.start) >= EXACT_TOLERANCE))
            if (block.end > now and carried and block.id not in removed_by_person
                    and not (block.floating and block.start < now + FLOATING_LEAD)):
                result.creates.append(block)
            continue
        # A floating block's event about to start (or under way) doesn't chase the block later today.
        settled = (block.floating and keep.start <= now + FLOATING_SETTLE and block.start >= keep.start
                   and same_day(keep.start, block.start))
        tolerance = FLOATING_TOLERANCE if block.floating else EXACT_TOLERANCE
        moved = ((not settled and abs(keep.start - block.start) >= tolerance)
                 or (not block.floating and abs(keep.end - block.end) >= EXACT_TOLERANCE)
                 or (not settled and block.floating
                     and abs((keep.end - keep.start) - (block.end - block.start)) >= tolerance))
        renamed = keep.title != block.title
        elsewhere = keep.calendar_id != calendar_id
        if not (moved or renamed or elsewhere):
            continue
        # A floating block that only drifted keeps the time its event has.
        nxt = block
        if block.floating and not moved:
            nxt = replace(block, start=keep.start, end=keep.end)
        result.updates.append(Update(event_id=keep.event_id, block=nxt, move_calendar=elsewhere))

    if not can_remove or scope is None:
        return result
    for event in mine:
        if event.block_id and event.block_id not in wanted_ids:
            if event.start > now and event.start <= scope[1] and event.end >= scope[0]:
                result.deletes.append(event.event_id)
    return result


def removed_by_person(written: dict[str, float], existing: list[Existing], install_id: str,
                      now: float) -> set[str]:
    """The blocks this install wrote an event for and the person has since deleted: an entry of
    `written` still running whose block has no event of this install's that isn't over yet."""
    live = {e.block_id for e in existing if e.install_id == install_id and e.end > now}
    return {block for block, end in written.items() if end > now and block not in live}


def written(before: dict[str, float], existing: list[Existing], install_id: str, now: float,
            created: list[Block], updated: list[Update], removed: list[str]) -> dict[str, float]:
    """`written` after a run that went through: each block this install has an event for, with the
    latest end its events have after the run, kept until then, so one the person deletes is known for
    deleted. The entry comes from the run's own events alone, at the end each has once the run moved
    it. A block with no event of this install's still to come keeps the entry it had, since its event
    may be one the person deleted. A block whose event Harbor removed itself is forgotten, so it is
    written again if it comes back. `existing` is what the run read before it changed anything."""
    gone = set(removed)
    moved_end = {update.event_id: update.block.end for update in updated}
    mine = [e for e in existing if e.install_id == install_id and e.block_id]
    out = dict(before)
    for event in mine:
        if event.event_id in gone:
            out.pop(event.block_id, None)
    # The run's ends by block: each event not over yet or just moved, and each event just written.
    # An event that was already over and stays put says nothing about a later one the person deleted.
    ran: dict[str, float] = {}
    for event in mine:
        if event.event_id in gone:
            continue
        end = moved_end.get(event.event_id, event.end)
        if not (end > now or event.event_id in moved_end):
            continue
        ran[event.block_id] = max(ran.get(event.block_id, end), end)
    for block in created:
        ran[block.id] = max(ran.get(block.id, block.end), block.end)
    out.update(ran)
    return {block: end for block, end in out.items() if end > now}


def plan_removing_all(existing: list[Existing], now: float, install_id: str) -> Plan:
    """This install's events still ahead (starting after now), to remove once, when the person turns
    the sync off."""
    return Plan(deletes=[e.event_id for e in existing
                         if e.install_id == install_id and e.start > now and e.block_id])


def store_is_whole(loaded: int, expected: int, chosen_loaded: bool, chosen_expected: bool) -> bool:
    """Whether a read of the calendars has loaded enough to plan from: a partly loaded account would
    make this install's events look missing, so every block would be written again."""
    return loaded >= expected and (chosen_loaded or not chosen_expected)


def retries_after_change(waited: bool, changed_since_read: bool) -> bool:
    """Whether a run is tried again because the calendar announced a change: only a run that held
    back, so Harbor's own writes never start a retry of their own."""
    return waited and changed_since_read


# --- the person's choices ---

def off_action(enabled: bool, wrote_events: bool) -> str | None:
    """What a plan update does about the person's choice: with the sync on, nothing special; off,
    nothing at all, and the one removal happens only when something was written."""
    if enabled:
        return None
    return "remove_once" if wrote_events else "nothing"


@dataclass
class Choice:
    """One calendar the picker offers."""
    id: str
    title: str
    # The account it belongs to (a Google address, a server name).
    account: str
    writable: bool
    # The account's own pick for new events.
    is_default: bool = False


@dataclass
class Group:
    account: str
    choices: list[Choice]

    @property
    def id(self) -> str:
        return self.account


def groups(choices: list[Choice]) -> list[Group]:
    """Writable calendars only, grouped by account (accounts and calendars by name)."""
    by_account: dict[str, list[Choice]] = {}
    for choice in choices:
        if choice.writable:
            by_account.setdefault(choice.account or "Other", []).append(choice)
    return [Group(account, sorted(by_account[account], key=lambda c: c.title.casefold()))
            for account in sorted(by_account, key=str.casefold)]


def selection(choices: list[Choice], stored: str | None) -> str | None:
    """The calendar chosen when the picker opens: the stored one if it is still there and writable,
    else the default calendar, else the first writable one."""
    writable = [c for c in choices if c.writable]
    if stored and any(c.id == stored for c in writable):
        return stored
    default = next((c for c in writable if c.is_default), None)
    if default is not None:
        return default.id
    first = groups(choices)
    return first[0].choices[0].id if first else None
