"""Repeating events: the dates an RFC 5545 rule names.

Dates are worked out on the wall clock of the event's own zone, so a 9:00 meeting stays at
9:00 across a clock change. A rule this file can't follow exactly raises ``Unsupported``:
a calendar is then reported as incomplete, never filled in with a guess. A malformed rule
raises a plain ``ValueError`` (which ``Unsupported`` also is).

The start of a series is always its first occurrence, whether or not the rule names it, and
COUNT counts it (RFC 5545, 3.8.5.3).
"""
from __future__ import annotations

import re
from calendar import monthrange
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo

from service.providers.calendar import ical

_DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_FREQS = ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")
# Periods in a row with no date before a rule is taken to have no more. The longest real
# gap, 29 February on a given weekday, is 40 years.
_MAX_EMPTY = {"DAILY": 40_000, "WEEKLY": 10_000, "MONTHLY": 5_000, "YEARLY": 500}
_EACH = 4                     # steps one occurrence costs after it was found
_MAX_TIMES = 288              # in one day: every five minutes
_MAX_RULES = 10               # RRULE lines of one event; the standard advises against a second
# What working out dates may cost, in steps of about a microsecond: one event, and everything
# read at once. The busiest real calendars need a fraction of it.
EVENT_STEPS = 300_000
READ_STEPS = 3_000_000


class Unsupported(ValueError):
    """A valid rule this file doesn't follow."""


class TooMuch(Unsupported, ical.ICalError):
    """Working it out costs more than a read may take."""


class Steps:
    """What is left to spend. A read shares one, so many small costs can't add up unseen."""

    def __init__(self, left: int = EVENT_STEPS) -> None:
        self.left = left

    def take(self, number: int) -> None:
        self.left -= number
        if self.left < 0:
            raise TooMuch("Those repeat rules are too long to follow")

    @contextmanager
    def one(self) -> Iterator[Steps]:
        """What one event, or one time zone, may spend of it."""
        own = Steps(min(self.left, EVENT_STEPS))
        given = own.left
        try:
            yield own
        finally:
            self.left -= given - max(0, own.left)


@dataclass(frozen=True)
class Rule:
    freq: str
    interval: int = 1
    count: int | None = None
    until: date | datetime | None = None      # a datetime in UTC is aware
    byday: tuple[tuple[int, int], ...] = ()   # (ordinal or 0, weekday)
    bymonthday: tuple[int, ...] = ()
    byyearday: tuple[int, ...] = ()
    byweekno: tuple[int, ...] = ()
    bymonth: tuple[int, ...] = ()
    bysetpos: tuple[int, ...] = ()
    byhour: tuple[int, ...] = ()
    byminute: tuple[int, ...] = ()
    bysecond: tuple[int, ...] = ()
    wkst: int = 0

    @property
    def has_by(self) -> bool:
        return bool(self.byday or self.bymonthday or self.byyearday or self.byweekno or self.bymonth
                    or self.bysetpos or self.byhour or self.byminute or self.bysecond)


def _numbers(text: str, low: int, high: int, *, signed: bool = False) -> tuple[int, ...]:
    out = set()
    for part in text.split(","):
        if not re.fullmatch(r"[+-]?[0-9]{1,3}" if signed else r"[0-9]{1,3}", part):
            raise ValueError("Not a number in a repeat rule")
        number = int(part)
        if not low <= abs(number) <= high:
            raise ValueError("A number in a repeat rule is out of range")
        out.add(number)
    return tuple(sorted(out))


def _until(text: str) -> date | datetime:
    match = re.fullmatch(r"(\d{4})(\d\d)(\d\d)(?:T(\d\d)(\d\d)(\d\d)(Z)?)?", text, re.ASCII)
    if not match:
        raise ValueError("Not a date in a repeat rule")
    day = date(*map(int, match.group(1, 2, 3)))
    if match.group(4) is None:
        return day
    hour, minute, second = map(int, match.group(4, 5, 6))
    return datetime(day.year, day.month, day.day, hour, minute, min(second, 59),
                    tzinfo=timezone.utc if match.group(7) else None)


