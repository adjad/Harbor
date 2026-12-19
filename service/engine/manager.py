"""Start, watch and stop Harbor's private oMLX engine as a child process.

Isolation rules (each one was observed to matter on a scratch run of oMLX 0.7.1):
  * `--base-path` alone does NOT isolate: the server still rewrites
    ~/.omlx/bin/omlx-cluster-python and lists models found in ~/.cache/huggingface.
    The child therefore gets a private HOME and a minimal environment.
  * The API key lives in a 0600 settings.json, never on argv (visible to `ps`).
  * The child inherits nothing from Harbor's environment (HARBOR_* credentials, tokens).
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import math
import threading
import os
import secrets
import signal
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

import httpx

# 8000 is a user's oMLX.app and 8765 is Harbor's own backend; neither may be used.
BUNDLED_PORT = 8791
RESERVED_PORTS = frozenset({8000, 8765})
_KEY_BYTES = 32
# What `ps` shows for a running engine: oMLX's `serve` renames the process and blanks its
# arguments (omlx/cli.py, through setproctitle).
ENGINE_PROCESS_TITLE = "omlx-server"
# engine.log is appended to on every start and the engine never trims it. A start that finds
# it above this size sets it aside as engine.log.1, replacing the one before: two files at most.
LOG_ROTATE_BYTES = 20 * 1024 * 1024
# The prompt cache's size cap a first start writes: service/omlx_cache.CAP_TEXT (that module
# reads Harbor's config, too heavy to import here).
CACHE_CAP_TEXT = "2GB"
# How long quitting waits for an engine start in progress before it gives up on the lock
# (EngineManager.close); inside the service's 3 s engine step at shutdown.
CLOSE_LOCK_SECONDS = 2.0
# A prepare() that has waited this long for another prepare() says why: in the log, and in
# Ask when a turn started the engine (FOLDER_WAIT_NOTICE). The other one may be searching the
# person's model folders (which a macOS folder question can hold) or writing the engine's
# settings; the words say which (EngineManager._searching).
FOLDER_WAIT_NOTICE_SECONDS = 2.0
# Set by an Ask turn (service/main.py) to a callable that shows a line in that turn's status:
# called with True while the folder search is what runs (MODEL_FOLDERS_WAIT_STATUS), with
# False otherwise (ENGINE_PREPARE_WAIT_STATUS). Called from a worker thread; copied into the
# start's thread by asyncio.to_thread, as keychain_legacy.WAIT_NOTICE is.
FOLDER_WAIT_NOTICE: contextvars.ContextVar = contextvars.ContextVar("engine_folder_wait_notice",
                                                                    default=None)


# Set beside FOLDER_WAIT_NOTICE: called once the wait is over, only when the notice was shown,
# so the status line stops saying Harbor is still looking (the turn puts its usual
# engine-start words back).
FOLDER_WAIT_OVER: contextvars.ContextVar = contextvars.ContextVar("engine_folder_wait_over",
                                                                  default=None)


def _explain_folder_wait(notice, searching: bool) -> None:
    """The engine start has waited FOLDER_WAIT_NOTICE_SECONDS for another prepare(). The
    folder line is said only while the folder search is what that one is doing, and even
    then we can't know macOS's question is what holds it, so the words say only what is
    certain. Otherwise the line is about the engine's settings and names no folder."""
    try:
        if searching:
            print("[engine] still waiting for the model-folder search to finish "
                  "(macOS may be asking whether Harbor may open a folder)", flush=True)
        else:
            print("[engine] still waiting for the engine's settings to be written", flush=True)
    except Exception:  # noqa: BLE001 — a closed log never stops the start
        pass
    if notice is not None:
        try:
            notice(searching)
        except Exception:  # noqa: BLE001 — a status line never stops the start
            pass


# A search of the person's model folders that failed unexpectedly is tried again at an engine
# start at least this much later (EngineManager._find_folders).
FOLDER_RETRY_SECONDS = 60.0


class EngineError(RuntimeError):
    pass


@dataclass(frozen=True)
class Incarnation:
    """Exactly which process the manager launched; the attribution check pins to it."""
    pid: int
    uid: int
    start_seconds: int
    start_microseconds: int
    exe: Path
    root: Path


