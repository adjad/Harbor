"""Linux: a Google refresh token or client secret never reaches a file, not even briefly.

The real service/linux/secrets.py runs over a stand-in keyring and, where its packages are
installed, over its real encrypted file. Google is a MockTransport. Every value is invented.
`disk` checks each write as it is made and reads every file under the test's home, data and
runtime folders at each sync, rename and removal, and again at the end; what was printed and
logged is checked too."""
from __future__ import annotations

import asyncio
import builtins
import io
import json
import os
import sys
import threading
import types
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from service import gmail_source as G
from service import google_workspace as W
from service import hostplatform
from service import mcp
from service.config import google_tokens as T
from service.linux import secrets as S
from service.tools import email_tools as E
from tests.test_linux_secrets import PASSPHRASE, FakeRing, ring  # noqa: F401 - `ring` is a fixture

ME, OTHER = "robin@example.org", "sam@example.com"
CLIENT, SECRET, SECRET_2 = "invented.apps.example.test", "invented-client-secret-1", "invented-client-secret-2"
OLD, OLDER, NEW = "1//invented-refresh-old", "1//invented-refresh-older", "1//invented-refresh-new"
ACCESS = "invented-access-token"
VALUES = (SECRET, SECRET_2, OLD, OLDER, NEW, ACCESS)


class Crash(BaseException):
    """The process ended here."""


class Disk:
    """Everything written below `root`, as it is written."""

    def __init__(self, root, monkeypatch):
        self.root, self.seeded, self.found, self.looks = root, {}, [], 0
        real_open, real_fdopen, real_write = builtins.open, os.fdopen, os.write
        real_os_open = os.open
        self.read, self.names = real_open, {}

        def checked(data, where):
            raw = data.encode() if isinstance(data, str) else bytes(data)
            self.found += [(where, value) for value in VALUES if value.encode() in raw]

        def watched(handle, where):
            if handle.writable():
                write = handle.write
                handle.write = lambda data: (checked(data, where), write(data))[1]
            return handle

        def os_open(path, flags, *args, **kwargs):
            fd = real_os_open(path, flags, *args, **kwargs)
            self.names[fd] = str(path)
            return fd

        def after(real):
            def call(*args, **kwargs):
                self.look()
                try:
                    return real(*args, **kwargs)
                finally:
                    self.look()
            return call
        monkeypatch.setattr(os, "open", os_open)
        monkeypatch.setattr(os, "write", lambda fd, data: (checked(data, self.names.get(fd, "")),
                                                           real_write(fd, data))[1])
        monkeypatch.setattr(os, "fdopen", lambda fd, *a, **k: watched(real_fdopen(fd, *a, **k), self.names.get(fd, "")))
        for module in (builtins, io):
            monkeypatch.setattr(module, "open", lambda f, *a, **k: watched(real_open(f, *a, **k), str(f)))
        for name in ("fsync", "replace", "rename", "unlink", "link"):
            monkeypatch.setattr(os, name, after(getattr(os, name)))

    def files(self):
        found = {}
        for folder, _, names in os.walk(self.root):
            for name in names:
                path = os.path.join(folder, name)
                try:
                    with self.read(path, "rb") as handle:
                        found[path] = handle.read()
                except OSError:
                    pass                       # gone meanwhile
        return found

    def look(self):
        self.looks += 1
        for path, raw in self.files().items():
            if self.seeded.get(path) != raw:
                self.found += [(path, value) for value in VALUES if value.encode() in raw]

    def seed(self, path, data):
        """A file an older build left: allowed exactly as it is, and nowhere else."""
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(data).encode()
        with self.read(path, "wb") as handle:
            handle.write(raw)
        self.seeded[str(path)] = raw
        return raw

    def clean(self):
        """Nothing secret is left at all, the files that were there before included."""
        self.seeded.clear()
        self.look()
        assert self.found == []


