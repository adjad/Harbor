"""The delegate's fixed question types and every sentence it can say.

Nothing here reads a calendar, a setting or a person's text. Every reply the bot
posts is one of the templates below, filled by `fill()` with only these values:

  name      the owner's first name as configured for the bot (settings.owner_name)
  day       a day name and date ("Thursday, Dec 10"), "today" or "tomorrow"
  ask_day   the same day as the booking form takes it back ("on Dec 10", "today", "tomorrow")
  time      a clock time ("2:30 PM")
  times     a list of clock ranges ("9:00 AM to 10:30 AM and 2:00 PM to 5:00 PM")
  minutes   a duration ("30 minutes", "1 hour")
  zone      the owner's time-zone abbreviation ("PST")
  level     one of LEVELS
  days      working days ("Monday to Friday")
  horizon   "the next two weeks" or "the next N days"
  kinds     the list of what the bot can answer, built from KIND_LINES

`fill()` refuses any other field, and the values are built by code in
service/delegate/engine.py from numbers and fixed words, never from a calendar
entry, a model or the asker's text. No model writes reply text.
"""
from __future__ import annotations

import re
import string

# --- question types ------------------------------------------------------------------------

FREE_NOW = "free_now"
STATUS_NOW = "status_now"
FREE_WINDOWS = "free_windows"
EARLIEST = "earliest"
WORKING_HOURS = "working_hours"
BUSYNESS = "busyness"
AROUND_TODAY = "around_today"
NOTIFY_FREE = "notify_free"
LEAVE_NOTE = "leave_note"
REQUEST_MEETING = "request_meeting"
CANCEL_MEETING = "cancel_meeting"
MOVE_MEETING = "move_meeting"
HELP = "help"
# Mentions booking, cancelling or moving but isn't exactly the request form (a question, a
# hedge, a second clause): the fixed "how to ask" reply, and nothing is done.
MEETING_HOW = "meeting_how"

# Every type the classifier may return. Anything else is OTHER (the fixed line).
ALL = (FREE_NOW, STATUS_NOW, FREE_WINDOWS, EARLIEST, WORKING_HOURS, BUSYNESS, AROUND_TODAY,
       NOTIFY_FREE, LEAVE_NOTE, REQUEST_MEETING, CANCEL_MEETING, MOVE_MEETING, HELP, MEETING_HOW)
OTHER = "other"

# The switches in Settings, and their defaults: the answers that only say free or busy are
# on, the ones that change the owner's calendar are off until the owner turns them on.
# Cancel and move share one switch. Help is always on and has no switch.
TOGGLES = {
    FREE_NOW: True, STATUS_NOW: True, FREE_WINDOWS: True, EARLIEST: True,
    WORKING_HOURS: True, BUSYNESS: True, AROUND_TODAY: True, NOTIFY_FREE: True,
    LEAVE_NOTE: True, REQUEST_MEETING: False, CANCEL_MEETING: False,
}
TOGGLE_OF = {MOVE_MEETING: CANCEL_MEETING, MEETING_HOW: REQUEST_MEETING}

# What the model fallback may return. Never a type that stores text or changes the
# calendar: those are understood only from the fixed patterns.
MODEL_KINDS = (FREE_NOW, STATUS_NOW, FREE_WINDOWS, EARLIEST, WORKING_HOURS, BUSYNESS,
               AROUND_TODAY, HELP)

# The types that answer with the owner's availability (and may be shown in a channel
# when the owner allows it). The rest always answer privately.
AVAILABILITY = frozenset({FREE_NOW, STATUS_NOW, FREE_WINDOWS, EARLIEST, WORKING_HOURS,
                          BUSYNESS, AROUND_TODAY, HELP})


def toggle_for(kind: str) -> str:
    return TOGGLE_OF.get(kind, kind)


