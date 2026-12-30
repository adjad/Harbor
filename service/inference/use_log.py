"""Learn from my use: a private, local log of what you ask Harbor and how it answered.

ON by default (Settings > Advanced > Privacy and data > "Learn from my use"; overlay key
``learn_from_use.enabled``). Nothing is trained or loaded, nothing is sent
anywhere and there is no proxy or port: after the verified local engine finishes
a reply, OMLXClient hands the exchange to this module, which writes one JSON
line on a background thread.

What is recorded
- Only a managed local engine (bundled or managed oMLX) answering inside an Ask
  conversation. Never a cloud client, never a user's own loopback provider app,
  and never a background call with no conversation bound.
- Only complete replies. A request that fails or is cancelled records nothing.

Files (service.paths.MOE_DIR / "use-log", folder 0700, files 0600)
- ``use-YYYY-MM-DD.jsonl``, one file per local day, one JSON object per line.
- Total size is capped at MAX_BYTES (200 MB) and age at MAX_AGE_DAYS (90 days);
  the oldest files go first. Checked at service start, when the setting is read or
  switched (on or off), and on write at most every PRUNE_EVERY_S, so old days go
  even while nothing new is recorded.
- ``google.json``: the Google latch (below), the scrub mark and, while latched, the
  size and modification time of each day file last found clean. No content.
- Excluded from Time Machine once, when the folder is created (``tmutil
  addexclusion``, best effort). It is not under an iCloud-synced folder.
- Outside this folder, in Harbor's data folder itself: ``.google-linked-once``
  (0600), the latch's second copy (only the time it was set). Not excluded from
  backups.

Line format (v = 1). Every string passes service.safety.redaction before it is
written; the engine key, headers and credentials are never read here.

  exchange: {"v": 1, "kind": "exchange", "id": "<12 hex>", "ts": <epoch s>,
             "conversation": "<session id>", "model": "<model id>",
             "endpoint": "local",
             "messages": [<request messages exactly as sent; inline images
                           become "[image omitted]", strings over 50,000
                           characters are cut with a marker>],
             "tools": ["<tool schema name>", ...],
             "reply": {"content": <str|null>, "tool_calls": [...]|null}}

  followup: {"v": 1, "kind": "followup", "ref": "<exchange id>", "ts": <epoch s>,
             "conversation": "...",
             "tool_results": [{"tool_call_id": "...", "content": "...",
                               "error": <bool>}],      # present after tool calls
             "user_message": "<the user's next message>"}  # present when one came

  google:   {"v": 1, "kind": "google", "id": "<12 hex>", "ts": <epoch s>,
             "conversation": "...", "model": "...", "endpoint": "local",
             "calls": ["<name of a tool the reply called>", ...]}
            Each field only in the shape Harbor itself gives it, else null (_marker),
            so a value a client supplied can't carry text: id 12 lowercase hex
            (start()); ts an int or float, never a bool, from 1e9 to 4e9 (2001 to
            2096); conversation 12 lowercase hex (a chat's key,
            MemoryStore.create_session) or 32 (a test-mode Ask, service/main.py);
            model letters, digits and . _ - / only, starting with a letter or digit,
            at most 128 (an engine folder or repo name such as
            "Jundot/gemma-4-E4B-it-oQ4e-mtp"); endpoint exactly "local" (the only
            managed endpoint's name). Called-tool names keep a tool name's shape.

A followup is a second line that points at the exchange by id; lines are never
rewritten (except by the scrub and, while latched, the clean-up below). Tool results
are read from the next request of the same conversation (it carries them); the next
user message is noted by the Ask runner.

Nothing read from Google is kept (Google's Limited Use rules): the Google latch
- Google data does not stay where it was read: it reaches later prompts through
  saved chats, the Brief, prompts the app fills in, facts and notes learned from
  mail, the day plan and the profile card. So the rule is per install, not per
  conversation: once a Google account has been linked on this install, the log
  keeps no content at all, from any conversation.
- The latch is set (note_google_read, _set_latch):
  - when a Google account is linked (gmail_source._finish, before the account is
    saved or fetched);
  - at every read point of Google data (Gmail rows out of the mail caches, Gmail
    searches, sent mail and attachments, Google Tasks rows, Google Calendar rows,
    text kept from a Gmail attachment, Study pages from Google Drive), whatever
    conversation is or is not bound;
  - by the presence check (_google_present), at service start and at every write
    until it is set, when it finds a sign that Google is or was linked on this Mac:
    ~/.moe/gmail.json exists (only a Google sign-in writes it, in Harbor or in a
    build sharing ~/.moe; "Disconnect & erase" deletes it unless the person's own
    OAuth client is saved there); mcp.json has a server whose command or arguments
    run ``workspace-mcp``, enabled or not, other than Harbor's own
    "google_workspace" entry as Harbor writes it; the helper's folder
    ~/.moe/google_workspace or the Google Tasks folder ~/.moe/google_tasks exists
    (an erase leaves the folders); Gmail rows are in Harbor's mail caches; Google
    Tasks or Google Calendar rows are stored. A presence check that fails keeps
    that one line's content out without setting the latch;
  - by the one-time scrub below, when an older line shows a Google trace or an
    earlier version's google.json names any conversation.
  Harbor's own helper entry alone is not a sign: Harbor writes it without any
  Google sign-in (Settings > Google > Advanced > Google tools > "Update settings"
  writes it whenever an OAuth client is available). Every build's entry tells the
  helper (WORKSPACE_MCP_CREDENTIALS_DIR) to keep its sign-ins in
  ~/.moe/google_workspace/credentials, and workspace-mcp writes a sign-in's file
  there before it returns any Google data, so the helper's folder is the sign. An
  entry under Harbor's name that points that setting elsewhere, or sets any other
  workspace-mcp setting, counts like a server the person added.
  A tool's result never sets it by itself: the helper's tools can return Google
  data only after a sign-in, which the presence check counts (the folder, or a
  server the person added), and Harbor's own Calendar and Tasks tools read their
  rows through the read points above.
- Harbor never clears it: not by disconnecting or "Disconnect & erase", not by
  deleting the log's history, not by switching the log off and on. It is in
  memory at once and saved, from a background thread and never on the event
  loop, in two copies: google.json in this folder and ``.google-linked-once`` in
  the data folder. Either copy present means set, and so does either one present
  but unreadable or malformed; when one is missing while the other says set, it is
  written again at the next save (later writes and checks retry a failed save).
  Erasing Harbor's data folder (/resetharbor) is the only way to clear it; the
  presence check sets it again while any of its signs is left.
- The moment it is first set in a process, lines written before it are blanked
  (_blank_earlier_lines: the one-time scrub if it has not run yet, then the
  clean-up below), after both copies are saved and never on the event loop: by
  the "use-log-latch" thread when note_google_read sets it, by the writer when its
  presence check sets it, and by prune_now itself. The writer appends only while
  holding the file lock and checks the latch under it, and the blanking takes the
  same lock after the latch is set in memory, so a line being appended at that
  moment is either refused or already in its file when the blanking reads it. A
  latch save that fails leaves them to the next service start or settings read.
- While it is set, each exchange leaves one "google" line (its time, ids, model,
  endpoint and the names of the tools its reply called) and nothing else: no
  request, system prompt, user text, answer, argument or tool result, and no
  followup line. The writer runs the scrub, then checks the latch, when it
  writes, so an exchange queued just before the latch was set is covered too, and
  it refuses any other line once the latch is set.
- While it is not set, everything is logged as before the rule, including model
  calls a tool makes inside a conversation.

The one-time scrub of older lines (scrub_google_once, SCRUB_MARK; run by prune_now
at service start, on the settings read and switch, always off the event loop, by
the writer before its first write of a process, and when the latch is first set)
- It decides the latch first: already set, or the presence check finds a sign, or
  an older line shows a Google trace. A trace is a call to or a result of a tool
  of Harbor's own Google tools helper entry (``mcp_google_workspace_``, the name
  every build gave its tools), or a Google Tasks or Calendar row id in its real
  shape (``gtask:<account key>:<list>:<task>``, ``gcal:<address>:<event>``)
  inside a result of one of Harbor's own calendar, reminder, task, day or brief
  tools. A latch decided here is saved (both copies) before any file changes; if
  that save fails, nothing is rewritten and the scrub is tried again later.
- Latched: every exchange line and every earlier "google" line becomes a "google"
  line rebuilt by _marker, and every other line goes (followups, other kinds and
  lines that are not JSON objects). Mark 4 runs it once more over a folder an
  earlier build marked 3, so count lines written before the field shape checks
  are rebuilt with them.
- Not latched: no line is changed; only the scrub mark is saved.
- Blank lines stay. Each day file is replaced whole (a new file, then rename), so
  a second run changes nothing. A day file that can't be read or written leaves
  the scrub unfinished: the mark is not saved, writes go on (each checks the latch
  itself), and the scrub is tried again at the next service start or settings
  read, never at every write.

The clean-up while latched (_clean_later_lines; run by prune_now after the scrub, so
at service start and on the settings read and switch, and once when the latch is
first set in a process; never at every write and never on the event loop)
- A build that shares this data folder and does not know the latch (an older or
  downgraded build) appends full lines to the same day files. Every day file whose
  modification time or size changed since it was last found clean is rewritten the
  same way as by the scrub (_scrub_file: a file holding only count lines is left
  as it is); google.json keeps each clean file's time and size ("checked"), so a
  start with no changed file reads none. A file that can't be read or rewritten is
  not marked clean and is tried again at the next check; the others go on.
- Not latched: it does nothing.

Limits
- The rule is only as complete as its triggers. Google data that reaches the log
  before any trigger fires would be kept: an account linked by another app sharing
  gmail.json is seen at the next write's presence check; a Google read through a
  path that none of the read points or the presence check covers would not set it.
- A Mac where Google was linked and fully erased before this build, with no sign
  left (no gmail.json, because no own OAuth client was saved; no server the person
  added that runs workspace-mcp; no ~/.moe/google_workspace or ~/.moe/google_tasks
  folder, because the helper never started and Tasks never synced), and no
  trace in its older lines, is not latched: its older lines and later lines keep
  their content. The Keychain is never read here.
- If neither copy of the latch is ever saved (a full disk), or both are removed
  (the use-log folder and ``.google-linked-once``, or a restore of a backup made
  before the link) and none of the presence check's signs is left, the latch is
  lost.
- The helper's folder is not proof of a sign-in: workspace-mcp creates its
  credentials folder when it starts (a permission check), so once the helper has
  started under Harbor's entry, also after "Update settings" with no sign-in, the
  folder sets the latch. Harbor's own entry no longer does so by itself (a helper
  that never started, or an entry left by an earlier build whose helper never ran).
  The helper's other settings are read from the entry only: one set in Harbor's own
  environment and inherited by the helper (a store with no files) is not seen.
- Lines another build appends while latched stay until the next service start or
  settings read. Day files this build appended its own count lines to since the last
  check are read once at that check (count lines only, nothing rewritten).
- An earlier "google" line keeps its called-tool names when they have a tool
  name's shape; a hand-written word of that shape would stay.
- The scrub rewrites the day files in place (a new file, then rename); the old
  blocks are not overwritten on the disk.

Recording never slows or breaks an Ask: a bounded queue (drops when full), one
daemon writer thread, and every error swallowed. Turning the setting off stops
writes at once, including lines already queued. close() (the test run's teardown)
waits for any file work in progress, then stops all of it for the rest of the process:
lines still queued are dropped, and the latch is still set in memory but not saved.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

VERSION = 1
MAX_BYTES = 200 * 1024 * 1024
MAX_AGE_DAYS = 90
PRUNE_EVERY_S = 300.0
QUEUE_MAX = 256
MAX_STRING = 50_000
MAX_TOOL_RESULT = 4_000
MAX_CONVERSATIONS = 64

_FILE = re.compile(r"^use-(\d{4}-\d{2}-\d{2})\.jsonl$")

_lock = threading.RLock()            # guards the files: writer, prune and delete
_start_lock = threading.Lock()       # guards only starting the writer; never held during I/O
_queue: "queue.Queue[tuple[int, dict]]" = queue.Queue(maxsize=QUEUE_MAX)
_thread: threading.Thread | None = None
_enabled: bool | None = None         # cached switch; None = not read yet
_epoch = 0                           # bumped by delete_all: older queued lines are dropped
_last: "OrderedDict[str, dict]" = OrderedDict()   # conversation -> its latest exchange
_last_prune = 0.0
_dir_ready: Path | None = None
_closed = False                      # set by close(): no more file work in this process

# ---- Google: state ----

GOOGLE_FILE = "google.json"           # in log_dir(): the latch and the scrub mark
ANCHOR_FILE = ".google-linked-once"   # in the data folder (log_dir().parent): the latch's second copy
SCRUB_MARK = 4                        # 1 to 3 were the earlier versions' scrubs; 4 rebuilds
                                      # count lines written before _marker checked field shapes
_google_lock = threading.RLock()      # guards google.json; never taken on the event loop
_latched = False                      # only ever goes False -> True in a process
_latched_at: float | None = None
_latch_saved = True                   # google.json agrees with _latched
_loaded = False                       # google.json read
_scrubbed: Any = None                 # the scrub mark google.json holds
_scrub_tried = False                  # the writer tries the scrub once per process
_scrub_done = False
_checked: dict = {}                   # day file name -> [mtime_ns, size] when last found clean

# The Google tools helper's tools in older lines. Harbor's own mcp.json entry
# (google_workspace.SERVER, "google_workspace" in every build) registers each tool as
# mcp_google_workspace_<tool> (service/mcp MCPManager._register).
_HELPER_PREFIX = "mcp_google_workspace_"
# Google Tasks and Google Calendar row ids in their real shapes: gtask:<account key
# (12 hex; the address in the first builds)>:<list id>:<task id> (google_tasks_source.sid)
# and gcal:<address>:<event id> (google_calendar_source._prefix). A bare "gcal:" is not one.
_ID_ACCOUNT = r"[^\s:@\"'<>\[\]]+@[^\s:\"'<>\[\]]+"
_ID_PART = r"[^\s:\"'<>\[\]]+"
_GOOGLE_IDS = re.compile(rf"\bgtask:(?:[0-9a-f]{{12}}|{_ID_ACCOUNT}):{_ID_PART}:{_ID_PART}"
                         rf"|\bgcal:{_ID_ACCOUNT}:{_ID_PART}")
# Harbor's own tools whose results list Calendar, Tasks, Day or Brief rows; an mcp_
# tool (a server the person added) never counts.
_ROW_TOOLS = re.compile(r"calendar|event|remind|task|upcoming|agenda|schedul|free_time|meeting|"
                        r"day|brief|recent_activity", re.I)
# What a count line may name as a called tool: a tool name's shape, never free text.
_TOOL_NAME = re.compile(r"[A-Za-z0-9_.\-]{1,64}")
# The other fields a count line keeps, each only in the shape Harbor itself gives it, so
# a value a client supplied (a conversation key sent to the local API, a model name in a
# request) or an older line held can't carry text into the log. id: start()'s
# uuid4().hex[:12]. conversation: the key main.py binds for an Ask, a chat's id from
# MemoryStore.create_session (uuid4().hex[:12]; a session_id a client sends is used only
# when the store has it) or a test-mode Ask's uuid4().hex. model: the managed engine's
# model id, a folder or repo name ("gemma-4-E4B-it-oQ4e-mtp", "Jundot/gemma-4-E4B-it-
# oQ4e-mtp"). endpoint: "local", the only name a managed endpoint has (config.endpoints).
# ts: epoch seconds, round(time.time(), 3), from 2001 to 2096 (a NaN or infinity fails
# the range check).
_EXCHANGE_ID = re.compile(r"[0-9a-f]{12}")
_CONVERSATION = re.compile(r"[0-9a-f]{12}|[0-9a-f]{32}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/\-]{0,127}")
_ENDPOINT = "local"
_TS_MIN, _TS_MAX = 1_000_000_000, 4_000_000_000


# ---- the switch ----

def enabled() -> bool:
    global _enabled
    if _enabled is None:
        try:
            from service.config import get_learn_from_use_enabled
            _enabled = bool(get_learn_from_use_enabled())
        except Exception:  # noqa: BLE001 - an unreadable setting is not consent
            return False
    return _enabled


def set_enabled(on: bool) -> bool:
    """Persist the switch and apply it to the running process at once. Prunes and may
    scrub: call it off the event loop."""
    global _enabled
    from service.config import set_learn_from_use_enabled
    set_learn_from_use_enabled(on)
    _enabled = bool(on)
    prune_now()
    return _enabled


# ---- storage ----

def log_dir() -> Path:
    from service import paths
    return paths.MOE_DIR / "use-log"


def _files() -> list[Path]:
    try:
        return sorted(p for p in log_dir().iterdir() if _FILE.match(p.name) and p.is_file())
    except OSError:
        return []


def _bytes() -> tuple[int, int]:
    sizes = []
    for p in _files():
        try:
            sizes.append(p.stat().st_size)
        except OSError:
            pass
    return sum(sizes), len(sizes)


def usage() -> dict:
    """Size, file count and whether the Google latch keeps content out. Reads
    google.json once: call it off the event loop."""
    size, count = _bytes()
    return {"bytes": size, "files": count, "google_paused": google_latched()}


def delete_all() -> int:
    """Delete every recorded file and forget pending lines; returns the bytes freed.
    google.json stays: it holds no content, and the Google latch outlives the history."""
    global _epoch
    freed = 0
    with _lock:
        _epoch += 1
        _last.clear()
        if _closed:
            return 0
        for p in _files():
            try:
                size = p.stat().st_size
                p.unlink()
                freed += size
            except OSError:
                pass
    return freed


def _exclude_from_backup(path: Path) -> None:
    from service import hostplatform
    if hostplatform.IS_LINUX:
        return
    try:
        subprocess.run(["/usr/bin/tmutil", "addexclusion", str(path)], timeout=5,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False)
    except Exception:  # noqa: BLE001 - not on macOS, no permission, timed out: skip
        pass


def _ensure_dir() -> Path:
    global _dir_ready
    if _closed:                       # callers hold _lock or _google_lock
        raise OSError("use log closed")
    directory = log_dir()
    if _dir_ready != directory or not directory.is_dir():
        from service.paths import private_mkdirs
        fresh = not directory.exists()
        private_mkdirs(directory)
        os.chmod(directory, 0o700)
        if fresh:
            _exclude_from_backup(directory)
        _dir_ready = directory
    return directory


def _prune(now: float) -> None:
    """Drop files older than MAX_AGE_DAYS, then the oldest until under MAX_BYTES."""
    global _last_prune
    if _closed:                       # callers hold _lock
        return
    _last_prune = now
    files = _files()
    cutoff = datetime.fromtimestamp(now - MAX_AGE_DAYS * 86400).strftime("%Y-%m-%d")
    for p in list(files):
        if _FILE.match(p.name).group(1) < cutoff:
            try:
                p.unlink()
            except OSError:
                pass
            files.remove(p)
    sizes = {}
    for p in files:
        try:
            sizes[p] = p.stat().st_size
        except OSError:
            sizes[p] = 0
    total = sum(sizes.values())
    for p in files:                                   # oldest first (names sort by date)
        if total <= MAX_BYTES:
            break
        try:
            p.unlink()
        except OSError:
            continue
        total -= sizes[p]


def prune_now() -> None:
    """Apply the age and size caps now, whether or not the log is on (service start,
    the setting read or switched), check for Google (the latch), run or retry the
    one-time scrub and, while latched, clean lines appended since
    (_clean_later_lines). Blocking file work: call it off the event loop. Creates the folder
    only to save the latch; never raises."""
    try:
        with _lock:
            if _closed:
                return
            _prune(time.time())
    except Exception as exc:  # noqa: BLE001 - a failed prune is retried on the next check
        log.debug("use log prune skipped: %s", exc)
    try:
        if not google_latched() and _google_present():
            _set_latch()
        _save_if_pending()
    except Exception as exc:  # noqa: BLE001 - checked again at the next write
        log.debug("use log google check skipped: %s", exc)
    scrub_google_once(retry=True)
    _clean_later_lines()


# ---- Google: the latch ----

def _google_path() -> Path:
    return log_dir() / GOOGLE_FILE


def _anchor_path() -> Path:
    """The latch's second copy, in the data folder itself: outside the log folder, which
    is left out of backups and may be deleted on its own."""
    return log_dir().parent / ANCHOR_FILE


def _read_state(path: Path) -> tuple[bool, dict | None]:
    """(present, its JSON object or None when unreadable or malformed)."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return os.path.lexists(path), None
    except OSError:
        return True, None
    try:
        data = json.loads(raw)
    except ValueError:
        return True, None
    return True, data if isinstance(data, dict) else None