class Store:
    """What a test does to the password store."""

    def __init__(self, kind, fake):
        self.kind, self.fake = kind, fake

    def lock(self):
        if self.kind == "file":
            S._FILE._key = S._FILE._salt = None
        self.fake.locked = True
        S._status = None

    def unlock(self):
        """As Settings does it: the real route, and nothing reset by hand."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from service.linux.features import security
        app = FastAPI()
        for router in security.routers():
            app.include_router(router)
        answer = TestClient(app).post(f"{security.router.prefix}/unlock",
                                      json={"passphrase": PASSPHRASE} if self.kind == "file" else {})
        assert answer.status_code == 200 and answer.json()["state"] == "ready", answer.text
        wait()                                 # what the unlock set off

    @property
    def locked(self):
        return S.FILE_LOCKED if self.kind == "file" else S.KEYRING_LOCKED

    def token(self, email=ME):
        return S.get(T.SERVICE, T.account_name(email))

    def secret(self, value=SECRET):
        return S.get(T.SERVICE, G._secret_ref(value))


class Google:
    def __init__(self, monkeypatch):
        self.email, self.token, self.during, self.posts = ME, NEW, lambda: None, []
        self.revoke = lambda: httpx.Response(200)
        self.profile = lambda: httpx.Response(200, json={"emailAddress": self.email})
        real = httpx.AsyncClient
        monkeypatch.setattr(G.httpx, "AsyncClient",
                            lambda **kw: real(transport=httpx.MockTransport(self.answer), **kw))

    def answer(self, request):
        if request.url.path.endswith("/profile"):
            return self.profile()
        self.posts.append({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
        if "revoke" in str(request.url):
            return self.revoke()
        self.during()
        return httpx.Response(200, json={"refresh_token": self.token, "access_token": ACCESS,
                                         "expires_in": 3600, "scope": " ".join(G._consent_scopes())})

    @property
    def asked_to_end(self):
        return [post["token"] for post in self.posts if set(post) == {"token"}]


def unreachable():
    raise httpx.ConnectError("no network")


def restart():
    """A new process: nothing held in memory."""
    wait()
    T.forget_cache()
    G._pending_deletes.clear()
    for name in ("_client_secrets", "_ended", "_tokens_gone", "_tokens_unusable", "_secrets_gone", "_elsewhere", "_answered"):
        getattr(G, name).clear()
    G._linux_problem, G._linux_hold_until, G._unsaved_signin = "", 0.0, None
    G._revoke_hold_until, G._signin_note = 0.0, ""
    S._listeners.clear()
    G._signin_lock = asyncio.Lock()


def wait():
    for thread in threading.enumerate():
        if thread.name in ("gmail-keychain-sync", "google-token-read"):
            thread.join(20)


@pytest.fixture(params=["keyring", "file"])
def world(request, ring, monkeypatch, tmp_path, capsys, caplog):  # noqa: F811
    if request.param == "file":
        if sys.platform.startswith("linux"):
            import cryptography  # noqa: F401 - Linux CI installs it: there these tests never skip
        pytest.importorskip("cryptography")
        ring.present = False
        S._FILE.create(PASSPHRASE)
    home, runtime = tmp_path / "home" / ".moe", tmp_path / "runtime"
    home.mkdir(parents=True)
    runtime.mkdir(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "home"))
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(T, "LAUNCH", lambda argv, **kw: S.security_command(argv[1:], kw.get("input")))
    for module in (G, W):
        monkeypatch.setattr(module, "MOE_DIR", home)
    monkeypatch.setattr(G, "CONFIG_PATH", home / "gmail.json")
    monkeypatch.setattr(G, "BUILTIN_CLIENT_PATH", home / "none.json")
    monkeypatch.setattr(W, "CONFIG_PATH", home / "mcp.json")
    monkeypatch.setattr(mcp, "CONFIG_PATH", home / "mcp.json")
    monkeypatch.setattr(W, "CREDENTIALS_DIR", home / "google_workspace" / "credentials")
    monkeypatch.setattr(W, "find_uvx", lambda: "/usr/bin/true")
    for name, value in {"_pending_flow": None, "_flow_generation": 0, "_access": {}, "_epochs": {}, "_errors": {},
                        "_last": {}, "_authorization": {"state": "idle", "generation": 0, "error": ""}}.items():
        monkeypatch.setattr(G, name, value)
    monkeypatch.setattr(E, "_external_accounts", {})
    for name in ("_persist_composed_sources", "_recompose_all"):
        monkeypatch.setattr(E, name, lambda: None)
    monkeypatch.setattr(G, "_set_use_log_latch", lambda: None)
    monkeypatch.setattr(G, "erase_account_data", lambda a, **k: {"mail": "erased"})
    monkeypatch.setattr(G, "_erase_attachment_text", lambda a: "erased 0")

    async def nothing(*_a, **_k):
        return None
    monkeypatch.setattr(G, "_after_connect", nothing)

    async def no_process(*_a, **_k):
        raise AssertionError("a server was started")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_process)

    async def listen(handler, host, port):
        made.handler = handler
        return types.SimpleNamespace(
            close=lambda: None, sockets=[types.SimpleNamespace(getsockname=lambda: ("127.0.0.1", 45678))])
    monkeypatch.setattr(G.asyncio, "start_server", listen)
    restart()
    made = types.SimpleNamespace(home=home, runtime=runtime, store=Store(request.param, ring),
                                 google=Google(monkeypatch), disk=Disk(tmp_path, monkeypatch))
    yield made
    wait()
    made.disk.look()
    assert made.disk.looks and made.disk.found == []
    shown = capsys.readouterr()
    printed = shown.out + shown.err + caplog.text
    assert not [value for value in VALUES if value in printed]
    restart()


def entry(token=OLD, secret=SECRET, **more):
    return {"client_id": CLIENT, "client_secret": secret, "refresh_token": token, "scopes": [G.SCOPE],
            "workspace": True, **more}


def plain(world, accounts=None, **top):
    return world.disk.seed(G.CONFIG_PATH, {"client_id": CLIENT, "client_secret": SECRET,
                                           "accounts": {ME: entry()} if accounts is None else accounts, **top})


def saved():
    return json.loads(G.CONFIG_PATH.read_text())


def only_left(email, secret, key=G.UNUSED_KEY):
    """gmail.json holds nothing but the names of what may still be in the store."""
    return saved() == {key: sorted([T.account_name(email), G._secret_ref(secret)])}


def tokens():
    return {email: (item["refresh_token"], item["client_secret"]) for email, item in G.connected_accounts().items()}


def sign_in(world, email=ME, token=NEW, secret=SECRET, **kwargs):
    """A whole sign-in. What the browser page and status() say; "" when it worked."""
    world.google.email, world.google.token = email, token

    class Page:
        text = b""

        def write(self, data):
            self.text += data

        async def drain(self):
            pass

        def close(self):
            pass

    async def go():
        url = await G.begin_authorization(CLIENT, secret, **kwargs)
        world.asked = {key: value for key, [value] in parse_qs(urlparse(url).query).items()}
        state = world.asked["state"]
        reader, page = asyncio.StreamReader(), Page()
        reader.feed_data(f"GET /?state={state}&code=invented-code HTTP/1.1\r\n".encode())
        await world.handler(reader, page)
        await asyncio.sleep(0)
        return page.text.decode()
    shown = asyncio.run(go())
    wait()
    assert not any(value in shown for value in VALUES)
    if G._authorization["state"] == "connected":
        return ""
    return G._authorization["error"]


# --- signing in -----------------------------------------------------------------------

def test_a_new_sign_in_a_second_account_and_a_reconnect(world):
    assert sign_in(world, ME, OLD) == ""
    assert sign_in(world, OTHER, OLDER, SECRET_2) == ""
    assert sign_in(world, ME, NEW, login_hint=ME) == ""
    assert tokens() == {ME: (NEW, SECRET), OTHER: (OLDER, SECRET_2)}
    assert world.store.token() == NEW and world.store.token(OTHER) == OLDER
    item = saved()["accounts"][ME]
    assert "refresh_token" not in item and "client_secret" not in item
    assert item["refresh_token_fingerprint"] == T.fingerprint(NEW)
    assert G.CONFIG_PATH.stat().st_mode & 0o777 == 0o600
    restart()
    assert tokens() == {ME: (NEW, SECRET), OTHER: (OLDER, SECRET_2)}
    world.disk.clean()


# Written out, so a scope added or dropped anywhere is seen here: Google's review is of this list.
AUTH = "https://www.googleapis.com/auth/"
LINUX_ASKS = [AUTH + name for name in (
    "gmail.readonly", "calendar.readonly", "drive.readonly", "contacts.readonly", "tasks.readonly", "tasks")]
MAC_ASKS = [AUTH + name for name in (
    "gmail.readonly", "calendar.readonly", "drive.readonly", "documents.readonly", "spreadsheets.readonly",
    "presentations.readonly", "chat.messages.readonly", "chat.spaces.readonly", "tasks.readonly",
    "contacts.readonly", "tasks")]


def consent(secret=SECRET) -> dict:
    """The page Google is asked to show."""
    url = asyncio.run(G.begin_authorization(CLIENT, secret))
    wait()
    return {key: value for key, [value] in parse_qs(urlparse(url).query).items()}


def test_linux_asks_for_exactly_these_scopes(world, monkeypatch):
    assert consent()["scope"].split() == LINUX_ASKS
    # One added for the Mac does not arrive here by itself.
    monkeypatch.setattr(W, "WORKSPACE_SCOPES", (*W.WORKSPACE_SCOPES, AUTH + "new.readonly"))
    assert consent()["scope"].split() == LINUX_ASKS


def test_a_mac_asks_for_exactly_what_it_always_did(world, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert consent()["scope"].split() == MAC_ASKS


def test_only_what_was_asked_for_can_be_called_not_shared(world):
    assert sign_in(world) == ""
    [row] = G.status()["accounts"]
    assert row["workspace_declined"] == [] and G.account_note(row) == ""
    data = saved()
    data["accounts"][ME]["scopes"].remove(AUTH + "drive.readonly")
    G.CONFIG_PATH.write_text(json.dumps(data))
    [row] = G.status()["accounts"]
    assert row["workspace_declined"] == [AUTH + "drive.readonly"]
    assert "Drive" in G.account_note(row) and "Docs" not in G.account_note(row)


def test_the_answer_comes_back_to_this_computer_only_and_is_useless_to_anybody_else(world):
    import base64
    import hashlib
    asked = consent()
    assert asked["redirect_uri"] == "http://127.0.0.1:45678" and asked["code_challenge_method"] == "S256"
    assert len(asked["state"]) >= 32 and not any(value in str(asked) for value in VALUES)
    assert sign_in(world) == ""
    [post] = world.google.posts
    # The verifier, without which Google gives nothing for the code, was in no address.
    digest = base64.urlsafe_b64encode(hashlib.sha256(post["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert post["code_verifier"] not in str(world.asked) and world.asked["code_challenge"] == digest


def test_an_answer_with_another_state_is_dropped_and_the_sign_in_goes_on(world):
    class Page:
        text, closed = b"", False

        def write(self, data):
            self.text += data

        async def drain(self):
            pass

        def close(self):
            self.closed = True

    async def go():
        await G.begin_authorization(CLIENT, SECRET)
        pages = []
        for line in ("GET /?state=guess&code=stolen HTTP/1.1", "GET /?code=stolen HTTP/1.1", "GET / HTTP/1.1", "junk"):
            reader, page = asyncio.StreamReader(), Page()
            reader.feed_data(line.encode() + b"\r\n")
            await world.handler(reader, page)
            pages.append((page.text, page.closed))
        return pages
    assert asyncio.run(go()) == [(b"", True)] * 4
    wait()
    assert world.google.posts == [] and G._authorization["state"] == "authorizing"


def test_a_replaced_client_secret_leaves_the_store(world):
    sign_in(world, ME, OLD, SECRET)
    sign_in(world, ME, NEW, SECRET_2)
    G.keychain_sync()
    assert world.store.secret(SECRET) is None and world.store.secret(SECRET_2) == SECRET_2


def test_every_other_save_keeps_to_names(world):
    sign_in(world)
    assert G.set_workspace(ME, False) == {"ok": True}
    G._mark_expired(ME, G.connected_accounts()[ME])
    assert G.adopt_workspace_updates({ME: {"scopes": [G.SCOPE]}}) == 1
    restart()
    assert tokens() == {ME: (NEW, SECRET)} and G.connected_accounts()[ME]["auth_expired"]
    with pytest.raises(G.GmailError):
        G.adopt_workspace_updates({ME: {"refresh_token": OLDER}})      # never stored, so never saved
    world.disk.clean()


def test_a_save_made_before_the_secrets_are_read_loses_none_of_them(world):
    sign_in(world, ME)
    sign_in(world, OTHER, OLDER, SECRET_2)
    restart()

    async def early():
        G._save_config(G.load_config())
    asyncio.run(early())
    wait()
    assert tokens() == {ME: (NEW, SECRET), OTHER: (OLDER, SECRET_2)}


# --- the store refuses ------------------------------------------------------------------

def test_without_any_keyring_the_sign_in_stops_before_google(world):
    if world.store.kind == "file":
        pytest.skip("this store needs no keyring")
    world.store.fake.present = False
    with pytest.raises(G.GmailError) as caught:
        sign_in(world)
    assert str(caught.value) == S.NO_STORE
    assert not world.google.posts and not G.CONFIG_PATH.exists()


def test_with_a_locked_store_the_sign_in_stops_before_google(world):
    world.store.lock()
    with pytest.raises(G.GmailError) as caught:
        sign_in(world)
    assert str(caught.value) == world.store.locked
    assert not world.google.posts and not G.CONFIG_PATH.exists()


def test_a_store_that_fails_while_saving_fails_the_sign_in_in_its_own_words(world):
    world.google.during = world.store.lock
    assert sign_in(world) == f"{world.store.locked} {G.GRANT_LEFT}"
    assert only_left(ME, SECRET) and G.connected_accounts() == {} and world.google.asked_to_end == []
    world.store.unlock()
    G.load_config()
    assert not G.CONFIG_PATH.exists() and world.store.token() is None and world.store.secret() is None


def full_once_named(real):
    """A disk that fills up just as gmail.json would name the account."""
    def write(data):
        if data.get("accounts"):
            raise OSError("no space")
        real(data)
    return write


def test_a_sign_in_that_could_not_be_undone_is_deleted_without_asking_google(world, monkeypatch):
    """Ending it at Google would also end this person's sign-in on their Mac."""
    real = S.delete

    def refused(service, account, **kwargs):
        if account == T.account_name(ME):
            raise S.SecretsUnavailable("The keyring can't say.")
        return real(service, account, **kwargs)
    with monkeypatch.context() as broken:
        broken.setattr(G, "_write_file", full_once_named(G._write_file))
        broken.setattr(S, "delete", refused)
        assert sign_in(world) != ""
    assert world.store.token() == NEW and saved() == {G.UNUSED_KEY: [T.account_name(ME)]}
    restart()
    G.load_config()
    assert world.store.token() is None and not G.CONFIG_PATH.exists() and world.google.asked_to_end == []


