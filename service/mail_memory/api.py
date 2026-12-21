"""Mail-memory endpoints: the Brief's suggestions, Accept / Dismiss, the mode, and the
app's replies to read requests.

IMPORTANT rules:
- Every write is the app's own JSON request, never a browser page's (`_native_only`).
- Accept is the user's click; no agent turn runs. It refuses in view-only mode,
  refuses when the app isn't connected, and checks Reminders and Calendar for
  the same thing on the same day first. It writes through `add_reminder`, the
  verified create path, so nothing new reaches the native writer.
- The Brief gets only important suggestions due within `importance.SHOW_DAYS`;
  in shadow mode it gets none, only counts. What the bar held back is counted
  (`stats.held_recent`) and listed by GET /assistant/mail_memory/held, so it is
  never out of reach; an overdue bill stays open, its reminder set for today.
- Profile facts live in facts.db and are listed (and deleted) in Memory, not
  here; this router reports their counts, switches the fact pass, and forgets every fact
  learned from mail (`forget_facts`).
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from service.mail_memory import bridge, importance, profile_facts, runner
from service.mail_memory.store import OVERDUE_REASONS, store

router = APIRouter()
HORIZON_DAYS = importance.SHOW_DAYS


def _native_only(request: Request) -> None:
    """A dependency, so it refuses before the body is even parsed."""
    if "origin" in request.headers:
        raise HTTPException(403, "Answer this from Harbor's Brief.")
    media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Content-Type must be application/json.")


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int


class Mode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str


class FactsSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class Nothing(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _fact_counts(st) -> dict:
    out = {"enabled": runner.facts_enabled(), **st.fact_stats()}
    try:
        from service.memory.facts import store as facts
        out["memory"] = facts.source_counts(profile_facts.SOURCE_TYPE)
    except Exception:  # noqa: BLE001 — counts only; an unreadable memory store shows none
        out["memory"] = {}
    return out


def _zone() -> str:
    from service.assistant.attention_runner import current_zone
    tz = current_zone()
    if tz is None:
        raise HTTPException(503, "The local time zone cannot be determined.")
    return tz


def _today(tz: str) -> date:
    return datetime.now(ZoneInfo(tz)).date()


def _view(row: dict, today: date | None = None) -> dict:
    who = row.get("sender_name") or row.get("sender") or ""
    return {"id": row["id"], "what": row["what"], "due": row["due"], "precision": row["precision"],
            "quote": row["evidence"], "from": "you" if row.get("box") == "sent" else who,
            "subject": row.get("subject") or "", "message_id": row.get("rfc_message_id") or "",
            "overdue": today is not None and row["due"] < today.isoformat(),
            "held": not row.get("important"), "actions": ["accept", "dismiss", "open"]}


@router.get("/assistant/mail_memory")
async def suggestions() -> dict:
    current = runner.mode()
    st = store()
    out = {"mode": current, "modes": list(runner.MODES), "stats": st.stats(),
           "health": {**st.health(), "skips_since_last_call": runner.skip_tally()},
           "facts": _fact_counts(st), "suggestions": []}
    if current == "live":
        from service.assistant.attention_runner import current_zone
        tz = current_zone()
        if tz is None:          # no time zone yet: nothing is due "today", so show nothing
            return out
        today = _today(tz)
        st.expire(today.isoformat())
        rows = st.suggestions(today.isoformat(), horizon=(today + timedelta(days=HORIZON_DAYS)).isoformat())
        out["suggestions"] = [_view(r, today) for r in rows]
    return out


@router.get("/assistant/mail_memory/held")
async def held() -> dict:
    """Suggestions the importance bar held back ("N possible deadlines not shown"),
    listed when the user asks. Never the suspicious ones; nothing in shadow mode."""
    if runner.mode() != "live":
        return {"held": []}
    tz = _zone()
    today = _today(tz)
    st = store()
    st.expire(today.isoformat())
    rows = st.held(today.isoformat(), horizon=(today + timedelta(days=HORIZON_DAYS)).isoformat())
    return {"held": [_view(r, today) for r in rows]}


async def _changed() -> None:
    from service.assistant.hub import hub
    await hub.publish({"type": "changed"}, durable=False)


def _on_file(row: dict, tz: str) -> bool:
    from service.assistant.store import assistant_store
    from service.attention.matching import find_on_file
    from service.attention.resolve import Resolved
    day = date.fromisoformat(row["due"])
    start = datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(tz)).timestamp()
    near = assistant_store.upcoming(now=start - 86400, days=3)
    return find_on_file(Resolved(None, day, False, row["what"]), row["what"], near, tz) is not None


@router.post("/assistant/mail_memory/accept", dependencies=[Depends(_native_only)])
async def accept(body: Pick) -> dict:
    from service.safety import read_only
    if read_only():
        raise HTTPException(403, "Harbor is in view-only mode; nothing was added.")
    if runner.mode() != "live":
        raise HTTPException(409, "Mail suggestions are not switched on.")
    st = store()
    row = st.item(body.id)
    tz = _zone()
    if row is not None and row["state"] == "accepting":
        raise HTTPException(409, "That suggestion is already being added.")
    if row is None or row["state"] != "new" or row["suspicious"]:
        raise HTTPException(404, "That suggestion is no longer open.")
    today = _today(tz).isoformat()
    if row["due"] < today and not (row["important"] and row["why"] in OVERDUE_REASONS):
        raise HTTPException(409, "That date has passed; nothing was added.")
    # An overdue bill is still to be paid: its reminder is for today.
    when = max(row["due"], today)
    from service.assistant import outbox
    if not await outbox.app_connected():
        raise HTTPException(503, "Harbor's app isn't connected; nothing was added.")
    if not st.claim(body.id):
        raise HTTPException(409, "That suggestion is already being added.")
    try:
        if _on_file(row, tz):
            st.decide(body.id, "dismissed", "already on file", from_state="accepting")
            await _changed()
            return {"ok": True, "id": body.id, "decision": "already_on_file"}
        from service.tools.assistant_tools import add_reminder
        result = await add_reminder(row["what"], when, all_day=True)
    except BaseException:
        st.release(body.id)
        raise
    if not result.startswith("Reminder set:"):
        st.release(body.id)
        raise HTTPException(502, result.strip("()")[:200])
    where = "apple_reminders" if "in Apple Reminders" in result else "harbor_only"
    st.decide(body.id, "accepted", where, from_state="accepting")
    await _changed()
    return {"ok": True, "id": body.id, "decision": "accepted", "where": where, "at": time.time()}


@router.post("/assistant/mail_memory/dismiss", dependencies=[Depends(_native_only)])
async def dismiss(body: Pick) -> dict:
    if not store().decide(body.id, "dismissed"):
        raise HTTPException(404, "That suggestion is no longer open.")
    await _changed()
    return {"ok": True, "id": body.id, "decision": "dismissed"}


@router.put("/assistant/mail_memory/settings", dependencies=[Depends(_native_only)])
async def settings(body: Mode) -> dict:
    try:
        value = runner.set_mode(body.mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    await _changed()
    return {"ok": True, "mode": value}


@router.put("/assistant/mail_memory/facts", dependencies=[Depends(_native_only)])
async def facts_switch(body: FactsSwitch) -> dict:
    value = runner.set_facts(body.enabled)
    await _changed()
    return {"ok": True, "enabled": value}


@router.post("/assistant/mail_memory/retry", dependencies=[Depends(_native_only)])
async def retry(body: Nothing) -> dict:
    """The Brief's "Try again": read Mail now when the last read failed (runner.retry_now).
    ``started`` says whether a read began; the Brief then reloads /assistant/mail_memory."""
    return {"ok": True, "started": runner.retry_now()}


@router.post("/assistant/mail_memory/forget_facts", dependencies=[Depends(_native_only)])
async def forget_facts(body: Nothing) -> dict:
    """Forget everything Harbor learned from mail, and stop learning it until the
    user switches the fact pass back on. Reminder suggestions are untouched.

    Reply: ``ok`` is about the facts part; ``complete`` is False when the attachment
    text could not be erased or the background reader could not be switched off."""
    from service.memory.facts import store as facts
    import asyncio
    runner.set_facts(False)
    from service import attachment_index, attachment_store
    # The background reader first: switched off, then any read in flight stopped, THEN the
    # erase, so a read cannot land after it and the reader does not read the same files again.
    try:
        await asyncio.to_thread(attachment_index.set_enabled, False)
    except Exception:  # noqa: BLE001 — never let the switch hide the erase result
        pass
    try:
        await attachment_index.stop()
    except Exception:  # noqa: BLE001
        pass
    attachment_erased = False
    try:
        # Off the loop: it waits for any fact pass that is saving right now.
        result = await asyncio.to_thread(profile_facts.forget_all, store(), facts)
    finally:
        # "Everything Harbor learned from mail" includes the text it kept from
        # attachments it was asked to read; erase it even if the facts erase raised.
        attachment_erased = (await asyncio.to_thread(attachment_store.forget_all_result))[0]
        # Old copies of facts.db, mail_memory.db and the attachment cache that the storage
        # move archived and has not pruned yet hold the same mail-derived words.
        import functools
        from service.storage.consolidate import MAIL_ONLY_SOURCES, erase_archives, mail_facts_erase
        archived = await asyncio.to_thread(functools.partial(
            erase_archives, None, wipe=MAIL_ONLY_SOURCES, targeted=[mail_facts_erase()]))
    # The writing-style adapter was trained on sent mail and can reproduce its phrases.
    try:
        from service import personal_style
        style_erased = await personal_style.forget()
    except Exception:  # noqa: BLE001 — report it, never hide the other results
        style_erased = False
    try:
        reading_off = not await asyncio.to_thread(attachment_index.enabled)
    except Exception:  # noqa: BLE001
        reading_off = False
    await _changed()
    return {"ok": True, **result, "enabled": False,
            "attachment_text": "erased" if attachment_erased else "failed",
            "attachment_reading": "off" if reading_off else "still on",
            "writing_style": "erased" if style_erased else "failed",
            "archived_copies": archived.summary(),
            "complete": bool(attachment_erased and reading_off and style_erased and archived.ok)}


@router.post("/assistant/sync/mail_memory", dependencies=[Depends(_native_only)])
async def sync(body: dict) -> dict:
    """The app's reply to one mail_memory_read request (MailMemoryReader.swift)."""
    if not bridge.deliver(body):
        raise HTTPException(404, "No such request.")
    return {"ok": True}
