"""Resolve a spoken time range ("this month", "last week") to an epoch window,
and a spoken delivery TIME ("in 10 minutes", "at 6pm") to an absolute moment.

Exists because the read tools had no way to express a RANGE at all. Verified
failure, 2026-08-09: asked to "give an update to my mom about what I did this
month and last month", the model had only `day` (one specific day), `query`
(a keyword search over message TEXT) and `count`. So it searched for the literal
word "August" — and `view_messages(count=50, query="August")` returned a message
from **Thu Apr 9** reading "we are looking at dates at the end of July/beginning
of August". The user saw an answer built from April. That is not a tool-selection
mistake: `view_messages` was the right tool, and the question was inexpressible
with its parameters.

HARBOR RESOLVES THE DATES, NOT THE MODEL. That is the whole design point. The
agent system prompt already states at length that this model is "reliably wrong"
at date arithmetic — week numbers, days-between, month boundaries — so a
`since`/`until` pair of ISO dates would hand it exactly the job it cannot do,
and a wrong boundary is invisible in the output. A vocabulary of period WORDS
moves that arithmetic into Python, where it is testable.

`period` accepts, case-insensitively:
    today, yesterday
    this week, last week            (weeks start Monday)
    this month, last month
    this year, last year
    last N days/weeks/months/quarters/years
                                     (also "past N ...", bare "N ..."; N may
                                      be a digit or spelled out one..twelve —
                                      "three weeks" works the same as "3
                                      weeks". Each is an EXACT rolling window
                                      ending today — "3 weeks" is exactly 21
                                      days, "6 months" is exactly 6 calendar
                                      months back from today, not a
                                      nearest-available bucket.)
    YYYY-MM                         (a specific month)
    YYYY-MM-DD                      (a specific day)

EXTENDED 2026-08-23 to cover weeks/months/quarters/years, not just days.
Motivated by a DIFFERENT tool (get_stock_price, see service/tools/web_tools.py)
that had its own separate, looser period parser: asked for a price "exactly
three weeks ago", it silently substituted a 3-MONTH bucket (the nearest thing
it had) with no error and no signal of the mismatch, and the model then
relabeled that 3-month-old price as "three weeks ago" in a message sent to
the user's mom. This module already avoided that shape of failure for
email/messages/notes/browser-history — days were always an exact rolling
window, and anything unrecognized raises `BadPeriod` rather than guessing —
but "3 weeks" itself had nowhere to land before this: it isn't "this
week"/"last week", and the old day-only regex didn't match "week" at all, so
it would have hit the same silent-guess risk had any caller's vocabulary
included it. Generalizing the day regex to all four units, with the same
exact-math-no-bucket-guessing discipline, closes that gap everywhere at once
rather than only in the one tool that happened to get hit.

The same gap existed on the WRITE side for `schedule_send`, which asked the
model to fill in `when_iso` — an absolute ISO datetime it had to compute
itself from whatever the user said. Verified failure, 2026-08-19: asked to
schedule an email "to go out in 10 minutes" at 21:43 real time, the model
computed when_iso as "2026-08-19T09:52:00" — 9:52 AM, a 12-hour AM/PM error.
schedule_send's own past-time check correctly rejected it, but the model's
final answer to the user still claimed success ("queued to send at 9:52 AM
today... it should go out shortly"), because a tool error is not the same
thing as the model noticing one. `resolve_when` moves this arithmetic into
Python too: `schedule_send` now only needs the model to extract the raw
phrase, never to do the arithmetic on it.

`when` accepts, case-insensitively:
    in N minutes, in N hours        (also "N minutes"/"N hours" without "in",
                                      "in 1 hour and 30 minutes", "half an hour")
    at H, at H:MM, H(am|pm), H:MM(am|pm), or a bare 24-hour H:MM
                                     (no am/pm on a 1-12 hour -> nearest future
                                      occurrence, trying today before tomorrow)
    today, tonight, tomorrow
    monday..sunday, optionally "next monday" etc (the coming one; said on
                                      a Monday, the next week's)
    any of the above + "morning"/"afternoon"/"evening"/"night"/"noon"/"midnight"
    any of the above + "at <clock time>"        ("tomorrow at 9am")
    a bare ISO datetime, e.g. 2026-08-25T15:00  (fallback, not the primary path)
"""
from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta

from service.tasks.temporal import DAYPART_HOURS, unambiguous_local_time

# Spelled-out counts up to a dozen — "three weeks ago" is at least as common
# in real speech as "3 weeks ago", and the model is asked to pass the user's
# own phrase through rather than translate it into a digit first.
_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
              "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
              "twelve": 12}
_UNIT_ALIASES = {
    "d": "day", "day": "day", "days": "day",
    "wk": "week", "week": "week", "weeks": "week",
    "mo": "month", "month": "month", "months": "month",
    "qtr": "quarter", "quarter": "quarter", "quarters": "quarter",
    "yr": "year", "year": "year", "years": "year",
}
# "last 30 days" / "past 7 days" / "30 days" / "3 weeks" / "six months" /
# "2 quarters" / "1 year" — a count plus any unit in _UNIT_ALIASES.
_LAST_N_UNIT_RE = re.compile(
    r"^(?:the\s+)?(?:last|past)?\s*"
    r"(\d{1,4}|" + "|".join(_NUM_WORDS) + r")\s*"
    r"(" + "|".join(sorted(_UNIT_ALIASES, key=len, reverse=True)) + r")$")
_YYYY_MM_RE = re.compile(r"^(\d{4})-(\d{1,2})$")

# Upper bound per unit, chosen so the BadPeriod message can teach a concrete
# "use 1 to N" range rather than just rejecting silently. Days/weeks cap at
# ~10 years' worth; months/quarters/years cap a little looser since nobody
# realistically asks for span this old from local mail/message caches, but a
# bound still catches a garbled number before it reaches datetime.replace.
_UNIT_MAX = {"day": 3650, "week": 521, "month": 120, "quarter": 40, "year": 200}


def _months_before(d: datetime, n: int) -> datetime:
    """`d` shifted back exactly `n` calendar months, with the day clamped
    into the target month's actual range — Aug 31 minus 1 month lands on
    Jul 31, and Aug 31 minus 6 months lands on Feb 28 (or 29), never an
    invalid Feb 31. Mirrors `_add_month` below but preserves the day instead
    of always landing on the 1st — `_add_month` answers "which month",
    this answers "the same point N months earlier", which is what a rolling
    'last N months' window needs.
    """
    total = d.year * 12 + (d.month - 1) - n
    year, month = divmod(total, 12)
    month += 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return d.replace(year=year, month=month, day=day)


