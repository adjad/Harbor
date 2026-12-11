"""Reading and changing iCalendar files (RFC 5545) without losing what Harbor doesn't know.

Every line keeps the exact bytes it came with. An edit replaces only the lines it names;
alarms, attendees, X- properties and other components are written back untouched, because
a calendar server stores whatever is sent as the whole event.
"""
from __future__ import annotations

import re
import threading
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, time as clock, timedelta, timezone, tzinfo
from functools import lru_cache
from itertools import accumulate
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from service.providers.calendar.recurrence import Steps

MAX_BYTES = 5 * 1024 * 1024
MAX_COMPONENTS = 50_000
MAX_DEPTH = 8
PRODID = "-//Harbor//Harbor//EN"


class ICalError(ValueError):
    """Not a calendar file Harbor can read. The text never quotes the file."""


# Lines ------------------------------------------------------------------------------

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_NAME = re.compile(r"[A-Za-z0-9-]+")


def escape(text: str) -> str:
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return text.replace("\n", "\\n")


def unescape(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) in "nN" else m.group(1), text, flags=re.S)


def _param(value: str) -> str:
    """A parameter value as it is written (RFC 6868 for what quotes can't hold)."""
    value = _CONTROL.sub("", str(value).replace("^", "^^").replace("\n", "^n").replace('"', "^'"))
    return f'"{value}"' if re.search(r"[:;,]", value) else value


def fold(line: str) -> bytes:
    """One content line, at most 75 octets a row, never split inside a character."""
    rows, row = [], b""
    for char in line:
        data = char.encode("utf-8", "replace")
        if len(row) + len(data) > 75:
            rows.append(row)
            row = b" "
        row += data
    return b"\r\n".join([*rows, row])


class Line:
    """One property. `raw` is what is written back, folds included."""
    __slots__ = ("raw", "name", "params", "value")

    def __init__(self, raw: bytes, name: str, params: dict[str, str], value: str) -> None:
        self.raw, self.name, self.params, self.value = raw, name, params, value

    @classmethod
    def build(cls, name: str, value: str, params: dict[str, str] | None = None) -> Line:
        """`value` is the finished text: escape() it first when it is a person's words."""
        params = dict(params or {})
        if re.search(r"[\r\n\x00]", value) or not _NAME.fullmatch(name) or not all(
                _NAME.fullmatch(key) for key in params):
            raise ICalError("That can't be written to a calendar")
        head = name + "".join(f";{key}={_param(text)}" for key, text in params.items())
        return cls(fold(f"{head}:{value}"), name.upper(), params, value)

    @classmethod
    def read(cls, rows: list[bytes]) -> Line:
        # Joined as bytes: some programs fold in the middle of a character.
        text = (rows[0] + b"".join(row[1:] for row in rows[1:])).decode("utf-8", "replace")
        raw = b"\r\n".join(rows)
        match = _NAME.match(text)
        if not match:
            return cls(raw, "", {}, "")          # kept, never understood
        params, at = {}, match.end()
        while at < len(text) and text[at] == ";":
            equals = text.find("=", at)
            if equals < 0:
                return cls(raw, "", {}, "")
            name, at, pieces, quoted = text[at + 1:equals].strip().upper(), equals + 1, [], False
            begin = at
            while at < len(text) and (quoted or text[at] not in ";:"):
                if text[at] == '"':
                    pieces.append(text[begin:at])
                    quoted, begin = not quoted, at + 1
                at += 1
            pieces.append(text[begin:at])
            params.setdefault(name, re.sub(r"\^(['n^])", lambda m: {"'": '"', "n": "\n", "^": "^"}[m.group(1)],
                                           "".join(pieces)))
        if at >= len(text) or text[at] != ":":
            return cls(raw, "", {}, "")
        return cls(raw, match.group().upper(), params, text[at + 1:])


