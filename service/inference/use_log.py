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
- ``google.json``: the Google latch (below) and the scrub mark. No content.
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

Nothing read from Google is kept (Google's Limited Use rules): the Google latch
- Google data does not stay where it was read: it reaches later prompts through
  saved chats, the Brief, prompts the app fills in, facts and notes learned from
  mail, the day plan and the profile card. So the rule is per install, not per
  conversation: once a Google account has been linked on this install, the log
  keeps no content at all, from any conversation.
- The latch is set (note_google_read, _set_latch) when a Google account is linked
  (gmail_source, before its first fetch); at every read point of Google data
  (Gmail rows out of the mail caches, Gmail searches, sent mail and attachments,
  Google Tasks rows, Google Calendar rows, text kept from a Gmail attachment, Study
  pages from Google Drive), whatever conversation is or is not bound; when a tool
  result is a Google tools helper's (workspace-mcp) or holds a Google Tasks or
  Calendar row id (note_tool_result); and by a presence check at service start
  and at every write until it is set: an account named in gmail.json, the Google
  tools helper set up, Gmail rows in the mail caches, Google Tasks or Google
  Calendar rows stored. A presence check that fails keeps that one line's content
  out without setting the latch.
- Harbor never clears it: not by disconnecting or "Disconnect & erase", not by
  deleting the log's history, not by switching the log off and on. It is in
  memory at once and saved in google.json from a background thread (retried at
  later writes and checks). A google.json that exists but can't be read or parsed
  counts as set. Erasing Harbor's data folder (or this log folder) is the only way
  to clear it; the presence check sets it again while an account is still linked.
- While it is set, each exchange leaves one "google" line (its time, ids, model,
  endpoint and the names of the tools its reply called) and nothing else: no
  request, system prompt, user text, answer, argument or tool result, and no
  followup line. The writer checks the latch when it writes, so an exchange
  queued just before the latch was set is covered too.
- While it is not set, everything is logged as before the rule, including model
  calls a tool makes inside a conversation.

The one-time scrub of older lines (scrub_google_once, SCRUB_MARK; run by prune_now
at service start, on the settings read and switch, always off the event loop, and
by the writer before its first write)
- If the latch is set when it runs (the presence check finds Google, an earlier
  version's google.json names any conversation, or an older line shows a Google
  trace: a Google tools helper's tool or a ``gtask:``/``gcal:`` id; each of these
  sets the latch), every exchange line becomes a "google" line, earlier "google"
  lines stay, and every other line goes.
- If not, older lines carry no provenance (an account may have been linked and
  disconnected before this build), so it is decided by name: from the first line of
  a conversation that called or read any mail, calendar, reminder, task, day,
  brief, pattern, recall, past-chat, attachment, Study, knowledge or Google tool,
  every exchange becomes a "google" line and every followup goes.
- Lines that are not JSON objects are dropped; blank lines stay. Each day file is
  replaced whole (a new file, then rename), so a second run changes nothing. A day
  file that can't be read or written leaves the scrub unfinished: the mark is not
  saved, writes go on (each checks the latch itself), and the scrub is tried again
  at the next service start or settings read, never at every write.

Limits
- The rule is only as complete as its triggers. Google data that reaches the log
  before any trigger fires would be kept: an account linked by another app sharing
  gmail.json is seen at the next write's presence check; a Google read through a
  path that none of the read points, the tool check or the presence check covers
  would not set it.
- If google.json is never saved (a full disk) and Harbor restarts after every
  account was disconnected and its rows erased, the latch is lost; while an account
  is linked or its rows are stored, the start-time check sets it again.
- The scrub rewrites the day files in place (a new file, then rename); the old
  blocks are not overwritten on the disk.

Recording never slows or breaks an Ask: a bounded queue (drops when full), one
daemon writer thread, and every error swallowed. Turning the setting off stops
writes at once, including lines already queued.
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

# ---- Google: state ----

GOOGLE_FILE = "google.json"           # in log_dir(): the latch and the scrub mark
SCRUB_MARK = 3                        # 1 and 2 were the earlier versions' scrubs
_google_lock = threading.RLock()      # guards google.json; never taken on the event loop
_latched = False                      # only ever goes False -> True in a process
_latched_at: float | None = None
_latch_saved = True                   # google.json agrees with _latched
_loaded = False                       # google.json read
_scrubbed: Any = None                 # the scrub mark google.json holds
_scrub_tried = False                  # the writer tries the scrub once per process
_scrub_done = False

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
# The unlatched scrub's net for older lines, which carry no provenance.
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
    the setting read or switched), check for Google (the latch), and run or retry the
    one-time scrub. Blocking file work: call it off the event loop. Creates the folder
    only to save the latch; never raises."""
    try:
        with _lock:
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


# ---- Google: the latch ----

def _google_path() -> Path:
    return log_dir() / GOOGLE_FILE


def _load() -> None:
    """Read google.json once (call with _google_lock held). Missing: not set.
    Unreadable, not a JSON object, an odd value, or an earlier version's file that
    names any conversation: set (fail closed). Never clears the latch."""
    global _loaded, _latched_at, _scrubbed, _latch_saved
    if _loaded:
        return
    path = _google_path()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        _loaded = True
        return
    except OSError:
        raw = None
    try:
        data = json.loads(raw) if raw is not None else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        _set_latch()                      # saved again whole at the next save
    else:
        _scrubbed = data.get("scrubbed")
        convs = data.get("conversations", [])
        if data.get("latched", False) is not False or convs != []:
            at = data.get("latched_at")
            if _set_latch() and isinstance(at, (int, float)) and not isinstance(at, bool):
                _latched_at = float(at)
                _latch_saved = "conversations" not in data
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
    """Write google.json (off the event loop). Creates the folder only for the latch;
    a new folder holds no older lines, so it is marked scrubbed. Raises on failure."""
    global _latch_saved, _scrubbed
    with _google_lock:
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
        from service.paths import private_write_bytes
        private_write_bytes(_google_path(), json.dumps(data).encode())
        if saved:
            _latch_saved = True


def _save_if_pending() -> None:
    if _latched and not _latch_saved:
        _save()


def _save_in_background() -> None:
    def run():
        try:
            _save_if_pending()
        except Exception as exc:  # noqa: BLE001 - kept in memory; retried at later writes
            log.debug("use log google latch not saved: %s", exc)
    threading.Thread(target=run, name="use-log-latch", daemon=True).start()


def note_google_read(conversation: str | None = None) -> None:
    """Data from a Google account is being read, or an account is being linked: set
    the latch, whatever conversation is or is not bound (`conversation` is accepted
    for older callers and not needed). Sets it in memory at once and saves it from a
    background thread: safe on the event loop, cheap once set, never raises."""
    try:
        if _set_latch():
            _save_in_background()
    except Exception:  # noqa: BLE001 - provenance must never break a read
        pass


def wants_google_note() -> bool:
    """Not latched yet in this process: worth checking a read or a result for Google.
    Memory only, for callers on the event loop."""
    return not _latched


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


def note_tool_result(name: Any, result: Any) -> None:
    """After a tool ran (registry.run_tool, off the event loop): a Google tools helper
    result, or one holding a Google Tasks or Calendar row id, sets the latch. Never
    raises."""
    try:
        if _latched:
            return
        if is_google_helper_tool(name) or _GOOGLE_IDS.search(_text(result)):
            note_google_read()
    except Exception as exc:  # noqa: BLE001
        log.debug("use log tool check skipped: %s", exc)


def _gmail_rows_cached() -> bool:
    """A linked Google account's mail is in Harbor's mail caches (or their saved copy)."""
    email_tools = sys.modules.get("service.tools.email_tools")
    if email_tools is not None:
        return bool(getattr(email_tools, "_external_accounts", None))
    from service.tools import cache_store
    saved = json.loads(cache_store.load("email_sources") or "{}")
    return bool(saved.get("accounts")) if isinstance(saved, dict) else True


def _google_present() -> bool | None:
    """The presence check: a Google account is linked now (gmail.json names one, or
    the Google tools helper is set up), Gmail rows are in Harbor's mail caches, or
    Google Tasks or Google Calendar rows are stored. None when it can't tell.
    Blocking reads: off the event loop."""
    try:
        from service import gmail_source
        if gmail_source.named_accounts():
            return True
        from service import google_workspace
        if google_workspace._entry():
            return True
        if _gmail_rows_cached():
            return True
        from service import google_tasks_source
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


def _marker(item: dict) -> dict:
    """The one line an exchange leaves while latched: no text of any kind. Only names
    of tools the request offered, so a made-up name can't carry text."""
    reply = item.get("reply") if isinstance(item.get("reply"), dict) else {}
    offered = set(item.get("tools") or []) if isinstance(item.get("tools"), list) else set()
    calls = [n for n in (_call_name(c) for c in (reply.get("tool_calls") or [])
                         if isinstance(c, dict)) if n and n in offered]
    return {"v": VERSION, "kind": "google", "id": item.get("id"), "ts": item.get("ts"),
            "conversation": item.get("conversation"), "model": item.get("model"),
            "endpoint": item.get("endpoint"), "calls": calls}


