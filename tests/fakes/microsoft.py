"""Microsoft's sign-in and Graph for tests: an in-memory mailbox and address book behind an
httpx.MockTransport that records every request. Everything in it is invented."""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.utils import getaddresses
from urllib.parse import parse_qs, unquote

import httpx

from service import hostplatform
from service.providers import microsoft
from service.providers.mail import accounts, publish, reader
from service.providers.mail.base import Account
from tests.fakes import linux_secrets

ME = "robin@example.test"
CLIENT = "11111111-2222-4333-8444-555555555555"
OLD, ROTATED, ACCESS = "invented-refresh-1", "invented-refresh-2", "invented-access"
SECRETS = (OLD, ROTATED, ACCESS, "invented-code", "invented-refresh")
SERVER_WORDS = "invented server words"
KEY = ("com.harbor.mail", f"graph:{ME}")
NOW = int(time.time()) - 3600
FOLDERS = ("inbox", "sentitems", "drafts", "outbox", "deleteditems", "junkemail", "archive")


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def who(address: str, name: str = "") -> dict:
    return {"emailAddress": {"name": name or address, "address": address}}


def error(status: int, code: str = "invented", headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": SERVER_WORDS}}, headers=headers)


class Microsoft:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.clients: list[dict] = []
        self.refreshes = 0
        self.profile = {"mail": ME, "userPrincipalName": ME, "displayName": "Robin Wren"}
        self.token = self.give_token            # (form) -> Response, may be async
        self.fail: dict[str, object] = {}       # "METHOD /path-regex" -> Response factory, checked first
        self.folders = {f"F-{n}": {"id": f"F-{n}", "displayName": n, "parentFolderId": "F-root"} for n in FOLDERS}
        self.folders["F-root"] = {"id": "F-root", "displayName": "Top", "parentFolderId": "F-root"}
        self.mail: dict[str, dict] = {}
        self.files: dict[str, dict[str, tuple[dict, bytes]]] = {}
        self.contacts: dict[str, dict] = {}
        self.page = 1000
        self.drafted: list[bytes] = []          # the MIME each draft was made from
        self.alter_draft = lambda held: None    # what Microsoft changes in a draft
        self.alter_sent = lambda held: None     # and in the copy in Sent
        self.on_send = lambda draft: self.deliver(draft)
        self.granted: str | None = None         # the answer's `scope`

    # the sign-in -----------------------------------------------------------------------------

    def give_token(self, form: dict) -> httpx.Response:
        self.refreshes += form["grant_type"] == "refresh_token"
        return httpx.Response(200, json={
            "token_type": "Bearer", "access_token": f"{ACCESS}-{self.refreshes}", "expires_in": 3600,
            "refresh_token": OLD if form["grant_type"] == "authorization_code" else ROTATED,
            **({} if self.granted is None else {"scope": self.granted})})

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = request.url
        if str(url) == microsoft.TOKEN_URL:
            form = {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}
            assert "client_secret" not in form and form["client_id"] == CLIENT
            answer = self.token(form)
        else:
            assert (url.scheme, url.host) == ("https", "graph.microsoft.com"), url
            assert request.headers["authorization"].startswith(f"Bearer {ACCESS}")
            path = unquote(url.raw_path.decode().partition("?")[0]).removeprefix("/v1.0")
            for wanted, give in self.fail.items():
                method, _, pattern = wanted.partition(" ")
                if method == request.method and re.fullmatch(pattern, path):
                    answer = give()
                    break
            else:
                answer = self.graph(request, path, dict(url.params))
        return await answer if asyncio.iscoroutine(answer) else answer

    # Graph ------------------------------------------------------------------------------------

    def graph(self, request, path: str, q: dict) -> httpx.Response:
        method = request.method
        if path == "/me":
            return httpx.Response(200, json=self.profile)
        if path.startswith("/me/contacts"):
            return self.people(request, path, q)
        if found := re.fullmatch(r"/me/mailFolders/([^/]+)", path):
            folder = self.folders.get(found[1]) or self.folders.get(f"F-{found[1]}")
            return httpx.Response(200, json=folder) if folder else error(404)
        if "authorization" in request.headers and request.url.path.startswith("/v1.0/me/m"):
            assert request.headers.get("prefer") == 'IdType="ImmutableId"', path
        if found := re.fullmatch(r"/me(?:/mailFolders/([^/]+))?/messages", path):
            if method == "POST":
                return self.draft(request, "")
            return self.listing(found[1], q, request)
        found = re.fullmatch(r"/me/messages/([^/]+)(/.*)?", path)
        assert found, f"{method} {path}"
        held, rest = self.mail.get(found[1]), found[2] or ""
        if held is None:
            return error(404)
        if rest == "":
            if method == "DELETE":
                del self.mail[found[1]]
                return httpx.Response(204)
            if method == "PATCH":
                held.update(json.loads(request.content))
            return httpx.Response(200, json=self.chosen(held, q))
        if rest == "/send":
            assert method == "POST" and not request.content
            answer = self.on_send(found[1])
            return answer if answer is not None else httpx.Response(202)
        if rest == "/createReply":
            return self.draft(request, held["conversationId"])
        if rest == "/move":
            held["parentFolderId"] = f"F-{json.loads(request.content)['destinationId']}"
            return httpx.Response(201, json=self.chosen(held, q))
        if rest == "/$value":
            return httpx.Response(200, content=held["_raw"])
        files = self.files.get(found[1], {})
        if rest == "/attachments":
            return httpx.Response(200, json={"value": [meta for meta, _data in files.values()]})
        name = rest.removeprefix("/attachments/").removesuffix("/$value")
        return httpx.Response(200, content=files[name][1]) if name in files else error(404)

    @staticmethod
    def chosen(held: dict, q: dict) -> dict:
        names = q.get("$select", "").split(",")
        out = {k: v for k, v in held.items() if not k.startswith("_") and (k in names or names == [""])}
        if "$expand" in q and held.get("_thread"):
            out["singleValueExtendedProperties"] = [{"id": k, "value": v} for k, v in held["_thread"].items()]
        return {"id": held["id"], "@odata.etag": held.get("@odata.etag", 'W/"x"'), **out}

    def listing(self, folder: str | None, q: dict, request) -> httpx.Response:
        rows = [m for m in self.mail.values() if not folder or m["parentFolderId"] == f"F-{folder}"]
        by = q.get("$orderby", "receivedDateTime desc").split()[0]
        if "$search" in q:
            assert "$filter" not in q and "$orderby" not in q
            assert re.fullmatch(r'"[^"]+"', q["$search"]), q["$search"]
            for word in re.findall(r"participants:(\S+?)\)", q["$search"]):
                rows = [m for m in rows if word in json.dumps(m, default=str).lower()]
        for part in filter(None, q.get("$filter", "").split(" and ")):
            key, op, value = part.split(" ", 2)
            value = value.strip("'").replace("''", "'")
            rows = [m for m in rows if {"ge": str(m[key]) >= value, "le": str(m[key]) <= value,
                                        "eq": (json.dumps(m[key]) if isinstance(m[key], bool) else m[key]) == value,
                                        }[op]]
        rows.sort(key=lambda m: m[by], reverse=True)
        start = int(q.get("$skip") or 0)
        size = min(int(q.get("$top", 10)), self.page)
        body = {"value": [self.chosen(m, q) for m in rows[start:start + size]]}
        if q.get("$count") == "true":
            body["@odata.count"] = len(rows)
        if start + size < len(rows):
            body["@odata.nextLink"] = str(request.url.copy_set_param("$skip", str(start + size)))
        return httpx.Response(200, json=body)

    def add(self, name: str, folder: str = "inbox", *, ts: float | None = None, subject: str = "", text: str = "plans",
            kind: str = "text", sender: dict | None = None, read: bool = True, thread: dict | None = None,
            headers: dict | None = None, **more) -> dict:
        at = iso(NOW + len(self.mail) if ts is None else ts)
        held = {"id": name, "receivedDateTime": at, "sentDateTime": at, "isRead": read, "isDraft": False,
                "parentFolderId": f"F-{folder}", "changeKey": f"key-{name}", "internetMessageId": f"<{name}@example.com>",
                "conversationId": f"T-{name}", "subject": subject or f"About {name}",
                "from": sender or who("dana@example.com", "Dana Holt"), "toRecipients": [who(ME, "Robin")],
                "ccRecipients": [], "bccRecipients": [], "replyTo": [], "hasAttachments": False,
                "internetMessageHeaders": [{"name": k, "value": v} for k, v in (headers or {}).items()],
                "body": {"contentType": kind, "content": text}, "_thread": thread,
                "_raw": f"Subject: {subject or name}\r\n\r\n{text}".encode(), **more}
        self.mail[name] = held
        return held

    def draft(self, request, conversation: str) -> httpx.Response:
        assert request.headers["content-type"] == "text/plain"
        data = base64.b64decode(request.content, validate=True)
        self.drafted.append(data)
        message = message_from_bytes(data, policy=policy.default)

        def people(name):
            return [who(a, n) for n, a in getaddresses([str(v) for v in message.get_all(name, [])])]
        name = f"draft{len(self.drafted)}"
        held = self.add(name, "drafts", subject=str(message["Subject"]), sender=people("From")[0], isDraft=True,
                        toRecipients=people("To"), ccRecipients=people("Cc"), bccRecipients=people("Bcc"),
                        conversationId=conversation or f"T-{name}")
        self.alter_draft(held)
        return httpx.Response(201, json={"id": held["id"], "changeKey": held["changeKey"]})

    def deliver(self, draft: str) -> None:
        held = self.mail[draft]
        held.update(isDraft=False, parentFolderId="F-sentitems", changeKey=f"key-{draft}-sent")
        self.alter_sent(held)

    def people(self, request, path: str, q: dict) -> httpx.Response:
        uid = path.removeprefix("/me/contacts").strip("/")
        if not uid and request.method == "POST":
            card = contact(f"C{len(self.contacts) + 1}", **json.loads(request.content))
            self.contacts[card["id"]] = card
            return httpx.Response(201, json=card)
        if not uid:
            rows, start = list(self.contacts.values()), int(q.get("$skip") or 0)
            body = {"value": rows[start:start + self.page]}
            if start + self.page < len(rows):
                body["@odata.nextLink"] = str(request.url.copy_set_param("$skip", str(start + self.page)))
            return httpx.Response(200, json=body)
        card = self.contacts.get(uid)
        if card is None:
            return error(404)
        if request.method == "PATCH":
            if request.headers.get("if-match") != card["@odata.etag"]:
                return error(412)
            change = json.loads(request.content)
            # What the documentation warns of: an edit may write the shown name again.
            card.update({"displayName": f"{card['givenName']} {card['surname']}".strip(), **change})
            stamp(card, card["changeKey"] + "x")
        return httpx.Response(200, json=card)

    # what was asked -----------------------------------------------------------------------------

    def paths(self) -> list[str]:
        return [f"{r.method} {r.url.path.removeprefix('/v1.0')}" for r in self.requests]

    @property
    def sends(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "POST" and r.url.path.endswith("/send")]


def stamp(card: dict, key: str) -> None:
    card.update({"changeKey": key, "@odata.etag": f'W/"{key}"'})


def contact(uid: str, **more) -> dict:
    card = {"id": uid, "displayName": "", "givenName": "", "middleName": None, "surname": "", "nickName": None,
            "companyName": None, "birthday": None, "spouseName": None, "children": [], "manager": None,
            "assistantName": None, "emailAddresses": [], "mobilePhone": None, "homePhones": [], "businessPhones": [],
            **more}
    stamp(card, f"key-{uid}")
    return card


def install(monkeypatch, tmp_path, *, configured: bool = True) -> Microsoft:
    """Linux, an in-memory keyring, empty account files, and Microsoft in place of the network."""
    from service import gmail_source as G
    from service.tools import email_tools as E
    made = Microsoft()
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    made.keyring = linux_secrets.install(monkeypatch)
    made.keyring.state = {"state": "ready"}
    made.keyring.NO_STORE = "Harbor has nowhere to keep this sign-in."
    made.keyring.status = lambda fresh=False: made.keyring.state
    made.google = {}
    monkeypatch.setattr(G, "connected_accounts", lambda cfg=None: dict(made.google))
    monkeypatch.setattr(G, "granted_scopes", lambda a, item=None: set())
    monkeypatch.setattr(accounts, "PATH", tmp_path / "mail_accounts.json")
    made.client_path = tmp_path / "microsoft_client.json"
    monkeypatch.setattr(microsoft, "CLIENT_PATH", made.client_path)
    if configured:
        made.client_path.write_text(json.dumps({"client_id": CLIENT}))
    monkeypatch.setattr(E, "_external_accounts", {})
    monkeypatch.setattr(E, "_persist_composed_sources", lambda: None)
    monkeypatch.setattr(E, "_recompose_all", lambda: None)
    for store in (accounts._generations, accounts._providers, publish.last, publish._sent, publish._auth,
                  reader.errors, reader._locks, reader._shut, microsoft._access, microsoft._locks,
                  microsoft._slow_until):
        store.clear()
    monkeypatch.setattr(microsoft, "_flow", None)
    real = httpx.AsyncClient

    def client(**kwargs):
        made.clients.append(kwargs)
        return real(transport=httpx.MockTransport(made), **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    made.real_client = real
    return made


def connect(box: Microsoft, access: str = "full", *, address: str = ME, name: str = "Robin Wren", **more) -> Account:
    scopes = microsoft._least({microsoft.PROFILE, *microsoft.ACCESS_SCOPES[access]})
    account = Account(address, "graph", microsoft._capabilities(set(scopes) | {microsoft.MAIL_READ}), name=name,
                      detail={"scopes": scopes}, **more)
    accounts.save(account, OLD)
    return accounts.own()[address] if box.client_path.exists() else account


def clean(text: str) -> None:
    assert not any(secret in text for secret in (*SECRETS, SERVER_WORDS)), text
