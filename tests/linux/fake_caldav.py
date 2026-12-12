"""A small CalDAV server inside the test process, with the ways a real one misbehaves.

Use it through ``server.transport`` (an httpx transport). ``log`` holds every request
as (method, host, path, Authorization or None). A fault is a callable put in ``faults``:
it gets (server, request) and returns a response to send instead, raises, or returns None
to let the request through; ``after`` ones see the reply once the change has been made.
"""
from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Callable
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import httpx

D, C = "{DAV:}", "{urn:ietf:params:xml:ns:caldav}"
_NS = 'xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:CS="http://calendarserver.org/ns/" xmlns:A="http://apple.com/ns/ical/"'


def unread(answer: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    """A transport whose replies arrive as a real server's do: the body still to be read."""
    def handle(request: httpx.Request) -> httpx.Response:
        reply = answer(request)
        if not reply.is_stream_consumed:
            return reply
        headers = [(name, value) for name, value in reply.headers.raw if name.lower() != b"content-length"]
        return httpx.Response(reply.status_code, headers=headers, stream=httpx.ByteStream(reply.content))
    return httpx.MockTransport(handle)


class FakeCalDAV:
    def __init__(self, host: str = "cal.example.org", username: str = "sam", password: str = "open-sesame") -> None:
        self.host, self.username, self.password = host, username, password
        self.calendars: dict[str, dict] = {}
        self.log: list[tuple[str, str, str, str | None]] = []
        self.faults: list[Callable] = []
        self.after: list[Callable] = []
        self.redirects: dict[str, str] = {}
        self.addresses = ["mailto:sam@example.org"]
        self.etags = "strong"                    # "strong", "weak" or "none"
        self.auth = "basic"                      # "basic", "digest" or "both" (offers both, takes a Digest)
        self.tags = True
        self.transport = unread(self._answer)

    # State ------------------------------------------------------------------------------

    def calendar(self, name: str, title: str, *, kinds: tuple[str, ...] = ("VEVENT",), write: bool = True) -> str:
        path = f"/cal/sam/{name}/"
        self.calendars[path] = {"title": title, "kinds": kinds, "write": write, "files": {}, "tag": 1}
        return f"https://{self.host}{path}"

    def put(self, calendar: str, name: str, text: str) -> None:
        held = self.calendars[httpx.URL(calendar).path]
        held["files"][name] = text.replace("\r\n", "\n").strip().replace("\n", "\r\n").encode() + b"\r\n"
        held["tag"] += 1

    def text(self, calendar: str, name: str) -> str:
        return self.calendars[httpx.URL(calendar).path]["files"][name].decode()

    def requests(self, *methods: str) -> list[tuple[str, str, str, str | None]]:
        return [entry for entry in self.log if entry[0] in methods]

    # Answering ----------------------------------------------------------------------------

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.log.append((request.method, request.url.host, request.url.path, request.headers.get("authorization")))
        for fault in list(self.faults):
            if (reply := fault(self, request)) is not None:
                return reply
        if request.url.path in self.redirects:
            return httpx.Response(301, headers={"location": self.redirects[request.url.path]})
        if not self._signed_in(request):
            challenge = ('Digest realm="cal", nonce="abc123", qop="auth", algorithm=MD5' if self.auth != "basic"
                         else 'Basic realm="cal"')
            offered = ['Basic realm="cal"', challenge] if self.auth == "both" else [challenge]
            return httpx.Response(401, headers=[("www-authenticate", text) for text in offered])
        reply = getattr(self, "_" + request.method.lower(), lambda _: httpx.Response(405))(request)
        for fault in list(self.after):
            if (other := fault(self, request)) is not None:
                return other
        return reply

    def _signed_in(self, request: httpx.Request) -> bool:
        given = request.headers.get("authorization", "")
        if self.auth == "basic":
            return given == "Basic " + base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        fields = dict(re.findall(r'(\w+)="?([^",]+)"?', given))

        def md5(text: str) -> str:
            return hashlib.md5(text.encode()).hexdigest()

        one = md5(f"{self.username}:cal:{self.password}")
        two = md5(f"{request.method}:{fields.get('uri')}")
        return given.startswith("Digest ") and fields.get("response") == md5(
            f"{one}:abc123:{fields.get('nc')}:{fields.get('cnonce')}:auth:{two}")

    def _etag(self, data: bytes) -> str:
        tag = f'"{hashlib.sha256(data).hexdigest()[:16]}"'
        return {"strong": tag, "weak": "W/" + tag, "none": ""}[self.etags]

    @staticmethod
    def _multistatus(entries: list[tuple[str, str]]) -> httpx.Response:
        body = "".join(f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop>{props}</D:prop>"
                       "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>" for href, props in entries)
        return httpx.Response(207, content=f'<?xml version="1.0"?><D:multistatus {_NS}>{body}</D:multistatus>'.encode())

    def _propfind(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        principal = "<D:current-user-principal><D:href>/principals/sam/</D:href></D:current-user-principal>"
        if path in ("/", "/dav/"):
            return self._multistatus([(path, principal)])
        if path == "/principals/sam/":
            addresses = "".join(f"<D:href>{escape(name)}</D:href>" for name in self.addresses)
            return self._multistatus([(path, principal + "<C:calendar-home-set><D:href>/cal/sam/</D:href>"
                                       "</C:calendar-home-set><C:calendar-user-address-set>" + addresses
                                       + "</C:calendar-user-address-set>")])
        if path == "/cal/sam/":
            return self._multistatus([(path, "<D:resourcetype><D:collection/></D:resourcetype>")] + [
                (where, self._describe(held)) for where, held in self.calendars.items()])
        return httpx.Response(404)

    def _describe(self, held: dict) -> str:
        kinds = "".join(f'<C:comp name="{kind}"/>' for kind in held["kinds"])
        privilege = "<D:privilege><D:read/></D:privilege>" + (
            "<D:privilege><D:write/></D:privilege>" if held["write"] else "")
        return ("<D:resourcetype><D:collection/><C:calendar/></D:resourcetype>"
                f"<D:displayname>{escape(held['title'])}</D:displayname>"
                f"<C:supported-calendar-component-set>{kinds}</C:supported-calendar-component-set>"
                f"<D:current-user-privilege-set>{privilege}</D:current-user-privilege-set>"
                "<A:calendar-color>#3366CCFF</A:calendar-color>"
                + (f"<CS:getctag>{held['tag']}</CS:getctag>" if self.tags else ""))

    def _report(self, request: httpx.Request) -> httpx.Response:
        held = self.calendars.get(request.url.path)
        if held is None:
            return httpx.Response(404)
        query = ET.fromstring(request.content)
        kind = [element.get("name") for element in query.iter(C + "comp-filter")][-1]
        match = query.find(f".//{C}text-match")
        entries = []
        for name, data in held["files"].items():
            text = data.decode()
            # The time range is ignored: a server may send more than was asked for.
            if f"BEGIN:{kind}" in text and (match is None or f"UID:{match.text}" in text):
                entries.append((request.url.path + name, f"<D:getetag>{escape(self._etag(data))}</D:getetag>"
                                f"<C:calendar-data>{escape(text)}</C:calendar-data>"))
        return self._multistatus(entries)

    def _file(self, request: httpx.Request) -> tuple[dict | None, str]:
        folder, _, name = request.url.path.rpartition("/")
        return self.calendars.get(folder + "/"), name

    def _get(self, request: httpx.Request) -> httpx.Response:
        held, name = self._file(request)
        if held is None or name not in held["files"]:
            return httpx.Response(404)
        data = held["files"][name]
        tag = self._etag(data)
        return httpx.Response(200, content=data, headers={"etag": tag} if tag else {})

    def _guarded(self, request: httpx.Request, held: dict | None, name: str) -> httpx.Response | None:
        if held is None:
            return httpx.Response(409)
        if not held["write"]:
            return httpx.Response(403)
        there = held["files"].get(name)
        if request.headers.get("if-none-match") == "*" and there is not None:
            return httpx.Response(412)
        wanted = request.headers.get("if-match")
        if wanted is not None and (there is None or wanted != self._etag(there)):
            return httpx.Response(412)
        return None

    def _put(self, request: httpx.Request) -> httpx.Response:
        held, name = self._file(request)
        if (refusal := self._guarded(request, held, name)) is not None:
            return refusal
        new = name not in held["files"]
        held["files"][name] = request.content
        held["tag"] += 1
        return httpx.Response(201 if new else 204)

    def _delete(self, request: httpx.Request) -> httpx.Response:
        held, name = self._file(request)
        if (refusal := self._guarded(request, held, name)) is not None:
            return refusal
        if held["files"].pop(name, None) is None:
            return httpx.Response(404)
        held["tag"] += 1
        return httpx.Response(204)


def only(method: str, reply: Callable[[FakeCalDAV, httpx.Request], httpx.Response | None]) -> Callable:
    """A fault for one HTTP method."""
    return lambda server, request: reply(server, request) if request.method == method else None


def status(method: str, code: int) -> Callable:
    return only(method, lambda server, request: httpx.Response(code))


def lost_reply(method: str) -> Callable:
    """For ``after``: the change was made, and the connection broke before the answer."""
    def reply(server: FakeCalDAV, request: httpx.Request) -> None:
        raise httpx.ReadError("connection reset", request=request)
    return only(method, reply)


def no_connection(method: str) -> Callable:
    def reply(server: FakeCalDAV, request: httpx.Request) -> None:
        raise httpx.ConnectError("refused", request=request)
    return only(method, reply)
