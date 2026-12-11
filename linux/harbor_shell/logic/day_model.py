"""The model behind the Brief and Day: reading the plan, keeping days, retrying quietly, and every change
the person makes.

Port of TodayModel (app/Sources/HarborApp/TodayView.swift). Where the app awaits, this calls back, and
nothing here uses a thread or an event loop: the caller gives it

  api    an object with get(path, body, done), post(...), delete(...), and patch(...) and put(...) for the
         two routes that use those verbs, each calling done(status, json) later; status 0 is no reply.
         Reads wait up to REQUEST_TIMEOUT seconds, a study block's add up to StudyBlockCalendar.timeout
  now    a function answering the epoch seconds
  timezone  a function answering the IANA zone name
  later  later(seconds, fn) -> a handle with cancel(); how the loop waits and a failed read retries

Every call that takes a while returns a Job (`cancel()`, `then(fn)`, `result`), and its `done` argument
is what `then` takes. Published values (plan, error, busy, ...) tell `on_change` listeners when set.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple, Optional

from .brief_summary import BriefSchedule
from .day_plan import (DateInterval, DayPlanDiskCache, DayRefreshPace, Job, Observable, ServiceError, StoredBrief,
                       TodayPlan, TodayPlanFingerprint, TodayTask, day_interval_of, day_string, decode_error_code,
                       default_deadline, picker_date, retry_delay, running_late_time, service_reply,
                       working_hour_label, working_minute_label, zone_of)
from .day_sources import HarborClock
from .day_study import DecodeError, StudyBlockCalendar
from .day_timeline import DayTimeline
from .day_week import DayWeekReply

REQUEST_TIMEOUT = 15.0
UNREAD_PLAN = "Harbor couldn't read today's plan from its service."
UPDATE_FALLBACK = "Could not update your day. Try again."


def locale_from_environment() -> str:
    """The person's locale for the clock (LC_ALL, LC_TIME, then LANG), else the fixed one."""
    for name in ("LC_ALL", "LC_TIME", "LANG"):
        value = os.environ.get(name, "")
        if value and value not in ("C", "POSIX"):
            return value
    return HarborClock.fixed_locale


class DayKey(NamedTuple):
    day: str
    zone: str


@dataclass(frozen=True)
class KeptDay:
    """The last good reply for each recently shown or prefetched day, so a tap on another day in the week
    row shows that day at once (live, not a faded stand-in) while a read of it runs; the read swaps the
    plan only if it changed. Any change the person makes clears it. Memory only."""
    plan: TodayPlan
    fingerprint: Optional[str]
    read_at: float
    # When its read began (`_next_read`): an older read never replaces a newer one.
    started: int


class Snapshot(NamedTuple):
    metadata: dict[str, Any]
    details: Optional[dict[str, Any]]


class _Kept(NamedTuple):
    day: str
    zone: str
    count: int


def _is_transient(error: Exception) -> bool:
    """Whether a failed read is a passing condition worth retrying quietly: no connection yet, a
    timeout, a dropped connection (no reply at all), or the service saying it is busy or failing (429,
    5xx). A refusal (4xx) or an unreadable reply is real."""
    if isinstance(error, ServiceError):
        return error.code == 0 or error.code == 429 or 500 <= error.code <= 599
    return False


