"""What the Day tab does with a row: cancel a reminder, hold a day's plan while the next loads, and the
small stores and refresh rules behind its cards and Study actions.

Port of DayReminderCancel and DayPlanHold (app/Sources/HarborApp/NotchDay.swift) and the pure and
state parts of NotchDayView.swift: `extension DayReminderCancel`, DayCards, IgnoredCaught,
SchoolActions and StudyBlockAdds. What the app takes from the system is passed in: the service `api`
(get/post/delete(path, body, done), done(status, json) called once, status 0 for no reply), the saved
list, the Study model and the refresh calls. Nothing here waits: every call hands back through a callback,
for the GTK main loop.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, FrozenSet, List, NamedTuple, Optional, Protocol, Sequence, TypeVar
from urllib.parse import quote

from .day_study import SchoolPage, StudyBlockLedger, StudyBriefCard, StudyBriefCardOpen, StudyBriefCardReview, SchoolSlidesText

Plan = TypeVar("Plan")


class NoReply(NamedTuple):
    message: str
    uncertain: bool


class ServiceApi(Protocol):
    def post(self, path: str, body: Any, done: Callable[[int, Any], None]) -> None: ...


# The app's URL error numbers for a request that never left (cannot connect, cannot find host, DNS
# failure, offline). The shell's api reports only "no reply" (status 0), so `send` never has one of
# these; the pure `no_reply` keeps the rule for them.
_NOT_SENT: FrozenSet[int] = frozenset({-1004, -1003, -1006, -1009})


class DayReminderCancel:
    """Cancel on a Day reminder row: one inline question, then `POST /assistant/needs_you/<id>/cancel`,
    which deletes the exact reminder and reads back that it is gone (needs_you_api.cancel)."""

    # Where an item lives. The names are keys; `label` is how a sentence says them.
    REMINDERS: ClassVar[str] = "Reminders"
    GOOGLE_TASKS: ClassVar[str] = "Google Tasks"
    question_text: ClassVar[str] = "Delete from your reminders?"

    @staticmethod
    def label(store: str) -> str:
        return "your reminders" if store == DayReminderCancel.REMINDERS else store

    @staticmethod
    def question(reason: str, backend: Optional[str]) -> str:
        """The question for one row: a Google task is deleted from Google Tasks, not the reminders
        list (store(reason:backend:))."""
        if DayReminderCancel.store(reason, backend) == DayReminderCancel.GOOGLE_TASKS:
            return "Delete from Google Tasks?"
        return DayReminderCancel.question_text

    @staticmethod
    def is_cancellable(id: str, source: str, due: Optional[float]) -> bool:
        """A dated reminder, named by the id the service's Needs you route takes."""
        return source == "reminders" and id.startswith("reminders:") and due is not None and _finite(due)

    @staticmethod
    def failure(status: int, body: Any) -> Optional[str]:
        """Pure: what a reply means for the row. `body` is the reply's JSON text."""
        if status == 200:
            return None
        try:
            parsed = json.loads(body.decode("utf-8") if isinstance(body, (bytes, bytearray)) else body)
        except (ValueError, UnicodeDecodeError, RecursionError, TypeError):
            parsed = None
        return DayReminderCancel.failure_of(status, parsed)

    @staticmethod
    def failure_of(status: int, parsed: Any) -> Optional[str]:
        """The same from a reply already parsed, as `api` hands it over."""
        if status == 200:
            return None
        detail = parsed.get("detail") if isinstance(parsed, dict) else None
        return detail if isinstance(detail, str) else f"Your reminders didn't confirm the delete ({status})."

    @staticmethod
    def store(reason: str, backend: Optional[str]) -> str:
        """Where a row's item is deleted from, for the words. The service marks a Google task with
        `backend` (daily_workspace.assess), since the profile's "From <name>, ..." can stand in front of
        its "Google Tasks." reason; an older service without the mark has only the reason's start."""
        if backend == "google_tasks" or reason.startswith("Google Tasks."):
            return DayReminderCancel.GOOGLE_TASKS
        return DayReminderCancel.REMINDERS

    @staticmethod
    def done_help(reason: str, backend: Optional[str]) -> str:
        """The Done button's tip for a row: it checks the item off where it lives."""
        return "Check it off in " + DayReminderCancel.label(DayReminderCancel.store(reason, backend))

    @staticmethod
    def opens_reminders_app(reason: str, backend: Optional[str]) -> bool:
        """Whether the row's item lives in the reminders list rather than Google Tasks, so "Open
        reminders" leads to it. A Google task does not. (Linux has no reminders app of its own: the
        shell opens its own list.)"""
        return DayReminderCancel.store(reason, backend) == DayReminderCancel.REMINDERS

    @staticmethod
    def no_reply(transport: Optional[int], store: str) -> NoReply:
        """Pure: what no reply means, and whether the delete may have gone through. Only a request that
        never left deleted nothing for sure; a timeout or a dropped connection may have come after the
        service deleted it (its wait for the app is longer than this request's). `transport` is the
        app's URL error number, None when unknown."""
        if transport is not None and transport in _NOT_SENT:
            return NoReply("Harbor couldn't reach its service. Nothing was deleted.", False)
        return NoReply("Harbor didn't hear back, so it may or may not be deleted. Check "
                       + DayReminderCancel.label(store) + ".", True)

    @staticmethod
    def path(id: str) -> str:
        return "/assistant/needs_you/" + quote(id, safe=":@!$&'()*+,;=-._~") + "/cancel"

    @staticmethod
    def send(api: ServiceApi, id: str, title: str, due: float, store: str,
             done: Callable[[Optional[NoReply]], None]) -> None:
        """Asks the service to delete the reminder, then calls `done(None)` once the delete was
        confirmed, else `done(NoReply(message, uncertain))`. With no reply (status 0) the delete may
        still have gone through, so it is uncertain."""
        def reply(status: int, body: Any) -> None:
            if status == 0:
                done(DayReminderCancel.no_reply(None, store))
                return
            message = DayReminderCancel.failure_of(status, body)
            done(None if message is None else NoReply(message, False))
        api.post(DayReminderCancel.path(id), {"title": title, "due_ts": due}, reply)


