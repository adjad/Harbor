"""Active non-model memory reclamation and lightweight process diagnostics.

Harbor's local AI model memory is managed by `service.memory_saver` and
`service.idle_unloader`. This module reclaims the *non-model* RAM held by the
Python backend itself once Harbor is idle (never mid-turn):

1. Shrinks or evicts rebuildable in-memory caches (Smart Search document vectors
   and BM25 indices, Notes stemmer LRU, Brief/iCal LRUs, expired qualification
   and warmup caches, compiled regex caches, and — when deeply idle — the
   optional local Laya CoreML classifier).
2. Runs `PRAGMA shrink_memory` across open SQLite connections on already-loaded
   Harbor stores (never importing unloaded modules just to trim them).
3. Runs a full Python GC sweep and, on macOS, invokes
   `malloc_zone_pressure_relief(None, 0)` from `libSystem.B.dylib` so freed
   pymalloc/C arenas return to the OS and physical `footprint` actually drops.
"""
from __future__ import annotations

import ctypes
import gc
import linecache
import logging
import os
import re
import sqlite3
import sys
import threading
import time
import weakref
from typing import Any

log = logging.getLogger(__name__)

# Minimum interval between automatic idle trims driven by idle_unloader.
TRIM_INTERVAL_S = 120.0
# Idle threshold before dropping heavier rebuildable caches (reranker BM25,
# compiled temporal regexes, Smart Search cache down to 0, Laya classifier).
DEEP_IDLE_S = 300.0
# Default SQLite page cache ceiling per long-lived connection (negative = KB).
SQLITE_CACHE_SIZE_KB = -1000

_lock = threading.RLock()
_last_trim_mono: float = 0.0
_last_trim_report: dict[str, Any] | None = None
_sqlite_registry: list[tuple[weakref.ref, weakref.ref | None]] = []

# Known Harbor store singletons that hold a long-lived sqlite3.Connection.
# Inspected strictly via `sys.modules.get(...)` so trimming never imports an
# unloaded feature module.
_STORE_LOCATIONS: tuple[tuple[str, str], ...] = (
    ("service.memory.store", "store"),
    ("service.memory.facts", "facts"),
    ("service.assistant.store", "assistant_store"),
    ("service.assistant.outbound_queue", "outbound_queue"),
    ("service.assistant.day_plan_email", "_store"),
    ("service.attention.ledger", "_ledger"),
    ("service.mail_memory.store", "_store"),
    ("service.study.store", "_store"),
    ("service.main", "research_manager"),
)

_RUSAGE_INFO_V4 = 4
_libproc = None
_libsystem = None
_darwin_init_done = False


def _init_darwin_libs() -> None:
    global _libproc, _libsystem, _darwin_init_done
    if _darwin_init_done or sys.platform != "darwin":
        return
    _darwin_init_done = True
    try:
        lp = ctypes.CDLL("/usr/lib/libproc.dylib")
        lp.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        lp.proc_pid_rusage.restype = ctypes.c_int
        _libproc = lp
    except OSError:
        _libproc = None
    try:
        ls = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        ls.malloc_zone_pressure_relief.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        ls.malloc_zone_pressure_relief.restype = ctypes.c_size_t
        _libsystem = ls
    except OSError:
        _libsystem = None


def configure_sqlite_connection(conn: sqlite3.Connection, lock: Any = None, *,
                                cache_kb: int = SQLITE_CACHE_SIZE_KB) -> None:
    """Apply a lean page-cache ceiling and track the connection for idle shrink."""
    try:
        conn.execute(f"PRAGMA cache_size={int(cache_kb)}")
    except sqlite3.Error:
        pass
    register_sqlite_connection(conn, lock=lock)