@dataclass(frozen=True)
class EngineLayout:
    """Where the engine's code lives (read-only) and where its state lives (private).

    `root` holds `py/` (CPython), `sp/` (site-packages), `omlx/` and `omlx_web/`;
    in the packaged app that is Harbor.app/Contents/Resources/engine.
    """
    root: Path
    data_dir: Path

    @property
    def python(self) -> Path:
        return self.root / "py" / "bin" / "python3"

    @property
    def home(self) -> Path:
        return self.data_dir / "home"

    @property
    def base_path(self) -> Path:
        return self.data_dir / "base"

    @property
    def models_dir(self) -> Path:
        """models/ beside the engine's state, except for Harbor's own engine with the
        encrypted vault on: its models stay outside the vault (mode.engine_models_dir)."""
        from . import mode
        if self.data_dir == mode.engine_data_dir():
            return mode.engine_models_dir()
        return self.data_dir / "models"

    @property
    def model_folders(self) -> list[Path]:
        """Harbor's own model folders: models_dir first, where downloads go, then, for
        Harbor's own engine with the vault on, models an older Harbor let it download into
        the vault (mode.engine_model_dirs)."""
        from . import mode
        if self.data_dir == mode.engine_data_dir():
            return mode.engine_model_dirs()
        return [self.models_dir]

    @property
    def settings_path(self) -> Path:
        return self.base_path / "settings.json"

    @property
    def memory_guard_record(self) -> Path:
        """Written once Harbor has set the memory guard; later choices are the user's."""
        return self.data_dir / "memory_guard.json"

    @property
    def pid_path(self) -> Path:
        return self.data_dir / "engine.pid"

    @property
    def log_path(self) -> Path:
        return self.data_dir / "engine.log"

    @property
    def pythonpath(self) -> str:
        return f"{self.root}:{self.root / 'sp'}"


def new_api_key() -> str:
    return secrets.token_hex(_KEY_BYTES)


