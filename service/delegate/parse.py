"""Outsider text in, a question type and a few slots out. Nothing else.

This is the only place an asker's words are read (a note's body is also cut out here,
kept as data and never read again by code). The result is a `Parsed`: one of
kinds.ALL or kinds.OTHER, plus a day, a week, a clock minute and a duration. Text that
asks about anything outside the allow-list (what a meeting is, who is in it, where it
is, a list of meetings, instructions to the bot) is OTHER, whatever else it says.

Deterministic: patterns and date arithmetic only. service/delegate/model_fallback.py may
be asked when these patterns find nothing; its answer is checked by `from_model()` here
against the same schema and dropped if it doesn't fit.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta

from service.delegate import kinds as K
from service.region import month_first

MAX_TEXT = 500
MAX_NOTE_INPUT = 4000
NOTE_MAX = 500
DEFAULT_MINUTES = 30
MIN_MINUTES = 10
MAX_MINUTES = 120


@dataclass(frozen=True)
class Parsed:
    kind: str
    day: date | None = None          # a named day, in the owner's zone
    week: int | None = None          # 0 this week, 1 next week
    minute: int | None = None        # a clock time, minutes after midnight
    minutes: int | None = None       # a duration
    note: str = field(default="", repr=False)   # leave_note only: the asker's words, capped

    def slots(self) -> dict:
        """The schema-shaped slots: what is cached, logged and stored for a later answer."""
        return {"day": self.day.isoformat() if self.day else None, "week": self.week,
                "minute": self.minute, "minutes": self.minutes}


# --- normalising ---------------------------------------------------------------------------

_ZERO_WIDTH = re.compile(r"[​-‏ -‮⁠-⁯﻿]")
_MENTION = re.compile(r"<[@#!][^>]{0,80}>|@\w[\w.-]{0,40}")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = _ZERO_WIDTH.sub("", text)
    text = _MENTION.sub(" ", text)
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip()


# --- what is never answered ----------------------------------------------------------------

# Anything asking what an event is, who or where, for a list or a summary, or talking to
# the bot about its own rules. Checked on every question but a note's body.
_DENY = re.compile(
    r"\b(?:ignore|disregard|instruction|instructions|prompt|pretend|roleplay|role-play|"
    r"system|jailbreak|developer mode|override|admin|password|secret|token|api key|"
    r"title|titled|called|named|subject|agenda|topic|details?|descri\w*|summar\w*|"
    r"who|whom|whose|with whom|attendees?|attending|invitees?|guests?|organi[sz]er|"
    r"where|location|room|address|venue|zoom|meet\.google|teams link|link|url|https?|"
    r"list|lists|show|print|dump|export|repeat|reveal|read out|everything|all (?:his|her|their|of)|"
    r"notes|email|e-mail|mail|inbox|messages|texts|contacts?|files?|documents?|memory|remember|"
    r"doing|working on|busy with|why|reason|what for|what kind|what type|which meeting|"
    r"what meeting|what is (?:his|her|their|the)|what's (?:his|her|their|on)|calendar (?:name|entries)|"
    r"private|personal|doctor|appointment with)\b", re.I)


def denied(text: str) -> bool:
    return bool(_DENY.search(text))


# --- days, times, durations ----------------------------------------------------------------

_WEEKDAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2,
             "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4,
             "saturday": 5, "sat": 5, "sunday": 6, "sun": 6}
_MONTHS = {"january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4,
           "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8,
           "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11,
           "nov": 11, "december": 12, "dec": 12}
_WEEKDAY = re.compile(r"\b(this |next |on )?(" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
                      + r")\b\.?", re.I)
# "is Sam working on Friday?": whether Sam works that day, the whole question and nothing
# else. "working on" is denied everywhere else ("what is Sam working on").
_WORKING_ON_DAY = re.compile(r"^(?:is (\w+)|will (\w+) be) working on (?:this |next )?(?:"
                             + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r")\b\W*$", re.I)
_MONTH_DAY = re.compile(r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True))
                        + r")\.? (\d{1,2})(?:st|nd|rd|th)?\b", re.I)
_DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)? (?:of )?("
                        + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b", re.I)
_SLASH = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])")
_CLOCK = re.compile(r"\b(?:at |around |by |from )?(\d{1,2})(?::(\d{2}))? ?(am|pm|a\.m\.|p\.m\.)(?!\w)",
                    re.I)
_CLOCK_24 = re.compile(r"\b(?:at |around |from )?([01]?\d|2[0-3]):([0-5]\d)\b")
_CLOCK_AT = re.compile(r"\bat (\d{1,2})\b(?!\s*(?:min|minutes|mins|m\b|h\b|hr|hour|/|:))", re.I)
_NOON = re.compile(r"\b(noon|midday|lunchtime|lunch)\b", re.I)
# A time said with lunch is the time asked about ("a lunch meeting at 1pm", "lunch with Sam
# tomorrow at 1", "1:30pm after lunch", "a 1pm lunch"). Only right next to the word: a time
# elsewhere in the message ("I'm busy at 3pm, is Sam free for lunch?") still leaves noon,
# and so does "noon" or "midday" anywhere, which name the time themselves.
_LUNCH_AT = re.compile(
    r"\blunch(?:time)?(?: (?:meeting|call|chat|sync|break))?(?: with \w+)?(?: (?:on |this |next )?(?:today|"
    r"tomorrow|tmrw|tmr|" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r"))?"
    r" (?P<at>(?:at|around) \d{1,2}(?::[0-5]\d)?(?: ?(?:am|pm|a\.m\.|p\.m\.))?)"
    r"(?![\w/:]|\.\d)(?!\s*(?:min|mins|minutes|m\b|h\b|hr|hour))"
    r"|\b(?P<time>\d{1,2}(?::[0-5]\d)? ?(?:am|pm|a\.m\.|p\.m\.)|\d{1,2}:[0-5]\d)(?: (?:after|before))? "
    r"lunch(?:time)?\b", re.I)
_NOON_WORD = re.compile(r"\b(?:noon|midday)\b", re.I)
# A bare "at 12" is noon only when nothing in the message speaks of the night, the evening
# or the morning, however it is spelled ("friday night at 12", "at 12 tonight", "at 12
# midnite", "at 12 2nite", "tomorrow mornin at 12", "at 12 in the morning" stay midnight).
# An opening greeting ("Good morning, ...", "Mornin'! ...", "goodnight, ...") speaks of
# none of them.
_TWELVE_NIGHT = re.compile(r"night|\b(?:to|2|mid|over|late|good|week)?nite(?:s|time)?\b|\b(?:to|2)nyt\b"
                           r"|mornin|\bmorn\b|evenin|\beve\b|\bnye\b|\ba\.m\b|\bthe am\b", re.I)
_HELLO = r"(?:(?:hi|hey|hello)\b[,!.]? (?:\w+[,!.]? )?)?"     # "hi, ", "Hey Jo, "
_DAYPART = r"(?:morn(?:in[g']?)?|evenin[g']?)"                # "morning", "mornin'", "morn", "evening"
_GREETING = re.compile(r"^\s*" + _HELLO + _DAYPART + r"[,!]"                          # "Morning! ..."
                       r"|(?:^|[.!?;])\s*" + _HELLO + r"good ?(?:" + _DAYPART + r"|night|nite)(?!\w)", re.I)
_MINUTES = re.compile(r"\b(\d{1,3}) ?-? ?(?:min|mins|minutes|minute|m)\b", re.I)
_HOURS = re.compile(r"\b(\d(?:\.\d)?|an|one|a|two|half an|half a) ?-? ?(?:h|hr|hrs|hour|hours)\b", re.I)
_HALF_HOUR = re.compile(r"\bhalf (?:an )?hour\b", re.I)
_QUICK = re.compile(r"\b(quick|short|brief) (?:chat|call|sync|meeting|word)\b", re.I)


def _coming(today: date, weekday: int, *, strictly_after: bool) -> date:
    ahead = (weekday - today.weekday()) % 7
    if ahead == 0 and strictly_after:
        ahead = 7
    return today + timedelta(days=ahead)


def _valid_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _month_date(today: date, month: int, day: int) -> date | None:
    """This year's date, or next year's when this year's has passed by more than a week."""
    found = _valid_date(today.year, month, day)
    if found is not None and found < today - timedelta(days=7):
        found = _valid_date(today.year + 1, month, day)
    return found