def _years_before(d: datetime, n: int) -> datetime:
    """`d` shifted back exactly `n` years, clamping Feb 29 into Feb 28 on a
    target year that isn't a leap year."""
    year = d.year - n
    day = 28 if (d.month == 2 and d.day == 29 and not calendar.isleap(year)) else d.day
    return d.replace(year=year, day=day)


class BadPeriod(ValueError):
    """`period` wasn't a phrase we understand. Carries a message aimed at the
    MODEL, listing what it can say instead — a bad argument should teach the
    caller the vocabulary rather than just failing."""


def _month_start(d: datetime) -> datetime:
    return datetime(d.year, d.month, 1, tzinfo=d.tzinfo)


def _add_month(d: datetime, delta: int) -> datetime:
    """First-of-month `delta` months away, without a calendar dependency."""
    month = d.month - 1 + delta
    return datetime(d.year + month // 12, month % 12 + 1, 1, tzinfo=d.tzinfo)


_DAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY_ABBREV = {"mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3, "thurs": 3,
               "fri": 4, "sat": 5, "sun": 6}
_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTHS["sept"] = 9
# Parts of today: the whole day is the window (the tools filter what is past).
_TODAY_WORDS = {"tonight", "this evening", "this afternoon", "this morning", "today evening",
                "this morning and afternoon", "later today", "the rest of today",
                "rest of today", "the rest of the day", "rest of the day"}
# Wrappers people (and the model) put around a period: "on Friday", "in the past
# 3 days", "over the weekend", "for this week", "since Monday" is handled below.
_LEAD_WORDS = re.compile(r"^(?:on|in|over|during|for|within|from)\s+(?:the\s+)?")
_ORDINAL = r"(\d{1,2})(?:st|nd|rd|th)?"
_MONTH_DAY_RE = re.compile(r"^([a-z]+)\.?\s+" + _ORDINAL + r"$")      # nov 3, november 3rd
_DAY_MONTH_RE = re.compile(r"^" + _ORDINAL + r"\s+(?:of\s+)?([a-z]+)$")  # 3rd of november
_THE_NTH_RE = re.compile(r"^(?:the\s+)?" + _ORDINAL + r"$")             # the 3rd


def _weekday(word: str) -> int | None:
    word = word.rstrip("s") if word.endswith("days") else word  # "fridays"
    if word in _DAY_NAMES:
        return _DAY_NAMES.index(word)
    return _DAY_ABBREV.get(word)


def resolve_period(period: str, *, now: datetime | None = None, forward: bool = False,
                   extended: bool = True, _range_end: bool = False) -> tuple[float, float, str]:
    """(start_epoch, end_epoch, human_label) for `period`; end is EXCLUSIVE.

    `now` is injectable so the tests don't depend on today's date. `forward`
    says which way a bare weekday, "the weekend" or a date without a year
    points: True for a schedule ("what's on Friday" = the coming Friday),
    False (the default) for history ("emails from Friday" = the last one).
    Today always counts as either. `extended=False` keeps the original
    vocabulary only (weather has whole-day forecasts and refuses dayparts).
    `_range_end` is set by resolve_span for one end of a compound range, and
    for its `bare_day_this_month`.
    """
    now = now or datetime.now()
    today = datetime(now.year, now.month, now.day, tzinfo=now.tzinfo)
    p = " ".join((period or "").strip().lower().split())
    p = re.sub(r"[?!.,]+$", "", p)
    p = _LEAD_WORDS.sub("", p) if not p.startswith("the ") else p
    if not p:
        raise BadPeriod("(period was empty)")

    def win(start: datetime, end: datetime, label: str):
        return start.timestamp(), end.timestamp(), label

    def day_win(d: datetime):
        label = d.strftime("%A, %B %-d") + (f", {d.year}" if d.year != today.year else "")
        return win(d, d + timedelta(days=1), label)

    if not extended:
        return _resolve_core(p, period, today, win)
    if p in _TODAY_WORDS:
        return win(today, today + timedelta(days=1), "today")

    # A weekday: "friday", "on fri", "this friday", "next friday", "last friday".
    m = re.match(r"^(this|next|last|past|coming|upcoming)?\s*([a-z]+)$", p)
    if m and (wd := _weekday(m.group(2))) is not None:
        mod = m.group(1)
        ahead = (wd - today.weekday()) % 7
        behind = (today.weekday() - wd) % 7
        if mod in ("next", "coming", "upcoming"):
            d = today + timedelta(days=ahead or 7)
        elif mod in ("last", "past"):
            d = today - timedelta(days=behind or 7)
        elif mod == "this":
            d = today + timedelta(days=ahead) if forward or ahead <= behind else today - timedelta(days=behind)
        else:
            d = today + timedelta(days=ahead) if forward else today - timedelta(days=behind)
        return day_win(d)

    # Weekends run Saturday 00:00 to Monday 00:00.
    m = re.match(r"^(?:the\s+)?(this|next|last|past|coming|upcoming)?\s*weekend$", p)
    if m:
        mod = m.group(1)
        sat_ahead = today + timedelta(days=(5 - today.weekday()) % 7)
        in_weekend = today.weekday() >= 5
        current = today - timedelta(days=today.weekday() - 5) if in_weekend else None
        if mod in ("last", "past"):
            start = (current or sat_ahead) - timedelta(days=7)
        elif mod == "next":
            start = current + timedelta(days=7) if current else sat_ahead
        elif current is not None:
            start = current
        elif forward or mod in ("this", "coming", "upcoming"):
            start = sat_ahead
        else:
            start = sat_ahead - timedelta(days=7)
        return win(start, start + timedelta(days=2),
                   f"the weekend of {start:%B %-d}")

    # "since monday": from that day (the last one, today included) to today's end.
    m = re.match(r"^since\s+(?:last\s+)?([a-z]+)$", p)
    if m and (wd := _weekday(m.group(1))) is not None:
        start = today - timedelta(days=(today.weekday() - wd) % 7)
        return win(start, today + timedelta(days=1), f"since {start:%A, %B %-d}")

    # A date without a year: "nov 3", "november 3rd", "3rd of november", "the 3rd".
    md = None
    if (m := _MONTH_DAY_RE.match(p)) and m.group(1) in _MONTHS:
        md = (_MONTHS[m.group(1)], int(m.group(2)))
    elif (m := _DAY_MONTH_RE.match(p)) and m.group(2) in _MONTHS:
        md = (_MONTHS[m.group(2)], int(m.group(1)))
    elif (m := _THE_NTH_RE.match(p)) and (p.startswith("the ") or re.search(r"(st|nd|rd|th)$", p)):
        n = int(m.group(1))
        if not 1 <= n <= 31:
            raise BadPeriod(f"(there is no day {n} in a month)")
        md = (today.month, n)
        # For a schedule, "the 3rd" said on the 29th is next month's 3rd, and
        # "the 30th" in February is March's: the next month that has that day.
        if forward and (n < today.day or n > calendar.monthrange(today.year, today.month)[1]):
            nxt = _add_month(today, 1)
            while n > calendar.monthrange(nxt.year, nxt.month)[1]:
                nxt = _add_month(nxt, 1)
            return day_win(datetime(nxt.year, nxt.month, n, tzinfo=today.tzinfo))
        # Looking back, a day later than today is an earlier month's: "the 28th"
        # said on the 4th is last month's, and "the 31st" in February is
        # January's, the last month that has that day. One end of a range
        # ("the 1st to the 5th") steps back only for a day this month lacks.
        latest = calendar.monthrange(today.year, today.month)[1] if _range_end else today.day
        if not forward and n > latest:
            prev = _add_month(today.replace(day=1), -1)
            while n > calendar.monthrange(prev.year, prev.month)[1]:
                prev = _add_month(prev, -1)
            return day_win(datetime(prev.year, prev.month, n, tzinfo=today.tzinfo))
    if md is not None:
        month, dom = md
        year = today.year
        def dated(y, step):
            # Feb 29 outside a leap year is the nearest leap year's, in the
            # direction asked, never moved to Feb 28 (dev8 delta review: it
            # used to be an error that named the wrong year).
            for _ in range(8):
                if dom <= calendar.monthrange(y, month)[1]:
                    return datetime(y, month, dom, tzinfo=today.tzinfo)
                y += step
            raise BadPeriod(f"(there is no {calendar.month_name[month]} {dom})")
        if not 1 <= dom <= max(calendar.monthrange(2028, month)[1], 1):
            raise BadPeriod(f"(there is no {calendar.month_name[month]} {dom})")
        if forward:
            d = (datetime(year, month, dom, tzinfo=today.tzinfo) if dom <= calendar.monthrange(year, month)[1]
                 and datetime(year, month, dom, tzinfo=today.tzinfo) >= today else dated(year + 1, 1))
        else:
            d = (datetime(year, month, dom, tzinfo=today.tzinfo) if dom <= calendar.monthrange(year, month)[1]
                 else dated(year - 1, -1))
            if d > today + timedelta(days=31):
                # History about a date well ahead means last year's; a few days
                # ahead is just this year's date (a calendar search, a typo).
                d = dated(year - 1, -1)
        return day_win(d)

    return _resolve_core(p, period, today, win)


def _resolve_core(p, period, today, win):
    """The original vocabulary: today, this/last week, N days, YYYY-MM(-DD)."""
    if p in ("today",):
        return win(today, today + timedelta(days=1), "today")
    if p == "tomorrow":
        return win(today + timedelta(days=1), today + timedelta(days=2), "tomorrow")
    if p == "next week":
        start = today + timedelta(days=7 - today.weekday())
        return win(start, start + timedelta(days=7), "next week")
    if p == "next month":
        start = _add_month(today, 1)
        return win(start, _add_month(start, 1), f"{start:%B %Y}")
    if p in ("yesterday",):
        return win(today - timedelta(days=1), today, "yesterday")

    if p in ("this week", "the week", "week"):
        start = today - timedelta(days=today.weekday())
        return win(start, start + timedelta(days=7), "this week")
    if p == "last week":
        start = today - timedelta(days=today.weekday() + 7)
        return win(start, start + timedelta(days=7), "last week")

    if p in ("this month", "the month", "month"):
        start = _month_start(today)
        return win(start, _add_month(start, 1), f"{today:%B %Y}")
    if p == "last month":
        start = _add_month(_month_start(today), -1)
        return win(start, _month_start(today), f"{start:%B %Y}")

    if p in ("this year", "the year", "year"):
        start = datetime(today.year, 1, 1, tzinfo=today.tzinfo)
        return win(start, datetime(today.year + 1, 1, 1, tzinfo=today.tzinfo), str(today.year))
    if p == "last year":
        start = datetime(today.year - 1, 1, 1, tzinfo=today.tzinfo)
        return win(start, datetime(today.year, 1, 1, tzinfo=today.tzinfo), str(today.year - 1))

    if (m := _LAST_N_UNIT_RE.match(p)):
        raw, unit_word = m.group(1), m.group(2)
        n = int(raw) if raw.isdigit() else _NUM_WORDS[raw]
        unit = _UNIT_ALIASES[unit_word]
        if not 1 <= n <= _UNIT_MAX[unit]:
            raise BadPeriod(f"(a {n}-{unit} range is out of range — use 1 to "
                             f"{_UNIT_MAX[unit]} {unit}s)")
        # A single fixed exclusive end (today + 1 day) with `start` computed
        # exactly N units before IT, not before `today` — that's what makes
        # "last 7 days" land on [today-6, today] inclusive (verified by
        # test_timeranges.py) fall out of the SAME formula as months/years
        # rather than needing a separate off-by-one rule per unit.
        end = today + timedelta(days=1)
        if unit == "day":
            start = end - timedelta(days=n)
        elif unit == "week":
            start = end - timedelta(days=n * 7)
        elif unit == "month":
            start = _months_before(end, n)
        elif unit == "quarter":
            start = _months_before(end, n * 3)
        else:  # year
            start = _years_before(end, n)
        return win(start, end, f"the last {n} {unit}{'s' if n != 1 else ''}")

    if (m := _YYYY_MM_RE.match(p)):
        year, month = int(m.group(1)), int(m.group(2))
        if not 1 <= month <= 12:
            raise BadPeriod(f"(there is no month {month} — use YYYY-MM, e.g. 2026-07)")
        start = datetime(year, month, 1, tzinfo=today.tzinfo)
        return win(start, _add_month(start, 1), f"{start:%B %Y}")

    try:                                    # a bare YYYY-MM-DD
        d = datetime.fromisoformat(p)
    except ValueError:
        raise BadPeriod(
            f"(couldn't understand the period {period!r}. Use one of: 'today', "
            "'tomorrow', 'yesterday', a weekday ('friday', 'next monday', 'last "
            "friday'), 'this weekend', 'last weekend', a date ('nov 3', "
            "'the 3rd'), 'this week', 'last week', 'this month', 'last month', "
            "'this year', 'last year', 'last N days/weeks/months/quarters/"
            "years' (N as a digit or spelled out, e.g. '3 weeks' or 'six "
            "months'), 'YYYY-MM' for a specific month, or 'YYYY-MM-DD' for a "
            "specific day.)") from None
    zone = d.tzinfo if d.tzinfo is not None else today.tzinfo
    start = datetime(d.year, d.month, d.day, tzinfo=zone)
    if _HAS_CLOCK_RE.search(p):
        # A full ISO timestamp names a moment: the window runs from it to the end of
        # that day, instead of quietly widening to the whole day.
        moment = d if d.tzinfo is not None else d.replace(tzinfo=zone)
        return win(moment, start + timedelta(days=1),
                   moment.strftime("%A, %B %-d from %-I:%M %p"))
    return win(start, start + timedelta(days=1), start.strftime("%A, %B %-d"))


_HAS_CLOCK_RE = re.compile(r"\d[t ]\d{1,2}:\d{2}")


def resolve_span(period: str, *, now: datetime | None = None, forward: bool = False,
                 extended: bool = True, bare_day_this_month: bool = False) -> tuple[float, float, str]:
    """Like resolve_period, but also accepts a COMPOUND range joined by "and"
    or "to" — "this month and last month", "last month to this month".

    Verified need: the request that exposed this whole gap was literally "what I
    did this month and last month". Resolving each side and taking the union
    (rather than making the model issue two calls and merge them) keeps it to
    one tool call and one coherent label.

    `bare_day_this_month` is for a caller that refuses a window that has ended
    (priorities): looking back, a bare "the 5th" said on the 4th stays this
    month's, as each end of a range does, instead of last month's.
    """
    p = " ".join((period or "").strip().lower().split())
    parts = re.split(r"\s+(?:and|to|through|thru|until|\-\-|:)\s+|\s*\.\.\s*", p)
    parts = [x for x in (s.strip() for s in parts) if x]
    if len(parts) < 2:
        return resolve_period(period, now=now, forward=forward, extended=extended,
                              _range_end=bare_day_this_month)
    windows = [resolve_period(x, now=now, forward=forward, extended=extended, _range_end=True)
               for x in parts]
    start = min(w[0] for w in windows)
    end = max(w[1] for w in windows)
    # Label from the outermost pair, in chronological order.
    first = min(windows, key=lambda w: w[0])[2]
    last = max(windows, key=lambda w: w[1])[2]
    return start, end, f"{first} through {last}" if first != last else first


# The `period` argument's JSON-schema description, shared by every tool that
# takes one so the vocabulary can't drift between them.
PERIOD_ARG = {
    "type": "string",
    "description": ("time range to cover, in WORDS — 'today', 'tomorrow', "
                    "'yesterday', a weekday ('friday', 'next monday', 'last "
                    "friday'), 'this weekend', 'last weekend', a date ('nov 3', "
                    "'the 3rd'), 'this week', 'last week', 'this month', 'last month', "
                    "'this year', 'last year', or 'last N days/weeks/months/"
                    "quarters/years' for an EXACT span (N as a digit or "
                    "spelled out — 'last 3 weeks' and 'last three weeks' both "
                    "work, and mean a precise 21-day window, not the nearest "
                    "month). Also 'YYYY-MM' for a specific month, or "
                    "'YYYY-MM-DD' for a specific day. Two can be joined: "
                    "'this month and last month'. "
                    "ONLY pass this when the user NAMED a time ('what did I do "
                    "in July', 'emails from last week'). OMIT it for questions "
                    "with no time in them — 'anything I need to reply to?', "
                    "'what's new?', 'anything important?' — those mean the "
                    "recent inbox, and scoping them to a calendar range can "
                    "return nothing at all (early on a Monday 'this week' is a "
                    "few hours long). Do NOT put a month name in `query`, which "
                    "searches the message text and will match unrelated "
                    "messages that merely mention that month."),
}


# ---------------------------------------------------------------------------
# resolve_when — spoken delivery TIME -> absolute moment. See module
# docstring for the verified failure this closes.

class BadWhen(ValueError):
    """`when` wasn't a phrase we understand. Carries a message aimed at the
    MODEL, listing what it can say instead — a bad argument should teach the
    caller the vocabulary rather than just failing."""


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday",
             "saturday", "sunday")

