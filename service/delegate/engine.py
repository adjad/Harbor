"""The delegate: who may ask, what they asked, and the fixed reply.

Flow of one question (handle):
  1. Off (master switch, the app's switch, or no first name set): None, nothing read.
  2. The asker is the platform's user id in that workspace (store.person_key). Blocked:
     None. Unknown: a recognised question becomes an ask to the owner (rate-limited); the
     asker hears privately that the owner was asked. Nothing about the owner is shared.
  3. Approved (or allowed once): rate limits, then parse.classify (patterns), then the
     local model fallback if nothing fit, then the type's switch, then the answer.
  4. Every reply is kinds.fill(template, values built here from numbers and fixed words).
  5. Every request is logged (store.log): type and reply, never the asker's text but a
     note's.

The calendar is reached only through freebusy.busy_intervals (via avail.py), which yields
start/end numbers. Calendar changes go through actions.py, only after the owner's yes.
"""
from __future__ import annotations

import asyncio
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from service.delegate import actions, avail, freebusy, kinds as K, limits, parse, store

APP_LABEL = {"slack": "Slack", "discord": "Discord"}
ASK_RELEVANT_S = 12 * 3600
NOTES_PER_ASKER_DAY = 3
_NOW_KINDS = (K.FREE_NOW, K.STATUS_NOW, K.NOTIFY_FREE)


@dataclass(frozen=True)
class Delivery:
    """A reply that waits for the bot to post it later (an answer after the owner's yes,
    "they're free now"). Always private: an adapter that can't DM the asker drops it."""
    platform: str
    workspace_id: str
    channel_id: str
    asker_id: str
    thread_id: str
    text: str
    follow_up: str = ""


# --- clock and zone ---------------------------------------------------------------------------

def _zone_name() -> str | None:
    try:
        from service.attention.detectors import local_timezone
        return local_timezone()
    except Exception:  # noqa: BLE001
        return None


def _now() -> float:
    return _time.time()


def _hours():
    from service import user_hours
    return user_hours.working_hours()


def _quiet(moment: datetime) -> bool:
    try:
        from service import user_hours
        return user_hours.in_quiet_hours(moment)
    except Exception:  # noqa: BLE001
        return False


@dataclass
class Ctx:
    name: str
    zone: ZoneInfo
    zone_id: str
    now: float
    today: date
    hours: object
    horizon: int
    cfg: dict
    busy_fn: object = None
    extra: dict = field(default_factory=dict)

    @property
    def away_today(self) -> bool:
        return self.cfg.get("away_on") == self.today.isoformat()

    def last_day(self) -> date:
        return self.today + timedelta(days=self.horizon)


def _ctx(cfg: dict) -> Ctx | None:
    zone_id = _zone_name()
    if not zone_id:
        return None
    try:
        zone = ZoneInfo(zone_id)
    except Exception:  # noqa: BLE001
        return None
    now = _now()
    return Ctx(name=cfg["owner_name"], zone=zone, zone_id=zone_id, now=now,
               today=datetime.fromtimestamp(now, zone).date(), hours=_hours(),
               horizon=int(cfg["horizon_days"]), cfg=cfg)


# --- words built from numbers -----------------------------------------------------------------

def clock(ts: float, zone: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, zone).strftime("%-I:%M %p")


def zone_abbr(ts: float, zone: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, zone).strftime("%Z") or "local time"


def day_phrase(day: date, today: date) -> str:
    """"today", "tomorrow", "on Thursday, Dec 10": fits after a verb."""
    if day == today:
        return "today"
    if day == today + timedelta(days=1):
        return "tomorrow"
    return "on " + day.strftime("%A, %b %-d")


def day_name(day: date, today: date) -> str:
    """"Today", "Tomorrow", "Thursday, Dec 10": a sentence's subject."""
    if day == today:
        return "today"
    if day == today + timedelta(days=1):
        return "tomorrow"
    return day.strftime("%A, %b %-d")


def minutes_phrase(minutes: int) -> str:
    if minutes % 60 == 0:
        hours = minutes // 60
        return f"{hours} hour" + ("" if hours == 1 else "s")
    return f"{minutes} minutes"


def horizon_phrase(days: int) -> str:
    return {14: "the next two weeks", 7: "the next week", 1: "the next day"}.get(days, f"the next {days} days")


def ranges(windows, zone: ZoneInfo) -> str:
    parts = [f"{clock(w.start, zone)} to {clock(w.end, zone)}" for w in windows[:avail.MAX_WINDOWS]]
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def days_phrase(days: tuple[int, ...]) -> str:
    ordered = sorted(set(days))
    if not ordered:
        return "no days"
    if len(ordered) > 2 and ordered == list(range(ordered[0], ordered[-1] + 1)):
        return f"{_DAY_NAMES[ordered[0]]} to {_DAY_NAMES[ordered[-1]]}"
    names = [_DAY_NAMES[d] for d in ordered]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def kinds_phrase(cfg: dict, name: str) -> str:
    on = [line.format(name=name) for kind, line in K.KIND_LINES.items()
          if cfg["kinds"].get(kind) or (kind == K.FREE_NOW and cfg["kinds"].get(K.STATUS_NOW))]
    if not on:
        return "nothing right now"
    return on[0] if len(on) == 1 else ", ".join(on[:-1]) + " and " + on[-1]


