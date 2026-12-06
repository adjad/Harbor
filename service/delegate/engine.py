"""The delegate: who may ask, what they asked, and the fixed reply.

Flow of one question (handle):
  1. Off (master switch, the app's switch, or no first name set): None, nothing read.
     A damaged state.json: None for everyone (fail closed; the card shows the problem).
  2. The asker is the platform's user id in that scope (store.person_key: the Slack
     workspace, the Discord server, or "dm" for a Discord direct message, approved on its
     own). Blocked: None, always, including anything queued for later.
  3. Not allowed yet: one fixed sentence (kinds.T["stranger"]), the same in every state,
     the first time only, then silence until the owner allows them. A recognised question
     also puts a row in the owner's card (within persisted daily limits); the asker isn't
     told whether it did. No calendar read, no model call, its own small rate budget.
  4. Allowed (always, or once and not used yet): rate limits, then parse.classify (patterns),
     then the local model fallback (off by default) if nothing fit, then the type's switch,
     then the answer. "Once" is used up by the first question handled, whatever its type.
  5. Every reply is kinds.fill(template, values built here from numbers and fixed words).
  6. Every request is logged (store.log): type and reply, never the asker's text but a
     note's.

The calendar is reached only through freebusy.busy_intervals (via avail.py), which yields
start/end numbers; the delegate's own bookings and pending requests count as busy too.
Calendar changes go through actions.py, only after the owner's yes (or the owner's
auto-accept for that one person). Requests that act are recognised only in the strict form of
parse.acting(); cancel and move also wait for the asker's exact confirm word (_confirm). One
lock covers the free-time check and the saved request or slot hold; the native calendar call
runs after it is released, with the slot held until it succeeds or fails.
Later replies wait in state.json and drain() checks again, when it hands each one out,
that the feature, the app, the question type and the person are all still allowed.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from service.delegate import actions, avail, freebusy, kinds as K, limits, parse, store

APP_LABEL = {"slack": "Slack", "discord": "Discord"}
ASK_RELEVANT_S = 12 * 3600
NOTES_PER_ASKER_DAY = 3
# Meetings: per person, at most this many waiting or booked ahead, and this many new a day;
# for everyone together, at most this many waiting and this many new a day.
MEETINGS_OUTSTANDING_PER_PERSON = 2
MEETINGS_PER_PERSON_DAY = 2
MEETINGS_PENDING_TOTAL = 10
MEETINGS_TOTAL_DAY = 10
# New people asking the owner, persisted per day; and per hour, in memory.
ASKS_PER_PERSON_DAY = 1
ASKS_TOTAL_DAY = 30
ASKS_SCOPE_DAY = 10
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
    return store.clock()


def _hours():
    from service import user_hours
    return user_hours.working_hours()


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
    ctx = Ctx(name=cfg["owner_name"], zone=zone, zone_id=zone_id, now=now,
              today=datetime.fromtimestamp(now, zone).date(), hours=_hours(),
              horizon=int(cfg["horizon_days"]), cfg=cfg)
    ctx.busy_fn = busy_reader(ctx.now)
    return ctx


def _live_hold(hold, now: float) -> bool:
    """A hold counts only while its calendar call can still be running; one left by a crash
    stops counting after store.HOLD_TTL_S, even before a write prunes it."""
    return isinstance(hold, dict) and 0 <= now - float(hold.get("created_at") or 0) < store.HOLD_TTL_S


def _held(state: dict | None, *, now: float | None = None, skip_request: str = "",
          skip_booking: str = "") -> list[tuple[float, float]]:
    """The delegate's own bookings and waiting requests, as busy time (so two people can't
    be given, or book, the same slot before the calendar copy shows the first)."""
    if state is None:
        return []
    out = []
    for i, b in state["bookings"].items():
        if isinstance(b, dict) and i != skip_booking:
            out.append((float(b["start_ts"]), float(b["start_ts"]) + int(b["minutes"]) * 60))
    for i, r in state["requests"].items():
        if isinstance(r, dict) and i != skip_request:
            out.append((float(r["start_ts"]), float(r["start_ts"]) + int(r["minutes"]) * 60))
    now = store.clock() if now is None else now
    for h in state.get("holds", {}).values():
        if _live_hold(h, now):
            out.append((float(h["start_ts"]), float(h["start_ts"]) + int(h["minutes"]) * 60))
    return out


def busy_reader(now: float, state: dict | None = None, **skip):
    """freebusy.busy_intervals at `now`, plus the delegate's own bookings and requests
    (read from `state`, or from disk when None)."""
    def read(lo: float, hi: float):
        busy = freebusy.busy_intervals(lo, hi, now=now)
        if not busy.known:
            return busy
        try:
            held = _held(store.load_state() if state is None else state, now=now, **skip)
        except store.StateDamaged:
            return freebusy.Busy(False)
        extra = [(max(b, lo), min(f, hi)) for b, f in held if f > lo and b < hi]
        return freebusy.Busy(True, freebusy.merge(list(busy.intervals) + extra))
    return read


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


def ask_day_phrase(day: date, today: date) -> str:
    """"today", "tomorrow", "on Dec 14": a day the asker can say back in the booking form
    (parse.acting takes one day and no comma)."""
    if day in (today, today + timedelta(days=1)):
        return day_phrase(day, today)
    return "on " + day.strftime("%b %-d")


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
        busy = busy_fn(lo, hi)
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
        span = avail.working_span(day, ctx.hours, zone)
        if span is None:
            return _say(ctx, "not_working_day", day=day_phrase(day, ctx.today))
        if parsed.minute is not None:
            # A time asked about directly ("is 2pm Friday ok", "free for lunch"): free or busy then.
            at = avail._at(day, parsed.minute, zone)
            if at > now:
                words = dict(day=day_phrase(day, ctx.today), time=clock(at, zone), zone=zone_abbr(at, zone))
                if not span[0] <= at < span[1]:
                    return _say(ctx, "at_outside", **words)
                try:
                    found = avail.first_slot([day], parsed.minutes or avail.MIN_FREE_MIN, now=now, hours=ctx.hours,
                                             zone=zone, busy_fn=ctx.busy_fn, at_minute=parsed.minute)
                except LookupError:
                    return _say(ctx, "unknown_calendar")
                return _say(ctx, "at_free" if found and found[1] == "ok" else "at_busy", **words)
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


# --- who is asking ------------------------------------------------------------------------------

def _log(request, scope: str, kind: str, outcome: str, shared: str = "", reason: str = "",
         note: str = "") -> None:
    entry = {"platform": request.platform, "workspace_id": scope,
             "asker_id": request.asker_id, "asker_name": store.clean_name(request.asker_name),
             "kind": kind, "outcome": outcome, "shared": shared, "reason": reason}
    if note:
        entry["note"] = note[:parse.NOTE_MAX]
    store.log(entry)


def _status(state: dict, key: str, now: float) -> str | None:
    """approved | blocked | once (not used yet) | once_used | None (not allowed)."""
    person = state["people"].get(key)
    if not isinstance(person, dict):
        return None
    status = person.get("status")
    if status == "once":
        if float(person.get("once_until") or 0) < now:
            return None
        return "once_used" if person.get("used") else "once"
    return status if status in ("approved", "blocked") else None


def _end_of_day(ctx: Ctx) -> float:
    return datetime.combine(ctx.today + timedelta(days=1), datetime.min.time(), ctx.zone).timestamp()


def shown_name(name: str, limit: int = 32) -> str:
    """A display name as the owner sees it in a notification or a calendar: letters, digits,
    spaces and . ' - only, short. Always shown quoted, after fixed words. Never an identity."""
    kept = "".join(ch for ch in str(name or "") if ch.isalnum() or ch in " .'-")
    return " ".join(kept.split())[:limit].strip()


