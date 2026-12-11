"""Calendars Harbor only reads: an .ics address and a folder of .ics files.

Also what every iCalendar source shares: which events are kept, how one becomes a sync
item, and how Harbor's own Day events are recognised. These are the Mac app's rules
(CalendarEventPolicy and DayCalendarMarker in app/Sources/HarborApp/CalendarReader.swift).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import ssl
import stat
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import quote, unquote

import certifi
import httpx

from service.providers.calendar import ical, recurrence
from service.providers.calendar.base import (
    NOT_CONNECTED, UNREACHABLE, CalendarInfo, CalendarProvider, Facts, Found, NewEvent, NotWritten,
    ProviderError, Snapshot,
)

MAX_EVENTS = 5000                                # occurrences read from one calendar
DAY = 86400.0
BLOCK_URL = "harbor-day://block/"
BLOCK_PROPERTY = "X-HARBOR-BLOCK"
BLOCK_NOTE = "Added by Harbor: "
_READ_ONLY = "Harbor can only read that calendar, so nothing was changed"


# The network ------------------------------------------------------------------------------

class Refused(Exception):
    """An address Harbor won't contact, or an answer it won't read."""


_private: ContextVar[bool] = ContextVar("calendar_request", default=False)


def _not_private(record: logging.LogRecord) -> bool:
    return not _private.get()


for _name in ("httpx", "httpcore.connection", "httpcore.http11"):
    # httpx logs every address it asks for, and an .ics address can be a password.
    logging.getLogger(_name).addFilter(_not_private)


@contextmanager
def unlogged() -> Iterator[None]:
    """Nothing the HTTP library does inside this reaches a log."""
    token = _private.set(True)
    try:
        yield
    finally:
        _private.reset(token)


def tls() -> ssl.SSLContext:
    """Harbor's own list of authorities and this computer's, where a home server's is."""
    context = ssl.create_default_context(cafile=certifi.where())
    context.load_default_certs()
    return context


def is_local(url: httpx.URL) -> bool:
    return url.host.casefold() in ("localhost", "127.0.0.1", "::1")


def safe_url(address: str | httpx.URL, *, allow_http: bool = False) -> httpx.URL:
    """An https address, or an http one on this computer or that the person allowed."""
    try:
        url = httpx.URL(address)
    except (httpx.InvalidURL, ValueError, TypeError):
        raise Refused from None
    if not url.host or url.userinfo or not (
            url.scheme == "https" or (url.scheme == "http" and (allow_http or is_local(url)))):
        raise Refused
    return url.copy_with(fragment=None)


async def read_body(response: httpx.Response, limit: int) -> bytes:
    """The body, refused past `limit`. It was asked for uncompressed, so a compressed one
    (which could unpack to anything) is refused too."""
    if response.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
        raise Refused
    body = bytearray()
    async for chunk in response.aiter_raw():
        body += chunk
        if len(body) > limit:
            raise Refused
    return bytes(body)


# Harbor's own events --------------------------------------------------------------------

def block_token(install: str, block: str) -> str:
    return f"{quote(install, safe='')}/{quote(block, safe='')}"


def _block(token: str) -> dict | None:
    parts = re.match(r"\S*", token).group().split("/")
    ids = [unquote(part) for part in parts]
    if len(ids) > 2 or not all(ids) or len(ids[-1]) > 400 or (len(ids) == 2 and len(ids[0]) > 80):
        return None
    # The older form names no computer, so it is nobody's to change.
    return {"install": ids[0] if len(ids) == 2 else None, "block": ids[-1]}


def harbor_block(event: ical.Component) -> dict | None:
    """{"install", "block"} of an event Harbor wrote for Day, else None. The notes count
    by their first line only: a link further down someone's notes is just a link."""
    if line := event.line(BLOCK_PROPERTY):
        if found := _block(ical.unescape(line.value)):
            return found
    url = event.value("URL")
    if url.startswith(BLOCK_URL) and (found := _block(url[len(BLOCK_URL):])):
        return found
    _, marker, token = event.text("DESCRIPTION").split("\n", 1)[0].partition(BLOCK_URL)
    return _block(token) if marker else None


