"""The evening check-in card, the weekly goal pulse, and the one-tap Cancel with its Undo window.

Port of app/Sources/HarborApp/CheckInCancel.swift and the pure parts of CheckInView.swift (the card's types,
CheckInModel, the wording the views show, TodayBlock.calendarEvent). Nothing here needs typing: each
planned task takes one tap (Done, Tomorrow, Drop), each of tomorrow's events one tap (Keep, Move, Cancel),
and the goal pulse one tap (On track, Behind, Done).

Cancel cancels: the row becomes an Undo bar for five seconds, then the exact occurrence is removed through
POST /assistant/checkin/cancel_event and read back. The wait lives in CheckInModel rather than in the view,
so closing the panel or switching tabs during it neither drops the cancel nor hurries it. Quitting inside
the window drops it: nothing is cancelled. A cancel of an event with invitees notifies people, so the rules
are exact: the request is sent once, only after the window, never after Undo, and a second Cancel on the
same event never sends a second one.

There are no threads and no event loop here. A model is given

  api      get(path, query, done), post(path, body, done), delete(path, body, done); each calls
           done(status, json) later. status 0 means no reply; json may then name why, as
           {"transport": "cannotConnectToHost"} when the request never left (anything else is taken as a
           request that may have reached the service).
  now      a callable returning epoch seconds.
  later    later(seconds, fn) -> handle with cancel(); fn runs once, later, unless cancelled.
  changed  called after every change to what a view shows.
"""
from __future__ import annotations

import enum
import math
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Callable, ClassVar
from zoneinfo import ZoneInfo

from .brief_summary import _is_newline, _is_white, _split


# ---------------------------------------------------------------------------------------------------
# Lenient reading of JSON, as Swift's `as? NSNumber`, `as? Bool` and `as? String` read it.

def _number(value: Any) -> float | None:
    if isinstance(value, (bool, int, float)):
        return float(value)
    return None


def _int_value(value: Any) -> int | None:
    n = _number(value)
    if n is None:
        return None
    return int(n) if math.isfinite(n) else 0


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    return None


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _dict_rows(value: Any) -> list[dict[str, Any]]:
    """`as? [[String: Any]] ?? []`: the whole array must be objects."""
    if isinstance(value, list) and all(isinstance(v, dict) for v in value):
        return value
    return []


# ---------------------------------------------------------------------------------------------------
# CheckInCancel

class BlockedControl(enum.Enum):
    """What the row shows in Cancel's place when a one-tap Cancel isn't offered."""
    CANCEL = "cancel"        # offered
    READ_ONLY = "readOnly"   # a subscribed/read-only calendar: nothing can be done from here
    DECLINE = "decline"      # someone else's event: "Decline in your calendar"
    OPEN = "open"            # not synced / organizer unknown: "Open in your calendar"


@dataclass(frozen=True)
class MenuCancel:
    """"Cancel event": the 5-second Undo, then the verified cancel."""
    CASE: ClassVar[str] = "cancel"


@dataclass(frozen=True)
class MenuMove:
    """"Move…": the check-in card's Move sub-panel."""
    CASE: ClassVar[str] = "move"


@dataclass(frozen=True)
class MenuReason:
    """A disabled line: why neither is offered."""
    CASE: ClassVar[str] = "reason"
    value: str


@dataclass(frozen=True)
class MenuDecline:
    """Someone else's event."""
    CASE: ClassVar[str] = "decline"


@dataclass(frozen=True)
class MenuOpen:
    """The exact occurrence, in the calendar."""
    CASE: ClassVar[str] = "open"


MenuEntry = MenuCancel | MenuMove | MenuReason | MenuDecline | MenuOpen


@dataclass(frozen=True)
class Failure:
    # The service's detail.outcome (not_found, not_allowed, not_current, unknown, unavailable, failed), or
    # from this side: unreachable (the request never left), no_answer (it may have), invalid, changed.
    outcome: str
    message: str

    @property
    def is_uncertain(self) -> bool:
        """The cancel may have happened: the request reached the service (or may have) and no verified
        answer came back. The card then offers no tap that would send another one; the person checks the
        calendar."""
        return self.outcome == "unknown" or self.outcome == "no_answer"

    @property
    def can_retry(self) -> bool:
        """Try again is offered only when nothing was cancelled and a retry could succeed. Never after an
        uncertain outcome, for a missing event, for one that isn't the user's to cancel, or for a malformed
        body."""
        return self.outcome in ("not_current", "unavailable", "failed", "unreachable", "changed")


