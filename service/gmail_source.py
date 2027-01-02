"""Read-only Gmail API source: mail without Mail.app having to be open.

Mail.app's local index only moves while Mail runs and fetches, so "newer
messages may be missing; open Mail" was the best the Swift reader could do.
This module reads the inbox straight from Google instead, over the Gmail REST
API with the read-only scope, and feeds the SAME three caches the Swift
MailReader fills (`_headers`, `_history`, `_raw_emails`) through
`email_tools.cache_external_emails`, so every downstream tool is unchanged.

Which OAuth client signs in (`resolve_client`): the user's own Desktop-type
client, saved from Settings ▸ Accounts (or the Workspace setup), comes first.
Otherwise the release build's built-in client is used: a Testing-mode app the
project owner controls, which only Google accounts on its tester list can use.
The build writes it from HARBOR_GOOGLE_OAUTH_CLIENT into the bundle as
BUILTIN_CLIENT_PATH (gitignored, never in the public repo); source checkouts
and builds without it have none. Like the user's own client, its secret is
kept only where token calls need it (gmail.json, 0600, and the Workspace
server's per-account credential files); status reports only its source.
Consent happens in the browser over a loopback redirect with PKCE. Mail and
Calendar are asked for read-only (`gmail.readonly`, and optionally
`calendar.readonly`): nothing here can send, delete, or modify mail or events,
and their data only flows Google -> this Mac. The same consent also asks for the
read-write Google Tasks scope (below), and the Workspace helper can ask for write
scopes on demand (google_workspace).

A Testing-mode app's refresh tokens for restricted scopes expire after 7 days;
the refresh then returns invalid_grant. The account is marked "sign-in
expired" (persisted `auth_expired`), status says so, and one durable
`google_signin_expired` event per expiry lets the app post one notification.
A reconnect (a new sign-in with that account as login_hint) clears it.

What is fetched, per connected account, in the background (`run`):
- headers of the newest HEADERS_LIMIT inbox messages, every HEADERS_EVERY s;
- header history back HISTORY_DAYS, every HISTORY_EVERY s;
- full bodies of the newest RAW_LIMIT messages, every RAW_EVERY s (15 min,
  the cadence MailReader.swift uses for Mail.app), and once right after a
  sign-in. The proactive engine reads these bodies to find what people asked;
  they live in the same expiring raw-body cache as Mail.app's. A message's
  content never changes under its id, so each body is fetched once (`_raw`);
  later syncs list the ids and re-read only which of them are unread.

Consent also asks for the Google Tasks scope (google_tasks_source.py), the one
scope that lets Harbor change something: tasks, through the reminder tools.

Consent also asks for `calendar.readonly` (google_calendar_source.py reads the
next week of events into the same calendar store EventKit fills). Google lets
the user untick it, and older tokens predate it, so the scopes Google actually
granted are recorded per account and Calendar is fetched only when granted;
mail never depends on it.

Disconnecting an account also erases what Harbor cached from it: its mail
caches, its Google Calendar events, the mail overviews written from the
combined inbox, and its proactive cards/to-dos (`erase_account_data`). Chats
that quoted it, memory facts learned from it and the logs are kept.

Each account's refresh token lives in the login Keychain
(service/config/google_tokens.py); ~/.moe/gmail.json (0600) holds the rest and
marks the account `refresh_token_store: "keychain"`. A token written by an
older build is moved there once, and leaves the file only after Keychain reads
it back. When Keychain is unavailable the token stays in the file, as before,
and the next save or launch tries again. (The Workspace server reads only files: its
per-account copies, google_workspace.CREDENTIALS_DIR, exist only while that
server runs, and anything it changed in them comes back here before they go.)

On Linux neither a refresh token nor a client secret is ever in a file. Both go to the
password store (service/linux/secrets.py) and are read back before gmail.json names them;
when the store refuses, the sign-in fails with its sentence ("Linux: no token or client
secret in any file", below). The Workspace server isn't offered there. The sign-in there
can also be allowed to send mail, or to change events and contacts (ACCESS_SCOPES).
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import functools
import hashlib
import html
import inspect
import json
import os
import re
import secrets
import sys
import threading
import time
import weakref
from collections import OrderedDict
import math
from dataclasses import asdict, dataclass, field, replace
from contextvars import ContextVar
from email.header import decode_header, make_header
from email.utils import parseaddr
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from service.paths import MOE_DIR
from service.publication_authority import Authority, Witness, holding_barrier, mutating, revocation

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
# Requested together at consent, with the read-only Workspace scopes
# (google_workspace.WORKSPACE_SCOPES, see _consent_scopes): one sign-in per
# account serves Brief's sync and the Workspace tools. Only SCOPE is required.
CONSENT_SCOPES = (SCOPE, CALENDAR_SCOPE)
# What every sign-in on Linux asks for, before any write scope the person chose
# (ACCESS_SCOPES). Its own list, not the Mac's with some left out: nothing there uses Docs,
# Sheets, Slides or Chat, and a scope added for the Mac must not arrive here by itself.
LINUX_CONSENT_SCOPES = (
    SCOPE, CALENDAR_SCOPE,
    "https://www.googleapis.com/auth/drive.readonly",       # Study's imports
    "https://www.googleapis.com/auth/contacts.readonly",
    "https://www.googleapis.com/auth/tasks.readonly",
    "https://www.googleapis.com/auth/tasks",                # the reminder tools change Google Tasks
)
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"

CONFIG_PATH = MOE_DIR / "gmail.json"
# Written by build-support/pipeline.py into the packaged backend; gitignored.
BUILTIN_CLIENT_PATH = Path(__file__).with_name("google_oauth_client.json")
# Public Desktop OAuth client ID (PKCE S256, zero client_secret required), injected
# at build time into google_oauth_client.json or set directly in source checkouts.
BUILTIN_CLIENT_ID_ENV = "HARBOR_GOOGLE_OAUTH_CLIENT_ID"

# Incremental OAuth scope tiers: request minimal read-only Gmail/Calendar first,
# upgrading to Drive/Workspace, Tasks, or Send only when the user enables them.
SCOPE_TIERS = ("minimal", "tasks", "workspace", "send", "full")

# User-facing copy for the Testing-mode realities of the built-in client.
UNVERIFIED_NOTICE = "Google may warn that Harbor isn't verified yet."
# access_denied comes back both for a cancel and for an account that isn't on
# a Testing-mode app's tester list; only Harbor's built-in app has such a list
# the user can't see, so only its sign-ins mention it.
CANCELLED_OR_NOT_TESTER = "Sign-in was cancelled, or this Google account isn't on Harbor's tester list yet."
CANCELLED = "Sign-in was cancelled."
SIGNIN_EXPIRED = "Google sign-in expired. Reconnect in Settings ▸ Accounts."

HEADERS_LIMIT = 200          # per account, same depth as MailReader
RAW_LIMIT = 50
# Plus every message from the past week (up to WEEK_RAW_LIMIT), so the Brief reads
# a whole week of a newly linked inbox, not only its newest 50.
WEEK_RAW_DAYS = 7
WEEK_RAW_LIMIT = 150
HISTORY_LIMIT = 2000         # ~2y cap; first walk is the only expensive one
HISTORY_DAYS = 730
BODY_CAP = 20000
FETCH_CONCURRENCY = 4        # metadata get = 5 quota units; the cap is 250/s
# Cloud-everything (remote_policy.cloud_everything_active): deeper bodies and
# history for the 1M window, history at 10000 per account (about 50k quota units
# for the first walk).
CLOUD_RAW_LIMIT = 200
CLOUD_WEEK_RAW_DAYS = 30
CLOUD_WEEK_RAW_LIMIT = 600
CLOUD_HISTORY_LIMIT = 10_000
CLOUD_HISTORY_DAYS = 3650
CLOUD_BODY_CAP = 200_000
# Fetches one cloud pass makes, newest first, so it ends inside run()'s 30-second
# part timeout; a pass that leaves some behind publishes what it has and the next
# one (a minute later) carries on. Fetched bodies are kept as they land, so a
# timeout or cancel loses none. History resumes from the header lines already
# cached (they carry each message's Gmail id), so a restart fetches only new mail.
CLOUD_RAW_FETCHES_PER_PASS = 150
CLOUD_HISTORY_FETCHES_PER_PASS = 200


def _cloud() -> bool:
    from service.inference.remote_policy import cloud_everything_active
    return cloud_everything_active()

HEADERS_EVERY = 300
# The user's own sent mail (headers only), so a thread they answered from
# Gmail, Mail or a phone reads as answered (service/proactive/handled.py).
SENT_LIMIT = 200
SENT_DAYS = 8
SENT_EVERY = 120
HISTORY_EVERY = 1800
# Recent bodies (RAW_LIMIT) on the same 15-minute cadence MailReader.swift uses
# for Mail.app, so the background proactive engine can read what people asked.
RAW_EVERY = 900

_FS = "\x01"
_RS = "\x02"

class _Bounded(OrderedDict):
    """A dict that keeps its newest `limit` entries (least recently written or touched go
    first). `keep` names values never evicted. Headers metadata and auth evidence were kept
    for every id ever listed until disconnect: a long-running service grew without end."""

    def __init__(self, limit: int, keep=None):
        super().__init__()
        self.limit, self.keep = limit, keep

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.move_to_end(key)
        while len(self) > self.limit:
            for old in self:                      # oldest first; kept values are skipped
                if not (self.keep and self.keep(OrderedDict.__getitem__(self, old))):
                    break
            else:
                return
            del self[old]


def _touch(cache, keys) -> None:
    """Mark entries still listed as recent, so an active inbox's ids are the last to go."""
    move = getattr(cache, "move_to_end", None)
    if move is None:
        return
    for key in keys:
        if key in cache:
            move(key)


# Above one cloud-everything account's full walk (CLOUD_HISTORY_LIMIT + sent + tabs) for
# a few accounts; a local account's working set is about 2,400.
META_CACHE_MAX = 40_000

_meta: dict[tuple[str, str], dict] = _Bounded(META_CACHE_MAX)
_last: dict[str, dict[str, float]] = {}
_errors: dict[str, str] = {}
# account -> the user's sent messages: {ts, to, subject, message_id, in_reply_to}.
_sent: dict[str, list[dict]] = {}
# account -> {Gmail message id: its raw record}, only the ids the last raw sync
# listed. Dropped with the account's other caches on reconnect, disconnect and erase.
_raw: dict[str, dict[str, str]] = {}
# (account, bare casefolded RFC Message-ID) -> {gmail_id, sender_address, auth_results} for
# every message this process fetched, or None when two different Gmail messages share that
# Message-ID (a sender chooses its own Message-ID, so it could copy an authenticated one's).
# In memory only, never persisted: after a restart a message has no evidence until the next
# sync fetches it again (no evidence = no proof). Dropped with _meta on reconnect, disconnect
# and erase. See auth_results_for / authenticated_for and service/mail_auth.py.
# Bounded like _meta; a None marker (a shared Message-ID) is never evicted, so a
# duplicate can't be forgotten and its twin trusted on a later fetch.
_auth: dict[tuple[str, str], dict | None] = _Bounded(META_CACHE_MAX, keep=lambda value: value is None)
_access: dict[str, dict] = {}
_epochs: dict[str, int] = {}
_locks: dict[tuple[str, str], asyncio.Lock] = {}
_token_locks: dict[str, asyncio.Lock] = {}
_context: ContextVar[tuple[str, dict, int] | None] = ContextVar("gmail_account", default=None)
_pending_flow: dict | None = None
_flow_generation = 0
_authorization: dict = {"state": "idle", "generation": 0, "error": ""}
_flow_lock = threading.RLock()
_behavior_history_sources: weakref.WeakSet = weakref.WeakSet()
_background: set = set()   # strong refs so fire-and-forget tasks are not collected
_history_config_lock = threading.RLock()


def new_behavior_history(*, admission, limits, clock=time.time, monotonic=time.monotonic):
    """Explicit disabled provider core; trusted admission/transport wiring is caller-owned.

    No production caller starts this provider. It never borrows the interactive
    recent-body cache or weakens native raw_email_snapshot completeness.
    """
    from service.gmail_behavior_history import HistoryProvider
    source = HistoryProvider(admission=admission, limits=limits, clock=clock, monotonic=monotonic)
    with _history_guard():
        _behavior_history_sources.add(source)
    return source


def invalidate_behavior_history(reason="invalidated") -> None:
    """Synchronous withdrawal for consent/Forget/account-set lifecycle adapters.

    Account-set revisions bind every job, so changing even one connection
    conservatively withdraws all registered history leases before any await.
    Native Mail fallback and interactive caches follow their existing lifecycle.
    """
    with _history_guard():
        for source in list(_behavior_history_sources):
            # A later config observation must not erase the user's withdrawal
            # reason. Read only source-owned memory, never admission callbacks.
            state = getattr(getattr(source, "_provider", source), "_state", "")
            keep = state if reason == "invalidated" and state in (
                "paused", "cancelled", "revoked", "forgotten", "disconnected") else reason
            source.invalidate(keep)


# --- config / token -----------------------------------------------------------

# gmail.json marks an account whose refresh token is in the login Keychain
# (service/config/google_tokens.py) instead of the file.
TOKEN_STORE_KEY = "refresh_token_store"
KEYCHAIN = "keychain"
# google_tokens.fingerprint of the current token (never the token): Harbor and
# Quayside each keep their own Keychain item, and this says which one is current.
TOKEN_FINGERPRINT_KEY = "refresh_token_fingerprint"


def _token_slots(data: dict) -> list[tuple[dict, str]]:
    """(entry, address) for every account entry gmail.json can hold a token in:
    each of `accounts`, or the single-account form's top level."""
    accounts = data.get("accounts")
    if isinstance(accounts, dict):
        return [(item, str(email).strip().lower()) for email, item in accounts.items()
                if isinstance(item, dict) and str(email).strip()]
    if data.get("email"):
        return [(data, str(data["email"]).strip().lower())]
    return []


def _read_file() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — absent/corrupt means "not connected"
        return {}


# Harbor and Quayside share gmail.json. Each read-modify-write of it (and the
# replace of its shared temp file) holds this advisory lock, taken after
# _history_config_lock and never across a Keychain call, so neither app writes
# from a copy the other has just replaced. A caller that loads, changes and saves
# holds it for the whole span (_config_transaction). A plain read needs no lock:
# the file only ever changes by an atomic rename.
FILE_LOCK_WAIT_S = 2.0
_file_lock_held = threading.local()


@contextlib.contextmanager
def _file_lock():
    """Hold gmail.json.lock (0600, never followed through a link). If the other
    app keeps it past FILE_LOCK_WAIT_S, or it can't be opened, go on without it:
    the write itself is still atomic, it just may overwrite a newer one. Nested
    in the same thread (a save inside _config_transaction) it is already held."""
    depth = getattr(_file_lock_held, "depth", 0)
    if depth:
        _file_lock_held.depth = depth + 1
        try:
            yield
        finally:
            _file_lock_held.depth = depth
        return
    fd = None
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(CONFIG_PATH.with_name(CONFIG_PATH.name + ".lock"),
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        deadline = time.monotonic() + FILE_LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    print("[gmail] gmail.json is still locked by another app; writing anyway", flush=True)
                    os.close(fd)
                    fd = None
                    break
                time.sleep(0.02)
    except OSError as exc:
        if fd is not None:
            os.close(fd)
            fd = None
        print(f"[gmail] could not lock gmail.json: {type(exc).__name__}", flush=True)
    _file_lock_held.depth = 1
    try:
        yield
    finally:
        _file_lock_held.depth = 0
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def _write_file(data: dict) -> None:
    if _linux() and _plain_secrets(data):
        raise StoreRefused(SIGNIN_NOT_SAVED)      # the last line, whatever a caller does
    MOE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(CONFIG_PATH)


def _keychain_emails(data: dict) -> set[str]:
    return {email for item, email in _token_slots(data) if item.get(TOKEN_STORE_KEY) == KEYCHAIN}


def _uses_keychain(*files: dict) -> bool:
    """Whether any of these gmail.json contents has a token to keep or move
    (in Keychain or still in the file), or a disconnect left a Keychain item
    to delete. service.config.google_tokens is imported only then: a config
    without Google accounts (and the sealed proof harnesses that read one)
    never loads it."""
    return bool(_pending_deletes) or any(
        item.get("refresh_token") or item.get(TOKEN_STORE_KEY) == KEYCHAIN
        for data in files if isinstance(data, dict) for item, _ in _token_slots(data))


# Accounts a disconnect removed whose Keychain item keychain_sync still has to delete.
_pending_deletes: set[str] = set()
_sync_lock = threading.Lock()


def keychain_sync() -> None:
    """Every Keychain write, in one place, on a worker thread (never the event
    loop, never under _history_config_lock):

    1. delete the items of disconnected accounts (only once the file no longer
       names them; this app's items only);
    2. store each token still in gmail.json (an older build's file, a sign-in
       saved on the event loop, or a save while Keychain was unavailable) and
       read it back; then, under the lock, take out of the file only a token
       that is still the same one there (a newer sign-in in between stays);
    3. copy tokens found only under the other app's Keychain name to ours.

    A token Keychain didn't confirm stays in the file for the next try."""
    if _linux():
        return _linux_sync()
    with _history_config_lock:
        idle = not _uses_keychain(_read_file()) and "service.config.google_tokens" not in sys.modules
    if idle:
        return
    if _keychain_barred():
        _schedule_keychain_sync()
        return
    from service.config import google_tokens
    with _sync_lock:
        with _history_config_lock:
            raw = _read_file()
            named = {email for _, email in _token_slots(raw)}
            deletes = sorted(_pending_deletes - named)
        for email in deletes:
            if google_tokens.delete(email):
                with _history_config_lock:
                    _pending_deletes.discard(email)
            else:
                print("[gmail] could not remove a disconnected account's Keychain item", flush=True)
        pending = {email: str(item["refresh_token"]) for item, email in _token_slots(raw)
                   if item.get("refresh_token")}
        stored = {email: token for email, token in pending.items()
                  if google_tokens.store(email, token)}
        if stored:
            with _history_config_lock, _file_lock():
                current = _read_file()
                changed = False
                for item, email in _token_slots(current):
                    if email in stored and item.get("refresh_token") == stored[email]:
                        item.pop("refresh_token", None)
                        item[TOKEN_STORE_KEY] = KEYCHAIN
                        item[TOKEN_FINGERPRINT_KEY] = google_tokens.fingerprint(stored[email])
                        changed = True
                if changed:
                    try:
                        _write_file(current)
                    except OSError as exc:
                        # The file still holds every token, and Keychain a copy: nothing lost.
                        print(f"[gmail] could not rewrite gmail.json after the Keychain move: "
                              f"{type(exc).__name__}", flush=True)
        google_tokens.adopt_pending()


_sync_scheduled = False


def _schedule_keychain_sync() -> None:
    """Run keychain_sync on a worker thread soon (once, however often asked)."""
    global _sync_scheduled
    with _history_config_lock:
        if _sync_scheduled:
            return
        _sync_scheduled = True

    def work():
        global _sync_scheduled
        with _history_config_lock:
            _sync_scheduled = False
        try:
            keychain_sync()
        except Exception as exc:  # noqa: BLE001 — the file keeps every token it held
            print(f"[gmail] Keychain sync failed: {type(exc).__name__}", flush=True)
    threading.Thread(target=work, name="gmail-keychain-sync", daemon=True).start()


def _keychain_work_waiting(raw: dict, *, saving: bool = False) -> bool:
    """Whether keychain_sync has anything to do. A load waits MOVE_HOLD_S after
    a failed move before trying again (each try may raise a macOS question);
    a save always tries."""
    from service.config import google_tokens
    return bool(_pending_deletes or google_tokens.needs_adopt()
                or ((saving or google_tokens.may_move())
                    and any(item.get("refresh_token") for item, _ in _token_slots(raw))))


def _keychain_barred() -> bool:
    """A Keychain call can take 30 s (a locked Keychain asks for the password), so
    none runs on the event loop, inside the publication barrier (revocation() or
    publication(): the event loop takes it too), or under _history_config_lock.
    There a read is started on a worker thread and a write is left to one."""
    from service.config import google_tokens
    return (google_tokens.on_loop() or holding_barrier() or _history_config_lock._is_owned()
            or getattr(_file_lock_held, "depth", 0) > 0)


@contextlib.contextmanager
def _config_transaction():
    """One load -> change -> save of gmail.json, with gmail.json's lock held from
    before the load to after the save, so a sign-in the other app (Quayside or Harbor)
    saves meanwhile waits and then builds on this one instead of being dropped.
    Keychain is read first, with nothing held; inside, loads use the cache and
    Keychain writes go to a worker. Order: barrier, config lock, file lock."""
    _read_tokens()
    with revocation(), _history_config_lock, _file_lock():
        yield


def _read_tokens() -> dict:
    """Read every Keychain-marked account's token into google_tokens' cache, with no
    lock held (or, where that can't be done now, start the read on a worker).
    Callers that are about to take revocation() call this first, so the load they
    make inside it finds every token cached. Returns the file it read."""
    with _history_config_lock:
        raw = _read_file()
    if _holds_secrets(raw) and _linux():
        return _read_linux(raw)
    if not _uses_keychain(raw):
        return raw
    from service.config import google_tokens
    barred = _keychain_barred()
    for item, email in _token_slots(raw):
        if item.get(TOKEN_STORE_KEY) == KEYCHAIN and not item.get("refresh_token"):
            want = item.get(TOKEN_FINGERPRINT_KEY) or None
            if barred:
                google_tokens.read_later(email, want)
            else:
                google_tokens.read(email, want)    # cached afterwards
    return raw


@mutating
def _load_cached() -> tuple[dict, bool, dict]:
    """gmail.json with each Keychain account's token from the cache only (no
    Keychain call): (config, Keychain work waiting, the file it was built from)."""
    with _history_config_lock:
        raw = _read_file()
        if _holds_secrets(raw) and _linux():
            data = _load_linux(raw)
            _observe_history_config(data)
            return data, False, raw
        data = json.loads(json.dumps(raw))
        if not _uses_keychain(raw):
            for item, _ in _token_slots(data):
                item.pop(TOKEN_STORE_KEY, None)
                item.pop(TOKEN_FINGERPRINT_KEY, None)
            _observe_history_config(data)
            return data, False, raw
        from service.config import google_tokens
        for item, email in _token_slots(data):
            marked = item.pop(TOKEN_STORE_KEY, None) == KEYCHAIN
            want = item.pop(TOKEN_FINGERPRINT_KEY, None) or None
            if marked and not item.get("refresh_token"):
                token = google_tokens.cached(email, want)
                if token:
                    item["refresh_token"] = token
        _observe_history_config(data)
        return data, _keychain_work_waiting(raw), raw


def load_config() -> dict:
    """gmail.json, with each account's refresh token filled in from Keychain.

    A token still in the file wins (it is the newest: it is only there when
    Keychain did not confirm it) and is moved to Keychain by keychain_sync. An
    account whose Keychain item can't be read right now has no refresh_token
    here, so it reads as not connected until a later read succeeds;
    _save_config keeps its entry, so it is never dropped. Keychain is read
    first, with no lock held and outside the publication barrier; a load made
    where it can't be read (the event loop, inside revocation(), under the
    config lock) uses what is cached and reads the rest on a worker."""
    for attempt in range(3):
        read = _read_tokens()
        data, waiting, used = _load_cached()
        if used == read or attempt == 2 or _keychain_barred():
            break                              # else saved meanwhile: read the new file
    if waiting:
        keychain_sync()                        # on a worker when barred
    return data


def token_storage() -> str:
    """Where the connected accounts' refresh tokens are: "keychain", "file"
    (Keychain unavailable, so the 0600 file), "mixed", or "" with none."""
    with _history_config_lock:
        raw = _read_file()
    places = {KEYCHAIN if item.get(TOKEN_STORE_KEY) == KEYCHAIN and not item.get("refresh_token")
              else "file" for item, _ in _token_slots(raw)
              if item.get("refresh_token") or item.get(TOKEN_STORE_KEY) == KEYCHAIN}
    return places.pop() if len(places) == 1 else "mixed" if places else ""


def _save_config(cfg: dict, *, forget: set[str] | frozenset[str] = frozenset()) -> None:
    """Write gmail.json from `cfg` (_save_locked), then move its tokens to
    Keychain: inline, or on a worker where no Keychain call may run (inside the
    publication barrier, on the event loop)."""
    if _save_locked(cfg, forget=forget):
        keychain_sync()


@mutating
def _save_locked(cfg: dict, *, forget: set[str] | frozenset[str] = frozenset()) -> bool:
    """Write gmail.json from `cfg`; refresh tokens then move to Keychain.

    A token already confirmed in Keychain this run is written as the marker
    alone. Any other token is written to the file first (so the newest token
    is always on disk) and then moved by keychain_sync, inline off the event
    loop or on a worker thread from it. An account the file keeps in Keychain
    is never dropped by a save that lacks it (its Keychain item may just have
    been unreadable when the caller loaded): only `forget` (a disconnect)
    removes it, and its Keychain item is deleted once the file no longer
    names it."""
    forget = {email.strip().lower() for email in forget}
    if _linux():
        return _save_linux(cfg, forget)
    # Nothing in this block starts a Keychain process: google_tokens.cached,
    # verified and needs_adopt read only its in-memory state.
    with _history_config_lock, _file_lock():
        _withdraw_history_configuration()
        old = _read_file()
        out = json.loads(json.dumps(cfg))
        if not (forget or _uses_keychain(old, out)):
            # No Google token anywhere: a plain write, without the Keychain module.
            _write_file(out)
            _observe_history_config(cfg)
            return False
        from service.config import google_tokens
        old_marked = _keychain_emails(old)
        present = set()
        old_fingerprints = {email: item.get(TOKEN_FINGERPRINT_KEY) for item, email in _token_slots(old)}
        for item, email in _token_slots(out):
            present.add(email)
            item.pop(TOKEN_STORE_KEY, None)
            item.pop(TOKEN_FINGERPRINT_KEY, None)
            token = item.get("refresh_token")
            if token:
                # A disconnect's delete may still be on its way: the token goes to
                # the file, and keychain_sync stores it again after the delete.
                deleting = email in _pending_deletes
                _pending_deletes.discard(email)
                if (not deleting and google_tokens.cached(email) == str(token)
                        and not google_tokens.needs_adopt()):
                    item.pop("refresh_token", None)
                    item[TOKEN_STORE_KEY] = KEYCHAIN
                    if google_tokens.verified(email):
                        item[TOKEN_FINGERPRINT_KEY] = google_tokens.fingerprint(str(token))
                    elif old_fingerprints.get(email):
                        # Unverified here, but the file already names the current
                        # token (the other app may just have signed in): keep that.
                        item[TOKEN_FINGERPRINT_KEY] = old_fingerprints[email]
                    # Read from a file with no fingerprint yet (an older
                    # Keychain build): it may be stale next to the other app's
                    # item, so it gets no fingerprint and each app keeps using
                    # its own item until the next sign-in records one.
            elif email in old_marked and email not in forget:
                item[TOKEN_STORE_KEY] = KEYCHAIN
                if old_fingerprints.get(email):
                    item[TOKEN_FINGERPRINT_KEY] = old_fingerprints[email]
        keep = [(item, email) for item, email in _token_slots(old)
                if email in old_marked - present - forget]
        if keep:
            accounts = out.get("accounts")
            if not isinstance(accounts, dict):
                accounts = out["accounts"] = {}
            for item, email in keep:
                accounts[email] = {k: v for k, v in item.items() if k != "accounts"}
        _pending_deletes.update(forget & old_marked)
        _write_file(out)
        _observe_history_config(cfg)
        return _keychain_work_waiting(out, saving=True)


def _valid_client_id(value) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 33 or ord(ch) == 127 for ch in cleaned):
        return ""
    return cleaned


