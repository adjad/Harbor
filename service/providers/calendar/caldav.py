"""A CalDAV account (RFC 4791): Nextcloud, Fastmail, iCloud, Radicale, Baikal and others.

Rules:
- The password goes only to the address the person typed, or over https to a host of the
  same organisation. Every address a server hands back (a redirect, an href) is checked
  before it is used, and redirects are followed here, never by the HTTP library.
- A change is sent once, and only against the exact version that was read (If-Match). What
  can't be guarded that way is refused.
- Nothing from a server reaches a log, and no error names more than the server's host.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, unquote
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

import httpx

from service.linux import executors
from service.providers.calendar import ical, ics, recurrence
from service.providers.calendar.base import (
    AlreadyThere, AUTH_FAILED, UNREACHABLE, CalendarInfo, CalendarProvider, Found, NewEvent, NotWritten, ProviderError,
    Snapshot, TurnedDown, WriteUnknown, account_key,
)
from service.providers.calendar.ics import DAY, MAX_EVENTS, Refused, read_body, safe_url, tls, unlogged

_D, _C, _CS, _A = "{DAV:}", "{urn:ietf:params:xml:ns:caldav}", "{http://calendarserver.org/ns/}", "{http://apple.com/ns/ical/}"
_NS = ('xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:CS="http://calendarserver.org/ns/" '
       'xmlns:A="http://apple.com/ns/ical/"')
_MAX_XML = 48 * 1024 * 1024
_READ_SECONDS = 60
_WRITE_SECONDS = 45
# Read past the window on both sides, so the window can move on while a calendar is unchanged.
_PAD = 3 * DAY

_PRESETS = {"fastmail.com": "https://caldav.fastmail.com/dav/", "icloud.com": "https://caldav.icloud.com/",
            "me.com": "https://caldav.icloud.com/", "mac.com": "https://caldav.icloud.com/"}

# Providers that spread one account over several hosts, all of them their own.
_PROVIDERS = ("icloud.com", "fastmail.com")

_CHANGED = "That event changed since Harbor last read your calendar; nothing was changed"
_UNKNOWN = "The calendar server didn't confirm the change, so it may or may not have been made"
_UNGUARDED = "This calendar server can't protect an event from being overwritten, so nothing was changed"

# Names under which strangers rent a name of their own, so a host there isn't the same owner's.
_SHARED = {"duckdns.org", "dyndns.org", "ddns.net", "no-ip.org", "no-ip.com", "hopto.org", "zapto.org", "myftp.org",
           "nsupdate.info", "dedyn.io", "freeddns.org", "dynu.net", "mooo.com", "myfritz.net", "synology.me",
           "myqnapcloud.com", "goip.de", "spdns.de", "selfhost.eu", "github.io", "gitlab.io", "pages.dev", "workers.dev",
           "netlify.app", "vercel.app", "herokuapp.com", "azurewebsites.net", "cloudfront.net", "amazonaws.com",
           "web.app", "firebaseapp.com", "appspot.com", "run.app", "fly.dev", "onrender.com", "ngrok.io",
           "ngrok.app", "ngrok-free.app", "trycloudflare.com", "ts.net", "hidrive.com", "your-server.de",
           "your-storageshare.de", "uber.space", "pythonanywhere.com"}


def _trusted(host: str, typed: str) -> bool:
    """Whether the password may follow the server there: the host that was typed, a name under
    it, or another host of the same known provider. Anything else could be a stranger's."""
    host, typed = host.casefold().rstrip("."), typed.casefold().rstrip(".")
    if host == typed or ("." in typed and typed not in _SHARED and host.endswith("." + typed)):
        return True
    return any(typed.endswith("." + name) and host.endswith("." + name) for name in _PROVIDERS)


def _port(url: httpx.URL) -> int:
    return url.port or {"https": 443, "http": 80}.get(url.scheme, 0)


# XML ------------------------------------------------------------------------------------

