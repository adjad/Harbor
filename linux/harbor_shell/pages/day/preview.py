"""Pictures of the Day on the invented day. Files named preview.py are left out of the packages."""
from __future__ import annotations

from typing import Any, Callable

from ..brief.preview import DAY, FixtureApi, at, plan, proactive_state, use

TOMORROW = "2026-10-18"
EVENING = at(21)
LATE = at(22.75)


class _Later:
    """A timer that never fires on its own, so a picture is of the page at rest."""

    def cancel(self) -> None:
        return None


def _quiet(ctx: Any) -> None:
    ctx.fixture_options = {"later": lambda _seconds, _fn: _Later()}


class _Api(FixtureApi):
    """The fixture, with a way to swap one reply for another."""

    def replace(self, method: str, path: str, body: Any, status: int = 200) -> None:
        self._replies.pop((method, path), None)
        self.reply(method, path, body, status)


def _use(ctx: Any, day: dict[str, Any], now: float | None = None, **others: Any) -> _Api:
    api = use(ctx, day, **({"now": now} if now is not None else {}), **others)
    ctx.api = replacement = _Api.__new__(_Api)
    replacement.__dict__.update(api.__dict__)
    return replacement


def day_plan(school: bool = False) -> dict[str, Any]:
    """The invented day, with the one task the planner could not place (the service lists it with the plan)."""
    made = plan(proactive_state(), study=school)
    block = {"id": "task-lab", "title": "Finish lab 5 write-up", "start": at(19.25), "end": at(20), "kind": "task",
             "task_id": "t-lab", "warnings": []}
    made["blocks"] = [*made["blocks"], block]
    made["workspace"]["proposed_plan"]["blocks"].append(block)
    made["tasks"] = [{"id": "t-lab", "title": "Finish lab 5 write-up", "day": DAY, "timezone": "America/Los_Angeles",
                      "kind": "task", "duration_minutes": 45, "priority": 2, "due_ts": None, "pinned_start": at(19.25),
                      "status": "active", "revision": 1, "carried_from": None},
                     {"id": "t-essay", "title": "Essay outline", "day": DAY, "timezone": "America/Los_Angeles",
                      "kind": "task", "duration_minutes": 45, "priority": 2, "due_ts": None, "pinned_start": None,
                      "status": "active", "revision": 1, "carried_from": None}]
    return made


def _day(ctx: Any, school: bool = False, now: float | None = None, **others: Any) -> FixtureApi:
    _quiet(ctx)
    return _use(ctx, day_plan(school), now, **others)


def checkin_card(**changes: Any) -> dict[str, Any]:
    """`GET /assistant/checkin`: two planned tasks and three of tomorrow's events (one with guests, one on a
    calendar that cannot be changed is left out by the service, so it is not here)."""
    def event(id: str, title: str, hour: float, end: float, **more: Any) -> dict[str, Any]:
        return {"id": id, "title": title, "when_ts": at(24 + hour), "end_ts": at(24 + end), "all_day": False,
                "source_id": "src-" + id, "calendar": "Home", "invitee_count": 0, "organizer_is_user": True,
                "calendar_writable": True, "cancel_blocked": "", **more}

    card = {"day": DAY, "timezone": "America/Los_Angeles", "due": True, "completed": False, "planned": 3, "done": 1,
            "tasks": [{"id": "t-essay", "title": "Essay outline", "status": "active", "revision": 1, "kind": "task",
                       "duration_minutes": 45, "priority": 1, "due_ts": None, "day": DAY, "carried_from": None,
                       "origin_ts": None},
                      {"id": "t-lab", "title": "Finish lab 5 write-up", "status": "active", "revision": 1, "kind": "task",
                       "duration_minutes": 30, "priority": 1, "due_ts": None, "day": DAY, "carried_from": "2026-10-15",
                       "origin_ts": None}],
            "tomorrow": {"day": TOMORROW, "events": [
                event("e-gym", "Gym with Sam", 8, 9),
                event("e-sync", "Project sync", 10, 10.5, invitee_count=3, organizer_is_user=False,
                      cancel_blocked="Only the organizer can cancel “Project sync”."),
                event("e-club", "Startup club", 17, 18.5)]},
            "carried": [], "first": False,
            "goal_pulse": {"goal": "Run a 10K by December", "status": None, "options": ["on_track", "behind", "done"]}}
    return {**card, **changes}