def parse_rule(text: str) -> Rule:
    text = str(text or "").strip().upper()
    if text.startswith("RRULE:"):
        text = text[6:]
    if len(text) > 4000:
        raise ValueError("That repeat rule is too long")
    parts: dict[str, str] = {}
    for part in text.split(";"):
        if not part:
            continue
        name, equals, value = part.partition("=")
        if not equals or not value or name in parts:
            raise ValueError("Not a repeat rule")
        parts[name] = value
    freq = parts.pop("FREQ", "")
    if freq in ("SECONDLY", "MINUTELY"):
        raise Unsupported(f"Harbor doesn't follow {freq} rules")
    if freq != "HOURLY" and freq not in _FREQS:
        raise ValueError("A repeat rule needs a frequency")
    if unknown := parts.keys() - {"INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO",
                                  "BYMONTH", "BYSETPOS", "BYHOUR", "BYMINUTE", "BYSECOND", "WKST"}:
        raise Unsupported(f"Harbor doesn't follow {sorted(unknown)[0][:20]} in a repeat rule")
    for name in ("INTERVAL", "COUNT"):
        if name in parts and not (re.fullmatch(r"[0-9]{1,9}", parts[name]) and int(parts[name])):
            raise ValueError(f"{name} must be a whole number above 0")
    if "COUNT" in parts and "UNTIL" in parts:
        raise ValueError("A repeat rule has COUNT or UNTIL, not both")
    days = []
    for part in parts["BYDAY"].split(",") if "BYDAY" in parts else ():
        match = re.fullmatch(r"([+-]?[0-9]{1,2})?(MO|TU|WE|TH|FR|SA|SU)", part)
        if not match or (match.group(1) and not 1 <= abs(int(match.group(1))) <= 53):
            raise ValueError("Not a weekday in a repeat rule")
        days.append((int(match.group(1) or 0), _DAYS[match.group(2)]))
    if "WKST" in parts and parts["WKST"] not in _DAYS:
        raise ValueError("Not a weekday in a repeat rule")

    def numbers(name: str, low: int, high: int, signed: bool = False) -> tuple[int, ...]:
        return _numbers(parts[name], low, high, signed=signed) if name in parts else ()

    rule = Rule(
        freq=freq, interval=int(parts.get("INTERVAL", 1)),
        count=int(parts["COUNT"]) if "COUNT" in parts else None,
        until=_until(parts["UNTIL"]) if "UNTIL" in parts else None,
        byday=tuple(dict.fromkeys(days)), bymonthday=numbers("BYMONTHDAY", 1, 31, True),
        byyearday=numbers("BYYEARDAY", 1, 366, True), byweekno=numbers("BYWEEKNO", 1, 53, True),
        bymonth=numbers("BYMONTH", 1, 12), bysetpos=numbers("BYSETPOS", 1, 366, True),
        byhour=numbers("BYHOUR", 0, 23), byminute=numbers("BYMINUTE", 0, 59),
        bysecond=numbers("BYSECOND", 0, 59), wkst=_DAYS[parts.get("WKST", "MO")])
    # Combinations RFC 5545 gives no meaning to.
    ordinals = any(number for number, _ in rule.byday)
    if ((rule.freq == "HOURLY" and rule.has_by)
            or (rule.byweekno and rule.freq != "YEARLY")
            or (rule.byyearday and rule.freq != "YEARLY")
            or (rule.bymonthday and rule.freq == "WEEKLY")
            or (ordinals and (rule.freq in ("DAILY", "WEEKLY") or rule.byweekno))):
        raise Unsupported("Harbor doesn't follow that combination in a repeat rule")
    if max(1, len(rule.byhour)) * max(1, len(rule.byminute)) * max(1, len(rule.bysecond)) > _MAX_TIMES:
        raise Unsupported("That event repeats more often in a day than Harbor reads")
    return rule


def _week_start(day: date, wkst: int) -> date:
    return day - timedelta(days=(day.weekday() - wkst) % 7)


def _week_one(year: int, wkst: int) -> date:
    """The start of the first week with at least four days in the year."""
    return _week_start(date(year, 1, 4), wkst)


def _week_number(day: date, wkst: int) -> tuple[int, int]:
    """(number, number counted back from the last week of the week's own year)."""
    start = _week_start(day, wkst)
    year = (start + timedelta(days=3)).year
    number = (start - _week_one(year, wkst)).days // 7 + 1
    total = (_week_one(year + 1, wkst) - _week_one(year, wkst)).days // 7
    return number, number - total - 1