def _say(ctx_or_name, key: str, **values) -> str:
    name = ctx_or_name.name if isinstance(ctx_or_name, Ctx) else ctx_or_name
    template = K.T[key]
    if "{name}" in template:
        values["name"] = name
    return K.fill(key, **values)


def _in_horizon(day: date, ctx: Ctx) -> bool:
    return ctx.today <= day <= ctx.last_day()


def _horizon_line(ctx: Ctx) -> str:
    return _say(ctx, "horizon", horizon=horizon_phrase(ctx.horizon))


def _without(busy_fn, start: float, end: float):
    """A busy reader with [start, end) cut out (moving a meeting over its own old time)."""
    def read(lo: float, hi: float):
        busy = (busy_fn or freebusy.busy_intervals)(lo, hi)
        if not busy.known:
            return busy
        cut = []
        for b, f in busy.intervals:
            if f <= start or b >= end:
                cut.append((b, f))
                continue
            if b < start:
                cut.append((b, start))
            if f > end:
                cut.append((end, f))
        return freebusy.Busy(True, tuple(cut))
    return read


# --- the read-only answers (run off the event loop) ------------------------------------------

def answer(parsed: parse.Parsed, ctx: Ctx) -> str:
    kind = parsed.kind
    zone, now = ctx.zone, ctx.now
    if kind in (K.FREE_NOW, K.STATUS_NOW):
        if ctx.away_today:
            return _say(ctx, "status_away")
        state, until = avail.busy_until(now, hours=ctx.hours, zone=zone, busy_fn=ctx.busy_fn)
        if state == "outside":
            return _say(ctx, "status_outside")
        if state == "unknown":
            return _say(ctx, "unknown_calendar")
        if state == "busy":
            return _say(ctx, "status_busy", time=clock(until, zone))
        if until is None:
            return _say(ctx, "status_free_rest")
        return _say(ctx, "status_free", time=clock(until, zone))
    if kind == K.AROUND_TODAY:
        if parsed.day is not None and parsed.day != ctx.today:
            return answer(parse.Parsed(K.FREE_WINDOWS, day=parsed.day), ctx)
        if ctx.away_today:
            return _say(ctx, "around_away")
        if avail.working_span(ctx.today, ctx.hours, zone) is None:
            return _say(ctx, "around_off")
        return _say(ctx, "around_yes")
    if kind == K.FREE_WINDOWS:
        day = parsed.day or ctx.today
        if not _in_horizon(day, ctx):
            return _horizon_line(ctx)
        if day == ctx.today and ctx.away_today:
            return _say(ctx, "status_away")
        if avail.working_span(day, ctx.hours, zone) is None:
            return _say(ctx, "not_working_day", day=day_phrase(day, ctx.today))
        windows = avail.free_windows(day, now=now, hours=ctx.hours, zone=zone, busy_fn=ctx.busy_fn)
        if windows is None:
            return _say(ctx, "unknown_calendar")
        if not windows:
            return _say(ctx, "windows_none", day=day_phrase(day, ctx.today))
        return _say(ctx, "windows", day=day_phrase(day, ctx.today), times=ranges(windows, zone),
                    zone=zone_abbr(windows[0].start, zone))
    if kind == K.EARLIEST:
        start_day = parsed.day or ctx.today
        if not _in_horizon(start_day, ctx):
            return _horizon_line(ctx)
        want = parsed.minutes
        day = start_day
        while day <= ctx.last_day():
            if not (day == ctx.today and ctx.away_today):
                windows = avail.free_windows(day, now=now, hours=ctx.hours, zone=zone, busy_fn=ctx.busy_fn,
                                             min_minutes=want or avail.MIN_FREE_MIN)
                if windows is None:
                    return _say(ctx, "unknown_calendar")
                if windows:
                    first = windows[0]
                    length = want or min(first.minutes, 120)
                    length = max(avail.MIN_FREE_MIN, length - length % 5)
                    return _say(ctx, "earliest", day=day_name(day, ctx.today), time=clock(first.start, zone),
                                zone=zone_abbr(first.start, zone), minutes=minutes_phrase(length))
            day += timedelta(days=1)
        return _say(ctx, "earliest_none", horizon=horizon_phrase(ctx.horizon))
    if kind == K.WORKING_HOURS:
        start, end = ctx.hours.day_span()
        base = datetime.combine(ctx.today, datetime.min.time(), zone)
        lo = (base + timedelta(minutes=start)).timestamp()
        hi = (base + timedelta(minutes=end)).timestamp()
        return _say(ctx, "hours", times=f"{clock(lo, zone)} to {clock(hi, zone)}",
                    days=days_phrase(ctx.hours.days), zone=zone_abbr(ctx.now, zone))
    if kind == K.BUSYNESS:
        if parsed.day is None and parsed.week is not None:
            days = [d for d in avail.week_days(ctx.today, parsed.week) if _in_horizon(d, ctx)]
            if not days:
                return _horizon_line(ctx)
            level = avail.load(days, now=now, hours=ctx.hours, zone=zone, busy_fn=ctx.busy_fn)
            if level is None:
                return _say(ctx, "unknown_calendar")
            return _say(ctx, "busy_week", day="this week" if parsed.week == 0 else "next week", level=level)
        day = parsed.day or ctx.today
        if not _in_horizon(day, ctx):
            return _horizon_line(ctx)
        if avail.working_span(day, ctx.hours, zone) is None:
            return _say(ctx, "not_working_day", day=day_phrase(day, ctx.today))
        if day == ctx.today and ctx.away_today:
            return _say(ctx, "status_away")
        level = avail.load([day], now=now, hours=ctx.hours, zone=zone, busy_fn=ctx.busy_fn)
        if level is None:
            return _say(ctx, "unknown_calendar")
        return _say(ctx, "busy_day", day=day_name(day, ctx.today), level=level)
    if kind == K.HELP:
        return _say(ctx, "help", kinds=kinds_phrase(ctx.cfg, ctx.name))
    return _say(ctx, "other", kinds=kinds_phrase(ctx.cfg, ctx.name))