_TIME_WORD_HOURS = {
    **DAYPART_HOURS, "noon": 12, "midday": 12, "midnight": 0,
}

# "in 10 minutes" / "10 minutes" / "in 1 hour and 30 minutes" / "in 2 hours"
_DURATION_RE = re.compile(
    r"^(?:in\s+)?"
    r"(?:(?P<hours>\d{1,3})\s*(?:h|hr|hrs|hour|hours)\b)?"
    r"\s*(?:(?:and\s+)?(?P<minutes>\d{1,3})\s*(?:m|min|mins|minute|minutes)\b)?$"
)

# "6", "at 6", "6pm", "6:30", "6:30pm", "18:00"
_CLOCK_RE = re.compile(
    r"^(?:at\s+)?(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)?$"
)

# A clock time said as a word: "noon", "at midnight", "tomorrow at noon".
_CLOCK_WORDS = ("noon", "midday", "midnight")
_CLOCK_WORD_RE = re.compile(r"^(?:at\s+)?(?P<word>" + "|".join(_CLOCK_WORDS) + r")$")

# "tonight", "tomorrow morning", "monday at 9am", "next friday"
_DAY_CLOCK_RE = re.compile(
    r"^(?:(?P<modifier>this|next)\s+)?"
    r"(?P<day>today|tonight|tomorrow|" + "|".join(_WEEKDAYS) + r")"
    r"(?:\s+(?P<timeword>morning|noon|midday|afternoon|evening|night|midnight))?"
    r"(?:\s+(?:at\s+(?P<clock>.+)|(?P<direct>(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2}|noon|midday|midnight))))?$"
)

