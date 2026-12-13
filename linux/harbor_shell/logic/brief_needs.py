"""Clear, Mark done and Later on the Brief's rows.

Port of NeedsYouActions.swift and NeedsYouSnooze.swift (app/Sources/HarborApp), and of the parts of
UserHours.swift that Later reads: the person's working and quiet hours as the service holds them
(GET /assistant/hours). The rest of UserHours (the editor's clock labels, picker options, PATCH body and the
move offers) is the settings page's and is not here.

Clear only hides a row from Needs you; the reminder, mail or text stays where it is, and the row comes back
if it changes. Mark done completes a reminder through the service's verified native path, and the row
leaves only once the service says the completion was read back. Later hides the row on this machine until
tomorrow morning, kept across launches; it reads the person's hours and posts nothing. All run only from
the person's click.

The model is a plain object driven by callbacks; it has no threads and no event loop. It talks to the
service through `api`, whose get, post and delete take (path, body, done) and call done(status, json) once
later, with status 0 for no reply. Paths are the service's and start with "/".
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, Protocol

from .day_types import (NEEDS_YOU_ROUTE, DayCalendar, NeedsYouRow, NeedsYouRowAction, local_zone_name)


# ---- UserHours (what Later reads) --------------------------------------------------------------------

def _number(value: Any) -> int | None:
    """NSNumber's intValue: a JSON number or boolean, truncated; nothing else."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    return None


def _flag(value: Any) -> bool | None:
    """Swift's `as? Bool` on a parsed JSON value: a boolean only, never a number."""
    return value if isinstance(value, bool) else None


@dataclass
class HoursWindow:
    """A window of local minutes after midnight; it may wrap midnight."""
    start: int
    end: int

    @staticmethod
    def from_json(row: Any) -> HoursWindow | None:
        if not isinstance(row, dict):
            return None
        start, end = row.get("start_minute"), row.get("end_minute")
        if isinstance(start, bool) or isinstance(end, bool):
            return None
        a, b = _number(start), _number(end)
        if a is None or b is None or not (0 <= a <= 1440) or not (0 <= b <= 1440):
            return None
        return HoursWindow(a, b)


DEFAULT_WORKING = HoursWindow(9 * 60, 17 * 60)
DEFAULT_QUIET = HoursWindow(22 * 60, 8 * 60)


@dataclass
class UserHours:
    """The person's working hours and quiet hours, as the service holds them (service/user_hours.py).
    Quiet hours with the same start and end mean the person has none."""
    working: HoursWindow = field(default_factory=lambda: HoursWindow(DEFAULT_WORKING.start, DEFAULT_WORKING.end))
    # Monday is 0, the service's numbering.
    working_days: set[int] = field(default_factory=lambda: {0, 1, 2, 3, 4})
    quiet: HoursWindow = field(default_factory=lambda: HoursWindow(DEFAULT_QUIET.start, DEFAULT_QUIET.end))
    offer_moves: bool = True
    # The person answered, rather than these being the defaults.
    is_set: bool = False
    # The times chosen for the Brief to update, minutes after midnight in clock order; None is the default
    # day across the working hours.
    brief_times: list[int] | None = None
    max_brief_times: int = 8

    @staticmethod
    def from_json(obj: dict) -> UserHours:
        """Parsed tolerantly: what the service doesn't send reads as the default."""
        hours = UserHours()
        window = HoursWindow.from_json(obj.get("working"))
        if window is not None:
            hours.working = window
        working = obj.get("working")
        days = working.get("days") if isinstance(working, dict) else None
        if isinstance(days, list):
            parsed = [n for n in (_number(d) for d in days) if n is not None and 0 <= n <= 6]
            if parsed:
                hours.working_days = set(parsed)
        window = HoursWindow.from_json(obj.get("quiet"))
        if window is not None:
            hours.quiet = window
        flag = _flag(obj.get("offer_moves"))
        hours.offer_moves = True if flag is None else flag
        flag = _flag(obj.get("is_set"))
        hours.is_set = False if flag is None else flag
        chosen = obj.get("brief_times")
        if isinstance(chosen, list):
            minutes = [n for n in (_number(m) for m in chosen) if n is not None and 0 <= n < 1440]
            if minutes:
                hours.brief_times = sorted(set(minutes))
        most = _number(obj.get("max_brief_times"))
        if most is not None and most > 0:
            hours.max_brief_times = most
        return hours

    @property
    def quiet_is_off(self) -> bool:
        return self.quiet.start == self.quiet.end