def test_a_disconnect_left_to_finish_still_ends_the_sign_in_at_google(world):
    """It was the person's own choice, so a failed sign-in after it doesn't change that."""
    sign_in(world)
    world.store.lock()
    restart()
    asyncio.run(G.disconnect(ME))
    G.note_unused({T.account_name(ME)})
    assert G.UNUSED_KEY not in saved()
    world.store.unlock()
    G.load_config()
    assert world.google.asked_to_end == [NEW] and world.store.token() is None


def test_reset_deletes_a_never_used_sign_in_without_asking_google(world):
    G.note_unused({T.account_name(ME)})
    S.set(T.SERVICE, T.account_name(ME), NEW)
    count, said = reset_google()
    assert world.store.token() is None and world.google.asked_to_end == [] and said == ""


def test_reset_deletes_a_never_used_sign_in_without_asking_google_after_a_failed_disconnect(world, monkeypatch):
    sign_in(world, OTHER, OLDER)
    G.note_unused({T.account_name(ME)})
    S.set(T.SERVICE, T.account_name(ME), NEW)

    async def refused(_account):
        raise G.StoreRefused("invented")
    monkeypatch.setattr(G, "disconnect", refused)
    _, said = reset_google()
    assert world.store.token() is None and world.google.asked_to_end == [OLDER] and "didn't confirm" not in said


def test_a_reconnect_whose_old_sign_in_could_not_be_put_back(world, monkeypatch):
    sign_in(world, ME, OLD)
    real = S.set

    def refused(service, account, value, *args, **kwargs):
        if value == OLD:
            raise S.SecretsUnavailable("The keyring can't say.")
        return real(service, account, value, *args, **kwargs)
    with monkeypatch.context() as broken:
        broken.setattr(G, "_write_file", lambda data: (_ for _ in ()).throw(OSError("no space")))
        broken.setattr(S, "set", refused)
        assert sign_in(world, ME, NEW) != ""
    restart()
    G.load_config()
    assert G.unread_accounts() == {ME: G.TOKEN_UNUSABLE} and G.status()["accounts"][0]["message"] == G.TOKEN_UNUSABLE
    assert sign_in(world, ME, NEW) == "" and G.unread_accounts() == {}


def test_a_failed_reconnect_keeps_the_sign_in_that_was_there(world):
    sign_in(world, ME, OLD)
    before = G.CONFIG_PATH.read_bytes()
    world.google.during = world.store.lock
    assert sign_in(world, ME, NEW) == world.store.locked
    assert G.CONFIG_PATH.read_bytes() == before
    world.store.unlock()
    restart()
    assert tokens() == {ME: (OLD, SECRET)}


def test_a_store_that_reads_back_a_wrong_value_fails_the_sign_in(world, monkeypatch):
    real = S.get

    def wrong(service, account, **kwargs):
        value = real(service, account, **kwargs)
        return value and value + "x"
    monkeypatch.setattr(S, "get", wrong)
    assert sign_in(world) == f"{G.SIGNIN_NOT_SAVED} {G.GRANT_LEFT}"
    assert not G.CONFIG_PATH.exists()
    plain_bytes = plain(world)
    restart()
    assert tokens() == {} and G.CONFIG_PATH.read_bytes() == plain_bytes


def test_a_store_error_nobody_planned_is_never_repeated(world, monkeypatch):
    def broken(service, account, value, *args, **kwargs):
        raise RuntimeError(f"the bus said {value}")
    monkeypatch.setattr(S, "set", broken)
    assert sign_in(world) == f"{G.SIGNIN_NOT_SAVED} {G.GRANT_LEFT}" and not G.CONFIG_PATH.exists()


def test_a_file_that_cannot_be_written_undoes_what_was_stored(world, monkeypatch):
    sign_in(world, ME, OLD)
    real = G._write_file

    def full(data):
        raise OSError("no space")
    monkeypatch.setattr(G, "_write_file", full)
    assert sign_in(world, ME, NEW) != "" and sign_in(world, OTHER, OLDER, SECRET_2) != ""
    monkeypatch.setattr(G, "_write_file", real)
    G.keychain_sync()
    assert world.store.token() == OLD and world.store.token(OTHER) is None and world.store.secret(SECRET_2) is None
    restart()
    assert tokens() == {ME: (OLD, SECRET)}


def test_a_sign_in_replaced_while_google_answers_leaves_nothing(world):
    def replaced():
        G._flow_generation += 1
    world.google.during = replaced
    sign_in(world)
    G.keychain_sync()
    assert not G.CONFIG_PATH.exists() and world.store.token() is None and world.store.secret() is None


def test_a_crash_between_storing_and_writing(world, monkeypatch):
    real = G._write_file

    def crash(data):
        if data.get("accounts"):
            raise Crash
        real(data)
    monkeypatch.setattr(G, "_write_file", crash)
    with monkeypatch.context() as dead:        # nothing runs after a crash
        dead.setattr(G, "_undo_unsaved_signin", lambda: None)
        dead.setattr(G, "_note_unused_signin", lambda client: asyncio.sleep(0))
        with pytest.raises(Crash):
            sign_in(world)
    monkeypatch.setattr(G, "_write_file", real)
    restart()
    assert only_left(ME, SECRET) and world.store.token() == NEW and not world.google.asked_to_end
    assert G.connected_accounts() == {}        # the next start deletes it, and Google isn't asked
    assert world.google.asked_to_end == [] and world.store.token() is None and world.store.secret() is None
    assert not G.CONFIG_PATH.exists()
    assert sign_in(world) == "" and tokens() == {ME: (NEW, SECRET)}
    world.disk.clean()