class ReminderCancelFlow:
    """The Day's reminder Cancel as the row lives it: one question open at a time, one delete running at
    a time, and the last failure kept per reminder (shown as the Cancel button's tip until the person
    asks again). A confirmed delete refreshes the day, and so does an uncertain one, since the reminder
    may be gone."""

    def __init__(self) -> None:
        self.busy: Optional[str] = None
        self.asking: Optional[str] = None
        self.failed: Dict[str, str] = {}

    def can_start(self, plan_busy: bool) -> bool:
        """Whether the row's Cancel button is enabled."""
        return not plan_busy and self.busy is None

    def ask(self, id: str) -> None:
        self.failed.pop(id, None)
        self.asking = id

    def keep(self) -> None:
        self.asking = None

    def confirm(self, api: ServiceApi, id: str, title: str, due: Optional[float], store: str,
                refresh: Callable[[Callable[[], None]], None], announce: Callable[[str], None],
                done: Callable[[], None]) -> bool:
        """Delete was pressed. False when another delete is running or the reminder has no due time.
        `refresh(done)` reads the day again; `announce(text)` speaks a failure; `done()` ends it."""
        if self.busy is not None or due is None:
            return False
        self.busy = id

        def finished(result: Optional[NoReply]) -> None:
            self.busy = None
            self.asking = None
            if result is None:
                refresh(done)
                return
            self.failed[id] = result.message
            announce(f"Delete of {title} unconfirmed. {result.message}" if result.uncertain
                     else f"Not cancelled: {result.message}")
            if result.uncertain:
                refresh(done)
            else:
                done()

        DayReminderCancel.send(api, id, title, due, store, finished)
        return True