# "nov 3 at 6pm", "november 3rd 2:30pm", "oct 15 morning", "3rd of nov at 9am"
_NAMED_DATE_CLOCK_RE = re.compile(
    r"^(?:on\s+)?"
    r"(?:(?P<month1>[a-z]+)\.?\s+(?P<day1>\d{1,2})(?:st|nd|rd|th)?"
    r"|(?P<day2>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<month2>[a-z]+))"
    r"(?:,?\s+(?P<year>\d{4}))?"
    r"(?:\s+(?P<timeword>morning|noon|midday|afternoon|evening|night|midnight))?"
    r"(?:\s+(?:at\s+(?P<clock>.+)|(?P<direct>(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2}|noon|midday|midnight))))?$"
)

# Daypart hour windows (start_hour, end_hour) for schedule/availability queries.
DAYPART_SPANS: dict[str, tuple[int, int]] = {
    "morning": (8, 12),
    "afternoon": (12, 17),
    "evening": (17, 21),
    "night": (19, 23),
}

_TRAILING_DAYPART_RE = re.compile(
    r"^(?P<head>.+?)\s+(?:in\s+the\s+|at\s+)?(?P<part>morning|afternoon|evening|night)$"
)
_STANDALONE_DAYPART_RE = re.compile(
    r"^(?:this\s+|later\s+this\s+|today(?:'s)?\s+)?(?P<part>morning|afternoon|evening|night|tonight)$"
)

