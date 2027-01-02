"""CardDAV (Nextcloud, Fastmail, iCloud, Radicale, any server that speaks RFC 6352) over httpx.

Discovery follows /.well-known/carddav, current-user-principal and addressbook-home-set, or
takes the address book's own URL. A read lists the book's etags (or asks for what changed since
its sync token) and fetches only the cards that are new or different, so a book of thousands is
cheap to read again. Edits are a GET of the card, one added line, and a PUT that must match the
version read (If-Match); a new card is a PUT that must not overwrite one (If-None-Match).

The password goes over verified https only (plain http only to this computer), in an
Authorization header built for one request at a time, and only to the origin the person
connected. A redirect, a principal or an href that names another origin is refused and never
sent anything. Everything a server says is bounded and never reaches an error message.
"""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import re
import ssl
import threading
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from urllib.parse import quote, urljoin
from xml.sax.saxutils import escape as xml_escape

import httpx

try:
    import certifi
except ImportError:  # pragma: no cover — bundled in runtime, fallback to system store if absent
    certifi = None

from service.providers.contacts import vcard
from service.providers.contacts.base import (ContactSource, ContactsError, Person, clean_address, clean_phone,
                                             normalize_handle, read_body)

SECRET_SERVICE = "com.harbor.caldav"
MAX_BODY = 32 * 1024 * 1024
MAX_CARD = 1024 * 1024
MAX_REDIRECTS = 5
MAX_BOOKS = 20
MAX_CARDS = 20000
CHUNK = 100

D, C, CS = "{DAV:}", "{urn:ietf:params:xml:ns:carddav}", "{http://calendarserver.org/ns/}"
_NS = ('xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:carddav" '
       'xmlns:cs="http://calendarserver.org/ns/"')
_DISCOVER = (f'<?xml version="1.0" encoding="utf-8"?><d:propfind {_NS}><d:prop><d:resourcetype/><d:displayname/>'
             '<d:current-user-principal/><c:addressbook-home-set/><d:sync-token/><cs:getctag/></d:prop></d:propfind>')
_ETAGS = (f'<?xml version="1.0" encoding="utf-8"?><d:propfind {_NS}><d:prop><d:getetag/><d:resourcetype/>'
          '</d:prop></d:propfind>')
_QUERY = (f'<?xml version="1.0" encoding="utf-8"?><c:addressbook-query {_NS}><d:prop><d:getetag/></d:prop>'
          '<c:filter/></c:addressbook-query>')


def _origin(url: str) -> tuple:
    parsed = httpx.URL(url)
    return parsed.scheme, (parsed.host or "").lower(), parsed.port or (443 if parsed.scheme == "https" else 80)


def _loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def validate_url(url: str) -> str:
    """The address as it will be used, or ContactsError. https always; http only for this computer."""
    try:
        parsed = httpx.URL(str(url or "").strip())
    except (httpx.InvalidURL, ValueError):
        raise ContactsError("That isn't a web address Harbor can use.", "invalid") from None
    host = (parsed.host or "").lower()
    if parsed.scheme not in ("https", "http") or not host or parsed.userinfo or parsed.query or parsed.fragment:
        raise ContactsError("That isn't a web address Harbor can use.", "invalid")
    if parsed.scheme == "http" and not _loopback(host):
        raise ContactsError("Harbor only signs in over a secure connection (https).", "invalid")
    return str(parsed)


def _statuses(code: int, headers) -> ContactsError | None:
    if 200 <= code < 300:
        return None
    if code == 401:
        return ContactsError("The server didn't accept the saved username and password.", "signin_expired")
    if code == 403:
        return ContactsError("The server won't let Harbor do that.", "forbidden")
    if code == 404 or code == 410:
        return ContactsError("Harbor couldn't find that on the server.", "not_found")
    if code == 412:
        return ContactsError("That contact changed on the server. Try again.", "conflict")
    if code == 413 or code == 507:
        return ContactsError("The server says that is too big.", "too_large")
    if code == 429:
        try:
            wait = min(max(float(headers.get("retry-after", "60")), 1.0), 86400.0)
        except ValueError:
            wait = 60.0
        return ContactsError("The server asked Harbor to slow down. It will try again later.", "rate_limited", wait)
    if code in (400, 405, 415, 501):
        return ContactsError("The server doesn't support that.", "unsupported")
    return ContactsError("The contacts server had a problem. Harbor will try again later.", "unreachable")