class Component:
    """BEGIN:X to END:X: its lines and inner components, in order."""
    __slots__ = ("name", "entries")

    def __init__(self, name: str, entries: list[Line | Component] | None = None) -> None:
        self.name, self.entries = name, entries if entries is not None else []

    def lines(self, name: str | None = None) -> list[Line]:
        return [e for e in self.entries if isinstance(e, Line) and (name is None or e.name == name)]

    def line(self, name: str) -> Line | None:
        return next((e for e in self.entries if isinstance(e, Line) and e.name == name), None)

    def components(self, name: str | None = None) -> list[Component]:
        return [e for e in self.entries if isinstance(e, Component) and (name is None or e.name == name)]

    def value(self, name: str) -> str:
        line = self.line(name)
        return line.value.strip() if line else ""

    def text(self, name: str) -> str:
        line = self.line(name)
        return unescape(line.value) if line else ""

    def set(self, name: str, value: str, params: dict[str, str] | None = None) -> None:
        """Write the property in the place it already has, else after the last one."""
        new, out, done = Line.build(name, value, params), [], False
        for entry in self.entries:
            if isinstance(entry, Line) and entry.name == new.name:
                if not done:
                    out.append(new)
                done = True
            else:
                out.append(entry)
        self.entries = out
        if not done:
            self.add(new)

    def add(self, line: Line) -> None:
        at = next((i for i, e in enumerate(self.entries) if isinstance(e, Component)), len(self.entries))
        self.entries.insert(at, line)

    def remove(self, *names: str) -> None:
        self.entries = [e for e in self.entries if not (isinstance(e, Line) and e.name in names)]

    def clone(self) -> Component:
        # A Line is never changed in place, so copies may share them.
        return Component(self.name, [e.clone() if isinstance(e, Component) else e for e in self.entries])

    def to_bytes(self) -> bytes:
        out: list[bytes] = []
        self._write(out)
        return b"\r\n".join(out) + b"\r\n"

    def _write(self, out: list[bytes]) -> None:
        out.append(b"BEGIN:" + self.name.encode())
        for entry in self.entries:
            if isinstance(entry, Component):
                entry._write(out)
            else:
                out.append(entry.raw)
        out.append(b"END:" + self.name.encode())


def parse_all(data: bytes) -> list[Component]:
    """Every VCALENDAR in a file. A file cut short is refused, not half read."""
    if len(data) > MAX_BYTES:
        raise ICalError("That calendar file is too big")
    data = data.removeprefix(b"\xef\xbb\xbf")
    top = Component("")
    stack, count, rows = [top], 0, []

    def flush() -> None:
        nonlocal count
        if not rows:
            return
        line = Line.read(rows)
        rows.clear()
        if line.name == "BEGIN":
            name = line.value.strip().upper()
            count += 1
            if count > MAX_COMPONENTS or len(stack) > MAX_DEPTH or not _NAME.fullmatch(name):
                raise ICalError("That calendar file is too complicated to read")
            inner = Component(name)
            stack[-1].entries.append(inner)
            stack.append(inner)
        elif line.name == "END":
            if len(stack) < 2 or line.value.strip().upper() != stack.pop().name:
                raise ICalError("That calendar file is damaged")
        elif len(stack) > 1:
            stack[-1].entries.append(line)

    for row in data.split(b"\n"):
        row = row.removesuffix(b"\r")
        if row[:1] in (b" ", b"\t") and rows:
            rows.append(row)
        elif row.strip():
            flush()
            rows.append(row)
    flush()
    if len(stack) != 1:
        raise ICalError("That calendar file is damaged")
    calendars = top.components("VCALENDAR")
    if not calendars:
        raise ICalError("That isn't a calendar file")
    return calendars


def parse(data: bytes) -> Component:
    """The one calendar in a server's answer."""
    calendars = parse_all(data)
    if len(calendars) != 1:
        raise ICalError("That calendar file holds more than one calendar")
    return calendars[0]


# Time zones -------------------------------------------------------------------------