def scope_label(platform: str, scope: str) -> str:
    """"workspace “Example Team” (T1)", "server 123", or "direct messages"."""
    if scope == store.DM_SCOPE:
        return "direct messages"
    noun = "workspace" if platform == "slack" else "server"
    label = ""
    try:
        from service.platforms import selection
        label = next((c.group_label for c in selection.discovered(platform)
                      if c.group_id == scope and c.group_label), "")
    except Exception:  # noqa: BLE001 - the id alone is enough
        label = ""
    from service.platforms.names import clean_name
    label = clean_name(label, 40)
    return f"{noun} “{label}” ({scope})" if label else f"{noun} {scope}"


# A display name in a notification is anyone's text: short, and marked as not verified.
NOTICE_NAME_MAX = 20


def who_line(platform: str, scope: str, asker_id: str, name: str) -> str:
    """Fixed words first, then the stable id and where, then the display name quoted as data,
    cut short and marked as not verified (the asker chose it)."""
    shown = shown_name(name, NOTICE_NAME_MAX)
    return (f"{APP_LABEL.get(platform, platform)} user {asker_id} in {scope_label(platform, scope)}"
            + (f" (shown as “{shown}”, not verified)" if shown else ""))


# --- one question -------------------------------------------------------------------------------

async def handle(request) -> object | None:
    from service.delegate import DelegateReply
    cfg = store.settings()
    platform_cfg = cfg["platforms"].get(request.platform)
    if not cfg["enabled"] or not platform_cfg or not platform_cfg["enabled"] or not cfg["owner_name"]:
        return None
    scope = store.scope_of(request.platform, request.workspace_id)
    key = store.person_key(request.platform, request.workspace_id, request.asker_id)
    if key is None:
        return None
    in_channel = bool(platform_cfg["in_channel"])
    if not request.private_possible and not in_channel:
        return None                      # nothing could be posted; do nothing
    ctx = await asyncio.to_thread(_ctx, cfg)
    if ctx is None:
        return None
    try:
        state = await asyncio.to_thread(store.load_state)
    except store.StateDamaged:
        return None                      # fail closed: the card shows the problem
    status = _status(state, key, ctx.now)
    if status in (None, "once_used", "blocked"):
        # Blocked (in advance, or Never) looks exactly like anyone not allowed yet: the one
        # sentence if they were never told, then silence. Only no row reaches the owner.
        return await _stranger(request, key, scope, ctx, state, blocked=status == "blocked")

    def reply(text: str, kind: str, follow_up: str = ""):
        public = in_channel and kind in K.AVAILABILITY
        if not public and not request.private_possible:
            return None
        return DelegateReply(text, "channel" if public else "private", follow_up)

    parsed = parse.classify(request.text, ctx.today)
    if not limits.allow_answer(key, ctx.now):
        if limits.warn_once(key, ctx.now):
            text = _say(ctx, "slow_down")
            await asyncio.to_thread(_log, request, scope, parsed.kind if parsed else "", "refused", text,
                                    "too many questions")
            return reply(text, K.HELP)
        return None
    if not request.private_possible and parsed is not None and _private_only(parsed.kind, cfg):
        # Its reply can only go privately, and nothing can be posted privately here: do
        # nothing (no note, watch, meeting or request, and a once grant stays unused).
        await asyncio.to_thread(_log, request, scope, parsed.kind, "ignored", "", "no private reply here")
        return None
    if key in state["confirms"] and request.private_possible:
        done = await _confirm(request, key, scope, ctx)
        if done is not None:
            text, outcome, done_kind = done
            await asyncio.to_thread(_log, request, scope, done_kind, outcome, text)
            return reply(text, done_kind)
    if status == "once":
        # Used up by this question, whatever it is (an answer, a note, a meeting, a cancel).
        try:
            await asyncio.to_thread(_use_once, key)
        except store.StateDamaged:
            return None
    if parsed is None and cfg["model_fallback"]:
        from service.delegate import model_fallback
        parsed = await model_fallback.classify(request.text, ctx.today)
    if parsed is None:
        parsed = parse.Parsed(K.OTHER)
    kind = parsed.kind
    if kind == K.OTHER:
        text = _say(ctx, "other", kinds=kinds_phrase(cfg, ctx.name))
        await asyncio.to_thread(_log, request, scope, kind, "refused", text, "not something Harbor answers")
        return reply(text, K.HELP)
    if kind == K.MEETING_HOW and (cfg["kinds"].get(K.REQUEST_MEETING) or cfg["kinds"].get(K.CANCEL_MEETING)):
        text = _say(ctx, "meeting_how")
        await asyncio.to_thread(_log, request, scope, kind, "refused", text, "not the request form")
        return reply(text, kind)
    if kind != K.HELP and not cfg["kinds"].get(K.toggle_for(kind)):
        text = _say(ctx, "kind_off", kinds=kinds_phrase(cfg, ctx.name))
        await asyncio.to_thread(_log, request, scope, kind, "refused", text, "turned off")
        return reply(text, K.HELP)

    if kind in K.AVAILABILITY:
        bucket = int(ctx.now // 60) if kind in _NOW_KINDS else int(ctx.now // limits.CACHE_S)
        cache_key = (key, kind, tuple(sorted(parsed.slots().items())), ctx.cfg.get("away_on"), bucket)
        text = limits.cached(cache_key, ctx.now)
        if text is None:
            text = await asyncio.to_thread(answer, parsed, ctx)
            limits.remember(cache_key, text, ctx.now)
        outcome, follow = "answered", ""
    else:
        try:
            text, outcome, follow = await _act(request, key, scope, state["people"][key], parsed, ctx)
        except store.StateDamaged:
            return None
    await asyncio.to_thread(_log, request, scope, kind, outcome, text,
                            note=parsed.note if kind == K.LEAVE_NOTE and outcome == "answered" else "")
    return reply(text, kind, follow)


def _private_only(kind: str, cfg: dict) -> bool:
    """True for a type that would be acted on (its switch is on) and whose reply is always
    private: a note, notify-when-free, a meeting, a cancel or move, or how to ask for one.
    The model fallback never returns one of these, so the fixed patterns decide it."""
    if kind in K.AVAILABILITY or kind not in K.ALL:
        return False
    if kind == K.MEETING_HOW:
        return bool(cfg["kinds"].get(K.REQUEST_MEETING) or cfg["kinds"].get(K.CANCEL_MEETING))
    return bool(cfg["kinds"].get(K.toggle_for(kind)))


def _use_once(key: str) -> None:
    with store.edit() as state:
        person = state["people"].get(key)
        if isinstance(person, dict) and person.get("status") == "once":
            person["used"] = True


async def _stranger(request, key: str, scope: str, ctx: Ctx, state: dict, *, blocked: bool = False):
    """Someone the owner hasn't allowed (or has blocked). They get kinds.T["stranger"] once
    (no name, no list, identical whatever they asked, whatever is on, quiet hours or not,
    asked or not, blocked or not) and then nothing.

    - Someone already told, or already waiting for the owner, gets silence at once: no pool,
      no write, a throttled log line.
    - A first contact uses the pools (limits.allow_first_contact: per workspace or server,
      and for everyone). Inside them they are told. Past them they aren't told yet (they will
      be on a later first contact), but a recognised question is still recorded for the owner
      (quietly, under the same persisted daily caps) so nobody is lost without a trace.
    - A recognised question from someone not blocked puts a row in the owner's card, within
      the persisted daily caps (per person, per workspace or server, in all); the owner is
      notified per row at most GLOBAL_ASKS an hour, past that once an hour in summary.
    No calendar read, no model call, and a budget of its own (limits)."""
    from service.delegate import DelegateReply
    if not limits.allow_stranger(key, ctx.now):
        return None
    waiting = any(isinstance(a, dict) and a.get("key") == key for a in state["asks"].values())
    if key in state["told"] or (waiting and not request.private_possible):
        if limits.warn_once("quiet:" + key, ctx.now):
            await asyncio.to_thread(_log, request, scope, "", "ignored", "", "blocked" if blocked else "not allowed yet")
        return None
    pool = limits.allow_first_contact(scope, ctx.now)
    parsed = None if blocked else parse.classify(request.text, ctx.today)
    recognised = parsed is not None and parsed.kind not in (K.OTHER, K.HELP)
    today = ctx.today.isoformat()

    def apply() -> tuple[str, bool]:
        with store.edit() as fresh:
            asked = ""
            if recognised and not any(isinstance(a, dict) and a.get("key") == key for a in fresh["asks"].values()):
                counters = store.day_counters(fresh, today)
                by_scope = counters.setdefault("asks_scope", {})
                if not isinstance(by_scope, dict):
                    by_scope = counters["asks_scope"] = {}
                if (counters["asks_by"].get(key, 0) < ASKS_PER_PERSON_DAY and counters["asks"] < ASKS_TOTAL_DAY
                        and by_scope.get(scope, 0) < ASKS_SCOPE_DAY):
                    asked = store.new_id()
                    counters["asks"] += 1
                    counters["asks_by"][key] = counters["asks_by"].get(key, 0) + 1
                    by_scope[scope] = by_scope.get(scope, 0) + 1
                    fresh["asks"][asked] = {
                        "id": asked, "key": key, "platform": request.platform, "workspace_id": scope,
                        "raw_workspace_id": store.clean_name(request.workspace_id, 80),
                        "asker_id": request.asker_id, "name": store.clean_name(request.asker_name),
                        "channel_id": store.clean_name(request.channel_id, 80),
                        "thread_id": store.clean_name(request.thread_id, 80),
                        "kind": parsed.kind, "slots": parsed.slots(), "asked_at": ctx.now, "quiet": not pool}
            tell = pool and request.private_possible and key not in fresh["told"]
            if tell:
                fresh["told"][key] = ctx.now
            return asked, tell
    try:
        asked, tell = await asyncio.to_thread(apply)
    except store.StateDamaged:
        return None
    if asked and pool and limits.allow_ask_hour(ctx.now):
        actions.notify_owner("ask:" + asked, f"Someone new asked Harbor's bot: "
                             f"{who_line(request.platform, scope, request.asker_id, request.asker_name)}. "
                             "Allow or ignore them in Settings › Apps.")
    elif asked:
        actions.notify_owner(f"asks:{int(ctx.now // 3600)}", "Several new people asked Harbor's bot this "
                             "hour. They're listed in Settings › Apps.")
    text = K.fill("stranger") if tell else ""
    outcome = "asked_owner" if asked else "ignored"
    reason = "blocked" if blocked else ("not allowed yet" if pool else "too many new people")
    await asyncio.to_thread(_log, request, scope, parsed.kind if parsed else "", outcome, text, reason)
    return DelegateReply(text, "private") if tell else None


# --- the types that store or change something ------------------------------------------------

_book_locks: dict[int, asyncio.Lock] = {}


def _book_lock() -> asyncio.Lock:
    """One lock (per event loop) from the free-time check to the saved booking or request."""
    loop = asyncio.get_running_loop()
    lock = _book_locks.get(id(loop))
    if lock is None:
        _book_locks.clear()
        lock = _book_locks[id(loop)] = asyncio.Lock()
    return lock


def _bookings(state: dict, key: str, now: float, day: date | None, zone: ZoneInfo) -> list[dict]:
    rows = [dict(b, id=i) for i, b in state["bookings"].items()
            if isinstance(b, dict) and b.get("key") == key and float(b.get("start_ts") or 0) > now]
    if day is not None:
        rows = [b for b in rows if datetime.fromtimestamp(b["start_ts"], zone).date() == day]
    return sorted(rows, key=lambda b: b["start_ts"])


def _local_minute(ts: float, zone: ZoneInfo) -> int:
    when = datetime.fromtimestamp(ts, zone)
    return when.hour * 60 + when.minute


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


def _meeting_cap(state: dict, key: str, ctx: Ctx) -> bool:
    """True when this person (or everyone) may not ask for another meeting now."""
    counters = store.day_counters(state, ctx.today.isoformat())
    outstanding = sum(1 for r in state["requests"].values() if isinstance(r, dict) and r.get("key") == key
                      and r.get("kind") == "meeting")
    outstanding += sum(1 for b in state["bookings"].values() if isinstance(b, dict) and b.get("key") == key
                       and float(b.get("start_ts") or 0) > ctx.now)
    outstanding += sum(1 for h in state["holds"].values() if _live_hold(h, ctx.now) and h.get("key") == key)
    return (outstanding >= MEETINGS_OUTSTANDING_PER_PERSON
            or counters["meetings_by"].get(key, 0) >= MEETINGS_PER_PERSON_DAY
            or len(state["requests"]) >= MEETINGS_PENDING_TOTAL
            or counters["meetings"] >= MEETINGS_TOTAL_DAY)


def _count_meeting(state: dict, key: str, ctx: Ctx) -> None:
    counters = store.day_counters(state, ctx.today.isoformat())
    counters["meetings"] += 1
    counters["meetings_by"][key] = counters["meetings_by"].get(key, 0) + 1


def _still_ok_for(request_id: str, key: str):
    """Asked again right before the calendar write: the feature, the app, the type and the
    request (or the person's auto-accept) are all still there."""
    def check() -> bool:
        cfg = store.settings()
        platform = key.split("|", 1)[0]
        if not cfg["enabled"] or not cfg["platforms"].get(platform, {}).get("enabled"):
            return False
        try:
            state = store.load_state()
        except store.StateDamaged:
            return False
        person = state["people"].get(key)
        if not isinstance(person, dict) or person.get("status") == "blocked":
            return False
        if request_id:
            return request_id in state["requests"] and bool(cfg["kinds"].get(K.REQUEST_MEETING))
        return person.get("status") == "approved" and bool(person.get("auto_accept")) \
            and bool(cfg["kinds"].get(K.REQUEST_MEETING))
    return check


def _record(request, key: str, scope: str, **extra) -> dict:
    return {"key": key, "platform": request.platform, "workspace_id": scope,
            "raw_workspace_id": store.clean_name(request.workspace_id, 80), "asker_id": request.asker_id,
            "name": store.clean_name(request.asker_name),
            "channel_id": store.clean_name(request.channel_id, 80),
            "thread_id": store.clean_name(request.thread_id, 80), **extra}


async def _act(request, key: str, scope: str, person: dict, parsed: parse.Parsed,
               ctx: Ctx) -> tuple[str, str, str]:
    """(reply, outcome, follow_up) for notes, notify-when-free, meetings."""
    kind = parsed.kind
    who = who_line(request.platform, scope, request.asker_id, request.asker_name)
    auto = person.get("status") == "approved" and bool(person.get("auto_accept"))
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
                                       "workspace_id": scope, "asker_id": request.asker_id,
                                       "name": store.clean_name(request.asker_name), "text": parsed.note,
                                       "ts": ctx.now})
                return True
        if not await asyncio.to_thread(save):
            return _say(ctx, "note_limit"), "refused", ""
        actions.notify_owner("note:" + key + ":" + str(int(ctx.now)),
                             f"A note for you from {who}. Read it in Settings › Apps.")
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
                state["watches"][key] = _record(request, key, scope, until=until, created_at=ctx.now)
        await asyncio.to_thread(save_watch)
        return _say(ctx, "notify_set"), "answered", "free:" + key

    if kind == K.REQUEST_MEETING:
        minutes = parse.clamp_minutes(parsed.minutes)
        if parsed.minute is None:
            if parsed.day is None:
                return _say(ctx, "meeting_need_time"), "refused", ""
            # A day but no time: propose one back. Never booked, never asked of the owner.
            start, problem = await asyncio.to_thread(_slot, parsed, ctx, minutes)
            if problem:
                return _slot_problem(problem, ctx, minutes, start), "refused", ""
            when = datetime.fromtimestamp(start, ctx.zone)
            return _say(ctx, "meeting_propose", day=day_phrase(when.date(), ctx.today),
                        ask_day=ask_day_phrase(when.date(), ctx.today), time=clock(start, ctx.zone),
                        zone=zone_abbr(start, ctx.zone), minutes=minutes_phrase(minutes)), "answered", ""
        async with _book_lock():
            state = await asyncio.to_thread(store.load_state)
            if _meeting_cap(state, key, ctx):
                return _say(ctx, "meeting_limit"), "refused", ""
            busy = busy_reader(ctx.now, state)
            start, problem = await asyncio.to_thread(_slot, parsed, ctx, minutes, busy)
            if problem:
                return _slot_problem(problem, ctx, minutes, start), "refused", ""
            when = datetime.fromtimestamp(start, ctx.zone)
            values = dict(minutes=minutes_phrase(minutes), day=day_phrase(when.date(), ctx.today),
                          time=clock(start, ctx.zone), zone=zone_abbr(start, ctx.zone))
            if auto:
                hold_id = store.new_id()
                await asyncio.to_thread(_reserve, hold_id, key, start, minutes, ctx, True)
            else:
                # Saved in the same locked block as the cap and free-time checks above.
                request_id = store.new_id()
                record = _record(request, key, scope, id=request_id, kind="meeting", start_ts=start,
                                 minutes=minutes, created_at=ctx.now)

                def save_request() -> None:
                    with store.edit() as s:
                        s["requests"][request_id] = record
                        _count_meeting(s, key, ctx)
                await asyncio.to_thread(save_request)
        if auto:
            # The lock is released: the slot is held while the calendar call runs (up to 45 s),
            # so the owner's Approve never waits behind it.
            ok = await _book(key, request.platform, request.asker_id, start, minutes, ctx,
                             _still_ok_for("", key), hold_id=hold_id)
            if ok:
                actions.notify_owner(f"booked:{key}:{int(start)}", f"Booked without asking you: "
                                     f"{values['minutes']} {values['day']} at {values['time']} for {who}.")
                return _say(ctx, "meeting_booked", **values), "answered", ""
            actions.notify_owner(f"bookfail:{key}:{int(start)}", f"Harbor couldn't add a meeting "
                                 f"{values['day']} at {values['time']} to your calendar for {who}.")
            return _say(ctx, "meeting_failed"), "failed", ""
        actions.notify_owner("meet:" + request_id, f"Meeting request: {values['minutes']} {values['day']} at "
                             f"{values['time']}, from {who}. Approve or decline in Settings › Apps.")
        return _say(ctx, "meeting_asked", **values), "asked_owner", "meet:" + request_id

    if kind in (K.CANCEL_MEETING, K.MOVE_MEETING):
        state = await asyncio.to_thread(store.load_state)
        mine = _bookings(state, key, ctx.now, parsed.day if kind == K.CANCEL_MEETING else None, ctx.zone)
        if not mine:
            return _say(ctx, "cancel_none"), "refused", ""
        if len(mine) > 1 and kind == K.CANCEL_MEETING and parsed.minute is not None:
            # Two on one day: the time says which.
            mine = [b for b in mine if _local_minute(b["start_ts"], ctx.zone) == parsed.minute] or mine
        if len(mine) > 1:
            # A move's day and time are where it goes, so they can't say which one.
            return _say(ctx, "cancel_which" if kind == K.CANCEL_MEETING else "move_which"), "refused", ""
        booking = mine[0]
        old = datetime.fromtimestamp(booking["start_ts"], ctx.zone)
        old_words = dict(day=day_phrase(old.date(), ctx.today), time=clock(booking["start_ts"], ctx.zone))
        if kind == K.CANCEL_MEETING:
            # Never from one message: say what would be cancelled (its time only) and wait for
            # the same asker's exact "yes cancel" (_confirm).
            await asyncio.to_thread(_ask_confirm, key, {"action": "cancel", "booking_id": booking["id"],
                                                        "start_ts": float(booking["start_ts"])}, ctx)
            return _say(ctx, "cancel_confirm", **old_words), "asked_confirm", ""
        if parsed.day is None and parsed.minute is None:
            return _say(ctx, "move_need_time"), "refused", ""
        target = parse.Parsed(K.REQUEST_MEETING, day=parsed.day or old.date(),
                              minute=parsed.minute if parsed.minute is not None else old.hour * 60 + old.minute)
        minutes = int(booking["minutes"])
        async with _book_lock():
            state = await asyncio.to_thread(store.load_state)
            if len(state["requests"]) >= MEETINGS_PENDING_TOTAL or any(
                    isinstance(r, dict) and r.get("key") == key and r.get("kind") == "move"
                    for r in state["requests"].values()):
                return _say(ctx, "meeting_limit"), "refused", ""
            old_end = booking["start_ts"] + minutes * 60
            busy = _without(busy_reader(ctx.now, state, skip_booking=booking["id"]), booking["start_ts"], old_end)
            start, problem = await asyncio.to_thread(_slot, target, ctx, minutes, busy)
            if problem:
                return _slot_problem(problem, ctx, minutes, start), "refused", ""
            when = datetime.fromtimestamp(start, ctx.zone)
            values = dict(day=day_name(when.date(), ctx.today), time=clock(start, ctx.zone),
                          zone=zone_abbr(start, ctx.zone))
            if auto:
                # Never from one message, even for someone who may book without asking.
                await asyncio.to_thread(_ask_confirm, key, {"action": "move", "booking_id": booking["id"],
                                                            "start_ts": float(booking["start_ts"]),
                                                            "new_start": float(start)}, ctx)
                return _say(ctx, "move_confirm", **values), "asked_confirm", ""
            request_id = store.new_id()
            record = _record(request, key, scope, id=request_id, kind="move", booking_id=booking["id"],
                             start_ts=start, minutes=minutes, created_at=ctx.now)

            def save_move() -> None:
                with store.edit() as s:
                    s["requests"][request_id] = record
            await asyncio.to_thread(save_move)
        actions.notify_owner("move:" + request_id, f"Move request: to {values['day']} at {values['time']}, "
                             f"from {who}. Approve or decline in Settings › Apps.")
        return _say(ctx, "move_asked", **values), "asked_owner", "meet:" + request_id
    return _say(ctx, "other", kinds=kinds_phrase(ctx.cfg, ctx.name)), "refused", ""