def _time(data: dict | None) -> float | None:
    at = data.get("latched_at") if data is not None else None
    return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None


def _load() -> None:
    """Read both copies of the latch once (call with _google_lock held). Neither
    present: not set. Either present: set, also when it is unreadable, not a JSON
    object or holds an odd value (fail closed), and so is an earlier version's
    google.json that names any conversation. Unless both are present and well formed,
    both are written again at the next save. Never clears the latch."""
    global _loaded, _latched_at, _scrubbed, _latch_saved, _checked
    if _loaded:
        return
    state_here, state = _read_state(_google_path())
    if state is not None:
        _scrubbed = state.get("scrubbed")
        checked = state.get("checked")
        _checked = {k: v for k, v in (checked.items() if isinstance(checked, dict) else ())
                    if isinstance(v, list)}
    state_says = state_here and (state is None or state.get("latched", False) is not False
                                 or state.get("conversations", []) != [])
    anchor_here, anchor = _read_state(_anchor_path())
    if (state_says or anchor_here) and _set_latch():
        at = _time(state) or _time(anchor)
        if at is not None:
            _latched_at = at
        _latch_saved = (state is not None and state.get("latched") is True
                        and "conversations" not in state and _time(state) is not None
                        and _time(anchor) is not None)
    _loaded = True