def register_sqlite_connection(conn: sqlite3.Connection, lock: Any = None) -> None:
    """Weakly register a long-lived SQLite connection for `PRAGMA shrink_memory`."""
    try:
        conn_ref = weakref.ref(conn)
    except TypeError:
        return
    lock_ref = None
    if lock is not None:
        try:
            lock_ref = weakref.ref(lock)
        except TypeError:
            lock_ref = None
    with _lock:
        alive = [(c, l) for c, l in _sqlite_registry if c() is not None]
        if not any(c() is conn for c, _ in alive):
            alive.append((conn_ref, lock_ref))
        _sqlite_registry[:] = alive


def read_process_memory_bytes() -> dict[str, int | None]:
    """Read current process physical footprint and RSS in bytes (best-effort)."""
    rss: int | None = None
    phys_footprint: int | None = None
    if sys.platform == "darwin":
        _init_darwin_libs()
        if _libproc is not None:
            buf = (ctypes.c_uint64 * 64)()
            if _libproc.proc_pid_rusage(os.getpid(), _RUSAGE_INFO_V4, ctypes.byref(buf)) == 0:
                # rusage_info_v4: offset 64 = ri_resident_size, offset 72 = ri_phys_footprint
                rss = int(buf[8])
                phys_footprint = int(buf[9])
    elif sys.platform.startswith("linux"):
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
            with open("/proc/self/statm", encoding="utf-8") as fh:
                parts = fh.read().split()
            if len(parts) >= 2:
                rss = int(parts[1]) * page_size
        except (OSError, ValueError):
            pass
    return {"phys_footprint_bytes": phys_footprint, "rss_bytes": rss}


def release_malloc_zones() -> int:
    """Return freed C/pymalloc pages to macOS. Safe no-op on non-Darwin."""
    if sys.platform != "darwin":
        return 0
    _init_darwin_libs()
    if _libsystem is None:
        return 0
    try:
        return int(_libsystem.malloc_zone_pressure_relief(None, 0))
    except Exception:  # noqa: BLE001 — never fatal
        return 0


def _shrink_one_sqlite(conn: sqlite3.Connection, lock: Any = None) -> bool:
    acquired = False
    if lock is not None and hasattr(lock, "acquire"):
        try:
            acquired = bool(lock.acquire(blocking=False))
        except TypeError:
            acquired = bool(lock.acquire(False))
        if not acquired:
            return False
    try:
        conn.execute("PRAGMA shrink_memory")
        return True
    except sqlite3.Error:
        return False
    finally:
        if acquired:
            try:
                lock.release()
            except RuntimeError:
                pass


def _shrink_sqlite_connections() -> int:
    seen: set[int] = set()
    shrunk = 0

    with _lock:
        registered = [(c(), l() if l is not None else None) for c, l in _sqlite_registry]
        _sqlite_registry[:] = [(c, l) for c, l in _sqlite_registry if c() is not None]

    for conn, lock in registered:
        if conn is None or id(conn) in seen:
            continue
        seen.add(id(conn))
        if _shrink_one_sqlite(conn, lock):
            shrunk += 1

    for mod_name, attr in _STORE_LOCATIONS:
        mod = sys.modules.get(mod_name)
        if mod is None:
            continue
        obj = getattr(mod, attr, None)
        if obj is None:
            continue
        # Avoid waking _LazyResearchManager if research has never been used.
        if type(obj).__name__ == "_LazyResearchManager":
            obj = getattr(obj, "_target", None)
            if obj is None:
                continue
        if hasattr(obj, "store") and not isinstance(getattr(obj, "_db", None), sqlite3.Connection):
            obj = getattr(obj, "store", None)
            if obj is None:
                continue
        conn = getattr(obj, "_db", None) or getattr(obj, "_conn", None)
        if not isinstance(conn, sqlite3.Connection) or id(conn) in seen:
            continue
        seen.add(id(conn))
        if _shrink_one_sqlite(conn, getattr(obj, "_lock", None)):
            shrunk += 1
    return shrunk