def stale_asks() -> dict[str, Any]:
    return {"asks": [
        {"source_id": "rem-1", "title": "Call the dentist", "context": "Personal", "age_days": 23, "reason": "old",
         "actions": ["keep", "delete"]},
        {"source_id": "rem-2", "title": "Renew parking permit", "context": "Home", "age_days": 9, "reason": "overdue",
         "passed_date": "10/8", "actions": ["keep", "delete"]},
        {"source_id": "rem-3", "title": "Return library books", "context": "", "age_days": 14, "reason": "old",
         "actions": ["keep", "delete"]}]}


def hours_offer() -> dict[str, Any]:
    return {"offer": {"id": "offer-1", "title": "Dinner with Jo", "source_id": "src-dinner",
                      "when_ts": at(22.5), "duration_minutes": 90, "side": "after",
                      "slot": {"label": "Tomorrow at 6:30 PM", "start_ts": at(24 + 18.5)}}}


def with_reminder() -> dict[str, Any]:
    """A dated reminder the service lets Harbor tick off or delete, and one suggestion that covers two emails."""
    made = day_plan(True)
    work = made["workspace"]
    work["attention"].append({
        "id": "reminders:call-bank", "source": "reminders", "title": "Call the bank", "reason": "", "quote": "",
        "due_ts": at(15), "priority": 1, "reference": "reminders:call-bank", "suggested_minutes": 15,
        "needs_review": False, "backend": "apple"})
    work["needs_you"]["items"].append({"id": "reminders:call-bank", "kind": "due", "text": "Call the bank",
                                       "due_ts": at(15), "all_day": False, "can_complete": True, "fingerprint": "fp-1"})
    group = {"id": "review-mail", "title": "Reply to 2 emails", "start": at(21.5), "end": at(22), "kind": "suggestion",
             "warnings": [], "evidence_id": "mail-1", "members": [
                 {"title": "Can you review my draft?", "evidence_id": "draft", "sender": "Jordan Kim"},
                 {"title": "Thesis meeting", "evidence_id": "thesis", "sender": "Prof. Lee"}]}
    made["blocks"].append(group)
    work["proposed_plan"]["blocks"].append(group)
    return made


def reminders(ctx: Any) -> None:
    _quiet(ctx)
    _use(ctx, with_reminder())


def caught_created(ctx: Any) -> None:
    """A plan Harbor already added from a text, which the person can take back."""
    _day(ctx, True, **{"assistant/attention": {"settings": {"mode": "live", "daily_cap": 3}, "created_today": 1, "recent": [
        {"source_id": "msg-9", "state": "created", "title": "Lunch with Ana", "event_ts": at(19.5), "decided_at": at(10),
         "when": "7:30 PM", "quote": "lunch friday?", "undoable": True}]}})


# ---- the scenes

def day(ctx: Any) -> None:
    _day(ctx)


def day_study(ctx: Any) -> None:
    _day(ctx, True)


def tomorrow(today: dict[str, Any]) -> dict[str, Any]:
    """The invented Sunday: two things on the clock, nothing else."""
    def block(id: str, title: str, start: float, end: float) -> dict[str, Any]:
        return {"id": id, "title": title, "start": at(24 + start), "end": at(24 + end), "kind": "calendar",
                "warnings": []}

    blocks = [block("sun-1", "Brunch with family", 11, 12.5), block("sun-2", "Gym with Sam", 17, 18)]
    work = {**today["workspace"], "attention": [], "needs_you": {"items": [], "more": 0},
            "proposed_plan": {"blocks": blocks, "unscheduled": [], "warnings": []}}
    return {**today, "workspace": work, "day": TOMORROW, "tasks": [], "deadlines": [], "all_day": [], "unscheduled": [],
            "blocks": blocks}


def other_day(ctx: Any) -> Callable[[Any], None]:
    today = day_plan(True)
    _quiet(ctx)
    use(ctx, today, **{"assistant/today": lambda body: tomorrow(today) if (body or {}).get("day") == TOMORROW else today})
    return lambda page: page.act(("pick", TOMORROW))


def evening(ctx: Any) -> None:
    _day(ctx, now=LATE)


def no_calendar(ctx: Any) -> None:
    _quiet(ctx)
    use(ctx, plan(proactive_state(), calendar=False))


def check_in(ctx: Any) -> None:
    _day(ctx, True, now=EVENING, **{"assistant/checkin": checkin_card()})


def check_in_events(ctx: Any) -> None:
    _day(ctx, True, now=EVENING, **{"assistant/checkin": checkin_card(tasks=[], planned=3, done=3)})