def _xml(body: bytes) -> ET.Element:
    if b"\x00" in body[:64] or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", body, re.I):
        raise ContactsError("The server's answer wasn't something Harbor will read.", "invalid")
    try:
        return ET.fromstring(body)
    except ET.ParseError:
        raise ContactsError("The server's answer wasn't something Harbor could read.", "invalid") from None


def _responses(root: ET.Element) -> list[dict]:
    """[{href, status (the response's own, 0 if none), props {tag: element}}] from a multistatus."""
    out = []
    for response in root.findall(f"{D}response")[:MAX_CARDS + 1000]:
        href = (response.findtext(f"{D}href") or "").strip()
        own = response.findtext(f"{D}status") or ""
        props: dict[str, ET.Element] = {}
        for stat in response.findall(f"{D}propstat"):
            parts = (stat.findtext(f"{D}status") or "HTTP/1.1 200 OK").split()
            code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 200
            prop = stat.find(f"{D}prop")
            if 200 <= code < 300 and prop is not None:
                for child in prop:
                    props[child.tag] = child
        parts = own.split()
        out.append({"href": href, "status": int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0,
                    "props": props})
    return out


def _is_book(props: dict) -> bool:
    kind = props.get(f"{D}resourcetype")
    return kind is not None and kind.find(f"{C}addressbook") is not None


def _href_of(element: ET.Element | None) -> str:
    return ((element.findtext(f"{D}href") if element is not None else "") or "").strip()


@dataclass
class _Book:
    url: str
    token: str = ""
    ctag: str = ""


@dataclass
class _State:
    token: str = ""
    ctag: str = ""
    etags: dict = field(default_factory=dict)        # card url -> etag
    hrefs: dict = field(default_factory=dict)        # card url -> href as the server wrote it
    people: dict = field(default_factory=dict)       # card url -> [Person]


