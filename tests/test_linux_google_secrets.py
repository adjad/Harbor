"""Google sign-ins on Linux: what a sign-in may do, finishing one from a pasted address, and the
accounts whose saved sign-in can't be opened. That nothing secret reaches a file is
tests/test_linux_google_signin_storage.py's.

Everything is invented. The password store is held in memory and answers google_tokens the
way service/linux/secrets.py does; Google is a MockTransport."""
from __future__ import annotations

import asyncio
import json
import subprocess
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from service import gmail_source as G
from service import google_workspace as W
from service import hostplatform
from service.config import google_tokens as T
from service.providers.mail import accounts as mail_accounts
from service.providers.mail import memory
from service.tools import email_tools as E
from tests.fakes import linux_secrets

ME, OTHER = "robin@example.org", "sam@example.com"
CLIENT, SECRET = "invented-client.apps.example.test", "invented-client-secret"
OLD, NEW = "1//old-invented-refresh", "1//new-invented-refresh"
ACCESS_TOKEN = "invented-access-token"
SECRETS = (SECRET, OLD, NEW, ACCESS_TOKEN)
LOCKED = "Your keyring is locked. Unlock it in Settings, then try again."


class Store(linux_secrets.Keyring):
    """The shared fake, with the parts of the interface Google sign-ins also use."""

    def __init__(self):
        super().__init__()
        self.threads: set[str] = set()
        self.gate = threading.Event()       # cleared, a read waits: a keyring asking for its password
        self.gate.set()

    def get(self, service, account, *, prompt=False):
        self._off_loop()
        assert self.gate.wait(10)
        return super().get(service, account, prompt=prompt)

    def set(self, service, account, value, label=""):
        self._off_loop()
        super().set(service, account, value, label)

    def delete(self, service, account):
        self._off_loop()
        super().delete(service, account)

    def status(self, *, fresh=False):
        self._off_loop()
        if self.problem:
            return {"backend": "keyring", "state": "locked", "detail": str(self.problem)}
        return {"backend": "keyring", "state": "ready", "detail": ""}

    def _off_loop(self):
        """The plain calls block, so one on the event loop is a bug wherever it comes from."""
        self.threads.add(threading.current_thread().name)
        assert not T.on_loop(), "a password store call on the event loop"

    def launch(self, argv, input=None, **_kwargs):      # noqa: A002 - subprocess.run's own name
        """What the real module answers google_tokens' command lines with."""
        def answer(code, out=b""):
            return subprocess.CompletedProcess(argv, code, out, b"")
        words = input.decode().split() if argv[1:] == ["-i"] else argv[1:]
        service, account = words[words.index("-s") + 1], words[words.index("-a") + 1]
        try:
            if words[0] == "add-generic-password":
                self.set(service, account, words[words.index("-w") + 1])
                return answer(0)
            if words[0] == "delete-generic-password":
                gone = (service, account) not in self.held
                self.delete(service, account)
                return answer(T.NOT_FOUND if gone else 0)
            found = self.get(service, account)
        except self.SecretsError:
            return answer(51)
        return answer(T.NOT_FOUND) if found is None else answer(0, found.encode() + b"\n")

    def token(self, email):
        return self.held.get((T.SERVICE, T.account_name(email)))


def forget_memory():
    """A fresh start of the service: nothing held from the store."""
    T.forget_cache()
    for held in (G._client_secrets, G._secret_deletes, G._pending_deletes):
        held.clear()
    G._linux_problem, G._linux_hold_until, G._unsaved_signin = "", 0.0, None
    G._signin_lock = asyncio.Lock()


def settle_threads():
    for thread in threading.enumerate():
        if thread.name in ("gmail-keychain-sync", "google-token-read"):
            thread.join(10)