# --- a sign-in that comes to nothing -----------------------------------------------------

def declined():
    return httpx.Response(403, json={"error": {"message": "The Gmail API is off."}})


def test_a_failed_sign_in_is_never_ended_at_google_and_says_so(world):
    """Ending it would also end this person's sign-in on a Mac, which Harbor can't see."""
    world.google.profile = declined
    shown = sign_in(world)
    assert G.PROFILE_REFUSED in shown and "is off." not in shown          # Harbor's words, not Google's
    assert G.GRANT_LEFT in shown and "other computers" in shown
    assert world.google.asked_to_end == [] and not G.CONFIG_PATH.exists()
    assert G.status()["last_error"] == G.GRANT_LEFT
    world.google.profile = lambda: httpx.Response(200, json={"emailAddress": ME})
    assert sign_in(world) == "" and G.GRANT_LEFT not in G.status()["last_error"]


def test_a_failed_sign_in_never_ends_one_that_is_in_use(world, monkeypatch):
    """Google keeps one consent for an account and an app: ending the new one ends both."""
    sign_in(world, ME, OLD)
    with monkeypatch.context() as broken:
        broken.setattr(G, "_save_config", lambda *a, **k: (_ for _ in ()).throw(OSError("no space")))
        assert sign_in(world, ME, NEW) != "" and G.GRANT_LEFT not in G.status()["last_error"]
    world.google.profile = declined            # whose it was is not known
    assert G.GRANT_LEFT in sign_in(world, OTHER, OLDER)
    assert world.google.asked_to_end == [] and tokens() == {ME: (OLD, SECRET)}


def test_a_disconnect_while_google_answers_keeps_nothing_of_that_sign_in(world):
    def stopped():
        G._flow_generation += 1
        G._authorization.update(state="cancelled", error="Sign-in cancelled by disconnect")
    world.google.during = stopped
    assert sign_in(world) == f"Sign-in cancelled by disconnect. {G.GRANT_LEFT}"
    assert world.google.asked_to_end == [] and G.connected_accounts() == {} and world.store.token() is None


def test_a_disconnect_during_the_store_check_stops_the_sign_in(world, monkeypatch):
    real = G._prepare_signin

    async def go():
        loop = asyncio.get_running_loop()

        def slow(*args):
            asyncio.run_coroutine_threadsafe(G.disconnect(""), loop).result(20)
            return real(*args)
        monkeypatch.setattr(G, "_prepare_signin", slow)
        with pytest.raises(G.GmailError, match="stopped"):
            await G.begin_authorization(CLIENT, SECRET)
    asyncio.run(go())
    assert G._pending_flow is None and G._authorization["state"] == "cancelled"


def test_no_stray_connection_ends_the_sign_in(world, monkeypatch):
    """Silent, cut off, malformed or too long: closed, and the real answer still works."""
    class Page:
        text, closed = b"", False

        def write(self, data):
            self.text += data

        async def drain(self):
            pass

        def close(self):
            self.closed = True
    real = asyncio.wait_for

    async def go():
        url = await G.begin_authorization(CLIENT, SECRET)
        state = parse_qs(urlparse(url).query)["state"][0]
        before = (dict(G._authorization), G._flow_generation)

        async def send(line, *, end=True):
            reader, page = asyncio.StreamReader(limit=4096), Page()
            reader.feed_data(line)
            if end:
                reader.feed_eof()
            await world.handler(reader, page)
            return page
        monkeypatch.setattr(asyncio, "wait_for", lambda what, seconds: real(what, 0.05 if seconds == 10 else seconds))
        for line, end in ((b"", False), (b"", True), (b" \r\n", True), (b"GET", True), (b"GET http://[ HTTP/1.1\r\n", True),
                          (b"\xff\xfe \xff\r\n", True), (b"a" * 9000, True), (b"GET /?error=access_denied HTTP/1.1\r\n", True)):
            page = await send(line, end=end)
            assert page.closed and page.text == b"" and (dict(G._authorization), G._flow_generation) == before, line
        monkeypatch.setattr(asyncio, "wait_for", real)
        assert b"Google connected" in (await send(f"GET /?state={state}&code=c HTTP/1.1\r\n".encode())).text
    asyncio.run(go())
    wait()
    assert tokens() == {ME: (NEW, SECRET)}


def test_a_reconnect_keeps_the_linked_mail_account(world):
    sign_in(world, ME, OLD, mail_account_id="invented-mail-1")
    assert sign_in(world, ME, NEW, login_hint=ME) == ""
    assert saved()["accounts"][ME]["mail_account_id"] == "invented-mail-1"
    assert "already linked" in sign_in(world, OTHER, OLDER, mail_account_id="invented-mail-1")


# --- can't tell is not "none" -----------------------------------------------------------

def test_a_locked_account_is_still_shown_as_connected_everywhere(world, monkeypatch):
    from service import main
    from service.study import drive
    from service.tools import misc_t1
    sign_in(world)
    assert "Gmail, Calendar, Drive, Google Tasks" in misc_t1._accounts_report()
    world.store.lock()
    restart()
    why = world.store.locked
    G.load_config()
    status = G.status()
    [row] = status["accounts"]
    assert (row["email"], row["state"], row["message"]) == (ME, "locked", why) and not status["connected"]
    assert asyncio.run(main.gmail_connect({"reconnect": ME})) == {"ok": False, "error": why}
    assert G.set_workspace(ME, True) == {"ok": False, "error": why}
    assert drive.status()["message"] == why
    with pytest.raises(drive.DriveError) as caught:
        drive._drive_account()
    assert caught.value.message == why
    report = misc_t1._accounts_report()
    assert ME in report and why in report and "No Google account" not in report
    assert G.not_connected(OTHER) == "That Google account isn't connected"
    world.store.unlock()
    assert G.status()["connected"] and drive.status()["connected"]


def test_a_token_the_store_no_longer_has_is_said_to_be_gone(world):
    sign_in(world)
    S.delete(T.SERVICE, T.account_name(ME))
    restart()
    G.load_config()
    assert G.status()["accounts"][0]["message"] == G.TOKEN_GONE


def test_a_client_secret_the_store_no_longer_has_is_said_to_be_gone(world):
    """Waiting never brings it back, so "try again in a moment" would be wrong."""
    sign_in(world)
    sign_in(world, OTHER, OLDER, SECRET_2)
    S.delete(T.SERVICE, G._secret_ref(SECRET_2))
    restart()
    G.load_config()
    assert G.unread_accounts() == {OTHER: G.TOKEN_GONE} and tokens() == {ME: (NEW, SECRET)}
    assert G.not_connected(OTHER) == G.TOKEN_GONE
    assert sign_in(world, OTHER, OLDER, SECRET_2) == "" and G.unread_accounts() == {}
    world.store.lock()
    T.forget_cache()                           # locked is not the same as gone
    assert G.unread_accounts()[OTHER] != G.TOKEN_GONE


def test_the_confirmations_say_the_other_computers_are_signed_out_too(world, monkeypatch):
    """Only with Harbor's own Google app: a person's own app is theirs alone."""
    sign_in(world, client_source="builtin")
    sign_in(world, OTHER, OLDER, SECRET_2)
    status = G.status()
    notes = {row["email"]: row.get("disconnect_note") for row in status["accounts"]}
    assert notes == {ME: G.DISCONNECT_ELSEWHERE.format(email=ME), OTHER: None}
    assert ME in notes[ME] and "other computers" in notes[ME] and status["reset_note"] == G.RESET_ELSEWHERE
    asyncio.run(G.disconnect(ME))
    assert "reset_note" not in G.status()
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert all("disconnect_note" not in row for row in G.status()["accounts"])


def test_linux_names_only_what_it_asks_for(world, monkeypatch):
    sign_in(world)
    monkeypatch.setattr(W, "has_full_scopes", lambda *a: False)
    said = G.set_workspace(ME, True)["message"]
    assert "Drive" in said and not any(word in said for word in ("Docs", "Sheets", "Slides", "Chat", "Contacts"))


# --- an older file ------------------------------------------------------------------------

