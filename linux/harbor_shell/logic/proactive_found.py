"""Found in your mail: deadlines Harbor spotted in an email, each offered as "Add?" or a dismissal.

Port of MailSuggestion and MailMemoryModel (MailMemory.swift) and the MailMemoryText words
(MailMemoryView.swift), for the Brief's READY FOR YOU rows. The words say "your reminders" and "your mail"
where the Mac app names its own apps, and leave out the Mac's Open in Mail: opening an email is only offered
when `mail_link` gives a link for it (there is none by default).

The model is driven by callbacks and has no threads. `api` takes (path, body, done) and calls done(status,
json) once, with status 0 for no reply. The service is the one in service/mail_memory/api.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable

from .day_stale import send_once
from .day_types import DayCalendar

LIST_PATH = "/assistant/mail_memory"
HELD_PATH = "/assistant/mail_memory/held"
# How long Add waits for the service, and how long a read does.
ACCEPT_WAIT = 30.0
READ_WAIT = 15.0
# How long "Added ..." stays under the rows.
CONFIRMATION_LIFETIME = 8.0

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
RETRY = "Harbor tries again in 15 minutes."


def _ignore() -> None:
    pass


def _whole(value: Any) -> int | None:
    """An integer from JSON; a boolean is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


class FoundText:
    """The words on the rows and the notes under them."""
    OVERDUE = "Overdue"
    CHECK_FAILED = "Couldn't check your mail for deadlines"
    TRY_AGAIN = "Try again"
    SHOW = "Show"
    HIDE = "Hide"
    HELD_LOADING = "Loading…"
    HELD_FAILED = "Couldn't load them."
    HELD_NONE_SOON = "None of them are due soon."
    NO_REPLY_ADD = "Harbor didn't hear back. Check your reminders before adding it again."
    NO_REPLY_DISMISS = "Couldn't reach Harbor. Try again."
    NO_LONGER_OPEN = "That suggestion is no longer open."
    ADD_FAILED = "Couldn't add it. Try again."
    SERVICE_SILENT = "Harbor's service didn't answer."

    @staticmethod
    def held(count: int) -> str:
        return f"{count} possible deadline{'' if count == 1 else 's'} not shown"

    @staticmethod
    def unchecked(count: int) -> str:
        return f"{count} email{'' if count == 1 else 's'} could not be checked for deadlines"

    @staticmethod
    def due_line(item: FoundSuggestion, now: float, zone: str) -> str:
        label = item.due_label(now, zone)
        return f"{FoundText.OVERDUE} · {label}" if item.overdue else label