def stored_api_key(settings_path: Path) -> str | None:
    """The key a previous run wrote, so a Harbor restart does not rotate it needlessly."""
    try:
        key = json.loads(settings_path.read_text())["auth"]["api_key"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return key if isinstance(key, str) and len(key) >= 32 else None


def _saved_model_dirs(settings: dict) -> list[str]:
    """Model folders already in settings.json (added in the engine's admin UI)."""
    model = settings.get("model")
    saved = model.get("model_dirs") if isinstance(model, dict) else None
    return [d for d in saved if isinstance(d, str) and d] if isinstance(saved, list) else []


def _recorded_dirs(path: Path) -> list[str] | None:
    """The folders Harbor wrote into settings.json last time, or None before the first record."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return [d for d in doc if isinstance(d, str)] if isinstance(doc, list) else None


# Folders where this Mac's own oMLX models usually live, relative to the home folder. The built-in
# engine lists these beside its own folder, so every model already on the Mac can be picked in
# Settings, not only the ones Harbor downloaded (user request 2026-11-21: "include all models for use
# even when using the bundled engine"). Fixed paths on purpose: Harbor never reads ~/.omlx/settings.json
# (it holds the user's key) to learn where oMLX keeps them. oMLX keeps the first copy of an id, and
# Harbor's own folder comes first, so a model Harbor manages always wins over a same-named one here.
USER_MODEL_DIRS = ("Desktop/OMLX_Model_Files", "Documents/OMLX_Model_Files", ".omlx/models")
# oMLX's own folder is looked in on every Mac. The other two are one person's habit, and looking
# there makes macOS ask a new user for their Desktop and Documents at first launch: they are
# looked in only on a Mac whose engine already listed them (its record of folders), and anyone
# else adds a folder under Settings › Models › Advanced.
_ALWAYS_LOOKED_IN = (".omlx/models",)


def folder_refused(path: Path, error: OSError) -> None:
    """Say, in plain words, that macOS kept Harbor out of a model folder (Desktop, Documents,
    Downloads, iCloud Drive or a removable disk are behind its privacy prompt). The engine
    starts without that folder's models; nothing else is affected."""
    if not isinstance(error, PermissionError):
        return
    try:
        shown = "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        shown = str(path)
    print(f"[engine] macOS did not let Harbor look in {shown}, so models there are not listed. "
          "Allow it in System Settings › Privacy & Security › Files and Folders.", flush=True)


def _listed_before() -> set[str]:
    """The usual folders this Mac's engine has listed, now or at any earlier start. Kept in
    a list of its own: the engine's record drops a folder the day macOS refuses it or its
    disk is away, and that must not end the search for it for good."""
    try:
        from service.engine.mode import engine_data_dir
        data = engine_data_dir()
        record = set(_recorded_dirs(data / "model_dirs.json") or ())
        kept_path = data / "usual_model_dirs.json"
        kept = set(_recorded_dirs(kept_path) or ())
        usual = {d for d in record if any(d.endswith("/" + rel) for rel in USER_MODEL_DIRS)}
        if usual - kept:
            kept |= usual
            try:
                _write_private(kept_path, json.dumps(sorted(kept)))
            except OSError:
                pass
        return record | kept
    except Exception:  # noqa: BLE001 — no record: nothing was listed before
        return set()


def user_model_dirs(home: Path | None = None, own: Path | None = None,
                    listed_before: set[str] | None = None) -> list[Path]:
    """The USER_MODEL_DIRS that exist as real folders (no shortcuts), never Harbor's own folder.

    Desktop and Documents are behind macOS's privacy prompt: looking here can wait until the
    person answers it. Never call this on the service's startup path; EngineManager.prepare
    calls it (through `find_folders`) when the engine is about to start."""
    home = Path.home() if home is None else home
    found: list[Path] = []
    # Harbor's own folder is resolved once, apart from the person's: a failure there is not
    # one of their folders being refused, and nothing can equal a folder that won't resolve.
    own_resolved = None
    if own is not None:
        try:
            own_resolved = own.resolve()
        except (OSError, RuntimeError, ValueError):
            own_resolved = None
    before = _listed_before() if listed_before is None else listed_before
    for rel in USER_MODEL_DIRS:
        path = home / rel
        if rel not in _ALWAYS_LOOKED_IN and str(path) not in before:
            continue
        try:
            if path.is_symlink() or not path.is_dir():
                continue
            if own_resolved is not None and path.resolve() == own_resolved:
                continue
        except OSError as error:
            folder_refused(path, error)
            continue
        except (RuntimeError, ValueError):
            continue            # a link loop above it, or a path that can't be resolved: skipped
        found.append(path)
    return found


def engine_settings(port: int, api_key: str, model_dirs: Sequence[Path],
                    user_dirs: Sequence[str] = ()) -> dict:
    """The keys Harbor owns. oMLX fills in every other default on first start.

    Harbor's own folders come first; folders the user added in the admin UI are kept after them.
    """
    dirs = [str(Path(d)) for d in model_dirs]
    dirs += [d for d in user_dirs if d not in dirs]
    return {
        "version": "1.0",
        "server": {"host": "127.0.0.1", "port": port, "auto_start_on_launch": True},
        "model": {"model_dirs": dirs, "model_dir": dirs[0] if dirs else "",
                  "model_fallback": False},
        "auth": {"api_key": api_key, "skip_api_key_verification": False,
                 "allow_unauthenticated_inference": False},
        "huggingface": {"hf_cache_enabled": False},
    }


# oMLX's memory guard tiers (process_memory_enforcer.py). oMLX starts on "balanced",
# which keeps up to 8 GB free and refuses Gemma loads on a 24 GB Mac with other apps
# open. Harbor's engine uses "custom" with its ceiling pinned at 90% of this Mac's memory
# (the user, 2026-11-21: "raise ceiling to 90% of the devices memory"). Before that it
# used "aggressive", whose dynamic ceiling followed free memory (15.9 GB on a 24 GB Mac
# with apps open) and left Ideate's 15 GB model almost no room to read a prompt.
MEMORY_GUARD_TIERS = frozenset({"safe", "balanced", "aggressive", "custom"})
MEMORY_GUARD_TIER = "custom"
MEMORY_CEILING_SHARE = 0.90
_ENGINE_DEFAULT_TIER = "balanced"
# Tiers an earlier Harbor wrote itself; a record naming one of these, with the settings still
# on it, is Harbor's own choice and moves to the current one.
_EARLIER_HARBOR_TIERS = frozenset({"aggressive"})


def physical_memory_bytes() -> int:
    from service.setup.hardware import simulated_memory_bytes
    try:
        real = int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError):
        return 0
    return simulated_memory_bytes(real)


def ceiling_gb(total_bytes: int) -> float:
    """90% of the Mac's memory in GB, rounded down to 0.1 GB. Pure."""
    return math.floor(max(0, total_bytes) * MEMORY_CEILING_SHARE / 1024**3 * 10) / 10


def harbor_memory(total_bytes: int) -> dict:
    """The memory keys Harbor owns: the custom tier and its ceiling. Pure. oMLX refuses a
    custom tier with no ceiling, so a Mac whose memory can't be read gets "aggressive"."""
    ceiling = ceiling_gb(total_bytes)
    if ceiling <= 0:
        return {"memory_guard_tier": "aggressive"}
    return {"memory_guard_tier": MEMORY_GUARD_TIER, "memory_guard_custom_ceiling_gb": ceiling}


