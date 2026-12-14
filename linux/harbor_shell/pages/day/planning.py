"""Plan your day: your tasks, this day's working hours, another day, and the daily plan email.

The Mac keeps these in the planner of its Harbor window (TodayView.swift, DailyEmailSettingsView). Here they
open inside the Day. A mixin for `DayPresenter`: the methods named after a part make its values for the view,
and each `do_<word>` is a button.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from ...logic.day_email import HEALTH, NO_ACCOUNT, RESULTS, DailyEmail
from ...logic.day_plan import TodayHoursDraft, day_string, picker_date, zone_of
from ...logic.day_types import DayCalendar
from . import shapes as s

KINDS = (("study", "Study"), ("project", "Project"), ("task", "Task"))
PRIORITIES = ((1, "High"), (2, "Normal"), (3, "Low"))
LENGTHS = (5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, 360, 480)
END_OF_DAY = 24 * 60
DAYS_AHEAD = 28
EMAIL_ABOUT = ("Harbor writes a new plan each day from your calendar, reminders, mail, texts, notes and tasks, and "
               "emails it to you. An example shows today's; later ones differ.")
EMAIL_RULES = ("This computer must be on and Harbor running. If it can't go out within 30 minutes, that day is "
               "skipped. Connecting or removing an account turns it off until you review it again.")


def act(label: str, *do: Any, **options: Any) -> s.Act:
    return s.Act(label, tuple(do), **options)


def length(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours} h" if hours else "", f"{rest} min" if rest or not hours else "") if p)


def is_place(value: Any) -> bool:
    return isinstance(value, str) and zone_of(value) is not None


@dataclass(frozen=True)
class Draft:
    """A task being written or changed. A deadline is a day and a minute of it, where END_OF_DAY is the
    midnight that closes the day, so "due Friday" never reads as Saturday at 12:00 AM."""
    task: Any                              # the TodayTask being changed, None for a new one
    zone: str
    day: str                               # the day it is planned for; a pin is a time on it
    title: str = field(default="", compare=False)
    kind: str = "study"
    minutes: int = 45
    priority: int = 2
    due_day: str | None = None
    due_minute: int = END_OF_DAY
    pin: int | None = None


class Planning:
    """Mixed into `DayPresenter`."""

    def start_planning(self) -> None:
        self.planning = False
        self.draft: Draft | None = None
        self.hours = TodayHoursDraft()
        self._hours_day = ""
        self.put_away: dict[str, str] = {}      # a removed task, and the status Undo gives it back
        self.emailing = False
        self.email = DailyEmail(self.today, self.changed)

    # ---- times

    def at(self, day: str, minute: int, zone: str) -> float:
        calendar = DayCalendar(zone)
        year, month, date = (int(p) for p in day.split("-"))
        return calendar.date_from(year, month, date, minute // 60, minute % 60)

    def split(self, ts: float, zone: str) -> tuple[str, int]:
        """The day and minute of a deadline; midnight closes the day before."""
        calendar = DayCalendar(zone)
        parts = calendar.components(ts)
        if parts.hour == parts.minute == 0:
            return calendar.day_key(calendar.add_days(ts, -1)), END_OF_DAY
        return calendar.day_key(ts), parts.hour * 60 + parts.minute

    def minute_name(self, minute: int) -> str:
        return "End of day" if minute == END_OF_DAY else self.today.working_minute_label(minute, self.today.clock_locale)

    def draft_day_name(self, day: str, zone: str) -> str:
        return self.day_name(picker_date(day, zone, self.today.now))

    def days_from_now(self, zone: str, also: str | None = None) -> list[str]:
        calendar = DayCalendar(zone)
        first = calendar.start_of_day(self.today.now)
        days = [calendar.day_key(calendar.add_days(first, n)) for n in range(DAYS_AHEAD)]
        return sorted({*days, also}) if also else days

    def steps(self, word: str, now: int | None, *, every: int = 30, last: int = 0) -> tuple[s.Act, ...]:
        minutes = set(range(0, 24 * 60, every)) | ({now} if now is not None else set()) | ({last} if last else set())
        return tuple(act(self.minute_name(m), word, m) for m in sorted(minutes))

    # ---- what the view draws

    def planning_part(self, plan: Any, holding: bool) -> s.Planning | None:
        if not self.planning or plan is None:
            return None
        today = self.today
        if self._hours_day != today.day:
            self._hours_day = today.day
            self.hours.reset()
            # Undo stays on the day it was made on.
            self.put_away = {}
        prefs = plan.preferences
        self.hours.follow(prefs.start_minute, prefs.end_minute)
        free = not today.busy and not holding
        start, end = self.hours.start, self.hours.end

        def time(minute: int) -> str:
            return today.working_minute_label(minute, today.clock_locale)
        return s.Planning(
            day=s.Choice(self.day_name(today.selected_date), tuple(
                act(self.draft_day_name(d, today.timezone), "plan_day", d) for d in self.days_from_now(today.timezone)),
                "Choose the day to plan", free),
            start=s.Choice(time(start), tuple(act(time(m), "hours_start", m) for m in TodayHoursDraft.start_options(start)),
                           "When this day starts", free),
            end=s.Choice(time(end), tuple(act(time(m), "hours_end", m) for m in TodayHoursDraft.end_options(end)),
                         "When this day ends", free),
            use=act("Replan", "use_hours", start, end, tip="Fit this day within these hours", enabled=free and start < end),
            hours_note="" if start < end else "The day has to start before it ends.",
            tasks=tuple(self.task_line(t, plan, free) for t in plan.tasks if t.status != "dismissed" or t.id in self.put_away),
            new=act("New task", "new_task", tip="Set its type, length, priority, deadline or time", enabled=free),
            editor=self.editor(free) if self.draft is not None else None,
            error=self.errors.get("planning", ""),
            email=self.email_part() if self.emailing else None,
            email_toggle=act("Close daily email" if self.emailing else "Email my day plan…", "toggle_email",
                             tip="Have Harbor email you the plan each day"))

    def task_line(self, task: Any, plan: Any, free: bool) -> s.PlanTask:
        done, failure = task.status == "done", self.errors.get("plan:" + task.id, "")
        if task.status == "dismissed":
            return s.PlanTask(task.id, f"Removed “{task.title}”", "", False, None, (), (), failure,
                              act("Undo", "restore_task", task.id, say=f"Undo: removed {task.title}", enabled=free))
        zone = task.editing_time_zone
        parts = [length(task.duration_minutes), dict(KINDS).get(task.kind, "Task")]
        if task.priority != 2:
            parts.append(dict(PRIORITIES).get(task.priority, "Normal") + " priority")
        if task.due_ts is not None:
            day, minute = self.split(task.due_ts, zone)
            parts.append("Due " + self.draft_day_name(day, zone) + ("" if minute == END_OF_DAY else
                                                                   ", " + self.minute_name(minute)))
        if task.pinned_start is not None:
            parts.append("Pinned at " + self.today.clock(task.pinned_start))
        block = next((b for b in plan.display_blocks if b.task_id == task.id), None)
        pin = None
        if task.pinned_start is not None:
            pin = act("Unpin", "unpin_task", task.id, enabled=free)
        elif block is not None:
            pin = act(f"Pin at {self.today.clock(block.start)}", "pin_task", task.id, block.start, enabled=free)
        minutes = task.duration_minutes
        return s.PlanTask(
            task.id, task.title, " · ".join(parts), done,
            act("Reopen" if done else "Done", "flip_task", task.id, enabled=free,
                say=f"{'Reopen' if done else 'Mark done'}: {task.title}", tip="Reopen task" if done else "Mark done"),
            (act("−15", "task_minutes", task.id, max(1, minutes - 15), say=f"15 minutes less for {task.title}",
                 enabled=free and minutes > 1),
             act("+15", "task_minutes", task.id, min(1440, minutes + 15), say=f"15 minutes more for {task.title}",
                 enabled=free and minutes < 1440)),
            tuple(a for a in (act("Edit", "edit_task", task.id, enabled=free), pin,
                              act("Remove", "put_away_task", task.id, enabled=free)) if a is not None), failure)

    def editor(self, free: bool) -> s.TaskEditor:
        d = self.draft
        due = pin = None
        if d.due_day is not None:
            due = (s.Choice(self.draft_day_name(d.due_day, d.zone), tuple(
                       act(self.draft_day_name(day, d.zone), "due_day", day) for day in self.days_from_now(d.zone, d.due_day)),
                       "The day it is due", free),
                   s.Choice(self.minute_name(d.due_minute), self.steps("due_time", d.due_minute, last=END_OF_DAY),
                            "The time it is due", free))
        if d.pin is not None:
            pin = s.Choice(self.minute_name(d.pin), self.steps("pin_time", d.pin, every=15),
                           f"When it starts on {self.draft_day_name(d.day, d.zone)}", free)
        lengths = sorted({*LENGTHS, d.minutes})
        return s.TaskEditor(
            key="new" if d.task is None else d.task.id,
            heading="New task" if d.task is None else "Edit task",
            zone="" if d.zone == self.today.timezone else f"Times are in {d.zone}.",
            kind=s.Choice(dict(KINDS).get(d.kind, "Task"), tuple(act(n, "draft", "kind", k) for k, n in KINDS), "Type", free),
            minutes=s.Choice(length(d.minutes), tuple(act(length(m), "draft", "minutes", m) for m in lengths),
                             "Your estimate for how long it takes", free),
            priority=s.Choice(dict(PRIORITIES).get(d.priority, "Normal") + " priority",
                              tuple(act(n, "draft", "priority", p) for p, n in PRIORITIES), "Priority", free),
            due=due, due_toggle=act("No deadline" if due else "Add a deadline", "toggle_due", enabled=free),
            pin=pin, pin_toggle=act("Any time" if pin else "Pin a time", "toggle_pin", enabled=free,
                                    tip="A pinned task keeps its time when the day is planned again"),
            save=act("Add to day" if d.task is None else "Save", "save_task", primary=True, enabled=free),
            cancel=act("Cancel", "close_task"), error=self.errors.get("editor", ""))

    def email_part(self) -> s.Email:
        e, status = self.email, self.email.status
        refresh = act("Refresh accounts", "email_refresh", enabled=not e.busy)
        if status is None:
            return s.Email(EMAIL_ABOUT, "" if e.error else "Reading the daily email's settings…", (), None, None, None,
                           None, None, None, refresh, e.error)
        lines = []
        if not status.allowed:
            lines.append(s.Line("Harbor's access setting doesn't allow email. Change it in Settings first.", "warn"))
        if status.enabled and not status.consent_current:
            lines.append(s.Line("Your connected accounts changed, so it won't send. Review an example and turn it on again.",
                                "warn"))
        elif status.enabled and status.health in HEALTH:
            lines.append(s.Line(HEALTH[status.health], "warn"))
        if not status.ready:
            lines.append(s.Line("Harbor hasn't confirmed an email address of yours yet. Connect a mail account in Settings, "
                                "or refresh in a minute.", "warn"))
        if status.enabled and status.account:
            lines.append(s.Line(f"Goes out from {status.account}.", "muted"))
        if status.last is not None:
            day, result, detail = status.last
            if picker_date(day, self.today.timezone):          # 0 for one that can't be read: shown as it came
                day = self.draft_day_name(day, self.today.timezone)
            lines.append(s.Line(f"Last plan ({day}): {RESULTS.get(result, result.replace('_', ' '))}. {detail}".strip(), "muted"))
        lines.append(s.Line(EMAIL_RULES, "muted"))
        zones = [z for z in dict.fromkeys((e.timezone, self.today.timezone)) if is_place(z)]
        example = None
        if e.example is not None:
            x = e.example
            example = s.Example(f"To {e.recipient}" + (f", from {x.account}" if x.account else ""), x.subject, x.body,
                                x.explanation, "" if x.account else NO_ACCOUNT)
        return s.Email(
            EMAIL_ABOUT, "Daily email is on" if status.enabled else "Daily email is off", tuple(lines),
            s.Choice(e.recipient or "No address yet", tuple(act(a, "email_to", a) for a in status.addresses),
                     "Which of your addresses gets it", not e.busy and bool(status.addresses)),
            s.Choice(self.minute_name(e.minute), self.steps("email_time", e.minute, every=15), "When it is sent each day",
                     not e.busy),
            s.Choice(e.timezone, tuple(act(z, "email_zone", z) for z in zones), "Time zone", not e.busy),
            example,
            act("Turn on daily email", "email_on", primary=True, enabled=e.can_turn_on) if example is not None
            else act("Review example email", "email_review", enabled=e.can_review),
            act("Pause daily email", "email_pause", enabled=not e.busy) if status.enabled else None, refresh, e.error)

    # ---- what the buttons do

    def do_toggle_planning(self) -> None:
        self.planning = not self.planning
        self.changed()

    def do_plan_day(self, day: str) -> None:
        today = self.today
        if today.busy:
            return
        if day == day_string(today.now, today.timezone):
            today.return_to_today()
        else:
            today.select_date(picker_date(day, today.timezone, today.now))
        today.refresh()
        self.changed()

    def do_hours_start(self, minute: int) -> None:
        self.hours.set_start(minute)
        self.changed()

    def do_hours_end(self, minute: int) -> None:
        self.hours.set_end(minute)
        self.changed()

    def do_use_hours(self, start: int, end: int) -> None:
        def finished(ok: Any) -> None:
            # Hours that weren't saved stay in the pickers, to send again.
            if ok is not False:
                self.hours.reset()
            self.changed()
        self.run("planning", self.today.replan(start, end).then(finished))

    def planned(self, task_id: str) -> Any:
        plan = self.today.current_plan
        return next((t for t in plan.tasks if t.id == task_id), None) if plan is not None else None

    def change_task(self, task_id: str, values: dict[str, Any]) -> Any:
        """Sends one change to a task as it stands now; None when it left the day meanwhile."""
        task = self.planned(task_id)
        if task is None:
            self.errors["planning"] = "That task is no longer on this day."
            self.changed()
            return None
        self.errors.pop("planning", None)
        job = self.today.edit(task, values)
        self.run("plan:" + task_id, job)
        return job

    def do_flip_task(self, task_id: str) -> None:
        task = self.planned(task_id)
        self.change_task(task_id, {"status": "active" if task is not None and task.status == "done" else "done"})

    def do_task_minutes(self, task_id: str, minutes: int) -> None:
        self.change_task(task_id, {"duration_minutes": minutes})

    def do_pin_task(self, task_id: str, start: float) -> None:
        self.change_task(task_id, {"pinned_start": start, "day": self.today.day, "timezone": self.today.timezone})

    def do_unpin_task(self, task_id: str) -> None:
        self.change_task(task_id, {"pinned_start": None})

    def do_put_away_task(self, task_id: str) -> None:
        task = self.planned(task_id)
        if task is not None:
            self.put_away[task_id] = task.status
        job = self.change_task(task_id, {"status": "dismissed"})
        if job is None:
            self.put_away.pop(task_id, None)
            return
        if self.draft is not None and self.draft.task is not None and self.draft.task.id == task_id:
            self.draft = None
        job.then(lambda ok: self.put_away.pop(task_id, None) if ok is False else None)

    def do_restore_task(self, task_id: str) -> None:
        job = self.change_task(task_id, {"status": self.put_away.get(task_id, "active")})
        if job is not None:
            job.then(lambda ok: self.put_away.pop(task_id, None) if ok is not False else None)

    # ---- the editor

    def do_new_task(self) -> None:
        self.errors.pop("editor", None)
        self.draft = Draft(None, self.today.timezone, self.today.day)
        self.changed()

    def do_edit_task(self, task_id: str) -> None:
        task = self.planned(task_id)
        if task is None:
            return
        self.errors.pop("editor", None)
        zone = task.editing_time_zone
        due = self.split(task.due_ts, zone) if task.due_ts is not None else (None, END_OF_DAY)
        pin = None
        if task.pinned_start is not None:
            parts = DayCalendar(zone).components(task.pinned_start)
            pin = parts.hour * 60 + parts.minute
        self.draft = Draft(task, zone, task.day, task.title, task.kind, task.duration_minutes, task.priority, *due, pin)
        self.changed()

    def do_close_task(self) -> None:
        self.draft = None
        self.errors.pop("editor", None)
        self.changed()

    def set_draft(self, **changes: Any) -> None:
        if self.draft is not None:
            self.draft = replace(self.draft, **changes)

    def set_draft_title(self, text: str) -> None:
        """What is typed in the editor; it holds the card open and is not drawn back."""
        self.set_draft(title=text)

    def do_draft(self, name: str, value: Any) -> None:
        self.set_draft(**{name: value})
        self.changed()

    def do_toggle_due(self) -> None:
        if self.draft is not None:
            self.do_draft("due_day", self.draft.day if self.draft.due_day is None else None)

    def do_due_day(self, day: str) -> None:
        self.do_draft("due_day", day)

    def do_due_time(self, minute: int) -> None:
        self.do_draft("due_minute", minute)

    def do_toggle_pin(self) -> None:
        if self.draft is None:
            return
        start = None
        if self.draft.pin is None:
            # Where the planner has it, else the next quarter hour today, else the start of that day.
            plan, task = self.today.current_plan, self.draft.task
            block = next((b for b in plan.display_blocks if task is not None and b.task_id == task.id), None) if plan else None
            calendar = DayCalendar(self.draft.zone)
            parts = calendar.components(block.start if block is not None else self.today.now)
            start = self.hours.start
            if block is not None:
                start = parts.hour * 60 + parts.minute
            elif self.draft.day == calendar.day_key(self.today.now):
                start = min(END_OF_DAY - 15, (parts.hour * 60 + parts.minute) // 15 * 15 + 15)
        self.do_draft("pin", start)

    def do_pin_time(self, minute: int) -> None:
        self.do_draft("pin", minute)

    def do_save_task(self) -> None:
        d = self.draft
        if d is None or self.today.busy:
            return
        title = d.title.strip()
        if not title:
            self.errors["editor"] = "Give the task a name first."
            self.changed()
            return
        self.errors.pop("editor", None)
        due = None if d.due_day is None else self.at(d.due_day, d.due_minute, d.zone)
        pin = None if d.pin is None else self.at(d.day, d.pin, d.zone)
        if d.task is None and d.day != self.today.day:
            self.errors["editor"] = "Another day is open now. Go back to the day this task is for, or start it again."
            self.changed()
            return
        if d.task is not None:
            # An untouched time is sent back exactly as it was, seconds included.
            t = d.task
            if t.due_ts is not None and (d.due_day, d.due_minute) == self.split(t.due_ts, d.zone):
                due = t.due_ts
            if t.pinned_start is not None and pin is not None and 0 <= t.pinned_start - pin < 60:
                pin = t.pinned_start
            job = self.today.edit(t, t.edit_fields(title, d.kind, d.priority, d.minutes, due, pin))
        else:
            job = self.today.add(title, d.kind, d.minutes, d.priority, due, pinned=pin)

        def finished(ok: Any) -> None:
            if ok is False:
                self.errors["editor"] = self.today.error or "That didn't go through. Try again."
            elif self.draft == d:
                self.draft = None
            self.changed()
        job.then(finished)

    # ---- the daily email

    def do_toggle_email(self) -> None:
        self.emailing = not self.emailing
        if self.emailing:
            self.email.load()
        self.changed()

    def do_email_refresh(self) -> None:
        self.email.load()

    def do_email_to(self, address: str) -> None:
        self.email.choose(recipient=address)

    def do_email_time(self, minute: int) -> None:
        self.email.choose(minute=minute)

    def do_email_zone(self, zone: str) -> None:
        self.email.choose(timezone=zone)

    def do_email_review(self) -> None:
        self.email.review()

    def do_email_on(self) -> None:
        self.email.turn_on()

    def do_email_pause(self) -> None:
        self.email.pause()
