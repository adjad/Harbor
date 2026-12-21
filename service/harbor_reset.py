"""/resetharbor: erase Harbor's own state for a true first run, keeping the model.

The person types /resetharbor in the notch and confirms with an explicit Reset
Harbor button. The app then calls POST /assistant/reset_harbor, which:

1. seals the service (ResetGate): every other request is refused from here on,
   and requests already running are cancelled;
2. commits the reset: writes and fsyncs MARKER (``~/.moe/.reset-pending``)
   before anything destructive, so a reset interrupted from here on (a crash, a
   quit, a full disk) is finished by the next service start (resume_pending);
3. stops the service's background work (schedulers and their runs, syncs, MCP
   servers, the browser bridge, the behavior runtime);
4. disconnects every Google account (gmail_source.disconnect: local tokens and
   derived data go first, then each token is revoked with Google, best effort)
   and deletes provider keys left under the pre-rename Keychain services
   (keychain_legacy.remove), which the app's part never sees;
5. deletes everything in Harbor's home except KEEP_ENTRIES (the model, the
   engine and the plumbing that lets the engine start; macOS's own folders at the
   root of the vault's volume are kept but emptied, VOLUME_HOUSEKEEPING), and
   trims config.yaml to the keys that pick the engine and the model
   (trimmed_config).

The route ends with MARKER at phase "first-pass": it never claims the reset is
done. The app then stops the engine and this service and relaunches. The
backend the app launches (service/main.py, only with HARBOR_LAUNCH_NONCE) calls
resume_or_exit before any other import. Each restart pass is recorded in MARKER
(attempts + 1, in_progress) BEFORE it deletes anything, so no pass runs that
the marker does not count, and at most MAX_ATTEMPTS ever run. With no live
service and the engine stopped, the first restart pass erases the whole home
once more (anything written after the route's pass) together with the engine's
prompt cache. An entry it cannot delete is renamed in place to TRASH_PREFIX
<id>-<name> (a rename in the same folder works even when the contents can't be
deleted), and later starts retry only those trash entries, so they can never
delete what a fresh service writes under the original name; an entry that
can't even be renamed is reported at once and never retried. The pass writes
"erased" once nothing is left, or after MAX_ATTEMPTS starts with the leftovers
listed as problems. The service refuses to start (SystemExit) whenever a pass
could not be recorded or the whole-home pass has not completed: it never
creates data that a later pass would erase. The relaunched app runs its own
part once per marker (Keychain provider keys, its defaults domain, its privacy
grants, notifications, its caches; APP_DONE records it), never once MARKER says
"erased", and removes MARKER once it reads "erased". macOS accounts (System Settings ▸ Internet Accounts,
Mail, Calendar, Notes, Messages) are never touched: deleting a "connection"
means removing Harbor's access and every copy Harbor holds.

Never reachable by the model or the agent: it is not a tool, the shell policy
refuses commands that name the route (safety/policy._LOCAL_SEND_DENY), and the
route admits only the native app that launched this service (require_app_caller).
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
import errno
import fcntl
import json
import math
import os
import re
import shutil
import stat
import secrets
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from starlette.responses import JSONResponse

from service.hostplatform import say

APP_BUNDLE_ID = "com.harbor.assistant"
ROUTE = "/assistant/reset_harbor"
# The app sends exactly this; a generic {"confirm": true} from elsewhere is not enough.
CONFIRM_PHRASE = "reset harbor"

# Everything in Harbor's home that survives a reset. Anything else is deleted,
# including files a later version adds, so no state outlives a reset by being new.
# Written before the first destructive step, removed by the app last.
MARKER = ".reset-pending"
# The app's own record that it ran its part for one marker (holds the marker's id).
APP_DONE = ".reset-pending.app"
# Restart passes one reset may run before it is declared done with leftovers.
MAX_ATTEMPTS = 3
# An entry the restart pass could not delete is renamed to TRASH_PREFIX<marker id>-<name>
# in its own folder; only these are ever retried.
TRASH_PREFIX = ".reset-trash-"
# The backend's exit status when it refuses to start under an unrecorded or unfinished reset.
REFUSED_EXIT = 75
KEEP_ENTRIES = frozenset({
    MARKER,                            # an unfinished reset: the next start finishes it
    APP_DONE,                          # the app ran its part for this marker
    "engine",                          # bundled engine: models/, base/ (its settings + key), home/
    "config.yaml",                     # trimmed to CONFIG_KEEP (engine mode + model choice)
    "provisioning",                    # keychain helper + reviewed endpoint bindings for the engine key
    ".credential-generation",          # Keychain credential generation; a mismatch quarantines the engine key
    ".helper-transaction.json",        # an in-flight keychain-helper transaction (recovery marker)
    "omlx-runtime-authorization.json", # attestation pin for the person's own oMLX runtime
    ".provisioning.lock", ".config.lock", ".engine-mode.lock",   # empty lock files other processes may hold
    # With the encrypted vault on, ~/.moe is the vault volume's root (service/vault.py).
    ".harbor-vault",                   # vault.MARKER: without it the vault won't open again
    ".metadata_never_index",           # keeps Spotlight from indexing the volume
    # The volume's own housekeeping, owned by macOS (HarborVault.volumeHousekeeping):
    # kept as folders, emptied (VOLUME_HOUSEKEEPING).
    ".fseventsd", ".Spotlight-V100", ".Trashes", ".TemporaryItems", ".DocumentRevisions-V100",
})


def _keep() -> frozenset[str]:
    """KEEP_ENTRIES, and on Linux the lock that keeps this folder to one Harbor, where it is
    in the folder: deleting it while it is held would let a second one start."""
    from service import hostplatform
    if not hostplatform.IS_LINUX:
        return KEEP_ENTRIES
    from service.linux.data_lock import INNER_LOCK
    return KEEP_ENTRIES | {INNER_LOCK}


# The folders macOS keeps at the root of a volume, which with the vault on is ~/.moe.
# macOS needs the folders, so they stay, but each can hold a copy or a trace of what
# Harbor wrote, so a reset empties them. Per folder: whether it holds one folder per
# user (kept, and emptied in turn), and the entries that are macOS's settings for the
# volume, holding nothing of Harbor's, kept as they are.
VOLUME_HOUSEKEEPING: dict[str, tuple[bool, frozenset[str]]] = {
    ".Trashes": (True, frozenset()),                  # what was moved to the Trash from ~/.moe
    ".TemporaryItems": (True, frozenset()),           # copies apps make while they save
    ".DocumentRevisions-V100": (False, frozenset()),  # earlier versions of documents
    ".Spotlight-V100": (False, frozenset({"VolumeConfiguration.plist"})),  # the index; its settings stay
    ".fseventsd": (False, frozenset({"no_log"})),     # the log of changed paths; "don't log" stays
}
# The one folder per user each of those holds, by the account's uid: macOS makes .Trashes
# writable but not readable, so an account reaches its own folder only by name.
_OWN_FOLDER = {".Trashes": "{uid}", ".TemporaryItems": "folders.{uid}"}
# Inside engine/: deleted even though the engine is kept (its log can hold request text).
# engine.log.1 is the log a start set aside when it had grown large (engine.manager._rotate_log).
ENGINE_DELETE = frozenset({"engine.log", "engine.log.1"})
# Inside engine/, deleted only while the engine is stopped (resume_pending): its
# prompt cache holds model state computed from past prompts, and its logs.
ENGINE_CACHES = ("base/cache", "base/logs")
# config.yaml keys that survive: the engine choice and the local model choice.
# Cloud and local-provider endpoints, keys and every other setting are dropped.
CONFIG_KEEP = ("engine.mode", "installed_models", "roles", "inference.bindings (local endpoint only)")
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


class ResetRefused(Exception):
    """The reset cannot run safely here; nothing was deleted."""


# --------------------------------------------------------------------------
# The home and what is deleted from it
# --------------------------------------------------------------------------

def checked_home(home: Path, user_home: Path) -> Path:
    """Harbor's real home, or ResetRefused. Only ``<user home>/.moe`` itself
    qualifies: never ``/``, the user's home, a symlink, or anything outside the
    user's home (a HARBOR_HOME sandbox under $TMPDIR, another disk)."""
    home, user_home = Path(home), Path(user_home)
    if not home.is_absolute() or not user_home.is_absolute():
        raise ResetRefused("Harbor's home is not an absolute path")
    try:
        if home.is_symlink():
            raise ResetRefused("Harbor's home is a link; reset only works on a real folder")
        real = home.resolve(strict=True)
        real_user = user_home.resolve(strict=True)
        info = real.lstat()
    except FileNotFoundError:
        raise ResetRefused("Harbor's home does not exist") from None
    except OSError:
        raise ResetRefused("Harbor's home can't be read") from None
    if real == Path("/") or real == real_user or real_user == Path("/"):
        raise ResetRefused("Refusing to reset the whole disk or the home folder")
    if real_user not in real.parents:
        raise ResetRefused("Harbor's home is outside your home folder")
    if real != real_user / ".moe":
        raise ResetRefused("Reset only works on Harbor's own folder (~/.moe)")
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ResetRefused("Harbor's home is not a folder you own")
    return real