# Natural time range suffix: "6-7pm", "6:30–7:45pm", "from 2 to 4pm", "14:00-15:30"
_CLOCK_ATOM = r"(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)?|noon|midday|midnight)"
_WHEN_RANGE_RE = re.compile(
    r"^(?:(?P<prefix>.+?)\s+)?"
    r"(?:(?:from|at|between)\s+)?"
    rf"(?P<start>{_CLOCK_ATOM})"
    r"(?P<sep>\s*(?:-|–|—)\s*|\s+(?:to|until|till|through|thru|and)\s+)"
    rf"(?P<end>{_CLOCK_ATOM})$"
)
_ISO_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_duration_minutes(p: str) -> int | None:
    if p in ("half an hour", "a half hour", "half hour", "half-hour"):
        return 30
    if p in ("an hour", "a hour", "one hour"):
        return 60
    m = _DURATION_RE.match(p)
    if not m or (m.group("hours") is None and m.group("minutes") is None):
        return None
    return int(m.group("hours") or 0) * 60 + int(m.group("minutes") or 0)


def _describe_duration(total_minutes: int) -> str:
    h, m = divmod(total_minutes, 60)
    parts = []
    if h:
        parts.append(f"{h} hour{'s' if h != 1 else ''}")
    if m:
        parts.append(f"{m} minute{'s' if m != 1 else ''}")
    return "in " + " ".join(parts)


def _resolve_clock(hour: int, minute: int, ampm: str | None,
                    now: datetime) -> datetime:
    """A bare clock time on its own, e.g. "6pm" or "18:00" or "6" — resolved
    against `now`, not a specific day the caller already picked.

    With am/pm (or a >12 24-hour hour) this is unambiguous: today at that
    time, or tomorrow if today's has already passed. Without am/pm on a
    1-12 hour it's genuinely ambiguous, so this picks the SOONEST future
    occurrence — the same "next occurrence" convention voice assistants use
    for a bare clock time — rather than guessing a meridiem.
    """
    today = datetime(now.year, now.month, now.day, tzinfo=now.tzinfo)
    if hour >= 13 or hour == 0:
        if ampm:
            raise BadWhen(f"({hour} isn't a 12-hour clock hour, so am/pm "
                           "doesn't apply to it)")
        candidate = today.replace(hour=hour, minute=minute)
        return candidate if candidate > now else candidate + timedelta(days=1)
    if ampm:
        h = (hour % 12) + (12 if ampm == "pm" else 0)
        candidate = today.replace(hour=h, minute=minute)
        return candidate if candidate > now else candidate + timedelta(days=1)
    candidates = sorted(
        today.replace(hour=(hour % 12) + (12 if is_pm else 0), minute=minute)
        + timedelta(days=day_offset)
        for day_offset in (0, 1) for is_pm in (False, True))
    for c in candidates:
        if c > now:
            return c
    return candidates[-1]


def _bare_hour_on_a_day(hour: int, day: str, timeword: str | None) -> int:
    """The 24-hour hour for a 0-12 hour said with a day and no am/pm.

    A part-of-day word decides the half of the day: "tomorrow morning at 7" is
    7 AM, "tomorrow evening at 8" and "tonight at 8" are 8 PM. "At 12" is noon,
    except at night, where it is midnight (the caller picks which day's). A
    night's 1 to 4 is the small hours after that midnight: "tonight at 1" is
    1 AM, since 1 PM is no part of a night; 5 and later stay the evening. With
    no such word, an explicit day removes the "nearest future occurrence" trick
    (both readings are equally "in the future"), so fall back to how these
    actually get said out loud: a small bare hour named alongside a day is
    almost always evening ("Monday at 6").
    """
    night = timeword in ("night", "midnight") or (day == "tonight" and timeword is None)
    if hour == 12:
        return 0 if night else 12
    if hour == 0 or timeword == "morning":
        return hour
    if 1 <= hour <= 4 and (timeword == "night" or (day == "tonight" and timeword is None)):
        return hour
    if timeword in ("afternoon", "evening", "night") or day == "tonight":
        return hour + 12
    return hour + (12 if hour <= 7 else 0)