class _NoDoctype(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise Refused                            # before any entity in it is read


def _xml(body: bytes) -> ET.Element:
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise Refused
    try:
        return ET.fromstring(body, parser=ET.XMLParser(target=_NoDoctype()))
    except (ET.ParseError, ValueError, LookupError):
        raise Refused from None


@dataclass
class _Item:
    """One response of a multistatus: its href and the properties that were there."""
    href: str
    status: int
    props: dict[str, ET.Element]

    def text(self, name: str) -> str:
        element = self.props.get(name)
        return (element.text or "").strip() if element is not None else ""

    def hrefs(self, name: str) -> list[str]:
        element = self.props.get(name)
        return [] if element is None else [text for child in element.iter(_D + "href")
                                           if (text := (child.text or "").strip())]


def _status(text: str | None) -> int:
    match = re.search(r"\b(\d{3})\b", text or "")
    return int(match.group(1)) if match else 0


def _multistatus(body: bytes) -> list[_Item]:
    root = _xml(body)
    if root.tag != _D + "multistatus":
        raise Refused
    out = []
    for response in root.findall(_D + "response"):
        props = {}
        for block in response.findall(_D + "propstat"):
            holder = block.find(_D + "prop")
            if holder is not None and _status(block.findtext(_D + "status")) == 200:
                props.update({element.tag: element for element in holder})
        out.append(_Item((response.findtext(_D + "href") or "").strip(),
                         _status(response.findtext(_D + "status")) or 200, props))
    return out


def _prop(*names: str) -> bytes:
    return (f'<?xml version="1.0" encoding="utf-8"?><D:propfind {_NS}><D:prop>'
            + "".join(f"<{name}/>" for name in names) + "</D:prop></D:propfind>").encode()


# Talking to the server --------------------------------------------------------------------

Password = Callable[[], Awaitable[str]]


class _Dav:
    """One signed-in connection. `origin` is the address the person typed."""

    def __init__(self, origin: str | httpx.URL, username: str, password: Password, *, allow_http: bool = False,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._allow_http = allow_http
        self.origin = safe_url(origin, allow_http=allow_http)
        self._username, self._password = username, password
        # Over https the password can be sent at once. Over http the server is asked first,
        # since it may accept a proof (Digest) in place of the password itself.
        self._scheme = "basic" if self.origin.scheme == "https" else ""
        self._digest: httpx.DigestAuth | None = None
        self._digest_for = ""
        self._client = httpx.AsyncClient(
            transport=transport or httpx.AsyncHTTPTransport(
                retries=0, verify=tls(), limits=httpx.Limits(max_connections=4, keepalive_expiry=5)),
            follow_redirects=False, trust_env=False, timeout=httpx.Timeout(25, connect=10),
            headers={"User-Agent": "Harbor", "Accept-Encoding": "identity"})

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def host(self) -> str:
        return self.origin.host

    def resolve(self, href: str, base: httpx.URL | None = None) -> httpx.URL:
        """An address the server named, once it is one the password may go to."""
        try:
            url = httpx.URL(base or self.origin).join(href)
        except (httpx.InvalidURL, ValueError, TypeError):
            raise Refused from None
        url = safe_url(url, allow_http=True)
        same = (url.scheme, url.host, _port(url)) == (self.origin.scheme, self.origin.host, _port(self.origin))
        if not same and not (url.scheme == "https" and _trusted(url.host, self.origin.host)):
            raise Refused
        return url

    async def _auth(self) -> httpx.Auth | None:
        if not self._scheme:
            return None
        password = await self._password()
        if not password:
            raise ProviderError(f"Harbor has no password for {self.host}. Sign in again.", AUTH_FAILED)
        if self._scheme == "basic":
            return httpx.BasicAuth(self._username.encode(), password.encode())
        if self._digest is None or self._digest_for != password:
            self._digest, self._digest_for = httpx.DigestAuth(self._username.encode(), password.encode()), password
        return self._digest

    def _choose(self, response: httpx.Response) -> bool:
        """Switch to a way of signing in the server offers. False when there is no other."""
        # The first challenge of each header: the only one httpx answers.
        offered = {header.strip().split(" ", 1)[0].casefold()
                   for header in response.headers.get_list("www-authenticate")}
        for scheme in ("digest", "basic") if self.origin.scheme == "http" else ("basic", "digest"):
            if scheme in offered and scheme != self._scheme and not (self._scheme and scheme == "basic"):
                self._scheme = scheme
                return True
        return False

    async def send(self, method: str, url: httpx.URL, *, body: bytes = b"", headers: dict[str, str] | None = None,
                   limit: int | None = _MAX_XML,
                   begin: Callable[[], None] | None = None) -> tuple[int, httpx.Headers, bytes]:
        """One request, no redirects; no body is read when `limit` is None. A request the
        server turned away for want of a sign-in is sent again with one: it did nothing
        the first time. `begin` is called right before anything is sent, after the wait for
        the password."""
        url = self.resolve(str(url))
        while True:
            # A session cookie would go to a second host, and some servers then want a token.
            self._client.cookies.clear()
            request = self._client.build_request(method, url, content=body, headers=headers)
            auth = await self._auth()
            if begin is not None:
                begin()
            with unlogged():
                response = await self._client.send(request, auth=auth, stream=True)
            try:
                if response.status_code == 401 and self._choose(response):
                    continue
                return (response.status_code, response.headers,
                        b"" if limit is None else await read_body(response, limit))
            finally:
                await response.aclose()

    # Reads ----------------------------------------------------------------------------

    def _unreachable(self) -> ProviderError:
        return ProviderError(f"Harbor couldn't reach {self.host}.", UNREACHABLE)

    def failure(self, status: int) -> ProviderError:
        if status in (401, 403):
            return ProviderError(f"{self.host} didn't accept the sign-in. Check the user name and password. "
                                 "Some services need an app password.", AUTH_FAILED)
        if status >= 500 or status == 429:
            return ProviderError(f"{self.host} is having trouble answering. Harbor will try again.", UNREACHABLE)
        return ProviderError(f"{self.host} didn't answer like a calendar server.", UNREACHABLE)

    async def fetch(self, method: str, url: httpx.URL, *, body: bytes = b"", depth: str = "",
                    limit: int = _MAX_XML) -> tuple[int, httpx.Headers, bytes, httpx.URL]:
        """A read, redirects followed. Raises ProviderError; any status comes back."""
        headers = {"Content-Type": "application/xml; charset=utf-8"} if body else {}
        if depth:
            headers["Depth"] = depth
        try:
            async with asyncio.timeout(_READ_SECONDS):
                for _ in range(6):
                    status, reply, data = await self.send(method, url, body=body, headers=headers, limit=limit)
                    if status not in (301, 302, 303, 307, 308):
                        return status, reply, data, url
                    where = reply.get("location", "")
                    try:
                        url = self.resolve(where, url)
                    except Refused:
                        other = _host_of(where, url)
                        raise ProviderError(
                            f"{self.host} sent Harbor on to {other or 'another address'}, so nothing was sent there. "
                            "If that is your calendar server, enter its address instead.", UNREACHABLE) from None
            raise self.failure(0)
        except Refused:
            raise ProviderError(f"{self.host} gave an answer Harbor won't read.", UNREACHABLE) from None
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, OSError):
            raise self._unreachable() from None

    async def multistatus(self, method: str, url: httpx.URL, body: bytes, depth: str) -> tuple[list[_Item], httpx.URL]:
        status, _, data, url = await self.fetch(method, url, body=body, depth=depth)
        if status != 207:
            raise _Status(status, self.failure(status))
        try:
            return await asyncio.to_thread(_multistatus, data), url
        except Refused:
            raise ProviderError(f"{self.host} gave an answer Harbor won't read.", UNREACHABLE) from None

    # Writes ---------------------------------------------------------------------------

    async def write(self, method: str, url: httpx.URL, headers: dict[str, str], body: bytes = b"", *,
                    changed: str = _CHANGED, taken: str = "") -> None:
        """Sent once. Returns when the server says it is done; else NotWritten or WriteUnknown.
        `taken` is for a create: a 412 then means that its uid is already there."""
        refused = "The calendar server refused the change; nothing was changed"
        executors.start()        # outside an action this is a mistake in Harbor, not an unknown outcome
        try:
            async with asyncio.timeout(_WRITE_SECONDS):
                status, _, _ = await self.send(method, url, body=body, headers=headers, limit=None,
                                               begin=executors.begin)
        except (executors.NotAttempted, executors.NotNow):       # begin() refused: nothing was sent
            raise
        except ProviderError as exc:             # no password: nothing was sent
            raise NotWritten(str(exc)) from None
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol):
            raise NotWritten(f"Harbor couldn't reach {self.host}; nothing was changed") from None
        except Exception:   # noqa: BLE001 - this limit ran out, or anything else
            # give_up() is True only when nothing was sent, and then nothing can be any more.
            if executors.start().give_up():
                raise NotWritten(f"Harbor couldn't sign in to {self.host}; nothing was changed") from None
            raise WriteUnknown(_UNKNOWN) from None       # the request may have arrived
        if status in (200, 201, 204):
            return
        if status == 412:
            raise AlreadyThere(taken) if taken else TurnedDown(changed)
        # Each of these says the server didn't do it. A 302 or 303 can follow a change that was made.
        if status in (301, 307, 308, 401, 403, 404, 405, 409, 413, 415, 507):
            raise TurnedDown(refused)
        raise WriteUnknown(_UNKNOWN)