_WINDOWS = {name.strip().casefold(): zone for pair in """
Dateline Standard Time=Etc/GMT+12|UTC-11=Etc/GMT+11|Aleutian Standard Time=America/Adak
Hawaiian Standard Time=Pacific/Honolulu|Marquesas Standard Time=Pacific/Marquesas
Alaskan Standard Time=America/Anchorage|UTC-09=Etc/GMT+9|Pacific Standard Time (Mexico)=America/Tijuana
UTC-08=Etc/GMT+8|Pacific Standard Time=America/Los_Angeles|US Mountain Standard Time=America/Phoenix
Mountain Standard Time (Mexico)=America/Mazatlan|Mountain Standard Time=America/Denver
Yukon Standard Time=America/Whitehorse|Central America Standard Time=America/Guatemala
Central Standard Time=America/Chicago|Easter Island Standard Time=Pacific/Easter
Central Standard Time (Mexico)=America/Mexico_City|Canada Central Standard Time=America/Regina
SA Pacific Standard Time=America/Bogota|Eastern Standard Time (Mexico)=America/Cancun
Eastern Standard Time=America/New_York|Haiti Standard Time=America/Port-au-Prince
Cuba Standard Time=America/Havana|US Eastern Standard Time=America/Indiana/Indianapolis
Turks And Caicos Standard Time=America/Grand_Turk|Paraguay Standard Time=America/Asuncion
Atlantic Standard Time=America/Halifax|Venezuela Standard Time=America/Caracas
Central Brazilian Standard Time=America/Cuiaba|SA Western Standard Time=America/La_Paz
Pacific SA Standard Time=America/Santiago|Newfoundland Standard Time=America/St_Johns
Tocantins Standard Time=America/Araguaina|E. South America Standard Time=America/Sao_Paulo
SA Eastern Standard Time=America/Cayenne|Argentina Standard Time=America/Argentina/Buenos_Aires
Greenland Standard Time=America/Nuuk|Montevideo Standard Time=America/Montevideo
Magallanes Standard Time=America/Punta_Arenas|Saint Pierre Standard Time=America/Miquelon
Bahia Standard Time=America/Bahia|UTC-02=Etc/GMT+2|Azores Standard Time=Atlantic/Azores
Cape Verde Standard Time=Atlantic/Cape_Verde|UTC=UTC|Coordinated Universal Time=UTC
GMT Standard Time=Europe/London|Greenwich Standard Time=Atlantic/Reykjavik
Sao Tome Standard Time=Africa/Sao_Tome|Morocco Standard Time=Africa/Casablanca
W. Europe Standard Time=Europe/Berlin|Central Europe Standard Time=Europe/Budapest
Romance Standard Time=Europe/Paris|Central European Standard Time=Europe/Warsaw
W. Central Africa Standard Time=Africa/Lagos|Jordan Standard Time=Asia/Amman
GTB Standard Time=Europe/Bucharest|Middle East Standard Time=Asia/Beirut|Egypt Standard Time=Africa/Cairo
E. Europe Standard Time=Europe/Chisinau|Syria Standard Time=Asia/Damascus|West Bank Standard Time=Asia/Hebron
South Africa Standard Time=Africa/Johannesburg|FLE Standard Time=Europe/Kiev
Israel Standard Time=Asia/Jerusalem|South Sudan Standard Time=Africa/Juba
Kaliningrad Standard Time=Europe/Kaliningrad|Sudan Standard Time=Africa/Khartoum
Libya Standard Time=Africa/Tripoli|Namibia Standard Time=Africa/Windhoek|Arabic Standard Time=Asia/Baghdad
Turkey Standard Time=Europe/Istanbul|Arab Standard Time=Asia/Riyadh|Belarus Standard Time=Europe/Minsk
Russian Standard Time=Europe/Moscow|E. Africa Standard Time=Africa/Nairobi
Volgograd Standard Time=Europe/Volgograd|Iran Standard Time=Asia/Tehran|Arabian Standard Time=Asia/Dubai
Astrakhan Standard Time=Europe/Astrakhan|Azerbaijan Standard Time=Asia/Baku
Russia Time Zone 3=Europe/Samara|Mauritius Standard Time=Indian/Mauritius
Saratov Standard Time=Europe/Saratov|Georgian Standard Time=Asia/Tbilisi
Caucasus Standard Time=Asia/Yerevan|Afghanistan Standard Time=Asia/Kabul
West Asia Standard Time=Asia/Tashkent|Qyzylorda Standard Time=Asia/Qyzylorda
Ekaterinburg Standard Time=Asia/Yekaterinburg|Pakistan Standard Time=Asia/Karachi
India Standard Time=Asia/Kolkata|Sri Lanka Standard Time=Asia/Colombo|Nepal Standard Time=Asia/Kathmandu
Central Asia Standard Time=Asia/Bishkek|Bangladesh Standard Time=Asia/Dhaka|Omsk Standard Time=Asia/Omsk
Myanmar Standard Time=Asia/Yangon|SE Asia Standard Time=Asia/Bangkok|Altai Standard Time=Asia/Barnaul
W. Mongolia Standard Time=Asia/Hovd|North Asia Standard Time=Asia/Krasnoyarsk
N. Central Asia Standard Time=Asia/Novosibirsk|Tomsk Standard Time=Asia/Tomsk
China Standard Time=Asia/Shanghai|North Asia East Standard Time=Asia/Irkutsk
Singapore Standard Time=Asia/Singapore|W. Australia Standard Time=Australia/Perth
Taipei Standard Time=Asia/Taipei|Ulaanbaatar Standard Time=Asia/Ulaanbaatar
Aus Central W. Standard Time=Australia/Eucla|Transbaikal Standard Time=Asia/Chita
Tokyo Standard Time=Asia/Tokyo|North Korea Standard Time=Asia/Pyongyang|Korea Standard Time=Asia/Seoul
Yakutsk Standard Time=Asia/Yakutsk|Cen. Australia Standard Time=Australia/Adelaide
AUS Central Standard Time=Australia/Darwin|E. Australia Standard Time=Australia/Brisbane
AUS Eastern Standard Time=Australia/Sydney|West Pacific Standard Time=Pacific/Port_Moresby
Tasmania Standard Time=Australia/Hobart|Vladivostok Standard Time=Asia/Vladivostok
Lord Howe Standard Time=Australia/Lord_Howe|Bougainville Standard Time=Pacific/Bougainville
Russia Time Zone 10=Asia/Srednekolymsk|Magadan Standard Time=Asia/Magadan
Norfolk Standard Time=Pacific/Norfolk|Sakhalin Standard Time=Asia/Sakhalin
Central Pacific Standard Time=Pacific/Guadalcanal|Russia Time Zone 11=Asia/Kamchatka
New Zealand Standard Time=Pacific/Auckland|UTC+12=Etc/GMT-12|Fiji Standard Time=Pacific/Fiji
Chatham Islands Standard Time=Pacific/Chatham|UTC+13=Etc/GMT-13|Tonga Standard Time=Pacific/Tongatapu
Samoa Standard Time=Pacific/Apia|Line Islands Standard Time=Pacific/Kiritimati
tzone://Microsoft/Utc=UTC
""".replace("\n", "|").split("|") if pair.strip() for name, zone in [pair.split("=", 1)]}
# Files in the zone database that aren't one named place.
_NOT_ZONES = {"localtime", "posixrules", "factory"}