class CheckInCancel:
    """The Cancel's wording, the request it sends and how the service's answer is read."""
    # How long Undo stays before the cancel is sent (user decision, 2026-10-18).
    UNDO_WINDOW: float = 5.0
    # How long the card waits for the service's answer. The service itself waits up to 8 s for the app to
    # reconnect and 45 s for the app's answer, so giving up sooner would call a cancel that may still
    # complete a failure.
    REQUEST_TIMEOUT: float = 70.0
    # Transport errors that prove the request never reached the service, by the name the api reports. A
    # connection lost mid-request is not one: the service may have handed the cancel on and died while
    # waiting for the answer.
    NOT_SENT: frozenset[str] = frozenset({"cannotConnectToHost", "cannotFindHost", "dnsLookupFailed",
                                          "notConnectedToInternet"})

    BlockedControl = BlockedControl
    Failure = Failure

    @staticmethod
    def undo_label(invitee_count: int) -> str:
        """The bar while Undo is still possible. The count is what the service synced for this
        occurrence; the same number goes back in the request."""
        if invitee_count <= 0:
            return "Cancelled"
        return f"Cancelled · its {invitee_count} invitee{'' if invitee_count == 1 else 's'} will be notified"

    @staticmethod
    def done_label(title: str, invitee_count: int) -> str:
        """What the card says once the service verified the cancel."""
        base = f"“{title}” cancelled"
        if invitee_count <= 0:
            return base
        return base + f" · {invitee_count} invitee{'' if invitee_count == 1 else 's'} notified"

    @staticmethod
    def blocked_reason(service_reason: str) -> str:
        """Why a row offers no Cancel: the service's reason when it gave one, else the row predates the
        synced invitee count the service insists on."""
        return service_reason or "Harbor hasn't synced this event's details yet; cancel it in your calendar."

    @staticmethod
    def blocked_control(can_cancel: bool, calendar_writable: bool | None, organizer_is_user: bool | None) -> BlockedControl:
        """A read-only calendar wins over everything (even the service's reason), then an invitation gets
        Decline; anything else that blocks Cancel opens the event."""
        if calendar_writable is False:
            return BlockedControl.READ_ONLY
        if can_cancel:
            return BlockedControl.CANCEL
        return BlockedControl.DECLINE if organizer_is_user is False else BlockedControl.OPEN

    @staticmethod
    def menu_entries(described: bool, can_cancel: bool, can_move: bool, calendar_writable: bool | None,
                     organizer_is_user: bool | None, cancel_reason: str, is_past: bool) -> list[MenuEntry]:
        """What the Day timeline's menu offers for one calendar block, in order: the check-in card's rules
        (blocked_control, CheckInEvent.can_move), and two of its own. An event that is already over gets
        nothing to change, only Open; and `described` is false when the service didn't send the block's
        Cancel/Move facts (an older service), which must never read as allowed. A read-only calendar says
        so on a disabled line; any other block on Cancel gives the service's reason the same way."""
        if not described or is_past:
            return [MenuOpen()]
        control = CheckInCancel.blocked_control(can_cancel, calendar_writable, organizer_is_user)
        if control == BlockedControl.CANCEL:
            return [MenuCancel()] + ([MenuMove()] if can_move else []) + [MenuOpen()]
        if control == BlockedControl.READ_ONLY:
            return [MenuReason("On a read-only calendar"), MenuOpen()]
        if control == BlockedControl.DECLINE:
            return [MenuDecline()]
        return [MenuReason(CheckInCancel.blocked_reason(cancel_reason)), MenuOpen()]

    @staticmethod
    def reconciles_timeline(cancel_day: str, cancel_zone: str, plan_day: str, plan_zone: str) -> bool:
        """Whether a fresh Day plan may judge a pending timeline cancel: only the plan of the day and time
        zone the cancel was tapped on lists that day's events. Another day's plan (one picked in the week
        row during the Undo window) proves nothing about the row, so it neither drops the cancel nor says
        the event left the timeline; the service still checks the occurrence on send."""
        return bool(cancel_day) and cancel_day == plan_day and cancel_zone == plan_zone

    @staticmethod
    def cancel_label(invitee_count: int | None, retry: bool) -> str:
        """The Cancel entry's words. An event with no invitees is only the person's own, so removing it
        reads as "Delete event"; with invitees the calendar tells them, so it stays "Cancel event". Not
        synced yet (None) never reads as none."""
        if retry:
            return "Try cancelling again"
        return "Delete event" if invitee_count == 0 else "Cancel event"

    @staticmethod
    def request_body(source_id: str | None, start_ts: float | None, invitee_count: int | None) -> dict[str, Any] | None:
        """The body of POST /assistant/checkin/cancel_event, or None when the row lacks what the service
        rejects without: the calendar id, the start the card showed, and a synced invitee count (None
        means not synced)."""
        if not source_id or start_ts is None or not math.isfinite(start_ts) or not start_ts > 0:
            return None
        if invitee_count is None or invitee_count < 0:
            return None
        return {"source_id": source_id, "expected_start_ts": start_ts, "expected_invitees": invitee_count}

    @staticmethod
    def failure(status: int | None, body: dict[str, Any] | None, transport: str | None = None) -> Failure | None:
        """Reads the answer. None on a verified 200 {ok: true}; otherwise what to show. Every deliberate
        refusal carries detail {outcome, message}; a 422 from a malformed body carries pydantic's list
        instead and gets a plain line. No status with a transport error in NOT_SENT means nothing was
        cancelled. Any other missing answer (a timeout, a dropped connection) and any error without a
        structured outcome (a 500 from an unknown point in the handler, possibly after the app already
        cancelled) is uncertain."""
        uncertain = Failure("unknown", "Harbor couldn't confirm whether it was cancelled. Check your calendar before trying again.")
        if status is None:
            if transport is not None and transport in CheckInCancel.NOT_SENT:
                return Failure("unreachable", "Harbor's service isn't reachable, so nothing was cancelled.")
            return Failure("no_answer", "Harbor's service didn't answer in time. Check your calendar: it may have been cancelled.")
        if 200 <= status < 300:
            return None if isinstance(body, dict) and _bool(body.get("ok")) is True else uncertain
        if status == 422:
            return Failure("invalid", "Couldn't cancel that. Nothing was cancelled.")
        detail = body.get("detail") if isinstance(body, dict) else None
        outcome = _string(detail.get("outcome")) if isinstance(detail, dict) else None
        message = _string(detail.get("message")) if isinstance(detail, dict) else None
        if outcome is None or message is None:
            return uncertain
        return Failure(outcome, message)

    @staticmethod
    def changed(title: str) -> Failure:
        """The row the card reloaded no longer matches the one Cancel was tapped on, so that cancel is
        dropped before it is sent."""
        return Failure("changed", f"“{title}” changed since you tapped Cancel; nothing was cancelled.")

    @staticmethod
    def notified_count(body: dict[str, Any] | None, row_count: int | None) -> int:
        """The invitee count a verified answer reports, falling back to the row's."""
        count = _int_value(body.get("invitee_count")) if isinstance(body, dict) else None
        if count is not None and count >= 0:
            return count
        return max(0, row_count or 0)