# Reading events -------------------------------------------------------------------------

def address(line: ical.Line) -> str:
    return line.value.strip().casefold().removeprefix("mailto:")


@dataclass(frozen=True)
class People:
    """Who is on an event, seen from the account's own addresses."""
    others: int
    listed: bool                                 # the event has an attendee list at all
    declined: bool                               # by the person themselves
    organizer_is_user: bool | None
    organizer: str                               # a name, only when it isn't the person


def people(event: ical.Component, mine: Iterable[str]) -> People:
    mine = {name.casefold() for name in mine}
    attendees = event.lines("ATTENDEE")
    declined = any(address(line) in mine and line.params.get("PARTSTAT", "").upper() == "DECLINED"
                   for line in attendees)
    organizer = event.line("ORGANIZER")
    is_user = None
    if organizer and mine:
        is_user = address(organizer) in mine
    name = ""
    if organizer and not is_user:
        name = (organizer.params.get("CN") or address(organizer)).strip()[:200]
    return People(others=len({address(line) for line in attendees} - mine), listed=bool(attendees),
                  declined=declined, organizer_is_user=is_user, organizer=name)


def title(event: ical.Component) -> str:
    text = event.text("SUMMARY")
    return text if text.strip() else "(untitled)"


def cancelled(event: ical.Component) -> bool:
    return event.value("STATUS").upper() == "CANCELLED"


@dataclass(frozen=True)
class Event:
    """One occurrence and the UID it belongs to."""
    uid: str
    occurrence: recurrence.Occurrence


def events(calendars: list[ical.Component], start: float, end: float,
           limit: int = MAX_EVENTS, steps: recurrence.Steps | None = None) -> tuple[list[Event], bool]:
    """Every occurrence overlapping [start, end), and whether that is all of them: an event
    that can't be read or followed is left out and makes it False. `steps` is shared by
    everything read at once; when it is used up, only events that don't repeat are read."""
    steps = steps or recurrence.Steps(recurrence.READ_STEPS)
    out: list[Event] = []
    complete = True
    for calendar in calendars:
        zones = ical.Zones(calendar, steps)
        groups: dict[str, list[ical.Component]] = {}
        for part in calendar.components("VEVENT"):
            groups.setdefault(part.text("UID").strip(), []).append(part)
        for uid, parts in groups.items():
            if not uid:
                complete = False
                continue
            try:
                found = recurrence.expand(parts, zones, start, end, limit, steps)
            except (ValueError, OverflowError, OSError):
                complete = False
                continue
            if len(out) + len(found) > limit:
                return out, False
            out += [Event(uid, item) for item in found]
    return out, complete


def item(event: Event, *, source_id: str, calendar: CalendarInfo, account: str, mine: Iterable[str]) -> dict | None:
    """One sync item (base.Snapshot), or None for an event that isn't on the person's day."""
    part, when = event.occurrence.component, event.occurrence
    who = people(part, mine)
    if cancelled(part) or who.declined:
        return None
    url = part.value("URL")
    row = {
        "source_id": source_id, "uid": event.uid, "kind": "event" if when.begins.all_day else "meeting",
        "title": title(part), "context": calendar.name, "account": account, "when_ts": when.start,
        "end_ts": when.end, "all_day": when.begins.all_day, "location": part.text("LOCATION"),
        "invitee_count": who.others if who.listed else None, "organizer_is_user": who.organizer_is_user,
        "calendar_writable": calendar.writable, "url": url if url.startswith("https://") else "",
        "calendar_id": calendar.id,
    }
    if who.organizer:
        row["organizer"] = who.organizer
    if block := harbor_block(part):
        row["harbor_block"] = block
    return row


def _alarm(alarm: ical.Component, zones: ical.Zones) -> str:
    trigger = alarm.line("TRIGGER")
    when = ""
    if trigger:
        try:
            if trigger.params.get("VALUE", "").upper() == "DATE-TIME":
                when = f"at:{ical.when(trigger, zones).ts:.0f}"
            else:
                days, seconds = ical.duration(trigger.value)
                when = f"{trigger.params.get('RELATED', 'START').upper()}:{days * 86400 + seconds}"
        except ValueError:
            when = trigger.value
    return f"{alarm.value('ACTION').upper()} {when}"