# ---- Google: the one-time scrub of older lines ----

def _parse(line: str) -> dict | None:
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


def _line_names(rec: dict) -> tuple[list[str], list[str]]:
    """Tool names an older line called or read, and its tool results' text."""
    names, texts = [], []
    if rec.get("kind") == "exchange":
        reply = rec.get("reply") if isinstance(rec.get("reply"), dict) else {}
        names += [_call_name(c) for c in (reply.get("tool_calls") or []) if isinstance(c, dict)]
        for m in rec.get("messages") if isinstance(rec.get("messages"), list) else []:
            if isinstance(m, dict):
                names += [_call_name(c) for c in (m.get("tool_calls") or []) if isinstance(c, dict)]
                if m.get("role") == "tool":
                    names.append(str(m.get("name") or ""))
                    texts.append(_text(m.get("content")))
    elif rec.get("kind") == "followup":
        results = rec.get("tool_results") if isinstance(rec.get("tool_results"), list) else []
        names += [str(r.get("tool") or "") for r in results if isinstance(r, dict)]
        texts += [_text(r) for r in results]
    return names, texts


def _google_trace(line: str, rec: dict) -> bool:
    """An older line shows Google was read: a Google tools helper's tool, or a Google
    Tasks/Calendar row id anywhere in it. (An earlier version's "google" lines and
    placeholders were decided by tool name, so they prove nothing.)"""
    return bool(_GOOGLE_IDS.search(line)) or any(is_google_helper_tool(n) for n in _line_names(rec)[0] if n)


