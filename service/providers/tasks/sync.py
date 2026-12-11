"""Keeps Harbor's reminders and one to-do list on a CalDAV account the same, when the
person has picked a list. Harbor's own file stays what rings, with or without a network.

Each pair remembers what both sides last agreed on (the "base"). A pass reads the list and
compares both sides with it, so it knows which side changed:
- one side changed: the other follows. Both changed the same field: the list's value wins,
  since the person's other devices already show it.
- finished or deleted on one side: the same on the other, unless the other was edited since.
- new on one side: added to the other, under an id made from the first one's, so a pass
  that was cut short finds what it had added instead of adding it twice.

A to-do that isn't in the list any more is asked for by its id before anything is removed
here. Nothing is removed on either side, and syncing stops until the person picks the list
again, when
- Harbor's file is missing, damaged, or an older copy than the one last synced, whatever the
  number: every save of it has a random id, and the newest one seen is kept here;
- no pair at all is left in the list (a reset server, an emptied list);
- most of many pairs vanish from one side at once.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from datetime import datetime

from service import paths
from service.linux import executors
from service.providers.calendar import recurrence
from service.providers.calendar.base import CalendarInfo, NotWritten, ProviderError, WriteUnknown
from service.providers.tasks import repeats
from service.providers.tasks.store import StoreError, reminders

_log = logging.getLogger(__name__)

EVERY_S = 300.0
# This many pairs gone from one side in one pass, and more than half of them, is a fault.
TOO_MANY_GONE = 5
_FIELDS = ("title", "due_ts", "due_date", "repeat")

_lock = threading.RLock()
_wake: asyncio.Event | None = None
_loop: asyncio.AbstractEventLoop | None = None
_lists: dict[str, list[CalendarInfo]] = {}
_state = {"error": "", "synced_at": 0.0, "skipped": 0}


class SyncError(Exception):
    """str(exc) is one plain sentence."""


class _Over(Exception):
    """The person stopped the sync, or picked another list, while a pass was running."""


# --- what is kept ---------------------------------------------------------------------

def _path():
    return paths.MOE_DIR / "reminders-sync.json"


def _read() -> dict:
    """{"account", "list", "name", "file": the newest save of Harbor's file seen (store.py),
    "links": {reminder id: {"uid", "base", "seen"}}} or {}."""
    with _lock:
        body = _raw()
        if not (isinstance(body, dict) and all(isinstance(body.get(k), str) for k in ("account", "list", "name"))
                and isinstance(body.get("links"), dict)):
            return {}
        return body


def _raw():
    try:
        return json.loads(_path().read_bytes())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        _log.warning("the reminder sync file could not be read, so nothing is synced")
        return {}


def _stopped() -> dict:
    """{"stopped": why Harbor stopped syncing by itself, "was": the account}, or {}."""
    with _lock:
        body = _raw()
    return body if isinstance(body, dict) and isinstance(body.get("stopped"), str) else {}


def _write(body: dict | None) -> None:
    with _lock:
        if body is None:
            _path().unlink(missing_ok=True)
        else:
            paths.private_write_bytes(_path(), json.dumps(body, ensure_ascii=False, allow_nan=False).encode())


def target() -> tuple[str, str, str] | None:
    """(account key, list id, list name) the person picked."""
    body = _read()
    return (body["account"], body["list"], body["name"]) if body else None


def choose(account: str, list_id: str) -> None:
    """Sync with this list from now on. What is on either side is kept and joined."""
    info = next((entry for entry in known_lists(account) if entry.id == list_id), None)
    if info is None or not info.writable:
        raise SyncError("Harbor can't change that list. Pick another one." if info else
                        "Harbor can't see that list any more.")
    if (picked := target()) and picked[:2] == (account, list_id):
        return
    _write({"account": account, "list": list_id, "name": info.name, "links": {}})
    _state.update(error="", synced_at=0.0, skipped=0)
    soon()


def stop() -> None:
    """Both sides keep what they have."""
    _write(None)
    _state.update(error="", synced_at=0.0, skipped=0)


def forget_account(key: str) -> None:
    _lists.pop(key, None)
    if ((picked := target()) and picked[0] == key) or _stopped().get("was") == key:
        stop()


def status() -> dict:
    picked = target()
    return {"target": {"account": picked[0], "list": picked[1], "name": picked[2]} if picked else None, **_state,
            "error": _state["error"] or _stopped().get("stopped", ""),
            "lists": [{"account": key, "list": info.id, "name": info.name, "writable": info.writable}
                      for key, infos in _lists.items() for info in infos]}


def known_lists(key: str) -> list[CalendarInfo]:
    """The account's to-do lists as last read. No network."""
    return list(_lists.get(key, []))


