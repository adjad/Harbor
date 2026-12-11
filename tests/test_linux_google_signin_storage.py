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
        with T._lock:
            T._read_failed.clear()

    def unlock(self):
        if self.kind == "file":
            S._FILE.unlock(PASSPHRASE)
        self.fake.locked = False
        G._linux_hold_until, S._status = 0.0, None
        with T._lock:
            T._read_failed.clear()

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
        real = httpx.AsyncClient
        monkeypatch.setattr(G.httpx, "AsyncClient",
                            lambda **kw: real(transport=httpx.MockTransport(self.answer), **kw))

    def answer(self, request):
        if request.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": self.email})
        self.posts.append({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
        if "revoke" in str(request.url):
            return httpx.Response(200)
        self.during()
        return httpx.Response(200, json={"refresh_token": self.token, "access_token": ACCESS,
                                         "expires_in": 3600, "scope": " ".join(G._consent_scopes())})


def restart():
    """A new process: nothing held in memory."""
    wait()
    T.forget_cache()
    G._pending_deletes.clear()
    for name in ("_client_secrets", "_secret_deletes"):
        getattr(G, name, set()).clear()
    G._linux_problem, G._linux_hold_until, G._unsaved_signin = "", 0.0, None
    G._signin_lock = asyncio.Lock()


def wait():
    for thread in threading.enumerate():
        if thread.name in ("gmail-keychain-sync", "google-token-read"):
            thread.join(20)


@pytest.fixture(params=["keyring", "file"])
def world(request, ring, monkeypatch, tmp_path, capsys, caplog):  # noqa: F811
    if request.param == "file":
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
    assert sign_in(world) == world.store.locked
    assert not G.CONFIG_PATH.exists() and G.connected_accounts() == {}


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
    assert sign_in(world) == G.SIGNIN_NOT_SAVED
    assert not G.CONFIG_PATH.exists()
    plain_bytes = plain(world)
    restart()
    assert tokens() == {} and G.CONFIG_PATH.read_bytes() == plain_bytes


def test_a_store_error_nobody_planned_is_never_repeated(world, monkeypatch):
    def broken(service, account, value, *args, **kwargs):
        raise RuntimeError(f"the bus said {value}")
    monkeypatch.setattr(S, "set", broken)
    assert sign_in(world) == G.SIGNIN_NOT_SAVED and not G.CONFIG_PATH.exists()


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
        raise Crash
    monkeypatch.setattr(G, "_write_file", crash)
    monkeypatch.setattr(G, "_undo_unsaved_signin", lambda: None)      # nothing runs after a crash
    with pytest.raises(Crash):
        sign_in(world)
    monkeypatch.setattr(G, "_write_file", real)
    restart()
    assert not G.CONFIG_PATH.exists() and G.connected_accounts() == {}
    assert sign_in(world) == "" and tokens() == {ME: (NEW, SECRET)}
    world.disk.clean()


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
    real = S._store

    def off_loop():
        assert not T.on_loop(), "the password store was called on the event loop"
        return real()
    monkeypatch.setattr(S, "_store", off_loop)

    async def go():
        first = tokens()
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
    wait()                                     # a try that is still being refused ends first
    world.store.unlock()
    assert world.store.token() == NEW
    G.load_config()
    assert world.store.token() is None and tokens() == {OTHER: (OLDER, SECRET)}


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
    assert not asyncio.run(G.disconnect(ME))["complete"] and G._pending_deletes == {ME}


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
        assert "keyring under Harbor" in said
        world.store.unlock()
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