@pytest.fixture
def world(monkeypatch, tmp_path):
    home, session = tmp_path / "home", tmp_path / "session"
    home.mkdir()
    session.mkdir(0o700)
    monkeypatch.setattr(linux_secrets, "Keyring", Store)
    store = linux_secrets.install(monkeypatch)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(T, "LAUNCH", store.launch)
    for module in (G, W):
        monkeypatch.setattr(module, "MOE_DIR", home)
    monkeypatch.setattr(G, "CONFIG_PATH", home / "gmail.json")
    monkeypatch.setattr(G, "BUILTIN_CLIENT_PATH", home / "no-client.json")
    monkeypatch.setattr(W, "CONFIG_PATH", home / "mcp.json")
    monkeypatch.setattr(W, "CREDENTIALS_DIR", home / "google_workspace" / "credentials")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(session))
    monkeypatch.setattr(W, "manager", SimpleNamespace(servers={}, status=lambda: {"servers": []}))
    monkeypatch.setattr(mail_accounts, "PATH", home / "mail_accounts.json")
    for name, value in {"_pending_flow": None, "_flow_generation": 0, "_access": {}, "_epochs": {}, "_errors": {},
                        "_last": {}, "_authorization": {"state": "idle", "generation": 0, "error": ""}}.items():
        monkeypatch.setattr(G, name, value)
    monkeypatch.setattr(E, "_external_accounts", {})
    monkeypatch.setattr(E, "_persist_composed_sources", lambda: None)
    monkeypatch.setattr(E, "_recompose_all", lambda: None)
    monkeypatch.setattr(G, "_set_use_log_latch", lambda: None)

    async def nothing(*_a, **_k):
        return None
    monkeypatch.setattr(G, "_ensure_workspace", nothing)
    monkeypatch.setattr(G, "_after_connect", nothing)
    forget_memory()
    yield SimpleNamespace(home=home, session=session, store=store)
    settle_threads()
    forget_memory()


class Google:
    """Google's token, profile and revoke endpoints."""

    def __init__(self, monkeypatch, scopes=None, email=ME):
        self.scopes, self.email, self.token, self.posts = scopes, email, NEW, []
        self.asked: list[str] = []
        self.token_status, self.token_body, self.during = 200, None, None
        real = httpx.AsyncClient
        monkeypatch.setattr(G.httpx, "AsyncClient",
                            lambda **k: real(transport=httpx.MockTransport(self.answer), **k))

    def answer(self, request):
        if request.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": self.email})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.posts.append((str(request.url), form))
        if self.during:
            self.during()
        if self.token_body is not None or self.token_status != 200:
            return httpx.Response(self.token_status, json=self.token_body)
        return httpx.Response(200, json={"refresh_token": self.token, "access_token": ACCESS_TOKEN, "expires_in": 3600,
                                         "scope": " ".join(self.scopes or self.asked)})


@pytest.fixture
def google(world, monkeypatch):
    return Google(monkeypatch)


def entry(token=OLD, **more):
    return {"client_id": CLIENT, "client_secret": SECRET, "refresh_token": token, "scopes": [G.SCOPE],
            "workspace": True, "workspace_requested": True, **more}


def saved():
    return json.loads(G.CONFIG_PATH.read_text())


def connected(world, *emails, **more):
    """Accounts already connected the Linux way."""
    accounts = {}
    for email in emails or (ME,):
        G.store_client_secret(SECRET)
        G._store_token(email, OLD)
        accounts[email] = entry(**more)
    G._save_config({"client_id": CLIENT, "client_secret": SECRET, "accounts": accounts})


@pytest.fixture(autouse=True)
def no_listener(monkeypatch):
    """The loopback listener without a socket: `G.handler` is what it would call."""
    class Server:
        closed = False
        sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", 45678))]

        def close(self):
            self.closed = True

    async def start(handler, host, port):
        assert (host, port) == ("127.0.0.1", 0)
        G.handler = handler
        return Server()
    monkeypatch.setattr(G.asyncio, "start_server", start)
    yield
    if hasattr(G, "handler"):
        del G.handler


async def begin(google=None, **kwargs):
    """(query of the consent link, the address Google would send the browser to)."""
    url = await G.begin_authorization(CLIENT, kwargs.pop("secret", SECRET), **kwargs)
    asked = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    if google is not None:
        google.asked = asked["scope"].split()
    return asked, f"{asked['redirect_uri']}/?state={asked['state']}&code=invented-code&scope=x"


def sign_in(google, **kwargs):
    async def go():
        _, address = await begin(google, **kwargs)
        email = await G.complete_from_pasted_url(address)
        await asyncio.sleep(0)
        return email
    return asyncio.run(go())


# --- accounts whose sign-in can't be used ---------------------------------------------------

