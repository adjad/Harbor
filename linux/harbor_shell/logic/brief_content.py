"""What the Brief says for one plan: its sentence, tiles, Top 3 and closing lines.

Port of BriefTimeContext.swift, and of BriefContent, BriefFollowsToday and the Brief's updated time
(NotchBriefView.swift). Nothing here fetches or acts; `today` is a TodayModel, read only, except that
BriefFollowsToday moves it back to today.
"""
from __future__ import annotations

import enum
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from .brief_summary import (BriefDetail, BriefDetailLine, BriefMail, BriefNeed, BriefTexts, BriefTile,
                            BriefTileContent, BriefTiles, BriefTodo, CalendarEvent, ComposedBrief, ComposedBriefKind,
                            UpcomingItem)
from .day_load import ASSUMED_LENGTH, DayLoad, LoadEvent, Verdict
from .day_plan import DailyAttentionItem, TodayPlan
from .day_sources import HarborClock, UncheckedMail
from .day_study import StudyBriefCards, StudyUpcomingRows
from .day_timeline import BriefSection, DayTimeline, NextTitle, SoonUnknown
from .day_types import NeedsYouInput, NeedsYouList


# English, whatever the process's locale: these words sit inside English sentences.
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")


def local(ts: float, zone: str) -> datetime:
    return datetime.fromtimestamp(ts, ZoneInfo(zone))


def weekday_name(ts: float, zone: str, short: bool = False) -> str:
    name = _WEEKDAYS[local(ts, zone).weekday()]
    return name[:3] if short else name


def month_name(ts: float, zone: str, short: bool = False) -> str:
    name = _MONTHS[local(ts, zone).month - 1]
    return name[:3] if short else name


def long_date(ts: float, zone: str) -> str:
    """"Thursday, October 22"."""
    return f"{weekday_name(ts, zone)}, {month_name(ts, zone)} {local(ts, zone).day}"


def day_clock(ts: float, zone: str, locale: str) -> str:
    """A time on another day: "Fri 5 PM", "Fri 5:30 PM", "Fri 17:30" (NotchChrome.dayClock)."""
    at = local(ts, zone)
    if HarborClock.uses_24_hour(locale):
        clock = f"{at.hour:02d}:{at.minute:02d}"
    else:
        clock = f"{at.hour % 12 or 12}" + (f":{at.minute:02d}" if at.minute else "") + (" AM" if at.hour < 12 else " PM")
    return f"{weekday_name(ts, zone, short=True)} {clock}"


# ---- The time of day ------------------------------------------------------------------------------------

class Period(enum.Enum):
    MORNING = "morning"
    AFTERNOON = "afternoon"
    EVENING = "evening"
    NIGHT = "night"


class Suggestion(NamedTuple):
    id: str
    title: str
    # An editable draft for Ask, never sent by itself.
    prompt: str


_MORNING = {Verdict.FREE: "A clear start to {}.", Verdict.LIGHT: "A light start to {}.",
            Verdict.STEADY: "A steady {} ahead.", Verdict.BUSY: "A busy {} ahead.",
            Verdict.PACKED: "A packed {} ahead.", None: "Here's your {} morning."}
_AFTERNOON = {Verdict.FREE: "Your calendar is clear for the rest of {}.", Verdict.LIGHT: "The rest of {} looks light.",
              Verdict.STEADY: "A steady rest of {} ahead.", Verdict.BUSY: "Still a busy {}.",
              Verdict.PACKED: "Still a packed {}.", None: "Here's where {} stands."}


