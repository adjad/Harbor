"""Google Calendar, read and write, for the Google accounts connected in Settings.

One provider per account that granted `calendar.readonly`. Requests and parsing are
google_calendar_source's, sign-ins and the disconnect fencing are gmail_source's.

Rules:
- IMPORTANT: a write goes out once. The only repeat is after a 401, which Google gives
  before it looks at the request. An answer that proves nothing was changed is NotWritten;
  a lost, unreadable or 5xx answer is WriteUnknown.
- Every change names the event's etag, so it only applies to the version that was found.
- A repeating event is only ever changed through one occurrence's own id. The id of the
  series itself never leaves `_live`: deleting it would delete the whole series.
- Titles, notes and addresses go in request bodies, never in a URL. (A calendar's id can
  be an address: Google's API puts it in the path, so URLs are not logged here.)
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx

from service import gmail_source as G
from service import google_calendar_source as C
from service.linux import executors
from service.providers.calendar import ics
from service.providers.calendar.base import (
    AlreadyThere, NOT_CONNECTED, SCOPE_MISSING, SIGN_IN_EXPIRED, CalendarInfo, CalendarProvider, Facts, Found,
    NewEvent, NotWritten, ProviderError, Snapshot, TurnedDown, WriteUnknown, account_key)

# Changing events. `calendar.readonly` stays needed beside it: the list of calendars
# does not accept this scope.
WRITE_SCOPE = "https://www.googleapis.com/auth/calendar.events"

RECONNECT_TO_WRITE = "Reconnect Google in Settings and allow calendar changes, then try again"
RECONNECT_TO_READ = "Reconnect Google in Settings and allow Harbor to see your calendar"
SIGN_IN_AGAIN = "Google sign-in expired. Reconnect Google in Settings, then try again"
DISCONNECTED = "That Google account isn't connected any more"
NO_CALENDAR = "That calendar isn't among the ones shown in your Google Calendar; choose another one in Settings"
UNKNOWN = "Google didn't confirm the change, so it may or may not have been made; check your calendar"

# How long a full read may be reused while Google reports no change, and how far
# before that read to ask from (this computer's clock and Google's can differ).
REUSE_S = 1800.0
OVERLAP_S = 60.0
READS_AT_ONCE = 4
MAX_PAGES = 10
# Past these a read is reported as incomplete. Higher than the Mac's: there this reader
# only adds to EventKit's, here it is the calendar, a year back.
MAX_CALENDARS = 50
MAX_EVENTS = 5000
READ_TIMEOUT_S = 10.0
WRITE_TIMEOUT_S = 20.0

# The request never reached Google: no connection was made to send it on.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)

# Tests inject an httpx.MockTransport.
_transport: httpx.AsyncBaseTransport | None = None
_providers: dict[str, "GoogleCalendarProvider"] = {}


@dataclass(frozen=True)
class _Handle:
    calendar_id: str
    event_id: str
    etag: str
    start_zone: str
    end_zone: str


@dataclass
class _Held:
    """The last full read, reused while Google reports no change since `started`."""
    window: tuple[float, float]
    started: float
    snapshot: Snapshot


def can_write(account: str) -> bool:
    return WRITE_SCOPE in G.granted_scopes(account)


def providers() -> list["GoogleCalendarProvider"]:
    """One per connected account that lets Harbor read its calendar; the same object
    each time, so what it remembers lives on."""
    accounts = [a for a, item in sorted(G.connected_accounts().items()) if G.has_calendar(a, item)]
    for gone in set(_providers) - set(accounts):
        forget(gone)
    return [_providers.setdefault(a, GoogleCalendarProvider(a)) for a in accounts]


def says_read_only(source_id: str) -> bool:
    """True when the account this Google event came from had the write scope at its newest
    calendar list, so the event's stored "not writable" means its calendar (or the event)
    is someone else's. Without that scope every event is stored "not writable", which says
    nothing. Reads only what is in memory: no file, keyring or network."""
    return any(p.could_write and p.owns(source_id) for p in list(_providers.values()))


def forget(account: str) -> bool:
    """Drop everything held in memory for an account. True when there was something."""
    provider = _providers.pop(account.strip().lower(), None)
    if provider is None:
        return False
    provider._held = None
    provider._where.clear()
    return True


def event_id(uid: str) -> str:
    """The id Harbor gives a new event: always the same for one action, so Google itself
    refuses a second one. Google allows only the characters a-v and 0-9."""
    return base64.b32hexencode(hashlib.sha256(uid.encode()).digest()).decode().rstrip("=").lower()


def _stamp(ts: float, zone: str) -> dict:
    """An event time. The offset is always written out, so a time that happens twice on
    the night the clocks go back still means one instant."""
    try:
        local = datetime.fromtimestamp(ts, ZoneInfo(zone)) if zone else None
    except (KeyError, ValueError, OSError):      # a name this computer doesn't know
        local = None
    out = {"dateTime": (local or datetime.fromtimestamp(ts, timezone.utc)).isoformat(timespec="seconds")}
    return {**out, "timeZone": zone} if local else out


def _part(event: dict, key: str) -> dict:
    value = event.get(key)
    return value if isinstance(value, dict) else {}


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def _alarms(event: dict) -> tuple[str, ...]:
    reminders = _part(event, "reminders")
    if reminders.get("useDefault"):
        return ("default",)
    return tuple(sorted(f"{r.get('method')}:{r.get('minutes')}" for r in reminders.get("overrides") or []
                        if isinstance(r, dict)))


def _read_error(account: str, exc: Exception) -> ProviderError:
    if isinstance(exc, ProviderError):
        return exc
    if isinstance(exc, C.CalendarScopeLost):
        return ProviderError(RECONNECT_TO_READ, SCOPE_MISSING)
    item = G.connected_accounts().get(account)
    if item is None:
        return ProviderError(DISCONNECTED, NOT_CONNECTED)
    if (isinstance(exc, C.CalendarSignInRejected) or item.get("auth_expired")
            or (isinstance(exc, G.GmailError) and "; reconnect this account" in str(exc))):
        return ProviderError(SIGN_IN_AGAIN, SIGN_IN_EXPIRED)
    if isinstance(exc, G.GmailError):
        return ProviderError(str(exc))
    if isinstance(exc, httpx.HTTPError):
        return ProviderError("Google Calendar could not be reached; try again when online")
    return ProviderError("Google Calendar sent an answer Harbor couldn't read")


# What a read can fail with: Google's refusals, the network, and a reply of the wrong shape.
_READ_FAILURES = (G.GmailError, httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError)


class GoogleCalendarProvider(CalendarProvider):
    kind = "google"
    notifies_invitees = True

    def __init__(self, account: str) -> None:
        self.label = account.strip().lower()
        self.key = account_key(self.kind, self.label)
        self._held: _Held | None = None
        self._where: dict[str, str] = {}      # source_id -> the calendar it was read from
        self.could_write = False              # whether its newest calendar list had the write scope

    def owns(self, source_id: str) -> bool:
        return str(source_id).startswith(C._prefix(self.label))

    # --- reading ---------------------------------------------------------------

    async def _reading[T](self, work: Callable[[httpx.AsyncClient], Awaitable[T]]) -> T:
        """Run one read as this account; a failure comes out as a ProviderError."""
        account = self.label
        try:
            if account in G.connected_accounts() and not G.has_calendar(account):
                raise ProviderError(RECONNECT_TO_READ, SCOPE_MISSING)
            with G.bound_account(account):
                async with httpx.AsyncClient(timeout=READ_TIMEOUT_S, transport=_transport) as http:
                    result = await work(http)
                if not G.still_connected():
                    raise G.GmailError("Google connection changed during refresh")
                return result
        except (ProviderError, *_READ_FAILURES) as exc:
            raise _read_error(account, exc) from None

    async def _calendars(self, http: httpx.AsyncClient) -> list[CalendarInfo]:
        allowed = can_write(self.label)
        self.could_write = allowed
        out = []
        for c in await C.list_calendars(http, self.label):
            holidays = C.is_holiday_calendar_id(c["id"])
            out.append(CalendarInfo(
                id=str(c["id"]), name=C._clean(C.calendar_name(c), 200),
                writable=allowed and c.get("accessRole") in ("owner", "writer") and not holidays,
                primary=bool(c.get("primary")), holidays=holidays,
                color=_text(c.get("backgroundColor"))))
        return out

    async def calendars(self) -> list[CalendarInfo]:
        return await self._reading(self._calendars)

    def _item(self, event: dict, info: CalendarInfo) -> dict | None:
        item = C.event_item(event, self.label, info.name, holiday_calendar=info.holidays)
        if item is None:
            return None
        series = _text(event.get("recurringEventId"))
        item["source_id"] = self._source_id(series or str(event["id"]), info.holidays)
        item["uid"] = item["ical_uid"]
        item["calendar_id"] = info.id
        item["calendar_writable"] = info.writable and not event.get("locked")
        private = _part(_part(event, "extendedProperties"), "private")
        install, block = _text(private.get("harborInstall")), _text(private.get("harborBlock"))
        if install and block:
            item["harbor_block"] = {"install": install, "block": block}
        elif (note := _text(event.get("description")).split("\n", 1)[0]) and ics.BLOCK_URL in note:
            # Written by Harbor on a Mac, which marks the notes: Day's own there, never a meeting here.
            item["harbor_block"] = {"install": None, "block": note.split(ics.BLOCK_URL, 1)[1][:400]}
        return item

    def _source_id(self, event_id: str, holidays: bool = False) -> str:
        return C._prefix(self.label) + (C.HOLIDAY_MARK if holidays else "") + C._clean(event_id, 1024)

    async def read(self, start: float, end: float) -> Snapshot:
        started = time.time()

        async def work(http: httpx.AsyncClient) -> Snapshot:
            infos = await self._calendars(http)
            held = self._held
            if (held and held.window == (start, end) and 0 <= started - held.started < REUSE_S
                    and infos == held.snapshot.calendars and await self._quiet(http, infos, held)):
                return held.snapshot
            self._held = None
            snapshot, whole = await self._read_all(http, infos, start, end)
            # A calendar that failed is asked again next time, not in half an hour.
            if whole and G.still_connected():
                self._held = _Held((start, end), started, snapshot)
            return snapshot

        try:
            snapshot = await self._reading(work)
        except ProviderError as exc:
            if exc.kind != NOT_CONNECTED:
                C.record_error(self.label, str(exc))
            raise
        C.record_read(self.label, len(snapshot.items))
        if snapshot.items:
            C.note_read()
        return Snapshot([dict(item) for item in snapshot.items], list(snapshot.calendars),
                        list(snapshot.missing))

    async def _quiet(self, http: httpx.AsyncClient, infos: list[CalendarInfo], held: _Held) -> bool:
        """Whether Google reports no change on any calendar since the held read. Asked without
        the window: an event moved out of it would not match, and would stay on show."""
        since = C._rfc3339(held.started - OVERLAP_S)
        for info in infos[:MAX_CALENDARS]:
            try:
                data = await C._get(http, self.label, f"calendars/{C._quote(info.id)}/events",
                                    {"updatedMin": since, "showDeleted": "true", "maxResults": "1"})
                # A page can be empty with more to follow.
                if data.get("items") or data.get("nextPageToken"):
                    return False
            except _READ_FAILURES:
                return False        # the full read meets the same problem and reports it
        return True

    async def _read_all(self, http: httpx.AsyncClient, infos: list[CalendarInfo],
                        start: float, end: float) -> tuple[Snapshot, bool]:
        """(what was read, whether every calendar answered)."""
        gate = asyncio.Semaphore(READS_AT_ONCE)

        async def one(info: CalendarInfo) -> tuple[list[dict], bool]:
            async with gate:
                events, capped = await C.list_events(http, self.label, info.id, start, end, MAX_EVENTS)
                return [item for e in events if (item := self._item(e, info))], capped

        asked, beyond = infos[:MAX_CALENDARS], infos[MAX_CALENDARS:]
        results = await asyncio.gather(*(one(info) for info in asked), return_exceptions=True)
        failures = [r for r in results if isinstance(r, BaseException)]
        for exc in failures:
            # These are about the account, not one calendar.
            if (not isinstance(exc, _READ_FAILURES) or not G.still_connected()
                    or isinstance(exc, (C.CalendarScopeLost, C.CalendarSignInRejected))
                    or (G.connected_accounts().get(self.label) or {}).get("auth_expired")):
                raise exc
        if failures and len(failures) == len(results):
            raise failures[0]
        snapshot = Snapshot(calendars=infos)
        seen: set[tuple] = set()
        rows: set[tuple] = set()
        where: dict[str, str] = {}
        for info, result in zip(asked, results):
            if isinstance(result, BaseException):
                snapshot.missing.append(info.name)
                continue
            items, capped = result
            if capped:
                snapshot.missing.append(info.name)
            for item in items:
                key, row = C.same_meeting_key(item), (item["source_id"], item["when_ts"])
                if key in seen or row in rows:
                    continue
                seen.add(key)
                rows.add(row)
                where.setdefault(item["source_id"], info.id)
                snapshot.items.append(item)
        snapshot.missing += [info.name for info in beyond]
        self._where = where
        return snapshot, not failures

    # --- one exact event ---------------------------------------------------------

    async def _event(self, http: httpx.AsyncClient, info: CalendarInfo, ident: str) -> dict | None:
        try:
            event = await C._get(http, self.label,
                                 f"calendars/{C._quote(info.id)}/events/{C._quote(ident)}", {})
        except C.CalendarNotFound:
            return None
        if not isinstance(event, dict) or not event.get("id"):
            raise ValueError("not an event")
        return event

    async def _live(self, http: httpx.AsyncClient, info: CalendarInfo, ident: str,
                    start: float | None, known: list | None = None) -> tuple[str, Found] | None:
        """(source_id, the event `ident` as it is now). For a repeating event: its occurrence
        at `start`, or its first one when `start` is None. `known` gets the calendar when it
        knows the event, also one that was deleted."""
        event = await self._event(http, info, ident)
        if event is None:
            return None
        if known is not None:
            known.append(info)
        if event.get("status") == "cancelled":
            return None
        if event.get("recurrence"):
            if start is None:
                start = C._ts(_part(event, "start"))
            event = await self._occurrence(http, info, ident, start) if start is not None else None
            if event is None:
                return None
        item = self._item(event, info)
        if item is None or (start is not None and not abs(item["when_ts"] - start) < 1):
            return None
        begins, ends = _part(event, "start"), _part(event, "end")
        people = (a for a in event.get("attendees") or [] if isinstance(a, dict))
        facts = Facts(
            title=item["title"], start=item["when_ts"],
            end=item["end_ts"] if item["end_ts"] is not None else item["when_ts"],
            all_day=item["all_day"], calendar_id=info.id,
            time_zone=_text(begins.get("timeZone")) or "floating",
            notes=_text(event.get("description")),
            url=_text(_part(event, "source").get("url")) or "<none>",
            location=_text(event.get("location")),
            attendees=tuple(sorted(str(a.get("email") or a.get("id") or a.get("displayName") or "").casefold()
                                   for a in people)),
            alarms=_alarms(event),
            availability=_text(event.get("transparency")) or "opaque")     # Google leaves the default out
        return item["source_id"], Found(
            facts=facts, writable=item["calendar_writable"], invitees=item["invitee_count"] or 0,
            organizer_is_user=item["organizer_is_user"], recurring=bool(event.get("recurringEventId")),
            handle=_Handle(info.id, str(event["id"]), _text(event.get("etag")),
                           _text(begins.get("timeZone")), _text(ends.get("timeZone"))))

    async def _occurrence(self, http: httpx.AsyncClient, info: CalendarInfo, ident: str,
                          start: float) -> dict | None:
        # An all-day occurrence is placed by the calendar's own zone, which can be
        # more than a day away from this computer's.
        midnight = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0)
        pad = 26 * 3600 if abs(midnight.timestamp() - start) < 1 else 1
        params = {"timeMin": C._rfc3339(start - pad), "timeMax": C._rfc3339(start + pad + 1),
                  "showDeleted": "false", "maxResults": "250"}
        hits: list[dict] = []
        for _ in range(MAX_PAGES):
            try:
                data = await C._get(
                    http, self.label,
                    f"calendars/{C._quote(info.id)}/events/{C._quote(ident)}/instances", params)
            except C.CalendarNotFound:
                return None
            hits += [e for e in data.get("items") or [] if isinstance(e, dict) and e.get("id")
                     and e.get("status") != "cancelled"
                     and (at := C._ts(_part(e, "start"))) is not None and abs(at - start) < 1]
            if not data.get("nextPageToken"):
                break
            params["pageToken"] = data["nextPageToken"]
        else:
            raise ProviderError("Google Calendar sent too many dates for that event to tell which one is meant")
        if len(hits) > 1:
            raise ProviderError("Two dates of that repeating event start at the same time, "
                                "so Harbor can't tell which one is meant")
        return hits[0] if hits else None

    async def find(self, source_id: str, start: float) -> Found | None:
        if not self.owns(source_id):
            return None
        ident = source_id[len(C._prefix(self.label)):].removeprefix(C.HOLIDAY_MARK)

        async def work(http: httpx.AsyncClient) -> Found | None:
            came_from, known = self._where.get(source_id), []
            listed = [info for info in await self._calendars(http) if came_from in (None, info.id)]
            for info in listed:
                if hit := await self._live(http, info, ident, start, known):
                    self._where[source_id] = info.id
                    return hit[1]
            # A calendar the account no longer lists says nothing about its events.
            if came_from is not None and not listed:
                raise ProviderError("That event's calendar isn't in this account any more")
            if came_from is None and not known:
                raise ProviderError("None of this account's calendars know that event")
            return None

        return await self._reading(work)

    async def find_uid(self, calendar_id: str, uid: str) -> tuple[str, Found] | None:
        async def work(http: httpx.AsyncClient) -> tuple[str, Found] | None:
            info = next((i for i in await self._calendars(http) if i.id == calendar_id), None)
            if info is None:
                raise ProviderError(NO_CALENDAR)
            # By its own id first: a list can trail a change just made.
            hit = await self._live(http, info, event_id(uid), None)
            params = {"privateExtendedProperty": f"harborActionId={uid}", "showDeleted": "false",
                      "maxResults": "50"}
            for _ in range(MAX_PAGES):
                if hit:
                    break
                data = await C._get(http, self.label, f"calendars/{C._quote(info.id)}/events", params)
                for event in data.get("items") or []:
                    if isinstance(event, dict) and event.get("id") and not hit:
                        hit = await self._live(http, info, str(event["id"]), None)
                if not data.get("nextPageToken"):
                    break
                params["pageToken"] = data["nextPageToken"]
            else:
                raise ProviderError("Google Calendar sent too many events to tell whether that one is there")
            if hit:
                self._where[hit[0]] = info.id
            return hit

        return await self._reading(work)

    # --- changing ------------------------------------------------------------------

    async def _write(self, method: str, path: str, *, nothing: str, params: dict,
                     body: dict | None = None, etag: str = "", refusals: dict[int, str],
                     taken: str = "") -> dict | None:
        """Send one change. `nothing` ends the sentence of a refusal ("nothing was moved").
        `taken` is for a create: a 409 then means that its id is already there."""
        account = self.label
        if account not in G.connected_accounts():
            raise NotWritten(f"{DISCONNECTED}; {nothing}")
        if not can_write(account):
            raise NotWritten(RECONNECT_TO_WRITE)
        self._held = None        # whatever happens now, the next read asks for everything
        try:
            with G.bound_account(account):
                async with httpx.AsyncClient(timeout=WRITE_TIMEOUT_S, transport=_transport) as http:
                    response = await self._send(http, method, path, params, body, etag, nothing)
        except G.GmailError:
            # Only bound_account raises this here: _send turns its own into NotWritten.
            raise NotWritten(f"{DISCONNECTED}; {nothing}") from None
        status = response.status_code
        if 200 <= status < 300:
            if method == "DELETE":
                return None
            try:
                answer = response.json()
            except ValueError:
                answer = None
            if not isinstance(answer, dict) or not isinstance(answer.get("id"), str) or not answer["id"]:
                raise WriteUnknown(UNKNOWN)
            return answer
        if not 400 <= status < 500 or status == 408:
            raise WriteUnknown(UNKNOWN)
        if status == 409 and taken:
            raise AlreadyThere(taken)
        if status in refusals:
            raise TurnedDown(refusals[status])
        if status == 401:
            raise TurnedDown(SIGN_IN_AGAIN)
        if status == 429:
            raise TurnedDown(f"Google Calendar is busy right now; {nothing}. Try again in a minute")
        if status == 403 and C._scope_lost(response):
            raise TurnedDown(RECONNECT_TO_WRITE)
        raise TurnedDown(f"{C._api_error(response)}; {nothing}")

    async def _send(self, http: httpx.AsyncClient, method: str, path: str, params: dict,
                    body: dict | None, etag: str, nothing: str) -> httpx.Response:
        account = self.label
        for last in (False, True):
            try:
                token = await G.access_token(http)
            except Exception as exc:  # noqa: BLE001 — the change itself hasn't been sent
                raise NotWritten(f"{_read_error(account, exc)}; {nothing}") from None
            if not G.still_connected():
                raise NotWritten(f"{DISCONNECTED}; {nothing}")
            headers = {"Authorization": f"Bearer {token}"}
            if etag:
                headers["If-Match"] = etag
            executors.begin()
            try:
                response = await http.request(method, f"{C.API}/{path}", params=params, json=body,
                                              headers=headers)
            except _NEVER_SENT:
                raise NotWritten(f"Google Calendar could not be reached; {nothing}") from None
            except Exception:  # noqa: BLE001 — it may have arrived
                raise WriteUnknown(UNKNOWN) from None
            if response.status_code != 401 or last:
                return response
            if (G._access.get(account) or {}).get("token") == token:
                G._access.pop(account, None)
        raise AssertionError("unreachable")

    async def create(self, calendar_id: str, event: NewEvent) -> str:
        nothing = "nothing was added"
        if not can_write(self.label):
            raise NotWritten(RECONNECT_TO_WRITE if self.label in G.connected_accounts()
                             else f"{DISCONNECTED}; {nothing}")
        already = "Google Calendar already has this event; nothing was added"
        try:
            if await self.find_uid(calendar_id, event.uid):
                raise AlreadyThere(already)
        except ProviderError as exc:
            raise NotWritten(f"{exc}; {nothing}") from None
        private = {"harborActionId": event.uid}
        if event.block:
            private["harborInstall"], private["harborBlock"] = event.block
        if event.all_day:
            try:
                day = date.fromisoformat(event.date)
            except ValueError:
                raise NotWritten(f"That event has no date Harbor can use; {nothing}") from None
            times = {"start": {"date": day.isoformat()},
                     "end": {"date": (day + timedelta(days=1)).isoformat()}}     # the day after the last one
        else:
            times = {"start": _stamp(event.start, event.time_zone), "end": _stamp(event.end, event.time_zone)}
        body = {"id": event_id(event.uid), "summary": event.title, **times,
                "extendedProperties": {"private": private}}
        if event.location:
            body["location"] = event.location
        if event.notes:
            body["description"] = event.notes
        answer = await self._write("POST", f"calendars/{C._quote(calendar_id)}/events", nothing=nothing,
                                   params={"sendUpdates": "none"}, body=body, taken=already,
                                   refusals={404: f"{NO_CALENDAR}; {nothing}"})
        source_id = self._source_id(answer["id"])
        self._where[source_id] = calendar_id
        return source_id

    async def _change(self, method: str, found: Found, verb: str, body: dict | None = None) -> None:
        handle, nothing = found.handle, f"nothing was {verb}"
        if not isinstance(handle, _Handle) or not handle.etag:
            raise NotWritten(f"Google Calendar didn't say which version of that event this is; {nothing}")
        gone = f"That event is already gone from your calendar; {nothing}"
        await self._write(
            method, f"calendars/{C._quote(handle.calendar_id)}/events/{C._quote(handle.event_id)}",
            nothing=nothing, params={"sendUpdates": "all"}, body=body, etag=handle.etag,
            refusals={404: gone, 410: gone,
                      412: f"That event changed since Harbor last read your calendar; {nothing}"})

    async def move(self, found: Found, start: float, end: float, title: str | None = None) -> None:
        if found.facts.all_day:
            raise NotWritten("Harbor doesn't move all-day events; nothing was moved")
        handle = found.handle
        body = {"start": _stamp(start, getattr(handle, "start_zone", "")),
                "end": _stamp(end, getattr(handle, "end_zone", ""))}
        if title is not None:
            body["summary"] = title
        await self._change("PATCH", found, "moved", body)

    async def remove(self, found: Found) -> None:
        await self._change("DELETE", found, "removed")