@lru_cache(maxsize=512)
def named_zone(tzid: str) -> str | None:
    """The IANA name a TZID means, or None."""
    tzid = tzid.strip()

    def iana(name: str) -> str | None:
        if not name or len(name) > 80 or name.casefold() in _NOT_ZONES:
            return None
        try:
            return ZoneInfo(name).key
        except Exception:   # noqa: BLE001 - a name that is a folder, a path or a damaged file
            return None

    if found := iana(tzid):
        return found
    if found := _WINDOWS.get(tzid.casefold()):
        return found
    if tzid.startswith("/"):                     # /mozilla.org/20050126_1/Europe/Berlin
        parts = tzid.strip("/").split("/")
        for at in range(1, len(parts)):
            if found := iana("/".join(parts[at:])):
                return found
    return None


def _offset(text: str) -> timedelta:
    match = re.fullmatch(r"([+-])(\d\d)(\d\d)(\d\d)?", text.strip(), re.ASCII)
    if not match or int(match.group(2)) > 23 or int(match.group(3)) > 59:
        raise ICalError("That calendar file has a time zone Harbor can't read")
    length = timedelta(hours=int(match.group(2)), minutes=int(match.group(3)), seconds=int(match.group(4) or 0))
    return -length if match.group(1) == "-" else length


class FileZone(tzinfo):
    """A zone a file describes itself, as the moments its offset changes."""

    def __init__(self, name: str, changes: list[tuple[datetime, timedelta, timedelta]]) -> None:
        self.name = name
        self._changes = changes                  # (moment in UTC, offset before, offset after)
        # When each change has happened: in UTC, and on the wall clock for either fold. As
        # zoneinfo reads them: the first of a repeated hour, and a skipped one by the offset
        # before the change, unless fold says the other.
        self._utc = [moment for moment, _, _ in changes]
        self._wall = [list(accumulate((moment + pick(before, after) for moment, before, after in changes), max))
                      for pick in (max, min)]

    def _after(self, number: int) -> timedelta:
        """The offset once that many changes have happened."""
        return self._changes[number - 1][2] if number else self._changes[0][1]

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return self._after(0)
        return self._after(bisect_right(self._wall[dt.fold], dt.replace(tzinfo=None, fold=0)))

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return self.name

    def fromutc(self, dt: datetime) -> datetime:
        utc = dt.replace(tzinfo=None)
        offset = self._after(bisect_right(self._utc, utc))
        wall = (utc + offset).replace(tzinfo=self)
        return wall if wall.utcoffset() == offset else wall.replace(fold=1)


_made: OrderedDict[bytes, FileZone | None] = OrderedDict()
_made_lock = threading.Lock()


def _file_zone(data: bytes, steps: Steps) -> FileZone | None:
    """The zone a file describes. The last ones are kept, so only a new one costs anything."""
    with _made_lock:
        if data in _made:
            _made.move_to_end(data)
            return _made[data]
    with steps.one() as own:
        try:
            zone = _make_zone(data, own)
        except OverflowError:
            zone = None
        except ValueError as exc:
            from service.providers.calendar.recurrence import TooMuch
            if isinstance(exc, TooMuch):
                raise
            zone = None
    with _made_lock:
        _made[data] = zone
        while len(_made) > 64:
            _made.popitem(last=False)
    return zone


