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

import asyncio
import json
import threading
import time
from dataclasses import asdict, dataclass, replace as _replace

from service.paths import MOE_DIR, private_temp_files, private_write_bytes
from service.platforms.base import CHANNEL_KINDS, LABEL_LIMIT, PLATFORM_IDS
from service.platforms.names import clean_name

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
    # True when the platform's own mention markup names the owner's account id (Slack
    # <@owner-id>), False when it names nobody or others; None: the adapter can't tell.
    # Never inferred from a name in the text. Only acting for the owner reads it
    # (chat_attention.addressed).
    mentions_owner: bool | None = None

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
        mentions_owner = raw.get("mentions_owner")
        url = str(raw.get("url") or "")[:2000]
        if url and not url.startswith(("https://", "whatsapp://", "slack://", "discord://")):
            url = ""
        return cls(platform=platform, channel_id=channel_id,
                   channel_label=clean_name(raw.get("channel_label"), LABEL_LIMIT),
                   channel_kind=kind if kind in CHANNEL_KINDS else "channel",
                   sender_id=str(raw.get("sender_id") or "")[:200],
                   sender_name=clean_name(raw.get("sender_name"), LABEL_LIMIT),
                   direction="out" if direction == "out" else "in",
                   timestamp=timestamp, text=str(raw.get("text") or "")[:MAX_TEXT_CHARS],
                   message_id=message_id, url=url,
                   unread=unread if isinstance(unread, bool) else None,
                   mentions_owner=mentions_owner if isinstance(mentions_owner, bool) else None)


    def cleaned(self) -> "ChatMessage":
        """The same record with the platform's names cleaned (names.clean_name),
        for one an adapter built directly rather than through from_dict."""
        label = clean_name(self.channel_label, LABEL_LIMIT)
        sender = clean_name(self.sender_name, LABEL_LIMIT)
        if label == self.channel_label and sender == self.sender_name:
            return self
        return _replace(self, channel_label=label, sender_name=sender)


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


# Snapshots are numbered under _lock; the disk takes them in order under
# _disk_lock and skips any older than one already written (or than an erase),
# so a slow writer thread can never put back what a newer write or an erase
# removed. Lock order is always _lock, then _disk_lock; never the reverse.
_disk_lock = threading.Lock()
_snapshot_seq = 0
_written_seq: dict[str, int] = {}


def _write(platform: str) -> None:
    global _snapshot_seq
    with _lock:
        entry = _store(platform)
        entry.timer = None
        rows = sorted(entry.messages.values(), key=lambda m: m.timestamp)
        _snapshot_seq += 1
        seq = _snapshot_seq
    body = json.dumps([m.to_dict() for m in rows], ensure_ascii=False).encode("utf-8")
    with _disk_lock:
        if seq <= _written_seq.get(platform, 0):
            return
        _written_seq[platform] = seq
        try:
            private_write_bytes(_path(platform), body)
        except OSError:
            pass  # the in-memory store stays right; the next write retries


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _save_soon(entry: _Platform) -> None:
    if entry.timer is None:
        entry.timer = threading.Timer(SAVE_DELAY_S, _write, args=(entry.platform,))
        entry.timer.daemon = True
        entry.timer.start()


def _save_now(entry: _Platform) -> None:
    """Write at once. Called on the event loop (a listener's delete, a drop
    from an adapter), the memory is already right and the encode + write run
    on a writer thread started now, so the loop never waits on the disk."""
    if entry.timer is not None:
        entry.timer.cancel()
        entry.timer = None
    if _on_event_loop():
        entry.timer = threading.Timer(0, _write, args=(entry.platform,))
        entry.timer.daemon = True
        entry.timer.start()
        return
    _write(entry.platform)


def flush() -> None:
    """Write every pending store now (shutdown), on the calling thread."""
    for platform in list(_stores):
        entry = _stores[platform]
        if entry.timer is not None:
            entry.timer.cancel()
            _write(platform)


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
    message = message.cleaned()
    with _lock:
        # Again under the lock: an unpick on another thread erases under it
        # (drop_channels), so a chat unpicked since the check above is not kept.
        if not selection.is_selected(message.platform, message.channel_id):
            return False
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
        msg = item.cleaned() if isinstance(item, ChatMessage) else ChatMessage.from_dict(item)
        if msg is None or msg.platform != platform or msg.channel_id not in chosen:
            continue
        kept[msg.message_id] = msg
    with _lock:
        # Again under the lock (as add): a chat unpicked or disconnected while the
        # records were read was erased under it, so it is not put back.
        chosen = selection.selected(platform)
        entry = _store(platform)
        entry.messages = {k: m for k, m in kept.items() if m.channel_id in chosen}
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
    from service.platforms import names
    names.forget(platform)
    global _snapshot_seq
    with _lock:
        entry = _store(platform)
        if entry.timer is not None:
            entry.timer.cancel()
        _stores[platform] = fresh = _Platform(platform)
        fresh.loaded = True
        _snapshot_seq += 1
        seq = _snapshot_seq
    with _disk_lock:
        _written_seq[platform] = max(seq, _written_seq.get(platform, 0))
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
    """Display names of people on the connected chat apps, for cloud masking
    only (safety/cloud_mask._name_sources): senders of held messages, the
    names of picked one-to-one chats, and every name an adapter registered
    with names.register (DM partners, members, mention targets)."""
    from service.platforms import names as registered_names
    from service.platforms import selection
    found: set[str] = set()
    with _lock:
        for entry in _stores.values():
            found.update(m.sender_name for m in entry.messages.values()
                         if m.sender_name and m.direction == "in")
            found.update(m.channel_label for m in entry.messages.values()
                         if m.channel_label and m.channel_kind == "dm")
    for platform in PLATFORM_IDS:
        try:
            chosen = selection.selected(platform)
            found.update(c.label for c in selection.discovered(platform)
                         if c.kind == "dm" and c.label and c.id in chosen)
        except Exception:  # noqa: BLE001 - masking is best-effort
            pass
    found.update(registered_names.registered())
    return sorted(found)


def _reset_for_tests() -> None:
    with _lock:
        for entry in _stores.values():
            if entry.timer is not None:
                entry.timer.cancel()
        _stores.clear()
    # A save timer that already fired is no longer any entry's timer and may
    # still be writing. Wait it out, so nothing lands on disk after the caller
    # has cleaned up, then drop whatever it put back.
    for thread in threading.enumerate():
        if (isinstance(thread, threading.Timer) and thread.function is _write
                and thread is not threading.current_thread()):
            thread.cancel()
            thread.join(5)
    with _lock:
        _stores.clear()