def _resolve_day_clock(m: re.Match, now: datetime) -> datetime:
    """A day word (today/tonight/tomorrow/a weekday), optionally with a
    time-of-day word or an explicit clock time attached."""
    today = datetime(now.year, now.month, now.day, tzinfo=now.tzinfo)
    day, modifier = m.group("day"), m.group("modifier")
    timeword = m.group("timeword")
    clock = m.group("clock") or m.group("direct")

    if day in ("today", "tonight"):
        base = today
    elif day == "tomorrow":
        base = today + timedelta(days=1)
    else:
        offset = (_WEEKDAYS.index(day) - today.weekday()) % 7
        base = today + timedelta(days=offset)
        # "next friday" is the coming Friday, as a period and a reminder read
        # it; said on a Friday, it is the next week's.
        if modifier == "next" and offset == 0:
            base += timedelta(days=7)

    # Midnight named with a night ("tonight at midnight", "friday night at 12")
    # is the one that ends that night: 00:00 of the next day. With only a day
    # ("tomorrow at midnight", "tomorrow midnight") it is 00:00 of that day.
    late = timeword == "night" or (day == "tonight" and timeword in (None, "midnight"))

    if clock and clock.strip() in _CLOCK_WORDS:
        # "tomorrow at noon" is "tomorrow noon": the same hour of the named day.
        dt = base.replace(hour=_TIME_WORD_HOURS[clock.strip()], minute=0)
        if late and clock.strip() == "midnight":
            dt += timedelta(days=1)
    elif clock:
        cm = _CLOCK_RE.match(clock.strip())
        if not cm:
            raise BadWhen(f"(couldn't understand the time {clock!r})")
        hour, minute = int(cm.group("hour")), int(cm.group("minute") or 0)
        if hour > 23 or minute > 59:
            raise BadWhen(f"(couldn't understand the time {clock!r})")
        ampm = cm.group("ampm")
        if hour >= 13:
            if ampm:
                raise BadWhen(f"({hour} isn't a 12-hour clock hour, so am/pm "
                               "doesn't apply to it)")
            h = hour
        elif ampm:
            h = (hour % 12) + (12 if ampm == "pm" else 0)
        else:
            h = _bare_hour_on_a_day(hour, day, timeword)
        dt = base.replace(hour=h, minute=minute)
        # A night's 12 and its small hours (1 to 4) come after the midnight that ends it.
        # Only "tonight" said in those small hours keeps a time still ahead: at
        # 00:30, "tonight at 2" is an hour and a half away, not the next night's.
        if late and not ampm and (hour == 12 or 1 <= h <= 4):
            if day not in ("today", "tonight") or dt <= now:
                dt += timedelta(days=1)
        # So do 12am to 4:59am: "friday night at 1am" is Saturday's 1 AM. Only
        # "tonight" said in those small hours keeps a time still ahead: at 00:30,
        # "tonight at 1am" is half an hour away.
        elif late and ampm == "am" and h <= 4 and (day not in ("today", "tonight") or dt <= now):
            dt += timedelta(days=1)
    elif timeword:
        dt = base.replace(hour=_TIME_WORD_HOURS[timeword], minute=0)
        if late and timeword == "midnight":
            dt += timedelta(days=1)
    elif day == "tonight":
        dt = base.replace(hour=_TIME_WORD_HOURS["tonight"], minute=0)
    else:
        dt = base.replace(hour=9, minute=0)

    # A named WEEKDAY that lands in the past (e.g. "monday" said on a Monday
    # afternoon) means next week's, not a rejected time. "today"/"tonight"/
    # "tomorrow" are left as-is even if past — the caller's own past-time
    # check should surface that honestly rather than silently reinterpreting
    # a day the user explicitly named.
    if day in _WEEKDAYS and dt <= now:
        dt += timedelta(days=7)
    return dt


def _checked_wall_time(value: datetime) -> datetime:
    if not unambiguous_local_time(value):
        raise BadWhen("(ambiguous or nonexistent local clock time; choose another time or provide an explicit UTC offset)")
    return value


def _resolve_named_date_clock(m: re.Match, now: datetime) -> datetime | None:
    """A named month+day (e.g. 'nov 3 at 6pm', '3rd of nov 9am'), optionally with year/timeword/clock."""
    month_word = m.group("month1") or m.group("month2")
    if month_word not in _MONTHS:
        return None
    month = _MONTHS[month_word]
    dom = int(m.group("day1") or m.group("day2"))
    year = int(m.group("year")) if m.group("year") else now.year
    try:
        base = datetime(year, month, dom, tzinfo=now.tzinfo)
    except ValueError:
        raise BadWhen(f"(there is no {calendar.month_name[month]} {dom})") from None
    today = datetime(now.year, now.month, now.day, tzinfo=now.tzinfo)
    if not m.group("year") and base < today:
        try:
            base = base.replace(year=year + 1)
        except ValueError:
            raise BadWhen(f"(there is no {calendar.month_name[month]} {dom} in {year + 1})") from None
    timeword = m.group("timeword")
    clock = m.group("clock") or m.group("direct")
    late = timeword == "night"
    if clock and clock.strip() in _CLOCK_WORDS:
        dt = base.replace(hour=_TIME_WORD_HOURS[clock.strip()], minute=0)
        if late and clock.strip() == "midnight":
            dt += timedelta(days=1)
        return dt
    if clock:
        cm = _CLOCK_RE.match(clock.strip())
        if not cm:
            raise BadWhen(f"(couldn't understand the time {clock!r})")
        hour, minute = int(cm.group("hour")), int(cm.group("minute") or 0)
        if hour > 23 or minute > 59:
            raise BadWhen(f"(couldn't understand the time {clock!r})")
        ampm = cm.group("ampm")
        if hour >= 13:
            if ampm:
                raise BadWhen(f"({hour} isn't a 12-hour clock hour, so am/pm doesn't apply to it)")
            h = hour
        elif ampm:
            h = (hour % 12) + (12 if ampm == "pm" else 0)
        else:
            h = _bare_hour_on_a_day(hour, "", timeword)
        dt = base.replace(hour=h, minute=minute)
        if late and not ampm and (hour == 12 or 1 <= h <= 4):
            dt += timedelta(days=1)
        elif late and ampm == "am" and h <= 4:
            dt += timedelta(days=1)
        return dt
    if timeword:
        dt = base.replace(hour=_TIME_WORD_HOURS[timeword], minute=0)
        if late and timeword == "midnight":
            dt += timedelta(days=1)
        return dt
    return base.replace(hour=9, minute=0)


def resolve_daypart_span(period: str, *, now: datetime | None = None,
                         forward: bool = True) -> tuple[float, float, int | None, int | None, str]:
    """Resolve `period` plus an optional trailing/standalone daypart into
    ``(start_epoch, end_epoch, day_start_hour, day_end_hour, label)``.

    Phrases like 'tomorrow afternoon', 'friday morning', 'this evening',
    'tonight', or 'next week morning' return the day(s)' epoch bounds AND the
    daypart's ``(start_hour, end_hour)``. Phrases with no daypart ('tomorrow',
    'this week', '2026-10-15') return ``day_start_hour=None, day_end_hour=None``.
    """
    now = now or datetime.now()
    p = " ".join((period or "").strip().lower().split())
    p = re.sub(r"[?!.,]+$", "", p)
    if not p:
        raise BadPeriod("(period was empty)")

    if (m := _STANDALONE_DAYPART_RE.match(p)):
        part = m.group("part")
        span_key = "night" if part == "tonight" else part
        start_h, end_h = DAYPART_SPANS[span_key]
        lo, hi, _ = resolve_span("today", now=now, forward=forward)
        label = "tonight" if part == "tonight" else f"today {part}"
        return lo, hi, start_h, end_h, label

    if (m := _TRAILING_DAYPART_RE.match(p)):
        head, part = m.group("head").strip(), m.group("part")
        if head in ("this", "today", "today's"):
            head = "today"
        start_h, end_h = DAYPART_SPANS[part]
        lo, hi, label = resolve_span(head, now=now, forward=forward)
        return lo, hi, start_h, end_h, f"{label} {part}"

    lo, hi, label = resolve_span(period, now=now, forward=forward)
    return lo, hi, None, None, label