def _make_zone(data: bytes, steps: Steps) -> FileZone | None:
    from service.providers.calendar import recurrence
    zone = parse_all(data)[0].components("VTIMEZONE")[0]
    changes = []
    for part in (zone.components("STANDARD") + zone.components("DAYLIGHT"))[:40]:
        before, after = _offset(part.value("TZOFFSETFROM")), _offset(part.value("TZOFFSETTO"))
        first = _stamp(part.value("DTSTART"))
        onsets = [first]
        for line in part.lines("RDATE"):
            onsets += [_stamp(text) for text in line.value.split(",")]
        for line in part.lines("RRULE"):
            rule = recurrence.parse_rule(line.value)
            if rule.freq != "YEARLY":
                raise ICalError("That calendar file has a time zone Harbor can't read")
            for at in recurrence.series(rule, first, zone=timezone(before), after=datetime(1969, 1, 1),
                                        steps=steps):
                if at.year > 2100:
                    break
                onsets.append(at)
        changes += [(at - before, before, after) for at in set(onsets)]
    changes.sort(key=lambda change: change[0])
    return FileZone(zone.value("TZID"), changes) if changes else None


class Zones:
    """The time zones one file uses. `steps` is what the read has left (recurrence.Steps)."""

    def __init__(self, calendar: Component | None = None, steps: Steps | None = None) -> None:
        self._steps = steps
        self._described = {zone.value("TZID"): zone
                           for zone in (calendar.components("VTIMEZONE") if calendar else ())}
        self._known: dict[str, tuple[tzinfo | None, str, bool]] = {}

    def get(self, tzid: str) -> tuple[tzinfo | None, str, bool]:
        """(zone, name, whether it is one Harbor knows). An unknown one reads as floating."""
        if tzid not in self._known:
            self._known[tzid] = self._find(tzid)
        return self._known[tzid]

    def _find(self, tzid: str) -> tuple[tzinfo | None, str, bool]:
        if name := named_zone(tzid):
            return ZoneInfo(name), name, True
        if described := self._described.get(tzid.strip()):
            if name := named_zone(described.value("X-LIC-LOCATION") or "-"):
                return ZoneInfo(name), name, True
            if self._steps is None:
                from service.providers.calendar.recurrence import READ_STEPS, Steps
                self._steps = Steps(READ_STEPS)
            if zone := _file_zone(Component("VCALENDAR", [described]).to_bytes(), self._steps):
                return zone, tzid.strip(), True
        return None, "floating", False


# Dates ------------------------------------------------------------------------------

@dataclass(frozen=True)
class When:
    """A date, or a time on the clock of `zone` (this computer's when None)."""
    value: datetime | date
    zone: tzinfo | None = None
    zone_name: str = "floating"
    known: bool = True                           # False: a zone nobody describes

    @property
    def all_day(self) -> bool:
        return not isinstance(self.value, datetime)

    @property
    def wall(self) -> datetime:
        return self.value if isinstance(self.value, datetime) else datetime.combine(self.value, clock())

    @property
    def ts(self) -> float:
        try:
            return self.wall.replace(tzinfo=self.zone).timestamp()
        except (OverflowError, OSError, ValueError):
            raise ICalError("That calendar file has a date Harbor can't read") from None

    def at(self, wall: datetime) -> When:
        return When(wall.date() if self.all_day else wall, self.zone, self.zone_name, self.known)


def _stamp(text: str) -> datetime:
    match = re.fullmatch(r"(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z?", text.strip(), re.ASCII | re.I)
    try:
        if not match:
            raise ValueError
        *parts, second = map(int, match.groups())
        return datetime(*parts, min(second, 59))
    except ValueError:
        raise ICalError("That calendar file has a date Harbor can't read") from None


def when_text(text: str, params: dict[str, str], zones: Zones) -> When:
    text = text.strip()
    if re.fullmatch(r"\d{8}", text, re.ASCII):
        return When(_stamp(text + "T000000").date())
    at = _stamp(text)
    if text[-1] in "zZ":
        return When(at, timezone.utc, "UTC")
    if tzid := params.get("TZID"):
        return When(at, *zones.get(tzid))
    return When(at)


def when(line: Line, zones: Zones) -> When:
    return when_text(line.value, line.params, zones)


def duration(text: str) -> tuple[int, int]:
    """(days, seconds): a day is a day on the clock, the rest is time that passes."""
    match = re.fullmatch(r"([+-])?P(?:(\d{1,6})W)?(?:(\d{1,6})D)?(?:T(?:(\d{1,6})H)?(?:(\d{1,7})M)?(?:(\d{1,9})S)?)?",
                         text.strip().upper(), re.ASCII)
    if not match or not any(match.groups()[1:]):
        raise ICalError("That calendar file has a length Harbor can't read")
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in match.groups()[1:])
    sign = -1 if match.group(1) == "-" else 1
    return sign * (weeks * 7 + days), sign * (hours * 3600 + minutes * 60 + seconds)