class _Status(ProviderError):
    """A ProviderError that remembers the HTTP status behind it."""

    def __init__(self, status: int, error: ProviderError) -> None:
        super().__init__(str(error), error.kind)
        self.status = status


def _host_of(location: str, base: httpx.URL) -> str:
    try:
        return re.sub(r"[^A-Za-z0-9.:-]", "", base.join(location).host)[:100]
    except (httpx.InvalidURL, ValueError, TypeError):
        return ""


def strong_etag(text: str | None) -> str:
    """An ETag If-Match can use, or "". A weak one only says the versions are alike."""
    text = (text or "").strip()
    if not text or text.startswith(("W/", "w/")) or re.search(r"[\x00-\x20\x7f]", text) or text == "*":
        return ""
    # Some servers leave the quotes off in XML.
    return text if text.startswith('"') else f'"{text}"'


# Finding an account ------------------------------------------------------------------------

def _candidates(address: str, allow_http: bool) -> list[httpx.URL]:
    address = address.strip()
    if re.fullmatch(r"[^@\s/:]+@[^@\s/:]+", address):
        domain = address.rsplit("@", 1)[1].casefold()
        return [safe_url(_PRESETS.get(domain) or f"https://{domain}/.well-known/caldav")]
    if "://" not in address:
        address = "https://" + address
    given = safe_url(address, allow_http=allow_http)
    return list(dict.fromkeys([given, given.copy_with(path="/.well-known/caldav", query=None)]))