# The plain words shown in Settings for each switch (and the help line).
LABELS = {
    FREE_NOW: "Is free right now",
    STATUS_NOW: "Status now (free, busy until a time, or away)",
    FREE_WINDOWS: "Free times today or on a day",
    EARLIEST: "Earliest time to talk",
    WORKING_HOURS: "Working hours and time zone",
    BUSYNESS: "How busy a day or week is (light, moderate or heavy)",
    AROUND_TODAY: "Whether you're around today",
    NOTIFY_FREE: "Tell them when you're free (today only)",
    LEAVE_NOTE: "Leave you a note",
    REQUEST_MEETING: "Ask for a meeting (you approve each one unless you let that person book without asking)",
    CANCEL_MEETING: "Cancel or move a meeting they booked through Harbor",
}

KIND_LINES = {
    FREE_NOW: "whether {name} is free now",
    FREE_WINDOWS: "when {name} is free today or on a day",
    EARLIEST: "the earliest time to talk",
    WORKING_HOURS: "{name}'s working hours",
    BUSYNESS: "how busy a day or week is",
    AROUND_TODAY: "whether {name} is around today",
    NOTIFY_FREE: "telling you when {name} is free",
    LEAVE_NOTE: "leaving a note",
    REQUEST_MEETING: "asking for a meeting",
    CANCEL_MEETING: "cancelling or moving a meeting you booked here",
}

# Fixed status words; the only words a status answer may carry besides a time.
LEVELS = ("light", "moderate", "heavy")

# --- the replies -----------------------------------------------------------------------------