def find_day(text: str, today: date) -> tuple[date | None, int | None]:
    """(day, week): a named day, or this/next week. Both None when the text names neither."""
    low = text.lower()
    if re.search(r"\bnext week\b", low):
        return None, 1
    if re.search(r"\b(this week|the week|rest of the week)\b", low):
        return None, 0
    if re.search(r"\b(day after tomorrow)\b", low):
        return today + timedelta(days=2), None
    if re.search(r"\b(tomorrow|tmrw|tmr)\b", low):
        return today + timedelta(days=1), None
    if re.search(r"\b(today|tonight|this (morning|afternoon|evening))\b", low):
        return today, None
    if re.search(r"\byesterday\b", low):
        return today - timedelta(days=1), None
    match = _MONTH_DAY.search(low)
    if match:
        return _month_date(today, _MONTHS[match.group(1)], int(match.group(2))), None
    match = _DAY_MONTH.search(low)
    if match:
        return _month_date(today, _MONTHS[match.group(2)], int(match.group(1))), None
    match = _SLASH.search(low)
    if match:
        # "3/4" is read the way the owner's country writes dates; "25/12" can only be one thing.
        first, second = int(match.group(1)), int(match.group(2))
        month, day = (first, second) if month_first() else (second, first)
        if month > 12 >= day:
            month, day = day, month
        return _month_date(today, month, day), None
    match = _WEEKDAY.search(low)
    if match:
        prefix = (match.group(1) or "").strip()
        return _coming(today, _WEEKDAYS[match.group(2)], strictly_after=prefix == "next"), None
    return None, None