# ---------------------------------------------------------------------------------------------------
# The Undo windows

@dataclass(frozen=True)
class QueueEntry:
    id: str
    started_at: float


class CheckInCancelQueue:
    """The Undo windows: one timer per event id. A window opens with `begin`, closes with `undo`, or runs
    out and calls `commit` once, after which the id is in flight until `commit` calls its `done`. The
    timer and the commit are injected so the checks can drive them without waiting.

    `commit(id, done)` sends the cancel and calls `done()` when the service has answered. If it raises, the
    id stays in flight: a request that may have gone out is never sent again."""

    def __init__(self, commit: Callable[[str, Callable[[], None]], None],
                 later: Callable[[float, Callable[[], None]], Any],
                 window: float = CheckInCancel.UNDO_WINDOW, now: Callable[[], float] = time.time) -> None:
        self.pending: dict[str, QueueEntry] = {}
        self.in_flight: set[str] = set()
        self.window = window
        # Called after every change to `pending` or `in_flight`.
        self.on_change: Callable[[], None] | None = None
        self._timers: dict[str, Any] = {}
        self._commit = commit
        self._later = later
        self._now = now

    @property
    def is_empty(self) -> bool:
        return not self.pending and not self.in_flight

    def is_active(self, id: str) -> bool:
        return id in self.pending or id in self.in_flight

    def begin(self, id: str, now: float | None = None) -> bool:
        """Opens the window. False when one is already open for this id or its cancel is being sent, so a
        second tap never sends a second request."""
        if self.is_active(id):
            return False
        entry = QueueEntry(id, self._now() if now is None else now)
        self.pending[id] = entry
        self._timers[id] = self._later(self.window, lambda: self._elapsed(id, entry))
        self._changed()
        return True

    def undo(self, id: str) -> bool:
        """Closes the window without sending. False when none is open (too late)."""
        if id not in self.pending:
            return False
        timer = self._timers.pop(id, None)
        if timer is not None:
            timer.cancel()
        del self.pending[id]
        self._changed()
        return True

    def _elapsed(self, id: str, entry: QueueEntry) -> None:
        # Undo may have landed while the timer was firing, or the id may have a newer window by now:
        # then this one sends nothing.
        if self.pending.get(id) is not entry:
            return
        del self.pending[id]
        self._timers.pop(id, None)
        self.in_flight.add(id)
        self._changed()
        settled = False

        def done() -> None:
            nonlocal settled
            if settled:
                return
            settled = True
            self.in_flight.discard(id)
            self._changed()

        self._commit(id, done)

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()


# ---------------------------------------------------------------------------------------------------
# The card's types

@dataclass(frozen=True)
class CheckInTask:
    id: str
    title: str
    carried_from: str | None

    @staticmethod
    def parse(row: dict[str, Any]) -> CheckInTask | None:
        id_, title = _string(row.get("id")), _string(row.get("title"))
        if id_ is None or title is None or not id_:
            return None
        return CheckInTask(id_, title, _string(row.get("carried_from")))


