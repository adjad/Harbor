"""Microsoft on Linux: hidden without a client id, the sign-in, and the tokens
(service/providers/microsoft.py). Microsoft is tests/fakes/microsoft.py; everything is invented."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
import threading
import time
from types import ModuleType, SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from service import gmail_source as G
from service import hostplatform
from service.providers import microsoft as M
from service.providers.contacts import microsoft as contacts
from service.providers.mail import accounts, connect, publish, reader
from service.providers.mail.base import MODIFY, PARTS, READ, SEND, Account, AuthError, MailError
from service.tools import email_tools as E
from tests.fakes import microsoft as fake
from tests.fakes.loopback import needed
from tests.fakes.microsoft import ACCESS, CLIENT, KEY, ME, OLD, ROTATED, SERVER_WORDS

LOCKED = "Your keyring is locked. Unlock it in Settings, then try again."


@pytest.fixture
def box(monkeypatch, tmp_path):
    made = fake.install(monkeypatch, tmp_path)
    refreshed = []

    async def refresh(*args, **_more):
        refreshed.append(args)
    monkeypatch.setattr(reader, "refresh", refresh)
    made.refreshed = refreshed
    yield made
    accounts._providers.clear()


@pytest.fixture
def kinds(monkeypatch):
    """Settings' registry (service/setup/connections.py), in its shapes."""
    found = {}

    def shape(*names, **defaults):
        def make(*args, **values):
            assert len(args) <= len(names) and set(values) <= set(names)
            return SimpleNamespace(**{**defaults, **dict(zip(names, args)), **values})
        return make

    class Refused(Exception):
        def __init__(self, status, message):
            super().__init__(message)
            self.status = status
    made = ModuleType("service.setup.connections")
    made.Refused = Refused
    made.Choice = shape("value", "label", "detail", detail="")
    made.Field = shape("id", "label", "kind", "placeholder", "help", "optional", "advanced", "default", "choices",
                       kind="text", help="", optional=False, default="", choices=())
    made.Option = shape("id", "label", "kind", "value", "choices", "detail", kind="switch", value=False)
    made.Account = shape("id", "label", "state", "detail", "options", state="ok", detail="", options=())
    made.Result = shape("state", "detail", "open_url", "code", "qr", "expires_in", state="ok", detail="", open_url="")
    made.Kind = shape("id", "title", "detail", "order", "connect", "accounts", "start", "remove", "set_option",
                      "fields", "available", "many", "action", "help_url", "extra")
    made.register = lambda kind: found.__setitem__(kind.id, kind)
    package = ModuleType("service.setup")
    package.__path__, package.connections = [], made
    monkeypatch.setitem(sys.modules, "service.setup", package)
    monkeypatch.setitem(sys.modules, "service.setup.connections", made)
    monkeypatch.setattr(sys.modules["service"], "setup", package, raising=False)
    found["module"] = made
    return found


# --- hidden ---------------------------------------------------------------------------------------

def hide(box, monkeypatch, how):
    if how == "absent":
        box.client_path.unlink()
    elif how == "mac":
        monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    else:
        box.client_path.write_text(how)


@pytest.mark.parametrize("how", ["absent", "mac", "", "[]", "{}", '{"client_id": ""}', '{"client_id": 5}',
                                 '{"client_id": "your-client-id"}', json.dumps({"client_id": CLIENT + "\nx"})])
def test_without_a_client_id_there_is_no_microsoft_anywhere(box, kinds, monkeypatch, how):
    fake.connect(box)                                           # even with one saved by another build
    hide(box, monkeypatch, how)
    assert M.client_id() == ""
    connect.register()
    assert {"google", "imap"} <= set(kinds) and "microsoft" not in kinds
    assert accounts.own() == {} and accounts.everyone() == {} and contacts.sources() == []
    assert accounts.default_sender() is None
    with pytest.raises(MailError, match="isn't connected"):
        accounts.provider(ME)
    for call in (lambda: M.begin(), lambda: M.access_token(ME)):
        with pytest.raises(MailError, match="can't connect Microsoft"):
            asyncio.run(call())
    assert box.requests == [] and box.clients == []
    assert box.keyring.held[KEY] == OLD                         # left alone for a build that can use it