def _parse_clock_atom(token: str) -> tuple[int, int, str | None, bool]:
    """Parse one clock endpoint into (hour, minute, ampm, is_word)."""
    t = token.strip().lower()
    if t in ("noon", "midday"):
        return 12, 0, "pm", True
    if t == "midnight":
        return 12, 0, "am", True
    cm = _CLOCK_RE.match(t)
    if not cm:
        raise BadWhen(f"(couldn't understand the time {token!r})")
    hour, minute = int(cm.group("hour")), int(cm.group("minute") or 0)
    if hour > 23 or minute > 59:
        raise BadWhen(f"(couldn't understand the time {token!r})")
    ampm = cm.group("ampm")
    if (hour >= 13 or hour == 0) and ampm:
        raise BadWhen(f"({hour} isn't a 12-hour clock hour, so am/pm doesn't apply to it)")
    return hour, minute, ampm, False


def _to_24h(hour: int, ampm: str | None) -> int:
    if hour >= 13 or hour == 0:
        return hour
    if ampm == "pm":
        return (hour % 12) + 12
    if ampm == "am":
        return hour % 12
    return hour


def _resolve_range_base(prefix: str, now: datetime) -> tuple[datetime, str, str | None]:
    """Resolve the optional day/date/daypart prefix of a time range into
    ``(base_midnight_dt, day_word, timeword)``."""
    p = " ".join(prefix.strip().lower().split())
    p = re.sub(r"^(?:on|for)\s+", "", p)
    p = re.sub(r",$", "", p).strip()
    if not p:
        return datetime(now.year, now.month, now.day, tzinfo=now.tzinfo), "", None

    if _ISO_DATE_PREFIX_RE.match(p):
        try:
            d = datetime.fromisoformat(p)
        except ValueError:
            raise BadWhen(f"(couldn't understand the date {prefix!r})") from None
        return datetime(d.year, d.month, d.day, tzinfo=now.tzinfo), p, None

    if (m := _DAY_CLOCK_RE.match(p)) and not m.group("clock") and not m.group("direct"):
        dt = _resolve_day_clock(m, now)
        base = datetime(dt.year, dt.month, dt.day, tzinfo=now.tzinfo)
        return base, m.group("day"), m.group("timeword")

    if (m := _NAMED_DATE_CLOCK_RE.match(p)) and not m.group("clock") and not m.group("direct"):
        dt = _resolve_named_date_clock(m, now)
        if dt is not None:
            base = datetime(dt.year, dt.month, dt.day, tzinfo=now.tzinfo)
            return base, p, m.group("timeword")

    if p in ("morning", "afternoon", "evening", "night"):
        return datetime(now.year, now.month, now.day, tzinfo=now.tzinfo), "", p

    # Fallback: resolve_period forward (handles "mon", "this fri", "the 15th", etc.)
    try:
        lo, _, _ = resolve_period(p, now=now, forward=True)
    except BadPeriod:
        raise BadWhen(f"(couldn't understand the day {prefix!r})") from None
    d = datetime.fromtimestamp(lo, tz=now.tzinfo)
    return datetime(d.year, d.month, d.day, tzinfo=now.tzinfo), p, None


def resolve_when_range(when: str, *, now: datetime | None = None
                       ) -> tuple[datetime, int | None, str]:
    """Parse a natural start+end time range like ``'tomorrow 6-7pm'``,
    ``'friday 2:30-4pm'``, ``'11-1pm'``, or ``'2026-10-15 14:00-15:30'`` into
    ``(start_dt, duration_min, label)``.

    For a single-moment phrase (e.g. ``'tomorrow at 3pm'``, ``'in 30 minutes'``,
    or an ISO timestamp like ``'2026-10-15T14:00:00-07:00'``), delegates to
    ``resolve_when`` and returns ``(start_dt, None, label)``.
    """
    now = now or datetime.now()
    raw = (when or "").strip()
    if not raw:
        raise BadWhen("(when was empty)")

    # Never split an ISO datetime (which contains '-' in YYYY-MM-DD and offsets like -07:00).
    # Require 'T' (or no trailing -HH:MM after a space) so '2026-10-15 14:00-15:30' is parsed
    # as a time range rather than a Python 3.11+ UTC-15:30 offset.
    from service.tasks.temporal import normalize_iso_datetime
    is_space_clock_range = bool(re.match(r"^\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}$", raw))
    iso_dt = None
    if not is_space_clock_range:
        try:
            iso_dt = datetime.fromisoformat(normalize_iso_datetime(raw))
        except ValueError:
            iso_dt = None
    if iso_dt is not None:
        if iso_dt.tzinfo is None:
            iso_dt = _checked_wall_time(iso_dt)
        return iso_dt, None, iso_dt.strftime("%a %b %-d at %-I:%M %p")

    p = " ".join(raw.lower().split())
    m = _WHEN_RANGE_RE.match(p)
    if m:
        prefix = (m.group("prefix") or "").strip()
        s_tok, e_tok, sep = m.group("start").strip(), m.group("end").strip(), m.group("sep")
        # Require an unambiguous clock signal so phrases like "in 1 hour and 30 minutes"
        # or bare numbers without context never misparse as a clock range.
        has_clock_hint = (
            any(k in tok for tok in (s_tok, e_tok) for k in ("am", "pm", ":", "noon", "midday", "midnight"))
            or sep.strip() in ("to", "until", "till", "through", "thru")
            or bool(prefix)
            or p.startswith(("from ", "at ", "between "))
        )
        # Guard against "1 and 2" or duration phrases like "1 hour and 30 minutes"
        if sep.strip() == "and" and not p.startswith("between ") and not re.search(r"\bbetween\s+", p):
            has_clock_hint = False
        if has_clock_hint:
            sh, sm, sampm, s_word = _parse_clock_atom(s_tok)
            eh, em, eampm, e_word = _parse_clock_atom(e_tok)
            base, day_word, timeword = _resolve_range_base(prefix, now)
            has_day = bool(day_word)

            # Determine 24-hour start and end hours cleanly.
            if sampm is not None or sh >= 13 or sh == 0:
                s24 = _to_24h(sh, sampm)
            elif eampm is not None and 1 <= sh <= 12:
                # Propagate end's meridiem ("6-7pm" -> 6pm..7pm), flipping start to
                # the opposite meridiem if start > end ("11-1pm" -> 11am..1pm), while
                # rejecting identical endpoints like "6-6pm".
                if (sh, sm) == (eh, em):
                    raise BadWhen(f"(end time in {when!r} must be after start time)")
                e24_cand = _to_24h(eh, eampm)
                s24_same = _to_24h(sh, eampm)
                if (s24_same, sm) < (e24_cand, em):
                    s24 = s24_same
                else:
                    other = "am" if eampm == "pm" else "pm"
                    s24 = _to_24h(sh, other)
            elif has_day or timeword:
                s24 = _bare_hour_on_a_day(sh, day_word, timeword)
            else:
                resolved_s = _resolve_clock(sh, sm, None, now)
                base = datetime(resolved_s.year, resolved_s.month, resolved_s.day, tzinfo=now.tzinfo)
                s24 = resolved_s.hour

            if eampm is not None or eh >= 13 or eh == 0:
                e24 = _to_24h(eh, eampm)
            else:
                # End lacks am/pm: pick the soonest meridiem strictly after start.
                cands = sorted(
                    ((eh % 12) + (12 if is_pm else 0), em, day_off)
                    for day_off in (0, 1) for is_pm in (False, True)
                    if (day_off, (eh % 12) + (12 if is_pm else 0), em) > (0, s24, sm)
                )
                if not cands:
                    raise BadWhen(f"(couldn't resolve end time in {when!r})")
                e24 = cands[0][0]

            start_dt = base.replace(hour=s24, minute=sm)
            # No explicit day: if start already passed today, move to tomorrow (like _resolve_clock).
            if not has_day and start_dt <= now:
                start_dt += timedelta(days=1)
            # Named weekday landing in the past rolls to next week (like _resolve_day_clock).
            if day_word in _WEEKDAYS and start_dt <= now:
                start_dt += timedelta(days=7)

            end_base = datetime(start_dt.year, start_dt.month, start_dt.day, tzinfo=start_dt.tzinfo)
            end_dt = end_base.replace(hour=e24, minute=em)
            if end_dt <= start_dt:
                # Allow overnight wrap (e.g. "11pm-1am") when end clock is genuinely different.
                if (e24, em) != (s24, sm):
                    end_dt += timedelta(days=1)
                else:
                    raise BadWhen(f"(end time in {when!r} must be after start time)")

            start_dt = _checked_wall_time(start_dt)
            end_dt = _checked_wall_time(end_dt)
            duration_min = int(round((end_dt.timestamp() - start_dt.timestamp()) / 60))
            if duration_min <= 0 or duration_min > 1440:
                raise BadWhen(f"(range duration in {when!r} is out of bounds)")
            label = (f"{start_dt:%a %b %-d, %-I:%M %p}–{end_dt:%-I:%M %p}"
                     if end_dt.date() == start_dt.date()
                     else f"{start_dt:%a %b %-d, %-I:%M %p}–{end_dt:%a %b %-d, %-I:%M %p}")
            return start_dt, duration_min, label

    dt, label = resolve_when(when, now=now)
    return dt, None, label