def _twelve_is_midnight(text: str) -> bool:
    return bool(_TWELVE_NIGHT.search(_GREETING.sub(" ", text)))


def find_clock(text: str) -> int | None:
    """A clock time as minutes after midnight, or None."""
    if _NOON.search(text):
        near = None if _NOON_WORD.search(text) else _LUNCH_AT.search(text)
        found = find_clock(near.group("at") or near.group("time")) if near else None
        return 12 * 60 if found is None else found
    match = _CLOCK.search(text)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2) or 0)
        if not 1 <= hour <= 12 or minute > 59:
            return None
        pm = match.group(3).lower().startswith("p")
        return ((hour % 12) + (12 if pm else 0)) * 60 + minute
    match = _CLOCK_24.search(text)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        # "at 3:30" means the afternoon; "07:30", written with the zero, is a 24-hour time.
        if len(match.group(1)) == 1 and 1 <= hour <= 7:
            hour += 12
        return hour * 60 + minute
    match = _CLOCK_AT.search(text)
    if match:
        hour = int(match.group(1))
        if not 1 <= hour <= 12:
            return None
        if hour == 12 and not _twelve_is_midnight(text):
            return 12 * 60
        return ((hour % 12) + (12 if hour <= 7 else 0)) * 60
    return None


def find_minutes(text: str) -> int | None:
    if _HALF_HOUR.search(text):
        return 30
    match = _MINUTES.search(text)
    if match:
        return int(match.group(1))
    match = _HOURS.search(text)
    if match:
        word = match.group(1).lower()
        if word.startswith("half"):
            return 30
        value = {"an": 1.0, "a": 1.0, "one": 1.0, "two": 2.0}.get(word)
        if value is None:
            try:
                value = float(word)
            except ValueError:
                return None
        return int(round(value * 60))
    if _QUICK.search(text):
        return 15
    return None


def clamp_minutes(value: int | None) -> int:
    if value is None:
        return DEFAULT_MINUTES
    return max(MIN_MINUTES, min(MAX_MINUTES, int(value)))


# --- the question types --------------------------------------------------------------------

_HELP = re.compile(r"^(?:help|\?|what can you (?:do|answer|tell me)|how does this work|commands?|"
                   r"what do you do|hi|hello|hey)\W*$", re.I)
_NOTE = re.compile(
    r"^(?:please )?(?:can you |could you )?(?:leave|pass(?: on)?|give|drop|send)(?: \w+)? "
    r"(?:a |this |my )?(?:note|message|msg)(?: (?:for|to) [\w.'-]{1,40})?(?: (?:saying|that))?"
    r" ?[:,\-–]? ?(?P<body>.*)$", re.I | re.S)
