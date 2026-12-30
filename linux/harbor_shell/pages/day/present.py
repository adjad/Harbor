"""What the Day shows, worked out without a display.

`DayPresenter.page()` turns the store into the frozen values in `shapes.py`; the view draws them and
nothing else, so two equal values need no redraw. The presenter also holds the page's own small state
(what is open, the add form, which question is asked) and, through `actions.Actions`, does what the
buttons say. Ported from NotchDayView.swift.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from ...logic import day_checkin as ck
from ...logic import proactive_actions as pa
from ...logic.brief_content import day_clock
from ...logic.brief_summary import BriefDetail
from ...logic.day_actions import DayPlanHold, DayReminderCancel
from ...logic.day_checkin import CheckInCancel, CheckInText, day_label
from ...logic.day_study import SchoolSlidesText, StudyBlockCalendar, StudyDaySummary, due_short
from ...logic.day_stale import StaleRemindersModel
from ...logic.day_timeline import DayTimeline, Unscheduled
from ...logic.day_types import (DayBlockInput, DayCalendar, DayCaughtInput, DayDueState, DayItem, DayMember,
                                DayStyle, DayTitle, NeedsYouRow)
from ...logic.day_week import DayWeek
from . import shapes as s
from .actions import Actions
from .live import MAKE_CARDS
from .planning import Planning

AGENDA_ROWS = 8
KEEP_LATER = ((30, "Keep 30 minutes later"), (60, "Keep 1 hour later"), (120, "Keep 2 hours later"))
MINUTES = (15, 30, 45, 60, 90, 120)
_ICONS = {"mail": "mail", "email": "mail", "messages": "message", "text": "message", "texts": "message",
          "calendar": "calendar", "reminders": "list", "notes": "file", "harbor": "clock", "plan": "clock"}
_KINDS = {"quiz": "list", "exam": "list", "discussion": "message", "reading": "books", "project": "file"}


def source_icon(source: str) -> str:
    return _ICONS.get(source.lower(), "circle")


def loose_title(title: str) -> str:
    """A title without its "[course]" tail and " for ..." ending, so an all-day assignment finds the block
    that holds time for it."""
    t = title.lower()
    if "[" in t:
        t = t[:t.index("[")]
    if " for " in t:
        t = t[:t.rindex(" for ")]
    return t.strip(" \t\n.,;:!?\"'()-")


def about_prompt(title: str, reference: str = "") -> str:
    """What Ask is handed for "Ask Harbor about this": it is typed for the person to finish and send."""
    return f"About “{title}”" + (f" ({reference})" if reference else "") + ": "


def click(text: str) -> str:
    """The words are the Mac's, where a person taps; here they click."""
    return text.replace("One tap", "One click").replace("tap", "click")


def act(label: str, *do: Any, **options: Any) -> s.Act:
    return s.Act(label, tuple(do), **options)