def google_latched() -> bool:
    """Whether a Google account has been linked on this install (reads google.json
    once: call it off the event loop; on the loop, read wants_google_note())."""
    if _latched:
        return True
    with _google_lock:
        _load()
    return _latched


def _set_latch() -> bool:
    """Set the latch in memory; True when this call set it. No I/O, no lock: safe on
    the event loop."""
    global _latched, _latched_at, _latch_saved
    if _latched:
        return False
    _latched_at = round(time.time(), 3)
    _latch_saved = False
    _latched = True
    return True


def _save(*, scrubbed: bool = False) -> None:
    """Write google.json and, while latched, the anchor in the data folder (off the
    event loop). Creates the log folder only for the latch; a new folder holds no
    older lines, so it is marked scrubbed. Raises on failure."""
    global _latch_saved, _scrubbed
    with _google_lock:
        if _closed:
            return                    # the latch stays set in memory
        _load()
        if not log_dir().is_dir():
            if not _latched:
                return
            _ensure_dir()
            scrubbed = True
        if scrubbed:
            _scrubbed = SCRUB_MARK
        saved = _latched
        data = {"latched": saved, "latched_at": _latched_at if saved else None}
        if _scrubbed is not None:
            data["scrubbed"] = _scrubbed
        if saved and _checked:
            data["checked"] = _checked
        from service.paths import private_write_bytes
        if saved:
            private_write_bytes(_anchor_path(), json.dumps({"latched_at": _latched_at}).encode())
        private_write_bytes(_google_path(), json.dumps(data).encode())
        if saved:
            _latch_saved = True