# ---- Later's pure rules -------------------------------------------------------------------------------

class NeedsYouSnooze:
    """Later on a Brief row: the row hides until tomorrow morning, then comes back by itself. Client-only:
    the service never hears of it, so the reminder, mail or text is untouched.

    "Tomorrow morning" is the start of the person's working hours on that day when they set them
    (UserHours.is_set) and that day is one of their working days; otherwise 8:00, or the end of their quiet
    hours when 8:00 falls inside them. Wall-clock times on the calendar given, so a daylight-saving change
    in between doesn't move it by an hour."""

    # When the person's hours aren't known or don't start that morning.
    FALLBACK_MINUTE = 8 * 60
    # Before this hour it is still last night: Later at 00:30 means the coming morning, not the one a day
    # after.
    LATE_NIGHT_HOUR = 4

    @staticmethod
    def morning_minute(hours: UserHours | None, weekday: int) -> int:
        """The minute after midnight Later brings a row back on a day, by the service's weekday numbering
        (Monday is 0). A window that wraps midnight starts in the evening, so it isn't a morning. With no
        working start that day, 8:00, moved to when quiet hours end if it falls inside them."""
        fallback = NeedsYouSnooze.FALLBACK_MINUTE
        if hours is None:
            return fallback
        if hours.is_set and weekday in hours.working_days and hours.working.start < hours.working.end:
            return hours.working.start
        quiet = hours.quiet
        if hours.quiet_is_off or quiet.end >= 1440 or not NeedsYouSnooze.is_inside(fallback, quiet):
            return fallback
        return quiet.end

    @staticmethod
    def is_inside(minute: int, window: HoursWindow) -> bool:
        """Whether `minute` is in the window, its end not included; a window may wrap midnight."""
        if window.start < window.end:
            return window.start <= minute < window.end
        return minute >= window.start or minute < window.end

    @staticmethod
    def until(now: float, hours: UserHours | None, calendar: DayCalendar) -> float:
        """When a row snoozed at `now` comes back: always after `now`."""
        first = 0 if calendar.components(now).hour < NeedsYouSnooze.LATE_NIGHT_HOUR else 1
        today = calendar.components(now)
        for step in range(first, first + 2):
            day = date(today.year, today.month, today.day) + timedelta(days=step)
            # Monday is 0, as the service numbers it.
            minute = NeedsYouSnooze.morning_minute(hours, day.weekday())
            moment = calendar.date_from(day.year, day.month, day.day, minute // 60, minute % 60)
            if moment > now:
                return moment
        return now + 86_400

    @staticmethod
    def is_snoozed(key: str, snoozed: dict[str, float], now: float) -> bool:
        """Whether a row (by NeedsYouRow.snooze_key) is still away at `now`."""
        return snoozed.get(key, 0) > now

    @staticmethod
    def shown(candidates: list, is_hidden: Callable[[NeedsYouRow], bool], limit: int = 3) -> list:
        """The Top 3 as shown: the candidates in order, less the rows cleared or put off, then the first
        `limit`. Hidden rows leave before the cut, so the next candidate fills a row put off with Later.
        A candidate is a Brief line whose `need` is its row, or None."""
        kept = [line for line in candidates if line.need is None or not is_hidden(line.need)]
        return kept[:max(0, limit)]

    @staticmethod
    def pruned(snoozed: dict[str, float], now: float) -> dict[str, float]:
        """The snoozes still running at `now`; the rest have come back."""
        return {k: v for k, v in snoozed.items() if v > now}

    @staticmethod
    def carried_over(snoozed: dict[str, float]) -> dict[str, float]:
        """The first Later (build 174) keyed a Day reminder in the to-do list on its id and due minute; it
        now shares the Needs you item's key, which needs a fingerprint the stored key doesn't hold. Such a
        snooze is carried over to the item's id alone, so it stays away until its morning after the
        update."""
        old = "later:" + NEEDS_YOU_ROUTE + "/"
        out: dict[str, float] = {}
        for key, until in snoozed.items():
            at = key.rfind("@")
            if key.startswith(old) and at >= 0:
                ident = key[len(old):at] if at >= len(old) else ""
                carried = NeedsYouSnooze.carried_key(NEEDS_YOU_ROUTE, ident)
                out[carried] = max(out.get(carried, 0), until)
            else:
                out[key] = max(out.get(key, 0), until)
        return out

    @staticmethod
    def carried_key(route: str, id: str) -> str:
        """A carried-over snooze's key: the row's route and id, any wording."""
        return "later-id:" + route + "/" + id


# ---- Where Later's snoozes are kept -------------------------------------------------------------------

@dataclass
class NeedsYouSnoozeStore:
    """Where Later's snoozes are kept between launches: {snooze_key: until}, epoch seconds."""
    load: Callable[[], dict[str, float]]
    save: Callable[[dict[str, float]], None]

    @staticmethod
    def memory(initial: dict[str, float] | None = None) -> NeedsYouSnoozeStore:
        """Kept in memory only: tests and previews never read or write the person's."""
        box = dict(initial or {})

        def load() -> dict[str, float]:
            return dict(box)

        def save(snoozed: dict[str, float]) -> None:
            box.clear()
            box.update(snoozed)

        return NeedsYouSnoozeStore(load=load, save=save)

    @staticmethod
    def file(path: str | os.PathLike[str], keep: Callable[[], bool]) -> NeedsYouSnoozeStore:
        """A JSON file at `path` (the caller chooses where). A missing or unreadable file is no snoozes; an
        empty set removes the file. While `keep()` is anything but True, an error included, nothing is
        written or removed. No default: every caller says."""
        target = os.fspath(path)

        def load() -> dict[str, float]:
            try:
                with open(target, encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                return {}
            if not isinstance(data, dict):
                return {}
            return {k: float(v) for k, v in data.items()
                    if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)
                    and math.isfinite(v)}

        def save(snoozed: dict[str, float]) -> None:
            if not _may_write(keep):
                return
            try:
                if not snoozed:
                    if os.path.exists(target):
                        os.remove(target)
                    return
                folder = os.path.dirname(target) or "."
                os.makedirs(folder, exist_ok=True)
                fd, temp = tempfile.mkstemp(dir=folder, prefix=".snooze-")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        json.dump(snoozed, f, sort_keys=True)
                    os.replace(temp, target)
                except BaseException:
                    if os.path.exists(temp):
                        os.remove(temp)
                    raise
            except OSError:
                # A snooze that can't be kept still hides the row until the app closes.
                pass

        return NeedsYouSnoozeStore(load=load, save=save)


# ---- The model -----------------------------------------------------------------------------------------

class Timer(Protocol):
    def cancel(self) -> None: ...


class ServiceApi(Protocol):
    def get(self, path: str, body: Any, done: Callable[[int, Any], None]) -> None: ...
    def post(self, path: str, body: Any, done: Callable[[int, Any], None]) -> None: ...
    def delete(self, path: str, body: Any, done: Callable[[int, Any], None]) -> None: ...


def _ignore() -> None:
    pass


class NeedsYouActionsModel:
    """Clear, Mark done and Later for the Brief's rows: the Needs you rows
    (`POST /assistant/needs_you/<id>/clear|done`, service/assistant/needs_you_api.py) and the proactive
    Brief's to-dos and mail/text threads (`POST /assistant/proactive/todos|threads/<id>/clear`,
    `.../todos/<id>/done`, service/proactive/api.py), each row naming its own route. It has its own
    transport, so preview fixtures never reach the service."""

    # How long Mark done waits for the service's answer. The service itself waits up to 8 s for the app to
    # reconnect and 45 s for the app's verified completion (service/assistant/outbox.py), so giving up
    # sooner would report a completion that may still succeed as unknown.
    COMPLETION_WAIT = 70.0
    CLEAR_WAIT = 15.0
    HOURS_WAIT = 3.0

    def __init__(self, api: ServiceApi, now: Callable[[], float], later: Callable[[float, Callable[[], None]], Timer],
                 changed: Callable[[], None] = _ignore, snooze_store: NeedsYouSnoozeStore | None = None,
                 calendar: DayCalendar | None = None) -> None:
        self._api = api
        self._now = now
        self._timer = later
        self._changed = changed
        self._store = snooze_store if snooze_store is not None else NeedsYouSnoozeStore.memory()
        self._calendar = calendar if calendar is not None else DayCalendar(local_zone_name())
        # The row waiting on the service, and for what.
        self.busy: dict[str, NeedsYouRowAction] = {}
        # A failed answer's message, by row id.
        self.failures: dict[str, str] = {}
        # Rows the service confirmed cleared or done (NeedsYouRow.dismissal_key), hidden until the next plan
        # leaves them out on its own.
        self.hidden: set[str] = set()
        # Rows whose Mark done failed or ended unknown: no second try from here, so a retry can never act on
        # a reminder that already changed.
        self.done_blocked: set[str] = set()
        # The person's hours as last read (GET /assistant/hours), so Later can hide a row at once instead of
        # waiting on the service.
        self.known_hours: UserHours | None = None
        kept = self._store.load()
        running = NeedsYouSnooze.carried_over(NeedsYouSnooze.pruned(kept, self._now()))
        # Rows put off with Later (NeedsYouRow.snooze_key) and when each comes back, epoch seconds. An
        # expired one stops hiding its row at once, and is dropped at the next launch or Later.
        self.snoozed: dict[str, float] = running
        if running != kept:
            self._store.save(running)

    # -- What the view asks

    def is_hidden(self, row: NeedsYouRow) -> bool:
        """Out of the Brief: cleared or done, or put off and not yet back. Read against the clock each
        time, so a snoozed row returns on the Brief's next minute redraw. Only the Brief's own lists hide a
        snoozed row; elsewhere use `was_cleared`."""
        moment = self._now()
        return (self.was_cleared(row) or NeedsYouSnooze.is_snoozed(row.snooze_key, self.snoozed, moment)
                or (row.route == NEEDS_YOU_ROUTE
                    and NeedsYouSnooze.is_snoozed(NeedsYouSnooze.carried_key(row.route, row.id), self.snoozed,
                                                  moment)))

    def was_cleared(self, row: NeedsYouRow) -> bool:
        """The service confirmed it cleared or done. Later doesn't count: the item is untouched, so Day
        still offers its own Done for it."""
        return row.dismissal_key in self.hidden

    def actions(self, row: NeedsYouRow) -> list[NeedsYouRowAction]:
        """What the row offers now: Mark done goes once it failed; Later wherever the row offers anything."""
        offered = [a for a in row.actions if a is not NeedsYouRowAction.MARK_DONE or row.id not in self.done_blocked]
        return offered + [NeedsYouRowAction.LATER] if offered else []

    # -- What the person does

    def load_hours_if_needed(self, done: Callable[[], None] = _ignore) -> None:
        """Reads the person's hours ahead of the first Later (the Brief calls it as it appears), so even a
        Later whose own read fails is timed by them, quiet hours included. Does nothing once they are
        known; a failed read is tried again here next time, and after every Later."""
        if self.known_hours is not None:
            done()
            return

        def got(hours: UserHours | None) -> None:
            if hours is not None:
                self.known_hours = hours
            done()

        self._working_hours(got)

    def perform(self, action: NeedsYouRowAction, row: NeedsYouRow,
                done: Callable[[bool], None] | None = None) -> bool:
        """Runs one answer. Returns whether it was taken up; `done(confirmed)` follows once, with True when
        the service confirmed it (for Later, once the hours have been read and settled). Later through
        here waits for the hours; the row's own control calls `later`, which never waits."""
        def finish(confirmed: bool) -> None:
            if done is not None:
                done(confirmed)

        if action is NeedsYouRowAction.LATER:
            if not self.later(row, lambda: finish(True)):
                finish(False)
                return False
            return True
        if self.busy or action not in self.actions(row) or row.fingerprint is None:
            finish(False)
            return False
        fingerprint = row.fingerprint
        self.busy[row.id] = action
        self.failures.pop(row.id, None)
        self._changed()
        wait = self.COMPLETION_WAIT if action is NeedsYouRowAction.MARK_DONE else self.CLEAR_WAIT
        path = "/" + row.route.strip("/") + "/" + row.id + "/" + action.path

        def reply(status: int, body: Any) -> None:
            confirmed = False
            if status == 200:
                self.hidden.add(row.dismissal_key)
                confirmed = True
            elif status == 0:
                # No reply: a completion may or may not have happened.
                self.failures[row.id] = (
                    "Harbor didn't hear back, so it may or may not be done. Check your reminders."
                    if action is NeedsYouRowAction.MARK_DONE else "Couldn't reach Harbor. Try again.")
                if action is NeedsYouRowAction.MARK_DONE:
                    self.done_blocked.add(row.id)
            else:
                detail = body.get("detail") if isinstance(body, dict) else None
                self.failures[row.id] = self.failure(status, detail if isinstance(detail, str) else None, action)
                if action is NeedsYouRowAction.MARK_DONE and status != 404:
                    self.done_blocked.add(row.id)
            self.busy.pop(row.id, None)
            self._changed()
            finish(confirmed)

        self._send("post", path, {"fingerprint": fingerprint}, wait, reply)
        return True

    def later(self, row: NeedsYouRow, done: Callable[[], None] = _ignore) -> bool:
        """Later: the row leaves now, with no spinner and no wait on the service, timed by the hours last
        read (8:00 before any). The hours are then read again, and the time corrected if they say
        otherwise, unless the row was put off again meanwhile; `done()` follows that. False when the row
        offers no Later (nothing is called then). Call it inside the view's animation so the row eases
        out."""
        if NeedsYouRowAction.LATER not in self.actions(row) or row.fingerprint is None:
            return False
        moment = self._now()
        key = row.snooze_key
        first = self._snooze(key, moment, self.known_hours)
        self.failures.pop(row.id, None)
        self._changed()

        def got(hours: UserHours | None) -> None:
            if hours is not None:
                self.known_hours = hours
                if self.snoozed.get(key) == first:
                    settled = NeedsYouSnooze.until(moment, hours, self._calendar)
                    if settled != first:
                        self._snooze(key, moment, hours)
            done()

        self._working_hours(got)
        return True

    # -- Inside

    def _snooze(self, key: str, moment: float, hours: UserHours | None) -> float:
        """Puts a row away until the morning after `moment`, and keeps that on this machine. Returns when
        it comes back."""
        nxt = NeedsYouSnooze.pruned(self.snoozed, self._now())
        back = NeedsYouSnooze.until(moment, hours, self._calendar)
        nxt[key] = back
        self.snoozed = nxt
        self._store.save(nxt)
        self._changed()
        return back

    def _working_hours(self, done: Callable[[UserHours | None], None]) -> None:
        """The person's hours (GET /assistant/hours), or None when the service doesn't answer soon; Later
        keeps the time it already set."""
        def reply(status: int, body: Any) -> None:
            done(UserHours.from_json(body) if status == 200 and isinstance(body, dict) else None)

        self._send("get", "/assistant/hours", None, self.HOURS_WAIT, reply)

    def _send(self, method: str, path: str, body: Any, wait: float, reply: Callable[[int, Any], None]) -> None:
        """One request whose answer is used once: the service's, or no reply after `wait` seconds."""
        state: dict[str, Any] = {"over": False, "timer": None}

        def settle(status: int, payload: Any) -> None:
            if state["over"]:
                return
            state["over"] = True
            if state["timer"] is not None:
                state["timer"].cancel()
            reply(status, payload)

        state["timer"] = self._timer(wait, lambda: settle(0, None))
        getattr(self._api, method)(path, body, settle)

    @staticmethod
    def failure(status: int, detail: str | None, action: NeedsYouRowAction) -> str:
        """A failed answer in plain words. The service's own detail wins for the answers its API defines
        (404, 409, 502)."""
        if detail and status in (404, 409, 502):
            return detail
        if status == 404:
            return "That's no longer in Needs you."
        if action is NeedsYouRowAction.CLEAR:
            return "Couldn't clear it. Try again."
        return "Harbor couldn't confirm it was marked done. Check your reminders."

def _may_write(keep: Callable[[], bool]) -> bool:
    """Whether `keep()` allows a write. Anything but True, or an error, means no: after a reset that
    can't be told apart, nothing is written (fail closed)."""
    try:
        return keep() is True
    except Exception:  # noqa: BLE001 - an answer that can't be read is "don't write"
        return False