def test_an_older_file_is_moved_with_each_secret_it_holds(world):
    plain(world, {ME: entry(OLD, SECRET_2), OTHER: {"refresh_token": OLDER, "scopes": [G.SCOPE]}})
    G.CONFIG_PATH.chmod(0o644)
    assert tokens() == {ME: (OLD, SECRET_2), OTHER: (OLDER, SECRET)}
    assert G.CONFIG_PATH.stat().st_mode & 0o777 == 0o600
    world.disk.clean()
    restart()
    assert tokens() == {ME: (OLD, SECRET_2), OTHER: (OLDER, SECRET)}


def test_the_single_account_form_is_moved(world):
    world.disk.seed(G.CONFIG_PATH, {"email": ME, **entry()})
    assert tokens() == {ME: (OLD, SECRET)}
    world.disk.clean()


def test_a_file_copied_from_a_mac_is_moved(world):
    """One account's token is in the clear; the other's stayed in that Mac's Keychain."""
    plain(world, {ME: entry(), OTHER: {**entry(), "refresh_token_store": "keychain",
                                       "refresh_token_fingerprint": T.fingerprint(OLDER)}})
    data = json.loads(G.CONFIG_PATH.read_text())
    del data["accounts"][OTHER]["refresh_token"]
    world.disk.seed(G.CONFIG_PATH, data)
    assert tokens() == {ME: (OLD, SECRET)}
    assert set(saved()["accounts"]) == {ME, OTHER}            # still listed: a reconnect repairs it
    world.disk.clean()


@pytest.mark.parametrize("why", ["locked", "none"])
def test_an_older_file_stays_as_it_is_until_the_store_works(world, why):
    if why == "none" and world.store.kind == "file":
        pytest.skip("this store needs no keyring")
    before = plain(world)
    world.store.lock() if why == "locked" else setattr(world.store.fake, "present", False)
    said = world.store.locked if why == "locked" else S.NO_STORE
    assert G.connected_accounts() == {} and G.status()["last_error"] == said
    with pytest.raises(G.GmailError) as caught:
        G._save_config({"accounts": {}})
    assert str(caught.value) == said
    with pytest.raises(G.GmailError) as caught:
        sign_in(world)
    assert str(caught.value) == said and G.CONFIG_PATH.read_bytes() == before
    world.store.fake.present = True
    world.store.unlock()
    assert tokens() == {ME: (OLD, SECRET)} and G.status()["last_error"] == ""
    world.disk.clean()


def test_a_store_that_fails_half_way_through_the_move_loses_nothing(world, monkeypatch):
    before = plain(world, {ME: entry(), OTHER: entry(OLDER, SECRET_2)})
    real, calls = S.set, []

    def once(*args, **kwargs):
        calls.append(args)
        if len(calls) > 1:
            world.store.lock()
        return real(*args, **kwargs)
    monkeypatch.setattr(S, "set", once)
    assert tokens() == {} and len(calls) > 1 and G.CONFIG_PATH.read_bytes() == before
    monkeypatch.setattr(S, "set", real)
    world.store.unlock()
    assert tokens() == {ME: (OLD, SECRET), OTHER: (OLDER, SECRET_2)}
    world.disk.clean()


def test_a_crash_before_the_moved_file_is_written(world, monkeypatch):
    before, real = plain(world), G._write_file

    def crash(data):
        raise Crash
    monkeypatch.setattr(G, "_write_file", crash)
    with pytest.raises(Crash):
        G.load_config()
    assert G.CONFIG_PATH.read_bytes() == before and world.store.token() == OLD
    monkeypatch.setattr(G, "_write_file", real)
    restart()
    assert tokens() == {ME: (OLD, SECRET)}
    world.disk.clean()


def test_the_writers_refuse_a_secret_themselves(world):
    for data in ({"client_secret": SECRET}, {"accounts": {ME: {"refresh_token": OLD}}},
                 {"accounts": {"": {"client_secret": SECRET}}}):
        with pytest.raises(G.GmailError):
            G._write_file(data)
    with pytest.raises(OSError):
        W._write_file({"servers": {W.SERVER: {"env": {"GOOGLE_OAUTH_CLIENT_SECRET": SECRET}}}})
    with pytest.raises(OSError):
        W._write_credentials(ME, entry())
    assert not [p for p in world.home.rglob("*") if p.is_file()]


def test_the_event_loop_never_calls_the_store(world, monkeypatch):
    plain(world)
    real, looked = S._store, threading.Event()

    def off_loop():
        assert not T.on_loop(), "the password store was called on the event loop"
        # The read waits until the first answer has been taken, so that answer can't race it.
        assert looked.wait(20), "the first answer was never taken"
        return real()
    monkeypatch.setattr(S, "_store", off_loop)

    async def go():
        first = tokens()
        looked.set()
        await asyncio.to_thread(wait)
        return first, tokens()
    assert asyncio.run(go()) == ({}, {ME: (OLD, SECRET)})


# --- disconnecting ----------------------------------------------------------------------------

def test_disconnecting_removes_the_account_from_the_file_and_the_store(world):
    sign_in(world, ME, OLD, SECRET)
    sign_in(world, OTHER, OLDER, SECRET_2)
    result = asyncio.run(G.disconnect(ME))
    assert result["complete"] and result["revoked"] == {ME: "revoked"}
    assert world.google.posts[-1] == {"token": OLD}
    assert tokens() == {OTHER: (OLDER, SECRET_2)}
    assert world.store.token() is None and world.store.secret(SECRET) is None
    assert world.store.token(OTHER) == OLDER
    world.disk.clean()


def test_disconnecting_everything_while_locked_never_deletes_an_unmoved_sign_in(world):
    """No client of the person's own, so this disconnect would remove the whole file."""
    before = world.disk.seed(G.CONFIG_PATH, {"accounts": {ME: entry()}})
    world.store.lock()
    for account in (ME, ""):
        with pytest.raises(G.GmailError):
            asyncio.run(G.disconnect(account))
    assert G.CONFIG_PATH.read_bytes() == before and not world.google.posts
    world.store.unlock()
    assert asyncio.run(G.disconnect())["revoked"] == {ME: "revoked"}
    world.disk.clean()


def test_the_built_in_apps_secret_goes_with_the_last_account(world):
    assert sign_in(world, client_source="builtin") == "" and world.store.secret() == SECRET
    asyncio.run(G.disconnect(ME))
    wait()
    assert world.store.secret() is None and world.store.token() is None and not G.CONFIG_PATH.exists()


def test_disconnecting_while_locked_never_drops_another_accounts_plain_token(world):
    before = plain(world, {ME: entry(), OTHER: entry(OLDER, SECRET_2)})
    world.store.lock()
    for account in (ME, OTHER, ""):
        with pytest.raises(G.GmailError) as caught:
            asyncio.run(G.disconnect(account))
        assert str(caught.value) == world.store.locked
    assert G.CONFIG_PATH.read_bytes() == before and not world.google.posts
    world.store.unlock()
    assert asyncio.run(G.disconnect(ME))["complete"]
    assert tokens() == {OTHER: (OLDER, SECRET_2)}
    world.disk.clean()


def test_a_disconnect_the_store_could_not_finish_says_so_and_is_finished_later(world):
    sign_in(world)
    sign_in(world, OTHER, OLDER)
    world.store.lock()
    restart()
    result = asyncio.run(G.disconnect(ME))
    assert not result["complete"] and result["erased"][ME]["saved_signin"].startswith("failed")
    assert result["revoked"] == {ME: "unreadable"} and set(saved()["accounts"]) == {OTHER}
    assert ME in result["detail"] and "Google hasn't ended it" in result["detail"]
    restart()                                  # what is left to do is not only in memory
    assert saved()[G.LEFT_KEY] == [T.account_name(ME)] and not world.google.asked_to_end
    assert G.status()["accounts"][0]["email"] == OTHER and len(G.status()["accounts"]) == 1
    world.store.unlock()
    G.load_config()
    assert world.google.asked_to_end == [NEW] and world.store.token() is None
    assert tokens() == {OTHER: (OLDER, SECRET)} and G.LEFT_KEY not in saved()


def disconnect_route(monkeypatch, account):
    from service import main
    monkeypatch.setattr(main, "_require_native_google_removal", lambda request: None)
    return asyncio.run(main.gmail_disconnect(None, {"account": account}))