def facts(event: Event, zones: ical.Zones, calendar_id: str) -> Facts:
    part, when = event.occurrence.component, event.occurrence
    return Facts(
        title=title(part), start=when.start, end=when.end, all_day=when.begins.all_day, calendar_id=calendar_id,
        time_zone=when.begins.zone_name, notes=part.text("DESCRIPTION"), url=part.value("URL") or "<none>",
        location=part.text("LOCATION"), attendees=tuple(sorted(address(line) for line in part.lines("ATTENDEE"))),
        alarms=tuple(sorted(_alarm(alarm, zones) for alarm in part.components("VALARM"))),
        availability=part.value("TRANSP").upper() or "OPAQUE")


def occurrence_at(found: list[Event], uid: str, start: float) -> Event | None:
    """The occurrence of `uid` starting at `start`. Two at one time can't be told apart."""
    hits = [event for event in found if event.uid == uid and abs(event.occurrence.start - start) < 1
            and not cancelled(event.occurrence.component)]
    if len(hits) > 1:
        raise ProviderError("That event is on the calendar twice at that time, so Harbor can't tell which one is meant.")
    return hits[0] if hits else None


# The two read-only providers ----------------------------------------------------------------

class _ReadOnly(CalendarProvider):
    kind = "ics"
    prefix = "ics"                               # of its source ids
    writes = False

    def __init__(self, account: dict) -> None:
        self._mine: dict[str, set[str]] = {}     # calendar id -> the person's addresses, where known
        self.key = str(account["key"])
        self.label = str(account.get("label") or "Calendar")

    def owns(self, source_id: str) -> bool:
        return source_id.startswith(f"{self.prefix}:{self.key}:")

    def _source_id(self, calendar: CalendarInfo, uid: str) -> str:
        return f"{self.prefix}:{self.key}:{hashlib.sha256(calendar.id.encode()).hexdigest()[:10]}:{uid}"

    async def _load(self, start: float, end: float) -> tuple[
            list[tuple[CalendarInfo, list[ical.Component]]], list[str]]:
        """Every calendar that was read, and the names of those that weren't. At least
        what overlaps [start, end); a file is always read whole."""
        raise NotImplementedError

    async def read(self, start: float, end: float) -> Snapshot:
        loaded, missing = await self._load(start, end)

        def build() -> Snapshot:
            snapshot = Snapshot(calendars=[info for info, _ in loaded], missing=list(missing))
            steps = recurrence.Steps(recurrence.READ_STEPS)
            for info, calendars in loaded:
                found, complete = events(calendars, start, end, steps=steps)
                if not complete and info.name not in snapshot.missing:
                    snapshot.missing.append(info.name)
                rows = (item(event, source_id=self._source_id(info, event.uid), calendar=info,
                             account=self.label, mine=self._mine.get(info.id, ())) for event in found)
                snapshot.items += [row for row in rows if row]
            return snapshot

        return await asyncio.to_thread(build)

    async def calendars(self) -> list[CalendarInfo]:
        return [info for info, _ in (await self._load(0, 0))[0]]

    async def _find(self, start: float, matches: Callable[[CalendarInfo, str], bool]) -> tuple[str, Found] | None:
        loaded, missing = await self._load(start - DAY, start + DAY)

        def search() -> tuple[str, Found] | None:
            partial, steps = bool(missing), recurrence.Steps(recurrence.READ_STEPS)
            for info, calendars in loaded:
                found, complete = events(calendars, start - DAY, start + DAY, steps=steps)
                partial = partial or not complete
                uids = {event.uid for event in found if matches(info, event.uid)}
                for uid in uids:
                    if event := occurrence_at(found, uid, start):
                        return self._source_id(info, uid), self._found(event, info, calendars)
            if partial:
                raise ProviderError(f"Harbor couldn't read all of {self.label}.")
            return None

        return await asyncio.to_thread(search)

    def _found(self, event: Event, info: CalendarInfo, calendars: list[ical.Component]) -> Found:
        who = people(event.occurrence.component, self._mine.get(info.id, ()))
        zones = ical.Zones(calendars[0] if len(calendars) == 1 else None)
        return Found(facts=facts(event, zones, info.id), writable=False, invitees=who.others,
                     organizer_is_user=None, recurring=event.occurrence.recurring)

    async def find(self, source_id: str, start: float) -> Found | None:
        hit = await self._find(start, lambda info, uid: self._source_id(info, uid) == source_id)
        return hit[1] if hit else None

    async def find_uid(self, calendar_id: str, uid: str) -> tuple[str, Found] | None:
        return None                              # Harbor never wrote one here

    async def create(self, calendar_id: str, event: NewEvent) -> str:
        raise NotWritten(_READ_ONLY)

    async def move(self, found: Found, start: float, end: float, title: str | None = None) -> None:
        raise NotWritten(_READ_ONLY)

    async def remove(self, found: Found) -> None:
        raise NotWritten(_READ_ONLY)