def test_the_event_loop_never_waits_for_the_store(world):
    connected(world)
    forget_memory()
    world.store.gate.clear()

    async def poll():
        first = G.connected_accounts()                 # Store raises if this reads it here
        waiting = G.locked_accounts()
        world.store.gate.set()
        for _ in range(200):
            if G.connected_accounts():
                break
            await asyncio.sleep(0.01)
        return first, waiting, G.connected_accounts()
    first, waiting, later = asyncio.run(poll())
    assert first == {} and waiting == {ME: G.OPENING_SIGNIN}
    assert later[ME]["refresh_token"] == OLD and "gmail-keychain-sync" in world.store.threads


def test_asking_which_accounts_are_locked_never_asks_the_store(world, monkeypatch):
    connected(world)
    forget_memory()
    for name in ("get", "set", "delete", "status"):
        monkeypatch.setattr(world.store, name, lambda *a, **k: pytest.fail("the store was asked"))
    assert G.locked_accounts() == {ME: G.OPENING_SIGNIN}


def test_a_reconnect_right_after_an_unlock_uses_the_accounts_own_client(world, google):
    connected(world)
    data = saved()
    del data["client_id"], data["client_secret_ref"]           # only the account names this client
    G.CONFIG_PATH.write_text(json.dumps(data))
    world.store.problem = world.store.SecretsLocked(LOCKED)
    forget_memory()
    G.load_config()
    assert G.locked_accounts() == {ME: LOCKED}
    client_id, secret, _ = G.reconnect_client(ME)
    assert (client_id, secret) == (CLIENT, "")
    world.store.problem = None
    T.forget_cache()
    asyncio.run(begin(google, secret=secret, login_hint=ME))
    assert G._pending_flow["client_secret"] == SECRET


def test_a_sign_in_missing_from_the_store_says_reconnect(world):
    connected(world)
    world.store.held.clear()
    forget_memory()
    assert G.connected_accounts() == {} and G.locked_accounts() == {ME: G.SIGNIN_MISSING}
    assert G.reconnect_client(ME) == (CLIENT, "", "user")       # still repairable


def test_a_disconnect_erases_mail_memory_once_on_linux_only(world, monkeypatch):
    erased = []
    monkeypatch.setattr(memory, "erase", lambda a: erased.append(a) or "erased 3")
    assert G.erase_account_data(ME, attachment_text=False)["mail_memory"] == "erased 3"
    assert erased == [ME]
    monkeypatch.setattr(memory, "erase", lambda a: 1 / 0)
    assert G.erase_account_data(ME, attachment_text=False)["mail_memory"] == "failed: ZeroDivisionError"
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert "mail_memory" not in G.erase_account_data(ME, attachment_text=False)


# --- what a sign-in may do --------------------------------------------------------------------

READ_SET = set(G._consent_scopes())


@pytest.mark.parametrize("access, extra", [
    ("", set()), ("read", set()), ("send", {G.SEND_SCOPE}),
    ("full", {G.SEND_SCOPE, G.EVENTS_SCOPE, G.CONTACTS_SCOPE})])
def test_each_consent_set_asks_for_exactly_its_scopes(world, google, access, extra):
    asked, _ = asyncio.run(begin(google, access=access))
    assert set(asked["scope"].split()) == READ_SET | extra


def test_an_unknown_set_is_refused(world, google):
    with pytest.raises(G.GmailError):
        asyncio.run(begin(google, access="everything"))


def test_a_reconnect_asks_for_the_accounts_own_set_or_a_larger_one(world, google):
    sign_in(google, access="send")
    assert saved()["accounts"][ME]["access"] == "send"
    asked, _ = asyncio.run(begin(google, login_hint=ME))
    assert G.SEND_SCOPE in asked["scope"].split() and G.EVENTS_SCOPE not in asked["scope"].split()
    asked, _ = asyncio.run(begin(google, login_hint=ME, access="full"))
    assert G.EVENTS_SCOPE in asked["scope"].split()