def resolve_when(when: str, *, now: datetime | None = None
                 ) -> tuple[datetime, str]:
    """(absolute_datetime, human_label) for a spoken delivery-time phrase.
    See the module docstring for the vocabulary and the failure this closes.
    """
    now = now or datetime.now()
    p = " ".join((when or "").strip().lower().split())
    if not p:
        raise BadWhen("(when was empty)")

    if (minutes := _parse_duration_minutes(p)) is not None:
        if minutes <= 0:
            raise BadWhen(f"(couldn't understand the duration in {when!r})")
        # Durations name elapsed time, including through a clock transition.
        dt = datetime.fromtimestamp(now.timestamp() + minutes * 60, tz=now.tzinfo)
        if dt.tzinfo is None and not unambiguous_local_time(dt):
            dt = dt.astimezone()  # retain the selected fold when serialized
        return dt, _describe_duration(minutes)

    if (m := _DAY_CLOCK_RE.match(p)):
        dt = _checked_wall_time(_resolve_day_clock(m, now))
        return dt, dt.strftime("%A %b %-d at %-I:%M %p")

    if (m := _NAMED_DATE_CLOCK_RE.match(p)):
        resolved = _resolve_named_date_clock(m, now)
        if resolved is not None:
            dt = _checked_wall_time(resolved)
            return dt, dt.strftime("%A %b %-d at %-I:%M %p")

    if (m := _CLOCK_WORD_RE.match(p)):
        # On its own, the next noon or the next midnight.
        dt = _checked_wall_time(_resolve_clock(0, 0, None, now) if m.group("word") == "midnight"
                                else _resolve_clock(12, 0, "pm", now))
        return dt, dt.strftime("%a %b %-d at %-I:%M %p")

    if (m := _CLOCK_RE.match(p)):
        hour, minute = int(m.group("hour")), int(m.group("minute") or 0)
        if hour > 23 or minute > 59:
            raise BadWhen(f"(couldn't understand the time {when!r})")
        dt = _checked_wall_time(_resolve_clock(hour, minute, m.group("ampm"), now))
        return dt, dt.strftime("%a %b %-d at %-I:%M %p")

    from service.tasks.temporal import normalize_iso_datetime
    try:
        dt = datetime.fromisoformat(normalize_iso_datetime(when.strip()))
    except ValueError:
        raise BadWhen(
            f"(couldn't understand the time {when!r}. Say it the way the "
            "user did — 'in 10 minutes', 'in 2 hours', 'at 6pm', 'tonight', "
            "'tomorrow morning', 'monday at 9am' — do NOT compute an exact "
            "date/time yourself.)") from None
    if dt.tzinfo is None:
        dt = _checked_wall_time(dt)
    return dt, dt.strftime("%a %b %-d at %-I:%M %p")


# The `when` argument's JSON-schema description, shared by every tool that
# takes a delivery TIME (as opposed to a `period` range) so the vocabulary
# can't drift between them.
WHEN_ARG = {
    "type": "string",
    "description": ("WHEN this should happen, in the user's own WORDS — 'in "
                    "10 minutes', 'in 2 hours', 'at 6pm', 'tonight', "
                    "'tomorrow morning', 'monday at 9am'. Harbor resolves this "
                    "to an exact time in Python. Do NOT compute an ISO date/"
                    "time yourself — date/time arithmetic is exactly what "
                    "you are reliably wrong at, and a 12-hour am/pm slip is "
                    "invisible until the message goes out at the wrong "
                    "time."),
}