def format_ts(ts: float, like: Line | None, zones: Zones) -> str:
    """`ts` written the way `like` writes its own time: same zone, same kind."""
    if like is None or like.value.strip()[-1:] in ("z", "Z"):
        return datetime.fromtimestamp(round(ts), timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    sample = when(like, zones)
    wall = datetime.fromtimestamp(round(ts), sample.zone)
    return wall.strftime("%Y%m%d" if sample.all_day else "%Y%m%dT%H%M%S")


def set_time(component: Component, name: str, ts: float, zones: Zones, like: Line | None = None) -> None:
    """Change one date property, in its own zone (or `like`'s when it isn't there). Raises
    when that zone's clock can't say the time: the second pass of a repeated hour."""
    line = component.line(name) or like
    component.set(name, format_ts(ts, line, zones), line.params if line else None)
    if abs(when(component.line(name), zones).ts - ts) >= 1:
        raise ICalError("That time can't be written in this event's time zone")


def touch(component: Component, now: float, *, sequence: bool = True) -> None:
    """The bookkeeping every change makes."""
    stamp = format_ts(now, None, Zones())
    component.set("DTSTAMP", stamp)
    component.set("LAST-MODIFIED", stamp)
    if sequence:
        number = component.value("SEQUENCE")
        component.set("SEQUENCE", str(int(number) + 1 if re.fullmatch(r"[0-9]{1,9}", number) else 1))


def describe_zone(name: str, around: float) -> Component | None:
    """A VTIMEZONE for an IANA zone, good for the year either side of `around`."""
    try:
        zone = ZoneInfo(name)
    except Exception:   # noqa: BLE001 - see named_zone
        return None

    def offset(ts: int) -> timedelta:
        return datetime.fromtimestamp(ts, zone).utcoffset()

    def sign(length: timedelta) -> str:
        seconds = int(length.total_seconds())
        hours, rest = divmod(abs(seconds), 3600)
        return f"{'-' if seconds < 0 else '+'}{hours:02}{rest // 60:02}" + (f"{rest % 60:02}" if rest % 60 else "")

    def part(ts: int, before: timedelta) -> Component:
        local = datetime.fromtimestamp(ts, zone)
        onset = datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None) + before
        return Component("DAYLIGHT" if local.dst() else "STANDARD", [
            Line.build("DTSTART", onset.strftime("%Y%m%dT%H%M%S")), Line.build("TZOFFSETFROM", sign(before)),
            Line.build("TZOFFSETTO", sign(local.utcoffset())), Line.build("TZNAME", escape(local.tzname() or name))])

    day = 86400
    start = int(around) - 400 * day
    parts = []
    for low in range(start, start + 800 * day, day):
        high = low + day
        if offset(low) == offset(high):
            continue
        before = offset(low)
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if offset(middle) == before else (low, middle)
        parts.append(part(high, before))
    if not parts:
        parts = [part(start, offset(start))]
    return Component("VTIMEZONE", [Line.build("TZID", name), *parts])


# New events and to-dos ----------------------------------------------------------------

def _document(zone: Component | None, inner: Component) -> bytes:
    head: list[Line | Component] = [Line.build("VERSION", "2.0"), Line.build("PRODID", PRODID),
                                    Line.build("CALSCALE", "GREGORIAN")]
    return Component("VCALENDAR", [*head, *([zone] if zone else []), inner]).to_bytes()


def _put_time(component: Component, name: str, ts: float, zone_name: str) -> bool:
    """In the named zone when its clock can say the time, else in UTC."""
    if zone_name:
        like = Line.build(name, "19700101T000000", {"TZID": zone_name})
        try:
            set_time(component, name, ts, Zones(), like)
            return True
        except ICalError:
            component.remove(name)
    component.set(name, format_ts(ts, None, Zones()))
    return False


def _new(kind: str, uid: str, title: str, now: float) -> Component:
    stamp = format_ts(now, None, Zones())
    return Component(kind, [Line.build("UID", escape(uid)), Line.build("DTSTAMP", stamp),
                            Line.build("CREATED", stamp), Line.build("LAST-MODIFIED", stamp),
                            Line.build("SEQUENCE", "0"), Line.build("SUMMARY", escape(title))])


def _zone_name(name: str) -> str:
    found = named_zone(name) if name else None
    return found if found and found != "UTC" else ""