def _reserve(hold_id: str, key: str, start: float, minutes: int, ctx: Ctx, count: bool) -> None:
    """Hold a slot (busy for everyone else) while its calendar call runs outside the lock."""
    with store.edit() as s:
        s["holds"][hold_id] = {"key": key, "start_ts": float(start), "minutes": int(minutes), "created_at": ctx.now}
        if count:
            _count_meeting(s, key, ctx)


def _release(hold_id: str) -> None:
    if hold_id:
        with store.edit() as s:
            s["holds"].pop(hold_id, None)


def _same_try(row, start: float, minutes: int) -> bool:
    return isinstance(row, dict) and type(row.get("start_ts")) in (int, float) \
        and row["start_ts"] == float(start) and row.get("minutes") == int(minutes)


def _attempt(key: str, start: float, minutes: int, now: float) -> str:
    """The calendar identity of this person's booking of this slot. A try whose outcome was
    lost may still have made the event, so every later try of the same booking (booked or
    approved again, or asked for again) keeps its identity: the outbox hands back what that
    write did, or writes again only after a verified failure, never a second event. Kept on
    the person until a booking of the slot is recorded (_book) or the slot has passed, so a
    slot booked again after a cancel is a new write."""
    with store.edit() as s:
        person = s["people"].get(key)
        if not isinstance(person, dict):
            return store.new_id()
        tries = person.get("tries")
        tries = [t for t in (tries if isinstance(tries, list) else []) if isinstance(t, dict)
                 and type(t.get("start_ts")) in (int, float) and t["start_ts"] > now
                 and isinstance(t.get("attempt"), str)]
        attempt = next((t["attempt"] for t in tries if _same_try(t, start, minutes)), None)
        if attempt is None:
            attempt = store.new_id()
            tries.append({"start_ts": float(start), "minutes": int(minutes), "attempt": attempt})
        person["tries"] = tries
        return attempt