def _nth(day: date, first: date, last: date) -> tuple[int, int]:
    """Which one of its weekday `day` is in first..last, from the front and from the back."""
    return (day - first).days // 7 + 1, -((last - day).days // 7 + 1)


def _month_days(rule: Rule, year: int, month: int, start: date) -> list[date]:
    length = monthrange(year, month)[1]
    first, last = date(year, month, 1), date(year, month, length)
    if rule.bymonthday:
        numbers = sorted({n if n > 0 else length + 1 + n for n in rule.bymonthday})
    elif rule.byday:
        numbers = range(1, length + 1)
    else:
        numbers = [start.day]
    days = [date(year, month, n) for n in numbers if 1 <= n <= length]
    if rule.byday:
        days = [day for day in days if any(
            weekday == day.weekday() and (not number or number in _nth(day, first, last))
            for number, weekday in rule.byday)]
    return days


def _year_days(rule: Rule, year: int, start: date) -> list[date]:
    whole_year = rule.byweekno or rule.byyearday
    if not whole_year and (rule.bymonth or rule.bymonthday or not rule.byday):
        # Without BYMONTH, BYMONTHDAY names days of every month, and nothing at all names
        # the start's own day and month.
        months = rule.bymonth or (range(1, 13) if rule.bymonthday else (start.month,))
        return [day for month in months for day in _month_days(rule, year, month, start)]
    first, last = date(year, 1, 1), date(year, 12, 31)
    length = (last - first).days + 1
    byday = rule.byday
    if rule.byweekno and not (byday or rule.bymonthday or rule.byyearday):
        byday = ((0, start.weekday()),)
    days = []
    for offset in range(length):
        day = first + timedelta(days=offset)
        if rule.bymonth and day.month not in rule.bymonth:
            continue
        if rule.byyearday and not {offset + 1, offset - length} & set(rule.byyearday):
            continue
        if rule.bymonthday and not ({day.day, day.day - monthrange(year, day.month)[1] - 1}
                                    & set(rule.bymonthday)):
            continue
        if byday:
            if rule.bymonth:
                span = (date(year, day.month, 1), date(year, day.month, monthrange(year, day.month)[1]))
            else:
                span = (first, last)
            if not any(weekday == day.weekday() and (not number or number in _nth(day, *span))
                       for number, weekday in byday):
                continue
        if rule.byweekno and not set(_week_number(day, rule.wkst)) & set(rule.byweekno):
            continue
        days.append(day)
    return days


def _period(rule: Rule, start: date, index: int) -> list[date]:
    """The dates of the index-th period after the start's own. Raises OverflowError or
    ValueError past the last year there is."""
    step = index * rule.interval
    if rule.freq == "YEARLY":
        return _year_days(rule, start.year + step, start)
    if rule.freq == "MONTHLY":
        year, month = divmod(start.year * 12 + start.month - 1 + step, 12)
        days = _month_days(rule, year, month + 1, start)
    elif rule.freq == "WEEKLY":
        first = _week_start(start, rule.wkst) + timedelta(days=7 * step)
        weekdays = {weekday for _, weekday in rule.byday} or {start.weekday()}
        days = [day for offset in range(7) if (day := first + timedelta(days=offset)).weekday() in weekdays]
    else:
        day = start + timedelta(days=step)
        length = monthrange(day.year, day.month)[1]
        days = [day] if ((not rule.byday or day.weekday() in {weekday for _, weekday in rule.byday})
                         and (not rule.bymonthday
                              or {day.day, day.day - length - 1} & set(rule.bymonthday))) else []
    return [day for day in days if not rule.bymonth or day.month in rule.bymonth]