def _trim_caches(*, aggressive: bool = False) -> dict[str, int]:
    trimmed: dict[str, int] = {}

    # 1. Smart Search vector cache & chunk/BM25 cache
    embedder = sys.modules.get("service.search.embedder")
    if embedder is not None and hasattr(embedder, "trim_cache"):
        keep = 0 if aggressive else 8
        n = embedder.trim_cache(keep=keep)
        if n:
            trimmed["search_embedder_docs"] = n

    engine = sys.modules.get("service.search.engine")
    if engine is not None and hasattr(engine, "trim_cache"):
        keep = 0 if aggressive else 8
        n = engine.trim_cache(keep=keep)
        if n:
            trimmed["search_engine_docs"] = n

    # 2. Notes stemmer LRU cache
    notes_tools = sys.modules.get("service.tools.notes_tools")
    if notes_tools is not None and hasattr(notes_tools, "stem_keys"):
        fn = notes_tools.stem_keys
        if hasattr(fn, "cache_info") and hasattr(fn, "cache_clear"):
            curr = fn.cache_info().currsize
            if curr and (aggressive or curr > 512):
                fn.cache_clear()
                trimmed["notes_stem_entries"] = curr

    # 3. Calendar iCal parser LRU cache
    ical = sys.modules.get("service.providers.calendar.ical")
    if ical is not None:
        for attr in dir(ical):
            fn = getattr(ical, attr, None)
            if hasattr(fn, "cache_info") and hasattr(fn, "cache_clear"):
                curr = fn.cache_info().currsize
                if curr and (aggressive or curr > 128):
                    fn.cache_clear()
                    trimmed[f"ical_{attr}"] = curr

    # 4. Brief helper LRU cache
    brief = sys.modules.get("service.assistant.brief")
    if brief is not None:
        for attr in dir(brief):
            fn = getattr(brief, attr, None)
            if hasattr(fn, "cache_info") and hasattr(fn, "cache_clear"):
                curr = fn.cache_info().currsize
                if curr and (aggressive or curr > 256):
                    fn.cache_clear()
                    trimmed[f"brief_{attr}"] = curr

    # 5. Qualification cache expired entries
    main_mod = sys.modules.get("service.main")
    if main_mod is not None:
        qcache = getattr(main_mod, "_qualification_cache", None)
        if isinstance(qcache, dict) and qcache:
            ttl = getattr(main_mod, "_QUALIFICATION_CACHE_TTL_SECONDS", 300.0)
            now = time.monotonic()
            expired = [k for k, v in list(qcache.items())
                       if isinstance(v, tuple) and v and (aggressive or now - float(v[0]) > ttl)]
            for k in expired:
                qcache.pop(k, None)
            if expired:
                trimmed["qualification_cache"] = len(expired)

    # 6. Deep-idle rebuildable structures: temporal regex bytecode, reranker BM25,
    #    and the optional local Laya CoreML classifier.
    if aggressive:
        tf = sys.modules.get("service.temporal_facts")
        if tf is not None and hasattr(tf, "_clear_compiled_patterns"):
            if getattr(tf, "_EXPR_COMPILED", None) is not None or getattr(tf, "_TIME_COMPILED", None) is not None:
                tf._clear_compiled_patterns()
                trimmed["temporal_regexes"] = 1

        reranker = sys.modules.get("service.router.reranker")
        if reranker is not None and hasattr(reranker, "clear_lexical_index"):
            if reranker.clear_lexical_index():
                trimmed["reranker_lexical"] = 1

        re.purge()

    super_model = sys.modules.get("service.inference.super_model")
    if super_model is not None and hasattr(super_model, "unload_if_idle"):
        idle_s = 0.0 if aggressive else getattr(super_model, "LAYA_IDLE_UNLOAD_S", 600.0)
        if super_model.unload_if_idle(idle_seconds=idle_s):
            trimmed["laya_classifier"] = 1

    linecache.clearcache()
    return trimmed