class TodayModel(Observable):
    # An unchanged plan is published again after this long anyway, so the Brief's "updated" time and
    # anything keyed on `generated_at` stay current.
    republish_after = 120.0
    # A week and one more, as the Day's own hold keeps.
    kept_day_limit = 8
    # Older than this, a kept day is not shown as live; the Day's faded hold shows it instead. Short,
    # since a change made elsewhere (calendar, reminders, another device) is only seen on the next read;
    # each opening of the Day re-reads days older than `prefetch_fresh_for` anyway.
    kept_day_max_age = 5 * 60.0
    # The week prefetch skips a day read this recently.
    prefetch_fresh_for = 120.0
    # How long a plan may stay on screen while reads keep failing before the Day says it is out of date
    # and holds back its changing buttons.
    stale_after = 90.0

    _published = frozenset({
        "plan", "upcoming_reply", "stored_brief", "stored_brief_checked", "brief_schedule", "error", "busy",
        "transient_failures", "failing_since", "selected_date", "capture_planner_details", "week_reply"})

    def __init__(self, api: Any, now: Callable[[], float], timezone: Callable[[], str],
                 later: Callable[[float, Callable[[], None]], Any],
                 plan_cache: Optional[DayPlanDiskCache] = None, report: Any = None,
                 journal: Optional[Callable[[str], Optional[dict[str, Any]]]] = None) -> None:
        """`plan_cache`: where today's plan is kept between launches; None keeps none. `report`: the
        problem report the Brief and Day share (open(key=, metadata=, details=), close(), snapshot).
        `journal(trace_id)`: the service's journal for a trace, when it can be read."""
        super().__init__()
        self._api = api
        self._now_fn = now
        self._zone_fn = timezone
        self._later = later
        self.report = report
        self._journal = journal
        # Today's plan, published.
        self.plan: Optional[TodayPlan] = None
        # `/assistant/upcoming`'s reply (the next week's calendar events and reminders) for the Brief's
        # SOON row, read with UpcomingItem.parseList. None until it has been read once.
        self.upcoming_reply: Optional[dict[str, Any]] = None
        # The day's latest composed Daily Summary as the service kept it
        # (`/assistant/daily_summary/latest`), so the Brief shows it again after a relaunch. None until
        # read, or when none was composed that day.
        self.stored_brief: Optional[StoredBrief] = None
        # The kept summary has been asked for at least once, so its absence is known.
        self.stored_brief_checked = False
        # When the Daily Summary is composed and whether the first one is being built
        # (`/assistant/summary_schedule`), for the Brief's "no summary yet" line and its "Building your
        # first Brief…" row. None until read.
        self.brief_schedule: Optional[BriefSchedule] = None
        self.error = ""
        self.busy = False
        # Reads in a row that failed for a passing reason: the service starting, restarting or busy.
        # These never show as an error and never clear what is on screen; the read retries itself.
        self.transient_failures = 0
        # When the current run of quiet failures began; None while reads succeed.
        self.failing_since: Optional[float] = None
        # When the plan last loaded, so Brief and Day can skip a refresh right after one.
        self.last_refreshed: Optional[float] = None
        # The person's locale decides 12- or 24-hour clocks.
        self.clock_locale = locale_from_environment()
        self.capture_planner_details = False
        self._report_metadata: dict[str, Any] = {"surface": "today", "client_outcome": "not_loaded"}
        self._report_details: Optional[dict[str, Any]] = None
        current = now()
        zone = timezone()
        self.selected_date = current
        self._generation = 0
        self._refreshing: Optional[tuple[DayKey, int]] = None
        self._background: Optional[Job] = None
        self._background_id: Optional[object] = None
        # How long the app refresh waits between reads (seconds); the app swaps in DayRefreshPace's.
        self._refresh_cadence: Callable[[], float] = lambda: DayRefreshPace.active
        # The wait between reads while it sleeps (its timer and what follows), so `refresh_soon` can end it.
        self._napping: Optional[tuple[Any, Callable[[bool], None]]] = None
        self._floor_wait: Any = None
        # A read was asked for since the current one began.
        self._wake_requested = False
        self._cycle_started_at: Optional[float] = None
        self._last_brief_read: Optional[tuple[DayKey, float]] = None
        self._stored_brief_key: Optional[DayKey] = None
        self._after_background_refresh: Optional[Callable[[], None]] = None
        self._manual_day: Optional[str] = None
        key = DayKey(day_string(current, zone), zone)
        self._displayed_key = key
        self._plan_cache = plan_cache
        # Today's plan as the last launch left it, read once at start; the Day shows it faded until the
        # first read of this launch (`saved_plan`).
        self._launch_plan: Optional[TodayPlan] = plan_cache.load(key.day, key.zone) if plan_cache else None
        # What the plan on screen says, less what changes on every read, and when it was published: a
        # background read that brings nothing new is not published again (no redraw, no resize) for
        # `republish_after`.
        self._plan_fingerprint: Optional[str] = None
        self._plan_published_at: Optional[float] = None
        self._read_serial = 0
        self._kept_days: dict[DayKey, KeptDay] = {}
        self._kept_order: list[DayKey] = []
        # Moves when the kept days are cleared, so a prefetch begun before a change is not kept.
        self._kept_epoch = 0
        # Today's due count as last read (the Day tab's "Day (3)" and the bar's badge): from today's plan
        # as the last launch kept it, then from each of today's plans as it comes in. A reload, a day
        # picked in the week row or a tab switch never zeroes it; only a plan for today says another number.
        self._kept_due: Optional[_Kept] = None
        self._retry: Any = None
        self.week_reply: Optional[DayWeekReply] = None
        # What the last finished read was for: one read per week, zone and plan revision, a refused one
        # included, so a service without the route (404) is asked once, not at every redraw. A passing
        # failure (timeout, 5xx) is not recorded, so the next opening of the Day asks again.
        self._week_read_for: Optional[tuple[str, str, int]] = None
        # The week row's form for this opening of the Day, chosen at its first frame.
        self._week_form_latch: Optional[tuple[str, bool]] = None
        if self._launch_plan is not None:
            self._note_due_count(self._launch_plan)

    def _did_set(self, name: str, value: Any) -> None:
        if name == "plan" and value is not None:
            self._note_due_count(value)

    # ---- the clock and the day shown --------------------------------------------------------------

    @property
    def timezone(self) -> str:
        return self._zone_fn()

    @property
    def now(self) -> float:
        """The model's clock (the real one, or a fixture's)."""
        return self._now_fn()

    @property
    def follows_today(self) -> bool:
        return self._manual_day is None

    @property
    def day(self) -> str:
        return self._current_key().day

    @property
    def picker_day(self) -> str:
        return day_string(self.selected_date, self.timezone)

    @property
    def is_showing_current_day(self) -> bool:
        return self.day == day_string(self.now, self.timezone)

    def _current_key(self) -> DayKey:
        zone = self.timezone
        return DayKey(self._manual_day if self._manual_day is not None else day_string(self.now, zone), zone)

    @property
    def current_plan(self) -> Optional[TodayPlan]:
        """The plan, only when it is for the day and time zone shown."""
        plan = self.plan
        if plan is None or plan.day != self.day or plan.timezone != self.timezone:
            return None
        return plan

    @property
    def saved_plan(self) -> Optional[TodayPlan]:
        """Today's plan from the last launch, while this launch has read none for the day shown: for the
        Day to show at once, faded and inert. None for any other day or zone, and once a read of this
        launch has come in."""
        launch = self._launch_plan
        if self.plan is not None or launch is None or launch.day != self.day or launch.timezone != self.timezone:
            return None
        return launch

    @property
    def day_interval(self) -> DateInterval:
        """The shown day's midnight-to-midnight bounds."""
        found = day_interval_of(self.day, self.timezone)
        if found is not None:
            return found
        today = day_interval_of(day_string(self.now, self.timezone), self.timezone)
        return today if today is not None else DateInterval(self.now, self.now + 86400)

    def reconcile_clock(self) -> bool:
        """Follows the clock and zone; a manual civil day remains selected even when the system's time
        zone changes. True when the day or zone shown changed."""
        key = self._current_key()
        if key == self._displayed_key:
            return False
        self._displayed_key = key
        self._generation += 1
        kept = self._kept_days.get(key)
        if kept is not None and 0 <= self.now - kept.read_at < self.kept_day_max_age:
            # Shown at once; the read that follows publishes again only if it changed.
            self.plan = kept.plan
            self._plan_fingerprint = kept.fingerprint
            self._plan_published_at = self.now
            self._report_metadata = {"surface": "today", "client_outcome": "kept", "revision": kept.plan.revision,
                                     "journal_available": False}
        else:
            self.plan = None
            self._plan_fingerprint = None
            self._plan_published_at = None
            self._report_metadata = {"surface": "today", "client_outcome": "not_loaded", "journal_available": False}
        self.error = ""
        self._report_details = None
        self.selected_date = self.now if self._manual_day is None else picker_date(key.day, self.timezone, self.now)
        return True

    def select_date(self, date: float) -> None:
        self.reconcile_clock()
        zone = self.timezone
        chosen = day_string(date, zone)
        today = day_string(self.now, zone)
        self._manual_day = None if chosen == today else chosen
        self.selected_date = date
        self.reconcile_clock()

    def return_to_today(self) -> None:
        self._manual_day = None
        self.reconcile_clock()
        self.selected_date = self.now

    def clock(self, timestamp: float) -> str:
        return HarborClock.time(timestamp, self.timezone, self.clock_locale)

    # ---- labels and arithmetic the Day needs ------------------------------------------------------

    @staticmethod
    def working_hour_label(hour: int, locale: str) -> str:
        return working_hour_label(hour, locale)

    @staticmethod
    def working_minute_label(minute: int, locale: str) -> str:
        """A working-hours picker's time to the minute: "8:30 AM" (or "08:30"), midnight at the end as the
        next day's."""
        return working_minute_label(minute, locale)

    @staticmethod
    def default_deadline(day: str, zone: str) -> Optional[float]:
        return default_deadline(day, zone)

    @staticmethod
    def retry_delay(failures: int) -> float:
        """Seconds before the next quiet retry after `failures` failed reads in a row."""
        return retry_delay(failures)

    @staticmethod
    def running_late_time(now: float, delay_minutes: int, day_end: float) -> float:
        return running_late_time(now, delay_minutes, day_end)

    @staticmethod
    def is_transient(error: Exception) -> bool:
        return _is_transient(error)

    # ---- due count --------------------------------------------------------------------------------

    def _note_due_count(self, plan: TodayPlan) -> None:
        zone = plan.timezone if zone_of(plan.timezone) is not None else self.timezone
        end = default_deadline(plan.day, zone)
        if end is None:
            return
        count = DayTimeline.badge_count(plan.day_needs, end)
        if plan.day != day_string(self.now, zone):
            return
        self._kept_due = _Kept(plan.day, plan.timezone, count)

    @property
    def due_today_count(self) -> int:
        """Due today or overdue: today's plan when it is on screen, else the count last read for today (0
        once the day has turned, until today is read)."""
        plan = self.current_plan
        if self.is_showing_current_day and plan is not None:
            return DayTimeline.badge_count(plan.day_needs, self.day_interval.end)
        zone = self.timezone
        kept = self._kept_due
        if kept is None or kept.zone != zone or kept.day != day_string(self.now, zone):
            return 0
        return kept.count

    # ---- requests ---------------------------------------------------------------------------------

    def _request(self, path: str, method: str, body: Optional[dict[str, Any]],
                 done: Callable[[Optional[ServiceError], Any], None]) -> None:
        call = getattr(self._api, method.lower())

        def answered(status: int, data: Any) -> None:
            done(service_reply(UPDATE_FALLBACK, status, data), data)
        call(path, body, answered)

    @staticmethod
    def _today_path(day: str, zone: str, debug: bool = False) -> str:
        from urllib.parse import quote
        safe = "/:@!$'()*+,;?-._~"
        return f"/assistant/today?day={quote(day, safe=safe)}&timezone={quote(zone, safe=safe)}" + ("&debug=true" if debug else "")

    def request(self, path: str, method: str = "GET", body: Optional[dict[str, Any]] = None,
                done: Optional[Callable[[Any], None]] = None) -> Job:
        """A call to the service; the job's result is (failure, json) with failure a ServiceError or None."""
        job = Job()
        if done:
            job.then(done)
        self._request(path, method, body, lambda failure, data: job.finish((failure, data)))
        return job

    def _next_read(self) -> int:
        self._read_serial += 1
        return self._read_serial

    # ---- reading the day --------------------------------------------------------------------------

    def refresh(self, after_mutation: bool = False, done: Optional[Callable[[Any], None]] = None) -> Job:
        job = Job()
        if done:
            job.then(done)
        self._refresh(after_mutation, job, job.finish)
        return job

    def _refresh(self, after_mutation: bool, token: Job, end: Callable[[], None]) -> None:
        if token.cancelled:
            return end()
        self.reconcile_clock()
        if self.busy and not after_mutation:
            return end()
        selected = self._current_key()
        # A visible planner and the app loop share one read. A mutation or a different day may supersede
        # it; the older cleanup cannot clear that read.
        if not after_mutation and self._refreshing == (selected, self._generation):
            return end()
        self._generation += 1
        ticket = self._generation
        self._refreshing = (selected, ticket)

        def leave() -> None:
            if self._refreshing is not None and self._refreshing[1] == ticket:
                self._refreshing = None
            end()
        capturing = self.capture_planner_details
        path = self._today_path(selected.day, selected.zone, capturing)
        # A change the person made can touch any day: no kept day is shown again unread.
        if after_mutation:
            self._forget_kept_days()
        started = self._next_read()

        def failed(error: Exception) -> None:
            if ticket != self._generation or selected != self._current_key():
                return leave()
            # Navigation cancellation is normal, not a failed day.
            if token.cancelled:
                return leave()
            if _is_transient(error):
                # The service is starting, restarting or busy. Keep the last good plan on screen (or the
                # loading row), say nothing, and try again.
                self.transient_failures += 1
                if self.failing_since is None:
                    self.failing_since = self.now
                self._report_metadata["client_outcome"] = "refresh_retrying"
                self._report_metadata["client_error_code"] = error.code  # type: ignore[attr-defined]
                self._schedule_retry()
                return leave()
            if isinstance(error, ServiceError):
                self.error = error.message
                code = error.code
            else:
                self.error = UNREAD_PLAN
                code = decode_error_code(error)
            self._report_metadata = {"surface": "today", "client_outcome": "refresh_failed", "journal_available": False,
                                     "client_error_code": code}
            self._report_details = None
            if self.transient_failures != 0:
                self.transient_failures = 0
            if self.failing_since is not None:
                self.failing_since = None
            # A refused or unreadable plan must not leave stale slots looking actionable.
            self._forget_kept_day(selected)
            self.plan = None
            self._plan_fingerprint = None
            self._plan_published_at = None
            leave()

        def answered(failure: Optional[ServiceError], data: Any) -> None:
            if failure is not None:
                return failed(failure)
            fingerprint = None if capturing else TodayPlanFingerprint.of_reply(data)
            # Nothing new since the plan on screen (for this day and zone, read by this launch, published
            # a moment ago): keep it, say nothing, redraw nothing.
            shown = self.plan
            if (not after_mutation and fingerprint is not None and fingerprint == self._plan_fingerprint
                    and shown is not None and shown.day == selected.day and shown.timezone == selected.zone
                    and self._plan_published_at is not None
                    and 0 <= self.now - self._plan_published_at < self.republish_after):
                if ticket != self._generation or selected != self._current_key() or token.cancelled:
                    return leave()
                self.last_refreshed = self.now
                self._keep(shown, fingerprint, selected, started)
                self._settle_success()
                return leave()
            try:
                result = TodayPlan.from_value(data)
            except DecodeError as error:
                return failed(error)
            if ticket != self._generation or selected != self._current_key() or token.cancelled:
                return leave()
            self.plan = result
            self._plan_fingerprint = fingerprint
            self._plan_published_at = self.now
            if not capturing:
                self._keep(result, fingerprint, selected, started)
            # Today's plan is kept for the next launch's first open (never a debug read, which carries
            # the replay, nor another day's).
            if not capturing and selected.day == day_string(self.now, self.timezone) and self._plan_cache is not None:
                self._plan_cache.save(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
            self.last_refreshed = self.now
            self._report_metadata = {"surface": "today", "client_outcome": "completed", "revision": result.revision,
                                     "task_count": len(result.tasks), "block_count": len(result.blocks),
                                     "unscheduled_count": len(result.unscheduled), "provisional": result.provisional,
                                     "journal_available": False}
            if result.trace_id is not None:
                self._report_metadata["trace_id"] = result.trace_id
                journal = self._journal(result.trace_id) if self._journal else None
                if journal is not None:
                    self._report_metadata["trace"] = journal
                    self._report_metadata["journal_available"] = True
            self._report_details = data if capturing and self.capture_planner_details and isinstance(data, dict) else None
            self._settle_success()
            # A change made while another day is shown can change today's due count (a reminder marked
            # done, say): today is read for the badge.
            if after_mutation and selected.day != day_string(self.now, self.timezone):
                return self._refresh_due_count(token, leave)
            leave()
        self._request(path, "GET", None, answered)

    def _keep(self, plan: TodayPlan, fingerprint: Optional[str], key: DayKey, started: int) -> None:
        if plan.day != key.day or plan.timezone != key.zone:
            return
        kept = self._kept_days.get(key)
        if kept is not None and kept.started > started:  # a newer read is kept already
            return
        self._kept_days[key] = KeptDay(plan=plan, fingerprint=fingerprint, read_at=self.now, started=started)
        self._kept_order = [k for k in self._kept_order if k != key]
        self._kept_order.append(key)
        while len(self._kept_order) > self.kept_day_limit:
            self._kept_days.pop(self._kept_order.pop(0), None)

    def _forget_kept_day(self, key: DayKey) -> None:
        self._kept_days.pop(key, None)
        self._kept_order = [k for k in self._kept_order if k != key]

    def _forget_kept_days(self) -> None:
        self._kept_epoch += 1
        self._kept_days.clear()
        self._kept_order.clear()

    def has_kept_day(self, day: str) -> bool:
        """Whether `day` in the current zone has a kept plan a switch would show at once."""
        kept = self._kept_days.get(DayKey(day, self.timezone))
        if kept is None:
            return False
        age = self.now - kept.read_at
        return 0 <= age < self.kept_day_max_age

    def prefetch_days(self, days: list[str], done: Optional[Callable[[Any], None]] = None) -> Job:
        """Reads the week row's other days, one at a time, into the kept days, so a tap on any of them
        shows it at once. Skips the day shown and any day read in the last `prefetch_fresh_for`; never
        touches the plan on screen. The Day cancels the job when it closes. A failed read is simply not
        kept."""
        job = Job()
        if done:
            job.then(done)
        zone = self.timezone

        def step(index: int) -> None:
            while index < len(days):
                day = days[index]
                if job.cancelled or zone != self.timezone or self.capture_planner_details:
                    break
                key = DayKey(day, zone)
                kept = self._kept_days.get(key)
                if key == self._current_key() or (
                        kept is not None and 0 <= self.now - kept.read_at < self.prefetch_fresh_for):
                    index += 1
                    continue
                epoch = self._kept_epoch
                started = self._next_read()

                def answered(failure: Optional[ServiceError], data: Any, key: DayKey = key, epoch: int = epoch,
                             started: int = started, index: int = index) -> None:
                    if failure is None:
                        try:
                            read = TodayPlan.from_value(data)
                        except DecodeError:
                            read = None
                        if read is not None and not job.cancelled and zone == self.timezone:
                            fingerprint = TodayPlanFingerprint.of_reply(data)
                            # A change the person made since the read began, or one still being written,
                            # leaves it unkept; a read of that day begun later (the day was shown
                            # meanwhile) wins (`_keep`). Checked after the last wait.
                            if not job.cancelled and zone == self.timezone and epoch == self._kept_epoch and not self.busy:
                                self._keep(read, fingerprint, key, started)
                    step(index + 1)
                self._request(self._today_path(day, zone), "GET", None, answered)
                return
            job.finish()
        step(0)
        return job

    def _refresh_due_count(self, token: Job, end: Callable[[], None]) -> None:
        """Reads today quietly for its due count (the plan on screen is another day's), and keeps the
        read for a tap back to today. A failure keeps the count as it was. Redraws the badge only when
        the count changed."""
        zone = self.timezone
        key = DayKey(day_string(self.now, zone), zone)
        epoch = self._kept_epoch
        started = self._next_read()

        def answered(failure: Optional[ServiceError], data: Any) -> None:
            if failure is not None:
                return end()
            try:
                read = TodayPlan.from_value(data)
            except DecodeError:
                return end()
            if token.cancelled or zone != self.timezone:
                return end()
            fingerprint = TodayPlanFingerprint.of_reply(data)
            if token.cancelled or zone != self.timezone:
                return end()
            before = self.due_today_count
            self._note_due_count(read)
            if epoch == self._kept_epoch and not self.busy:
                self._keep(read, fingerprint, key, started)
            if self.due_today_count != before:
                self._changed()
            end()
        self._request(self._today_path(key.day, zone), "GET", None, answered)

    def _settle_success(self) -> None:
        """A read succeeded: clear what the failures said. Each published value is set only when it
        changes, since every set redraws Brief and Day."""
        if self.error:
            self.error = ""
        if self.transient_failures != 0:
            self.transient_failures = 0
        if self.failing_since is not None:
            self.failing_since = None
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None

    # ---- a service that isn't answering -----------------------------------------------------------

    @property
    def outage_notice(self) -> Optional[str]:
        """Harbor still can't reach its service after several quiet retries, with nothing to show yet:
        said once, in the loading row, while it keeps trying."""
        if self.plan is None and self.transient_failures >= 4:
            return "Harbor is taking a while to start. Still trying…"
        return None

    @property
    def stale_notice(self) -> Optional[str]:
        """The plan on screen is from before a run of failed reads that has lasted `stale_after`:
        "Harbor isn't answering right now. Showing your day as of 3:42 PM." """
        if self.plan is None or self.failing_since is None or self.now - self.failing_since < self.stale_after:
            return None
        as_of = f" Showing your day as of {self.clock(self.last_refreshed)}." if self.last_refreshed is not None else ""
        return "Harbor isn't answering right now." + as_of

    @property
    def plan_is_stale(self) -> bool:
        """Changes are held back while the plan on screen may be out of date."""
        return self.stale_notice is not None

    def _schedule_retry(self) -> None:
        if self._retry is not None:
            return
        delay = retry_delay(self.transient_failures)

        def fire() -> None:
            self._retry = None
            self.refresh()
        self._retry = self._later(delay, fire)

    # ---- the app's own loop -----------------------------------------------------------------------

    def start_background_refresh(self, cadence: Optional[Callable[[], float]] = None,
                                 after_refresh: Optional[Callable[[], None]] = None) -> None:
        """Owned by the app/model, so closing the Day or changing tabs cannot cancel a read. Repeated
        starts (including a retained planner reopening) keep the same loop and its slower Brief cadence;
        a `cadence` (seconds) they pass replaces the one in use (the loop asks it after every read)."""
        if after_refresh is not None:
            self._after_background_refresh = after_refresh
        if cadence is not None:
            self._refresh_cadence = cadence
        if self._background is not None:
            return
        token = object()
        job = Job()
        self._background_id = token
        self._background = job
        self._cycle(job, token)

    def stop_background_refresh(self) -> None:
        self._background_id = None
        if self._background is not None:
            self._background.cancel()
        self._background = None
        if self._napping is not None:
            self._napping[0].cancel()
        self._napping = None
        if self._floor_wait is not None:
            self._floor_wait.cancel()
            self._floor_wait = None
        self._wake_requested = False

    def refresh_soon(self, if_older_than: float = 0) -> None:
        """Reads the day again now instead of at the next tick: the Day just opened, or the service said
        something changed. With `if_older_than`, does nothing when a read began more recently than that.
        A read in flight is never cut short; it only means another follows it. Does nothing until the
        loop has started."""
        if self._background is None:
            return
        if if_older_than > 0 and self._cycle_started_at is not None and self.now - self._cycle_started_at < if_older_than:
            return
        self._wake_requested = True
        if self._napping is not None:
            timer, resume = self._napping
            self._napping = None
            timer.cancel()
            resume(True)

    def _end_loop(self, job: Job, token: object) -> None:
        if self._background_id is token:
            self._background = None
            self._background_id = None

    def _cycle(self, job: Job, token: object) -> None:
        if job.cancelled:
            return self._end_loop(job, token)
        self._wake_requested = False
        self._cycle_started_at = self.now
        self._background_snapshot(job, lambda: self._wait_for_next_cycle(job, token))

    def _background_snapshot(self, job: Job, then: Callable[[], None]) -> None:
        if job.cancelled:
            return then()
        self.reconcile_clock()

        def refreshed() -> None:
            if job.cancelled:
                return then()
            zone = self.timezone
            key = DayKey(day_string(self.now, zone), zone)
            last = self._last_brief_read
            brief_due = True if last is None else (last[0] != key or self.now - last[1] < 0 or self.now - last[1] >= 120)

            def supplementary() -> None:
                if job.cancelled:
                    return then()
                if self._after_background_refresh is not None:
                    self._after_background_refresh()
                then()
            if not brief_due:
                return supplementary()
            self._last_brief_read = (key, self.now)

            def upcoming_done() -> None:
                if job.cancelled:
                    return then()
                self._refresh_stored_brief(job, supplementary)
            self._refresh_upcoming(job, upcoming_done)
        self._refresh(False, job, refreshed)

    def _wait_for_next_cycle(self, job: Job, token: object) -> None:
        """The wait between two reads: the cadence's, or a few seconds while there is nothing on screen yet
        (the service was still starting, or a read failed) rather than leave Brief empty for the full
        interval. Ends early for `refresh_soon`, though never so early that two reads start closer than
        DayRefreshPace.wake_floor."""
        if job.cancelled:
            return self._end_loop(job, token)

        def after_nap(woken: bool) -> None:
            if job.cancelled:
                return self._end_loop(job, token)
            if not woken or self._cycle_started_at is None:
                return self._cycle(job, token)
            owed = DayRefreshPace.wake_floor - (self.now - self._cycle_started_at)
            if owed > 0:
                def floor_done() -> None:
                    self._floor_wait = None
                    self._cycle(job, token)
                self._floor_wait = self._later(owed, floor_done)
            else:
                self._cycle(job, token)
        if self._wake_requested:
            return after_nap(True)
        wait = 3.0 if self.plan is None else self._refresh_cadence()

        def tick() -> None:
            self._napping = None
            after_nap(self._wake_requested)
        self._napping = (self._later(wait, tick), after_nap)

    # ---- the week row (GET /assistant/today/week) -------------------------------------------------

    def week_reply_for(self, start: str) -> Optional[DayWeekReply]:
        """The reply for the week starting `start` in the current zone, or None."""
        reply = self.week_reply
        if reply is None or reply.start != start or reply.timezone != self.timezone:
            return None
        return reply

    def week_row_full(self, start: str, read_now: bool) -> bool:
        """Whether the week row is full height, fixed for this opening of the Day once its first frame
        asks: `read_now` then (a week already read); the same answer after, however the week's read ends,
        until the Day closes or shows another week. Not published: asking never redraws."""
        key = start + "|" + self.timezone
        if self._week_form_latch is not None and self._week_form_latch[0] == key:
            return self._week_form_latch[1]
        self._week_form_latch = (key, read_now)
        return read_now

    def week_row_latched(self, start: str) -> Optional[bool]:
        """The form already chosen for this week, without choosing one."""
        latch = self._week_form_latch
        return latch[1] if latch is not None and latch[0] == start + "|" + self.timezone else None

    def week_row_closed(self) -> None:
        """The Day closed: its next opening chooses the week row's form afresh."""
        self._week_form_latch = None

    def refresh_week(self, start: str, days: list[str], revision: int,
                     done: Optional[Callable[[Any], None]] = None) -> Job:
        """Reads the week once per (week, zone, plan revision). The Day calls it after today's plan is on
        screen and cancels the job when it closes. No timer and no loop: a new plan revision or another
        week is the only reason to read again, except after a passing failure. A failure keeps what was
        read before; a reply for another week, zone or day count is no data."""
        job = Job()
        if done:
            job.then(done)
        zone = self.timezone
        read = self._week_read_for
        if read is not None and read == (start, zone, revision):
            job.finish()
            return job

        def answered(failure: Optional[ServiceError], data: Any) -> None:
            if job.cancelled or zone != self.timezone:
                return job.finish()
            if failure is not None:
                # A passing failure (timeout, dropped connection, 429, 5xx) is not an answer: leave the
                # week unread so the next opening asks again.
                if not _is_transient(failure):
                    self._week_read_for = (start, zone, revision)
                return job.finish()
            self._week_read_for = (start, zone, revision)
            reply = DayWeekReply.decode(json.dumps(data), start, zone, days)
            if reply is not None and reply != self.week_reply:
                self.week_reply = reply
            job.finish()
        self._request(DayWeekReply.query(start, zone), "GET", None, answered)
        return job

    # ---- the Brief's own reads --------------------------------------------------------------------

    def refresh_upcoming(self, done: Optional[Callable[[Any], None]] = None) -> Job:
        """A failed read keeps the last reply, so SOON never empties on a hiccup."""
        job = Job()
        if done:
            job.then(done)
        self._refresh_upcoming(job, job.finish)
        return job

    def _refresh_upcoming(self, job: Job, end: Callable[[], None]) -> None:
        zone = self.timezone
        key = DayKey(day_string(self.now, zone), zone)

        def answered(failure: Optional[ServiceError], data: Any) -> None:
            commitments = data.get("commitments") if isinstance(data, dict) else None
            if (failure is not None or not isinstance(commitments, list)
                    or not all(isinstance(row, dict) for row in commitments) or job.cancelled
                    or key != DayKey(day_string(self.now, self.timezone), self.timezone)):
                return end()
            # The same reply again redraws nothing (every set redraws Brief and Day).
            if self.upcoming_reply is not None and self.upcoming_reply == data:
                return end()
            self.upcoming_reply = data
            end()
        self._request("/assistant/upcoming?days=7", "GET", None, answered)

    def refresh_brief_schedule(self, done: Optional[Callable[[Any], None]] = None) -> Job:
        """A failed read keeps what was read before."""
        job = Job()
        if done:
            job.then(done)

        def answered(failure: Optional[ServiceError], data: Any) -> None:
            schedule = BriefSchedule.parse(data if isinstance(data, dict) else None) if failure is None else None
            if schedule is not None and not job.cancelled and schedule != self.brief_schedule:
                self.brief_schedule = schedule
            job.finish()
        self._request("/assistant/summary_schedule", "GET", None, answered)
        return job

    def refresh_stored_brief(self, done: Optional[Callable[[Any], None]] = None) -> Job:
        """Reads today's latest composed brief. A 404 means none was composed today; any other failure
        keeps what was read before."""
        job = Job()
        if done:
            job.then(done)
        self._refresh_stored_brief(job, job.finish)
        return job

    def _refresh_stored_brief(self, job: Job, end: Callable[[], None]) -> None:
        day = day_string(self.now, self.timezone)
        zone = self.timezone
        key = DayKey(day, zone)
        if self._stored_brief_key != key:
            self._stored_brief_key = key
            if self.stored_brief is not None:
                self.stored_brief = None
            if self.stored_brief_checked:
                self.stored_brief_checked = False

        def still_current() -> bool:
            return day == day_string(self.now, self.timezone) and zone == self.timezone and not job.cancelled

        def answered(failure: Optional[ServiceError], data: Any) -> None:
            if failure is None:
                brief = StoredBrief.parse(data, day) if isinstance(data, dict) else None
                if brief is None or not still_current():
                    return end()
                if self.stored_brief != brief:
                    self.stored_brief = brief
                if not self.stored_brief_checked:
                    self.stored_brief_checked = True
                return end()
            if not still_current():
                return end()
            if failure.code == 404 and self.stored_brief is not None:
                self.stored_brief = None
            # Any answer settles it: a service that can't say still shows the note.
            if not self.stored_brief_checked:
                self.stored_brief_checked = True
            end()
        self._request(f"/assistant/daily_summary/latest?day={day}", "GET", None, answered)

    # ---- problem reports --------------------------------------------------------------------------

    def diagnostic_snapshot(self) -> Snapshot:
        return Snapshot(self._report_metadata, self._report_details if self.capture_planner_details else None)

    def report_problem(self) -> None:
        snapshot = self.diagnostic_snapshot()
        trace = snapshot.metadata.get("trace_id")
        if not isinstance(trace, str):
            trace = snapshot.metadata.get("refresh_trace_id")
        if self.report is not None:
            self.report.open(key="today:" + (trace if isinstance(trace, str) else str(uuid.uuid4())),
                             metadata=snapshot.metadata, details=snapshot.details)

    def clear_planner_details(self) -> None:
        """Turning capture off drops captured planner details, including from an open report that holds a
        copy of them."""
        self._report_details = None
        snapshot = getattr(self.report, "snapshot", None)
        if snapshot is not None and getattr(snapshot, "has_details", False) is True:
            self.report.close()

    # ---- changes the person makes -----------------------------------------------------------------

    def mutate(self, path: str, method: str, body: dict[str, Any],
               done: Optional[Callable[[Any], None]] = None) -> Job:
        """Writes, then reads the day again. The job's result is whether the write went through."""
        job = Job()
        if done:
            job.then(done)
        if self.busy:
            job.finish(False)
            return job
        self.busy = True
        self._generation += 1  # invalidate any in-flight refresh before writing
        # And any kept day or prefetch in flight: it may predate this change.
        self._forget_kept_days()

        def written(failure: Optional[ServiceError], _data: Any) -> None:
            def reloaded() -> None:
                self.busy = False
                if failure is not None:
                    self.error = failure.message
                    refresh_id = self._report_metadata.pop("trace_id", None)
                    if refresh_id is not None:
                        self._report_metadata["refresh_trace_id"] = refresh_id
                    refresh_trace = self._report_metadata.pop("trace", None)
                    if refresh_trace is not None:
                        self._report_metadata["refresh_trace"] = refresh_trace
                    self._report_metadata["journal_available"] = False
                    self._report_metadata["client_outcome"] = "mutation_failed"
                    self._report_metadata["mutation_method"] = method
                    self._report_metadata["client_error_code"] = failure.code
                    self._report_details = None
                job.finish(failure is None)
            self._refresh(True, job, reloaded)
        self._request(path, method, body, written)
        return job

    def add(self, title: str, kind: str, minutes: int, priority: int, due: Optional[float],
            pinned: Optional[float] = None, origin: Optional[float] = None, covers: Optional[list[str]] = None,
            done: Optional[Callable[[Any], None]] = None) -> Job:
        body: dict[str, Any] = {"title": title, "day": self.day, "timezone": self.timezone, "kind": kind,
                                "duration_minutes": minutes, "priority": priority}
        if due is not None:
            body["due_ts"] = due
        if pinned is not None:
            body["pinned_start"] = pinned
        # When what it came from first mattered, so the morning carry-forward ages it from there.
        if origin is not None:
            body["origin_ts"] = origin
        # What a kept suggestion covers, so the planner doesn't suggest it again.
        if covers:
            body["covers"] = covers
        return self.mutate("/assistant/today/tasks", "POST", body, done)

    def edit(self, task: TodayTask, values: dict[str, Any], done: Optional[Callable[[Any], None]] = None) -> Job:
        body = dict(values)
        body["revision"] = task.revision
        return self.mutate(f"/assistant/today/tasks/{task.id}", "PATCH", body, done)

    def replan(self, start: int, end: int, delay_minutes: Optional[int] = None, plan_all_day: Optional[bool] = None,
               done: Optional[Callable[[Any], None]] = None) -> Job:
        plan = self.plan
        if plan is None or plan.day != self.day:
            job = Job()
            job.finish()
            if done:
                done(None)
            return job
        body: dict[str, Any] = {"day": self.day, "timezone": self.timezone, "revision": plan.revision,
                                "start_minute": start, "end_minute": end}
        # A replan keeps the person's "Plan my day anyway" unless it changes it.
        if plan_all_day if plan_all_day is not None else plan.preferences.plan_all_day is True:
            body["plan_all_day"] = True
        if delay_minutes is not None:
            body["not_before"] = running_late_time(self.now, delay_minutes, self.day_interval.end)
        else:
            body["not_before"] = None  # explicit replan clears a prior delay
        return self.mutate("/assistant/today/replan", "POST", body, done)

    def study_block_calendar(self, operation: Any, block_id: str,
                             done: Optional[Callable[[Any], None]] = None) -> Job:
        """"Add to calendar" on a study block, or its Undo, through the Day's own request path:
        `POST /study/blocks/{id}/add` with the shown day and zone (the values `/assistant/today` is read
        with), or `.../undo` with `{}`. The shell waits StudyBlockCalendar.timeout (60 s) for it, since
        the service may ask the app to create the event meanwhile. The job's result is the outcome."""
        job = Job()
        if done:
            job.then(done)
        key = self._current_key()
        self._forget_kept_days()  # the write may change any kept day; a prefetch in flight predates it
        path = StudyBlockCalendar.path(operation, block_id)
        body = StudyBlockCalendar.body(operation, key.day, key.zone)

        def answered(status: int, data: Any) -> None:
            if not isinstance(status, int) or status == 0:
                return job.finish(StudyBlockCalendar.outcome(operation, None, None))
            text = None if data is None else json.dumps(data, ensure_ascii=False)
            job.finish(StudyBlockCalendar.outcome(operation, status, text))
        self._api.post(path, body, answered)
        return job
