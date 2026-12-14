"""What the Brief and the Day share: one set of models for the whole app, so a tab switch never loses a
reply being written, a cancel inside its Undo window or a read in flight.

No display here. The caller gives the service's `api`, a clock, and `later(seconds, fn)`, whose timers
must keep running while a page is hidden (a page's own `ctx.after` stops, and an Undo window may not).
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Callable, NamedTuple

from . import proactive_models as pm
from .brief_content import BriefFollowsToday
from .brief_needs import NeedsYouActionsModel, NeedsYouSnoozeStore
from .brief_summary import ComposedBrief
from .day_actions import DayCards, IgnoredCaught, ReminderCancelFlow, StudyBlockAdds
from .day_checkin import CheckInModel
from .day_model import TodayModel, day_string
from .day_plan import AttentionModel, DayPlanDiskCache, DayRefreshPace, StoredBrief, TimedText, TodayPlan
from .day_stale import HoursOfferModel, StaleRemindersModel
from .proactive_acting import ActForMeModel
from .proactive_actions import ProactiveActions

NO_SUMMARY = "Couldn't build a summary right now."
ACTING_LAST_ON = "HarborActForMeLastOn"


class LiveBrief(NamedTuple):
    """A Daily Summary this launch received: composed here, or by the schedule."""
    text: str
    at: float
    # The saved chat it was recorded in; "" for a scheduled one.
    session: str


class BriefFeed:
    """The Daily Summary as it arrives, and Refresh, which composes one now."""

    def __init__(self, api: Any, now: Callable[[], float], changed: Callable[[], None],
                 notice: Callable[[str], None]) -> None:
        self._api, self._now, self._changed, self._notice = api, now, changed, notice
        self.live: LiveBrief | None = None
        self.composing = False
        self._applied: set[str] = set()

    def compose(self) -> None:
        """The whole day's calendar, mail and messages, written up now. It can take minutes."""
        if self.composing:
            return
        self.composing = True
        self._changed()

        def answered(status: int, body: Any) -> None:
            self.composing = False
            text = body.get("text") if isinstance(body, dict) else None
            if not 200 <= status < 300 or not isinstance(text, str) or not text:
                self._changed()
                self._notice(NO_SUMMARY)
                return
            session = body.get("session_id")
            self.live = LiveBrief(text, self._now(), session if isinstance(session, str) else "")
            self._changed()

        # No session: the service records it in a new saved chat, so "Ask about this" can continue it.
        self._api.post("/assistant/daily_summary", {"session_id": ""}, answered)

    def event(self, event: dict) -> bool:
        """A scheduled brief. The same one again (the stream reconnects after any drop), or one older
        than what is on screen, changes nothing."""
        text = event.get("text")
        if not isinstance(text, str) or not text:
            return False
        name, made = event.get("event_id"), event.get("created_at")
        made = float(made) if isinstance(made, (int, float)) and not isinstance(made, bool) else None
        if isinstance(name, str) and name:
            if name in self._applied:
                return False
            self._applied.add(name)
        if made is not None and self.live is not None and self.live.at > made:
            return False
        self.live = LiveBrief(text, self._now() if made is None else made, "")
        self._changed()
        return True


