"""An in-process CardDAV server for the contacts tests, and a stand-in for the secrets module.

`FakeCardDav.handle(httpx.Request) -> httpx.Response` is the whole server, so a test can run it
through httpx.MockTransport (no socket). `serve(fake)` puts the same handler behind a real
listener on 127.0.0.1 for the tests that want one. Every request is logged with whether it
carried the password's Authorization header, so a test can prove where the password did not go.

Layout (everything under /dav/, one user "sam" with the password in PASSWORD):
  /.well-known/carddav        301 to /dav/                (or to `wellknown_to`)
  /dav/                       current-user-principal -> /dav/principals/sam/
  /dav/principals/sam/        addressbook-home-set    -> /dav/sam/
  /dav/sam/                   the home: one address book, /dav/sam/book/
  /dav/sam/book/              the book (sync-token, getctag), its cards /dav/sam/book/<id>.vcf
"""
from __future__ import annotations

import base64
import contextlib
import re
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

import httpx

PASSWORD = "pw-for-tests-only"
BOOK = "/dav/sam/book/"


def card(uid: str, name: str, *, tel: str = "", email: str = "", extra: str = "") -> bytes:
    given, _, family = name.partition(" ")
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"N:{family};{given};;;", f"FN:{name}"]
    if tel:
        lines.append(f"TEL;TYPE=CELL:{tel}")
    if email:
        lines.append(f"EMAIL:{email}")
    if extra:
        lines.append(extra)
    lines.append("END:VCARD")
    return ("\r\n".join(lines) + "\r\n").encode()