@dataclass(frozen=True)
class CheckInEvent:
    id: str
    title: str
    when_ts: float | None
    end_ts: float | None
    all_day: bool
    source_id: str | None
    # Synced invitees (None: not synced yet), who organizes it, and the service's reason a one-tap Cancel
    # is not offered ("" when it is).
    invitee_count: int | None
    organizer_is_user: bool | None
    # False: a read-only (subscribed) calendar; None: the app didn't say.
    calendar_writable: bool | None
    cancel_blocked: str
    move_blocked: str

    @staticmethod
    def parse(row: dict[str, Any], index: int) -> CheckInEvent | None:
        title = _string(row.get("title"))
        if title is None:
            return None
        cancel_blocked = _string(row.get("cancel_blocked")) or ""
        # An older service sends no move_blocked: then Move follows Cancel's rules.
        move_blocked = _string(row.get("move_blocked"))
        return CheckInEvent(
            id=_string(row.get("id")) or f"event-{index}", title=title,
            when_ts=_number(row.get("when_ts")), end_ts=_number(row.get("end_ts")),
            all_day=_bool(row.get("all_day")) or False, source_id=_string(row.get("source_id")),
            invitee_count=_int_value(row.get("invitee_count")), organizer_is_user=_bool(row.get("organizer_is_user")),
            calendar_writable=_bool(row.get("calendar_writable")), cancel_blocked=cancel_blocked,
            move_blocked=move_blocked if move_blocked is not None else cancel_blocked)

    @property
    def can_move(self) -> bool:
        """Move is offered only when the app would carry it out: a timed event, on a writable calendar, the
        user's own or without invitees."""
        return not self.all_day and not self.move_blocked and self.calendar_writable is not False

    @property
    def cancel_body(self) -> dict[str, Any] | None:
        """The cancel request the service accepts for this row, or None when Cancel must not be offered
        (the service said why, or the row isn't complete)."""
        if self.cancel_blocked:
            return None
        return CheckInCancel.request_body(self.source_id, self.when_ts, self.invitee_count)

    @property
    def can_cancel(self) -> bool:
        return self.cancel_body is not None and self.calendar_writable is not False

    @property
    def cancel_reason(self) -> str:
        return CheckInCancel.blocked_reason(self.cancel_blocked)

    @property
    def duration_minutes(self) -> int:
        """How long it runs, for a moved copy; an hour when the calendar gave no end."""
        if self.when_ts is None or self.end_ts is None or not self.end_ts > self.when_ts:
            return 60
        return int((self.end_ts - self.when_ts) / 60)


@dataclass(frozen=True)
class MoveSlot:
    """One time Harbor found for a moved event (service/assistant/checkin.py)."""
    start_ts: float
    end_ts: float
    day: str
    label: str
    reason: str

    @property
    def id(self) -> float:
        return self.start_ts

    @staticmethod
    def parse(row: dict[str, Any]) -> MoveSlot | None:
        start, end, label = _number(row.get("start_ts")), _number(row.get("end_ts")), _string(row.get("label"))
        if start is None or end is None or label is None:
            return None
        return MoveSlot(start, end, _string(row.get("day")) or "", label, _string(row.get("reason")) or "")


@dataclass(frozen=True)
class GoalPulse:
    goal: str
    status: str | None

    @staticmethod
    def parse(row: Any) -> GoalPulse | None:
        if not isinstance(row, dict):
            return None
        goal = _string(row.get("goal"))
        if goal is None or not goal:
            return None
        return GoalPulse(goal, _string(row.get("status")))


@dataclass
class CheckInCard:
    day: str = ""
    due: bool = False
    completed: bool = False
    planned: int = 0
    done: int = 0
    tasks: list[CheckInTask] = field(default_factory=list)
    tomorrow_day: str = ""
    events: list[CheckInEvent] = field(default_factory=list)
    goal_pulse: GoalPulse | None = None
    # No evening check-in was ever sent or answered before: the card says once what it is for.
    first: bool = False

    # Said once, on the first check-in ever.
    FIRST_EXPLANATION: ClassVar[str] = "Each evening Harbor asks how the day went and what to change tomorrow. One tap each."

    @staticmethod
    def parse(json: dict[str, Any]) -> CheckInCard | None:
        day = _string(json.get("day"))
        if day is None:
            return None
        tomorrow = json.get("tomorrow")
        tomorrow = tomorrow if isinstance(tomorrow, dict) else {}
        events = [CheckInEvent.parse(row, index) for index, row in enumerate(_dict_rows(tomorrow.get("events")))]
        return CheckInCard(
            day=day, due=_bool(json.get("due")) or False, completed=_bool(json.get("completed")) or False,
            planned=_int_value(json.get("planned")) or 0, done=_int_value(json.get("done")) or 0,
            tasks=[t for t in (CheckInTask.parse(row) for row in _dict_rows(json.get("tasks"))) if t is not None],
            tomorrow_day=_string(tomorrow.get("day")) or "", events=[e for e in events if e is not None],
            goal_pulse=GoalPulse.parse(json.get("goal_pulse")), first=_bool(json.get("first")) or False)

    @property
    def headline(self) -> str:
        """The line beside "Evening check-in": how the day went, or nothing when nothing was planned
        (never "Nothing was planned today" on day one)."""
        if not self.planned > 0:
            return ""
        return (f"You planned {self.planned} thing{'' if self.planned == 1 else 's'} today"
                + (f", {self.done} done." if self.done > 0 else "."))

    @property
    def settled_footer(self) -> str:
        """The card's last line once every task has an answer."""
        return ("That's the day. Anything you moved is on tomorrow's plan." if self.planned > 0
                else "Keep leaves an event as it is.")

    @property
    def shows_check_in(self) -> bool:
        """The card asks only in the evening, only once, and only when there is something to tap on."""
        return self.due and not self.completed and (bool(self.tasks) or bool(self.events) or self.planned > 0)

    @property
    def tasks_settled(self) -> bool:
        return not self.tasks