def test_without_a_client_id_tools_and_doctor_say_nothing_of_it(box, monkeypatch):
    from service.linux.features import mail as feature
    fake.connect(box)
    with_it = json.dumps([feature.doctor(), sorted(map(str, feature.tools()))], default=str)
    box.client_path.unlink()
    without = json.dumps([feature.doctor(), sorted(map(str, feature.tools()))], default=str)
    accounts.PATH.unlink()
    never = json.dumps([feature.doctor(), sorted(map(str, feature.tools()))], default=str)
    assert without == never and ME not in without and "icrosoft" not in without
    assert with_it != without and box.requests == []


def test_this_build_ships_no_client_id():
    from pathlib import Path
    assert not (Path(M.__file__).resolve().parents[1] / "microsoft_client.json").exists()


# --- the row in Settings -----------------------------------------------------------------------------

def test_the_row_in_settings(box, kinds):
    connect.register()
    row = kinds["microsoft"]
    assert (row.order, row.connect, row.many, row.title) == (20, "browser", True, "Microsoft")
    assert row.accounts() == [] and row.fields[0].default == "read"
    words = {c.value: c.detail for c in row.fields[0].choices}
    assert "calendar" not in words and set(words) == set(M.ACCESS_SCOPES) - {"calendar"}
    for name, text in words.items():
        scopes = M.ACCESS_SCOPES[name]
        assert ("can also send email" in text) == (M.MAIL_SEND in scopes)
        assert ("archive, flag and mark" in text) == (M.MAIL_WRITE in scopes)
        assert ("add to your contacts" in text) == (M.CONTACTS_WRITE in scopes)
    fake.connect(box)
    assert row.accounts()[0].state == "working"                 # its mail hasn't been read yet
    publish.last[ME] = dict.fromkeys(PARTS, time.time())
    [shown] = row.accounts()
    assert (shown.id, shown.state, shown.detail) == (ME, "ok", "Can send email and add to your contacts.")
    assert shown.options[0].id == "send_from" and kinds["imap"].accounts() == []
    accounts.mark_expired(ME, accounts.generation(ME))
    assert (row.accounts()[0].state, row.accounts()[0].detail) == (
        "reconnect", "Microsoft sign-in expired. Reconnect to go on.")
    asyncio.run(row.remove(ME))
    assert row.accounts() == [] and box.keyring.held == {} and ME not in M._access


def test_settings_starts_the_sign_in_or_says_why_not(box, kinds):
    needed()
    connect.register()

    async def start(**values):
        result = await kinds["microsoft"].start({"access": "read", "address": "", **values}, None)
        M.cancel()
        return result
    assert asyncio.run(start()).open_url.startswith(M.AUTHORIZE_URL + "?")
    assert asyncio.run(start(address="not an address")).state == "retry"
    box.google[ME] = {}
    assert "through Google" in asyncio.run(start(address=ME)).detail
    box.keyring.state = {"state": "locked", "detail": LOCKED}
    assert asyncio.run(start()).detail == LOCKED
    assert box.requests == []


# --- signing in ------------------------------------------------------------------------------------------