class FakeCardDav:
    def __init__(self):
        self.cards: dict[str, tuple[str, bytes]] = {}       # path -> (etag, bytes)
        self.log: list[dict] = []
        self.version = 1                                    # bumps on every change
        self.changes: list[tuple[int, str, bool]] = []      # (version, path, removed)
        self.sync_tokens = True
        self.ctag = True
        self.query_supported = True
        self.wellknown_to = "/dav/"
        self.principal_href = "/dav/principals/sam/"
        self.home_href = "/dav/sam/"
        self.book_href_in_listing = BOOK
        self.extra_listing_hrefs: list[str] = []            # appended to the listing (e.g. another origin)
        self.fail: dict[str, int] = {}                      # "METHOD" -> status, once
        self.fail_always: dict[str, tuple[int, dict]] = {}
        self.raw_body: dict[str, bytes] = {}                # "METHOD" -> body to answer with (200/207)
        self._n = 0

    # --- state ---------------------------------------------------------------------------

    def put(self, name_id: str, data: bytes) -> str:
        path = f"{BOOK}{name_id}.vcf"
        self._n += 1
        etag = f'"e{self._n}"'
        self.cards[path] = (etag, data)
        self.version += 1
        self.changes.append((self.version, path, False))
        return path

    def remove(self, path: str) -> None:
        self.cards.pop(path, None)
        self.version += 1
        self.changes.append((self.version, path, True))

    @property
    def token(self) -> str:
        return f"tok-{self.version}"

    def requests(self, method: str | None = None) -> list[dict]:
        return [r for r in self.log if method is None or r["method"] == method]

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # --- the server ----------------------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = request.content or b""
        auth = request.headers.get("authorization", "")
        entry = {"method": request.method, "url": str(request.url), "host": request.url.host,
                 "path": request.url.path, "auth": bool(auth), "body": body,
                 "if_match": request.headers.get("if-match"), "if_none_match": request.headers.get("if-none-match"),
                 "depth": request.headers.get("depth")}
        self.log.append(entry)
        if request.url.host != "dav.example.org" and request.url.host not in ("127.0.0.1", "localhost"):
            return httpx.Response(200, text="elsewhere")
        want = "Basic " + base64.b64encode(f"sam:{PASSWORD}".encode()).decode()
        if auth != want:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Basic realm="x"'})
        if request.method in self.fail:
            return httpx.Response(self.fail.pop(request.method))
        if request.method in self.fail_always:
            status, headers = self.fail_always[request.method]
            return httpx.Response(status, headers=headers)
        if request.method in self.raw_body:
            return httpx.Response(207, content=self.raw_body[request.method])
        path = request.url.path
        if path == "/.well-known/carddav":
            return httpx.Response(301, headers={"Location": self.wellknown_to})
        method = request.method
        if method == "PROPFIND":
            return self._propfind(path, entry["depth"] or "0", body)
        if method == "REPORT":
            return self._report(path, body)
        if method == "GET" and path in self.cards:
            etag, data = self.cards[path]
            return httpx.Response(200, content=data, headers={"ETag": etag, "Content-Type": "text/vcard"})
        if method == "PUT" and path.startswith(BOOK) and path.endswith(".vcf"):
            existing = self.cards.get(path)
            if request.headers.get("if-none-match") == "*" and existing:
                return httpx.Response(412)
            if request.headers.get("if-match") and (not existing or existing[0] != request.headers["if-match"]):
                return httpx.Response(412)
            self.put(path[len(BOOK):-4], body)
            return httpx.Response(204 if existing else 201, headers={"ETag": self.cards[path][0]})
        return httpx.Response(404)

    def _multistatus(self, responses: list[str], token: str = "") -> httpx.Response:
        extra = f"<d:sync-token>{token}</d:sync-token>" if token else ""
        xml = (f'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:carddav" '
               f'xmlns:cs="http://calendarserver.org/ns/">{"".join(responses)}{extra}</d:multistatus>')
        return httpx.Response(207, content=xml.encode(), headers={"Content-Type": "application/xml"})

    @staticmethod
    def _prop(href: str, props: str, status: str = "HTTP/1.1 200 OK") -> str:
        return (f"<d:response><d:href>{escape(href)}</d:href><d:propstat><d:prop>{props}</d:prop>"
                f"<d:status>{status}</d:status></d:propstat></d:response>")

    def _book_props(self) -> str:
        return ('<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype><d:displayname>Contacts</d:displayname>'
                + (f"<d:sync-token>{self.token}</d:sync-token>" if self.sync_tokens else "")
                + (f"<cs:getctag>ctag-{self.version}</cs:getctag>" if self.ctag else ""))

    def _propfind(self, path: str, depth: str, body: bytes) -> httpx.Response:
        if path in ("/dav/", "/dav"):
            return self._multistatus([self._prop(path, f"<d:current-user-principal><d:href>{self.principal_href}"
                                                         "</d:href></d:current-user-principal>")])
        if path == "/dav/principals/sam/":
            return self._multistatus([self._prop(path, f"<c:addressbook-home-set><d:href>{self.home_href}</d:href>"
                                                       "</c:addressbook-home-set>")])
        if path == "/dav/sam/":
            rows = [self._prop(path, "<d:resourcetype><d:collection/></d:resourcetype>")]
            if depth == "1":
                rows.append(self._prop(self.book_href_in_listing, self._book_props()))
            return self._multistatus(rows)
        if path == BOOK:
            rows = [self._prop(BOOK, self._book_props())]
            if depth == "1":
                rows += [self._prop(p, f"<d:getetag>{e}</d:getetag><d:resourcetype/>") for p, (e, _) in
                         sorted(self.cards.items())]
            return self._multistatus(rows)
        return httpx.Response(404)

    def _report(self, path: str, body: bytes) -> httpx.Response:
        text = body.decode()
        if path != BOOK:
            return httpx.Response(404)
        if "sync-collection" in text:
            if not self.sync_tokens:
                return httpx.Response(501)
            match = re.search(r"<d:sync-token>([^<]*)</d:sync-token>", text)
            raw = match.group(1).removeprefix("tok-") if match else ""
            since = int(raw) if raw.isdigit() else -1
            if since < 0 or since > self.version:
                return httpx.Response(403, content=b"<d:error><d:valid-sync-token/></d:error>")
            latest: dict[str, bool] = {}
            for version, changed, removed in self.changes:
                if version > since:
                    latest[changed] = removed
            rows = [self._prop(p, f"<d:getetag>{self.cards[p][0]}</d:getetag>") if not gone else
                    f"<d:response><d:href>{p}</d:href><d:status>HTTP/1.1 404 Not Found</d:status></d:response>"
                    for p, gone in latest.items()]
            return self._multistatus(rows, self.token)
        if "addressbook-query" in text:
            if not self.query_supported:
                return httpx.Response(501)
            rows = [self._prop(p, f"<d:getetag>{e}</d:getetag>") for p, (e, _) in sorted(self.cards.items())]
            rows += [self._prop(h, '<d:getetag>"x"</d:getetag>') for h in self.extra_listing_hrefs]
            return self._multistatus(rows)
        if "addressbook-multiget" in text:
            rows = []
            for href in re.findall(r"<d:href>([^<]*)</d:href>", text):
                if href in self.cards:
                    etag, data = self.cards[href]
                    rows.append(self._prop(href, f"<d:getetag>{etag}</d:getetag>"
                                                 f"<c:address-data>{escape(data.decode())}</c:address-data>"))
                else:
                    rows.append(f"<d:response><d:href>{href}</d:href><d:status>HTTP/1.1 404 Not Found</d:status>"
                                "</d:response>")
            return self._multistatus(rows)
        return httpx.Response(400)