@dataclass(frozen=True)
class FoundSuggestion:
    """One deadline the service found: what, when, and whose email it came from."""
    id: int
    what: str
    # YYYY-MM-DD.
    due: str
    # "day", "week" or "month".
    precision: str = "day"
    quote: str = ""
    # "you" for the person's own sent mail.
    sender: str = ""
    subject: str = ""
    message_id: str = ""
    overdue: bool = False
    held: bool = False

    @staticmethod
    def day(iso: str) -> date | None:
        parts = iso.split("-")
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            return None
        year, month, day = (int(p) for p in parts)
        try:
            return date(year, month, day)
        except ValueError:
            return None

    @staticmethod
    def parse(reply: Any) -> tuple[str, list[FoundSuggestion]] | None:
        """The mode and the suggestions in a reply; None when it isn't one."""
        if not isinstance(reply, dict):
            return None
        mode, rows = reply.get("mode"), reply.get("suggestions")
        if not isinstance(mode, str) or not isinstance(rows, list):
            return None
        return mode, FoundSuggestion.items([r for r in rows if isinstance(r, dict)])

    @staticmethod
    def items(rows: list[dict[str, Any]]) -> list[FoundSuggestion]:
        """The rows that can be answered: an id, words, a real date, and both Add and Dismiss on offer."""
        out = []
        for r in rows:
            id_, what, due, actions = _whole(r.get("id")), r.get("what"), r.get("due"), r.get("actions")
            if (id_ is None or not isinstance(what, str) or not what.strip() or not isinstance(due, str)
                    or FoundSuggestion.day(due) is None or not isinstance(actions, list)
                    or "accept" not in actions or "dismiss" not in actions):
                continue

            def text(key: str, default: str = "") -> str:
                value = r.get(key)
                return value if isinstance(value, str) else default

            out.append(FoundSuggestion(
                id=id_, what=what, due=due, precision=text("precision", "day"), quote=text("quote"),
                sender=text("from"), subject=text("subject"), message_id=text("message_id"),
                overdue=r.get("overdue") is True, held=r.get("held") is True))
        return out

    def due_label(self, now: float, zone: str) -> str:
        """"Fri, Jul 2" (with the year when it isn't this one), "week of Jun 15", or "in October"."""
        when = FoundSuggestion.day(self.due)
        if when is None:
            return self.due
        if self.precision == "month":
            return "in " + MONTHS[when.month - 1]
        if self.precision == "week":
            monday = when - timedelta(days=6)
            return f"week of {MONTHS[monday.month - 1][:3]} {monday.day}"
        label = f"{WEEKDAYS[when.weekday()]}, {MONTHS[when.month - 1][:3]} {when.day}"
        return label if when.year == DayCalendar(zone).components(now).year else f"{label}, {when.year}"

    @property
    def detail(self) -> str:
        """"From your email · “Subject”"."""
        source = ("From your email" if self.sender == "you"
                  else "From an email" if not self.sender else f"From {self.sender}")
        return f"{source} · “{self.subject}”" if self.subject else source

    @staticmethod
    def failure(status: int, detail: Any) -> str:
        """What a row says when the service refused: its own sentence for the reasons it explains."""
        if isinstance(detail, str) and detail and status in (403, 409, 502, 503):
            return detail
        return FoundText.NO_LONGER_OPEN if status == 404 else FoundText.ADD_FAILED

    @staticmethod
    def confirmation(body: Any, what: str) -> str:
        body = body if isinstance(body, dict) else {}
        if body.get("decision") == "already_on_file":
            return f"“{what}” is already in your reminders or calendar."
        if body.get("where") == "harbor_only":
            return f"Saved “{what}” in Harbor; your reminders app didn't take it."
        return f"Added “{what}” to your reminders."


def count(reply: Any, key: str) -> int:
    """A number out of the reply's stats; 0 when it is missing or not one."""
    stats = reply.get("stats") if isinstance(reply, dict) else None
    n = _whole(stats.get(key)) if isinstance(stats, dict) else None
    return max(0, n) if n is not None else 0


def _health_code(reply: Any) -> str:
    health = reply.get("health") if isinstance(reply, dict) else None
    code = health.get("last_error") if isinstance(health, dict) else None
    return code if isinstance(code, str) else ""


def read_failed(reply: Any) -> bool:
    """Whether the last read of the mail failed, other than one slow email."""
    code = _health_code(reply)
    return code != "" and code != "body_timeout"


def read_error(reply: Any) -> str | None:
    """Why the mail couldn't be read, in a sentence; None when it could."""
    code = _health_code(reply)
    if not code:
        return None
    known = {
        "no_mail_index": f"Couldn't read your mail: Harbor can't see where it is kept. {RETRY}",
        "unreadable": f"Couldn't read your mail: its index wouldn't open. {RETRY}",
        "index_unreadable": f"Couldn't read your mail: its index wouldn't open. {RETRY}",
        "unsupported_schema": "Couldn't read your mail: it is stored in a way Harbor can't read yet.",
        "app_not_connected": f"Couldn't read your mail: Harbor's app wasn't connected to its service. {RETRY}",
        "index_timeout": f"Couldn't read your mail: it took too long to answer. {RETRY}",
        "body_timeout": "Couldn't read one email in time; Harbor moves on and tries it again later.",
        "other": f"Couldn't read your mail. {RETRY}",
    }
    if code in known:
        return known[code]
    if code.startswith("unexpected:"):
        return f"Couldn't read your mail: something went wrong ({code[len('unexpected:'):]}). {RETRY}"
    return f"Couldn't read your mail ({code}). {RETRY}"