def trimmed_config(doc: Any) -> dict:
    """config.yaml after a reset: only what picks the engine and the model."""
    if not isinstance(doc, dict):
        return {}
    out: dict = {}
    engine = doc.get("engine")
    if isinstance(engine, dict) and isinstance(engine.get("mode"), str):
        out["engine"] = {"mode": engine["mode"]}
    installed = doc.get("installed_models")
    if isinstance(installed, list) and all(isinstance(m, str) for m in installed):
        out["installed_models"] = list(installed)
    roles = doc.get("roles")
    if isinstance(roles, dict):
        kept = {k: v for k, v in roles.items() if isinstance(k, str) and isinstance(v, str)}
        if kept:
            out["roles"] = kept
    inference = doc.get("inference")
    bindings = inference.get("bindings") if isinstance(inference, dict) else None
    if isinstance(bindings, dict):
        local = {k: dict(v) for k, v in bindings.items()
                 if isinstance(k, str) and isinstance(v, dict) and v.get("endpoint", "local") == "local"}
        if local:
            out["inference"] = {"bindings": local}
    return out


def _remove(path: Path, device: int | None = None) -> None:
    """Delete one entry without following a link: a link (or file) is unlinked,
    a real folder is removed with everything in it, links inside unlinked. A
    folder holding another file system (a mount point) is refused, not entered."""
    info = path.lstat()
    if stat.S_ISDIR(info.st_mode):
        if not shutil.rmtree.avoids_symlink_attacks:
            raise OSError(errno.ENOTSUP, "symlink-safe removal unavailable")
        if device is not None:
            for folder, dirs, _files in os.walk(path, followlinks=False):
                if os.lstat(folder).st_dev != device:
                    raise OSError(errno.EXDEV, "another file system is mounted inside")
                dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(folder, d))]
        shutil.rmtree(path)
    else:
        path.unlink()


def _sidecar_owner(name: str, names: set[str]) -> str | None:
    for suffix in _SQLITE_SIDECARS:
        if name.endswith(suffix) and name[: -len(suffix)] in names:
            return name[: -len(suffix)]
    return None