@contextlib.contextmanager
def serve(fake: FakeCardDav):
    """The same server on 127.0.0.1. Yields its base URL; raises OSError where binding is refused."""
    class Handler(BaseHTTPRequestHandler):
        def _go(self):
            length = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(length) if length else b""
            request = httpx.Request(self.command, f"http://127.0.0.1:{self.server.server_port}{self.path}",
                                    headers=dict(self.headers), content=body)
            response = fake.handle(request)
            self.send_response(response.status_code)
            for key, value in response.headers.items():
                if key.lower() not in ("content-length", "transfer-encoding"):
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)
        do_GET = do_PUT = do_PROPFIND = do_REPORT = _go

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def install_fake_secrets(monkeypatch, vault: dict | None = None) -> dict:
    """A stand-in for service.linux.secrets (it lands from another part): `vault` maps
    (service, account) to the saved value."""
    vault = {} if vault is None else vault
    module = types.ModuleType("service.linux.secrets")

    class SecretsError(RuntimeError):
        pass

    class SecretsLocked(SecretsError):
        pass

    class SecretsUnavailable(SecretsError):
        pass

    module.SecretsError, module.SecretsLocked, module.SecretsUnavailable = SecretsError, SecretsLocked, SecretsUnavailable
    module.account_for = lambda kind, address: f"{kind}:{address}"
    module.get = lambda service, account, prompt=False: vault.get((service, account), "")
    module.set = lambda service, account, value, label="": vault.__setitem__((service, account), value)
    module.delete = lambda service, account: vault.pop((service, account), None)

    async def aget(service, account, prompt=False):
        return module.get(service, account)

    async def aset(service, account, value, label=""):
        module.set(service, account, value, label)

    async def adelete(service, account):
        module.delete(service, account)
    module.aget, module.aset, module.adelete = aget, aset, adelete
    package = sys.modules.get("service.linux") or types.ModuleType("service.linux")
    package.__path__ = getattr(package, "__path__", [])
    monkeypatch.setitem(sys.modules, "service.linux", package)
    monkeypatch.setitem(sys.modules, "service.linux.secrets", module)
    monkeypatch.setattr(package, "secrets", module, raising=False)
    return vault


def connect(vault: dict, *, user: str = "sam", host: str = "dav.example.org", password: str = PASSWORD) -> None:
    vault[("com.harbor.caldav", f"carddav:{user}@{host}")] = password
