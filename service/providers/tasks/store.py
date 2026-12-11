"""Harbor's own reminders on Linux: one private JSON file, read and written whole.

The commitments store (service/assistant/store.py) stays what every screen and tool
reads. This file is the source behind it, the way an account is behind the calendar:
executor.py changes it, feed.py posts it, and only then does anything else see it.

A reminder has a due time, a due date without a time, or neither. A repeating one is a
single record: finishing it, or leaving it until the next one is near, moves it to its
next time. Snoozing is kept apart from the due time, so it never moves the series.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import os
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from service import paths
from service.providers.tasks import repeats

_log = logging.getLogger(__name__)

PREFIX = "harbor-reminder:"
# A finished reminder is kept this long, so "what did I finish" and a repeated receipt
# can still be answered.
KEEP_DONE_S = 60 * 86400.0
_VERSION = 1
# The file remembers this many of its own last saves, each by a random id. The sync keeps the
# newest one it has seen, so it can tell this file from a new one or an old copy of it.
_SAVES = 500


class StoreError(Exception):
    """The file could not be read or written. ``str(exc)`` is one plain sentence."""


class ReminderStore:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._items: dict[str, dict] | None = None
        self._saves: list[str] = []
        self._stamp: tuple | None = None

    @property
    def path(self) -> Path:
        return self._path or paths.MOE_DIR / "reminders.json"

    # --- the file -------------------------------------------------------------

    def _file_stamp(self) -> tuple | None:
        try:
            info = os.stat(self.path)
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_mtime_ns, info.st_size

    def _load(self) -> dict[str, dict]:
        """The records, read again only when the file is not the one last seen."""
        try:
            stamp = self._file_stamp()
            if self._items is not None and stamp == self._stamp:
                return self._items
            if stamp is None:
                self._items, self._saves, self._stamp = {}, [], None
                return self._items
            raw = self.path.read_bytes()
        except OSError as exc:
            raise StoreError("Harbor couldn't open its reminders file.") from exc
        try:
            body = json.loads(raw)
            rows = body["reminders"]
            if not isinstance(rows, list):
                raise ValueError("not a list")
            if body.get("version", 1) > _VERSION:
                raise StoreError("The reminders file was written by a newer version of Harbor.")
            items = {row["id"]: row for row in rows if _usable(row)}
            saves = [save for save in body.get("saves") or [] if isinstance(save, str)]
            if len(items) < len(rows):
                saves = []               # a damaged record is not one the person deleted
        except StoreError:
            raise
        except (ValueError, KeyError, TypeError) as exc:
            # Never overwritten: it is set aside, so what is in it can still be recovered.
            aside = self.path.with_name(f"{self.path.name}.damaged-{int(time.time())}")
            try:
                os.replace(self.path, aside)
            except OSError:
                raise StoreError("Harbor couldn't read its reminders file.") from exc
            _log.error("the reminders file was damaged and was set aside")
            items, saves, stamp = {}, [], None
        self._items, self._saves, self._stamp = items, saves, stamp
        return items

    def _change(self, edit):
        """Run `edit(items)` on a copy and write it. Nothing changes in memory, and the
        error propagates, unless the new file is safely on disk."""
        with self._lock:
            items = copy.deepcopy(self._load())
            result = edit(items)
            cutoff = time.time() - KEEP_DONE_S
            items = {key: row for key, row in items.items()
                     if row.get("completed_ts") is None or row["completed_ts"] > cutoff}
            saves = [*self._saves, uuid.uuid4().hex[:12]][-_SAVES:]
            data = json.dumps({"version": _VERSION, "saves": saves, "reminders": list(items.values())},
                              ensure_ascii=False, allow_nan=False, indent=1).encode("utf-8")
            try:
                paths.private_write_bytes(self.path, data)
            except OSError as exc:
                raise StoreError("Harbor couldn't save its reminders file.") from exc
            self._items, self._saves, self._stamp = items, saves, self._file_stamp()
            return copy.deepcopy(result)

    # --- reading --------------------------------------------------------------

    def get(self, source_id: str) -> dict | None:
        with self._lock:
            row = self._load().get(_bare(source_id))
            return copy.deepcopy(row) if row else None

    def open(self) -> list[dict]:
        with self._lock:
            return [copy.deepcopy(row) for row in self._load().values()
                    if row.get("completed_ts") is None]

    def all(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(list(self._load().values()))

    def snapshot(self) -> tuple[list[str], list[dict]]:
        """The ids of the file's last saves, oldest first, and every record, read together."""
        with self._lock:
            rows = copy.deepcopy(list(self._load().values()))
            return list(self._saves), rows

    def by_action(self, action_id: str) -> dict | None:
        with self._lock:
            for row in self._load().values():
                if row.get("action_id") == action_id:
                    return copy.deepcopy(row)
        return None

    # --- changing -------------------------------------------------------------

    def create(self, title: str, *, kind: str = "reminder", due_ts: float | None = None,
               due_date: str | None = None, repeat: str = "", notes: str = "",
               action_id: str = "", now: float | None = None) -> dict:
        """A second call for the same `action_id` returns the first one's reminder."""
        now = time.time() if now is None else now

        def edit(items):
            if action_id:
                for row in items.values():
                    if row.get("action_id") == action_id:
                        return row
            row = {"id": uuid.uuid4().hex, "title": title, "notes": notes, "kind": kind,
                   "due_ts": due_ts, "due_date": due_date, "repeat": "", "series_start": None,
                   "snoozed_until": None, "rang_for": None, "completed_ts": None,
                   "created_ts": now, "updated_ts": now, "action_id": action_id}
            if due_ts is not None and due_ts <= now:
                row["rang_for"] = due_ts         # added late on purpose: nothing was missed
            _set_repeat(row, repeat)
            items[row["id"]] = row
            return row
        return self._change(edit)

    def update(self, source_id: str, *, title: str, due_ts: float | None = None,
               due_date: str | None = None, now: float | None = None) -> dict | None:
        now = time.time() if now is None else now

        def edit(items):
            row = items.get(_bare(source_id))
            if row is None or row.get("completed_ts") is not None:
                return None
            moved = (row.get("due_ts"), row.get("due_date")) != (due_ts, due_date)
            row.update(title=title, due_ts=due_ts, due_date=due_date, snoozed_until=None,
                       updated_ts=now)
            if moved:
                row["rang_for"] = due_ts if due_ts is not None and due_ts <= now else None
                _set_repeat(row, row.get("repeat") or "")
            return row
        return self._change(edit)

    def set_repeat(self, source_id: str, rule: str, now: float | None = None) -> dict | None:
        """`rule` is an RRULE value ("FREQ=DAILY"), or "" to stop repeating. ValueError
        when the reminder has no due time to repeat from."""
        now = time.time() if now is None else now

        def edit(items):
            row = items.get(_bare(source_id))
            if row is None or row.get("completed_ts") is not None:
                return None
            _set_repeat(row, rule)
            row["updated_ts"] = now
            return row
        return self._change(edit)

    def snooze(self, source_id: str, until: float, now: float | None = None) -> dict | None:
        now = time.time() if now is None else now

        def edit(items):
            row = items.get(_bare(source_id))
            if row is None or row.get("completed_ts") is not None:
                return None
            row.update(snoozed_until=float(until), rang_for=None, updated_ts=now)
            return row
        return self._change(edit)

    def complete(self, source_id: str, now: float | None = None) -> dict | None:
        """Finish it. A repeating one is finished for this time (``done_due``) and moves to
        its next; one whose series has ended is finished for good."""
        now = time.time() if now is None else now

        def edit(items):
            row = items.get(_bare(source_id))
            if row is None or row.get("completed_ts") is not None:
                return row
            row["done_due"], row["done_ts"] = due(row), now
            row["updated_ts"] = now
            following = _after(row, max(now, _series_due(row))) if row.get("repeat") else None
            if following is None:
                row["completed_ts"] = now
            else:
                _move_to(row, following)
            return row
        return self._change(edit)

    def finish(self, source_id: str, now: float | None = None) -> dict | None:
        """Finish it for good, a repeating one too: its series was ended elsewhere."""
        now = time.time() if now is None else now

        def edit(items):
            row = items.get(_bare(source_id))
            if row is not None and row.get("completed_ts") is None:
                row.update(done_due=due(row), done_ts=now, completed_ts=now, updated_ts=now)
            return row
        return self._change(edit)

    def delete(self, source_id: str) -> bool:
        def edit(items):
            return items.pop(_bare(source_id), None) is not None
        return self._change(edit)

    def mark_rang(self, source_id: str, when: float) -> None:
        row = self.get(source_id)
        if row is None or row.get("rang_for") == when:
            return

        def edit(items):
            if (current := items.get(_bare(source_id))) is not None:
                current["rang_for"] = when
        self._change(edit)

    def roll(self, now: float | None = None) -> int:
        """Move repeating reminders left undone on to the time that matters now."""
        now = time.time() if now is None else now
        moves = {row["id"]: target for row in self.open()
                 if row.get("repeat") and (target := _due_now(row, now)) is not None}
        if not moves:
            return 0

        def edit(items):
            for key, target in moves.items():
                if key in items and items[key].get("completed_ts") is None:
                    _move_to(items[key], target)
            return len(moves)
        return self._change(edit)

    def owed(self, source_id: str, when: float) -> bool:
        """It was set before `when`, is still due then, and has not rung for it."""
        try:
            row = self.get(source_id)
        except StoreError:
            return False
        return (row is not None and row.get("completed_ts") is None and due(row) == when
                and row.get("rang_for") != when and (row.get("created_ts") or 0) <= when)

    def missed(self, now: float, *, after: float, within: float) -> list[dict]:
        """Open reminders whose time passed more than `after` and less than `within`
        seconds ago and that never rang: the computer was asleep or Harbor was closed."""
        return sorted((row for row in self.open()
                       if (when := due(row)) is not None and not row.get("due_date")
                       and after < now - when < within and row.get("rang_for") != when), key=due)


