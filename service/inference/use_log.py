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
- Excluded from Time Machine once, when the folder is created (``tmutil
  addexclusion``, best effort). It is not under an iCloud-synced folder.

Line format (v = 2; v = 1 lines are the same shape). Every string passes service.safety.redaction before it is
written; the engine key, headers and credentials are never read here.

  exchange: {"v": 2, "kind": "exchange", "id": "<12 hex>", "ts": <epoch s>,
             "conversation": "<session id>", "model": "<model id>",
             "endpoint": "local",
             "messages": [<request messages exactly as sent; inline images
                           become "[image omitted]", strings over 50,000
                           characters are cut with a marker>],
             "tools": ["<tool schema name>", ...],
             "reply": {"content": <str|null>, "tool_calls": [...]|null}}

  followup: {"v": 2, "kind": "followup", "ref": "<exchange id>", "ts": <epoch s>,
             "conversation": "...",
             "tool_results": [{"tool_call_id": "...", "content": "...",
                               "error": <bool>,
                               "tool": "<name>"}],     # "tool" only on a Google result
                                                       # present after tool calls
             "user_message": "<the user's next message>"}  # present when one came

A followup is a second line that points at the exchange by id; lines are never
rewritten (except once, by the Google scrub below). Tool results are read from the
next request of the same conversation (it carries them); the next user message is
noted by the Ask runner.