async def _book(key: str, platform: str, asker_id: str, start: float, minutes: int, ctx: Ctx, still_ok,
                *, hold_id: str = "") -> bool:
    """The calendar call (never under the lock). The hold is released either way."""
    title = actions.event_title(platform, asker_id)
    try:
        attempt = await asyncio.to_thread(_attempt, key, start, minutes, ctx.now)
        result = await actions.create_event(key=key, title=title, start_ts=start, minutes=minutes,
                                            zone=ctx.zone_id, still_ok=still_ok, attempt=attempt)
    except Exception:  # noqa: BLE001
        result = None
    source_id = result.get("source_id") if isinstance(result, dict) else None
    if not (isinstance(result, dict) and result.get("ok") is True and isinstance(source_id, str) and source_id):
        await asyncio.to_thread(_release, hold_id)
        return False

    def save() -> None:
        with store.edit() as s:
            s["bookings"][store.new_id()] = {"key": key, "source_id": source_id, "title": title,
                                            "start_ts": float(start), "minutes": int(minutes),
                                            "created_at": ctx.now}
            s["holds"].pop(hold_id, None)
            person = s["people"].get(key)
            if isinstance(person, dict) and isinstance(person.get("tries"), list):
                person["tries"] = [t for t in person["tries"] if not _same_try(t, start, minutes)]
    await asyncio.to_thread(save)
    return True


