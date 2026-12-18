"""The delegate's own files, under Harbor's data folder (so the vault covers them):

  delegate/settings.json   the switches (off by default), owner name, horizon, Away today
  delegate/state.json      people, waiting approvals, meeting requests, meetings booked
                           through the bot, notes, "tell me when free" requests, and
                           replies waiting for the bot to post
  delegate/log.json        the owner-visible "Recent questions": the last LOG_MAX lines,
                           none older than LOG_TTL_S (30 days), pruned on write and on read

All 0600 through paths.private_write_bytes, written atomically. A missing settings file, or
a damaged one, reads as the defaults (feature off). A damaged state.json is different: it
would read as "nobody approved, nobody blocked", which could let a blocked person through,
so `load_state` raises StateDamaged, the engine answers nobody, nothing is written over the
file, and the card shows the problem until the owner chooses Start over, which moves the
damaged file aside (state.damaged-<time>.json) and starts empty.

People are keyed by `person_key(platform, workspace_id, asker_id)`: the platform's user id
in that workspace. A display name is kept only to show the owner who it was; it is never
an identity.
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from pathlib import Path

from service.delegate import kinds as K
from service.paths import moe_dir, private_write_bytes
from service.person_names import is_name

PLATFORMS = ("slack", "discord")
# The scope of a Discord direct message (no server id): its own approval, separate from any server.
DM_SCOPE = "dm"
DEFAULT_HORIZON = 14
MAX_HORIZON = 28
LOG_MAX = 300
LOG_TTL_S = 30 * 86400    # Recent questions name other people: none kept past 30 days
NOTES_MAX = 100
OUTBOX_MAX = 200
PEOPLE_MAX = 500
NAME_MAX = 60
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


def _owner_name(name: str) -> bool:
    return is_name(name, most=30)


SHARING = "free_busy"

_lock = threading.RLock()


def folder() -> Path:
    return moe_dir() / "delegate"


def _path(name: str) -> Path:
    return folder() / name


def _read(name: str):
    try:
        data = json.loads(_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data


def _write(name: str, data) -> None:
    private_write_bytes(_path(name), json.dumps(data, sort_keys=True, separators=(",", ":")).encode())


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(_ID.match(value))


def scope_of(platform: str, workspace_id: str) -> str:
    """The approval scope: the Slack workspace or Discord server id, or DM_SCOPE for a Discord
    direct message (which has no server)."""
    if platform == "discord" and workspace_id == "":
        return DM_SCOPE
    return workspace_id


def person_key(platform: str, workspace_id: str, asker_id: str) -> str | None:
    workspace_id = scope_of(platform, workspace_id) if isinstance(workspace_id, str) else workspace_id
    if platform not in PLATFORMS or not valid_id(workspace_id) or not valid_id(asker_id):
        return None
    return f"{platform}|{workspace_id}|{asker_id}"


def clean_name(value, limit: int = NAME_MAX) -> str:
    """A display name to show the owner: printable, one line, capped. Data, never identity."""
    text = "".join(ch for ch in str(value or "") if ch.isprintable() and ch not in "\r\n\t")
    return re.sub(r"\s+", " ", text).strip()[:limit]


# --- settings --------------------------------------------------------------------------------

def default_settings() -> dict:
    return {
        "enabled": False,
        "platforms": {p: {"enabled": False, "in_channel": False} for p in PLATFORMS},
        "kinds": dict(K.TOGGLES),
        "owner_name": "",
        "horizon_days": DEFAULT_HORIZON,
        "model_fallback": False,
        "away_on": "",
        "sharing": SHARING,
    }


def settings() -> dict:
    """The settings, every field present and checked; bad or missing parts are defaults."""
    out = default_settings()
    with _lock:
        raw = _read("settings.json")
    if not isinstance(raw, dict):
        return out
    if type(raw.get("enabled")) is bool:
        out["enabled"] = raw["enabled"]
    platforms = raw.get("platforms")
    if isinstance(platforms, dict):
        for p in PLATFORMS:
            row = platforms.get(p)
            if isinstance(row, dict):
                for flag in ("enabled", "in_channel"):
                    if type(row.get(flag)) is bool:
                        out["platforms"][p][flag] = row[flag]
    switches = raw.get("kinds")
    if isinstance(switches, dict):
        for kind in K.TOGGLES:
            if type(switches.get(kind)) is bool:
                out["kinds"][kind] = switches[kind]
    name = raw.get("owner_name")
    if isinstance(name, str) and (name == "" or _owner_name(name)):
        out["owner_name"] = name
    horizon = raw.get("horizon_days")
    if type(horizon) is int and 1 <= horizon <= MAX_HORIZON:
        out["horizon_days"] = horizon
    if type(raw.get("model_fallback")) is bool:
        out["model_fallback"] = raw["model_fallback"]
    away = raw.get("away_on")
    if isinstance(away, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}|", away):
        out["away_on"] = away
    return out


def check_settings_change(body: dict) -> dict:
    """The change a Settings request asks for, checked. Raises ValueError with a plain
    sentence. Unknown keys are refused; there is no sharing level but free/busy."""
    if not isinstance(body, dict):
        raise ValueError("Send the settings as a set of values.")
    allowed = {"enabled", "platforms", "kinds", "owner_name", "horizon_days", "model_fallback",
               "away_today", "sharing"}
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise ValueError(f"Unknown setting: {unknown[0]}.")
    change: dict = {}
    for flag in ("enabled", "model_fallback", "away_today"):
        if flag in body:
            if type(body[flag]) is not bool:
                raise ValueError("Switches must be on or off.")
            change[flag] = body[flag]
    if "sharing" in body and body["sharing"] != SHARING:
        raise ValueError("Harbor only shares free or busy times.")
    if "platforms" in body:
        platforms = body["platforms"]
        if not isinstance(platforms, dict) or set(platforms) - set(PLATFORMS):
            raise ValueError("Unknown app.")
        for p, row in platforms.items():
            if not isinstance(row, dict) or set(row) - {"enabled", "in_channel"} or \
                    any(type(v) is not bool for v in row.values()):
                raise ValueError("App switches must be on or off.")
        change["platforms"] = platforms
    if "kinds" in body:
        switches = body["kinds"]
        if not isinstance(switches, dict) or set(switches) - set(K.TOGGLES) or \
                any(type(v) is not bool for v in switches.values()):
            raise ValueError("Unknown question type.")
        change["kinds"] = switches
    if "owner_name" in body:
        name = body["owner_name"]
        if not isinstance(name, str) or not (name.strip() == "" or _owner_name(name.strip())):
            raise ValueError("Use a first name of up to 30 letters.")
        change["owner_name"] = name.strip()
    if "horizon_days" in body:
        horizon = body["horizon_days"]
        if type(horizon) is not int or not 1 <= horizon <= MAX_HORIZON:
            raise ValueError(f"Choose between 1 and {MAX_HORIZON} days ahead.")
        change["horizon_days"] = horizon
    return change


def save_settings(change: dict, *, today: str) -> dict:
    with _lock:
        current = settings()
        for key in ("enabled", "model_fallback", "owner_name", "horizon_days"):
            if key in change:
                current[key] = change[key]
        for p, row in (change.get("platforms") or {}).items():
            current["platforms"][p].update(row)
        current["kinds"].update(change.get("kinds") or {})
        if "away_today" in change:
            current["away_on"] = today if change["away_today"] else ""
        current["sharing"] = SHARING
        _write("settings.json", current)
        return current


# --- state ----------------------------------------------------------------------------------

ASK_TTL_S = 7 * 86400
ASKS_MAX = 50
REQUESTS_MAX = 20
NOTE_TTL_S = 30 * 86400
TOLD_TTL_S = 30 * 86400
TOLD_MAX = 2000
OUTBOX_TTL_S = 2 * 86400
BOOKING_KEEP_S = 86400
HOLD_TTL_S = 120          # a slot reserved while the calendar call runs (it times out at 45 s)
CONFIRM_TTL_S = 5 * 60    # "reply yes cancel / yes move within 5 minutes"


def clock() -> float:
    """The delegate's clock (tests replace it)."""
    return time.time()


