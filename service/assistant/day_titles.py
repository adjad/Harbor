"""Times written in a to-do's title, and titles and senders as the Day shows them.

Owner report (0.2.1): a reminder titled like "text mom after she reaches Tulsa at 2PM
tmrow" was given a 25-minute block at the first free slot (9:25 AM), and the Day's
summary quoted the raw title. `parse_title_time` reads the clock time (and the day
word next to it) out of a title so the planner can place the block at that time;
`display_title` is the same title without that phrase, for display only. The raw title
stays the item's identity everywhere (ids, kept-task matching, Reminders completion).

A grouped review block ("Review 6 emails · …") named its senders by raw handles
("mailroom-id"). `readable_sender` gives a name a person reads, never an address or id.

Parsing rules (deliberately conservative; no match is always safe):
- A clock time needs a meridiem ("2PM", "2 pm", "2:30pm", "11 a.m."), "noon"/"midnight",
  or a 24-hour colon time that cannot be read two ways ("14:00", "09:30", "00:15").
  A bare hour ("at 2") or a 12-hour colon time without am/pm ("at 2:30") is NOT read:
  morning or afternoon can't be told, and guessing would place the block wrongly.
- "a"/"p" alone ("@ 3p") only right after "at", "@", "by" or "before".
- "tonight at 8": "tonight" makes a bare hour 1-11 an evening (PM) time.
- "by"/"before" makes the time a deadline (kind "by": the block must END by then);
  otherwise it is a start time (kind "at").
- A day word counts only right next to the time phrase: before it ("tomorrow at 3pm",
  "tonight at 8") or after it ("at 2PM tmrow"). today, tonight, tomorrow, tmrw, tmrow,
  tmr, tmw, weekday names and their usual abbreviations; "tom" only AFTER the time, so
  "call Tom at 3pm" never reads Tom as tomorrow. Weekdays resolve to the next such day
  on or after the reference date.
- Digits glued to letters, "/", "-" or "." on either side are never a time: "room
  2PM-104", "24/7", "Q2", "v2.30pm" stay as written.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo


class TitleTime(NamedTuple):
    date: date          # the day the title names (the reference day when it names none)
    time: time          # the local wall time
    kind: str           # "at" (start then) or "by" (end by then)
    cleaned: str        # the title without the time phrase, for display
    has_day: bool       # the title named the day itself


_WEEKDAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tues": 1, "tue": 1, "wednesday": 2, "wed": 2,
             "thursday": 3, "thurs": 3, "thur": 3, "thu": 3, "friday": 4, "fri": 4,
             "saturday": 5, "sat": 5, "sunday": 6, "sun": 6}
_TOMORROW = ("tomorrow", "tmrw", "tmrow", "tmr", "tmw", "tmmrw", "tomorow", "tommorow", "tommorrow")
_DAY = r"(?:today|tonight|tomorrow|tomorow|tommorow|tommorrow|tmmrw|tmrow|tmrw|tmr|tmw|" + \
       "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r")"
_DAY_AFTER = r"(?:" + _DAY[3:-1] + r"|tom)"

# The time itself. Group names: h, m, mer (am/pm), word (noon/midnight).
_CLOCK = (r"(?:(?P<word>noon|midday|midnight)"
          r"|(?P<h>\d{1,2})(?::(?P<m>[0-5]\d))?\s*(?P<mer>a\.?m\.?|p\.?m\.?|(?<=\d)[ap](?![a-z]))"
          r"|(?P<h24>0\d|1[3-9]|2[0-3]):(?P<m24>[0-5]\d)"
          r"|(?P<bare>\d{1,2}))")
_PATTERN = re.compile(
    r"(?<![\w/.\-])"
    r"(?:(?P<pre_on>on\s+)?(?P<day_before>" + _DAY + r")\s*,?\s+)?"
    r"(?:(?P<conn>at|@|by|before|around|for)\s*)?"
    + _CLOCK +
    r"(?![\w/\-:]|\.\d)"
    r"(?:\s*,?\s+(?:on\s+)?(?P<day_after>" + _DAY_AFTER + r")\b(?!['\w]))?",
    re.I)


def _resolve_day(word: str, ref: date) -> date:
    w = word.casefold()
    if w in ("today", "tonight"):
        return ref
    if w in _TOMORROW or w == "tom":
        return ref + timedelta(days=1)
    target = _WEEKDAYS[w]
    return ref + timedelta(days=(target - ref.weekday()) % 7)


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    # Connective noise the time phrase leaves behind at the end or start: "Call Sam at", "on".
    for _ in range(3):
        text = re.sub(r"(?:\s*[,;:\-–—@]|\s+(?:at|on|by|before|around|for))+\s*$", "", text, flags=re.I).strip()
        text = re.sub(r"^(?:[,;:\-–—@]\s*)+", "", text).strip()
    return text[:1].upper() + text[1:] if text else text


def parse_title_time(title: str, now: float, timezone: str) -> TitleTime | None:
    """The clock time a to-do's title states, or None. ``now`` is the reference the day
    words are read against (when the to-do was written, if known; else now). Pure."""
    text = str(title or "")
    if not text.strip():
        return None
    try:
        ref = datetime.fromtimestamp(float(now), ZoneInfo(timezone)).date()
    except Exception:  # noqa: BLE001 - an unreadable reference reads no time
        return None
    for match in _PATTERN.finditer(text):
        g = match.groupdict()
        conn = (g["conn"] or "").casefold()
        day_word = g["day_before"] or g["day_after"]
        if g["word"]:
            hour, minute = (12, 0) if g["word"].casefold() in ("noon", "midday") else (0, 0)
        elif g["h"] is not None:
            hour, minute = int(g["h"]), int(g["m"] or 0)
            mer = g["mer"].casefold().replace(".", "")
            if len(mer) == 1 and conn not in ("at", "@", "by", "before"):
                continue
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if mer.startswith("p") else 0)
        elif g["h24"] is not None:
            hour, minute = int(g["h24"]), int(g["m24"])
            if hour > 23:
                continue
        else:
            # A bare hour only with "tonight" and a connective: "tonight at 8".
            if not (g["day_before"] or "").casefold() == "tonight" or conn not in ("at", "@", "by", "around"):
                continue
            hour, minute = int(g["bare"]), 0
            if not 1 <= hour <= 11:
                continue
            hour += 12
        kind = "by" if conn in ("by", "before") else "at"
        when = _resolve_day(day_word, ref) if day_word else ref
        if kind == "by" and g["word"] and g["word"].casefold() == "midnight":
            when += timedelta(days=1)          # "by midnight": the end of that day
        cleaned = _clean(text[:match.start()] + " " + text[match.end():])
        if not cleaned:
            cleaned = _clean(text)
        return TitleTime(when, time(hour, minute), kind, cleaned, bool(day_word))
    return None


def anchored_title_time(title: str, *, now: float, created: float | None, timezone: str) -> TitleTime | None:
    """`parse_title_time` with the right reference day. A day word ("tmrow", "fri") is
    read against when the to-do was written (``created``) when that is known, else
    ``now``: a reminder written yesterday saying "tmrow" means today. A title that names
    NO day is always today's (``now``), never its creation day: "Call bank at 2pm"
    written three weeks ago is 2:00 PM today, not three weeks overdue."""
    known = isinstance(created, (int, float)) and not isinstance(created, bool) and created == created \
        and abs(created) != float("inf")
    found = parse_title_time(title, created if known else now, timezone)
    if found is None or found.has_day or not known:
        return found
    today = datetime.fromtimestamp(float(now), ZoneInfo(timezone)).date()
    return found._replace(date=today)


def display_title(title: str, now: float = 0.0, timezone: str = "UTC") -> str:
    """The title as the Day shows it: without a stated time and day word, spaces
    collapsed, first letter capitalised. Unchanged words otherwise (never invented)."""
    found = parse_title_time(title, now, timezone)
    if found:
        return found.cleaned
    text = re.sub(r"\s+", " ", str(title or "")).strip()
    return text[:1].upper() + text[1:] if text else text


def title_timestamp(found: TitleTime, timezone: str) -> float | None:
    """The epoch time of a parsed title time; None on a daylight-saving gap or fold."""
    zone = ZoneInfo(timezone)
    naive = datetime.combine(found.date, found.time)
    stamps = set()
    for fold in (0, 1):
        stamp = naive.replace(tzinfo=zone, fold=fold).timestamp()
        if datetime.fromtimestamp(stamp, zone).replace(tzinfo=None) == naive:
            stamps.add(stamp)
    return stamps.pop() if len(stamps) == 1 else None


def clock_label(stamp: float, timezone: str) -> str:
    return datetime.fromtimestamp(stamp, ZoneInfo(timezone)).strftime("%-I:%M %p")


# --- Sender names -------------------------------------------------------------

_GENERIC_LOCAL = frozenset({
    "noreply", "no-reply", "no_reply", "donotreply", "do-not-reply", "do_not_reply", "mailer-daemon",
    "postmaster", "notifications", "notification", "notify", "alerts", "alert", "info", "hello", "hi",
    "support", "team", "news", "newsletter", "updates", "update", "mail", "mailer", "mailroom", "admin",
    "contact", "service", "services", "help", "billing", "accounts", "account", "office", "reply",
    "bounce", "bounces", "marketing", "messages", "message", "inbox", "system", "auto", "automated"})
_SKIP_LABELS = frozenset({"mail", "email", "e", "m", "em", "news", "info", "mg", "send", "smtp", "notify",
                          "notifications", "mailer", "bounce", "reply", "www", "app", "go", "t", "link"})
_SECOND_LEVEL = frozenset({"co", "com", "ac", "edu", "gov", "org", "net", "ne", "or"})


def _handle_like(token: str) -> bool:
    bare = token.strip("()[]\"'<>,;")
    if not bare:
        return True
    if "@" in bare:
        return True
    if bare.casefold() in _GENERIC_LOCAL and bare == bare.lower():
        return True
    # A lowercase token joined by - _ . or carrying digits is a handle, not a name word.
    return bare == bare.lower() and bool(re.search(r"[\d_.\-]", bare)) and any(c.isalpha() for c in bare)


def _from_address(address: str) -> str:
    local, _, domain = address.strip().strip("<>").partition("@")
    local = local.split("+", 1)[0]
    words = [w for w in re.split(r"[._\-]+", local) if w]
    personal = (words and not any(ch.isdigit() for ch in local) and len(words) <= 3
                and all(w.isalpha() and len(w) >= 2 for w in words)
                and not any(w.casefold() in _GENERIC_LOCAL for w in words)
                and local.casefold() not in _GENERIC_LOCAL and len(words) >= 2)
    if personal:
        return " ".join(w.capitalize() for w in words)
    labels = [l for l in domain.casefold().split(".") if l]
    if len(labels) >= 2:
        labels = labels[:-1]                       # the top-level domain
        if len(labels) >= 2 and labels[-1] in _SECOND_LEVEL:
            labels = labels[:-1]                   # co.uk, edu.au
        for label in reversed(labels):
            if label not in _SKIP_LABELS and any(c.isalpha() for c in label):
                return label.replace("-", " ").title()
    return ""


def readable_sender(sender: str, address: str = "") -> str:
    """A sender's name as a person reads it, or "" when none can be told. Never an
    email address or an opaque id/handle ("mailroom-id"): handle-like tokens are dropped
    from a display name, and a sender with no name is named from its address (the local
    part as words when it reads as a name, else the domain's brand)."""
    text = re.sub(r"\s+", " ", str(sender or "")).strip()
    inner = re.search(r"<([^>]+@[^>]+)>?", text)
    addr = address or (inner.group(1) if inner else "")
    text = re.sub(r"<[^>]*(?:>|$)", " ", text)
    bare_addr = re.search(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+", text)
    if bare_addr and not addr:
        addr = bare_addr.group(0)
    words = [w.strip("\"'()[],;") for w in text.split()]
    kept = [w for w in words if w and not _handle_like(w)]
    name = " ".join(kept).strip(" -–—|:·")
    if name and any(c.isalpha() for c in name):
        return name[:80]
    return _from_address(addr)[:80] if addr else ""