def _usable(row) -> bool:
    if not (isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]
            and isinstance(row.get("title"), str) and row["title"].strip()):
        return False
    for key in ("due_ts", "snoozed_until", "completed_ts", "created_ts"):
        value = row.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                  or not math.isfinite(value)):
            return False
    return True


def _bare(source_id: str) -> str:
    return str(source_id or "").removeprefix(PREFIX)


def source_id(row: dict) -> str:
    return PREFIX + row["id"]


def due(row: dict) -> float | None:
    """When it is due now: the snoozed time, the set time, or the last minute of its day."""
    if row.get("due_date"):
        day = datetime.combine(date.fromisoformat(row["due_date"]), datetime.min.time())
        return (day + timedelta(days=1, minutes=-1)).timestamp()
    if row.get("snoozed_until") is not None:
        return float(row["snoozed_until"])
    return None if row.get("due_ts") is None else float(row["due_ts"])


# --- repeating ----------------------------------------------------------------
# The series is kept as local wall-clock time, so "every day at 9" stays at 9 when the
# clocks change.

def _set_repeat(row: dict, rule: str) -> None:
    if not rule:
        row["repeat"], row["series_start"] = "", None
        return
    if row.get("due_ts") is None and not row.get("due_date"):
        raise ValueError("a repeating reminder needs a date or a time to start from")
    start = _local_due(row)
    row["repeat"], row["series_start"] = repeats.normalize(rule, start), start.isoformat()