class StateDamaged(Exception):
    """state.json exists but can't be read as the delegate's state."""


_SHAPE = {"people": dict, "asks": dict, "requests": dict, "bookings": dict, "notes": list,
          "watches": dict, "outbox": list, "told": dict, "counters": dict, "holds": dict, "confirms": dict}


def _empty_state() -> dict:
    return {key: kind() for key, kind in _SHAPE.items()}


def load_state() -> dict:
    """The state, or StateDamaged. Missing means empty (nobody asked yet)."""
    with _lock:
        try:
            text = _path("state.json").read_text(encoding="utf-8")
        except FileNotFoundError:
            return _empty_state()
        except (OSError, ValueError) as exc:
            raise StateDamaged(str(type(exc).__name__)) from None
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError):
        raise StateDamaged("not JSON") from None
    if not isinstance(raw, dict):
        raise StateDamaged("not an object")
    state = _empty_state()
    for key, kind in _SHAPE.items():
        if key in raw:
            if not isinstance(raw[key], kind):
                raise StateDamaged(f"{key} has the wrong shape")
            state[key] = raw[key]
    for key, person in state["people"].items():
        if not isinstance(person, dict) or person.get("status") not in ("approved", "blocked", "once"):
            raise StateDamaged("a person has the wrong shape")
    return state