def test_a_second_disconnect_says_what_the_first_left(world, monkeypatch):
    sign_in(world)
    sign_in(world, OTHER, OLDER)
    world.store.lock()
    restart()
    for _ in range(2):                         # the second has no account left to remove
        answer = disconnect_route(monkeypatch, ME)
        assert not answer["ok"] and answer["partial"] and answer["revoked"] == {ME: "unreadable"}
        assert ME in answer["detail"] and "couldn't delete its saved sign-in yet" in answer["detail"]
    restart()
    answer = disconnect_route(monkeypatch, OTHER)
    assert answer["revoked"] == {OTHER: "unreadable"} and "1 sign-in you disconnected earlier" in answer["detail"]
    answer = disconnect_route(monkeypatch, "")
    assert not answer["ok"] and "2 sign-ins you disconnected earlier" in answer["detail"]
    assert "myaccount.google.com/permissions" in answer["detail"]


def test_a_second_disconnect_never_repeats_an_answer_from_before(world, monkeypatch):
    """What Google said of an earlier sign-in of this account says nothing of this one."""
    sign_in(world)
    world.store.lock()
    restart()
    disconnect_route(monkeypatch, ME)
    G._ended[T.account_name(ME)] = "revoked"
    assert disconnect_route(monkeypatch, ME)["revoked"] == {ME: "unreadable"}


@pytest.mark.parametrize("online", [True, False])
def test_a_second_disconnect_once_the_store_is_open_finishes_the_first(world, monkeypatch, online):
    sign_in(world)
    world.store.lock()
    restart()
    disconnect_route(monkeypatch, ME)
    if world.store.kind == "file":
        S._FILE.unlock(PASSPHRASE)             # elsewhere, so nothing told Harbor
    world.store.fake.locked = False
    if not online:
        world.google.revoke = unreachable
    answer = disconnect_route(monkeypatch, ME)
    # The whole answer when it fails (no token or secret is in it): what was left, and why.
    assert answer["ok"] is online and answer["revoked"] == {ME: "revoked" if online else "offline"}, answer
    assert (answer["detail"] == "") is online and ("once Google can be reached" in answer["detail"]) is not online
    assert (world.store.token() is None) is online
    world.google.revoke = lambda: httpx.Response(200)
    assert disconnect_route(monkeypatch, ME)["ok"]


def test_names_the_list_could_not_have_are_dropped(world):
    sign_in(world)
    for odd in (["google:short", "google:" + "Z" * 64, "google-client:", "com.other.app", 7, None], "google:x", {}):
        G.CONFIG_PATH.write_text(json.dumps({**saved(), G.LEFT_KEY: odd}))
        restart()
        assert tokens() == {ME: (NEW, SECRET)} and G.LEFT_KEY not in saved()
    G.CONFIG_PATH.write_text(json.dumps({**saved(), G.LEFT_KEY: ["google:short"]}))
    G.load_config()                            # nothing else to do, and it goes all the same
    assert G.LEFT_KEY not in saved()
    S.set(T.SERVICE, "invented:other", "x")    # and the list can't be used to delete anything else
    G.CONFIG_PATH.write_text(json.dumps({**saved(), G.LEFT_KEY: ["invented:other"]}))
    G.load_config()
    assert G.LEFT_KEY not in saved() and S.exists(T.SERVICE, "invented:other")
    from service import harbor_reset
    G.CONFIG_PATH.write_text(json.dumps({G.LEFT_KEY: ["google:short"]}))
    assert not harbor_reset._google_still_connected(world.home)


def test_odd_names_beside_a_plain_sign_in_stop_nothing(world):
    before = plain(world, left_in_store=["google:short", T.account_name(OTHER)])
    world.store.lock()
    G.keychain_sync()
    assert G.CONFIG_PATH.read_bytes() == before
    world.store.unlock()
    assert tokens() == {ME: (OLD, SECRET)} and G.LEFT_KEY not in saved()


def test_changing_from_the_keyring_to_the_file_forgets_nothing(world, monkeypatch):
    """What the keyring holds is out of sight from then on, not gone."""
    if world.store.kind != "keyring":
        pytest.skip("starts from the keyring")
    if sys.platform.startswith("linux"):
        import cryptography  # noqa: F401
    pytest.importorskip("cryptography")
    sign_in(world, client_source="builtin")
    sign_in(world, OTHER, OLDER, client_source="builtin")
    world.store.lock()
    restart()
    disconnect_route(monkeypatch, ME)
    world.store.fake.present = False
    S._status = None
    S.create_file(PASSPHRASE, leave_keyring=True)
    wait()
    for _ in range(2):
        restart()
        G.load_config()
        assert T.account_name(ME) in saved()[G.LEFT_KEY]
    asked, real = [], S.exists
    monkeypatch.setattr(S, "exists", lambda *a: asked.append(a) or real(*a))
    G._linux_hold_until = 0.0
    G.load_config()
    assert T.account_name(ME) not in [name for _, name in asked]           # asked once, not again and again
    answer = disconnect_route(monkeypatch, OTHER)
    assert not answer["ok"] and answer["revoked"] == {OTHER: "elsewhere"}
    assert "keyring Harbor used before" in answer["detail"] and "still in" not in answer["erased"][OTHER]["saved_signin"]
    assert not G._linux_waiting(saved())       # nothing more to do, so no work at every poll
    count, said = reset_google()
    assert "2 Google sign-ins were not in your saved passwords any more" in said and "keyring Harbor used before" in said
    assert "secret may be left" in said and "is deleted" not in said and not world.google.asked_to_end


def test_reset_says_so_of_any_sign_in_the_store_no_longer_has(world, monkeypatch):
    sign_in(world)
    S.delete(T.SERVICE, T.account_name(ME))

    async def refused(_account):
        raise G.StoreRefused("invented")
    monkeypatch.setattr(G, "disconnect", refused)
    assert "1 Google sign-in was not in your saved passwords any more" in reset_google()[1]


def test_reset_deletes_a_sign_in_it_cannot_read_and_says_google_was_not_asked(world, monkeypatch):
    """Only Reset: nothing tries again after it, so the item would stay for good."""
    sign_in(world)
    restart()
    real = S.get

    def broken(service, account, **kwargs):
        if account == T.account_name(ME):
            raise S.SecretsUnavailable(S.DAMAGED)
        return real(service, account, **kwargs)
    with monkeypatch.context() as odd:
        odd.setattr(S, "get", broken)
        assert not disconnect_route(monkeypatch, ME)["ok"]
        assert S.exists(T.SERVICE, T.account_name(ME))                     # a disconnect keeps it
        _, said = reset_google()
    assert "didn't confirm that 1 Google sign-in ended" in said and "may be left" not in said
    assert world.store.token() is None and not world.google.asked_to_end


@pytest.mark.parametrize("reachable", [True, False])
def test_a_disconnect_soon_after_unlocking_reads_the_sign_in_and_ends_it(world, reachable):
    """The audit's case: a status poll while locked starts the holds, and both outlast the unlock."""
    sign_in(world)
    restart()
    world.store.lock()
    G.load_config()
    assert G._linux_hold_until and T.read_failed(ME)
    if world.store.kind == "file":             # unlocked elsewhere, so nothing told Harbor
        S._FILE.unlock(PASSPHRASE)
    world.store.fake.locked = False
    if not reachable:                          # read in time, so it is deleted and the person told
        world.google.revoke = unreachable
    result = asyncio.run(G.disconnect(ME))
    assert result["complete"] is reachable and result["revoked"] == {ME: "revoked" if reachable else "offline"}
    assert NEW in world.google.asked_to_end and world.store.token() is None


def test_unlocking_in_settings_waits_out_no_hold(world):
    sign_in(world)
    restart()
    world.store.lock()
    assert G.connected_accounts() == {} and G._linux_hold_until and T.read_failed(ME)
    world.store.unlock()
    assert tokens() == {ME: (NEW, SECRET)}


def test_a_name_still_in_use_is_never_deleted(world):
    """An older copy of the file put back, say: what it uses wins over what it lists as left."""
    sign_in(world)
    data = saved()
    data[G.LEFT_KEY] = [T.account_name(ME), G._secret_ref(SECRET)]
    G.CONFIG_PATH.write_text(json.dumps(data))
    G.keychain_sync()
    restart()
    assert tokens() == {ME: (NEW, SECRET)} and world.google.asked_to_end == [] and G.LEFT_KEY not in saved()


