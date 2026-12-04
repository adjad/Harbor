"""One message record and one store per connected chat platform.

The record (ChatMessage) is the same for WhatsApp, Slack and Discord, so the
tools, the Brief and Day read every platform the same way.

Each platform's store keeps the state machine Messages has
(service/tools/imessage_tools.py):
  syncing      nothing read in this launch yet (a restored file is not proof);
  ready        a current read or a live connection delivered;
  unavailable  the last read failed, with a reason and a reason kind;
  stale        a transient failure after a good read: the last good read stays
               on show, "ready", for at most STALE_GRACE_S, flagged stale.

Privacy rules, enforced here and not left to adapters:
- Only messages of SELECTED channels are kept (selection.is_selected); every
  other record is dropped on arrival.
- Deselecting a channel or disconnecting erases its messages, on disk at once.
- Bounded: at most MAX_MESSAGES per platform, none older than MAX_AGE_DAYS,
  text clipped to MAX_TEXT_CHARS.
- Persisted under the Harbor data dir (~/.moe/platforms/<id>/messages.json,
  0600, atomic through paths.private_write_bytes), so the encrypted vault that
  covers ~/.moe covers it too. Nothing is logged.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass

from service.paths import MOE_DIR, private_temp_files, private_write_bytes
from service.platforms.base import CHANNEL_KINDS, PLATFORM_IDS

ROOT = MOE_DIR / "platforms"
MAX_MESSAGES = 5000
MAX_AGE_DAYS = 90
MAX_TEXT_CHARS = 4000
STALE_GRACE_S = 30 * 60
# Listener bursts are written at most this often; erasures are written at once.
SAVE_DELAY_S = 2.0
REASON_KINDS = frozenset({"not_connected", "full_disk_access", "missing", "transient",
                          "unreadable", "auth", "network", "not_installed"})
_TRANSIENT_KINDS = frozenset({"transient", "unreadable", "network"})


@dataclass(frozen=True)
class ChatMessage:
    platform: str
    channel_id: str
    channel_label: str
    channel_kind: str          # dm | group | channel
    sender_id: str
    sender_name: str
    direction: str             # "in" (someone else) | "out" (the owner)
    timestamp: float           # epoch seconds
    text: str
    message_id: str
    url: str = ""              # permalink or app navigation url, if the platform has one
    unread: bool | None = None  # None: the platform does not say

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "ChatMessage | None":
        """A validated record, or None for anything malformed."""
        if not isinstance(raw, dict):
            return None
        try:
            platform = str(raw.get("platform") or "")
            channel_id = str(raw.get("channel_id") or "")[:200]
            message_id = str(raw.get("message_id") or "")[:200]
            timestamp = float(raw.get("timestamp"))
        except (TypeError, ValueError):
            return None
        if platform not in PLATFORM_IDS or not channel_id or not message_id or not timestamp > 0:
            return None
        kind = str(raw.get("channel_kind") or "channel")
        direction = str(raw.get("direction") or "in")
        unread = raw.get("unread")
        url = str(raw.get("url") or "")[:2000]
        if url and not url.startswith(("https://", "whatsapp://", "slack://", "discord://")):
            url = ""
        return cls(platform=platform, channel_id=channel_id,
                   channel_label=str(raw.get("channel_label") or "")[:200],
                   channel_kind=kind if kind in CHANNEL_KINDS else "channel",
                   sender_id=str(raw.get("sender_id") or "")[:200],
                   sender_name=str(raw.get("sender_name") or "")[:200],
                   direction="out" if direction == "out" else "in",
                   timestamp=timestamp, text=str(raw.get("text") or "")[:MAX_TEXT_CHARS],
                   message_id=message_id, url=url,
                   unread=unread if isinstance(unread, bool) else None)


class _Platform:
    def __init__(self, platform: str):
        self.platform = platform
        self.messages: dict[str, ChatMessage] = {}
        self.sync_completed = False
        self.available = False
        self.reason = ""
        self.reason_kind = ""
        self.read_at = 0.0
        self.stale_since = 0.0
        self.stale_reason = ""
        self.loaded = False
        self.timer: threading.Timer | None = None


_lock = threading.RLock()
_stores: dict[str, _Platform] = {}


def _path(platform: str):
    return ROOT / platform / "messages.json"


def _store(platform: str) -> _Platform:
    if platform not in PLATFORM_IDS:
        raise KeyError(platform)
    entry = _stores.get(platform)
    if entry is None:
        entry = _stores[platform] = _Platform(platform)
    if not entry.loaded:
        entry.loaded = True
        try:
            raw = json.loads(_path(platform).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = []
        from service.platforms import selection
        chosen = selection.selected(platform)
        for item in raw if isinstance(raw, list) else []:
            msg = ChatMessage.from_dict(item)
            if msg and msg.platform == platform and msg.channel_id in chosen:
                entry.messages[msg.message_id] = msg
        _bound(entry)
    return entry


def _bound(entry: _Platform) -> None:
    cutoff = time.time() - MAX_AGE_DAYS * 86400
    kept = sorted((m for m in entry.messages.values() if m.timestamp >= cutoff),
                  key=lambda m: m.timestamp)[-MAX_MESSAGES:]
    entry.messages = {m.message_id: m for m in kept}


def _write(platform: str) -> None:
    with _lock:
        entry = _store(platform)
        entry.timer = None
        body = json.dumps([m.to_dict() for m in sorted(entry.messages.values(),
                                                       key=lambda m: m.timestamp)],
                          ensure_ascii=False).encode("utf-8")
    try:
        private_write_bytes(_path(platform), body)
    except OSError:
        pass  # the in-memory store stays right; the next write retries


def _save_soon(entry: _Platform) -> None:
    if entry.timer is None:
        entry.timer = threading.Timer(SAVE_DELAY_S, _write, args=(entry.platform,))
        entry.timer.daemon = True
        entry.timer.start()


def _save_now(entry: _Platform) -> None:
    if entry.timer is not None:
        entry.timer.cancel()
        entry.timer = None
    _write(entry.platform)


def flush() -> None:
    """Write every pending store now (shutdown)."""
    for platform in list(_stores):
        entry = _stores[platform]
        if entry.timer is not None:
            _save_now(entry)


# -- writing ----------------------------------------------------------------

def add(message: ChatMessage) -> bool:
    """Keep one live message (a listener's). False when its channel is not
    selected, it is too old, or it is already held."""
    from service.platforms import selection
    if not isinstance(message, ChatMessage) or not selection.is_selected(message.platform,
                                                                         message.channel_id):
        return False
    if message.timestamp < time.time() - MAX_AGE_DAYS * 86400:
        return False
    with _lock:
        entry = _store(message.platform)
        if message.message_id in entry.messages and entry.messages[message.message_id] == message:
            return False
        entry.messages[message.message_id] = message
        if len(entry.messages) > MAX_MESSAGES:
            _bound(entry)
        _save_soon(entry)
    return True


def replace(platform: str, records, *, read_at: float | None = None) -> int:
    """A complete current read of the platform (a native reader's push, or an
    adapter's backfill): replaces what is held, keeps selected channels only,
    and makes the store ready. Returns how many records were kept."""
    from service.platforms import selection
    chosen = selection.selected(platform)
    kept: dict[str, ChatMessage] = {}
    for item in records or []:
        msg = item if isinstance(item, ChatMessage) else ChatMessage.from_dict(item)
        if msg is None or msg.platform != platform or msg.channel_id not in chosen:
            continue
        kept[msg.message_id] = msg
    with _lock:
        entry = _store(platform)
        entry.messages = kept
        _bound(entry)
        _ready(entry, read_at)
        _save_now(entry)
        return len(entry.messages)


def _ready(entry: _Platform, read_at: float | None) -> None:
    entry.sync_completed = True
    entry.available = True
    entry.reason = entry.reason_kind = ""
    entry.stale_since, entry.stale_reason = 0.0, ""
    entry.read_at = read_at or time.time()


def mark_ready(platform: str) -> None:
    """The live connection is up and current (Slack/Discord after backfill)."""
    with _lock:
        _ready(_store(platform), None)


def mark_unavailable(platform: str, reason: str, kind: str = "") -> None:
    """A read or connection failed. A transient failure soon after a good read
    keeps that read on show, flagged stale; anything else is unavailable."""
    kind = kind if kind in REASON_KINDS else ""
    now = time.time()
    with _lock:
        entry = _store(platform)
        if (kind in _TRANSIENT_KINDS and entry.available and entry.sync_completed
                and 0 <= now - entry.read_at <= STALE_GRACE_S):
            entry.stale_since = entry.stale_since or now
            entry.stale_reason = reason
            return
        entry.sync_completed = True
        entry.available = False
        entry.reason = str(reason or "")[:300]
        entry.reason_kind = kind
        entry.stale_since, entry.stale_reason = 0.0, ""


def drop_channels(platform: str, channel_ids) -> int:
    """Erase every message of these channels, on disk at once."""
    ids = {str(c) for c in channel_ids or []}
    with _lock:
        entry = _store(platform)
        before = len(entry.messages)
        entry.messages = {k: m for k, m in entry.messages.items() if m.channel_id not in ids}
        removed = before - len(entry.messages)
        _save_now(entry)
        return removed


def remove(platform: str, message_ids) -> int:
    """Forget these messages (deleted on the platform), on disk at once, without
    a full replace(). Returns how many were held. Unknown ids are ignored."""
    if isinstance(message_ids, str):
        message_ids = [message_ids]
    ids = {str(m) for m in message_ids or [] if str(m)}
    if not ids:
        return 0
    with _lock:
        entry = _store(platform)
        gone = [k for k in ids if k in entry.messages]
        for key in gone:
            del entry.messages[key]
        if gone:
            _save_now(entry)
        return len(gone)


def erase(platform: str) -> None:
    """Disconnect & erase: every stored message of the platform, and its file."""
    with _lock:
        entry = _store(platform)
        if entry.timer is not None:
            entry.timer.cancel()
        _stores[platform] = fresh = _Platform(platform)
        fresh.loaded = True
        path = _path(platform)
        for leftover in (path, *private_temp_files(path)):
            try:
                leftover.unlink()
            except OSError:
                pass


# -- reading ----------------------------------------------------------------

def messages(platform: str, channel_id: str | None = None) -> list[ChatMessage]:
    """Held messages, oldest first."""
    with _lock:
        rows = list(_store(platform).messages.values())
    if channel_id is not None:
        rows = [m for m in rows if m.channel_id == channel_id]
    return sorted(rows, key=lambda m: m.timestamp)


def count(platform: str) -> int:
    with _lock:
        return len(_store(platform).messages)


def sync_state(platform: str) -> str:
    with _lock:
        entry = _store(platform)
        if not entry.sync_completed:
            return "syncing"
        return "ready" if entry.available else "unavailable"


def unavailable(platform: str) -> tuple[str, str]:
    """(reason, reason kind) of the last failure, or ("", "")."""
    with _lock:
        entry = _store(platform)
        if entry.sync_completed and not entry.available:
            return entry.reason, entry.reason_kind
        return "", ""


def stale(platform: str) -> dict:
    with _lock:
        entry = _store(platform)
        if not entry.stale_since:
            return {"stale": False, "since": 0.0, "last_read_at": 0.0, "reason": ""}
        return {"stale": True, "since": entry.stale_since, "last_read_at": entry.read_at,
                "reason": entry.stale_reason}


def sender_names() -> list[str]:
    """Display names of people in held chats (for cloud masking only)."""
    names: set[str] = set()
    with _lock:
        for entry in _stores.values():
            names.update(m.sender_name for m in entry.messages.values()
                         if m.sender_name and m.direction == "in")
    return sorted(names)


def _reset_for_tests() -> None:
    with _lock:
        for entry in _stores.values():
            if entry.timer is not None:
                entry.timer.cancel()
        _stores.clear()