Nothing read from Google is kept (v = 2; Google's Limited Use rules)
- A Google result is the result of a tool whose data comes from Google's APIs:
  every tool of the Google Workspace helper (workspace-mcp: Gmail, Drive, Docs,
  Sheets, Slides, Calendar, Tasks, Chat, Contacts and any tool it adds later;
  found by its registered prefix ``mcp_<server>_`` for any MCP server whose name,
  command or arguments name Google, Gmail or workspace-mcp, then by name: any tool
  whose name says google, gmail, gdrive, gcal or workspace, and any ``mcp_`` tool
  ending in a known Workspace tool name), any result carrying a Google Tasks or
  Google Calendar row id (``gtask:``, ``gcal:``), and, while a Google account is
  linked to Harbor (gmail.json names one, or the mail reader holds one), every
  result of a tool that reads the stores Harbor's Gmail, Google Calendar and
  Google Tasks sources fill (_GOOGLE_FED: mail, calendar, reminders, the day and
  brief, memory recall). Those results do not say which source a row came from, so
  while an account is linked they are all treated as Google's, Apple Mail rows
  included. With no Google account linked, Apple Mail, Calendar and Reminders
  results are kept as before. A tool result whose tool cannot be named is treated
  as Google's while an account is linked.
- Such a result is written as GOOGLE_RESULT; the tool's name and call id stay.
- From the first Google result on, the conversation is marked (google.json in the
  log folder, ids only) and, for that request and every later one in it: the
  model's answer and tool-call arguments, every other tool result, system message
  and assistant message, and any user-role message that comes after the Google
  result in the same request (Harbor's own notes to the model) are written as
  GOOGLE_TURN. The person's own messages are kept, and so are the arguments of
  calls made before anything was read from Google (a search query typed by the
  person, for example). The next user message line (kind "user") is always kept.
- Lines written before this rule (v = 1) are scrubbed once (scrub_google_once, run
  by prune_now at service start and before the first write): results of the tools
  named above are replaced, and the answers and later traffic of their
  conversations, as for new lines. Old lines do not say which mail source a row
  came from, so every mail, calendar, reminder and _GOOGLE_FED result in them is
  replaced, whether or not an account is linked now.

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

VERSION = 2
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
_google_convs: "list[str] | None" = None   # conversations that read Google; None = not loaded
_scrub_done = False                         # the one-time scrub of v1 lines has run
_linked_cache: tuple[float, bool] = (-1e9, False)

# ---- Google data is never kept ----

GOOGLE_RESULT = "[not kept: read from Google]"
GOOGLE_TURN = "[not kept: this turn read from Google]"
GOOGLE_FILE = "google.json"           # in log_dir(): conversation ids only, and the scrub mark
SCRUB_MARK = 1
MAX_GOOGLE_CONVS = 5000
LINKED_TTL_S = 30.0

# A tool whose name says it talks to Google.
_GOOGLE_NAME = re.compile(r"google|gmail|gdrive|gcal|workspace", re.I)
# Google Tasks and Google Calendar row ids (google_tasks_source, google_calendar_source.PREFIX).
_GOOGLE_IDS = re.compile(r"\bgtask:|\bgcal:")
# Second net for Workspace helper tools registered under another server name:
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
# Harbor tools that read the stores the Gmail, Google Calendar and Google Tasks
# sources fill (and what is derived from them). Google's only while an account is linked.
_GOOGLE_FED = frozenset({
    "view_emails", "summarize_emails", "email_triage", "triage_inbox", "scan_subscriptions",
    "read_email_attachments", "save_email_attachment", "reply_to_email", "forward_email",
    "draft_email", "send_email", "schedule_send", "list_scheduled_sends",
    "get_upcoming", "get_past_events", "find_free_time", "plan_meeting", "add_calendar_event",
    "update_event", "cancel_event", "commit_private_meeting",
    "add_reminder", "update_reminder", "complete_reminder", "search_reminders",
    "clear_reminders", "clear_past_reminders",
    "daily_brief", "get_my_day_plan", "predict_my_day", "get_recent_activity",
    "collect_task_evidence", "search_coverage", "describe_me", "my_patterns",
    "correct_pattern", "recall", "search_conversations",
})
# The same, for tools added later: a name about mail, the calendar, to-dos or the day.
_GOOGLE_FED_NAME = re.compile(
    r"mail|inbox|calendar|event|meeting|remind|task|agenda|upcoming|free_time|brief|"
    r"day_plan|my_day|recent_activity|pattern|describe_me|recall|search_conversations|"
    r"triage|subscription|attachment|schedul", re.I)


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
    """Persist the switch and apply it to the running process at once."""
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
    from Google, so their later turns still keep nothing from Google."""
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
    the setting read or switched). Never creates the folder; never raises."""
    try:
        with _lock:
            _prune(time.time())
    except Exception as exc:  # noqa: BLE001 - a failed prune is retried on the next check
        log.debug("use log prune skipped: %s", exc)
    scrub_google_once()


# ---- Google: which results are Google's ----

def _google_linked() -> bool:
    """A Google account is linked to Harbor's own Gmail source (gmail.json names one, or
    the mail reader holds one). Cached for LINKED_TTL_S. Unreadable means linked."""
    global _linked_cache
    now = time.monotonic()
    at, value = _linked_cache
    if now - at < LINKED_TTL_S:
        return value
    try:
        email_tools = sys.modules.get("service.tools.email_tools")
        linked = bool(email_tools is not None and getattr(email_tools, "_external_accounts", None))
        if not linked:
            from service import gmail_source
            linked = bool(gmail_source._token_slots(gmail_source._read_file()))
    except Exception:  # noqa: BLE001 - fail closed
        linked = True
    _linked_cache = (now, linked)
    return linked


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


def is_google_tool(name: Any, content: Any = None, *, linked: bool | None = None) -> bool:
    """Whether a tool result (by its tool's name, and its text) holds data read from
    Google's APIs. `linked` overrides the linked-account check (the scrub passes True).
    A result whose tool has no name is Google's while an account is linked."""
    name = str(name or "").strip().lower()
    if isinstance(content, str):
        text = content
    elif content is None:
        text = ""
    else:
        try:
            text = json.dumps(content, default=str)
        except Exception:  # noqa: BLE001
            text = str(content)
    if text and _GOOGLE_IDS.search(text):
        return True
    if name and _GOOGLE_NAME.search(name):
        return True
    if name.startswith("mcp_"):
        if any(name.startswith(p) for p in _google_mcp_prefixes()):
            return True
        if any(name.endswith("_" + tool) for tool in _workspace_tools()):
            return True
    is_linked = _google_linked() if linked is None else linked
    if is_linked and (not name or name in _GOOGLE_FED or _GOOGLE_FED_NAME.search(name)):
        return True
    return False


def _call_name(call: Any) -> str:
    if isinstance(call, dict):
        fn = call.get("function") if isinstance(call.get("function"), dict) else call
        if isinstance(fn.get("name"), str):
            return fn["name"]
    return ""


def _marked_calls(calls: Any) -> Any:
    """Tool calls with their arguments replaced; ids and names stay."""
    if not isinstance(calls, list):
        return calls
    out = []
    for call in calls:
        if isinstance(call, dict) and isinstance(call.get("function"), dict):
            call = {**call, "function": {**call["function"], "arguments": GOOGLE_TURN}}
        elif isinstance(call, dict) and "arguments" in call:
            call = {**call, "arguments": GOOGLE_TURN}
        out.append(call)
    return out


def _marked_message(m: dict) -> dict:
    m = dict(m)
    if m.get("content") not in (None, ""):
        m["content"] = GOOGLE_TURN
    if m.get("tool_calls"):
        m["tool_calls"] = _marked_calls(m["tool_calls"])
    for key in ("reasoning", "reasoning_content", "thinking"):
        if m.get(key):
            m[key] = GOOGLE_TURN
    return m


def _sanitize_exchange(record: dict, tainted: bool, *, linked: bool | None = None) -> tuple[dict, bool]:
    """The exchange as it may be written, and whether its conversation has now read
    from Google. `tainted`: an earlier request of the conversation already did."""
    messages = record.get("messages")
    if not isinstance(messages, list):
        messages = []
    names: dict[Any, str] = {}
    first = None                               # index of the first Google result
    for i, m in enumerate(messages):
        if not isinstance(m, dict):
            continue
        for call in m.get("tool_calls") or []:
            if isinstance(call, dict):
                names[call.get("id")] = _call_name(call)
        if m.get("role") == "tool":
            name = m.get("name") or names.get(m.get("tool_call_id"), "")
            if is_google_tool(name, m.get("content"), linked=linked):
                first = i
                break
    if first is None and not tainted:
        return record, False
    clean_until = 0 if tainted else first     # messages before it are kept as they are
    out = []
    names = {}
    for i, m in enumerate(messages):
        if not isinstance(m, dict):
            out.append(m)
            continue
        for call in m.get("tool_calls") or []:
            if isinstance(call, dict):
                names[call.get("id")] = _call_name(call)
        role = m.get("role")
        if role == "tool":
            name = m.get("name") or names.get(m.get("tool_call_id"), "")
            if is_google_tool(name, m.get("content"), linked=linked):
                out.append({**m, "content": GOOGLE_RESULT})
                continue
        if i < clean_until:
            out.append(m)
        elif role == "user" and (first is None or i < first):
            out.append(m)                      # the person's own words
        else:
            out.append(_marked_message(m))
    reply = record.get("reply")
    if isinstance(reply, dict):
        reply = _marked_message(reply)
    return {**record, "messages": out, "reply": reply}, True


def _sanitize_results(results: list[dict], calls: Any, tainted: bool,
                      *, linked: bool | None = None) -> tuple[list[dict], bool]:
    """Followup tool results as they may be written, and whether any was Google's."""
    names = {c.get("id"): _call_name(c) for c in (calls or []) if isinstance(c, dict)}
    out, google = [], False
    for r in results:
        if not isinstance(r, dict):
            out.append(r)
            continue
        name = names.get(r.get("tool_call_id")) or r.get("tool") or ""
        if is_google_tool(name, r.get("content"), linked=linked):
            out.append({"tool_call_id": r.get("tool_call_id"), "content": GOOGLE_RESULT,
                        "error": False, "tool": name})
            google = True
        elif tainted:
            out.append({**r, "content": GOOGLE_TURN})
        else:
            out.append(r)
    return out, google


# ---- Google: the conversations that read it, and the one-time scrub ----

def _google_path() -> Path:
    return log_dir() / GOOGLE_FILE


def _google_state() -> dict:
    try:
        data = json.loads(_google_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_google_convs() -> list[str]:
    global _google_convs
    if _google_convs is None:
        convs = _google_state().get("conversations")
        _google_convs = [str(c) for c in convs] if isinstance(convs, list) else []
    return _google_convs


def _save_google_state(scrubbed: bool | None = None) -> None:
    """Never creates the log folder."""
    if not log_dir().is_dir():
        return
    from service.paths import private_write_bytes
    state = _google_state()
    state["conversations"] = _load_google_convs()[-MAX_GOOGLE_CONVS:]
    if scrubbed:
        state["scrubbed"] = SCRUB_MARK
    private_write_bytes(_google_path(), json.dumps(state).encode())


def _is_google_conv(conv: Any) -> bool:
    return bool(conv) and str(conv) in _load_google_convs()


def _mark_google_conv(conv: Any, *, save: bool = True) -> None:
    if not conv or _is_google_conv(conv):
        return
    convs = _load_google_convs()
    convs.append(str(conv))
    del convs[:-MAX_GOOGLE_CONVS]
    if not save:
        return
    try:
        _ensure_dir()                                    # the writer's call: may create it
        _save_google_state()
    except Exception as exc:  # noqa: BLE001 - still kept in memory for this run
        log.debug("use log google state not saved: %s", exc)


def _scrub_file(path: Path, exchange_calls: dict) -> bool:
    """Rewrite one day file's v1 lines; True when it changed."""
    raw = path.read_bytes()
    lines = raw.decode("utf-8", errors="replace").splitlines(keepends=True)
    out, changed = [], False
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        if not isinstance(rec, dict) or rec.get("v") != 1:
            out.append(line)
            continue
        conv = rec.get("conversation")
        new = rec
        if rec.get("kind") == "exchange":
            reply = rec.get("reply") if isinstance(rec.get("reply"), dict) else {}
            exchange_calls[rec.get("id")] = reply.get("tool_calls") or []
            new, google = _sanitize_exchange(rec, _is_google_conv(conv), linked=True)
            if google:
                _mark_google_conv(conv, save=False)
        elif rec.get("kind") == "followup" and isinstance(rec.get("tool_results"), list):
            results, google = _sanitize_results(rec["tool_results"], exchange_calls.get(rec.get("ref")),
                                                _is_google_conv(conv), linked=True)
            new = {**rec, "tool_results": results}
            if google:
                _mark_google_conv(conv, save=False)
        if new == rec:
            out.append(line)
        else:
            out.append(json.dumps(new, ensure_ascii=False, separators=(",", ":")) + "\n")
            changed = True
    if changed:
        from service.paths import private_write_bytes
        private_write_bytes(path, "".join(out).encode("utf-8"))
    return changed


def scrub_google_once() -> None:
    """Once per log folder: replace what lines written before the Google rule (v = 1)
    kept from Google. Idempotent (a scrubbed line is left as it is), never creates
    the folder, never raises. Run by prune_now (service start, off the event loop)
    and before the first write."""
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
            if _google_state().get("scrubbed") == SCRUB_MARK:
                _scrub_done = True
                return
            exchange_calls: dict = {}
            for path in _files():                 # oldest first: a conversation spans days
                _scrub_file(path, exchange_calls)
            _save_google_state(scrubbed=True)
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
        if now - _last_prune >= PRUNE_EVERY_S:
            _prune(now)
        if usage()["bytes"] + len(line.encode()) > MAX_BYTES:
            return                                       # still over the cap: drop this line
        from service.paths import private_append_text
        private_append_text(directory / f"use-{datetime.fromtimestamp(now):%Y-%m-%d}.jsonl", line)


def _handle(item: dict) -> None:
    conv = item.get("conversation")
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
            results, google = _sanitize_results(results, prev["calls"], _is_google_conv(conv))
            if google:
                _mark_google_conv(conv)
            _write_line({"v": VERSION, "kind": "followup", "ref": prev["id"], "ts": item["ts"],
                         "conversation": conv, "tool_results": results})
    reply = item.get("reply") or {}
    calls = reply.get("tool_calls") or []               # names and ids, kept in memory only
    record, google = _sanitize_exchange(item, _is_google_conv(conv))
    if google:
        _mark_google_conv(conv)
    _write_line(record)
    _last[conv] = {"id": item["id"], "calls": calls}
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
