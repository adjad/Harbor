"""The local HTTP API behind the "People can ask Harbor" card (Settings › Apps).

  GET  /delegate                      settings, people, waiting questions and meeting
                                      requests, notes, Recent questions
  POST /delegate/settings             switches, first name, days ahead, Away today
  POST /delegate/people               {"action": "add"|"block"|"remove"|"auto_accept", ...}
  POST /delegate/asks/{id}            {"decision": "once"|"always"|"never"}
  POST /delegate/requests/{id}        {"decision": "approve"|"decline"}
  POST /delegate/notes/clear          {"id": "..."} or {} for all
  POST /delegate/log/clear            {}
  POST /delegate/state/reset          {}  (only when the saved state is damaged: it is moved
                                      aside, never deleted, and a new empty one starts)

IMPORTANT rules (as service/advanced_settings_api.py and service/platforms/api.py):
- Every route, reads included, is the app's own JSON request: no Origin header, no
  browser fetch-metadata (Sec-Fetch-*) headers, Content-Type application/json. GET /delegate
  returns names, notes and the log, so a page in a browser can neither read it nor change
  who may ask or approve a meeting. The GET changes nothing (it only reads the files).
- Names and notes come from other people: they are returned as data for the card to
  show as plain text, never as anything to act on. Every row also carries the stable id
  and the workspace or server, so the card never relies on a display name alone.
- A damaged state.json is never written over: GET reports `state_problem`, the writes that
  need it refuse, and the bot answers nobody until the owner chooses Start over.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from service import hostplatform as _host
from service.delegate import engine, kinds as K, store

router = APIRouter()

SHARING_TEXT = ("Free or busy only. Harbor says when you're free or busy, and never what an "
                "event is, who is in it or where it is.")
_OUTCOME_WORDS = {"answered": "Answered", "refused": "Not answered", "asked_owner": "Asked you",
                  "waiting": "Waiting for you", "ignored": "Ignored", "failed": "Didn't work",
                  "owner_once": "You allowed once", "owner_always": "You allowed always",
                  "owner_never": "You said never", "owner_approved": "You approved",
                  "owner_declined": "You declined"}
_KIND_WORDS = {**K.LABELS, K.REQUEST_MEETING: "Ask for a meeting",
               K.MOVE_MEETING: "Move a meeting", K.CANCEL_MEETING: "Cancel a meeting",
               K.HELP: "What can you do", K.OTHER: "Something Harbor doesn't answer",
               "delivery": "Later reply", "": "Question"}


def _native_only(request: Request) -> None:
    if "origin" in request.headers or any(h.startswith("sec-fetch-") for h in request.headers.keys()):
        msg = _host.say("Change this from Harbor's notch.")
        if _host.IS_LINUX and "notch" in msg.lower():
            msg = "Change this from Harbor's Settings."
        raise HTTPException(403, msg)
    media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Content-Type must be application/json.")


def _when(ts) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%a %b %-d, %-I:%M %p")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _app(platform: str) -> str:
    return engine.APP_LABEL.get(platform, platform)


def _where(platform: str, scope: str) -> str:
    return engine.scope_label(str(platform or ""), str(scope or ""))


DAMAGED = "Harbor's list of people and waiting questions is damaged."


def state() -> dict[str, Any]:
    cfg = store.settings()
    problem = ""
    try:
        data = store.load_state()
    except store.StateDamaged:
        data, problem = store._empty_state(), DAMAGED
    today = datetime.now().date().isoformat()
    now = store.clock()
    people = [{"key": key, "platform": p.get("platform", ""), "app": _app(p.get("platform", "")),
               "workspace_id": p.get("workspace_id", ""),
               "where": _where(p.get("platform", ""), p.get("workspace_id", "")),
               "asker_id": p.get("asker_id", ""),
               "name": p.get("name", ""),
               # A Once whose day has ended: the bot treats them as not allowed again.
               "status": "once_expired" if p.get("status") == "once" and engine._status(data, key, now) is None
               else p.get("status", ""),
               "auto_accept": bool(p.get("auto_accept"))}
              for key, p in sorted(data["people"].items(), key=lambda kv: str(kv[1].get("name", "")).lower())
              if isinstance(p, dict)]
    asks = [{"id": a["id"], "app": _app(a.get("platform", "")), "name": a.get("name", ""),
             "where": _where(a.get("platform", ""), a.get("workspace_id", "")),
             "asker_id": a.get("asker_id", ""), "kind": _KIND_WORDS.get(a.get("kind", ""), "Question"),
             "when": _when(a.get("asked_at"))}
            for a in sorted(data["asks"].values(), key=lambda a: a.get("asked_at", 0)) if isinstance(a, dict)]
    requests = [{"id": r["id"], "app": _app(r.get("platform", "")), "name": r.get("name", ""),
                 "where": _where(r.get("platform", ""), r.get("workspace_id", "")),
                 "asker_id": r.get("asker_id", ""), "move": r.get("kind") == "move",
                 "when": _when(r.get("start_ts")), "minutes": int(r.get("minutes") or 0)}
                for r in sorted(data["requests"].values(), key=lambda r: r.get("start_ts", 0)) if isinstance(r, dict)]
    notes = [{"id": n.get("id", ""), "app": _app(n.get("platform", "")), "name": n.get("name", ""),
              "asker_id": n.get("asker_id", ""), "where": _where(n.get("platform", ""), n.get("workspace_id", "")),
              "text": n.get("text", ""), "when": _when(n.get("ts"))}
             for n in reversed(data["notes"]) if isinstance(n, dict)]
    log = [{"when": _when(r.get("ts")), "app": _app(str(r.get("platform", ""))),
            "name": str(r.get("asker_name") or ""), "asker_id": str(r.get("asker_id") or ""),
            "kind": _KIND_WORDS.get(str(r.get("kind") or ""), "Question"),
            "outcome": _OUTCOME_WORDS.get(str(r.get("outcome") or ""), ""),
            "shared": str(r.get("shared") or ""), "reason": str(r.get("reason") or ""),
            "note": str(r.get("note") or "")} for r in store.recent(50)]
    return {
        "enabled": cfg["enabled"],
        "owner_name": cfg["owner_name"],
        "horizon_days": cfg["horizon_days"],
        "model_fallback": cfg["model_fallback"],
        "away_today": cfg["away_on"] == today,
        "platforms": [{"id": p, "label": _app(p), **cfg["platforms"][p]} for p in store.PLATFORMS],
        "kinds": [{"id": k, "label": K.LABELS[k], "on": cfg["kinds"][k],
                   "acts": k in (K.REQUEST_MEETING, K.CANCEL_MEETING)} for k in K.TOGGLES],
        "sharing": store.SHARING, "sharing_text": SHARING_TEXT,
        "people": people, "asks": asks, "requests": requests, "notes": notes, "log": log,
        "state_problem": problem,
    }


@router.get("/delegate", dependencies=[Depends(_native_only)])
async def get_delegate() -> dict[str, Any]:
    return await asyncio.to_thread(state)


def _apply_settings(body: dict[str, Any]) -> dict[str, Any]:
    change = store.check_settings_change(body)
    current = store.settings()
    name = change.get("owner_name", current["owner_name"])
    if change.get("enabled") is True and not name:
        raise ValueError("Add the first name Harbor should use for you first.")
    if "owner_name" in change and not change["owner_name"] and current["enabled"] and change.get("enabled") is not False:
        raise ValueError("Turn this off before removing your name.")
    store.save_settings(change, today=datetime.now().date().isoformat())
    # Whatever was waiting for a feature, app or type that is now off goes with it.
    try:
        with store.edit() as data:
            engine.purge_disabled(data, store.settings(), store.clock())
    except store.StateDamaged:
        pass                                  # nothing is handed out from a damaged state anyway
    from service.delegate import limits
    limits.forget_cache()
    return state()


@router.post("/delegate/settings", dependencies=[Depends(_native_only)])
async def set_settings(body: dict[str, Any]) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_apply_settings, body)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None


def _apply_people(body: dict[str, Any]) -> dict[str, Any]:
    action = body.get("action")
    if action not in ("add", "block", "remove", "auto_accept"):
        raise ValueError("Unknown change.")
    if action in ("remove", "auto_accept"):
        key = body.get("key")
        if not isinstance(key, str):
            raise ValueError("Choose a person.")
        with store.edit() as data:
            person = data["people"].get(key)
            if not isinstance(person, dict):
                raise ValueError("That person isn't on the list any more.")
            if action == "remove":
                data["people"].pop(key)
                # Everything waiting for or from them goes with them.
                store.purge_person(data, key)
                # And they start over as someone new: told the one sentence and shown here when
                # they ask again, today too (a block keeps both, so it stays silent).
                data["told"].pop(key, None)
                asked_today = data["counters"].get("asks_by")
                if isinstance(asked_today, dict):
                    asked_today.pop(key, None)
            else:
                on = body.get("on")
                if type(on) is not bool or person.get("status") != "approved":
                    raise ValueError("Only someone you allowed can book without asking.")
                person["auto_accept"] = on
        return state()
    platform, workspace, asker = body.get("platform"), body.get("workspace_id"), body.get("asker_id")
    key = store.person_key(platform, workspace, asker)
    if key is None:
        raise ValueError("Enter the app, the workspace or server id and the person's user id.")
    import time
    with store.edit() as data:
        data["people"][key] = {"platform": platform, "workspace_id": workspace, "asker_id": asker,
                               "name": store.clean_name(body.get("name")),
                               "status": "approved" if action == "add" else "blocked",
                               "auto_accept": False, "added_at": time.time()}
        if action == "block":
            store.purge_person(data, key)
        else:
            for ask_id in [i for i, a in data["asks"].items() if isinstance(a, dict) and a.get("key") == key]:
                data["asks"].pop(ask_id)
    return state()


@router.post("/delegate/people", dependencies=[Depends(_native_only)])
async def set_people(body: dict[str, Any]) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_apply_people, body)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    except store.StateDamaged:
        raise HTTPException(409, DAMAGED + " Choose Start over first.") from None


@router.post("/delegate/asks/{ask_id}", dependencies=[Depends(_native_only)])
async def answer_ask(ask_id: str, body: dict[str, Any]) -> dict[str, Any]:
    result = await engine.decide_ask(ask_id, body.get("decision"))
    if not result.get("ok"):
        raise HTTPException(409, result.get("error") or "That didn't work.")
    return await asyncio.to_thread(state)


@router.post("/delegate/requests/{request_id}", dependencies=[Depends(_native_only)])
async def answer_request(request_id: str, body: dict[str, Any]) -> dict[str, Any]:
    result = await engine.decide_request(request_id, body.get("decision"))
    if not result.get("ok"):
        raise HTTPException(409, result.get("error") or "That didn't work.")
    return await asyncio.to_thread(state)


def _clear_notes(body: dict[str, Any]) -> dict[str, Any]:
    note_id = body.get("id")
    with store.edit() as data:
        if note_id is None:
            data["notes"] = []
        elif isinstance(note_id, str):
            data["notes"] = [n for n in data["notes"] if not (isinstance(n, dict) and n.get("id") == note_id)]
        else:
            raise ValueError("Choose a note.")
    return state()


@router.post("/delegate/notes/clear", dependencies=[Depends(_native_only)])
async def clear_notes(body: dict[str, Any]) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_clear_notes, body)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    except store.StateDamaged:
        raise HTTPException(409, DAMAGED + " Choose Start over first.") from None


@router.post("/delegate/log/clear", dependencies=[Depends(_native_only)])
async def clear_log(body: dict[str, Any]) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        store.clear_log()
        return state()
    return await asyncio.to_thread(run)


@router.post("/delegate/state/reset", dependencies=[Depends(_native_only)])
async def reset_state(body: dict[str, Any]) -> dict[str, Any]:
    """Start over after damage: the damaged file is kept aside (state.damaged-<time>.json)."""
    def run() -> dict[str, Any]:
        if not store.set_aside_damaged():
            raise ValueError("Nothing to start over: the saved state is fine.")
        return state()
    try:
        return await asyncio.to_thread(run)
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
