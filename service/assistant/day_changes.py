"""Has anything the Day is built from changed? A cheap answer, so the app rebuilds only then.

Building the Day re-reads every recent mail and text, which takes seconds of processor
time, and the app used to ask for it every 30 seconds whether or not anything was new.
``marker`` sums up what a Day was built from and goes out with it; ``changed`` compares
that with what Harbor holds now, in milliseconds and without building anything.

What it looks at is content, never when a source was last read: a sync that brings the
same mail again is not a change. It errs toward "changed" everywhere: a part that can't
be read, a marker from another run, or one it doesn't understand all mean a rebuild.
The app also rebuilds on its own every few minutes (DayRefreshPace.fullRead,
TodayView.swift), so whatever is missing here is late by that long at most, never lost.
Known to be missing: learned availability (behavior.db), an old message leaving the
window the Day looks at, and when the Brief was last checked.

A marker holds a keyed digest (the key is made anew each launch) and a time. It says
nothing about the mail, texts or events behind it.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import secrets
import sqlite3
import time
from pathlib import Path

_KEY = secrets.token_bytes(32)
_VERSION = "1"

# Bookkeeping in the proactive store's state that a cycle writes even when nothing it
# shows is different (cycle.save_state).
_STATE_BOOKKEEPING = frozenset({"as_of", "model_as_of", "build_at", "judged", "debug", "summaries",
                                "built_for", "idle_refresh_at", "idle_refresh_inputs"})


def _digest(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=repr)
    return hashlib.blake2b(text.encode("utf-8", "surrogatepass"), key=_KEY, digest_size=16).hexdigest()


# (the exact str object, its digest) per name. Mail and text caches are megabytes and
# are replaced, never edited, so the same object is the same content. Holding it costs
# no memory: the cache holds it too, and a replaced one is let go on the next look.
_texts: dict[str, tuple[str, str]] = {}


def _text(name: str, value: str) -> str:
    held = _texts.get(name)
    if held is None or held[0] is not value:
        held = _texts[name] = (value, _digest(value))
    return held[1]


def _stat(path: Path):
    try:
        found = path.stat()
    except FileNotFoundError:
        return None
    return found.st_mtime_ns, found.st_size, found.st_ino


def _schedule(store, day, timezone, now):
    from service.assistant.today import build_plan
    from service.assistant.daily_workspace_api import email_store
    from service.assistant.today_api import live_access
    state = store.today_snapshot(day, timezone)
    sources = build_plan(day, timezone, [], [], state["preferences"], state["sources"], now=now)["sources"]
    health = {name: (bool(h.get("ready")), h.get("state"), h.get("blocked"), h.get("reason"))
              for name, h in live_access(sources, now).items()}
    return (store.day_inputs(), health, store.undated_listing()[0].get("freshness"),
            sorted(map(repr, email_store().ignored(day, timezone))))


def _mail(store, day, timezone, now):
    from service import gmail_source
    from service.proactive import cycle, sources
    from service.tools import email_tools as mail
    snapshot = mail.raw_email_snapshot()
    # Mail.app's own copies as well as the composed ones: those leave out its rows for a
    # mailbox that is also linked to Google, and the Day reads both.
    found = [_text("mail:" + name, getattr(mail, name)) for name in
             ("_headers", "_history", "_raw_emails", "_swift_headers", "_swift_history", "_swift_raw",
              "_swift_folders", "_swift_junk")]
    found += [snapshot is not None, mail._email_available, mail._email_reason, mail.email_reason_kind(),
              mail.email_sync_state(), list(mail._swift_identity),
              # An account whose bodies weren't all read has its newer headers counted too.
              sorted(mail._incomplete_body_accounts()),
              dict(gmail_source._sent), sources.cached_native_sent(),
              # Which Google accounts count as read, and why the others don't: the Brief's all-clear.
              cycle.google_mail_status(now)]
    accounts = dict(mail._external_accounts)
    parts = [(address, part) for address in sorted(accounts)
             for part in ("headers", "history", "raw", "folders", "junk")]
    found += [(*key, _text("mail:%s:%s" % key, str(accounts[key[0]].get(key[1]) or ""))) for key in parts]
    # A disconnected account's mail is not kept here.
    for name in [n for n in list(_texts) if n.startswith("mail:") and n.count(":") > 1]:
        if name not in {"mail:%s:%s" % key for key in parts}:
            _texts.pop(name, None)
    if snapshot is None:
        # Only then does the Day go by how recently each account's headers were read.
        found.append(sorted((d["account"], d["source"], bool(d["fresh"]), bool(d["error"]))
                            for d in mail.email_source_details()))
    return found


def _messages(store, day, timezone, now):
    from service.tools import imessage_tools as texts
    return (_text("messages", texts._lines), texts.messages_sync_state(), texts.messages_unavailable_kind(),
            dict(texts._contacts))


def _notes(store, day, timezone, now):
    # Read directly: raw_notes_snapshot() would replace the one snapshot another reader may
    # be about to rely on (notes_tools.prepare_publication_witness).
    from service.tools import notes_tools as notes
    notes._purge_if_expired()
    with notes._publication_lock:
        started = notes._snapshot_started_at
        current = (notes._notes_origin == "live" and notes._receipt_available is True
                   and 0 <= now - started <= 20 * 60 and notes._received_at == notes._snapshot_at)
        return current, _text("notes", notes._notes), notes.notes_sync_state(), notes.notes_unavailable()


def _chats(store, day, timezone, now):
    """What Harbor holds in memory: the files under platforms/ are written seconds later,
    and again on every read that brings nothing."""
    from service.assistant.daily_workspace import _chat_selection_exists
    if not _chat_selection_exists():
        return None
    from service.assistant.chat_attention import platforms
    from service.platforms import selection
    from service.platforms import store as chats
    return [(pid, sorted(selection.selected(pid)), [m.to_dict() for m in chats.messages(pid)])
            for pid in platforms()]


_study_held: tuple[list, str] | None = None
_STUDY_STAMPS = frozenset({"updated_at", "created_at"})


def _study(store, day, timezone, now):
    """Every row of the Study database but its save times: an import saves each row again.
    Read only when the file changed; a write during the read shows on the next look."""
    global _study_held
    from service.study.store import study_path
    path = study_path()
    if not path.exists():
        return None
    files = [_stat(path), _stat(path.with_name(path.name + "-wal"))]
    if _study_held is None or _study_held[0] != files:
        with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
            tables = [name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            content = []
            for table in tables:
                cursor = db.execute(f'SELECT * FROM "{table}"')
                keep = [i for i, column in enumerate(cursor.description) if column[0] not in _STUDY_STAMPS]
                content.append((table, sorted(repr([row[i] for i in keep]) for row in cursor)))
        _study_held = (files, _digest(content))
    return _study_held[1]


def _google_tasks(store, day, timezone, now):
    from service import google_tasks_source
    return google_tasks_source.rows(), google_tasks_source.expired_accounts()


def _proactive(store, day, timezone, now):
    from service.proactive import cycle
    from service.proactive.store import store as proactive_store
    # "Working, 3 of 9", and what a build after a long gap still waits for: in memory only.
    working = (cycle.running(), dict(cycle._status["progress"]), cycle._status.get("error"),
               cycle._updating(), cycle._building())
    held = proactive_store()
    with held._lock:        # the live dicts, so no cycle can write them halfway through
        # An empty section and a missing one are the same: reading fills in the empty ones.
        return working, _digest([{k: v for k, v in held._read(name).items() if v and k not in _STATE_BOOKKEEPING}
                                 for name in ("state.json", "decisions.json")])


def _overviews(store, day, timezone, now):
    from service.assistant import mail_gists
    return _stat(mail_gists._PATH)


def _files(store, day, timezone, now):
    """Small settings written only when the person changes one: by file, unread."""
    from service.paths import moe_dir
    home = moe_dir()
    return [_stat(home / "advanced" / "settings.json"), _stat(home / "profile.json"),
            _stat(home / "user_hours.json")]


_PARTS = (_schedule, _mail, _messages, _notes, _chats, _google_tasks, _study, _proactive, _overviews, _files)


def digest(store, day: str, timezone: str, now: float) -> str | None:
    """What the Day for `day` would be built from now; None when a part can't be read."""
    try:
        return _digest([_digest(part(store, day, timezone, now)) for part in _PARTS] + [day, timezone])
    except Exception as exc:  # noqa: BLE001 - unknown is never "unchanged"
        print(f"[day_changes] not comparable: {type(exc).__name__}", flush=True)
        return None


