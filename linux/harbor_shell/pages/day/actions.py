"""What the Day's buttons do. A mixin for `DayPresenter`: each `do_<word>` is one button's action, named by
the first word of an `Act.do` tuple. A change that fails says so on its own row (`errors`), not only in the
day's notice at the top."""
from __future__ import annotations

from typing import Any

from ...logic import day_checkin as ck
from ...logic.day_actions import DayReminderCancel
from ...logic.day_study import (BlockOutcomeSucceeded, StudyBlockCalendar)
from ...logic.day_timeline import DayTimeline
from ...logic.day_types import DayCalendar, DayStyle, NeedsYouRowAction
from ...logic import problem_report
from . import shapes as s
from .live import ended, make_cards

UNDO_SECONDS = 8
WENT_WRONG = "That didn't go through. Try again."


def next_five(now: float) -> float:
    """The next five-minute mark after `now`: where a kept suggestion starts at the earliest."""
    return (int(now // 300) + 1) * 300


def about(title: str, reference: str = "") -> str:
    """What Ask is handed for "Ask Harbor about this": typed for the person to finish and send."""
    return f"About “{title}”" + (f" ({reference})" if reference else "") + ": "


class Actions:
    """Mixed into `DayPresenter`, which holds the state these methods change."""

    def do(self, what: tuple) -> None:
        """Runs a button's action. An unknown word is a mistake, not a silent click."""
        getattr(self, "do_" + what[0])(*what[1:])

    # ---- helpers

    def changed(self) -> None:
        self.store.changed()

    def ask(self, prompt: str) -> None:
        self.ctx.open("ask", prompt=prompt)

    def run(self, key: str, job: Any) -> None:
        """Watches a change to the day: when the service refuses it, the row says why."""
        self.errors.pop(key, None)

        def finished(ok: Any) -> None:
            if ok is False:
                self.errors[key] = self.today.error or WENT_WRONG
            self.changed()
        job.then(finished)

    def refresh_after(self, *_: Any) -> None:
        self.today.refresh(after_mutation=True)

    # ---- the day and its week

    def do_none(self) -> None:
        """A line that only says something."""

    def do_retry(self) -> None:
        self.today.refresh()

    def do_today(self) -> None:
        self.today.return_to_today()
        self.today.refresh()

    def do_pick(self, day: str) -> None:
        """A week card: the planner's own day selection, then a read."""
        card = next((c for c in self.week_cards(self.plan, None, True) if c.day == day), None)
        if card is None or card.is_shown or self.today.busy:
            return
        self.today.return_to_today() if card.is_today else self.today.select_date(card.date)
        self.today.refresh()

    def do_open(self, page: str) -> None:
        self.ctx.open(page)

    def do_link(self, url: str) -> None:
        self.live.open_url(url)

    def do_toggle_all(self) -> None:
        self.show_all = not self.show_all
        self.changed()

    def do_toggle_earlier(self) -> None:
        self.show_earlier = not self.show_earlier
        self.changed()

    def do_toggle_stale(self) -> None:
        self.show_all_stale = not self.show_all_stale
        self.changed()

    # ---- adding a task

    def do_toggle_add(self) -> None:
        self.adding = not self.adding
        self.changed()

    def do_minutes(self, minutes: int) -> None:
        self.minutes = minutes
        self.changed()

    def set_task_text(self, text: str) -> None:
        """What is typed in the add row; it holds the card open and is not drawn back."""
        self.task_text = text

    def do_add_task(self) -> None:
        title = self.task_text.strip()
        if not title:
            self.errors["add"] = "Type what to make time for first."
            self.changed()
            return
        self.errors.pop("add", None)

        def finished(ok: Any) -> None:
            if ok is False:
                self.errors["add"] = self.today.error or WENT_WRONG
            elif self.task_text.strip() == title:
                self.task_text, self.adding = "", False
            self.changed()
        self.today.add(title, "task", self.minutes, 2, None).then(finished)

    # ---- the footer

    def do_replan(self, start: int, end: int, all_day: bool | None = None, delay: int | None = None) -> None:
        self.run("foot", self.today.replan(start, end, delay_minutes=delay, plan_all_day=all_day))

    def do_report(self) -> None:
        self.today.report_problem()

    # ---- the problem report: a file the person saves and shares, never sent from here

    def report_view(self) -> s.Report | None:
        draft = self.today.report
        snapshot = getattr(draft, "snapshot", None)
        if snapshot is None:
            return None
        return s.Report(snapshot.key, draft.note, draft.include_details if snapshot.has_details else None,
                        draft.preview, draft.status, draft.status.startswith("Saved "))

    def report_note(self, text: str) -> None:
        if self.today.report is not None:
            self.today.report.set_note(text)

    def report_details(self, on: bool) -> None:
        if self.today.report is not None:
            self.today.report.set_include_details(on)

    def do_report_close(self) -> None:
        if self.today.report is not None:
            self.today.report.close()

    def do_report_save(self) -> None:
        """Asks where; writes what is previewed then, if this report is still open and the page still in use."""
        draft = self.today.report
        if getattr(draft, "snapshot", None) is None:
            return
        generation = draft.generation

        def chosen(path: str | None) -> None:
            if path and not ended(self.ctx):
                draft.write(path, generation)
        self.ctx.save_file("Save report", f"Harbor-problem-{int(self.today.now)}.json", chosen)

    def do_report_issue(self) -> None:
        self.live.open_url(problem_report.ISSUES)

    def do_bring_back(self) -> None:
        plan = self.plan
        if plan is None or plan.workspace is None:
            return
        self.cancel_remove_timer()
        self.removed = None
        self.run("foot", self.today.mutate("/assistant/today/workspace/suggestions/restore", "POST",
                                           {"evidence_ids": list(plan.workspace.removed_suggestions)}))

    # ---- Remove, with its Undo

    def cancel_remove_timer(self) -> None:
        if self._remove_timer is not None:
            self._remove_timer.cancel()
            self._remove_timer = None

    def show_undo(self, ids: tuple[str, ...], notice: str) -> None:
        self.removed = (ids, notice)
        self.cancel_remove_timer()
        self._remove_timer = self.later(UNDO_SECONDS, self.expire_undo)
        self.changed()

    def expire_undo(self) -> None:
        self._remove_timer, self.removed = None, None
        self.changed()

    def do_remove(self, item_id: str) -> None:
        item = self.find(item_id)
        ids = DayTimeline.removal_ids(item) if item is not None else []
        if not ids:
            return
        notice = DayTimeline.removed_notice(item)
        self.errors.pop(item_id, None)

        def finished(ok: Any) -> None:
            if ok:
                self.show_undo(tuple(ids), notice)
            else:
                self.errors[item_id] = self.today.error or WENT_WRONG
                self.changed()
        self.today.mutate("/assistant/today/workspace/suggestions/remove", "POST", {"evidence_ids": ids}).then(finished)

    def do_undo_remove(self) -> None:
        removed = self.removed
        if removed is None:
            return
        self.cancel_remove_timer()
        ids, _ = removed

        def finished(ok: Any) -> None:
            if ok:
                if self.removed is not None and self.removed[0] == ids:
                    self.removed = None
            else:
                showing = self.removed is not None and self.removed[0] == ids
                if not self.today.error:
                    self.today.error = DayTimeline.undo_failed_notice(showing)
                if showing:
                    self.show_undo(*removed)
            self.changed()
        self.today.mutate("/assistant/today/workspace/suggestions/restore", "POST", {"evidence_ids": list(ids)}).then(finished)

    # ---- a row

    def do_keep(self, item_id: str, minutes: int, exact_start: float | None = None) -> None:
        """Keep a suggestion: it becomes the person's task, pinned at its time (or later)."""
        item, plan = self.find(item_id), self.plan
        if item is None or plan is None:
            return
        need, now = self.need(plan, item), self.today.now
        start = exact_start if exact_start is not None else max(item.start + minutes * 60, next_five(now))
        due = need.due_ts if need is not None and need.due_ts is not None and need.due_ts > now else None
        self.run(item_id, self.today.add(
            item.title, (need.task_kind if need is not None else None) or "task",
            max(5, round((item.end - item.start) / 60)), need.priority if need is not None else 2, due, pinned=start,
            covers=DayTimeline.removal_ids(item)))

    def do_move_missed(self, item_id: str, start: float) -> None:
        """Move a missed flexible block to the next open slot offered by the planner."""
        item, plan = self.find(item_id), self.plan
        if item is None or plan is None:
            return
        if item.style == DayStyle.TASK:
            task = self.task_of(plan, item)
            if task is not None:
                self.run(item_id, self.today.edit(task, {"pinned_start": start}))
            return
        if item.style == DayStyle.SUGGESTED:
            self.do_keep(item_id, 0, exact_start=start)

    def do_not_today(self, item_id: str) -> None:
        item = self.find(item_id)
        if item is None or item.pattern_id is None:
            return
        self.run(item_id, self.today.mutate("/assistant/today/workspace/availability", "POST", {
            "day": self.today.day, "timezone": self.today.timezone, "window": item.pattern_id, "ignored": True}))

    def do_plan_time(self, item_id: str) -> None:
        """A reminder joins the plan as a task the planner fits in. It keeps the reminder's due time as its
        origin, so an old reminder planned today still ages out of the carry-forward."""
        item, plan = self.find(item_id), self.plan
        need = self.need(plan, item) if item is not None and plan is not None else None
        if need is None or DayTimeline.already_planned(need.title, self.planned_tasks(plan)):
            return
        now = self.today.now
        self.run(item_id, self.today.add(
            DayTimeline.planned_title(need.title, need.needs_review and need.ownership != "user"),
            need.task_kind or "task", need.suggested_minutes, need.priority,
            need.due_ts if need.due_ts is not None and need.due_ts > now else None,
            origin=DayTimeline.plan_origin(need.due_ts, now)))

    def do_resize(self, task_id: str, minutes: int) -> None:
        plan = self.plan
        task = next((t for t in plan.tasks if t.id == task_id), None) if plan is not None else None
        if task is None:
            return
        key = next((i.id for i in self.timeline(plan).items if i.task_id == task_id), task_id)
        length = max(1, task.duration_minutes + minutes) if minutes < 0 else min(1440, task.duration_minutes + minutes)
        self.run(key, self.today.edit(task, {"duration_minutes": length}))

    def do_ask_item(self, item_id: str) -> None:
        item, plan = self.find(item_id), self.plan
        if item is None:
            return
        need = self.need(plan, item) if plan is not None else None
        self.ask(about(item.title, need.reference if need is not None else ""))

    def do_ask_member(self, item_id: str, n: int) -> None:
        item, plan = self.find(item_id), self.plan
        if item is None or plan is None or n >= len(item.members):
            return
        member = item.members[n]
        found = next((a for a in (plan.workspace.attention if plan.workspace else []) if a.id == member.evidence_id), None)
        self.ask(about(member.title, found.reference if found is not None else ""))

    # -- plans caught in texts

    def do_add_caught(self, item_id: str) -> None:
        item = self.find(item_id)
        if item is None:
            return
        start = max(item.start, next_five(self.today.now))

        def finished(ok: Any) -> None:
            if ok is False:
                self.errors[item_id] = self.today.error or WENT_WRONG
            else:
                self.do_ignore(item_id)
            self.changed()
        self.errors.pop(item_id, None)
        self.today.add(item.title, "task", 60, 2, None, pinned=start).then(finished)

    def do_ignore(self, item_id: str) -> None:
        item = self.find(item_id)
        if item is None or item.caught_id is None:
            return
        self.ignored.add(item.caught_id)
        self.store.ignored.add(item.caught_id)
        self.changed()

    def do_undo_caught(self, item_id: str) -> None:
        item = self.find(item_id)
        record = self.record(item) if item is not None else None
        if record is None:
            return
        self.store.attention.undo(record, lambda _: self.after_undo_caught(item_id))

    def after_undo_caught(self, item_id: str) -> None:
        error = self.store.attention.error
        if error:
            self.errors[item_id] = error
        self.today.refresh(after_mutation=True)
        self.changed()

    # -- to-dos, reminders

    def todo(self, todo_id: str) -> Any:
        plan = self.plan
        return self.todo_of(plan, todo_id) if plan is not None else None

    def do_todo_done(self, todo_id: str) -> None:
        todo = self.todo(todo_id)
        if todo is not None:
            self.store.actions.toggle_done(todo, self.today)

    def do_todo_add(self, todo_id: str) -> None:
        todo = self.todo(todo_id)
        if todo is not None:
            self.store.actions.add_to_day(todo, self.today)

    def do_task_done(self, task_id: str, key: str) -> None:
        self.store.actions.complete_plan_task(task_id, key, self.today)

    def do_need_done(self, item_id: str) -> None:
        item, plan = self.find(item_id), self.plan
        row = self.need_row(plan, item) if item is not None and plan is not None else None
        if row is None:
            return
        self.store.needs.perform(NeedsYouRowAction.MARK_DONE, row,
                                 lambda ok: self.refresh_after() if ok else self.changed())

    def do_ask_cancel(self, reminder_id: str) -> None:
        self.store.reminder_cancel.ask(reminder_id)
        self.changed()

    def do_keep_reminder(self) -> None:
        self.store.reminder_cancel.keep()
        self.changed()

    def do_delete_reminder(self, reminder_id: str) -> None:
        plan = self.plan
        need = next((n for n in plan.workspace.attention if n.id == reminder_id), None) \
            if plan is not None and plan.workspace is not None else None
        if need is None:
            return
        store = DayReminderCancel.store(need.reason, need.backend)
        started = self.store.reminder_cancel.confirm(
            self.store.api, need.id, need.title, need.due_ts, store,
            lambda done: self.today.refresh(after_mutation=True, done=lambda _: done()),
            lambda text: self.ctx.notice(text, bad=True), self.changed)
        if started:
            self.changed()

    # -- a study block's calendar add

    def do_cal_add(self, block_id: str) -> None:
        self.study_calendar(StudyBlockCalendar.Operation.ADD, block_id)

    def do_cal_undo(self, block_id: str) -> None:
        self.study_calendar(StudyBlockCalendar.Operation.UNDO, block_id)

    def study_calendar(self, operation: Any, block_id: str) -> None:
        """Sends the add or its undo; the service books it. Success reads the day again, so `added` comes
        from the service."""
        adds = self.store.block_adds
        if not adds.update(lambda ledger: ledger.begin(operation, block_id)):
            return

        def answered(outcome: Any) -> None:
            adds.update(lambda ledger: ledger.finish(operation, block_id, outcome))
            if isinstance(outcome, BlockOutcomeSucceeded):
                self.today.refresh(after_mutation=True, done=lambda _: self.settle_block(block_id))
        self.today.study_block_calendar(operation, block_id).then(answered)

    def settle_block(self, block_id: str) -> None:
        plan = self.today.current_plan
        block = next((b for b in plan.display_blocks if b.id == block_id), None) if plan is not None else None
        self.store.block_adds.update(lambda ledger: ledger.settle(
            block_id, block.added if block is not None else None, plan.generated_at if plan is not None else None))

    def do_review(self, item_id: str) -> None:
        """Study makes flash cards from the slides that cover the deadline."""
        item, plan = self.find(item_id), self.plan
        deadline = self.deadline(plan, item) if item is not None and plan is not None else None
        if deadline is None or deadline.review is None or not deadline.review.offered:
            return
        make_cards(self.ctx, deadline.review.pages, deadline.title)

    # ---- calendar events: cancel, move

    def event_by_id(self, event_id: str) -> tuple[ck.CheckInEvent, bool] | None:
        """The event, and whether it is the evening card's own row (its ids are the card's)."""
        for event in self.store.checkin.card.events:
            if event.id == event_id:
                return event, True
        plan = self.plan
        for block in plan.display_blocks if plan is not None else []:
            event = ck.calendar_event(block)
            if event is not None and event.id == event_id:
                return event, False
        return None

    def do_event_cancel(self, event_id: str) -> None:
        found = self.event_by_id(event_id)
        if found is None:
            return
        if self.moving is not None and self.moving[0].id == event_id:
            self.close_move()          # not moving what is being cancelled
        self.store.checkin.begin_cancel(found[0], self.today.timezone, from_card=False, day=self.today.day)

    def do_event_undo(self, event_id: str) -> None:
        pending = self.store.checkin.pending_cancels.get(event_id)
        if pending is not None:
            self.store.checkin.undo_cancel(pending.event)

    def do_event_move(self, event_id: str) -> None:
        found = self.event_by_id(event_id)
        if found is not None:
            self.open_move(found[0], False)

    def do_ck_move(self, event_id: str) -> None:
        found = self.event_by_id(event_id)
        if found is not None:
            self.open_move(found[0], True)

    def open_move(self, event: ck.CheckInEvent, from_card: bool) -> None:
        self.moving = (event, from_card)
        self.other, self.other_date = False, None
        parts = DayCalendar(self.today.timezone).components(event.when_ts) if event.when_ts else None
        self.other_minute = (parts.hour * 60 + parts.minute) // 5 * 5 if parts is not None else 9 * 60
        self.look_for_slots()

    def look_for_slots(self) -> None:
        if self.moving is None:
            return
        event, from_card = self.moving
        self._lookup += 1
        token = self._lookup
        self.slots, self.slots_state = None, "loading"
        day = (self.store.checkin.card.tomorrow_day or self.today.day) if from_card else self.today.day

        def found(slots: list[ck.MoveSlot] | None) -> None:
            if token != self._lookup or self.moving is None:
                return
            self.slots = slots or []
            self.slots_state = "failed" if slots is None else ("slots" if slots else "none")
            self.other = not slots
            self.changed()
        self.changed()
        self.store.checkin.move_suggestions(event, day, self.today.timezone, found)

    def do_retry_slots(self) -> None:
        self.look_for_slots()

    def close_move(self) -> None:
        if self.moving is None:
            return
        self.moving, self.slots, self.other = None, None, False
        self._lookup += 1
        self.changed()

    def do_close_move(self) -> None:
        self.close_move()

    def request_move(self, start: float) -> None:
        """Opens Ask with the request typed in. Nothing is sent and nothing moves until the person does."""
        if self.moving is None:
            return
        self.ask(ck.move_request(self.moving[0], start, self.day_name, self.today.clock))
        self.close_move()

    def do_move_here(self, start: float) -> None:
        self.request_move(start)

    def do_other_open(self) -> None:
        self.other = True
        self.changed()

    def do_other_day(self, day: float) -> None:
        self.other_date = day
        self.changed()

    def do_other_time(self, minute: int) -> None:
        self.other_minute = minute
        self.changed()

    def do_other_go(self) -> None:
        if self.moving is not None:
            self.request_move(self.other_target(self.moving[0]))

    # ---- the evening check-in

    def do_ck_decide(self, task_id: str, decision: str) -> None:
        task = next((t for t in self.store.checkin.card.tasks if t.id == task_id), None)
        if task is not None:
            self.store.checkin.decide(task, decision, self.today.day, self.today.timezone, self.refresh_after)

    def do_ck_complete(self) -> None:
        self.store.checkin.complete(self.today.day, self.today.timezone, self.refresh_after)

    def do_ck_keep(self, event_id: str) -> None:
        found = self.event_by_id(event_id)
        if found is not None:
            self.store.checkin.keep(found[0])

    def do_ck_cancel(self, event_id: str) -> None:
        found = self.event_by_id(event_id)
        if found is not None:
            self.store.checkin.begin_cancel(found[0], self.today.timezone)

    def do_ck_undo(self, event_id: str) -> None:
        self.do_event_undo(event_id)

    def do_ck_goal(self, goal: str, status: str) -> None:
        self.store.checkin.answer_goal(goal, status)

    # ---- old reminders, the hours offer

    def ask_of(self, source_id: str) -> Any:
        return next((a for a in self.store.stale.asks if a.source_id == source_id), None)

    def do_stale_keep(self, source_id: str) -> None:
        ask = self.ask_of(source_id)
        if ask is not None:
            self.store.stale.keep(ask, self.changed)

    def do_stale_delete(self, source_id: str) -> None:
        ask = self.ask_of(source_id)
        if ask is not None:
            self.store.stale.delete(ask, self.changed)

    def do_stale_keep_all(self) -> None:
        self.store.stale.keep_all(self.changed)

    def do_hours_move(self) -> None:
        offer = self.store.hours.offer
        if offer is None:
            return
        self.ask(offer.move_request(self.day_name, self.today.clock))
        self.store.hours.taken()

    def do_hours_keep(self) -> None:
        self.store.hours.keep()