class TodayStore:
    """Every model behind the Brief and the Day. `listen(fn)` hears of any change; a page should redraw
    once for a burst of them."""

    def __init__(self, api: Any, now: Callable[[], float], timezone: Callable[[], str],
                 later: Callable[[float, Callable[[], None]], Any], *, home: str | Path | None = None,
                 idle: Callable[[], float] = lambda: 0.0, open_url: Callable[[str], None] | None = None,
                 open_calendar: Callable[[], None] | None = None, notice: Callable[[str], None] = lambda _text: None,
                 setting: Callable[[str, Any], Any] = lambda _key, default: default,
                 save_setting: Callable[[str, Any], None] = lambda _key, _value: None,
                 report: Any = None, journal: Callable[[str], dict[str, Any] | None] | None = None,
                 keep: Callable[[], bool]) -> None:
        """`keep()` anything but True: Harbor was reset, and nothing from before is written into its home
        again (logic/reset_guard). No default: whoever builds the store says what ends it.
        `report`: the Day's problem report (logic/problem_report.ReportDraft); without one the Day offers none.
        `journal(trace_id)`: how the service made a plan, for that report."""
        self.api, self.now, self.timezone, self.later = api, now, timezone, later
        self._idle = idle
        self._listeners: list[Callable[[], None]] = []
        # How many of the two pages are on screen now; reads are brisk while any is.
        self._open: set[str] = set()
        self._returned_at: float | None = None
        folder = Path(home) if home is not None else None
        self.feed = BriefFeed(api, now, self.changed, notice)
        self.today = TodayModel(api, now, timezone, later,
                                plan_cache=DayPlanDiskCache(folder, keep) if folder is not None else None,
                                report=report, journal=journal)
        self.today.on_change(self.changed)
        self.acting = ActForMeModel(api, self.changed, last_on=setting(ACTING_LAST_ON, False) is True,
                                    save_last_on=lambda on: save_setting(ACTING_LAST_ON, on))
        self.actions = ProactiveActions(api, now, later, self.changed, open_url=open_url,
                                        open_calendar=open_calendar, consent=self.acting)
        self.needs = NeedsYouActionsModel(
            api, now, later, self.changed,
            NeedsYouSnoozeStore.file(folder / "brief-snoozed.json", keep) if folder is not None else None)
        self.checkin = CheckInModel(api, now, later, self.changed)
        self.attention = AttentionModel(api, now)
        self.attention.on_change(self.changed)
        self.stale = StaleRemindersModel(api, later, self.changed)
        self.hours = HoursOfferModel(api, now, later, timezone, self.changed)
        self.reminder_cancel = ReminderCancelFlow()
        self.block_adds = StudyBlockAdds()
        self.block_adds.observers.append(lambda _ledger: self.changed())
        self.ignored = IgnoredCaught(folder / "ignored-plans.json" if folder is not None else None, keep)
        self.follows = BriefFollowsToday()
        self.cards = DayCards([lambda done: self.attention.refresh(done=lambda _result: done()), self.stale.refresh,
                               self._hours_source])
        self._held: pm.HeldPlan | None = None

    # -- telling the pages

    def listen(self, fn: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(fn)

        def stop() -> None:
            if fn in self._listeners:
                self._listeners.remove(fn)
        return stop

    def changed(self) -> None:
        for fn in list(self._listeners):
            fn()

    @property
    def badge(self) -> int:
        """Due today or overdue, for the Day tab and the tray."""
        return self.today.due_today_count

    # -- reading

    def _hours_source(self, done: Callable[[], None]) -> None:
        self.hours.refresh()
        done()

    def start(self) -> None:
        """The day is read in the background from now on. Calling it again changes nothing."""
        self.today.start_background_refresh(
            cadence=lambda: DayRefreshPace.interval(bool(self._open), self._idle()), after_refresh=self._after_refresh)

    def stop(self) -> None:
        self.today.stop_background_refresh()

    def _after_refresh(self) -> None:
        if self.today.is_showing_current_day:
            self.checkin.load(self.today.day, self.timezone())
        self.cards.refresh(now=self.now())

    def opened(self, page: str) -> None:
        """`page` ("brief" or "day") is on screen: read now, unless a read has just begun."""
        self._open.add(page)
        self.start()
        self.today.refresh_soon(if_older_than=DayRefreshPace.wake_floor)
        if page == "brief":
            self.acting.refresh()
            self.needs.load_hours_if_needed()
        self._note_return()

    def closed(self, page: str) -> None:
        self._open.discard(page)

    def _note_return(self) -> None:
        """Back after a long absence: the service catches the Brief up and says so; read again, so
        "Updating your Brief…" shows now. At most once a minute."""
        now = self.now()
        if self._returned_at is not None and now - self._returned_at < 60:
            return
        self._returned_at = now

        def answered(status: int, body: Any) -> None:
            if status == 200 and isinstance(body, dict) and body.get("updating") is True:
                self.today.refresh_soon()
        self.api.post("/assistant/proactive/return", {}, answered)

    def event(self, event: dict) -> None:
        """What the service announced. "changed" follows every source read, even when nothing did, so
        with neither page open it must not wake the slow pace; opening one reads."""
        kind = event.get("type")
        if kind == "changed" and self._open:
            self.today.refresh_soon()
            self.cards.refresh(force=True, now=self.now())
        elif kind == "daily_brief":
            self.feed.event(event)
        elif kind == "checkin" and self.today.is_showing_current_day:
            self.checkin.load(self.today.day, self.timezone())

    # -- what the Brief draws

    def _hold_key(self) -> str:
        zone = self.timezone()
        return pm.hold_key(day_string(self.now(), zone), zone)

    @property
    def brief_plan(self) -> TodayPlan | None:
        """Today's plan, or the one held for today while a read of it is on its way: opening the Brief
        from another day in Day shows the Brief at once."""
        current = self.today.current_plan
        if current is not None and self.today.is_showing_current_day:
            self._held = pm.HeldPlan(self._hold_key(), current)
        return pm.hold_pick(current, self._held, self._hold_key(), bool(self.today.error))

    @property
    def shown_brief(self) -> TimedText | None:
        """The newer of the summary this launch received and the one the service kept, when it is today's."""
        if not self.today.is_showing_current_day:
            return None
        zone, live = self.timezone(), self.feed.live
        today = day_string(self.now(), zone)
        return StoredBrief.newest(TimedText(live.text, live.at) if live is not None else None, self.today.stored_brief,
                                  lambda at: math.isfinite(at) and day_string(at, zone) == today)

    @property
    def composed(self) -> ComposedBrief | None:
        shown = self.shown_brief
        return ComposedBrief.parse(shown.text) if shown is not None else None

    @property
    def brief_session(self) -> str:
        """The saved chat of the summary on screen, when "Ask about this" may continue it; else ""."""
        live = self.feed.live
        if live is None or not live.session:
            return ""
        return live.session if StoredBrief.shown_is_live(self.shown_brief, TimedText(live.text, live.at)) else ""

    def pin_to_today(self) -> None:
        """The Brief is always today, whatever day Day was showing. Day gets its day back."""
        if self.follows.pin(self.today):
            self.today.refresh()

    def restore_day(self) -> None:
        if self.follows.restore(self.today):
            self.today.refresh()
