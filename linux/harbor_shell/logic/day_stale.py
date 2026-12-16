"""Day's two small questions: an old reminder to keep or delete, and an event outside working hours.

Port of StaleReminders.swift, and of HoursMoveOffer (UserHours.swift) and HoursOfferModel
(UserHoursView.swift). Delete runs only from the person's click on that reminder's Delete. Taking a move
offer only writes a request into Ask, whose own confirmation decides.

The models are driven by callbacks and have no threads. `api` takes (path, body, done) and calls
done(status, json) once, with status 0 for no reply.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable


def _ignore() -> None:
    pass


def _integer(value: Any) -> int | None:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return int(value)
    return None


def send_once(api: Any, later: Callable[[float, Callable[[], None]], Any], method: str, path: str, body: Any,
              wait: float, reply: Callable[[int, Any], None]) -> None:
    """One request whose answer is used once: the service's, or no reply after `wait` seconds."""
    state: dict[str, Any] = {"over": False, "timer": None}

    def settle(status: int, payload: Any) -> None:
        if state["over"]:
            return
        state["over"] = True
        if state["timer"] is not None:
            state["timer"].cancel()
        reply(status, payload)

    state["timer"] = later(wait, lambda: settle(0, None))
    getattr(api, method)(path, body, settle)


# ---- Old reminders -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class StaleReminderAsk:
    """One "keep or delete this old reminder?" question (GET /assistant/stale_reminders). The service asks
    about a reminder once, about a week after it was added or was due."""
    source_id: str
    title: str
    # The list it is in, when known.
    context: str = ""
    # Days since it was added (an undated reminder), or days overdue.
    age_days: int | None = None
    overdue: bool = False
    # The date its title names, when that has passed: "10/30".
    passed_date: str | None = None

    @property
    def detail(self) -> str:
        """"Added 9 days ago · Groceries", "8 days overdue · Groceries", or "10/30 has passed · School"."""
        if self.passed_date is not None:
            age = f"{self.passed_date} has passed"
        elif self.age_days is not None:
            days = f"{self.age_days} day{'' if self.age_days == 1 else 's'}"
            age = f"{days} overdue" if self.overdue else f"Added {days} ago"
        else:
            age = "Overdue" if self.overdue else "No date"
        return f"{age} · {self.context}" if self.context else age

    @staticmethod
    def parse(obj: Any) -> list[StaleReminderAsk] | None:
        """The questions in a reply, or None when the reply isn't one."""
        rows = obj.get("asks") if isinstance(obj, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            return None
        asks = []
        for row in rows:
            source_id, title, actions = row.get("source_id"), row.get("title"), row.get("actions")
            if not isinstance(source_id, str) or not source_id or not isinstance(title, str) or not title:
                continue
            if isinstance(actions, list) and all(isinstance(a, str) for a in actions) \
                    and not {"keep", "delete"} <= set(actions):
                continue
            context, passed = row.get("context"), row.get("passed_date")
            asks.append(StaleReminderAsk(source_id, title, context if isinstance(context, str) else "",
                                         _integer(row.get("age_days")), row.get("reason") == "overdue",
                                         passed if isinstance(passed, str) and passed else None))
        return asks

    @staticmethod
    def failure(status: int, detail: str | None, deleting: bool) -> str:
        """What a failed Keep or Delete says. The service's own words win for the answers its API defines
        (404, 409, 502). Anything else on a Delete is unknown (a 500 can follow a delete that happened), so
        it never reads as "nothing was changed"."""
        unknown = "Harbor couldn't confirm whether it was deleted. Check your reminders before trying again."
        if detail and status in (404, 409, 502):
            return detail
        if status == 404:
            return "That reminder is no longer in the list."
        if status == 409:
            return unknown if deleting else "That reminder can't be answered right now."
        if status == 502:
            return "The reminder wasn't deleted."
        return unknown if deleting else "Couldn't keep it. Try again."


class StaleRemindersModel:
    EXPLANATION = ("Harbor leaves reminders over a week old, or for a date that has passed, out of your day "
                   "unless you keep them.")
    PATH = "/assistant/stale_reminders"

    def __init__(self, api: Any, later: Callable[[float, Callable[[], None]], Any],
                 changed: Callable[[], None] = _ignore) -> None:
        self._api, self._later, self._changed = api, later, changed
        self.asks: list[StaleReminderAsk] = []
        # The reminder whose Keep or Delete is waiting for the service.
        self.answering: str | None = None
        # A failed answer's message, by reminder.
        self.failures: dict[str, str] = {}
        # Reminders whose Delete failed or ended unknown: no second Delete from here.
        self.delete_blocked: set[str] = set()

    def refresh(self, done: Callable[[], None] = _ignore) -> None:
        """A failed read keeps what was shown."""
        def reply(status: int, body: Any) -> None:
            asks = StaleReminderAsk.parse(body) if status == 200 else None
            if asks is not None:
                self.asks = asks
                listed = {a.source_id for a in asks}
                self.failures = {k: v for k, v in self.failures.items() if k in listed}
                self._changed()
            done()

        send_once(self._api, self._later, "get", self.PATH, None, 15, reply)

    def keep(self, ask: StaleReminderAsk, done: Callable[[], None] = _ignore) -> None:
        self._answer(ask, "keep", done)

    def keep_all(self, done: Callable[[], None] = _ignore) -> None:
        """Keeps every reminder asked about, one at a time; stops at the first failure, which stays on its
        row."""
        if self.answering is not None:
            done()
            return
        waiting = list(self.asks)

        def step(previous: StaleReminderAsk | None = None) -> None:
            if not waiting or (previous is not None and previous.source_id in self.failures):
                done()
                return
            ask = waiting.pop(0)
            self._answer(ask, "keep", lambda: step(ask))

        step()

    def delete(self, ask: StaleReminderAsk, done: Callable[[], None] = _ignore) -> None:
        if ask.source_id in self.delete_blocked:
            done()
            return
        self._answer(ask, "delete", done)

    def _answer(self, ask: StaleReminderAsk, action: str, done: Callable[[], None]) -> None:
        if self.answering is not None:
            done()
            return
        key, deleting = ask.source_id, action == "delete"
        self.answering = key
        self.failures.pop(key, None)
        self._changed()

        def finish() -> None:
            self.answering = None
            self._changed()
            done()

        def reply(status: int, body: Any) -> None:
            if status == 200:
                self.asks = [a for a in self.asks if a.source_id != key]
                self.refresh(finish)
                return
            if status == 0:
                # No reply: a delete may or may not have happened.
                self.failures[key] = (
                    "Harbor didn't hear back, so it may or may not be deleted. Check your reminders before "
                    "trying again." if deleting else "Couldn't reach Harbor. Try again.")
            else:
                detail = body.get("detail") if isinstance(body, dict) else None
                self.failures[key] = StaleReminderAsk.failure(status, detail if isinstance(detail, str) else None,
                                                              deleting)
            if deleting:
                self.delete_blocked.add(key)
            if status == 404:
                self.refresh(finish)
            else:
                finish()

        send_once(self._api, self._later, "post", f"{self.PATH}/{action}", {"source_id": key},
                  30 if deleting else 15, reply)


# ---- An event outside working hours ----------------------------------------------------------------------

@dataclass(frozen=True)
class HoursMoveOffer:
    """An event before or after the person's working day, with a free time inside it."""
    id: str
    title: str
    source_id: str
    when_ts: float
    duration_minutes: int
    # True when the event is before the working day, False when after it.
    is_before: bool
    slot_start_ts: float
    slot_label: str

    @staticmethod
    def from_json(row: Any) -> HoursMoveOffer | None:
        """Parsed strictly, because a click acts on it."""
        if not isinstance(row, dict) or not isinstance(row.get("slot"), dict):
            return None
        slot = row["slot"]
        texts = [row.get("id"), row.get("title"), row.get("source_id"), slot.get("label")]
        minutes = _integer(row.get("duration_minutes"))
        times = [row.get("when_ts"), slot.get("start_ts")]
        if not all(isinstance(t, str) and t for t in texts) or minutes is None or minutes <= 0 \
                or any(_integer(t) is None for t in times):
            return None
        return HoursMoveOffer(texts[0], texts[1], texts[2], float(times[0]), minutes, row.get("side") == "before",
                              float(times[1]), texts[3])

    @property
    def plain_title(self) -> str:
        """The title came from a calendar, so it is flattened and can't reshape the text around it."""
        flat = " ".join(self.title.split()).replace("“", "'").replace("”", "'").replace('"', "'")
        return flat[:79] + "…" if len(flat) > 80 else flat

    def line(self, event_time: str) -> str:
        side = "before" if self.is_before else "after"
        return f"“{self.plain_title}” is at {event_time}, {side} your working hours. {self.slot_label} is free."

    def move_request(self, day_label: Callable[[float], str], clock: Callable[[float], str]) -> str:
        """What Ask receives, naming the event exactly. Sending this changes nothing by itself."""
        return (f"Move this calendar event to {day_label(self.slot_start_ts)} at {clock(self.slot_start_ts)}, "
                f"keeping it {self.duration_minutes} minutes: “{self.plain_title}” on {day_label(self.when_ts)} "
                f"at {clock(self.when_ts)} [calendar event {self.source_id}]")


class HoursOfferModel:
    """Day's one offer. The service decides when, at most one a day; a look every quarter hour is plenty."""
    CHECK_EVERY = 15 * 60

    def __init__(self, api: Any, now: Callable[[], float], later: Callable[[float, Callable[[], None]], Any],
                 timezone: Callable[[], str], changed: Callable[[], None] = _ignore) -> None:
        self._api, self._now, self._later, self._zone, self._changed = api, now, later, timezone, changed
        self.offer: HoursMoveOffer | None = None
        self._checked_at: float | None = None
        self._checking = False
        # Offers already taken or kept: a read in flight when the person clicked can't bring one back.
        self._answered: set[str] = set()

    def refresh(self) -> None:
        now = self._now()
        if self._checking or (self._checked_at is not None and now - self._checked_at < self.CHECK_EVERY):
            return
        self._checking = True

        def reply(status: int, body: Any) -> None:
            self._checking = False
            # A service still starting says nothing about the offer: ask again next refresh.
            if not 200 <= status < 300 or not isinstance(body, dict):
                return
            self._checked_at = now
            offer = HoursMoveOffer.from_json(body.get("offer"))
            self.offer = None if offer is None or offer.id in self._answered else offer
            self._changed()

        send_once(self._api, self._later, "post", "/assistant/hours/offer", {"timezone": self._zone()}, 20, reply)

    def keep(self) -> None:
        """Leave it where it is: the service won't ask about this event again."""
        self._finish("dismiss")

    def taken(self) -> None:
        """Taken to Ask, whose confirmation decides. Nothing has moved yet."""
        self._finish("accept")

    def _finish(self, answer: str) -> None:
        offer = self.offer
        if offer is None:
            return
        self.offer = None
        self._answered.add(offer.id)
        self._changed()
        self._api.post(f"/assistant/hours/offer/{offer.id}/{answer}", {}, lambda _status, _body: None)