def _calendar_name(calendars: list[ical.Component], fallback: str) -> str:
    return next((name for calendar in calendars if (name := calendar.text("X-WR-CALNAME").strip())), fallback)[:200]


class IcsAddressProvider(_ReadOnly):
    """A published .ics address. Such an address often is the password to the calendar, so
    it is asked for each time, never kept in `account`, logged or put in an error."""

    def __init__(self, account: dict, address: Callable[[], Awaitable[str]], *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(account)
        self._address = address
        self._allow_http = account.get("allow_http") is True
        self._client = httpx.AsyncClient(
            transport=transport or httpx.AsyncHTTPTransport(retries=0, verify=tls()), follow_redirects=False, trust_env=False,
            timeout=httpx.Timeout(20, connect=10), headers={"User-Agent": "Harbor", "Accept-Encoding": "identity"})
        self._seen: tuple[str, dict[str, str], list[ical.Component]] | None = None

    async def _load(self, start: float, end: float) -> tuple[
            list[tuple[CalendarInfo, list[ical.Component]]], list[str]]:
        calendars = await self._fetch()
        info = CalendarInfo(id=f"ics:{self.key}", name=_calendar_name(calendars, self.label), writable=False)
        return [(info, calendars)], []

    async def _fetch(self) -> list[ical.Component]:
        address = (await self._address()).strip()
        if not address:
            raise ProviderError(f"{self.label} has no address. Add it again.", NOT_CONNECTED)
        if address.lower().startswith(("webcal://", "webcals://")):
            address = "https://" + address.split("://", 1)[1]
        # Compared, never stored as written: this object outlives the read.
        mark = hashlib.sha256(address.encode()).hexdigest()
        seen = self._seen if self._seen and self._seen[0] == mark else None
        try:
            url = safe_url(address, allow_http=self._allow_http)
        except Refused:
            raise ProviderError(f"{self.label} isn't at a secure (https) address.") from None
        try:
            with unlogged():
                async with asyncio.timeout(60):
                    status, headers, body = await self._download(url, seen[1] if seen else {})
            if status == 304 and seen:
                return seen[2]
            if status in (401, 403, 404, 410):
                raise ProviderError(f"{self.label} isn't shared at that address any more. Copy the address again.",
                                    NOT_CONNECTED)
            if status != 200:
                raise ProviderError(f"{self.label} can't be read right now.", UNREACHABLE)
            calendars = await asyncio.to_thread(ical.parse_all, body)
        except ical.ICalError as exc:
            raise ProviderError(f"{self.label} can't be read: {exc}.") from None
        except Refused:
            raise ProviderError(f"The server of {self.label} gave an answer Harbor won't read.") from None
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, OSError):
            raise ProviderError(f"Harbor couldn't reach the server of {self.label}.", UNREACHABLE) from None
        checks = {ask: value for ask, name in (("If-None-Match", "etag"), ("If-Modified-Since", "last-modified"))
                  if (value := headers.get(name))}
        self._seen = (mark, checks, calendars)
        return calendars

    async def _download(self, url: httpx.URL, headers: dict[str, str]) -> tuple[int, httpx.Headers, bytes]:
        for _ in range(6):
            self._client.cookies.clear()
            async with self._client.stream("GET", url, headers=headers) as response:
                if response.status_code not in (301, 302, 303, 307, 308):
                    wanted = response.status_code == 200
                    return (response.status_code, response.headers,
                            await read_body(response, ical.MAX_BYTES) if wanted else b"")
                following = safe_url(url.join(response.headers.get("location", "")),
                                     allow_http=self._allow_http and url.scheme == "http")
                if is_local(following) and not is_local(url):
                    raise Refused                # nothing outside picks what is read on this computer
                url = following
        raise Refused

    async def close(self) -> None:
        await self._client.aclose()