def _save_if_pending() -> None:
    if _latched and not _latch_saved:
        _save()


def _blank_earlier_lines() -> None:
    """Right after the latch is first set in this process: save it, then blank the lines
    written before it (the one-time scrub if it has not run, then _clean_later_lines)
    instead of leaving them to the next service start or settings read. The save comes
    first, as in the scrub; if it fails nothing is rewritten here and prune_now retries.
    Takes _lock, then _google_lock; blocking file work, off the event loop; does
    nothing once closed; never raises."""
    try:
        _save_if_pending()
    except Exception as exc:  # noqa: BLE001 - kept in memory; retried at later writes and checks
        log.debug("use log google latch not saved: %s", exc)
        return
    scrub_google_once(retry=True)
    _clean_later_lines()


def _save_in_background() -> None:
    """One "use-log-latch" thread: saves the latch and blanks earlier lines."""
    if _closed:
        return
    threading.Thread(target=_blank_earlier_lines, name="use-log-latch", daemon=True).start()


def note_google_read(conversation: str | None = None) -> None:
    """Data from a Google account is being read, or an account is being linked: set
    the latch, whatever conversation is or is not bound (`conversation` is accepted
    for older callers and not needed). Sets it in memory at once; a background thread
    saves it and blanks the lines written before it (_blank_earlier_lines): safe on the
    event loop, cheap once set, never raises."""
    try:
        if _set_latch():
            _save_in_background()
    except Exception:  # noqa: BLE001 - provenance must never break a read
        pass