def _local_due(row: dict) -> datetime:
    if row.get("due_date"):
        return datetime.combine(date.fromisoformat(row["due_date"]), datetime.min.time())
    return datetime.fromtimestamp(row["due_ts"]).replace(microsecond=0)


def _series_due(row: dict) -> float:
    """The current occurrence's own time, whatever it was snoozed to."""
    return _local_due(row).timestamp()


def _after(row: dict, moment: float) -> datetime | None:
    start = datetime.fromisoformat(row["series_start"])
    return repeats.next_after(row["repeat"], start, datetime.fromtimestamp(moment))


def _move_to(row: dict, when: datetime) -> None:
    if row.get("due_date"):
        row["due_date"] = when.date().isoformat()
    else:
        row["due_ts"] = when.timestamp()
    row["snoozed_until"] = row["rang_for"] = None


def _due_now(row: dict, now: float) -> datetime | None:
    """The occurrence an undone repeating reminder should move to, or None to leave it.

    Yesterday's becomes today's once today starts, so Day shows today's time. It keeps at
    least an hour as itself, and it never hides one whose time has come."""
    if row.get("snoozed_until") is not None and row["snoozed_until"] > now:
        return None
    current, target = _local_due(row), None
    # After weeks away, start near now instead of stepping through every one in between.
    far = datetime.fromtimestamp(now) - timedelta(days=2)
    after = max(current, far)
    for _ in range(200):
        following = _after(row, after.timestamp())
        if following is None:
            break
        day = following.replace(hour=0, minute=0, second=0)
        opens = day if row.get("due_date") else min(
            following, max(day, (target or current) + timedelta(hours=1)))
        if opens.timestamp() > now:
            break
        target = after = following
    return target


reminders = ReminderStore()