T = {
    # status / free now
    "status_free": "{name} is free right now, until {time}.",
    "status_free_rest": "{name} is free right now.",
    "status_busy": "{name} is busy until {time}.",
    "status_outside": "{name} is outside working hours right now.",
    "status_away": "{name} is away today.",
    # free windows
    "windows": "{name} is free {day}: {times} ({zone}).",
    "windows_none": "{name} has no free time left {day}.",
    "not_working_day": "{name} doesn't work {day}.",
    # earliest
    "earliest": "The earliest {name} is free is {day} at {time} ({zone}), for {minutes}.",
    "earliest_none": "{name} has no free time in {horizon}.",
    # working hours
    "hours": "{name} works {times}, {days} ({zone}).",
    # busyness
    "busy_day": "{day} looks {level} for {name}.",
    "busy_week": "{day} looks {level} for {name}.",
    # around today
    "around_yes": "Yes, {name} is working today.",
    "around_away": "{name} is away today.",
    "around_off": "{name} isn't working today.",
    # notify when free
    "notify_set": "I'll tell you when {name} is free today.",
    "notify_now": "{name} is free right now.",
    "notify_later_free": "{name} is free now.",
    "notify_outside": "{name} isn't working any more today, so I won't be able to tell you today.",
    # notes
    "note_saved": "I'll pass your note to {name}.",
    "note_empty": "Write your note after “leave a note:”, and I'll pass it to {name}.",
    "note_limit": "You've left {name} enough notes for today.",
    # meetings
    "meeting_asked": "I've asked {name} about {minutes} {day} at {time} ({zone}). I'll let you know.",
    "meeting_booked": "Done: {minutes} with {name} {day} at {time} ({zone}).",
    "meeting_accepted": "{name} accepted: {minutes} {day} at {time} ({zone}).",
    "meeting_declined": "{name} can't make {day} at {time}. Try another time.",
    "meeting_no_slot": "{name} has no free {minutes} {day}. Try another day.",
    "meeting_not_free": "{name} isn't free {day} at {time}. Try another time.",
    "meeting_pending": "You already have a request waiting for {name}.",
    "meeting_need_time": "Say a day and a time, for example “book 30 minutes on Friday at 2 PM”.",
    "meeting_propose": "{name} is free {day} at {time} ({zone}). To ask for it, say “book {minutes} {ask_day} at {time}”.",
    "meeting_limit": "You can't ask {name} for more meetings right now.",
    "meeting_failed": "I couldn't add that to {name}'s calendar. {name} has been told.",
    "cancel_done": "I've cancelled your meeting with {name} {day} at {time}.",
    "cancel_none": "I don't have a meeting you booked with {name} through me.",
    "cancel_which": "You have more than one meeting with {name}. Say which day and time, "
                    "for example “cancel my meeting Friday at 2 PM”.",
    "move_which": "You have more than one meeting with {name}, so I can't tell which to move. Cancel "
                  "the one you want to change (for example “cancel my meeting Friday at 2 PM”), then "
                  "book a new time.",
    "cancel_failed": "I couldn't cancel it. {name} has been told.",
    "move_failed": "I couldn't move it. {name} has been told.",
    "move_asked": "I've asked {name} to move your meeting to {day} at {time} ({zone}). I'll let you know.",
    "move_done": "Moved: your meeting with {name} is now {day} at {time} ({zone}).",
    "meeting_how": "To book, say: book 30 minutes Thursday at 2pm. To cancel or move a meeting you "
                   "booked, say: cancel my meeting, or: move my meeting to Friday at 2pm.",
    "cancel_confirm": "To cancel your meeting with {name} {day} at {time}, reply “yes cancel” within 5 minutes.",
    "move_confirm": "To move your meeting with {name} to {day} at {time} ({zone}), reply “yes move” within 5 minutes.",
    # a time asked about directly ("is 2pm Friday ok")
    "at_free": "{name} is free {day} at {time} ({zone}).",
    "at_busy": "{name} is busy {day} at {time} ({zone}).",
    "at_outside": "{name} doesn't work {day} at {time} ({zone}).",
    "move_need_time": "Say the new day or time, for example “move my meeting to Friday at 2 PM”.",
    # Someone the owner hasn't allowed: this one sentence, the same whatever they asked, whatever
    # is switched on and whether or not the owner was asked, then nothing until they're allowed.
    # No name, no list of what the bot does; it does say it is automated.
    "stranger": "I'm an automated assistant. I can only answer people my owner has allowed.",
    # owner approval
    "approved_now": "{name} said I can answer you. Ask me again any time.",
    # Once lasts until the end of the owner's day.
    "approved_once": "{name} said I can answer one question from you today. Ask me again.",
    # limits, bounds and refusals
    "horizon": "I can only help with {horizon}.",
    "kind_off": "{name} hasn't turned that on. I can help with {kinds}.",
    "slow_down": "Please try again in a few minutes.",
    "unknown_calendar": "I can't check {name}'s calendar right now. Try again later.",
    # The help line and the reply to anything else (often a first "hi") say it is automated.
    "help": ("I'm Harbor, {name}'s automated assistant. I can help with {kinds}. "
             "I only share free or busy times, never what's on {name}'s calendar."),
    "other": "I'm Harbor, {name}'s automated assistant. I can only help with {kinds}.",
}

_FIELDS = frozenset({"name", "day", "ask_day", "time", "times", "minutes", "zone", "level", "days",
                     "horizon", "kinds"})
# What a filled value may contain: letters, digits, spaces and the few marks the
# builders use. A value with anything else (a URL, a quote, a newline) is refused.
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9 ,:.'’+\-–]{0,400}$")


class TemplateError(ValueError):
    pass


def fill(key: str, **values: str) -> str:
    """A template filled with checked values. Raises TemplateError on an unknown template,
    a field the template doesn't take, a missing field or an unsafe value."""
    template = T.get(key)
    if template is None:
        raise TemplateError(f"unknown template {key}")
    wanted = {name for _, name, _, _ in string.Formatter().parse(template) if name}
    if not wanted <= _FIELDS or set(values) - wanted or wanted - set(values):
        raise TemplateError(f"fields for {key} don't match")
    for name, value in values.items():
        if not isinstance(value, str) or not _SAFE_VALUE.match(value):
            raise TemplateError(f"unsafe value for {name}")
        if name == "level" and value not in LEVELS:
            raise TemplateError("unknown level")
    text = template.format(**values)
    return text[:1].upper() + text[1:]
