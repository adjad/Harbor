"""Every connected contacts source, unioned, and the snapshot the message and mail tools read.

The snapshot is pushed in this process through service/tools/imessage_tools.apply_contacts_sync,
the same function the Mac app's ContactsReader posts to, and follows its rules:

- the revision is the stored one plus one, so a restart never starts below what was applied;
- an empty snapshot is sent only when every enabled source answered and was truly empty. A source
  that fails keeps its last good rows, so one down server (or a sign-in that ran out) never wipes
  the people already known. Those rows are held in memory only: after a restart a source that is
  still down contributes nothing until it answers, the sources that did answer are pushed, and if
  none did there is nothing to push and the list is simply not current;
- the first push is at start, then every 6 hours, then whenever something changed;
- when no source is enabled the snapshot says contacts are off.

People are matched across sources by their numbers and addresses (the same rules as
ContactsReader.swift): two cards with one name that share a number or address are one person;
two people with one name are told apart by a short label ("Chris (…0142)"); a number two
different people hold shows both names. Mail correspondents (correspondents.py) are never added.

Which sources are on is kept in MOE_DIR/"contacts_sources.json": names, addresses and settings,
never a password.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from service import paths
from service.providers.contacts import store
from service.providers.contacts.base import ContactSource, ContactsError, Person, clean_text, normalize_handle

log = logging.getLogger(__name__)

INTERVAL = 6 * 3600
READ_TIMEOUT = 300
MAX_PEOPLE = 100_000


# --- which sources ------------------------------------------------------------------------

_cfg_lock = threading.RLock()
_instances: dict[str, tuple[tuple, ContactSource]] = {}


def config_path() -> Path:
    return paths.MOE_DIR / "contacts_sources.json"


def _read_config() -> dict:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    items = data.get("sources") if isinstance(data, dict) else None
    clean = {}
    for key, item in (items if isinstance(items, dict) else {}).items():
        if isinstance(key, str) and isinstance(item, dict) and item.get("kind") in ("carddav", "folder", "harbor",
                                                                                     "google", "microsoft"):
            clean[key] = {k: v for k, v in item.items() if isinstance(v, (str, bool))}
    return clean


def _write_config(items: dict) -> None:
    paths.private_write_bytes(config_path(), json.dumps({"version": 1, "sources": items}, indent=1,
                                                         sort_keys=True).encode("utf-8"))


def _enabled(items: dict, source_id: str, default: bool = True) -> bool:
    item = items.get(source_id)
    return item.get("enabled") is not False if item else default


def sources(*, only_enabled: bool = True) -> list[ContactSource]:
    """Every source that can be read now: Harbor's own, what was added, and each Google or
    Microsoft account that allowed contacts. Instances are kept, so a source keeps what it learned between reads."""
    from service.providers.contacts import carddav, google, microsoft
    with _cfg_lock:
        items = _read_config()
    found: list[tuple[tuple, ContactSource]] = [(("harbor",), store.StoreSource())]
    for key, item in sorted(items.items()):
        try:
            if item["kind"] == "carddav":
                url = carddav.validate_url(str(item.get("url") or ""))
                user = str(item.get("username") or "")
                fingerprint = ("carddav", url, user, str(item.get("title") or ""))
                found.append((fingerprint, carddav.CardDavSource(url, user, title=str(item.get("title") or ""))))
            elif item["kind"] == "folder":
                fingerprint = ("folder", str(item.get("path") or ""), str(item.get("title") or ""))
                found.append((fingerprint, store.FolderSource(str(item.get("path") or ""), key,
                                                               str(item.get("title") or ""))))
        except ContactsError:
            continue
    try:
        from service import gmail_source
        for address in sorted(gmail_source.connected_accounts()):
            candidate = google.GoogleSource(address)
            if candidate.can_read():
                found.append((("google", address), candidate))
    except Exception:  # noqa: BLE001 - no Google accounts is not an error here
        pass
    try:
        found += [(("microsoft", source.address), source) for source in microsoft.sources()]
    except Exception:  # noqa: BLE001 - nor is no Microsoft account
        pass
    out, live = [], set()
    for fingerprint, fresh in found:
        held = _instances.get(fresh.id)
        source = held[1] if held and held[0] == fingerprint else fresh
        _instances[fresh.id] = (fingerprint, source)
        live.add(fresh.id)
        if not only_enabled or _enabled(items, source.id, True):
            out.append(source)
    for stale in set(_instances) - live:
        _instances.pop(stale, None)
    return out


def add_carddav(url: str, username: str, title: str = "") -> str:
    """List a CardDAV account (its password is saved separately). Returns its source id."""
    from service.providers.contacts import carddav
    address = carddav.validate_url(url)
    user = str(username or "").strip()
    if not user or ":" in user or user != clean_text(user, 200):
        raise ContactsError("That isn't a username Harbor can use.", "invalid")
    source = carddav.CardDavSource(address, user, title=clean_text(title, 80))
    with _cfg_lock:
        items = _read_config()
        items[source.id] = {"kind": "carddav", "url": address, "username": user, "title": clean_text(title, 80),
                            "enabled": True}
        _write_config(items)
    notify_changed()
    return source.id


async def connect_carddav(url: str, username: str, password: str, title: str = "") -> str:
    """Save the password, prove the sign-in by reading the address book, then list the account.
    Nothing is listed or kept when either step fails."""
    from service.linux import secrets
    from service.providers.contacts import carddav
    address = carddav.validate_url(url)
    source = carddav.CardDavSource(address, str(username).strip(), title=clean_text(title, 80))
    account = secrets.account_for("carddav", f"{source.username}@{source.host}")
    try:
        before = await secrets.aget(carddav.SECRET_SERVICE, account)
        await secrets.aset(carddav.SECRET_SERVICE, account, password, label=f"Harbor contacts: {source.username}")
    except secrets.SecretsError as exc:
        raise ContactsError(str(exc), "secret_store_unavailable") from None
    try:
        await source.read()
    except ContactsError:
        # A mistyped password must not cost the one that worked.
        try:
            if before:
                await secrets.aset(carddav.SECRET_SERVICE, account, before,
                                   label=f"Harbor contacts: {source.username}")
            else:
                await secrets.adelete(carddav.SECRET_SERVICE, account)
        except secrets.SecretsError:
            pass
        raise
    return add_carddav(address, source.username, title)


def add_folder(path: str, title: str = "") -> str:
    folder = Path(str(path or "")).expanduser()
    if not folder.is_dir():
        raise ContactsError("That folder isn't there.", "not_found")
    source_id = "folder:" + hashlib.sha1(str(folder).encode()).hexdigest()[:10]
    with _cfg_lock:
        items = _read_config()
        items[source_id] = {"kind": "folder", "path": str(folder), "title": clean_text(title, 80) or folder.name,
                            "enabled": True}
        _write_config(items)
    notify_changed()
    return source_id


def set_enabled(source_id: str, enabled: bool) -> None:
    with _cfg_lock:
        items = _read_config()
        prefix = source_id.partition(":")[0]
        items.setdefault(source_id, {"kind": prefix if prefix in ("google", "microsoft") else "harbor"})
        items[source_id]["enabled"] = bool(enabled)
        _write_config(items)
    notify_changed()


def remove(source_id: str) -> bool:
    with _cfg_lock:
        items = _read_config()
        gone = items.pop(source_id, None)
        if gone is not None:
            _write_config(items)
    _instances.pop(source_id, None)
    notify_changed()
    return gone is not None


async def disconnect(source_id: str) -> None:
    """Remove a CardDAV account with its password, or stop reading a folder. The people go
    from Harbor first; ContactsError when the password could not be deleted."""
    entry = _read_config().get(source_id)
    if entry is None:
        raise ContactsError("That isn't connected.", "not_found")
    remove(source_id)
    instance().forget(source_id)
    if entry.get("kind") != "carddav":
        return
    from service.linux import secrets
    from service.providers.contacts import carddav
    host = carddav.CardDavSource(str(entry["url"]), str(entry["username"])).host
    who = f"{entry['username']}@{host}"
    try:
        await secrets.adelete(carddav.SECRET_SERVICE, secrets.account_for("carddav", who))
    except secrets.SecretsError:
        raise ContactsError("The contacts were removed, but their saved password couldn't be deleted. "
                            "Unlock your saved passwords, then delete it there.", "secret_store_unavailable") from None


# --- the snapshot -------------------------------------------------------------------------

Card = tuple[str, list[str], list[str]]        # name, phones, emails


def _hint(card: Card) -> str:
    for phone in card[1]:
        digits = normalize_handle(phone)
        if digits:
            return "…" + digits[-4:]
    return next((e.strip() for e in card[2] if e.strip()), "")


def resolve_handles(cards: list[Card]) -> tuple[dict[str, str], dict[str, list[str]], dict[int, str]]:
    """(handle -> name, handle -> every name holding it, card index -> its label). A port of
    ContactsReader.resolveHandles."""
    people: dict[str, list[tuple[set, list]]] = {}
    for index, (name, phones, emails) in enumerate(cards):
        handles = {h for h in (normalize_handle(x) for x in (*phones, *emails)) if h}
        if not handles:
            continue
        key = name.strip().lower()
        groups = people.get(key, [])
        merged = (set(handles), [index])
        for at in reversed(range(len(groups))):
            if not groups[at][0].isdisjoint(handles):
                merged[0].update(groups[at][0])
                merged[1].extend(groups[at][1])
                del groups[at]
        merged[1].sort()
        groups.append(merged)
        people[key] = groups
    labels: dict[int, str] = {}
    for key in sorted(people):
        groups = people[key]
        if len(groups) < 2:
            continue
        taken: set[str] = set()
        for _, members in groups:
            first = cards[members[0]]
            hint = _hint(first)
            label, count = f"{first[0]} ({hint})", 2
            while label.lower() in taken:
                label = f"{first[0]} ({hint} {count})"
                count += 1
            taken.add(label.lower())
            for member in members:
                labels[member] = label
    mapping: dict[str, str] = {}
    holders: dict[str, list[str]] = {}
    forms: dict[str, list[str]] = {}
    for index, (name, phones, emails) in enumerate(cards):
        shown = labels.get(index, name)
        for raw in (*phones, *emails):
            key = normalize_handle(raw)
            if not key or not raw.strip():
                continue
            mapping[raw] = shown
            if raw not in forms.setdefault(key, []):
                forms[key].append(raw)
            if not any(h.lower() == shown.lower() for h in holders.setdefault(key, [])):
                holders[key].append(shown)
    shared: dict[str, list[str]] = {}
    for key, names in holders.items():
        if len(names) > 1:
            for raw in forms[key]:
                mapping[raw] = " / ".join(names)
                shared[raw] = names
    return mapping, shared, labels


def alternate_names(person: Person) -> list[str]:
    """Other names a card answers to: its nicknames, its organization, given-middle-family."""
    out: list[str] = []

    def add(value: str) -> None:
        text = value.strip()
        if text and text.lower() != person.name.lower() and text.lower() not in (o.lower() for o in out):
            out.append(text)
    for nick in person.nicknames:
        add(nick)
    add(person.organization)
    if person.middle:
        add(" ".join(p for p in (person.given, person.middle, person.family) if p))
    return out


def build_snapshot(people: list[Person]) -> dict:
    """The contacts, shared_handles, aliases, relations and birthdays of the snapshot body."""
    named = [p for p in people if p.name.strip()][:MAX_PEOPLE]
    mapping, shared, labels = resolve_handles([(p.name, list(p.phones), list(p.emails)) for p in named])
    aliases: dict[str, list[str]] = {}
    relations: dict[str, list[str]] = {}
    birthdays: dict[str, list[str]] = {}
    for index, person in enumerate(named):
        key = labels.get(index, person.name)
        for value, target in ((alternate_names(person), aliases), (person.relations, relations)):
            if value:
                held = target.setdefault(key, [])
                held.extend(v for v in value if v not in held)
        if person.birthday:
            names = birthdays.setdefault(person.birthday, [])
            if person.name.lower() not in (n.lower() for n in names):
                names.append(person.name)
    return {"contacts": mapping, "birthdays": birthdays, "aliases": aliases, "relations": relations,
            "shared_handles": shared}


# --- keeping it current -------------------------------------------------------------------

@dataclass
class SourceStatus:
    id: str
    title: str
    ok: bool = False
    count: int = 0
    error: str = ""
    kind: str = ""
    last_ok: float = 0.0
    writable: bool = False


class Sync:
    """Reads the enabled sources and pushes the snapshot. One instance per service."""

    def __init__(self, *, apply=None, source_list=None, clock=time.time):
        self._apply = apply
        self._source_list = source_list or sources
        self._clock = clock
        self._guard = threading.Lock()
        self._good: dict[str, list[Person]] = {}
        self._status: dict[str, SourceStatus] = {}
        self._wait_until: dict[str, float] = {}
        self._revision = 0
        self._refresh_lock: asyncio.Lock | None = None
        self._poke: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self.last_body: dict | None = None
        self.pushed_at = 0.0

    # --- reading ---------------------------------------------------------------------------

    async def _read_one(self, source: ContactSource) -> tuple[ContactSource, list[Person] | None]:
        status = self._status.setdefault(source.id, SourceStatus(source.id, source.title))
        status.title, status.writable = source.title, bool(source.writable)
        if self._wait_until.get(source.id, 0) > self._clock():
            return source, None
        try:
            people = await asyncio.wait_for(source.read(), READ_TIMEOUT)
        except ContactsError as exc:
            status.ok, status.error, status.kind = False, str(exc), exc.kind
            if exc.kind == "rate_limited":
                self._wait_until[source.id] = self._clock() + min(exc.retry_after or 60.0, 6 * 3600.0)
            return source, None
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - never show what a library said
            log.warning("contacts source %s failed", source.id)
            status.ok, status.error, status.kind = False, "Harbor couldn't read this source.", "unreachable"
            return source, None
        self._wait_until.pop(source.id, None)
        status.ok, status.error, status.kind, status.last_ok = True, "", "", self._clock()
        status.count = len(people)
        return source, people

    def _current_revision(self) -> int:
        from service.tools import imessage_tools
        return int(imessage_tools.contacts_privacy_status()["revision"])

    def _push(self, body: dict) -> bool:
        apply = self._apply
        if apply is None:
            from service.tools import imessage_tools
            apply = imessage_tools.apply_contacts_sync
        for _ in range(2):
            self._revision = max(self._revision, self._current_revision()) + 1
            body["revision"] = self._revision
            try:
                if apply(body):
                    self.last_body, self.pushed_at = body, self._clock()
                    return True
            except (ValueError, OSError):
                log.warning("contacts snapshot was not accepted")
                return False
        return False

    async def refresh(self) -> dict:
        """Read every enabled source and push. Returns {"pushed": bool, "sources": [...]}."""
        if self._refresh_lock is None:
            self._refresh_lock = asyncio.Lock()
        async with self._refresh_lock:
            enabled = list(self._source_list())
            ids = {s.id for s in enabled}
            with self._guard:
                for stale in set(self._good) - ids:
                    self._good.pop(stale, None)
                    self._status.pop(stale, None)
            results = await asyncio.gather(*(self._read_one(s) for s in enabled))
            answered = True
            rows: list[Person] = []
            with self._guard:
                for source, people in results:
                    if people is None:
                        answered = False
                    else:
                        self._good[source.id] = people
                    rows.extend(self._good.get(source.id, []))
            if not enabled:
                body = {"contacts_enabled": False, "contacts_available": False, "contacts": {}, "birthdays": {},
                        "aliases": {}, "relations": {}, "shared_handles": {}}
            elif not answered and not rows:
                return self._summary(False)            # nothing to say, and not nothing to clear
            else:
                body = {"contacts_enabled": True, "contacts_available": True, **build_snapshot(rows)}
            return self._summary(self._push(body))

    def _summary(self, pushed: bool) -> dict:
        return {"pushed": pushed, "sources": self.status()}

    def forget(self, source_id: str) -> None:
        """Drop what was read from a removed source now, not at the next read."""
        with self._guard:
            self._good.pop(source_id, None)
            self._status.pop(source_id, None)
            self._wait_until.pop(source_id, None)

    def status(self) -> list[dict]:
        with self._guard:
            return [dict(id=s.id, title=s.title, ok=s.ok, count=s.count, error=s.error, kind=s.kind,
                         last_ok=s.last_ok, writable=s.writable) for s in self._status.values()]

    async def people(self) -> list[Person]:
        """Everyone known, for finding a person to edit: Harbor's own cards fresh, the others as
        last read (read now when never read)."""
        out: list[Person] = []
        for source in self._source_list():
            fresh: list[Person] | None = None
            with self._guard:
                held = self._good.get(source.id)
            if source.id == store.SOURCE_ID or held is None:
                try:
                    fresh = await source.read()
                except ContactsError:
                    fresh = None
            if fresh is not None:
                with self._guard:
                    self._good[source.id] = fresh
                out.extend(fresh)
            else:
                out.extend(held or [])
        return out

    # --- the schedule ----------------------------------------------------------------------

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._poke = asyncio.Event()
        while True:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.warning("contacts refresh failed")
            try:
                await asyncio.wait_for(self._poke.wait(), INTERVAL)
            except TimeoutError:
                pass
            self._poke.clear()

    def start(self) -> asyncio.Task:
        """Begin the schedule on the running loop: the first push now, then every 6 hours and on change."""
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self.run())
        return self._task

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def notify_changed(self) -> None:
        loop, poke = self._loop, self._poke
        if loop is not None and poke is not None and not loop.is_closed():
            loop.call_soon_threadsafe(poke.set)


_sync: Sync | None = None


def instance() -> Sync:
    global _sync
    if _sync is None:
        _sync = Sync()
    return _sync


def notify_changed() -> None:
    if _sync is not None:
        _sync.notify_changed()