async def come_back(url, **answer):
    """The browser returning to Harbor's listener, as the page it shows."""
    reader_, writer = await asyncio.open_connection("127.0.0.1", urlsplit(url).port)
    writer.write(f"GET /?{urlencode(answer)} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
    page = (await reader_.read()).decode()
    writer.close()
    return page


def sign_in(box, access="read", address="", **answer):
    """(the page's query, what the browser shows) after a sign-in."""
    needed()
    async def go():
        q = {k: v[0] for k, v in parse_qs(urlsplit(await M.begin(access, address)).query).items()}
        page = await come_back(q["redirect_uri"], **(answer or {"code": "invented-code"}), state=q["state"])
        await asyncio.sleep(0)
        return q, page
    q, page = asyncio.run(go())
    fake.clean(page)
    assert M._flow is None
    return q, page


def form_of(request):
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def test_a_whole_sign_in(box, capfd):
    q, page = sign_in(box, "send")
    assert "Microsoft connected" in page
    assert q["client_id"] == CLIENT and q["response_type"] == "code" and q["code_challenge_method"] == "S256"
    assert q["scope"].split() == ["Contacts.Read", "Mail.ReadWrite", "Mail.Send", "User.Read", "offline_access"]
    assert urlsplit(q["redirect_uri"]).hostname == "localhost" and q["prompt"] == "select_account"
    assert "secret" not in json.dumps(q)
    form = form_of(box.requests[0])
    assert form["redirect_uri"] == q["redirect_uri"] and form["code"] == "invented-code"
    digest = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert digest == q["code_challenge"]
    account = accounts.own()[ME]
    assert account.capabilities == {READ, SEND, MODIFY} and account.name == "Robin Wren"
    assert account.detail == {"scopes": ["Contacts.Read", "Mail.ReadWrite", "Mail.Send", "User.Read"]}
    assert box.keyring.held == {KEY: OLD}
    fake.clean(accounts.PATH.read_text())
    out = capfd.readouterr()
    fake.clean(out.out + out.err)
    assert box.refreshed and all(c["follow_redirects"] is False for c in box.clients)
    assert E._external_accounts[ME]["provider"] == "graph" == reader.connected()[ME]["provider"]


def test_the_answer_to_another_sign_in_is_not_taken(box):
    needed()
    async def go():
        q = {k: v[0] for k, v in parse_qs(urlsplit(await M.begin()).query).items()}
        assert await come_back(q["redirect_uri"], code="evil", state="other") == ""
        assert await come_back(q["redirect_uri"], code="evil") == ""
        twice = urlencode([("code", "evil"), ("state", q["state"]), ("state", "other")])
        reader_, writer = await asyncio.open_connection("127.0.0.1", urlsplit(q["redirect_uri"]).port)
        writer.write(f"GET /?{twice} HTTP/1.1\r\n\r\n".encode())
        assert await reader_.read() == b""
        writer.close()
        assert box.requests == [] and M._flow is not None
        assert "connected" in await come_back(q["redirect_uri"], code="invented-code", state=q["state"])
        with pytest.raises(OSError):
            await come_back(q["redirect_uri"], code="invented-code", state=q["state"])
    asyncio.run(go())


def test_a_new_sign_in_replaces_the_one_waiting(box):
    needed()
    async def go():
        first = {k: v[0] for k, v in parse_qs(urlsplit(await M.begin()).query).items()}
        await M.begin()
        with pytest.raises(OSError):
            await come_back(first["redirect_uri"], code="invented-code", state=first["state"])
        M.cancel()
    asyncio.run(go())
    assert box.requests == [] and accounts.own() == {}


def test_a_sign_in_nobody_finishes_ends(box, monkeypatch):
    needed()
    monkeypatch.setattr(M, "SIGNIN_TIMEOUT_S", 0.02)

    async def go():
        await M.begin()
        await asyncio.sleep(0.1)
        assert M._flow is None
    asyncio.run(go())


@pytest.mark.parametrize("answer, said", [
    ({"error": "access_denied", "error_description": "AADSTS65004 " + SERVER_WORDS}, "cancelled"),
    ({"error": "access_denied", "error_description": "AADSTS90094: " + SERVER_WORDS}, "administrator"),
    ({"error": "consent_required", "error_description": "AADSTS90095: " + SERVER_WORDS}, "administrator"),
    ({"error": "server_error", "error_description": SERVER_WORDS}, "finish the sign-in")])
def test_a_refused_sign_in_says_so_in_our_words(box, answer, said):
    assert said in sign_in(box, **answer)[1] and box.requests == [] and box.keyring.held == {}


def test_the_keyring_must_be_ready_before_the_browser_opens(box):
    box.keyring.state = {"state": "locked", "detail": LOCKED}
    with pytest.raises(MailError) as caught:
        asyncio.run(M.begin())
    assert (str(caught.value), caught.value.kind) == (LOCKED, "secret_store_locked") and M._flow is None


def test_a_keyring_that_refuses_leaves_nothing(box):
    give = box.token

    def token(form):
        box.keyring.problem = box.keyring.SecretsLocked(LOCKED)
        return give(form)
    box.token = token
    assert "Unlock it" in sign_in(box)[1]
    box.keyring.problem = None
    assert box.keyring.held == {} and accounts.own() == {} and not box.refreshed


@pytest.mark.parametrize("token", [
    lambda form: httpx.Response(400, json={"error": "invalid_grant", "error_description": SERVER_WORDS}),
    lambda form: httpx.Response(200, text="<html>"),
    lambda form: httpx.Response(200, json={"access_token": ACCESS}),                         # no refresh token
    lambda form: httpx.Response(200, json={"access_token": "a b", "refresh_token": OLD}),
    lambda form: (_ for _ in ()).throw(httpx.ConnectError("invented"))])
def test_an_unusable_token_answer_connects_nothing(box, token):
    box.token = token
    page = sign_in(box)[1]
    assert "connected." not in page and box.keyring.held == {} and accounts.own() == {}


@pytest.mark.parametrize("granted, kept, may", [
    (None, {"Contacts.Read", "Mail.ReadWrite", "Mail.Send", "User.Read"}, {READ, SEND, MODIFY}),
    ("https://graph.microsoft.com/Mail.Read openid", {"Mail.Read"}, {READ}),
    ("Mail.ReadWrite User.Read", {"Mail.ReadWrite", "User.Read"}, {READ, MODIFY}),
    ("mail.readwrite mail.send contacts.readwrite calendars.readwrite",
     {"Mail.ReadWrite", "Mail.Send", "Contacts.Read"}, {READ, SEND, MODIFY})])   # what wasn't chosen isn't used
def test_only_what_was_chosen_and_granted_is_used(box, granted, kept, may):
    box.granted = granted
    sign_in(box, "send")
    assert set(accounts.own()[ME].detail["scopes"]) == kept and accounts.own()[ME].capabilities == may


def test_a_sign_in_that_cannot_read_mail_is_refused(box):
    box.granted = "User.Read Contacts.Read"
    assert "read this mailbox" in sign_in(box)[1] and accounts.own() == {} and box.keyring.held == {}


def test_an_account_without_a_mailbox_is_refused(box):
    box.fail["GET /me/mailFolders/inbox"] = lambda: fake.error(404, "MailboxNotEnabledForRESTAPI")
    assert "Outlook mail" in sign_in(box)[1] and accounts.own() == {}


def test_the_sign_in_name_stands_in_for_a_missing_address(box):
    box.profile = {"mail": None, "userPrincipalName": ME.title(), "displayName": "A\r\nBcc: x"}
    sign_in(box)
    assert accounts.own()[ME].name == "A Bcc: x"


def test_reconnecting_keeps_the_account_and_what_it_may_do(box):
    fake.connect(box, "send", aliases=("rw@alias.test",), name="Rob")
    accounts.mark_expired(ME, accounts.generation(ME))
    q, page = sign_in(box, "contacts", ME)
    assert "connected" in page and q["login_hint"] == ME and "prompt" not in q
    assert q["scope"].split() == ["Contacts.ReadWrite", "Mail.ReadWrite", "Mail.Send", "User.Read", "offline_access"]
    account = accounts.own()[ME]
    assert (account.name, account.aliases, account.auth_expired) == ("Rob", ("rw@alias.test",), False)


def test_a_plain_sign_in_never_takes_away(box):
    fake.connect(box, "full")
    assert "can do more than you chose" in sign_in(box, "read")[1]
    assert SEND in accounts.own()[ME].capabilities and box.keyring.held[KEY] == OLD


def test_reconnecting_with_another_account_changes_nothing(box):
    fake.connect(box)
    box.profile = {"mail": "sam@example.test"}
    assert "Sign in with robin@example.test" in sign_in(box, "full", ME)[1]
    assert set(accounts.own()) == {ME}


@pytest.mark.parametrize("other", ["gmail", "imap"])
def test_an_address_connected_another_way_is_refused(box, other):
    if other == "gmail":
        box.google[ME] = {}
    else:
        accounts.save(Account(ME, "imap", detail={}), "invented-password")
    assert "already connected" in sign_in(box)[1] and KEY not in box.keyring.held


# --- access tokens -------------------------------------------------------------------------------------------

def token():
    return asyncio.run(M.access_token(ME))


def test_the_new_refresh_token_is_stored_before_the_access_token_is_used(box):
    fake.connect(box)
    order, put = [], box.keyring.set

    def keep(service, account, value, label=""):
        order.append(("stored", value, dict(M._access)))
        put(service, account, value, label)
    box.keyring.set = keep
    assert token() == f"{ACCESS}-1"
    assert order == [("stored", ROTATED, {})] and box.keyring.held == {KEY: ROTATED}
    form = form_of(box.requests[0])
    assert form["refresh_token"] == OLD and "offline_access" in form["scope"] and "Mail.Send" in form["scope"]
    assert token() == f"{ACCESS}-1" and len(box.requests) == 1                  # held in memory
    M.forget_access(ME)
    assert token() == f"{ACCESS}-2" and form_of(box.requests[1])["refresh_token"] == ROTATED
    fake.clean(accounts.PATH.read_text())


def test_a_store_that_refuses_the_new_token_means_no_access_token(box):
    fake.connect(box)

    def refuse(*_a, **_k):
        raise box.keyring.SecretsLocked(LOCKED)
    box.keyring.set = refuse
    for _ in range(2):
        with pytest.raises(MailError) as caught:
            asyncio.run(M.Graph(ME).get("/me"))
        assert (str(caught.value), caught.value.kind) == (LOCKED, "secret_store_locked")
    assert M._access == {} and not accounts.own()[ME].auth_expired
    assert {str(r.url) for r in box.requests} == {M.TOKEN_URL}                   # Graph never saw the token


@pytest.mark.parametrize("answer", [{}, {"refresh_token": OLD}, {"refresh_token": ""}])
def test_without_a_new_refresh_token_the_saved_one_stays(box, answer):
    fake.connect(box)
    box.keyring.set = None
    box.token = lambda form: httpx.Response(200, json={"access_token": ACCESS, "expires_in": 3600, **answer})
    assert token() == ACCESS and box.keyring.held == {KEY: OLD}


def test_many_at_once_ask_once(box):
    fake.connect(box)

    async def slow(form):
        await asyncio.sleep(0.02)
        return box.give_token(form)
    box.token = slow

    async def go():
        return await asyncio.gather(*(M.access_token(ME) for _ in range(8)))
    got = []
    other = threading.Thread(target=lambda: got.extend(asyncio.run(go())))       # and from another event loop
    other.start()
    got += asyncio.run(go())
    other.join(5)
    assert got == [f"{ACCESS}-1"] * 16 and len(box.requests) == 1


def test_a_caller_that_gives_up_does_not_lose_the_new_refresh_token(box):
    fake.connect(box)

    async def slow(form):
        await asyncio.sleep(0.03)
        return box.give_token(form)
    box.token = slow

    async def go():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(M.access_token(ME), 0.01)
        await asyncio.sleep(0.15)
    asyncio.run(go())
    assert box.keyring.held == {KEY: ROTATED} and len(box.requests) == 1


@pytest.mark.parametrize("what", ["removed", "again"])
def test_a_late_token_never_lands_on_a_removed_or_new_sign_in(box, what):
    account = fake.connect(box)

    def meanwhile(form):
        accounts.remove(ME) if what == "removed" else accounts.save(account, "invented-newer")
        return box.give_token(form)
    box.token = meanwhile
    with pytest.raises(MailError) as caught:
        token()
    assert caught.value.kind == "not_connected" and M._access == {}
    assert box.keyring.held == ({} if what == "removed" else {KEY: "invented-newer"})


@pytest.mark.parametrize("code", ["invalid_grant", "interaction_required", "consent_required"])
def test_a_refused_refresh_token_asks_for_a_new_sign_in_once(box, code):
    fake.connect(box)
    box.token = lambda form: httpx.Response(400, json={"error": code, "error_description": SERVER_WORDS})
    for _ in range(2):
        with pytest.raises(AuthError) as caught:
            token()
        assert str(caught.value) == M.EXPIRED
    assert accounts.own()[ME].auth_expired and len(box.requests) == 1


@pytest.mark.parametrize("status, body", [(400, {"error": "invalid_client"}), (400, {"error": "unauthorized_client"}),
                                          (500, {"error": "invalid_grant"}), (429, {}), (200, {}), (302, {}),
                                          (200, {"access_token": ACCESS, "expires_in": 5}),
                                          (200, {"access_token": ACCESS, "expires_in": "soon"})])
def test_other_trouble_is_not_an_expired_sign_in(box, status, body):
    fake.connect(box)
    box.token = lambda form: httpx.Response(status, json=body, headers={"location": "https://example.com/"})
    with pytest.raises(MailError) as caught:
        token()
    assert not isinstance(caught.value, AuthError) and not accounts.own()[ME].auth_expired
    assert len(box.requests) == 1 and box.keyring.held == {KEY: OLD}


@pytest.mark.parametrize("kind", [httpx.ConnectError, httpx.ReadTimeout])
def test_a_sign_in_server_that_cannot_be_reached(box, kind):
    fake.connect(box)

    def lost(form):
        raise kind("invented")
    box.token = lost
    with pytest.raises(MailError) as caught:
        token()
    assert (str(caught.value), caught.value.kind) == (M.UNREACHABLE, "unreachable")
    assert box.keyring.held == {KEY: OLD} and not accounts.own()[ME].auth_expired


# --- Graph -------------------------------------------------------------------------------------------------------

def ask(do):
    async def go():
        async with M.Graph(ME) as graph:
            return await do(graph)
    return asyncio.run(go())


def test_a_read_is_asked_again_once_with_a_new_token(box):
    fake.connect(box)
    answers = [fake.error(401)]
    box.fail["GET /me"] = lambda: answers.pop() if answers else httpx.Response(200, json=box.profile)
    assert ask(lambda g: g.get("/me"))["mail"] == ME
    assert [r.headers.get("authorization") for r in box.requests if r.url.path == "/v1.0/me"] == [
        f"Bearer {ACCESS}-1", f"Bearer {ACCESS}-2"]
    box.fail["GET /me"] = lambda: fake.error(401)
    with pytest.raises(AuthError):
        ask(lambda g: g.get("/me"))
    assert not accounts.own()[ME].auth_expired                  # only the token endpoint decides that


def test_a_change_is_never_asked_again(box):
    fake.connect(box)
    for status in (401, 429, 500, 503):
        box.fail["PATCH /me/messages/a"] = lambda status=status: fake.error(status)
        before = len([p for p in box.paths() if p.startswith("PATCH")])
        with pytest.raises(MailError) as caught:
            ask(lambda g: g.change("PATCH", "/me/messages/a", body={}))
        fake.clean(str(caught.value))
        assert len([p for p in box.paths() if p.startswith("PATCH")]) == before + 1


@pytest.mark.parametrize("link", ["https://example.com/v1.0/me", "http://graph.microsoft.com/v1.0/me",
                                  "https://graph.microsoft.com.example.com/v1.0/me",
                                  "https://graph.microsoft.com/v1.0@example.com/", "//example.com/x#", ""])
def test_the_token_goes_to_graph_only(box, link):
    fake.connect(box)
    box.fail["GET /me/contacts"] = lambda: httpx.Response(200, json={"value": [], "@odata.nextLink": link})

    async def go(graph):
        return [page async for page in graph.pages("/me/contacts")]
    if not link:
        assert len(ask(go)) == 1
    else:
        with pytest.raises((MailError, AssertionError)):
            ask(go)
    assert {r.url.host for r in box.requests} <= {"login.microsoftonline.com", "graph.microsoft.com"}


def test_slow_down_is_respected_without_asking(box):
    fake.connect(box)
    box.fail["GET /me"] = lambda: fake.error(429, headers={"Retry-After": "60"})
    for _ in range(3):
        with pytest.raises(MailError) as caught:
            ask(lambda g: g.get("/me"))
        assert caught.value.kind == "provider_rate_limited"
    assert box.paths().count("GET /me") == 1


def test_no_more_than_four_at_once_for_one_mailbox(box):
    fake.connect(box)
    running = most = 0

    async def slow():
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.005)
        running -= 1
        return httpx.Response(200, json=box.profile)
    box.fail["GET /me"] = slow
    ask(lambda g: asyncio.gather(*(g.get("/me") for _ in range(12))))
    assert most == 4


def test_google_and_imap_accounts_are_untouched_by_all_this(box):
    accounts.save(Account("sam@example.test", "imap", detail={}), "invented-password")
    box.google["kim@example.test"] = {}
    box.client_path.unlink()
    assert set(accounts.own()) == {"sam@example.test"} and set(G.connected_accounts()) == {"kim@example.test"}
