"""The delegate's own files, under Harbor's data folder (so the vault covers them):

  delegate/settings.json   the switches (off by default), owner name, horizon, Away today
  delegate/state.json      people, waiting approvals, meeting requests, meetings booked
                           through the bot, notes, "tell me when free" requests, and
                           replies waiting for the bot to post
  delegate/log.json        the owner-visible "Recent questions" (bounded)

All 0600 through paths.private_write_bytes, written atomically. A file that is missing or
damaged reads as the defaults (feature off, nobody approved). Never raises on read.

People are keyed by `person_key(platform, workspace_id, asker_id)`: the platform's user id
in that workspace. A display name is kept only to show the owner who it was; it is never
an identity.
"""
from __future__ import annotations

import copy
import json
import re
import threading
import time
from pathlib import Path

from service.delegate import kinds as K
from service.paths import moe_dir, private_write_bytes

PLATFORMS = ("slack", "discord")
DEFAULT_HORIZON = 14
MAX_HORIZON = 28
LOG_MAX = 300
NOTES_MAX = 100
OUTBOX_MAX = 200
PEOPLE_MAX = 500
NAME_MAX = 60
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_OWNER_NAME = re.compile(r"^[A-Za-z][A-Za-z '\-]{0,29}$")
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


def person_key(platform: str, workspace_id: str, asker_id: str) -> str | None:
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
        "model_fallback": True,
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
    if isinstance(name, str) and (name == "" or _OWNER_NAME.match(name)):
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
        if not isinstance(name, str) or not (name.strip() == "" or _OWNER_NAME.match(name.strip())):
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

def _empty_state() -> dict:
    return {"people": {}, "asks": {}, "requests": {}, "bookings": {}, "notes": [], "watches": {},
            "outbox": []}


def load_state() -> dict:
    with _lock:
        raw = _read("state.json")
    state = _empty_state()
    if isinstance(raw, dict):
        for key, empty in state.items():
            value = raw.get(key)
            if isinstance(value, type(empty)):
                state[key] = value
    return state


class _Edit:
    """with edit() as state: ...  -> saved when the block ends without an error."""

    def __enter__(self) -> dict:
        _lock.acquire()
        self.state = load_state()
        self.before = copy.deepcopy(self.state)
        return self.state

    def __exit__(self, kind, value, tb) -> bool:
        try:
            if kind is None and self.state != self.before:
                s = self.state
                s["notes"] = s["notes"][-NOTES_MAX:]
                s["outbox"] = s["outbox"][-OUTBOX_MAX:]
                if len(s["people"]) > PEOPLE_MAX:
                    keep = sorted(s["people"].items(), key=lambda kv: -float(kv[1].get("added_at") or 0))
                    s["people"] = dict(keep[:PEOPLE_MAX])
                _write("state.json", s)
        finally:
            _lock.release()
        return False


def edit() -> _Edit:
    return _Edit()


def new_id() -> str:
    import os
    return os.urandom(8).hex()


# --- the log --------------------------------------------------------------------------------

def log(entry: dict) -> None:
    """Add one line to Recent questions. Never raises."""
    try:
        with _lock:
            rows = _read("log.json")
            rows = rows if isinstance(rows, list) else []
            rows.append({"ts": time.time(), **entry})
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
    with _lock:
        rows = _read("log.json")
    rows = rows if isinstance(rows, list) else []
    return [r for r in rows if isinstance(r, dict)][-limit:][::-1]


def clear_log() -> None:
    with _lock:
        _write("log.json", [])
