"""Browser history for the Linux build: the same host + path + title the Mac app reads.

Reads Chromium-family browsers and Firefox from their own history files, once the person
turns Browser history on, and publishes what it read through apply_browser_history_sync()
as one full versioned snapshot (service/tools/browser_history_tools.py).

IMPORTANT rules:
- Off by default. The switch is a private file under moe_dir(); anything but a JSON true is
  off. While it is off nothing is opened, not even a browser folder to see what exists.
- Never open a browser's own file with SQLite: the browser holds locks, and a read in place
  could change it. The file and its -wal/-journal go into a fresh 0700 folder under
  Harbor's own cache folder (copy_root(), not a temporary folder that may be in memory), and
  the copy is read, then deleted, on every path out. Copies a crash left behind are removed
  when the schedule starts.
- One pass, copies and queries included, stops after PASS_LIMIT_S and publishes nothing.
- Folder and profile names come from files a browser (or anyone) can write. A name that
  would leave the browser's own root is refused, and a link is followed only while it stays
  inside that root.
- Only host, path, title and time leave a history file. The query string, fragment, user
  name, password and port are dropped, only http and https pages are kept, and line breaks
  and separators are flattened so a page title cannot forge another row.
- Turning it off writes "false" to the switch file first, then clears what was stored, and a
  read already running never publishes after that. If the write fails it still stops and
  clears, and says so.
- Private windows and Guest sessions are never read: the browsers don't write them to a
  history file, and the Guest profile is not one of the profiles listed.
- Files are read in a worker thread, but the switch, the revision and every change to the
  tool state happen on the event loop, never in that thread.

Importing this module opens nothing and imports no tool.
"""
from __future__ import annotations

import asyncio
import configparser
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit

log = logging.getLogger(__name__)

DAYS = 30
ROW_LIMIT = 5000
INTERVAL_S = 1800
PASS_LIMIT_S = 300.0            # one whole pass: every copy and every query
OLD_COPY_S = PASS_LIMIT_S + 900  # older than any pass that could still be running
COPY_PREFIX = "harbor-history-"
SWITCH_FILE = "browser_history_enabled.json"

# Chromium visit times are microseconds since 1601-01-01 (the same constant the Mac reader
# uses); Firefox's are microseconds since 1970.
_CHROMIUM_EPOCH_S = 11_644_473_600

_COPY_LIMIT = 2 * 1024 ** 3     # a history file larger than this is skipped, not copied
_SMALL_LIMIT = 4 * 1024 ** 2    # Local State, profiles.ini
# The -shm index is not copied: SQLite rebuilds it from the -wal, and a live one copied at a
# different moment from the -wal would not match it (the Mac reader skips it for the same reason).
_SIDECARS = ("-wal", "-journal")
_BATCH = 500


@dataclass(frozen=True)
class Browser:
    id: str
    name: str
    kind: str                       # "chromium" or "firefox"
    roots: tuple[tuple[str, str], ...]   # ("config" | "home", folder under it)
    flat: bool = False              # Chromium only: the root may hold History itself