def calendar_event(block: Any) -> CheckInEvent | None:
    """A Day timeline block as the card sees an event, for the timeline's menu: None unless it is a calendar
    block the service described (cancel_blocked present), so an older service never reads as "allowed"."""
    if block.kind != "calendar" or block.cancel_blocked is None:
        return None
    return CheckInEvent(id=block.id, title=block.title, when_ts=block.start, end_ts=block.end,
                        all_day=block.all_day or False, source_id=block.source_id, invitee_count=block.invitee_count,
                        organizer_is_user=block.organizer_is_user, calendar_writable=block.calendar_writable,
                        cancel_blocked=block.cancel_blocked,
                        move_blocked=block.move_blocked if block.move_blocked is not None else block.cancel_blocked)


def plain_title(raw: str) -> str:
    """An event's title as one short line without curly or straight double quotes, for what is said about it."""
    from .brief_summary import _clusters
    flat = " ".join(_split(raw, lambda c: _is_white(c) or _is_newline(c)))
    flat = flat.replace("“", "'").replace("”", "'").replace('"', "'")
    clusters = _clusters(flat)
    return "".join(clusters[:79]) + "…" if len(clusters) > 80 else flat


# ---------------------------------------------------------------------------------------------------
# The model

@dataclass(frozen=True)
class PendingCancel:
    """A Cancel waiting out its Undo window: the row as it was when Cancel was tapped (what the request
    will say), and where to reload afterwards."""
    event: CheckInEvent
    started_at: float
    timezone: str
    # The Day timeline's day the row was on ("" for the card's own cancels): only that day's plan may drop
    # the cancel (reconcile_timeline_cancels).
    day: str


@dataclass(frozen=True)
class CancelFailure:
    title: str
    failure: Failure


@dataclass(frozen=True)
class OutcomeLine:
    id: str
    text: str
    failed: bool