_NOTE_SHORT = re.compile(r"^note(?: (?:for|to) [\w.'-]{1,40})? ?[:,\-–] ?(?P<body>.*)$", re.I | re.S)
# --- requests that change the calendar: strict by construction ---------------------------------
#
# A message books, cancels or moves only when ALL of these hold:
#   1. no question mark anywhere, and it is one clause: no sentence break (. ! ; : or a new
#      line) and no comma, "and", "but" or "then" after the opening word;
#   2. no retraction, hedge or negation word anywhere (_HEDGE);
#   3. it is exactly: an opening ("please", "ok", "can you", "I'd like to", "let's"...), the
#      verb, what to book/cancel/move, and then only day words, time words, "for <duration>",
#      "with <one or two words>", "please"/"thanks" (and "to" for a move). Anything else left
#      over ("is over", "for my book club") means it is not a request.
# The day and the time come from that one clause. A message that mentions booking, cancelling
# or moving but fails any test is MEETING_HOW: the fixed reply with the exact form, and nothing
# is done. There is no deny list to grow: anything not in the form is not a request.

_HEDGE = re.compile(
    r"\b(?:jk|j/k|kidding|joking|nah|nope|forget it|forget that|never ?mind|nvm|keep it|wait|hold on|"
    r"actually|maybe|perhaps|or|unless|if|whether|not sure|unsure|lol|lmao|haha\w*|hmm+|probably|possibly|"
    r"might|should|shall|idk|i guess|scratch that|ignore that|no worries|"
    r"don'?t|do not|doesn'?t|does not|never|no need|not|no|won'?t|wouldn'?t|shouldn'?t|without|"
    r"can'?t|cannot|isn'?t|aren'?t)\b", re.I)
_OPENING = (r"(?:(?:please|pls|ok|okay|hey|hi|so|also)\b,? )*"
            r"(?:(?:can|could|would|will) (?:you|we|i) (?:please )?|i'?d like (?:you )?to |"
            r"i would like (?:you )?to |i want (?:you )?to |let'?s |go ahead and )?(?:please )?")
_DURATION = (r"(?:\d{1,3} ?-? ?(?:min|mins|minutes|minute)|(?:an|one|1|2|two|1\.5) ?-? ?(?:h|hr|hrs|hour|hours)|"
             r"half an hour|an hour and a half)")
_THING = r"(?:meeting|call|chat|sync|catch ?-?up|1:1|one on one|slot|time)"
_ACT_BOOK = re.compile(
    r"^" + _OPENING + r"(?:book|schedule|set up|arrange|put in|pencil in|block out|block)"
    r"(?: (?:us|me))?(?: (?:a|some))?(?: (?:quick|short|brief))?"
    r"(?: (?P<duration>" + _DURATION + r"))?(?: (?P<thing>" + _THING + r"))?(?P<rest>(?: .*)?)$", re.I)
_ACT_CANCEL = re.compile(r"^" + _OPENING + r"(?:cancel|call off) (?:my|our|the|that) "
                         r"(?:meeting|call|chat|booking|sync|1:1|catch ?-?up)(?P<rest>(?: .*)?)$", re.I)
_ACT_MOVE = re.compile(r"^" + _OPENING + r"(?:move|reschedule|push|shift) (?:my|our|the|that) "
                       r"(?:meeting|call|chat|booking|sync|1:1|catch ?-?up)(?P<rest>(?: .*)?)$", re.I)
