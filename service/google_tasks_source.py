"""Google Tasks for Google accounts linked in Settings ▸ Accounts: the second back end of
Harbor's one to-do list (Apple Reminders is the first).

What it does:
- Reads each switched-on account's task lists and open tasks over the Tasks REST API
  (every TASKS_EVERY seconds from gmail_source.run(), like Google Calendar, and right
  after a sign-in), and keeps them in one private file under Harbor's data folder
  (CACHE_PATH, written 0600 and atomically by paths.private_write_bytes, so it sits
  inside the encrypted vault with the rest of ~/.moe). Tokens stay where every Google
  token lives (gmail_source / google_tokens); nothing here stores one.
- Adds, completes, edits and deletes tasks for the reminder tools Ask already has
  (add_reminder with `list`, update_reminder, complete_reminder, cancel_event) and for
  the Day and Brief rows' Mark done and Cancel (needs_you_api). There is no separate
  Google Tasks tool family: a task is a to-do like a reminder, found by its title.
- Every change first reads the task back from Google and refuses when its title or due
  date is no longer what Harbor showed (the same "only what the user saw" rule the
  native Reminders writer follows), then reads the result back. The Tasks API offers
  no conditional write (no documented If-Match), so this read narrows the window in
  which someone else's change could be overwritten; it does not close it.
- A write waits at most WRITE_LOCK_WAIT_S for the account's lock (a background read may
  hold it) and must send its change within WRITE_SEND_BY_S of starting; otherwise it
  fails with nothing changed, so a write that reported failure never lands later.

Scopes: writing needs TASKS_SCOPE, which sign-ins before this module never asked for.
The Workspace consent's `tasks.readonly` (google_workspace.WORKSPACE_SCOPES) is enough
to read, so an older account still shows its tasks, and its Google card says "Reconnect
to add Google Tasks" until a new sign-in grants the write scope. With neither scope
nothing is read and the card says the same: no account ever looks like it simply has
no tasks. A 403 for missing scope at run time is treated the same way and its cached
tasks are erased.

Rows: every task Harbor shows becomes one dict shaped like a reminder row
(`source="google_tasks"`, `id == source_id == "gtask:<account key>:<list id>:<task id>"`,
the account key a short hash of the address, so no id names the account,
`when_ts` the due date's last minute, as for an all-day Apple reminder, or None when
it has no due date). Google Tasks keeps only a date, never a time, so a task never
gets a timed alert.

Task titles and notes are the owner's own data, in the same trust class as reminder
titles: they reach a model only inside the reminder tools' results, which cloud
masking (service/safety/cloud_mask.py) treats like every other tool result.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

import httpx

from service import gmail_source as G
from service.paths import MOE_DIR, private_write_bytes

TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"
READ_SCOPE = "https://www.googleapis.com/auth/tasks.readonly"
API = "https://tasks.googleapis.com/tasks/v1"
TASKS_EVERY = 300                 # the same cadence as Google Calendar
MAX_LISTS = 20
MAX_TASKS_PER_LIST = 500
NOTES_CAP = 1000
PREFIX = "gtask:"
SOURCE = "google_tasks"
# Overdue this long, a task stops appearing in the Brief and Day on its own (the
# stale-reminder rule, stale_reminders.ASK_AFTER_S); Ask still lists it.
STALE_OVERDUE_S = 7 * 86400
RECONNECT = "Reconnect to add Google Tasks"
# A write's bounds (the Day's Cancel gives up after 30 s; a write must have failed
# plainly, or sent its change, well before then).
WRITE_LOCK_WAIT_S = 10.0
WRITE_SEND_BY_S = 15.0
_write_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "google_tasks_write_deadline", default=None)

CACHE_PATH = MOE_DIR / "google_tasks" / "tasks.json"
SETTINGS_PATH = MOE_DIR / "google_tasks" / "settings.json"

_lock = threading.RLock()
_cache: dict | None = None
_status: dict[str, dict] = {}
_locks: dict[str, asyncio.Lock] = {}
# Bumped by every erase: a read or write that began before it never writes its result
# back (a disconnect, or Tasks switched off, mid-call must not recreate the copy).
_generation: dict[str, int] = {}
# The task Harbor created last (add_reminder), for a title-less correction.
_last_created: dict = {}
# Tests install an httpx.MockTransport here; production uses the network.
_transport: httpx.AsyncBaseTransport | None = None


class TasksError(G.GmailError):
    pass


class TasksScopeLost(TasksError):
    """Google says this token may not use Tasks (any more)."""


class TasksBusy(TasksError):
    """A write could not start (or send) in time; nothing was sent to Google."""


# --- files ----------------------------------------------------------------------

def _read_json(path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path, data: dict) -> None:
    private_write_bytes(path, json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _load() -> dict:
    global _cache
    with _lock:
        if _cache is None:
            data = _read_json(CACHE_PATH)
            accounts = data.get("accounts")
            _cache = {"accounts": accounts if isinstance(accounts, dict) else {}}
        return _cache


def _save() -> None:
    with _lock:
        _write_json(CACHE_PATH, _load())


def forget_memory() -> None:
    """Drop what this run holds in memory (tests; the files stay)."""
    global _cache
    with _lock:
        _cache = None
        _status.clear()
        _locks.clear()
        _generation.clear()
        _last_created.clear()


# --- settings: per account on/off and which lists ----------------------------------

def _settings() -> dict[str, dict]:
    accounts = _read_json(SETTINGS_PATH).get("accounts")
    return accounts if isinstance(accounts, dict) else {}


def account_settings(account: str) -> dict:
    """{"enabled": bool, "lists": [list ids] or None for every list}. On by default."""
    row = _settings().get(account.strip().lower())
    row = row if isinstance(row, dict) else {}
    lists = row.get("lists")
    return {"enabled": row.get("enabled") is not False,
            "lists": [str(x) for x in lists if isinstance(x, str)] if isinstance(lists, list) else None}


def set_account(account: str, *, enabled: bool | None = None, lists=..., list_id: str = "",
                list_on: bool | None = None) -> dict:
    """Change one connected account's Tasks switch or list choice.

    `lists` replaces the chosen list ids (None = every list); `list_id` + `list_on`
    turns one list on or off. Switching an account off erases its cached tasks."""
    account = account.strip().lower()
    if account not in G.connected_accounts():
        return {"ok": False, "error": "That Google account isn't connected"}
    with _lock:
        data = _read_json(SETTINGS_PATH)
        rows = data.get("accounts") if isinstance(data.get("accounts"), dict) else {}
        row = dict(rows.get(account) or {})
        if enabled is not None:
            row["enabled"] = bool(enabled)
        if lists is not ...:
            row["lists"] = None if lists is None else [str(x) for x in lists if isinstance(x, str)][:MAX_LISTS]
        if list_id and list_on is not None:
            known = [item["id"] for item in _account_cache(account).get("lists") or []]
            current = row.get("lists")
            chosen = list(known) if not isinstance(current, list) else [x for x in current if isinstance(x, str)]
            if list_on and list_id not in chosen:
                chosen.append(list_id)
            if not list_on:
                chosen = [x for x in chosen if x != list_id]
            row["lists"] = None if known and set(chosen) >= set(known) else chosen
        rows[account] = row
        _write_json(SETTINGS_PATH, {"accounts": rows})
    if enabled is False:
        erase(account, keep_settings=True)
    else:
        _status.setdefault(account, {})["attempted"] = 0   # read again on the next pass
    return {"ok": True, **account_status(account)}


# --- scopes and status -----------------------------------------------------------------

def can_read(account: str, item: dict | None = None) -> bool:
    granted = G.granted_scopes(account, item)
    return TASKS_SCOPE in granted or READ_SCOPE in granted


def can_write(account: str, item: dict | None = None) -> bool:
    return TASKS_SCOPE in G.granted_scopes(account, item)


def active_accounts(accounts: dict[str, dict] | None = None) -> list[str]:
    """Connected accounts whose Tasks are switched on and readable."""
    accounts = G.connected_accounts() if accounts is None else accounts
    return sorted(a for a, item in accounts.items()
                  if account_settings(a)["enabled"] and can_read(a, item)
                  and not _status.get(a, {}).get("scope_lost"))


def account_status(account: str, item: dict | None = None) -> dict:
    """The Tasks part of one account's row in gmail_source.status().

    tasks: on | off | needs_reconnect | attention; tasks_message is the one line the
    Google card shows ("Reconnect to add Google Tasks" whenever a sign-in lacks the
    write scope, even while its tasks can be read)."""
    account = account.strip().lower()
    item = G.connected_accounts().get(account) if item is None else item
    chosen = account_settings(account)
    state = _status.get(account, {})
    cached = _account_cache(account)
    lists = [{"id": entry["id"], "title": entry["title"],
              "on": chosen["lists"] is None or entry["id"] in chosen["lists"]}
             for entry in cached.get("lists") or []]
    readable = can_read(account, item) and not state.get("scope_lost")
    writable = can_write(account, item) and not state.get("scope_lost")
    if not chosen["enabled"]:
        tasks, message = "off", "Off"
    elif not readable or not writable:
        tasks, message = "needs_reconnect", RECONNECT + (
            "." if not readable else ". Harbor can read them but can't change them yet.")
    elif state.get("error"):
        tasks, message = "attention", _plain_error(state["error"])
    else:
        count = len([t for t in cached.get("tasks") or [] if _list_on(chosen, t.get("list_id"))])
        tasks = "on"
        message = (f"{count} open task{'s' if count != 1 else ''}" if cached.get("synced_at")
                   else "Waiting for the first read")
    return {"tasks": tasks, "tasks_enabled": chosen["enabled"], "tasks_message": message,
            "tasks_writable": bool(writable and chosen["enabled"]), "tasks_lists": lists,
            "tasks_last_sync": cached.get("synced_at"), "tasks_error": state.get("error", "")}


def _plain_error(reason: str) -> str:
    low = reason.lower()
    if "tasks api" in low or "cloud project" in low:
        return "Google Tasks isn't available for this account yet."
    if "reached" in low or "timed out" in low:
        return "Google Tasks couldn't be reached. Harbor will try again."
    return "Google Tasks isn't syncing right now. Harbor will try again."


STALE_AFTER_S = 3 * TASKS_EVERY


def coverage(accounts: dict[str, dict] | None = None, *, now: float | None = None) -> dict:
    """What a reader must say about accounts whose tasks it cannot show in full:
    {"reconnect": [accounts lacking any Tasks scope], "errors": {account: plain} (never
    read), "stale": {account: plain} (an older copy: the last read failed or is old),
    "partial": {account: plain} (a list or task cap was reached)}."""
    accounts = G.connected_accounts() if accounts is None else accounts
    now = time.time() if now is None else now
    reconnect, errors, stale, partial = [], {}, {}, {}
    for account, item in sorted(accounts.items()):
        if not account_settings(account)["enabled"]:
            continue
        state = _status.get(account, {})
        if not can_read(account, item) or state.get("scope_lost"):
            reconnect.append(account)
            continue
        cached = _account_cache(account)
        synced = cached.get("synced_at")
        if not synced:
            if state.get("error"):
                errors[account] = _plain_error(state["error"])
            continue
        if state.get("error") or now - float(synced) > STALE_AFTER_S:
            when = datetime.fromtimestamp(float(synced)).strftime("%a %-I:%M %p")
            why = _plain_error(state["error"]).split(". ")[0] if state.get("error") else "Not read again yet"
            stale[account] = f"{why}; this is the copy from {when} and may be out of date."
        cut = []
        if cached.get("lists_truncated"):
            cut.append(f"only the first {MAX_LISTS} lists were read")
        if cached.get("tasks_truncated"):
            cut.append(f"only the first {MAX_TASKS_PER_LIST} tasks of "
                       + ", ".join(f"“{t}”" for t in cached["tasks_truncated"][:5]) + " were read")
        if cut:
            partial[account] = "; ".join(cut) + ", so this list is not complete."
    return {"reconnect": reconnect, "errors": errors, "stale": stale, "partial": partial}


def record_error(account: str, reason: str) -> None:
    _status.setdefault(account.strip().lower(), {})["error"] = reason


# --- the cache -----------------------------------------------------------------------

def _account_cache(account: str) -> dict:
    row = _load()["accounts"].get(account.strip().lower())
    return row if isinstance(row, dict) else {}


def _list_on(chosen: dict, list_id) -> bool:
    return chosen["lists"] is None or list_id in chosen["lists"]


def _clean(value, cap: int = 500) -> str:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]+", " ", str(value or "")).strip()[:cap]


def _due_date(value) -> str | None:
    """The date of a Tasks `due` (RFC 3339; Google keeps only the date part)."""
    text = str(value or "")
    if not re.match(r"^\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _due_ts(due_date: str | None) -> float | None:
    if not due_date:
        return None
    from service.assistant.verified_reminders import due_timestamp
    return due_timestamp({"all_day": True, "due_date": due_date})


def task_entry(task: dict, list_id: str) -> dict | None:
    """One Tasks API task -> the cached form, or None to skip it."""
    if not isinstance(task, dict) or not task.get("id"):
        return None
    if task.get("deleted") or task.get("hidden") or task.get("status") == "completed":
        return None
    title = _clean(task.get("title"))
    if not title:
        return None
    return {"id": _clean(task["id"], 200), "list_id": list_id, "title": title,
            "notes": _clean(task.get("notes"), NOTES_CAP), "due": _due_date(task.get("due")),
            "updated": _clean(task.get("updated"), 40), "parent": _clean(task.get("parent"), 200)}


def account_key(account: str) -> str:
    """A stable, non-identifying key for one account (row and Day ids)."""
    return hashlib.sha256(account.strip().lower().encode()).hexdigest()[:12]


def sid(account: str, list_id: str, task_id: str) -> str:
    return f"{PREFIX}{account_key(account)}:{list_id}:{task_id}"


def _row(account: str, entry: dict, list_titles: dict[str, str], several: bool = False) -> dict:
    ident = sid(account, entry["list_id"], entry["id"])
    return {"id": ident, "source": SOURCE, "source_id": ident, "account": account,
            # Named to the user only when several accounts have Tasks on.
            "account_label": account if several else "",
            "list_id": entry["list_id"], "list_title": list_titles.get(entry["list_id"], ""),
            "task_id": entry["id"], "title": entry["title"], "notes": entry.get("notes") or "",
            "due_date": entry.get("due"), "when_ts": _due_ts(entry.get("due")),
            "all_day": bool(entry.get("due")), "kind": "reminder", "status": "active"}


def rows(accounts: list[str] | None = None) -> list[dict]:
    """Every open task Harbor shows, from switched-on accounts' chosen lists, soonest
    due first and undated last."""
    accounts = active_accounts() if accounts is None else accounts
    several = len(active_accounts()) > 1
    out = []
    for account in accounts:
        cached = _account_cache(account)
        chosen = account_settings(account)
        titles = {entry["id"]: entry["title"] for entry in cached.get("lists") or []}
        for entry in cached.get("tasks") or []:
            if isinstance(entry, dict) and _list_on(chosen, entry.get("list_id")):
                out.append(_row(account, entry, titles, several))
    out.sort(key=lambda r: (r["when_ts"] is None, r["when_ts"] or 0, r["title"].casefold(), r["id"]))
    if out:
        try:     # Google data read: sets "Learn from my use"'s Google latch (service/inference/use_log.py)
            from service.inference import use_log
            use_log.note_google_read()
        except Exception:  # noqa: BLE001 - provenance never breaks a read
            pass
    return out


def has_stored_rows() -> bool:
    """Whether any Google Tasks task is cached ("Learn from my use"'s presence check,
    service/inference/use_log.py)."""
    return any(isinstance(row, dict) and row.get("tasks") for row in _load()["accounts"].values())


def row_by_id(ident: str) -> dict | None:
    return next((r for r in rows() if r["id"] == ident), None)


def _norm(text) -> str:
    return " ".join(str(text or "").split()).casefold()


def find(title: str, expected_id: str = "") -> list[dict]:
    """Open tasks whose title contains `title` (exact titles win), or the one
    `expected_id` names."""
    found = rows()
    if expected_id:
        return [r for r in found if r["id"] == expected_id]
    needle = _norm(title)
    if not needle:
        return []
    hits = [r for r in found if needle in _norm(r["title"])]
    exact = [r for r in hits if _norm(r["title"]) == needle]
    return exact or hits


def in_scope(scope: str, query: str = "", *, now: float | None = None, horizon_days: int | None = None) -> list[dict]:
    """Tasks for one reminder scope (today, tomorrow, past_due, upcoming, all). Undated
    tasks only in `all`."""
    now = time.time() if now is None else float(now)
    today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    needle = _norm(query)
    out = []
    for r in rows():
        if needle and needle not in _norm(r["title"]):
            continue
        due = r["when_ts"]
        if scope == "today":
            keep = due is not None and today.timestamp() <= due < (today + timedelta(days=1)).timestamp()
        elif scope == "tomorrow":
            keep = (due is not None and (today + timedelta(days=1)).timestamp() <= due
                    < (today + timedelta(days=2)).timestamp())
        elif scope == "past_due":
            keep = due is not None and due < now
        elif scope == "upcoming":
            keep = due is not None and due >= now
        else:
            keep = True
        if keep and horizon_days is not None and due is not None and due > now + horizon_days * 86400:
            keep = False
        if keep and horizon_days is not None and due is None:
            keep = False
        if keep:
            out.append(r)
    return out


def due_label(row: dict) -> str:
    if not row.get("due_date"):
        return "no due date"
    return "due " + date.fromisoformat(row["due_date"]).strftime("%a %b %-d, %Y")


def where(row: dict) -> str:
    """Where a task lives, for the user: list and (with several accounts) account."""
    lst = f"list “{row['list_title']}”" if row.get("list_title") else ""
    parts = [p for p in (lst, row.get("account_label") or "") if p]
    return "Google Tasks" + (f" ({', '.join(parts)})" if parts else "")


# --- reading -------------------------------------------------------------------------

def _reasons(response: httpx.Response) -> tuple[set[str], str]:
    try:
        body = response.json()
    except ValueError:
        return set(), ""
    error = body.get("error") if isinstance(body, dict) else None
    error = error if isinstance(error, dict) else {}
    reasons = {str(item.get("reason", "")) for key in ("errors", "details")
               for item in error.get(key) or [] if isinstance(item, dict)}
    return reasons, str(error.get("message", ""))


def _api_error(response: httpx.Response) -> str:
    reasons, message = _reasons(response)
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED"} or "has not been used" in message:
        return ("Turn on the Google Tasks API in your Google Cloud project "
                "(APIs & Services ▸ Library), then wait a minute")
    if reasons & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        return "Google Tasks access wasn't granted; reconnect and allow Tasks"
    return f"Google Tasks refused the request (HTTP {response.status_code})"


async def _call(http: httpx.AsyncClient, account: str, method: str, path: str, *,
                params: dict | None = None, body: dict | None = None) -> dict | None:
    """One Tasks API call as the bound account. Retries a stale access token once and,
    for a read, a busy Google; a write is never sent twice after Google may have
    taken it. Returns the JSON body, or None for 204/404 on DELETE/GET of one task."""
    idempotent = method in ("GET", "DELETE")
    for attempt in range(3):
        if not G.still_connected():
            raise TasksError("Google connection changed")
        deadline = _write_deadline.get()
        if method != "GET" and deadline is not None and time.monotonic() > deadline:
            raise TasksBusy("Google Tasks was too slow to answer; nothing was changed")
        token = await G.access_token(http)
        response = await http.request(method, f"{API}/{path}", params=params, json=body,
                                      headers={"Authorization": f"Bearer {token}"})
        if not G.still_connected():
            raise TasksError("Google connection changed")
        if response.status_code == 401 and attempt == 0:
            G._access.pop(account, None)
            continue
        if response.status_code == 429 and attempt < 2 or (
                idempotent and response.status_code in (500, 503) and attempt < 2):
            await asyncio.sleep(1.0 * (attempt + 1))
            continue
        if response.status_code == 403:
            reasons, _ = _reasons(response)
            if reasons & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
                raise TasksScopeLost(_api_error(response))
        if response.status_code in (204, 404, 410) and method in ("DELETE", "GET") and "/tasks/" in path:
            return None
        if response.status_code not in (200, 201):
            raise TasksError(_api_error(response))
        return response.json() if response.content else {}
    raise TasksError("Google Tasks sign-in could not be refreshed")


async def fetch_account(http: httpx.AsyncClient, account: str) -> dict:
    """{"lists": [...], "tasks": [...]}: every list, and open tasks of every list
    (the list choice is applied when reading, so turning a list on needs no fetch).
    Must run inside gmail_source.bound_account(account)."""
    lists: list[dict] = []
    page, lists_truncated = "", False
    while True:
        params = {"maxResults": "100"}
        if page:
            params["pageToken"] = page
        listing = await _call(http, account, "GET", "users/@me/lists", params=params) or {}
        lists += [{"id": _clean(item["id"], 200), "title": _clean(item.get("title"), 200) or "Tasks"}
                  for item in listing.get("items") or [] if isinstance(item, dict) and item.get("id")]
        page = listing.get("nextPageToken") or ""
        if len(lists) > MAX_LISTS or (page and len(lists) >= MAX_LISTS):
            lists_truncated = True
            break
        if not page:
            break
    lists = lists[:MAX_LISTS]
    tasks: list[dict] = []
    tasks_truncated: list[str] = []
    for entry in lists:
        page, count = "", 0
        while True:
            if count >= MAX_TASKS_PER_LIST:
                tasks_truncated.append(entry["title"])
                break
            params = {"showCompleted": "false", "showHidden": "false", "showDeleted": "false",
                      "maxResults": "100"}
            if page:
                params["pageToken"] = page
            data = await _call(http, account, "GET", f"lists/{quote(entry['id'], safe='')}/tasks",
                               params=params) or {}
            for task in data.get("items") or []:
                count += 1
                item = task_entry(task, entry["id"])
                if item is not None:
                    tasks.append(item)
            page = data.get("nextPageToken") or ""
            if not page:
                break
    return {"lists": lists, "tasks": tasks, "lists_truncated": lists_truncated,
            "tasks_truncated": tasks_truncated}


async def refresh_account(account: str, *, transport: httpx.AsyncBaseTransport | None = None,
                          keep_schedule: bool = False) -> int:
    """Read one account's lists and open tasks and replace its cache. Returns the count.
    With `keep_schedule` (Ask's bounded read), a read cancelled before it saved leaves the
    time of the last attempt as it was, so the background pass still runs on time; after
    a failure the new time stays, holding the next searches off."""
    account = account.strip().lower()
    item = G.connected_accounts().get(account)
    if item is None or not account_settings(account)["enabled"] or not can_read(account, item):
        erase(account, keep_settings=True, only_if_present=True)
        return 0
    async with _account_lock(account):
        state = _status.setdefault(account, {})
        before = state.get("attempted", 0)
        stamp = state["attempted"] = time.time()
        generation = _generation.get(account, 0)
        try:
            with G.bound_account(account):
                async with httpx.AsyncClient(timeout=10, transport=transport or _transport) as http:
                    fetched = await fetch_account(http, account)
                if not G.still_connected():
                    return 0
                with _lock:
                    if not _current_generation(account, generation):
                        return 0           # erased (disconnect, Tasks off) mid-read
                    _load()["accounts"][account] = {**fetched, "synced_at": time.time()}
                    _save()
        except TasksScopeLost as exc:
            erase(account, keep_settings=True)
            _status.setdefault(account, {}).update(error=str(exc), scope_lost=True,
                                                    attempted=time.time())
            await _publish_changed()
            return 0
        except G.GmailError as exc:
            if account in G.connected_accounts():
                state["error"] = str(exc)
            return 0
        except httpx.HTTPError:
            state["error"] = "Google Tasks could not be reached; try again when online"
            return 0
        except OSError as exc:
            state["error"] = f"Harbor couldn't save the Google Tasks copy ({type(exc).__name__})"
            return 0
        except asyncio.CancelledError:
            if keep_schedule and not state.get("error") and state.get("attempted") == stamp:
                state["attempted"] = before
            raise
        state.update(error="", scope_lost=False)
    await _publish_changed()
    return len(fetched["tasks"])


async def refresh_due(accounts: dict[str, dict], now: float | None = None) -> None:
    """The background pass (gmail_source.run): accounts not read for TASKS_EVERY s."""
    now = time.time() if now is None else now
    for account, item in accounts.items():
        if not account_settings(account)["enabled"] or not can_read(account, item):
            erase(account, keep_settings=True, only_if_present=True)

    async def one(account: str) -> None:
        try:
            await asyncio.wait_for(refresh_account(account), 30)
        except asyncio.TimeoutError:
            record_error(account, "Google Tasks timed out; it will retry in a few minutes")

    due = [a for a, item in accounts.items() if account_settings(a)["enabled"] and can_read(a, item)
           and not item.get("auth_expired")
           and now - _status.get(a, {}).get("attempted", 0) >= TASKS_EVERY]
    await asyncio.gather(*(one(a) for a in due))


async def refresh_if_stale(max_age: float = 120.0, timeout: float = 3.0) -> None:
    """A bounded read before Ask answers about to-dos; the cache answers on a timeout.
    An account whose last read failed less than TASKS_EVERY ago is not waited on (the
    background pass retries it), so an offline Mac never holds a search for seconds;
    the answer then says the copy may be out of date (coverage "stale")."""
    accounts = G.connected_accounts()
    now = time.time()
    stale = [a for a in active_accounts(accounts)
             if not accounts[a].get("auth_expired")
             and now - float(_account_cache(a).get("synced_at") or 0) > max_age
             and not (_status.get(a, {}).get("error")
                      and now - float(_status.get(a, {}).get("attempted") or 0) < TASKS_EVERY)]

    async def one(account: str) -> None:
        try:
            await asyncio.wait_for(refresh_account(account, keep_schedule=True), timeout)
        except asyncio.TimeoutError:
            pass
        except Exception:  # noqa: BLE001 — the cached copy still answers
            pass

    await asyncio.gather(*(one(a) for a in stale))


async def _publish_changed() -> None:
    try:
        from service.assistant.hub import hub
        await hub.publish({"type": "changed"})
    except Exception:  # noqa: BLE001 — the next poll shows it anyway
        pass


def erase(account: str, *, keep_settings: bool = False, only_if_present: bool = False) -> int:
    """Forget one account's cached tasks (and, unless kept, its Tasks settings)."""
    account = account.strip().lower()
    count = 0
    with _lock:
        _generation[account] = _generation.get(account, 0) + 1
        cached = _load()["accounts"]
        if account in cached:
            count = len(cached[account].get("tasks") or [])
            del cached[account]
            _save()
        elif only_if_present:
            return 0
        if not keep_settings:
            data = _read_json(SETTINGS_PATH)
            rows_ = data.get("accounts") if isinstance(data.get("accounts"), dict) else {}
            if account in rows_:
                del rows_[account]
                _write_json(SETTINGS_PATH, {"accounts": rows_})
    if not keep_settings:
        _status.pop(account, None)
    return count


# --- writing ---------------------------------------------------------------------------

def _due_value(due_date: str) -> str:
    return f"{due_date}T00:00:00.000Z"


def resolve_list(hint: str) -> tuple[str, str, str] | str:
    """(account, list id, list title) for add_reminder's `list`, or a sentence saying
    why not. "google"/"google tasks" (or an account address) means that account's
    first list Harbor shows (a list switched off in Settings is never picked for the
    user, or the new task would vanish from every view); anything else must name one
    list (or "<address> <list>")."""
    accounts = G.connected_accounts()
    writable = [a for a in active_accounts(accounts) if can_write(a, accounts[a])]
    if not writable:
        if any(account_settings(a)["enabled"] for a in accounts):
            return f"{RECONNECT} in Settings ▸ Accounts, then try again."
        return "No Google account with Google Tasks is connected (Settings ▸ Accounts)."
    text = _norm(hint)
    named = [a for a in writable if a in text]
    pool = named or writable
    text = text.replace(named[0], " ").strip() if named else text
    text = re.sub(r"^(?:my\s+)?google(?:\s+tasks?)?\b|\b(?:google\s+)?tasks?\s+list$|\blist$", " ", text).strip()
    text = re.sub(r"^(?:list|the)\s+", "", text).strip()
    candidates = []
    all_off = False
    for account in pool:
        lists = _account_cache(account).get("lists") or []
        if not text:
            chosen = account_settings(account)
            shown = [entry for entry in lists if _list_on(chosen, entry["id"])]
            if shown:
                candidates.append((account, shown[0]["id"], shown[0]["title"]))
            elif lists:
                all_off = True
            continue
        exact = [entry for entry in lists if _norm(entry["title"]) == text]
        candidates += [(account, entry["id"], entry["title"]) for entry in exact]
    if not text and not candidates:
        if all_off:
            return ("Every Google Tasks list is switched off in Settings ▸ Accounts. "
                    "Which list should I add it to?")
        return "Google Tasks hasn't been read yet for that account; try again in a moment."
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        known = sorted({entry["title"] for a in pool for entry in _account_cache(a).get("lists") or []})
        return (f"There is no Google Tasks list called “{hint.strip()}”."
                + (f" Lists: {', '.join(known)}." if known else ""))
    return ("Which Google account? " + "; ".join(f"{title} ({account})" for account, _, title in candidates))


def _account_lock(account: str) -> asyncio.Lock:
    """One lock per account for reads and writes alike, so a read that began before a
    change can never write the old state back over it."""
    return _locks.setdefault(account.strip().lower(), asyncio.Lock())


def _current_generation(account: str, generation: int) -> bool:
    return _generation.get(account, 0) == generation


async def _with_account(account: str, work, transport=None):
    """Run one write's calls under the account's lock. Returns (result, generation).

    Waits at most WRITE_LOCK_WAIT_S for the lock, and no change is sent after
    WRITE_SEND_BY_S from the start (_call checks the deadline before each non-GET),
    so a write that fails here has sent nothing and cannot land afterwards."""
    started = time.monotonic()
    lock = _account_lock(account)
    try:
        await asyncio.wait_for(lock.acquire(), WRITE_LOCK_WAIT_S)
    except asyncio.TimeoutError:
        raise TasksBusy("Google Tasks is busy reading this account; nothing was changed") from None
    token = _write_deadline.set(started + WRITE_SEND_BY_S)
    try:
        generation = _generation.get(account, 0)
        with G.bound_account(account):
            async with httpx.AsyncClient(timeout=10, transport=transport or _transport) as http:
                return await work(http), generation
    finally:
        _write_deadline.reset(token)
        lock.release()


def _cache_put(account: str, entry: dict | None, *, remove: tuple[str, str] | None = None,
               generation: int | None = None) -> None:
    """Fold one write's result into the copy, unless the copy was erased since the
    write began (or is gone): a write never recreates an erased account's tasks."""
    with _lock:
        if generation is not None and not _current_generation(account, generation):
            return
        cached = _load()["accounts"].get(account)
        if not isinstance(cached, dict):
            return
        tasks = [t for t in cached.get("tasks") or []
                 if not (remove and t.get("list_id") == remove[0] and t.get("id") == remove[1])
                 and not (entry and t.get("list_id") == entry["list_id"] and t.get("id") == entry["id"])]
        if entry is not None:
            tasks.append(entry)
        cached["tasks"] = tasks
        _save()


def _write_refusal(account: str) -> str | None:
    item = G.connected_accounts().get(account)
    if item is None:
        return "(error: that Google account is no longer connected; nothing was changed.)"
    if not account_settings(account)["enabled"]:
        return "(error: Google Tasks is switched off for that account in Settings ▸ Accounts; nothing was changed.)"
    if not can_write(account, item) or _status.get(account, {}).get("scope_lost"):
        return f"(error: {RECONNECT} in Settings ▸ Accounts: this sign-in can't change Google Tasks. Nothing was changed.)"
    return None


def _failure(exc: Exception, what: str) -> str:
    if isinstance(exc, TasksBusy):
        return f"(error: {exc}. Try again in a moment.)"
    if isinstance(exc, TasksScopeLost):
        return f"(error: {RECONNECT} in Settings ▸ Accounts; {what})"
    if isinstance(exc, httpx.HTTPError):
        return f"(error: Google Tasks could not be reached; {what})"
    return f"(error: {exc}; {what})"


async def create(title: str, due_date: str | None, notes: str, target: tuple[str, str, str], *,
                 transport=None) -> tuple[bool, str]:
    account, list_id, list_title = target
    refusal = _write_refusal(account)
    if refusal:
        return False, refusal
    body = {"title": title[:1000]}
    if due_date:
        body["due"] = _due_value(due_date)
    if notes.strip():
        body["notes"] = notes.strip()[:8000]

    async def work(http):
        return await _call(http, account, "POST", f"lists/{quote(list_id, safe='')}/tasks", body=body)
    try:
        made, generation = await _with_account(account, work, transport)
    except (G.GmailError, httpx.HTTPError) as exc:
        # A write Google may have taken is never retried, so say how to check.
        return False, _failure(exc, "check Google Tasks before adding it again.")
    entry = task_entry(made or {}, list_id)
    if entry is None or entry["title"] != _clean(title) or entry["due"] != due_date:
        return False, "(error: Google Tasks did not confirm the new task; check Google Tasks before adding it again.)"
    _cache_put(account, entry, generation=generation)
    await _publish_changed()
    row = _row(account, entry, {list_id: list_title}, len(active_accounts()) > 1)
    _last_created.clear()
    _last_created.update(id=row["id"], at=time.time())
    return True, f"Reminder set: “{entry['title']}” — {due_label(row)} in {where(row)}. Google Tasks keeps the date only, so there is no timed alert."


async def _current(http, row: dict) -> dict | tuple[str, dict | None]:
    """The task as Google has it now, or (why it may not be changed, its cached form as
    Google has it now, None when it is no longer open): it must still be open and still
    carry the title and due date Harbor showed."""
    task = await _call(http, row["account"], "GET",
                       f"lists/{quote(row['list_id'], safe='')}/tasks/{quote(row['task_id'], safe='')}")
    entry = task_entry(task or {}, row["list_id"]) if task else None
    if entry is None:
        return f"“{row['title']}” is no longer an open task in Google Tasks; nothing was changed.", None
    if _norm(entry["title"]) != _norm(row["title"]) or entry["due"] != row.get("due_date"):
        return f"“{row['title']}” changed in Google Tasks since Harbor read it; nothing was changed.", entry
    return task


async def _refused(row: dict, refusal: tuple[str, dict | None], generation: int) -> tuple[bool, str]:
    """A write _current refused. The copy takes the task as Google has it now (gone when
    it is no longer open), so the Day, the Brief and the next try see what Google has,
    not the old row until the next background read."""
    why, entry = refusal
    _cache_put(row["account"], entry, remove=(row["list_id"], row["task_id"]), generation=generation)
    await _publish_changed()
    return False, f"(error: {why})"


async def complete(row: dict, *, transport=None) -> tuple[bool, str]:
    refusal = _write_refusal(row["account"])
    if refusal:
        return False, refusal
    path = f"lists/{quote(row['list_id'], safe='')}/tasks/{quote(row['task_id'], safe='')}"

    async def work(http):
        current = await _current(http, row)
        if isinstance(current, tuple):
            return current
        return await _call(http, row["account"], "PATCH", path, body={"status": "completed"})
    try:
        done, generation = await _with_account(row["account"], work, transport)
    except (G.GmailError, httpx.HTTPError) as exc:
        return False, _failure(exc, "check Google Tasks before trying again.")
    if isinstance(done, tuple):
        return await _refused(row, done, generation)
    if not isinstance(done, dict) or done.get("status") != "completed":
        return False, "(error: Google Tasks did not confirm the task as done; check it before trying again.)"
    _cache_put(row["account"], None, remove=(row["list_id"], row["task_id"]), generation=generation)
    await _publish_changed()
    return True, f"Marked “{row['title']}” done in {where(row)}."


async def update(row: dict, *, title: str | None = None, due_date: str | None = ...,
                 notes: str | None = None, transport=None) -> tuple[bool, str]:
    """Rename, re-date (None clears the date) or re-note one task."""
    refusal = _write_refusal(row["account"])
    if refusal:
        return False, refusal
    body: dict = {}
    if title is not None and title.strip():
        body["title"] = title.strip()[:1000]
    if due_date is not ...:
        body["due"] = _due_value(due_date) if due_date else None
    if notes is not None:
        body["notes"] = notes.strip()[:8000]
    if not body:
        return False, "(error: nothing to change; pass a new title, date or notes.)"
    path = f"lists/{quote(row['list_id'], safe='')}/tasks/{quote(row['task_id'], safe='')}"

    async def work(http):
        current = await _current(http, row)
        if isinstance(current, tuple):
            return current
        return await _call(http, row["account"], "PATCH", path, body=body)
    try:
        changed, generation = await _with_account(row["account"], work, transport)
    except (G.GmailError, httpx.HTTPError) as exc:
        return False, _failure(exc, "check Google Tasks before trying again.")
    if isinstance(changed, tuple):
        return await _refused(row, changed, generation)
    entry = task_entry(changed or {}, row["list_id"])
    want_due = row.get("due_date") if due_date is ... else due_date
    if (entry is None or ("title" in body and entry["title"] != _clean(body["title"]))
            or entry["due"] != want_due):
        return False, "(error: Google Tasks did not confirm the change; check the task before trying again.)"
    _cache_put(row["account"], entry, generation=generation)
    await _publish_changed()
    new = _row(row["account"], entry, {row["list_id"]: row.get("list_title", "")}, bool(row.get("account_label")))
    return True, f"Reminder updated: “{entry['title']}” — {due_label(new)} in {where(new)}."


async def delete(row: dict, *, transport=None) -> tuple[bool, str]:
    refusal = _write_refusal(row["account"])
    if refusal:
        return False, refusal
    path = f"lists/{quote(row['list_id'], safe='')}/tasks/{quote(row['task_id'], safe='')}"

    async def work(http):
        current = await _current(http, row)
        if isinstance(current, tuple):
            return current
        await _call(http, row["account"], "DELETE", path)
        # Read back: gone, or marked deleted.
        after = await _call(http, row["account"], "GET", path)
        return "deleted" if not after or after.get("deleted") else "still there"
    try:
        outcome, generation = await _with_account(row["account"], work, transport)
    except (G.GmailError, httpx.HTTPError) as exc:
        return False, _failure(exc, "check Google Tasks before trying again.")
    if isinstance(outcome, tuple):
        return await _refused(row, outcome, generation)
    if outcome != "deleted":
        return False, f"(error: {outcome if outcome != 'still there' else 'Google Tasks did not confirm the delete; check it before trying again.'})"
    _cache_put(row["account"], None, remove=(row["list_id"], row["task_id"]), generation=generation)
    await _publish_changed()
    return True, f"Deleted “{row['title']}” ({due_label(row)}) from {where(row)}."


# --- what the reminder tools, Day and Brief show -------------------------------------

def gap_notes(*, asked_google: bool = False) -> list[str]:
    """Plain lines a tool result carries about Google Tasks it can't show in full: an
    account never read, an old copy (Google unreachable, the API off) or a capped list.
    A sign-in without any Tasks scope is said in Settings ▸ Accounts; a tool result says
    it only when the person asked about Google Tasks (`asked_google`)."""
    gaps = coverage()
    several = len([a for a in G.connected_accounts() if account_settings(a)["enabled"]]) > 1
    name = (lambda account: f"Google Tasks ({account})") if several else (lambda account: "Google Tasks")
    notes = []
    if gaps["reconnect"] and asked_google:
        notes.append(f"{RECONNECT}: {', '.join(gaps['reconnect'])} (Settings ▸ Accounts); "
                     "their Google Tasks are not listed and were not checked.")
    for account, message in gaps["errors"].items():
        notes.append(f"{name(account)}: {message} Its tasks are not listed.")
    for account, message in gaps["stale"].items():
        notes.append(f"{name(account)}: {message}")
    for account, message in gaps["partial"].items():
        notes.append(f"{name(account)}: {message}")
    return notes


_ASKED_GOOGLE = re.compile(r"\bgoogle\b|\bgtasks?\b", re.I)


def asked_about_google(*texts: str) -> bool:
    """The person's words (or the tool's query) name Google / Google Tasks."""
    return any(_ASKED_GOOGLE.search(t or "") for t in texts)


def search_section(query: str, scope: str, horizon_days: int | None = None, *,
                   asked_google: bool = False, priority_word: str = "", soon_days: int = 0) -> str:
    """The Google Tasks part of search_reminders: its matches, and a plain line when
    what it lists is not the whole, current picture (gap_notes).

    `priority_word` ("urgent", "important") is a browse for what needs attention, as
    for Apple Reminders: Google Tasks has no priority, so only tasks overdue or due
    within `soon_days`, or titled with the word, are listed and the rest are counted."""
    found = in_scope(scope, query, horizon_days=horizon_days)
    left_out = 0
    if priority_word:
        soon = time.time() + soon_days * 86400
        needle = _norm(priority_word)
        pressing = [r for r in found
                    if (r["when_ts"] is not None and r["when_ts"] <= soon) or needle in _norm(r["title"])]
        left_out = len(found) - len(pressing)
        found = pressing
    lines = []
    for r in found:
        notes = f" — notes: {r['notes'][:200]}" if r.get("notes") else ""
        lines.append(f"- {r['title']} — {due_label(r)} [{where(r)}]{notes}")
    notes = gap_notes(asked_google=asked_google)
    if left_out:
        notes.insert(0, f"{left_out} other open Google task{'s' if left_out != 1 else ''} not due "
                        f"within {soon_days} days {'are' if left_out != 1 else 'is'} not listed here; "
                        f"ask for all reminders to see {'them' if left_out != 1 else 'it'}.")
    if not lines and not notes:
        if not active_accounts():
            return ""
        return "Google Tasks: no open task matches." if query.strip() else "Google Tasks: no open tasks in this scope."
    head = "Google Tasks (open; dates only, no alert times):" if lines else "Google Tasks:"
    if priority_word and lines:
        head = (f"Google Tasks overdue, due in the next {soon_days} days or titled {priority_word!r} "
                "(Google Tasks has no priority; dates only, no alert times):")
    return "\n".join([head, *lines, *notes])


def expired_accounts(accounts: dict[str, dict] | None = None) -> list[str]:
    """Switched-on accounts whose Google sign-in expired. Their copy is never read
    again until a reconnect, so the Day and the Brief withhold it (Ask still lists it,
    with gap_notes saying it is old)."""
    accounts = G.connected_accounts() if accounts is None else accounts
    return [a for a in active_accounts(accounts) if accounts[a].get("auth_expired")]


def _current_accounts() -> list[str]:
    accounts = G.connected_accounts()
    expired = set(expired_accounts(accounts))
    return [a for a in active_accounts(accounts) if a not in expired]


def day_records(lo: float, hi: float, now: float) -> list[dict]:
    """Day evidence records (daily_workspace.collect_evidence): tasks due before the
    day ends, overdue less than STALE_OVERDUE_S, plus undated ones. An account whose
    sign-in expired is left out (expired_accounts)."""
    out = []
    for r in rows(_current_accounts()):
        due = r["when_ts"]
        if due is not None and (due >= hi or now - due >= STALE_OVERDUE_S):
            continue
        record = dict(id=r["id"], title=r["title"], due_ts=due, all_day=bool(due is not None),
                      due_date=r.get("due_date"), reference="gtasks:" + r["id"], google_task=True,
                      list_title=r.get("list_title", ""))
        if due is None:
            record["undated"] = True
        out.append(record)
    return out[:200]


def brief_items(day_end: float, now: float) -> list[dict]:
    """Brief agenda items: dated tasks due by the end of today, overdue less than
    STALE_OVERDUE_S, shaped like the agenda's reminder rows. An account whose sign-in
    expired is left out (expired_accounts)."""
    return [{**r, "kind": "reminder"} for r in rows(_current_accounts())
            if r["when_ts"] is not None and r["when_ts"] < day_end and now - r["when_ts"] < STALE_OVERDUE_S]


def row_for_day_item(item_id: str) -> dict | None:
    """The task a Day / Needs you row id names (daily_workspace.key("reminders", sid))."""
    from service.assistant.daily_workspace import key
    if not item_id.startswith("reminders:"):
        return None
    return next((r for r in rows() if key("reminders", r["id"]) == item_id), None)


def cancel_candidates(title: str, when_iso: str = "") -> list[dict]:
    """Open tasks cancel_event may mean: exact titles before partial ones and, when
    the request names a date (`when_iso`, its date part; a task has no time), only
    tasks due that day."""
    hits = find(title)
    day = _when_date(when_iso)
    if day is not None:
        hits = [r for r in hits if r.get("due_date") == day]
    return hits


def _when_date(when_iso: str) -> str | None:
    text = (when_iso or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}$", text[:10]) else None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone()
    return parsed.date().isoformat()


def is_exact(row: dict, title: str) -> bool:
    return _norm(row.get("title")) == _norm(title)


def cancel_plan(title: str, when_iso: str = "", hits: list[dict] | None = None) -> dict | None:
    """cancel_event's plan for a Google task, None when no task matches."""
    hits = cancel_candidates(title, when_iso) if hits is None else hits
    if not hits:
        return None
    if len(hits) > 1:
        listed = "; ".join(f"{r['title']} ({due_label(r)}, {where(r)})" for r in hits[:5])
        return {"error": f"Several Google Tasks match “{title}”: {listed}. Which one?", "needs_input": True}
    row = hits[0]
    refusal = _write_refusal(row["account"])
    if refusal:
        return {"error": refusal.strip("()").removeprefix("error: "), "needs_input": False}
    return {"row": row, "group": [row], "calendar": None, "recurring": False, "native": SOURCE,
            "preview": f"Delete: {row['title']} — {due_label(row)}, from {where(row)}."}


def last_created(since: float = 0.0) -> tuple[dict, float] | None:
    """(row, created at) of the task Harbor created last, while it is still open and was
    created after `since`; None otherwise."""
    if not _last_created or float(_last_created.get("at") or 0) <= since:
        return None
    row = row_by_id(str(_last_created.get("id") or ""))
    return (row, float(_last_created["at"])) if row is not None else None


def created_since(since: float = 0.0) -> bool:
    """Whether Harbor created a Google task after `since`, whether or not Harbor still
    shows it (its list switched off, or done or deleted since)."""
    return bool(_last_created) and float(_last_created.get("at") or 0) > since