class CheckInModel:
    def __init__(self, api: Any, now: Callable[[], float], later: Callable[[float, Callable[[], None]], Any],
                 changed: Callable[[], None] | None = None, announce: Callable[[str], None] | None = None) -> None:
        self.api = api
        self.now = now
        self.later = later
        self.changed = changed
        # Said to a screen reader when a cancel is settled.
        self.announce = announce
        self.card = CheckInCard()
        self.busy = False
        self.error = ""
        # Events the person tapped Keep on, so the row reads as answered.
        self.kept: set[str] = set()
        self.goal_answered = False
        # Cancels inside their Undo window, by event id. They live on the model, not the card, so a closed
        # panel or a tab switch neither drops nor hurries them, and Undo is back if the card reopens in
        # time. One window per event, so a second Cancel never hurries the first.
        self.pending_cancels: dict[str, PendingCancel] = {}
        # Cancels sent and awaiting the service's verified answer.
        self.cancelling: set[str] = set()
        # Verified cancels, by event id: the line the card shows for them.
        self.cancelled: dict[str, str] = {}
        self.cancel_failures: dict[str, CancelFailure] = {}
        self.cancel_details: dict[str, PendingCancel] = {}
        # Where each cancel was tapped, by event id: the card (True) or the Day timeline's menu (False).
        # One queue serves both, so no cancel is hurried or dropped by a tab switch; but each surface
        # shows, keeps itself up for, and reconciles only its own.
        self.cancel_from_card: dict[str, bool] = {}
        self.cancel_queue = CheckInCancelQueue(commit=self._send_cancel, later=later, now=now)
        self.cancel_queue.on_change = self._sync_cancel_state

    def _notify(self) -> None:
        if self.changed is not None:
            self.changed()

    # -- what the card shows ---------------------------------------------------------------------

    def is_card_cancel(self, id: str) -> bool:
        """The card's own cancels (an unknown origin is the card's)."""
        return self.cancel_from_card.get(id, True)

    @property
    def has_card_cancel_activity(self) -> bool:
        """A window is open or a request is out: the card must stay where the person can see Undo and the
        outcome."""
        return any(map(self.is_card_cancel, self.pending_cancels)) or any(map(self.is_card_cancel, self.cancelling))

    @property
    def has_card_cancel_outcomes(self) -> bool:
        return any(map(self.is_card_cancel, self.cancelled)) or any(map(self.is_card_cancel, self.cancel_failures))

    def shows_section(self, day: str) -> bool:
        """The shared model may still hold an earlier day's card for a moment; only today's card is ever
        shown or tapped. A cancel in its window or in flight, or an outcome not yet read, keeps the card
        up: the person must be able to see Undo and the result."""
        return self.card.day == day and (self.card.shows_check_in or self.has_card_cancel_activity
                                         or (self.has_card_cancel_outcomes and self.card.due and not self.card.completed))

    @property
    def events_line(self) -> str:
        count = len(self.card.events)
        return f"Tomorrow has {count} event{'' if count == 1 else 's'}. Anything to move?"

    @property
    def footer_line(self) -> str:
        if self.has_card_cancel_activity:
            return "A cancel is under way. Undo is on its row."
        return self.card.settled_footer if self.card.tasks_settled else "One tap each. Tomorrow carries it; Drop forgets it."

    @property
    def outcome_lines(self) -> list[OutcomeLine]:
        """Outcomes for rows that have already left tomorrow's list. The card's own cancels only; a
        timeline cancel's outcome stays on its block."""
        shown = {e.id for e in self.card.events}
        done = [OutcomeLine(k, v, False) for k, v in sorted(self.cancelled.items())
                if k not in shown and self.is_card_cancel(k)]
        failed = [OutcomeLine(k, f"“{v.title}”: {v.failure.message}", True)
                  for k, v in sorted(self.cancel_failures.items()) if k not in shown and self.is_card_cancel(k)]
        return done + failed

    def _forget_settled_origins(self) -> None:
        """Origins of cancels that are over and whose outcome has been cleared."""
        self.cancel_from_card = {k: v for k, v in self.cancel_from_card.items()
                                 if k in self.pending_cancels or k in self.cancelling or k in self.cancelled
                                 or k in self.cancel_failures}

    # -- loading ---------------------------------------------------------------------------------

    def load(self, day: str, timezone: str, done: Callable[[], None] | None = None) -> None:
        def answered(status: int, json: Any) -> None:
            if 200 <= status < 300 and isinstance(json, dict):
                nxt = CheckInCard.parse(json)
                if nxt is not None:
                    if nxt.day != self.card.day:
                        self.kept = set()
                        self.goal_answered = False
                        self.cancelled = {}
                        self.cancel_failures = {}
                        self._forget_settled_origins()
                    self.card = nxt
                    self.error = ""
                    self._reconcile_pending_cancels()
                    self._notify()
            if done is not None:
                done()

        self.api.get("assistant/checkin", {"day": day, "timezone": timezone}, answered)

    def _reconcile_pending_cancels(self) -> None:
        """A reloaded row must still be the one Cancel was tapped on. If its start or invitee count
        changed, or it left the list, that cancel is dropped before it is sent and the card says so; the
        service would refuse it anyway (404 or not_current), but the person shouldn't wait to learn that."""
        for id, pending in list(self.pending_cancels.items()):
            if not self.is_card_cancel(id):
                continue
            row = next((e for e in self.card.events if e.id == id), None)
            if row is not None and row.can_cancel and self.same_occurrence(row, pending.event):
                continue
            self.undo_cancel(pending.event)
            title = plain_title(pending.event.title)
            self.cancel_failures[id] = CancelFailure(
                title, Failure("changed", f"“{title}” is no longer on tomorrow's list; nothing was cancelled.")
                if row is None else CheckInCancel.changed(title))

    def reconcile_timeline_cancels(self, events: list[CheckInEvent], day: str, timezone: str) -> None:
        """The Day timeline's counterpart of the card's reconcile, with the calendar blocks the Day tab
        shows now (calendar_event) and the day and zone of their plan: a block that changed under a
        pending cancel, or left that day's plan, drops that cancel before it is sent. A plan of another
        day (the week row picked during the Undo window) leaves the cancel alone."""
        for id, pending in list(self.pending_cancels.items()):
            if self.is_card_cancel(id) or not CheckInCancel.reconciles_timeline(pending.day, pending.timezone, day, timezone):
                continue
            row = next((e for e in events if e.id == id), None)
            if row is not None and row.can_cancel and self.same_occurrence(row, pending.event):
                continue
            self.undo_cancel(pending.event)
            title = plain_title(pending.event.title)
            self.cancel_from_card[id] = False
            self.cancel_failures[id] = CancelFailure(
                title, Failure("changed", f"“{title}” is no longer on the timeline; nothing was cancelled.")
                if row is None else CheckInCancel.changed(title))
        self._notify()

    @staticmethod
    def same_occurrence(a: CheckInEvent, b: CheckInEvent) -> bool:
        """The same occurrence as the one a tap bound: same id, calendar id, start and invitee count (what
        the cancel request states)."""
        return a.id == b.id and a.source_id == b.source_id and a.when_ts == b.when_ts and a.invitee_count == b.invitee_count

    # -- Cancel with Undo ------------------------------------------------------------------------

    def begin_cancel(self, event: CheckInEvent, timezone: str, from_card: bool = True, day: str = "") -> None:
        """Starts the Undo window. The cancel is sent only when it runs out untouched. `from_card` is False
        for the Day timeline's menu (same queue, own surface), which also gives the `day` of the plan the
        row was on."""
        if not event.can_cancel or self.cancel_queue.is_active(event.id):
            return
        self.cancel_failures.pop(event.id, None)
        self.cancel_from_card[event.id] = from_card
        pending = PendingCancel(event, self.now(), timezone, day)
        self.cancel_details[event.id] = pending
        self.cancel_queue.begin(event.id, now=pending.started_at)
        self._notify()

    def undo_cancel(self, event: CheckInEvent) -> None:
        if self.cancel_queue.undo(event.id):
            self.cancel_details.pop(event.id, None)
            self.cancel_from_card.pop(event.id, None)
            self._notify()

    def _sync_cancel_state(self) -> None:
        opened = self.cancel_queue.pending
        self.pending_cancels = {k: v for k, v in self.cancel_details.items() if k in opened}
        self.cancelling = set(self.cancel_queue.in_flight)
        self._notify()

    def _send_cancel(self, id: str, done: Callable[[], None]) -> None:
        """POST /assistant/checkin/cancel_event for one occurrence, then reload the card so the row goes
        (verified) or shows fresh facts (refused)."""
        pending = self.cancel_details.get(id)
        if pending is None:
            done()
            return

        def finish() -> None:
            self.cancel_details.pop(id, None)
            done()

        event = pending.event
        body = event.cancel_body
        if body is None:
            finish()
            return

        def answered(status: int, json: Any) -> None:
            obj = json if isinstance(json, dict) else None
            transport = _string(obj.get("transport")) if status == 0 and obj is not None else None
            title = plain_title(event.title)
            failure = CheckInCancel.failure(status if status != 0 else None, obj if status != 0 else None, transport)
            if failure is not None:
                self.cancel_failures[id] = CancelFailure(title, failure)
                self._announce(f"Cancel of “{title}” unconfirmed. {failure.message}" if failure.is_uncertain
                               else f"Not cancelled: {failure.message}")
            else:
                count = CheckInCancel.notified_count(obj, event.invitee_count)
                self.cancelled[id] = CheckInCancel.done_label(title, count)
                self._announce(self.cancelled[id])
            self._notify()
            # The day the card shows now, not the one Cancel was tapped on: a window that crosses
            # midnight must not flip the card back a day.
            self.load(self.card.day, pending.timezone, done=finish)

        self.api.post("assistant/checkin/cancel_event", body, answered)

    def _announce(self, text: str) -> None:
        if self.announce is not None:
            self.announce(text)

    # -- the other taps --------------------------------------------------------------------------

    def decide(self, task: CheckInTask, decision: str, day: str, timezone: str, done: Callable[[], None] | None = None) -> None:
        self._post(f"assistant/checkin/tasks/{task.id}", {"decision": decision, "day": day, "timezone": timezone}, done)

    def complete(self, day: str, timezone: str, done: Callable[[], None] | None = None) -> None:
        def after() -> None:
            if not self.error:
                # The card's outcomes have been read; the timeline's stay on their blocks.
                self.cancelled = {k: v for k, v in self.cancelled.items() if not self.is_card_cancel(k)}
                self.cancel_failures = {k: v for k, v in self.cancel_failures.items() if not self.is_card_cancel(k)}
                self._forget_settled_origins()
                self._notify()
            if done is not None:
                done()

        self._post("assistant/checkin/complete", {"day": day, "timezone": timezone}, after)

    def keep(self, event: CheckInEvent) -> None:
        self.kept.add(event.id)
        self._notify()

    def move_suggestions(self, event: CheckInEvent, day: str, timezone: str,
                         done: Callable[[list[MoveSlot] | None], None]) -> None:
        """Other times for `event`, from the planner. An empty list when nothing fits; None when the
        service is away or answered with something unreadable, so the card can say so and offer a retry
        rather than claim nothing fits."""
        def answered(status: int, json: Any) -> None:
            if not 200 <= status < 300 or not isinstance(json, dict):
                done(None)
                return
            done([s for s in (MoveSlot.parse(row) for row in _dict_rows(json.get("suggestions"))) if s is not None])

        self.api.get("assistant/checkin/move_suggestions", {"event_id": event.id, "day": day, "timezone": timezone}, answered)

    def answer_goal(self, goal: str, status: str, done: Callable[[], None] | None = None) -> None:
        self.busy = True
        self._notify()

        def answered(code: int, json: Any) -> None:
            if 200 <= code < 300:
                self.goal_answered = True
                self.card.goal_pulse = None
                self.error = ""
            else:
                self.error = "Couldn't save that. Is Harbor's service running?"
            self.busy = False
            self._notify()
            if done is not None:
                done()

        self.api.post("assistant/checkin/goal", {"goal": goal, "status": status}, answered)

    def _post(self, path: str, body: dict[str, Any], done: Callable[[], None] | None) -> None:
        self.busy = True
        self._notify()

        def answered(status: int, json: Any) -> None:
            obj = json if isinstance(json, dict) else None
            if status == 0:
                self.error = "Harbor's service didn't answer."
            else:
                nxt = CheckInCard.parse(obj) if obj is not None and 200 <= status < 300 else None
                if nxt is None:
                    detail = obj.get("detail") if obj is not None else None
                    self.error = detail if isinstance(detail, str) else "Couldn't save that."
                else:
                    self.error = ""
                    self.card = nxt
            self.busy = False
            self._notify()
            if done is not None:
                done()

        self.api.post(path, body, answered)