_TURNS = frozenset({"start", "end", "due_ts"})


def _next_time(result: dict, now: float) -> float | None:
    """The next moment something in the Day turns: a block or a suggested slot starts or
    ends, something falls due."""
    soonest, waiting = None, [result]
    while waiting:
        item = waiting.pop()
        if isinstance(item, dict):
            waiting.extend(item.values())
            for field in _TURNS & item.keys():
                t = item[field]
                if (isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t)
                        and t > now and (soonest is None or t < soonest)):
                    soonest = float(t)
        elif isinstance(item, (list, tuple)):
            waiting.extend(item)
    return soonest


def marker(before: str | None, result: dict, now: float) -> str | None:
    """Goes out with a Day. `before` is the digest taken BEFORE the Day was built, so
    something that arrives while it is being built counts as a change afterwards."""
    if before is None:
        return None
    turn = _next_time(result, now)
    return f"{_VERSION}.{before}.{'' if turn is None else math.ceil(turn)}"


def changed(store, day: str, timezone: str, since: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    parts = since.split(".")
    if len(parts) != 3 or parts[0] != _VERSION:
        return True
    if parts[2]:
        try:
            if now >= int(parts[2]):
                return True
        except ValueError:
            return True
    current = digest(store, day, timezone, now)
    return current is None or not secrets.compare_digest(current.encode(), parts[1].encode())