# One id per browser; several places it may live are merged under it. "config" is
# $XDG_CONFIG_HOME (default ~/.config), and for Chromium also $CHROME_CONFIG_HOME.
BROWSERS: tuple[Browser, ...] = (
    Browser("chrome", "Chrome", "chromium", (
        ("config", "google-chrome"), ("config", "google-chrome-beta"),
        ("config", "google-chrome-unstable"),
        ("home", ".var/app/com.google.Chrome/config/google-chrome"))),
    Browser("chromium", "Chromium", "chromium", (
        ("config", "chromium"), ("home", "snap/chromium/common/chromium"),
        ("home", ".var/app/org.chromium.Chromium/config/chromium"))),
    Browser("brave", "Brave", "chromium", (
        ("config", "BraveSoftware/Brave-Browser"),
        ("home", ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser"))),
    Browser("edge", "Edge", "chromium", (
        ("config", "microsoft-edge"),
        ("home", ".var/app/com.microsoft.Edge/config/microsoft-edge"))),
    Browser("vivaldi", "Vivaldi", "chromium", (("config", "vivaldi"),)),
    # Unverified: whether Opera on Linux keeps History in <root>/Default/ or directly in <root>,
    # so both are checked.
    Browser("opera", "Opera", "chromium", (("config", "opera"),), flat=True),
    Browser("firefox", "Firefox", "firefox", (
        ("home", ".mozilla/firefox"), ("config", "mozilla/firefox"),
        ("home", "snap/firefox/common/.mozilla/firefox"),
        ("home", ".var/app/org.mozilla.firefox/.mozilla/firefox"),
        ("home", ".var/app/org.mozilla.firefox/config/mozilla/firefox"))),
)
BROWSER_IDS: tuple[str, ...] = tuple(b.id for b in BROWSERS)
BROWSER_NAMES: dict[str, str] = {b.id: b.name for b in BROWSERS}

NOT_FOUND = "Not found on this computer."
UNREADABLE = "Harbor could not read this browser's history."


class ReadCancelled(Exception):
    """The switch moved while a read was running."""


class _Torn(Exception):
    """A browser wrote to its file while it was being copied."""


@dataclass
class BrowserRead:
    lines: list[str] = field(default_factory=list)
    found: bool = False     # a history file exists
    read: bool = False      # at least one of them was read


# -- one line, as the Mac reader writes it -------------------------------------------------

_BREAKS = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")


def _flat(text: str, limit: int) -> str:
    """One line with no " | " in it: line breaks and other controls become spaces and the
    separator becomes "/", exactly as the Mac reader does for a title."""
    text = " ".join(_BREAKS.sub(" ", text).replace("|", "/").split())
    return text[:limit]


def format_line(epoch_secs: float, url: str, title: str) -> str | None:
    """"epoch | host | path | title", or None for a page that is not http(s) or has no host.
    The query string, fragment, user name, password and port are dropped."""
    try:
        parts = urlsplit(url.strip())
        scheme, host = parts.scheme.lower(), parts.hostname
    except ValueError:
        return None
    if scheme not in ("http", "https") or not host:
        return None
    host = _flat(host, 253)
    if not host:
        return None
    path = _flat(unquote(parts.path), 500) or "/"
    if not path.startswith("/"):
        path = "/" + path
    return f"{epoch_secs:.3f} | {host} | {path} | {_flat(title or '', 300)}"


# -- where a browser keeps its history -----------------------------------------------------

def _absolute(value: str | None) -> Path | None:
    return Path(value) if value and os.path.isabs(value) else None


def roots_for(browser: Browser) -> list[Path]:
    """Where `browser` may keep its folders on this computer, in order. Nothing is opened."""
    home = Path(os.path.expanduser("~"))
    config = _absolute(os.environ.get("XDG_CONFIG_HOME")) or home / ".config"
    bases = {"config": [config], "home": [home]}
    if browser.kind == "chromium":
        chrome = _absolute(os.environ.get("CHROME_CONFIG_HOME"))
        if chrome is not None:
            bases["config"].insert(0, chrome)
    found: list[Path] = []
    for where, folder in browser.roots:
        for base in bases[where]:
            path = base / folder
            if path not in found:
                found.append(path)
    return found


def _inside(root_real: str, path: str) -> str | None:
    """The real path of `path`, if it is `root_real` or lies under it, else None."""
    real = os.path.realpath(path)
    if real == root_real or real.startswith(root_real.rstrip(os.sep) + os.sep):
        return real
    return None


def _regular_file(real: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(real).st_mode)
    except OSError:
        return False


def _read_small(root_real: str, path: str) -> bytes | None:
    real = _inside(root_real, path)
    if real is None:
        return None
    try:
        fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = os.read(fd, _SMALL_LIMIT + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    return data if len(data) <= _SMALL_LIMIT else None


_PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
_NUMBERED = re.compile(r"Profile ([1-9][0-9]*)")


def _profile_rank(name: str) -> tuple[int, int, str]:
    if name == "Default":
        return (0, 0, name)
    match = _NUMBERED.fullmatch(name)
    return (1, int(match.group(1)), name) if match else (2, 0, name)


def chromium_databases(root: Path, flat: bool = False) -> list[str]:
    """Real paths of each profile's History file under `root`: the profiles Local State lists
    (profile.info_cache), else Default and Profile N. Refuses a name that leaves `root`."""
    if not os.path.isdir(root):
        return []
    root_real = os.path.realpath(root)
    names: list[str] = []
    state = _read_small(root_real, os.path.join(root_real, "Local State"))
    if state is not None:
        try:
            cache = json.loads(state)["profile"]["info_cache"]
            names = [n for n in cache if isinstance(n, str)] if isinstance(cache, dict) else []
        except (ValueError, KeyError, TypeError):
            names = []
    if not names:
        try:
            names = [n for n in os.listdir(root_real)
                     if n == "Default" or _NUMBERED.fullmatch(n)]
        except OSError:
            names = []
    found: list[str] = []
    for name in sorted({n for n in names if _PROFILE_NAME.fullmatch(n)}, key=_profile_rank):
        real = _inside(root_real, os.path.join(root_real, name, "History"))
        if real is not None and _regular_file(real) and real not in found:
            found.append(real)
    if flat:
        real = _inside(root_real, os.path.join(root_real, "History"))
        if real is not None and _regular_file(real) and real not in found:
            found.append(real)
    return found


def _ini(root_real: str, name: str) -> configparser.ConfigParser | None:
    data = _read_small(root_real, os.path.join(root_real, name))
    if data is None:
        return None
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(data.decode("utf-8", "replace"))
    except configparser.Error:
        return None
    return parser


def firefox_databases(root: Path) -> list[tuple[str, str]]:
    """(profile id, real path of places.sqlite) for each profile profiles.ini and
    installs.ini name under `root`. A path that leaves `root` is refused."""
    if not os.path.isdir(root):
        return []
    root_real = os.path.realpath(root)
    wanted: list[tuple[str, bool]] = []         # (Path value, relative to root)
    profiles = _ini(root_real, "profiles.ini")
    if profiles is not None:
        for section in profiles.sections():
            if section.startswith("Profile") and profiles.has_option(section, "path"):
                relative = profiles.get(section, "isrelative", fallback="1").strip() != "0"
                wanted.append((profiles.get(section, "path").strip(), relative))
            elif section.startswith("Install") and profiles.has_option(section, "default"):
                wanted.append((profiles.get(section, "default").strip(), True))
    installs = _ini(root_real, "installs.ini")
    if installs is not None:
        for section in installs.sections():
            if installs.has_option(section, "default"):
                wanted.append((installs.get(section, "default").strip(), True))
    found: list[tuple[str, str]] = []
    for value, relative in wanted:
        if not value or "\x00" in value:
            continue
        folder = os.path.join(root_real, value) if relative else value
        real_folder = _inside(root_real, folder)
        if real_folder is None:
            continue
        real = _inside(root_real, os.path.join(real_folder, "places.sqlite"))
        profile_id = os.path.basename(real_folder.rstrip(os.sep))
        if real is not None and _regular_file(real) and all(real != r for _, r in found):
            found.append((profile_id, real))
    return found


# -- reading one database ------------------------------------------------------------------

def _signature(real: str) -> list[tuple[int, int] | None]:
    out = []
    for suffix in ("",) + _SIDECARS:
        try:
            info = os.lstat(real + suffix)
            out.append((info.st_size, info.st_mtime_ns))
        except OSError:
            out.append(None)
    return out


def _copy_in(real: str, dest: str, alive: Callable[[], bool] = lambda: True) -> None:
    """Copy one regular file by descriptor, never through a link, into a new 0600 file."""
    src = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(src)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _COPY_LIMIT:
            raise OSError("not a history file Harbor can copy")
        with os.fdopen(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            while chunk := os.read(src, 1 << 20):
                if not alive():
                    raise ReadCancelled()
                out.write(chunk)
    finally:
        os.close(src)


def copy_root() -> str:
    """Harbor's own folder for the copies, 0700: on disk with Harbor's data, never a
    temporary folder that may be kept in memory."""
    from service.paths import moe_dir
    root = moe_dir() / "cache" / "browser-history"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    return str(root)


def sweep_copies(now: float | None = None) -> int:
    """Remove copies a crash left behind, here and in the temporary folder older builds
    used. Only folders this module names, owned by this user. In the temporary folder only
    those older than OLD_COPY_S, so another Harbor's copy in progress is never removed.
    Returns how many."""
    removed = 0
    now = time.time() if now is None else now
    temp = tempfile.gettempdir()
    for parent in (copy_root(), temp):
        try:
            names = os.listdir(parent)
        except OSError:
            continue
        for name in names:
            path = os.path.join(parent, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if parent == temp and now - info.st_mtime < OLD_COPY_S:
                continue
            if (name.startswith(COPY_PREFIX) and stat.S_ISDIR(info.st_mode)
                    and info.st_uid == os.getuid()):
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
    return removed


def _copy_database(real: str, folder: str, alive: Callable[[], bool] = lambda: True) -> str:
    """Copy the database and whichever of -wal and -journal exist; returns the copy."""
    before = _signature(real)
    copy = os.path.join(folder, "history.db")
    _copy_in(real, copy, alive)
    for suffix in _SIDECARS:
        if os.path.lexists(real + suffix):
            side = _inside(os.path.dirname(real), real + suffix)
            if side is None or not _regular_file(side):
                continue
            _copy_in(side, copy + suffix, alive)
    if _signature(real) != before:
        raise _Torn()
    return copy


_CHROMIUM_SQL = ("SELECT v.visit_time, u.url, u.title FROM visits v JOIN urls u ON v.url = u.id "
                 "WHERE v.visit_time > ? ORDER BY v.visit_time DESC LIMIT ?")
_FIREFOX_SQL = ("SELECT v.visit_date, p.url, p.title FROM moz_historyvisits v "
                "JOIN moz_places p ON v.place_id = p.id "
                "WHERE v.visit_date > ? ORDER BY v.visit_date DESC LIMIT ?")


def _query(copy: str, kind: str, now: float, alive: Callable[[], bool]) -> list[tuple[float, str]]:
    since = now - DAYS * 86400
    if kind == "chromium":
        sql, cutoff, shift = _CHROMIUM_SQL, int((since + _CHROMIUM_EPOCH_S) * 1_000_000), _CHROMIUM_EPOCH_S
    else:
        sql, cutoff, shift = _FIREFOX_SQL, int(since * 1_000_000), 0
    # Read-write on the private copy only, so SQLite can finish a journal or WAL copied with
    # it; nothing here writes.
    db = sqlite3.connect(copy, timeout=2, isolation_level=None)
    # SQLite asks this every few thousand steps, so a slow first query stops too: it then
    # fails with "interrupted", read here as cancelled.
    db.set_progress_handler(lambda: 0 if alive() else 1, 10_000)
    try:
        db.execute("PRAGMA query_only = ON")
        cursor = db.execute(sql, (cutoff, ROW_LIMIT))
        rows: list[tuple[float, str]] = []
        while batch := cursor.fetchmany(_BATCH):
            if not alive():
                raise ReadCancelled()
            for visit, url, title in batch:
                if not isinstance(visit, int) or visit <= 0 or not isinstance(url, str):
                    continue
                epoch = visit / 1_000_000 - shift
                if epoch > now + 86400:
                    continue
                line = format_line(epoch, url, title if isinstance(title, str) else "")
                if line is not None:
                    rows.append((epoch, line))
        return rows
    except sqlite3.OperationalError:
        if not alive():
            raise ReadCancelled() from None
        raise
    finally:
        db.close()


def read_database(real: str, kind: str, now: float, alive: Callable[[], bool]):
    """Rows of one history file from a private copy, or None if it cannot be read. One retry
    when the copy was torn or SQLite finds it damaged."""
    for _ in range(2):
        if not alive():
            raise ReadCancelled()
        folder = tempfile.mkdtemp(prefix=COPY_PREFIX, dir=copy_root())      # 0700
        try:
            return _query(_copy_database(real, folder, alive), kind, now, alive)
        except (_Torn, sqlite3.DatabaseError):
            continue
        except OSError:
            return None
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    return None


def read_browser(browser: Browser, alive: Callable[[], bool] = lambda: True,
                 now: float | None = None) -> BrowserRead:
    """All of one browser's profiles in all its places, newest first under one cap."""
    now = time.time() if now is None else now
    result = BrowserRead()
    databases: list[str] = []
    seen_profiles: set[str] = set()
    seen_roots: set[str] = set()
    for root in roots_for(browser):
        if not alive():
            raise ReadCancelled()
        if not os.path.isdir(root) or os.path.realpath(root) in seen_roots:
            continue
        seen_roots.add(os.path.realpath(root))
        if browser.kind == "firefox":
            for profile_id, real in firefox_databases(root):
                if profile_id not in seen_profiles:     # the old folder wins
                    seen_profiles.add(profile_id)
                    databases.append(real)
        else:
            databases += chromium_databases(root, browser.flat)
    rows: list[tuple[float, str]] = []
    for real in dict.fromkeys(databases):
        result.found = True
        got = read_database(real, browser.kind, now, alive)
        if got is not None:
            result.read = True
            rows += got
    rows.sort(key=lambda row: row[0], reverse=True)
    result.lines = [line for _, line in rows[:ROW_LIMIT]]
    return result


def read_all(alive: Callable[[], bool] = lambda: True,
             now: float | None = None) -> dict[str, BrowserRead]:
    return {b.id: read_browser(b, alive, now) for b in BROWSERS}


# -- the switch, the revision and the publication ------------------------------------------
# Everything below runs on the event loop except read_all(), which sync() sends to a thread.

_enabled: tuple[str, bool] | None = None    # (switch file, value) as last read or written
_generation = 0                 # moves whenever the switch does; a read of an older one is dropped
_revision = 0
_reading = False                # a sync() is running
_again = False                  # asked for another read while one was running
_last: dict[str, tuple[bool, int]] = {}     # browser id -> (read, row count) of the last publish
_listeners: list[Callable[[], None]] = []
_wake: asyncio.Event | None = None


def _tools():
    import importlib
    return importlib.import_module("service.tools.browser_history_tools")


def switch_path() -> Path:
    from service.paths import moe_dir
    return moe_dir() / SWITCH_FILE


def _load_switch(path: Path) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        return json.loads(os.read(fd, 64).decode("utf-8")) is True
    except (OSError, ValueError):
        return False
    finally:
        os.close(fd)


def is_enabled() -> bool:
    """The Privacy switch. Off unless the file holds a JSON true."""
    global _enabled
    path = str(switch_path())
    if _enabled is None or _enabled[0] != path:
        _enabled = (path, _load_switch(Path(path)))
    return _enabled[1]


def add_listener(listener: Callable[[], None]) -> None:
    """Call `listener` after the switch moves."""
    if listener not in _listeners:
        _listeners.append(listener)


def _next_revision() -> int:
    """Above every revision seen, stored or published, so a restart still publishes."""
    global _revision
    tools = _tools()
    _revision = max(_revision, tools._revision, tools._applied_revision) + 1
    return _revision


def _publish(body: dict) -> bool:
    return bool(_tools().apply_browser_history_sync({**body, "revision": _next_revision()}))


def set_enabled(value: bool) -> None:
    """Turn the switch on or off (on the event loop). Off clears the stored rows before this
    returns, and a read already running is dropped. Raises OSError when the switch or the
    clear could not be done."""
    global _enabled, _generation
    if type(value) is not bool:
        raise TypeError("the switch is true or false")
    from service.paths import private_write_bytes
    path = switch_path()
    problem: OSError | None = None
    if value:
        private_write_bytes(path, b"true\n")
        _enabled = (str(path), True)
        _generation += 1
        _last.clear()
    else:
        # On disk first, so a crash after the clear can't come back on; then, whatever the
        # write did, stop and clear here: a running read stops at its next check.
        try:
            private_write_bytes(path, b"false\n")
        except OSError as exc:
            problem = exc
        _enabled = (str(path), False)
        _generation += 1
        _last.clear()
        try:
            _publish({"enabled": False})
        except OSError as exc:
            problem = problem or exc
    for listener in list(_listeners):
        try:
            listener()
        except Exception:  # noqa: BLE001 - a listener never stops the switch
            log.exception("browser history listener failed")
    if value:
        request_sync()
    if problem is not None:
        raise problem


def publish_off() -> None:
    """At start, with the switch off: say so, so the stored rows are gone and the state reads
    disabled instead of waiting for a first read. Opens no browser file."""
    if not is_enabled():
        _publish({"enabled": False})


def _read_in_thread(generation: int, now: float | None):
    ends = time.monotonic() + PASS_LIMIT_S

    def alive() -> bool:
        return _generation == generation and bool(_enabled and _enabled[1]) and time.monotonic() < ends
    try:
        return read_all(alive, now)
    except ReadCancelled:
        if time.monotonic() >= ends:
            log.warning("browser history: a read took longer than %.0f s and was stopped", PASS_LIMIT_S)
        return None


async def _pass(now: float | None) -> bool:
    if not is_enabled():
        return False
    generation = _generation
    reads = await asyncio.to_thread(_read_in_thread, generation, now)
    # No await below: the check and the publish are one step on the loop, so a switch that
    # moved while the thread ran is seen here and the read is dropped.
    if reads is None or generation != _generation or not is_enabled():
        return False
    browsers = {
        b: {"lines": "\n".join(r.lines),
            "diagnostics": {"available": r.read,
                            "reason": "" if r.read else (UNREADABLE if r.found else NOT_FOUND)}}
        for b, r in reads.items()}
    published = _publish({"enabled": True, "browsers": browsers})
    if published:
        _last.clear()
        _last.update({b: (r.read, len(r.lines)) for b, r in reads.items()})
    return published


async def sync(now: float | None = None) -> bool:
    """Read every browser and publish one snapshot; returns whether it published. Nothing is
    read while the switch is off. A request made during a read runs another read after it."""
    global _reading, _again
    if _reading:
        _again = True
        return False
    _reading = True
    try:
        while True:
            _again = False
            published = await _pass(now)
            if not _again:
                return published
    finally:
        _reading = False


# -- what the settings page may see --------------------------------------------------------

def status() -> dict:
    """Whether it is on, the state, and for each browser its name, whether it was read and how
    many visits were kept. Never a host, path or title."""
    enabled = is_enabled()
    state = "disabled"
    if enabled:
        state = _tools().browser_history_sync_state()
        if state == "disabled":
            state = "syncing"       # on, and the first read has not been published yet
    last = dict(_last) if enabled else {}
    return {"enabled": enabled, "state": state,
            "browsers": [{"id": b.id, "name": b.name,
                          "read": last.get(b.id, (False, 0))[0],
                          "count": last.get(b.id, (False, 0))[1]} for b in BROWSERS]}


# -- the schedule --------------------------------------------------------------------------

def request_sync() -> None:
    """Ask the running schedule for a read now."""
    if _wake is not None:
        _wake.set()


async def run_forever(interval: float = INTERVAL_S) -> None:
    """At start (if on), on enable and every 30 minutes, read off the event loop. With the
    switch off it only says so once and then opens nothing."""
    global _wake
    _wake = asyncio.Event()
    try:
        await _guarded(lambda: asyncio.to_thread(sweep_copies))
        await _guarded(publish_off)
        while True:
            if is_enabled():
                await _guarded(sync)
            try:
                await asyncio.wait_for(_wake.wait(), interval)
            except asyncio.TimeoutError:
                pass
            _wake.clear()
    finally:
        _wake = None


async def _guarded(work) -> None:
    try:
        result = work()
        if asyncio.iscoroutine(result):
            await result
    except Exception:  # noqa: BLE001 - one failed read never ends the schedule
        log.exception("browser history read failed")