# ---------------------------------------------------------------------------------------------------
# What the views say

_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def day_label(ts: float, zone: str) -> str:
    """"Tuesday, Mar 4": the weekday, month and day of a time in the person's zone."""
    moment = datetime.fromtimestamp(math.floor(ts), ZoneInfo(zone))
    return f"{_WEEKDAYS[moment.weekday()]}, {_MONTHS[moment.month - 1]} {moment.day}"


def describe_event(event: CheckInEvent, day_label_of: Callable[[float], str], clock: Callable[[float], str]) -> str:
    """The event, named precisely enough for the agent's calendar tools and unambiguous to a reader: title,
    day and time, and the calendar id. The title came from a calendar invite, so it is flattened to one
    short line and the instruction never depends on it."""
    text = f"“{plain_title(event.title)}”"
    if event.when_ts is not None:
        text += (f" on {day_label_of(event.when_ts)} (all day)" if event.all_day
                 else f" on {day_label_of(event.when_ts)} at {clock(event.when_ts)}")
    ref = event.source_id if event.source_id is not None else event.id
    if ref:
        text += f" [calendar event {ref}]"
    return text


def move_request(event: CheckInEvent, start: float, day_label_of: Callable[[float], str], clock: Callable[[float], str]) -> str:
    """What Ask is handed when a time is picked for a moved event."""
    return (f"Move this calendar event to {day_label_of(start)} at {clock(start)}, keeping it "
            f"{event.duration_minutes} minutes: {describe_event(event, day_label_of, clock)}")


