"""The daily plan email: its saved settings, the example the person reviews, turning it on and pausing it.

Ported from `DailyEmailModel` in DailyWorkspaceView.swift. The service composes and sends; this only asks.
Nothing here turns the email on without the one-time token of an example the person has just been shown, and
on Linux that example must also name the account the email goes out from.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

PATH = "/assistant/today/workspace/email"
UNREADABLE = "Harbor couldn't read the daily email's settings."
NO_ACCOUNT = "Harbor can't say which account would send this, so it can't be turned on yet."
# Why the last check didn't send, for the states the person can act on or would wonder about.
HEALTH = {
    "waiting_for_sources": "Waiting until your calendar and reminders have been read.",
    "waiting_for_self_identity": "Waiting to confirm your own email address.",
    "waiting_for_harbor_app": "Waiting for Harbor to open.",
    "blocked_by_policy": "Harbor's access setting doesn't allow this email.",
    "connected_accounts_changed_review_settings": "Your connected accounts changed. Review an example and turn it on again.",
    "day_plan_scope_changed_review_settings": "What the email contains changed. Review an example and turn it on again.",
    "sending_account_missing_review_settings":
        "No account is set to send it. Pause it, review an example, and turn it on again.",
    "invalid_plan": "Today's plan couldn't be made into an email.",
    "temporarily_unavailable": "The last check didn't finish. Harbor tries again by itself.",
}
RESULTS = {"submitted": "sent", "not_attempted": "not sent", "unknown": "not confirmed", "missed": "skipped",
           "submitting": "being sent"}


def _text(o: dict, key: str) -> str:
    value = o.get(key)
    return value if isinstance(value, str) else ""


def _whole(o: dict, key: str) -> int:
    value = o.get(key)
    return value if type(value) is int else 0


@dataclass(frozen=True)
class EmailStatus:
    enabled: bool
    revision: int
    recipient: str
    timezone: str
    minute: int
    account: str
    addresses: tuple[str, ...]
    ready: bool
    consent_current: bool
    allowed: bool
    last: tuple[str, str, str] | None      # day, status, detail
    health: str

    @classmethod
    def parse(cls, o: Any) -> EmailStatus | None:
        settings = o.get("settings") if isinstance(o, dict) else None
        if not isinstance(settings, dict):
            return None
        last, health = o.get("last_result"), o.get("health")
        addresses = o.get("own_addresses")
        return cls(settings.get("enabled") is True, _whole(settings, "revision"), _text(settings, "recipient"),
                   _text(settings, "timezone"), _whole(settings, "minute"), _text(settings, "account"),
                   tuple(a for a in addresses if isinstance(a, str)) if isinstance(addresses, list) else (),
                   o.get("identity_ready") is True, o.get("consent_current") is True,
                   o.get("delivery_allowed") is not False,
                   (_text(last, "day"), _text(last, "status"), _text(last, "detail")) if isinstance(last, dict) else None,
                   _text(health, "state") if isinstance(health, dict) else "")


@dataclass(frozen=True)
class EmailExample:
    token: str
    subject: str
    body: str
    explanation: str
    account: str

    @classmethod
    def parse(cls, o: Any) -> EmailExample | None:
        if not isinstance(o, dict) or not _text(o, "token") or not _text(o, "body"):
            return None
        return cls(_text(o, "token"), _text(o, "subject"), _text(o, "body"), _text(o, "explanation"), _text(o, "account"))


class DailyEmail:
    def __init__(self, today: Any, changed: Callable[[], Any]):
        self.today, self.changed = today, changed
        self.status: EmailStatus | None = None
        self.example: EmailExample | None = None
        self.error = ""
        self.busy = False
        self.recipient, self.timezone, self.minute = "", "", 8 * 60

    def _ask(self, path: str, method: str, body: dict[str, Any] | None, then: Callable[[Any, Any], None]) -> None:
        self.busy = True

        def answered(reply: Any) -> None:
            self.busy = False
            then(*reply)
            self.changed()
        self.today.request(PATH + path, method, body).then(answered)
        self.changed()

    def load(self, failed: str = "") -> None:
        """Reads the saved settings. `failed` is why the change just before this didn't go through."""
        if self.busy:
            return

        def answered(failure: Any, data: Any) -> None:
            status = EmailStatus.parse(data) if failure is None else None
            if status is None:
                self.status, self.example = None, None
                self.error = failed or (failure.message if failure is not None else UNREADABLE)
                return
            if self.status is None:
                saved = status.revision > 0
                self.timezone = status.timezone if saved else self.today.timezone
                self.minute = status.minute if saved else self.minute
            self.status, self.error = status, failed
            if self.recipient not in status.addresses:
                self.recipient = status.recipient if status.recipient in status.addresses else next(
                    iter(status.addresses), "")
                self.example = None
        self._ask("", "GET", None, answered)

    def choose(self, **changes: Any) -> None:
        """Another address, time or time zone: the example on screen is no longer the one to turn on."""
        if self.busy:
            return
        for name, value in changes.items():
            setattr(self, name, value)
        self.example = None
        self.changed()

    @property
    def can_review(self) -> bool:
        return not self.busy and self.status is not None and self.status.ready and bool(self.recipient)

    def review(self) -> None:
        if not self.can_review:
            return
        self.example = None

        def answered(failure: Any, data: Any) -> None:
            self.example = EmailExample.parse(data) if failure is None else None
            self.error = failure.message if failure is not None else "" if self.example else UNREADABLE
        self._ask("/preview", "POST", {"recipient": self.recipient, "timezone": self.timezone, "minute": self.minute,
                                       "day": self.today.day}, answered)

    @property
    def can_turn_on(self) -> bool:
        return not self.busy and self.example is not None and bool(self.example.account) \
            and self.status is not None and self.status.allowed

    def turn_on(self) -> None:
        if self.can_turn_on:
            self._change("/enable", {"token": self.example.token, "confirmed": True})

    def pause(self) -> None:
        if not self.busy and self.status is not None and self.status.enabled:
            self._change("/pause", {"revision": self.status.revision})

    def _change(self, path: str, body: dict[str, Any]) -> None:
        def answered(failure: Any, _data: Any) -> None:
            # A refused example can't be used again, and a lost answer may have gone through: read it again.
            self.example = None
            self.load(failure.message if failure is not None else "")
        self._ask(path, "POST", body, answered)