async def _move(booking: dict, start: float, *, hold_id: str = "") -> bool:
    try:
        result = await actions.move_event(booking, start)
    except Exception:  # noqa: BLE001
        result = None
    if not (isinstance(result, dict) and result.get("ok") is True):
        await asyncio.to_thread(_release, hold_id)
        return False

    def save() -> None:
        with store.edit() as s:
            row = s["bookings"].get(booking["id"])
            if isinstance(row, dict):
                row["start_ts"] = float(start)
            s["holds"].pop(hold_id, None)
    await asyncio.to_thread(save)
    return True


# --- cancel and move wait for the asker's exact confirm word -----------------------------------

CONFIRM_WORDS = {"cancel": "yes cancel", "move": "yes move"}


def _ask_confirm(key: str, pending: dict, ctx: Ctx) -> None:
    with store.edit() as s:
        s["confirms"][key] = dict(pending, until=ctx.now + store.CONFIRM_TTL_S)


async def _confirm(request, key: str, scope: str, ctx: Ctx):
    """The asker's next message after a cancel or move was offered. Exactly the confirm word,
    in time: (reply, outcome, kind) after acting. Anything else: None, the offer is dropped,
    and the message is read as usual."""
    def take():
        with store.edit() as s:
            return s["confirms"].pop(key, None)
    try:
        pending = await asyncio.to_thread(take)
    except store.StateDamaged:
        return None
    if not isinstance(pending, dict) or float(pending.get("until") or 0) <= ctx.now:
        return None
    action = pending.get("action")
    said = re.sub(r"[\s.!]+$", "", parse.normalize(request.text)).lower()
    if action not in CONFIRM_WORDS or said != CONFIRM_WORDS[action]:
        return None
    kind = K.CANCEL_MEETING if action == "cancel" else K.MOVE_MEETING
    if not ctx.cfg["kinds"].get(K.CANCEL_MEETING):
        return None
    state = await asyncio.to_thread(store.load_state)
    row = state["bookings"].get(pending.get("booking_id"))
    if not isinstance(row, dict) or row.get("key") != key or float(row["start_ts"]) != float(pending["start_ts"]):
        return _say(ctx, "cancel_none"), "refused", kind
    booking = dict(row, id=pending["booking_id"])
    who = who_line(request.platform, scope, request.asker_id, request.asker_name)
    old = datetime.fromtimestamp(booking["start_ts"], ctx.zone)
    old_words = dict(day=day_phrase(old.date(), ctx.today), time=clock(booking["start_ts"], ctx.zone))
    if action == "cancel":
        result = await actions.cancel_event(booking)
        if isinstance(result, dict) and result.get("ok") is True:
            def drop() -> None:
                with store.edit() as s:
                    s["bookings"].pop(booking["id"], None)
            await asyncio.to_thread(drop)
            actions.notify_owner("cancel:" + booking["id"], f"Cancelled: the meeting {old_words['day']} at "
                                 f"{old_words['time']} that {who} booked.")
            return _say(ctx, "cancel_done", **old_words), "answered", kind
        actions.notify_owner("cancelfail:" + booking["id"], f"Harbor couldn't cancel the meeting "
                             f"{old_words['day']} at {old_words['time']} for {who}.")
        return _say(ctx, "cancel_failed"), "failed", kind
    person = state["people"].get(key) or {}
    if person.get("status") != "approved" or not person.get("auto_accept"):
        return None
    start, minutes = float(pending["new_start"]), int(booking["minutes"])
    when = datetime.fromtimestamp(start, ctx.zone)
    async with _book_lock():
        fresh = await asyncio.to_thread(store.load_state)
        busy = _without(busy_reader(ctx.now, fresh, skip_booking=booking["id"]), booking["start_ts"],
                        booking["start_ts"] + minutes * 60)
        check = parse.Parsed(K.REQUEST_MEETING, day=when.date(), minute=when.hour * 60 + when.minute)
        _start, problem = await asyncio.to_thread(_slot, check, ctx, minutes, busy)
        if problem:
            return _slot_problem(problem, ctx, minutes, start), "refused", kind
        hold_id = store.new_id()
        await asyncio.to_thread(_reserve, hold_id, key, start, minutes, ctx, False)
    values = dict(day=day_phrase(when.date(), ctx.today), time=clock(start, ctx.zone), zone=zone_abbr(start, ctx.zone))
    if await _move(booking, start, hold_id=hold_id):
        actions.notify_owner(f"moved:{booking['id']}:{int(start)}", f"Moved without asking you: "
                             f"the meeting {who} booked is now {values['day']} at {values['time']}.")
        return _say(ctx, "move_done", **values), "answered", kind
    actions.notify_owner(f"movefail:{booking['id']}:{int(start)}", f"Harbor couldn't move the meeting "
                         f"{old_words['day']} at {old_words['time']} for {who}.")
    return _say(ctx, "move_failed"), "failed", kind


