"""What a calendar account must be able to do, and the plain values it passes around.

A provider only talks to its server: it reads a window, finds one exact occurrence,
and makes one change. It decides nothing. Whether a change is allowed, whether it
worked, and what the person is told are decided once for every provider, in rules.py
and executor.py.

A write raises one of two errors, and the difference is the safety of the whole thing:
``NotWritten`` only when the server certainly did not change anything (it refused, the
event had changed, the connection never opened); ``WriteUnknown`` for everything else
(a timeout after the request was sent, a server error, an unreadable reply). Any other
exception out of a write counts as unknown too. An unknown write is never sent again.
"""
from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class ProviderError(Exception):
    """A read failed. ``str(exc)`` is one plain sentence, safe to show; ``kind`` is the
    reason_kind the screens use to offer the right button."""

    def __init__(self, message: str, kind: str = "") -> None:
        super().__init__(message)
        self.kind = kind


class NotWritten(Exception):
    """Nothing was changed, for certain. ``str(exc)`` is one plain sentence."""


class AlreadyThere(NotWritten):
    """A create was refused because its uid is already in the calendar. A uid belongs to one
    action, so that is the event itself: executor.py looks it up, and never calls it failed."""


class TurnedDown(NotWritten):
    """The server was asked and answered that it didn't make the change. Something between the
    two may have sent the request twice, so this answer can be to the second one: whoever tells
    a person "nothing was done" looks the event up first (executor.py)."""


class WriteUnknown(Exception):
    """The change may or may not have been made. ``str(exc)`` is one plain sentence."""


# reason_kind values, shared with service/tools/access_needed.py and the screens.
NOT_CONNECTED = "calendar_not_connected"
SIGN_IN_EXPIRED = "oauth_expired"
SCOPE_MISSING = "calendar_scope_missing"
AUTH_FAILED = "caldav_auth_failed"
UNREACHABLE = "caldav_unreachable"
SECRETS_LOCKED = "keyring_locked"


@dataclass(frozen=True)
class CalendarInfo:
    """One calendar inside an account."""
    id: str                       # the provider's own id (Google calendar id, CalDAV URL)
    name: str
    writable: bool
    primary: bool = False
    holidays: bool = False
    color: str = ""


@dataclass(frozen=True)
class Facts:
    """One occurrence as the server holds it now. Every field but the two times must read
    back unchanged after a move, or the move is reported as not verified."""
    title: str
    start: float
    end: float
    all_day: bool
    calendar_id: str
    time_zone: str = "floating"   # the event's own zone name, or "floating"
    notes: str = ""
    url: str = "<none>"           # "<none>" so a missing URL never equals an empty one
    location: str = ""
    attendees: tuple[str, ...] = ()   # sorted
    alarms: tuple[str, ...] = ()      # sorted
    availability: str = ""            # TRANSP / transparency


@dataclass(frozen=True)
class Found:
    """A live occurrence plus what the rules need to know about it. ``handle`` is the
    provider's private reference for changing exactly this version of it (ids, etag)."""
    facts: Facts
    writable: bool
    invitees: int
    organizer_is_user: bool | None
    recurring: bool
    handle: object = None


@dataclass(frozen=True)
class NewEvent:
    """An event to create. ``uid`` is derived from the action, so a second attempt at the
    same action can find the first one. For an all-day event ``date`` is YYYY-MM-DD and
    the event covers that one day."""
    uid: str
    title: str
    start: float
    end: float
    location: str = ""
    all_day: bool = False
    date: str = ""
    time_zone: str = ""           # IANA name of this computer's zone
    notes: str = ""
    # Harbor's own marker for a Day block: (install id, block id), else None.
    block: tuple[str, str] | None = None


@dataclass
class Snapshot:
    """Every event of one account inside [start, end), as sync items.

    Items carry: source_id, uid, kind ("event" all-day, "meeting" timed), title, context
    (the calendar's name), account (the account's label), when_ts, end_ts, all_day,
    location, organizer (a name, only when it isn't the user), invitee_count (others, or
    None when the event has no attendee list), organizer_is_user, calendar_writable, url
    (https link or ""), calendar_id, and harbor_block ({"install", "block"}) when Harbor's
    marker is on it. Declined and cancelled events are left out. Occurrences of one repeating
    event share source_id and differ by when_ts."""
    items: list[dict] = field(default_factory=list)
    calendars: list[CalendarInfo] = field(default_factory=list)
    # A calendar that could not be read, or was cut at a limit: names, for "partial".
    missing: list[str] = field(default_factory=list)


def account_key(kind: str, name: str) -> str:
    """A short name for an account that says nothing about whose it is."""
    return hashlib.sha256(f"{kind}\0{name.strip().casefold()}".encode()).hexdigest()[:12]


class CalendarProvider(ABC):
    """One connected account. Every method is async and must not block the event loop."""

    kind: str = ""                # "google", "caldav", "eds", "ics"
    key: str = ""                 # account_key(...)
    label: str = ""               # what the person sees: the address or the server name
    # True when a move or cancel of an event with invitees tells them (Google). Where it
    # is not certain (CalDAV, EDS) such an event is never changed.
    notifies_invitees: bool = False
    writes: bool = True

    @abstractmethod
    def owns(self, source_id: str) -> bool:
        """Whether this account's items use this source_id."""

    @abstractmethod
    async def read(self, start: float, end: float) -> Snapshot:
        """Every event overlapping the window. Raises ProviderError when nothing was read."""

    @abstractmethod
    async def calendars(self) -> list[CalendarInfo]:
        """The account's calendars, live."""

    @abstractmethod
    async def find(self, source_id: str, start: float) -> Found | None:
        """The occurrence of `source_id` starting at `start` (to the second), read live from
        the server now, or None when it is not there. Raises ProviderError when it can't tell."""

    @abstractmethod
    async def find_uid(self, calendar_id: str, uid: str) -> tuple[str, Found] | None:
        """(source_id, occurrence) of a Harbor-created event by its uid, live, or None."""

    @abstractmethod
    async def create(self, calendar_id: str, event: NewEvent) -> str:
        """Create it and return its source_id. Must not create a second one for a uid that
        is already there (raise NotWritten saying so)."""

    @abstractmethod
    async def move(self, found: Found, start: float, end: float, title: str | None = None) -> None:
        """Change only the start and end of exactly this occurrence, only if it is still
        the version that was found. `title` renames it in the same write; only Day's own
        blocks use it, and None leaves the title alone."""

    @abstractmethod
    async def remove(self, found: Found) -> None:
        """Remove exactly this occurrence (the rest of a series stays), only if it is still
        the version that was found."""

    async def close(self) -> None:
        return None