async def discover(address: str, username: str, password: str, *, allow_http: bool = False,
                   transport: httpx.AsyncBaseTransport | None = None) -> tuple[dict, list[CalendarInfo]]:
    """Sign in and find the calendars. `address` is a server address or an email address.
    Returns the account to keep (never the password) and its calendars."""
    username = username.strip() or (address.strip() if "@" in address and "/" not in address else "")
    try:
        candidates = _candidates(address, allow_http)
    except Refused:
        raise ProviderError("That address isn't a secure one. Use an address that starts with https://.",
                            UNREACHABLE) from None

    async def secret() -> str:
        return password

    last: ProviderError | None = None
    dav = _Dav(candidates[0], username, secret, allow_http=allow_http, transport=transport)
    try:
        for candidate in candidates:
            try:
                found = await _look(dav, candidate)
            except _Status as exc:
                if exc.status == 401:
                    raise
                last = last or exc
                continue
            except ProviderError as exc:
                last = exc
                continue
            if found:
                break
        else:
            raise last or ProviderError(f"Harbor didn't find a calendar account at {dav.host}.", UNREACHABLE)
        principal, home, addresses = found
        email = next((name for name in (username, *addresses) if re.fullmatch(r"[^@\s]+@[^@\s]+", name)), "")
        account = {
            "kind": "caldav", "key": account_key("caldav", f"{username}@{dav.host}"),
            "label": email or f"{username} at {dav.host}", "url": str(dav.origin.copy_with(query=None)),
            "username": username, "principal": principal, "calendars_home": home, "addresses": addresses,
            "allow_http": allow_http}
        return account, [entry.info for entry in await _collections(dav, dav.resolve(home)) if "VEVENT" in entry.kinds]
    except Refused:
        raise ProviderError(f"{dav.host} gave an answer Harbor won't read.", UNREACHABLE) from None
    finally:
        await dav.close()


async def _look(dav: _Dav, url: httpx.URL) -> tuple[str, str, list[str]] | None:
    """(principal, calendar home, the person's addresses) from one starting address."""
    wanted = _prop("D:current-user-principal", "D:resourcetype", "C:calendar-home-set", "C:calendar-user-address-set")
    items, url = await dav.multistatus("PROPFIND", url, wanted, "0")
    if not items:
        return None
    here, principal = items[0], ""
    holder = here.props.get(_D + "current-user-principal")
    if holder is not None and holder.find(_D + "unauthenticated") is not None:
        raise _Status(401, dav.failure(401))
    if hrefs := here.hrefs(_D + "current-user-principal"):
        principal = str(dav.resolve(hrefs[0], url))
        if not here.hrefs(_C + "calendar-home-set"):
            items, url = await dav.multistatus("PROPFIND", httpx.URL(principal), wanted, "0")
            here = items[0] if items else here
    homes = here.hrefs(_C + "calendar-home-set")
    if not homes:
        return None
    return principal or str(url), str(dav.resolve(homes[0], url)), _addresses(here)


def _addresses(item: _Item) -> list[str]:
    """Mail addresses only: an href to the principal names nobody on an event."""
    return sorted({text[7:].casefold() for text in item.hrefs(_C + "calendar-user-address-set")
                   if text.casefold().startswith("mailto:") and "@" in text})


@dataclass(frozen=True)
class _Collection:
    url: httpx.URL
    info: CalendarInfo
    kinds: frozenset[str]                        # VEVENT, VTODO
    tag: str                                     # changes whenever anything in it does; "" unknown

    @property
    def key(self) -> str:
        return _calendar_key(self.url)


def _calendar_key(url: httpx.URL) -> str:
    return hashlib.sha256(unquote(url.path).rstrip("/").encode()).hexdigest()[:10]


async def _collections(dav: _Dav, home: httpx.URL) -> list[_Collection]:
    items, home = await dav.multistatus("PROPFIND", home, _prop(
        "D:resourcetype", "D:displayname", "D:current-user-privilege-set", "D:sync-token", "CS:getctag",
        "A:calendar-color", "C:supported-calendar-component-set"), "1")
    out = []
    for item in items:
        kind = item.props.get(_D + "resourcetype")
        if item.status != 200 or kind is None or kind.find(_C + "calendar") is None:
            continue
        url = dav.resolve(item.href, home)
        if not url.path.endswith("/"):
            url = url.copy_with(path=url.path + "/")
        parts = item.props.get(_C + "supported-calendar-component-set")
        names = {(element.get("name") or "").upper() for element in parts} if parts is not None else set()
        privileges = item.props.get(_D + "current-user-privilege-set")
        # Not saying is not a no: the server still refuses a change it doesn't allow.
        granted = None if privileges is None else {
            element.tag for holder in privileges.findall(_D + "privilege") for element in holder}
        writable = granted is None or bool(granted & {_D + "all", _D + "write"}) or granted >= {
            _D + "write-content", _D + "bind"}
        color = item.text(_A + "calendar-color")
        name = item.text(_D + "displayname") or unquote(url.path.rstrip("/").rsplit("/", 1)[-1])
        out.append(_Collection(
            url, CalendarInfo(id=str(url), name=name[:200], writable=writable,
                              color=color[:7] if re.match(r"#[0-9A-Fa-f]{6}", color) else ""),
            frozenset(names or {"VEVENT", "VTODO"}),
            item.text(_CS + "getctag") or item.text(_D + "sync-token")))
    return out


# The provider ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Resource:
    """One file on the server, as it was read."""
    url: httpx.URL
    etag: str
    data: bytes


@dataclass(frozen=True)
class _Handle:
    resource: _Resource
    uid: str
    start: float
    original: float


@dataclass
class _Cached:
    tag: str
    start: float
    end: float
    calendars: list[ical.Component]
    complete: bool


@dataclass(frozen=True)
class StoredTodo:
    """A to-do as the server holds it. Pass it back to change exactly this version."""
    todo: ical.Todo
    list_id: str
    resource: _Resource


@dataclass(frozen=True)
class TodoPage:
    todos: list[StoredTodo]
    complete: bool                               # False: some to-dos couldn't be read