def _rewrite_config(home: Path) -> str:
    """Trim config.yaml in place under the config lock. Returns what happened."""
    import yaml
    path = home / "config.yaml"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "absent"
    if not stat.S_ISREG(info.st_mode):
        _remove(path)               # a link or anything odd: drop it, never follow it
        return "removed"
    lock_fd = os.open(home / ".config.lock", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    with os.fdopen(lock_fd, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, encoding="utf-8") as source:
            try:
                doc = yaml.safe_load(source.read())
            except yaml.YAMLError:
                doc = None
        kept = trimmed_config(doc)
        temp = home / ".config.yaml.reset"
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            if kept:
                yaml.safe_dump(kept, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    return "trimmed"


def _trash_name(trash_id: str, name: str) -> str:
    return f"{TRASH_PREFIX}{trash_id}-{name}"


def display_name(path: str) -> str:
    """A trash path as the entry it was ("chats", "engine/base/cache")."""
    folder, _, name = path.rpartition("/")
    while name.startswith(TRASH_PREFIX) and "-" in name[len(TRASH_PREFIX):]:
        name = name[len(TRASH_PREFIX):].split("-", 1)[1]
    return f"{folder}/{name}" if folder else name


def _real_folder(path: Path, device: int) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_dev == device


def _delete_or_trash(folder: Path, name: str, device: int, trash_id: str | None, *,
                     skip_delete: bool = False) -> tuple[str, str]:
    """Delete ``folder/name``; when that fails and ``trash_id`` is given, rename
    it to its trash name in the same folder. Returns (outcome, name) with outcome
    "removed", "trashed" (name is then the trash name), or "failed"."""
    target = folder / name
    if not skip_delete:
        try:
            _remove(target, device)
            return "removed", name
        except FileNotFoundError:
            return "removed", name
        except OSError:
            pass
    if trash_id is None:
        return "failed", name
    if name.startswith(_trash_name(trash_id, "")):
        return "trashed", name          # already this reset's trash (an interrupted pass)
    trash = _trash_name(trash_id, name)
    try:
        if os.path.lexists(folder / trash):
            return "failed", name
        os.rename(target, folder / trash)   # never follows a link: renames the entry itself
        return "trashed", trash
    except FileNotFoundError:
        return "removed", name
    except OSError:
        return "failed", name


def _erase_names(folder: Path, names: list[str], device: int, trash_id: str | None,
                 prefix: str, out: dict) -> None:
    """Delete these entries of one folder, SQLite sidecars before their database.
    A database whose sidecar stays is never deleted before it: with ``trash_id``
    it is moved to the trash beside that sidecar, so the pair keeps its names;
    when a sidecar can be neither deleted nor moved, its database stays where it
    is too (reported, never retried), so a fresh database never sits beside an
    old write-ahead log."""
    entries = set(names)
    order = sorted(entries, key=lambda n: (_sidecar_owner(n, entries) is None, n))
    blocked: set[str] = set()
    pinned: set[str] = set()
    for name in order:
        owner = _sidecar_owner(name, entries)
        if owner is None and name in pinned:
            out["failed"].append(prefix + name)
            out["stuck"].append(prefix + name)
            continue
        outcome, kept_as = _delete_or_trash(folder, name, device, trash_id,
                                            skip_delete=owner is None and name in blocked)
        if outcome == "removed":
            out["removed"].append(prefix + name)
            continue
        if owner is not None:
            blocked.add(owner)
            if outcome != "trashed":
                pinned.add(owner)
        out["failed"].append(prefix + name)
        if outcome == "trashed":
            out["trashed"].append(prefix + kept_as)
        else:
            out["stuck"].append(prefix + name)


def _engine_roots(root: Path, user_home: Path) -> list[tuple[Path, int] | None]:
    """The bundled engine's folders, each with the device it must be on: engine/ in
    the home and, with the encrypted vault on, the folder outside the vault that
    holds its models (service/vault.outside_engine_dir), on another file system than
    the vault. The engine's log and prompt cache live in engine/, inside the vault;
    on a Mac whose vault an older Harbor turned on they are outside until they have
    moved in, and a move cut short can leave them in both, so a reset looks in both.
    A folder outside that does not exist is left out. One that is not the person's
    own real folder where the app keeps it (a link, say) is never followed: None when
    it holds the engine's own state (an older layout, whose log and cache a reset
    can't reach), and left out when it holds only models, which a reset never erases."""
    from service.vault import _holds_engine_state, outside_engine_dir, support_dir
    inside = root / "engine"
    found: list[tuple[Path, int] | None] = [(inside, root.lstat().st_dev)]
    engine = outside_engine_dir(user_home)
    if engine is None or engine == inside:
        return found
    try:
        info = engine.lstat()
    except FileNotFoundError:
        return found
    except OSError:
        return found + [None]
    foreign = found + ([None] if _holds_engine_state(engine) else [])
    try:
        real = engine.resolve(strict=True)
        expected = support_dir(Path(user_home)).parent.resolve(strict=True) / "engine"
    except (OSError, RuntimeError):     # RuntimeError: a link loop
        return foreign
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or real != expected:
        return foreign
    return found + [(real, info.st_dev)]


def _erase_engine(root: Path, user_home: Path, doomed: list[str], trash_id: str | None, out: dict) -> None:
    """Delete these paths inside engine/ (``engine.log``, ``base/cache``...), in each
    of the engine's folders that holds them."""
    try:
        roots = _engine_roots(root, user_home)
    except OSError:
        roots = [None]
    for found in roots:
        if found is None:
            # Said, never retried: what it holds can't be reached safely.
            out["failed"] += ["engine/" + rel for rel in doomed]
            out["stuck"] += ["engine/" + rel for rel in doomed]
            continue
        engine, device = found
        if not _real_folder(engine, device):
            continue
        for rel in doomed:
            folder_rel, _, name = rel.rpartition("/")
            folder = engine / folder_rel if folder_rel else engine
            # Never through a link: base/ itself must be a real folder of this disk.
            if not _real_folder(folder, device) or not os.path.lexists(folder / name):
                continue
            _erase_names(folder, [name], device, trash_id, "engine/" + (folder_rel + "/" if folder_rel else ""), out)


# How the folder below is named when it can't be deleted.
KEPT_SHOWN = "kept-from-an-older-harbor (in the engine folder outside ~/.moe)"


def _erase_kept(user_home: Path, out: dict) -> None:
    """Delete what the vault kept aside from an older Harbor (service/vault.KEPT): engine
    settings and state that build wrote outside the vault, its key possibly among them. It
    lives in the engine folder outside the vault, where it stays after the vault is turned
    off too. Deleted for good, never moved to the trash (nothing reads it, so nothing can
    pick it up again); said when it stays. Only in the app's own engine folder, a real folder
    of this account's (never through a link); in a folder outside that a record names
    elsewhere it is said, never reached."""
    from service.vault import KEPT, outside_engine_dir, support_dir
    places: list[Path | None] = []
    with contextlib.suppress(OSError):
        places.append(support_dir(Path(user_home)).parent / "engine")
    try:
        outside = outside_engine_dir(user_home)
    except OSError:
        outside = None
    if outside is not None and outside not in places:
        places.append(None if os.path.lexists(outside / KEPT) else outside)
    for engine in places:
        if engine is None:
            out["failed"].append(KEPT_SHOWN)
            out["stuck"].append(KEPT_SHOWN)
            continue
        try:
            info = engine.lstat()
            if not stat.S_ISDIR(info.st_mode) or not os.path.lexists(engine / KEPT):
                continue
            if info.st_uid != os.getuid():
                raise PermissionError(errno.EPERM, "not this account's folder")
            _remove(engine / KEPT, info.st_dev)
            out["removed"].append(KEPT_SHOWN)
        except FileNotFoundError:
            continue
        except OSError:
            out["failed"].append(KEPT_SHOWN)
            out["stuck"].append(KEPT_SHOWN)


def _engine_trash(root: Path, user_home: Path, trash_id: str) -> list[str]:
    """This reset's trash entries in engine/ and engine/base/ (as paths inside engine/),
    in any of the engine's folders."""
    found: set[str] = set()
    try:
        roots = _engine_roots(root, user_home)
    except OSError:
        roots = []
    for located in roots:
        if located is None:
            continue
        engine, device = located
        for rel in ("", "base"):
            folder = engine / rel if rel else engine
            if not _real_folder(engine, device) or not _real_folder(folder, device):
                continue
            with contextlib.suppress(OSError):
                found.update(f"{rel}/{name}" if rel else name for name in os.listdir(folder)
                             if trash_path_ok(f"engine/{rel}/{name}" if rel else f"engine/{name}", trash_id))
    return sorted(found)


def _owned_by_another(path: Path) -> bool:
    """Whether another account (root: macOS itself) owns this entry, read without
    following a link. One that can't be read counts as this account's own."""
    try:
        return path.lstat().st_uid != os.getuid()
    except OSError:
        return False


def _erase_housekeeping(folder: Path, names: list[str], device: int, prefix: str, out: dict) -> None:
    """Delete these entries of one of macOS's own folders, as _erase_names does and never
    to the trash. An entry another account owns (root's: macOS's own) that this account
    isn't allowed to delete is out of its reach, as a folder it can't list is: the folder
    (``prefix``) goes to ``unreachable``, never a failure. An entry of this account's own
    that can't be deleted is still said."""
    theirs = [name for name in names if _owned_by_another(folder / name)]
    _erase_names(folder, [name for name in names if name not in theirs], device, None, prefix, out)
    for name in theirs:
        try:
            _remove(folder / name, device)
        except FileNotFoundError:
            pass
        except PermissionError:     # EACCES or EPERM
            if prefix not in out["unreachable"]:
                out["unreachable"].append(prefix)
            continue
        except OSError:
            out["failed"].append(prefix + name)
            out["stuck"].append(prefix + name)
            continue
        out["removed"].append(prefix + name)


def _empty_housekeeping(root: Path, device: int, out: dict) -> None:
    """Empty the volume's own folders (VOLUME_HOUSEKEEPING), keeping each folder, its
    folders per user and macOS's settings for the volume. Only a real folder of the
    home's file system is entered; under one of these names, a link or anything else is
    deleted like any other entry (a link as a link, never followed). Nothing here goes
    to the trash, since a later pass retries only Harbor's own names: what can't be
    deleted is said at once, and a folder of this account's that can't even be listed
    is said as its path with a trailing "/" (cant_delete_lines: "Couldn't empty"). A
    folder macOS keeps as its own (another account's, root's, as with the vault attached
    with owners on) that this account can't list is out of its reach, not a failure, and
    so is a folder it can list whose entries are another account's and can't be deleted
    (_erase_housekeeping): nothing the person could do here would reach them.
    ``unreachable`` lists those folders, as paths with a trailing "/", and ``emptied`` each
    folder left with nothing but those settings."""
    for name, (per_user, keep) in sorted(VOLUME_HOUSEKEEPING.items()):
        folder = root / name
        if not os.path.lexists(folder):
            continue
        before = len(out["failed"]) + len(out["unreachable"])
        if not _real_folder(folder, device):
            _erase_names(root, [name], device, None, "", out)
            continue
        targets = [(folder, name + "/")]
        if per_user:
            own = _OWN_FOLDER[name].format(uid=os.getuid())
            try:
                entries = os.listdir(folder)
            except OSError:
                # Writable but not readable, as macOS makes .Trashes: each account reaches
                # only its own folder, by name, and has nothing else there to empty.
                entries = [own] if os.path.lexists(folder / own) else []
            users = sorted(entry for entry in entries if _real_folder(folder / entry, device))
            _erase_housekeeping(folder, sorted(set(entries) - set(users)), device, name + "/", out)
            targets = [(folder / user, f"{name}/{user}/") for user in users]
        for target, prefix in targets:
            try:
                names = sorted(entry for entry in os.listdir(target) if entry not in keep)
            except PermissionError:
                if _owned_by_another(target):
                    out["unreachable"].append(prefix)
                else:
                    out["failed"].append(prefix)
                    out["stuck"].append(prefix)
                continue
            except OSError:
                out["failed"].append(prefix)
                out["stuck"].append(prefix)
                continue
            _erase_housekeeping(target, names, device, prefix, out)
        if len(out["failed"]) + len(out["unreachable"]) == before:
            out["emptied"].append(name)


def erase_engine_caches(home: Path, user_home: Path, trash_id: str) -> dict:
    """Only the engine's prompt cache and logs (the engine was running at the
    first restart pass and has stopped since): nothing else in the home."""
    root = checked_home(home, user_home)
    out: dict[str, list[str]] = {"removed": [], "failed": [], "trashed": [], "stuck": []}
    _erase_engine(root, user_home, list(ENGINE_CACHES), trash_id, out)
    return out


def erase_home(home: Path, user_home: Path, *, engine_caches: bool = False,
               trash_id: str | None = None) -> dict:
    """Delete every entry of Harbor's home outside KEEP_ENTRIES, trim config.yaml
    and drop the engine's log (and, with ``engine_caches``, its prompt cache and
    logs: only while the engine is stopped). Never follows a link out of the
    home and never enters another file system mounted inside it.

    Returns names only (Harbor's own file names, never contents): ``removed``,
    ``kept`` and ``failed`` (everything not deleted). With ``trash_id`` (the
    restart pass), each entry that could not be deleted is renamed to its trash
    name in its own folder: ``trashed`` lists those paths (the only ones a later
    pass retries) and ``stuck`` the entries that could not even be moved. A
    SQLite database is deleted only after its -wal/-shm/-journal files are, so a
    fresh database can never pick up an old write-ahead log on the next launch.
    The volume's own folders are kept but emptied (_empty_housekeeping); ``emptied``
    lists those it emptied, and ``unreachable`` those macOS keeps out of this account's
    reach (never a failure).
    """
    root = checked_home(home, user_home)
    device = root.lstat().st_dev
    out: dict[str, list[str]] = {"removed": [], "failed": [], "trashed": [], "stuck": [], "emptied": [],
                                 "unreachable": []}
    # Overwrite the storage move's archived SQLite copies before they are unlinked below.
    # A failure is reported; the plain delete below still removes the files.
    archive_erase = ""
    try:
        from service.storage.consolidate import BOOKKEEPING_NAMES, erase_archives
        had = {name for name in BOOKKEEPING_NAMES if os.path.lexists(root / name)}
        try:
            erased = erase_archives(root)
        finally:
            # The lock files that erase took for itself are its own bookkeeping, not data
            # the reset removed: gone again, and not listed. One a move left is listed.
            for name in BOOKKEEPING_NAMES - had:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(root / name)
        archive_erase = "" if erased.ok else erased.reason or "failed"
    except Exception as exc:  # noqa: BLE001
        archive_erase = type(exc).__name__
    if archive_erase:
        _log(f"archived SQLite copies not overwritten ({archive_erase}); deleted only")
    names = [entry.name for entry in os.scandir(root) if entry.name not in _keep()]
    _erase_names(root, names, device, trash_id, "", out)
    _empty_housekeeping(root, device, out)
    doomed = sorted(ENGINE_DELETE) + (list(ENGINE_CACHES) if engine_caches else [])
    if trash_id is not None:
        # Trash an earlier, interrupted pass of this reset left inside the engine.
        doomed += _engine_trash(root, user_home, trash_id)
    _erase_engine(root, user_home, doomed, trash_id, out)
    _erase_kept(user_home, out)
    try:
        if _rewrite_config(root) == "removed":
            out["removed"].append("config.yaml")
    except Exception:  # noqa: BLE001 — reported, never fatal to the rest of the reset
        out["failed"].append("config.yaml")
        out["stuck"].append("config.yaml")     # never retried: a later trim would drop new settings
    kept = sorted(name for name in os.listdir(root) if name in _keep())
    return {"removed": sorted(set(out["removed"])), "failed": sorted(set(out["failed"])), "kept": kept,
            "trashed": sorted(out["trashed"]), "stuck": sorted(set(out["stuck"])),
            "emptied": sorted(out["emptied"]), "unreachable": sorted(out["unreachable"]),
            **({"archive_not_overwritten": archive_erase} if archive_erase else {})}


CONFIG_NOT_TRIMMED = "Couldn't trim config.yaml."
# What the restart pass says when the plain copy left from turning the vault on is still
# there (service/vault.plain_copy_left): a reset never reaches outside ~/.moe.
PLAIN_COPY_LEFT = ("A plain, unencrypted copy of Harbor's data from before the vault was turned on is "
                   "still in ~/.moe-vault-migrating. Harbor tries to erase it at every launch; you can "
                   "also delete that folder yourself.")
# The same for the plain copy a turn-off of the vault that was undone left
# (service/vault.PLAIN_COPY_RETURNING).
PLAIN_COPY_RETURNING_LEFT = ("A plain, unencrypted copy of Harbor's data from turning the vault off is still in "
                             "~/.moe-vault-returning. Harbor tries to erase it at every launch; you can also "
                             "delete that folder yourself.")


def cant_delete_lines(names) -> list[str]:
    """The problem lines for entries left behind (config.yaml is trimmed, not deleted;
    a path ending in "/" is one of the volume's own folders, which couldn't be emptied)."""
    names = sorted(set(names))
    lines = [CONFIG_NOT_TRIMMED] if "config.yaml" in names else []
    folders = [n.rstrip("/") for n in names if n.endswith("/")]
    rest = [n for n in names if n != "config.yaml" and not n.endswith("/")]
    return ((["Couldn't delete: " + ", ".join(rest)] if rest else [])
            + (["Couldn't empty macOS's own folders: " + ", ".join(folders)] if folders else []) + lines)


def trash_path_ok(path: str, trash_id: str) -> bool:
    """Whether ``path`` is one of this reset's trash entries: top level, in
    engine/ or in engine/base/, and nothing else."""
    if not isinstance(path, str):
        return False
    folder, _, name = path.rpartition("/")
    return (folder in ("", "engine", "engine/base") and name.startswith(_trash_name(trash_id, ""))
            and len(name) > len(_trash_name(trash_id, "")) and "/" not in name and name not in (".", ".."))


def retry_trash(home: Path, user_home: Path, paths: list[str], trash_id: str) -> dict:
    """Delete this reset's trash entries again (and nothing else): what a fresh
    service writes under the original names is never touched. Returns
    ``removed`` and ``pending`` (trash paths still there)."""
    root = checked_home(home, user_home)
    device = root.lstat().st_dev
    out: dict[str, list[str]] = {"removed": [], "failed": [], "trashed": [], "stuck": []}
    by_folder: dict[str, list[str]] = {}
    for path in paths:
        if trash_path_ok(path, trash_id):
            folder, _, name = path.rpartition("/")
            by_folder.setdefault(folder, []).append(name)
    for folder_rel, names in sorted(by_folder.items()):
        parts = folder_rel.split("/") if folder_rel else []
        if parts[:1] == ["engine"]:
            # The engine's folders: engine/ in the home and, with the vault on, the one
            # outside it. The trash is in whichever of them it was made in.
            folders, unreachable = _engine_trash_folders(root, user_home, parts[1:])
        else:
            reachable = all(_real_folder(root.joinpath(*parts[:i + 1]), device) for i in range(len(parts)))
            folders, unreachable = ([(root.joinpath(*parts), device)], False) if reachable else ([], True)
        for folder, folder_device in folders:
            _erase_names(folder, names, folder_device, None, f"{folder_rel}/" if folder_rel else "", out)
        if unreachable or not folders:
            # Never called gone while a folder that may hold it can't be reached safely.
            out["failed"] += [f"{folder_rel}/{n}" for n in names]
    return {"removed": sorted(set(out["removed"])), "pending": sorted(set(out["failed"]))}


def _engine_trash_folders(root: Path, user_home: Path,
                          parts: list[str]) -> tuple[list[tuple[Path, int]], bool]:
    """This subfolder of each of the engine's folders that has it, with its device, and
    whether one of those folders can't be reached safely (a link, another disk). The
    trash in the ones that can is still deleted; what an unreachable one may hold is
    never called gone."""
    try:
        roots = _engine_roots(root, user_home)
    except OSError:
        return [], True
    found: list[tuple[Path, int]] = []
    unreachable = False
    for located in roots:
        if located is None:
            unreachable = True
            continue
        folder, device = located
        if not os.path.lexists(folder):
            continue
        for part in ["", *parts]:
            folder = folder / part if part else folder
            if not os.path.lexists(folder):
                break
            if not _real_folder(folder, device):
                unreachable = True
                break
        else:
            found.append((folder, device))
    return found, unreachable


def leftover_entries(home: Path) -> list[str]:
    """Entries of the home that a reset would delete (empty right after one)."""
    return sorted(name for name in os.listdir(home) if name not in _keep())


# --------------------------------------------------------------------------
# Who may call it: only the app that launched this service
# --------------------------------------------------------------------------

def _tcp_peers(pid: int, local: tuple[str, int], remote: tuple[str, int]) -> int:
    """How many established IPv4 TCP sockets of ``pid`` run from ``local`` to ``remote``."""
    from service.inference import local_peer as lp
    library = lp._libproc()
    buffer = ctypes.create_string_buffer(8 * lp._MAX_FDS)
    returned = library.proc_pidinfo(pid, lp.PROC_PIDLISTFDS, 0, buffer, len(buffer))
    if returned <= 0 or returned % 8 or returned >= len(buffer):
        raise lp.NativeAnomaly("listfds")
    count = 0
    for offset in range(0, returned, 8):
        fd, fdtype = struct.unpack_from("=iI", buffer.raw, offset)
        if fdtype != lp.PROX_FDTYPE_SOCKET or fd < 0:
            continue
        try:
            row = lp._socket_row(library, pid, fd)
        except lp.NativeAnomaly:
            continue            # closed between the list and the lookup, or not TCP
        if row.get("kind") == lp.SOCKINFO_TCP and lp._established(row, local, remote):
            count += 1
    return count


def caller_is_parent_app(client: tuple[str, int], server: tuple[str, int], *, parent: int | None = None) -> bool:
    """True only when the process that launched this service holds the client
    end of this very connection. The app launches the backend (BackendManager),
    so it is the parent; a command the agent runs is a child of this service,
    never its parent, and cannot own the app's socket.

    Our own end of the connection must decode to exactly these endpoints first
    (the layout check local_peer uses), so a misread structure refuses."""
    parent = os.getppid() if parent is None else parent
    if parent <= 1:
        return False
    try:
        if _tcp_peers(os.getpid(), server, client) != 1:
            return False
        if _tcp_peers(parent, client, server) != 1:
            return False
        from service.inference.local_peer import process_path
        executable = Path(process_path(parent))
    except Exception:  # noqa: BLE001 — anything unreadable refuses
        return False
    return executable.name in {"Harbor", "HarborApp"}


# Headers a reverse proxy adds to say who the "real" caller is. Nothing sits between the Harbor
# app and this service, and the app never sends them. A server that trusts them (uvicorn does,
# from 127.0.0.1, unless started with --no-proxy-headers) replaces the caller's address and
# port with what the header says, and a local program could then name the port of a connection
# the app really holds. So a request that carries any of them is never "the app".
FORWARDED_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-port",
                     "x-forwarded-proto", "x-forwarded-server", "x-real-ip", "x-client-ip")


def names_another_caller(request: Request) -> bool:
    """The request carries a header that can stand in for the caller's address."""
    try:
        return any(name in request.headers for name in FORWARDED_HEADERS)
    except Exception:  # noqa: BLE001 — headers that can't be read are not the app's
        return True


def caller_is_shell(request: Request) -> bool:
    """Linux: the request came over the Unix socket, on a connection Harbor's card opened
    (service/linux/peers.py). Nothing sits between the two, so a request that names
    another caller is not the card's."""
    try:
        from service.linux.peers import is_shell
        return is_shell(request) and not names_another_caller(request)
    except Exception:  # noqa: BLE001 — unproven is refused
        return False


def require_app_caller(request: Request) -> None:
    """The app's own JSON request, from the app that launched this service.

    Like the other native-only routes, a browser can't reach it (any Origin is
    refused, and so is a non-JSON body). On top of that the caller must be the
    parent app process itself, proven from the kernel's socket table."""
    if "origin" in request.headers or names_another_caller(request):
        raise HTTPException(403, say("Reset Harbor from its notch with /resetharbor."))
    media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Content-Type must be application/json.")
    from service import hostplatform
    if hostplatform.IS_LINUX:
        if not caller_is_shell(request):
            raise HTTPException(403, "Only the Harbor app can reset Harbor.")
        return
    client, server = request.scope.get("client"), request.scope.get("server")
    if (not client or not server or client[0] != "127.0.0.1" or server[0] != "127.0.0.1"
            or not caller_is_parent_app((client[0], int(client[1])), (server[0], int(server[1])))):
        raise HTTPException(403, "Only the Harbor app can reset Harbor.")


# --------------------------------------------------------------------------
# The commit marker: an interrupted reset is finished by the next start
# --------------------------------------------------------------------------

def _fsync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _log(message: str) -> None:
    """A short line for the backend's log: stderr only, never personal data."""
    print(f"[reset] {message}", file=sys.stderr, flush=True)


BACKEND_LOG = "moe-backend.log"


def _clear_backend_log(fd: int = 1) -> None:
    """Empty the app's backend log, which is this service's own stdout and stderr
    (BackendManager.swift: moe-backend.log in the temporary folder, outside the home),
    and remove the older copy it rotates to (.1). Emptied in place, so the service
    keeps logging to it. Only a regular file of exactly that name is touched."""
    with contextlib.suppress(AttributeError, OSError, ValueError):
        if hasattr(fcntl, "F_GETPATH"):                 # macOS
            raw = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
            path = Path(os.fsdecode(raw.split(b"\0", 1)[0]))
        else:                                           # Linux
            path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if path.name != BACKEND_LOG or not stat.S_ISREG(os.fstat(fd).st_mode):
            return
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path.with_name(BACKEND_LOG + ".1"))