def trim(*, aggressive: bool = False) -> dict[str, Any]:
    """Run one non-model memory reclamation pass and return before/after metrics."""
    global _last_trim_mono, _last_trim_report
    with _lock:
        before = read_process_memory_bytes()
        caches_trimmed = _trim_caches(aggressive=aggressive)
        sqlite_shrunk = _shrink_sqlite_connections()
        gc_collected = gc.collect()
        malloc_released = release_malloc_zones()
        after = read_process_memory_bytes()
        _last_trim_mono = time.monotonic()
        fp_before = before["phys_footprint_bytes"]
        fp_after = after["phys_footprint_bytes"]
        reclaimed = (
            max(0, fp_before - fp_after)
            if fp_before is not None and fp_after is not None
            else None
        )
        report = {
            "at": time.time(),
            "aggressive": aggressive,
            "before": before,
            "after": after,
            "reclaimed_footprint_bytes": reclaimed,
            "caches_trimmed": caches_trimmed,
            "sqlite_shrunk": sqlite_shrunk,
            "gc_collected": gc_collected,
            "malloc_zone_released_bytes": malloc_released,
        }
        _last_trim_report = report
        return report


def _is_busy() -> bool:
    idle_mod = sys.modules.get("service.idle")
    if idle_mod is None:
        return False
    if idle_mod.foreground_busy():
        return True
    # Check active generations or own requests across any tracked model.
    in_flight = getattr(idle_mod, "_in_flight", None)
    if isinstance(in_flight, dict) and any(v > 0 for v in in_flight.values()):
        return True
    own_access = getattr(idle_mod, "_own_access", None)
    if isinstance(own_access, dict) and any(v > 0 for v in own_access.values()):
        return True
    return False


def _idle_seconds() -> float:
    idle_mod = sys.modules.get("service.idle")
    if idle_mod is None:
        return 0.0
    last_used = getattr(idle_mod, "_last_used", None)
    if not isinstance(last_used, dict) or not last_used:
        return DEEP_IDLE_S
    newest = max(last_used.values())
    return max(0.0, time.monotonic() - newest)


def maybe_trim_idle(*, min_interval_s: float = TRIM_INTERVAL_S) -> dict[str, Any] | None:
    """Trim non-model memory if Harbor is idle and enough time has passed.

    Never runs mid-turn or while a model generation / own request is in flight.
    """
    if _is_busy():
        return None
    now = time.monotonic()
    if _last_trim_mono and (now - _last_trim_mono) < min_interval_s:
        return None
    aggressive = _idle_seconds() >= DEEP_IDLE_S
    return trim(aggressive=aggressive)


def cache_summary() -> dict[str, Any]:
    summary: dict[str, Any] = {}
    embedder = sys.modules.get("service.search.embedder")
    if embedder is not None and hasattr(embedder, "cache_stats"):
        summary["search_embedder"] = embedder.cache_stats()
    engine = sys.modules.get("service.search.engine")
    if engine is not None and hasattr(engine, "cache_stats"):
        summary["search_engine"] = engine.cache_stats()
    notes_tools = sys.modules.get("service.tools.notes_tools")
    if notes_tools is not None and hasattr(notes_tools, "stem_keys"):
        info = notes_tools.stem_keys.cache_info()
        summary["notes_stem"] = {"currsize": info.currsize, "maxsize": info.maxsize}
    super_model = sys.modules.get("service.inference.super_model")
    if super_model is not None and hasattr(super_model, "laya_router_status"):
        summary["laya_classifier"] = super_model.laya_router_status()
    return summary


def process_memory_snapshot() -> dict[str, Any]:
    """Read-only non-model backend memory summary for diagnostics."""
    mem = read_process_memory_bytes()
    return {
        "pid": os.getpid(),
        "phys_footprint_bytes": mem["phys_footprint_bytes"],
        "rss_bytes": mem["rss_bytes"],
        "loaded_modules": len(sys.modules),
        "caches": cache_summary(),
        "last_trim": _last_trim_report,
    }