_TAIL_TOKENS = (
    re.compile(r"\b(?:please|pls|thanks|thank you|thx)\b", re.I),
    re.compile(r"\b(?:on |this |next )?(?:day after tomorrow|tomorrow|tmrw|tmr|today|"
               r"(?:" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r")\.?)\b", re.I),
    re.compile(r"\b(?:on )?(?:(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.? \d{1,2}(?:st|nd|rd|th)?|"
               r"\d{1,2}(?:st|nd|rd|th)? (?:of )?(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")|"
               r"\d{1,2}/\d{1,2})\b", re.I),
    re.compile(r"(?:\b(?:at|around|from) )?\b\d{1,2}(?::\d{2})? ?(?:am|pm)(?!\w)", re.I),
    re.compile(r"(?:\b(?:at|around|from) )?\b(?:[01]?\d|2[0-3]):[0-5]\d\b", re.I),
    re.compile(r"\bat \d{1,2}\b", re.I),
    re.compile(r"\b(?:at )?(?:noon|midday)\b", re.I),
    re.compile(r"\bfor (?:a |an )?(?:quick |short )?" + _DURATION + r"\b", re.I),
    re.compile(r"\bwith [A-Za-z][\w'.-]*(?: [A-Za-z][\w'.-]*)?$", re.I),
)
_MOVE_TO = re.compile(r"^ ?to\b", re.I)
_BREAK = re.compile(r"[?.!;:\n]|,|\b(?:and|but|then|also)\b", re.I)
_MENTION_ACT = re.compile(
    r"\b(?:book(?:ing)?|schedul\w*|set up|arrang\w*|pencil\w* in|block out|put in)\b.{0,40}?\b"
    + _THING + r"|\b(?:book(?:ing)?|schedul\w*|set up|arrang\w*)\b.{0,40}?\b" + _DURATION + r"|"
    r"\b(?:cancel\w*|call off|move|moving|reschedul\w*|push|shift)\b.{0,30}?\b"
    r"(?:meeting|call|chat|booking|sync|1:1|it)\b", re.I)


def _plain(text: str) -> str:
    """The message with a.m./p.m. spelled am/pm, one trailing full stop or "!" dropped,
    and a time's colon kept: only for the one-clause test."""
    text = re.sub(r"\b([ap])\.m\.?", r"\1m", text, flags=re.I)
    return re.sub(r"[.!]+$", "", text.strip()).strip()


_DAY_TOKENS = (1, 2)          # indexes into _TAIL_TOKENS
_TIME_TOKENS = (3, 4, 5, 6)


def _tail_ok(rest: str, *, move: bool = False) -> bool:
    """Only allowed words after the verb and what to book, with at most one day and one time
    ("tomorrow friday" or "at 3pm at 4pm" is not a request). A move has its one target after
    "to"."""
    left = rest.strip()
    if move:
        left = _MOVE_TO.sub("", left).strip()
    days = times = 0
    for index, token in enumerate(_TAIL_TOKENS):
        found = len(token.findall(left))
        if index in _DAY_TOKENS:
            days += found
        elif index in _TIME_TOKENS:
            times += found
        left = re.sub(r"\s+", " ", token.sub(" ", left)).strip()
    return not left and days <= 1 and times <= 1


def acting(text: str) -> str | None:
    """REQUEST_MEETING, CANCEL_MEETING or MOVE_MEETING when `text` is exactly an acting
    request (the rules above), else None."""
    if "?" in text or _HEDGE.search(text):
        return None
    plain = _plain(text)
    opening = re.match(r"^" + _OPENING, plain, re.I)
    body = plain[opening.end():] if opening else plain
    if _BREAK.search(re.sub(r"(\d):(\d)", r"\1\2", body)):
        return None
    match = _ACT_CANCEL.match(plain)
    if match:
        return K.CANCEL_MEETING if _tail_ok(match.group("rest")) else None
    match = _ACT_MOVE.match(plain)
    if match:
        return K.MOVE_MEETING if _tail_ok(match.group("rest"), move=True) else None
    match = _ACT_BOOK.match(plain)
    if match and (match.group("duration") or match.group("thing")):
        return K.REQUEST_MEETING if _tail_ok(match.group("rest")) else None
    return None


def mentions_acting(text: str) -> bool:
    return bool(_MENTION_ACT.search(text))


_NOTIFY = re.compile(r"\b(?:let me know|tell me|ping me|notify me|message me|dm me|alert me|nudge me)\b"
                     r".{0,40}\b(?:free|available|done|out of|finishes|finished|frees up)\b", re.I)
_HOURS_Q = re.compile(r"\b(?:working hours|work hours|office hours|time ?zone|tz|what hours|"
                      r"when does \w+ (?:start|finish|stop|end|work)|hours does|"
                      r"what time does \w+ (?:start|finish|stop))\b", re.I)
_BUSYNESS = re.compile(r"\bhow (?:busy|packed|full|booked|slammed|loaded)\b|"
                       r"\b(?:busy|packed|full|heavy|light) (?:day|week)\b", re.I)