@pytest.mark.parametrize("answer, said, complete", [
    (lambda: httpx.Response(200), "revoked", True),
    (lambda: httpx.Response(400, json={"error": "invalid_token"}), "ended", True),
    (lambda: httpx.Response(400, json={"error": "invalid_request"}), "rejected", False),
    (lambda: httpx.Response(400, text="no"), "rejected", False),
    (lambda: httpx.Response(503), "offline", False),
    (unreachable, "offline", False)])
def test_a_disconnect_is_complete_only_when_google_ended_the_sign_in(world, monkeypatch, answer, said, complete):
    from service import main
    monkeypatch.setattr(main, "_require_native_google_removal", lambda request: None)
    sign_in(world)
    world.google.revoke = answer
    result = asyncio.run(main.gmail_disconnect(None, {"account": ME}))
    assert result["ok"] is complete and result["partial"] is not complete and result["revoked"] == {ME: said}
    assert bool(result["detail"]) is not complete and ("myaccount.google.com" in result["detail"]) is not complete
    assert world.store.token() is None and "accounts" not in saved() or saved()["accounts"] == {}


def test_a_sign_in_whose_token_is_gone_is_not_called_ended(world):
    sign_in(world)
    S.delete(T.SERVICE, T.account_name(ME))
    restart()
    result = asyncio.run(G.disconnect(ME))
    assert not result["complete"] and result["revoked"] == {ME: "missing"} and "already gone" in result["detail"]


def test_a_left_token_waits_for_google_and_is_ended_before_it_is_deleted(world):
    sign_in(world)
    restart()
    world.store.lock()
    asyncio.run(G.disconnect(ME))
    wait()
    world.google.revoke = unreachable
    world.store.unlock()
    G.load_config()
    assert world.store.token() == NEW          # deleted now, nobody could end it any more
    tries = len(world.google.posts)
    G._linux_hold_until = 0.0
    G.load_config()
    assert len(world.google.posts) == tries    # and Google isn't asked every half minute
    world.google.revoke = lambda: httpx.Response(200)
    G._linux_hold_until = G._revoke_hold_until = 0.0
    G.load_config()
    assert world.store.token() is None and G.LEFT_KEY not in saved()


def test_an_account_signed_in_again_keeps_its_new_token(world):
    """The same item: a delete left from before must not take the new sign-in with it."""
    sign_in(world, ME, OLD)
    restart()
    world.store.lock()
    asyncio.run(G.disconnect(ME))
    wait()
    world.google.revoke = unreachable          # so it is still left when the person signs in again
    world.store.unlock()
    assert sign_in(world, ME, NEW) == ""
    world.google.revoke = lambda: httpx.Response(200)
    G._linux_hold_until = G._revoke_hold_until = 0.0
    G.keychain_sync()
    assert tokens() == {ME: (NEW, SECRET)} and world.store.token() == NEW and G.LEFT_KEY not in saved()
    assert NEW not in world.google.asked_to_end


def test_a_store_that_cannot_tell_is_never_taken_for_an_empty_one(world, monkeypatch):
    """A keyring that lost its default collection raises: nothing was deleted, nothing is missing."""
    sign_in(world)

    def lost(*_a, **_k):
        raise S.SecretsUnavailable("The keyring can't say.")
    for name in ("get", "exists", "set", "delete"):
        monkeypatch.setattr(S, name, lost)
    restart()
    assert G.connected_accounts() == {} and G.status()["last_error"] == "The keyring can't say."
    assert set(saved()["accounts"]) == {ME}
    assert not asyncio.run(G.disconnect(ME))["complete"] and T.account_name(ME) in saved()[G.LEFT_KEY]


def test_reset_after_a_locked_disconnect_and_a_restart(world, monkeypatch):
    """The audit's case: what the disconnect couldn't delete is found again and finished, or reported."""
    from service import harbor_reset
    sign_in(world)
    for locked in (True, False):
        world.store.lock()
        restart()
        asyncio.run(G.disconnect(ME))
        restart()
        assert harbor_reset._google_still_connected(world.home)
        if not locked:
            world.store.unlock()
            wait()
            world.google.posts.clear()
            S.set(T.SERVICE, T.account_name(ME), NEW)          # as if nothing had finished it yet
            G.note_left({T.account_name(ME)})
        problems = []
        asyncio.run(harbor_reset._disconnect_google(problems))
        said = " ".join(p["detail"] for p in problems)
        if locked:
            assert "1 Google sign-in may be left" in said and "is deleted" not in said
        else:
            assert problems == [] and world.store.token() is None and world.store.secret() is None
            assert world.google.asked_to_end == [NEW]


def test_reset_says_when_google_did_not_confirm(world):
    from service import harbor_reset
    sign_in(world)
    world.google.revoke = unreachable
    problems = []
    assert asyncio.run(harbor_reset._disconnect_google(problems)) == 1
    [problem] = problems
    assert "didn't confirm that 1 Google sign-in ended" in problem["detail"] and "is deleted" in problem["detail"]
    assert world.store.token() is None


def reset_google():
    """Reset's Google part: (accounts it counted, everything it reports)."""
    from service import harbor_reset
    problems = []
    count = asyncio.run(harbor_reset._disconnect_google(problems))
    said = " ".join(problem["detail"] for problem in problems)
    assert not [value for value in VALUES if value in said]
    return count, said


@pytest.mark.parametrize("why", ["locked", "none"])
@pytest.mark.parametrize("online", [True, False])
def test_reset_ends_a_plain_sign_in_the_store_never_took_and_says_so(world, why, online):
    """A ~/.moe copied from a Mac, and a store that is locked or missing: the disconnect is
    refused, and the file with the tokens is deleted right after this."""
    plain(world, {ME: entry(), OTHER: entry(OLDER, SECRET_2)})
    if why == "none" and world.store.kind == "keyring":
        world.store.fake.present = False
    else:
        world.store.lock()
    if not online:
        world.google.revoke = unreachable
    count, said = reset_google()
    assert count == 2 and "sign-out didn't finish" in said and "myaccount.google.com/permissions" in said
    assert sorted(world.google.asked_to_end) == (sorted([OLD, OLDER]) if online else sorted([OLD, OLDER])[:1])
    assert ("didn't confirm that 2 Google sign-ins ended" in said) is not online


def test_reset_also_ends_the_newer_plain_token_of_the_workspace_server(world):
    plain(world)
    credentials(world, NEW, OLD)
    world.store.lock()
    reset_google()
    assert sorted(world.google.asked_to_end) == sorted([OLD, NEW])


@pytest.mark.parametrize("how", ["slow", "raises"])
def test_reset_says_so_when_the_disconnect_never_reported_back(world, monkeypatch, how):
    """Google is offline and the disconnect outlasts Reset's wait: by then it has deleted the
    sign-in, so nothing is left in the store that could show it."""
    from service import harbor_reset
    sign_in(world)
    world.google.revoke = unreachable
    real = G.disconnect

    async def lost(account):
        await real(account)
        if how == "raises":
            raise RuntimeError("invented")
        await asyncio.sleep(30)
    monkeypatch.setattr(G, "disconnect", lost)
    monkeypatch.setattr(harbor_reset, "GOOGLE_TIMEOUT", 2)
    _, said = reset_google()
    assert world.store.token() is None and set(world.google.asked_to_end) == {NEW}
    assert "sign-out didn't finish" in said and "myaccount.google.com/permissions" in said


# --- mcp.json and the Workspace server ------------------------------------------------------------

def test_the_disconnect_route_says_why_nothing_was_disconnected(world, monkeypatch):
    from service import main
    monkeypatch.setattr(main, "_require_native_google_removal", lambda request: None)
    world.disk.seed(G.CONFIG_PATH, {"client_id": CLIENT, "client_secret": SECRET, "accounts": {
        ME: {"refresh_token": OLD, "client_id": CLIENT, "client_secret": SECRET}}})
    world.store.lock()
    answer = asyncio.run(main.gmail_disconnect(None, {"account": ME}))
    assert answer["ok"] is False and "nlock" in answer["error"]
    assert json.loads(G.CONFIG_PATH.read_text())["accounts"][ME]["refresh_token"] == OLD