# --- the owner's answers (from Settings) -------------------------------------------------------

def _queue(state: dict, record: dict, text: str, follow_up: str, kind: str) -> None:
    state["outbox"].append({"key": record["key"], "kind": kind, "platform": record["platform"],
                            "workspace_id": record.get("raw_workspace_id", record["workspace_id"]),
                            "channel_id": record.get("channel_id", ""), "asker_id": record["asker_id"],
                            "thread_id": record.get("thread_id", ""), "text": text, "follow_up": follow_up,
                            "ts": _now()})


def _person_row(record: dict, status: str, now: float, **extra) -> dict:
    return {"platform": record["platform"], "workspace_id": record["workspace_id"],
            "asker_id": record["asker_id"], "name": record.get("name", ""), "status": status,
            "auto_accept": False, "added_at": now, **extra}


async def decide_ask(ask_id: str, decision: str) -> dict:
    """The owner's Once / Always / Never on a waiting ask."""
    if decision not in ("once", "always", "never"):
        return {"ok": False, "error": "Choose Once, Always or Never."}
    cfg = store.settings()
    ctx = await asyncio.to_thread(_ctx, cfg)
    if ctx is None:
        return {"ok": False, "error": "Harbor can't tell your time zone right now."}
    try:
        record = (await asyncio.to_thread(store.load_state))["asks"].get(ask_id)
    except store.StateDamaged:
        return {"ok": False, "error": "Harbor's list of people is damaged. Choose Start over first."}
    if not isinstance(record, dict):
        return {"ok": False, "error": "That question was already answered."}
    text = ""
    answered = False
    kind = record.get("kind") or K.OTHER
    if decision != "never":
        slots = record.get("slots") or {}
        try:
            day = date.fromisoformat(slots["day"]) if slots.get("day") else None
        except (TypeError, ValueError):
            day = None
        parsed = parse.Parsed(kind, day=day, week=slots.get("week"),
                              minute=slots.get("minute"), minutes=slots.get("minutes"))
        age = ctx.now - float(record.get("asked_at") or 0)
        fresh = age < ASK_RELEVANT_S and (day is None or day >= ctx.today)
        if kind in (K.FREE_NOW, K.STATUS_NOW):
            fresh = fresh and age < 2 * 3600
        if fresh and kind in K.AVAILABILITY and cfg["kinds"].get(K.toggle_for(kind), True) and cfg["enabled"]:
            text = await asyncio.to_thread(answer, parsed, ctx)
            answered = True
        else:
            text = _say(ctx, "approved_once" if decision == "once" else "approved_now")

    def apply() -> None:
        with store.edit() as state:
            if state["asks"].pop(ask_id, None) is None:
                return
            key = record["key"]
            if decision == "never":
                state["people"][key] = _person_row(record, "blocked", ctx.now)
                store.purge_person(state, key)
                return
            if decision == "always":
                state["people"][key] = _person_row(record, "approved", ctx.now)
            else:
                # Once: the waiting question is the one answer; if it went stale, their next one is.
                state["people"][key] = _person_row(record, "once", ctx.now, once_until=_end_of_day(ctx),
                                                   used=answered)
            _queue(state, record, text, "ask:" + ask_id, kind if answered else K.HELP)
    try:
        await asyncio.to_thread(apply)
    except store.StateDamaged:
        return {"ok": False, "error": "Harbor's list of people is damaged. Choose Start over first."}
    store.log({"platform": record["platform"], "workspace_id": record["workspace_id"],
               "asker_id": record["asker_id"], "asker_name": record.get("name", ""),
               "kind": kind, "outcome": "owner_" + decision, "shared": text, "reason": ""})
    return {"ok": True}