def test_an_unticked_box_still_connects_and_stays_out_of_the_accounts_scopes(world, google, monkeypatch):
    google.scopes = READ_SET | {G.EVENTS_SCOPE, G.CONTACTS_SCOPE}           # send was unticked
    sign_in(google, access="full")
    scopes = saved()["accounts"][ME]["scopes"]
    assert G.SEND_SCOPE not in scopes and {G.EVENTS_SCOPE, G.CONTACTS_SCOPE} <= set(scopes)
    assert "isn't allowed to send" in G.missing_access(ME, "send")
    assert G.missing_access(ME, "calendar") == G.missing_access(ME, "contacts") == G.missing_access(ME, "read") == ""
    monkeypatch.setattr(W, "find_uvx", lambda: "/invented/uvx")
    row = G.status()["accounts"][0]
    assert row["access"] == "read" and row["can_send"] is False
    asked, _ = asyncio.run(begin(google, login_hint=ME))                    # and is offered again
    assert G.SEND_SCOPE in asked["scope"].split()


def test_unticking_calendar_changes_keeps_sending(world, google):
    google.scopes = READ_SET | {G.SEND_SCOPE}
    sign_in(google, access="full")
    assert G.missing_access(ME, "send") == "" and "calendar" in G.missing_access(ME, "calendar")
    assert G.status()["accounts"][0]["access"] == "send" and G.status()["accounts"][0]["can_send"]


def test_unticking_mail_is_refused_and_stores_nothing(world, google):
    google.scopes = READ_SET - {G.SCOPE}
    with pytest.raises(G.GmailError, match="read access"):
        sign_in(google)
    assert world.store.held == {} and not G.CONFIG_PATH.exists()


def test_missing_access_says_why(world):
    assert "isn't connected" in G.missing_access(ME, "send")
    connected(world)
    world.store.problem = world.store.SecretsLocked(LOCKED)
    forget_memory()
    G.load_config()
    assert G.missing_access(ME, "send") == LOCKED


def test_an_address_connected_as_another_mailbox_is_refused(world, google, monkeypatch):
    monkeypatch.setattr(mail_accounts, "own", lambda: {ME: object()})
    with pytest.raises(G.GmailError, match="already connected"):
        sign_in(google)
    assert world.store.held == {}


# --- the pasted address ------------------------------------------------------------------------

def test_a_wrong_address_is_refused_and_the_right_one_still_works(world, google):
    async def go():
        asked, good = await begin(google)
        state = asked["state"]
        wrong = [
            "", None, "not an address", good.replace("http://", "https://"), good.replace("127.0.0.1", "localhost"),
            good.replace("127.0.0.1", "127.0.0.1.example.org"), good.replace("45678", "45679"),
            good.replace(":45678", ""), good.replace(":45678", ":notaport"), good.replace("127.0.0.1", "x@127.0.0.1"),
            good.replace("/?", "/elsewhere?"), good.replace(state, state[:-1]), good.replace(state, ""),
            good.replace(state, state + "é"), good + f"&state={state}", good + "&code=second",
            good.replace("code=", "nothing="), good + "&a=1" * 40, good + "&pad=" + "x" * 9000]
        for url in wrong:
            with pytest.raises(G.GmailError) as caught:
                await G.complete_from_pasted_url(url)
            assert str(caught.value) == G.WRONG_PAGE, url
        assert not google.posts
        return await G.complete_from_pasted_url(f"  {good}\n")
    assert asyncio.run(go()) == ME
    form = google.posts[0][1]
    assert form["code"] == "invented-code" and len(form["code_verifier"]) > 40
    assert form["redirect_uri"] == "http://127.0.0.1:45678"


def test_the_state_is_compared_in_constant_time(world, google, monkeypatch):
    compared = []
    real = G.secrets.compare_digest
    monkeypatch.setattr(G.secrets, "compare_digest", lambda a, b: compared.append((a, b)) or real(a, b))
    sign_in(google)
    assert any(a == b and len(a) > 20 for a, b in compared)


def test_a_pasted_address_works_once(world, google):
    async def go():
        _, good = await begin(google)
        both = await asyncio.gather(G.complete_from_pasted_url(good), G.complete_from_pasted_url(good),
                                    return_exceptions=True)
        with pytest.raises(G.GmailError, match="has ended"):
            await G.complete_from_pasted_url(good)
        return both
    first, second = asyncio.run(go())
    assert first == ME and isinstance(second, G.GmailError) and len(google.posts) == 1