@pytest.mark.parametrize("locked", [False, True])
def test_reset_leaves_no_google_secret_in_the_store_or_says_so(world, monkeypatch, locked):
    from service import harbor_reset
    sign_in(world)
    assert world.store.secret() == SECRET and world.store.token() == NEW
    if locked:
        world.store.lock()
    problems = []
    asyncio.run(harbor_reset._disconnect_google(problems))
    said = " ".join(p["detail"] for p in problems)
    assert "Keychain" not in said
    if locked:
        # Nothing was deleted, so nothing may say that it was.
        assert "may be left" in said and "is deleted" not in said and "app's secret may be left" in said
        assert world.google.asked_to_end == []
    else:
        assert world.store.secret() is None and world.store.token() is None and not problems


def server(**env):
    return {"servers": {W.SERVER: {"command": "/usr/bin/true", "args": [], "enabled": True, "env": {
        "GOOGLE_OAUTH_CLIENT_ID": CLIENT, "GOOGLE_OAUTH_CLIENT_SECRET": SECRET, **env}},
        "mine": {"command": "other", "enabled": False}}}


def test_the_workspace_server_is_never_offered_set_up_or_started(world):
    assert asyncio.run(W.enable(CLIENT, SECRET, ME)) == {"ok": False, "error": W.UNAVAILABLE}
    assert asyncio.run(W.signin(ME)) == {"ok": False, "error": W.UNAVAILABLE}
    assert W.status()["unavailable"] == W.UNAVAILABLE and not W.status()["configured"]
    assert not W.CONFIG_PATH.exists()
    assert sign_in(world) == ""
    assert G.status()["workspace_note"]["message"] == W.UNAVAILABLE and not W.CONFIG_PATH.exists()
    world.disk.seed(W.CONFIG_PATH, server())

    async def start():
        manager = mcp.MCPManager()
        await manager.start()
        return manager.status()["servers"]
    assert [row["running"] for row in asyncio.run(start())] == [False]
    W.sync_credentials(G.connected_accounts(), refresh=(ME,))
    assert not W.CREDENTIALS_DIR.exists() and list(world.runtime.iterdir()) == []


@pytest.mark.parametrize("seeded", [False, True], ids=["nothing saved", "an older build's entry"])
def test_the_workspace_routes_refuse_and_write_nothing(world, monkeypatch, seeded):
    """The second Google sign-in: its server could only be given the sign-in in a plain file."""
    from starlette.testclient import TestClient

    from service import main
    from service.mcp import manager

    class Running:
        """A server that would hand out a consent link if it were asked."""
        running, asked = True, []
        tools = [{"name": "start_google_auth", "inputSchema": {"properties": {"user_google_email": {}}}}]

        async def call_tool(self, name, args):
            self.asked.append(name)
            return "https://accounts.google.com/o/oauth2/auth?client_id=invented"
    monkeypatch.setitem(manager.servers, W.SERVER, Running())
    before = world.disk.seed(W.CONFIG_PATH, server()) if seeded else None
    files = sorted(world.home.rglob("*"))
    http = TestClient(main.app, base_url="http://localhost", raise_server_exceptions=False)
    for body in ({"client_id": CLIENT, "client_secret": SECRET, "email": ME}, {}):
        answer = http.post("/assistant/google/workspace/enable", json=body)
        assert (answer.status_code, answer.json()) == (200, {"ok": False, "error": W.UNAVAILABLE})
    answer = http.post("/assistant/google/workspace/signin", json={"email": ME})
    assert (answer.status_code, answer.json()) == (200, {"ok": False, "error": W.UNAVAILABLE})
    assert "Linux" in W.UNAVAILABLE and Running.asked == [] and W._warm_task is None
    assert sorted(world.home.rglob("*")) == files and not W.CREDENTIALS_DIR.exists()
    assert (W.CONFIG_PATH.read_bytes() if seeded else None) == before
    assert world.store.secret() is None and world.store.token() is None
    if seeded:
        W.CONFIG_PATH.unlink()


def test_the_client_secret_leaves_mcp_json_only_once_it_is_stored(world):
    before = world.disk.seed(W.CONFIG_PATH, server())
    W.CONFIG_PATH.chmod(0o644)
    world.store.lock()
    G.keychain_sync()
    assert W.CONFIG_PATH.read_bytes() == before and W.CONFIG_PATH.stat().st_mode & 0o777 == 0o600
    world.store.unlock()

    async def startup():                                  # as main.py's lifespan does, on the loop
        assert W.ensure_env() is False
        W.sync_credentials(G.connected_accounts())
    asyncio.run(startup())
    wait()
    data = json.loads(W.CONFIG_PATH.read_text())
    assert data["servers"]["mine"] and world.store.secret() == SECRET
    world.disk.clean()
    restart()
    G.keychain_sync()
    assert G.resolve_client() == (CLIENT, SECRET, "user")
    assert asyncio.run(W.disable()) == {"ok": True}
    G.keychain_sync()
    assert world.store.secret() is None


def credentials(world, token, written, email=ME):
    W.CREDENTIALS_DIR.mkdir(parents=True, exist_ok=True)
    world.disk.seed(W.credentials_path(email), {"refresh_token": token, "client_secret": SECRET})
    world.disk.seed(W._written_path(), {"accounts": {email: T.fingerprint(written)}})


def test_an_older_builds_credential_files_go_once_nothing_needs_them(world):
    plain(world)
    credentials(world, OLD, OLD)
    credentials(world, OLDER, OLDER, OTHER)               # no such account any more
    world.store.lock()
    G.keychain_sync()
    assert W.credentials_path(ME).exists()                # not judged: the store can't say
    world.store.unlock()
    G.keychain_sync()
    assert not W.CREDENTIALS_DIR.exists() and tokens() == {ME: (OLD, SECRET)}
    world.disk.clean()


def test_a_newer_token_in_a_credential_file_is_stored_before_the_file_goes(world):
    sign_in(world, ME, OLD)
    credentials(world, NEW, OLD)
    world.store.lock()
    restart()
    G.keychain_sync()
    assert W.credentials_path(ME).exists()
    world.store.unlock()
    G.keychain_sync()
    assert not W.credentials_path(ME).exists() and world.store.token() == NEW
    restart()
    assert tokens() == {ME: (NEW, SECRET)}
    world.disk.clean()


def test_a_stale_token_in_a_credential_file_never_replaces_a_newer_sign_in(world):
    sign_in(world, ME, NEW)
    credentials(world, OLDER, OLD)
    G.keychain_sync()
    assert not W.credentials_path(ME).exists() and world.store.token() == NEW


# --- the Mac is as it was -----------------------------------------------------------------------------

def test_a_mac_still_keeps_an_unconfirmed_token_in_its_file(world, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(T, "LAUNCH", T._real_launch)          # refused under tests: Keychain unavailable
    G._save_config({"client_id": CLIENT, "client_secret": SECRET, "accounts": {ME: entry()}})
    assert saved()["accounts"][ME]["refresh_token"] == OLD and tokens() == {ME: (OLD, SECRET)}
    assert "unavailable" not in W.status()
    world.disk.found.clear()                                  # on a Mac that file is where it is kept
    world.disk.seeded = world.disk.files()


def test_with_no_google_account_nothing_loads_the_token_store(tmp_path):
    """The sealed planning test allows no import outside its list."""
    import subprocess
    probe = f"""
import json, sys
from pathlib import Path
from service import hostplatform
hostplatform.IS_LINUX = True
from service import gmail_source as G
home = Path({str(tmp_path)!r})
G.CONFIG_PATH, G.MOE_DIR = home / "gmail.json", home
assert G.load_config() == {{}} and G.connected_accounts() == {{}}
G._save_config({{"client_id": "fixture-client", "client_secret": "", "accounts": {{}}}})
G.keychain_sync()
(home / "gmail.json").write_text(json.dumps({{"accounts": {{"a@example.test": {{"scopes": []}}}}}}))
G.load_config()
G.keychain_sync()
print("service.config.google_tokens" in sys.modules)
"""
    env = {**os.environ, "HARBOR_HOME": str(tmp_path), "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.split()[-1] == "False"
