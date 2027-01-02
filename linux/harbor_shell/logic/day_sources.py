"""Whether Harbor could read one of the day's sources, and the clock the Brief and Day format with.

Port of SourceAccess, UncheckedMail and HarborClock (app/Sources/HarborApp/NotchDay.swift). On Linux
there is no system permission to grant: an unread source is fixed by connecting or reconnecting an
account in Harbor's Settings, so the sentences say that where the Mac's say "System Settings".
"""
from __future__ import annotations

import enum
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Dict, List
from zoneinfo import ZoneInfo


@dataclass
class UncheckedMail:
    """Connected Google accounts whose mail Harbor couldn't check, by why.

    "reconnect" only when the person has to act on the sign-in; anything else is a check Harbor hasn't
    finished (a sync restored at launch, or one running late). Either way mail is only partly read,
    never an all-clear."""
    UNLOCK: ClassVar[str] = "Your saved sign-in is locked. Unlock it in Settings, then try again."
    # `List`: the class has a `list` method of its own, which `list[str]` would meet.
    reconnect: List[str] = field(default_factory=list)
    syncing: List[str] = field(default_factory=list)
    # Linux only: accounts whose saved sign-in is locked away, and the service's sentence on what to do.
    locked: Dict[str, str] = field(default_factory=dict, metadata={"vector": False})

    @classmethod
    def from_unread_by(cls, unread_by: list[str], reasons: dict[str, str],
                       locked: dict[str, str] | None = None) -> UncheckedMail:
        shut = {a: (locked or {}).get(a) or cls.UNLOCK for a in unread_by if reasons.get(a) == "locked"}
        return cls(reconnect=[a for a in unread_by if reasons.get(a) == "reconnect"],
                   syncing=[a for a in unread_by if reasons.get(a) != "reconnect" and a not in shut], locked=shut)

    def _unlock(self) -> str:
        return " ".join(dict.fromkeys(self.locked.values()))

    @property
    def is_empty(self) -> bool:
        return not self.reconnect and not self.syncing and not self.locked

    @property
    def headline(self) -> str:
        """The row's short line."""
        if self.locked:
            return "Couldn't check " + self.list([*self.reconnect, *self.locked])
        if not self.reconnect:
            return f"Harbor hasn't finished checking {self.list(self.syncing)} yet"
        return "Couldn't check " + self.list(self.reconnect)

    @property
    def detail(self) -> str:
        """The sentence under it."""
        if self.locked:
            others = UncheckedMail(self.reconnect, self.syncing)
            return self._unlock() + ("" if others.is_empty else " " + (others.detail if self.reconnect else others.sentence))
        if not self.reconnect:
            return "Harbor will show that mail once it has checked."
        fix = f"Reconnect {'it' if len(self.reconnect) == 1 else 'them'} in Harbor's Settings > Accounts so Harbor can read that mail."
        return fix if not self.syncing else fix + f" Harbor hasn't finished checking {self.list(self.syncing)} yet."

    @property
    def sentence(self) -> str:
        """The top line's words for it."""
        parts: list[str] = []
        if self.locked:
            parts.append(f"Harbor couldn't check {self.list(list(self.locked))}. {self._unlock()}")
        if self.reconnect:
            parts.append(f"Harbor couldn't check {self.list(self.reconnect)}. Reconnect in Settings.")
        if self.syncing:
            parts.append(f"Harbor hasn't finished checking {self.list(self.syncing)} yet.")
        return " ".join(parts)

    @staticmethod
    def list(accounts: list[str]) -> str:
        """"work@gmail.com", "a@x.com and b@y.com", "a, b and c"."""
        if len(accounts) == 0:
            return "an account"
        if len(accounts) == 1:
            return accounts[0]
        if len(accounts) == 2:
            return accounts[0] + " and " + accounts[1]
        return ", ".join(accounts[:-1]) + " and " + accounts[-1]


class SourceState(enum.Enum):
    READY = "ready"
    SYNCING = "syncing"
    UNAVAILABLE = "unavailable"