def damaged() -> bool:
    try:
        load_state()
    except StateDamaged:
        return True
    return False


def set_aside_damaged() -> bool:
    """Start over: move a damaged state.json aside (never deleted) so a new one can be made."""
    with _lock:
        if not damaged():
            return False
        target = _path(f"state.damaged-{int(time.time())}.json")
        os.replace(_path("state.json"), target)
        return True


def prune(state: dict, now: float) -> None:
    """Expire and cap what waits: asks after a week (50 at most), requests whose time has come
    (20 at most), notes after 30 days, bookings a day after they started, replies after two
    days, and the "already told" marks after 30 days."""
    asks = {i: a for i, a in state["asks"].items()
            if isinstance(a, dict) and now - float(a.get("asked_at") or 0) < ASK_TTL_S}
    state["asks"] = dict(sorted(asks.items(), key=lambda kv: kv[1].get("asked_at", 0))[-ASKS_MAX:])
    requests = {i: r for i, r in state["requests"].items()
                if isinstance(r, dict) and float(r.get("start_ts") or 0) > now}
    state["requests"] = dict(sorted(requests.items(), key=lambda kv: kv[1].get("created_at", 0))[-REQUESTS_MAX:])
    state["bookings"] = {i: b for i, b in state["bookings"].items()
                         if isinstance(b, dict) and float(b.get("start_ts") or 0) > now - BOOKING_KEEP_S}
    state["notes"] = [n for n in state["notes"]
                      if isinstance(n, dict) and now - float(n.get("ts") or 0) < NOTE_TTL_S][-NOTES_MAX:]
    state["outbox"] = [o for o in state["outbox"]
                       if isinstance(o, dict) and now - float(o.get("ts") or 0) < OUTBOX_TTL_S][-OUTBOX_MAX:]
    state["watches"] = {k: w for k, w in state["watches"].items()
                        if isinstance(w, dict) and float(w.get("until") or 0) > now}
    state["holds"] = {i: h for i, h in state["holds"].items()
                      if isinstance(h, dict) and now - float(h.get("created_at") or 0) < HOLD_TTL_S}
    state["confirms"] = {k: c for k, c in state["confirms"].items()
                         if isinstance(c, dict) and float(c.get("until") or 0) > now}
    told = {k: t for k, t in state["told"].items()
            if isinstance(t, (int, float)) and now - t < TOLD_TTL_S}
    state["told"] = dict(sorted(told.items(), key=lambda kv: kv[1])[-TOLD_MAX:])
    if len(state["people"]) > PEOPLE_MAX:
        keep = sorted(state["people"].items(), key=lambda kv: -float(kv[1].get("added_at") or 0))
        state["people"] = dict(keep[:PEOPLE_MAX])