async def decide_request(request_id: str, decision: str) -> dict:
    """The owner's Approve / Decline on a meeting (or move) request."""
    if decision not in ("approve", "decline"):
        return {"ok": False, "error": "Choose Approve or Decline."}
    cfg = store.settings()
    ctx = await asyncio.to_thread(_ctx, cfg)
    if ctx is None:
        return {"ok": False, "error": "Harbor can't tell your time zone right now."}
    damaged = {"ok": False, "error": "Harbor's list of people is damaged. Choose Start over first."}
    async with _book_lock():
        try:
            state = await asyncio.to_thread(store.load_state)
        except store.StateDamaged:
            return damaged
        record = state["requests"].get(request_id)
        if not isinstance(record, dict):
            return {"ok": False, "error": "That request was already answered."}
        kind = K.MOVE_MEETING if record.get("kind") == "move" else K.REQUEST_MEETING
        start, minutes = float(record["start_ts"]), int(record["minutes"])
        when = datetime.fromtimestamp(start, ctx.zone)
        values = dict(day=day_phrase(when.date(), ctx.today), time=clock(start, ctx.zone))
        if decision == "decline":
            text = _say(ctx, "meeting_declined", **values)

            def drop() -> None:
                with store.edit() as s:
                    if s["requests"].pop(request_id, None) is not None:
                        _queue(s, record, text, "meet:" + request_id, kind)
            await asyncio.to_thread(drop)
            store.log({"platform": record["platform"], "workspace_id": record["workspace_id"],
                       "asker_id": record["asker_id"], "asker_name": record.get("name", ""),
                       "kind": kind, "outcome": "owner_declined", "shared": text, "reason": ""})
            return {"ok": True}
        # Only the switches: a block or a removal already dropped the request, and a "once"
        # asker's request stays answerable after their day ends.
        if not _switches_on(cfg, record["platform"], record["key"], kind):
            return {"ok": False, "error": "That's turned off in Settings › Apps. Decline it instead."}
        if start <= ctx.now:
            return {"ok": False, "error": "That time has passed. Decline it instead."}
        if ctx.now - float(record.get("approving_at") or 0) < store.HOLD_TTL_S:
            return {"ok": False, "error": "Harbor is already adding that one. Check again in a moment."}
        booking = None
        skip = {"skip_request": request_id}
        if record.get("kind") == "move":
            booking = state["bookings"].get(record.get("booking_id"))
            if not isinstance(booking, dict):
                return {"ok": False, "error": "That meeting isn't on your calendar any more."}
            booking = dict(booking, id=record["booking_id"])
            skip["skip_booking"] = record["booking_id"]
        check = parse.Parsed(K.REQUEST_MEETING, day=when.date(), minute=when.hour * 60 + when.minute)
        busy = busy_reader(ctx.now, state, **skip)
        if booking is not None:
            busy = _without(busy, float(booking["start_ts"]), float(booking["start_ts"]) + int(booking["minutes"]) * 60)
        _start, problem = await asyncio.to_thread(_slot, check, ctx, minutes, busy)
        if problem == "unknown":
            return {"ok": False, "error": "Harbor can't read your calendar right now."}
        if problem:
            return {"ok": False, "error": "That time isn't free any more. Decline it, or free the time first."}
        values["minutes"] = minutes_phrase(minutes)
        values["zone"] = zone_abbr(start, ctx.zone)
        # The request itself keeps the slot busy; mark it so a second Approve waits, then let
        # the lock go before the calendar call (up to 45 s).
        await asyncio.to_thread(_mark_approving, request_id, ctx.now)
    if booking is not None:
        ok = await _move(booking, start)
        error = "Harbor couldn't move it. Try again from your calendar."
        text = _say(ctx, "move_done", day=values["day"], time=values["time"], zone=values["zone"])
    else:
        ok = await _book(record["key"], record["platform"], record["asker_id"], start, minutes, ctx,
                         _still_ok_for(request_id, record["key"]))
        error = "Harbor couldn't add it to your calendar. Try again in a moment."
        text = _say(ctx, "meeting_accepted", **values)
    if not ok:
        await asyncio.to_thread(_mark_approving, request_id, 0)
        return {"ok": False, "error": error}

    def done() -> None:
        with store.edit() as s:
            s["requests"].pop(request_id, None)
            _queue(s, record, text, "meet:" + request_id, kind)
    await asyncio.to_thread(done)
    store.log({"platform": record["platform"], "workspace_id": record["workspace_id"],
               "asker_id": record["asker_id"], "asker_name": record.get("name", ""),
               "kind": kind, "outcome": "owner_approved", "shared": text, "reason": ""})
    return {"ok": True}


