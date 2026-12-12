"""How often a reminder repeats: what the person says, the rule it is stored as (an
RFC 5545 RRULE value, so it can be synced), and how it reads back."""
from __future__ import annotations

import re
from datetime import datetime

from service.providers.calendar import recurrence

_DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_UNITS = {"hour": "HOURLY", "day": "DAILY", "week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}
_WORDS = {"hourly": "every hour", "daily": "every day", "nightly": "every day",
          "weekly": "every week", "biweekly": "every 2 weeks", "fortnightly": "every 2 weeks",
          "monthly": "every month", "quarterly": "every 3 months", "yearly": "every year",
          "annually": "every year", "every morning": "every day", "every evening": "every day",
          "every night": "every day", "every other day": "every 2 days",
          "every other week": "every 2 weeks", "every other month": "every 2 months",
          "every other year": "every 2 years"}
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "eight": 8, "nine": 9, "ten": 10, "twelve": 12}
_NONE = {"", "none", "never", "no", "off", "once", "stop", "don't repeat", "do not repeat"}
_DAY_RE = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)(?:s|nes|rs|ur)?(?:days?)?\b")


def parse(text: str) -> str | None:
    """The rule for "daily", "weekdays", "every 2 weeks", "every Monday and Thursday";
    "" for not repeating; None when it isn't one of those."""
    said = " ".join(str(text or "").strip().lower().rstrip(".").split())
    if said in _NONE:
        return ""
    if said.startswith("freq="):
        try:
            recurrence.next_occurrence(said.upper(), datetime(2026, 1, 1), datetime(2026, 1, 1))
        except ValueError:
            return None
        return said.upper()
    said = _WORDS.get(said, said)
    if re.fullmatch(r"(?:every |on )?(?:week ?days?|working days?|work days?)", said):
        return "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    if re.fullmatch(r"(?:every |on )?weekends?", said):
        return "FREQ=WEEKLY;BYDAY=SA,SU"
    match = re.fullmatch(r"(?:every|each) (?:(\d{1,3}|[a-z]+) )?(hour|day|week|month|year)s?", said)
    if match:
        count = match.group(1)
        number = 1 if count is None else int(count) if count.isdecimal() else _NUMBERS.get(count)
        if not number:
            return None
        rule = "FREQ=" + _UNITS[match.group(2)]
        return rule + (f";INTERVAL={number}" if number > 1 else "")
    match = re.fullmatch(r"(?:(?:every|each|on) )?(other )?(.+)", said)
    names = _DAY_RE.findall(match.group(2)) if match else []
    if names and not re.sub(r"[\s,&]|\b(?:and|every|on)\b", "", _DAY_RE.sub("", match.group(2))):
        days = [day for day in _DAYS if any(day == name[:2].upper() for name in names)]
        return ("FREQ=WEEKLY" + (";INTERVAL=2" if match.group(1) else "")
                + ";BYDAY=" + ",".join(days))
    return None


def normalize(rule: str, start: datetime) -> str:
    """A monthly reminder set on the 29th, 30th or 31st rings on the last day of a
    shorter month instead of skipping it."""
    if re.fullmatch(r"FREQ=MONTHLY(?:;INTERVAL=\d+)?", rule) and start.day > 28:
        days = ",".join(str(day) for day in range(28, start.day + 1))
        return f"{rule};BYMONTHDAY={days};BYSETPOS=-1"
    # Moved to another date: the old "last day of the month" list no longer says which day.
    match = re.fullmatch(r"(FREQ=MONTHLY(?:;INTERVAL=\d+)?);BYMONTHDAY=28(?:,\d+)+;BYSETPOS=-1", rule)
    return normalize(match.group(1), start) if match else rule


def next_after(rule: str, start: datetime, after: datetime) -> datetime | None:
    return recurrence.next_occurrence(rule, start, after)


def describe(rule: str) -> str:
    """ "every weekday", "every 2 weeks", "every Monday and Thursday"; "" when it doesn't repeat."""
    if not rule:
        return ""
    parts = dict(part.split("=", 1) for part in rule.split(";") if "=" in part)
    every = int(parts.get("INTERVAL") or 1)
    days = [day for day in (parts.get("BYDAY") or "").split(",") if day in _DAYS]
    if parts.get("FREQ") == "WEEKLY" and days:
        if days == list(_DAYS[:5]) and every == 1:
            return "every weekday"
        if days == list(_DAYS[5:]) and every == 1:
            return "every weekend"
        names = [_DAY_NAMES[_DAYS.index(day)] for day in days]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        return (f"every {listed}" if every == 1 else f"every other {listed}" if every == 2
                else f"every {every} weeks on {listed}")
    unit = next((word for word, freq in _UNITS.items() if freq == parts.get("FREQ")), "")
    if not unit:
        return "on a repeating schedule"
    return f"every {unit}" if every == 1 else f"every {every} {unit}s"