# Reasons only the Linux service names, for accounts it reads itself: the short line ("" for the usual one)
# and what to do. An account that is only out of reach (OFFLINE) has nothing to press.
_LINUX_FIXES = {
    "calendar_not_connected": ("No calendar connected", "Connect a calendar in Harbor's Settings."),
    "oauth_expired": ("Google sign-in has expired", "Reconnect Google in Harbor's Settings."),
    "calendar_scope_missing": ("", "Reconnect Google in Harbor's Settings and allow it to see your calendar."),
    "caldav_auth_failed": ("", "Connect the calendar account again in Harbor's Settings."),
    "keyring_locked": ("", "Unlock your keyring in Harbor's Settings."),
    "eds_unavailable": ("", "Harbor's Settings show what this computer's calendars need."),
    "notes_folder_not_set": ("No notes folder chosen", "Choose a notes folder in Harbor's Settings."),
    "notes_folder_unreadable": ("", "Check that your notes folder still exists, or choose it again in Harbor's Settings."),
}
LINUX_KINDS = frozenset(_LINUX_FIXES)
OFFLINE = "caldav_unreachable"


@dataclass
class SourceAccess:
    """From the plan's `sources` (calendar, reminders) or the workspace's `source_coverage` (every source)."""
    # "calendar", "reminders", "email", "messages" or "notes".
    source: str
    state: SourceState
    # What the person must fix, when the service knows: "calendar_access", "reminders_access",
    # "full_disk_access", "mail_automation", "mail_not_configured", "no_accounts", "mail_closed", "notes_closed".
    blocked: str | None = None
    # The service's one sentence about it, when it sent one.
    reason: str = ""
    # Connected Google accounts Harbor couldn't check (blocked "google_mail").
    unchecked: UncheckedMail = field(default_factory=UncheckedMail)

    @classmethod
    def make(cls, source: str, ready: bool, state: str | None = None, blocked: str | None = None,
             reason: str | None = None) -> SourceAccess:
        """`ready` is the service's readiness flag; `state` its "syncing" or "unavailable", when it sent
        one. A source that isn't ready and says nothing more is unavailable, so it never reads as an all-clear."""
        if ready:
            st = SourceState.READY
        else:
            st = SourceState.SYNCING if state == "syncing" else SourceState.UNAVAILABLE
        return cls(source=source, state=st,
                   blocked=blocked if blocked else None,
                   reason="" if ready else (reason or "").strip())

    @property
    def readable(self) -> bool:
        return self.state == SourceState.READY

    @staticmethod
    def noun_of(source: str) -> str:
        """How the source is named in a sentence: "calendar", "reminders", "mail", "texts", "notes"."""
        if source in ("email", "mail"):
            return "mail"
        if source in ("messages", "texts"):
            return "texts"
        return source

    @property
    def noun(self) -> str:
        return SourceAccess.noun_of(self.source)

    @staticmethod
    def mail(row: SourceAccess, read_by: list[str], unchecked: UncheckedMail) -> SourceAccess:
        """Mail as the Brief shows it, by one rule everywhere: fully read only when no connected Google
        account was left unchecked and either the mail row is ready or a Google account read it. One
        account unchecked: partly read, so not readable, and its headline names the account."""
        if not unchecked.is_empty:
            # The local mail row is the fallback that can check those accounts: when it couldn't read
            # either, its reason says why, beside the Google one.
            why = " Mail on this computer: " + row.reason if row.state == SourceState.UNAVAILABLE and row.reason else ""
            partly = SourceAccess.make("email", False, "unavailable", "google_mail", unchecked.detail + why)
            partly.unchecked = unchecked
            return partly
        if not row.readable and read_by:
            return SourceAccess.make("email", True)
        return row

    @staticmethod
    def cant_see(sources: list[str], unchecked_mail: UncheckedMail | None = None) -> str:
        """The top line for unread sources, naming Google accounts Harbor couldn't check when mail is
        only partly read. "Harbor can't see your calendar and reminders yet.\""""
        if unchecked_mail is not None and not unchecked_mail.is_empty and "email" in sources:
            others = SourceAccess._cant_see([s for s in sources if s != "email"])
            return (others + " " if others else "") + unchecked_mail.sentence
        return SourceAccess._cant_see(sources)

    @staticmethod
    def _cant_see(sources: list[str]) -> str:
        nouns: list[str] = []
        for source in sources:
            n = SourceAccess.noun_of(source)
            if n not in nouns:
                nouns.append(n)
        if not nouns:
            return ""
        if len(nouns) == 1:
            joined = nouns[0]
        elif len(nouns) == 2:
            joined = nouns[0] + " and " + nouns[1]
        else:
            joined = ", ".join(nouns[:-1]) + " and " + nouns[-1]
        return f"Harbor can't see your {joined} yet."

    @property
    def headline(self) -> str:
        """The short line a row shows."""
        if self.state == SourceState.READY:
            return ""
        if self.state == SourceState.SYNCING:
            return f"Reading your {self.noun}…"
        if self.blocked in ("mail_not_configured", "no_accounts"):
            return "No mail accounts connected"
        if self.blocked == "mail_closed":
            return "Harbor can't read your mail right now"
        if self.blocked == "notes_closed":
            return "Harbor can't read your notes right now"
        if self.blocked == "google_mail":
            return self.unchecked.headline
        if self.blocked in _LINUX_FIXES and _LINUX_FIXES[self.blocked][0]:
            return _LINUX_FIXES[self.blocked][0]
        if self.blocked == OFFLINE:
            return f"Harbor can't reach your {self.noun} right now"
        if self.blocked is not None:
            return f"Harbor can't see your {self.noun} yet"
        return f"Harbor couldn't read your {self.noun} just now"

    @property
    def detail(self) -> str:
        """The sentence under it: the service's reason, else what to do."""
        if self.reason:
            return self.reason
        if self.state == SourceState.READY:
            return ""
        if self.state == SourceState.SYNCING:
            return "This takes a few seconds after Harbor starts."
        if self.blocked in _LINUX_FIXES:
            return _LINUX_FIXES[self.blocked][1]
        return {
            "calendar_access": "Connect a calendar account in Harbor's Settings.",
            "reminders_access": "Connect a reminders account in Harbor's Settings.",
            "full_disk_access": "Connect an account in Harbor's Settings so Harbor can read this.",
            "mail_automation": "Connect a mail account in Harbor's Settings.",
            "mail_not_configured": "Connect an account in Harbor's Settings.",
            "no_accounts": "Connect an account in Harbor's Settings.",
            "mail_closed": "Connect or reconnect a mail account in Harbor's Settings.",
            "notes_closed": "Connect or reconnect your notes account in Harbor's Settings.",
        }.get(self.blocked or "", "Harbor will try again in a minute.")

    @property
    def fix(self) -> Any:  # a BriefDetail.Action or None
        """The one thing that fixes it, as a link; None when there's nothing to open."""
        if self.state != SourceState.UNAVAILABLE:
            return None
        return SourceAccess.fix_for(self.blocked)

    @staticmethod
    def fix_for(blocked: str | None) -> Any:  # a BriefDetail.Action or None
        from .brief_summary import BriefDetail
        if blocked == "calendar_access":
            return BriefDetail.calendars_access
        if blocked == "reminders_access":
            return BriefDetail.reminders_access
        if blocked in ("full_disk_access", "mail_closed", "notes_closed"):
            return BriefDetail.full_disk_access
        if blocked == "mail_automation":
            return BriefDetail.automation_access
        if blocked in ("mail_not_configured", "no_accounts"):
            return BriefDetail.internet_accounts
        if blocked in _LINUX_FIXES:
            return BriefDetail.notes_access if blocked.startswith("notes_") else BriefDetail.calendars_access
        return None