class FoundModel:
    """The deadlines found in mail, and what the person did to them. One answer is out at a time; an Add that
    got no reply says so and is never repeated on its own."""

    def __init__(self, api: Any, now: Callable[[], float], later: Callable[[float, Callable[[], None]], Any],
                 changed: Callable[[], None] = _ignore, zone: Callable[[], str] = lambda: "UTC",
                 mail_link: Callable[[FoundSuggestion], str | None] | None = None,
                 open_url: Callable[[str], None] | None = None, *, over: Callable[[], bool]) -> None:
        """`over()` True: Harbor was reset and this page's context is ended (the page passes ctx.api.over).
        From then on nothing here asks the service, runs a timer's work or changes. No default: every caller
        says, and an `over` that raises counts as over.

        Once over, a `done` given to refresh, load_held, accept or dismiss is not called either: it belongs
        to the page that was thrown away, so it must only touch that page (resize it, clear its own "trying
        again"), never hold anything else back until it runs."""
        self._over = over
        self._api, self._now, self._zone = api, now, zone
        self._later = lambda seconds, fn: later(seconds, lambda: None if self.over else fn())
        self._changed = lambda: None if self.over else changed()
        self._mail_link, self._open_url = mail_link, open_url
        self.suggestions: list[FoundSuggestion] = []
        self.mode = "shadow"
        self.known = False
        self.read_error: str | None = None
        # The id being added or dismissed.
        self.answering: int | None = None
        self.failures: dict[int, str] = {}
        self.confirmation: str | None = None
        self.held_recent = 0
        self.unchecked = 0
        self.held: list[FoundSuggestion] = []
        # "idle", "loading", "loaded" or "failed".
        self.held_load = "idle"
        self.fetch_failed = False
        self.mail_read_failed = False
        self._confirmed_at: float | None = None
        self._reads = 0

    @property
    def over(self) -> bool:
        """Whether the page this belongs to has ended (a reset). An answer that can't be read counts as ended."""
        try:
            return self._over() is not False
        except Exception:  # noqa: BLE001 - fail closed: nothing more is asked or changed
            return True

    # -- What is shown

    @property
    def live(self) -> bool:
        return self.mode == "live"

    @property
    def rows(self) -> list[FoundSuggestion]:
        """The suggestions to list, only while the person has Found in your mail on."""
        return self.suggestions if self.live else []

    @property
    def check_failed(self) -> bool:
        return self.fetch_failed or self.mail_read_failed

    @property
    def shows_notes(self) -> bool:
        """Whether the notes under the rows have anything to say: a failed check with nothing found, deadlines
        held back, or emails not checked."""
        return self.live and ((self.check_failed and not self.suggestions) or self.held_recent > 0
                              or self.unchecked > 0)

    def due_line(self, item: FoundSuggestion) -> str:
        return FoundText.due_line(item, self._now(), self._zone())

    def due_label(self, item: FoundSuggestion) -> str:
        return item.due_label(self._now(), self._zone())

    def can_open(self, item: FoundSuggestion) -> bool:
        return self._open_url is not None and self._mail_link is not None and self._mail_link(item) is not None

    def open_email(self, item: FoundSuggestion) -> bool:
        """Opens the email where there is a link for it; False when there is none."""
        link = self._mail_link(item) if self._mail_link is not None else None
        if link is None or self._open_url is None:
            return False
        self._open_url(link)
        return True

    # -- Reading

    def refresh(self, done: Callable[[], None] = _ignore) -> None:
        if self.over:
            return
        if self._confirmed_at is not None and self._now() - self._confirmed_at > CONFIRMATION_LIFETIME:
            self._confirm(None)
        self._reads += 1
        mine = self._reads

        def got(status: int, reply: Any) -> None:
            if self.over:
                return
            if mine == self._reads:
                self._apply(status, reply)
                self._changed()
            done()

        send_once(self._api, self._later, "get", LIST_PATH, None, READ_WAIT, got)

    def _apply(self, status: int, reply: Any) -> None:
        parsed = FoundSuggestion.parse(reply) if status == 200 else None
        if parsed is None:
            self.fetch_failed = True
            return
        mode, items = parsed
        self.fetch_failed = False
        self.mode = mode
        self.read_error = read_error(reply)
        self.mail_read_failed = read_failed(reply)
        self.known = True
        live = mode == "live"
        self.suggestions = items if live else []
        self.held_recent = count(reply, "held_recent") if live else 0
        self.unchecked = count(reply, "unchecked") if live else 0
        if not live:
            self.held, self.held_load = [], "idle"
        listed = {s.id for s in self.suggestions} | {s.id for s in self.held}
        self.failures = {i: t for i, t in self.failures.items() if i in listed}

    def load_held(self, done: Callable[[], None] = _ignore) -> None:
        """The possible deadlines held back, for the Show line."""
        if self.over:
            return
        if self.held_load == "loading":
            done()
            return
        self.held_load = "loading"
        self._changed()

        def got(status: int, reply: Any) -> None:
            if self.over:
                return
            rows = reply.get("held") if status == 200 and isinstance(reply, dict) else None
            if isinstance(rows, list):
                self.held, self.held_load = FoundSuggestion.items([r for r in rows if isinstance(r, dict)]), "loaded"
            else:
                self.held_load = "failed"
            self._changed()
            done()

        send_once(self._api, self._later, "get", HELD_PATH, None, READ_WAIT, got)

    # -- Answering

    def accept(self, item: FoundSuggestion, done: Callable[[], None] = _ignore) -> None:
        self._answer(item, "accept", done)

    def dismiss(self, item: FoundSuggestion, done: Callable[[], None] = _ignore) -> None:
        self._answer(item, "dismiss", done)

    def _confirm(self, text: str | None) -> None:
        if self.over:
            return
        self.confirmation = text
        self._confirmed_at = None if text is None else self._now()
        if text is not None:
            def expire() -> None:
                if self.confirmation == text and self._confirmed_at is not None:
                    self._confirm(None)
                    self._changed()

            self._later(CONFIRMATION_LIFETIME + 0.5, expire)

    def _answer(self, item: FoundSuggestion, action: str, done: Callable[[], None]) -> None:
        if self.over:
            return
        if self.answering is not None:
            done()
            return
        self.answering = item.id
        self.failures.pop(item.id, None)
        self._confirm(None)
        self._changed()

        def finish() -> None:
            self.answering = None
            self._changed()
            done()

        def got(status: int, body: Any) -> None:
            if self.over:
                return
            if status == 0:
                # No reply: an Add may or may not have happened, so no second one is invited blindly.
                self.failures[item.id] = (FoundText.NO_REPLY_ADD if action == "accept"
                                          else FoundText.NO_REPLY_DISMISS)
                finish()
            elif status == 200:
                if action == "accept":
                    self._confirm(FoundSuggestion.confirmation(body, item.what))
                self.suggestions = [s for s in self.suggestions if s.id != item.id]
                self.held = [s for s in self.held if s.id != item.id]
                self.refresh(finish)
            else:
                detail = body.get("detail") if isinstance(body, dict) else None
                self.failures[item.id] = FoundSuggestion.failure(status, detail)
                if status == 404:
                    self.refresh(finish)
                else:
                    finish()

        wait = ACCEPT_WAIT if action == "accept" else READ_WAIT
        send_once(self._api, self._later, "post", f"{LIST_PATH}/{action}", {"id": item.id}, wait, got)