def purge_person(state: dict, key: str) -> None:
    """Everything waiting for or from one person: their asks, meeting requests, "tell me when
    free" and queued replies. Used when they are blocked or removed."""
    state["watches"].pop(key, None)
    state["outbox"] = [o for o in state["outbox"] if not (isinstance(o, dict) and o.get("key") == key)]
    state["requests"] = {i: r for i, r in state["requests"].items()
                         if not (isinstance(r, dict) and r.get("key") == key)}
    state["asks"] = {i: a for i, a in state["asks"].items() if not (isinstance(a, dict) and a.get("key") == key)}
    state["confirms"].pop(key, None)
    state["holds"] = {i: h for i, h in state["holds"].items() if not (isinstance(h, dict) and h.get("key") == key)}


def day_counters(state: dict, today: str) -> dict:
    """Today's persisted counts (new people asking the owner, meeting requests and bookings),
    reset when the day changes. Kept in state.json so a restart doesn't refill them."""
    counters = state["counters"]
    if counters.get("day") != today:
        counters.clear()
        counters.update({"day": today, "asks": 0, "asks_by": {}, "meetings": 0, "meetings_by": {}})
    for name in ("asks", "meetings"):
        if type(counters.get(name)) is not int:
            counters[name] = 0
        if not isinstance(counters.get(name + "_by"), dict):
            counters[name + "_by"] = {}
    return counters


class _Edit:
    """with edit() as state: ...  -> saved (pruned) when the block ends without an error.
    Raises StateDamaged, writing nothing, when state.json is damaged."""

    def __enter__(self) -> dict:
        _lock.acquire()
        try:
            self.state = load_state()
        except BaseException:
            _lock.release()
            raise
        self.before = copy.deepcopy(self.state)
        return self.state

    def __exit__(self, kind, value, tb) -> bool:
        try:
            if kind is None:
                prune(self.state, clock())
                if self.state != self.before:
                    _write("state.json", self.state)
        finally:
            _lock.release()
        return False


def edit() -> _Edit:
    return _Edit()


def new_id() -> str:
    return os.urandom(8).hex()


# --- the log --------------------------------------------------------------------------------

def _fresh(rows, now: float) -> list[dict]:
    """The log's rows younger than LOG_TTL_S; a row without a usable time goes too."""
    return [r for r in (rows if isinstance(rows, list) else [])
            if isinstance(r, dict) and type(r.get("ts")) in (int, float)
            and now - r["ts"] < LOG_TTL_S]


def log(entry: dict) -> None:
    """Add one line to Recent questions. Never raises."""
    try:
        with _lock:
            now = clock()
            rows = _fresh(_read("log.json"), now)
            rows.append({**entry, "ts": now})
            _write("log.json", rows[-LOG_MAX:])
    except Exception:  # noqa: BLE001 - the log is a record, never the outcome
        pass
    try:
        from service.safety.audit import audit
        audit("delegate", platform=entry.get("platform"), kind=entry.get("kind"),
              outcome=entry.get("outcome"))
    except Exception:  # noqa: BLE001
        pass


def recent(limit: int = 50) -> list[dict]:
    """The newest rows first. Rows past LOG_TTL_S are dropped from the file here too, so
    they go even when nobody asks anything new."""
    with _lock:
        raw = _read("log.json")
        rows = _fresh(raw, clock())
        if isinstance(raw, list) and len(rows) != len(raw):
            try:
                _write("log.json", rows)
            except OSError:
                pass                      # shown pruned anyway; the next write retries
    return rows[-limit:][::-1]


def clear_log() -> None:
    with _lock:
        _write("log.json", [])