# Locale hour clocks. The Mac asks the locale's own pattern; here a small table stands in, checked against
# what the Mac answers for about 170 locale names (tests/linux/vectors/clock_regions.json). A name is "en_GB",
# "en-GB" or "en_GB.UTF-8"; "@hours=h12/h23" and "-u-hc-h12/h23" force a clock. Limits: a language or region
# outside the table is taken as 24-hour, and a rarely used region may differ from the Mac's data.
_TWELVE_HOUR_LANGUAGES = {"hi", "bn", "ko", "ur", "ta", "te", "ml", "mr", "gu", "kn", "pa", "fil", "tl", "el", "km", "am",
                          "so", "sq", "yue"}
_TWELVE_HOUR_REGIONS = {"US", "CA", "AU", "NZ", "IN", "PH", "PK", "BD", "EG", "SA", "CO", "MX", "VE", "PR", "HK", "TW",
                        "MY", "SG", "AE", "JO", "KW", "QA", "OM", "BH", "LB", "SY", "IQ", "YE", "DZ", "TN", "LY",
                        "SD", "GH", "JM", "001", "BN", "MO"}
# Languages that read 24 hours even in a region above (fr_CA).
_TWENTY_FOUR_LANGUAGES = {"fr", "de", "ru", "pl", "nl", "sv", "da", "nb", "no", "fi", "cs", "sk", "hu", "tr", "uk", "ja"}


