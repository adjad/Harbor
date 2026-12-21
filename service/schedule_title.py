"""Date and time words out of a reminder or event title.

"remind me to text mom after she lands at 2PM tmrow" gives add_reminder a
when_iso for tomorrow 2 PM; the model often also leaves "at 2PM tmrow" in the
title, so the reminder reads "text mom after she lands at 2PM tmrow" at 2 PM
tomorrow (2026-12-09 owner export). Once the time is in when_iso, the words
that said it are noise in the title.

Conservative by construction (0.2.2 Auditor notes):
- only a phrase at the END or START of the title is removed, never one in the
  middle ("Call Tuesday Smith", "Meeting at Noon Cafe" stay whole);
- only when it names the same date or time as when_iso ("at 3pm" goes from a
  15:00 reminder, not from a 09:00 one);
- a capitalised word that is not a weekday or month name is a name, not a time
  ("Tonight Show", "Midnight Mass", "Read Tomorrow and Tomorrow");
- nothing after a recurrence word ("Team sync every Monday");
- a title the user spelled out ("titled …", or in quotes) is kept exactly, and a
  title that would end up empty is kept as it was.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

_TOMORROW = r"(?:tomorrow|tomorow|tommorow|tommorrow|tmrw|tmrow|tmr|tmw|2morrow)"
_DAYPART = r"(?:morning|afternoon|evening|night|tonight)"
# Full names, plus the short forms that are never ordinary words ("sun", "sat",
# "wed" and "mon" are, so they stay).
_WEEKDAY = r"(?:monday|tuesday|tues|wednesday|thursday|thurs|friday|fri|saturday|sunday)"
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_CLOCK = r"(?:\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)|\d{1,2}:\d{2}|noon|midnight)"
_PREP = r"(?:at|on|by|around|for|from|this|next|in the|before|after)"
_PHRASE = (
    rf"(?:{_TOMORROW}\s+{_DAYPART}"
    rf"|(?:this|in the)\s+{_DAYPART}"
    rf"|(?:this|next)\s+{_WEEKDAY}(?:\s+{_DAYPART})?"
    rf"|{_WEEKDAY}\s+{_DAYPART}"
    rf"|{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+of\s+{_MONTH}"
    rf"|{_CLOCK}|{_TOMORROW}|today|tonight|{_WEEKDAY}"
    rf"|(?:at|around|by)\s+\d{{1,2}}(?:\s*o'?clock)?)"
)
_TRAILING = re.compile(rf"(?:^|[\s,;:\-–—]+)((?:{_PREP}\s+)?{_PHRASE})[\s,;:.\-–—]*$", re.I)
_LEADING = re.compile(rf"^\s*((?:{_PREP}\s+)?{_PHRASE})(?![\w'’-])[\s,;:\-–—]*", re.I)
_DANGLING = re.compile(r"\s+(?:at|on|by|around|for|from|this|next|in|before|after|and|every|each)$",
                       re.I)
_RECURRENCE = re.compile(r"\b(?:every|each|weekly|daily|biweekly)\b", re.I)
_LABELLED = re.compile(r"\b(?:titled|called|named|labell?ed|that says|saying)\b", re.I)
_PROPER_OK = re.compile(rf"^(?:{_WEEKDAY}|{_MONTH})$", re.I)
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
# Part of the day -> the clock hours it covers.
_PARTS = {"morning": range(4, 12), "afternoon": range(12, 18), "evening": range(16, 23),
          "night": [*range(17, 24), *range(0, 4)], "tonight": [*range(16, 24), *range(0, 4)]}


def _quoted(title: str, user_text: str) -> bool:
    t = re.escape(title.strip())
    return bool(re.search(rf"[\"“'‘]\s*{t}\s*[\"”'’]", user_text, re.I))


def _parse_when(when_iso: str) -> tuple[date, tuple[int, int] | None] | None:
    when = (when_iso or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?)?.*", when)
    if not m:
        return None
    try:
        day = date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None
    return day, ((int(m[4]), int(m[5])) if m[4] else None)


def clock_of(text: str) -> tuple[int, int] | None:
    """(hour, minute) of an explicit clock phrase: 3pm, 9:30 am, 15:00, noon."""
    t = text.strip().lower()
    if t == "noon":
        return 12, 0
    if t == "midnight":
        return 0, 0
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?", t)
    if not m or (not m[3] and not m[2]):
        return None
    hour, minute = int(m[1]), int(m[2] or 0)
    if m[3]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if m[3].startswith("p") else 0)
    return (hour, minute) if hour < 24 and minute < 60 else None


def _agrees(phrase: str, when: tuple[date, tuple[int, int] | None], today: date) -> bool:
    """Every date or time word in `phrase` names the same moment as when_iso."""
    day, hm = when
    p = re.sub(rf"^{_PREP}\s+", "", phrase.strip().lower())
    words = p.split()
    if re.fullmatch(_CLOCK, p, re.I):
        return hm is not None and clock_of(p) == hm
    if m := re.fullmatch(r"(?:at|around|by)?\s*(\d{1,2})(?:\s*o'?clock)?", phrase.strip().lower()):
        return hm is not None and hm[1] == 0 and hm[0] % 12 == int(m[1]) % 12
    if m := re.fullmatch(rf"({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?", p, re.I) or \
            re.fullmatch(rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+of\s+({_MONTH})", p, re.I):
        mon, dd = (m[1], m[2]) if not m[1].isdigit() else (m[2], m[1])
        return _MONTHS.index(mon[:3].lower()) + 1 == day.month and int(dd) == day.day
    for w in words:
        if w in ("this", "next", "in", "the"):
            continue
        if re.fullmatch(_TOMORROW, w):
            if day != today + timedelta(days=1):
                return False
        elif w in ("today", "tonight"):
            if day != today:
                return False
            if w == "tonight" and hm is not None and hm[0] not in _PARTS["tonight"]:
                return False
        elif re.fullmatch(_WEEKDAY, w):
            if _WEEKDAYS[day.weekday()] != w[:3]:
                return False
        elif w in _PARTS:
            if hm is None or hm[0] not in _PARTS[w]:
                return False
        else:
            return False
    return True


def _capitalised_name(phrase: str) -> bool:
    """A capitalised word in the phrase that only a name would capitalise."""
    return any(w[:1].isupper() and not _PROPER_OK.match(w.rstrip(".")) and not re.match(r"\d", w)
               and w.lower() not in ("am", "pm", "a.m.", "p.m.")
               for w in re.sub(rf"^{_PREP}\s+", "", phrase.strip(), flags=re.I).split())


def strip_schedule_words(title: str, user_text: str = "", when_iso: str = "",
                         today: date | None = None) -> str:
    """`title` without the leading or trailing date/time phrases that when_iso
    already carries. Anything that does not match when_iso stays."""
    if not isinstance(title, str) or not title.strip():
        return title
    if user_text and (_LABELLED.search(user_text) or _quoted(title, user_text)):
        return title
    when = _parse_when(when_iso)
    if when is None:
        return title
    today = today or datetime.now().date()
    out = title.strip()
    for _ in range(4):
        before = out
        m = _TRAILING.search(out)
        head = out[:m.start(1)].split() if m else []
        # "Team sync every Monday": a day after a recurrence word is the recurrence.
        if m and not (head and _RECURRENCE.fullmatch(head[-1])) \
                and not _capitalised_name(m[1]) and _agrees(m[1], when, today):
            out = out[:m.start(1)].rstrip(" ,;:-–—")
        m = _LEADING.match(out)
        # "Sunday Service", "Monday Motivation": a capitalised word right after
        # a leading day or time makes the whole title a name.
        if m and m.end() < len(out) and not _capitalised_name(m[1]) and not out[m.end()].isupper() \
                and _agrees(m[1], when, today):
            out = out[m.end():].lstrip()
        out = _DANGLING.sub("", out).strip()
        if out == before:
            break
    if len(re.sub(r"\W", "", out)) < 2:
        return title
    return out


_EXPLICIT_CLOCK = re.compile(
    r"(?<![\w:])(\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)|\d{1,2}:\d{2}|noon|midnight)(?![\w:])", re.I)


def explicit_clocks(*texts: str) -> set[tuple[int, int]]:
    """Every distinct explicit clock time (3pm, 9:30 am, 15:00, noon) in the texts.
    A bare "at 3" is not explicit and is left out."""
    found = set()
    for text in texts:
        for m in _EXPLICIT_CLOCK.finditer(text or ""):
            if (hm := clock_of(m[1])) is not None:
                found.add(hm)
    return found


_ALIGN_REL_DAY = re.compile(r"\b(today|tonight|tomorrow|tommorow|tommorrow|tmrw|tmrow)\b", re.I)
_ALIGN_OTHER_DATE = re.compile(
    rf"\b(?:{_WEEKDAY}|{_MONTH}\s+\d{{1,2}}|\d{{1,2}}(?:st|nd|rd|th)?\s+of\s+{_MONTH})\b"
    r"|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}\b|\bday\s+after\b|\bin\s+\d+\s+(?:min|hour|day|week)",
    re.I,
)
_ALIGN_CLOCK_COUNT = re.compile(
    r"(?<![\w:])(?:\d{1,2}:\d{2}(?:\s*[ap]\.?m\.?)?|\d{1,2}\s*[ap]\.?m\.?"
    r"|\bat\s+\d{1,2}(?![\w:])|noon|midnight)(?![\w:])",
    re.I,
)
_ALIGN_DAY_BEFORE = re.compile(
    r"\b(?P<day>today|tonight|tomorrow)\b"
    r"(?:\s+(?:in\s+the\s+)?(?P<word>morning|afternoon|evening|night)\b)?"
    r"(?:\s+at\s+(?P<clock>\d{1,2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?|noon|midnight)"
    r"|\s+(?P<direct>\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?|noon|midnight))\b",
    re.I,
)
_ALIGN_DAY_AFTER = re.compile(
    r"(?:\bat\s+(?P<bare>\d{1,2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?)"
    r"|\b(?P<clock>\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?|noon|midnight))"
    r"\s+(?:on\s+)?(?P<day>today|tonight|tomorrow)\b",
    re.I,
)
_ALIGN_OFFSET_SUFFIX = re.compile(r"(?:[Zz]|[+-]\d{2}:?\d{2})$")


def align_schedule_when(when_iso: str, user_text: str, *, now: datetime | None = None) -> str:
    """Repair an LLM-computed when_iso when the user gave one unambiguous relative
    day + clock phrase ('tonight at 9', 'tomorrow at 3pm', 'today at 5:30pm') and
    the model slipped by a day or AM/PM. Multi-day, multi-clock, named-date, and
    date-only inputs are left untouched."""
    if not isinstance(when_iso, str) or not isinstance(user_text, str):
        return when_iso
    from service.tasks.temporal import normalize_iso_datetime
    normalized = normalize_iso_datetime(when_iso)
    parsed = _parse_when(normalized)
    if parsed is None or parsed[1] is None:
        return normalized
    cleaned = re.sub(r"\b(?:tommorow|tommorrow|tmrw|tmrow)\b", "tomorrow",
                     user_text.replace("’", "'"), flags=re.I)
    cleaned = re.sub(r"(?<=\d)\s*([ap])\.\s?m\.?(?=\W|$)", r"\1m", cleaned, flags=re.I)
    rel_days = _ALIGN_REL_DAY.findall(cleaned)
    if len(rel_days) != 1 or _ALIGN_OTHER_DATE.search(cleaned):
        return normalized
    if len(_ALIGN_CLOCK_COUNT.findall(cleaned)) != 1:
        return normalized
    m = _ALIGN_DAY_BEFORE.search(cleaned) or _ALIGN_DAY_AFTER.search(cleaned)
    if not m:
        return normalized
    day_word = m.group("day").lower()
    if m.re is _ALIGN_DAY_BEFORE:
        timeword = (m.group("word") or "").lower()
        clock = (m.group("clock") or m.group("direct") or "").strip().lower()
        phrase = f"{day_word} {timeword} at {clock}" if timeword else f"{day_word} at {clock}"
    else:
        clock = (m.group("bare") or m.group("clock") or "").strip().lower()
        phrase = f"{day_word} at {clock}"
    from service.tools.timeranges import BadWhen, resolve_when
    ref = now or datetime.now()
    try:
        resolved, _ = resolve_when(phrase, now=ref)
    except BadWhen:
        return normalized
    model_day, (model_h, model_m) = parsed
    if model_day == resolved.date() and (model_h, model_m) == (resolved.hour, resolved.minute):
        return normalized
    # Only repair when the clock minute matches, the error is a 12-hour AM/PM
    # flip or a nearby (±2 days) relative-day slip (e.g. "tonight at 9" put on
    # tomorrow), and never rewrite dates far from `ref` (e.g. fixed test dates).
    if (model_m != resolved.minute or (model_h % 12) != (resolved.hour % 12)
            or abs((model_day - resolved.date()).days) > 2):
        return normalized
    # Keep explicit timezone offsets intact only when they already match local wall time;
    # otherwise emit naive local wall time matching add_reminder / add_calendar_event.
    suffix = ""
    if om := _ALIGN_OFFSET_SUFFIX.search(normalized.strip()):
        suffix = om.group(0)
    return resolved.strftime("%Y-%m-%dT%H:%M") + suffix