def build_event(uid: str, title: str, *, start: float = 0, end: float = 0, date_text: str = "",
                time_zone: str = "", location: str = "", notes: str = "", url: str = "",
                extra: dict[str, str] | None = None, now: float) -> bytes:
    """A new event: one whole day when `date_text` (YYYY-MM-DD) is given, else timed."""
    event, zone = _new("VEVENT", uid, title, now), None
    if date_text:
        try:
            day = date.fromisoformat(date_text)
            after = day + timedelta(days=1)
        except (ValueError, OverflowError):
            raise ICalError("That isn't a date") from None
        event.set("DTSTART", day.strftime("%Y%m%d"), {"VALUE": "DATE"})
        event.set("DTEND", after.strftime("%Y%m%d"), {"VALUE": "DATE"})
    else:
        name = _zone_name(time_zone)
        used = [_put_time(event, "DTSTART", start, name), _put_time(event, "DTEND", max(start, end), name)]
        zone = describe_zone(name, start) if any(used) else None
    for prop, text in (("LOCATION", location), ("DESCRIPTION", notes)):
        if text:
            event.set(prop, escape(text))
    if url:
        event.set("URL", url, {"VALUE": "URI"})
    for prop, text in (extra or {}).items():
        event.set(prop, escape(text))
    return _document(zone, event)


@dataclass(frozen=True)
class Todo:
    """One to-do. A due date has `due_date`, a due time has `due_ts`; neither, no due."""
    uid: str
    summary: str
    description: str = ""
    due_ts: float | None = None
    due_date: str = ""
    due: When | None = None
    status: str = ""                             # NEEDS-ACTION, IN-PROCESS, COMPLETED, CANCELLED or ""
    completed: float | None = None
    created: float | None = None                 # CREATED, else DTSTAMP, else None
    rrule: str = ""
    priority: int = 0

    @property
    def done(self) -> bool:
        return self.status in ("COMPLETED", "CANCELLED") or (self.completed is not None and not self.status)


def _todo_part(calendar: Component) -> Component | None:
    todos = calendar.components("VTODO")
    return next((todo for todo in todos if not todo.line("RECURRENCE-ID")), todos[0] if todos else None)


def _todo_due(todo: Component, zones: Zones) -> When | None:
    if line := todo.line("DUE"):
        return when(line, zones)
    start, length = todo.line("DTSTART"), todo.value("DURATION")
    if not start or not length:
        return None
    began, (days, seconds) = when(start, zones), duration(length)
    return began.at(began.wall + timedelta(days=days, seconds=seconds))


def parse_todo(calendar: Component, steps: Steps | None = None) -> Todo | None:
    """The to-do in a file, or None when there isn't one. Raises ICalError when unreadable."""
    todo = _todo_part(calendar)
    if todo is None:
        return None
    zones = Zones(calendar, steps)

    def moment(name: str) -> float | None:
        line = todo.line(name)
        try:
            return when(line, zones).ts if line else None
        except ICalError:
            return None

    due = _todo_due(todo, zones)
    priority = todo.value("PRIORITY")
    created = moment("CREATED")
    return Todo(
        uid=todo.text("UID").strip(), summary=todo.text("SUMMARY"), description=todo.text("DESCRIPTION"),
        due_ts=due.ts if due and not due.all_day else None,
        due_date=due.value.isoformat() if due and due.all_day else "", due=due,
        status=todo.value("STATUS").upper(), completed=moment("COMPLETED"),
        created=created if created is not None else moment("DTSTAMP"), rrule=todo.value("RRULE"),
        priority=int(priority) if re.fullmatch(r"[0-9]", priority) else 0)


def build_todo(uid: str, summary: str, *, description: str = "", due_ts: float | None = None,
               due_date: str = "", time_zone: str = "", rrule: str = "", priority: int = 0, now: float) -> bytes:
    todo = _new("VTODO", uid, summary, now)
    todo.set("STATUS", "NEEDS-ACTION")
    if description:
        todo.set("DESCRIPTION", escape(description))
    if 0 < priority <= 9:
        todo.set("PRIORITY", str(priority))
    zone = _set_due(todo, Zones(), due_ts, due_date, time_zone)
    if rrule:
        from service.providers.calendar.recurrence import parse_rule
        parse_rule(rrule)
        if due := todo.line("DUE"):
            # A repeat is counted from DTSTART, which a to-do may otherwise leave out.
            todo.set("DTSTART", due.value, due.params)
            todo.set("RRULE", rrule.strip().upper().removeprefix("RRULE:"))
    return _document(zone, todo)


def _set_due(todo: Component, zones: Zones, due_ts: float | None, due_date: str, time_zone: str) -> Component | None:
    """Writes DUE; returns the zone description the file then needs, if any."""
    if due_date:
        try:
            todo.set("DUE", date.fromisoformat(due_date).strftime("%Y%m%d"), {"VALUE": "DATE"})
        except ValueError:
            raise ICalError("That isn't a date") from None
        return None
    if due_ts is None:
        todo.remove("DUE")
        return None
    line = todo.line("DUE")
    if line and not when(line, zones).all_day and when(line, zones).known:
        set_time(todo, "DUE", due_ts, zones)     # keeps the zone it had
        return None
    todo.remove("DUE")
    name = _zone_name(time_zone)
    return describe_zone(name, due_ts) if _put_time(todo, "DUE", due_ts, name) else None