def other_time_disabled(event: CheckInEvent, other_ts: float) -> bool:
    """Move here is off for a time within a minute of the event's own."""
    return event.when_ts is not None and abs(other_ts - event.when_ts) < 60


def goal_pulse_line(pulse: GoalPulse) -> str:
    return "You said behind last time." if pulse.status == "behind" else "On track?"


class CheckInText:
    """Words the check-in views show, where they are not built from data. The calendar is "your calendar"
    here, not an app's name."""
    TITLE = "Evening check-in"
    DONE_FOR_TODAY = "Done for today"
    SKIP_TONIGHT = "Skip tonight"
    CLOSE_HELP = "Closes tonight's check-in"
    WAIT_HELP = "Wait for the cancel to finish first"
    CANCELLING = "Cancelling…"
    CHECK_CALENDAR = "Check your calendar"
    KEPT = "Kept"
    KEEP, MOVE, CANCEL, UNDO, TRY_AGAIN = "Keep", "Move", "Cancel", "Undo", "Try again"
    TASK_DONE, TASK_TOMORROW, TASK_DROP = "Done", "Tomorrow", "Drop"
    MOVE_HELP = "Pick another time; Harbor finds free ones"
    CANCEL_HELP = "Removes it from your calendar after a 5-second Undo; your calendar tells its invitees"
    RETRY_HELP = "Starts the 5-second Undo again, then cancels"
    UNDO_HELP = "Keeps the event; nothing has been sent yet"
    READ_ONLY = "On a read-only calendar"
    DECLINE = "Decline in your calendar ↗"
    OPEN = "Open in your calendar ↗"
    BACK_HELP = "Back to tomorrow's events (Esc)"
    # The move panel.
    LOOKING = "Looking at your days…"
    LOOKUP_FAILED = "Harbor couldn't look for free times just now. Try again, or pick a time yourself."
    LOOKUP_RETRY_HELP = "Look for free times again"
    NOTHING_FITS = "Nothing free fits in the next few days' working hours. Pick a time yourself."
    MOVE_HERE = "Move here"
    OTHER_TIME = "Other time…"
    OTHER_TIME_HELP = "Choose a day and time yourself"
    OTHER_TIME_LABEL = "Another day and time"
    MOVE_NOTE = "Picking a time opens Ask with the request. Harbor confirms before the calendar changes."
    # The goal pulse.
    PULSE_TITLE = "This week"
    PULSE_NOTE = "Behind makes it the goal your brief leads with. Done retires it."
    PULSE_ON_TRACK, PULSE_BEHIND, PULSE_DONE = "On track", "Behind", "Done"

    @staticmethod
    def carried_from(day: str) -> str:
        return f"Carried from {day}"

    @staticmethod
    def event_time(event: CheckInEvent, clock: Callable[[float], str]) -> str:
        return "All day" if event.all_day else (clock(event.when_ts) if event.when_ts is not None else "")

    @staticmethod
    def undo_bar(event: CheckInEvent) -> str:
        """"Cancelled · its 3 invitees will be notified ·": the count is the one captured at the tap, which
        is also what the request will send."""
        return CheckInCancel.undo_label(event.invitee_count or 0) + " ·"

    @staticmethod
    def undo_accessibility(event: CheckInEvent) -> str:
        return f"Undo cancelling “{plain_title(event.title)}”; 5 seconds"

    @staticmethod
    def decline_accessibility(event: CheckInEvent) -> str:
        return f"Decline in your calendar. {event.cancel_reason}"

    @staticmethod
    def open_accessibility(event: CheckInEvent) -> str:
        return f"Open in your calendar. {event.cancel_reason}"

    @staticmethod
    def move_title(event: CheckInEvent) -> str:
        return f"Move “{event.title}” to…"

    @staticmethod
    def now_label(when: float, day_label_of: Callable[[float], str], clock: Callable[[float], str]) -> str:
        return f"Now {day_label_of(when)} {clock(when)}"

    @staticmethod
    def countdown_left(started_at: float, now: float) -> float:
        """How much of the Undo window is left, 1 down to 0, for the shrinking line."""
        return max(0.0, 1 - (now - started_at) / CheckInCancel.UNDO_WINDOW)
