"""Rate limits and the answer cache, in memory (a restart forgets them, which only ever
lets a few more questions through, never more data).

- Answers: ANSWERS_PER_ASKER per ASKER_WINDOW_S for each asker, GLOBAL_ANSWERS per hour
  for everyone together.
- People the owner hasn't allowed have a budget of their own and never use the approved
  askers' one: STRANGER_PER_ASKER messages per ASKER_WINDOW_S each (then nothing), and
  first contacts (someone not yet told) at most FIRST_CONTACTS_PER_SCOPE an hour per
  workspace or server and FIRST_CONTACTS an hour in all, so one noisy server can't use up
  another's. Messages from people already told don't count. Past a pool, the newcomer isn't
  told yet but is still recorded for the owner (engine).
- Asks to the owner (approval prompts): GLOBAL_ASKS per hour here; the per-asker and
  per-day caps are kept in the delegate's state file (engine), so a restart keeps them.
- The same question (same asker, type and slots) inside CACHE_S gets the same reply
  without reading the calendar again.
"""
from __future__ import annotations

import threading
import time
from collections import deque

ANSWERS_PER_ASKER = 8
ASKER_WINDOW_S = 10 * 60
GLOBAL_ANSWERS = 120
STRANGER_PER_ASKER = 3
FIRST_CONTACTS_PER_SCOPE = 20
FIRST_CONTACTS = 60
GLOBAL_ASKS = 5
CACHE_S = 120.0
_CACHE_MAX = 500

_lock = threading.Lock()
_answers: dict[str, deque] = {}
_global_answers: deque = deque()
_strangers: dict[str, deque] = {}
_first_contacts: dict[str, deque] = {}
_global_first_contacts: deque = deque()
_global_asks: deque = deque()
_warned: dict[str, float] = {}
_cache: dict[tuple, tuple[float, object]] = {}


def reset() -> None:
    with _lock:
        _answers.clear()
        _global_answers.clear()
        _strangers.clear()
        _first_contacts.clear()
        _global_first_contacts.clear()
        _global_asks.clear()
        _warned.clear()
        _cache.clear()


def _trim(queue: deque, now: float, window: float) -> None:
    while queue and now - queue[0] >= window:
        queue.popleft()


def allow_answer(key: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    with _lock:
        mine = _answers.setdefault(key, deque())
        _trim(mine, now, ASKER_WINDOW_S)
        _trim(_global_answers, now, 3600)
        if len(mine) >= ANSWERS_PER_ASKER or len(_global_answers) >= GLOBAL_ANSWERS:
            return False
        mine.append(now)
        _global_answers.append(now)
        if len(_answers) > 5000:
            for stale in [k for k, q in _answers.items() if not q][:2500]:
                _answers.pop(stale, None)
        return True


def warn_once(key: str, now: float | None = None) -> bool:
    """True the first time an asker hits a limit in a window (they get "try later" once,
    then silence)."""
    now = time.time() if now is None else now
    with _lock:
        last = _warned.get(key)
        if last is not None and now - last < ASKER_WINDOW_S:
            return False
        _warned[key] = now
        return True


def allow_stranger(key: str, now: float | None = None) -> bool:
    """Per person not allowed yet: a few messages per window, then nothing (no file read)."""
    now = time.time() if now is None else now
    with _lock:
        mine = _strangers.setdefault(key, deque())
        _trim(mine, now, ASKER_WINDOW_S)
        if len(mine) >= STRANGER_PER_ASKER:
            return False
        mine.append(now)
        if len(_strangers) > 5000:
            for stale in [k for k, q in _strangers.items() if not q][:2500]:
                _strangers.pop(stale, None)
        return True


def allow_first_contact(scope: str, now: float | None = None) -> bool:
    """A newcomer's first message may be answered: under the workspace's or server's pool
    and the pool for everyone."""
    now = time.time() if now is None else now
    with _lock:
        mine = _first_contacts.setdefault(scope, deque())
        _trim(mine, now, 3600)
        _trim(_global_first_contacts, now, 3600)
        if len(mine) >= FIRST_CONTACTS_PER_SCOPE or len(_global_first_contacts) >= FIRST_CONTACTS:
            return False
        mine.append(now)
        _global_first_contacts.append(now)
        if len(_first_contacts) > 2000:
            for stale in [k for k, q in _first_contacts.items() if not q][:1000]:
                _first_contacts.pop(stale, None)
        return True


def allow_ask_hour(now: float | None = None) -> bool:
    """At most GLOBAL_ASKS approval prompts an hour, for everyone together."""
    now = time.time() if now is None else now
    with _lock:
        _trim(_global_asks, now, 3600)
        if len(_global_asks) >= GLOBAL_ASKS:
            return False
        _global_asks.append(now)
        return True


def cached(key: tuple, now: float | None = None):
    now = time.time() if now is None else now
    with _lock:
        hit = _cache.get(key)
        if hit is not None and now - hit[0] < CACHE_S:
            return hit[1]
        return None


def remember(key: tuple, value, now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        if len(_cache) >= _CACHE_MAX:
            for old in sorted(_cache, key=lambda k: _cache[k][0])[:_CACHE_MAX // 2]:
                _cache.pop(old, None)
        _cache[key] = (now, value)


def forget_cache() -> None:
    with _lock:
        _cache.clear()