# --- comparing ------------------------------------------------------------------------

def _clean(title: str) -> str:
    return " ".join((title or "").split()) or "(untitled)"


def _local(row: dict) -> dict:
    """What syncs of a reminder. A snooze is this computer's own and doesn't."""
    due = None if row.get("due_date") or row.get("due_ts") is None else int(row["due_ts"])
    return {"title": _clean(row["title"]), "due_ts": due, "due_date": row.get("due_date") or "",
            "repeat": row.get("repeat") or ""}


def _remote(todo) -> dict:
    """The same of a to-do. ValueError when it repeats in a way Harbor can't follow."""
    due = None if todo.due_ts is None else int(todo.due_ts)
    repeat = ""
    if todo.rrule and (due is not None or todo.due_date):
        start = datetime.fromisoformat(todo.due_date) if todo.due_date else datetime.fromtimestamp(due)
        recurrence.parse_rule(todo.rrule)
        repeat = repeats.normalize(todo.rrule.strip().upper().removeprefix("RRULE:"), start)
    return {"title": _clean(todo.summary), "due_ts": due, "due_date": todo.due_date or "", "repeat": repeat}


def _merge(base: dict, here: dict, there: dict) -> dict:
    out = {}
    for group in (("title",), ("due_ts", "due_date", "repeat")):      # a due time and its repeat go together
        side = there if any(there[k] != base[k] for k in group) else here
        out.update({k: side[k] for k in group})
    return out


def uid_for(reminder_id: str) -> str:
    return f"harbor-{reminder_id}@harbor"


# --- one pass -------------------------------------------------------------------------