def _finite(x: float) -> bool:
    return x == x and x not in (float("inf"), float("-inf"))


class DayPlanHold:
    """While a newly picked day loads, what the Day keeps on screen: that day's plan from earlier in
    this visit, else the day shown before, faded."""

    # The held plan's opacity: present enough to keep the shape, plainly not live.
    fade: ClassVar[float] = 0.4
    # Days kept for an instant return; a week plus one.
    keep: ClassVar[int] = 8

    @staticmethod
    def key(day: str, zone: str) -> str:
        return day + "|" + zone

    @staticmethod
    def pick(cached: Optional[Plan], previous: Optional[Plan]) -> Optional[Plan]:
        return cached if cached is not None else previous

    @staticmethod
    def store(plan: Plan, key: str, cache: Dict[str, Plan], order: List[str]) -> Dict[str, Plan]:
        """Adds or replaces one day; past `keep`, the oldest entries go. `order` is updated in place."""
        cache = dict(cache)
        cache[key] = plan
        order[:] = [k for k in order if k != key]
        order.append(key)
        while len(order) > DayPlanHold.keep:
            cache.pop(order.pop(0), None)
        return cache


# ---- the Day tab's card sources and stores ----

class DayCards:
    """The Day tab's card sources: plans caught in texts and the stale-reminder questions, refreshed
    with the plan. One instance for the whole app, so switching tabs keeps what was loaded instead of
    starting empty and refetching. `sources` are the sources' own refresh calls, each `fn(done)`, run
    one after another."""

    def __init__(self, sources: Sequence[Callable[[Callable[[], None]], None]]) -> None:
        self.sources = list(sources)
        self._refreshed_at: Optional[float] = None
        # Whether a read is in flight (every caller meanwhile waits on it), and whether a forced one
        # asked after it began (one more read then follows, not one each).
        self._running = False
        self._again_after = False
        self._waiting: List[Callable[[], None]] = []

    def refresh(self, force: bool = False, now: Optional[float] = None,
                done: Optional[Callable[[], None]] = None) -> None:
        """At most once a minute unless forced: the loop ticks every 30 s, and a tab switch restarts
        it. Calls while a read is in flight join it: a burst of "changed" notices is one read and one
        more, never one each. The read clears `_running` itself, right after its last `_again_after`
        check, so a forced call can never join a read that has already decided to stop (it starts a
        fresh one instead). `done()` follows once the read it joined or started has finished."""
        import time
        now = time.time() if now is None else now
        if self._running:
            if force:
                self._again_after = True
            if done is not None:
                self._waiting.append(done)
            return
        if not force and self._refreshed_at is not None and now - self._refreshed_at < 60:
            if done is not None:
                done()
            return
        self._refreshed_at = now
        self._running = True
        if done is not None:
            self._waiting.append(done)
        self._pass()

    def _pass(self) -> None:
        self._again_after = False
        self._step(0)

    def _step(self, index: int) -> None:
        if index < len(self.sources):
            self.sources[index](lambda: self._step(index + 1))
            return
        if self._again_after:
            self._pass()
            return
        self._running = False
        waiting, self._waiting = self._waiting, []
        for done in waiting:
            done()


class IgnoredCaught:
    """Plans caught in texts that the person chose to ignore here. Kept on this computer only, oldest
    first, and only the newest 200. With a `path` the list is saved there as JSON; without one it lives
    in memory."""

    key: ClassVar[str] = "HarborIgnoredCaughtPlans"
    limit: ClassVar[int] = 200

    def __init__(self, path: Optional[Path] = None, keep: Optional[Callable[[], bool]] = None) -> None:
        """While `keep()` is anything but True, an error included, the list changes in memory only. A file
        needs a `keep`; one in memory only needs none."""
        if path is not None and keep is None:
            raise TypeError("IgnoredCaught: a file needs keep")
        self.path, self._keep = (Path(path) if path is not None else None), keep
        self._ids: List[str] = []
        if self.path is not None:
            self._ids = self._read()

    def _read(self) -> List[str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))  # type: ignore[union-attr]
        except (OSError, ValueError):
            return []
        return [i for i in data if isinstance(i, str)] if isinstance(data, list) else []

    def load(self) -> "set[str]":
        return set(self._ids)

    def add(self, id: str) -> None:
        ids = [i for i in self._ids if i != id]
        ids.append(id)
        self._ids = ids[-IgnoredCaught.limit:]
        if self.path is not None and self._keep is not None and _may_write(self._keep):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self._ids), encoding="utf-8")
            os.replace(tmp, self.path)