class BriefTimeContext:
    def __init__(self, date: float, timezone: str) -> None:
        self.date, self.timezone = date, timezone
        self.hour = local(date, timezone).hour
        self.period = (Period.MORNING if 5 <= self.hour < 12 else Period.AFTERNOON if 12 <= self.hour < 17
                       else Period.EVENING if 17 <= self.hour < 21 else Period.NIGHT)

    @property
    def before_dawn(self) -> bool:
        return self.period is Period.NIGHT and self.hour < 5

    @property
    def minute_start(self) -> float:
        """Redraws follow whole minutes, so a new part of the day shows at once."""
        return math.floor(self.date / 60) * 60

    def due_phrase(self, is_today: bool) -> str:
        if not is_today:
            return "that day"
        return "later today" if self.before_dawn else "today"

    def opening(self, weekday: str, is_today: bool, load: Verdict | None, events: list[LoadEvent] | None = None) -> str | None:
        """None lets the day-only wording describe another day."""
        if not is_today:
            return None
        if self.period is Period.MORNING:
            return _MORNING[load].format(weekday)
        if self.period is Period.AFTERNOON:
            return _AFTERNOON[load].format(weekday)
        if self.period is Period.EVENING:
            return f"Here's what's left of {weekday}."
        if self.before_dawn:
            if load in (Verdict.FREE, Verdict.LIGHT) and not self._has_overnight_event(events or []):
                return f"A quiet start to {weekday}."
            return f"A new {weekday} is getting started."
        return f"Here's where {weekday} stands tonight."

    def _has_overnight_event(self, events: list[LoadEvent]) -> bool:
        """DayLoad measures the workday; a light day can still hold a meeting in the night."""
        morning = local(self.date, self.timezone).replace(hour=5, minute=0, second=0, microsecond=0).timestamp()
        for event in events:
            if not math.isfinite(event.start) or DayTimeline.is_junk(event.title):
                continue
            end = event.end
            if end is None or not math.isfinite(end) or end <= event.start:
                end = event.start + ASSUMED_LENGTH
            if event.start < morning and end > self.date:
                return True
        return False

    def suggestions(self, is_today: bool) -> list[Suggestion]:
        """Drafts for Ask that name the day, so "today" there is the Brief's today."""
        if not is_today:
            return []
        here = local(self.date, self.timezone)
        today = self._day_label(here)
        tomorrow = self._day_label(here + timedelta(days=1))
        context = f"The date shown in my Brief is {today}, in {self.timezone}. "

        def suggest(id: str, title: str, prompt: str) -> Suggestion:
            return Suggestion(id, title, context + prompt)

        if self.period is Period.MORNING:
            return [
                suggest("plan-today", "Plan my day", f"Help me plan {today} around my calendar and what's due. Suggest a manageable first step."),
                suggest("due-today", "Review what’s due", f"Show what is due on {today} and what is overdue, using my current sources."),
                suggest("first-event", "See my first event", f"What is my next calendar event on {today}, and is there anything I should prepare?")]
        if self.period is Period.AFTERNOON:
            return [
                suggest("next-priority", "What needs me next?", f"What needs my attention next on {today}? Consider my remaining calendar and open items."),
                suggest("focus-time", "Find time to focus", f"Find an available focus window in the rest of {today}. Suggest it without changing my calendar."),
                suggest("catch-up", "Catch me up", f"Catch me up on relevant changes and open threads for {today}, using the current information you can read.")]
        if self.period is Period.EVENING:
            return [
                suggest("wrap-up", "Wrap up today", f"Help me review {today}: what is finished, what is still open, and what needs a next step?"),
                suggest("open-items", "Review open items", f"Show the remaining open items for {today}. Help me decide what needs finishing and what can wait, without changing anything yet."),
                suggest("tomorrow", "Look at tomorrow", f"Preview my calendar and deadlines for {tomorrow}.")]
        first = (suggest("essentials", "Show today’s essentials", f"Show the essential calendar items and deadlines for {today}, and any overdue items I should know about.")
                 if self.before_dawn else
                 suggest("tonight", "What’s left tonight?", f"What still needs my attention before midnight on {today}? Include remaining calendar events, deadlines, and overdue items."))
        morning = today if self.before_dawn else tomorrow
        return [first,
                suggest("morning-plan", "Plan for the morning", f"Help me prepare for the morning of {morning}, using my calendar and deadlines."),
                Suggestion("capture-thought", "Save a thought", "I'd like to capture a thought for later: ")]

    @staticmethod
    def _day_label(at: datetime) -> str:
        return f"{_WEEKDAYS[at.weekday()]}, {_MONTHS[at.month - 1]} {at.day}, {at.year}"