class _Pass:
    def __init__(self, provider, body: dict, store) -> None:
        self.provider, self.body, self.store = provider, body, store
        self.links: dict[str, dict] = body["links"]
        self.list_id: str = body["list"]
        self.changed_here = False
        self.skipped = 0

    async def local(self, work, *args, **more):
        self.changed_here = True
        return await asyncio.to_thread(work, *args, **more)

    async def rows(self) -> dict[str, dict]:
        """Harbor's reminders by id. SyncError when its file isn't the one last synced."""
        return self.same_file(*await asyncio.to_thread(self.store.snapshot))

    def same_file(self, saves: list[str], rows: list[dict]) -> dict[str, dict]:
        if self.links and self.body.get("file") not in saves:
            raise SyncError("Harbor's reminders file was lost, damaged or replaced by an older copy, so Harbor "
                            "stopped syncing and removed nothing. Pick the list again to join the two.")
        self.body["file"] = saves[-1] if saves else ""
        return {row["id"]: row for row in rows}

    async def link(self, row: dict, uid: str, base: dict) -> None:
        await self.rows()                        # the pair is only in saves from this one on
        self.links[row["id"]] = {"uid": uid, "base": base, "seen": row.get("updated_ts")}
        await asyncio.to_thread(self.save)

    async def unlink(self, reminder_id: str) -> None:
        await self.rows()
        self.links.pop(reminder_id, None)
        await asyncio.to_thread(self.save)

    def save(self) -> None:
        with _lock:
            now = _read()
            if (now.get("account"), now.get("list")) != (self.body["account"], self.list_id):
                raise _Over
            _write(self.body)

    async def run(self) -> None:
        before = self.body.get("file")
        await self.rows()
        if self.body["file"] != before:
            await asyncio.to_thread(self.save)
        page = await self.provider.read_todos(self.list_id)
        # One damaged to-do must not stop the others. Nothing is taken as gone from this answer
        # alone: each one missing is asked for below.
        self.skipped += not page.complete
        rows = await self.rows()
        there = {stored.todo.uid: stored for stored in page.todos}

        missing_here = [key for key in self.links if key not in rows]
        missing_there = [key for key, link in self.links.items() if link["uid"] not in there]
        gone, finished, unsure = {}, {}, set()
        for key in missing_there:                # finished, deleted, or only hidden from the list
            try:
                stored = await self.provider.find_todo(self.list_id, self.links[key]["uid"])
            except ProviderError:
                unsure.add(key)                  # damaged, or no answer: left as it is
                self.skipped += 1
                continue
            if stored is None:
                gone[key] = True
            elif stored.todo.done:
                finished[key] = stored
            else:
                there[stored.todo.uid] = stored
        for lost, where in ((missing_here, "Harbor"), (gone, self.body["name"])):
            still = [key for key in lost if not (key in gone and key in missing_here)]
            if len(still) >= TOO_MANY_GONE and len(still) * 2 > len(self.links):
                raise SyncError(f"Most of the synced reminders are gone from {where}, so Harbor stopped syncing "
                                "and removed nothing. Pick the list again to join the two.")
        ours = [key for key in gone if key in rows and rows[key].get("completed_ts") is None]
        if ours and all(key in gone or key in unsure for key in self.links):
            raise SyncError(f"None of the synced reminders are in {self.body['name']} any more, so Harbor stopped "
                            "syncing and removed nothing. Pick the list again to put them back there.")

        for key, link in list(self.links.items()):
            if key in unsure:
                continue
            try:
                if await self.pair(key, link, rows.get(key), there.get(link["uid"]), key in finished):
                    there.pop(link["uid"], None)
            except (NotWritten, WriteUnknown, executors.NotNow) as exc:
                # The next pass reads both sides again and goes on from what it finds.
                _log.info("a synced reminder has to wait for the next pass (%s)", type(exc).__name__)
                self.skipped += 1
        rows = await self.rows()
        await self.new_there(rows, there)
        await self.new_here(rows)

    async def there(self, write, *args) -> None:
        """One change on the server. Nobody waits for it, so no action's time limit applies
        (executors.unwaited); NotNow when Harbor is quitting."""
        with executors.unwaited():
            await write(*args)

    async def pair(self, key: str, link: dict, row: dict | None, stored, finished: bool) -> bool:
        """Whether the list's copy was finished or removed, so it is no longer one to add here."""
        base, uid = link["base"], link["uid"]
        if stored is None and (row is None or row.get("completed_ts") is not None):
            await self.unlink(key)               # over on both sides
            return True
        if row is None:
            same = _safe_remote(stored.todo) == base
            if same:
                await self.there(self.provider.delete_todo, stored)
            await self.unlink(key)               # edited there since: it comes back as a new one
            return same
        edited = row.get("updated_ts") != link["seen"] and _local(row) != base
        if stored is None:
            if finished or not edited:
                if not await self.local(_still, self.store, row):
                    return False                 # changed just now: the next pass decides
                await self.local(self.store.finish if finished else self.store.delete, key)
            await self.unlink(key)               # edited here since: it is added there again
            return False
        if row.get("completed_ts") is not None:
            await self.there(self.provider.update_todo, stored, _finish)
            await self.unlink(key)
            return True
        remote = _safe_remote(stored.todo)
        if remote is None:
            self.skipped += 1
            return False
        wanted = _merge(base, _local(row) if edited else base, remote)
        if wanted != remote:
            await self.there(self.provider.update_todo, stored, _edit(remote, wanted))
        if wanted != _local(row) and (edited or remote != base):
            row = await self.local(_set_local, self.store, row, wanted)
            if row is None:
                return False
        if wanted != base or row.get("updated_ts") != link["seen"]:
            await self.link(row, uid, wanted)
        return False

    async def new_there(self, rows: dict, there: dict) -> None:
        linked = {link["uid"] for link in self.links.values()}
        free = {row["id"]: row for row in rows.values()
                if row["id"] not in self.links and row.get("completed_ts") is None}
        for uid, stored in there.items():
            if uid in linked:
                continue
            state = _safe_remote(stored.todo)
            if state is None:
                self.skipped += 1
                continue
            # One this sync had added before it was cut short, else the same reminder on both sides.
            row = (next((r for r in free.values() if uid_for(r["id"]) == uid or r.get("action_id") == f"sync:{uid}"),
                        None) or next((r for r in free.values() if _local(r) == state), None))
            if row is None:
                # Open there but finished here, and no longer a pair: it was opened again.
                again = any(r.get("action_id") == f"sync:{uid}" for r in rows.values())
                row = await self.local(
                    self.store.create, state["title"], due_ts=state["due_ts"], due_date=state["due_date"] or None,
                    repeat=state["repeat"], notes=stored.todo.description[:4000], action_id="" if again else f"sync:{uid}")
            free.pop(row["id"], None)
            rows[row["id"]] = row
            # What differs is then the list's change, and the next pass brings it here.
            await self.link(row, uid, _local(row))

    async def new_here(self, rows: dict) -> None:
        from service.attention.detectors import local_timezone
        from service.providers.calendar import ical
        zone = await asyncio.to_thread(local_timezone)
        for row in rows.values():
            if row["id"] in self.links or row.get("completed_ts") is not None:
                continue
            state, uid = _local(row), uid_for(row["id"])
            try:
                data = ical.build_todo(uid, state["title"], description=row.get("notes") or "",
                                       due_ts=state["due_ts"], due_date=state["due_date"], time_zone=zone or "",
                                       rrule=state["repeat"], now=time.time())
                await self.there(self.provider.put_todo, self.list_id, uid, data)
            except (NotWritten, WriteUnknown, executors.NotNow, ValueError) as exc:
                _log.info("a reminder could not be added to the list yet (%s)", type(exc).__name__)
                self.skipped += 1
                continue
            await self.link(row, uid, state)