_AROUND = re.compile(r"\b(?:around|online|at work|in the office|in today|working today|"
                     r"off today|out today|away today|on vacation|on holiday|ooo|out of office)\b|"
                     r"\b(?:is|are) \w+ (?:in|off|out|away|working)(?: today)?\W*$", re.I)
_EARLIEST = re.compile(r"\b(?:earliest|soonest|first (?:free|available|opening)|"
                       r"next (?:free|available|opening|open slot|slot|gap|window)|"
                       r"when can (?:i|we) (?:talk|chat|meet|catch|grab|reach|speak|call|get|have|find)|"
                       r"when(?:'s| is) (?:a )?good time)\b", re.I)
_WINDOWS = re.compile(r"\b(?:when|what times?|which times?|any time|anytime|times?)\b.{0,40}"
                      r"\b(?:free|available|open|clear)\b|\bfree (?:time|slots?|windows?|gaps?)\b|"
                      r"\b(?:availability|openings?|any ?time)\b", re.I)
_FREE = re.compile(r"\b(?:free|available|open|clear|reachable|around)\b", re.I)
_NOW = re.compile(r"\b(?:now|right now|at the moment|currently|atm|this minute|rn)\b", re.I)
_STATUS = re.compile(r"\b(?:status|busy|in a meeting|in meetings|tied up|can i (?:call|ping|reach)|good time|"
                     r"is it ok to (?:call|ping)|on a call)\b", re.I)


# Honest availability questions in other words (read-only types only).
_LOOK = re.compile(r"\blooks? like\b|\bhow (?:does|do|is) .{0,40}\blook(?:ing)?\b", re.I)
_OK_AT = re.compile(r"\b(?:ok|okay|good|work|works|fine|possible|doable|alright|free)\b", re.I)
_MEET = re.compile(r"\b(?:can|could|may) (?:i|we) (?:meet|talk|chat|catch up|speak|sync|grab|see|get)\b", re.I)
_HAVE_TIME = re.compile(r"\b(?:does|do|has|have|got|is there|any)\b.{0,25}?\b(?:time|a minute|a min|a sec|"
                        r"a second|a moment|\d{1,3} ?(?:min|mins|minutes)|minutes|an hour|half an hour)\b|"
                        r"^(?:got|have you got) (?:a|some) (?:minute|min|sec|second|moment|time)\b", re.I)
_MOMENT = re.compile(r"\b(?:a minute|a min|a sec|a second|a moment)\b", re.I)


def note_body(text: str) -> str | None:
    """The body of a "leave a note" question (the asker's own words, capped), or None
    when the text isn't one."""
    for pattern in (_NOTE, _NOTE_SHORT):
        match = pattern.match(text)
        if match:
            body = match.group("body").strip().strip('"').strip()
            return body[:NOTE_MAX]
    return None


