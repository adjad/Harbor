"""Which chats Harbor listens to, per platform.

One private JSON file, ~/.moe/platforms/selection.json (0600, atomic), holding
per platform the channels the adapter last discovered (ids, labels, kinds: no
message text), the ids the owner selected, and which picked chats the last
complete listing no longer showed ("missing": kept, shown as not found, for the
owner to remove; never erased silently). Default: nothing selected, so a
freshly connected platform stores nothing until the owner picks chats.

A discovery only retires chats it saw in full (base.Discovery): a partial one
never removes anything outside the groups it listed completely.

Deselecting a channel drops every stored message of it (store.drop_channels)
and the chat's words from what auto-add recorded (_forget_quotes); set_selected
does both itself, and clear() does the second for the whole app, so no caller
can forget.
"""
from __future__ import annotations

import json
import threading
import traceback

from service.paths import MOE_DIR, private_write_bytes
from service.platforms.base import PLATFORM_IDS, Channel, Discovery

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
    missing = [str(s) for s in (raw.get("missing") or []) if str(s) in selected]
    revision = raw.get("revision")
    return {"channels": channels, "selected": selected, "missing": missing,
            "revision": revision if isinstance(revision, int) and revision >= 0 else 0}


def _save() -> None:
    state = _load()
    data = {pid: {"channels": [c.to_dict() for c in entry["channels"]],
                  "selected": list(entry["selected"]), "missing": list(entry["missing"]),
                  "revision": entry["revision"]}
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


def channel(platform: str, channel_id: str) -> Channel | None:
    for found in discovered(platform):
        if found.id == channel_id:
            return found
    return None


def channel_label(platform: str, channel_id: str) -> str:
    found = channel(platform, channel_id)
    return found.label if found is not None else ""


def missing(platform: str) -> frozenset[str]:
    """Picked chats the last complete listing did not show (not found)."""
    _check(platform)
    with _lock:
        return frozenset(_load()[platform]["missing"])


def is_missing(platform: str, channel_id: str) -> bool:
    return platform in PLATFORM_IDS and str(channel_id) in missing(platform)


def set_discovered(platform: str, channels, *, complete: bool = True,
                   complete_groups=()) -> list[str]:
    """Merge a discovery into the discovered list. Returns the picked ids that
    are now marked not found.

    `channels` is a list of Channel or a base.Discovery (whose own `complete`
    and `complete_groups` then apply). Only what was listed in full can retire
    a chat: with `complete`, every chat; otherwise only chats whose group_id is
    in `complete_groups`. Inside that scope an unpicked chat that is no longer
    listed is dropped from the picker, and a picked one is KEPT, selected, with
    its messages, and marked not found until the owner removes it or it comes
    back. Outside that scope nothing is removed or changed. Names are cleaned
    (names.clean_name) whichever way the Channel was built."""
    _check(platform)
    if isinstance(channels, Discovery):
        complete, complete_groups, channels = channels.complete, channels.complete_groups, channels.channels
    complete = complete is True
    groups = frozenset(str(g) for g in (complete_groups or ()) if str(g))
    unique: dict[str, Channel] = {}
    for found in channels or ():
        if isinstance(found, Channel):
            found = found.cleaned()
            if found.id and found.id not in unique:
                unique[found.id] = found
    with _lock:
        entry = _load()[platform]
        chosen = set(entry["selected"])

        def in_scope(old: Channel) -> bool:
            return complete or (bool(old.group_id) and old.group_id in groups)

        kept = list(unique.values())
        newly_missing: list[str] = []
        for old in entry["channels"]:
            if old.id in unique:
                continue
            if not in_scope(old):
                kept.append(old)                       # not looked at: unchanged
            elif old.id in chosen:
                kept.append(old)                       # picked and gone: not found
                if old.id not in entry["missing"]:
                    newly_missing.append(old.id)
        missing_now = [s for s in entry["missing"] if s not in unique] + newly_missing
        # Bounded, but never by dropping a picked chat.
        if len(kept) > MAX_CHANNELS:
            picked = [c for c in kept if c.id in chosen]
            others = [c for c in kept if c.id not in chosen][:max(0, MAX_CHANNELS - len(picked))]
            keep_ids = {c.id for c in picked} | {c.id for c in others}
            kept = [c for c in kept if c.id in keep_ids]
        entry["channels"] = kept
        entry["missing"] = [s for s in dict.fromkeys(missing_now) if s in chosen]
        _save()
        return [s for s in entry["missing"] if s in newly_missing]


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
        # A not-found chat the owner removed is gone from the picker too.
        entry["channels"] = [c for c in entry["channels"]
                             if not (c.id in removed and c.id in entry["missing"])]
        entry["missing"] = [s for s in entry["missing"] if s in new]
        if isinstance(revision_number, int) and revision_number >= 0:
            entry["revision"] = revision_number
        _save()
        result = {"selected": list(new), "removed": removed, "revision": entry["revision"], "applied": True}
    if removed:
        from service.platforms import store
        store.drop_channels(platform, removed)
        _forget_quotes(platform, removed)
    return result


def clear(platform: str) -> None:
    """Forget the discovered list and the selection (disconnect & erase), and
    every quote auto-add kept from the app's chats."""
    _check(platform)
    with _lock:
        entry = _load()[platform]
        known = [*entry["selected"], *entry["missing"], *(c.id for c in entry["channels"])]
        _load()[platform] = _clean(None)
        _save()
    _forget_quotes(platform, known, whole_app=True)


def _forget_quotes(platform: str, channel_ids, *, whole_app: bool = False) -> None:
    """Scrub what auto-add recorded from these chats (ProactiveStore.forget_chat_quotes).
    `whole_app`: also every record that names the app, for chats no longer listed."""
    try:
        from service.proactive import sources
        from service.proactive.store import store as proactive_store
        app = None
        if whole_app:
            from service.platforms import registry
            adapter = registry.get(platform)
            app = adapter.label if adapter is not None else None
        proactive_store().forget_chat_quotes({sources.chat_item_id(platform, c) for c in channel_ids}, app=app)
    except Exception:  # noqa: BLE001 - never blocks unpicking; Disconnect & erase scrubs the whole app
        traceback.print_exc()


def _reset_for_tests() -> None:
    global _state
    with _lock:
        _state = None