def _utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _query(kind: str, inner: str) -> bytes:
    return (f'<?xml version="1.0" encoding="utf-8"?><C:calendar-query {_NS}><D:prop><D:getetag/><C:calendar-data/>'
            f'</D:prop><C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="{kind}">{inner}</C:comp-filter>'
            "</C:comp-filter></C:filter></C:calendar-query>").encode()


def _window(start: float, end: float) -> str:
    return f'<C:time-range start="{_utc(start)}" end="{_utc(end)}"/>'


class CalDAVProvider(CalendarProvider):
    kind = "caldav"
    # Whether a server tells the invitees about a change differs from one to the next.
    notifies_invitees = False

    def __init__(self, account: dict, password: Password, *, transport: httpx.AsyncBaseTransport | None = None,
                 now: Callable[[], float] = time.time) -> None:
        self.key = str(account["key"])
        self.label = str(account.get("label") or account["username"])
        try:
            self._dav = _Dav(account["url"], str(account["username"]), password,
                             allow_http=account.get("allow_http") is True, transport=transport)
            self._home = self._dav.resolve(str(account["calendars_home"]))
            self._principal = self._dav.resolve(str(account["principal"])) if account.get("principal") else None
        except Refused:
            raise ProviderError("The saved calendar address can't be used. Connect the account again.",
                                AUTH_FAILED) from None
        self._now = now
        known = account.get("addresses")
        self._addresses = set(known) if isinstance(known, list) else None
        if "@" in str(account["username"]):
            self._mine = {str(account["username"]).casefold()}
        else:
            self._mine = set()
        self._cache: dict[str, _Cached] = {}

    async def close(self) -> None:
        await self._dav.close()

    def owns(self, source_id: str) -> bool:
        return source_id.startswith(f"caldav:{self.key}:")

    def _source_id(self, calendar: _Collection, uid: str) -> str:
        return f"caldav:{self.key}:{calendar.key}:{uid}"

    async def _people(self) -> set[str]:
        """The person's own addresses, asked for once."""
        if self._addresses is None:
            found: list[str] = []
            if self._principal:
                items, _ = await self._dav.multistatus("PROPFIND", self._principal,
                                                       _prop("C:calendar-user-address-set"), "0")
                found = [name for item in items for name in _addresses(item)]
            self._addresses = set(found)
        return self._addresses | self._mine

    async def _list(self) -> list[_Collection]:
        try:
            return await _collections(self._dav, self._home)
        except Refused:
            raise ProviderError(f"{self._dav.host} gave an answer Harbor won't read.", UNREACHABLE) from None

    async def _calendars(self) -> list[_Collection]:
        return [entry for entry in await self._list() if "VEVENT" in entry.kinds]

    async def calendars(self) -> list[CalendarInfo]:
        return [entry.info for entry in await self._calendars()]

    async def _report(self, calendar: _Collection, body: bytes) -> tuple[list[_Resource], bool]:
        """The files that match, and whether that is all of them."""
        items, url = await self._dav.multistatus("REPORT", calendar.url, body, "1")
        out, complete = [], True
        for item in items:
            if item.status in (404, 410):        # deleted while the answer was written
                continue
            data = item.props.get(_C + "calendar-data")
            if data is None or not data.text:
                # A 507 for the calendar itself means the server cut its answer short.
                complete = False
                continue
            try:
                href = self._dav.resolve(item.href, url)
            except Refused:
                complete = False
                continue
            if not _inside(href, url):
                complete = False
                continue
            out.append(_Resource(href, item.text(_D + "getetag"), data.text.encode()))
        return out, complete

    # Reading ---------------------------------------------------------------------------

    async def read(self, start: float, end: float) -> Snapshot:
        mine = await self._people()
        calendars = await self._calendars()
        self._cache = {key: kept for key, kept in self._cache.items() if key in {c.info.id for c in calendars}}
        gate, steps = asyncio.Semaphore(3), recurrence.Steps(recurrence.READ_STEPS)

        async def one(calendar: _Collection) -> tuple[list[dict], bool] | ProviderError:
            async with gate:
                try:
                    return await self._read_calendar(calendar, start, end, mine, steps)
                except ProviderError as exc:
                    return exc

        results = await asyncio.gather(*map(one, calendars))
        failures = [result for result in results if isinstance(result, ProviderError)]
        if failures and (len(failures) == len(results)
                         or any(isinstance(exc, _Status) and exc.status == 401 for exc in failures)):
            raise failures[0]
        snapshot = Snapshot(calendars=[calendar.info for calendar in calendars])
        for calendar, result in zip(calendars, results):
            rows, complete = ([], False) if isinstance(result, ProviderError) else result
            snapshot.items += rows
            if not complete and calendar.info.name not in snapshot.missing:
                snapshot.missing.append(calendar.info.name)
        return snapshot

    async def _read_calendar(self, calendar: _Collection, start: float, end: float,
                             mine: set[str], steps: recurrence.Steps) -> tuple[list[dict], bool]:
        kept = self._cache.get(calendar.info.id)
        if not (kept and calendar.tag and kept.tag == calendar.tag and kept.start <= start and end <= kept.end):
            begin, finish = start - _PAD, end + _PAD
            resources, complete = await self._report(calendar, _query("VEVENT", _window(begin, finish)))

            def parse() -> tuple[list[ical.Component], bool]:
                parsed, whole = [], complete
                for resource in resources:
                    try:
                        parsed.append(ical.parse(resource.data))
                    except ical.ICalError:
                        whole = False
                return parsed, whole

            kept = _Cached(calendar.tag, begin, finish, *await asyncio.to_thread(parse))
            self._cache[calendar.info.id] = kept

        def build() -> tuple[list[dict], bool]:
            found, complete = ics.events(kept.calendars, start, end, MAX_EVENTS, steps)
            rows = (ics.item(event, source_id=self._source_id(calendar, event.uid), calendar=calendar.info,
                             account=self.label, mine=mine) for event in found)
            return [row for row in rows if row], complete and kept.complete

        return await asyncio.to_thread(build)

    # Finding one event --------------------------------------------------------------------

    def _look_in(self, resources: list[_Resource], calendar: _Collection, uid: str, start: float | None,
                 mine: set[str]) -> tuple[Found | None, bool]:
        """(the occurrence, whether every file could be read)."""
        hits, complete, steps = [], True, recurrence.Steps(recurrence.READ_STEPS)
        for resource in resources:
            try:
                parsed = ical.parse(resource.data)
            except ical.ICalError:
                complete = False
                continue
            if not any(part.text("UID").strip() == uid for part in parsed.components("VEVENT")):
                continue
            zones = ical.Zones(parsed, steps)
            try:
                at = start if start is not None else recurrence.span(parsed.components("VEVENT")[0], zones)[0].ts
            except ValueError:
                complete = False
                continue
            found, whole = ics.events([parsed], at - DAY, at + DAY, steps=steps)
            complete = complete and whole
            if event := ics.occurrence_at(found, uid, at):
                who = ics.people(event.occurrence.component, mine)
                hits.append(Found(
                    facts=ics.facts(event, zones, calendar.info.id), writable=calendar.info.writable,
                    invitees=who.others, organizer_is_user=who.organizer_is_user, recurring=event.occurrence.recurring,
                    handle=_Handle(resource, uid, event.occurrence.start, event.occurrence.original.ts)))
        if len(hits) > 1:
            raise ProviderError("That event is on the calendar twice at that time, so Harbor can't tell which one "
                                "is meant.")
        return (hits[0] if hits else None), complete

    async def find(self, source_id: str, start: float) -> Found | None:
        if not self.owns(source_id):
            return None
        calendar_key, _, uid = source_id.removeprefix(f"caldav:{self.key}:").partition(":")
        calendar = next((entry for entry in await self._calendars() if entry.key == calendar_key), None)
        if not uid:
            return None
        if calendar is None:                     # that says nothing about the event
            raise ProviderError("That event's calendar isn't in this account any more.")
        mine = await self._people()
        # By time, not by UID: not every server can search for a UID.
        resources, complete = await self._report(calendar, _query("VEVENT", _window(start - DAY, start + DAY)))
        found, whole = await asyncio.to_thread(self._look_in, resources, calendar, uid, start, mine)
        if found is None and not (complete and whole):
            raise ProviderError(f"Harbor couldn't read all of {calendar.info.name}.")
        return found

    async def _get(self, url: httpx.URL) -> _Resource | None:
        status, headers, data, url = await self._dav.fetch("GET", url, limit=ical.MAX_BYTES)
        if status in (404, 410):
            return None
        if status != 200:
            raise self._dav.failure(status)
        return _Resource(url, headers.get("etag", ""), data)

    async def _by_uid(self, calendar: _Collection, kind: str, uid: str) -> tuple[list[_Resource], bool]:
        """Harbor's own file by its name, else whatever file holds that UID; and whether
        every answer could be read."""
        if resource := await self._get(_file(calendar.url, uid)):
            return [resource], True
        wanted = (f'<C:prop-filter name="UID"><C:text-match collation="i;octet">{xml_escape(uid)}</C:text-match>'
                  "</C:prop-filter>")
        try:
            resources, complete = await self._report(calendar, _query(kind, wanted))
        except _Status as exc:
            if exc.status in (400, 403, 404, 405, 409, 415, 422, 501):
                return [], True                  # it can't search; the name already said no
            raise
        out = []
        for resource in resources:
            try:
                parts = ical.parse(resource.data).components(kind)
            except ical.ICalError:
                complete = False
                continue
            # A server may ignore the filter and send everything.
            if any(part.text("UID").strip() == uid for part in parts):
                out.append(resource)
        return out, complete

    async def find_uid(self, calendar_id: str, uid: str) -> tuple[str, Found] | None:
        calendar = next((entry for entry in await self._calendars() if entry.info.id == calendar_id), None)
        if calendar is None:
            raise ProviderError("That calendar isn't in this account any more.")
        mine = await self._people()
        resources, complete = await self._by_uid(calendar, "VEVENT", uid)
        found, whole = await asyncio.to_thread(self._look_in, resources, calendar, uid, None, mine)
        if found is None and not (complete and whole):
            raise ProviderError(f"Harbor couldn't read all of {calendar.info.name}.")
        return (self._source_id(calendar, uid), found) if found else None

    # Changing ---------------------------------------------------------------------------------

    async def _target(self, list_id: str, kind: str, nothing: str) -> _Collection:
        try:
            collection = next((entry for entry in await self._list()
                               if entry.info.id == list_id and kind in entry.kinds), None)
        except ProviderError as exc:
            raise NotWritten(f"{str(exc).rstrip('.')}; {nothing}") from None
        if collection is None:
            raise NotWritten(f"That calendar isn't in this account any more; {nothing}")
        if not collection.info.writable:
            raise NotWritten(f"That calendar can't be changed from this computer; {nothing}")
        return collection

    async def _add(self, collection: _Collection, kind: str, uid: str, data: bytes) -> _Resource:
        taken = f"That {'to-do' if kind == 'VTODO' else 'event'} is already there; nothing was added"
        try:
            if (await self._by_uid(collection, kind, uid))[0]:
                raise AlreadyThere(taken)
        except ProviderError as exc:
            raise NotWritten(f"{str(exc).rstrip('.')}; nothing was added") from None
        url = _file(collection.url, uid)
        await self._dav.write("PUT", url, {"If-None-Match": "*", "Content-Type": "text/calendar; charset=utf-8"}, data,
                              taken=taken)
        self._cache.pop(collection.info.id, None)
        return _Resource(url, "", data)

    async def create(self, calendar_id: str, event: NewEvent) -> str:
        calendar = await self._target(calendar_id, "VEVENT", "nothing was added")
        notes, url, extra = event.notes, "", {}
        if event.block:
            token = ics.block_token(*event.block)
            url, extra = ics.BLOCK_URL + token, {ics.BLOCK_PROPERTY: token}
            # Three places, because a server may keep only some of them.
            notes = f"{ics.BLOCK_NOTE}{url}" + (f"\n{notes}" if notes else "")
        if event.all_day and not event.date:
            raise NotWritten("That event has no date; nothing was added")
        try:
            data = ical.build_event(
                event.uid, event.title, start=event.start, end=event.end, date_text=event.date if event.all_day else "",
                time_zone=event.time_zone, location=event.location, notes=notes, url=url, extra=extra, now=self._now())
        except (ValueError, OverflowError, OSError):
            raise NotWritten("That event can't be written to a calendar; nothing was added") from None
        await self._add(calendar, "VEVENT", event.uid, data)
        return self._source_id(calendar, event.uid)

    def _open(self, found: Found) -> tuple[_Handle, str, ical.Component, recurrence.Occurrence]:
        """The exact version that was found, ready to edit."""
        handle = found.handle
        if not isinstance(handle, _Handle):
            raise NotWritten("Harbor can't change that event; nothing was changed")
        etag = strong_etag(handle.resource.etag)
        if not etag:
            raise NotWritten(_UNGUARDED)
        calendar = ical.parse(handle.resource.data)
        parts = calendar.components("VEVENT")
        if any(part.text("UID").strip() != handle.uid for part in parts):
            raise NotWritten("That event shares a file with another one, so nothing was changed")
        hits = [item for item in recurrence.expand(parts, ical.Zones(calendar), handle.start - DAY, handle.start + DAY)
                if abs(item.start - handle.start) < 1 and abs(item.original.ts - handle.original) < 1]
        if len(hits) != 1:
            raise NotWritten(_CHANGED)
        return handle, etag, calendar, hits[0]

    async def move(self, found: Found, start: float, end: float, title: str | None = None) -> None:
        if found.facts.all_day:
            raise NotWritten("Harbor doesn't move all-day events; move it in your calendar")

        def edit() -> tuple[_Handle, str, bytes]:
            handle, etag, calendar, occurrence = self._open(found)
            zones = ical.Zones(calendar)
            if not occurrence.begins.known:
                raise NotWritten("That event's time zone isn't one Harbor knows, so nothing was changed")
            part = recurrence.override(calendar, occurrence)
            _retime(part, start, max(start, end), zones)
            if title is not None:
                part.set("SUMMARY", ical.escape(title))
            ical.touch(part, self._now())
            data = calendar.to_bytes()
            # What was written must read back as this move before it is sent anywhere.
            again = ical.parse(data)
            after = recurrence.expand(again.components("VEVENT"), ical.Zones(again), start - DAY, start + DAY)
            if not any(abs(item.start - start) < 1 and abs(item.end - max(start, end)) < 1
                       and abs(item.original.ts - handle.original) < 1 or
                       not item.recurring and abs(item.start - start) < 1 and abs(item.end - max(start, end)) < 1
                       for item in after):
                raise NotWritten("Harbor can't write that change to this event; nothing was changed")
            return handle, etag, data

        handle, etag, data = await self._edited(edit)
        await self._put(handle.resource.url, etag, data, found.facts.calendar_id)

    async def _edited(self, edit: Callable) -> tuple:
        try:
            return await asyncio.to_thread(edit)
        except NotWritten:
            raise
        except (ValueError, OverflowError, OSError) as exc:
            reason = str(exc) if isinstance(exc, (ical.ICalError, recurrence.Unsupported)) else "Harbor can't edit it"
            raise NotWritten(f"{reason}; nothing was changed") from None

    async def _put(self, url: httpx.URL, etag: str, data: bytes, list_id: str, changed: str = _CHANGED) -> None:
        try:
            await self._dav.write("PUT", url, {"If-Match": etag, "Content-Type": "text/calendar; charset=utf-8"}, data,
                                  changed=changed)
        finally:
            self._cache.pop(list_id, None)

    async def remove(self, found: Found) -> None:
        def edit() -> tuple[_Handle, str, bytes]:
            handle, etag, calendar, occurrence = self._open(found)
            if not occurrence.recurring:
                return handle, etag, b""
            recurrence.exclude(calendar, occurrence, self._now())
            if not calendar.components("VEVENT"):
                return handle, etag, b""         # it was the only occurrence the person was sent
            return handle, etag, calendar.to_bytes()

        handle, etag, data = await self._edited(edit)
        if data:
            await self._put(handle.resource.url, etag, data, found.facts.calendar_id)
            return
        try:
            await self._dav.write("DELETE", handle.resource.url, {"If-Match": etag})
        finally:
            self._cache.pop(found.facts.calendar_id, None)

    # To-dos, for the reminders that sync with a task list --------------------------------------

    async def task_lists(self) -> list[CalendarInfo]:
        return [entry.info for entry in await self._list() if "VTODO" in entry.kinds]

    async def read_todos(self, list_id: str, *, include_completed: bool = False) -> TodoPage:
        collection = next((entry for entry in await self._list()
                           if entry.info.id == list_id and "VTODO" in entry.kinds), None)
        if collection is None:
            raise ProviderError("That list isn't in this account any more.")
        # Finished ones pile up for years, so the server is asked to leave them out.
        inner = "" if include_completed else '<C:prop-filter name="COMPLETED"><C:is-not-defined/></C:prop-filter>'
        resources, complete = await self._report(collection, _query("VTODO", inner))
        page = await asyncio.to_thread(_todos, resources, complete, list_id)
        if include_completed:
            return page
        return TodoPage([stored for stored in page.todos if not stored.todo.done], page.complete)

    async def find_todo(self, list_id: str, uid: str) -> StoredTodo | None:
        collection = next((entry for entry in await self._list()
                           if entry.info.id == list_id and "VTODO" in entry.kinds), None)
        if collection is None:
            raise ProviderError("That list isn't in this account any more.")
        page = _todos(*await self._by_uid(collection, "VTODO", uid), list_id)
        hit = next((stored for stored in page.todos if stored.todo.uid == uid), None)
        if hit is None and not page.complete:
            raise ProviderError(f"Harbor couldn't read all of {collection.info.name}.")
        return hit

    async def put_todo(self, list_id: str, uid: str, data: bytes) -> None:
        """Add a to-do made by ical.build_todo. Refused when the uid is already there."""
        await self._add(await self._target(list_id, "VTODO", "nothing was added"), "VTODO", uid, data)

    async def update_todo(self, stored: StoredTodo, edit: Callable[[ical.Component], object]) -> None:
        """Apply `edit` (ical.complete_todo, set_due, rename_todo) to exactly this version."""
        etag = strong_etag(stored.resource.etag)
        if not etag:
            raise NotWritten(_UNGUARDED)

        def change() -> tuple[bytes]:
            calendar = ical.parse(stored.resource.data)
            edit(calendar)
            return (calendar.to_bytes(),)

        (data,) = await self._edited(change)
        await self._put(stored.resource.url, etag, data, stored.list_id, _TODO_CHANGED)

    async def delete_todo(self, stored: StoredTodo) -> None:
        etag = strong_etag(stored.resource.etag)
        if not etag:
            raise NotWritten(_UNGUARDED)
        await self._dav.write("DELETE", stored.resource.url, {"If-Match": etag}, changed=_TODO_CHANGED)