def set_due(calendar: Component, *, due_ts: float | None = None, due_date: str = "", time_zone: str = "",
            now: float) -> None:
    """A new due time or date, or none of them for no due."""
    todo = _todo_part(calendar)
    if todo is None:
        raise ICalError("That file has no to-do")
    zones = Zones(calendar)
    if due_ts is None and not due_date and todo.line("RRULE"):
        raise ICalError("A repeating to-do needs a due date")
    start, old = todo.line("DTSTART"), _todo_due(todo, zones)
    zone = _set_due(todo, zones, due_ts, due_date, time_zone)
    todo.remove("DURATION")                      # with DTSTART it is another way to say the due time
    if start and (line := todo.line("DUE")):
        began, due = when(start, zones), when(line, zones)
        if todo.line("RRULE") and old and old.all_day == began.all_day == due.all_day:
            # A repeat is counted from the start, so it moves as far as the due does.
            shifted = began.at(began.wall + (due.wall - old.wall))
            text = shifted.wall.strftime("%Y%m%d" if shifted.all_day else "%Y%m%dT%H%M%S")
            todo.set("DTSTART", text + ("Z" if start.value.strip()[-1:] in "zZ" else ""), start.params)
        elif todo.line("RRULE") or began.all_day != due.all_day or began.ts > due.ts:
            todo.set("DTSTART", line.value, line.params)   # a start after its due isn't valid
    if zone and not any(z.value("TZID") == zone.value("TZID") for z in calendar.components("VTIMEZONE")):
        at = next(i for i, entry in enumerate(calendar.entries) if isinstance(entry, Component))
        calendar.entries.insert(at, zone)
    touch(todo, now)


def rename_todo(calendar: Component, summary: str, *, now: float) -> None:
    todo = _todo_part(calendar)
    if todo is None:
        raise ICalError("That file has no to-do")
    todo.set("SUMMARY", escape(summary))
    touch(todo, now)


def set_repeat(calendar: Component, rrule: str, *, now: float) -> None:
    """Make it repeat from its due date by this rule, or not at all when `rrule` is ""."""
    from service.providers.calendar.recurrence import parse_rule
    todo = _todo_part(calendar)
    if todo is None:
        raise ICalError("That file has no to-do")
    if len(calendar.components("VTODO")) > 1:
        raise ICalError("That to-do has times changed one by one")
    if not rrule:
        todo.remove("RRULE", "RDATE", "EXDATE")
    else:
        parse_rule(rrule)
        due = todo.line("DUE")
        if due is None:
            raise ICalError("A repeating to-do needs a due date")
        todo.remove("RDATE", "EXDATE")
        todo.set("DTSTART", due.value, due.params)
        todo.set("RRULE", rrule.strip().upper().removeprefix("RRULE:"))
    touch(todo, now)


def complete_todo(calendar: Component, *, now: float) -> bool:
    """Tick it off. A repeating one moves on to its next time instead, and then this
    returns False: the to-do is still open."""
    from service.providers.calendar import recurrence
    todo = _todo_part(calendar)
    if todo is None:
        raise ICalError("That file has no to-do")
    if rule_text := todo.value("RRULE"):
        zones = Zones(calendar)
        due = _todo_due(todo, zones)
        if due is None or len(calendar.components("VTODO")) > 1 or todo.line("RDATE") or todo.line("EXDATE"):
            raise recurrence.Unsupported("Harbor can't tell when that to-do repeats")
        rule = recurrence.parse_rule(rule_text)
        zone = due.zone
        wall = recurrence.next_occurrence(rule_text, due.wall.replace(tzinfo=zone), due.wall.replace(tzinfo=zone))
        if wall is not None:
            following = due.at(wall.replace(tzinfo=None))
            if following.all_day:
                set_due(calendar, due_date=following.value.isoformat(), now=now)
            else:
                set_due(calendar, due_ts=following.ts, now=now)
            if rule.count:
                todo.set("RRULE", re.sub(r"(?i)\bCOUNT=\d+", f"COUNT={rule.count - 1}", rule_text))
            todo.set("STATUS", "NEEDS-ACTION")
            todo.remove("COMPLETED", "PERCENT-COMPLETE")
            return False
    stamp = format_ts(now, None, Zones())
    todo.set("STATUS", "COMPLETED")
    todo.set("COMPLETED", stamp)
    todo.set("PERCENT-COMPLETE", "100")
    touch(todo, now)
    return True