def wants_google_note() -> bool:
    """Not latched yet in this process: worth checking a read for Google data.
    Memory only, for callers on the event loop."""
    return not _latched


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, default=str)
    except Exception:  # noqa: BLE001
        return str(value)


def _signs_in_under_harbor(google_workspace: Any, entry: dict) -> bool:
    """Harbor's own helper entry as every build writes it: the helper keeps its sign-ins
    in Harbor's credentials folder (WORKSPACE_MCP_CREDENTIALS_DIR), and no other
    workspace-mcp setting could move them elsewhere (another store, no files at all)."""
    env = entry.get("env") if isinstance(entry.get("env"), dict) else {}
    where = env.get("WORKSPACE_MCP_CREDENTIALS_DIR")
    if not isinstance(where, str) or Path(where).expanduser() != Path(google_workspace.CREDENTIALS_DIR):
        return False
    return not any(str(key).startswith(("WORKSPACE_MCP_", "GOOGLE_MCP_"))
                   for key in env if key != "WORKSPACE_MCP_CREDENTIALS_DIR")


def _helper_in_mcp_json(google_workspace: Any) -> bool:
    """mcp.json sets up the Google tools helper where its sign-in would leave no other
    sign: any server whose command or an argument runs workspace-mcp (a path, or pinned
    with == or @). Harbor's own entry does not count while it keeps the helper's
    sign-ins in Harbor's folder: Harbor writes it without any sign-in ("Update
    settings"), and the folder is a sign on its own."""
    servers = google_workspace._read_file().get("servers")
    for name, entry in (servers.items() if isinstance(servers, dict) else ()):
        if not isinstance(entry, dict):
            continue
        if name == google_workspace.SERVER and _signs_in_under_harbor(google_workspace, entry):
            continue
        args = entry.get("args") if isinstance(entry.get("args"), list) else []
        for word in (entry.get("command"), *args):
            if Path(str(word or "")).name.split("@")[0].split("==")[0] == "workspace-mcp":
                return True
    return False


def _gmail_rows_cached() -> bool:
    """A linked Google account's mail is in Harbor's mail caches (or their saved copy)."""
    email_tools = sys.modules.get("service.tools.email_tools")
    if email_tools is not None:
        return bool(getattr(email_tools, "_external_accounts", None))
    from service.tools import cache_store
    saved = json.loads(cache_store.load("email_sources") or "{}")
    return bool(saved.get("accounts")) if isinstance(saved, dict) else True


def _google_present() -> bool | None:
    """The presence check: a sign that a Google account is or was linked on this Mac.
    gmail.json exists (only a Google sign-in writes it; it outlives "Disconnect &
    erase" while the person's own OAuth client is saved in it), mcp.json sets up the
    Google tools helper, the helper's folder or the Google Tasks folder exists (only a
    linked account creates them; an erase empties them but leaves the folders), Gmail
    rows are in Harbor's mail caches, or Google Tasks or Google Calendar rows are
    stored. Harbor's own mcp.json entry alone is not a sign (_helper_in_mcp_json). None
    when it can't tell. Blocking reads: off the event loop."""
    try:
        from service import gmail_source, google_tasks_source, google_workspace
        if os.path.lexists(gmail_source.CONFIG_PATH):
            return True
        if _helper_in_mcp_json(google_workspace):
            return True
        if (os.path.lexists(google_workspace.CREDENTIALS_DIR.parent)
                or os.path.lexists(google_tasks_source.CACHE_PATH.parent)):
            return True
        if _gmail_rows_cached():
            return True
        if google_tasks_source.has_stored_rows():
            return True
        from service import google_calendar_source
        return google_calendar_source.has_stored_rows()
    except Exception as exc:  # noqa: BLE001 - the caller fails closed for this line
        log.debug("use log google presence check failed: %s", exc)
        return None


def _google_now() -> bool:
    """At write time: keep this line's content out? Sets the latch when the presence
    check finds Google; a check that fails keeps this line out without setting it."""
    if google_latched():
        return True
    present = _google_present()
    if present:
        _set_latch()
        return True
    return present is None


def _call_name(call: Any) -> str:
    if isinstance(call, dict):
        fn = call.get("function") if isinstance(call.get("function"), dict) else call
        if isinstance(fn.get("name"), str):
            return fn["name"]
    return ""