def _safe_remote(todo) -> dict | None:
    try:
        return _remote(todo)
    except (ValueError, OverflowError, OSError):
        return None


def _finish(calendar) -> None:
    """Finished here for good, so a repeat ends too."""
    from service.providers.calendar import ical
    ical.set_repeat(calendar, "", now=time.time())
    ical.complete_todo(calendar, now=time.time())


def _edit(remote: dict, wanted: dict):
    def edit(calendar) -> None:
        from service.attention.detectors import local_timezone
        from service.providers.calendar import ical
        now = time.time()
        if wanted["title"] != remote["title"]:
            ical.rename_todo(calendar, wanted["title"], now=now)
        if wanted["repeat"] != remote["repeat"] and not wanted["repeat"]:
            ical.set_repeat(calendar, "", now=now)
        if (wanted["due_ts"], wanted["due_date"]) != (remote["due_ts"], remote["due_date"]):
            ical.set_due(calendar, due_ts=wanted["due_ts"], due_date=wanted["due_date"],
                         time_zone=local_timezone() or "", now=now)
        if wanted["repeat"] != remote["repeat"] and wanted["repeat"]:
            ical.set_repeat(calendar, wanted["repeat"], now=now)
    return edit


def _still(store, row: dict) -> bool:
    """The reminder is as this pass read it."""
    now = store.get(row["id"])
    return now is not None and now.get("updated_ts") == row.get("updated_ts")


def _set_local(store, row: dict, wanted: dict) -> dict | None:
    """None when the reminder changed while this pass ran: the next one decides."""
    if not _still(store, row):
        return None
    if row.get("repeat") and not wanted["repeat"]:
        store.set_repeat(row["id"], "")
    after = store.update(row["id"], title=wanted["title"], due_ts=wanted["due_ts"],
                         due_date=wanted["due_date"] or None)
    if after is not None and wanted["repeat"] and after.get("repeat") != wanted["repeat"]:
        after = store.set_repeat(row["id"], wanted["repeat"])
    return after


# --- running --------------------------------------------------------------------------

async def _read_lists() -> None:
    from service.providers.calendar import accounts
    providers = [p for p in await asyncio.to_thread(accounts.providers) if hasattr(p, "read_todos")]
    for gone in set(_lists) - {p.key for p in providers}:
        _lists.pop(gone, None)
    for provider in providers:
        try:
            _lists[provider.key] = await provider.task_lists()
        except ProviderError:
            pass                                 # the calendar's own row says what is wrong


async def sync_once(store=reminders) -> bool:
    """One pass, when a list is picked. Whether it changed anything in Harbor."""
    from service.providers.calendar import accounts
    body = await asyncio.to_thread(_read)
    if not body:
        return False
    provider = next((p for p in await asyncio.to_thread(accounts.providers) if p.key == body["account"]), None)
    if provider is None or not hasattr(provider, "read_todos"):
        _state["error"] = "The account this list is on isn't connected any more."
        return False
    work = _Pass(provider, body, store)
    try:
        await work.run()
        _state.update(error="", synced_at=time.time(), skipped=work.skipped)
    except (SyncError, ProviderError, StoreError) as exc:
        _state["error"] = str(exc)
        if isinstance(exc, SyncError):
            await asyncio.to_thread(_pause, str(exc), body["account"])
    except _Over:
        pass
    return work.changed_here


def _pause(reason: str, account: str) -> None:
    """Off until the person picks a list. The reason is kept, so a restart doesn't hide it."""
    _write({"stopped": reason, "was": account})
    _state.update(error=reason, synced_at=0.0, skipped=0)


def soon() -> None:
    """Sync now. Safe from any thread; does nothing before `run` has started."""
    wake, loop = _wake, _loop
    if wake is not None and loop is not None and not loop.is_closed():
        loop.call_soon_threadsafe(wake.set)


async def run(store=reminders) -> None:
    """The background loop: soon after a change, and every few minutes."""
    global _wake, _loop
    from service.providers.tasks import feed
    _wake, _loop = asyncio.Event(), asyncio.get_running_loop()
    try:
        while True:
            _wake.clear()
            try:
                if await sync_once(store):
                    feed.post_soon()
                await _read_lists()
            except Exception as exc:  # noqa: BLE001 - one failed pass must not end the loop
                _log.warning("reminders could not be synced (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(_wake.wait(), EVERY_S)
                await asyncio.sleep(2)           # a few changes in a row are one pass
            except asyncio.TimeoutError:
                pass
    finally:
        _wake = _loop = None