# ---- The Brief for one plan -----------------------------------------------------------------------------

def _dated(ts: float | None) -> bool:
    return ts is not None and math.isfinite(ts)


@dataclass
class BriefContent:
    lede: str
    suggestions: list[Suggestion]
    # The service's pick of what needs the person, on today only: first in line for the Top 3.
    needs_you: NeedsYouList | None
    # What Harbor is keeping in mind, from today's composed summary; empty without one.
    summary: list[str]
    # What Harbor does on its own and when, from the first launch day's summary.
    intro: list[str]
    tiles: dict[BriefTile, BriefTileContent]
    # Every candidate for the three things that matter most, in order.
    top: list[BriefDetailLine]
    # What mail and texts are about, under the Top 3.
    glance: list[BriefDetailLine]
    school: StudyUpcomingRows
    study_cards: StudyBriefCards
    # Today's sources Harbor couldn't read: nothing here gives an all-clear for them.
    unread: list[str]
    unchecked_mail: UncheckedMail

    @staticmethod
    def make(plan: TodayPlan, today: Any, composed: ComposedBrief | None) -> BriefContent:
        now, zone, locale = today.now, today.timezone, today.clock_locale
        day_start, day_end = today.day_interval
        is_today = today.is_showing_current_day
        time = BriefTimeContext(now, zone)
        workspace = plan.workspace
        needs = [a for a in (workspace.attention if workspace else []) if a.source != "calendar"]
        reference = now if is_today else day_start
        # Calendar entries, whatever they're called ("1:1", an emoji, no title).
        calendar_blocks = sorted((b for b in plan.display_blocks if b.kind in ("calendar", "manual")
                                  and not DayTimeline.is_placeholder_event(b.title)), key=lambda b: b.start)
        load_events = [LoadEvent(DayTimeline.event_title(b.title), b.start, b.end) for b in calendar_blocks]
        load = DayLoad.assess(load_events, [b.title for b in plan.all_day], reference, day_start, is_today, zone, locale,
                              plan.preferences.start_minute, plan.preferences.end_minute)
        dated_needs = sorted((a for a in needs if a.due_ts is not None), key=lambda a: a.due_ts)
        due_today = [a.title for a in dated_needs if reference <= a.due_ts <= day_end]
        overdue = [a.title for a in needs if a.due_ts is not None and a.due_ts < now] if is_today else []
        coming = next((b for b in calendar_blocks if b.start > reference), None)
        weekday = weekday_name(today.selected_date, zone)
        calendar_source = plan.sources.get("calendar")
        calendar_known = bool((calendar_source is not None and calendar_source.ready) or calendar_blocks
                              or any(not DayTimeline.is_placeholder_event(b.title) for b in plan.all_day))
        # What Harbor couldn't read, so nothing here reads as an all-clear for it. A calendar whose events
        # are on screen anyway isn't called unseen.
        calendar_access = None if calendar_known else plan.access("calendar")
        unread = [s for s in plan.unread_sources if s != "calendar" or not calendar_known] if is_today else []
        unchecked = plan.unchecked_mail if is_today else UncheckedMail()
        picked = workspace.needs_you if workspace is not None and is_today else None
        needs_list = None if picked is None else DayTimeline.needs_you_list(
            [NeedsYouInput(id=i.id, kind=i.kind, text=i.text, due=i.due_ts, all_day=bool(i.all_day),
                           fingerprint=i.fingerprint, can_complete=bool(i.can_complete), url=i.url)
             for i in picked.items], picked.more, today.clock)
        verdict = load.verdict if calendar_known else None
        lede = DayTimeline.lede(
            weekday, is_today, verdict, due_today, overdue,
            None if coming is None else NextTitle(DayTimeline.event_title(coming.title), today.clock(coming.start)),
            others_need_you=needs_list is not None,
            opening_override=time.opening(weekday, is_today, verdict, load_events),
            due_reference=time.due_phrase(is_today), unread=unread, unchecked_mail=unchecked)

        coverage = {}
        for row in (workspace.source_coverage if workspace else []):
            coverage.setdefault(row.source, row)
        texts, reminders = coverage.get("messages"), coverage.get("reminders")

        def need(item: DailyAttentionItem) -> BriefNeed:
            return BriefNeed(title=item.title, sender=item.sender or "", person=bool(item.person),
                             received=item.received_ts, replied=bool(item.replied))

        mail_needs = [need(a) for a in needs if a.source == "email"]
        text_needs = [need(a) for a in needs if a.source == "messages"]
        listed = UpcomingItem.parse_list(today.upcoming_reply)
        upcoming = None if listed is None else UpcomingItem.soon(listed, reference, day_end)

        def when(item: UpcomingItem) -> str:
            return weekday_name(item.when, zone, short=True) if item.all_day else day_clock(item.when, zone, locale)

        # "Nothing in the next week" only once calendar and reminders are read.
        week_read = calendar_known and reminders is not None and reminders.ready

        # Today's section of the composed summary. None (the list says none came yet) only once the kept
        # summary has been checked, so a relaunch doesn't flash the note before it loads.
        def summary_section(kind: ComposedBriefKind) -> list[str] | None:
            if not is_today:
                return []
            if composed is not None:
                return composed.lines(kind)
            return None if today.stored_brief_checked else []

        schedule = today.brief_schedule
        no_summary = (BriefDetail.no_summary_yet if schedule is None
                      else schedule.no_summary_line(local(now, zone).hour, locale))

        # Today: reminders and deadlines due by the end of the day (and what's overdue), then Day's own
        # tasks, each once. School deadlines have their own line, so they are not to-dos as well.
        dated = [BriefTodo(id=a.id, title=a.title, due=a.due_ts, all_day=a.all_day is True)
                 for a in needs if a.source in ("reminders", "harbor") and _dated(a.due_ts)]
        dated += [BriefTodo(id=d.id, title=d.title, due=d.due_ts, all_day=d.all_day is True)
                  for d in plan.deadlines if d.source != "study"]
        active = [t for t in plan.tasks if t.status == "active" and t.day == plan.day]
        dated += [BriefTodo(id=t.id, title=t.title, due=t.due_ts) for t in active if _dated(t.due_ts)]
        undated = [BriefTodo(id=t.id, title=t.title, start=t.pinned_start) for t in active if not _dated(t.due_ts)]
        todos = BriefTiles.todo(dated, undated, now, day_start, day_end, is_today)
        today_detail = BriefTiles.today_detail(todos, now, day_start, today.clock,
                                               plan.access("reminders") if is_today else None)

        mail_tile = plan.mail_tile
        mail_ready = mail_tile is not None and mail_tile.ready
        mail_access = mail_tile.access if mail_tile is not None else None
        texts_blocked = texts is not None and texts.blocked == "full_disk_access"
        texts_ready = texts is not None and texts.ready and not texts_blocked
        mail_prose = workspace.mail_summary.text if is_today and workspace and workspace.mail_summary else None
        mail_detail = BriefDetail.mail(mail_needs, mail_ready, summary_section(ComposedBriefKind.MAIL), mail_prose,
                                       mail_access, no_summary)
        texts_detail = BriefDetail.texts(text_needs, texts is not None and texts.ready, lambda t: BriefTexts.age(t, now),
                                         texts_blocked, summary_section(ComposedBriefKind.MESSAGES),
                                         texts.access if texts is not None else None, no_summary)

        # Events: today's calendar, then what's coming up this week.
        all_day = [DayTimeline.event_title(b.title) for b in plan.all_day if not DayTimeline.is_placeholder_event(b.title)]
        today_events = [] if not all_day and not calendar_blocks else BriefDetail.calendar(
            all_day, [CalendarEvent(b.title, b.start, b.end) for b in calendar_blocks], False, today.clock).lines
        events_detail = BriefTiles.events_detail(today_events, not calendar_known,
                                                 None if upcoming is not None and not upcoming and not week_read else upcoming,
                                                 when, calendar_access)
        tiles = {
            BriefTile.TODAY: BriefTileContent(len(todos), today_detail),
            BriefTile.MAIL: BriefTileContent(
                len(BriefMail.shown(mail_needs)) + BriefMail.private_count(mail_needs) if mail_ready else None, mail_detail),
            BriefTile.MESSAGES: BriefTileContent(len(BriefTexts.waiting(text_needs)) if texts_ready else None, texts_detail),
            BriefTile.EVENTS: BriefTileContent(len(today_events) if calendar_known else None, events_detail)}

        following = next((b for b in calendar_blocks if b.start > now), None) if is_today else None
        next_event = None if following is None else BriefDetailLine(id="next-" + following.id,
                                                                    leading=today.clock(following.start), text=following.title)
        # Every candidate in order; the page takes three once hidden rows are out.
        top = BriefTiles.top(needs_list.rows if needs_list else [], today_detail.lines, next_event, limit=10 ** 9)
        study = plan.study if is_today else None
        rows = DayTimeline.brief_lines(
            calendar=None,
            # Partly read mail shows its headline here, not "Nothing needs a reply".
            mail=None if mail_tile is None else BriefSection(
                mail_tile.ready and not (mail_access is not None and not mail_access.readable), mail_needs),
            texts=None if texts is None else BriefSection(texts.ready, text_needs), soon=SoonUnknown(),
            texts_need_access=texts_blocked, mail_access=mail_access, texts_access=texts.access if texts else None,
            mail_overview=workspace.mail_overview.text if workspace and workspace.mail_overview else None,
            texts_overview=workspace.texts_overview.text if workspace and workspace.texts_overview else None,
            school=study.brief_headline if study is not None else "")
        return BriefContent(
            lede=lede, suggestions=time.suggestions(is_today), needs_you=needs_list,
            summary=composed.keeping if composed is not None else [], intro=composed.intro if composed is not None else [],
            tiles=tiles, top=top, glance=BriefTiles.glance(rows, mail_prose),
            school=study.brief_upcoming if study is not None else StudyUpcomingRows(),
            study_cards=study.brief_cards if study is not None else StudyBriefCards(),
            unread=unread, unchecked_mail=unchecked)


def updated_at(plan: TodayPlan | None, brief_at: float | None) -> float | None:
    """The newer of the composed brief and the day's plan."""
    times = [t for t in (plan.generated_at if plan is not None else None, brief_at) if t is not None]
    return max(times) if times else None


class BriefFollowsToday:
    """The Brief is always today. Day's picker moves the shared TodayModel to another day; opening the
    Brief puts it back and remembers the day Day was showing, so Day shows it again when it opens."""

    def __init__(self) -> None:
        self.day_to_restore: float | None = None

    def pin(self, today: Any) -> bool:
        """Moves the model back to today when it shows another day. True when it did."""
        if today.follows_today:
            return False
        self.day_to_restore = today.selected_date
        today.return_to_today()
        return True

    def restore(self, today: Any) -> bool:
        """Day opened: the day it was showing before the Brief took over. True when it moved."""
        date, self.day_to_restore = self.day_to_restore, None
        if date is None:
            return False
        today.select_date(date)
        return True