def uses_24_hour(locale: str) -> bool:
    """Whether the locale shows a 24-hour clock. An unknown language is taken as 24-hour; English
    without a region (and the POSIX "C" name) as the fixed en_US clock, which is 12-hour."""
    name = locale.strip()
    forced = re.search(r"@hours=(h12|h11|h23|h24)|-u-(?:[a-z0-9-]*-)?hc-(h12|h11|h23|h24)", name, re.IGNORECASE)
    if forced:
        return (forced.group(1) or forced.group(2)).lower() in ("h23", "h24")
    name = re.split(r"[.@]", name, maxsplit=1)[0]
    name = re.split(r"-u-", name, maxsplit=1)[0]
    parts = [p for p in re.split(r"[_-]", name) if p]
    if not parts or parts[0] in ("C", "POSIX"):
        return False
    language = parts[0].lower()
    region = ""
    for part in parts[1:]:
        if len(part) == 2 and part.isalpha():
            region = part.upper()
        elif len(part) == 3 and part.isdigit():
            region = part
    if language in _TWENTY_FOUR_LANGUAGES:
        return True
    if language == "en":
        return region != "" and region not in _TWELVE_HOUR_REGIONS
    if language == "es":
        # Latin America reads 12 hours; Spain and Equatorial Guinea, and the bare language, 24.
        return region in ("", "ES", "GQ")
    if language == "ar":
        return region == "MA"
    if language == "zh":
        return region not in ("TW", "HK", "SG", "MO")
    if language in _TWELVE_HOUR_LANGUAGES:
        return False
    if language == "ms":
        return False
    return region not in _TWELVE_HOUR_REGIONS


FIXED_LOCALE = "en_US"


class HarborClock:
    """Whether the person's locale shows 12- or 24-hour time. The shell passes LC_TIME's name; checks
    keep the fixed en_US default so they are deterministic on any host."""
    fixed_locale = FIXED_LOCALE

    @staticmethod
    def uses_24_hour(locale: str) -> bool:
        return uses_24_hour(locale)

    @staticmethod
    def hour(hour: int, locale: str) -> str:
        """An hour of the day as a whole-hour label: "3 PM" or "15:00"."""
        h = ((hour % 24) + 24) % 24
        if uses_24_hour(locale):
            return f"{h:02d}:00"
        return f"{12 if h % 12 == 0 else h % 12} {'AM' if h < 12 else 'PM'}"

    @staticmethod
    def time(t: float, zone: str, locale: str) -> str:
        """A time of day: "3:05 PM" or "15:05"."""
        moment = datetime.fromtimestamp(math.floor(t), ZoneInfo(zone))
        if uses_24_hour(locale):
            return f"{moment.hour:02d}:{moment.minute:02d}"
        return f"{moment.hour % 12 or 12}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"