def _first_period(rule: Rule, start: date, after: date) -> int:
    """A period no later than the one holding `after`, so an old series isn't walked."""
    if rule.freq == "YEARLY":
        gone = after.year - start.year
    elif rule.freq == "MONTHLY":
        gone = (after.year - start.year) * 12 + after.month - start.month
    else:
        gone = (after - start).days // (7 if rule.freq == "WEEKLY" else 1)
    return max(0, gone // rule.interval - 1)


def _cost(rule: Rule) -> int:
    """The steps of finding one period's dates: the days looked at, and what each is held against."""
    lists = 1 + (len(rule.byday) + len(rule.bymonthday) + len(rule.byyearday) + len(rule.byweekno)) // 4
    if rule.freq == "YEARLY":
        months = len(rule.bymonth) or (12 if rule.bymonthday else 1)
        return 2 + (366 if rule.byweekno or rule.byyearday or (rule.byday and not rule.bymonth)
                    else 31 * months) * lists
    return 2 + {"MONTHLY": 31, "WEEKLY": 7}.get(rule.freq, 1) * lists


def walls(rule: Rule, start: datetime, after: datetime | None = None,
          steps: Steps | None = None) -> Iterator[datetime]:
    """The wall-clock times the rule names from `start` on, in order, COUNT and UNTIL
    aside. With `after`, earlier ones may be skipped."""
    if rule.freq == "HOURLY":
        raise Unsupported("Harbor doesn't follow hourly rules here")
    times = [time(hour, minute, second) for hour in rule.byhour or (start.hour,)
             for minute in rule.byminute or (start.minute,) for second in rule.bysecond or (start.second,)]
    index = _first_period(rule, start.date(), after.date()) if after else 0
    empty, steps, cost = 0, steps or Steps(), _cost(rule)
    while empty <= _MAX_EMPTY[rule.freq]:
        steps.take(cost)
        try:
            days = _period(rule, start.date(), index)
        except (OverflowError, ValueError):
            return
        steps.take(len(days) * len(times) * (1 + len(rule.bysetpos) // 4))
        found = [datetime.combine(day, clock) for day in days for clock in times]
        if rule.bysetpos:
            found = [at for number, at in enumerate(found)
                     if {number + 1, number - len(found)} & set(rule.bysetpos)]
        index += 1
        empty = 0 if found else empty + 1
        for at in found:
            if at >= start:
                yield at


def instant(wall: datetime, zone: tzinfo | None) -> float:
    """A wall-clock time as a timestamp. One the clocks skip is read with the offset from
    before the change, one they repeat as the first; without a zone, this computer's."""
    return wall.replace(tzinfo=zone).timestamp()


def _ended(rule: Rule, at: datetime, zone: tzinfo | None, all_day: bool) -> bool:
    until = rule.until
    if until is None:
        return False
    if all_day or not isinstance(until, datetime):
        return at.date() > (until.date() if isinstance(until, datetime) else until)
    if until.tzinfo is not None:
        return instant(at, zone) > until.timestamp()
    return at > until


def series(rule: Rule, start: datetime, *, zone: tzinfo | None = None, all_day: bool = False,
           after: datetime | None = None, steps: Steps | None = None) -> Iterator[datetime]:
    """Every occurrence as a wall-clock time in `zone`, the start first. With `after`,
    earlier ones may be skipped."""
    start = start.replace(microsecond=0)
    if after is None or after <= start or rule.count:
        yield start
        skip = None
    else:
        skip = after
    number, steps = 1, steps or Steps()
    for at in walls(rule, start, None if rule.count else skip, steps):
        steps.take(_EACH)
        if at == start:
            continue
        number += 1
        if (rule.count and number > rule.count) or _ended(rule, at, zone, all_day):
            return
        yield at


def next_occurrence(rrule_text: str, start: datetime, after: datetime) -> datetime | None:
    """The first occurrence strictly after `after`, or None when the series is over.
    `start` and `after` are both naive (this computer's clock) or both aware; the answer
    is like `start`. Raises ValueError for a rule that can't be followed."""
    rule = parse_rule(rrule_text)
    if (start.tzinfo is None) != (after.tzinfo is None):
        raise ValueError("The start and the time after it must both have a time zone, or neither")
    start = start.replace(microsecond=0)
    zone = start.tzinfo
    if rule.freq == "HOURLY":
        # Hours that pass, not hours on the clock.
        first = start.astimezone(timezone.utc) if zone else start
        step = timedelta(hours=rule.interval)
        number = 0 if after < start else ((after.astimezone(timezone.utc) if zone else after) - first) // step + 1
        if rule.count and number >= rule.count:
            return None
        try:
            found = first + number * step
            found = found.astimezone(zone) if zone else found
        except OverflowError:
            return None
        over = number and _ended(rule, found.replace(tzinfo=None), zone, False)
        return None if over else found
    floor = after.astimezone(zone).replace(tzinfo=None) if zone else after
    # A day back: the wall clock can stand still or go back where the time doesn't.
    skip = floor - timedelta(days=1) if floor.year > 1 else None
    for at in series(rule, start.replace(tzinfo=None), zone=zone, after=skip):
        found = at.replace(tzinfo=zone)
        if (found.timestamp() > after.timestamp()) if zone else (found > after):
            return found
    return None


# Events -------------------------------------------------------------------------------

_DAY = 86400.0
_RULE_LINES = ("RRULE", "RDATE", "EXDATE", "EXRULE")


@dataclass(frozen=True)
class Occurrence:
    """One time an event happens. `original` is when the series has it, which a moved
    occurrence no longer starts at."""
    component: ical.Component
    start: float
    end: float
    begins: ical.When
    original: ical.When
    recurring: bool
    override: bool = False                        # it has a component of its own


def _key(at: ical.When, all_day: bool) -> float | date:
    """What names one occurrence of a series: its date in a whole-day one, else its moment."""
    return at.wall.date() if all_day or at.all_day else at.ts


def _whole_days(components: list[ical.Component], zones: ical.Zones) -> bool:
    line = next((part.line("DTSTART") for part in components
                 if not part.line("RECURRENCE-ID") and part.line("DTSTART")), None)
    return line is not None and ical.when(line, zones).all_day


def span(component: ical.Component, zones: ical.Zones) -> tuple[ical.When, float]:
    """When an event starts, and the timestamp it ends at."""
    line = component.line("DTSTART")
    if line is None:
        raise ical.ICalError("An event in that calendar has no start")
    begins = ical.when(line, zones)
    return begins, _end(component, begins, zones)


def _end(component: ical.Component, begins: ical.When, zones: ical.Zones) -> float:
    if line := component.line("DTEND"):
        return max(begins.ts, ical.when(line, zones).ts)
    if text := component.value("DURATION"):
        return max(begins.ts, _later(begins, text))
    return begins.at(begins.wall + timedelta(days=1)).ts if begins.all_day else begins.ts


def _later(begins: ical.When, length: str) -> float:
    days, seconds = ical.duration(length)
    try:
        return begins.at(begins.wall + timedelta(days=days)).ts + seconds
    except OverflowError:
        raise ical.ICalError("That calendar file has a length Harbor can't read") from None


def expand(components: list[ical.Component], zones: ical.Zones, start: float, end: float,
           limit: int = 5000, steps: Steps | None = None) -> list[Occurrence]:
    """Every occurrence of one event (all its components share a UID) overlapping
    [start, end), in order. Raises Unsupported or ICalError rather than leave any out.
    `steps` is what a whole read has left; no event gets more than EVENT_STEPS of it."""
    with (steps or Steps()).one() as own:
        return _expand(components, zones, start, end, limit, own)


def _expand(components: list[ical.Component], zones: ical.Zones, start: float, end: float,
            limit: int, steps: Steps) -> list[Occurrence]:
    masters, overrides = [], {}
    whole_days = _whole_days(components, zones)
    for part in components:
        line = part.line("RECURRENCE-ID")
        if line is None:
            masters.append(part)
            continue
        if "RANGE" in line.params:
            raise Unsupported("Harbor doesn't follow a change to this and later occurrences")
        overrides.setdefault(_key(ical.when(line, zones), whole_days), part)

    def sequence(part: ical.Component) -> int:
        number = part.value("SEQUENCE")
        return int(number) if re.fullmatch(r"[0-9]{1,9}", number) else 0

    out: list[Occurrence] = []

    def keep(item: Occurrence) -> None:
        if item.start < end and (item.end > start or item.start >= start):
            if len(out) >= limit:
                raise Unsupported("That event repeats more often than Harbor reads")
            out.append(item)

    excluded: set[float | date] = set()
    if masters:
        newest = max(map(sequence, masters))
        masters = [part for part in masters if sequence(part) == newest]
        master = masters[0]
        if len(masters) > 1 and len({part.to_bytes() for part in masters}) > 1:
            raise Unsupported("Two events in that calendar share one id")
        begins, finish = span(master, zones)
        if master.line("EXRULE"):
            raise Unsupported("Harbor doesn't follow EXRULE")
        for line in master.lines("EXDATE"):
            for text in line.value.split(","):
                if text.strip():
                    excluded.add(_key(ical.when_text(text, line.params, zones), whole_days))
        recurring = bool(master.line("RRULE") or master.line("RDATE"))
        # A repeat keeps the length in hours (DTEND) or on the clock (DURATION); whole
        # days stay whole days.
        length = master.value("DURATION") if not master.line("DTEND") else ""
        seconds = finish - begins.ts
        days = round(seconds / _DAY)

        def finishes(at: ical.When) -> float:
            if at.all_day:
                return at.at(at.wall + timedelta(days=days)).ts
            return _later(at, length) if length else at.ts + seconds

        seen = set()

        def add(at: ical.When, until: float | None = None) -> None:
            key = _key(at, whole_days)
            # An EXDATE written as a bare date takes out that day's occurrence.
            if key in seen or {key, at.wall.date()} & excluded:
                return
            seen.add(key)
            if key not in overrides and at.wall.date() not in overrides:
                keep(Occurrence(master, at.ts, finishes(at) if until is None else until, at, at, recurring))

        first = datetime.fromtimestamp(max(start - seconds - 3 * _DAY, 0), begins.zone).replace(tzinfo=None)
        if rules := master.lines("RRULE"):
            if len(rules) > _MAX_RULES:
                raise Unsupported("That event has more repeat rules than Harbor reads")
            for line in rules:
                for wall in series(parse_rule(line.value), begins.wall, zone=begins.zone,
                                   all_day=begins.all_day, after=first, steps=steps):
                    at = begins.at(wall)
                    if at.ts >= end:
                        break
                    add(at)
        add(begins)
        for line in master.lines("RDATE"):
            for text in line.value.split(","):
                if not text.strip():
                    continue
                head, slash, tail = text.partition("/")
                at = ical.when_text(head, line.params, zones)
                until = None
                if slash:
                    until = (_later(at, tail) if tail.strip()[:1] in "Pp+-"
                             else ical.when_text(tail, line.params, zones).ts)
                add(at, until)
    for key, part in overrides.items():
        original = ical.when(part.line("RECURRENCE-ID"), zones)
        if {key, original.wall.date()} & excluded:
            continue
        begins, finish = span(part, zones)
        keep(Occurrence(part, begins.ts, finish, begins, original, True, True))
    out.sort(key=lambda item: item.start)
    return out


def exclude(calendar: ical.Component, occurrence: Occurrence, now: float) -> None:
    """Take one occurrence out of the series in `calendar`, leaving the rest alone."""
    zones = ical.Zones(calendar)
    whole_days = _whole_days(calendar.components("VEVENT"), zones)
    key = _key(occurrence.original, whole_days)
    masters = []
    for part in calendar.components("VEVENT"):
        line = part.line("RECURRENCE-ID")
        if line is None:
            masters.append(part)
        elif _key(ical.when(line, zones), whole_days) == key:
            calendar.entries.remove(part)
    for master in masters:
        start = master.line("DTSTART")
        master.add(ical.Line.build("EXDATE", _as_start(occurrence, start, zones), start.params))
        ical.touch(master, now)


def override(calendar: ical.Component, occurrence: Occurrence) -> ical.Component:
    """The component to edit to change one occurrence alone: its own, added when it has
    none, with everything the series has but the rule."""
    if occurrence.override or not occurrence.recurring:
        return occurrence.component
    master = occurrence.component
    start = master.line("DTSTART")
    part = master.clone()
    part.remove(*_RULE_LINES)
    part.add(ical.Line.build("RECURRENCE-ID", _as_start(occurrence, start, ical.Zones(calendar)), start.params))
    calendar.entries.insert(calendar.entries.index(master) + 1, part)
    return part


def _as_start(occurrence: Occurrence, start: ical.Line, zones: ical.Zones) -> str:
    """The occurrence's original time, written the way the series writes its start."""
    text = ical.format_ts(occurrence.original.ts, start, zones)
    if abs(ical.when_text(text, start.params, zones).ts - occurrence.original.ts) >= 1:
        raise ical.ICalError("That time can't be written in this event's time zone")
    return text