# --- the request ------------------------------------------------------------------------------

def _log(request, kind: str, outcome: str, shared: str = "", reason: str = "", note: str = "") -> None:
    entry = {"platform": request.platform, "workspace_id": request.workspace_id,
             "asker_id": request.asker_id, "asker_name": store.clean_name(request.asker_name),
             "kind": kind, "outcome": outcome, "shared": shared, "reason": reason}
    if note:
        entry["note"] = note[:parse.NOTE_MAX]
    store.log(entry)


def _person(key: str, now: float) -> dict | None:
    person = store.load_state()["people"].get(key)
    if not isinstance(person, dict):
        return None
    if person.get("status") == "once" and float(person.get("once_until") or 0) < now:
        return None
    return person


def _end_of_day(ctx: Ctx) -> float:
    return datetime.combine(ctx.today + timedelta(days=1), datetime.min.time(), ctx.zone).timestamp()


def _notice_name(name: str) -> str:
    return store.clean_name(name, 40) or "someone"


async def handle(request) -> object | None:
    from service.delegate import DelegateReply
    cfg = store.settings()
    platform_cfg = cfg["platforms"].get(request.platform)
    if not cfg["enabled"] or not platform_cfg or not platform_cfg["enabled"] or not cfg["owner_name"]:
        return None
    key = store.person_key(request.platform, request.workspace_id, request.asker_id)
    if key is None:
        return None
    in_channel = bool(platform_cfg["in_channel"])
    if not request.private_possible and not in_channel:
        return None                      # nothing could be posted; do nothing
    ctx = await asyncio.to_thread(_ctx, cfg)
    if ctx is None:
        return None
    person = await asyncio.to_thread(_person, key, ctx.now)
    if person is not None and person.get("status") == "blocked":
        if limits.warn_once("blocked:" + key, ctx.now):
            await asyncio.to_thread(_log, request, "", "ignored", reason="blocked")
        return None

    def reply(text: str, kind: str, follow_up: str = ""):
        public = in_channel and kind in K.AVAILABILITY and person is not None
        if not public and not request.private_possible:
            return None
        return DelegateReply(text, "channel" if public else "private", follow_up)

    parsed = parse.classify(request.text, ctx.today)

    if person is None:
        return await _unknown_asker(request, key, parsed, ctx, reply)

    if not limits.allow_answer(key, ctx.now):
        if limits.warn_once(key, ctx.now):
            text = _say(ctx, "slow_down")
            await asyncio.to_thread(_log, request, parsed.kind if parsed else "", "refused", text, "too many questions")
            return reply(text, K.HELP)
        return None
    if parsed is None and cfg["model_fallback"]:
        from service.delegate import model_fallback
        parsed = await model_fallback.classify(request.text, ctx.today)
    if parsed is None:
        parsed = parse.Parsed(K.OTHER)
    kind = parsed.kind
    if kind == K.OTHER:
        text = _say(ctx, "other", kinds=kinds_phrase(cfg, ctx.name))
        await asyncio.to_thread(_log, request, kind, "refused", text, "not something Harbor answers")
        return reply(text, K.HELP)
    if kind != K.HELP and not cfg["kinds"].get(K.toggle_for(kind)):
        text = _say(ctx, "kind_off", kinds=kinds_phrase(cfg, ctx.name))
        await asyncio.to_thread(_log, request, kind, "refused", text, "turned off")
        return reply(text, K.HELP)

    if kind in K.AVAILABILITY:
        bucket = int(ctx.now // 60) if kind in _NOW_KINDS else int(ctx.now // limits.CACHE_S)
        cache_key = (key, kind, tuple(sorted(parsed.slots().items())), ctx.cfg.get("away_on"), bucket)
        text = limits.cached(cache_key, ctx.now)
        if text is None:
            text = await asyncio.to_thread(answer, parsed, ctx)
            limits.remember(cache_key, text, ctx.now)
        outcome = "answered"
        follow = ""
    else:
        text, outcome, follow = await _act(request, key, person, parsed, ctx)
    if kind != K.HELP and person.get("status") == "once" and outcome == "answered":
        await asyncio.to_thread(_consume_once, key)
    await asyncio.to_thread(_log, request, kind, outcome, text,
                            note=parsed.note if kind == K.LEAVE_NOTE and outcome == "answered" else "")
    return reply(text, kind, follow)


def _consume_once(key: str) -> None:
    with store.edit() as state:
        person = state["people"].get(key)
        if isinstance(person, dict) and person.get("status") == "once":
            state["people"].pop(key, None)


async def _unknown_asker(request, key: str, parsed, ctx: Ctx, reply):
    """Nobody shares anything with an asker the owner hasn't approved. A recognised
    question asks the owner (within the ask limits); anything else gets the fixed line.
    No model call, no calendar read."""
    if parsed is None or parsed.kind in (K.OTHER, K.HELP):
        if not limits.allow_answer("unknown:" + key, ctx.now):
            return None
        kind = parsed.kind if parsed else K.OTHER
        text = _say(ctx, "help" if kind == K.HELP else "other", kinds=kinds_phrase(ctx.cfg, ctx.name))
        await asyncio.to_thread(_log, request, kind, "refused", text, "not approved yet")
        return reply(text, K.LEAVE_NOTE)
    if not request.private_possible:
        return None
    state = await asyncio.to_thread(store.load_state)
    waiting = next((a for a in state["asks"].values() if isinstance(a, dict) and a.get("key") == key), None)
    if waiting is not None:
        if not limits.allow_answer("unknown:" + key, ctx.now):
            return None
        text = _say(ctx, "asked_already")
        await asyncio.to_thread(_log, request, parsed.kind, "waiting", text, "waiting for you")
        return reply(text, K.LEAVE_NOTE, "ask:" + waiting["id"])
    if not limits.allow_ask(key, ctx.now):
        await asyncio.to_thread(_log, request, parsed.kind, "ignored", "", "too many new people asking")
        return None
    ask_id = store.new_id()
    record = {"id": ask_id, "key": key, "platform": request.platform, "workspace_id": request.workspace_id,
              "asker_id": request.asker_id, "name": store.clean_name(request.asker_name),
              "channel_id": store.clean_name(request.channel_id, 80),
              "thread_id": store.clean_name(request.thread_id, 80),
              "kind": parsed.kind, "slots": parsed.slots(), "asked_at": ctx.now}

    def save() -> None:
        with store.edit() as s:
            s["asks"][ask_id] = record
    await asyncio.to_thread(save)
    later = _quiet(datetime.fromtimestamp(ctx.now, ctx.zone))
    app = APP_LABEL[request.platform]
    actions.notify_owner("ask:" + ask_id, f"Someone on {app} (“{_notice_name(request.asker_name)}”) "
                         "wants to ask about your free time. Answer in Settings › Apps.")
    text = _say(ctx, "asked_owner_later" if later else "asked_owner")
    await asyncio.to_thread(_log, request, parsed.kind, "asked_owner", text, "not approved yet")
    return reply(text, K.LEAVE_NOTE, "ask:" + ask_id)


# --- the types that store or change something ------------------------------------------------

def _bookings(state: dict, key: str, now: float, day: date | None, zone: ZoneInfo) -> list[dict]:
    rows = [dict(b, id=i) for i, b in state["bookings"].items()
            if isinstance(b, dict) and b.get("key") == key and float(b.get("start_ts") or 0) > now]
    if day is not None:
        rows = [b for b in rows if datetime.fromtimestamp(b["start_ts"], zone).date() == day]
    return sorted(rows, key=lambda b: b["start_ts"])


def _slot(parsed: parse.Parsed, ctx: Ctx, minutes: int, busy_fn=None):
    """(start_ts | None, problem key | None) for a requested day/time."""
    day, at = parsed.day, parsed.minute
    if day is not None and not _in_horizon(day, ctx):
        return None, "horizon"
    if day is None and at is not None:
        today_at = avail._at(ctx.today, at, ctx.zone)
        day = ctx.today if today_at > ctx.now else ctx.today + timedelta(days=1)
    if day is not None:
        days = [day]
    else:
        days = [ctx.today + timedelta(days=i) for i in range(ctx.horizon + 1)]
    if ctx.away_today:
        days = [d for d in days if d != ctx.today] or days
        if days == [ctx.today]:
            return None, "away"
    try:
        found = avail.first_slot(days, minutes, now=ctx.now, hours=ctx.hours, zone=ctx.zone,
                                 busy_fn=busy_fn or ctx.busy_fn, at_minute=at)
    except LookupError:
        return None, "unknown"
    if found is None:
        return None, "no_slot:" + (day_phrase(day, ctx.today) if day else "in " + horizon_phrase(ctx.horizon))
    start, verdict = found
    if verdict != "ok":
        return start, "not_free"
    return start, None


def _slot_problem(problem: str, ctx: Ctx, minutes: int, start: float | None) -> str:
    if problem == "horizon":
        return _horizon_line(ctx)
    if problem == "away":
        return _say(ctx, "status_away")
    if problem == "unknown":
        return _say(ctx, "unknown_calendar")
    if problem.startswith("no_slot:"):
        return _say(ctx, "meeting_no_slot", minutes=minutes_phrase(minutes), day=problem[len("no_slot:"):])
    when = datetime.fromtimestamp(start, ctx.zone)
    return _say(ctx, "meeting_not_free", day=day_phrase(when.date(), ctx.today), time=clock(start, ctx.zone))


def _still_ok_for(request_id: str, key: str):
    """Asked again right before the calendar write: the feature, the app and the request
    (or the person's auto-accept) are all still there."""
    def check() -> bool:
        cfg = store.settings()
        platform = key.split("|", 1)[0]
        if not cfg["enabled"] or not cfg["platforms"].get(platform, {}).get("enabled"):
            return False
        state = store.load_state()
        if request_id:
            return request_id in state["requests"]
        person = state["people"].get(key)
        return isinstance(person, dict) and person.get("status") == "approved" and bool(person.get("auto_accept"))
    return check


async def _act(request, key: str, person: dict, parsed: parse.Parsed, ctx: Ctx) -> tuple[str, str, str]:
    """(reply, outcome, follow_up) for notes, notify-when-free, meetings."""
    kind = parsed.kind
    app = APP_LABEL[request.platform]
    who = _notice_name(request.asker_name)
    if kind == K.LEAVE_NOTE:
        if not parsed.note:
            return _say(ctx, "note_empty"), "refused", ""
        def save() -> bool:
            with store.edit() as state:
                since = ctx.now - 86400
                mine = [n for n in state["notes"] if isinstance(n, dict) and n.get("key") == key
                        and float(n.get("ts") or 0) > since]
                if len(mine) >= NOTES_PER_ASKER_DAY:
                    return False
                state["notes"].append({"id": store.new_id(), "key": key, "platform": request.platform,
                                       "name": store.clean_name(request.asker_name), "text": parsed.note,
                                       "ts": ctx.now})
                return True
        if not await asyncio.to_thread(save):
            return _say(ctx, "note_limit"), "refused", ""
        actions.notify_owner("note:" + key + ":" + str(int(ctx.now)),
                             f"{who} on {app} left you a note. Read it in Settings › Apps.")
        return _say(ctx, "note_saved"), "answered", ""

    if kind == K.NOTIFY_FREE:
        if ctx.away_today:
            return _say(ctx, "status_away"), "answered", ""
        state_now, _until = await asyncio.to_thread(avail.busy_until, ctx.now, hours=ctx.hours, zone=ctx.zone,
                                                    busy_fn=ctx.busy_fn)
        if state_now == "unknown":
            return _say(ctx, "unknown_calendar"), "refused", ""
        if state_now == "outside":
            return _say(ctx, "notify_outside"), "answered", ""
        if state_now == "free":
            return _say(ctx, "notify_now"), "answered", ""
        span = avail.working_span(ctx.today, ctx.hours, ctx.zone)
        until = min(_end_of_day(ctx), span[1] if span else _end_of_day(ctx))

        def save_watch() -> None:
            with store.edit() as state:
                state["watches"][key] = {"platform": request.platform, "workspace_id": request.workspace_id,
                                         "asker_id": request.asker_id,
                                         "channel_id": store.clean_name(request.channel_id, 80),
                                         "thread_id": store.clean_name(request.thread_id, 80),
                                         "until": until, "created_at": ctx.now}
        await asyncio.to_thread(save_watch)
        return _say(ctx, "notify_set"), "answered", "free:" + key

    if kind == K.REQUEST_MEETING:
        minutes = parse.clamp_minutes(parsed.minutes)
        state = await asyncio.to_thread(store.load_state)
        if any(isinstance(r, dict) and r.get("key") == key for r in state["requests"].values()):
            return _say(ctx, "meeting_pending"), "refused", ""
        start, problem = await asyncio.to_thread(_slot, parsed, ctx, minutes)
        if problem:
            return _slot_problem(problem, ctx, minutes, start), "refused", ""
        when = datetime.fromtimestamp(start, ctx.zone)
        values = dict(minutes=minutes_phrase(minutes), day=day_phrase(when.date(), ctx.today),
                      time=clock(start, ctx.zone), zone=zone_abbr(start, ctx.zone))
        if person.get("status") == "approved" and person.get("auto_accept"):
            ok = await _book(key, request.platform, store.clean_name(request.asker_name), start, minutes, ctx,
                             _still_ok_for("", key))
            if ok:
                actions.notify_owner(f"booked:{key}:{int(start)}", f"{who} on {app} booked {values['minutes']} "
                                     f"{values['day']} at {values['time']} (you let them book without asking).")
                return _say(ctx, "meeting_booked", **values), "answered", ""
            actions.notify_owner(f"bookfail:{key}:{int(start)}", f"Harbor couldn't add {who}'s meeting "
                                 f"{values['day']} at {values['time']} to your calendar.")
            return _say(ctx, "meeting_failed"), "failed", ""
        request_id = store.new_id()
        record = {"id": request_id, "kind": "meeting", "key": key, "platform": request.platform,
                  "workspace_id": request.workspace_id, "asker_id": request.asker_id,
                  "name": store.clean_name(request.asker_name),
                  "channel_id": store.clean_name(request.channel_id, 80),
                  "thread_id": store.clean_name(request.thread_id, 80),
                  "start_ts": start, "minutes": minutes, "created_at": ctx.now}

        def save_request() -> None:
            with store.edit() as s:
                s["requests"][request_id] = record
        await asyncio.to_thread(save_request)
        actions.notify_owner("meet:" + request_id, f"{who} on {app} asked for {values['minutes']} "
                             f"{values['day']} at {values['time']}. Approve or decline in Settings › Apps.")
        return _say(ctx, "meeting_asked", **values), "asked_owner", "meet:" + request_id

    if kind in (K.CANCEL_MEETING, K.MOVE_MEETING):
        state = await asyncio.to_thread(store.load_state)
        mine = _bookings(state, key, ctx.now, parsed.day if kind == K.CANCEL_MEETING else None, ctx.zone)
        if not mine:
            return _say(ctx, "cancel_none"), "refused", ""
        if len(mine) > 1:
            return _say(ctx, "cancel_which"), "refused", ""
        booking = mine[0]
        old = datetime.fromtimestamp(booking["start_ts"], ctx.zone)
        old_words = dict(day=day_phrase(old.date(), ctx.today), time=clock(booking["start_ts"], ctx.zone))
        if kind == K.CANCEL_MEETING:
            result = await actions.cancel_event(booking)
            if result.get("ok") is True:
                def drop() -> None:
                    with store.edit() as s:
                        s["bookings"].pop(booking["id"], None)
                await asyncio.to_thread(drop)
                actions.notify_owner("cancel:" + booking["id"], f"{who} on {app} cancelled the meeting they "
                                     f"booked {old_words['day']} at {old_words['time']}.")
                return _say(ctx, "cancel_done", **old_words), "answered", ""
            actions.notify_owner("cancelfail:" + booking["id"], f"{who} on {app} asked to cancel the meeting "
                                 f"{old_words['day']} at {old_words['time']}, but Harbor couldn't.")
            return _say(ctx, "cancel_failed"), "failed", ""
        # move
        if parsed.day is None and parsed.minute is None:
            return _say(ctx, "move_need_time"), "refused", ""
        target = parse.Parsed(K.REQUEST_MEETING, day=parsed.day or old.date(),
                              minute=parsed.minute if parsed.minute is not None else old.hour * 60 + old.minute)
        minutes = int(booking["minutes"])
        own = _without(ctx.busy_fn, booking["start_ts"], booking["start_ts"] + minutes * 60)
        start, problem = await asyncio.to_thread(_slot, target, ctx, minutes, own)
        if problem:
            return _slot_problem(problem, ctx, minutes, start), "refused", ""
        when = datetime.fromtimestamp(start, ctx.zone)
        values = dict(day=day_phrase(when.date(), ctx.today), time=clock(start, ctx.zone),
                      zone=zone_abbr(start, ctx.zone))
        if person.get("status") == "approved" and person.get("auto_accept"):
            if await _move(booking, start):
                actions.notify_owner(f"moved:{booking['id']}:{int(start)}", f"{who} on {app} moved their meeting "
                                     f"to {values['day']} at {values['time']}.")
                return _say(ctx, "move_done", **values), "answered", ""
            return _say(ctx, "cancel_failed"), "failed", ""
        request_id = store.new_id()
        record = {"id": request_id, "kind": "move", "booking_id": booking["id"], "key": key,
                  "platform": request.platform, "workspace_id": request.workspace_id, "asker_id": request.asker_id,
                  "name": store.clean_name(request.asker_name),
                  "channel_id": store.clean_name(request.channel_id, 80),
                  "thread_id": store.clean_name(request.thread_id, 80),
                  "start_ts": start, "minutes": minutes, "created_at": ctx.now}

        def save_move() -> None:
            with store.edit() as s:
                s["requests"][request_id] = record
        await asyncio.to_thread(save_move)
        actions.notify_owner("move:" + request_id, f"{who} on {app} asked to move their meeting to "
                             f"{values['day']} at {values['time']}. Approve or decline in Settings › Apps.")
        return _say(ctx, "move_asked", **values), "asked_owner", "meet:" + request_id
    return _say(ctx, "other", kinds=kinds_phrase(ctx.cfg, ctx.name)), "refused", ""


async def _book(key: str, platform: str, name: str, start: float, minutes: int, ctx: Ctx, still_ok) -> bool:
    title = actions.event_title(name, platform)
    try:
        result = await actions.create_event(key=key, title=title, start_ts=start, minutes=minutes,
                                            zone=ctx.zone_id, still_ok=still_ok)
    except Exception:  # noqa: BLE001
        return False
    source_id = result.get("source_id") if isinstance(result, dict) else None
    if not (isinstance(result, dict) and result.get("ok") is True and isinstance(source_id, str) and source_id):
        return False

    def save() -> None:
        with store.edit() as s:
            s["bookings"][store.new_id()] = {"key": key, "source_id": source_id, "title": title,
                                            "start_ts": float(start), "minutes": int(minutes),
                                            "created_at": ctx.now}
    await asyncio.to_thread(save)
    return True


async def _move(booking: dict, start: float) -> bool:
    try:
        result = await actions.move_event(booking, start)
    except Exception:  # noqa: BLE001
        return False
    if not (isinstance(result, dict) and result.get("ok") is True):
        return False

    def save() -> None:
        with store.edit() as s:
            row = s["bookings"].get(booking["id"])
            if isinstance(row, dict):
                row["start_ts"] = float(start)
    await asyncio.to_thread(save)
    return True


# --- the owner's answers (from Settings) -------------------------------------------------------

def _queue(state: dict, record: dict, text: str, follow_up: str) -> None:
    state["outbox"].append({"platform": record["platform"], "workspace_id": record["workspace_id"],
                            "channel_id": record.get("channel_id", ""), "asker_id": record["asker_id"],
                            "thread_id": record.get("thread_id", ""), "text": text, "follow_up": follow_up,
                            "ts": _now()})


async def decide_ask(ask_id: str, decision: str) -> dict:
    """The owner's Once / Always / Never on a waiting ask."""
    if decision not in ("once", "always", "never"):
        return {"ok": False, "error": "Choose Once, Always or Never."}
    cfg = store.settings()
    ctx = await asyncio.to_thread(_ctx, cfg)
    if ctx is None:
        return {"ok": False, "error": "Harbor can't tell your time zone right now."}
    record = (await asyncio.to_thread(store.load_state))["asks"].get(ask_id)
    if not isinstance(record, dict):
        return {"ok": False, "error": "That question was already answered."}
    text = ""
    if decision != "never":
        slots = record.get("slots") or {}
        try:
            day = date.fromisoformat(slots["day"]) if slots.get("day") else None
        except (TypeError, ValueError):
            day = None
        parsed = parse.Parsed(record.get("kind") or K.OTHER, day=day, week=slots.get("week"),
                              minute=slots.get("minute"), minutes=slots.get("minutes"))
        fresh = ctx.now - float(record.get("asked_at") or 0) < ASK_RELEVANT_S and \
            (day is None or day >= ctx.today)
        if parsed.kind in _NOW_KINDS and parsed.kind != K.NOTIFY_FREE:
            fresh = fresh and ctx.now - float(record.get("asked_at") or 0) < 2 * 3600
        if fresh and parsed.kind in K.AVAILABILITY and cfg["kinds"].get(K.toggle_for(parsed.kind), True) \
                and cfg["enabled"]:
            text = await asyncio.to_thread(answer, parsed, ctx)
        else:
            text = _say(ctx, "approved_now")

    def apply() -> None:
        with store.edit() as state:
            if state["asks"].pop(ask_id, None) is None:
                return
            key = record["key"]
            if decision == "never":
                state["people"][key] = {"platform": record["platform"], "workspace_id": record["workspace_id"],
                                        "asker_id": record["asker_id"], "name": record.get("name", ""),
                                        "status": "blocked", "auto_accept": False, "added_at": ctx.now}
                return
            if decision == "always":
                state["people"][key] = {"platform": record["platform"], "workspace_id": record["workspace_id"],
                                        "asker_id": record["asker_id"], "name": record.get("name", ""),
                                        "status": "approved", "auto_accept": False, "added_at": ctx.now}
            elif text == _say(ctx, "approved_now"):
                # Once, and the question went stale: the one answer is still theirs today.
                state["people"][key] = {"platform": record["platform"], "workspace_id": record["workspace_id"],
                                        "asker_id": record["asker_id"], "name": record.get("name", ""),
                                        "status": "once", "once_until": _end_of_day(ctx),
                                        "auto_accept": False, "added_at": ctx.now}
            _queue(state, record, text, "ask:" + ask_id)
    await asyncio.to_thread(apply)
    store.log({"platform": record["platform"], "workspace_id": record["workspace_id"],
               "asker_id": record["asker_id"], "asker_name": record.get("name", ""),
               "kind": record.get("kind", ""), "outcome": "owner_" + decision, "shared": text, "reason": ""})
    return {"ok": True}


async def decide_request(request_id: str, decision: str) -> dict:
    """The owner's Approve / Decline on a meeting (or move) request."""
    if decision not in ("approve", "decline"):
        return {"ok": False, "error": "Choose Approve or Decline."}
    cfg = store.settings()
    ctx = await asyncio.to_thread(_ctx, cfg)
    if ctx is None:
        return {"ok": False, "error": "Harbor can't tell your time zone right now."}
    state = await asyncio.to_thread(store.load_state)
    record = state["requests"].get(request_id)
    if not isinstance(record, dict):
        return {"ok": False, "error": "That request was already answered."}
    start, minutes = float(record["start_ts"]), int(record["minutes"])
    when = datetime.fromtimestamp(start, ctx.zone)
    values = dict(day=day_phrase(when.date(), ctx.today), time=clock(start, ctx.zone))
    if decision == "decline":
        text = _say(ctx, "meeting_declined", **values)

        def drop() -> None:
            with store.edit() as s:
                if s["requests"].pop(request_id, None) is not None:
                    _queue(s, record, text, "meet:" + request_id)
        await asyncio.to_thread(drop)
        store.log({"platform": record["platform"], "workspace_id": record["workspace_id"],
                   "asker_id": record["asker_id"], "asker_name": record.get("name", ""),
                   "kind": K.REQUEST_MEETING, "outcome": "owner_declined", "shared": text, "reason": ""})
        return {"ok": True}
    if start <= ctx.now:
        return {"ok": False, "error": "That time has passed. Decline it instead."}
    busy_fn = ctx.busy_fn
    booking = None
    if record.get("kind") == "move":
        booking = state["bookings"].get(record.get("booking_id"))
        if not isinstance(booking, dict):
            return {"ok": False, "error": "That meeting isn't on your calendar any more."}
        booking = dict(booking, id=record["booking_id"])
        busy_fn = _without(busy_fn, booking["start_ts"], booking["start_ts"] + int(booking["minutes"]) * 60)
    check = parse.Parsed(K.REQUEST_MEETING, day=when.date(), minute=when.hour * 60 + when.minute)
    _start, problem = await asyncio.to_thread(_slot, check, ctx, minutes, busy_fn)
    if problem == "unknown":
        return {"ok": False, "error": "Harbor can't read your calendar right now."}
    if problem:
        return {"ok": False, "error": "That time isn't free any more. Decline it, or free the time first."}
    values["minutes"] = minutes_phrase(minutes)
    values["zone"] = zone_abbr(start, ctx.zone)
    if booking is not None:
        if not await _move(booking, start):
            return {"ok": False, "error": "Harbor couldn't move it. Try again from your calendar."}
        text = _say(ctx, "move_done", day=values["day"], time=values["time"], zone=values["zone"])
    else:
        if not await _book(record["key"], record["platform"], record.get("name", ""), start, minutes, ctx,
                           _still_ok_for(request_id, record["key"])):
            return {"ok": False, "error": "Harbor couldn't add it to your calendar. Try again in a moment."}
        text = _say(ctx, "meeting_accepted", **values)

    def done() -> None:
        with store.edit() as s:
            s["requests"].pop(request_id, None)
            _queue(s, record, text, "meet:" + request_id)
    await asyncio.to_thread(done)
    store.log({"platform": record["platform"], "workspace_id": record["workspace_id"],
               "asker_id": record["asker_id"], "asker_name": record.get("name", ""),
               "kind": K.MOVE_MEETING if booking is not None else K.REQUEST_MEETING,
               "outcome": "owner_approved", "shared": text, "reason": ""})
    return {"ok": True}


# --- what waits for the bot to post ----------------------------------------------------------

def _drain_sync(platform: str) -> list[Delivery]:
    cfg = store.settings()
    on = cfg["enabled"] and cfg["platforms"].get(platform, {}).get("enabled") and cfg["owner_name"]
    ctx = _ctx(cfg) if on else None
    out: list[Delivery] = []
    with store.edit() as state:
        keep = []
        for row in state["outbox"]:
            if not isinstance(row, dict) or row.get("platform") != platform:
                keep.append(row)
                continue
            if on:
                out.append(Delivery(platform, row["workspace_id"], row.get("channel_id", ""), row["asker_id"],
                                    row.get("thread_id", ""), row["text"], row.get("follow_up", "")))
        state["outbox"] = keep
        for key, watch in list(state["watches"].items()):
            if not isinstance(watch, dict) or watch.get("platform") != platform:
                continue
            if not on or ctx is None or float(watch.get("until") or 0) <= (ctx.now if ctx else _now()):
                state["watches"].pop(key, None)
                continue
            if ctx.away_today:
                state["watches"].pop(key, None)
                continue
            status, _until = avail.busy_until(ctx.now, hours=ctx.hours, zone=ctx.zone, busy_fn=ctx.busy_fn)
            if status == "free":
                state["watches"].pop(key, None)
                out.append(Delivery(platform, watch["workspace_id"], watch.get("channel_id", ""), watch["asker_id"],
                                    watch.get("thread_id", ""), _say(ctx, "notify_later_free"), "free:" + key))
            elif status == "outside":
                state["watches"].pop(key, None)
    for d in out:
        store.log({"platform": platform, "workspace_id": d.workspace_id, "asker_id": d.asker_id, "asker_name": "",
                   "kind": "delivery", "outcome": "answered", "shared": d.text, "reason": ""})
    return out


async def drain(platform: str) -> list[Delivery]:
    """Replies waiting for `platform`'s bot, removed as they are returned. Post each one
    privately to the asker (a DM); one that can't be posted privately is dropped. Call it
    every minute or so. Empty while the feature is off (and anything waiting is dropped)."""
    try:
        return await asyncio.to_thread(_drain_sync, platform)
    except Exception:  # noqa: BLE001 - never raises
        return []