@dataclass(frozen=True)
class StudySlideRef:
    """One slide Study is asked about (the app's StudySlideRef)."""
    source_id: str
    page: int


class SchoolActions:
    """What a Brief study card or a Day "Review (15 min)" does: switch to Study, then open the quiz
    Study made or make flash cards from the slides. Display only: nothing here reaches a prompt, a log
    or a notification. `model` has a settable `tab`; `study` is the Study model (open, refresh, make,
    make_from_pages and its state)."""

    @staticmethod
    def refs(pages: List[SchoolPage]) -> List[StudySlideRef]:
        return [StudySlideRef(source_id=p.source_id, page=p.page) for p in pages[:SchoolSlidesText.page_cap]]

    @staticmethod
    def run(action: Any, model: Any, study: Any) -> None:
        if isinstance(action, StudyBriefCardOpen):
            model.tab = "study"
            study.open(action.material_id)
        elif isinstance(action, StudyBriefCardReview):
            SchoolActions.review(action.pages, action.title, model, study)

    @staticmethod
    def make_guide(assignment_id: str, model: Any, study: Any) -> None:
        """The Brief's "Make a guide": switches to Study and starts Study's own path for that
        assignment, as its Guide button does (the key card opens instead when the key isn't ready).
        Without the assignment in Study's list, Study just opens. `study.refresh(done)` calls `done()`
        once it has loaded."""
        model.tab = "study"

        def proceed() -> None:
            state = study.state
            if state is None:
                return
            assignment = next((a for a in state.assignments if a.id == assignment_id), None)
            if assignment is None:
                return
            if not state.connector.ready:
                study.showing_connector = True
                return
            study.make("guide", course=state.course(assignment.course_id), assignment=assignment, topic=None)

        if study.state is None:
            study.refresh(proceed)
        else:
            proceed()

    @staticmethod
    def review(pages: List[SchoolPage], title: str, model: Any, study: Any) -> None:
        chosen = SchoolActions.refs(pages)
        if not chosen:
            return
        model.tab = "study"
        study.make_from_pages("flashcards", pages=chosen, count=StudyBriefCard.review_count, title=title)


class StudyBlockAdds:
    """Where each study block's "Add to calendar" stands, for the whole session, so a tab switch never
    loses an add in flight or a missing route. `observers` are told after every change."""

    _shared: ClassVar[Optional["StudyBlockAdds"]] = None

    def __init__(self) -> None:
        self.ledger = StudyBlockLedger()
        self.observers: List[Callable[[StudyBlockLedger], None]] = []

    @classmethod
    def shared(cls) -> "StudyBlockAdds":
        if cls._shared is None:
            cls._shared = cls()
        return cls._shared

    def update(self, change: Callable[[StudyBlockLedger], Any]) -> Any:
        """Applies `change` to the ledger, then tells the observers."""
        result = change(self.ledger)
        for observer in list(self.observers):
            observer(self.ledger)
        return result

def _may_write(keep: Callable[[], bool]) -> bool:
    """Whether `keep()` allows a write. Anything but True, or an error, means no: after a reset that
    can't be told apart, nothing is written (fail closed)."""
    try:
        return keep() is True
    except Exception:  # noqa: BLE001 - an answer that can't be read is "don't write"
        return False