class CardDavSource(ContactSource):
    """One CardDAV account: every address book it offers, read together."""

    writable = True

    def __init__(self, url: str, username: str, *, title: str = "", transport: httpx.AsyncBaseTransport | None = None):
        self.url = url
        self.username = username
        self.host = (httpx.URL(url).host or "").lower()
        self.id = f"carddav:{username}@{self.host}"
        self.title = title or self.host
        self._transport = transport
        self._books: list[_Book] | None = None
        self._state: dict[str, _State] = {}
        self._guard = threading.Lock()

    # --- plumbing -------------------------------------------------------------------------

    async def _password(self) -> str:
        from service.linux import secrets
        try:
            value = await secrets.aget(SECRET_SERVICE, secrets.account_for("carddav", f"{self.username}@{self.host}"))
        except secrets.SecretsError as exc:
            raise ContactsError(str(exc), "secret_store_locked" if isinstance(exc, secrets.SecretsLocked)
                                else "secret_store_unavailable") from None
        if not value:
            raise ContactsError("The saved password for this contacts account is missing. Connect it again.",
                                "signin_expired")
        return value

    def _tls_context(self) -> ssl.SSLContext:
        """Harbor's bundled CA roots plus this computer's system authorities."""
        cafile = certifi.where() if certifi is not None else None
        ctx = ssl.create_default_context(cafile=cafile)
        if cafile:
            ctx.load_default_certs()
        return ctx

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, timeout=httpx.Timeout(20.0, connect=10.0),
                                 follow_redirects=False, trust_env=False, verify=self._tls_context(),
                                 limits=httpx.Limits(max_connections=2))

    def _same_origin(self, url: str) -> bool:
        try:
            return _origin(url) == _origin(self.url) and not httpx.URL(url).userinfo
        except (httpx.InvalidURL, ValueError):
            return False

    def _resolve(self, base: str, href: str, *, strict: bool = False) -> str:
        """`href` as a full address on the connected server, or '' (ContactsError when `strict`)."""
        try:
            url = urljoin(base, href)
            if href and self._same_origin(url):
                return url
        except ValueError:
            pass
        if strict:
            raise ContactsError("The server pointed Harbor to a different address, so it stopped.", "invalid")
        return ""

    async def _send(self, client, password: str, method: str, url: str, *, body: bytes | str | None = None,
                    depth: str = "", headers: dict | None = None, limit: int = 0):
        """(status, response headers, body bytes, final url). The password is attached here, to a
        request whose origin was just checked against the connected server's, and nowhere else."""
        content = body.encode("utf-8") if isinstance(body, str) else body
        for _ in range(MAX_REDIRECTS + 1):
            if not self._same_origin(url):
                raise ContactsError("The server sent Harbor somewhere else, so it stopped.", "invalid")
            if _origin(url)[0] == "http" and not _loopback(_origin(url)[1]):
                raise ContactsError("Harbor only signs in over a secure connection (https).", "invalid")
            sent = {"Authorization": "Basic " + base64.b64encode(f"{self.username}:{password}".encode()).decode(),
                    "User-Agent": "Harbor", **(headers or {})}
            if depth:
                sent["Depth"] = depth
            if content is not None and "Content-Type" not in sent:
                sent["Content-Type"] = "application/xml; charset=utf-8"
            try:
                async with client.stream(method, url, headers=sent, content=content) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        target = response.headers.get("location", "")
                        url = urljoin(url, target) if target else ""
                        if not url:
                            raise ContactsError("The server sent Harbor somewhere else, so it stopped.", "invalid")
                        continue
                    data = await read_body(response, limit or MAX_BODY) if response.status_code != 204 else b""
                    return response.status_code, response.headers, data, url
            except httpx.HTTPError:
                raise ContactsError("Harbor couldn't reach the contacts server.", "unreachable") from None
        raise ContactsError("The server sent Harbor around in circles, so it stopped.", "invalid")

    async def _multistatus(self, client, password, method, url, body, depth="", ok=(207,)):
        status, headers, data, final = await self._send(client, password, method, url, body=body, depth=depth)
        error = _statuses(status, headers)
        if error:
            raise error
        if status not in ok:
            raise ContactsError("The server's answer wasn't something Harbor could read.", "invalid")
        return _responses(_xml(data)), final, data

    # --- discovery ------------------------------------------------------------------------

    async def _discover(self, client, password: str) -> list[_Book]:
        wanted = [self.url]
        origin = f"{_origin(self.url)[0]}://{httpx.URL(self.url).netloc.decode()}"
        if urljoin(self.url, "/.well-known/carddav") != self.url:
            wanted.append(origin + "/.well-known/carddav")
        for start in wanted:
            try:
                rows, final, _ = await self._multistatus(client, password, "PROPFIND", start, _DISCOVER, "0")
            except ContactsError as exc:
                if exc.kind in ("not_found", "unsupported"):
                    continue
                raise
            if not rows:
                continue
            props = rows[0]["props"]
            if _is_book(props):
                return [self._book(final, props)]
            home = _href_of(props.get(f"{C}addressbook-home-set"))
            if not home:
                principal = _href_of(props.get(f"{D}current-user-principal"))
                if principal:
                    prows, pfinal, _ = await self._multistatus(
                        client, password, "PROPFIND", self._resolve(final, principal, strict=True), _DISCOVER, "0")
                    home = _href_of(prows[0]["props"].get(f"{C}addressbook-home-set")) if prows else ""
                    final = pfinal
            if home:
                home_url = self._resolve(final, home, strict=True)
                brows, bfinal, _ = await self._multistatus(client, password, "PROPFIND", home_url, _DISCOVER, "1")
                books = []
                for row in brows:
                    url = self._resolve(bfinal, row["href"])
                    if url and _is_book(row["props"]) and len(books) < MAX_BOOKS:
                        books.append(self._book(url, row["props"]))
                if books:
                    return books
        raise ContactsError("Harbor couldn't find an address book on that server.", "not_found")

    @staticmethod
    def _book(url: str, props: dict) -> _Book:
        token = props.get(f"{D}sync-token")
        ctag = props.get(f"{CS}getctag")
        return _Book(url if url.endswith("/") else url + "/", (token.text or "").strip() if token is not None else "",
                     (ctag.text or "").strip() if ctag is not None else "")

    async def _books_now(self, client, password: str) -> list[_Book]:
        if self._books is None:
            self._books = await self._discover(client, password)
        return self._books

    # --- reading --------------------------------------------------------------------------

    async def read(self) -> list[Person]:
        password = await self._password()
        try:
            async with asyncio.timeout(240):
                async with self._client() as client:
                    try:
                        return await self._read_all(client, password)
                    except ContactsError as exc:
                        if exc.kind != "not_found" or self._books is None:
                            raise
                        self._books = None              # the books moved: look again, once
                        return await self._read_all(client, password)
        except TimeoutError:
            raise ContactsError("The contacts server took too long to answer.", "unreachable") from None

    async def _read_all(self, client, password: str) -> list[Person]:
        people: list[Person] = []
        for book in await self._books_now(client, password):
            people.extend(await self._read_book(client, password, book))
        return people

    async def _read_book(self, client, password: str, book: _Book) -> list[Person]:
        rows, final, _ = await self._multistatus(client, password, "PROPFIND", book.url, _DISCOVER, "0")
        fresh = self._book(book.url, rows[0]["props"]) if rows else book
        with self._guard:
            old = self._state.get(book.url)
        if old and ((fresh.token and fresh.token == old.token) or (not fresh.token and fresh.ctag
                                                                    and fresh.ctag == old.ctag)):
            return self._flatten(old)
        state = _State(token=fresh.token, ctag=fresh.ctag)
        changed: dict[str, tuple[str, str]] = {}            # url -> (href, etag)
        if old and old.token:
            try:
                changed, removed, token = await self._since(client, password, book.url, old.token)
                state.etags = {u: e for u, e in old.etags.items() if u not in removed}
                state.hrefs = {u: h for u, h in old.hrefs.items() if u not in removed}
                state.people = {u: p for u, p in old.people.items() if u not in removed}
                state.token = token or fresh.token
            except ContactsError as exc:
                if exc.kind in ("rate_limited", "signin_expired", "unreachable"):
                    raise
                old = None                                   # the token is no longer good: read it all
                changed = {}
        if not (old and old.token):
            listing = await self._listing(client, password, book.url)
            keep = old.etags if old else {}
            changed = {u: (h, e) for u, (h, e) in listing.items() if not e or keep.get(u) != e}
            if old:
                state.people = {u: p for u, p in old.people.items() if u in listing and u not in changed}
                state.etags = {u: e for u, e in old.etags.items() if u in state.people}
                state.hrefs = {u: h for u, h in old.hrefs.items() if u in state.people}
        for start in range(0, len(changed), CHUNK):
            batch = dict(list(changed.items())[start:start + CHUNK])
            for url, (etag, cards) in (await self._multiget(client, password, book.url, batch)).items():
                state.etags[url], state.hrefs[url], state.people[url] = etag, batch[url][0], cards
        if sum(len(v) for v in state.people.values()) > MAX_CARDS:
            raise ContactsError("That address book is bigger than Harbor reads.", "too_large")
        with self._guard:
            self._state[book.url] = state
        return self._flatten(state)

    def _flatten(self, state: _State) -> list[Person]:
        return [person for url in sorted(state.people) for person in state.people[url]]

    async def _listing(self, client, password: str, book_url: str) -> dict[str, tuple[str, str]]:
        try:
            rows, final, _ = await self._multistatus(client, password, "REPORT", book_url, _QUERY, "1")
        except ContactsError as exc:
            if exc.kind != "unsupported":
                raise
            rows, final, _ = await self._multistatus(client, password, "PROPFIND", book_url, _ETAGS, "1")
        found: dict[str, tuple[str, str]] = {}
        for row in rows:
            url = self._resolve(final, row["href"])
            kind = row["props"].get(f"{D}resourcetype")
            if (not url or url.rstrip("/") == book_url.rstrip("/") or row["status"] >= 400
                    or (kind is not None and kind.find(f"{D}collection") is not None)):
                continue
            etag = row["props"].get(f"{D}getetag")
            found[url] = (row["href"], (etag.text or "").strip() if etag is not None else "")
            if len(found) > MAX_CARDS:
                raise ContactsError("That address book is bigger than Harbor reads.", "too_large")
        return found

    async def _since(self, client, password: str, book_url: str, token: str):
        """(changed {url: (href, etag)}, removed urls, the new token) since `token`."""
        changed: dict[str, tuple[str, str]] = {}
        removed: set[str] = set()
        for _ in range(10):
            body = (f'<?xml version="1.0" encoding="utf-8"?><d:sync-collection {_NS}><d:sync-token>'
                    f'{xml_escape(token)}</d:sync-token><d:sync-level>1</d:sync-level><d:prop><d:getetag/></d:prop>'
                    '</d:sync-collection>')
            status, headers, data, final = await self._send(client, password, "REPORT", book_url, body=body)
            error = _statuses(status, headers)
            if error:
                raise error if error.kind != "unsupported" else ContactsError("The token is no longer good.", "invalid")
            root = _xml(data)
            more = False
            for row in _responses(root):
                url = self._resolve(final, row["href"])
                if not url:
                    continue
                if row["status"] == 507 and url.rstrip("/") == book_url.rstrip("/"):
                    more = True
                elif row["status"] == 404:
                    removed.add(url)
                    changed.pop(url, None)
                elif url.rstrip("/") != book_url.rstrip("/"):
                    etag = row["props"].get(f"{D}getetag")
                    changed[url] = (row["href"], (etag.text or "").strip() if etag is not None else "")
                    removed.discard(url)
            new = (root.findtext(f"{D}sync-token") or "").strip()
            if not new:
                raise ContactsError("The server didn't give a new token.", "invalid")
            token = new
            if not more:
                return changed, removed, token
        raise ContactsError("The server has too many changes to read at once.", "too_large")

    async def _multiget(self, client, password: str, book_url: str, batch: dict) -> dict:
        hrefs = "".join(f"<d:href>{xml_escape(href)}</d:href>" for href, _ in batch.values())
        body = (f'<?xml version="1.0" encoding="utf-8"?><c:addressbook-multiget {_NS}><d:prop><d:getetag/>'
                f'<c:address-data/></d:prop>{hrefs}</c:addressbook-multiget>')
        rows, final, _ = await self._multistatus(client, password, "REPORT", book_url, body, "1")
        out: dict[str, tuple[str, list[Person]]] = {}
        for row in rows:
            url = self._resolve(final, row["href"])
            data = row["props"].get(f"{C}address-data")
            if url not in batch or data is None or row["status"] >= 400:
                continue
            etag_el = row["props"].get(f"{D}getetag")
            etag = (etag_el.text or "").strip() if etag_el is not None else batch[url][1]
            raw = (data.text or "").encode("utf-8")
            cards = vcard.parse(raw, source=self.id) if len(raw) <= MAX_CARD else []
            for index, person in enumerate(cards):
                person.uid = url if len(cards) == 1 else f"{url}#{index}"
                person.etag = etag
                person.writable = len(cards) == 1
            out[url] = (etag, cards)
        return out

    # --- writing --------------------------------------------------------------------------

    async def create(self, name: str) -> Person:
        from service.providers.contacts.base import clean_text
        who = clean_text(name, 200)
        if not who:
            raise ContactsError("A contact needs a name.", "invalid")
        given, _, family = who.partition(" ")
        stem = uuid.uuid4().hex
        card = vcard.new_card(stem, given, family.strip())
        password = await self._password()
        async with asyncio.timeout(60):
            async with self._client() as client:
                book = (await self._books_now(client, password))[0]
                url = book.url + quote(stem) + ".vcf"
                status, headers, _, final = await self._send(
                    client, password, "PUT", url, body=card,
                    headers={"Content-Type": "text/vcard; charset=utf-8", "If-None-Match": "*"})
        error = _statuses(status, headers)
        if error:
            raise error
        person = vcard.parse(card, source=self.id)[0]
        person.uid, person.etag, person.writable = url, headers.get("etag", ""), True
        return person

    async def add_phone(self, person: Person, value: str) -> None:
        number = clean_phone(value)
        if not number:
            raise ContactsError("That doesn't look like a phone number.", "invalid")
        await self._add(person, "TEL", number)

    async def add_email(self, person: Person, value: str) -> None:
        address = clean_address(value)
        if not address:
            raise ContactsError("That doesn't look like an email address.", "invalid")
        await self._add(person, "EMAIL", address)

    async def _add(self, person: Person, name: str, value: str) -> None:
        url = person.uid
        if "#" in url or not self._same_origin(url):
            raise ContactsError("Harbor can't edit that card.", "unsupported")
        password = await self._password()
        async with asyncio.timeout(60):
            async with self._client() as client:
                status, headers, raw, _ = await self._send(client, password, "GET", url, limit=MAX_CARD)
                error = _statuses(status, headers)
                if error:
                    raise error
                etag = headers.get("etag", "") or person.etag
                if person.etag and headers.get("etag") and headers["etag"] != person.etag:
                    raise ContactsError("That contact changed on the server. Try again.", "conflict")
                if len(vcard.split_cards(raw)[0]) != 1:
                    raise ContactsError("Harbor can't edit that card.", "unsupported")
                known = {normalize_handle(h) for p in vcard.parse(raw) for h in (*p.phones, *p.emails)}
                if normalize_handle(value) in known:
                    return
                put = {"Content-Type": "text/vcard; charset=utf-8"}
                if etag:
                    put["If-Match"] = etag
                status, headers, _, _ = await self._send(client, password, "PUT", url,
                                                         body=vcard.add_property(raw, name, value), headers=put)
        error = _statuses(status, headers)
        if error:
            raise error