def _mark_approving(request_id: str, when: float) -> None:
    with store.edit() as s:
        row = s["requests"].get(request_id)
        if isinstance(row, dict):
            row["approving_at"] = when


# --- what waits for the bot to post ----------------------------------------------------------

def _switches_on(cfg: dict, platform: str, key, kind) -> bool:
    """The feature, the app and the question type are all still switched on."""
    if not (cfg["enabled"] and cfg["owner_name"] and cfg["platforms"].get(platform, {}).get("enabled")):
        return False
    if not isinstance(key, str) or not key.startswith(platform + "|"):
        return False
    return kind in K.ALL and (kind == K.HELP or bool(cfg["kinds"].get(K.toggle_for(kind))))


def _allowed_later(state: dict, cfg: dict, platform: str, key, kind, now: float) -> bool:
    """Checked again for every later reply, when it is handed out: the feature, the app, the
    question type and the person are all still allowed."""
    if not _switches_on(cfg, platform, key, kind):
        return False
    return _status(state, key, now) in ("approved", "once", "once_used")


def _deliverable(state: dict, cfg: dict, platform: str, row: dict, now: float) -> bool:
    """A queued reply may still go out. The owner's answer to a meeting or move request also
    reaches a "once" asker whose day has ended (the request stays answerable, decide_request);
    every other reply needs the person allowed now (_allowed_later)."""
    key, kind = row.get("key"), row.get("kind")
    if str(row.get("follow_up") or "").startswith("meet:"):
        if not _switches_on(cfg, platform, key, kind):
            return False
        person = state["people"].get(key)
        return isinstance(person, dict) and person.get("status") in ("approved", "once")
    return _allowed_later(state, cfg, platform, key, kind, now)


def purge_disabled(state: dict, cfg: dict, now: float) -> None:
    """After a settings change: drop queued replies, "tell me when free" requests and
    meeting or move requests that are no longer allowed (the feature, an app or a question
    type turned off)."""
    state["outbox"] = [o for o in state["outbox"] if isinstance(o, dict)
                       and _deliverable(state, cfg, o.get("platform"), o, now)]
    state["watches"] = {k: w for k, w in state["watches"].items() if isinstance(w, dict)
                        and _allowed_later(state, cfg, w.get("platform"), k, K.NOTIFY_FREE, now)}
    state["confirms"] = {k: c for k, c in state["confirms"].items() if isinstance(c, dict)
                         and _allowed_later(state, cfg, k.split("|", 1)[0], k, K.CANCEL_MEETING, now)}
    # Requests check only the switches; blocks and removals drop them in store.purge_person.
    state["requests"] = {i: r for i, r in state["requests"].items() if isinstance(r, dict)
                         and _switches_on(cfg, r.get("platform"), r.get("key"),
                                          K.MOVE_MEETING if r.get("kind") == "move" else K.REQUEST_MEETING)}


def _drain_sync(platform: str) -> list[Delivery]:
    cfg = store.settings()
    ctx = _ctx(cfg)
    now = ctx.now if ctx else _now()
    out: list[Delivery] = []
    with store.edit() as state:
        keep = []
        for row in state["outbox"]:
            if not isinstance(row, dict) or row.get("platform") != platform:
                keep.append(row)
                continue
            if _deliverable(state, cfg, platform, row, now):
                out.append(Delivery(platform, row.get("workspace_id", ""), row.get("channel_id", ""),
                                    row["asker_id"], row.get("thread_id", ""), row["text"], row.get("follow_up", "")))
        state["outbox"] = keep
        for key, watch in list(state["watches"].items()):
            if not isinstance(watch, dict) or watch.get("platform") != platform:
                continue
            if (ctx is None or float(watch.get("until") or 0) <= now or ctx.away_today
                    or not _allowed_later(state, cfg, platform, key, K.NOTIFY_FREE, now)):
                state["watches"].pop(key, None)
                continue
            status, _until = avail.busy_until(now, hours=ctx.hours, zone=ctx.zone,
                                              busy_fn=busy_reader(now, state))
            if status == "free":
                state["watches"].pop(key, None)
                out.append(Delivery(platform, watch.get("raw_workspace_id", watch.get("workspace_id", "")),
                                    watch.get("channel_id", ""), watch["asker_id"], watch.get("thread_id", ""),
                                    _say(ctx, "notify_later_free"), "free:" + key))
            elif status == "outside":
                state["watches"].pop(key, None)
    for d in out:
        store.log({"platform": platform, "workspace_id": d.workspace_id, "asker_id": d.asker_id, "asker_name": "",
                   "kind": "delivery", "outcome": "answered", "shared": d.text, "reason": ""})
    return out


async def drain(platform: str) -> list[Delivery]:
    """Replies waiting for `platform`'s bot, removed as they are returned. Post each one
    privately to the asker (a DM); one that can't be posted privately is dropped. Call it
    every minute or so. Each is checked again here; one no longer allowed is dropped."""
    try:
        return await asyncio.to_thread(_drain_sync, platform)
    except Exception:  # noqa: BLE001 - never raises (a damaged state hands out nothing)
        return []