def check_in_move(ctx: Any) -> Callable[[Any], None]:
    check_in_events(ctx)
    ctx.api.reply("GET", "/assistant/checkin/move_suggestions", {"suggestions": [
        {"start_ts": at(24 + 9), "end_ts": at(24 + 10), "day": TOMORROW, "label": "Tomorrow at 9:00 AM",
         "reason": "Right after your first free hour starts"},
        {"start_ts": at(24 + 15), "end_ts": at(24 + 16), "day": TOMORROW, "label": "Tomorrow at 3:00 PM",
         "reason": "Nothing else is on then"}]})
    return lambda page: page.act(("ck_move", "e-gym"))


def questions(ctx: Any) -> None:
    _day(ctx, True, **{"assistant/stale_reminders": stale_asks()})
    ctx.api.replace("POST", "/assistant/hours/offer", hours_offer())


def empty(ctx: Any) -> None:
    _quiet(ctx)
    from ..brief.preview import variant
    use(ctx, variant("empty"))


def service_down(ctx: Any) -> None:
    _quiet(ctx)
    _use(ctx, plan(proactive_state()))
    ctx.api.replace("GET", "/assistant/today", None, 0)


def day_add(ctx: Any) -> Callable[[Any], None]:
    _day(ctx)
    return lambda page: page.act(("toggle_add",))


EMAIL = "/assistant/today/workspace/email"


def email_status(**settings: Any) -> dict[str, Any]:
    return {"settings": {"enabled": False, "revision": 0, "recipient": "", "timezone": "America/Los_Angeles", "minute": 480,
                         "start_day": "", **settings},
            "own_addresses": ["ada@mail.example", "ada@school.example"], "identity_ready": True, "identity_detail": "",
            "consent_current": bool(settings.get("enabled")), "delivery_allowed": True, "last_result": None, "health": None}


EXAMPLE = {"token": "example-token-for-pictures-only", "subject": "Your plan for Saturday, October 17",
           "body": "9:00 AM  Study group\n10:00 AM  Office hours\n7:15 PM  Finish lab 5 write-up (45 min)\n\n"
                   "Still to fit: Essay outline (45 min)\n\nRead from: Calendar, Reminders, Email",
           "explanation": "A fresh plan will be composed each day. It goes out from ada@mail.example.",
           "account": "ada@mail.example", "expires_at": 0}


def planning(ctx: Any) -> Callable[[Any], None]:
    _day(ctx)
    return lambda page: page.act(("toggle_planning",))


def planning_edit(ctx: Any) -> Callable[[Any], None]:
    """A task being changed, with a deadline on Tuesday and a time of its own."""
    _day(ctx)

    def open_it(page: Any) -> None:
        for what in (("toggle_planning",), ("edit_task", "t-lab"), ("toggle_due",), ("due_day", "2026-10-20"), ("due_time", 17 * 60)):
            page.act(what)
    return open_it


def planning_email(ctx: Any) -> Callable[[Any], None]:
    """The daily email before it is on: today's example, with the account it would go out from."""
    _day(ctx)
    ctx.api.replace("GET", EMAIL, email_status())
    ctx.api.replace("POST", EMAIL + "/preview", EXAMPLE)

    def open_it(page: Any) -> None:
        for what in (("toggle_planning",), ("toggle_email",), ("email_review",)):
            page.act(what)
    return open_it


def planning_email_on(ctx: Any) -> Callable[[Any], None]:
    """On, but not sending: it was turned on before Harbor kept the sending account."""
    _day(ctx)
    status = email_status(enabled=True, revision=2, recipient="ada@school.example", minute=7 * 60 + 30)
    ctx.api.replace("GET", EMAIL, {
        **status, "health": {"state": "sending_account_missing_review_settings", "checked_at": at(8)},
        "last_result": {"day": "2026-10-16", "status": "missed", "detail": "Harbor was not ready within the 30-minute delivery window."}})

    def open_it(page: Any) -> None:
        page.act(("toggle_planning",))
        page.act(("toggle_email",))
    return open_it


SCENES = {
    "planning": planning, "planning_edit": planning_edit, "planning_email": planning_email,
    "planning_email_on": planning_email_on,
    "day": day, "day_study": day_study, "other_day": other_day, "evening": evening, "no_calendar": no_calendar,
    "check_in": check_in, "check_in_events": check_in_events, "check_in_move": check_in_move,
    "reminders": reminders, "caught_created": caught_created, "questions": questions, "empty": empty, "service_down": service_down, "day_add": day_add,
}