def memory_guard(existing: dict, already_set: bool, recorded: dict | None = None,
                 total_bytes: int | None = None) -> dict | None:
    """The memory section Harbor writes, or None to leave the existing one alone. Pure.

    - No tier (or one oMLX can't read) gets Harbor's.
    - oMLX's own first-start "balanced" is moved to Harbor's once; after that "balanced" is
      the user's choice.
    - A tier Harbor wrote itself (the record names it and the settings are still on it) is
      moved to Harbor's current one: an earlier Harbor's "aggressive", or a custom ceiling for a
      different amount of memory.
    - Anything else the user picked ("safe", their own "custom" ceiling, "aggressive" with
      no record of Harbor writing it) is kept, with every other memory key.
    """
    total = physical_memory_bytes() if total_bytes is None else total_bytes
    target = harbor_memory(total)
    memory = existing.get("memory")
    memory = memory if isinstance(memory, dict) else {}
    tier = memory.get("memory_guard_tier")
    tier = tier.lower() if isinstance(tier, str) else None
    if tier not in MEMORY_GUARD_TIERS or (tier == _ENGINE_DEFAULT_TIER and not already_set):
        return {**memory, **target}
    recorded_tier = (recorded or {}).get("memory_guard_tier")
    if already_set and tier == recorded_tier:
        if tier in _EARLIER_HARBOR_TIERS:
            return {**memory, **target}
        if tier == MEMORY_GUARD_TIER and memory.get("memory_guard_custom_ceiling_gb") == \
                (recorded or {}).get("memory_guard_custom_ceiling_gb") and \
                memory.get("memory_guard_custom_ceiling_gb") != target["memory_guard_custom_ceiling_gb"]:
            return {**memory, **target}
    return None