class DayPresenter(Actions, Planning):
    """One per Day page. Everything it shows comes from `live(ctx).store`; every button comes back to a
    `do_<word>` method here."""

    def __init__(self, ctx: Any, live: Any):
        self.ctx, self.live, self.store = ctx, live, live.store
        self.today = self.store.today
        self.later = self.store.later
        # What is open.
        self.show_all = self.show_earlier = self.show_all_stale = False
        self.adding, self.task_text, self.minutes = False, "", 45
        self.removed: tuple[tuple[str, ...], str] | None = None
        self._remove_timer: Any = None
        self.errors: dict[str, str] = {}
        self._errors_day = ""
        self.moving: tuple[ck.CheckInEvent, bool] | None = None
        self.slots: list[ck.MoveSlot] | None = None
        self.slots_state = "loading"
        self.other = False
        self.other_date: float | None = None
        self.other_minute = 9 * 60
        self._lookup = 0
        # The plan held while another loads.
        self.held: Any = None
        self._cache: dict[str, Any] = {}
        self._order: list[str] = []
        self.ignored = self.store.ignored.load()
        self._seen_plan: tuple[Any, ...] = ()
        self._cancelling: set[str] = set()
        self._week_key = ""
        self.start_planning()
        if self.store.checkin.announce is None:
            self.store.checkin.announce = lambda text: ctx.notice(text)

    # ---- the plan on screen

    def shown(self) -> tuple[Any, bool]:
        """The plan to draw, and whether it is a stand-in held while the shown day loads."""
        today = self.today
        current = today.current_plan
        if current is not None:
            self.held = current
            self._cache = DayPlanHold.store(current, DayPlanHold.key(current.day, current.timezone), self._cache,
                                            self._order)
            return current, False
        if today.error:
            return None, False
        saved = self._cache.get(DayPlanHold.key(today.day, today.timezone)) or today.saved_plan
        picked = DayPlanHold.pick(saved, self.held)
        return picked, picked is not None

    @property
    def wide(self) -> bool:
        return bool(getattr(self.ctx, "wide", False))

    @property
    def plan(self) -> Any:
        return self.shown()[0]

    @property
    def following(self) -> bool:
        return self.today.is_showing_current_day

    def day_clock(self, ts: float) -> str:
        return day_clock(ts, self.today.timezone, self.today.clock_locale)

    def day_name(self, ts: float) -> str:
        return day_label(ts, self.today.timezone)

    # ---- keeping the models in step with the plan

    def sync(self) -> None:
        """A fresh plan settles what the page was waiting on (a cancel the timeline sent, a study block's
        add) and drops a Move panel whose event left. Cheap when nothing changed."""
        today, checkin = self.today, self.store.checkin
        if today.day != self._errors_day:
            self._errors_day, self.errors = today.day, {}
        gone = self._cancelling - set(checkin.cancelling)
        self._cancelling = set(checkin.cancelling)
        if gone and not today.busy:
            today.refresh(after_mutation=True)
        plan = today.current_plan
        if plan is None or (plan.generated_at, plan.day) == self._seen_plan:
            return
        self._seen_plan = (plan.generated_at, plan.day)
        events = [e for e in (ck.calendar_event(b) for b in plan.display_blocks) if e is not None]
        checkin.reconcile_timeline_cancels(events, plan.day, plan.timezone)
        if self.moving is not None and not self.moving[1] \
                and not any(checkin.same_occurrence(e, self.moving[0]) for e in events):
            self.close_move()
        facts = [b.calendar_add_facts for b in plan.display_blocks]
        if any(f.id in self.store.block_adds.ledger.phases for f in facts):
            self.store.block_adds.update(lambda ledger: ledger.settle_blocks(facts, plan.generated_at))

    @property
    def holds(self) -> bool:
        """The card stays open while a cancel can still be undone, a Remove can, or a form holds words."""
        checkin = self.store.checkin
        return bool(self.removed or checkin.pending_cancels or checkin.cancelling or self.moving
                    or (self.adding and self.task_text.strip()) or self.draft is not None)

    def undo_fraction(self, event_id: str) -> float:
        pending = self.store.checkin.pending_cancels.get(event_id)
        return undo_left(pending.started_at, self.today.now) if pending is not None else 0.0

    @property
    def ticking(self) -> bool:
        """A countdown is on screen, so the page redraws every second."""
        return bool(self.store.checkin.pending_cancels)

    # ---- the timeline

    def block_inputs(self, plan: Any, members: bool = True) -> list[DayBlockInput]:
        return [DayBlockInput(
            id=b.id, title=b.title, shown=DayTitle.clean(b.display_title), start=b.start, end=b.end, kind=b.kind,
            task_id=b.task_id, pattern_id=b.pattern_id, evidence_id=b.evidence_id,
            members=[DayMember(m.title, m.evidence_id) for m in (b.members or [])] if members else [])
            for b in plan.display_blocks]

    def todo_inputs(self, plan: Any) -> list[Any]:
        if not self.following or plan.workspace is None or plan.workspace.proactive is None:
            return []
        out = []
        for todo in plan.workspace.proactive.todos:
            item = todo.day_input
            item.done = self.store.actions.is_done(todo)
            out.append(item)
        return out

    def timeline(self, plan: Any) -> DayTimeline:
        today = self.today
        start, end = today.day_interval
        prefs = plan.preferences
        caught = [DayCaughtInput(id=r.source_id, title=r.title or "",
                                 when=r.event_ts if r.event_ts is not None else r.due_ts, state=r.state)
                  for r in self.store.attention.items if r.source_id not in self.ignored]
        return DayTimeline.build(
            self.block_inputs(plan), [a.title for a in plan.all_day], plan.day_needs + plan.study_needs, caught,
            today.now, start, end, start + prefs.start_minute * 60, start + prefs.end_minute * 60, self.following,
            today.clock, self.day_clock, self.todo_inputs(plan))

    def find(self, item_id: str) -> DayItem | None:
        plan = self.plan
        if plan is None:
            return None
        return next((i for i in self.timeline(plan).items if i.id == item_id), None)

    # ---- facts about an item

    def block(self, plan: Any, item: DayItem) -> Any:
        return next((b for b in plan.display_blocks if b.id == item.block_id), None) if item.block_id else None

    def task_of(self, plan: Any, item: DayItem) -> Any:
        return next((t for t in plan.tasks if t.id == item.task_id), None) if item.task_id else None

    def missed_offer(self, plan: Any, item: DayItem) -> float | None:
        """Next open slot offered by the planner for a missed flexible block, or None."""
        if item.style not in (DayStyle.SUGGESTED, DayStyle.TASK):
            return None
        if item.style == DayStyle.TASK and self.task_of(plan, item) is None:
            return None
        block = self.block(plan, item)
        if block is None or block.missed is not True:
            return None
        start = block.suggested_reschedule_start
        if start is None or start <= self.today.now:
            return None
        return start

    def row_over(self, plan: Any, item: DayItem) -> bool:
        """Whether a row is dim and finished; a missed flexible block with a move offer stays live."""
        return item.is_over(self.cancel_active(plan, item)) and self.missed_offer(plan, item) is None

    def event_of(self, plan: Any, item: DayItem) -> ck.CheckInEvent | None:
        if item.style != DayStyle.CALENDAR:
            return None
        block = self.block(plan, item)
        return ck.calendar_event(block) if block is not None else None

    def need(self, plan: Any, item: DayItem) -> Any:
        key = item.need_id or item.evidence_id
        if key is None or plan.workspace is None:
            return None
        return next((n for n in plan.workspace.attention if n.id == key), None)

    def todo_of(self, plan: Any, todo_id: str | None) -> Any:
        if todo_id is None or plan.workspace is None or plan.workspace.proactive is None:
            return None
        return next((t for t in plan.workspace.proactive.todos if t.id == todo_id), None)

    def need_row(self, plan: Any, item: DayItem) -> NeedsYouRow | None:
        """The Needs you row Done completes for a reminder, when Needs you lists it as completable."""
        if item.need_id is None or plan.workspace is None or plan.workspace.needs_you is None:
            return None
        entry = next((e for e in plan.workspace.needs_you.items if e.id == item.need_id and e.can_complete is True), None)
        if entry is None or not entry.fingerprint:
            return None
        row = NeedsYouRow(id=item.need_id, label=None, text=item.title, overdue=item.style == DayStyle.OVERDUE,
                          fingerprint=entry.fingerprint, can_complete=True)
        needs = self.store.needs
        return row if needs_offers_done(needs, row) else None

    def reminder_of(self, plan: Any, item: DayItem) -> Any:
        need = self.need(plan, item)
        if need is not None and DayReminderCancel.is_cancellable(need.id, need.source, need.due_ts):
            return need
        return None

    def deadline(self, plan: Any, item: DayItem) -> Any:
        if item.need_id is None:
            return None
        return next((d for d in plan.deadlines if d.id == item.need_id and d.source == "study"), None)

    def covers(self, plan: Any, item: DayItem) -> str:
        deadline = self.deadline(plan, item)
        if deadline is not None:
            return SchoolSlidesText.covers(deadline.covers_text) or ""
        block = self.block(plan, item) if item.kind == "study" else None
        return (SchoolSlidesText.covers(block.covers_text) or "") if block is not None else ""

    def calendar_show(self, plan: Any, item: DayItem) -> Any:
        block = self.block(plan, item) if item.kind == "study" else None
        if block is None:
            return None
        return self.store.block_adds.ledger.show(block.calendar_add_facts, self.today.now)

    def calendar_line(self, plan: Any, item: DayItem) -> tuple[str, bool] | None:
        show = self.calendar_show(plan, item)
        case = getattr(show, "CASE", "none")
        if case == "add":
            return (show.error, True) if show.error else None
        if case == "added":
            return (show.error, True) if show.error else (StudyBlockCalendar.added_text, False)
        return None

    def cancel_active(self, plan: Any, item: DayItem) -> bool:
        event = self.event_of(plan, item)
        checkin = self.store.checkin
        return event is not None and (event.id in checkin.pending_cancels or event.id in checkin.cancelling)

    def cancel_status(self, plan: Any, item: DayItem) -> tuple[str, bool] | None:
        """Where a timeline cancel of this block stands: the Undo bar's words, then what the service said."""
        event, checkin = self.event_of(plan, item), self.store.checkin
        if event is None:
            return None
        pending = checkin.pending_cancels.get(event.id)
        if pending is not None:
            return CheckInCancel.undo_label(pending.event.invitee_count or 0), False
        if event.id in checkin.cancelling:
            return CheckInText.CANCELLING, False
        if event.id in checkin.cancelled:
            return checkin.cancelled[event.id], False
        failed = checkin.cancel_failures.get(event.id)
        if failed is not None:
            return (CheckInText.CHECK_CALENDAR + ": " + failed.failure.message if failed.failure.is_uncertain
                    else failed.failure.message), True
        return None

    def warning_of(self, plan: Any, item: DayItem) -> str | None:
        block = self.block(plan, item)
        for w in (block.warnings if block is not None else []):
            plain = DayTimeline.plain_warning(w)
            if plain:
                return plain
        return None

    def failure(self, plan: Any, item: DayItem) -> str:
        """Why the row's own button didn't go through."""
        reminder = self.reminder_of(plan, item)
        return (self.errors.get(item.id) or DayTimeline.action_failure(
            self.store.needs.failures.get(item.need_id) if item.need_id else None,
            self.store.actions.todo_errors.get(item.todo_id) if item.todo_id else None,
            self.store.reminder_cancel.failed.get(reminder.id) if reminder is not None else None) or "")

    def detail(self, plan: Any, item: DayItem) -> str:
        status = self.cancel_status(plan, item)
        if status is not None:
            return status[0]
        return self.warning_of(plan, item) or DayTimeline.agenda_detail(item, self.today.now, self.following,
                                                                         self.today.clock)

    def spoken(self, plan: Any, item: DayItem, detail: str) -> str:
        clock, parts = self.today.clock, [item.label]
        if item.style == DayStyle.OVERDUE:
            parts.append("overdue")
        elif item.due is not None:
            parts.append(("due today" if self.following else "due that day") if item.all_day else "due " + clock(item.due))
        else:
            begins = clock(item.begins if item.begins is not None else item.start)
            parts.append(f"{begins} to {clock(item.ends)}" if item.ends is not None else "at " + begins)
        parts.append(detail)
        parts.append(self.covers(plan, item))
        line = self.calendar_line(plan, item)
        parts.append(line[0] if line else "")
        parts.append(self.failure(plan, item))
        text = ", ".join(p for p in parts if p)
        if len(item.members) > 1:
            text += ", covers " + "; ".join(m.title for m in item.members)
        return text + (", already over" if item.past else "")

    # ---- a row

    def buttons(self, plan: Any, item: DayItem, event: ck.CheckInEvent | None) -> tuple[tuple[s.Act, ...], str]:
        """The row's buttons, and a line of words in their place while something is under way."""
        checkin, today, actions = self.store.checkin, self.today, self.store.actions
        if event is not None:
            if event.id in checkin.pending_cancels:
                return (act("Undo", "event_undo", event.id, tip=CheckInText.UNDO_HELP,
                            say=f"Undo cancelling “{ck.plain_title(event.title)}”; 5 seconds"),), ""
            if event.id in checkin.cancelling:
                return (), CheckInText.CANCELLING
            if event.id in checkin.cancelled:
                return (), ""
        out: list[s.Act] = []
        show = self.calendar_show(plan, item)
        case = getattr(show, "CASE", "none")
        if case == "add":
            if show.busy:
                return (), f"Adding {item.title} to your calendar…"
            out.append(act("Add to calendar", "cal_add", item.block_id, tip="Put this study block on your calendar",
                           say=f"Add {item.title} to your calendar"))
        elif case == "added":
            if show.busy:
                return (), f"Removing {item.title} from your calendar…"
            if show.undo:
                out.append(act("Undo", "cal_undo", item.block_id, tip="Take this study block off your calendar",
                               say=f"Undo adding {item.title} to your calendar"))
        deadline = self.deadline(plan, item)
        if deadline is not None and deadline.review is not None and deadline.review.offered:
            out.append(act(MAKE_CARDS, "review", item.id,
                           tip="Make flash cards from the slides that cover this, in Study. "
                               f"Going through them takes about {deadline.review.minutes} minutes",
                           say=f"{MAKE_CARDS} for {deadline.title}"))
        busy = today.busy
        if item.style == DayStyle.SUGGESTED:
            offer = self.missed_offer(plan, item)
            if offer is not None:
                label = self.day_clock(offer)
                out.append(act(f"Move to {label}", "move_missed", item.id, offer, enabled=not busy,
                               tip=f"Move this missed block to the next open slot at {label}",
                               say=f"Move {item.label} to {label}"))
            else:
                out.append(act("Keep", "keep", item.id, 0, enabled=not busy))
        elif item.style == DayStyle.USUAL:
            out.append(act("Not today", "not_today", item.id, enabled=not busy and item.pattern_id is not None,
                           tip="Ignore this possible time away for today" if item.kind == "behavior_away"
                           else "Ignore this usually-busy time for today"))
        elif item.style == DayStyle.CAUGHT:
            record = self.record(item)
            if record is not None and record.state == "shadow":
                out.append(act("Add", "add_caught", item.id, enabled=not busy))
        elif item.style in (DayStyle.NEEDS_YOU, DayStyle.OVERDUE, DayStyle.TODO):
            todo = self.todo_of(plan, item.todo_id)
            reminder = self.reminder_of(plan, item)
            flow = self.store.reminder_cancel
            if reminder is not None and flow.busy == reminder.id:
                return (), "Deleting…"
            if todo is not None:
                if todo.id in actions.todo_busy:
                    return (), "Saving…"
                out.append(act("Done", "todo_done", todo.id, tip="Check it off", say=f"Check off {todo.title}"))
            else:
                need = self.need(plan, item)
                if need is not None and not DayTimeline.already_planned(need.title, self.planned_tasks(plan)):
                    out.append(act("Plan time", "plan_time", item.id, enabled=not busy))
            row = self.need_row(plan, item) if item.todo_id is None else None
            if row is not None:
                if row.id in self.store.needs.busy:
                    return (), "Marking done…"
                need = self.need(plan, item)
                out.append(act("Done", "need_done", item.id,
                               tip=DayReminderCancel.done_help(need.reason, need.backend) if need else "Check it off",
                               say=f"Check off {item.label}"))
            if reminder is not None:
                out.append(act("Cancel", "ask_cancel", reminder.id, enabled=not busy and flow.busy is None,
                               tip=flow.failed.get(reminder.id) or "Delete this reminder from "
                               + DayReminderCancel.label(DayReminderCancel.store(reminder.reason, reminder.backend)),
                               say=f"Cancel {reminder.title}"))
        elif item.style == DayStyle.TASK:
            offer = self.missed_offer(plan, item)
            if offer is not None and self.task_of(plan, item) is not None:
                label = self.day_clock(offer)
                out.append(act(f"Move to {label}", "move_missed", item.id, offer, enabled=not busy,
                               tip=f"Move this missed block to the next open slot at {label}",
                               say=f"Move {item.label} to {label}"))
        return tuple(out), ""

    def record(self, item: DayItem) -> Any:
        return next((r for r in self.store.attention.items if r.source_id == item.caught_id), None)

    def planned_tasks(self, plan: Any) -> list[Any]:
        from ...logic.day_timeline import PlannedTask
        return [PlannedTask(t.title, t.status == "active") for t in plan.tasks]

    def menu(self, plan: Any, item: DayItem, event: ck.CheckInEvent | None) -> tuple[s.Act | None, ...]:
        today, actions = self.today, self.store.actions
        out: list[s.Act | None] = []
        if item.style == DayStyle.SUGGESTED:
            end = today.day_interval.end
            out += [act(label, "keep", item.id, minutes) for minutes, label in KEEP_LATER
                    if item.end + minutes * 60 <= end]
            if len(item.members) > 1:
                out.append(None)
                out += [act(m.title, "ask_member", item.id, n, tip="Ask Harbor about this one")
                        for n, m in enumerate(item.members)]
                out.append(None)
            if DayTimeline.removal_ids(item):
                out.append(act("Remove", "remove", item.id,
                               tip="Takes it off your day and Harbor won't suggest it again. The email or reminder stays."))
        elif item.style == DayStyle.TASK:
            task = next((t for t in plan.tasks if t.id == item.task_id), None)
            if task is not None:
                out += [act("15 minutes shorter", "resize", task.id, -15), act("15 minutes longer", "resize", task.id, 15)]
        elif item.style == DayStyle.CAUGHT:
            record = self.record(item)
            if record is not None and record.state == "created" and record.undoable is True:
                out.append(act("Remove the reminder Harbor added", "undo_caught", item.id))
            out.append(act("Ignore", "ignore", item.id))
        elif item.style == DayStyle.CALENDAR and event is not None:
            out += self.event_menu(item, event)
        elif item.style in (DayStyle.NEEDS_YOU, DayStyle.OVERDUE, DayStyle.TODO):
            todo = self.todo_of(plan, item.todo_id)
            if todo is not None and todo.can_add_to_day and not actions.is_added_to_day(todo):
                out.append(act("Plan time for it", "todo_add", todo.id))
        if out:
            out.append(None)
        out.append(act("Ask Harbor about this", "ask_item", item.id))
        return tuple(out)

    def event_menu(self, item: DayItem, event: ck.CheckInEvent) -> list[s.Act]:
        """Cancel, Move and their stand-ins, by the check-in card's rules. The calendar's own program is not
        opened from here, so Open and Decline say why instead."""
        failed = self.store.checkin.cancel_failures.get(event.id)
        failure = failed.failure if failed is not None else None
        if failure is not None and failure.is_uncertain:
            entries = [ck.MenuReason(failure.message)]
        else:
            entries = CheckInCancel.menu_entries(True, event.can_cancel, event.can_move, event.calendar_writable,
                                                 event.organizer_is_user, event.cancel_blocked, item.past)
        out: list[s.Act] = []
        for entry in entries:
            if isinstance(entry, ck.MenuCancel):
                out.append(act(CheckInCancel.cancel_label(event.invitee_count, failure is not None and failure.can_retry),
                               "event_cancel", event.id, tip=CheckInText.CANCEL_HELP))
            elif isinstance(entry, ck.MenuMove):
                out.append(act("Move…", "event_move", event.id, tip=CheckInText.MOVE_HELP))
            elif isinstance(entry, ck.MenuReason):
                out.append(act(entry.value, "none", enabled=False))
            elif isinstance(entry, ck.MenuDecline):
                out.append(act(event.cancel_reason, "none", enabled=False))
        return out

    def row(self, plan: Any, item: DayItem, lane: bool = False) -> s.Row:
        today = self.today
        event = self.event_of(plan, item)
        over = self.row_over(plan, item)
        status = self.cancel_status(plan, item)
        struck = status is not None and not status[1]
        gutter = DayTimeline.gutter(item, today.clock)
        buttons, busy = self.buttons(plan, item, event) if not over else ((), "")
        menu = self.menu(plan, item, event) if not over and not busy and (event is None or not (
            event.id in self.store.checkin.pending_cancels or event.id in self.store.checkin.cancelled)) else ()
        reminder = self.reminder_of(plan, item)
        question = None
        flow = self.store.reminder_cancel
        if reminder is not None and flow.asking == reminder.id and flow.busy is None:
            question = (DayReminderCancel.question(reminder.reason, reminder.backend),
                        act("Keep", "keep_reminder", say=f"Keep {reminder.title}"),
                        act("Delete", "delete_reminder", reminder.id, danger=True, say="Delete " + reminder.title
                            + " from " + DayReminderCancel.label(DayReminderCancel.store(reminder.reason, reminder.backend))))
        if lane:
            detail = DayTimeline.later_detail(item, today.now, self.following, today.clock)
            line = status or ((self.failure(plan, item), True) if self.failure(plan, item) else None) \
                or ((self.warning_of(plan, item), False) if self.warning_of(plan, item) else None) \
                or self.calendar_line(plan, item)
            extra = line[0] if line else ""
            top, bottom = gutter.top, ""
        else:
            detail = self.detail(plan, item)
            line = self.calendar_line(plan, item)
            extra = line[0] if line else ""
            top, bottom = gutter.top, gutter.bottom
        return s.Row(
            key=item.id, top=top, bottom=bottom, title=item.label, detail=detail, style=item.style.name.lower(),
            icon=source_icon(item.source) if item.source and not lane else "", covers=self.covers(plan, item),
            status=extra, status_bad=bool(line and line[1]),
            failure="" if lane else self.failure(plan, item), over=over, struck=struck,
            fraction=DayTimeline.duration_fraction(item) if lane else None, lane=lane, buttons=buttons, menu=menu,
            busy=busy, question=question, spoken=self.spoken(plan, item, detail), tip=item.label)

    # ---- the sections

    def page(self) -> s.Page:
        self.sync()
        today = self.today
        plan, holding = self.shown()
        line = self.timeline(plan) if plan is not None else None
        notices = self.notices(holding)
        week = self.week(plan, line, holding)
        loading = ""
        if plan is None and not today.error:
            loading = today.outage_notice or "Loading your day…"
        head = lead = rest = None
        foot_plan = plan
        if plan is not None and line is not None:
            head, lead, rest = self.head(plan, line), self.lead(plan, line), self.rest(plan)
        return s.Page(notices=notices, week=week, checkin=self.checkin() if self.following else None,
                      goal=self.goal() if self.following else None, head=head, lead=lead, rest=rest,
                      loading=loading, faded=holding, add=self.add_row() if plan is not None and self.adding else None,
                      planning=self.planning_part(plan, holding), foot=self.foot(foot_plan))

    def notices(self, holding: bool) -> tuple[s.Line, ...]:
        today, out = self.today, []
        if today.error:
            out.append(s.Line(today.error, "secondary", act("Try again", "retry", tip="Reload your day",
                                                            enabled=not today.busy), "error"))
        if today.stale_notice:
            out.append(s.Line(today.stale_notice, "secondary", key="stale"))
        if holding and today.outage_notice:
            out.append(s.Line(today.outage_notice, "secondary", key="outage"))
        if self.removed is not None:
            out.append(s.Line(self.removed[1], "secondary",
                              act("Undo", "undo_remove", tip="Puts it back on your day",
                                  say="Undo: " + self.removed[1], enabled=not today.busy), "removed"))
        if self.errors.get("foot"):
            out.append(s.Line(self.errors["foot"], "bad", key="foot"))
        if not today.follows_today:
            out.append(s.Line(self.day_name(today.selected_date), "primary",
                              act("Back to today", "today", tip="Show today instead of the day picked in the week",
                                  enabled=not today.busy), "other"))
        return tuple(out)

    # -- the week

    def calendar(self) -> DayCalendar:
        today = self.today
        return DayCalendar(today.timezone, DayCalendar(today.timezone).components(today.now).weekday)

    def shown_noon(self) -> float:
        return self.today.day_interval.start + 12 * 3600

    def shown_load(self, plan: Any, line: DayTimeline) -> Any:
        if not plan.calendar_state.is_read:
            return None
        today = self.today
        start, end = today.day_interval
        items = [i for i in line.items if not i.past]
        spans = DayWeek.spans(self.block_inputs(plan, members=False), start, end)
        span = DayWeek.span(start + plan.preferences.start_minute * 60, start + plan.preferences.end_minute * 60,
                            spans, start, end)
        return DayWeek.load(sum(1 for i in items if DayTimeline.is_on_the_clock(i)),
                            sum(1 for i in items if DayTimeline.is_due_by(i)), spans, span,
                            today.now if self.following else None)

    def week_cards(self, plan: Any, line: DayTimeline | None, holding: bool) -> list[Any]:
        today, calendar = self.today, self.calendar()
        others: dict[str, Any] = {}
        if plan is not None and plan.calendar_state.is_read:
            reply = today.week_reply_for(DayWeek.start(self.shown_noon(), calendar))
            if reply is not None:
                others = reply.loads(plan.preferences.start_minute, plan.preferences.end_minute)
        load = self.shown_load(plan, line) if plan is not None and line is not None and not holding else None
        return DayWeek.cards(self.shown_noon(), today.now, calendar, load, others)

    def week(self, plan: Any, line: DayTimeline | None, holding: bool) -> s.Week:
        cards = self.week_cards(plan, line, holding)
        start = DayWeek.start(self.shown_noon(), self.calendar())
        full = self.today.week_row_full(start, DayWeek.full_row(cards))
        out = []
        for c in cards:
            load = c.load
            out.append(s.WeekCard(
                day=c.day, weekday=c.weekday, number=c.number, count=DayWeek.count_text(load) if load else "",
                short=DayWeek.short_count_text(load) if load else "", shown=c.is_shown, today=c.is_today,
                segments=tuple((g.from_, g.to, g.past) for g in load.segments) if load else (),
                now=load.now if load else None, has_load=load is not None, spoken=DayWeek.spoken(c),
                tip="Back to today" if c.is_today and not c.is_shown else c.weekday_name, do=("pick", c.day)))
        return s.Week(tuple(out), full)

    @property
    def week_read(self) -> tuple[str, list[str], int] | None:
        """What the week read is for, when it is due: the shown week and plan, once the plan is on screen."""
        plan = self.today.current_plan
        if plan is None or not plan.calendar_state.is_read:
            return None
        calendar = self.calendar()
        start = DayWeek.start(self.shown_noon(), calendar)
        key = f"{start}|{self.today.timezone}|{plan.revision}"
        if key == self._week_key:
            return None
        self._week_key = key
        return start, DayWeek.keys(DayWeek.dates(self.shown_noon(), calendar), calendar), plan.revision

    def read_week(self) -> None:
        """The other days of the week, once; then each of them, so a click on any shows it at once."""
        due = self.week_read
        if due is not None:
            start, days, revision = due
            self.today.refresh_week(start, days, revision)
            self.today.prefetch_days(days)

    # -- the top

    def unread(self, plan: Any) -> list[Any]:
        return [a for a in (plan.access(n) for n in ("calendar", "reminders")) if a is not None and not a.readable]

    def booked(self, plan: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        for b in plan.display_blocks:
            key = loose_title(b.title)
            if b.task_id is not None and key and key not in out:
                out[key] = self.day_clock(b.start)
        return out

    def head(self, plan: Any, line: DayTimeline) -> s.Head:
        today = self.today
        calendar = plan.calendar_state
        access = []
        for a in self.unread(plan):
            if a.source == "calendar":
                continue    # the summary says it, with the same link beside it
            fix = a.fix
            access.append(s.Access(source_icon(a.source), a.headline, a.detail,
                                   act(fix.label, "link", fix.url) if fix is not None else None))
        start, end = today.day_interval
        blurb = DayTimeline.blurb(line, plan.day_needs, self.following, end, today.clock, start, calendar,
                                  DayDueState.of(plan.access("reminders"), plan.workspace is not None))
        fix = None
        if not calendar.is_read:
            found = plan.access("calendar")
            link = (found.fix if found is not None else None) or BriefDetail.calendars_access
            fix = act(link.label, "link", link.url)
        all_day = None
        if line.all_day and fix is None:
            first = line.all_day[0]
            held = self.booked(plan).get(loose_title(first), "")
            all_day = s.AllDay(f"{first}  ✓ {held}" if held else first, len(line.all_day) - 1, bool(held),
                               "All day: " + ", ".join(line.all_day), "\n".join(line.all_day))
        return s.Head(tuple(access), blurb, fix, all_day)

    def warning_line(self, plan: Any) -> str | None:
        hidden = [{"calendar": "Calendar is not current", "reminders": "Reminders are not current"}.get(a.source, "")
                  for a in self.unread(plan)]
        placing = bool(plan.display_unscheduled)
        for w in plan.display_warnings:
            if any(h and w.startswith(h) for h in hidden):
                continue
            if not placing and (w.startswith("All-day calendar events") or w.startswith("Calendar is not current")):
                continue
            plain = DayTimeline.plain_warning(w)
            if plain:
                return plain
        return None

    def lead(self, plan: Any, line: DayTimeline) -> s.Lead:
        today = self.today
        calendar = plan.calendar_state
        warning = None
        text = self.warning_line(plan)
        prefs = plan.preferences
        if text:
            anyway = any(w.startswith("All-day calendar events may reserve this day") for w in plan.display_warnings)
            warning = s.Line(text, "secondary", act("Plan my day anyway", "replan", prefs.start_minute, prefs.end_minute,
                                                   True, tip="Place your tasks around today's timed events anyway",
                                                   enabled=not today.busy) if anyway else None, "warning")
        after = None
        if self.following and any(u.reason.startswith("It's after your working hours") for u in plan.display_unscheduled):
            after = s.Line(DayTimeline.after_hours_line(prefs.start_minute, prefs.end_minute, today.clock_locale),
                           "secondary", act("Plan tonight", "replan", prefs.start_minute, 24 * 60, None,
                                            tip="Stretch today's working hours to midnight and place your tasks",
                                            enabled=not today.busy), "after")
        offer = self.offer() if self.following else None
        mover = self.mover() if self.moving is not None and not self.moving[1] else None
        nxt = None
        item = None
        if self.following:
            item = DayTimeline.next_up(line.items, today.now) if calendar.is_read else None
            nxt = self.next_card(plan, line, item, calendar)
        lane = self.wide and self.following
        agenda = self.lane(plan, line, item) if lane else self.agenda(plan, line, item, calendar.is_read)
        return s.Lead(warning, after, offer, mover, nxt, agenda, self.stale() if self.following else None)

    def offer(self) -> s.Offer | None:
        offer = self.store.hours.offer
        if offer is None:
            return None
        today = self.today
        start, end = today.day_interval
        when = today.clock(offer.when_ts) if start <= offer.when_ts < end else (
            self.day_clock(offer.when_ts).split(" ")[0] + " " + today.clock(offer.when_ts))
        return s.Offer(offer.line(when), (
            act("Move it", "hours_move", tip="Opens Ask with this move. Harbor confirms before the calendar changes."),
            act("Keep it", "hours_keep", tip="Leave it where it is. Harbor won't ask about this event again.")))

    def next_card(self, plan: Any, line: DayTimeline, item: DayItem | None, calendar: Any) -> s.Next:
        today = self.today
        if item is None:
            return s.Next("NEXT", "", None, DayTimeline.nothing_next_line(calendar))
        now = today.now
        free = DayTimeline.now_free_line(line.items, now, today.clock, calendar.is_read) or ""
        row = self.row(plan, item)
        event = self.event_of(plan, item)
        extra: list[s.Act] = []
        if event is not None and not self.cancel_active(plan, item) and event.id not in self.store.checkin.cancelled:
            offers = any(isinstance(e, ck.MenuMove) for e in CheckInCancel.menu_entries(
                True, event.can_cancel, event.can_move, event.calendar_writable, event.organizer_is_user,
                event.cancel_blocked, item.past))
            if offers:
                extra.append(act("Move…", "event_move", event.id, tip=CheckInText.MOVE_HELP, say=f"Move {item.label}"))
        row = replace(row, buttons=tuple(extra) + row.buttons, detail=DayTimeline.next_time_line(item, today.clock),
                      spoken=DayTimeline.spoken_next_label(item, now) + ": " + row.spoken)
        return s.Next(DayTimeline.next_label(item, now), free, row)

    def agenda(self, plan: Any, line: DayTimeline, nxt: DayItem | None, read: bool) -> s.Agenda | None:
        today = self.today
        base = line.agenda(today.now, self.following)
        agenda = DayTimeline.agenda_without(base, nxt, read)
        earlier = [i for i in agenda.earlier]
        over = [i for i in earlier if self.row_over(plan, i)]
        live = [i for i in earlier if not self.row_over(plan, i)]
        if not agenda.earlier and not agenda.ahead:
            return None
        limit = DayTimeline.rows_before_more(AGENDA_ROWS - (1 if self.week(plan, line, False).full else 0),
                                             has_next=nxt is not None, one_fewer=nxt is not None)
        ahead = agenda.ahead if self.show_all else agenda.first_rows(limit)
        rows: list[Any] = [self.row(plan, i) for i in live]
        if self.following and nxt is None:
            rows.append(s.NowMark(today.clock(today.now)))
        for r in ahead:
            if hasattr(r, "value"):
                rows.append(self.row(plan, r.value))
            else:
                rows.append(s.Free(DayTimeline.free_line(r.start, r.end, self.following and r.start <= today.now,
                                                         today.clock)))
        more = None
        if agenda.things_ahead > limit:
            more = act("Show fewer" if self.show_all else f"Show {agenda.things_ahead - limit} more", "toggle_all")
        return self.earlier_part(plan, over, s.Agenda(False, None, "", (), tuple(rows), more))

    def earlier_part(self, plan: Any, over: list[DayItem], agenda: s.Agenda) -> s.Agenda:
        if not over:
            return agenda
        label = DayTimeline.earlier_line(over)
        return s.Agenda(agenda.lane, act("Hide what's over" if self.show_earlier else "Earlier", "toggle_earlier",
                                         tip="Hide what's over" if self.show_earlier else "Show what's over",
                                         say="Hide what's over" if self.show_earlier else "Earlier: " + label),
                        "" if self.show_earlier else label,
                        tuple(self.row(plan, i) for i in over) if self.show_earlier else (), agenda.rows, agenda.more)

    def lane(self, plan: Any, line: DayTimeline, nxt: DayItem | None) -> s.Agenda | None:
        """Later today, in the wide page: one short row each, with what is due by a time behind Show more."""
        today = self.today
        agenda = line.agenda(today.now, True)
        over = [i for i in agenda.earlier if self.row_over(plan, i)]
        live = [i for i in agenda.earlier if not self.row_over(plan, i)]
        later = DayTimeline.later_rows(agenda, nxt)
        timed = live + later.timed
        limit = DayTimeline.rows_before_more(AGENDA_ROWS, has_next=nxt is not None, one_fewer=False)
        hidden = timed[limit:] + later.due
        shown = timed + later.due if self.show_all else timed[:limit]
        if not timed and not later.due and not over:
            return None
        more = None
        if hidden:
            more = act("Show fewer" if self.show_all else DayTimeline.more_line(hidden, today.clock), "toggle_all")
        base = s.Agenda(True, None, "", (), tuple(self.row(plan, i, True) for i in shown), more)
        return self.earlier_part(plan, over, base)

    # -- old reminders

    def stale(self) -> s.Stale | None:
        model = self.store.stale
        if not model.asks:
            return None
        shown = model.asks if self.show_all_stale else model.asks[:3]
        busy = model.answering is not None
        rows = []
        for ask in shown:
            acts = [act("Keep", "stale_keep", ask.source_id, tip="Keep this reminder; Harbor won't ask about it again",
                        say=f"Keep {ask.title}", enabled=not busy)]
            if ask.source_id not in model.delete_blocked:
                acts.append(act("Delete", "stale_delete", ask.source_id, tip="Delete this reminder from your reminders",
                                say=f"Delete {ask.title} from your reminders", enabled=not busy))
            rows.append(s.StaleRow(ask.title, ask.detail, model.failures.get(ask.source_id, ""), tuple(acts),
                                   model.answering == ask.source_id))
        keep_all = act("Keep all", "stale_keep_all", enabled=not busy,
                       tip="Keep every reminder listed here; Harbor won't ask about them again. Nothing else changes.") \
            if len(model.asks) > 1 else None
        more = act("Show fewer" if self.show_all_stale else f"Show {len(model.asks) - 3} more", "toggle_stale") \
            if len(model.asks) > 3 else None
        return s.Stale(keep_all, StaleRemindersModel.EXPLANATION, tuple(rows), more)

    # -- still to fit, school

    def fit_rows(self, plan: Any) -> list[Any]:
        today = self.today
        start, end = today.day_interval
        return DayTimeline.still_to_fit(
            self.todo_inputs(plan), [Unscheduled(u.task_id, u.title, u.reason) for u in plan.display_unscheduled],
            self.block_inputs(plan, members=False), today.now, start, end, self.following, self.day_clock,
            plan.day_needs, True)

    def waiting(self, plan: Any) -> int:
        if plan.workspace is None or plan.workspace.proactive is None:
            return 0
        away = {t.id for t in plan.workspace.proactive.todos if self.store.needs.is_hidden(pa.brief_row_todo(t))}
        return sum(1 for t in self.todo_inputs(plan)
                   if not t.done and DayTimeline.is_message_source(t.source) and t.id not in away)

    def rest(self, plan: Any) -> s.Rest:
        return s.Rest(self.fit(plan), self.school(plan))

    def fit(self, plan: Any) -> s.Fit | None:
        rows, waiting = self.fit_rows(plan), self.waiting(plan)
        if not rows and not waiting:
            return None
        today, actions = self.today, self.store.actions
        out = []
        for row in rows[:5]:
            todo = self.todo_of(plan, row.todo_id)
            busy = (todo is not None and todo.id in actions.todo_busy) or (
                todo is None and row.task_id is not None and row.id in actions.todo_busy)
            failure = (actions.todo_errors.get(row.todo_id) if row.todo_id else None) or (
                actions.todo_errors.get(row.id) if row.task_id else None) or ""
            acts: list[s.Act] = []
            added = False
            if todo is not None and not busy:
                if todo.can_add_to_day:
                    added = actions.is_added_to_day(todo)
                    if not added:
                        acts.append(act("Add to Day", "todo_add", todo.id, tip="Fit it into today's plan",
                                        enabled=not today.busy))
                acts.append(act("Done", "todo_done", todo.id, tip="Check it off", say=f"Check off {todo.title}"))
            elif todo is None and row.task_id is not None and not busy:
                acts.append(act("Done", "task_done", row.task_id, row.id, tip="Check it off",
                                say=f"Check off {row.title}", enabled=not today.busy))
            out.append(s.FitRow(self.symbol_icon(row.symbol),
                                row.title, row.detail, failure, added, busy, tuple(acts), row.title))
        more = f"+{len(rows) - len(out)} more in the Brief" if len(rows) > len(out) else ""
        return s.Fit(tuple(out), more, act(DayTimeline.messages_waiting_line(waiting), "open", "brief",
                                           tip="Each one is a card in the Brief, with a summary and what you can do")
                     if waiting else None)

    @staticmethod
    def symbol_icon(symbol: str) -> str:
        return {"envelope": "mail", "message": "message", "calendar": "calendar", "checklist": "list",
                "note.text": "file", "clock": "clock"}.get(symbol, "circle")

    def school(self, plan: Any) -> s.School | None:
        if not self.following or plan.study is None:
            return None
        today = self.today
        start, end = today.day_interval
        found = plan.study.day_upcoming(start, end, StudyDaySummary.deadline_ids([n.id for n in plan.study_needs]))
        if found.is_empty:
            return None
        calendar, rows = DayCalendar(today.timezone), []
        for item in found.items:
            due = due_short(item, today.now, calendar, today.clock_locale)
            rows.append(s.SchoolRow(_KINDS.get(item.kind, "file"), item.shown_title, item.course, due,
                                    " · ".join(p for p in (item.shown_title, item.course) if p)))
        spoken = ", ".join(f"{r.title}, due {r.due}" for r in rows)
        return s.School(found.more_line or "Study", tuple(rows), "School this week: " + spoken,
                        act("Study", "open", "study", tip="Your school work", say="School this week. Opens Study."))

    # -- the foot

    def add_row(self) -> s.AddRow:
        return s.AddRow(self.minutes, tuple(act(f"{m} min", "minutes", m) for m in MINUTES),
                        act("Add to day", "add_task"),
                        self.errors.get("add", ""))

    def foot(self, plan: Any) -> s.Foot:
        today = self.today
        menu: list[s.Act | None] = []
        prefs = plan.preferences if plan is not None else None
        if plan is not None and self.following and any(
                b.task_id is not None and (b.end or b.start) > today.now for b in plan.display_blocks):
            menu.append(act("Running 15 minutes late", "replan", prefs.start_minute, prefs.end_minute, None, 15))
        if plan is not None and plan.workspace is not None:
            label = DayTimeline.bring_back_label(plan.workspace.removed_suggestion_blocks)
            if label:
                menu.append(act(label, "bring_back", tip="Harbor may suggest them again, from this plan on"))
        if self.today.report is not None:
            menu.append(act("Report a problem with this plan", "report"))
        replan = act("Replan", "replan", prefs.start_minute, prefs.end_minute, None, None,
                     tip="Fit your day again within your working hours", enabled=not today.busy) if prefs and not self.planning else None
        return s.Foot(act("Make time for…", "toggle_add", tip="Add something to fit into your day",
                          enabled=plan is not None),
                      act("Close planning" if self.planning else "Plan your day", "toggle_planning",
                          tip="Your tasks, working hours, another day, and the daily email", enabled=plan is not None),
                      replan, tuple(menu))

    # -- the evening check-in

    def checkin(self) -> s.CheckIn | None:
        model, today = self.store.checkin, self.today
        if not model.shows_section(today.day):
            return None
        card, active = model.card, model.has_card_cancel_activity
        moving = self.moving[0] if self.moving is not None and self.moving[1] and card.tasks_settled else None
        tasks = events = ()
        events_line = ""
        if not card.tasks_settled:
            tasks = tuple(s.TaskRow(t.title, CheckInText.carried_from(t.carried_from) if t.carried_from else "", (
                act("Done", "ck_decide", t.id, "done", primary=True, enabled=not model.busy),
                act("Tomorrow", "ck_decide", t.id, "tomorrow", enabled=not model.busy),
                act("Drop", "ck_decide", t.id, "drop", enabled=not model.busy))) for t in card.tasks)
        elif card.events and moving is None:
            events_line = model.events_line
            events = tuple(self.event_row(e) for e in card.events)
        outcomes = tuple(s.Line(o.text, "bad" if o.failed else "muted", key=o.id) for o in model.outcome_lines)
        settled_close = None
        if moving is None or not card.tasks_settled:
            settled_close = act(CheckInText.DONE_FOR_TODAY if card.tasks_settled else CheckInText.SKIP_TONIGHT,
                                "ck_complete", enabled=not model.busy and not active,
                                tip=CheckInText.WAIT_HELP if active else CheckInText.CLOSE_HELP)
        return s.CheckIn(CheckInText.TITLE, card.headline, click(ck.CheckInCard.FIRST_EXPLANATION) if card.first else "", tasks,
                         events_line, events, self.mover() if moving is not None else None, outcomes, model.error,
                         "" if settled_close is None else click(model.footer_line), settled_close)

    def event_row(self, event: ck.CheckInEvent) -> s.EventRow:
        model, today = self.store.checkin, self.today
        pending, failed = model.pending_cancels.get(event.id), model.cancel_failures.get(event.id)
        active = model.has_card_cancel_activity
        time = CheckInText.event_time(event, today.clock)
        text, undo, undo_text, quiet, buttons, countdown, retry = "", None, "", "", [], None, None
        if pending is not None:
            undo_text = CheckInText.undo_bar(pending.event)
            undo = act("Undo", "ck_undo", event.id, primary=True, tip=CheckInText.UNDO_HELP,
                       say=CheckInText.undo_accessibility(pending.event))
            countdown = undo_left(pending.started_at, today.now)
        elif event.id in model.cancelling:
            quiet = CheckInText.CANCELLING
        elif event.id in model.cancelled:
            quiet = model.cancelled[event.id]
        elif failed is not None and failed.failure.is_uncertain:
            quiet = CheckInText.CHECK_CALENDAR
        elif event.id in model.kept:
            quiet = CheckInText.KEPT
        else:
            buttons.append(act("Keep", "ck_keep", event.id, primary=True))
            if event.can_move:
                buttons.append(act("Move", "ck_move", event.id, tip=CheckInText.WAIT_HELP if active else CheckInText.MOVE_HELP,
                                   enabled=not active))
            control = CheckInCancel.blocked_control(event.can_cancel, event.calendar_writable, event.organizer_is_user)
            if control == CheckInCancel.BlockedControl.CANCEL:
                buttons.append(act("Cancel", "ck_cancel", event.id, tip=CheckInText.CANCEL_HELP))
            elif control == CheckInCancel.BlockedControl.READ_ONLY:
                text = CheckInText.READ_ONLY
            else:
                text = event.cancel_reason
        if failed is not None and failed.failure.can_retry and event.can_cancel and pending is None:
            retry = act("Try again", "ck_cancel", event.id, tip=CheckInText.RETRY_HELP, enabled=not model.busy)
        return s.EventRow(time, event.title, pending is not None or event.id in model.cancelled, text, undo_text, undo,
                          countdown, tuple(a if not model.busy else replace(a, enabled=False) for a in buttons),
                          failed.failure.message if failed is not None else "", retry, quiet, event.title, event.id)

    def goal(self) -> s.Goal | None:
        model = self.store.checkin
        pulse = model.card.goal_pulse
        if pulse is None or model.goal_answered:
            return None
        ok = not model.busy
        return s.Goal(pulse.goal, ck.goal_pulse_line(pulse), (
            act("On track", "ck_goal", pulse.goal, "on_track", primary=True, enabled=ok),
            act("Behind", "ck_goal", pulse.goal, "behind", enabled=ok),
            act("Done", "ck_goal", pulse.goal, "done", enabled=ok)), CheckInText.PULSE_NOTE, ok)

    # -- Move to...

    def mover(self) -> s.Mover | None:
        if self.moving is None:
            return None
        event, from_card = self.moving
        today = self.today
        calendar = DayCalendar(today.timezone)
        state = self.slots_state
        slots = tuple(s.Slot(m.label, m.reason, act("Move here", "move_here", m.start_ts, primary=True))
                      for m in (self.slots or []))
        text = {"loading": CheckInText.LOOKING, "failed": CheckInText.LOOKUP_FAILED,
                "none": CheckInText.NOTHING_FITS}.get(state, "")
        days: tuple[s.Act, ...] = ()
        times: tuple[s.Act, ...] = ()
        go = None
        if self.other:
            first = calendar.start_of_day(today.now)
            days = tuple(act(self.day_name(ts), "other_day", ts) for ts in (calendar.add_days(first, n) for n in range(14)))
            chosen = self.other_target(event)
            go = act("Move here", "other_go", primary=True,
                     enabled=chosen > today.now and not ck.other_time_disabled(event, chosen))
            times = tuple(act(today.clock(calendar.start_of_day(chosen) + m * 60), "other_time", m)
                          for m in range(6 * 60, 24 * 60, 30))
        label = self.day_name(self.other_target(event)) if self.other else ""
        clock = today.clock(self.other_target(event)) if self.other else ""
        when = event.when_ts
        return s.Mover(CheckInText.move_title(event), CheckInText.now_label(when, self.day_name, today.clock)
                       if when is not None else "", state, text,
                       act("Try again", "retry_slots", tip=CheckInText.LOOKUP_RETRY_HELP) if state == "failed" else None,
                       slots, self.other, None if self.other else act(CheckInText.OTHER_TIME, "other_open",
                                                                       tip=CheckInText.OTHER_TIME_HELP),
                       days, label, times, clock, go, CheckInText.MOVE_NOTE,
                       act("Back", "close_move", tip=CheckInText.BACK_HELP))

    def other_target(self, event: ck.CheckInEvent) -> float:
        calendar = DayCalendar(self.today.timezone)
        day = self.other_date if self.other_date is not None else calendar.add_days(
            calendar.start_of_day(event.when_ts or self.today.now), 1)
        parts = calendar.components(calendar.start_of_day(day))
        return calendar.date_from(parts.year, parts.month, parts.day, self.other_minute // 60, self.other_minute % 60)


def undo_left(started_at: float, now: float) -> float:
    """What is left of the 5-second Undo window, from 1 to 0."""
    return min(1.0, CheckInText.countdown_left(started_at, now))


def needs_offers_done(needs: Any, row: NeedsYouRow) -> bool:
    """Only a confirmed Clear or Mark done takes Done away: a reminder put off in the Brief is still due."""
    from ...logic.day_types import NeedsYouRowAction
    return NeedsYouRowAction.MARK_DONE in needs.actions(row) and not needs.was_cleared(row)
