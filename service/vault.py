"""Harbor's encrypted vault, as the service sees it.

When the vault is on, ~/.moe is the mount point of an AES-256 encrypted APFS
sparse bundle that the app unlocks at launch with a random 256-bit key kept in the
Keychain, and locks at quit (app/Sources/HarborApp/HarborVault.swift; design in
docs/vault.md). The service never touches the key or the image. It only:

- refuses to start while the vault is on but not unlocked, so nothing is ever
  written in plain text into the empty mount-point folder under the image
  (``require_unlocked_or_exit``, exit status ``LOCKED_EXIT``);
- finds the bundled engine's models (tens of GB and not personal data), which
  live outside the vault while it is on (``models_dir``). Everything else the
  engine keeps (its log, prompt cache, settings and key, HOME and TMPDIR) stays in
  ~/.moe/engine, inside the vault (``engine_dir``);
- on a Mac whose vault an older Harbor turned on, which moved the whole engine
  folder out, moves that state into the vault at the next start
  (``move_engine_state_in``).

Turning the vault off is the app's too (HarborVault.disable): it puts a plain ~/.moe
back, with the engine's state and models in ~/.moe/engine as a Harbor without the vault
keeps them, and removes the record, so everything here reads "off" again. While it runs
the record says "disabling", and the service refuses to start.

The state file sits outside ~/.moe so it can be read while the vault is locked:
``~/Library/Application Support/Harbor/Vault/vault.json``. The app writes it; the
service only reads it. A HARBOR_HOME override (tests, the QA sandbox) is never
the vault, so none of this applies to it.

On Linux the vault is a gocryptfs folder that Harbor's launcher opens
(service/linux/vault.py, docs/linux/vault.md), with the same record, states and exit
statuses. Only where the record is (``support_dir``) and what counts as unlocked
(``is_unlocked``) differ.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import stat
import sys
import time

from service import hostplatform

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
# service/harbor_reset.REFUSED_EXIT is 75; BackendManager.swift maps this one.
LOCKED_EXIT = 76
MARKER = ".harbor-vault"
# "off": the vault was turned off and ~/.moe is plain again; the app still has to delete the
# old image (HarborVault.cleanUpAfterTurnOff). Read as off everywhere here.
_STATES = {"migrating", "active", "disabling", "off"}
# The service refuses to start while the vault is part way through being turned off.
TURNING_OFF_EXIT = 77


# On Linux, in the usual folder: names the folder that has the record, when that is another.
LINUX_POINTER = "vault-is-at"


def linux_usual_support_dir(user_home: Path) -> Path:
    return user_home / ".local" / "share" / "harbor" / "vault"


def linux_support_dir(user_home: Path) -> Path:
    """$XDG_DATA_HOME/harbor/vault, unless the record is already somewhere else. A variable
    set in a terminal but not on the desktop (or the other way round) would otherwise hide
    the record, and a locked vault would read as "off": the service would then write plain
    files into the empty mount point. So the usual folder is looked in too, and it names the
    folder that was used when that was another one."""
    usual = linux_usual_support_dir(user_home)
    raw = os.environ.get("XDG_DATA_HOME", "")
    chosen = Path(raw) / "harbor" / "vault" if os.path.isabs(raw) and user_home == Path.home() else usual
    for folder in (chosen, usual):
        if os.path.lexists(folder / "vault.json"):
            return folder
    try:
        named = Path(os.fsdecode((usual / LINUX_POINTER).read_bytes()))
    except OSError:
        return chosen
    return named if named.is_absolute() and os.path.lexists(named / "vault.json") else chosen


def support_dir(user_home: Path | None = None) -> Path:
    if hostplatform.IS_LINUX:
        return linux_support_dir(user_home or Path.home())
    return (user_home or Path.home()) / "Library" / "Application Support" / "Harbor" / "Vault"


def state_path(user_home: Path | None = None) -> Path:
    return support_dir(user_home) / "vault.json"


def read_state(user_home: Path | None = None) -> dict | None:
    """The app's vault record, or None when the vault is off (no file).

    A file that exists but cannot be read or does not parse (nested too deeply to parse
    included), or is not a record the app writes (a state that isn't one of its words, say),
    is returned as ``{"state": "unreadable"}``: it must stop the service with the locked exit,
    never count as off and never raise."""
    path = state_path(user_home)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return {"state": "unreadable"}
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        return {"state": "unreadable"}
    if not isinstance(value, dict):
        return {"state": "unreadable"}
    state = value.get("state")
    if (value.get("schema_version") != SCHEMA_VERSION or not isinstance(state, str) or state not in _STATES
            or not isinstance(value.get("mountpoint"), str)):
        return {"state": "unreadable"}
    return value


def applies() -> bool:
    """The vault only ever holds the real ~/.moe, never a HARBOR_HOME override."""
    return not os.environ.get("HARBOR_HOME")


def is_unlocked(state: dict, user_home: Path | None = None) -> bool:
    """The vault's volume is mounted on ~/.moe and carries the vault's marker."""
    home = (user_home or Path.home()) / ".moe"
    if state.get("state") != "active" or Path(state["mountpoint"]) != home:
        return False
    if hostplatform.IS_LINUX:
        # Any mount will do for ismount. Here the kernel's own table must name our vault.
        from service.linux.vault import is_open
        return is_open(home, support_dir(user_home) / "cipher")
    try:
        return os.path.ismount(home) and (home / MARKER).is_file()
    except OSError:
        return False


def locked_reason(user_home: Path | None = None) -> str | None:
    """Why the service must not start now, or None."""
    if not applies():
        return None
    state = read_state(user_home)
    if state is None or state["state"] == "off":
        return None
    if state["state"] == "unreadable":
        return "Harbor's vault record can't be read"
    if state["state"] == "migrating":
        return "Harbor is still moving its data into the vault"
    if state["state"] == "disabling":
        return "Harbor is still moving its data out of the vault"
    if not is_unlocked(state, user_home):
        return "Harbor's encrypted vault is locked"
    return None


PLAIN_COPY = ".moe-vault-migrating"
# The plain copy a turn-off makes (HarborVault.Layout.returning); one an undone turn-off left
# is erased by the app at every launch, as the one above.
PLAIN_COPY_RETURNING = ".moe-vault-returning"


def plain_copy_left(user_home: Path | None = None) -> Path | None:
    """A plain copy of ~/.moe left beside it while the vault is on: the one turning the
    vault on moved in (HarborVault.Layout.staging), or the one a turn-off that was undone
    had made (Layout.returning), whichever is there first; else None. The app erases both
    at every launch (eraseLeftoverPlainCopy); with the vault off or moving, a folder of
    either name is never called one."""
    if not applies():
        return None
    state = read_state(user_home)
    if not state or state.get("state") != "active":
        return None
    for name in (PLAIN_COPY, PLAIN_COPY_RETURNING):
        plain = (user_home or Path.home()) / name
        if os.path.lexists(plain):
            return plain
    return None


def require_unlocked_or_exit(user_home: Path | None = None) -> None:
    """service/main.py's first check: never write user data outside an unlocked vault.
    A vault part way through being turned off has its own sentence and exit status
    (TURNING_OFF_EXIT), which the app tells apart (BackendManager.vaultTurningOffStatus)."""
    reason = locked_reason(user_home)
    if not reason:
        return
    state = read_state(user_home) or {}
    if state.get("state") == "disabling":
        print(f"Harbor's service is not starting: {reason}. Quit and reopen Harbor to finish turning the "
              "vault off.", file=sys.stderr, flush=True)
        raise SystemExit(TURNING_OFF_EXIT)
    print(f"Harbor's service is not starting: {reason}. Quit and reopen Harbor to unlock it.",
          file=sys.stderr, flush=True)
    raise SystemExit(LOCKED_EXIT)


# What the bundled engine keeps beside its models (service/engine/manager.EngineLayout).
# An older Harbor moved all of it out of the vault together with the models.
ENGINE_STATE = ("base", "home", "tmp", "engine.log", "engine.log.1", "engine.pid",
                "memory_guard.json", "model_dirs.json", "seeded_profiles.json")


def outside_engine_dir(user_home: Path | None = None) -> Path | None:
    """The engine folder outside the vault, which holds the models while the vault is
    on (the app's HarborVault.Layout.engine, named in the vault's record). None while
    the vault is off, still moving in or unreadable, for a record naming a relative
    path, and under a HARBOR_HOME override. A record naming none, from a vault an older
    Harbor turned on before the engine had a folder, means the app's own folder
    outside, which the app now always records and makes."""
    if not applies():
        return None
    state = read_state(user_home)
    if not state or state.get("state") != "active":
        return None
    engine = state.get("engine")
    if engine is None:
        return support_dir(user_home).parent / "engine"
    if isinstance(engine, str) and engine.startswith("/"):
        return Path(engine)
    return None


def _holds_models(folder: Path) -> bool:
    """Anything but Finder's .DS_Store; a folder that can't be read counts as full."""
    try:
        with os.scandir(folder) as entries:
            return any(entry.name != ".DS_Store" for entry in entries)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _holds_engine_state(folder: Path) -> bool:
    try:
        return any(os.path.lexists(folder / name) for name in ENGINE_STATE)
    except OSError:
        return False


def engine_dir(default: Path, user_home: Path | None = None) -> Path:
    """Where the bundled engine keeps its own state (its log, prompt cache, settings and
    key, HOME and TMPDIR): ``default``, ~/.moe/engine, which is inside the vault when it
    is on. The one exception is a Mac whose vault an older Harbor turned on, which
    moved the whole engine folder out: until that state has moved into the vault
    (move_engine_state_in), the engine keeps using it where it is, so nothing is lost
    and nothing starts over."""
    outside = outside_engine_dir(user_home)
    if outside is None or outside == default or os.path.lexists(default):
        return default
    return outside if _holds_engine_state(outside) else default


def models_dir(default: Path, user_home: Path | None = None) -> Path:
    """Where the bundled engine's models go: ``default`` (in the engine's own folder),
    or, while the vault is on, the folder outside it, so tens of GB of models that are
    not personal data never fill the vault. Every download lands here."""
    outside = outside_engine_dir(user_home)
    return default if outside is None else outside / "models"


def models_left_inside(default: Path, user_home: Path | None = None) -> Path | None:
    """``default`` (~/.moe/engine/models) while the vault is on and it still holds
    models, else None. A vault an older Harbor turned on before the engine had a folder
    recorded none, so the models downloaded since are inside it. They are never moved or
    deleted: the engine lists this folder after models_dir, and setup and the download
    checks look in it too, so none of them is downloaded again."""
    outside = outside_engine_dir(user_home)
    if outside is None or outside / "models" == default or not _holds_models(default):
        return None
    return default


# --------------------------------------------------------------------------
# Moving an older Harbor's engine state into the vault
# --------------------------------------------------------------------------

# The copy being made, at the top of ~/.moe; one a stopped start left is thrown away. It
# holds a copy of the engine's settings and key, so it is a credential root in the tool
# policy (service/safety/policy._credential_roots), as the engine's own key is.
MOVING_IN = ".engine-moving-in"
# The engine's prompt cache and logs inside base/: never moved in as links, or the engine
# would go on writing them in plain files wherever the link points (HarborVault.engineLinksRefused).
_LINKS_IN_BASE = ("base/cache", "base/logs")
# In ~/.moe/engine once the copy is in place: what the move copied, every folder, link and file
# of each entry with a file's size and SHA-256 ({"copied": {name: _listing}}), so that only
# what is still that copy is deleted from the folder outside. An earlier build of the move
# wrote a list of names only, which records no file (_read_note).
MOVED_IN = ".moved-in.json"
# In ~/.moe/engine for good once the engine's state there is proven to be the state that was
# outside: written into the copy beside the note, so the rename puts both in place at once, or
# written before a copy outside is erased on a listing match (_erase_stale_outside, which takes
# it away again if an engine turns out to run before anything is erased). It names
# only ENGINE_STATE entries. With it, what an older Harbor writes outside again is stale.
MOVED_MARK = ".state-moved-in"
# In the folder outside: what an older Harbor wrote there after a move, kept rather than erased
# where it differs from ~/.moe/engine (_erase_stale_outside), one dated folder per start that
# kept anything. Private (0700), never read as the engine's state, and never erased by Harbor.
# It can hold the engine's settings and key, so it is a credential root in the tool policy.
KEPT = "kept-from-an-older-harbor"
# The engine's own state that holds nothing the person set: logs, the pid file, TMPDIR, and the
# prompt cache and logs inside base/. Erased with the rest even where it differs.
_DISPOSABLE = ("engine.log", "engine.log.1", "engine.pid", "tmp")
_DISPOSABLE_IN_BASE = ("cache", "logs")
_SPACE_MARGIN = 512 * 1024 * 1024


def move_engine_state_in(user_home: Path | None = None, engine_running=None) -> str | None:
    """Moves the bundled engine's own state (ENGINE_STATE: its log, prompt cache,
    settings and key, HOME and TMPDIR) from the folder outside the vault into
    ~/.moe/engine, on a Mac whose vault an older Harbor turned on, which moved the
    whole engine folder out. The service the app launched runs it at start, before
    anything resolves the engine's folder (service/main.py).

    It never moves or deletes a model, or anything else in that folder, and does
    nothing unless the vault is on and unlocked and the folder outside is Harbor's
    own real folder. Any step can be cut short and run again. The state is copied
    into ~/.moe/.engine-moving-in and checked file by file (SHA-256). That copy is
    renamed to ~/.moe/engine in one step, carrying a note of every file it copied (size
    and SHA-256) and a mark that it was moved in (MOVED_MARK), and only then is the state
    outside deleted; a start that finds the note finishes the deleting, of what is still
    that copy only (_delete_outside). Until the rename, the
    engine keeps using the folder outside (engine_dir). Nothing moves while an engine
    may still run from there, or without the space for a second copy. A ~/.moe/engine
    made some other way is never moved over or merged into, and the state outside is
    erased only once it is proven stale (_erase_stale_outside).

    Returns what happened, or None when there was nothing to do. It is written to the
    log; an outcome that leaves the state outside where it is ("left where it is: ...")
    as a warning, since it stays in plain files until something changes."""
    try:
        outcome = _move_engine_state_in(user_home, engine_running or _engine_running)
    except Exception as exc:  # noqa: BLE001 — the service starts on the older layout instead
        outcome = f"not moved in ({type(exc).__name__}); the engine keeps using the folder outside"
    if outcome:
        line = f"[vault] the engine's log and prompt cache: {outcome}"
        if outcome.startswith(("left where it is", "kept")):
            log.warning(line)
        else:
            print(line, file=sys.stderr, flush=True)
    return outcome


def _move_engine_state_in(user_home: Path | None, engine_running) -> str | None:
    if not applies():
        return None
    user_home = Path.home() if user_home is None else Path(user_home)
    state = read_state(user_home)
    if not state or state.get("state") != "active" or not is_unlocked(state, user_home):
        return None
    outside = outside_engine_dir(user_home)
    if outside is None or not os.path.lexists(outside):
        return None
    home = user_home / ".moe"
    inside = home / "engine"
    if not _harbors_own_folder(outside, user_home):
        return "left where it is: the folder outside isn't Harbor's own" if _holds_engine_state(outside) else None
    if os.path.lexists(inside):
        odd = _not_the_vaults_own(inside, outside)
        if odd:
            # engine_dir still uses it, so the engine may run on the folder outside through
            # it: what is there may be live, never a stale copy, and no note seen through it counts.
            return f"left where it is: {odd}" if _holds_engine_state(outside) else None
    note = inside / MOVED_IN
    # Only the note the move wrote counts, and that is always a regular file. A link or a
    # folder at its name is something made by hand: it proves no copy, so what follows asks
    # for the mark or the listing, as for a mark that isn't a plain file.
    if _plain_file(note):
        return _delete_outside(outside, note, engine_running)
    if os.path.lexists(inside):
        return _erase_stale_outside(outside, inside, engine_running) if _holds_engine_state(outside) else None
    names = [name for name in ENGINE_STATE if os.path.lexists(outside / name)]
    if not names:
        return None
    # base itself first: base/cache is never looked at through a linked base.
    linked = ([name for name in names if os.path.islink(outside / name)]
              + [rel for rel in _LINKS_IN_BASE if os.path.islink(outside / rel)])
    if linked:
        # Copied as a link, it would still point at plain files: the engine keeps using it there.
        return f"left where it is: {linked[0]} in the folder outside is a link"
    if engine_running(outside):
        return "waiting: an engine may still be running from the folder outside"
    stage = home / MOVING_IN
    try:
        if os.path.lexists(stage):
            _remove(stage)      # an unfinished copy: nothing outside was deleted before the rename
        needed = sum(_bytes(outside / name) for name in names) + _SPACE_MARGIN
        if _free(home) < needed or _free(outside) < needed:
            return "waiting: not enough free disk space"
        stage.mkdir(mode=0o700)
        for name in names:
            _copy(outside / name, stage / name)
        copied = {}
        for name in names:
            copied[name] = _listing(stage / name)
            if _listing(outside / name) != copied[name]:
                raise OSError(errno.EIO, f"the copy of {name} differs")
        _write_note(stage / MOVED_IN, {"copied": copied})
        _write_note(stage / MOVED_MARK, names)
        os.sync()
        os.rename(stage, inside)
        os.sync()
    except OSError as exc:
        with contextlib.suppress(OSError):
            if os.path.lexists(stage):
                _remove(stage)
        return f"not moved in ({type(exc).__name__}); the engine keeps using the folder outside"
    return _delete_outside(outside, note, engine_running)


def _harbors_own_folder(folder: Path, user_home: Path) -> bool:
    """The real folder where the app keeps the engine outside the vault, owned by this
    user: never a link, never another folder a record might name."""
    try:
        info = folder.lstat()
        expected = support_dir(user_home).parent.resolve(strict=True) / "engine"
        return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and folder.resolve(strict=True) == expected)
    except (OSError, RuntimeError):
        return False


def _not_the_vaults_own(inside: Path, outside: Path) -> str | None:
    """Why ~/.moe/engine, which exists, isn't the engine's own real folder in the vault, or
    None when it is: a link (to the folder outside, say), anything but a folder, or the
    folder outside itself. Read without following a link."""
    try:
        info = inside.lstat()
        if stat.S_ISLNK(info.st_mode):
            return "~/.moe/engine is a link"
        if not stat.S_ISDIR(info.st_mode):
            return "~/.moe/engine isn't a real folder"
        if os.path.samefile(inside, outside):
            return "~/.moe/engine is the folder outside"
    except OSError:
        return "~/.moe/engine can't be read"
    return None


def _reaches_outside(inside: Path, outside: Path) -> str | None:
    """Why the engine, using ~/.moe/engine (a real folder), may still read and write the
    folder outside through it, or None: ~/.moe/engine lies in the folder outside (by file
    identity), or one of its own entries (ENGINE_STATE) is a link or holds one anywhere
    further down, wherever it points. A link's target is never judged by its spelling:
    another letter case, /System/Volumes/Data, or a second link beside them reaches the
    same files. Harbor makes no link there (base holds the settings, per-model settings,
    prompt cache and logs; home and tmp the engine's HOME and TMPDIR files), so only one
    made by hand stops the erase. What is outside may then be live, never a stale copy.
    Read without following a link; what can't be read counts as reaching it."""
    try:
        there = os.stat(outside)
        real = Path(os.path.realpath(inside))
        if any(os.path.samestat(os.stat(folder), there) for folder in (real, *real.parents)):
            return "~/.moe/engine is in the folder outside"
        for name in ENGINE_STATE:
            entry = inside / name
            try:
                mode = entry.lstat().st_mode
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(mode):
                return f"~/.moe/engine/{name} is a link"
            if not stat.S_ISDIR(mode):
                continue
            for folder, dirs, files in os.walk(entry, followlinks=False, onerror=_raise):
                for item in dirs + files:
                    path = os.path.join(folder, item)
                    if stat.S_ISLNK(os.lstat(path).st_mode):
                        return f"~/.moe/engine/{os.path.relpath(path, inside)} is a link"
    except OSError:
        return "~/.moe/engine can't be read"
    return None


def _delete_outside(outside: Path, note: Path, engine_running) -> str:
    """The second half of a move: delete from the folder outside what the move copied into
    ~/.moe/engine, then the note. It runs right after the rename and again at every start
    that finds the note, since the deleting can be cut short (a crash, a power cut) and an
    older Harbor or its engine may run before the next start and write the folder outside
    again: fresh settings and a new key, a longer log, files the move never saw.

    So an ENGINE_STATE entry outside is deleted only once it is proven to be the copy moved
    in: every folder, link and file in it is in the note's record of what was copied, of the
    same kind, link target, size and SHA-256 (what the move compared). What the cut already
    deleted never counts against it, and nor does anything in ~/.moe/engine, where the engine
    goes on writing its pid file, log, settings and prompt cache. A note an earlier build
    wrote, names only, or one that can't be read, records no file: there ~/.moe/engine must
    hold the entry as it is (the listing match, _first_not_held).

    An entry holding anything else is left whole, named in the outcome, which the service
    logs as a warning at every start, and the note stays: without it, the next start would
    take the mark alone as proof and erase that entry as stale (_erase_stale_outside). It can
    be deleted by hand once nothing in it is needed; the next start then removes the note.
    Never a model, nothing while the engine may reach the folder outside through
    ~/.moe/engine (_reaches_outside), and nothing while an engine may run from the folder
    outside, asked again right before deleting since comparing can take a while: the note
    stays, so a later start tries again."""
    inside = note.parent
    linked = _reaches_outside(inside, outside)
    if linked:
        return f"left where it is: {linked}"
    if engine_running(outside):
        return _MAY_STILL_RUN
    names, copied = _read_note(note)
    proven, unproven = [], []
    for name in ENGINE_STATE:
        if os.path.lexists(outside / name):
            why = _not_the_copy(outside, inside, name, names, copied)
            if (not why and name == "base" and os.path.lexists(outside / "base" / "settings.json")
                    and not _plain_file(inside / "base" / "settings.json")):
                # ~/.moe/engine was emptied since the move (by hand: the note and the mark,
                # dot files, outlive `rm -rf engine/*`): the settings and key outside are
                # the only ones left, as on the mark (_erase_stale_outside).
                why = "base/settings.json is missing from ~/.moe/engine"
            if why:
                unproven.append(why)
            else:
                proven.append(name)
    if engine_running(outside):     # one may have started while every file was compared
        return _MAY_STILL_RUN
    left = []
    for name in proven:
        try:
            _remove(outside / name)
        except FileNotFoundError:
            continue
        except OSError:
            left.append(name)
    still = "still to delete from the folder outside: " + ", ".join(left) if left else ""
    if unproven:
        return "left where it is: not proven to be the copy moved in: " + "; ".join(unproven) + (
            f"; {still}" if still else "")
    if still:
        return f"moved in; {still}"
    arrived = [name for name in ENGINE_STATE if os.path.lexists(outside / name)]
    if arrived:
        # Written outside while the rest was compared and deleted: never compared, so the
        # note stays and the next start compares it, instead of the mark erasing it as stale.
        return ("left where it is: not proven to be the copy moved in: "
                + "; ".join(f"{name} appeared outside while it was compared" for name in arrived))
    with contextlib.suppress(FileNotFoundError):
        note.unlink()
    return "moved in"


def _read_note(note: Path) -> tuple[list[str], dict[str, dict[str, tuple]] | None]:
    """The ENGINE_STATE names the move's note says were copied, and its record of each:
    every folder, link and file under it by its path from it ("" for itself), as _entry
    gives them. A note in the form an earlier build wrote, a list of names, has no record
    (None); one that can't be read or isn't either form names everything and has none."""
    try:
        value = json.loads(note.read_text())
    except (OSError, ValueError, RecursionError):
        value = None
    if isinstance(value, dict):
        copied = _record(value.get("copied"))
        if copied is not None:
            return [name for name in ENGINE_STATE if name in copied], copied
    if isinstance(value, list):
        return [name for name in ENGINE_STATE if name in value], None
    return list(ENGINE_STATE), None


def _record(copied) -> dict[str, dict[str, tuple]] | None:
    """A note's record of what was copied, as _listing gives it per name, or None unless every
    entry in it is one _entry gives: a folder, a link and its target, a file's size and SHA-256."""
    if not isinstance(copied, dict):
        return None
    record = {}
    for name, listing in copied.items():
        if not isinstance(listing, dict):
            return None
        record[name] = {}
        for rel, entry in listing.items():
            entry = tuple(entry) if isinstance(entry, list) else ()
            if not (entry == ("folder",)
                    or (len(entry) == 2 and entry[0] == "link" and isinstance(entry[1], str))
                    or (len(entry) == 3 and entry[0] == "file" and type(entry[1]) is int
                        and isinstance(entry[2], str))):
                return None
            record[name][rel] = entry
    return record


# Why an entry outside isn't proven the copy moved in, by the note's record, or, for a note
# without one, by ~/.moe/engine.
_NOT_RECORDED = {"missing": "wasn't moved in", "differs": "changed since the move", "unreadable": "can't be read"}
_NOT_INSIDE = {"missing": "is missing from ~/.moe/engine", "differs": "differs in ~/.moe/engine",
               "unreadable": "can't be read"}


def _not_the_copy(outside: Path, inside: Path, name: str, names: list[str], copied) -> str | None:
    """Why the ENGINE_STATE entry ``name`` in the folder outside isn't proven to be the copy
    moved in, or None when it is (_delete_outside). Kinds, link targets and sizes are compared
    first, and every file's SHA-256 only once all of them match."""
    if name not in names:
        return f"{name} wasn't moved in"
    if copied is None:
        def held(rel, _under, digest):
            return _entry(inside / rel, digest=digest)
        words = _NOT_INSIDE
    else:
        listing = copied[name]

        def held(_rel, under, digest):
            entry = listing[under]
            return entry if digest or entry[0] != "file" else (*entry[:2], None)
        words = _NOT_RECORDED
    for digest in (False, True):
        unlike = _first_unlike(outside / name, name, held, digest)
        if unlike:
            return f"{unlike[0]} {words[unlike[1]]}"
    return None


_MAY_STILL_RUN = ("left where it is: ~/.moe/engine is already in the vault, and an engine may still run "
                  "from the folder outside")


def _erase_stale_outside(outside: Path, inside: Path, engine_running) -> str:
    """~/.moe/engine is already in the vault and in use, with no note of a move under way,
    and engine_dir never reads the folder outside again. The engine's state still outside
    (its log and prompt cache, and its settings and API key, HOME, TMPDIR, pid file and
    records too) is cleared away only once it is proven to be a stale copy, one of two ways:

    - the mark a move left in ~/.moe/engine (MOVED_MARK): the state there is the copy that
      move checked file by file, so what is outside was written after it (by an older
      Harbor that ran again, say). The mark is never checked again and outlives a
      ~/.moe/engine emptied by hand (`rm -rf ~/.moe/engine/*` skips a dot file), so while
      the folder outside holds base/settings.json and ~/.moe/engine has none of its own as a
      plain file, the mark proves nothing: that file may be the only copy of the engine's
      settings and key. What that older Harbor wrote may hold settings, a key or per-model
      settings the person changed while using it, so on the mark an entry is erased only
      where ~/.moe/engine holds every folder and file of it as it is (the comparison below),
      or where it holds nothing the person set (_DISPOSABLE: the log, pid file and TMPDIR,
      and base/'s prompt cache and logs). Anything else is kept: moved, by a rename, into a
      new dated folder in KEPT in the folder outside, private, which nothing reads as the
      engine's state and Harbor never erases;
    - ~/.moe/engine holds every folder and file of it as it is outside, by the move's own
      SHA-256 check (_first_not_held). What is only in ~/.moe/engine never counts: the
      engine goes on writing there. The mark is written first, so an erase cut short
      finishes at a later start even once the engine has written over the copy inside
      (on the mark, as above: whatever no longer matches is kept, never erased).
      If an engine may run from the folder outside when it is asked again (below),
      or the question fails, nothing is erased and the mark just written is taken away
      again, so a later start compares afresh instead of erasing what that engine writes
      meanwhile as stale (if the mark cannot be removed, it stays and is proof as before).

    Without either, ~/.moe/engine was made some other way (by hand, by a script, or by an
    engine that started on an empty folder), and what is outside may be the only copy of
    the engine's key, settings and per-model settings: it is left where it is, said at
    every start, and nothing is merged into the folder in the vault.

    Once proven, and once no engine may run from there, asked again right before erasing on
    either proof (comparing can take a while, and an engine that has just started may not
    have written its pid file at the first question), every ENGINE_STATE entry outside is
    erased or kept, each erased as _delete_outside erases it: a link only as a link, never
    what it points at, and never a folder holding another file system (a link is kept as a
    link). Models, and anything else in that folder, are never touched, and nothing is
    erased or kept while the engine may reach the folder outside through a link in
    ~/.moe/engine (_reaches_outside), mark or no mark. What can't be erased or kept is named
    and tried at the next start."""
    linked = _reaches_outside(inside, outside)
    if linked:
        return f"left where it is: {linked}"
    if engine_running(outside):
        return _MAY_STILL_RUN
    wrote_mark = False
    present = [name for name in ENGINE_STATE if os.path.lexists(outside / name)]
    if not _moved_in_here(inside):
        missing = _first_not_held(outside, inside)
        if missing:
            return f"left where it is: ~/.moe/engine was made without moving the engine's state in, and {missing}"
        try:
            _write_note(inside / MOVED_MARK, present)
            os.sync()
            wrote_mark = True
        except OSError as exc:
            return f"left where it is: ~/.moe/engine/{MOVED_MARK} can't be written ({type(exc).__name__})"
        keep = []
    elif os.path.lexists(outside / "base" / "settings.json") and not _plain_file(inside / "base" / "settings.json"):
        return "left where it is: ~/.moe/engine/base/settings.json is missing there"
    else:
        # Compared before the engine is asked about again: comparing can take a while.
        keep = [name for name in present if name not in _DISPOSABLE and not _held_inside(outside, inside, name)]
    # Asked again right before erasing, on either proof: one may have started while every file
    # was compared, or since the first question, before it had written its pid file.
    running = True
    try:
        running = engine_running(outside)
    finally:
        if running and wrote_mark:
            # The mark this call wrote vouches for what was compared a moment ago, not for
            # what that engine writes from now on, and nothing has been erased yet: without
            # it, the next start compares again instead of erasing those writes as stale.
            # The same when the question itself fails: nothing is known, so nothing is proven.
            with contextlib.suppress(OSError):
                (inside / MOVED_MARK).unlink()
    if running:
        return _MAY_STILL_RUN
    unerased, unkept, kept, appeared, folder = [], [], [], [], None
    for name in ENGINE_STATE:
        path = outside / name
        if name not in present:
            # Written outside while the rest was compared: never compared, so never erased or
            # kept now; the next start compares it.
            if os.path.lexists(path):
                appeared.append(name)
            continue
        try:
            if not os.path.lexists(path):
                continue
            if name not in keep:
                _remove(path)
                continue
        except FileNotFoundError:
            continue
        except OSError:
            unerased.append(name)
            continue
        try:
            if name == "base" and stat.S_ISDIR(path.lstat().st_mode):
                for sub in _DISPOSABLE_IN_BASE:
                    if os.path.lexists(path / sub):
                        _remove(path / sub)
            folder = folder or _kept_folder(outside)
            os.rename(path, folder / name)
            kept.append(name)
        except FileNotFoundError:
            continue
        except OSError:
            unkept.append(name)
    if folder is not None and not kept:
        with contextlib.suppress(OSError):
            folder.rmdir()      # nothing moved in: no empty dated folder is left at each start
    still = "".join(f"; still to {verb} from the folder outside: " + ", ".join(names)
                    for verb, names in (("erase", unerased), ("clear", unkept)) if names)
    if appeared:
        still += "; " + ", ".join(appeared) + " appeared outside while it was compared, so it is compared at the next start"
    if kept:
        return (f"kept what differs from ~/.moe/engine in the folder outside's {KEPT}/{folder.name}: "
                + ", ".join(kept) + "; the rest was erased" + still)
    if still:
        return "~/.moe/engine was already in the vault" + still
    return "erased from the folder outside: ~/.moe/engine was already in the vault"


def _held_inside(outside: Path, inside: Path, name: str) -> bool:
    """Whether ~/.moe/engine holds every folder, link and file of the ENGINE_STATE entry
    ``name`` in the folder outside, at the same place, of the same kind, a file with the same
    size and SHA-256 (sizes first, as _first_not_held compares). base/'s prompt cache and
    logs are left out: they are erased either way. What can't be read is not held."""
    def held(rel, _under, digest):
        return _entry(inside / rel, digest=digest)

    skip = _DISPOSABLE_IN_BASE if name == "base" else ()
    return all(_first_unlike(outside / name, name, held, digest, skip=skip) is None for digest in (False, True))


def _kept_folder(outside: Path) -> Path:
    """A new, dated folder in KEPT in the folder outside, both private (0700): where an entry
    that differs from ~/.moe/engine goes instead of being erased. KEPT must be a real folder
    of this user (a link there is never followed); one that isn't stops the keeping, and the
    entry stays where it is."""
    kept = outside / KEPT
    with contextlib.suppress(FileExistsError):
        kept.mkdir(mode=0o700)
    info = kept.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError(errno.EEXIST, f"{KEPT} isn't a folder of Harbor's")
    os.chmod(kept, 0o700)
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    for n in range(1000):
        folder = kept / (stamp if n == 0 else f"{stamp}-{n}")
        try:
            folder.mkdir(mode=0o700)
            return folder
        except FileExistsError:
            continue
    raise OSError(errno.EEXIST, "no new folder for what is kept")


def _remove(path: Path) -> None:
    """Delete one entry without following a link. A folder holding another file system
    (a mount point) is refused, not entered."""
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        path.unlink()
        return
    if not shutil.rmtree.avoids_symlink_attacks:
        raise OSError(errno.ENOTSUP, "symlink-safe removal unavailable")
    for folder, _dirs, _files in os.walk(path, followlinks=False):
        if os.lstat(folder).st_dev != info.st_dev:
            raise OSError(errno.EXDEV, "another file system is mounted inside")
    shutil.rmtree(path)


def _not_data(folder: str, names: list[str]) -> list[str]:
    """Sockets, pipes and devices: never copied. (The app's move-in into the vault copies
    with ditto, which would block on a pipe, so it refuses to start while ~/.moe holds
    any of them: HarborVault.firstSpecialEntry.)"""
    skipped = []
    for name in names:
        mode = os.lstat(os.path.join(folder, name)).st_mode
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
            skipped.append(name)
    return skipped


def _copy(source: Path, target: Path) -> None:
    """One entry, links as links, with its modes and times."""
    mode = source.lstat().st_mode
    if stat.S_ISLNK(mode):
        os.symlink(os.readlink(source), target)
    elif stat.S_ISDIR(mode):
        shutil.copytree(source, target, symlinks=True, ignore=_not_data)
    elif stat.S_ISREG(mode):
        shutil.copy2(source, target, follow_symlinks=False)


def _raise(error: OSError) -> None:
    raise error


def _under(root: Path):
    """``root`` (as "") and every entry under it with its path from ``root``, in name
    order, never following a link."""
    yield root, ""
    if not stat.S_ISDIR(root.lstat().st_mode):
        return
    for folder, dirs, files in os.walk(root, followlinks=False, onerror=_raise):
        dirs.sort()
        for name in dirs + sorted(files):
            path = Path(folder) / name
            yield path, str(path.relative_to(root))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _entry(path: Path, digest: bool = True) -> tuple | None:
    """What the move's check compares of one entry, read without following a link: a
    folder; a link and its target; a file's size and SHA-256 (None without ``digest``).
    None for a socket, pipe or device, which is not data."""
    info = path.lstat()
    if stat.S_ISDIR(info.st_mode):
        return ("folder",)
    if stat.S_ISLNK(info.st_mode):
        return ("link", os.readlink(path))
    if stat.S_ISREG(info.st_mode):
        return ("file", info.st_size, _sha256(path) if digest else None)
    return None


def _listing(root: Path) -> dict[str, tuple]:
    """Every folder, link and file at and under ``root`` (``root`` itself as ""): its
    kind, a link's target, a file's size and SHA-256. Sockets and pipes are not data."""
    found: dict[str, tuple] = {}
    for path, rel in _under(root):
        entry = _entry(path)
        if entry is not None:
            found[rel] = entry
    return found


def _plain_file(path: Path) -> bool:
    """Whether ``path`` is a regular file, read without following a link."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _moved_in_here(inside: Path) -> bool:
    """Whether ~/.moe/engine carries the mark of a move (MOVED_MARK), as a regular file."""
    return _plain_file(inside / MOVED_MARK)


# ENGINE_STATE in the order _first_not_held compares it: the single files (the log, pid file
# and records) first, then base, home and tmp, which can hold far more (base/cache is the
# prompt cache, up to 2 GB).
_FILES_FIRST = tuple(sorted(ENGINE_STATE, key=lambda name: name in ("base", "home", "tmp")))


def _first_not_held(outside: Path, inside: Path) -> str | None:
    """Why ~/.moe/engine doesn't hold the engine's state that is in the folder outside, or
    None when it does: every ENGINE_STATE entry outside, and every folder and file under
    one, is at the same path in ~/.moe/engine, of the same kind, a file with the same size
    and SHA-256 (what the move's own check compares, _listing). A link is compared by its
    target too, but never matches: one outside could only be matched by one at the same place
    in ~/.moe/engine, and any link there stops the erase before this runs (_reaches_outside),
    so state outside that holds a link is proven stale only by the mark. An entry only in
    ~/.moe/engine never counts: the engine goes on writing there. Sockets and pipes are not
    data. Read without following a link; what can't be read counts as not held.

    While the state outside is left where it is, this runs at every start, so it compares
    in two passes: every entry's kind, link target and size first, and, only when all of
    them match, every file's SHA-256. A missing or resized file, a pid file the engine
    rewrote say, is found without reading any file. Each pass takes the single files before
    base, home and tmp (_FILES_FIRST)."""
    def held(rel, _under, digest):
        return _entry(inside / rel, digest=digest)

    for digest in (False, True):
        for name in _FILES_FIRST:
            if os.path.lexists(outside / name):
                unlike = _first_unlike(outside / name, name, held, digest)
                if unlike:
                    return f"{unlike[0]} {_NOT_HELD[unlike[1]]}"
    return None


_NOT_HELD = {"missing": "is missing there", "differs": "differs there", "unreadable": "can't be read"}


def _first_unlike(source: Path, name: str, held, digest: bool, skip=()) -> tuple[str, str] | None:
    """The first folder, link or file at or under ``source``, the ENGINE_STATE entry ``name``
    in the folder outside, that isn't as ``held`` has it: its path from the folder outside and
    "missing", "differs" or "unreadable"; None when every one is. ``held(rel, under, digest)``
    gives the entry at that path (``under`` is its path from ``source``) as _entry gives it,
    raising KeyError, FileNotFoundError or NotADirectoryError when there is none. Without
    ``digest``, kinds, link targets and sizes are compared and no file is read. Sockets and
    pipes are not data. Read without following a link; what can't be read is "unreadable".
    Entries named in ``skip`` (paths from ``source``), and everything under them, are left out."""
    rel = name
    try:
        for path, under in _under(source):
            if any(under == part or under.startswith(part + "/") for part in skip):
                continue
            rel = f"{name}/{under}" if under else name
            there = _entry(path, digest=digest)
            if there is None:
                continue
            try:
                here = held(rel, under, digest)
            except (KeyError, FileNotFoundError, NotADirectoryError):
                return rel, "missing"
            if here != there:
                return rel, "differs"
    except OSError:
        return rel, "unreadable"
    return None


def _bytes(root: Path) -> int:
    """The size of the files at and under ``root``, not following links."""
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode):
        return info.st_size if stat.S_ISREG(info.st_mode) else 0
    total = 0
    for folder, _dirs, files in os.walk(root, followlinks=False, onerror=_raise):
        for name in files:
            entry = os.lstat(os.path.join(folder, name))
            total += entry.st_size if stat.S_ISREG(entry.st_mode) else 0
    return total


def _free(path: Path) -> int:
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize


def _write_note(path: Path, value) -> None:
    """A new file holding ``value`` as JSON (never over an entry already there, never through
    a link), written and synced. One that can't be finished is removed, so a torn note or mark
    is never left for a later start to trust."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(value, out)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise


def _command_of(pid: int) -> str | None:
    """A process's command line, or None when it can't be read (harbor_reset's rule)."""
    import subprocess
    try:
        done = subprocess.run(["/bin/ps", "-ww", "-p", str(pid), "-o", "command="],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode in (0, 1) else None


def _engine_running(folder: Path) -> bool:
    """Whether engine.pid in this folder may still name a running engine, by the rule
    engine.manager.reap_orphan kills by. One that can't be told counts as running:
    nothing is copied while it might be writing."""
    if not os.path.lexists(folder / "engine.pid"):
        return False
    from service.engine.manager import recorded_engine
    record = recorded_engine(folder / "engine.pid", folder / "base", None, command_of=_command_of)
    return record is not None and record[1] is not False