def _old_line_reads_google(rec: dict, exchange_calls: dict) -> bool:
    """The unlatched scrub's name rule for one older line."""
    if _PLACEHOLDER in _text(rec):
        return True
    names, texts = _line_names(rec)
    if rec.get("kind") == "exchange":
        reply = rec.get("reply") if isinstance(rec.get("reply"), dict) else {}
        exchange_calls[rec.get("id")] = [_call_name(c) for c in (reply.get("tool_calls") or [])
                                         if isinstance(c, dict)]
    elif rec.get("kind") == "followup" and rec.get("tool_results"):
        names += list(exchange_calls.get(rec.get("ref")) or [])
    return (any(_SCRUB_NAME.search(n) or is_google_helper_tool(n) for n in names if n)
            or any(_GOOGLE_IDS.search(t) for t in texts))


def _scrub_file(path: Path, latched: bool, seen: set, exchange_calls: dict) -> None:
    """Rewrite one day file's older lines (a new file, then rename) when anything
    changes. Splits on "\\n" only: a raw U+2028 inside a string is part of its line."""
    raw = path.read_bytes().decode("utf-8", errors="replace")
    out, changed = [], False
    for line in raw.split("\n"):
        if not line.strip():
            out.append(line)
            continue
        rec = _parse(line)
        kind = rec.get("kind") if rec else None
        if rec is None:
            changed = True                         # not ours to keep: may hold old text
        elif kind == "google":
            out.append(line)
        elif latched:
            changed = True
            if kind == "exchange":
                out.append(json.dumps(_marker(rec), ensure_ascii=False, separators=(",", ":")))
        elif rec.get("v") not in (1, 2):
            out.append(line)
        elif rec.get("conversation") in seen or _old_line_reads_google(rec, exchange_calls):
            seen.add(rec.get("conversation"))
            changed = True
            if kind == "exchange":
                out.append(json.dumps(_marker(rec), ensure_ascii=False, separators=(",", ":")))
        else:
            out.append(line)
    if changed:
        from service.paths import private_write_bytes
        private_write_bytes(path, "\n".join(out).encode("utf-8"))


def _traces_in(files: list[Path]) -> tuple[bool, bool]:
    """(a Google trace in any older line, a day file could not be read)."""
    failed = False
    for path in files:
        try:
            raw = path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            failed = True
            continue
        for line in raw.split("\n"):
            rec = _parse(line) if line.strip() else None
            if rec is not None and _google_trace(line, rec):
                return True, failed
    return False, failed


def scrub_google_once(*, retry: bool = False) -> None:
    """Once per log folder (SCRUB_MARK): replace what older lines kept. Safe to run
    again or after an interruption; never creates the folder; never raises. Blocking
    file work: the writer tries it once per process before its first write; prune_now
    (service start, the settings read and switch, all off the event loop) retries an
    unfinished one."""
    global _scrub_tried, _scrub_done
    if _scrub_done or (_scrub_tried and not retry):
        return
    try:
        with _lock:
            if _scrub_done or (_scrub_tried and not retry):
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
            latched = google_latched()
            if not latched:
                trace, unread = _traces_in(files)
                if trace:
                    latched = True
                elif unread:
                    return                        # can't tell which rule: try again later
                else:
                    present = _google_present()
                    if present is None:
                        return
                    latched = present
                if latched:
                    _set_latch()
            failed = False
            seen: set = set()
            exchange_calls: dict = {}
            for path in files:                    # oldest first: a conversation spans days
                try:
                    _scrub_file(path, latched, seen, exchange_calls)
                except OSError as exc:
                    failed = True
                    log.debug("use log scrub of a day file failed: %s", exc)
            if failed:
                _save_if_pending()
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
            _save(scrubbed=_scrub_done)                  # a scrubbed folder stays scrubbed
        if now - _last_prune >= PRUNE_EVERY_S:
            _prune(now)
        if _bytes()[0] + len(line.encode()) > MAX_BYTES:
            return                                       # still over the cap: drop this line
        from service.paths import private_append_text
        private_append_text(directory / f"use-{datetime.fromtimestamp(now):%Y-%m-%d}.jsonl", line)


def _handle(item: dict) -> None:
    conv = item.get("conversation")
    if _google_now():
        _last.clear()                                    # no followup line from now on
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
                if enabled() and epoch == _epoch:
                    _handle(item)
        except Exception as exc:  # noqa: BLE001 - never raise, never stop the writer
            log.debug("use log write skipped: %s", exc)
        finally:
            _queue.task_done()