_TODO_CHANGED = "That to-do changed since Harbor last read your list; nothing was changed"


def _todos(resources: list[_Resource], complete: bool, list_id: str) -> TodoPage:
    out, steps = [], recurrence.Steps(recurrence.READ_STEPS)
    for resource in resources:
        try:
            todo = ical.parse_todo(ical.parse(resource.data), steps)
        except ical.ICalError:
            complete = False
            continue
        if todo and todo.uid:
            out.append(StoredTodo(todo, list_id, resource))
        else:
            complete = False
    return TodoPage(out, complete)


def _file(collection: httpx.URL, uid: str) -> httpx.URL:
    return collection.join("./" + quote(uid, safe="@") + ".ics")


def _inside(url: httpx.URL, collection: httpx.URL) -> bool:
    """Whether an href is a file in the calendar it was listed for."""
    path, base = unquote(url.path), unquote(collection.path)
    return (url.host == collection.host and path.startswith(base) and path != base
            and ".." not in path.split("/"))


def _retime(part: ical.Component, start: float, end: float, zones: ical.Zones) -> None:
    """New times on only the lines that hold them, each in the zone it already has."""
    before = recurrence.span(part, zones)
    length = before[1] - before[0].ts
    ical.set_time(part, "DTSTART", start, zones)
    if part.line("DTEND"):
        ical.set_time(part, "DTEND", end, zones)
    elif part.line("DURATION"):
        if abs(end - start - length) >= 1:
            part.set("DURATION", f"PT{round(end - start)}S")
    elif end > start:
        ical.set_time(part, "DTEND", end, zones, like=part.line("DTSTART"))
