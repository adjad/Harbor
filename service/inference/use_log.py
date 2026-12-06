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
- Never a model call made while a tool runs (a long email's digest, reading an
  attachment or a picture, Study's model): service.tools.registry.run_tool runs
  every tool inside inside_tool(), and start() records nothing there.
- Only complete replies. A request that fails or is cancelled records nothing.

Files (service.paths.MOE_DIR / "use-log", folder 0700, files 0600)
- ``use-YYYY-MM-DD.jsonl``, one file per local day, one JSON object per line.
- Total size is capped at MAX_BYTES (200 MB) and age at MAX_AGE_DAYS (90 days);
  the oldest files go first. Checked at service start, when the setting is read or
  switched (on or off), and on write at most every PRUNE_EVERY_S, so old days go
  even while nothing new is recorded.
- ``google.json``: the ids of conversations that read from Google, and two numbers
  (below). No content.
- Excluded from Time Machine once, when the folder is created (``tmutil
  addexclusion``, best effort). It is not under an iCloud-synced folder.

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

A followup is a second line that points at the exchange by id; lines are never
rewritten (except once, by the scrub below). Tool results are read from the next
request of the same conversation (it carries them); the next user message is
noted by the Ask runner.

Nothing read from Google is kept (Google's Limited Use rules)
- Provenance is noted where Google data is read, not guessed from tool names when
  a line is written: note_google_read() marks the Ask conversation bound at that
  moment (cloud_mask.current_conversation), whether the log is on or off and
  whichever model answers (local, cloud or a remote node). The mark is kept in
  memory at once and in google.json (created if needed). The read points:
  Harbor's Gmail rows read back out of the mail caches (email_tools' parsers and
  snapshots, only when a row of a linked Google account is among them), Gmail
  searches, sent mail and attachments (gmail_source), Google Tasks rows
  (google_tasks_source.rows), text kept from a Gmail attachment
  (attachment_store), and Study pages imported from Google Drive (study.store).
- After every tool, note_tool_result() adds what provenance cannot see: any tool of
  the Google tools helper (workspace-mcp, found by its MCP server or by a known
  Workspace tool name; only ``mcp_`` tools, never Harbor's own), a result holding
  a Google Tasks or Calendar row id (``gtask:``, ``gcal:``), a result that quotes a
  marked conversation's id (past-chat search), the calendar tools while Google
  Calendar rows are stored (Google events sit in the same store as Apple ones,
  without a per-read source), and the tools that serve what Harbor derived earlier
  and stored without its source (the day plan, patterns, knowledge) while a Google
  account is linked.
- A marked conversation is never written again except one "google" line per
  exchange: its time, ids, model and the names of the tools its reply called. No
  request, answer, argument or result, and no followup line: later requests replay
  earlier answers. The mark is in memory before the next request is sent, and the
  writer checks it when it writes, so the turn that read Google is covered too.
- A conversation whose chat began before this rule (google.json "since": when this
  build first wrote google.json) is treated as marked: it may have read Google
  before anything was noted.
- Unmarked conversations are logged exactly as before, with one exception: while a
  Google account is linked, the behavior engine's profile card in the system prompt
  (learned from mail and calendar rows, Google's among them, stored without their
  source) is replaced by PROFILE_KEPT_OUT.
- Older lines (v = 1 from before this rule, v = 2 from its first version) are
  scrubbed once (scrub_google_once, SCRUB_MARK; run by prune_now at service start,
  on the settings read and switch, always off the event loop, and before the first
  write). They carry no provenance, so it is decided by name: from the first line of
  a conversation that called or read any mail, calendar, reminder, task, day,
  brief, pattern, recall, past-chat, attachment, Study, knowledge or Google tool, or
  held a ``gtask:``/``gcal:`` id, every exchange becomes a "google" line and every
  followup goes. Lines that are not JSON objects are dropped. Blank lines stay.

Limits
- A read made outside the conversation's context (a bare thread, a background job)
  marks nothing; what it produced is covered only when it reaches a conversation
  through one of the points above.
- The scrub cannot tell an old conversation that read Google while the log was off
  or on a cloud model and was later continued locally; those earlier answers stay
  in its older lines. It rewrites the day files in place (a new file, then
  rename); the old blocks are not overwritten on the disk.
- At most MAX_GOOGLE_CONVS marks are kept; the oldest go first.
- What the behavior engine learned while a Google account was linked can stay in its
  profile card after the account is disconnected; the card is kept again then.

Recording never slows or breaks an Ask: a bounded queue (drops when full), one
daemon writer thread, and every error swallowed. Turning the setting off stops
writes at once, including lines already queued.
"""
from __future__ import annotations

import json
import logging
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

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

# ---- Google: state ----

GOOGLE_FILE = "google.json"           # in log_dir(): conversation ids, "since" and the scrub mark
SCRUB_MARK = 2                        # 1 was the first version's name-based scrub
MAX_GOOGLE_CONVS = 20_000
_google_lock = threading.RLock()      # guards _google and google.json; never takes _lock
_google: dict | None = None           # loaded state; None = not read yet
_SINCE_DEFAULT = time.time()          # this process's start: "since" until one is saved
_scrub_done = False
_new_convs: "OrderedDict[str, None]" = OrderedDict()   # checked: began after "since"
_in_tool: ContextVar[bool] = ContextVar("harbor_use_log_in_tool", default=False)

# Google Tasks and Google Calendar row ids (google_tasks_source, google_calendar_source.PREFIX).
_GOOGLE_IDS = re.compile(r"\bgtask:|\bgcal:")
# A Google tools helper tool registered under any server name.
_GOOGLE_NAME = re.compile(r"google|gmail|gdrive|gcal|workspace", re.I)
# workspace-mcp's tool names (google_workspace.TRUSTED_READ_ONLY plus its writers).
_WORKSPACE_TOOLS = frozenset({
    "search_gmail_messages", "get_gmail_message_content", "get_gmail_messages_content_batch",
    "get_gmail_thread_content", "get_gmail_threads_content_batch", "list_gmail_labels",
    "send_gmail_message", "draft_gmail_message", "modify_gmail_message_labels",
    "manage_gmail_label", "list_calendars", "get_events", "create_event", "modify_event",
    "delete_event", "query_freebusy", "search_drive_files", "list_drive_items",
    "get_drive_file_content", "get_drive_file_download_url", "create_drive_file",
    "get_doc_content", "search_docs", "list_docs_in_folder", "create_doc", "modify_doc_text",
    "read_sheet_values", "list_spreadsheets", "get_spreadsheet_info", "modify_sheet_values",
    "create_spreadsheet", "get_presentation", "create_presentation", "get_form",
    "get_messages", "search_messages", "list_spaces", "send_message",
    "list_tasks", "get_task", "list_task_lists", "create_task", "update_task", "delete_task",
    "list_contacts", "get_contact", "search_contacts", "start_google_auth",
})
# Harbor tools that read the calendar store, where Google Calendar rows sit beside
# Apple's with no source noted per read: Google's while Google Calendar rows are stored.
_CALENDAR_READERS = frozenset({
    "get_upcoming", "get_past_events", "find_free_time", "plan_meeting",
    "commit_private_meeting", "add_calendar_event", "update_event", "cancel_event",
    "daily_brief", "get_my_day_plan", "collect_task_evidence",
})
# Harbor tools that serve what was derived earlier from mail, calendar and tasks and
# stored without its source (the day plan, behavior patterns, personal knowledge):
# Google's while a Google account is linked.
_DERIVED_READERS = frozenset({
    "get_my_day_plan", "predict_my_day", "my_patterns", "describe_me", "correct_pattern",
    "read_knowledge",
})
# A conversation id quoted in a result (memory.store: 12 hex; some routes: 32 hex).
_CONV_ID = re.compile(r"(?<![0-9a-f])[0-9a-f]{12}(?:[0-9a-f]{20})?(?![0-9a-f])")
# The scrub's net for older lines, which carry no provenance.
_SCRUB_NAME = re.compile(
    r"google|gmail|gdrive|gcal|workspace|mail|inbox|calendar|event|meeting|remind|task|"
    r"agenda|upcoming|free_time|brief|day_plan|my_day|recent_activity|pattern|describe_me|"
    r"recall|conversation|triage|subscription|attachment|schedul|study|knowledge", re.I)
_PLACEHOLDER = "[not kept:"           # the first version's markers, in v = 2 lines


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


def usage() -> dict:
    sizes = []
    for p in _files():
        try:
            sizes.append(p.stat().st_size)
        except OSError:
            pass
    return {"bytes": sum(sizes), "files": len(sizes)}


def delete_all() -> int:
    """Delete every recorded file and forget pending lines; returns the bytes freed.
    google.json stays: it holds no content, only the ids of conversations that read
    from Google, so their later turns still keep nothing."""
    global _epoch
    freed = 0
    with _lock:
        _epoch += 1
        _last.clear()
        for p in _files():
            try:
                size = p.stat().st_size
                p.unlink()
                freed += size
            except OSError:
                pass
    return freed


def _exclude_from_backup(path: Path) -> None:
    try:
        subprocess.run(["/usr/bin/tmutil", "addexclusion", str(path)], timeout=5,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False)
    except Exception:  # noqa: BLE001 - not on macOS, no permission, timed out: skip
        pass


def _ensure_dir() -> Path:
    global _dir_ready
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
    the setting read or switched), and run the one-time scrub. Blocking file work:
    call it off the event loop. Never creates the folder; never raises."""
    try:
        with _lock:
            _prune(time.time())
    except Exception as exc:  # noqa: BLE001 - a failed prune is retried on the next check
        log.debug("use log prune skipped: %s", exc)
    scrub_google_once()


# ---- Google: which conversations read it ----

def _google_path() -> Path:
    return log_dir() / GOOGLE_FILE


def _read_google_file() -> dict:
    try:
        data = json.loads(_google_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _state() -> dict:
    """The loaded google.json (call with _google_lock held)."""
    global _google
    if _google is None:
        data = _read_google_file()
        raw = data.get("conversations")
        convs = [str(c) for c in raw if isinstance(c, str) and c] if isinstance(raw, list) else []
        convs = list(dict.fromkeys(convs))[-MAX_GOOGLE_CONVS:]
        since = data.get("since")
        good = (isinstance(since, (int, float)) and not isinstance(since, bool)
                and math.isfinite(since) and since > 0)
        _google = {"order": convs, "set": set(convs),
                   "since": float(since) if good else _SINCE_DEFAULT,
                   "scrubbed": data.get("scrubbed")}
    return _google


def _save_google_state(*, create: bool = False, scrubbed: bool = False) -> None:
    """Write google.json. Only a Google read or the writer (`create`) may create the
    folder; a new folder holds no older lines, so it is marked scrubbed."""
    with _google_lock:
        st = _state()
        if not log_dir().is_dir():
            if not create:
                return
            _ensure_dir()
            st["scrubbed"] = SCRUB_MARK
        if scrubbed:
            st["scrubbed"] = SCRUB_MARK
        data = {"conversations": st["order"], "since": st["since"]}
        if st.get("scrubbed") is not None:
            data["scrubbed"] = st["scrubbed"]
        from service.paths import private_write_bytes
        private_write_bytes(_google_path(), json.dumps(data).encode())


def is_marked(conv: Any) -> bool:
    """Whether a conversation has read from Google."""
    if not conv:
        return False
    with _google_lock:
        return str(conv) in _state()["set"]


def _mark(conv: Any, *, save: bool = True) -> None:
    if not conv:
        return
    conv = str(conv)
    with _google_lock:
        st = _state()
        if conv in st["set"]:
            return
        st["set"].add(conv)
        st["order"].append(conv)
        while len(st["order"]) > MAX_GOOGLE_CONVS:
            st["set"].discard(st["order"].pop(0))
        if save:
            try:
                _save_google_state(create=True)
            except Exception as exc:  # noqa: BLE001 - still marked in memory for this run
                log.debug("use log google mark not saved: %s", exc)


def _current() -> str | None:
    from service.safety import cloud_mask
    return cloud_mask.current_conversation()


def note_google_read(conversation: str | None = None) -> None:
    """Data read from Google's APIs is entering the conversation bound now (or the one
    given): mark it. Works with the log on or off and on any model route; cheap once
    marked; thread-safe; never raises."""
    try:
        _mark(conversation or _current())
    except Exception:  # noqa: BLE001 - provenance must never break a read
        pass


def wants_google_note() -> bool:
    """A conversation is bound and not marked yet: worth checking rows for Google's."""
    try:
        conv = _current()
        return bool(conv) and not is_marked(conv)
    except Exception:  # noqa: BLE001 - can't tell: let the caller check
        return True


@contextmanager
def inside_tool() -> Iterator[None]:
    """Around a tool's execution: model calls made inside it are never recorded.
    asyncio.to_thread and tasks copy the context; a bare thread has no conversation."""
    token = _in_tool.set(True)
    try:
        yield
    finally:
        _in_tool.reset(token)


def _google_mcp_prefixes() -> set[str]:
    """The tool-name prefix of every running MCP server that is the Google helper."""
    prefixes = {"mcp_google_workspace_"}
    try:
        mcp = sys.modules.get("service.mcp")
        if mcp is not None:
            for name, server in list(mcp.manager.servers.items()):
                config = getattr(server, "config", None) or {}
                args = config.get("args") if isinstance(config.get("args"), list) else []
                blob = " ".join([str(name), str(config.get("command") or ""), *map(str, args)])
                if re.search(r"google|gmail|workspace[-_]mcp", blob, re.I):
                    prefixes.add(mcp._local_name(f"mcp_{name}_"))
    except Exception:  # noqa: BLE001 - the name checks below still apply
        pass
    return prefixes


def _workspace_tools() -> frozenset[str]:
    gw = sys.modules.get("service.google_workspace")
    extra = getattr(gw, "TRUSTED_READ_ONLY", None) if gw is not None else None
    return _WORKSPACE_TOOLS | frozenset(str(n).lower() for n in (extra or ()))


def is_google_helper_tool(name: Any) -> bool:
    """A tool of the Google tools helper (workspace-mcp). Only MCP tools (``mcp_``):
    Harbor's own tools never match."""
    name = str(name or "").strip().lower()
    if not name.startswith("mcp_"):
        return False
    if _GOOGLE_NAME.search(name[4:]) or any(name.startswith(p) for p in _google_mcp_prefixes()):
        return True
    return any(name.endswith("_" + tool) for tool in _workspace_tools())


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, default=str)
    except Exception:  # noqa: BLE001
        return str(value)


def _google_linked() -> bool:
    """A Google account is linked to Harbor now (gmail.json names one, or the mail
    reader holds one). Read fresh every time. Unreadable means linked."""
    try:
        email_tools = sys.modules.get("service.tools.email_tools")
        if email_tools is not None and getattr(email_tools, "_external_accounts", None):
            return True
        from service import gmail_source
        return bool(gmail_source.named_accounts())
    except Exception:  # noqa: BLE001 - fail closed
        return True


def _google_calendar_stored() -> bool:
    try:
        from service import google_calendar_source
        return google_calendar_source.has_stored_rows()
    except Exception:  # noqa: BLE001 - fail closed
        return True


def _cites_marked(text: str) -> bool:
    with _google_lock:
        marked = _state()["set"]
        if not marked:
            return False
        return any(m.group(0) in marked for m in _CONV_ID.finditer(text[:400_000]))


def note_tool_result(name: Any, result: Any) -> None:
    """After a tool ran in a conversation (registry.run_tool): mark the conversation
    when the result is Google's by what provenance at the read point cannot see.
    Never raises."""
    try:
        conv = _current()
        if not conv or is_marked(conv):
            return
        name = str(name or "").strip()
        text = _text(result)
        if (is_google_helper_tool(name) or _GOOGLE_IDS.search(text) or _cites_marked(text)
                or (name in _CALENDAR_READERS and _google_calendar_stored())
                or (name in _DERIVED_READERS and _google_linked())):
            _mark(conv)
    except Exception as exc:  # noqa: BLE001
        log.debug("use log tool check skipped: %s", exc)


def _session_created(conv: str) -> float | None:
    """When the chat began (service.memory.store), None for an id it does not hold.
    Raises when the store cannot be read (the caller fails closed)."""
    from service.memory.store import store
    row = store.get_session(conv)
    value = row.get("created_at") if row else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _began_before_rule(conv: str) -> bool:
    """Whether the chat began before this rule existed (it may have read Google
    unnoted). Fails closed."""
    if conv in _new_convs:
        return False
    try:
        created = _session_created(conv)
        with _google_lock:
            since = _state()["since"]
    except Exception:  # noqa: BLE001
        return True
    if created is not None and created < since:
        return True
    _new_convs[conv] = None
    while len(_new_convs) > 1024:
        _new_convs.popitem(last=False)
    return False


def _call_name(call: Any) -> str:
    if isinstance(call, dict):
        fn = call.get("function") if isinstance(call.get("function"), dict) else call
        if isinstance(fn.get("name"), str):
            return fn["name"]
    return ""


def _helper_result_in(messages: Any) -> bool:
    """Second layer at write time: a request holding a Google helper tool's result or
    a Google Tasks/Calendar row id in a tool result."""
    names: dict[Any, str] = {}
    for m in messages if isinstance(messages, list) else []:
        if not isinstance(m, dict):
            continue
        for call in m.get("tool_calls") or []:
            if isinstance(call, dict):
                names[call.get("id")] = _call_name(call)
        if m.get("role") == "tool":
            name = m.get("name") or names.get(m.get("tool_call_id"), "")
            if is_google_helper_tool(name) or _GOOGLE_IDS.search(_text(m.get("content"))):
                return True
    return False


def _google_conversation(conv: Any, item: dict) -> bool:
    """Whether the writer must keep this exchange's content out (marking it if so)."""
    if not conv:
        return False
    if is_marked(conv):
        return True
    if _began_before_rule(str(conv)) or _helper_result_in(item.get("messages")):
        _mark(conv)
        return True
    return False


PROFILE_KEPT_OUT = "[not kept: what Harbor learned from your activity may come from Google]"


def _without_profile_card(item: dict) -> dict:
    """The behavior engine's profile card (memory.prompt_blocks.profile_block) rides in
    every Ask system prompt and is learned from mail and calendar rows, Google's among
    them, stored without their source. While a Google account is linked it is not kept:
    the card's text is replaced (all of the message after its header when the exact
    card can't be found). Everything else of the line is as before."""
    try:
        from service.memory.prompt_blocks import PROFILE_HEADER
    except Exception:  # noqa: BLE001 - no profile block in this build
        return item
    messages = item.get("messages")
    if not isinstance(messages, list) or not any(
            isinstance(m, dict) and isinstance(m.get("content"), str) and PROFILE_HEADER in m["content"]
            for m in messages):
        return item
    if not _google_linked():
        return item
    card = ""
    try:
        runtime = sys.modules.get("service.assistant.behavior_runtime")
        card = (runtime.profile_card() if runtime is not None else "").strip()
    except Exception:  # noqa: BLE001
        card = ""
    out = []
    for m in messages:
        text = m.get("content") if isinstance(m, dict) else None
        if isinstance(text, str) and PROFILE_HEADER in text:
            if card and PROFILE_HEADER + card in text:
                text = text.replace(PROFILE_HEADER + card, PROFILE_HEADER + PROFILE_KEPT_OUT)
            else:
                text = text[:text.index(PROFILE_HEADER)] + PROFILE_HEADER + PROFILE_KEPT_OUT
            m = {**m, "content": text}
        out.append(m)
    return {**item, "messages": out}


def _marker(item: dict) -> dict:
    """The one line a marked conversation's exchange leaves: no text of any kind."""
    reply = item.get("reply") if isinstance(item.get("reply"), dict) else {}
    offered = set(item.get("tools") or []) if isinstance(item.get("tools"), list) else set()
    calls = [n for n in (_call_name(c) for c in (reply.get("tool_calls") or [])
                         if isinstance(c, dict)) if n and n in offered]
    return {"v": VERSION, "kind": "google", "id": item.get("id"), "ts": item.get("ts"),
            "conversation": item.get("conversation"), "model": item.get("model"),
            "endpoint": item.get("endpoint"), "calls": calls}


# ---- Google: the one-time scrub of older lines ----

def _scrub_names(names: Any) -> bool:
    return any(_SCRUB_NAME.search(n) or is_google_helper_tool(n) for n in names if n)


def _old_line_reads_google(rec: dict, exchange_calls: dict) -> bool:
    if _PLACEHOLDER in _text(rec):
        return True
    if rec.get("kind") == "exchange":
        reply = rec.get("reply") if isinstance(rec.get("reply"), dict) else {}
        calls = [c for c in (reply.get("tool_calls") or []) if isinstance(c, dict)]
        exchange_calls[rec.get("id")] = [_call_name(c) for c in calls]
        names = [_call_name(c) for c in calls]
        tool_text = []
        for m in rec.get("messages") if isinstance(rec.get("messages"), list) else []:
            if isinstance(m, dict):
                names += [_call_name(c) for c in (m.get("tool_calls") or []) if isinstance(c, dict)]
                if m.get("role") == "tool":
                    names.append(str(m.get("name") or ""))
                    tool_text.append(_text(m.get("content")))
        return _scrub_names(names) or any(_GOOGLE_IDS.search(t) for t in tool_text)
    if rec.get("kind") == "followup":
        results = rec.get("tool_results") if isinstance(rec.get("tool_results"), list) else []
        names = list(exchange_calls.get(rec.get("ref")) or []) if results else []
        names += [str(r.get("tool") or "") for r in results if isinstance(r, dict)]
        return _scrub_names(names) or any(_GOOGLE_IDS.search(_text(r)) for r in results)
    return False


def _scrub_file(path: Path, exchange_calls: dict) -> bool:
    """Rewrite one day file's older lines; True when it changed. Splits on "\\n" only:
    a raw U+2028 inside a string is part of its line."""
    raw = path.read_bytes().decode("utf-8", errors="replace")
    out, changed = [], False
    for line in raw.split("\n"):
        if not line.strip():
            out.append(line)
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
        if not isinstance(rec, dict):
            changed = True                         # not ours to keep: may hold old text
            continue
        conv = rec.get("conversation")
        if rec.get("kind") == "google":
            _mark(conv, save=False)
            out.append(line)
            continue
        if rec.get("v") not in (1, 2):
            out.append(line)
            continue
        if is_marked(conv) or _old_line_reads_google(rec, exchange_calls):
            _mark(conv, save=False)
            changed = True
            if rec.get("kind") == "exchange":
                out.append(json.dumps(_marker(rec), ensure_ascii=False, separators=(",", ":")))
            continue
        out.append(line)
    if changed:
        from service.paths import private_write_bytes
        private_write_bytes(path, "\n".join(out).encode("utf-8"))
    return changed


def scrub_google_once() -> None:
    """Once per log folder (SCRUB_MARK): replace what older lines kept from Google.
    Idempotent, never creates the folder, never raises. Blocking file work: run by
    prune_now (service start, the settings read and switch, all off the event loop)
    and by the writer thread before its first write."""
    global _scrub_done
    if _scrub_done:
        return
    try:
        with _lock:
            if _scrub_done:
                return
            if not log_dir().is_dir():
                _scrub_done = True                # nothing was ever written
                return
            with _google_lock:
                done = _state().get("scrubbed") == SCRUB_MARK
            if not done:
                exchange_calls: dict = {}
                for path in _files():             # oldest first: a conversation spans days
                    _scrub_file(path, exchange_calls)
            _save_google_state(scrubbed=True)     # also saves "since" and new marks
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
        if _in_tool.get():                  # a model call made by a tool: never recorded
            return None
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
    """The user's next message in a conversation: links to its last exchange."""
    try:
        if conversation and isinstance(text, str) and text.strip() and enabled():
            _enqueue({"kind": "user", "conversation": str(conversation),
                      "ts": round(time.time(), 3), "text": _clip(text)})
    except Exception:  # noqa: BLE001
        pass


def _enqueue(item: dict) -> None:
    global _thread
    if not enabled():
        return
    with _start_lock:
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
        scrub_google_once()                              # before anything new is appended
        directory = _ensure_dir()
        if not _google_path().exists():
            _save_google_state(scrubbed=_scrub_done)     # keep "since" from the first write
        if now - _last_prune >= PRUNE_EVERY_S:
            _prune(now)
        if usage()["bytes"] + len(line.encode()) > MAX_BYTES:
            return                                       # still over the cap: drop this line
        from service.paths import private_append_text
        private_append_text(directory / f"use-{datetime.fromtimestamp(now):%Y-%m-%d}.jsonl", line)


def _handle(item: dict) -> None:
    conv = item.get("conversation")
    if item["kind"] == "user":
        if is_marked(conv):
            _last.pop(conv, None)
            return
        prev = _last.get(conv)
        if prev:
            _write_line({"v": VERSION, "kind": "followup", "ref": prev["id"], "ts": item["ts"],
                         "conversation": conv, "user_message": item["text"]})
        return
    if _google_conversation(conv, item):
        _last.pop(conv, None)
        _write_line(_marker(item))
        return
    item = _without_profile_card(item)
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
                if enabled() and epoch == _epoch:
                    _handle(item)
        except Exception as exc:  # noqa: BLE001 - never raise, never stop the writer
            log.debug("use log write skipped: %s", exc)
        finally:
            _queue.task_done()