class IcsFolderProvider(_ReadOnly):
    """A folder of .ics files: those in it, and in each folder directly inside it (what
    vdirsyncer writes), which is then a calendar of its own. Links are never followed."""

    MAX_FILES = 10_000
    MAX_TOTAL = 64 * 1024 * 1024

    def __init__(self, account: dict) -> None:
        super().__init__(account)
        self._path = str(account["path"])
        self._files: dict[tuple, list[ical.Component]] = {}

    async def _load(self, start: float, end: float) -> tuple[
            list[tuple[CalendarInfo, list[ical.Component]]], list[str]]:
        return await asyncio.to_thread(self._walk)

    def _walk(self) -> tuple[list[tuple[CalendarInfo, list[ical.Component]]], list[str]]:
        try:
            root = os.open(os.path.expanduser(self._path), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError:
            raise ProviderError(f"Harbor can't open the folder of {self.label}.", NOT_CONNECTED) from None
        fresh: dict[tuple, list[ical.Component]] = {}
        loaded, missing = [], []
        budget = [self.MAX_FILES, self.MAX_TOTAL]
        try:
            folders = [("", root)]
            for name in sorted(os.listdir(root)):
                if name.startswith("."):
                    continue
                try:
                    folders.append((name, os.open(
                        name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root)))
                except OSError:
                    continue                     # a file or a link
            for name, folder in folders:
                try:
                    label = (self._read(folder, "displayname", 1000) or b"").decode("utf-8", "replace").strip()
                    info = CalendarInfo(id=f"ics:{self.key}:{name}", name=(label or name or self.label)[:200],
                                        writable=False)
                    calendars, complete = self._folder(folder, name, fresh, budget)
                    if calendars or (name and complete):
                        loaded.append((info, calendars))
                    if not complete:
                        missing.append(info.name)
                except OSError:
                    missing.append(name or self.label)
                finally:
                    if folder != root:
                        os.close(folder)
        except OSError:
            raise ProviderError(f"Harbor can't open the folder of {self.label}.", NOT_CONNECTED) from None
        finally:
            os.close(root)
        self._files = fresh
        return loaded, missing

    def _folder(self, folder: int, name: str, fresh: dict, budget: list[int]) -> tuple[list[ical.Component], bool]:
        calendars, complete = [], True
        for file in sorted(os.listdir(folder)):
            if file.startswith(".") or not file.lower().endswith(".ics"):
                continue
            try:
                info = os.stat(file, dir_fd=folder, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    continue
                budget[0] -= 1
                budget[1] -= info.st_size
                if min(budget) < 0:
                    return calendars, False
                key = (name, file, info.st_ino, info.st_size, info.st_mtime_ns)
                if key not in self._files:
                    data = self._read(folder, file, ical.MAX_BYTES + 1)
                    if data is None:
                        raise OSError
                    fresh[key] = ical.parse_all(data)
                else:
                    fresh[key] = self._files[key]
                calendars += fresh[key]
            except (OSError, ical.ICalError):
                complete = False
        return calendars, complete

    @staticmethod
    def _read(folder: int, name: str, limit: int) -> bytes | None:
        # NONBLOCK: opening a pipe that was swapped in must not wait for a writer.
        try:
            file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
        except OSError:
            return None
        with os.fdopen(file, "rb") as handle:
            return handle.read(limit) if stat.S_ISREG(os.fstat(handle.fileno()).st_mode) else None