PHASES = ("started", "first-pass", "erased")


def new_marker() -> dict:
    """The marker the route writes before anything destructive."""
    return {"version": 1, "id": secrets.token_hex(16), "phase": "started", "attempts": 0,
            "in_progress": False, "full_pass": False, "pending": [], "engine_cache": False, "problems": [],
            "at": int(time.time())}


def write_marker(home: Path, doc: dict) -> None:
    """Atomically write MARKER (fsynced, and its folder too)."""
    body = json.dumps({**doc, "problems": list(doc.get("problems", []))[:20]}, sort_keys=True).encode()
    temp = home / (MARKER + ".tmp")
    with contextlib.suppress(FileNotFoundError):
        temp.unlink()
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        try:
            os.write(fd, body)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp, home / MARKER)
    except BaseException:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise
    _fsync_dir(home)


class InvalidMarker(dict):
    """A MARKER that is not one Harbor wrote: ignored (never acted on) and reported."""


def read_marker(home: Path) -> dict | None:
    """MARKER's contents, None when there is none, or an InvalidMarker when it
    is not a regular file this user owns or not valid marker JSON. An invalid
    marker never counts as a reset."""
    path = Path(home) / MARKER
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        return InvalidMarker(reason="unreadable")
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        return InvalidMarker(reason="not a regular file owned by this user")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            doc = parse_marker_json(source.read(65536))
    except (OSError, ValueError, RecursionError):
        return InvalidMarker(reason="not valid JSON")
    return marker_from_json(doc)