def _shaped(value: Any, pattern: re.Pattern) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _epoch_s(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if _TS_MIN <= value <= _TS_MAX else None


def _marker(item: dict) -> dict:
    """The one line an exchange leaves while latched: no text of any kind. Only names
    of tools the request offered, so a made-up name can't carry text; rebuilding an
    earlier "google" line keeps its names that have a tool name's shape. id, ts,
    conversation, model and endpoint are kept only in the shape Harbor gives them
    (_EXCHANGE_ID and the rules beside it), else null."""
    if item.get("kind") == "google":
        calls = item.get("calls") if isinstance(item.get("calls"), list) else []
    else:
        reply = item.get("reply") if isinstance(item.get("reply"), dict) else {}
        tools = item.get("tools") if isinstance(item.get("tools"), list) else []
        offered = {t for t in tools if isinstance(t, str)}
        calls = [n for n in (_call_name(c) for c in (reply.get("tool_calls") or [])
                             if isinstance(c, dict)) if n and n in offered]
    calls = [n for n in calls if isinstance(n, str) and _TOOL_NAME.fullmatch(n)]
    endpoint = item.get("endpoint")
    return {"v": VERSION, "kind": "google", "id": _shaped(item.get("id"), _EXCHANGE_ID),
            "ts": _epoch_s(item.get("ts")),
            "conversation": _shaped(item.get("conversation"), _CONVERSATION),
            "model": _shaped(item.get("model"), _MODEL),
            "endpoint": endpoint if endpoint == _ENDPOINT else None, "calls": calls}


# ---- Google: the one-time scrub of older lines ----

def _parse(line: str) -> dict | None:
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


def _call_ids(calls: Any) -> dict[str, str]:
    """Call id -> tool name, for the tool calls of one message or reply."""
    return {str(c.get("id")): _call_name(c) for c in (calls if isinstance(calls, list) else [])
            if isinstance(c, dict)}


def _google_trace(rec: dict, calls: dict) -> bool:
    """An older line shows Google was read: a call to or a result of a tool of Harbor's
    own Google tools helper entry (_HELPER_PREFIX), or a Google Tasks or Calendar row id
    in its real shape inside a result of one of Harbor's own row tools (_ROW_TOOLS).
    `calls` maps each earlier exchange's id to its reply's calls, so a followup's
    results are named. Earlier "google" lines were decided by tool name, so they prove
    nothing; ids in a web page, a file or the person's own text prove nothing either."""
    results: list[tuple[str, str]] = []                  # (tool name, result text)
    if rec.get("kind") == "exchange":
        reply = rec.get("reply") if isinstance(rec.get("reply"), dict) else {}
        named = _call_ids(reply.get("tool_calls"))
        calls[str(rec.get("id"))] = dict(named)
        messages = [m for m in (rec.get("messages") if isinstance(rec.get("messages"), list) else [])
                    if isinstance(m, dict)]
        for m in messages:
            named.update(_call_ids(m.get("tool_calls")))
        results = [(str(m.get("name") or named.get(str(m.get("tool_call_id"))) or ""), _text(m.get("content")))
                   for m in messages if m.get("role") == "tool"]
        names = [*named.values(), *(n for n, _ in results)]
    elif rec.get("kind") == "followup":
        named = calls.get(str(rec.get("ref"))) or {}
        found = rec.get("tool_results") if isinstance(rec.get("tool_results"), list) else []
        results = [(str(r.get("tool") or named.get(str(r.get("tool_call_id"))) or ""), _text(r.get("content")))
                   for r in found if isinstance(r, dict)]
        names = [n for n, _ in results]
    else:
        return False
    if any(str(n).lower().startswith(_HELPER_PREFIX) for n in names):
        return True
    return any(_GOOGLE_IDS.search(text) for name, text in results
               if not name.lower().startswith("mcp_") and _ROW_TOOLS.search(name))


def _scrub_file(path: Path) -> int | None:
    """With the latch set, rewrite one day file (a new file, then rename) when anything
    changes: each exchange line and earlier "google" line becomes a "google" line
    rebuilt by _marker; every other line goes, a line that is not a JSON object too;
    blank lines stay. Splits on "\\n" only: a raw U+2028 inside a string is part of its
    line. Returns the bytes written, or None when nothing changed (or closed)."""
    if _closed:                       # callers hold _lock
        return None
    raw = path.read_bytes().decode("utf-8", errors="replace")
    out, changed = [], False
    for line in raw.split("\n"):
        if not line.strip():
            out.append(line)
            continue
        rec = _parse(line)
        if rec is not None and rec.get("kind") in ("exchange", "google"):
            count = json.dumps(_marker(rec), ensure_ascii=False, separators=(",", ":"))
            out.append(count)
            changed = changed or count != line
        else:
            changed = True                         # not a count line: may hold old text
    if not changed:
        return None
    from service.paths import private_write_bytes
    data = "\n".join(out).encode("utf-8")
    private_write_bytes(path, data)
    return len(data)


def _clean_later_lines() -> None:
    """While latched, after the first-run scrub: rewrite (_scrub_file) any day file that
    holds a line other than a count line, such as one a build sharing this data folder
    without the latch appended (an older or downgraded build). Only day files whose
    modification time or size changed since they were last found clean ("checked" in
    google.json) are read, so a start with no changed file reads none. A file that
    can't be read or rewritten is not marked clean, so the next check tries it again;
    the others go on. Blocking file work, off the event loop: prune_now, and once when
    the latch is first set (_blank_earlier_lines); never raises."""
    global _checked
    if not _scrub_done or not google_latched():
        return
    try:
        with _lock:
            if _closed:
                return
            with _google_lock:
                _load()
            clean: dict = {}
            for path in _files():
                try:
                    info = path.stat()
                    mark = [info.st_mtime_ns, info.st_size]
                    if _checked.get(path.name) != mark:
                        written = _scrub_file(path)
                        if written is not None:
                            info = path.stat()
                            # A line appended after the rewrite keeps it unmarked.
                            mark = [info.st_mtime_ns, info.st_size] if info.st_size == written else None
                except OSError as exc:
                    log.debug("use log clean-up of a day file failed: %s", exc)
                    continue
                if mark is not None:
                    clean[path.name] = mark
            if clean != _checked:
                _checked = clean
                _save()
    except Exception as exc:  # noqa: BLE001 - tried again at the next check
        log.debug("use log clean-up skipped: %s", exc)


def _traces_in(files: list[Path]) -> tuple[bool, bool]:
    """(a Google trace in any older line, a day file could not be read)."""
    failed = False
    calls: dict = {}
    for path in files:                            # oldest first: a followup follows its exchange
        try:
            raw = path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            failed = True
            continue
        for line in raw.split("\n"):
            rec = _parse(line) if line.strip() else None
            if rec is not None and _google_trace(rec, calls):
                return True, failed
    return False, failed


def scrub_google_once(*, retry: bool = False) -> None:
    """Once per log folder (SCRUB_MARK): with the latch set, replace what older lines
    kept; without it, change nothing and only save the mark. Safe to run again or
    after an interruption; never creates the folder; never raises. Blocking file
    work: the writer tries it once per process before its first write; prune_now
    (service start, the settings read and switch, all off the event loop) and the
    latch being first set (_blank_earlier_lines) retry an unfinished one."""
    global _scrub_tried, _scrub_done
    if _scrub_done or (_scrub_tried and not retry):
        return
    try:
        with _lock:
            if _closed or _scrub_done or (_scrub_tried and not retry):
                return
            _scrub_tried = True
            if not log_dir().is_dir():
                _scrub_done = True                # nothing was ever written
                return
            with _google_lock:
                _load()
                if _scrubbed == SCRUB_MARK:
                    _scrub_done = True
                    return
            files = _files()
            if not google_latched():
                trace, unread = _traces_in(files)
                if not trace:
                    if unread:
                        return                    # an unread file may hold a trace: try again later
                    present = _google_present()
                    if present is None:
                        return
                    if not present:
                        _save(scrubbed=True)      # no latch: no line changes
                        _scrub_done = True
                        return
                _set_latch()
            # Both copies of the latch before any file changes: a rewrite removes the
            # trace that decided it, so a quit after it must not lose the latch. A
            # failed save raises here, and nothing is rewritten until a later try.
            _save_if_pending()
            failed = False
            for path in files:
                try:
                    _scrub_file(path)
                except OSError as exc:
                    failed = True
                    log.debug("use log scrub of a day file failed: %s", exc)
            if failed:
                return                            # the mark waits for every file
            _save(scrubbed=True)
            _scrub_done = True
    except Exception as exc:  # noqa: BLE001 - retried at the next check
        log.debug("use log google scrub skipped: %s", exc)


# ---- capture ----

def _clip(value: Any, depth: int = 0) -> Any:
    """A deep copy that cannot be changed by the caller later; images and
    giant strings are shortened. Raises nothing the caller must handle."""
    if depth > 12:
        return "[too deep]"
    if isinstance(value, str):
        if value.startswith("data:") and ";base64," in value[:80]:
            return "[image omitted]"
        if len(value) > MAX_STRING:
            return value[:MAX_STRING] + f"...[cut, {len(value) - MAX_STRING} more characters]"
        return value
    if isinstance(value, dict):
        return {str(k): _clip(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip(v, depth + 1) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def _tool_names(tools: Any) -> list[str]:
    names = []
    for tool in tools or []:
        if isinstance(tool, dict):
            fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
            if isinstance(fn.get("name"), str):
                names.append(fn["name"])
    return names


def recordable(client: Any) -> bool:
    """A managed local engine, inside an Ask conversation, with the switch on.

    Callers have already established that no cloud masker applies; a user's
    loopback provider app is unmanaged (and named local_provider) and is refused here."""
    if getattr(client, "managed", False) is not True:
        return False
    if getattr(client, "endpoint_name", "local") == "local_provider":
        return False
    if not enabled():
        return False
    from service.safety import cloud_mask
    return bool(cloud_mask.current_conversation())


class Pending:
    """A request that has been sent; `finish` records it once the reply is complete."""
    __slots__ = ("_head",)

    def __init__(self, head: dict):
        self._head = head

    def finish(self, message: Any) -> None:
        try:
            if not isinstance(message, dict):
                return
            head = self._head
            head["reply"] = _clip({"content": message.get("content"),
                                   "tool_calls": message.get("tool_calls") or None})
            _enqueue({"kind": "exchange", **head})
        except Exception:  # noqa: BLE001 - recording must never touch the Ask
            pass


def start(client: Any, model: str, messages: Any, kwargs: dict) -> Pending | None:
    try:
        if not recordable(client):
            return None
        from service.safety import cloud_mask
        return Pending({
            "v": VERSION, "id": uuid.uuid4().hex[:12], "ts": round(time.time(), 3),
            "conversation": cloud_mask.current_conversation(), "model": str(model),
            "endpoint": str(getattr(client, "endpoint_name", "local")),
            "messages": _clip(messages), "tools": _tool_names(kwargs.get("tools"))})
    except Exception:  # noqa: BLE001
        return None


def note_user_message(conversation: str | None, text: Any) -> None:
    """The user's next message in a conversation: links to its last exchange. Nothing
    while latched (the writer checks again when it writes)."""
    try:
        if (conversation and isinstance(text, str) and text.strip() and not _latched
                and enabled()):
            _enqueue({"kind": "user", "conversation": str(conversation),
                      "ts": round(time.time(), 3), "text": _clip(text)})
    except Exception:  # noqa: BLE001
        pass


def _enqueue(item: dict) -> None:
    global _thread
    if _closed or not enabled():
        return
    with _start_lock:
        if _closed:
            return
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, name="use-log", daemon=True)
            _thread.start()
    try:
        _queue.put_nowait((_epoch, item))
    except queue.Full:
        pass                                             # drop on overflow


def flush(timeout: float = 5.0) -> bool:
    """Wait until queued lines are written (tests, and a clean shutdown)."""
    end = time.monotonic() + timeout
    while _queue.unfinished_tasks and time.monotonic() < end:
        time.sleep(0.005)
    return not _queue.unfinished_tasks


def close(timeout: float = 30.0) -> bool:
    """Stop all file work of this module for the rest of the process (the test run's
    teardown, before its home folder is deleted). Waits, up to `timeout`, for work in
    progress (a write, prune, scrub or latch save), then no thread of this module
    touches the log folder or the anchor again. Lines still queued are dropped, not
    written. False when a lock could not be taken in time (closed all the same).
    Idempotent; never raises."""
    global _closed
    # Set first, then wait: each path checks it under its lock, so taking both locks
    # once means work begun before is done. Set later, the writer could win the
    # lock back and write more queued lines first.
    _closed = True
    got_files = got_google = False
    try:
        end = time.monotonic() + max(timeout, 0.0)
        got_files = _lock.acquire(timeout=max(end - time.monotonic(), 0.0))
        if got_files:
            got_google = _google_lock.acquire(timeout=max(end - time.monotonic(), 0.0))
        return got_files and got_google
    except Exception:  # noqa: BLE001 - teardown must go on
        return False
    finally:
        if got_google:
            _google_lock.release()
        if got_files:
            _lock.release()


# ---- writer thread ----

def _is_error(content: Any) -> bool:
    text = content.lstrip()[:200].lower() if isinstance(content, str) else ""
    return text.startswith(("error", "{\"error\"", "{'error'", "failed", "tool error", "denied"))


def _tool_followup(prev: dict, messages: list) -> list[dict]:
    wanted = {c.get("id") for c in (prev.get("calls") or []) if isinstance(c, dict)}
    out = []
    for m in messages if isinstance(messages, list) else []:
        if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id") in wanted:
            content = m.get("content")
            text = content if isinstance(content, str) else json.dumps(content, default=str)
            out.append({"tool_call_id": m["tool_call_id"], "content": text[:MAX_TOOL_RESULT],
                        "error": _is_error(text)})
    return out


def _scrub_embedded_json(value: Any, depth: int = 0) -> Any:
    """Tool-call arguments and tool results are JSON inside a string, so a field named
    "password" or "api_key" there is invisible to scrub_obj's key check. Parse such strings,
    scrub them as data, and write them back as JSON (unparsable text is left to scrub)."""
    from service.safety.redaction import scrub_obj
    if depth > 12:
        return value
    if isinstance(value, str):
        head = value.lstrip()[:1]
        if head in ("{", "["):
            try:
                parsed = json.loads(value)
            except ValueError:
                return value
            if isinstance(parsed, (dict, list)):
                cleaned = scrub_obj(_scrub_embedded_json(parsed, depth + 1))
                # Unchanged text is kept byte for byte.
                return value if cleaned == parsed else json.dumps(cleaned, ensure_ascii=False)
        return value
    if isinstance(value, dict):
        return {k: _scrub_embedded_json(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_embedded_json(v, depth + 1) for v in value]
    return value


def _write_line(record: dict) -> None:
    from service.safety.redaction import scrub_obj
    line = json.dumps(scrub_obj(_scrub_embedded_json(record)), ensure_ascii=False,
                      separators=(",", ":")) + "\n"
    now = time.time()
    with _lock:
        if _closed:
            return
        if record.get("kind") != "google" and google_latched():
            return                                       # latched: count lines only
        directory = _ensure_dir()
        if not _google_path().exists():
            _save(scrubbed=_scrub_done)                  # a scrubbed folder stays scrubbed
        if now - _last_prune >= PRUNE_EVERY_S:
            _prune(now)
        if _bytes()[0] + len(line.encode()) > MAX_BYTES:
            return                                       # still over the cap: drop this line
        from service.paths import private_append_text
        private_append_text(directory / f"use-{datetime.fromtimestamp(now):%Y-%m-%d}.jsonl", line)


def _handle(item: dict) -> None:
    if _closed:                       # _worker holds _lock
        return
    scrub_google_once()        # first: it can set the latch from an older line (_lock is reentrant)
    conv = item.get("conversation")
    was_latched = _latched
    if _google_now():
        _last.clear()                                    # no followup line from now on
        if not was_latched and _latched:
            _blank_earlier_lines()                       # the presence check just set it: saves it too
        else:
            try:
                _save_if_pending()
            except Exception as exc:  # noqa: BLE001 - still set in memory; retried next write
                log.debug("use log google latch not saved: %s", exc)
        if item["kind"] != "user":
            _write_line(_marker(item))
        return
    if item["kind"] == "user":
        prev = _last.get(conv)
        if prev:
            _write_line({"v": VERSION, "kind": "followup", "ref": prev["id"], "ts": item["ts"],
                         "conversation": conv, "user_message": item["text"]})
        return
    prev = _last.get(conv)
    if prev and prev.get("calls"):
        results = _tool_followup(prev, item.get("messages"))
        if results:
            _write_line({"v": VERSION, "kind": "followup", "ref": prev["id"], "ts": item["ts"],
                         "conversation": conv, "tool_results": results})
    _write_line(item)
    reply = item.get("reply") or {}
    _last[conv] = {"id": item["id"], "calls": reply.get("tool_calls") or []}
    _last.move_to_end(conv)
    while len(_last) > MAX_CONVERSATIONS:
        _last.popitem(last=False)


def _worker() -> None:
    while True:
        epoch, item = _queue.get()
        try:
            with _lock:
                if not _closed and enabled() and epoch == _epoch:
                    _handle(item)
        except Exception as exc:  # noqa: BLE001 - never raise, never stop the writer
            log.debug("use log write skipped: %s", exc)
        finally:
            _queue.task_done()