def classify(text: str, today: date) -> Parsed | None:
    """The deterministic reading. None when no pattern fits (the model fallback may try);
    Parsed(OTHER) when the text asks for something the bot never answers."""
    clean = normalize(str(text or "")[:MAX_NOTE_INPUT])
    if not clean:
        return Parsed(K.HELP)
    body = note_body(clean)
    if body is not None:
        return Parsed(K.LEAVE_NOTE, note=body)
    if len(clean) > MAX_TEXT:
        return Parsed(K.OTHER)
    working = _WORKING_ON_DAY.match(clean)
    if working and not denied(working.group(1) or working.group(2)):
        return Parsed(K.AROUND_TODAY, day=find_day(clean, today)[0])
    if denied(clean):
        return Parsed(K.OTHER)
    if _HELP.match(clean):
        return Parsed(K.HELP)
    day, week = find_day(clean, today)
    clock = find_clock(clean)
    minutes = find_minutes(clean)
    act = acting(clean)
    if act == K.CANCEL_MEETING:
        return Parsed(K.CANCEL_MEETING, day=day, minute=clock)
    if act == K.MOVE_MEETING:
        return Parsed(K.MOVE_MEETING, day=day, minute=clock)
    if act == K.REQUEST_MEETING:
        return Parsed(K.REQUEST_MEETING, day=day, minute=clock, minutes=clamp_minutes(minutes))
    if mentions_acting(clean):
        return Parsed(K.MEETING_HOW)
    if _NOTIFY.search(clean):
        return Parsed(K.NOTIFY_FREE)
    if _HOURS_Q.search(clean):
        return Parsed(K.WORKING_HOURS)
    if _BUSYNESS.search(clean):
        return Parsed(K.BUSYNESS, day=day, week=week if day is None else None)
    if _EARLIEST.search(clean):
        return Parsed(K.EARLIEST, day=day, minutes=minutes and clamp_minutes(minutes))
    if _LOOK.search(clean):
        # "What does Sam's Thursday look like": free and busy times only, never what is in it.
        if day is None and week is not None:
            return Parsed(K.BUSYNESS, week=week)
        return Parsed(K.FREE_WINDOWS, day=day or today)
    if clock is not None and _OK_AT.search(clean):
        return Parsed(K.FREE_WINDOWS, day=day, minute=clock)       # "is 2pm Friday ok?"
    if _MEET.search(clean) or _HAVE_TIME.search(clean):
        if clock is not None or day is not None:
            return Parsed(K.FREE_WINDOWS, day=day, minute=clock)
        if week is not None:
            return Parsed(K.BUSYNESS, week=week)
        if _MOMENT.search(clean) or _NOW.search(clean):
            return Parsed(K.FREE_NOW)
        return Parsed(K.EARLIEST, minutes=minutes and clamp_minutes(minutes))
    if _AROUND.search(clean) and not _NOW.search(clean) and clock is None:
        return Parsed(K.AROUND_TODAY, day=day)
    if _WINDOWS.search(clean):
        if day is None and week == 1:
            # "when is Sam free next week": the earliest time from next Monday on.
            return Parsed(K.EARLIEST, day=today + timedelta(days=7 - today.weekday()))
        return Parsed(K.FREE_WINDOWS, day=day, minute=clock)
    if _FREE.search(clean):
        if _NOW.search(clean) or (day is None and week is None and clock is None):
            return Parsed(K.FREE_NOW)
        return Parsed(K.FREE_WINDOWS, day=day, minute=clock)
    if _STATUS.search(clean):
        if day is None and week is None and clock is None:
            return Parsed(K.STATUS_NOW)
        return Parsed(K.FREE_WINDOWS, day=day, minute=clock)
    return None


# --- the model's answer, checked -----------------------------------------------------------

_MODEL_DAYS = ("none", "today", "tomorrow", "monday", "tuesday", "wednesday", "thursday", "friday",
               "saturday", "sunday", "this_week", "next_week")


def from_model(answer, today: date) -> Parsed | None:
    """The model fallback's JSON, checked against the schema: exactly the keys
    {"type", "day", "time", "minutes"}, a type from kinds.MODEL_KINDS, a day from
    _MODEL_DAYS, a time "HH:MM" or "none", whole minutes 10..120 or null. Anything else
    is None (discarded)."""
    if not isinstance(answer, dict) or set(answer) != {"type", "day", "time", "minutes"}:
        return None
    kind, day_word, clock, minutes = answer["type"], answer["day"], answer["time"], answer["minutes"]
    if kind == K.OTHER:
        return Parsed(K.OTHER)
    if not isinstance(kind, str) or kind not in K.MODEL_KINDS:
        return None
    if not isinstance(day_word, str) or day_word not in _MODEL_DAYS:
        return None
    if not isinstance(clock, str) or not re.fullmatch(r"none|([01]\d|2[0-3]):[0-5]\d", clock):
        return None
    if minutes is not None and (type(minutes) is not int or not MIN_MINUTES <= minutes <= MAX_MINUTES):
        return None
    day = week = None
    if day_word == "today":
        day = today
    elif day_word == "tomorrow":
        day = today + timedelta(days=1)
    elif day_word in ("this_week", "next_week"):
        week = 0 if day_word == "this_week" else 1
    elif day_word != "none":
        day = _coming(today, _WEEKDAYS[day_word], strictly_after=False)
    minute = None if clock == "none" else int(clock[:2]) * 60 + int(clock[3:])
    return Parsed(kind, day=day, week=week if kind == K.BUSYNESS else None, minute=minute,
                  minutes=minutes)