def _no_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def _no_duplicates(pairs: list) -> dict:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


# Objects and arrays inside each other (the outer one counts 1); the app's StrictJSON.maxDepth.
MAX_JSON_DEPTH = 512
# Digits in an integer; the app's StrictJSON.maxIntegerDigits.
MAX_INTEGER_DIGITS = 19


def _has_lone_surrogate(value: Any) -> bool:
    """Iterative: no recursion however deep the document is."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if any(0xD800 <= ord(c) <= 0xDFFF for c in item):
                return True
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _nesting_depth_ok(text: str) -> bool:
    """Whether objects and arrays nest at most MAX_JSON_DEPTH deep, counted
    without parsing (json.loads recurses once per level)."""
    depth, in_string, escaped = 0, False, False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return False
        elif char in "]}":
            depth -= 1
    return True


def _int_capped(token: str) -> int:
    if sum(c.isdigit() for c in token) > MAX_INTEGER_DIGITS:
        raise ValueError("integer too long")
    return int(token)


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("number out of range")
    return value


def parse_marker_json(data: bytes) -> Any:
    """Strict JSON, read exactly as the app reads it (ResetHarbor.swift
    StrictJSON): UTF-8 only; NaN and Infinity, a number that isn't finite, an
    integer of more than MAX_INTEGER_DIGITS digits, a key twice in one object, a
    lone surrogate escape, a byte-order mark and nesting deeper than
    MAX_JSON_DEPTH are all refused (ValueError)."""
    text = data.decode("utf-8")
    if not _nesting_depth_ok(text):
        raise ValueError("nested too deep")
    try:
        doc = json.loads(text, parse_constant=_no_constant, object_pairs_hook=_no_duplicates,
                         parse_int=_int_capped, parse_float=_finite_float)
    except RecursionError:
        raise ValueError("nested too deep") from None
    if _has_lone_surrogate(doc):
        raise ValueError("lone surrogate")
    return doc


def marker_from_json(doc: Any) -> dict:
    """A parsed marker, or InvalidMarker. The app applies exactly these rules
    (ResetHarbor.swift, HarborReset.Marker.parse; tests/fixtures/reset_markers.json
    holds the cases both sides check), so the two never disagree on a marker.

    version is the integer 1, phase one of PHASES, id 1-64 ASCII letters and
    digits; when present, attempts is an integer from 0 to MAX_ATTEMPTS, full_pass,
    engine_cache and in_progress are booleans, pending lists this reset's trash
    paths and problems lists strings."""
    checks = (isinstance(doc, dict) and type(doc.get("version")) is int and doc["version"] == 1
              and isinstance(doc.get("phase"), str) and doc["phase"] in PHASES and "id" in doc)
    if checks:
        doc = {**new_marker(), **doc}
        checks = (isinstance(doc["id"], str) and 0 < len(doc["id"]) <= 64
                  and doc["id"].isascii() and doc["id"].isalnum()
                  and type(doc["attempts"]) is int and 0 <= doc["attempts"] <= MAX_ATTEMPTS
                  and type(doc["full_pass"]) is bool and type(doc["engine_cache"]) is bool
                  and type(doc["in_progress"]) is bool
                  and isinstance(doc["pending"], list) and all(trash_path_ok(n, doc["id"]) for n in doc["pending"])
                  and isinstance(doc["problems"], list) and all(isinstance(n, str) for n in doc["problems"]))
    if not checks:
        return InvalidMarker(reason="not a Harbor reset marker")
    return doc


def _command_of(pid: int) -> str | None:
    """A process's command line, or None when it can't be read."""
    import subprocess
    try:
        done = subprocess.run(["/bin/ps", "-ww", "-p", str(pid), "-o", "command="],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode in (0, 1) else None


def _engine_running(home: Path) -> bool:
    """Whether the bundled engine recorded in engine/engine.pid is still alive.

    A live pid counts only while it is still that engine, by the rule
    engine.manager.reap_orphan kills by (the start time recorded with the pid,
    since a running engine shows as ``omlx-server`` with no arguments; for a
    bare pid, this home's ``--base-path``), so a recycled pid doesn't keep the
    prompt cache forever. A process that can't be read counts as the engine:
    the cache is kept rather than deleted under it."""
    from service.engine.manager import recorded_engine
    engines = [Path(home) / "engine"]
    from service.paths import MOE_DIR
    if Path(home) == MOE_DIR:
        # With the encrypted vault on, an older Harbor's engine ran from the folder outside
        # the vault until its state moved in (service/vault.py). A light import: it
        # resolves no engine mode.
        from service.vault import outside_engine_dir
        outside = outside_engine_dir()
        if outside is not None and outside != engines[0]:
            engines.append(outside)
    for engine in engines:
        # No interpreter path: finding it means resolving the engine mode, which must not
        # happen before the restart pass. A bare pid named like the engine counts as it.
        record = recorded_engine(engine / "engine.pid", engine / "base", None, command_of=_command_of)
        if record is not None and record[1] is not False:
            return True
    return False


def _service_live(home: Path, port: int = 8765) -> bool:
    """Whether a Harbor service already answers on its port (an old backend still
    stopping): the restart pass waits for the next start instead of racing it."""
    from service import hostplatform
    if hostplatform.IS_LINUX:
        # No port to ask. A card and its service hold the data folder's lock until both have
        # ended, so another service on this folder is alive exactly when the lock isn't ours.
        from service.linux import data_lock
        return not data_lock.hold(home)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def _google_still_connected(home: Path) -> bool:
    """gmail.json still lists a signed-in account: its tokens were never revoked."""
    try:
        fd = os.open(home / "gmail.json", os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            doc = json.loads(source.read(1 << 20))
    except (OSError, ValueError):
        return False
    accounts = doc.get("accounts") if isinstance(doc, dict) else None
    # Linux: a disconnect the password store couldn't finish (gmail_source.LEFT_KEY).
    left = doc.get("left_in_store") if isinstance(doc, dict) else None
    if isinstance(left, list) and any(re.fullmatch("google:[0-9a-f]{64}", str(name)) for name in left):
        return True
    # A token is in the file, or in the login Keychain with the file's marker
    # (gmail_source.TOKEN_STORE_KEY).
    return isinstance(accounts, dict) and any(
        isinstance(v, dict) and (v.get("refresh_token") or v.get("refresh_token_store") == "keychain")
        for v in accounts.values())


GOOGLE_NOT_REVOKED = "Google access was not revoked; remove Harbor at myaccount.google.com/permissions."


@contextlib.contextmanager
def _exclusive(home: Path):
    """One erase of a home at a time, across processes (flock on the folder)."""
    fd = os.open(home, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


class ResetIncomplete(Exception):
    """The restart pass could not run or could not be recorded: the service must
    not start, because anything it wrote could be erased by a later pass."""


# Not "keyring": they can be in Harbor's encrypted file instead.
SECRETS_LEFT = "Harbor couldn't check whether your saved passwords and keys were deleted."


def _password_store():
    """service.linux.secrets, or None in a build without one, which saved nothing there."""
    from importlib.util import find_spec
    if find_spec("service.linux.secrets") is None:
        return None
    from service.linux import secrets
    return secrets


def _erase_saved_secrets() -> list[str]:
    """Linux, in the restart pass: a reset cut off before _remove_legacy_keys left what every
    part saved in the password store, which is outside Harbor's folder. Returns a sentence
    for each thing left. It opens none of Harbor's own stores."""
    try:
        secrets = _password_store()
        return [line for line in secrets.erase_all() if isinstance(line, str)] if secrets else []
    except Exception as exc:  # noqa: BLE001 — reported; the files still go
        _log(f"the password store wasn't cleared: {type(exc).__name__}")
        return [SECRETS_LEFT]


def resume_pending(home: Path | None = None, user_home: Path | None = None) -> dict | None:
    """The restart pass: run by the backend the app launched, before any other
    import (service/main.py via resume_or_exit), so no store is open.

    Without MARKER, or with one at "erased", this does nothing. An invalid marker
    is ignored and reported. Otherwise the pass is first recorded (attempts + 1,
    in_progress) and only then run: the first one erases the whole home (what
    the route's pass missed or never reached, and the engine's prompt cache when
    the engine is stopped), moving what it can't delete to the trash; later ones
    delete only that trash. It writes "erased" once nothing is left, or after
    MAX_ATTEMPTS passes with the leftovers listed as problems.

    Raises ResetIncomplete when the pass can't run here (an older service still
    answers on the port, the marker is outside Harbor's home) or can't be
    recorded (before the pass: nothing is deleted). Returns the marker written."""
    if home is None:
        from service.paths import MOE_DIR
        home = MOE_DIR
    home, user_home = Path(home), Path.home() if user_home is None else Path(user_home)
    marker = read_marker(home)
    if marker is None or (not isinstance(marker, InvalidMarker) and marker["phase"] == "erased"):
        return None
    if isinstance(marker, InvalidMarker):
        _log(f"ignored a reset marker: {marker['reason']}")
        return None
    if _service_live(home):
        from service import hostplatform
        raise ResetIncomplete("another Harbor is still using this data folder" if hostplatform.IS_LINUX
                              else "an earlier Harbor service still answers on port 8765")
    try:
        root = checked_home(home, user_home)
    except ResetRefused as exc:
        raise ResetIncomplete(f"the reset marker is in a folder a reset never erases ({exc})") from None
    with _exclusive(root):
        marker = read_marker(root)
        if marker is None or isinstance(marker, InvalidMarker) or marker["phase"] == "erased":
            return None
        doc = dict(marker)
        problems = list(doc["problems"])

        def note(line: str) -> None:
            if line not in problems:
                problems.append(line)

        if doc["attempts"] < MAX_ATTEMPTS:
            # Recorded before anything is deleted: a pass the marker doesn't count never runs.
            doc["attempts"] += 1
            doc["in_progress"] = True
            try:
                write_marker(root, doc)
            except OSError as exc:
                raise ResetIncomplete(f"Harbor couldn't record the restart pass ({type(exc).__name__}), "
                                      "so it deleted nothing") from None
            try:
                if _google_still_connected(root):
                    note(GOOGLE_NOT_REVOKED)
                from service import hostplatform
                if hostplatform.IS_LINUX and not doc["full_pass"] and doc["phase"] == "started":
                    # Before the files: once they are gone nothing would try this again.
                    for line in _erase_saved_secrets():
                        note(line)
                engine_stopped = not _engine_running(root)
                if doc["full_pass"]:
                    # Also this reset's engine trash a killed cache-only pass moved but
                    # never recorded: it holds prompt-derived state.
                    unrecorded = ["engine/" + p for p in _engine_trash(root, user_home, doc["id"])]
                    sweep = retry_trash(root, user_home, sorted(set(doc["pending"]) | set(unrecorded)), doc["id"])
                    doc["pending"] = sweep["pending"]
                    if not doc["engine_cache"] and engine_stopped:
                        # The engine was running at the first pass; its cache is only a cache.
                        cache = erase_engine_caches(root, user_home, doc["id"])
                        doc["pending"] = sorted(set(doc["pending"]) | set(cache["trashed"]))
                        for line in cant_delete_lines(cache["stuck"]):
                            note(line)
                        doc["engine_cache"] = True
                else:
                    sweep = erase_home(root, user_home, engine_caches=engine_stopped, trash_id=doc["id"])
                    _clear_backend_log()
                    doc["full_pass"] = True
                    doc["pending"] = sweep["trashed"]
                    doc["engine_cache"] = engine_stopped
                    for line in cant_delete_lines(sweep["stuck"]):
                        note(line)
                _log(f"restart pass {doc['attempts']}: removed {len(sweep['removed'])}, "
                     f"{len(doc['pending'])} left")
            except Exception as exc:  # noqa: BLE001 — counted; it can't run past MAX_ATTEMPTS
                _log(f"restart pass {doc['attempts']} failed: {type(exc).__name__}")
            doc["in_progress"] = False
        finished = doc["full_pass"] and not doc["pending"] and doc["engine_cache"]
        if finished or doc["attempts"] >= MAX_ATTEMPTS:
            # Engine trash a killed pass moved but never recorded is said too, never dropped.
            with contextlib.suppress(OSError):
                unrecorded = ["engine/" + p for p in _engine_trash(root, user_home, doc["id"])]
                doc["pending"] = sorted(set(doc["pending"]) | set(unrecorded))
            if not doc["full_pass"]:
                note("Harbor couldn't finish deleting its data.")
            for line in cant_delete_lines(display_name(n) for n in doc["pending"]):
                note(line)
            if doc["full_pass"] and not doc["engine_cache"]:
                note("The engine's prompt cache was kept because the engine was still running.")
            from service.vault import PLAIN_COPY_RETURNING, plain_copy_left
            plain = plain_copy_left(user_home)
            if plain is not None:
                # The app erases it at every launch, before this pass; it couldn't. Named as found.
                note(PLAIN_COPY_RETURNING_LEFT if plain.name == PLAIN_COPY_RETURNING else PLAIN_COPY_LEFT)
            doc["phase"] = "erased"
            doc["in_progress"] = False
        else:
            doc["phase"] = "first-pass" if doc["full_pass"] else "started"
        doc["problems"] = problems
        try:
            write_marker(root, doc)
        except OSError as exc:
            raise ResetIncomplete(f"Harbor couldn't record the restart pass ({type(exc).__name__})") from None
        return doc


def unfinished_reason(home: Path | None = None) -> str | None:
    """Why the service must not start under the marker on disk, or None. It may
    start once the reset is "erased", or once the whole-home pass is recorded as
    complete (a later start only retries the trash, never anything new)."""
    if home is None:
        from service.paths import MOE_DIR
        home = MOE_DIR
    marker = read_marker(Path(home))
    if marker is None or isinstance(marker, InvalidMarker) or marker["phase"] == "erased":
        return None
    if marker["in_progress"]:
        return "the last restart pass was not recorded as finished"
    if not marker["full_pass"]:
        return "Harbor's data is not fully deleted yet"
    return None


def resume_or_exit(home: Path | None = None, user_home: Path | None = None) -> None:
    """service/main.py's first call in the backend the app launched: run the
    restart pass, then refuse to start (SystemExit, reason on stderr) while the
    reset is unrecorded or unfinished, so the service never writes data a later
    pass would erase. Each refusal costs at most one recorded pass."""
    try:
        resume_pending(home, user_home)
        reason = unfinished_reason(home)
    except ResetIncomplete as exc:
        reason = str(exc)
    except Exception as exc:  # noqa: BLE001 — unknown state: never start on it
        reason = f"the restart pass failed ({type(exc).__name__})"
    if reason:
        _log(f"Harbor's service is not starting: a reset is unfinished ({reason}). Quit and reopen Harbor "
             "to try again; if this keeps happening, delete ~/.moe/.reset-pending.")
        raise SystemExit(REFUSED_EXIT)


# --------------------------------------------------------------------------
# While resetting: nothing else runs
# --------------------------------------------------------------------------

class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False      # a reset is in progress (one at a time)
        self.sealed = False       # a reset began: refuse everything else until restart
        self.erased = False       # the service's files are gone (set only after erase_home returns)


state = _State()
RESETTING = "Harbor is resetting."
# Distinct: the only 503 the app accepts as "the service's part is done".
ERASED = "Harbor was reset."
# What the app still needs from a sealed service: the reset itself, whether the
# service is up (BackendManager reads /mode, the launch receipt /identity), and
# stopping the engine on the way out.
_SEALED_ALLOWED = frozenset({("POST", ROUTE), ("GET", "/health"), ("GET", "/mode"), ("GET", "/identity"),
                             ("POST", "/shutdown_omlx")})


class ResetGate:
    """Pure ASGI middleware: from the moment a reset starts, every other request
    is refused, so no sync, chat or scheduler writes state back."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if state.sealed and scope.get("type") in ("http", "websocket"):
            method = scope.get("method", "WEBSOCKET")
            if (method, scope.get("path", "")) not in _SEALED_ALLOWED:
                if scope["type"] == "http":
                    detail = ERASED if state.erased else RESETTING
                    await JSONResponse({"detail": detail}, status_code=503)(scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": 1013})
                return
        await self.app(scope, receive, send)


# --------------------------------------------------------------------------
# The route
# --------------------------------------------------------------------------

router = APIRouter()
# How long background work gets to stop before the reset goes on without it.
STOP_TIMEOUT = 10.0
ACTIONS_TIMEOUT = 5.0       # Linux: for a send or calendar change under way


def _cancel_requests() -> None:
    """Cancel requests already running (a chat turn, a sync), except this one."""
    from service.config import quarantine
    me = asyncio.current_task()
    for task in list(quarantine._active_requests):
        if task is not me and not task.done():
            task.cancel()


# Each scheduler child that starts its own task, and the global that holds it.
_CHILD_TASKS = (("service.assistant.mail_gists", "_task"), ("service.assistant.attention_runner", "_task"),
                ("service.assistant.day_plan_email", "_schedule_task"), ("service.proactive.cycle", "_task"),
                ("service.mail_memory.runner", "_task"), ("service.attachment_index", "_task"),
                ("service.personal_style", "_task"))


def _child_tasks() -> list:
    """The task each scheduler child keeps. Only modules already imported can have one."""
    found = []
    for name, attr in _CHILD_TASKS:
        task = getattr(sys.modules.get(name), attr, None)
        if isinstance(task, asyncio.Task):
            found.append(task)
    return found


def running_children() -> list:
    """The scheduler's own runs (a Daily Summary, a behavior tick) and the work it
    starts on its ticks, still running on this loop. Each is its own task, so
    cancelling the scheduler leaves them running: shutdown (service/main.py's
    lifespan) cancels them before the inference client closes."""
    from service.assistant import scheduler
    loop = asyncio.get_running_loop()
    tasks = [getattr(scheduler, "_brief_task", None), getattr(scheduler, "_behavior_task", None),
             *_child_tasks()]
    return [t for t in tasks if isinstance(t, asyncio.Task) and not t.done() and t.get_loop() is loop]


def _summary_folds() -> list:
    """Rolling-summary folds a finished turn left running (service/main.py). They are
    not requests, so _cancel_requests never sees them."""
    folds = getattr(sys.modules.get("service.main"), "_SUMMARY_TASKS", None)
    if not isinstance(folds, dict):
        return []
    loop = asyncio.get_running_loop()
    return [t for t in folds.values() if isinstance(t, asyncio.Task) and t.get_loop() is loop]


async def _stop_background(app, problems: list[dict]) -> None:
    from service import hostplatform
    from service.assistant import scheduler
    if hostplatform.IS_LINUX:
        # First, while whoever asked for it can still record the outcome.
        from service.linux import executors
        if cut_off := await executors.finish(ACTIONS_TIMEOUT):
            problems.append({"part": "actions", "detail": executors.unfinished(cut_off)})
    tasks = [t for t in getattr(app.state, "harbor_background_tasks", ()) or () if not t.done()]
    # The scheduler's own runs: a Daily Summary (or its day-one recompose) and a behavior tick.
    tasks += [t for t in (getattr(scheduler, "_brief_task", None), getattr(scheduler, "_behavior_task", None))
              if t is not None and not t.done()]
    # And the work it starts on its ticks. An in-flight gist or mail memory call would
    # otherwise write its cache back after the erase below, and a day-plan email send.
    tasks += [t for t in _child_tasks() if not t.done()]
    # A fold mid-call would write its summary into the chat history after the erase.
    tasks += [t for t in _summary_folds() if not t.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        _done, alive = await asyncio.wait(tasks, timeout=STOP_TIMEOUT)
        if alive:
            problems.append({"part": "background", "detail": f"{len(alive)} background task"
                             f"{'' if len(alive) == 1 else 's'} didn't stop in time; the next start erases again."})
    bridge = getattr(app.state, "harbor_bridge_link", None)
    if bridge is not None:
        try:
            await asyncio.wait_for(asyncio.to_thread(bridge.stop), 10)
        except Exception:  # noqa: BLE001
            problems.append({"part": "browser", "detail": "The browser connection didn't stop cleanly."})
    try:
        from service.mcp import manager as mcp_manager
        await asyncio.wait_for(mcp_manager.stop(), timeout=10)
    except Exception:  # noqa: BLE001
        problems.append({"part": "mcp", "detail": "A connected tool server did not stop cleanly."})
    try:
        from service.assistant import behavior_runtime
        await asyncio.wait_for(asyncio.to_thread(behavior_runtime.stop_for_reset), 30)
    except Exception:  # noqa: BLE001 — its files are deleted below either way
        problems.append({"part": "learned", "detail": "Learning didn't stop in time; the next start erases again."})


def _signins(count: int) -> str:
    return f"{count} Google sign-in{'' if count == 1 else 's'}"


GOOGLE_TIMEOUT = 30           # for each half of signing out of Google on Linux


async def _disconnect_google_linux(problems: list[dict]) -> int:
    """_disconnect_google where tokens and client secrets are in the password store: what an
    earlier disconnect left there goes too. Says only what is known to have happened."""
    from service import gmail_source
    remove = "Remove Harbor at myaccount.google.com/permissions."
    try:
        accounts = len(gmail_source.named_accounts())
    except Exception:  # noqa: BLE001
        accounts = 0
    unended = 0
    try:
        result = await asyncio.wait_for(gmail_source.disconnect(""), timeout=GOOGLE_TIMEOUT)
        # "unreadable", "elsewhere": still listed as left, so empty_store counts it.
        unended = sum(answer not in (*gmail_source.ENDED, "unreadable", "elsewhere")
                      for answer in result["revoked"].values())
    except Exception as exc:  # noqa: BLE001 — the files below still go
        # What it had done by then is lost, and empty_store can't see it any more.
        _log(f"Google sign-out didn't finish: {type(exc).__name__}")
        problems.append({"part": "google", "detail": "Google sign-out didn't finish, so Google may still list Harbor as "
                                                     f"connected. {remove}"})
    try:
        kept, missing, more, secret = await asyncio.wait_for(asyncio.to_thread(gmail_source.empty_store),
                                                    timeout=GOOGLE_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        _log(f"Google sign-ins weren't cleared: {type(exc).__name__}")
        problems.append({"part": "google", "detail": "Harbor couldn't check whether your Google sign-ins were ended and "
                                                     f"deleted from your saved passwords. {remove}"})
        return accounts
    if kept:
        problems.append({"part": "google", "detail": f"Harbor couldn't open your saved passwords, so {_signins(kept)} may "
                                                     f"be left there, and Google may not have ended "
                                                     f"{'it' if kept == 1 else 'them'}. {remove}"})
    if missing:
        problems.append({"part": "google", "detail": f"{_signins(missing)} {'was' if missing == 1 else 'were'} not in your "
                                                     f"saved passwords any more and may be left in a keyring Harbor used "
                                                     f"before. Google may not have ended {'it' if missing == 1 else 'them'}. "
                                                     f"{remove}"})
    if secret:
        problems.append({"part": "google", "detail": "Your Google app's secret may be left in your saved passwords."})
    if unended + more:
        problems.append({"part": "google_revoke", "detail": f"Google didn't confirm that {_signins(unended + more)} ended. "
                                                            f"Harbor's copy is deleted. {remove}"})
    return accounts


async def _disconnect_google(problems: list[dict]) -> int:
    from service import gmail_source, hostplatform
    if hostplatform.IS_LINUX:
        return await _disconnect_google_linux(problems)
    try:
        accounts = len(gmail_source.connected_accounts())
    except Exception:  # noqa: BLE001
        accounts = 0
    try:
        result = await asyncio.wait_for(gmail_source.disconnect(""), timeout=30)
    except Exception:  # noqa: BLE001 — the files below still go
        problems.append({"part": "google", "detail": say(
            "Google sign-out didn't finish. Google may still list Harbor as connected "
            "(myaccount.google.com/permissions), and a sign-in may be left in Keychain Access under com.harbor.google.")})
        return accounts
    revoked = (result or {}).get("revoked") or {}
    # "unreadable": its Keychain item couldn't be read, so Google was never asked.
    offline = sum(1 for v in revoked.values() if v in ("offline", "unreadable"))
    if offline:
        problems.append({"part": "google_revoke",
                         "detail": f"Couldn't reach Google to revoke {offline} sign-in"
                                   f"{'' if offline == 1 else 's'}. Harbor's copy is deleted; remove Harbor at "
                                   "myaccount.google.com/permissions if you want Google to forget it too."})
    return accounts


def legacy_key_accounts(home: Path) -> dict[str, list[str]]:
    """The provider-key accounts keychain_legacy.copy_forward could read from the
    pre-rename Keychain services, by credential kind: every Study provider (and the
    spare account the app saves beside it), and every keychain-backed endpoint in
    config.yaml (read before it is trimmed)."""
    from service.config.provider_credentials import keychain_account
    from service.study.connector import PROVIDERS
    study = sorted({account for provider in PROVIDERS for account in (provider, provider + ".pending")})
    inference: set[str] = set()
    doc = None
    path = home / "config.yaml"
    with contextlib.suppress(OSError, ValueError):
        if stat.S_ISREG(path.lstat().st_mode):
            import yaml
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, encoding="utf-8") as source:
                doc = yaml.safe_load(source.read())
    stack = [doc]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            ref, base_url = item.get("credential_ref"), item.get("base_url")
            if isinstance(ref, str) and ref.startswith("keychain:") and isinstance(base_url, str):
                inference.add(keychain_account(ref.partition(":")[2], base_url.rstrip("/")))
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return {"inference": sorted(inference), "study": study}


def _remove_legacy_keys_now(home: Path) -> bool:
    from service.config import keychain_legacy, provider_credentials
    from service.study import connector
    current = {"inference": provider_credentials.SERVICE, "study": connector.SERVICE}
    ok = True
    for kind, accounts in legacy_key_accounts(home).items():
        for account in accounts:
            ok = keychain_legacy.remove(kind, current[kind], account) and ok
    return ok


async def _remove_legacy_keys(home: Path, problems: list[dict]) -> None:
    """The app deletes Harbor's provider keys; their copies under the names from
    before the rename go here, or the next use would copy a deleted key back.

    On Linux nothing predates the rename, and no app has a part of its own: what each
    feature keeps outside Harbor's folder (the keyring) goes here instead."""
    from service import hostplatform
    if hostplatform.IS_LINUX:
        from service.linux import capabilities
        problems.extend({"part": "saved", "detail": line} for line in await capabilities.forget())
        try:
            # The store's own feature clears it in forget(), with this. Without it nothing did.
            unchecked = (store := _password_store()) is not None and not hasattr(store, "erase_all")
        except Exception:  # noqa: BLE001 — a store that can't be read wasn't cleared
            unchecked = True
        if unchecked:
            problems.append({"part": "saved", "detail": SECRETS_LEFT})
        return
    try:
        ok = await asyncio.wait_for(asyncio.to_thread(_remove_legacy_keys_now, home), 30)
    except Exception:  # noqa: BLE001 — reported; the files below still go
        ok = False
    if not ok:
        problems.append({"part": "keychain", "detail": "An API key saved before Harbor was renamed may still be "
                                                       "in Keychain Access; delete it there if you want it gone."})


def _reply(*, erased: bool, accounts: int, problems: list[dict], removed: int = 0, kept=(),
           detail: str = "") -> dict[str, Any]:
    # committed: MARKER is on disk, so this reset finishes even if this process can't.
    return {"committed": True, "erased": erased, "ok": erased and not problems, "removed": removed,
            "kept": sorted(kept), "google_accounts": accounts, "problems": problems, "detail": detail}


@router.post(ROUTE)
async def reset_harbor(request: Request) -> dict[str, Any]:
    require_app_caller(request)
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(422, "JSON object body required") from exc
    if not isinstance(body, dict) or body.get("confirm") != CONFIRM_PHRASE:
        raise HTTPException(422, "confirm must be the reset phrase")
    from service.paths import MOE_DIR
    user_home = Path.home()
    try:
        home = checked_home(MOE_DIR, user_home)
    except ResetRefused as exc:
        raise HTTPException(409, str(exc)) from None
    with state.lock:
        if state.erased:
            raise HTTPException(503, ERASED)
        if state.running:
            raise HTTPException(409, "A reset is already running.")
        state.running = True
    # Nothing destructive before the marker is on disk; after it, the reset is committed.
    marker = new_marker()
    try:
        write_marker(home, marker)
    except OSError:
        with state.lock:
            state.running = False
        raise HTTPException(500, "Couldn't start the reset (Harbor's folder isn't writable). Nothing was reset.") from None
    state.sealed = True
    _cancel_requests()
    problems: list[dict] = []
    accounts = 0
    try:
        await _stop_background(request.app, problems)
        accounts = await _disconnect_google(problems)
        await _remove_legacy_keys(home, problems)
        try:
            with _exclusive(home):
                sweep = await asyncio.to_thread(erase_home, home, user_home)
        except Exception as exc:  # noqa: BLE001 — reported exactly; MARKER finishes it next start
            done = "Google was signed out" if accounts else "Harbor's work was stopped"
            problems.append({"part": "files", "detail": f"{done}, but its files were not deleted "
                                                        f"({type(exc).__name__}). Quit and reopen Harbor to finish."})
            with contextlib.suppress(OSError):
                # Still "started": the restart pass erases the whole home.
                write_marker(home, {**marker, "problems": [p["detail"] for p in problems if p["part"] != "files"]})
            _log(f"erase failed: {type(exc).__name__}")
            return _reply(erased=False, accounts=accounts, problems=problems,
                          detail=problems[-1]["detail"])
        if sweep["failed"]:
            problems.append({"part": "files", "detail": " ".join(cant_delete_lines(sweep["failed"]))})
        with contextlib.suppress(OSError):
            # Never "erased" here: only the restart pass, with this service and the
            # engine stopped, may say that (resume_pending).
            write_marker(home, {**marker, "phase": "first-pass",
                                "problems": [p["detail"] for p in problems if p["part"] != "files"]})
        state.erased = not sweep["failed"]
    finally:
        with state.lock:
            state.running = False
    # Console record only: counts and Harbor's own file names, never personal data.
    _log(f"removed {len(sweep['removed'])} entries, kept {len(sweep['kept'])}, "
         f"google accounts {accounts}, problems {[p['part'] for p in problems]}, "
         f"macOS's own folders out of reach {sweep.get('unreachable', [])}")
    return _reply(erased=state.erased, accounts=accounts, problems=problems,
                  removed=len(sweep["removed"]), kept=sweep["kept"])