def read_settings(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def merge_owned(existing: dict, owned: dict) -> dict:
    """Overwrite only the keys Harbor owns; keep everything oMLX or the admin UI added."""
    merged = {**existing}
    for section, values in owned.items():
        if isinstance(values, dict) and isinstance(merged.get(section), dict):
            merged[section] = {**merged[section], **values}
        else:
            merged[section] = values
    return merged


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _rotate_log(path: Path, cap: int) -> None:
    """Move a log larger than `cap` to `<name>.1`, replacing the older one. Never raises: a
    log that cannot be moved is appended to as before."""
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size <= cap:
            return
        os.chmod(path, 0o600)          # a log from an earlier run may have been created looser
        os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass


def _pid_record(path: Path) -> tuple[int, tuple[int, int] | None] | None:
    """engine.pid: `<pid> <start seconds> <start microseconds>`, or a bare `<pid>` (written
    by 0.5.0 rc2 and earlier, and for the moment before a new child has been identified)."""
    try:
        fields = [int(part) for part in path.read_text().split()]
    except (OSError, ValueError):
        return None
    if len(fields) == 1:
        return fields[0], None
    if len(fields) == 3:
        return fields[0], (fields[1], fields[2])
    return None


def _gone(pid: int) -> bool:
    """True only when no process has this pid. A pid that cannot be signalled is not gone."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


def recorded_engine(pid_path: Path, base_path: Path, python: Path | None,
                    command_of=None) -> tuple[int, bool | None] | None:
    """The pid in engine.pid, and whether that process is still the engine Harbor launched.

    True: it is. False: it has gone, or the pid now belongs to some other process. None: it
    is alive but could not be read, so nothing is proven either way. No readable record
    gives None in place of the pair.

    The engine renames itself `omlx-server` and blanks its arguments once it starts, so its
    command line cannot identify it. The record carries the kernel's start time for the pid
    instead, which no process can change and a recycled pid never shares. A bare pid falls
    back to the command line: the `--base-path` as the last argument (an exact suffix, so
    `.../base` never matches `.../base2`), or the engine's own name running `python`, the
    engine's interpreter (None: not known here, so that name alone proves nothing).
    `command_of(pid)` returns None for a command that cannot be read.
    """
    from service.inference.local_peer import AuthRefused, process_bsdinfo, process_path
    record = _pid_record(pid_path)
    if record is None:
        return None
    pid, start = record
    if not 1 < pid <= 2 ** 31 - 1 or _gone(pid):
        return pid, False
    if start is not None:
        try:
            info = process_bsdinfo(pid)
        except AuthRefused:
            return pid, (False if _gone(pid) else None)
        me = os.getuid()
        # (uid, real uid, saved uid) and (start seconds, start microseconds), as the
        # incarnation recorded at launch read them.
        return pid, tuple(info[2:5]) == (me, me, me) and tuple(info[7:9]) == start
    command = (command_of or _command_of)(pid)
    if command is None:
        return pid, None
    bases = {str(base_path)}
    try:
        bases.add(str(base_path.resolve()))
    except OSError:
        pass
    if any(command.endswith(f"--base-path {base}") for base in bases):
        return pid, True
    if command != ENGINE_PROCESS_TITLE:
        return pid, False
    if python is None:
        return pid, None
    # A person's own oMLX carries the same name; only one running the engine's Python is ours.
    try:
        return pid, Path(process_path(pid)).resolve() == python.resolve()
    except AuthRefused:
        return pid, (False if _gone(pid) else None)
    except OSError:
        return pid, None


def reap_orphan(layout: EngineLayout) -> bool:
    """Kill the engine recorded in engine.pid if it is still the engine Harbor launched.

    Harbor starts the engine in its own session, so a crash or a SIGKILL of the backend leaves it
    running. Only the process `recorded_engine` proves to be that engine is killed, never a
    recycled pid and never one that could not be read. True when a process was stopped.
    """
    record = recorded_engine(layout.pid_path, layout.base_path, layout.python)
    if record is None:
        return False
    pid, ours = record
    if ours is None:
        # Alive but unreadable: not proven to be the engine, so it is left alone, and the
        # record is kept for the next try.
        return False
    stopped = False
    if ours:
        if _parent_of(pid) not in (1, os.getpid()):
            # Still a child of another live process: that backend owns it. Reaping is for an
            # engine orphaned to launchd (pid 1), or one this process launched and lost.
            return False
        try:
            os.kill(pid, signal.SIGTERM)
            stopped = True
            for _ in range(50):
                time.sleep(0.1)
                os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            pass
    try:
        layout.pid_path.unlink()
    except OSError:
        pass
    return stopped


def _parent_of(pid: int) -> int | None:
    try:
        out = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "ppid="],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        return int(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _command_of(pid: int) -> str:
    try:
        return subprocess.run(["/bin/ps", "-ww", "-p", str(pid), "-o", "command="],
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


@dataclass
class EngineManager:
    layout: EngineLayout
    port: int = BUNDLED_PORT
    api_key: str | None = None  # None: keep the key already in settings.json, else make one
    extra_model_dirs: Sequence[Path] = ()
    # Replaces `python -m omlx.cli serve`; tests substitute a stub server.
    launcher: Sequence[str] | None = None
    _proc: subprocess.Popen | None = field(default=None, init=False, repr=False)
    # Set by the caller once the checked client has proven the listener is the child. Cleared
    # whenever the child changes; code that cannot do the check itself (plain urllib calls)
    # sends the engine key only while this is True.
    verified: bool = field(default=False, init=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)
    _incarnation: Incarnation | None = field(default=None, init=False, repr=False)
    # Set when Harbor quits: a model call still in flight must not start the engine again,
    # or the backend's forced exit leaves it running with no parent.
    _closed: bool = field(default=False, init=False, repr=False)
    # The folders the last prepare() wrote: the ones a running engine lists (it reads them at start).
    prepared_dirs: list[str] | None = field(default=None, init=False, repr=False)
    # Finds the person's model folders for extra_model_dirs, run by the first prepare() rather
    # than when the manager is made. Those folders can sit behind macOS's privacy prompt
    # (Desktop, Documents, Downloads, a removable disk), and looking there waits until the
    # person answers it: only the engine start that needs them may wait, never the service's
    # startup (service/main.py lifespan). None once found, or when the dirs were given.
    find_folders: Callable[[], Sequence[Path]] | None = field(default=None, repr=False)
    # One prepare() at a time: the one startup runs in the background and the one an engine
    # start runs (under _lock) write the same files. Never taken while holding it is _lock.
    _prepare_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    # Bumped by choose_folders: a search begun before the person's newer choice (it waited for
    # macOS's prompt meanwhile) never replaces that choice. Guarded by _folders_lock, which is
    # never held while looking in a folder.
    _folders_generation: int = field(default=0, init=False, repr=False)
    _folders_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    # After a search that failed unexpectedly: not tried again before this (time.monotonic()).
    _find_retry_at: float = field(default=0.0, init=False, repr=False)
    # True only while the finder itself runs (_find_folders): what a prepare() kept waiting
    # reads to say the folder line, and not while settings are being written.
    _searching: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.port in RESERVED_PORTS or not 1024 <= self.port <= 65535:
            raise EngineError(f"Port {self.port} is not usable for the bundled engine")
        if self.api_key is None:
            self.api_key = stored_api_key(self.layout.settings_path) or new_api_key()
        if len(self.api_key) < 32:
            raise EngineError("The engine API key is too short")

    # -- pure builders (unit-testable, no side effects) -------------------------------
    def model_dirs(self) -> list[Path]:
        own = self.layout.model_folders
        return [*own, *(Path(d) for d in self.extra_model_dirs if Path(d) not in own[1:])]

    def command(self) -> list[str]:
        prefix = list(self.launcher) if self.launcher else [
            str(self.layout.python), "-m", "omlx.cli", "serve"]
        return [*prefix, "--host", "127.0.0.1", "--port", str(self.port),
                "--base-path", str(self.layout.base_path)]   # model dirs come from settings.json

    def environment(self) -> dict[str, str]:
        # PYTHONSAFEPATH keeps the working directory off sys.path and PYTHONNOUSERSITE keeps the
        # user site under HOME off it, so the engine imports only the trees attribution audits.
        return {"HOME": str(self.layout.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "PYTHONPATH": self.layout.pythonpath, "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONSAFEPATH": "1", "PYTHONNOUSERSITE": "1",
                "LANG": "en_US.UTF-8", "TMPDIR": str(self.layout.data_dir / "tmp")}

    # -- lifecycle -----------------------------------------------------------------
    def write_key(self) -> bool:
        """Put this manager's key in settings.json if it is not there yet, so a client made now
        reads the key the engine will use. Only Harbor's own engine folder is read or written,
        never a model folder: the service's startup awaits this, and prepare() (which may wait
        for macOS's privacy prompt) runs after it, in the background. Keeps every other key.
        True when the file was written."""
        if stored_api_key(self.layout.settings_path) == self.api_key:
            return False
        for directory in (self.layout.data_dir, self.layout.base_path):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        existing = read_settings(self.layout.settings_path)
        auth = engine_settings(self.port, self.api_key, ())["auth"]
        _write_private(self.layout.settings_path, json.dumps(merge_owned(existing, {"auth": auth}), indent=2))
        return True

    def _find_folders(self) -> None:
        """Run `find_folders` once (see its field). The finder leaves out a folder macOS keeps
        Harbor out of, with a plain log line (folder_refused).

        Anything else it raises (a damaged settings file, a path that can't be resolved) leaves
        the person's folders out of this prepare(), with one plain line, and the engine starts
        with Harbor's own models. The search is tried again by a later prepare() (the next
        engine start), but not before FOLDER_RETRY_SECONDS: an error that stays would
        otherwise be logged again at every start."""
        with self._folders_lock:
            finder = self.find_folders
            if finder is None or time.monotonic() < self._find_retry_at:
                return
            self.find_folders = None
            generation = self._folders_generation
        self._searching = True
        try:
            found = list(finder())
        except Exception as error:  # noqa: BLE001 — never stops the engine with Harbor's own models
            with self._folders_lock:
                if generation == self._folders_generation:     # no newer choice since
                    self.find_folders = finder
                    self._find_retry_at = time.monotonic() + FOLDER_RETRY_SECONDS
            print(f"[engine] Harbor could not list your model folders ({type(error).__name__}), "
                  "so only its own models are available for now; it tries again at a later "
                  "engine start.", flush=True)
            return
        finally:
            self._searching = False
        with self._folders_lock:
            if generation == self._folders_generation:
                self.extra_model_dirs = found

    def choose_folders(self, folders: Sequence[Path]) -> None:
        """The person's model folders, just saved in Settings: kept over any search still
        running (see _folders_generation). The next prepare() lists them."""
        with self._folders_lock:
            self._folders_generation += 1
            self.find_folders = None
            self.extra_model_dirs = list(folders)

    def prepare(self, then: Callable[[], object] | None = None) -> None:
        """Write the engine's settings. `then` runs right after, under the same lock, for
        another writer of settings.json (service/omlx_cache.ensure_cap at startup), so the
        two never read and rewrite the file over each other."""
        # Another prepare holding the lock (the search startup left running) can hold it as
        # long as a macOS folder question stays open; one writing the settings or the cache
        # cap on a slow disk can hold it too, and then the line names no folder. Past FOLDER_WAIT_NOTICE_SECONDS the turn
        # that started the engine is told why, once, and the words are taken back when the
        # wait ends. No thread or timer: the wait itself is what is timed. (A search this
        # call runs itself, after a failed one or a Settings change, is not timed.)
        said = False
        if not self._prepare_lock.acquire(timeout=FOLDER_WAIT_NOTICE_SECONDS):
            _explain_folder_wait(FOLDER_WAIT_NOTICE.get(), self._searching)
            said = True
            self._prepare_lock.acquire()
        try:
            if said and (over := FOLDER_WAIT_OVER.get()) is not None:
                try:
                    over()
                except Exception:  # noqa: BLE001 — a status line never stops the start
                    pass
            try:
                self._find_folders()
                self._prepare()
            finally:
                # Even when the settings could not be written: the other writer still gets
                # its turn (the cache cap must not be skipped for a whole launch).
                if then is not None:
                    then()
        finally:
            self._prepare_lock.release()

    def _prepare(self) -> None:
        for directory in (self.layout.data_dir, self.layout.home, self.layout.base_path,
                          self.layout.models_dir, self.layout.data_dir / "tmp"):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        existing = read_settings(self.layout.settings_path)
        # Folders Harbor itself listed last time and no longer lists (the person removed one
        # in Settings) are dropped; only folders added in the engine's admin UI are kept.
        dirs_record = self.layout.data_dir / "model_dirs.json"
        listed = [str(Path(d)) for d in self.model_dirs()]
        earlier = _recorded_dirs(dirs_record)
        if earlier is None:
            earlier = [str(p) for p in user_model_dirs(own=self.layout.models_dir)]
        kept = [d for d in _saved_model_dirs(existing) if d in listed or d not in earlier]
        merged = merge_owned(existing, engine_settings(
            self.port, self.api_key, self.model_dirs(), user_dirs=kept))
        # A first start gets the prompt cache's cap before oMLX can write "auto": that follows
        # the free space the engine sees, which inside the encrypted vault is the image's
        # (up to 256 GB), not the disk's. service/omlx_cache.ensure_cap keeps it there later.
        cache = merged.setdefault("cache", {})
        if isinstance(cache, dict):
            cache.setdefault("ssd_cache_max_size", CACHE_CAP_TEXT)
        if earlier != listed or not dirs_record.exists():
            _write_private(dirs_record, json.dumps(listed))
        self.prepared_dirs = listed
        record = self.layout.memory_guard_record
        recorded = read_settings(record) if record.exists() else None
        memory = memory_guard(existing, already_set=record.exists(), recorded=recorded)
        if memory is not None:
            merged["memory"] = memory
        _write_private(self.layout.settings_path, json.dumps(merged, indent=2))
        # The record is what Harbor last wrote, so a later Harbor can tell its own choice
        # from one the user made in the admin UI.
        if memory is not None or not record.exists():
            written = {key: memory[key] for key in ("memory_guard_tier", "memory_guard_custom_ceiling_gb")
                       if memory is not None and key in memory} or harbor_memory(physical_memory_bytes())
            if recorded != written:
                _write_private(record, json.dumps(written))
        # Before the engine starts: it reads model_settings.json once, at startup.
        from . import profiles
        model_settings = self.layout.base_path / "model_settings.json"
        profiles.seed(model_settings, self.layout.data_dir / "seeded_profiles.json")
        # Every start, not once: a model folder may run its own Python only if the engine's
        # admin page was used to allow it, and Harbor does not leave that on. A file that
        # cannot be checked is the engine's problem too (it ignores one it cannot read), so the
        # engine starts; one that cannot be corrected is not left to run remote code: no start,
        # as for settings.json above.
        try:
            profiles.turn_off_remote_code(model_settings)
        except OSError as error:
            raise EngineError("Harbor could not turn off the engine's remote code setting "
                              f"({type(error).__name__}), so the engine stays stopped") from error

    def _reap_stale(self) -> None:
        reap_orphan(self.layout)

    def reap_orphan(self) -> bool:
        """Stop an engine a previous Harbor left behind; never the child this manager owns."""
        return False if self.running() else reap_orphan(self.layout)

    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> bool:
        """Launch the engine unless it is already running. True only when THIS call launched it,
        decided under the lock, so a caller can tell its own launch from a concurrent one."""
        # One launch at a time: two overlapping starts would each pass the busy-port check and
        # start an engine, leaving one untracked and holding the port.
        with self._lock:
            return self._start()

    def mark_verified(self, incarnation) -> None:
        """Record that the checked client verified `incarnation`. Ignored if the child has since
        changed, so a stop and restart during the check can never leave a new child 'verified'."""
        with self._lock:
            if incarnation is not None and incarnation is self._incarnation and self.running():
                self.verified = True

    def _start(self) -> bool:
        if self._closed:
            raise EngineError("Harbor is quitting; the engine stays stopped")
        if self.running():
            return False
        self.verified = False
        if not self.launcher and not self.layout.python.exists():
            raise EngineError("The bundled engine is not installed")
        self._reap_stale()
        self.prepare()
        if self._closed:
            # Harbor began quitting while prepare() waited (macOS's privacy prompt on a model folder).
            raise EngineError("Harbor is quitting; the engine stays stopped")
        if self._port_in_use():
            raise EngineError(f"Port {self.port} is already in use by another process")
        _rotate_log(self.layout.log_path, LOG_ROTATE_BYTES)   # no engine of ours is writing to it here
        fd = os.open(self.layout.log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.fchmod(fd, 0o600)          # a log from an earlier run may have been created looser
        log = open(fd, "ab")
        try:
            # "/" rather than its data folder: a working folder inside the encrypted vault
            # would hold the vault open, and every path the engine is given is absolute.
            self._proc = subprocess.Popen(
                self.command(), env=self.environment(), cwd="/",
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        finally:
            log.close()
        _write_private(self.layout.pid_path, str(self._proc.pid))
        try:
            self._incarnation = self._record_incarnation(self._proc.pid)
        except Exception as exc:  # noqa: BLE001 — an engine Harbor cannot identify must not run
            self.stop()
            raise EngineError("Could not identify the engine process") from exc
        try:
            # With its start time, which is what a later launch identifies a leftover engine
            # by. The bare pid above stays if this write fails.
            _write_private(self.layout.pid_path, "{} {} {}".format(
                self._incarnation.pid, self._incarnation.start_seconds,
                self._incarnation.start_microseconds))
        except OSError:
            pass
        return True

    def _record_incarnation(self, pid: int) -> Incarnation:
        from service.inference.local_peer import AuthRefused, process_identity, process_path
        # A freshly exec'd process can be briefly unreadable (a first-run code-signing
        # assessment holds it in dyld), so retry for a couple of seconds before giving up.
        for attempt in range(40):
            try:
                pid, uid, seconds, micros = process_identity(pid, os.getuid())
                return Incarnation(pid, uid, seconds, micros, Path(process_path(pid)), self.layout.root)
            except AuthRefused:
                if attempt == 39 or not self.running():
                    raise
                time.sleep(0.1)

    def incarnation(self) -> Incarnation | None:
        """The live child this manager launched, else None. Never read from disk."""
        return self._incarnation if self.running() else None

    def _port_in_use(self) -> bool:
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            return probe.connect_ex(("127.0.0.1", self.port)) == 0

    async def wait_ready(self, timeout: float = 60.0) -> bool:
        """True once the child we launched answers HTTP on its port (any status).

        This sends no credential and follows no proxy: the port is not yet known to belong to
        the child (another process could bind it while the engine is still importing), so the
        API key must never be offered here. Identity is proven by the attributed transport on
        the first real request, which refuses anything that is not the recorded child.
        """
        deadline = time.monotonic() + timeout
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as http:
            while time.monotonic() < deadline:
                if self._proc is None or self._proc.poll() is not None:
                    return False
                try:
                    await http.get(f"http://127.0.0.1:{self.port}/health")
                    return True      # any HTTP answer: oMLX returns 503 "loading" while it preloads models
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.4)
        return False

    def stop(self, grace: float = 10.0) -> None:
        with self._lock:
            self._stop(grace)

    def close(self, grace: float = 10.0, lock_wait: float = CLOSE_LOCK_SECONDS) -> None:
        """Stop for good: this manager never starts an engine again (Harbor is quitting)."""
        # Set before the lock: a start holding it while its prepare() waits for macOS's privacy
        # prompt re-checks this afterwards and launches nothing (_start).
        self._closed = True
        if not self._lock.acquire(timeout=lock_wait):
            # That start holds the lock, maybe for as long as the prompt stays unanswered, and
            # quitting must not wait for it. _start returns early while a child of ours runs,
            # so none should be; one found anyway is stopped without the lock.
            proc = self._proc
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(grace)
                except subprocess.TimeoutExpired:
                    proc.kill()
            return
        try:
            self._stop(grace)
        finally:
            self._lock.release()

    def _stop(self, grace: float) -> None:
        proc, self._proc, self._incarnation = self._proc, None, None
        self.verified = False
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(grace)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)
        try:
            self.layout.pid_path.unlink()
        except OSError:
            pass