def builtin_client() -> tuple[str, str]:
    """(client_id, client_secret) of the client the build shipped, or ("", "").

    Supports both full Desktop OAuth JSON ({"client_id", "client_secret"}) and
    public PKCE-only Desktop clients ({"client_id"} with empty/absent
    client_secret, or HARBOR_GOOGLE_OAUTH_CLIENT_ID in a source checkout).
    Never logged, never returned by a route: callers that report it say only
    that it exists (`resolve_client`'s source)."""
    try:
        data = json.loads(BUILTIN_CLIENT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        from service import build_features
        if not build_features.packaged():
            env_id = _valid_client_id(os.environ.get(BUILTIN_CLIENT_ID_ENV, ""))
            if env_id:
                return env_id, ""
        return "", ""
    except Exception:  # noqa: BLE001 — unreadable means "no built-in client"
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    if isinstance(data.get("installed"), dict):
        data = data["installed"]
    client_id = _valid_client_id(data.get("client_id"))
    if not client_id:
        return "", ""
    secret = data.get("client_secret")
    if secret is not None and not isinstance(secret, str):
        return "", ""
    return client_id, (secret or "").strip()


def resolve_client(cfg: dict | None = None, client_id: str = "",
                   client_secret: str = "") -> tuple[str, str, str]:
    """(client_id, client_secret, source) for the next sign-in.

    source is "user" (an id given now, the one saved in gmail.json, or the
    Workspace setup's), "builtin" (the shipped client) or "none". The user's
    own client always wins over the built-in one.
    """
    cfg = load_config() if cfg is None else cfg
    try:
        from service import google_workspace
        saved_id, saved_secret = google_workspace.saved_credentials()
    except Exception:  # noqa: BLE001 — Workspace setup unreadable: ignore it
        saved_id, saved_secret = "", ""
    shipped_id, shipped_secret = builtin_client()
    if shipped_id and saved_id == shipped_id:
        saved_id, saved_secret = "", ""   # the Workspace server was set up with the built-in client
    client_id = str(client_id or "").strip()
    client_secret = str(client_secret or "").strip()
    chosen = client_id or str(cfg.get("client_id") or "") or saved_id
    if chosen:
        secret = (client_secret or
                  (str(cfg.get("client_secret") or "") if chosen == cfg.get("client_id") else "") or
                  (saved_secret if chosen == saved_id else ""))
        if shipped_id and chosen == shipped_id:
            return shipped_id, shipped_secret, "builtin"
        return chosen, secret, "user"
    if shipped_id:
        return shipped_id, shipped_secret, "builtin"
    return "", "", "none"


def can_connect(cfg: dict | None = None) -> bool:
    """Whether this build can start a Google sign-in at all: the user's own
    client or the built-in one (resolve_client). Source checkouts and builds
    shipped without HARBOR_GOOGLE_OAUTH_CLIENT have neither, so nothing should
    offer "connect Google" there. The app's rule is the same
    (GoogleStatus.canConnect, from status()'s client_source)."""
    return resolve_client(cfg)[2] != "none"


def connected_accounts(cfg: dict | None = None) -> dict[str, dict]:
    cfg = load_config() if cfg is None else cfg
    accounts = cfg.get("accounts")
    if not isinstance(accounts, dict):
        accounts = {str(cfg.get("email") or "").lower(): cfg} if cfg.get("email") else {}
    return {email.lower(): {"client_id": cfg.get("client_id", ""),
                            "client_secret": cfg.get("client_secret", ""), **item}
            for email, item in accounts.items() if isinstance(item, dict) and
            item.get("refresh_token") and (item.get("client_id") or cfg.get("client_id"))}


def mail_accounts(cfg: dict | None = None) -> dict[str, dict]:
    """Every mailbox Harbor reads itself: Google's, and on Linux the others too
    (service/providers/mail), each with `auth_expired` and theirs with `provider`.

    For anything that means mail. connected_accounts() is Google's alone: Calendar, Tasks,
    Drive and the sign-in itself ask that one. On a Mac the two are the same."""
    google = connected_accounts() if cfg is None else connected_accounts(cfg)
    if not _linux():
        return google
    from service.providers.mail import reader
    return {**reader.connected(), **google}


def mail_last() -> dict[str, dict[str, float]]:
    """account -> part ("headers", "history", "raw", "sent") -> when it was last read, for
    every account in mail_accounts()."""
    if not _linux():
        return _last
    from service.providers.mail import publish, reader
    others = reader.connected()
    return {**{account: parts for account, parts in publish.last.items() if account in others}, **_last}


def mail_errors() -> dict[str, str]:
    """account -> why its newest Inbox read failed, for every account in mail_accounts().
    An account that was read has no entry."""
    if not _linux():
        return _errors
    from service.providers.mail import reader
    others = reader.connected()
    return {**{account: why for account, why in reader.errors.items() if why and account in others}, **_errors}


def mail_locked() -> dict[str, str]:
    """account -> what to tell the person, for each mailbox whose saved sign-in or password
    can't be opened now (Linux; a Mac has none). Google's aren't in mail_accounts() meanwhile."""
    if not _linux():
        return {}
    from service.providers.mail import reader
    return reader.locked()


def _read_elsewhere(account: str) -> bool:
    """Whether service/providers/mail reads this account, not Google (Linux only)."""
    if not _linux():
        return False
    from service.providers.mail import reader
    return reader.owns(account)


def named_accounts() -> set[str]:
    """Every account gmail.json names, connected or not readable right now (no
    Keychain call)."""
    with _history_config_lock:
        return {email for _, email in _token_slots(_read_file())}


def is_connected() -> bool:
    return bool(connected_accounts())


def granted_scopes(account: str, item: dict | None = None) -> set[str]:
    """Scopes Google granted this account at consent.

    A token saved before Calendar was requested has no record: it was granted
    exactly the Gmail read scope, which is what it keeps doing.
    """
    item = connected_accounts().get(account.lower()) if item is None else item
    scopes = (item or {}).get("scopes")
    if not isinstance(scopes, list):
        return {SCOPE} if item else set()
    return {str(scope) for scope in scopes}


def has_calendar(account: str, item: dict | None = None) -> bool:
    return CALENDAR_SCOPE in granted_scopes(account, item)


@contextlib.contextmanager
def bound_account(account: str):
    """Run Google API calls as `account`, with the same disconnect fencing the
    Gmail fetches use: `still_connected()` turns False the moment the account
    is disconnected or reconnected, and `access_token()` refuses after that."""
    account = account.lower()
    cfg = connected_accounts().get(account)
    if cfg is None:
        raise GmailError("That Google account is not connected")
    token = _context.set((account, dict(cfg), _epochs.get(account, 0)))
    try:
        yield
    finally:
        _context.reset(token)


def still_connected() -> bool:
    return _still_connected()


async def access_token(http: httpx.AsyncClient) -> str:
    return await _access_token(http)


def status() -> dict:
    from service.tools import email_tools as E
    cfg = load_config()
    accounts = connected_accounts(cfg)
    sources = {row["account"]: row for row in E.email_source_details() if row["source"] == "gmail"}
    from service import google_calendar_source as C
    from service import google_workspace as W
    workspace = W.status()
    rows = []
    for email, item in accounts.items():
        expired = bool(item.get("auth_expired"))
        error = (_say(SIGNIN_EXPIRED) if expired else
                 _errors.get(email) or sources.get(email, {}).get("error", ""))
        granted = granted_scopes(email, item)
        row = {"email": email, "workspace": bool(item.get("workspace")),
               "workspace_full": W.has_full_scopes(email, item),
               "workspace_requested": bool(item.get("workspace_requested")),
               "workspace_declined": [scope for scope in W.WORKSPACE_SCOPES
                                      if scope not in granted and scope in _consent_scopes()],
               "scope_tier": str(item.get("scope_tier") or ("full" if item.get("workspace") else "")),
               "last_headers_sync": sources.get(email, {}).get("last_success"),
               "fresh": sources.get(email, {}).get("fresh", False) and not expired,
               "last_error": error,
               "expired": expired, "expired_at": item.get("auth_expired") or None,
               "client_source": "builtin" if item.get("client_source") == "builtin" else "user",
               "mail_account_id": item.get("mail_account_id", ""),
               # The Mail account found to hold this mailbox (email_tools binds it):
               # the app needs no Mail read for an account a Google link covers.
               "inferred_native_id": str((E._external_accounts.get(email) or {}).get("inferred_native_id")
                                         or item.get("inferred_native_id", "") or ""),
               "calendar": has_calendar(email, item), **C.account_status(email),
               **_tasks_status(email, item)}
        if _linux():
            row.update(access=granted_access(granted), **_may(granted, expired))
        rows.append({**row, **account_state(row, workspace), "note": account_note(row)})
        if _linux() and row["client_source"] == "builtin":
            rows[-1]["disconnect_note"] = DISCONNECT_ELSEWHERE.format(email=email)
    first = rows[0] if rows else {}
    locked = [_locked_row(email, reason) for email, reason in sorted(locked_accounts().items())]
    _, _, source = resolve_client(cfg)
    elsewhere = any("disconnect_note" in row for row in rows)
    shipped_id, shipped_secret = builtin_client()
    with _flow_lock:
        authorizing = _pending_flow is not None
        authorization = dict(_authorization)
    return {"connected": bool(rows), "email": first.get("email", ""), "accounts": rows + locked,
            **({"reset_note": RESET_ELSEWHERE} if elsewhere else {}),
            # client_id is only ever the user's own client; the built-in one is
            # reported by its source alone, and no secret is ever returned.
            "client_id": cfg.get("client_id", ""),
            "has_secret": bool(cfg.get("client_secret") or _linux() and _saved_client_marked()),
            "client_source": source, "builtin_client": bool(shipped_id),
            "pkce_only": bool(shipped_id and not shipped_secret),
            # Workspace server trouble, once for the section (only with accounts).
            "workspace_note": workspace_note(workspace) if rows else {"message": "", "detail": ""},
            "consent_notice": UNVERIFIED_NOTICE if source == "builtin" else "",
            "last_headers_sync": first.get("last_headers_sync"),
            # Linux: why saved sign-ins can't be used now ("" on a Mac).
            "last_error": first.get("last_error", "") or _linux_problem or _signin_note,
            "authorizing": authorizing, "authorization": authorization,
            # Accounts whose next sign-in also asks for the Workspace scopes.
            "workspace_consent": [r["email"] for r in rows if r["workspace"] and not r["workspace_full"]],
            "mail_accounts": E.native_email_accounts(), "workspace": workspace,
            # "keychain", or "file" while Keychain was unavailable (never the token itself).
            "token_storage": token_storage()}


def _saved_client_marked() -> bool:
    """gmail.json says the password store has the person's own client secret."""
    with _history_config_lock:
        return bool(_read_file().get(CLIENT_SECRET_REF))


def _locked_row(email: str, reason: str) -> dict:
    """A status row for an account whose sign-in can't be used now (unread_accounts)."""
    from service import google_calendar_source as C
    entry = _saved_entries().get(email, {})
    return {"email": email, "workspace": False, "workspace_full": False, "workspace_requested": False,
            "workspace_declined": [], "last_headers_sync": None, "fresh": False, "last_error": reason,
            "expired": False, "expired_at": None,
            "client_source": "builtin" if entry.get("client_source") == "builtin" else "user",
            "mail_account_id": "", "inferred_native_id": "", "calendar": False,
            **C.account_status(email), **_tasks_status(email, {}),
            "access": granted_access(granted_scopes(email, entry)), **_may(set(), False),
            "state": "needs_reconnect" if reason in NEEDS_RECONNECT else "locked",
            "message": reason, "detail": reason, "note": ""}


# The one status line per account. Brief's sync (mail, calendar) and the
# Workspace server are plumbing behind one sign-in, so their problems merge
# into one state and one plain sentence. `detail` keeps the raw reason for
# Advanced; an account on the user's own OAuth client (a developer) sees it
# as the message itself.
_SETTING_UP = "New sign-in is waiting for its first refresh"


def _plain_mail_error(reason: str) -> str:
    low = reason.lower()
    if "read access is missing" in low:
        return "Mail access wasn't granted. Reconnect and allow Gmail."
    if "gmail api" in low or "cloud project" in low:
        return "Mail isn't available for this account yet."
    if "couldn't" in low or "could not be reached" in low or "timed out" in low or "offline" in low:
        return "Google couldn't be reached. Harbor will try again."
    return "Mail isn't syncing right now. Harbor will try again."


def _plain_calendar_error(reason: str) -> str:
    low = reason.lower()
    if "google calendar api" in low or "cloud project" in low:
        return "Calendar isn't available for this account yet."
    if "wasn't granted" in low or "allow calendar" in low:
        return "Calendar wasn't shared. Reconnect and allow Calendar."
    if "timed out" in low:
        return "Google Calendar couldn't be reached. Harbor will try again."
    return "Calendar isn't syncing right now. Harbor will try again."


def _workspace_problem(workspace: dict) -> tuple[str, str]:
    """(plain message, raw detail) when the Workspace server can't serve the
    Google tools, else ("", "")."""
    workspace = workspace if isinstance(workspace, dict) else {}
    prepare = workspace.get("prepare") if isinstance(workspace.get("prepare"), dict) else {}
    if prepare.get("state") == "preparing":
        return "", ""
    if workspace.get("unavailable"):
        return str(workspace["unavailable"]), ""
    if not workspace.get("uvx", True):
        from service import google_workspace
        if google_workspace.BUNDLED_UVX is not None:
            # A packaged app never runs a uvx it did not ship (google_workspace.enable).
            if google_workspace.built_without_uv():
                return ("This build of Harbor was made without uv, so it has no Google tools.",
                        "this build ships no uvx")
            return ("Harbor's copy of uv is missing from the app. Reinstall Harbor, then connect Google again.",
                    "the bundled uvx is missing")
        return ("Google tools need the uv helper. Install it with: brew install uv",
                "uvx was not found on this Mac")
    if prepare.get("state") == "failed":
        return ("Google tools couldn't be set up. Check that this Mac is online, then choose Update settings.",
                str(prepare.get("detail") or ""))
    if not workspace.get("configured"):
        return ("Google tools aren't set up yet. Choose Update settings.",
                "The Workspace server has no entry in mcp.json")
    if workspace.get("error"):
        return "Google tools aren't running right now.", str(workspace["error"])
    return "", ""


def workspace_note(workspace: dict) -> dict:
    """The one section-level note about the Workspace server, or empty
    strings: {"message": plain sentence, "detail": raw reason}."""
    plain, detail = _workspace_problem(workspace)
    return {"message": plain, "detail": detail}


def account_note(row: dict) -> str:
    """A secondary line for an account that declined some optional Workspace
    scopes at a consent that asked for them, else "". Settings shows it once
    (the user can dismiss it); it never changes the account's state."""
    if row.get("workspace") and row.get("workspace_requested") and row.get("workspace_declined"):
        if _linux():
            return "Some of what Harbor asked for (Drive, contacts or Google Tasks) wasn't shared. Reconnect to add it."
        return "Some Google tools (Drive, Docs, Chat…) weren't shared. Reconnect to add them."
    return ""


def account_state(row: dict, workspace: dict | None = None) -> dict:
    """{state, message, detail} for one account row of status().

    state: connected | expired | needs_reconnect | attention. Precedence:
    expired, then the first problem of mail (required), then calendar, then
    needs_reconnect for a sign-in that never asked for the Workspace scopes
    (one from before every consent did, or an account switched off). Workspace
    scopes the user declined at a consent that asked for them are optional:
    they are a note (account_note), never a state. `workspace` is accepted for
    callers but never changes the state."""
    developer = row.get("client_source") == "user"
    def attention(plain: str, detail: str) -> dict:
        return {"state": "attention", "message": detail if developer and detail else plain, "detail": detail}
    if row.get("expired"):
        return {"state": "expired", "message": "Sign-in expired. Reconnect to keep this account up to date.",
                "detail": _say(SIGNIN_EXPIRED)}
    mail = str(row.get("last_error") or "")
    if mail and mail != _SETTING_UP:
        return attention(_plain_mail_error(mail), mail)
    calendar = str(row.get("calendar_error") or "")
    if calendar:
        return attention(_plain_calendar_error(calendar), calendar)
    if (not row.get("workspace")
            or (not row.get("workspace_full") and not row.get("workspace_requested"))):
        # An account intentionally connected with incremental minimal scopes
        # (Gmail + Calendar read-only first) is cleanly connected and upgrades
        # to Drive/Workspace or Tasks on demand.
        if row.get("scope_tier") == "minimal":
            return {"state": "connected", "message": "Connected", "detail": ""}
        return {"state": "needs_reconnect", "message": "Reconnect to finish setup.",
                "detail": "This sign-in predates the Google Workspace scopes"}
    # Workspace server trouble is one section-level note (status()
    # "workspace_note"), never a per-account state: an account whose mail and
    # calendar work is connected.
    return {"state": "connected", "message": "Connected", "detail": ""}


def _tasks_status(email: str, item: dict) -> dict:
    """The account's Google Tasks line (google_tasks_source.account_status)."""
    try:
        from service import google_tasks_source as T
        return T.account_status(email, item)
    except Exception as exc:  # noqa: BLE001 — the rest of the row still shows
        return {"tasks": "attention", "tasks_message": "Google Tasks status couldn't be read.",
                "tasks_error": type(exc).__name__}


def _current() -> tuple[str, dict, int]:
    value = _context.get()
    if value is None:
        raise GmailError("No Gmail account selected")
    return value


def _still_connected() -> bool:
    email, cfg, epoch = _current()
    actual = connected_accounts().get(email)
    return bool(actual and actual.get("refresh_token") == cfg.get("refresh_token") and
                _epochs.get(email, 0) == epoch)


async def _access_token(http: httpx.AsyncClient) -> str:
    email, cfg, _ = _current()
    if not _still_connected():
        raise GmailError("Gmail connection changed during refresh")
    cached = _access.get(email, {})
    if cached.get("token") and time.time() < cached.get("expires", 0) - 60:
        return cached["token"]
    # One refresh per account at a time: the parts sync concurrently, and each
    # POSTing the same refresh token races Google into invalid_grant.
    async with _token_locks.setdefault(email, asyncio.Lock()):
        return await _refresh_access_token(http, email, cfg)


async def _refresh_access_token(http: httpx.AsyncClient, email: str, cfg: dict) -> str:
    if not _still_connected():
        raise GmailError("Gmail connection changed during refresh")
    cached = _access.get(email, {})
    if cached.get("token") and time.time() < cached.get("expires", 0) - 60:
        return cached["token"]  # Another part refreshed it while this one waited.
    if (connected_accounts().get(email) or {}).get("auth_expired"):
        raise GmailError(_say("Google sign-in expired; reconnect this account in Settings ▸ Accounts"))
    refresh_data = {
        "client_id": cfg.get("client_id", ""),
        "refresh_token": cfg.get("refresh_token", ""),
        "grant_type": "refresh_token",
    }
    if cfg.get("client_secret"):
        refresh_data["client_secret"] = cfg["client_secret"]
    response = await http.post(TOKEN_URL, data=refresh_data)
    try:
        body = response.json() if response.content else {}
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    if response.status_code != 200 or "access_token" not in body:
        if body.get("error") == "invalid_grant":
            # Testing-mode tokens for restricted scopes end after 7 days.
            _mark_expired(email, cfg)
            raise GmailError(_say("Google sign-in expired; reconnect this account in Settings ▸ Accounts"))
        raise GmailError("Google token refresh failed")
    if body.get("scope") and SCOPE not in str(body["scope"]).split():
        raise GmailError(_say("Gmail read access is missing; reconnect this account in Settings ▸ Accounts"))
    if not _still_connected():
        raise GmailError("Gmail connection changed during refresh")
    _access[email] = {"token": body["access_token"], "expires": time.time() + float(body.get("expires_in", 3600))}
    return body["access_token"]


class GmailError(RuntimeError):
    pass


class GmailMessageGone(GmailError):
    """HTTP 404 for one message: it was deleted (or moved out of reach) between the
    listing and the fetch. That message is skipped; the rest of the pass goes on."""


def _mark_expired(email: str, snapshot: dict) -> None:
    """Record that this sign-in expired (invalid_grant) and announce it once.

    Only the exact sign-in that failed is marked: a disconnect or a newer
    sign-in in between leaves the account alone. An account already marked
    is not announced again; a reconnect writes a fresh record without it."""
    try:
        with _config_transaction():
            cfg = load_config()
            accounts = connected_accounts(cfg)
            item = accounts.get(email)
            if (not item or item.get("auth_expired")
                    or item.get("refresh_token") != snapshot.get("refresh_token")):
                return
            stamp = int(time.time())
            accounts[email] = {**item, "auth_expired": stamp}
            _save_config({"client_id": cfg.get("client_id", ""),
                          "client_secret": cfg.get("client_secret", ""), "accounts": accounts})
    except Exception as exc:  # noqa: BLE001 — the refresh error is still reported
        print(f"[gmail] could not record the expired sign-in: {type(exc).__name__}", flush=True)
        return
    _announce_expired(email, stamp)


def _announce_expired(email: str, stamp: int) -> None:
    """One durable event per expiry; the app posts one notification for it
    (OverlayModel handles `google_signin_expired`)."""
    try:
        from service.assistant.hub import hub
        from service.assistant.store import signin_expired_key
        hub.publish_sync({"type": "google_signin_expired", "account": email,
                          "expired_at": stamp, "title": "Google sign-in expired",
                          "body": _say("Reconnect in Settings ▸ Accounts.")},
                         dedupe_key=signin_expired_key(email, stamp))
    except Exception as exc:  # noqa: BLE001 — Settings still shows Reconnect
        print(f"[gmail] expired sign-in notice failed: {type(exc).__name__}", flush=True)


_RATE_LIMIT_REASONS = {"ratelimitexceeded", "userratelimitexceeded", "dailylimitexceeded"}


def _api_reasons(response: httpx.Response) -> tuple[set[str], str]:
    """(lower-cased error reasons, error message) from a Google API error body."""
    try:
        body = response.json()
    except ValueError:
        return set(), ""
    error = body.get("error") if isinstance(body, dict) else None
    error = error if isinstance(error, dict) else {}
    reasons = {str(item.get("reason", "")).lower()
               for key in ("errors", "details") for item in (error.get(key) or [])
               if isinstance(item, dict)}
    return reasons, str(error.get("message", ""))


async def _get(http: httpx.AsyncClient, path: str, params: dict | list | None = None) -> dict:
    for attempt in range(4):
        if not _still_connected():
            raise GmailError("Gmail connection changed during refresh")
        token = await _access_token(http)
        if not _still_connected():
            raise GmailError("Gmail connection changed during refresh")
        response = await http.get(f"{API}/{path}", params=params,
                                  headers={"Authorization": f"Bearer {token}"})
        if not _still_connected():
            raise GmailError("Gmail connection changed during refresh")
        if response.status_code == 401:
            _access.pop(_current()[0], None)
            continue
        if response.status_code == 403:
            reasons, message = _api_reasons(response)
            if {"accessnotconfigured", "service_disabled"} & reasons or "has not been used" in message:
                raise GmailError("Turn on the Gmail API in your Google Cloud project "
                                 "(APIs & Services ▸ Library), then wait a minute")
            if reasons & _RATE_LIMIT_REASONS and attempt < 3:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            # Any other 403 will not clear by waiting.
        elif response.status_code in (429, 500, 503) and attempt < 3:
            await asyncio.sleep(1.5 * (attempt + 1))
            continue
        if response.status_code == 404 and path.startswith("messages/"):
            raise GmailMessageGone(f"{path}: HTTP 404")
        if response.status_code != 200:
            raise GmailError(f"{path}: HTTP {response.status_code}")
        return response.json()
    raise GmailError(f"{path}: unauthorized")


# --- message parsing ----------------------------------------------------------

def _clean(value: str) -> str:
    return re.sub(r"[\x01\x02\r\n]+", " ", value or "").strip()


def _decode(value: str) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:  # noqa: BLE001 — malformed encoded-words fall back to raw
        return value or ""


def _header(payload: dict, name: str) -> str:
    for item in (payload or {}).get("headers", []):
        if isinstance(item, dict) and str(item.get("name", "")).lower() == name.lower():
            value = item.get("value", "")
            return value if isinstance(value, str) else ""
    return ""


_AUTH_HEADER = "authentication-results"
_AUTH_KEEP = 16
# One character past service/mail_auth.MAX_HEADER_CHARS (a test pins them together); mail_auth
# itself is imported only where a verdict is asked for, so loading this module stays light.
_AUTH_VALUE_CAP = 8193


def _auth_results(payload: dict) -> list[str]:
    """Every Authentication-Results value, in the order the API lists them, unaltered.

    A value that is not a string is kept as "" in its place, so it still counts (and
    service/mail_auth.py refuses the set) instead of silently vanishing. At most
    _AUTH_KEEP values, each cut one character past mail_auth's cap so an oversized
    one still reads as oversized."""
    headers = (payload or {}).get("headers") if isinstance(payload, dict) else None
    out: list[str] = []
    for item in headers if isinstance(headers, list) else []:
        if isinstance(item, dict) and str(item.get("name", "")).lower() == _AUTH_HEADER:
            value = item.get("value")
            out.append(value[:_AUTH_VALUE_CAP] if isinstance(value, str) else "")
    if len(out) > _AUTH_KEEP:
        return out[:_AUTH_KEEP] + [""]   # "" makes mail_auth refuse a set it cannot see whole
    return out


def _sender_address(raw_from: str) -> str:
    """The address `parseaddr` reads from the raw From header, casefolded ("" if none).

    Parsed BEFORE encoded words are decoded: a name that decodes to "<", "@" or ","
    cannot move it. Carried on every row as `sender_address`, so readers never take
    an address back out of the display name (see service/mail_sender.py)."""
    address = _clean(parseaddr(raw_from or "")[1]).casefold()
    return address if "@" in address and not any(c.isspace() for c in address) else ""


def parse_metadata(message: dict) -> dict:
    payload = message.get("payload") or {}
    raw_from = _header(payload, "From")
    name, address = parseaddr(_decode(raw_from))
    return {"id": message.get("id", ""),
            "ts": int(message.get("internalDate", 0)) / 1000.0,
            "name": _clean(name), "address": _clean(address),
            "sender_address": _sender_address(raw_from),
            "to": _clean(_decode(_header(payload, "To"))),
            "cc": _clean(_decode(_header(payload, "Cc"))),
            "subject": _clean(_decode(_header(payload, "Subject"))),
            "message_id": _clean(_header(payload, "Message-ID")),
            "in_reply_to": _clean(_header(payload, "In-Reply-To")),
            "auth_results": _auth_results(payload),
            "unsubscribe": bool(_header(payload, "List-Unsubscribe")),
            "unread": "UNREAD" in (message.get("labelIds") or []),
            # Which labels it carries (a filter's "Finance"): _sync_folders names its folder.
            "labels": [str(label) for label in message.get("labelIds") or [] if isinstance(label, str)]}


def _sender_field(meta: dict) -> str:
    """The full From for rows that carry NO separate address: "Name <address>", using the
    address read from the RAW header (never one decoded out of an encoded word), or the
    address alone, or the name alone when there is no clean address."""
    address = meta.get("sender_address") or ""
    if meta["name"] and address:
        return f"{meta['name']} <{address}>"
    if address:
        return address
    # No clean address: the name alone, unless the name itself reads like an address or a
    # bracket, which would then pass for one. Such a sender has nothing to show.
    name = str(meta["name"] or "")
    return "" if any(mark in name for mark in "@<>") else name


def _mid_key(message_id) -> str:
    return str(message_id or "").strip().strip("<>").strip().casefold()


def _remember_auth(account: str, gmail_id: str, meta: dict) -> None:
    key = (str(account or "").casefold(), _mid_key(meta.get("message_id")))
    if not key[0] or not key[1] or not gmail_id:
        return
    if key in _auth:
        known = _auth[key]
        if known is None or known["gmail_id"] != gmail_id:
            _auth[key] = None          # two messages, one Message-ID: neither has evidence
            return
    _auth[key] = {"gmail_id": gmail_id, "sender_address": meta.get("sender_address") or "",
                  "auth_results": list(meta.get("auth_results") or [])}


def _forget_auth(account: str) -> None:
    account = str(account or "").casefold()
    for key in list(_auth):
        if key[0] == account:
            _auth.pop(key, None)


def auth_results_for(account: str, message_id: str) -> list[str] | None:
    """The Authentication-Results values Gmail returned for this account's message with
    this RFC Message-ID, in API order; None when unknown (not fetched by this process,
    disconnected, or the Message-ID is shared by two messages). None is no proof."""
    if _read_elsewhere(account):
        from service.providers.mail import reader
        return reader.auth_results_for(account, message_id)
    entry = _auth.get((str(account or "").casefold(), _mid_key(message_id)))
    return list(entry["auth_results"]) if entry else None


def authenticated_for(account: str, message_id: str, from_address: str) -> tuple[bool, str] | None:
    """mail_auth's verdict for that message, or None when there is no evidence (as above).

    `from_address` is the row's real sender (mail_sender.real_address). It must equal the
    address this process read from the fetched message's own From, so a row cannot borrow
    another message's evidence by repeating its Message-ID."""
    if _read_elsewhere(account):           # never by Gmail's rule: those servers aren't Google's
        from service.providers.mail import reader
        return reader.authenticated_for(account, message_id, from_address)
    entry = _auth.get((str(account or "").casefold(), _mid_key(message_id)))
    if not entry:
        return None
    if not entry["sender_address"] or str(from_address or "").strip().casefold() != entry["sender_address"]:
        return False, "sender differs from the fetched message"
    from service import mail_auth
    return mail_auth.authenticated(entry["auth_results"], from_address=entry["sender_address"],
                                   provider="gmail")


def header_line(meta: dict, account: str, unread: bool) -> str:
    # Same H2 record MailReader.swift emits (10 fields). The address field is the
    # one parsed from the raw From header, so header rows' sender_address matches it.
    return _FS.join(["H2", str(int(meta["ts"])), "U" if unread else "R", account,
                     account, meta["name"], meta.get("sender_address") or "", meta["message_id"],
                     meta["subject"], meta["id"]])


def _charset(part: dict) -> str:
    """The charset named on a part's Content-Type, or "" when none is named."""
    match = re.search(r'(?i)\bcharset\s*=\s*"?([\w.:-]+)', _header(part, "Content-Type"))
    return match.group(1) if match else ""


def _b64(data: str, charset: str = "") -> str:
    """A body part's text. Gmail sends the part's bytes in its own charset (Latin-1,
    windows-1252, Shift-JIS...), so decode with that; UTF-8 when none or unknown, or
    when the named codec refuses to decode ("undefined", "idna" raise UnicodeError)."""
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except Exception:  # noqa: BLE001
        return ""
    try:
        return raw.decode(charset or "utf-8", "replace")
    except (LookupError, ValueError):
        return raw.decode("utf-8", "replace")


def _is_attached_file(part: dict) -> bool:
    """A part sent as a file: Content-Disposition attachment, or a filename on it."""
    if str(part.get("filename") or "").strip():
        return True
    disposition = _header(part, "Content-Disposition").strip().lower()
    return disposition.startswith("attachment") or bool(
        re.search(r"(?:^|;)\s*filename\*?\s*=", disposition))


def extract_body(payload: dict) -> str:
    plain: list[str] = []
    markup: list[str] = []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        data = (part.get("body") or {}).get("data")
        # A text file attached to the mail (notes.txt, a log) is a file, not the message:
        # it is listed on the "[Attached: ...]" line and read by read_email_attachments.
        if data and mime in ("text/plain", "text/html") and _is_attached_file(part):
            data = None
        if data and mime == "text/plain":
            plain.append(_b64(data, _charset(part)))
        elif data and mime == "text/html":
            markup.append(_b64(data, _charset(part)))
        for child in part.get("parts") or []:
            walk(child)

    walk(payload or {})
    # A blank plain alternative beside a real HTML part (common in newsletters and
    # notifications) must not stand in for the body.
    if any(p.strip() for p in plain):
        text = "\n".join(plain)
    else:
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", "\n".join(markup))
        text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", text))
    text = re.sub(r"[ \t]+", " ", text.replace("\x01", " ").replace("\x02", " "))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()[:CLOUD_BODY_CAP if _cloud() else BODY_CAP]


MAX_ATTACHMENT_BYTES = 32 * 1024 * 1024
# Tiny inline pictures (logos, signature icons) are not worth showing as attachments.
_TINY_IMAGE_BYTES = 20 * 1024
_ATTACHED_SHOWN = 10
_SAFE_ID = re.compile(r"^[0-9A-Za-z_\-.=]{1,2000}$")


def _file_name(value: str) -> str:
    """A file name from a message, cleaned of control and direction-changing characters."""
    text = "".join(c if c.isprintable() else " " for c in _decode(value or ""))
    text = re.sub("[‪-‮⁦-⁩‎‏]", "", text)
    return " ".join(text.split())[:200]


def _size_text(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{round(size / 1024)} KB"
    return f"{max(0, size)} B"


def attached_line(items: list[tuple[str, int]]) -> str:
    """`[Attached: name (size), ...]` for (name, size) pairs, or "" for none."""
    if not items:
        return ""
    shown = ", ".join(f"{_clean(_file_name(name))} ({_size_text(int(size or 0))})"
                      for name, size in items[:_ATTACHED_SHOWN])
    more = f", +{len(items) - _ATTACHED_SHOWN} more" if len(items) > _ATTACHED_SHOWN else ""
    return f"[Attached: {shown}{more}]"


def attachment_parts(payload: dict) -> list[dict]:
    """The files a message carries: {name, mime, size, attachment_id, inline, data}.

    `data` is the file's bytes when Gmail put them inline in the message, else None."""
    out: list[dict] = []

    def walk(part: dict) -> None:
        name = _file_name(part.get("filename") or "")
        body = part.get("body") or {}
        attachment_id = str(body.get("attachmentId") or "")
        inline_data = body.get("data")
        if name and (attachment_id or inline_data):
            disposition = _header(part, "Content-Disposition").strip().lower()
            inline = disposition.startswith("inline") or bool(_header(part, "Content-ID").strip())
            try:
                size = int(body.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            data = None
            if inline_data and not attachment_id and size <= MAX_ATTACHMENT_BYTES:
                try:
                    data = base64.urlsafe_b64decode(str(inline_data) + "=" * (-len(str(inline_data)) % 4))
                    size = size or len(data)
                except (ValueError, TypeError):
                    data = None
            out.append({"name": name, "mime": str(part.get("mimeType") or "")[:100], "size": size,
                        "attachment_id": attachment_id, "inline": inline, "data": data})
        for child in part.get("parts") or []:
            walk(child)

    walk(payload or {})
    return out


def _worth_listing(item: dict) -> bool:
    tiny_picture = (item["mime"].startswith("image/") and item["inline"]
                    and 0 < item["size"] < _TINY_IMAGE_BYTES)
    return not tiny_picture


def raw_record(message: dict, account: str) -> str:
    meta = parse_metadata(message)
    sender = _sender_field(meta)
    body = extract_body(message.get("payload") or {})
    line = attached_line([(a["name"], a["size"]) for a in attachment_parts(message.get("payload") or {})
                          if _worth_listing(a)])
    if line:
        body = f"{line}\n{body}".strip()
    # Cc last (field 10), the same record MailReader.swift's raw scan writes: mail that
    # copies the user is addressed to them too, and a search finds a copied person.
    return _FS.join([str(int(meta["ts"])), "U" if meta["unread"] else "R", account, account,
                     sender, meta["to"], meta["subject"], meta["message_id"], body, meta.get("cc", "")])


# --- attachments (read-only) ---------------------------------------------------

_HIDDEN_LABELS = frozenset({"SPAM", "TRASH", "DRAFT"})


def _search_word(term: str) -> str:
    """One search term made safe for Gmail's q syntax: no operators, quotes or braces."""
    word = re.sub(r"[^\w@.\- ]", " ", str(term or ""), flags=re.UNICODE)
    word = " ".join(word.split())[:80]
    return f'"{word}"' if " " in word else word


def _noted(found):
    """Set "Learn from my use"'s Google latch (service/inference/use_log.py) when
    Google data was read; returns `found` unchanged."""
    if found:
        _set_use_log_latch()
    return found


def _set_use_log_latch() -> None:
    """Set "Learn from my use"'s Google latch: an account is being linked or its data
    read. Memory only on the event loop; never raises."""
    try:
        from service.inference import use_log
        use_log.note_google_read()
    except Exception:  # noqa: BLE001 - provenance never breaks a read
        pass


def _attachment_message(account: str, message: dict) -> dict | None:
    if _HIDDEN_LABELS & set(message.get("labelIds") or []):
        return None
    meta = parse_metadata(message)
    # Full "Name <address>" and NO separate sender_address: mail_attachments shows this
    # string and merges it with Apple Mail's "Name <address>" form, and attachment_save
    # compares it exactly. A row never carries both a full From and a separate address.
    return {"account": account, "message_id": meta["id"], "rfc_message_id": meta["message_id"],
            "ts": meta["ts"], "sender": _sender_field(meta),
            "subject": meta["subject"], "attachments": attachment_parts(message.get("payload") or {})}


async def search_attachments(account: str, terms: list[str], start: float | None, end: float | None,
                             limit: int = 15) -> list[dict]:
    """Messages with attachments matching every term, newest first, in all mail except
    spam and trash: [{account, message_id, rfc_message_id, ts, sender, subject,
    attachments: [{name, mime, size, attachment_id, inline, data}]}]."""
    if _read_elsewhere(account):
        from service.providers.mail import reader
        return await reader.search_attachments(account, terms, start, end, max(1, min(int(limit), 50)))
    query = ["has:attachment", *(w for w in (_search_word(t) for t in terms or []) if w)]
    if start and math.isfinite(start) and start > 0:
        query.append(f"after:{int(start)}")
    if end and math.isfinite(end) and end > 0:
        query.append(f"before:{int(end)}")
    limit = max(1, min(int(limit), 50))
    with bound_account(account):
        async with httpx.AsyncClient(timeout=20.0) as http:
            listing = await _get(http, "messages", [("q", " ".join(query)), ("maxResults", str(limit)),
                                                    ("includeSpamTrash", "false")])
            ids = [str(item["id"]) for item in listing.get("messages", []) if item.get("id")][:limit]
            gate = asyncio.Semaphore(FETCH_CONCURRENCY)

            async def one(message_id: str) -> dict | None:
                async with gate:
                    try:
                        return await _get(http, f"messages/{message_id}", [("format", "full")])
                    except GmailMessageGone:
                        return None

            messages = await asyncio.gather(*(one(i) for i in ids))
    found = [m for m in (_attachment_message(account.lower(), message)
                         for message in messages if message is not None) if m]
    return _noted(sorted(found, key=lambda m: m["ts"], reverse=True))


# A search reaches past the synced Inbox bodies: each connected account's whole mailbox
# (All Mail: archived, labelled and Skip Inbox mail too), never Spam, Trash or Drafts,
# and never the user's own sent-only mail. At most SEARCH_LIMIT messages per account,
# newest first, each fetched once in full; read-only like every other call here.
SEARCH_LIMIT = 10
SEARCH_TIMEOUT_S = 8.0


async def _search_account(account: str, query: str, limit: int) -> list[dict | None] | None:
    """One Google account's matches in full. None when it was disconnected meanwhile."""
    with bound_account(account):
        async with httpx.AsyncClient(timeout=SEARCH_TIMEOUT_S) as http:
            listing = await _get(http, "messages", [("q", query), ("maxResults", str(limit)),
                                                    ("includeSpamTrash", "false")])
            ids = [str(item["id"]) for item in listing.get("messages", []) if item.get("id")][:limit]
            gate = asyncio.Semaphore(FETCH_CONCURRENCY)

            async def one(message_id: str) -> dict | None:
                async with gate:
                    try:
                        return await _get(http, f"messages/{message_id}", [("format", "full")])
                    except GmailMessageGone:
                        return None

            messages = await asyncio.gather(*(one(i) for i in ids))
            return messages if _still_connected() else None


def _search_rows(account: str, messages: list[dict | None]) -> list[dict]:
    rows = []
    for message in messages:
        if message is None:
            continue
        labels = set(message.get("labelIds") or [])
        if labels & _HIDDEN_LABELS or ("SENT" in labels and "INBOX" not in labels):
            continue
        rows.append({"account": account.lower(), "record": raw_record(message, account.lower()),
                     "in_inbox": "INBOX" in labels})
    return rows


async def _search_every_account(terms: list[str], query: str, *, start: float | None, end: float | None, limit: int,
                                wanted: set[str] | None, missing: dict[str, str]) -> list[dict]:
    """search_all_mail on Linux. Accounts are asked at once, each with its own time limit, so a
    slow or broken one costs only its own results and is named in `missing`."""
    from service.providers.mail import reader

    async def google(account: str, cfg: dict) -> list[dict]:
        if cfg.get("auth_expired"):
            missing[account] = _say(SIGNIN_EXPIRED)
            return []
        try:
            found = await asyncio.wait_for(_search_account(account, query, limit), SEARCH_TIMEOUT_S)
            return _noted(_search_rows(account, found or []))
        except (TimeoutError, httpx.TimeoutException):
            missing[account] = "Google took too long to answer."
        except GmailError as exc:
            missing[account] = str(exc)
        except Exception:  # noqa: BLE001 — one unreadable account never fails the search
            missing[account] = "Google could not be reached."
        return []

    connected = connected_accounts()
    for account, why in locked_accounts().items():
        if wanted is None or account.casefold() in wanted:
            missing[account] = why
    found = await asyncio.gather(
        *(google(account, cfg) for account, cfg in connected.items() if wanted is None or account.casefold() in wanted),
        reader.search_all_mail(terms, start=start, end=end, limit=limit, wanted=wanted, missing=missing))
    return [row for rows in found for row in rows]


async def search_all_mail(terms: list[str], *, start: float | None = None, end: float | None = None,
                          limit: int = SEARCH_LIMIT, accounts: set[str] | None = None,
                          missing: dict[str, str] | None = None) -> list[dict]:
    """Mail matching every term in each connected account's All Mail, newest first:
    [{account, record, in_inbox}], `record` in raw_record's format (body and Cc
    included). An account that can't be read (offline, sign-in expired) is skipped:
    this widens a search, it never stands in for the synced Inbox.

    On Linux every mailbox Harbor reads is searched, and `missing`, when given, gets
    {account: why} for each one that couldn't be."""
    words = [w for w in (_search_word(t) for t in terms or []) if w][:8]
    if not words:
        return []
    query = list(words)
    if start and math.isfinite(start) and start > 0:
        query.append(f"after:{int(start)}")
    if end and math.isfinite(end) and end > 0:
        query.append(f"before:{int(end)}")
    limit = max(1, min(int(limit), 25))
    wanted = {a.casefold() for a in accounts} if accounts else None
    if _linux():
        return await _search_every_account([str(t) for t in terms if _search_word(t)][:8], " ".join(query), start=start,
                                           end=end, limit=limit, wanted=wanted,
                                           missing={} if missing is None else missing)
    found: list[dict] = []
    for account, cfg in connected_accounts().items():
        if cfg.get("auth_expired") or (wanted is not None and account.casefold() not in wanted):
            continue
        try:
            messages = await _search_account(account, " ".join(query), limit)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — one unreadable account never fails the search
            continue
        found += _search_rows(account, messages or [])
    return _noted(found)


async def find_by_rfc_id(account: str, rfc_id: str) -> dict | None:
    """The message with this RFC Message-ID (same shape as search_attachments), or None."""
    if _read_elsewhere(account):
        from service.providers.mail import reader
        return await reader.find_by_rfc_id(account, rfc_id)
    bare = re.sub(r"[^\w@.\-+=!#$%&'*/?^`{|}~]", "", str(rfc_id or "").strip().strip("<>"))
    if not bare:
        return None
    with bound_account(account):
        async with httpx.AsyncClient(timeout=20.0) as http:
            listing = await _get(http, "messages", [("q", f"rfc822msgid:{bare}"), ("maxResults", "3"),
                                                    ("includeSpamTrash", "false")])
            ids = [str(item["id"]) for item in listing.get("messages", []) if item.get("id")]
            for message_id in ids[:1]:
                message = await _get(http, f"messages/{message_id}", [("format", "full")])
                return _noted(_attachment_message(account.lower(), message))
    return None


async def attachment_bytes(account: str, message_id: str, attachment_id: str) -> bytes:
    """One attachment's bytes. GmailError when it is missing, too large or unreadable."""
    if _read_elsewhere(account):           # its ids have their own shape, which its provider checks
        from service.providers.mail import reader
        return await reader.attachment_bytes(account, message_id, attachment_id)
    if not _SAFE_ID.match(str(message_id or "")) or not _SAFE_ID.match(str(attachment_id or "")):
        raise GmailError("That attachment reference is not valid")
    with bound_account(account):
        async with httpx.AsyncClient(timeout=60.0) as http:
            data = await _get(http, f"messages/{message_id}/attachments/{attachment_id}")
    try:
        text = str(data.get("data") or "")
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        raise GmailError("That attachment could not be decoded") from None
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise GmailError("That attachment is too large to read")
    return _noted(raw)


# --- syncing ------------------------------------------------------------------

async def _list_ids(http, limit: int, *, query: str = "", unread: bool = False,
                    label: str = "INBOX", spam: bool = False) -> list[str]:
    ids: list[str] = []
    page = ""
    while len(ids) < limit:
        # No label: the query alone decides (mail outside the Inbox, _sync_folders).
        params: list[tuple[str, str]] = ([("labelIds", label)] if label else []) + [
            ("maxResults", str(min(500, limit - len(ids))))]
        if unread:
            params.append(("labelIds", "UNREAD"))
        if query:
            params.append(("q", query))
        if spam:
            params.append(("includeSpamTrash", "true"))   # the label and query still say which
        if page:
            params.append(("pageToken", page))
        data = await _get(http, "messages", params)
        ids.extend(item["id"] for item in data.get("messages", []))
        page = data.get("nextPageToken", "")
        if not page:
            break
    return ids[:limit]


def _one_message_failed(exc: Exception) -> bool:
    """One message's own fetch failed (an HTTP error on its path, a timeout, a
    payload that won't parse): the rest of the pass goes on without it. A
    sign-in, token, connection or API-setup error is the account's and is not."""
    if isinstance(exc, GmailError):
        text = str(exc)
        return text.startswith("messages/") and not text.endswith(": unauthorized")
    return isinstance(exc, (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError))


async def _ensure_meta(http, ids: list[str]) -> list[str]:
    """Fetch the metadata not cached yet; returns the ids whose fetch failed,
    which callers count as skipped. A message gone since the listing is skipped
    silently, as before. When every one of several fetches fails the cause is
    the account's (offline), so the first error is raised."""
    account = _current()[0]
    missing = [i for i in ids if (account, i) not in _meta]
    _touch(_meta, [(account, i) for i in ids])
    gate = asyncio.Semaphore(FETCH_CONCURRENCY)
    failed: list[str] = []
    errors: list[Exception] = []

    async def one(message_id: str) -> None:
        async with gate:
            try:
                data = await _get(http, f"messages/{message_id}", [
                    ("format", "metadata"), ("metadataHeaders", "From"),
                    ("metadataHeaders", "To"), ("metadataHeaders", "Subject"),
                    ("metadataHeaders", "Message-ID"), ("metadataHeaders", "In-Reply-To"),
                    # Read by service/mail_auth.py; same gmail.readonly scope, no new consent.
                    ("metadataHeaders", "Authentication-Results"),
                    ("metadataHeaders", "List-Unsubscribe")])
                meta = parse_metadata(data)
            except GmailMessageGone:
                return          # callers skip ids with no metadata
            except Exception as exc:  # noqa: BLE001 — only one message's own failure is kept
                if not _one_message_failed(exc):
                    raise
                failed.append(message_id)
                errors.append(exc)
                return
            _meta[(account, message_id)] = meta
            _remember_auth(account, message_id, meta)

    await asyncio.gather(*(one(i) for i in missing))
    if len(missing) > 1 and len(failed) == len(missing):
        raise errors[0]
    if failed:
        print(f"[gmail] skipped {len(failed)} message(s) whose metadata could not be read", flush=True)
    return failed


async def tab_message_ids(days: int, tabs: tuple[str, ...] = ("promotions", "social", "forums"),
                          limit: int = 2000) -> set[str] | None:
    """RFC Message-IDs of inbox mail Gmail filed under `tabs` in the last `days`, across
    every connected account whose sign-in hasn't expired. None when there is no such
    account or any read failed:
    unknown, never an empty set that would read as "nothing to exclude"."""
    accounts = connected_accounts()
    if not accounts:
        return None
    query = f"newer_than:{int(days)}d {{" + " ".join(f"category:{t}" for t in tabs) + "}"
    found: set[str] = set()
    asked = False
    for account, cfg in accounts.items():
        if cfg.get("auth_expired"):
            continue   # its sign-in is dead: don't lose the other accounts' tabs to it
        asked = True
        token = _context.set((account, dict(cfg), _epochs.get(account, 0)))
        try:
            async with httpx.AsyncClient(timeout=10) as http:
                ids = await _list_ids(http, limit, query=query)
                if len(ids) >= limit:
                    return None   # more than we listed: a partial set would let the rest through
                if await _ensure_meta(http, ids):
                    return None   # some headers unread: a partial set would let those through
                for i in ids:
                    mid = _meta.get((account, i), {}).get("message_id", "").strip()
                    if mid:   # Mail's index keeps the angle brackets; match its form
                        found.add(mid if mid.startswith("<") else f"<{mid}>")
        except Exception:  # noqa: BLE001 — a partial answer would wrongly include promotions
            return None
        finally:
            _context.reset(token)
    return found if asked else None


def _lines(ids: list[str], unread_ids: set[str], account: str) -> str:
    rows = [header_line(_meta[(account, i)], account, i in unread_ids)
            for i in ids if (account, i) in _meta]
    return "\n".join(rows)


async def _publish_mail(account: str, **parts: str) -> None:
    """Publish one account's snapshot; its disk write runs off the event loop."""
    from service.tools import email_tools
    async with email_tools.persistence_off_loop():
        email_tools.cache_external_emails(account=account, **parts)


async def _sync_headers(http, account: str) -> None:
    ids = await _list_ids(http, HEADERS_LIMIT)
    unread = set(await _list_ids(http, HEADERS_LIMIT, unread=True))
    skipped = len(await _ensure_meta(http, ids) or ())
    if not _still_connected():
        return
    cap = int(len(ids) >= HEADERS_LIMIT)
    headers = _lines(ids, unread, account) + f"\nC2\x01{account}\x01{account}\x01{len(ids)}\x01{skipped}\x01{cap}"
    await _publish_mail(account, headers=headers)
    _last.setdefault(account, {})["headers"] = time.time()
    for extra in (_sync_folders, _sync_junk):
        try:
            await extra(http, account)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — mail outside the Inbox is an addition: the Inbox sync stands
            pass


# Unread mail of the last week that one of the person's own filters labelled and
# moved out of the Inbox (a "Finance" or "School" label with Skip the Inbox): the
# Inbox reads above never see it. Never Spam, Trash, Sent, Drafts, chats, the
# Promotions or Social tabs, or archived mail with no label of the person's own.
# Headers only, newest first, at most FOLDER_LIMIT; how many more there were is
# reported ("F2"), from one listing of at most FOLDER_LIST_LIMIT ids.
FOLDER_DAYS = 7
FOLDER_LIMIT = 60
FOLDER_LIST_LIMIT = 500
FOLDER_QUERY = (f"is:unread newer_than:{FOLDER_DAYS}d has:userlabels -in:inbox -in:spam -in:trash "
                "-in:sent -in:drafts -in:chats -category:promotions -category:social")
_label_names: dict[str, dict[str, str]] = {}


async def _sync_folders(http, account: str) -> None:
    ids = await _list_ids(http, FOLDER_LIST_LIMIT, query=FOLDER_QUERY, label="")
    kept = ids[:FOLDER_LIMIT]
    await _ensure_meta(http, kept)
    metas = [_meta[(account, i)] for i in kept if (account, i) in _meta]
    names = _label_names.get(account, {})
    if any(label not in names for meta in metas for label in meta.get("labels") or () if label.startswith("Label_")):
        listing = await _get(http, "labels")
        names = {str(item.get("id")): _clean(str(item.get("name") or ""))
                 for item in listing.get("labels") or [] if isinstance(item, dict) and item.get("type") == "user"}
        _label_names[account] = names
    if not _still_connected():
        return
    # The listing decides what is outside the Inbox and unread; a label only names the
    # folder (metadata is cached, so a label added since may be missing from it).
    rows = [header_line(meta, account, True) + _FS
            + next((names[label] for label in meta.get("labels") or () if names.get(label)), "Gmail label")
            for meta in metas]
    if len(ids) > len(kept):
        rows.append(_FS.join(["F2", account, account, str(len(ids) - len(kept))]))
    # Which of this account's messages carry an unsubscribe option (email_tools.mark_unsubscribe).
    rows += [_FS.join(["B2", str(int(meta["ts"])), meta["sender_address"],
                        "P" if "CATEGORY_PROMOTIONS" in (meta.get("labels") or ())
                        and "STARRED" not in (meta.get("labels") or ()) else "", meta["subject"]])
             for (owner, _id), meta in list(_meta.items())
             if owner == account and meta.get("unsubscribe") and meta.get("sender_address")]
    await _publish_mail(account, folders="\n".join(rows))


# Unread Spam of the last week, headers only, newest first, at most JUNK_LIMIT. Spam as
# a whole stays out (noise, phishing); the service uses a row only when the person
# already knows its exact sender (email_tools.junk_rows, sources.mail_rows).
JUNK_LIMIT = 30
JUNK_QUERY = f"in:spam is:unread newer_than:{FOLDER_DAYS}d"


async def _sync_junk(http, account: str) -> None:
    # The SPAM label and includeSpamTrash are the API's documented way to list Spam;
    # the query narrows it to unread mail from the last week.
    ids = await _list_ids(http, JUNK_LIMIT, query=JUNK_QUERY, label="SPAM", spam=True)
    await _ensure_meta(http, ids)
    if not _still_connected():
        return
    rows = [header_line(_meta[(account, i)], account, True) + _FS + "Junk" for i in ids if (account, i) in _meta]
    await _publish_mail(account, junk="\n".join(rows))


async def _sync_sent(http, account: str) -> None:
    """The last week of the user's own sent mail, headers only, kept in memory."""
    ids = await _list_ids(http, SENT_LIMIT, query=f"newer_than:{SENT_DAYS}d", label="SENT")
    await _ensure_meta(http, ids)
    if not _still_connected():
        return
    _sent[account] = [{k: _meta[(account, i)].get(k, "") for k in ("ts", "to", "subject", "message_id", "in_reply_to")}
                      for i in ids if (account, i) in _meta]
    _last.setdefault(account, {})["sent"] = time.time()


def sent_rows() -> list[dict]:
    """Every connected account's recent sent mail, each row naming its account."""
    accounts = connected_accounts()
    found = _noted([{**row, "account": account} for account, rows in list(_sent.items()) if account in accounts
                    for row in rows])
    if not _linux():
        return found
    from service.providers.mail import reader
    return found + reader.sent_rows()


def _with_read_state(record: str, unread: bool) -> str:
    """A cached raw record with its read state brought up to date (field 2)."""
    stamp, _state, rest = record.split(_FS, 2)
    return _FS.join([stamp, "U" if unread else "R", rest])


async def _sync_raw(http, account: str) -> None:
    cloud = _cloud()
    raw_limit = CLOUD_RAW_LIMIT if cloud else RAW_LIMIT
    week_limit = CLOUD_WEEK_RAW_LIMIT if cloud else WEEK_RAW_LIMIT
    week_days = CLOUD_WEEK_RAW_DAYS if cloud else WEEK_RAW_DAYS
    newest = await _list_ids(http, raw_limit)
    week = await _list_ids(http, week_limit, query=f"newer_than:{week_days}d")
    ids = list(dict.fromkeys(newest + week))
    known = _raw.setdefault(account, {}) if cloud else _raw.get(account, {})
    missing = [i for i in ids if i not in known]
    # Every listed id is among the newest RAW_LIMIT + WEEK_RAW_LIMIT unread inbox
    # messages if it is unread at all, so one list call re-reads the read state of
    # the cached ones instead of a full fetch each.
    unread = set(await _list_ids(http, raw_limit + week_limit, unread=True)) if len(missing) < len(ids) else set()
    if cloud:
        await _sync_raw_pass(http, account, ids, known, missing, unread)
        return
    gate = asyncio.Semaphore(FETCH_CONCURRENCY)
    fetched: dict[str, str] = {}

    async def one(message_id: str) -> None:
        async with gate:
            try:
                message = await _get(http, f"messages/{message_id}", [("format", "full")])
            except GmailMessageGone:
                return
        if _still_connected():
            # Kept in `_raw` the moment it lands, as the cloud pass does: a pass its
            # timeout cuts short keeps what it fetched, and the next fetches the rest.
            record = raw_record(message, account)
            fetched[message_id] = _raw.setdefault(account, {})[message_id] = record
            _remember_auth(account, message_id, parse_metadata(message))

    await asyncio.gather(*(one(i) for i in missing))
    if not _still_connected():
        return
    # A message deleted since the listing has no record: leave it out.
    records = {i: fetched[i] if i in fetched else _with_read_state(known[i], i in unread)
               for i in ids if i in fetched or i in known}
    _raw[account] = records
    await _publish_mail(account, raw=_RS.join(records.values()))
    _last.setdefault(account, {})["raw"] = time.time()


async def _sync_raw_pass(http, account: str, ids: list[str], store: dict[str, str],
                         missing: list[str], unread: set[str]) -> None:
    """Cloud-everything raw sync: at most CLOUD_RAW_FETCHES_PER_PASS of the newest
    missing bodies, each kept in `store` (`_raw[account]`) the moment it lands, then
    every listed body held so far published newest first. Done (`_last`) only once
    nothing is missing, so the next run continues a busy inbox where this one stopped."""
    batch = missing[:CLOUD_RAW_FETCHES_PER_PASS]        # `ids` lists newest first
    fresh: set[str] = set()
    gone: set[str] = set()
    gate = asyncio.Semaphore(FETCH_CONCURRENCY)

    async def one(message_id: str) -> None:
        async with gate:
            try:
                message = await _get(http, f"messages/{message_id}", [("format", "full")])
            except GmailMessageGone:
                gone.add(message_id)
                return
        if _still_connected():
            store[message_id] = raw_record(message, account)
            fresh.add(message_id)
            _remember_auth(account, message_id, parse_metadata(message))

    await asyncio.gather(*(one(i) for i in batch))
    if not _still_connected():
        return
    records = {i: store[i] if i in fresh else _with_read_state(store[i], i in unread)
               for i in ids if i in store}
    _raw[account] = records
    await _publish_mail(account, raw=_RS.join(records.values()))
    if len(records) == len(ids) - len(gone):
        _last.setdefault(account, {})["raw"] = time.time()


def _cached_history_lines(account: str) -> dict[str, str]:
    """This account's published history header lines by Gmail id (the H2 record's
    last field), from the cache restored at launch: a header never changes under
    its id, so a resumed walk fetches only the ids it has not seen."""
    from service.tools import email_tools
    text = (email_tools._external_accounts.get(account) or {}).get("history") or ""
    lines: dict[str, str] = {}
    for line in str(text).splitlines():
        parts = line.split(_FS)
        if len(parts) == 10 and parts[0] == "H2" and parts[3] == account and parts[9]:
            lines[parts[9]] = line
    return lines


def _with_header_read_state(line: str, unread: bool) -> str:
    parts = line.split(_FS)
    parts[2] = "U" if unread else "R"
    return _FS.join(parts)


async def _sync_history(http, account: str) -> None:
    cloud = _cloud()
    limit = CLOUD_HISTORY_LIMIT if cloud else HISTORY_LIMIT
    days = CLOUD_HISTORY_DAYS if cloud else HISTORY_DAYS
    ids = await _list_ids(http, limit, query=f"newer_than:{days}d")
    unread = set(await _list_ids(http, limit, unread=True))
    if cloud:
        await _sync_history_pass(http, account, ids, unread, limit)
        return
    skipped = len(await _ensure_meta(http, ids) or ())
    if not _still_connected():
        return
    cap = int(len(ids) >= limit)
    history = _lines(ids, unread, account) + f"\nC2\x01{account}\x01{account}\x01{len(ids)}\x01{skipped}\x01{cap}"
    await _publish_mail(account, history=history)
    _last.setdefault(account, {})["history"] = time.time()


async def _sync_history_pass(http, account: str, ids: list[str], unread: set[str], limit: int) -> None:
    """Cloud-everything history: resume from the cached header lines, fetch at most
    CLOUD_HISTORY_FETCHES_PER_PASS unseen headers (newest first), and publish every
    line held so far. A partial walk carries the cap flag, so coverage says there is
    more; it is done (`_last`) only once every listed id has a line."""
    prior = _cached_history_lines(account)
    unseen = [i for i in ids if (account, i) not in _meta and i not in prior]
    await _ensure_meta(http, unseen[:CLOUD_HISTORY_FETCHES_PER_PASS])
    if not _still_connected():
        return
    rows = []
    for i in ids:
        if (account, i) in _meta:
            rows.append(header_line(_meta[(account, i)], account, i in unread))
        elif i in prior:
            rows.append(_with_header_read_state(prior[i], i in unread))
    done = len(rows) == len(ids)
    cap = int(len(ids) >= limit or not done)
    history = "\n".join(rows) + f"\nC2\x01{account}\x01{account}\x01{len(rows)}\x010\x01{cap}"
    await _publish_mail(account, history=history)
    if done:
        _last.setdefault(account, {})["history"] = time.time()


async def _sync_account(account: str, parts: tuple[str, ...]) -> bool:
    from service.tools import email_tools as E
    # Capture config INSIDE the per-account lock. Disconnect/reconnect increments
    # an epoch and invalidates every in-flight publication and token write.
    if len(parts) > 1:
        return all(await asyncio.gather(*(_sync_account(account, (part,)) for part in parts)))
    lock = _locks.setdefault((account, parts[0]), asyncio.Lock())
    async with lock:
        cfg = connected_accounts().get(account)
        if cfg is None:
            return False
        if cfg.get("auth_expired"):
            # The refresh token is dead. Retrying only POSTs it to Google again
            # and re-persists the mail cache; a reconnect writes a fresh record.
            return False
        token = _context.set((account, dict(cfg), _epochs.get(account, 0)))
        part = parts[0]
        started = time.time()
        try:
            async with httpx.AsyncClient(timeout=10) as http:
                for part in parts:
                    await {"headers": _sync_headers, "raw": _sync_raw, "sent": _sync_sent,
                           "history": _sync_history}[part](http, account)
            if not _still_connected():
                return False
            if part == "headers":
                _errors.pop(account, None)
            return True
        except asyncio.CancelledError:
            if _still_connected() and _last.get(account, {}).get(part, 0) >= started:
                # Published before the cut (headers, then their Folders/Junk extras
                # ran over): the part is fresh, so nothing timed out for it.
                if part == "headers":
                    _errors.pop(account, None)
            elif _still_connected():
                reason = "Google refresh timed out; showing the last available cache"
                if part == "headers":
                    _errors[account] = reason
                E.external_email_error(account, part, reason)
            raise
        except Exception as exc:
            if _still_connected():
                # Never expose HTTP payloads, query strings, tokens, or PII in errors.
                reason = str(exc) if isinstance(exc, GmailError) else "Google could not be reached; try again when online"
                if part == "headers":
                    _errors[account] = reason
                E.external_email_error(account, part, reason)
            return False
        finally:
            _context.reset(token)


async def sync(parts: tuple[str, ...] = ("headers",)) -> bool:
    from service.tools import email_tools as E
    accounts = connected_accounts()
    async with E.persistence_off_loop():
        E.configure_external_accounts(accounts)
    if not accounts:
        return False
    results = await asyncio.gather(*(_sync_account(account, parts) for account in accounts))
    return all(results)


async def refresh_if_stale(max_age: float = 60.0, timeout: float = 12.0,
                           parts: tuple[str, ...] = ("headers",)) -> None:
    """Bounded on-demand refresh. Checking headers never fetches bodies. On Linux it
    covers every mailbox in mail_accounts()."""
    from service.tools import email_tools as E
    accounts = connected_accounts()
    elsewhere = mail_accounts().keys() - accounts.keys()      # none on a Mac
    if not accounts and not elsewhere:
        return
    async with E.persistence_off_loop():
        E.configure_external_accounts(accounts)

    async def refresh(account):
        needed = tuple(part for part in parts if not _last.get(account, {}).get(part) or
                       not 0 <= time.time() - _last[account][part] <= max_age)
        if not needed:
            return
        # Each part has its own timeout: a slow body fetch must not mark headers that
        # already arrived as timed out.
        await asyncio.gather(*(one(account, part) for part in needed))

    async def one(account, part):
        try:
            await asyncio.wait_for(_sync_account(account, (part,)), timeout)
        except asyncio.TimeoutError:
            # A part published meanwhile (by this refresh before its extras ran over,
            # or by a background sync it waited on) is fresh, not timed out.
            if not 0 <= time.time() - _last.get(account, {}).get(part, 0) <= max_age:
                E.external_email_error(account, part, "Google refresh timed out; showing the last available cache")

    others = []
    if elsewhere:
        from service.providers.mail import reader
        others.append(reader.refresh(parts, max_age, timeout))
    await asyncio.gather(*(refresh(account) for account in accounts), *others)


async def run() -> None:
    """Fetch providers independently; a slow history walk cannot block new mail."""
    from service.tools import email_tools as E
    # Read Keychain (and move any token still in the file) off the event loop first.
    await asyncio.to_thread(load_config)
    E.configure_external_accounts(connected_accounts())
    while True:
        accounts = connected_accounts()
        async with E.persistence_off_loop():       # every minute: its disk write leaves the loop
            E.configure_external_accounts(accounts)
        async def update(account, part):
            try:
                await asyncio.wait_for(_sync_account(account, (part,)), 30)
            except asyncio.TimeoutError:
                pass
        now = time.time()
        await asyncio.gather(*(update(account, part) for account in accounts
                               for part, every in (("headers", HEADERS_EVERY), ("history", HISTORY_EVERY),
                                                   ("raw", RAW_EVERY),
                                                   ("sent", SENT_EVERY))
                               if now - _last.get(account, {}).get(part, 0) >= every))
        # Google Calendar for accounts that granted it (every CALENDAR_EVERY).
        from service import google_calendar_source as C
        try:
            await C.refresh_due(accounts)
        except Exception as exc:  # noqa: BLE001 — the mail loop must keep running
            print(f"[google_calendar] refresh failed: {type(exc).__name__}", flush=True)
        # Google Tasks for switched-on accounts that can read it (every TASKS_EVERY).
        from service import google_tasks_source as T
        try:
            await T.refresh_due(accounts)
        except Exception as exc:  # noqa: BLE001 — the mail loop must keep running
            print(f"[google_tasks] refresh failed: {type(exc).__name__}", flush=True)
        await asyncio.sleep(60)


# --- Linux: no token or client secret in any file -------------------------------
#
# There gmail.json names each secret and never holds one. A refresh token is kept by
# google_tokens under its own account name, as on a Mac. A client secret is kept under the
# same service, and its entry records CLIENT_SECRET_REF, the name it is kept under. That name
# is a hash of the secret, so one secret can never replace another, and a value that reads
# back wrong is noticed.
#
# The order is always: store it, read it back, then write the file. A file that already holds
# a secret (an older build's, or one copied here) is moved whole the first time it is read.
# Until that works its plain copy is neither used, nor written again, nor removed: it may be
# the only copy of a sign-in that still works. Nothing else is saved meanwhile either.
#
# The store can be slow, so it is called only on a worker (_keychain_barred), with _sync_lock
# held. Everywhere else what was read before is used, and a worker reads the rest.
#
# What no file needs any more is removed from the store the same way round: LEFT_KEY in
# gmail.json lists its name (a hash, never an address) in the same write that stops using it,
# or before a new sign-in is stored, and the name goes only once the store has deleted it. So
# a disconnect made while the store is locked is finished later, also after a restart. Google
# is asked to end a sign-in before its token is deleted: afterwards nobody could.

CLIENT_SECRET_REF = "client_secret_ref"
LEFT_KEY = "left_in_store"
# Names of sign-ins stored and never used: deleted without asking Google, because ending one would
# end every sign-in of that person with this Google project, on their other computers too.
UNUSED_KEY = "unused_in_store"
LEFT_NAME = re.compile(r"google(?:-client)?:[0-9a-f]{64}")      # anything else in that list is dropped
LINUX_HOLD_S = 30.0           # between tries that nobody asked for
REVOKE_HOLD_S = 600.0         # the same, for asking a Google that couldn't be reached
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
ENDED = ("revoked", "ended")  # Google confirmed it, or said the sign-in had ended already
SIGNIN_NOT_SAVED = "Your Google sign-in could not be saved. Try again."
NEEDS_UNLOCK = "Your saved passwords are locked. Unlock them in Settings, then try again."
SIGNIN_MISSING = "The saved sign-in for this account is missing. Reconnect in Settings."
NOT_READ_YET = "Harbor hasn't opened this account's saved sign-in yet. Try again in a moment."
TOKEN_GONE = "This account's saved sign-in is no longer in your saved passwords. Connect Google again."
# For the confirmations before Disconnect and Reset on Linux, with Harbor's built-in Google app:
# Google ends a person's sign-ins to that app everywhere at once, so the Mac's go too.
DISCONNECT_ELSEWHERE = ("Disconnecting also signs Harbor out of {email} on your other computers, such as your Mac. "
                        "You can connect it again there.")
RESET_ELSEWHERE = "Resetting also signs Harbor out of your Google accounts on your other computers."
TOKEN_UNUSABLE = "This account's saved sign-in couldn't be used. Connect Google again."
# unread_accounts' reasons that only connecting again mends
NEEDS_RECONNECT = (SIGNIN_MISSING, TOKEN_GONE, TOKEN_UNUSABLE)
GRANT_LEFT = ("Google may still list Harbor as connected. You can remove it at "
              "myaccount.google.com/permissions, which also disconnects Harbor on your other computers.")

_client_secrets: dict[str, str] = {}      # name -> client secret, as the store read it back
_ended: dict[str, str] = {}               # token's name -> what Google last said about ending it
_tokens_gone: set[str] = set()            # addresses whose token the store says it doesn't have
_tokens_unusable: set[str] = set()        # addresses whose item in the store holds another token
_secrets_gone: set[str] = set()           # names of client secrets the store says it doesn't have
_elsewhere: set[str] = set()              # left names this store doesn't have and the one before it may
_signin_note = ""                         # a sign-in that came to nothing and may still be listed at Google
_linux_problem = ""                       # why the last try left something undone
_linux_hold_until = 0.0
_revoke_hold_until = 0.0
_unsaved_signin: tuple | None = None      # (address, token, the token it replaced, secret's name)
_signin_lock = asyncio.Lock()
_answered: dict = {}                      # what Google gave the sign-in that is finishing now


class StoreRefused(GmailError):
    """The password store would not keep or give something. Its text is ready to show."""


def _linux() -> bool:
    from service import hostplatform
    return hostplatform.IS_LINUX


def _say(text: str) -> str:
    """Harbor's own wording for this system: Linux has no Accounts/Privacy sub-page and is no Mac."""
    if not _linux():
        return text
    return (text.replace("Settings ▸ Accounts", "Settings")
                .replace("Settings ▸ Privacy", "Settings")
                .replace("this Mac", "this computer"))


@contextlib.contextmanager
def _store_errors():
    """service.linux.secrets, with a refusal as StoreRefused in the store's own words. An
    unplanned error's text is never repeated: it could quote what was being saved."""
    from service.linux import secrets as store
    try:
        yield store
    except GmailError:
        raise
    except store.SecretsError as exc:
        raise StoreRefused(str(exc)) from None
    except Exception as exc:  # noqa: BLE001
        print(f"[gmail] the password store failed: {type(exc).__name__}", flush=True)
        raise StoreRefused(SIGNIN_NOT_SAVED) from None


def _secret_ref(secret: str) -> str:
    return "google-client:" + hashlib.sha256(b"google-client-secret-v1:" + secret.encode("utf-8")).hexdigest()


def store_client_secret(secret: str) -> str:
    """Keep a client secret and read it back; the name it is kept under. Worker only."""
    from service.config.google_tokens import SERVICE
    ref = _secret_ref(secret)
    with _store_errors() as store:
        store.set(SERVICE, ref, secret, label="Harbor: Google app")
        if store.get(SERVICE, ref) != secret:
            raise StoreRefused(SIGNIN_NOT_SAVED)
    _client_secrets[ref] = secret
    _secrets_gone.discard(ref)
    return ref


def client_secret_named(ref: str) -> str:
    """What a worker has read under this name, or ""."""
    return _client_secrets.get(ref, "")


def _store_token(email: str, token: str) -> None:
    """Keep a refresh token through google_tokens, which reads it back. Worker only."""
    from service.config import google_tokens
    if google_tokens.store(email, token):
        return
    if google_tokens._SAFE.fullmatch(token):
        with _store_errors() as store:         # google_tokens says only yes or no: hear why
            store.set(google_tokens.SERVICE, google_tokens.account_name(email), token)
        if google_tokens.store(email, token):
            return
    raise StoreRefused(SIGNIN_NOT_SAVED)


def _entries(data: dict) -> list[dict]:
    """Every place in gmail.json that can hold a secret, an account with no address included."""
    accounts = data.get("accounts")
    return [data, *(v for v in (accounts.values() if isinstance(accounts, dict) else ()) if isinstance(v, dict))]


def _plain_secrets(data: dict) -> bool:
    return any(item.get("refresh_token") or item.get("client_secret") for item in _entries(data))


def _plain_tokens(data: dict) -> set[str]:
    return {str(item["refresh_token"]) for item in _entries(data) if item.get("refresh_token")}


def _secret_refs(data: dict) -> set[str]:
    return {str(item[CLIENT_SECRET_REF]) for item in _entries(data) if item.get(CLIENT_SECRET_REF)}


def _token_name(email: str) -> str:
    from service.config import google_tokens
    return google_tokens.account_name(email)


def _names(raw: dict) -> set[str]:
    """What gmail.json uses in the store."""
    return _secret_refs(raw) | {_token_name(email) for email in _keychain_emails(raw)}


def _left(raw: dict, key: str = LEFT_KEY) -> set[str]:
    """What gmail.json says is still to be deleted from the store, after ending it at Google."""
    names = raw.get(key)
    return {name for name in names if isinstance(name, str) and LEFT_NAME.fullmatch(name)} if isinstance(
        names, list) else set()


def _keyring_hidden() -> bool:
    """Whether the encrypted file is in use where Harbor kept passwords in a keyring before: what
    this store doesn't have may still be in that keyring, which Harbor no longer opens."""
    from service.linux import secrets as store
    return os.path.lexists(store.file_path()) and os.path.lexists(store.data_dir() / "keyring-used")


def _write_names(out: dict, old: dict, add: set[str] | frozenset[str] = frozenset()) -> None:
    """Write gmail.json in place of `old`. Every name it stops using is left to delete.
    Nothing left to say: no file. Both locks held."""
    left = (_left(old) | add | _names(old)) - _names(out)
    unused = (_unused(old) | _unused(out)) - left - _names(out)
    out.pop(LEFT_KEY, None)
    out.pop(UNUSED_KEY, None)
    if left:
        out[LEFT_KEY] = sorted(left)
    if unused:
        out[UNUSED_KEY] = sorted(unused)
    if out:
        _write_file(out)
    else:
        CONFIG_PATH.unlink(missing_ok=True)


def _unused(raw: dict) -> set[str]:
    """What gmail.json says is still to be deleted from the store, without asking Google."""
    return _left(raw, UNUSED_KEY)


def _odd_lists(raw: dict) -> bool:
    """Whether either list holds something that can't be a name, or a name twice."""
    return any(raw.get(key, []) != sorted(_left(raw, key)) for key in (LEFT_KEY, UNUSED_KEY))


def note_unused(names: set[str]) -> None:
    """Names of a sign-in that is being stored and isn't used yet. Listed before it is stored."""
    with _history_config_lock, _file_lock():
        old = _read_file()
        names -= _left(old) | _names(old)      # a disconnect's own list wins: it ends it at Google
        if names - _unused(old):
            _write_names({**json.loads(json.dumps(old)), UNUSED_KEY: sorted(_unused(old) | names)}, old)


def note_left(names: set[str]) -> None:
    """Names to delete from the store unless a file uses them when that is done."""
    with _history_config_lock, _file_lock():
        old = _read_file()
        if names - _left(old) - _names(old):
            _write_names(json.loads(json.dumps(old)), old, names)


def _holds_secrets(raw: dict) -> bool:
    """Whether gmail.json has, or names, a secret. Looks at the data alone: a file without
    accounts loads neither the store nor hostplatform."""
    return bool(_left(raw) or _unused(raw) or _plain_secrets(raw) or _secret_refs(raw) or _keychain_emails(raw))


def make_private(path: Path) -> None:
    """Owner-only, through an open file and never a link."""
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)


def _linux_waiting(raw: dict) -> bool:
    """Whether a worker has something to move, delete or read (asks the store nothing)."""
    left = (_left(raw) | _unused(raw)) - _elsewhere          # asked once each time the store opens
    if _odd_lists(raw):
        return True                            # something in the list isn't a name
    if left:
        from service import google_workspace
        left -= {google_workspace.client_secret_ref()}       # kept while mcp.json uses it
    if left or _plain_secrets(raw) or _secret_refs(raw) - set(_client_secrets):
        return True
    marked = [(email, item.get(TOKEN_FINGERPRINT_KEY) or None) for item, email in _token_slots(raw)
              if item.get(TOKEN_STORE_KEY) == KEYCHAIN]
    if not marked:
        return False
    from service.config import google_tokens
    return any(not google_tokens.cached(email, want) for email, want in marked)


def _read_linux(raw: dict) -> dict:
    """_read_tokens for Linux. Returns gmail.json as it is afterwards."""
    if time.monotonic() < _linux_hold_until or not _linux_waiting(raw):
        return raw
    if _keychain_barred():
        if not _sync_lock.locked():            # else a worker is at it already
            _schedule_keychain_sync()
        return raw
    _linux_sync()
    with _history_config_lock:
        return _read_file()


def _linux_barred() -> bool:
    """_keychain_barred, without loading the token store in a Harbor that has no Google account."""
    if "service.config.google_tokens" in sys.modules:
        return _keychain_barred()
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return (holding_barrier() or _history_config_lock._is_owned()
                or getattr(_file_lock_held, "depth", 0) > 0)


def _store_opened() -> None:
    """The person unlocked the store, or chose another: nothing waits out an earlier refusal."""
    _ask_again()
    _schedule_keychain_sync()


def _ask_again() -> None:
    global _linux_hold_until, _revoke_hold_until
    _linux_hold_until = _revoke_hold_until = 0.0
    _elsewhere.clear()
    if "service.config.google_tokens" in sys.modules:
        from service.config import google_tokens
        google_tokens.forget_failures()


def _linux_sync(*, asked: bool = False, last_try: set[str] | frozenset[str] = frozenset()) -> None:
    """keychain_sync for Linux: move what is plain, delete what nothing names any more, read
    what the files name, and tidy up after the Workspace server.

    `asked`: the person is waiting for this, so no earlier refusal is waited out. `last_try`:
    names to delete even when Google can't be asked to end the sign-in."""
    global _linux_problem, _linux_hold_until
    if _linux_barred():
        _schedule_keychain_sync()
        return
    from service import google_workspace
    with _sync_lock:
        if asked:
            _ask_again()
        problem = ""
        for step in (_move_plain, functools.partial(_delete_unused, last_try), _read_named,
                     google_workspace.settle_linux):
            try:
                step()
            except StoreRefused as exc:
                problem = problem or str(exc)
            except OSError as exc:
                print(f"[gmail] saved sign-ins: {type(exc).__name__}", flush=True)
                problem = problem or SIGNIN_NOT_SAVED
        with _history_config_lock:
            raw = _read_file()
            left = _linux_waiting(raw)
        if problem or _holds_secrets(raw):
            from service.linux import secrets as store
            store.on_change(_store_opened)
        _linux_problem = problem
        _linux_hold_until = time.monotonic() + LINUX_HOLD_S if problem or left else 0.0


def _move_plain() -> None:
    """Every plain token and client secret in gmail.json into the store, then their names in
    its place: all of them or none. Worker only, _sync_lock held."""
    with _history_config_lock:
        raw = _read_file()
    if not _plain_secrets(raw):
        return
    from service.config import google_tokens
    make_private(CONFIG_PATH)                  # it stays until this works
    moved = json.loads(json.dumps(raw))
    for item, email in _token_slots(moved):
        token = str(item.pop("refresh_token", None) or "")
        if token:
            _store_token(email, token)
            item[TOKEN_STORE_KEY], item[TOKEN_FINGERPRINT_KEY] = KEYCHAIN, google_tokens.fingerprint(token)
    for item in _entries(moved):
        item.pop("refresh_token", None)        # only one with no address is left, which nothing can use
        secret = str(item.pop("client_secret", None) or "")
        if secret:
            item[CLIENT_SECRET_REF] = store_client_secret(secret)
    with _history_config_lock, _file_lock():
        if _read_file() != raw:
            raise StoreRefused(SIGNIN_NOT_SAVED)      # changed meanwhile: the next try moves that one
        _write_names(moved, raw)


def _plain_moved() -> None:
    """Try the move now; StoreRefused while a plain copy has to stay."""
    with _sync_lock:
        _move_plain()


def _delete_unused(last_try: set[str] | frozenset[str] = frozenset()) -> None:
    """Remove what gmail.json lists as left in the store. A sign-in is ended at Google first;
    while Google can't be reached its token stays for the next try, unless it is in
    `last_try`. One name the store refuses doesn't stop the others. Worker only, _sync_lock held."""
    with _history_config_lock:
        raw = _read_file()
    ending, left = _left(raw), _left(raw) | _unused(raw)
    if _odd_lists(raw):
        with _history_config_lock, _file_lock():
            old = _read_file()
            _write_names(dict(old), old)
    if not left:
        return
    from service import google_workspace
    from service.config.google_tokens import SERVICE, forget_item
    saving = _saving_names()
    done, refused = left & _names(raw) - saving, None
    for name in sorted(left - _names(raw) - saving - _elsewhere - {google_workspace.client_secret_ref()}):
        try:
            with _store_errors() as store:
                if _keyring_hidden() and not store.exists(SERVICE, name):
                    _elsewhere.add(name)       # stays listed, so Reset can say so
                    continue
            if name in ending and name.startswith(TOKEN_PREFIX) and not _end_signin(name, name in last_try):
                continue
            with _store_errors() as store:
                store.delete(SERVICE, name)
        except StoreRefused as exc:
            refused = refused or exc
            continue
        forget_item(name)
        _client_secrets.pop(name, None)
        done.add(name)
    if done:
        with _history_config_lock, _file_lock():
            old = _read_file()
            out = {**old, LEFT_KEY: [], UNUSED_KEY: sorted(_unused(old) - done)}
            _write_names(out, {**old, LEFT_KEY: sorted(_left(old) - done), UNUSED_KEY: sorted(_unused(old) - done)})
    if refused:
        raise refused


TOKEN_PREFIX = "google:"                  # google_tokens.account_name


def _end_signin(name: str, last_try: bool) -> bool:
    """Ask Google to end the sign-in kept under `name`. Whether its token may go now.
    StoreRefused when it can't be read: then Google can't be asked yet."""
    global _revoke_hold_until
    from service.config.google_tokens import SERVICE
    with _store_errors() as store:
        token = store.get(SERVICE, name)
    if not token:
        return True
    if not last_try and (time.monotonic() < _revoke_hold_until or _signin_lock.locked()):
        return False                           # a sign-in finishing now may be for the same account
    _ended[name] = answer = asyncio.run(_revoke(token))
    if answer != "offline":
        return True
    _revoke_hold_until = time.monotonic() + REVOKE_HOLD_S
    return last_try


async def _revoke(token: str) -> str:
    """Ask Google to end a sign-in: "revoked", "ended" (it had already), "rejected", or
    "offline" when Google couldn't be reached or couldn't answer now."""
    try:
        async with httpx.AsyncClient(timeout=5) as http:
            answer = await http.post(REVOKE_URL, data={"token": token})
        if answer.status_code == 200:
            return "revoked"
        if answer.status_code == 429 or answer.status_code >= 500:
            return "offline"
        body = answer.json() if answer.content else {}
        return "ended" if isinstance(body, dict) and body.get("error") == "invalid_token" else "rejected"
    except ValueError:
        return "rejected"
    except Exception:  # noqa: BLE001
        return "offline"


def empty_store() -> tuple[int, int, int, bool]:
    """Reset Harbor: end and delete every Google sign-in and client secret still in the store,
    and end each one an older file still holds in the clear; the files are deleted next.
    (sign-ins that couldn't be deleted, sign-ins that weren't in the store, sign-ins deleted
    without Google ending them, whether a client secret may be left.) Worker only.

    Nothing tries again after this, so what can't be read is deleted all the same."""
    from service import google_workspace
    from service.config.google_tokens import SERVICE, forget_item
    with _sync_lock:
        _ask_again()
        with _history_config_lock:
            raw = _read_file()
        kept = missing = unended = 0
        secret_kept = False
        unused = _unused(raw) - _left(raw) - _names(raw)
        for name in sorted((_left(raw) | unused | _names(raw) | {google_workspace.client_secret_ref()}) - {""}):
            signin = name.startswith(TOKEN_PREFIX)
            try:
                with _store_errors() as store:
                    found = store.exists(SERVICE, name)
                    if found:
                        _ended[name] = "unreadable"
                        if signin and name not in unused:
                            with contextlib.suppress(StoreRefused):
                                _end_signin(name, True)
                        store.delete(SERVICE, name)
            except StoreRefused:
                kept += signin
                secret_kept = secret_kept or not signin
                continue
            missing += signin and not found
            secret_kept = secret_kept or (not signin and not found and _keyring_hidden())
            unended += signin and found and name not in unused and _ended.get(name) not in ENDED
            forget_item(name)
            _client_secrets.pop(name, None)
        # Never moved into the store, because it was locked or isn't there.
        answer = ""
        for token in sorted(_plain_tokens(raw) | google_workspace.plain_tokens()):
            if answer != "offline":            # asking again for each one would outlast the reset's wait
                answer = asyncio.run(_revoke(token))
            unended += answer not in ENDED
    return kept, missing, unended, secret_kept


def _read_named() -> None:
    """Read every token and client secret that gmail.json and mcp.json name."""
    from service import google_workspace
    with _history_config_lock:
        raw = _read_file()
    refused = None
    for ref in sorted((_secret_refs(raw) | {google_workspace.client_secret_ref()}) - {""} - set(_client_secrets)):
        from service.config.google_tokens import SERVICE
        try:
            with _store_errors() as store:
                value = store.get(SERVICE, ref)
        except StoreRefused as exc:
            refused = refused or exc
            continue
        if value and _secret_ref(value) == ref:
            _client_secrets[ref] = value
            _secrets_gone.discard(ref)
        else:
            _secrets_gone.add(ref)
    for item, email in _token_slots(raw):
        if item.get(TOKEN_STORE_KEY) == KEYCHAIN and not _being_saved(email):
            try:
                _read_token(email, item)
            except StoreRefused as exc:
                refused = refused or exc
    if refused:
        raise refused


def _being_saved(email: str) -> bool:
    """A new token for this account is in the store and gmail.json still names the one before:
    reading by that name now would make google_tokens drop the new one."""
    return _unsaved_signin is not None and _unsaved_signin[0] == email


def _saving_names() -> set[str]:
    if _unsaved_signin is None:
        return set()
    email, _, _, ref = _unsaved_signin
    return {_token_name(email), ref} - {""}


def _read_token(email: str, entry: dict) -> str | None:
    """The token gmail.json names for this account, or None when the store has no such token.
    StoreRefused when the store can't say."""
    from service.config import google_tokens
    token = google_tokens.read(email, entry.get(TOKEN_FINGERPRINT_KEY) or None)
    if token is None and google_tokens.read_failed(email):
        with _store_errors() as store:
            store.get(google_tokens.SERVICE, google_tokens.account_name(email))
        raise StoreRefused(NEEDS_UNLOCK)       # it answers again: google_tokens asks it soon
    (_tokens_gone.discard if token else _tokens_gone.add)(email)
    _tokens_unusable.discard(email)
    if not token:
        with _store_errors() as store:         # there, but not the one gmail.json names
            if store.exists(google_tokens.SERVICE, google_tokens.account_name(email)):
                _tokens_unusable.add(email)
    return token


def unread_accounts() -> dict[str, str]:
    """Linux: address -> why, for each account gmail.json names whose sign-in can't be used now.
    They are connected: a caller with no other account says this, never that there is none.
    Only what is already known, with no store call: safe on the event loop."""
    if not _linux():
        return {}
    usable = connected_accounts(_load_cached()[0])
    with _history_config_lock:
        raw = _read_file()
    gone = _tokens_gone | {email for item, email in _token_slots(raw)
                           if (item.get(CLIENT_SECRET_REF) or raw.get(CLIENT_SECRET_REF)) in _secrets_gone}
    out = {}
    for email, item in _saved_entries().items():
        if email in usable:
            continue
        if email in _tokens_unusable:
            out[email] = TOKEN_UNUSABLE
        elif email in gone:
            out[email] = TOKEN_GONE
        elif _linux_problem or item.get("refresh_token") or item.get("client_secret"):
            out[email] = _linux_problem or NEEDS_UNLOCK
        else:       # a try that met no problem and still left something unread found nothing there
            looked = _linux_hold_until or item.get(TOKEN_STORE_KEY) != KEYCHAIN
            out[email] = SIGNIN_MISSING if looked else NOT_READ_YET
    return dict(sorted(out.items()))


def not_connected(account: str) -> str:
    """Why this account can't be used: it isn't connected, or on Linux can't be opened now."""
    return unread_accounts().get(account.strip().lower()) or "That Google account isn't connected"


def _load_linux(raw: dict) -> dict:
    """gmail.json with the secrets read so far filled in. An account whose token or client
    secret isn't in memory gets no refresh_token, so it reads as not connected. A plain copy
    still in the file is never used."""
    data = json.loads(json.dumps(raw))
    data.pop(LEFT_KEY, None)
    data.pop(UNUSED_KEY, None)
    incomplete = set()
    for item in _entries(data):
        ref, plain = item.pop(CLIENT_SECRET_REF, None), item.get("client_secret")
        if ref or plain:
            item["client_secret"] = "" if plain else _client_secrets.get(str(ref), "")
            if not item["client_secret"]:
                incomplete.add(id(item))
    for item, email in _token_slots(data):
        marked = item.pop(TOKEN_STORE_KEY, None) == KEYCHAIN
        want = item.pop(TOKEN_FINGERPRINT_KEY, None) or None
        if marked and not item.get("refresh_token"):
            from service.config import google_tokens
            token = google_tokens.cached(email, want)
            if token and id(item if "client_secret" in item else data) not in incomplete:
                item["refresh_token"] = token
                continue
        item.pop("refresh_token", None)
    return data


def _save_linux(cfg: dict, forget: set[str]) -> bool:
    """_save_locked for Linux: every secret in `cfg` must be one the store has read back this
    run, or nothing is written. An account the file names and `cfg` lacks is kept as it is."""
    with _history_config_lock, _file_lock():
        old = _read_file()
        if _plain_secrets(old):
            raise StoreRefused(_linux_problem or NEEDS_UNLOCK)
        marked = {email: item for item, email in _token_slots(old) if item.get(TOKEN_STORE_KEY) == KEYCHAIN}
        out = json.loads(json.dumps(cfg))
        slots = _token_slots(out)
        for item, before in [(out, old), *((item, marked.get(email, {})) for item, email in slots)]:
            item.pop(CLIENT_SECRET_REF, None)
            secret = str(item.pop("client_secret", None) or "")
            ref = _secret_ref(secret) if secret else before.get(CLIENT_SECRET_REF)
            if secret and _client_secrets.get(ref) != secret:
                raise StoreRefused(SIGNIN_NOT_SAVED)
            # Not read yet, so `cfg` came without it: the entry keeps its name.
            if ref and (secret or before.get("client_id") == item.get("client_id")):
                item[CLIENT_SECRET_REF] = ref
        for item, email in slots:
            token = str(item.pop("refresh_token", None) or "")
            item.pop(TOKEN_STORE_KEY, None)
            item.pop(TOKEN_FINGERPRINT_KEY, None)
            if token:
                from service.config import google_tokens
                if google_tokens.cached(email) != token:
                    raise StoreRefused(SIGNIN_NOT_SAVED)
                item[TOKEN_STORE_KEY], item[TOKEN_FINGERPRINT_KEY] = KEYCHAIN, google_tokens.fingerprint(token)
            elif email in marked:
                item.update({k: marked[email][k] for k in (TOKEN_STORE_KEY, TOKEN_FINGERPRINT_KEY)
                             if k in marked[email]})
        shared = {k: old[k] for k in ("client_id", CLIENT_SECRET_REF) if k in old}
        for email in set(marked) - {email for _, email in slots} - forget:
            if not isinstance(out.get("accounts"), dict):
                out["accounts"] = {}
            kept = {k: v for k, v in marked[email].items() if k != "accounts"}
            # An older entry used the file's own client: it stays with that one.
            out["accounts"][email] = kept if kept.get("client_id") else {**kept, **shared}
        _withdraw_history_configuration()
        _write_names(out, old)
        _observe_history_config(cfg)
        return bool(_left(out))


def _saved_entries() -> dict[str, dict]:
    """gmail.json's account entries as they are, each with the client it signs in with, for
    what isn't secret (no store call)."""
    with _history_config_lock:
        raw = _read_file()
    shared = {k: raw[k] for k in ("client_id", CLIENT_SECRET_REF) if k in raw}
    return {email: item if item.get("client_id") else {**shared, **item} for item, email in _token_slots(raw)}


def locked_accounts() -> dict[str, str]:
    """The mail providers' name for unread_accounts()."""
    return unread_accounts()


def _prepare_signin(client_id: str, client_secret: str) -> str:
    """Before the person is sent to Google: the store must be ready to keep what comes back,
    and an older file's secrets moved. The client secret to sign in with. Worker only."""
    with _store_errors() as store:
        answer = store.status(fresh=True)
        if answer.get("state") != "ready":
            raise StoreRefused(str(answer.get("detail") or NEEDS_UNLOCK))
    _ask_again()
    _plain_moved()
    _linux_sync()                              # the event loop may not have had the secret yet
    return client_secret or resolve_client(client_id=client_id)[1] or next(
        (secret for item in _saved_entries().values() if item.get("client_id") == client_id
         and (secret := client_secret_named(str(item.get(CLIENT_SECRET_REF) or "")))), "")


def _store_signin(email: str, client_secret: str, token: str) -> None:
    """Keep a new sign-in's secrets before gmail.json names them. Worker only."""
    global _unsaved_signin
    with _sync_lock:
        _move_plain()
        entry = next((item for item, name in _token_slots(_read_file()) if name == email), {})
        previous = _read_token(email, entry) if entry.get(TOKEN_STORE_KEY) == KEYCHAIN else None
        _unsaved_signin = (email, token, previous, _secret_ref(client_secret) if client_secret else "")
        note_unused(_saving_names())           # so a crash from here on leaves nothing unnamed
        if client_secret:
            store_client_secret(client_secret)
        _store_token(email, token)


def _undo_unsaved_signin() -> None:
    """When the sign-in just stored never reached gmail.json (refused, replaced, or the file
    couldn't be written): the account's earlier token back, or nothing. Worker only."""
    global _unsaved_signin
    from service.config import google_tokens
    with _sync_lock:
        if _unsaved_signin is None:
            return
        (email, token, previous, _), _unsaved_signin = _unsaved_signin, None
        entry = next((item for item, name in _token_slots(_read_file()) if name == email), None)
        if entry and entry.get(TOKEN_FINGERPRINT_KEY) == google_tokens.fingerprint(token):
            return                             # saved
        if entry and previous:
            with contextlib.suppress(StoreRefused):
                _store_token(email, previous)
        elif not google_tokens.delete(email) and not entry:
            with contextlib.suppress(OSError):
                note_unused({_token_name(email)})
    _linux_sync()


def _still_used(client_id: str) -> bool:
    """Whether a saved sign-in rests on the same consent as the one that just failed: then Google
    lists Harbor rightly. False too when that can't be told: whose it was isn't known, or the
    saved one can't be read. Worker only."""
    from service.config import google_tokens
    with _history_config_lock:
        raw = _read_file()
    email = str(_answered.get("email") or "")
    return any(name == email and item.get(TOKEN_STORE_KEY) == KEYCHAIN
               and (item.get("client_id") or raw.get("client_id")) == client_id
               and bool(google_tokens.cached(email, item.get(TOKEN_FINGERPRINT_KEY) or None))
               for item, name in _token_slots(raw))


async def _note_unused_signin(client_id: str) -> None:
    """A sign-in Google agreed to and Harbor didn't keep: say that Google may list it. Harbor
    doesn't end it. That would end every sign-in this person has with the same Google project,
    the one on their Mac too, and nothing Google answers shows whether there is one. The token
    was never saved, so nobody can use it."""
    global _signin_note
    if not _answered.get("agreed") or await asyncio.to_thread(_still_used, client_id):
        return
    _signin_note = GRANT_LEFT
    if _authorization.get("state") == "cancelled":
        _authorization["error"] = f"{(_authorization.get('error') or 'Sign-in cancelled').rstrip('.')}. {GRANT_LEFT}"


def _signin_or_nothing(finish):
    """On Linux one sign-in finishes at a time, and one that doesn't reach gmail.json leaves
    nothing of itself in the password store. What Google may still list is said."""
    @functools.wraps(finish)
    async def wrapped(client_id, *args, **kwargs):
        if not _linux():
            return await finish(client_id, *args, **kwargs)
        async with _signin_lock:
            _answered.clear()
            try:
                return await finish(client_id, *args, **kwargs)
            finally:
                try:
                    await asyncio.to_thread(_undo_unsaved_signin)
                    if not _answered.get("saved"):
                        await _note_unused_signin(client_id)
                finally:
                    _answered.clear()
    return wrapped


def rescue_token(email: str, token: str, written: str) -> bool:
    """What an older build left for the Workspace server holds `token` for this account, and
    Harbor wrote the token with the fingerprint `written` there. Keep it if it is the
    account's newest. True when that copy isn't needed any more. Worker, _sync_lock held."""
    from service.config import google_tokens
    with _history_config_lock:
        raw = _read_file()
    if not raw and os.path.lexists(CONFIG_PATH):
        return False                           # unreadable now, so nothing can be judged
    entry = next((item for item, name in _token_slots(raw) if name == email), None)
    if entry is None or not token:
        return True
    want = entry.get(TOKEN_FINGERPRINT_KEY)
    if entry.get("refresh_token") or _being_saved(email):
        return False                           # not moved, or not saved, yet
    print_ = google_tokens.fingerprint(token)
    try:
        if _read_token(email, entry) == token or not want or want not in (written, print_):
            return True                        # the same, or older than the last sign-in
        _store_token(email, token)
    except StoreRefused:
        return False
    with _history_config_lock, _file_lock():
        if _read_file() != raw:
            return False
        entry[TOKEN_FINGERPRINT_KEY] = print_
        _write_file(raw)
    return True


# --- Linux: what a sign-in may do ------------------------------------------------

SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
CONTACTS_SCOPE = "https://www.googleapis.com/auth/contacts"
# Asked for on top of today's read-only consent. "send" and "calendar" stand apart: neither
# holds the other, and "full" holds both. calendar.events changes events on any calendar the
# person can edit; the narrower calendar.events.owned would leave out shared ones. The People
# API takes nothing narrower than contacts to add or change a person.
WRITE_SCOPES = (SEND_SCOPE, EVENTS_SCOPE, CONTACTS_SCOPE)
ACCESS_SCOPES = {"read": (), "send": (SEND_SCOPE,), "calendar": (EVENTS_SCOPE,), "full": WRITE_SCOPES}
_NEEDS = {
    "read": (SCOPE, "Harbor isn't allowed to read mail in {account}. Reconnect in Settings and allow it."),
    "send": (SEND_SCOPE, "Harbor isn't allowed to send from {account}. "
                         "Reconnect in Settings and allow it."),
    "calendar": (EVENTS_SCOPE, "Harbor isn't allowed to change the calendar in {account}. "
                               "Reconnect in Settings and allow it."),
    "contacts": (CONTACTS_SCOPE, "Harbor isn't allowed to change contacts in {account}. "
                                 "Reconnect in Settings and allow it."),
}


def granted_access(scopes: set[str]) -> str:
    """The largest set these scopes cover in full: a box left unticked drops it to a smaller.
    Sending and calendar changes without contacts is no set of its own: that is "send", so
    ask missing_access, or a status row's can_* fields, what an account may do."""
    return next(name for name in ("full", "send", "calendar", "read") if set(ACCESS_SCOPES[name]) <= scopes)


def _may(scopes: set[str], expired: bool) -> dict[str, bool]:
    """A status row's can_* fields."""
    return {name: scope in scopes and not expired for name, scope in
            (("can_send", SEND_SCOPE), ("can_change_calendar", EVENTS_SCOPE), ("can_change_contacts", CONTACTS_SCOPE))}


def missing_access(account: str, need: str) -> str:
    """"" when this account may do `need` (read, send, calendar or contacts), else the sentence
    to show. Says nothing about an expired sign-in, which is a different repair."""
    scope, sentence = _NEEDS[need]
    account = str(account or "").strip().lower()
    item = connected_accounts().get(account)
    if item is None:
        return locked_accounts().get(account) or "That Google account isn't connected. Connect it in Settings."
    return "" if scope in granted_scopes(account, item) else sentence.format(account=account)


def _access_to_ask(access: str, login_hint: str) -> tuple[str, tuple[str, ...]]:
    """(the set's name, the write scopes) the next sign-in asks for: the set named, else the
    account's own, else read. Google gives a new sign-in only what it asks for, so a reconnect
    also asks for every write scope the account has. Only naming "read" gives them up."""
    if access and access not in ACCESS_SCOPES:
        raise GmailError("Harbor doesn't know that kind of Google access.")
    entry = _saved_entries().get(login_hint.strip().lower(), {})
    granted = granted_scopes(login_hint, entry)
    if access == "read":
        granted = set()
    elif not access:
        saved = entry.get("access")
        access = saved if saved in ACCESS_SCOPES else granted_access(granted)
    return access, tuple(s for s in WRITE_SCOPES if s in ACCESS_SCOPES[access] or s in granted)


def _keep_write_scopes(email: str, asked: tuple[str, ...], login_hint: str) -> None:
    """Refuse a sign-in started as a new account that turned out to be a connected one and
    didn't ask for a write scope it has: saving it would take that scope away unseen."""
    if email == login_hint.strip().lower():
        return                                   # _access_to_ask knew what it has
    entry = _saved_entries().get(email, {})
    if (granted_scopes(email, entry) & set(WRITE_SCOPES)) - set(asked):
        raise GmailError("This account is already connected and can do more than you chose, so nothing changed. "
                         "Connect again and enter its address, and Harbor keeps what it can do.")


# --- OAuth (installed-app loopback + PKCE) -----------------------------------

def _close_flow(flow: dict) -> None:
    """Shut down a pending loopback OAuth listener and wake its expiry task, safely from any thread."""
    server = flow.get("server")
    done = flow.get("done")
    loop = flow.get("loop")

    def _shutdown() -> None:
        if server is not None:
            with contextlib.suppress(Exception):
                server.close()
        if done is not None:
            with contextlib.suppress(Exception):
                done.set()

    if loop is not None and not loop.is_closed():
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            _shutdown()
            return
        if loop.is_running():
            try:
                loop.call_soon_threadsafe(_shutdown)
                return
            except RuntimeError:
                pass
    _shutdown()


def cancel_pending_authorization() -> bool:
    """Abort any waiting Google OAuth sign-in immediately, safely from any thread.

    Shuts down the waiting loopback callback server, signals its expiry task to
    exit immediately, advances `_flow_generation` so any late callback or
    in-flight exchange cannot complete, and sets authorization state to
    `"cancelled"` (preserving the cancelled flow's `generation` so polling UI
    returns cleanly to idle). Returns True if a pending sign-in was cancelled,
    False when idle.
    """
    global _pending_flow, _flow_generation
    with _flow_lock:
        flow = _pending_flow
        active = flow is not None or _authorization.get("state") == "authorizing"
        if not active:
            return False
        _pending_flow = None
        _flow_generation += 1
        _authorization.update(state="cancelled", error="", email="",
                              phase="", phase_email="", analyze="")
    if flow is not None:
        _close_flow(flow)
    return True


async def begin_authorization(client_id: str, client_secret: str = "",
                              timeout: float = 300.0, mail_account_id: str = "", *,
                              include_receipt: bool = False, client_source: str = "user",
                              login_hint: str = "", access: str = "",
                              scope_tier: str = "") -> str | dict:
    """Start the loopback listener and return the Google consent URL.

    `client_source` "builtin" signs in with the shipped client (it is not
    saved as the user's own); `login_hint` names the account a Reconnect is
    for. `scope_tier` supports incremental authorization ("minimal" for
    read-only Gmail/Calendar first, upgrading to "tasks", "workspace",
    "send", or "full" on demand, with include_granted_scopes=true).
    `access` (Linux only) is the set to ask for: "read", "send", "calendar" or
    "full" (ACCESS_SCOPES, _access_to_ask); without it a reconnect asks for what the
    account had."""
    global _pending_flow, _flow_generation, _signin_note
    tier = str(scope_tier or "").strip().lower()
    if tier and tier not in SCOPE_TIERS:
        raise GmailError("Harbor doesn't know that Google scope tier.")
    scopes_to_ask = _consent_scopes(tier)
    linux, writes = _linux(), ()
    if linux:
        access, writes = _access_to_ask(access, login_hint)
        before = _flow_generation
        client_secret = await asyncio.to_thread(_prepare_signin, client_id, client_secret)
        if before != _flow_generation:
            raise GmailError("This sign-in was stopped by a disconnect or by another sign-in. Try again.")
        _signin_note = ""
    _withdraw_history_configuration()
    with _flow_lock:
        _flow_generation += 1
        generation = _flow_generation
        _authorization.update(state="authorizing", generation=generation, error="", email="",
                              phase="", phase_email="", analyze="")
        old_flow = _pending_flow
        _pending_flow = None
    if old_flow:
        _close_flow(old_flow)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    done = asyncio.Event()

    async def handle(reader, writer):
        global _pending_flow, _flow_generation
        message = "Harbor could not connect Gmail."
        if _linux():
            # Any program here can connect to this port. Until it shows this sign-in's own
            # `state`, what it does (nothing at all included) changes nothing.
            try:
                line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1")
                query = parse_qs(urlparse(line.split(" ")[1]).query)
                known = secrets.compare_digest(query.get("state", [""])[0].encode(), state.encode())
            except Exception:  # noqa: BLE001
                known = False
            if not known:
                return writer.close()
        try:
            if not _linux():
                line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1")
            parsed_req = urlparse(line.split(" ")[1]) if " " in line else None
            if parsed_req is None or parsed_req.path not in ("", "/", "/callback"):
                return writer.close()
            query = parse_qs(parsed_req.query)
            if query.get("state", [""])[0] != state or generation != _flow_generation:
                return writer.close()  # Unrelated/stale callbacks cannot consume the active flow.
            if linux:
                answer = await _settle(flow, query)
                if answer is None:
                    return writer.close()
                message = answer[1]
            elif query.get("code"):
                email = await _finish(client_id, client_secret, query["code"][0], verifier, redirect,
                                      generation=generation, mail_account_id=mail_account_id,
                                      client_source=client_source, scope_tier=tier)
                with _flow_lock:
                    if generation != _flow_generation:
                        return writer.close()
                    _authorization.update(state="connected", email=email, error="")
                    _flow_generation += 1
                message = "Google connected. You can close this tab and return to Harbor."
            elif query:
                if query.get("error", [""])[0] == "access_denied":
                    message = CANCELLED_OR_NOT_TESTER if client_source == "builtin" else CANCELLED
                else:
                    message = "Google sign-in was declined or cancelled. Your existing accounts were kept."
                with _flow_lock:
                    if generation == _flow_generation:
                        _authorization.update(state="failed", error=message)
                        _flow_generation += 1
            else:
                return writer.close()
        except Exception as exc:  # noqa: BLE001
            message = (str(exc) if isinstance(exc, StoreRefused) else
                       f"Harbor could not connect Gmail: {str(exc)[:120]}")
            if _linux() and not isinstance(exc, StoreRefused):
                # Its text could quote the address the browser came back to, code included.
                print(f"[gmail] sign-in page failed: {type(exc).__name__}", flush=True)
                message = SIGNIN_NOT_SAVED
            if _linux() and _signin_note:
                message += f" {_signin_note}"
            with _flow_lock:
                if generation == _flow_generation:
                    _authorization.update(state="failed", error=message)
                    _flow_generation += 1
        body = f"<html><body style='font-family:system-ui;padding:3em'>{html.escape(message)}</body></html>".encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n"
                     b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        await writer.drain()
        writer.close()
        done.set()

    try:
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
    except Exception as exc:
        with _flow_lock:
            if generation == _flow_generation:
                _authorization.update(state="failed", error="Couldn’t start Google sign-in. Try again.")
                _flow_generation += 1
        raise GmailError("Couldn’t start Google sign-in. Try again.") from exc
    with _flow_lock:
        if generation != _flow_generation:
            server.close()
            raise GmailError("This sign-in attempt was replaced by another attempt. Try again.")
        port = server.sockets[0].getsockname()[1]
        redirect = f"http://127.0.0.1:{port}" if linux else f"http://127.0.0.1:{port}/callback"
        _pending_flow = flow = {
            "server": server,
            "done": done,
            "generation": generation,
            "loop": asyncio.get_running_loop(),
        }
        if linux:
            # What complete_from_pasted_url needs; in memory only, and gone with the flow.
            flow.update(state=state, verifier=verifier, redirect=redirect, port=port, generation=generation,
                        used=False, deadline=time.monotonic() + timeout, done=done, client_id=client_id,
                        client_secret=client_secret, client_source=client_source, access=access,
                        writes=writes, login_hint=login_hint, mail_account_id=mail_account_id,
                        scope_tier=tier)

    async def expire() -> None:
        global _pending_flow, _flow_generation
        try:
            await asyncio.wait_for(done.wait(), timeout)
        except asyncio.TimeoutError:
            with _flow_lock:
                if generation == _flow_generation:
                    # Google may block a non-tester before redirecting back at all.
                    _authorization.update(state="failed", error=(
                        "Google sign-in timed out. If Google blocked access, this Google account "
                        "may not be on Harbor's tester list yet." if client_source == "builtin"
                        else "Google sign-in timed out. Try again."))
                    _flow_generation += 1
        with contextlib.suppress(Exception):
            server.close()
        with _flow_lock:
            if _pending_flow and _pending_flow.get("server") is server:
                _pending_flow = None

    expire_task = asyncio.create_task(expire())
    _background.add(expire_task)
    expire_task.add_done_callback(_background.discard)
    query = {
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(scopes_to_ask + writes),
        "code_challenge": challenge, "code_challenge_method": "S256",
        "state": state, "access_type": "offline", "prompt": "consent"}
    if tier:
        query["include_granted_scopes"] = "true"
    if login_hint:
        query["login_hint"] = login_hint      # Reconnect: the account this sign-in is for
    url = AUTH_URL + "?" + urlencode(query)
    return {"auth_url": url, "generation": generation} if include_receipt else url


SIGNIN_OVER = "That Google sign-in has ended. Start it again."
WRONG_PAGE = ("That isn't the address Harbor is waiting for. Copy the whole address of the page "
              "Google sent you to, then paste it again.")
GOOGLE_UNREACHABLE = "Harbor couldn't reach Google to finish the sign-in. Check your connection, then try again."
# Linux: a failed exchange is said in Harbor's words. Google's own (its error text, a profile
# answer) can quote what was sent, the one-time code included, so they are never shown or logged.
NOT_FINISHED = "Google didn't finish the sign-in. Start it again."
PROFILE_REFUSED = ("Google wouldn't let Harbor read this mailbox. If you sign in through your own Google Cloud "
                   "project, check that the Gmail API is turned on in it, then try again.")
_GOOGLES_WORDS = ("token exchange failed", "Google refused the Gmail profile request")


def _harbors_words(exc: GmailError) -> str:
    message = str(exc)
    if message.startswith(_GOOGLES_WORDS):
        print("[gmail] sign-in failed: GmailError (Google's answer left out)", flush=True)
        return NOT_FINISHED
    return message


async def _settle(flow: dict, query: dict) -> tuple[bool, str, str] | None:
    """Finish a Linux sign-in from the parameters Google returned, once, whichever way they
    came (the listener or a pasted address). (connected, what to say, address), or None when
    this sign-in is over or already being finished. `query`'s state is checked by the caller."""
    global _flow_generation
    generation = flow["generation"]
    if flow["used"] or generation != _flow_generation or time.monotonic() >= flow["deadline"]:
        return None
    codes = query.get("code") or []
    if not codes and not query.get("error"):
        return None
    flow["used"] = True
    email, message = "", ""
    try:
        if codes:
            email = await _finish(flow["client_id"], flow["client_secret"], codes[0], flow["verifier"],
                                  flow["redirect"], generation=generation, client_source=flow["client_source"],
                                  mail_account_id=flow["mail_account_id"],
                                  access=flow["access"], writes=flow["writes"],
                                  login_hint=flow["login_hint"],
                                  scope_tier=flow.get("scope_tier", "")) or ""
        elif query["error"][0] == "access_denied":
            message = CANCELLED_OR_NOT_TESTER if flow["client_source"] == "builtin" else CANCELLED
        else:
            message = "Google sign-in was declined or cancelled. Your existing accounts were kept."
    except GmailError as exc:
        message = _harbors_words(exc)
    except httpx.HTTPError:
        message = GOOGLE_UNREACHABLE
    except Exception as exc:  # noqa: BLE001 - its text could quote Google's answer
        print(f"[gmail] sign-in failed: {type(exc).__name__}", flush=True)
        message = SIGNIN_NOT_SAVED
    if generation != _flow_generation:
        return None
    if email:
        _authorization.update(state="connected", email=email, error="")
        message = "Google connected. You can close this tab and return to Harbor."
    else:
        if _signin_note:                     # Google may still list this sign-in (_note_unused_signin)
            message += f" {_signin_note}"
        _authorization.update(state="failed", error=message)
    _flow_generation += 1
    if email:                                # mail, calendar, contacts and tasks may work now
        with contextlib.suppress(Exception):
            from service.providers.mail import connect
            await asyncio.to_thread(connect.google_changed)
    return bool(email), message, email


async def complete_from_pasted_url(url: str) -> str:
    """Finish the sign-in now waiting from the address of the page Google sent the browser to,
    for a browser that can't reach this computer. Returns the connected address; GmailError
    with the reason otherwise. A wrong address leaves the sign-in waiting; the right one
    works once, and only until the sign-in expires."""
    flow = _pending_flow
    if (not flow or "state" not in flow or flow["used"] or flow["generation"] != _flow_generation
            or time.monotonic() >= flow["deadline"]):
        raise GmailError(SIGNIN_OVER)
    text = url.strip() if isinstance(url, str) else ""
    try:
        if not text or len(text) > 8192 or any(ord(c) < 33 or ord(c) == 127 for c in text):
            raise ValueError
        parts = urlparse(text)
        if (parts.scheme != "http" or parts.hostname != "127.0.0.1" or parts.port != flow["port"]
                or parts.username is not None or parts.password is not None
                or parts.path not in ("", "/", "/callback") or parts.params):
            raise ValueError
        query = parse_qs(parts.query, max_num_fields=20)
        states = query.get("state") or []
        if len(states) != 1 or len(query.get("code") or []) > 1:
            raise ValueError
        if not secrets.compare_digest(states[0].encode("utf-8"), flow["state"].encode("utf-8")):
            raise ValueError
        if not query.get("code") and not query.get("error"):
            raise ValueError
    except ValueError:                       # unreadable, or not this sign-in's address
        raise GmailError(WRONG_PAGE) from None
    answer = await _settle(flow, query)
    flow["done"].set()                       # close the listener
    if answer is None:
        raise GmailError(SIGNIN_OVER)
    connected, message, email = answer
    if not connected:
        raise GmailError(message)
    return email


def _google_account_taken(email: str) -> bool:
    """The address is already connected here as another kind of mail account."""
    from service.providers.mail import accounts
    return email in accounts.own()


def _note_answer(response: httpx.Response) -> None:
    """Google now lists Harbor, whatever becomes of this sign-in."""
    with contextlib.suppress(ValueError, AttributeError):
        body = response.json()
        _answered["agreed"] = bool(body.get("refresh_token") or body.get("access_token"))


@_signin_or_nothing
async def _finish(client_id, client_secret, code, verifier, redirect, *,
                  generation: int, mail_account_id: str = "", client_source: str = "user",
                  access: str = "", writes: tuple[str, ...] = (), login_hint: str = "",
                  scope_tier: str = "") -> str | None:
    linux = _linux()
    if generation != _flow_generation:
        return None
    async with httpx.AsyncClient(timeout=30) as http:
        token_data = {
            "client_id": client_id, "code": code,
            "code_verifier": verifier, "redirect_uri": redirect,
            "grant_type": "authorization_code",
        }
        if client_secret:
            token_data["client_secret"] = client_secret
        response = await http.post(TOKEN_URL, data=token_data)
        if _linux():
            _note_answer(response)
        if generation != _flow_generation:
            return None
        body = response.json()
        if linux and not (response.status_code == 200 and isinstance(body, dict)
                          and all(isinstance(body.get(k), str) and body[k] for k in ("refresh_token", "access_token"))):
            refused = str(body.get("error") or "") if isinstance(body, dict) else ""
            raise GmailError("Google didn't accept this app's client secret. Check it in Settings, then try again."
                             if refused == "invalid_client" else
                             "Google didn't finish the sign-in. Try again.")
        if response.status_code != 200 or not body.get("refresh_token"):
            why = body.get("error_description") or body.get("error") or response.status_code
            hint = (_say(" — paste your OAuth client secret in Settings ▸ Accounts and try again")
                    if "secret" in str(why).lower() or body.get("error") == "invalid_request"
                    and not client_secret else "")
            raise GmailError(f"token exchange failed: {why}{hint}")
        granted = sorted(set(str(body.get("scope", "")).split()))
        if SCOPE not in granted:
            raise GmailError("Gmail read access wasn't granted — on Google's consent screen, "
                             "tick the box to view your email messages, then try again")
        profile = await http.get(f"{API}/profile",
                                 headers={"Authorization": f"Bearer {body['access_token']}"})
        data = profile.json() if profile.content else {}
        email = data.get("emailAddress", "")
        _answered["email"] = str(email or "").strip().lower()
    if linux and profile.status_code == 200 and (not isinstance(email, str)
                  or not re.fullmatch(r"[^\s/\\@\x00-\x1f\x7f]{1,64}@[^\s/\\@\x00-\x1f\x7f]{1,255}", email.strip())):
        raise GmailError("Google wouldn't let Harbor open that mailbox. Check that the account has Gmail, "
                         "then try again.")
    if linux and (profile.status_code != 200 or not email):
        print(f"[gmail] the profile request was refused (HTTP {profile.status_code})", flush=True)
        raise GmailError(PROFILE_REFUSED)
    if profile.status_code != 200 or not email:
        detail = (data.get("error") or {}) if isinstance(data.get("error"), dict) else {}
        reason = detail.get("message") or f"HTTP {profile.status_code}"
        raise GmailError(f"Google refused the Gmail profile request: {reason[:160]}")
    if generation != _flow_generation:
        return
    email = email.strip().lower()
    # "Learn from my use" keeps no content from now on (its Google latch,
    # service/inference/use_log.py): set before the account is saved and fetched.
    _set_use_log_latch()
    if linux:
        if await asyncio.to_thread(_google_account_taken, email):
            raise GmailError("This address is already connected another way. Remove it in Settings first.")
        _keep_write_scopes(email, writes, login_hint)
        await asyncio.to_thread(_store_signin, email, client_secret, body["refresh_token"])
        if generation != _flow_generation:
            return
    with _config_transaction():
        cfg = load_config()
        accounts = connected_accounts(cfg)
        known = accounts
        if _linux():        # from the file: an account that can't be opened now, or whose token was just replaced
            known = {name: item for item, name in _token_slots(_read_file())}
        if mail_account_id and any(item.get("mail_account_id") == mail_account_id and other != email
                                   for other, item in known.items()):
            raise GmailError("That Mail account is already linked to a different Google account")
        if not mail_account_id:
            # A sign-in again (the 7-day reconnect) keeps the Mail account the
            # user chose for this Google account; inference never replaces it.
            mail_account_id = str((known.get(email) or {}).get("mail_account_id") or "")
        invalidate_behavior_history()
        _epochs[email] = _epochs.get(email, 0) + 1
        _access.pop(email, None)
        _last.pop(email, None)
        _sent.pop(email, None)
        _raw.pop(email, None)
        _forget_auth(email)
        _errors.pop(email, None)       # e.g. the expired sign-in this replaces
        # Incremental scopes: "minimal" requests Gmail + Calendar read-only first
        # (workspace stays off until the user upgrades to Drive/Workspace/Tasks).
        # Otherwise every sign-in serves the Workspace tools too.
        from service import google_workspace as _gw
        minimal = scope_tier == "minimal"
        asked_workspace = (not minimal) and scope_tier in ("", "workspace", "full")
        workspace = bool(asked_workspace or any(s in granted for s in _gw.WORKSPACE_SCOPES))
        builtin = client_source == "builtin"
        effective_tier = scope_tier or ("full" if workspace else "minimal")
        accounts[email] = {"client_id": client_id, "client_secret": client_secret,
                           "refresh_token": body["refresh_token"], "mail_account_id": mail_account_id,
                           "scopes": granted, "workspace": workspace,
                           # Only true when this consent asked for the Workspace scopes;
                           # minimal sign-ins upgrade on demand instead.
                           "workspace_requested": asked_workspace,
                           "scope_tier": effective_tier,
                           **({"client_source": "builtin"} if builtin else {}),
                           **({"access": access or "read"} if linux else {})}
        # The built-in client is never saved as the user's own: the top-level
        # client stays whatever the user configured (possibly none).
        _save_config({"client_id": cfg.get("client_id", "") if builtin else client_id,
                      "client_secret": cfg.get("client_secret", "") if builtin else client_secret,
                      "accounts": accounts})
        _answered["saved"] = True
        _tokens_gone.discard(email)
        _tokens_unusable.discard(email)
        try:
            from service import google_workspace
            google_workspace.sync_credentials(accounts, refresh=(email,))
        except Exception as exc:  # noqa: BLE001 — Brief still works without the tools
            print(f"[google_workspace] credential sync failed: {type(exc).__name__}", flush=True)
        from service.tools import email_tools as E
        E.configure_external_accounts(accounts)
        E.external_email_error(email, "headers", "New sign-in is waiting for its first refresh")
    if CALENDAR_SCOPE not in granted:
        # A reconnect that unticked Calendar: the events read before must go.
        try:
            from service import google_calendar_source as C
            C.erase_if_present(email)
        except Exception as exc:  # noqa: BLE001
            print(f"[google_calendar] scope-drop erase failed: {type(exc).__name__}", flush=True)
    _authorization.update(phase="reading", phase_email=email, analyze="")
    if workspace:
        _spawn(_ensure_workspace(client_id, client_secret, email, client_source))
    _spawn(_after_connect(email))
    return email


async def _ensure_workspace(client_id: str, client_secret: str, email: str,
                            client_source: str = "user") -> str:
    """Set the Workspace server up with this sign-in's client the first time
    an account connects: there is no separate enable step. An existing setup
    is left alone (it may be the user's own, with a chosen tool tier).
    Returns enabled | existing | failed."""
    try:
        from service import google_workspace
        if google_workspace.status().get("configured"):
            return "existing"
        result = await google_workspace.enable(client_id, client_secret, email,
                                               client_source="builtin" if client_source == "builtin" else "user")
    except Exception as exc:  # noqa: BLE001 — Brief still works; status shows the problem
        print(f"[google_workspace] automatic setup failed: {type(exc).__name__}", flush=True)
        return "failed"
    if not result.get("ok"):
        print("[google_workspace] automatic setup did not complete", flush=True)
        return "failed"
    return "enabled"


def reconnect_client(account: str) -> tuple[str, str, str] | None:
    """(client_id, client_secret, source) to sign a connected account in
    again with, or None when it isn't connected. A built-in sign-in uses the
    client this build ships."""
    item = connected_accounts().get(account.strip().lower())
    if item is None and _linux():
        # Named, but its secrets can't be read: reconnecting is the way to repair it.
        item = _saved_entries().get(account.strip().lower())
        if item is not None:
            item = {**item, "client_secret": client_secret_named(str(item.get(CLIENT_SECRET_REF) or ""))}
    if item is None:
        return None
    if item.get("client_source") == "builtin":
        shipped_id, shipped_secret = builtin_client()
        if shipped_id:
            return shipped_id, shipped_secret, "builtin"
        return resolve_client()
    return item.get("client_id", ""), item.get("client_secret", ""), "user"


def _consent_scopes(tier: str = "") -> tuple[str, ...]:
    """Scopes requested at Google consent.

    Supports incremental authorization via `tier`:
    - "minimal": read-only Gmail and Calendar only (initial 1-click sign-in).
    - "tasks": minimal + Google Tasks read/write.
    - "workspace": minimal + read-only Drive/Docs/Sheets/Slides/Chat/Tasks/Contacts.
    - "send": minimal + Gmail send.
    - "full" or "": full default set (CONSENT_SCOPES + WORKSPACE_SCOPES + TASKS_SCOPE
      on macOS; LINUX_CONSENT_SCOPES on Linux)."""
    from service import google_workspace
    from service.google_tasks_source import TASKS_SCOPE
    tier = str(tier or "").strip().lower()
    if tier == "minimal":
        return CONSENT_SCOPES
    if tier == "tasks":
        return CONSENT_SCOPES + (TASKS_SCOPE,)
    if tier == "workspace":
        return CONSENT_SCOPES + google_workspace.WORKSPACE_SCOPES
    if tier == "send":
        return CONSENT_SCOPES + (SEND_SCOPE,)
    if tier == "full":
        if _linux():
            return LINUX_CONSENT_SCOPES
        return CONSENT_SCOPES + google_workspace.WORKSPACE_SCOPES + (TASKS_SCOPE,)
    if _linux():
        return LINUX_CONSENT_SCOPES
    # Google Tasks is the one write scope: Harbor's reminder tools add, complete, edit
    # and delete tasks with it (service/google_tasks_source.py), each on the same
    # confirm rules as a reminder.
    return CONSENT_SCOPES + google_workspace.WORKSPACE_SCOPES + (TASKS_SCOPE,)


def _workspace_consent() -> list[str]:
    """Accounts with Workspace tools switched on whose sign-in still lacks the
    Workspace scopes: a sign-in from before every consent asked for them.
    Their row says "Reconnect to finish setup"."""
    try:
        from service import google_workspace
        return sorted(email for email, item in connected_accounts().items()
                      if item.get("workspace") and not google_workspace.has_full_scopes(email, item))
    except Exception:  # noqa: BLE001 — unknown: the narrow consent
        return []


def adopt_workspace_updates(updates: dict[str, dict]) -> int:
    """Keep what the Workspace server changed in its own credential copies: a
    newer refresh token (saved to Keychain like any other) or scopes it added on
    demand. Only for accounts still connected; values are never logged."""
    changed = 0
    with _config_transaction():
        cfg = load_config()
        accounts = connected_accounts(cfg)
        for email, change in updates.items():
            item = accounts.get(email.strip().lower())
            if item is None:
                continue
            new = {k: v for k, v in change.items() if k in ("refresh_token", "scopes") and v}
            if new:
                accounts[email.strip().lower()] = {**item, **new}
                changed += 1
        if changed:
            _save_config({"client_id": cfg.get("client_id", ""),
                          "client_secret": cfg.get("client_secret", ""), "accounts": accounts})
    return changed


def set_workspace(account: str, enabled: bool) -> dict:
    """Switch one connected account's Workspace tools on or off. On, for an
    account whose sign-in lacks the Workspace scopes, the answer says to
    reconnect: Google grants them only at the next sign-in."""
    from service import google_workspace
    account = account.strip().lower()
    with _config_transaction():
        cfg = load_config()
        accounts = connected_accounts(cfg)
        if account not in accounts:
            return {"ok": False, "error": not_connected(account)}
        accounts[account] = {**accounts[account], "workspace": bool(enabled)}
        _save_config({"client_id": cfg.get("client_id", ""),
                      "client_secret": cfg.get("client_secret", ""), "accounts": accounts})
    google_workspace.sync_credentials(accounts)
    if enabled and not google_workspace.has_full_scopes(account, accounts[account]):
        return {"ok": True, "reconnect": True,
                "message": "Reconnect this account to add Drive and Google Tasks." if _linux() else
                           "Reconnect this account to grant read-only Drive, Docs, Sheets, Slides, "
                           "Chat, Tasks and Contacts access."}
    return {"ok": True}


def _spawn(coro) -> asyncio.Task:
    task = asyncio.ensure_future(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def _set_phase(email: str, phase: str, **extra) -> None:
    """Progress for the sign-in the UI is watching; a newer sign-in or a
    disconnect clears phase_email, so a late step never overwrites it."""
    if _authorization.get("phase_email") == email:
        _authorization.update(phase=phase, **extra)


async def _after_connect(email: str) -> None:
    """First refresh of a new sign-in, then one proactive analyze for it.

    Phases (status()["authorization"]["phase"]): reading -> analyzing -> ready.
    Each step is bounded and independent: a slow body fetch or a Calendar API
    that isn't enabled never keeps the account's headers or to-dos from coming.
    """
    from service import google_calendar_source as C
    for part, limit in (("headers", 30.0), ("raw", 45.0)):
        try:
            await asyncio.wait_for(_sync_account(email, (part,)), limit)
        except asyncio.TimeoutError:
            pass
        if email not in connected_accounts():
            return
    if has_calendar(email):
        try:
            await asyncio.wait_for(C.refresh_account(email), 30.0)
        except asyncio.TimeoutError:
            C.record_error(email, "Google Calendar timed out; it will retry in a few minutes")
        except Exception as exc:  # noqa: BLE001
            print(f"[google_calendar] first refresh failed: {type(exc).__name__}", flush=True)
    from service import google_tasks_source as T
    T._status.pop(email, None)          # a new sign-in may have granted Tasks again
    if T.can_read(email):
        try:
            await asyncio.wait_for(T.refresh_account(email), 30.0)
        except asyncio.TimeoutError:
            T.record_error(email, "Google Tasks timed out; it will retry in a few minutes")
        except Exception as exc:  # noqa: BLE001
            print(f"[google_tasks] first refresh failed: {type(exc).__name__}", flush=True)
    else:
        T.erase(email, keep_settings=True, only_if_present=True)
    if email not in connected_accounts():
        return
    _set_phase(email, "analyzing")
    # A fresh start: whatever an earlier sign-in of this account left in the
    # Brief goes first, then every account is judged again from scratch.
    try:
        from service.proactive.store import erase_account as reset_brief
        reset_brief(email)
    except Exception as exc:  # noqa: BLE001 — a stale card is better than no analyze
        print(f"[gmail] proactive reset failed: {type(exc).__name__}", flush=True)
    outcome = request_proactive_analyze(email)
    _set_phase(email, "ready", analyze=outcome)


def request_proactive_analyze(account: str) -> str:
    """Ask the proactive engine to build this account's cards and to-dos now.

    Calls `service.proactive.cycle.request_analyze(account=account)` (W1's
    engine; the same work as POST /assistant/proactive/analyze {account}). It is
    imported lazily so this module works without the engine. A coroutine
    result is scheduled, never awaited here: progress is the engine's own
    `workspace.proactive.progress`. Returns requested | unavailable | failed.
    """
    try:
        from service.proactive.cycle import request_analyze
    except Exception as exc:  # noqa: BLE001 — engine absent in this build
        print(f"[gmail] proactive engine unavailable ({type(exc).__name__}); "
              "no analyze for the new account", flush=True)
        return "unavailable"
    try:
        result = request_analyze(account=account)
        if inspect.isawaitable(result):
            _spawn(result)
        return "requested"
    except Exception as exc:  # noqa: BLE001
        print(f"[gmail] proactive analyze request failed: {type(exc).__name__}", flush=True)
        return "failed"


async def disconnect(account: str = "") -> dict:
    """Disconnect & erase. Invalidate before awaiting revocation; a late fetch
    cannot restore access. Every removed account's derived data is erased
    (`erase_account_data`) before its token is revoked with Google."""
    global _pending_flow, _flow_generation
    earlier: set[str] = set()                  # Linux: what a disconnect before this one left to do
    if _linux():
        with _history_config_lock:
            earlier = _left(_read_file())
        for name in earlier:
            _ended.pop(name, None)
    # Read every Keychain item off the event loop first, so no account looks
    # unreadable (and gets forgotten unrevoked) only because Keychain was busy.
    # On Linux that is asked again now, whatever an earlier try ended in.
    await asyncio.to_thread(functools.partial(_linux_sync, asked=True) if _linux() else load_config)
    if _linux():
        # While the store can't take an older file's secrets, that file can't be changed
        # without losing one: nothing is disconnected, and the person hears why.
        await asyncio.to_thread(_plain_moved)
    with _config_transaction():
        if _linux() and _plain_secrets(_read_file()):
            raise StoreRefused(_linux_problem or NEEDS_UNLOCK)
        invalidate_behavior_history("disconnected")
        _withdraw_history_configuration()
        from service.tools import email_tools as E
        with _flow_lock:
            _flow_generation += 1
            _authorization.update(state="cancelled", generation=_flow_generation, error="Sign-in cancelled by disconnect",
                                  email="", phase="", phase_email="", analyze="")
            old_flow = _pending_flow
            _pending_flow = None
        if old_flow:
            _close_flow(old_flow)
        cfg = load_config()
        accounts = connected_accounts(cfg)
        removed = {email: item for email, item in accounts.items() if not account or email == account.lower()}
        # An account whose Keychain item can't be read right now is missing from
        # `accounts` but still in the file. Disconnecting it by name, or
        # disconnecting everything, removes it too (its data is erased; its
        # token can't be revoked without reading it). Any other such account is
        # kept, so the file is deleted only when no account is left in it.
        with _history_config_lock:
            marked = _keychain_emails(_read_file())
        wanted = marked if not account else {account.strip().lower()} & marked
        unreadable = wanted - set(removed)
        forget = set(removed) | unreadable
        names = {_token_name(email): email for email in forget} if _linux() else {}
        for name in set(names) - earlier:
            _ended.pop(name, None)
        # Disconnected before, and not finished then: this answer says where that stands now.
        if account and _linux() and (again := _token_name(account)) in earlier:
            names.setdefault(again, account.strip().lower())
        for email in forget:
            accounts.pop(email, None)
            _epochs[email] = _epochs.get(email, 0) + 1
            _access.pop(email, None)
            _last.pop(email, None)
            _sent.pop(email, None)
            _raw.pop(email, None)
            _errors.pop(email, None)
            for key in list(_meta):
                if key[0] == email:
                    _meta.pop(key, None)
            _forget_auth(email)
        if accounts or cfg.get("client_id") or (marked - forget):
            # The user's own OAuth client stays after the last account goes, so
            # "Connect Google" in the notch still works after an erase. It holds
            # no account data and no token.
            _save_config({"client_id": cfg.get("client_id", ""), "client_secret": cfg.get("client_secret", ""),
                          "accounts": accounts}, forget=forget)
        else:
            with _history_config_lock, _file_lock():
                if _linux():
                    _write_names({}, _read_file())
                else:
                    CONFIG_PATH.unlink(missing_ok=True)
                    _pending_deletes.update(forget & marked)
                _observe_history_config({})
        E.configure_external_accounts(accounts)
    # Their Keychain items go now, off the event loop. On Linux Google is asked first.
    if _linux():
        await asyncio.to_thread(_linux_sync, asked=True, last_try=set(map(_token_name, removed)))
        with _history_config_lock:
            left = _left(_read_file())
    else:
        await asyncio.to_thread(keychain_sync)
    erased = {email: erase_account_data(email, attachment_text=False, archived_copies=False)
              for email in sorted(forget)}
    for email, parts in erased.items():     # the store may wait up to 30 s for a lock: off the event loop
        parts["attachment_text"] = await asyncio.to_thread(_erase_attachment_text, email)
        parts["archived_copies"] = await asyncio.to_thread(_erase_archived_copies, email)
        if _linux():        # the password store couldn't be asked: tried again while Harbor runs
            parts["saved_signin"] = ("failed: may be in the keyring used before" if _token_name(email) in _elsewhere
                                     else "failed: still in the password store" if _token_name(email) in left
                                     else "erased")
    # Revocation is best effort: the local disconnect already succeeded. Each
    # account says whether Google confirmed it ("revoked"), refused the token
    # ("rejected", e.g. already revoked) or could not be reached ("offline").
    # "unreadable": its Keychain item couldn't be read, so Google wasn't asked.
    if _linux():
        revoked = {email: "elsewhere" if name in _elsewhere else _ended.get(name) or (
            "unreadable" if name in left else "missing") for name, email in names.items()}
        others = len({name for name in left & earlier if name.startswith(TOKEN_PREFIX)} - set(names))
        complete = (all(str(value).startswith("erased") for parts in erased.values() for value in parts.values())
                    and all(value in ENDED for value in revoked.values())
                    and not left & set(names) and not (others and not account))
        detail = _disconnect_detail(revoked, {email for name, email in names.items() if name in left - _elsewhere})
        if others:
            detail += (f" {others} sign-in{'' if others == 1 else 's'} you disconnected earlier may still be in your saved "
                       f"passwords. {GRANT_LEFT}")
        return {"removed": sorted(forget), "erased": erased, "complete": complete, "revoked": revoked,
                "detail": detail.strip()}
    revoked: dict[str, str] = {email: "unreadable" for email in unreadable}
    for email, item in removed.items():
        try:
            async with httpx.AsyncClient(timeout=5) as http:
                answer = await http.post("https://oauth2.googleapis.com/revoke",
                                         data={"token": item["refresh_token"]})
            revoked[email] = "revoked" if answer.status_code == 200 else "rejected"
        except Exception:
            revoked[email] = "offline"
    complete = all(value == "erased" or value.startswith("erased ")
                   for parts in erased.values() for value in parts.values())
    return {"removed": sorted(forget), "erased": erased, "complete": complete, "revoked": revoked}


def _disconnect_detail(revoked: dict[str, str], left: set[str]) -> str:
    """Linux: what a disconnect couldn't do, in a sentence for each account, or ""."""
    lines = []
    for email, answer in sorted(revoked.items()):
        if email in left:
            waits = "Google can be reached" if answer == "offline" else "your saved passwords can be opened"
            lines.append(f"{email}: Harbor couldn't delete its saved sign-in yet"
                         + ("" if answer in ENDED else ", and Google hasn't ended it")
                         + f". Harbor finishes this once {waits}.")
        elif answer not in ENDED:
            why = {"offline": "Google couldn't be reached", "missing": "its saved sign-in was already gone",
                   "elsewhere": "its saved sign-in may be in the keyring Harbor used before, which it no longer opens",
                   }.get(answer, "Google didn't accept the request")
            lines.append(f"{email}: {why}, so Google may still list Harbor. You can remove it at "
                         "myaccount.google.com/permissions.")
    return " ".join(lines)


def _erase_attachment_text(account: str) -> str:
    """Erase the text read from one account's attachments (service/attachment_store.py).
    Blocking (a lock wait of up to 30 s). The answer comes from one call, not the shared flag."""
    try:
        from service import attachment_store
        ok, erased = attachment_store.forget_account_result(account)
        return f"erased {erased}" if ok else "failed: not erased"
    except Exception as exc:  # noqa: BLE001
        return f"failed: {type(exc).__name__}"


def _erase_archived_copies(account: str) -> str:
    """This account's rows in the older SQLite copies the storage move archived
    (.migrated-legacy): Limited Use means they go too. Only its rows: an older copy that is
    the only copy of a store keeps every other account's. Blocks (up to 30 s)."""
    try:
        from service.storage.consolidate import account_erase, erase_archives
        return erase_archives(wipe=frozenset(), targeted=[account_erase(account)]).summary()
    except Exception as exc:  # noqa: BLE001
        return f"failed: {type(exc).__name__}"


def erase_account_data(account: str, *, attachment_text: bool = True, archived_copies: bool = True) -> dict:
    """Delete everything Harbor derived from one Google account. Synchronous and
    local; each part is attempted even if another fails, and the result says
    which succeeded, so "Disconnect & erase" can be verified.

    - mail: the account's provider headers/history/bodies leave every composed
      email cache (in memory and ~/.moe/cache) once it is out of the configured
      accounts; this re-asserts that and re-persists.
    - calendar: its Google Calendar rows (google_calendar_source.erase).
    - google_tasks: its cached Google Tasks and Tasks settings (google_tasks_source.erase).
    - mail_overviews: the mail gist and inbox summary (mail_gists), which were
      written from the combined inbox and may describe this account's mail.
    - proactive: `service.proactive.store.erase_account(account)` (W1's
      engine), lazily imported; "unavailable" when the engine is absent.
    - attachment_text: text read from its attachments (skipped when `attachment_text=False`).
    - mail_memory (Linux): what mail memory kept and learned from its mail.
    - waiting_notices: what is held for quiet hours to end and may come from it
      (AssistantStore.erase_held_for_account).
    """
    account = account.strip().lower()
    result: dict[str, str] = {}
    from service.tools import email_tools as E
    try:
        remaining = {email: item for email, item in connected_accounts().items() if email != account}
        E.configure_external_accounts(remaining)
        E._persist_composed_sources()
        result["mail"] = "erased"
    except Exception as exc:  # noqa: BLE001
        result["mail"] = f"failed: {type(exc).__name__}"
    for key in list(_meta):
        if key[0] == account:
            _meta.pop(key, None)
    _sent.pop(account, None)
    _raw.pop(account, None)
    _forget_auth(account)
    try:
        from service import google_workspace
        google_workspace.credentials_path(account).unlink(missing_ok=True)
        result["workspace"] = "erased"
    except Exception as exc:  # noqa: BLE001
        result["workspace"] = f"failed: {type(exc).__name__}"
    try:
        from service import google_calendar_source as C
        result["calendar"] = f"erased {C.erase(account)}"
    except Exception as exc:  # noqa: BLE001
        result["calendar"] = f"failed: {type(exc).__name__}"
    try:
        from service import google_tasks_source as T
        result["google_tasks"] = f"erased {T.erase(account)}"
    except Exception as exc:  # noqa: BLE001
        result["google_tasks"] = f"failed: {type(exc).__name__}"
    try:
        from service.assistant import mail_gists
        mail_gists.invalidate(("summary", "inbox"))
        result["mail_overviews"] = "erased"
    except Exception as exc:  # noqa: BLE001
        result["mail_overviews"] = f"failed: {type(exc).__name__}"
    try:
        from service.proactive.store import erase_account
    except Exception:  # noqa: BLE001 — engine absent in this build
        result["proactive"] = "unavailable"
    else:
        try:
            erase_account(account)
            result["proactive"] = "erased"
        except Exception as exc:  # noqa: BLE001
            result["proactive"] = f"failed: {type(exc).__name__}"
    if _linux():            # there mail memory reads Google accounts too; a Mac's reads only Mail's
        try:
            from service.providers.mail import memory
            result["mail_memory"] = memory.erase(account, archives=False)
        except Exception as exc:  # noqa: BLE001
            result["mail_memory"] = f"failed: {type(exc).__name__}"
    if attachment_text:     # `disconnect` passes False and erases it off the event loop
        result["attachment_text"] = _erase_attachment_text(account)
    if archived_copies:     # `disconnect` passes False and erases them off the event loop
        result["archived_copies"] = _erase_archived_copies(account)
    try:
        from service.google_calendar_source import _store
        _store().erase_held_for_account(account)
        result["waiting_notices"] = "erased"
    except Exception as exc:  # noqa: BLE001
        result["waiting_notices"] = f"failed: {type(exc).__name__}"
    try:
        # The saved Daily Summary was composed from the combined inbox (both
        # days, no per-account attribution), so it is withdrawn like the rest.
        from service.assistant import brief_latest
        brief_latest.clear()
        result["daily_summary"] = "erased"
    except Exception as exc:  # noqa: BLE001
        result["daily_summary"] = f"failed: {type(exc).__name__}"
    print(f"[gmail] erased Google account data: {result}", flush=True)
    return result


# --- Explicit public history binding (disabled unless trusted callers bind it) --


def _history_guard():
    from service.gmail_behavior_history import history_source_guard
    return history_source_guard()


_HISTORY_ISSUER = object()
_history_records = {}
_history_account_ids = {}
_history_config_digest = None
_history_registry_gate = None
_history_recovery_gates = weakref.WeakSet()
_history_http_clients = weakref.WeakSet()
_history_configuration_authority = Authority("gmail-configured-accounts")


@dataclass(frozen=True)
class HistoryAccountStatus:
    account: object  # Immutable gmail_behavior_history.AccountIdentity.
    client_revision: str
    credentials_revision: str
    configured: bool = True
    display_label: str = ""  # UI only; never an identity or permission input.

    def to_metadata(self):
        return {"schema": 1, "kind": "gmail_history_account", "value": asdict(self)}


@dataclass(frozen=True, eq=False)
class HistoryAccountLease:
    """A live source object, never a deserializable account permission DTO."""
    status: HistoryAccountStatus
    _issuer: object = field(repr=False)

    @property
    def account(self):
        return self.status.account

    def to_metadata(self):
        return self.status.to_metadata()

    def __reduce_ex__(self, protocol):
        raise TypeError("History source leases cannot be restored")


@dataclass(frozen=True)
class _HistoryConfigured:
    lease: HistoryAccountLease
    address: str = field(repr=False)
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    refresh_token: str = field(repr=False)


@mutating
def _withdraw_history_configuration():
    """Memory withdrawal before config I/O or connection-changing awaits."""
    global _history_config_digest, _history_registry_gate
    with _history_guard():
        _history_configuration_authority.withdraw()
        _history_config_digest = None
        _history_registry_gate = None
        _history_records.clear()
        invalidate_behavior_history()


def _history_recovery_blocked():
    """Cached latch only: metadata/admission must not import or check disk."""
    module = sys.modules.get("service.config.quarantine")
    gate = module.current_gate() if module is not None else None
    return module is not None and (gate is None or gate.blocked)


def _history_cached_gate():
    module = sys.modules.get("service.config.quarantine")
    return module.current_gate() if module is not None else None


@mutating
def _observe_history_config(cfg):
    """Only explicit source config observations call this; never a getter."""
    global _history_config_digest, _history_registry_gate
    if _history_recovery_blocked():
        _withdraw_history_configuration()
        return
    from service.gmail_behavior_history import AccountIdentity
    try:
        accounts = connected_accounts(cfg)
        canonical = {}
        raw = cfg.get("accounts") if isinstance(cfg, dict) else None
        if isinstance(raw, dict) and len({str(k).strip().lower() for k in raw}) != len(raw):
            accounts = {}
        for address, item in accounts.items():
            address = address.strip().lower()
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address):
                raise ValueError()
            values = tuple(item.get(k, "") for k in ("client_id", "client_secret", "refresh_token"))
            if not all(isinstance(v, str) for v in values) or not values[0] or not values[2]:
                raise ValueError()
            canonical[address] = (*values, str(item.get("mail_account_id", "")))
        digest = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).digest()
    except Exception:
        canonical = {}
        digest = b"invalid"
    with _history_guard():
        gate = _history_cached_gate()
        if _history_recovery_blocked():
            _withdraw_history_configuration()
            return
        if digest == _history_config_digest and gate is _history_registry_gate:
            return
        _history_configuration_authority.withdraw()
        invalidate_behavior_history()
        _history_records.clear()
        set_revision = secrets.token_hex(16)
        for address in list(_history_account_ids):
            if address not in canonical:
                _history_account_ids.pop(address)
        for address, (client, secret, refresh, _) in canonical.items():
            opaque_id = _history_account_ids.setdefault(address, secrets.token_hex(16))
            account = AccountIdentity("gmail", opaque_id, secrets.token_hex(16), set_revision)
            status = HistoryAccountStatus(account, secrets.token_hex(16), secrets.token_hex(16),
                                          display_label=address)
            lease = HistoryAccountLease(status, _HISTORY_ISSUER)
            _history_records[opaque_id] = _HistoryConfigured(lease, address, client, secret, refresh)
        _history_config_digest = digest
        _history_registry_gate = gate
        _history_configuration_authority.publish()


@mutating
def refresh_history_configuration():
    """Explicit trusted bootstrap read. Status/admission getters never call it."""
    _register_history_recovery()
    with _history_config_lock:
        _observe_history_config(load_config())
    return history_account_status()


def history_account_status():
    """Pure cached configured metadata; no account/token/permission inference."""
    with _history_guard():
        if (_history_recovery_blocked() or
                (_history_records and _history_registry_gate is not _history_cached_gate())):
            _withdraw_history_configuration()
        return tuple(row.lease.status for row in _history_records.values())


def history_account_lease(account_id):
    with _history_guard():
        if _history_recovery_blocked() or _history_registry_gate is not _history_cached_gate():
            _withdraw_history_configuration()
            return None
        row = _history_records.get(account_id) if isinstance(account_id, str) else None
        return row.lease if row else None


def _history_lease_current(lease):
    if _history_recovery_blocked() or _history_registry_gate is not _history_cached_gate():
        return False
    if not isinstance(lease, HistoryAccountLease) or lease._issuer is not _HISTORY_ISSUER:
        return False
    row = _history_records.get(lease.account.account_id)
    return row is not None and row.lease is lease


@dataclass(frozen=True)
class HistoryPermissionState:
    """Only a trusted zero-I/O application probe supplies these server facts.

    Public request/body/checkpoint DTOs must never be installed as this probe.
    P2 must revoke/refresh before its settings/Forget/session/role mutations or
    awaits. A probe reads a single immutable in-memory snapshot, without locks.
    """
    account_ids: tuple[str, ...]
    scope_digests: tuple[str, ...]
    session_id: str
    session_epoch: int
    role: str
    role_epoch: int
    consent_epoch: int
    global_learning: bool
    email_consent: bool
    history_start: bool
    account_scopes: tuple[tuple[str, str], ...] = ()

    def allows(self, lease, scope):
        return (type(self.account_ids) is tuple and type(self.scope_digests) is tuple
                and lease.account.account_id in self.account_ids and scope.digest in self.scope_digests
                and type(self.account_scopes) is tuple
                and ((not self.account_scopes and len(self.scope_digests) == 1)
                     or (all(type(pair) is tuple and len(pair) == 2 for pair in self.account_scopes)
                         and (lease.account.account_id, scope.digest) in self.account_scopes))
                and isinstance(self.session_id, str) and 0 < len(self.session_id) <= 256
                and all(ord(c) >= 32 for c in self.session_id)
                and self.role == "gmail_history"
                and all(type(v) is int and v >= 0 for v in
                        (self.session_epoch, self.role_epoch, self.consent_epoch))
                and self.global_learning is True and self.email_consent is True and self.history_start is True)


@dataclass(frozen=True, eq=False)
class HistoryGrant:
    """Source-issued application+account lease, not request authority."""
    account_lease: HistoryAccountLease
    scope: object
    permission: HistoryPermissionState
    _application: object = field(repr=False)
    _issuer: object = field(repr=False)

    def to_metadata(self):
        return {"schema": 1, "kind": "gmail_history_grant_metadata",
                "account": self.account_lease.to_metadata(), "scope_digest": self.scope.digest,
                "session_epoch": self.permission.session_epoch, "role_epoch": self.permission.role_epoch,
                "consent_epoch": self.permission.consent_epoch}

    def __reduce_ex__(self, protocol):
        raise TypeError("History grants cannot be restored")


class HistoryApplicationAuthority:
    def __init__(self, *, probe, _issuer=None):
        if _issuer is not _HISTORY_ISSUER or not callable(probe):
            raise ValueError("Trusted application bootstrap probe required")
        self._probe = probe
        self._state = None
        self._revoked = False
        self._grants = weakref.WeakSet()
        self._bridges = weakref.WeakSet()
        self._publication = Authority("gmail-history-application", owner=self)

    def __reduce_ex__(self, protocol):
        raise TypeError("History application authority cannot be restored")

    def refresh(self):
        """Publish current trusted memory facts; withdraw before caller awaits."""
        with _history_guard():
            if self._revoked:
                return None
            try:
                state = self._probe()
                if not isinstance(state, HistoryPermissionState):
                    state = None
            except Exception:
                state = None
            if state != self._state:
                self._publication.withdraw()
                self._grants.clear()
                for bridge in list(self._bridges):
                    bridge.invalidate("revoked")
                self._state = state
                if state is not None:
                    self._publication.publish()
            return state

    def revoke(self):
        """Terminal installation withdrawal; reinstall via trusted bootstrap."""
        with _history_guard():
            self._publication.withdraw()
            self._revoked = True
            self._state = None
            self._grants.clear()
            for bridge in list(self._bridges):
                bridge.invalidate("revoked")

    def issue(self, account_lease, scope):
        from service.gmail_behavior_history import HistoryScope
        with _history_guard():
            state = self.refresh()
            if (state is None or not _history_lease_current(account_lease)
                    or not isinstance(scope, HistoryScope) or not state.allows(account_lease, scope)):
                raise PermissionError("Current configured account and application history permission required")
            grant = HistoryGrant(account_lease, scope, state, self, _HISTORY_ISSUER)
            self._grants.add(grant)
            return grant


def install_history_application(*, probe):
    """Trusted application-code bootstrap only, never route-supplied data."""
    return HistoryApplicationAuthority(probe=probe, _issuer=_HISTORY_ISSUER)


def _history_grant_current(grant):
    if not isinstance(grant, HistoryGrant) or grant._issuer is not _HISTORY_ISSUER:
        return False
    app = grant._application
    state = app.refresh()
    return (grant in app._grants and state == grant.permission
            and _history_lease_current(grant.account_lease) and state is not None
            and state.allows(grant.account_lease, grant.scope))


@mutating
def _register_history_recovery():
    from service.config import quarantine
    gate = quarantine.current_gate()
    with _history_guard():
        if gate not in _history_recovery_gates:
            gate.callbacks.append(_withdraw_history_configuration)
            _history_recovery_gates.add(gate)
    return gate


class HistoryHTTPClient:
    """Explicit source-owned fixed-policy client, no default construction.

    synthetic() uses only MockTransport. network() is an explicit future runtime
    factory, never invoked automatically. Both disable proxy environment,
    redirects and retries. Behavior never supplies token or OAuth helpers.
    """
    def __init__(self, *, transport, _issuer=None):
        if _issuer is not _HISTORY_ISSUER:
            raise ValueError("Use the explicit source HTTP factories")
        self._client = httpx.AsyncClient(transport=transport, follow_redirects=False,
                                        trust_env=False, timeout=10)
        self._gate = _register_history_recovery()
        with _history_guard():
            _history_http_clients.add(self)

    @classmethod
    def synthetic(cls, handler):
        if not callable(handler):
            raise ValueError("Synthetic HTTP handler required")
        return cls(transport=httpx.MockTransport(handler), _issuer=_HISTORY_ISSUER)

    @classmethod
    def network(cls):
        return cls(transport=httpx.AsyncHTTPTransport(retries=0), _issuer=_HISTORY_ISSUER)

    async def aclose(self):
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.aclose()

    async def _request(self, check, method, url, **kwargs):
        from service.config import quarantine
        # Recovery I/O is explicit transport work OUTSIDE the history guard.
        # No source/admission/getter callback checks disk or acquires its lock.
        if quarantine.current_gate() is not self._gate:
            _withdraw_history_configuration()
            raise GmailError("History credential authority changed")
        refresh_history_configuration()
        self._gate.check()
        check()
        response = await self._client.request(method, url, **{**kwargs, "follow_redirects": False})
        refresh_history_configuration()
        self._gate.check()
        check()
        return response


class _BoundHistoryHTTP:
    def __init__(self, bridge, grant, http):
        self.bridge, self.grant, self.http = bridge, grant, http

    async def request(self, method, url, **kwargs):
        response = await self.http._request(lambda: self.bridge._require_grant(self.grant), method, url, **kwargs)
        if response.status_code in (401, 403):
            _withdraw_history_configuration()
            self.bridge._binding_error = "Configured Gmail authorization could not be verified"
        return response


class PublicContinuation:
    """Opaque, volatile traversal handoff. Metadata never restores this object."""
    __slots__ = ("__weakref__",)

    def __init__(self, *, _issuer=None):
        if _issuer is not _HISTORY_ISSUER:
            raise TypeError("History continuation must be issued by its live source")

    def __copy__(self):
        raise TypeError("History continuation cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("History continuation cannot be copied")

    def __reduce_ex__(self, protocol):
        raise TypeError("History continuation cannot be restored")


class PublicHistoryBridge:
    """Prepared production binding; no production caller or default activation.

    All currentness/cache operations use the SAME core guard. Application probes
    read immutable memory without taking any other lock. Explicit config I/O uses
    application barrier -> config mutex -> history guard for withdrawal/publication,
    never the reverse. No application lease spans a provider await.
    """
    def __init__(self, *, application, limits, clock=time.time, monotonic=time.monotonic):
        from service.gmail_behavior_history import HistoryProvider
        if not isinstance(application, HistoryApplicationAuthority):
            raise ValueError("Source-installed application authority required")
        self._application = application
        self._clock = clock
        self._grant = None
        self._token = None
        self._binding_error = ""
        self._continuation = None
        self._start_identity = None
        self._provider = HistoryProvider(admission=self._admission, limits=limits, clock=clock, monotonic=monotonic)
        with _history_guard():
            application._bridges.add(self)
            _behavior_history_sources.add(self)

    def _current(self, grant):
        current = _history_grant_current(grant)
        return self._grant is grant and current

    def _require_grant(self, grant):
        from service.gmail_behavior_history import _Withdrawn
        with _history_guard():
            if not self._current(grant):
                if self._grant is grant:
                    self.invalidate("revoked")
                raise _Withdrawn()

    def _admission(self):
        from service.gmail_behavior_history import Admission
        grant = self._grant
        if grant is None or not self._current(grant):
            return None
        state = grant.permission
        return Admission(grant.account_lease.account, state.consent_epoch, state.session_epoch,
                         True, True, True, grant.scope.digest)

    def start(self, grant):
        with _history_guard():
            if (not isinstance(grant, HistoryGrant) or grant._application is not self._application
                    or not _history_grant_current(grant)):
                raise PermissionError("Live source-issued account/application history grant required")
            self.invalidate()
            # invalidate may discard a grant reused by this same bridge.
            if grant not in self._application._grants:
                raise PermissionError("Withdrawn history grant cannot restart")
            self._grant = grant
            self._binding_error = ""
            self._provider.control("start", scope=grant.scope)
            self._start_identity = object()
            return self.status()

    def invalidate(self, reason="invalidated"):
        with _history_guard():
            self._provider.invalidate(reason)
            if self._grant is not None:
                self._application._grants.discard(self._grant)
            self._grant = self._token = None
            self._continuation = self._start_identity = None

    def prepare_continuation(self):
        """Issue one live handoff before expiry; no HTTP, disk I/O or await."""
        with _history_guard():
            self.status()
            state = self._provider._continuation_status()
            if not state["available"]:
                if state["blocked_reason"]:
                    self._continuation = None
                    self._provider._stop_continuation("History continuation stopped; coverage is partial")
                raise PermissionError("Current progressing history handoff window required")
            if self._continuation is None:
                self._continuation = (PublicContinuation(_issuer=_HISTORY_ISSUER),
                                      self._provider._job, self._grant, self._start_identity)
            return self._continuation[0]

    def continue_scan(self, continuation, *, grant):
        """Consume a source-issued traversal with a NEW current unused grant.

        Same explicit Start, source lease, scope, application and immutable
        permission are mandatory. Old cache/receipt/token are withdrawn. Only
        a subsequent explicit, counted step can refresh/profile/fetch again.
        """
        with _history_guard():
            self.status()
            issued = self._continuation
            old = self._grant
            if (issued is None or continuation is not issued[0]
                    or self._provider._job is not issued[1] or old is not issued[2]
                    or self._start_identity is not issued[3]
                    or not self._provider._continuation_status()["available"]
                    or not self._current(old)
                    or not isinstance(grant, HistoryGrant) or grant is old
                    or grant._application is not self._application
                    or grant.account_lease is not old.account_lease or grant.scope != old.scope
                    or grant.permission != old.permission or not _history_grant_current(grant)
                    or any(bridge._grant is grant for bridge in self._application._bridges)):
                raise PermissionError("Live source continuation and fresh same-Start grant required")
            # No I/O/await between final old/new validation and atomic transfer.
            self._continuation = None
            self._application._grants.discard(old)
            self._grant, self._token = grant, None
            try:
                self._provider._continue_segment()
                self._require_grant(grant)
            except BaseException:
                self.invalidate("revoked")
                raise
            return self.status()

    def control(self, action):
        actions = {"pause": "paused", "cancel": "cancelled", "revoke": "revoked", "forget": "forgotten"}
        if action not in actions:
            raise ValueError("Start requires a live source-issued grant")
        self.invalidate(actions[action])
        return self.status()

    def status(self):
        with _history_guard():
            grant = self._grant
            if grant is not None and not self._current(grant):
                self.invalidate("revoked")
            status = self._provider.status()
            if self._grant is not None and status["state"] not in ("running", "exhausted", "capped", "partial"):
                self.invalidate(status["state"])
                status = self._provider.status()
            return {**status, "binding": self._grant.to_metadata() if self._grant else None,
                    "binding_error": self._binding_error,
                    "continuation": self._provider._continuation_status()}

    def snapshot(self, *, expected_receipt=None, required_refs=()):
        with _history_guard():
            self.status()
            snapshot = self._provider.snapshot(expected_receipt=expected_receipt, required_refs=required_refs)
            if snapshot is None:
                return None
            from service.config import quarantine
            witness = Witness.combine(snapshot.cache_witness,
                _history_configuration_authority.token(), self._application._publication.token(),
                quarantine.publication_token(_history_registry_gate))
            return replace(snapshot, publication_witness=witness)

    def checkpoint(self):
        with _history_guard():
            # Traversal stays source-owned; this export is never resume authority.
            return {"schema": 1, "status": self.status()}

    async def _source_token(self, http):
        from service import gmail_behavior_history as H
        grant = self._grant
        self._require_grant(grant)
        cached = self._token
        if cached and cached[0] is grant and self._clock() < cached[2] - 60:
            return H.HistoryAccessToken(http.admission, cached[1])
        with _history_guard():
            self._require_grant(grant)
            record = _history_records[grant.account_lease.account.account_id]
        try:
            refresh_data = {"client_id": record.client_id, "refresh_token": record.refresh_token,
                            "grant_type": "refresh_token"}
            if record.client_secret:
                refresh_data["client_secret"] = record.client_secret
            response = await http.post(TOKEN_URL, data=refresh_data)
            self._require_grant(grant)
            data = response.json()
            if (response.status_code != 200 or not isinstance(data, dict)
                    or not isinstance(data.get("access_token"), str) or not data["access_token"]
                    or SCOPE not in str(data.get("scope", "")).split()
                    or data.get("token_type", "").lower() != "bearer"):
                raise GmailError("History read authorization unavailable")
            expires = data.get("expires_in")
            if (isinstance(expires, bool) or not isinstance(expires, (int, float))
                    or not math.isfinite(expires) or not 60 < expires <= 86400):
                raise GmailError("History token expiry unavailable")
            profile = await http.get(API + "/profile", headers={"Authorization": f"Bearer {data['access_token']}"})
            self._require_grant(grant)
            owner = profile.json()
            if (profile.status_code != 200 or not isinstance(owner, dict)
                    or not isinstance(owner.get("emailAddress"), str)
                    or owner["emailAddress"].strip().lower() != record.address):
                raise GmailError("History token does not match configured account")
            with _history_guard():
                self._require_grant(grant)
                self._token = (grant, data["access_token"], self._clock() + expires)
            return H.HistoryAccessToken(http.admission, data["access_token"])
        except (H._BudgetStop, H._Withdrawn):
            raise
        except Exception:
            with _history_guard():
                if self._grant is grant:
                    self.invalidate("revoked")
                    self._binding_error = "Configured Gmail authorization could not be verified"
            raise GmailError("Configured Gmail authorization could not be verified") from None

    async def step(self, *, http, budget):
        from service.gmail_behavior_history import StepBudget
        with _history_guard():
            if type(http) is not HistoryHTTPClient or http not in _history_http_clients:
                raise ValueError("Explicit source-owned history HTTP client required")
            if not isinstance(budget, StepBudget):
                raise ValueError("Explicit bounded history step budget required")
            self.status()
            grant = self._grant
            if grant is None:
                return self.status()
        try:
            await self._provider.step(http=_BoundHistoryHTTP(self, grant, http), token=self._source_token, budget=budget)
        except asyncio.CancelledError:
            with _history_guard():
                if self._grant is grant:
                    self.invalidate("cancelled")
            raise
        return self.status()


def new_public_history_bridge(*, application, limits, clock=time.time, monotonic=time.monotonic):
    return PublicHistoryBridge(application=application, limits=limits, clock=clock, monotonic=monotonic)
