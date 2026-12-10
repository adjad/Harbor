"""Date and time words out of a reminder or event title.

"remind me to text mom after she lands at 2PM tmrow" gives add_reminder a
when_iso for tomorrow 2 PM; the model often also leaves "at 2PM tmrow" in the
title, so the reminder reads "text mom after she lands at 2PM tmrow" at 2 PM
tomorrow (2026-12-09 owner export). Once the time is in when_iso, the words
that said it are noise in the title.

Pure and conservative: only whole schedule phrases are removed (clock times,
today/tonight/tomorrow and their misspellings, weekdays, parts of the day,
month-day dates), with the preposition that introduced them. A title the user
spelled out ("titled …", "called …", or in quotes) is kept exactly, and a
title that would end up empty is kept as it was.
"""
from __future__ import annotations

import re

_TOMORROW = r"(?:tomorrow|tomorow|tommorow|tommorrow|tmrw|tmrow|tmr|tmw|2morrow)"
_DAYPART = r"(?:morning|afternoon|evening|night|tonight)"
# Full names, plus the short forms that are never ordinary words ("sun", "sat",
# "wed" and "mon" are, so they stay).
_WEEKDAY = r"(?:monday|tuesday|tues|wednesday|thursday|thurs|friday|fri|saturday|sunday)"
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_CLOCK = r"(?:\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)|\d{1,2}:\d{2}|noon|midnight)"
_PREP = r"(?:at|on|by|around|for|from|this|next|in the|before|after)?"
# Every phrase, with an optional leading preposition. Longest alternatives first.
_PHRASES = [
    rf"{_TOMORROW}\s+{_DAYPART}",
    rf"(?:this|in the)\s+{_DAYPART}",
    rf"(?:this|next)\s+{_WEEKDAY}(?:\s+{_DAYPART})?",
    rf"{_WEEKDAY}\s+{_DAYPART}",
    rf"{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?",
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+of\s+{_MONTH}",
    _CLOCK,
    _TOMORROW,
    r"today|tonight",
    rf"{_WEEKDAY}",
]
_SCHEDULE = re.compile(
    r"(?<![\w'’-])(?:" + _PREP + r"\s+)?(?:" + "|".join(_PHRASES) + r")(?![\w'’-])", re.I)
_EDGE = re.compile(r"^[\s,;:.\-–—]+|[\s,;:\-–—]+$")
_DANGLING = re.compile(r"\s+(?:at|on|by|around|for|from|this|next|in|before|after|and)$", re.I)
# "… at 9" once the other schedule words are gone: a bare hour only at the very end.
_BARE_HOUR = re.compile(r"\s+(?:at|around|by)\s+\d{1,2}(?:\s*o'?clock)?$", re.I)
_LABELLED = re.compile(r"\b(?:titled|called|named|labell?ed|that says|saying)\b", re.I)


def _quoted(title: str, user_text: str) -> bool:
    t = re.escape(title.strip())
    return bool(re.search(rf"[\"“'‘]\s*{t}\s*[\"”'’]", user_text, re.I))


def strip_schedule_words(title: str, user_text: str = "") -> str:
    """`title` without the date/time phrases a when_iso already carries."""
    if not isinstance(title, str) or not title.strip():
        return title
    if user_text and (_LABELLED.search(user_text) or _quoted(title, user_text)):
        return title
    out = _SCHEDULE.sub(" ", title)
    out = re.sub(r"\s{2,}", " ", out).strip()
    for _ in range(3):
        out = _DANGLING.sub("", _BARE_HOUR.sub("", _EDGE.sub("", out))).strip()
    if len(re.sub(r"\W", "", out)) < 2:
        return title
    return out