def test_a_failed_exchange_uses_the_address_up_and_shows_nothing_google_said(world, google):
    google.token_status, google.token_body = 400, {"error": "invalid_grant", "error_description": "quoted from Google"}

    async def go():
        _, good = await begin(google)
        with pytest.raises(G.GmailError) as caught:
            await G.complete_from_pasted_url(good)
        with pytest.raises(G.GmailError, match="has ended"):
            await G.complete_from_pasted_url(good)
        return str(caught.value)
    assert "quoted" not in asyncio.run(go()) and len(google.posts) == 1


def test_an_expired_or_replaced_flow_is_over(world, google):
    async def go():
        _, first = await begin(google)
        _, second = await begin(google)
        with pytest.raises(G.GmailError):                      # the first one's state
            await G.complete_from_pasted_url(first)
        G._pending_flow["deadline"] = time.monotonic() - 1
        with pytest.raises(G.GmailError, match="has ended"):
            await G.complete_from_pasted_url(second)
        _, third = await begin(google, timeout=0.02)
        await asyncio.sleep(0.1)
        with pytest.raises(G.GmailError, match="has ended"):
            await G.complete_from_pasted_url(third)
    asyncio.run(go())
    assert not google.posts and world.store.held == {}


def test_a_declined_consent_is_said_plainly(world, google):
    async def go():
        asked, _ = await begin(google)
        await G.complete_from_pasted_url(f"{asked['redirect_uri']}/?state={asked['state']}&error=access_denied")
    with pytest.raises(G.GmailError, match="cancelled"):
        asyncio.run(go())
    assert G._authorization["state"] == "failed" and not google.posts


def test_the_listener_finishes_the_same_sign_in_and_then_the_paste_is_over(world, google):
    class Writer:
        data = b""

        def write(self, data):
            self.data += data

        async def drain(self):
            pass

        def close(self):
            pass

    async def go():
        _, good = await begin(google)
        target = good.split("45678", 1)[1]
        reader = asyncio.StreamReader()
        reader.feed_data(f"GET {target} HTTP/1.1\r\n\r\n".encode())
        writer = Writer()
        await G.handler(reader, writer)
        with pytest.raises(G.GmailError, match="has ended"):
            await G.complete_from_pasted_url(good)
        return writer.data
    assert b"Google connected" in asyncio.run(go()) and G.connected_accounts()[ME]["refresh_token"] == NEW


# --- wording -------------------------------------------------------------------------------------

def test_nothing_shown_names_a_place_linux_does_not_have(world, monkeypatch):
    connected(world, ME, OTHER, auth_expired=5)
    monkeypatch.setattr(W, "find_uvx", lambda: "")
    shown = json.dumps(G.status(), ensure_ascii=False) + W.route_arguments(
        {"properties": {"user_google_email": {}}}, {}) + json.dumps(asyncio.run(W.signin(ME)))
    for word in ("Keychain", "Privacy", "this Mac", "brew", "notch", "System Settings"):
        assert word not in shown, word
    assert "Reconnect in Settings" in shown and not any(value in shown for value in SECRETS)


def test_a_locked_account_is_listed_with_the_reason(world):
    connected(world)
    world.store.problem = world.store.SecretsLocked(LOCKED)
    forget_memory()
    status = G.status()
    assert status["connected"] is False and status["has_secret"]
    row = status["accounts"][0]
    assert (row["email"], row["state"], row["message"], row["can_send"]) == (ME, "locked", LOCKED, False)


# --- the Mac is as it was ------------------------------------------------------------------------------

def test_a_mac_asks_for_the_same_consent_and_keeps_its_file_as_it_was(world, monkeypatch, google):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    asked, good = asyncio.run(begin(google, access="full"))
    assert set(asked["scope"].split()) == READ_SET and set(G._pending_flow) == {"server"}
    with pytest.raises(G.GmailError, match="has ended"):
        asyncio.run(G.complete_from_pasted_url(good))
    monkeypatch.setattr(T, "LAUNCH", T._real_launch)              # refused: Keychain unavailable
    G._save_config({"client_id": CLIENT, "client_secret": SECRET, "accounts": {ME: entry()}})
    assert saved()["accounts"][ME]["refresh_token"] == OLD and saved()["client_secret"] == SECRET
    assert G.locked_accounts() == {}
    assert G._say("Settings ▸ Privacy on this Mac") == "Settings ▸ Privacy on this Mac"
    assert "access" not in G.status()["accounts"][0]
