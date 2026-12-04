"""Which chats Harbor listens to, per platform.

One private JSON file, ~/.moe/platforms/selection.json (0600, atomic), holding
per platform the channels the adapter last discovered (ids, labels, kinds: no
message text) and the ids the owner selected. Default: nothing selected, so a
freshly connected platform stores nothing until the owner picks chats.

Deselecting a channel drops every stored message of it (store.drop_channels);
set_selected does that itself, so no caller can forget.
"""
from __future__ import annotations

import json
import threading

from service.paths import MOE_DIR, private_write_bytes
from service.platforms.base import PLATFORM_IDS, Channel

PATH = MOE_DIR / "platforms" / "selection.json"
# A Slack org or a big Discord server can list thousands; the picker and the
# file stay bounded.
MAX_CHANNELS = 2000

_lock = threading.RLock()
_state: dict | None = None


def _load() -> dict:
    global _state
    if _state is None:
        try:
            raw = json.loads(PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        _state = {pid: _clean(raw.get(pid) if isinstance(raw, dict) else None) for pid in PLATFORM_IDS}
    return _state


def _clean(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    channels = [Channel.from_dict(c) for c in (raw.get("channels") or []) if isinstance(c, dict)]
    channels = [c for c in channels if c.id][:MAX_CHANNELS]
    ids = {c.id for c in channels}
    selected = [str(s) for s in (raw.get("selected") or []) if str(s) in ids]
    revision = raw.get("revision")
    return {"channels": channels, "selected": selected,
            "revision": revision if isinstance(revision, int) and revision >= 0 else 0}


def _save() -> None:
    state = _load()
    data = {pid: {"channels": [c.to_dict() for c in entry["channels"]],
                  "selected": list(entry["selected"]), "revision": entry["revision"]}
            for pid, entry in state.items()}
    private_write_bytes(PATH, json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _check(platform: str) -> None:
    if platform not in PLATFORM_IDS:
        raise KeyError(platform)


def discovered(platform: str) -> list[Channel]:
    _check(platform)
    with _lock:
        return list(_load()[platform]["channels"])


def selected(platform: str) -> frozenset[str]:
    _check(platform)
    with _lock:
        return frozenset(_load()[platform]["selected"])


def is_selected(platform: str, channel_id: str) -> bool:
    return platform in PLATFORM_IDS and str(channel_id) in selected(platform)


def revision(platform: str) -> int:
    _check(platform)
    with _lock:
        return _load()[platform]["revision"]


def channel_label(platform: str, channel_id: str) -> str:
    for channel in discovered(platform):
        if channel.id == channel_id:
            return channel.label
    return ""


def set_discovered(platform: str, channels: list[Channel]) -> list[str]:
    """Replace the discovered list. A selected channel the account can no
    longer see is deselected (and its messages dropped). Returns those ids."""
    _check(platform)
    unique: dict[str, Channel] = {}
    for channel in channels:
        if channel.id and channel.id not in unique:
            unique[channel.id] = channel
    with _lock:
        entry = _load()[platform]
        entry["channels"] = list(unique.values())[:MAX_CHANNELS]
        ids = {c.id for c in entry["channels"]}
        gone = [s for s in entry["selected"] if s not in ids]
        entry["selected"] = [s for s in entry["selected"] if s in ids]
        _save()
    if gone:
        from service.platforms import store
        store.drop_channels(platform, gone)
    return gone


def set_selected(platform: str, channel_ids, *, revision_number: int | None = None) -> dict:
    """Make exactly `channel_ids` the selection (unknown ids are ignored).
    Messages of every channel that was selected and no longer is are erased.
    Returns {"selected": [...], "removed": [...], "revision": n, "applied": bool}.

    `revision_number` older than the one held is a late retry of a change that
    was already superseded: it is ignored ("applied": False) and the result is
    the selection and revision held now, so it can never undo a newer choice."""
    _check(platform)
    wanted = [str(c) for c in (channel_ids or [])]
    with _lock:
        entry = _load()[platform]
        if (isinstance(revision_number, int) and not isinstance(revision_number, bool)
                and revision_number < entry["revision"]):
            return {"selected": list(entry["selected"]), "removed": [],
                    "revision": entry["revision"], "applied": False}
        known = {c.id for c in entry["channels"]}
        new = list(dict.fromkeys(c for c in wanted if c in known))
        removed = [s for s in entry["selected"] if s not in new]
        entry["selected"] = new
        if isinstance(revision_number, int) and revision_number >= 0:
            entry["revision"] = revision_number
        _save()
        result = {"selected": list(new), "removed": removed, "revision": entry["revision"], "applied": True}
    if removed:
        from service.platforms import store
        store.drop_channels(platform, removed)
    return result


def clear(platform: str) -> None:
    """Forget the discovered list and the selection (disconnect & erase)."""
    _check(platform)
    with _lock:
        _load()[platform] = _clean(None)
        _save()


def _reset_for_tests() -> None:
    global _state
    with _lock:
        _state = None
