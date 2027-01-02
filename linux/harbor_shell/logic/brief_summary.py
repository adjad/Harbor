"""The Brief's summary, row details, tiles and wording.

Port of app/Sources/HarborApp/BriefSummary.swift, with `extension SourceAccess` as the functions
`fix_link`, `contacts_access_row` and `symbol`. The composed Daily Summary is cut into its sections so the
Brief can show a short version; everything here reads text the service already sent and never calls a model.

On Linux nothing needs a system permission: the links that open System Settings pages on the Mac open
Harbor's own Settings instead (url "harbor-settings:<page>"), and the sentences say so.

Swift nested types are module-level classes named by their path (BriefDetailLine for BriefDetail.Line) and
are also reachable as attributes of their owner (BriefDetail.Line).
"""
from __future__ import annotations

import enum
import math
import unicodedata
from dataclasses import dataclass, field
from typing import Any, ClassVar, NamedTuple

from .day_sources import FIXED_LOCALE, HarborClock, SourceAccess, UncheckedMail
from .day_types import NeedsYouRow

# DayTimeline imports this module (briefLines reads BriefMail and BriefTexts), so what this module takes
# from it is looked up when it is needed. `BriefSource` is bound by `_bind_timeline` once both are loaded.


def _timeline():
    from .day_timeline import DayTimeline
    return DayTimeline


# ---------------------------------------------------------------------------------------------------
# Text helpers: Foundation's character sets and Swift's Character, which Python's str doesn't match.

_NEWLINES = "\n\x0b\x0c\r\x85\u2028\u2029"
_WHITE_SPACE = set("\t\n\x0b\x0c\r \x85\xa0 \u2028\u2029\u202f \u3000") | {chr(c) for c in range(0x2000, 0x200B)}


def _is_blank(ch: str) -> bool:
    """CharacterSet.whitespaces: Unicode category Zs and tab."""
    return ch == "\t" or unicodedata.category(ch) == "Zs"


def _is_white(ch: str) -> bool:
    """Character.isWhitespace."""
    return ch in _WHITE_SPACE


def _is_newline(ch: str) -> bool:
    return ch in _NEWLINES


def _is_alnum(ch: str) -> bool:
    """CharacterSet.alphanumerics: letters, marks and numbers."""
    return unicodedata.category(ch)[0] in "LMN"


def _trim(text: str) -> str:
    """trimmingCharacters(in: .whitespaces)."""
    start, end = 0, len(text)
    while start < end and _is_blank(text[start]):
        start += 1
    while end > start and _is_blank(text[end - 1]):
        end -= 1
    return text[start:end]


def _trim_all(text: str) -> str:
    """trimmingCharacters(in: .whitespacesAndNewlines)."""
    start, end = 0, len(text)
    while start < end and (_is_blank(text[start]) or _is_newline(text[start])):
        start += 1
    while end > start and (_is_blank(text[end - 1]) or _is_newline(text[end - 1])):
        end -= 1
    return text[start:end]


def _trim_chars(text: str, chars: str) -> str:
    return text.strip(chars)


def _split(text: str, is_separator) -> list[str]:
    """split(whereSeparator:): the runs between separators, empty ones left out."""
    out: list[str] = []
    run: list[str] = []
    for ch in text:
        if is_separator(ch):
            if run:
                out.append("".join(run))
                run = []
        else:
            run.append(ch)
    if run:
        out.append("".join(run))
    return out


def _clusters(text: str) -> list[str]:
    """Characters as Swift counts them (extended grapheme clusters). Covers combining marks, variation
    selectors, skin tones, joined emoji, flag pairs and CRLF; not Hangul jamo or Indic conjuncts."""
    out: list[str] = []
    joined = False
    for ch in text:
        cp = ord(ch)
        extend = (unicodedata.category(ch) in ("Mn", "Me", "Mc") or cp == 0x200D or 0xFE00 <= cp <= 0xFE0F
                  or 0x1F3FB <= cp <= 0x1F3FF or 0xE0020 <= cp <= 0xE007F)
        regional = 0x1F1E6 <= cp <= 0x1F1FF
        if out and (extend or joined
                    or (ch == "\n" and out[-1] == "\r")
                    or (regional and len(out[-1]) == 1 and 0x1F1E6 <= ord(out[-1]) <= 0x1F1FF)):
            out[-1] += ch
        else:
            out.append(ch)
        joined = cp == 0x200D
    return out


def _count(text: str) -> int:
    return len(_clusters(text))


def _words_of(text: str) -> list[str]:
    """Runs of alphanumerics, lower-cased."""
    out: list[str] = []
    run: list[str] = []
    for ch in text.lower():
        if _is_alnum(ch):
            run.append(ch)
        elif run:
            out.append("".join(run))
            run = []
    if run:
        out.append("".join(run))
    return out


def _number(value: Any) -> float | None:
    """`as? NSNumber`: any JSON number or bool, never a string."""
    if isinstance(value, (bool, int, float)):
        return float(value)
    return None


def _int_value(value: Any) -> int | None:
    n = _number(value)
    if n is None:
        return None
    return int(n) if math.isfinite(n) else 0


def _bool_value(value: Any) -> bool | None:
    n = _number(value)
    return None if n is None else n != 0


def _standard_key(text: str) -> tuple:
    """A stand-in for localizedStandardCompare: case, accents and width ignored, digit runs by value."""
    folded = unicodedata.normalize("NFKD", text)
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn").casefold()
    parts: list[tuple] = []
    i = 0
    while i < len(folded):
        j = i
        if folded[i].isdigit():
            while j < len(folded) and folded[j].isdigit():
                j += 1
            parts.append((1, int(folded[i:j]), ""))
        else:
            while j < len(folded) and not folded[j].isdigit():
                j += 1
            parts.append((0, 0, folded[i:j]))
        i = j
    return tuple(parts)


def _standard_before(a: str, b: str) -> bool | None:
    """True when a sorts before b, False after, None when the same."""
    ka, kb = _standard_key(a), _standard_key(b)
    if ka != kb:
        return ka < kb
    if a != b:  # the forced ordering of localizedStandardCompare: never "same" for different strings
        return a < b
    return None


# ---------------------------------------------------------------------------------------------------
# ComposedBrief

class ComposedBriefKind(enum.Enum):
    INTRO = "intro"
    KEEPING = "keeping"
    CALENDAR = "calendar"
    REMINDERS = "reminders"
    MAIL = "mail"
    MESSAGES = "messages"


@dataclass
class ComposedBriefSection:
    kind: ComposedBriefKind
    # Plain lines: no markdown markers, bullets or blank lines. Sub-headers inside a section are kept as
    # their own line.
    lines: list[str]


class InMind(NamedTuple):
    shown: list[str]
    more: int


@dataclass
class ComposedBrief:
    """The composed Daily Summary (service/assistant/brief.py `_render_brief`) cut into its sections.

    The brief is a greeting line, then bold or `#` section headers ("**How Harbor works**" on the first
    launch day only, "**Keeping in mind**", "**Today**", "**Reminders due today**", "**Inbox**",
    "**Messages**"), then a closing offer. A header that isn't one of those ("**Worth a look**", a
    conversation's name) belongs to the section above it."""
    sections: list[ComposedBriefSection]

    Kind: ClassVar[type] = ComposedBriefKind
    Section: ClassVar[type] = ComposedBriefSection
    # Lines of "Keeping in mind" the Brief shows before "Show all".
    KEEPING_SHOWN: ClassVar[int] = 4

    def lines(self, kind: ComposedBriefKind) -> list[str]:
        return [line for s in self.sections if s.kind == kind for line in s.lines]

    @property
    def keeping(self) -> list[str]:
        """The summary under the Brief's lede: what Harbor is keeping in mind. Calendar shows as a clean
        event list instead, and an unknown header stays inside the section above it, so mail and
        messages content can never reach the summary."""
        return self.lines(ComposedBriefKind.KEEPING)

    @property
    def intro(self) -> list[str]:
        """What Harbor does on its own and when, said in the first launch day's brief; empty on any
        other day."""
        return self.lines(ComposedBriefKind.INTRO)

    @staticmethod
    def in_mind(lines: list[str], show_all: bool) -> InMind:
        """The "Keeping in mind" lines on screen, and how many more "Show all" opens."""
        if show_all or len(lines) <= ComposedBrief.KEEPING_SHOWN:
            return InMind(lines, 0)
        return InMind(lines[:ComposedBrief.KEEPING_SHOWN], len(lines) - ComposedBrief.KEEPING_SHOWN)

    @staticmethod
    def parse(text: str) -> ComposedBrief:
        sections: list[ComposedBriefSection] = []
        raw_lines: list[str] = []
        current: list[str] = []
        for ch in text:
            if _is_newline(ch):
                raw_lines.append("".join(current))
                current = []
            else:
                current.append(ch)
        raw_lines.append("".join(current))
        for raw in raw_lines:
            line = _trim(raw)
            if not line:
                continue
            if ComposedBrief.is_closing(line):
                break
            header = ComposedBrief.header(line)
            if header is not None:
                kind = ComposedBrief.kind(header)
                if kind is not None:
                    sections.append(ComposedBriefSection(kind, []))
                    continue
                # A sub-header ("Worth a look", a conversation) stays in its section.
                if not sections:
                    continue
                sections[-1].lines.append(header)
                continue
            # The greeting and anything else before the first header is dropped.
            if not sections:
                continue
            plain = ComposedBrief.plain_line(line)
            if plain:
                sections[-1].lines.append(plain)
        return ComposedBrief([s for s in sections if s.lines])

    @staticmethod
    def header(line: str) -> str | None:
        """The header's text when a line is a bold-only or `#` header."""
        if line.startswith("**") and line.endswith("**") and _count(line) > 4:
            text = line[2:-2]
            if "**" in text:
                return None
        elif line.startswith("#"):
            text = line.lstrip("#")
            if not text.startswith(" "):
                return None
        else:
            return None
        cleaned = _trim(text)
        return cleaned or None

    @staticmethod
    def kind(header: str) -> ComposedBriefKind | None:
        """Which top-level section a header opens, or None for a sub-header."""
        # A texted person or group ("**Maile**") is a Messages sub-header, even when the name starts
        # like a section ("Maile", "Today", "Inbox").
        if header.startswith("\U0001F464") or header.startswith("\U0001F465"):
            return None
        i = 0
        while i < len(header) and not _is_alnum(header[i]):
            i += 1
        name = header[i:].lower()
        if name.startswith("how harbor works"):
            return ComposedBriefKind.INTRO
        if name.startswith("keeping in mind"):
            return ComposedBriefKind.KEEPING
        if name.startswith("today"):
            return ComposedBriefKind.CALENDAR
        if name.startswith("reminders"):
            return ComposedBriefKind.REMINDERS
        if name.startswith(("inbox", "email", "mail")):
            return ComposedBriefKind.MAIL
        if name.startswith("messages"):
            return ComposedBriefKind.MESSAGES
        return None

    @staticmethod
    def is_closing(line: str) -> bool:
        return (line.startswith("Let me know if you'd like me to dig")
                or line.startswith("Let me know if you’d like me to dig"))

    @staticmethod
    def plain_line(line: str) -> str:
        """One line without markdown: bullets, bold markers and leading `#`s go."""
        text = line
        for bullet in ("- ", "• ", "* ", "– "):
            if text.startswith(bullet):
                text = text[len(bullet):]
                break
        return _trim(text.replace("**", ""))


# ---------------------------------------------------------------------------------------------------
# UpcomingItem

@dataclass
class UpcomingItem:
    """One upcoming item from `/assistant/upcoming`: a calendar event or a reminder in the next week."""
    id: str
    title: str
    when: float
    all_day: bool
    # "calendar", "reminders", "manual" or "mail".
    source: str
    kind: str
    # An event on a calendar that can't be changed (subscribed, or shared read-only): not the person's
    # own (`calendar_read_only`).
    read_only_calendar: bool = False

    @property
    def is_reminder(self) -> bool:
        return self.source == "reminders" or self.kind == "reminder" or self.kind == "assignment"

    @staticmethod
    def parse(obj: dict[str, Any]) -> UpcomingItem | None:
        id_, title = obj.get("id"), obj.get("title")
        when = _number(obj.get("when_ts"))
        if not isinstance(id_, str) or not isinstance(title, str) or when is None or not math.isfinite(when):
            return None
        source, kind = obj.get("source"), obj.get("kind")
        return UpcomingItem(id=id_, title=title, when=when, all_day=_bool_value(obj.get("all_day")) or False,
                            source=source if isinstance(source, str) else "",
                            kind=kind if isinstance(kind, str) else "event",
                            read_only_calendar=_bool_value(obj.get("calendar_read_only")) or False)

    @staticmethod
    def parse_list(obj: dict[str, Any] | None) -> list[UpcomingItem] | None:
        rows = obj.get("commitments") if isinstance(obj, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            return None
        return [item for item in (UpcomingItem.parse(r) for r in rows) if item is not None]

    @staticmethod
    def soon(items: list[UpcomingItem], after: float, day_end: float, limit: int = 5) -> list[UpcomingItem]:
        """What SOON lists: after `after`, within a week, without placeholders, and without the rest of
        today's calendar, which the CAL row already covers."""
        timeline = _timeline()
        kept = [item for item in items
                if item.when > after and item.when <= after + 7 * 86400 and not timeline.is_junk(item.title)
                and (item.is_reminder or item.when >= day_end)]
        kept.sort(key=lambda item: item.when)
        return kept[:max(0, limit)]


# ---------------------------------------------------------------------------------------------------
# BriefDetail

@dataclass
class BriefDetailLine:
    id: str
    # A time or day, or empty.
    leading: str
    text: str
    muted: bool = False
    # A paragraph, shown whole rather than cut to two lines.
    paragraph: bool = False
    # The Needs you row this line shows, for its Clear and Mark done.
    need: NeedsYouRow | None = None
    # Past the list's first few: under "+N more · Show all" until the person opens the list in place.
    folded: bool = False
    # The "+N more · Show all" / "Show fewer" control, not a line of the list.
    toggle: bool = False


@dataclass(frozen=True)
class BriefDetailAction:
    label: str
    url: str


class CalendarEvent(NamedTuple):
    title: str
    start: float
    end: float | None


# What opens under a Brief row: a few lines, then a link to where to fix or open the source. The type of
# `source` is DayTimeline.BriefSource, bound below.
@dataclass
class BriefDetail:
    lines: list[BriefDetailLine]
    source: BriefSource
    # A link in place of "Open <app>", for something the person must connect first.
    action: BriefDetailAction | None = None

    Line: ClassVar[type] = BriefDetailLine
    Action: ClassVar[type] = BriefDetailAction

    show_fewer: ClassVar[str] = "Show fewer"
    # Said in place of the summary's section when today has none yet and the summary times couldn't be
    # read (BriefSchedule.no_summary_line says them).
    no_summary_yet: ClassVar[str] = "Today's summary isn't ready yet · or press Refresh"

    # Harbor's own Settings, where accounts are connected and reconnected. The page is named in the url.
    full_disk_access: ClassVar[BriefDetailAction] = BriefDetailAction("Open Harbor's Settings ↗", "harbor-settings:privacy")
    calendars_access: ClassVar[BriefDetailAction] = BriefDetailAction("Open Harbor's Settings ↗", "harbor-settings:calendar")
    reminders_access: ClassVar[BriefDetailAction] = BriefDetailAction("Open Harbor's Settings ↗", "harbor-settings:reminders")
    notes_access: ClassVar[BriefDetailAction] = BriefDetailAction("Open Harbor's Settings ↗", "harbor-settings:notes")
    automation_access: ClassVar[BriefDetailAction] = BriefDetailAction("Open Harbor's Settings ↗", "harbor-settings:mail")
    internet_accounts: ClassVar[BriefDetailAction] = BriefDetailAction("Open Harbor's Settings ↗", "harbor-settings:accounts")
    contacts_access: ClassVar[BriefDetailAction] = BriefDetailAction("Open Harbor's Settings ↗", "harbor-settings:contacts")
    # Where a Google account is reconnected.
    google_settings: ClassVar[BriefDetailAction] = BriefDetailAction("Reconnect in Settings ▸ Accounts", "harbor-settings:google")

    def visible(self, show_all: bool) -> list[BriefDetailLine]:
        """The lines on screen. Closed, the folded lines give way to one "+N more · Show all" control
        where they begin; open, every line, then "Show fewer" after the last folded one. A list with
        nothing folded is as it is."""
        folded = [i for i, line in enumerate(self.lines) if line.folded]
        if not folded:
            return list(self.lines)
        first, last = folded[0], folded[-1]
        if show_all:
            out = list(self.lines)
            out.insert(last + 1, BriefDetailLine(id="more", leading="", text=BriefDetail.show_fewer, muted=True, toggle=True))
            return out
        out = list(self.lines[:first])
        out.append(BriefDetailLine(id="more", leading="", text=BriefDetail.more_label(self.folded_count), muted=True,
                                   toggle=True))
        out += [line for line in self.lines[first:] if not line.folded]
        return out

    @property
    def folded_count(self) -> int:
        """How many lines "+N more · Show all" opens."""
        return sum(1 for line in self.lines if line.folded)

    @staticmethod
    def more_label(hidden: int) -> str:
        """The Brief's one wording for a list cut short (READY FOR YOU's too)."""
        return f"+{hidden} more · Show all"

    @staticmethod
    def folding(lines: list[BriefDetailLine], after: int) -> list[BriefDetailLine]:
        """`lines` with all but the first `after` folded under "+N more · Show all"."""
        out = []
        for index, line in enumerate(lines):
            out.append(BriefDetailLine(line.id, line.leading, line.text, line.muted, line.paragraph, line.need,
                                       index >= after, line.toggle))
        return out

    @staticmethod
    def unread(access: SourceAccess, source: BriefSource) -> BriefDetail:
        """What a list shows for a source Harbor couldn't read: why, and the setting that fixes it."""
        lines = [BriefDetailLine(id="access", leading="", text=access.headline, muted=True)]
        detail = access.detail
        if detail:
            lines.append(BriefDetailLine(id="access-detail", leading="", text=detail, muted=True))
        return BriefDetail(lines=lines, source=source, action=fix_link(access))

    @staticmethod
    def calendar(all_day: list[str], events: list[CalendarEvent], unsynced: bool, clock) -> BriefDetail:
        timeline = _timeline()
        # Calendar entries are never dropped for their title ("1:1", an emoji).
        lines = [BriefDetailLine(id=f"allday-{i}", leading="All day", text=timeline.event_title(title))
                 for i, title in enumerate(t for t in all_day if not timeline.is_placeholder_event(t))]
        for index, event in enumerate(e for e in events if not timeline.is_placeholder_event(e.title)):
            span = clock(event.start) if event.end is None else f"{clock(event.start)}–{clock(event.end)}"
            lines.append(BriefDetailLine(id=f"event-{index}", leading=span, text=timeline.event_title(event.title)))
        if not lines:
            lines = [BriefDetailLine(id="empty", leading="",
                                     text="Reading your calendar…" if unsynced else "Nothing on your calendar today",
                                     muted=True)]
        return BriefDetail(lines=lines, source=_source("calendar"))

    @staticmethod
    def mail(needing: list[BriefNeed], ready: bool, summary: list[str] | None = [], prose: str | None = None,
             access: SourceAccess | None = None, no_summary: str = no_summary_yet) -> BriefDetail:
        """The mail section of the composed Daily Summary, then the emails that need you as "Sender ·
        subject" (repeats collapsed ×N, people first, none the summary already names), then what was left
        out. The row above says the gist and the count, so neither repeats here. `summary` is None when
        today has no composed summary: a muted line says so first, instead of the section silently
        missing.

        `prose` is the service's written inbox summary (mail_gists.py). When it is there it replaces the
        summary's section, which lists senders and subjects."""
        if not ready:
            if access is not None and not access.readable:
                return BriefDetail.unread(access, _source("mail"))
            return BriefDetail(lines=[BriefDetailLine(id="empty", leading="", text="Mail hasn't been checked yet", muted=True)],
                               source=_source("mail"))
        written = _trim_all(prose) if prose is not None else ""
        section = (summary if summary is not None else []) if not written else [written]
        # Partly read (one Google account unchecked): what was read, under a line naming what wasn't, so
        # the list never reads as all the mail.
        lines: list[BriefDetailLine] = []
        fix: BriefDetailAction | None = None
        if access is not None and not access.readable:
            lines.append(BriefDetailLine(id="access", leading="", text=access.headline, muted=True))
            fix = fix_link(access)
        if not written:
            lines += BriefDetail.folding([BriefDetailLine(id=f"summary-{i}", leading="", text=t)
                                          for i, t in enumerate(section)], 8)
        else:
            lines.append(BriefDetailLine(id="prose", leading="", text=written, paragraph=True))
        said = BriefMail.words(" ".join(section))
        shown = []
        for need in BriefMail.shown(needing):
            words = BriefMail.words(need.subject)
            if not said or not words or words not in said:
                shown.append(need)
        if shown and lines:
            lines.append(BriefDetailLine(id="needs", leading="", text="Needs you", muted=True))
        lines += BriefDetail.folding([BriefDetailLine(id=f"need-{i}", leading=n.tag, text=n.line)
                                      for i, n in enumerate(shown)], 5)
        hidden = BriefMail.private_count(needing)
        bulk = BriefMail.bulk_count(needing)
        if hidden > 0:
            lines.append(BriefDetailLine(id="private", leading="",
                                         text="1 private email not shown" if hidden == 1 else f"{hidden} private emails not shown",
                                         muted=True))
        if bulk > 0:
            lines.append(BriefDetailLine(id="bulk", leading="",
                                         text="1 newsletter or promo left out" if bulk == 1
                                         else f"{bulk} newsletters and promos left out", muted=True))
        if not lines:
            lines = [BriefDetailLine(id="empty", leading="", text="Nothing needs a reply", muted=True)]
        return BriefDetail(lines=BriefDetail._noted(lines, summary is None and not written, no_summary),
                           source=_source("mail"), action=fix)

    @staticmethod
    def texts(needing: list[BriefNeed], ready: bool, age, needs_access: bool = False, summary: list[str] | None = [],
              access: SourceAccess | None = None, no_summary: str = no_summary_yet) -> BriefDetail:
        """The messages section of the composed Daily Summary without its quotes and without the people
        listed under it, then who is waiting on you and for how long. Never the texts themselves.
        `summary` is None when today has no composed summary, as for mail."""
        if needs_access:
            return BriefDetail(lines=[BriefDetailLine(id="access", leading="",
                                                      text="Harbor can't read your texts until an account is connected in Harbor's Settings.",
                                                      muted=True)],
                               source=_source("messages"), action=BriefDetail.full_disk_access)
        if not ready:
            if access is not None and not access.readable:
                return BriefDetail.unread(access, _source("messages"))
            return BriefDetail(lines=[BriefDetailLine(id="empty", leading="", text="Messages haven't been checked yet",
                                                      muted=True)], source=_source("messages"))
        waiting = BriefTexts.waiting(needing)
        names = {p.name.lower() for p in waiting}
        kept = [line for line in BriefTexts.unquoted(summary if summary is not None else [])
                if BriefTexts.conversation(line).lower() not in names
                and not (bool(waiting) and BriefTexts.is_quiet(line))]
        lines = BriefDetail.folding([BriefDetailLine(id=f"summary-{i}", leading="", text=t) for i, t in enumerate(kept)], 6)
        if waiting and lines:
            lines.append(BriefDetailLine(id="waiting", leading="", text="Waiting on you", muted=True))
        lines += BriefDetail.folding(
            [BriefDetailLine(id="person-" + p.name, leading=age(p.latest) if p.latest is not None else "",
                             text=p.name + f" · {p.count} text{'' if p.count == 1 else 's'}") for p in waiting], 6)
        if not lines:
            lines = [BriefDetailLine(id="empty", leading="", text="No texts need you", muted=True)]
        return BriefDetail(lines=BriefDetail._noted(lines, summary is None, no_summary), source=_source("messages"))

    @staticmethod
    def _noted(lines: list[BriefDetailLine], missing: bool, note: str) -> list[BriefDetailLine]:
        return [BriefDetailLine(id="no-summary", leading="", text=note, muted=True)] + lines if missing else lines

    @staticmethod
    def soon(items: list[UpcomingItem] | None, when) -> BriefDetail:
        if items is None:
            return BriefDetail(lines=[BriefDetailLine(id="empty", leading="", text="The week ahead hasn't loaded yet",
                                                      muted=True)], source=_source("reminders"))
        lines = ([BriefDetailLine(id="empty", leading="", text="Nothing in the next week", muted=True)] if not items
                 else [BriefDetailLine(id=i.id, leading=when(i), text=i.title) for i in items])
        source = _timeline().brief_source("reminders" if items[0].is_reminder else items[0].source) if items else _source("reminders")
        return BriefDetail(lines=lines, source=source)


def _source(name: str) -> BriefSource:
    """DayTimeline.BriefSource by its case name ("calendar", "mail", "messages", "reminders")."""
    return _timeline().brief_source(name)


# ---------------------------------------------------------------------------------------------------
# BriefSchedule

@dataclass(frozen=True)
class BriefSchedule:
    """When the Daily Summary is composed (`/assistant/summary_schedule`) and, on the first launch day,
    whether the first one is being built now (scheduler.first_brief_building)."""
    morning: int
    evening: int
    building_first: bool = False

    @staticmethod
    def parse(obj: dict[str, Any] | None) -> BriefSchedule | None:
        """None unless both hours are in their half of the day, as the service keeps them."""
        times = obj.get("times") if isinstance(obj, dict) else None
        if not isinstance(times, dict):
            return None
        morning, evening = _int_value(times.get("morning")), _int_value(times.get("evening"))
        if morning is None or not 0 <= morning < 12 or evening is None or not 12 <= evening < 24:
            return None
        return BriefSchedule(morning=morning, evening=evening,
                             building_first=_bool_value(obj.get("first_brief_building")) or False)

    def no_summary_line(self, hour: int, locale: str = FIXED_LOCALE) -> str:
        """The "no summary yet" line with the real times: the morning one until its hour, then both (a
        missed run catches up on its own, so no promise of the very next one)."""
        if hour < self.morning:
            when = f"Today's summary arrives at {HarborClock.hour(self.morning, locale)}"
        else:
            when = (f"Summaries arrive at {HarborClock.hour(self.morning, locale)} and "
                    f"{HarborClock.hour(self.evening, locale)}")
        return when + " · or press Refresh"


# ---------------------------------------------------------------------------------------------------
# extension SourceAccess

def fix_link(access: SourceAccess) -> BriefDetailAction | None:
    """The link that fixes it: the page of Harbor's Settings (`fix`), else the Google reconnect, else
    Contacts."""
    fix = access.fix
    if fix is not None:
        return fix
    from .day_sources import SourceState
    if access.state != SourceState.UNAVAILABLE:
        return None
    if access.blocked == "google_mail" and access.unchecked.reconnect:
        return BriefDetail.google_settings
    if access.blocked == "contacts_access":
        return BriefDetail.contacts_access
    return None


def contacts_access_row(denied: bool, enabled: bool, texts_without_names: bool = False) -> SourceAccess | None:
    """Contacts, which only the app reads, so texts show names: a row only once access was refused and
    Contacts is on in Harbor's Settings. Never before it was asked, so a new install isn't told off for
    it. `texts_without_names` is access never asked yet while Harbor reads your texts, which then show
    numbers."""
    if not enabled:
        return None
    if denied:
        return SourceAccess.make("contacts", False, "unavailable", "contacts_access",
                                 "Connect a contacts account in Harbor's Settings, so texts show names, not numbers.")
    if not texts_without_names:
        return None
    return SourceAccess.make("contacts", False, "unavailable", "contacts_access",
                             "Your texts show phone numbers. Connect contacts in Harbor's Settings so they show names instead.")


def symbol(access: SourceAccess) -> str:
    """The row's icon; Contacts has none among the Day's sources."""
    return "person.crop.circle" if access.source == "contacts" else _timeline().source_symbol(access.source)


# ---------------------------------------------------------------------------------------------------
# BriefNeed, BriefMail, BriefTexts

@dataclass
class BriefNeed:
    """One email or text the Brief describes, from a workspace attention item
    (service/assistant/daily_workspace.py)."""
    # An email's subject, or the text itself. A text is never shown.
    title: str
    # Who it's from: a name, or "Priya in Family" for a group text. Empty from an older service.
    sender: str = ""
    # The sender looks like a person, not an automated sender.
    person: bool = False
    received: float | None = None
    # You have texted that conversation since.
    replied: bool = False

    @property
    def who(self) -> str:
        return _trim(self.sender)

    @property
    def is_placeholder(self) -> bool:
        """Nothing to show: no sender and only a placeholder title ("nothing", "…"). A mail or text from
        someone is never this, whatever its subject or words ("Yes", "?", "ok" are real quick replies)."""
        return not self.who and _timeline().is_junk(self.title)


@dataclass(frozen=True)
class BriefMailShown:
    """One line the Brief shows for mail: "Sender · subject" with its reply/cancel prefix as a muted tag
    and repeats collapsed to ×N."""
    tag: str
    text: str
    count: int
    # The subject without its prefix, to tell whether the summary already names it.
    subject: str = ""

    @property
    def line(self) -> str:
        return f"{self.text} ×{self.count}" if self.count > 1 else self.text

    @property
    def row_line(self) -> str:
        """For the row, which has no tag column: a change of plan stays visible."""
        return f"{self.tag}: {self.line}" if self.tag in BriefMail.CHANGE_TAGS else self.line


class SplitPrefix(NamedTuple):
    tag: str
    rest: str


class BriefMail:
    Shown = BriefMailShown
    # Tags that change what the email means, so they win when repeats collapse.
    CHANGE_TAGS: frozenset[str] = frozenset({"Canceled", "Declined", "Updated"})
    PREFIXES: list[tuple[str, str]] = [
        ("re", "Re"), ("fwd", "Fwd"), ("fw", "Fwd"),
        # What mail programs in other languages write for Re and Fwd.
        ("aw", "Re"), ("sv", "Re"), ("vs", "Re"), ("antw", "Re"), ("res", "Re"), ("rif", "Re"), ("odp", "Re"),
        ("wg", "Fwd"), ("tr", "Fwd"), ("rv", "Fwd"), ("enc", "Fwd"), ("vl", "Fwd"), ("doorst", "Fwd"),
        ("canceled", "Canceled"), ("cancelled", "Canceled"),
        ("canceled event", "Canceled"), ("updated invitation", "Updated"), ("invitation", "Invite"),
        ("accepted", "Accepted"), ("declined", "Declined"), ("tentatively accepted", "Tentative"),
    ]
    # Said for an email whose subject is blank.
    NO_SUBJECT = "(no subject)"

    @staticmethod
    def important(needs: list[BriefNeed]) -> list[BriefNeed]:
        """Mail worth describing: no placeholders, newsletters, promos or redacted subjects; people
        first, then newest. A subject never hides a mail that has a sender."""
        timeline = _timeline()
        kept = [n for n in needs if not n.is_placeholder and not timeline.is_bulk_mail(n.title)
                and not BriefMail.is_private(n.title)]
        ranked = sorted(enumerate(kept), key=lambda p: (
            0 if p[1].person else 1, -(p[1].received if p[1].received is not None else -math.inf), p[0]))
        return [n for _, n in ranked]

    @staticmethod
    def bulk_count(needs: list[BriefNeed]) -> int:
        timeline = _timeline()
        return sum(1 for n in needs if not n.is_placeholder and timeline.is_bulk_mail(n.title)
                   and not BriefMail.is_private(n.title))

    @staticmethod
    def private_count(needs: list[BriefNeed]) -> int:
        """Emails whose subject Harbor withheld (a code or private detail): counted, never shown."""
        return sum(1 for n in needs if BriefMail.is_private(n.title))

    @staticmethod
    def is_private(subject: str) -> bool:
        """A withheld subject, also behind a Re:/Invitation: prefix ("Re: Private details omitted.")."""
        s = _trim(BriefMail.split_prefix(subject).rest).lower()
        return (s.startswith("private details omitted") or s.startswith("authentication details omitted")
                or "details omitted)" in s or s.startswith("possible request context (private details omitted"))

    @staticmethod
    def display_name(sender: str) -> str:
        """"John Quill", never "John Quill <john@x.com>"; a bare address when there's no name."""
        import re
        text = _trim(sender)
        name = _trim_chars(re.sub(r"<[^>]*>", "", text), " \"'")
        if name:
            return name
        found = re.search(r"<([^>]+)>", text)
        if found:
            return found.group(0)[1:-1]
        return text

    @staticmethod
    def words(text: str) -> str:
        """Lowercased words separated by single spaces, so "Tech Week: starts today" matches "Tech Week
        starts today". Empty for text without words."""
        parts = _words_of(text)
        return " " + " ".join(parts) + " " if parts else ""

    @staticmethod
    def split_prefix(subject: str) -> SplitPrefix:
        """A subject's reply/forward/calendar prefix as a tag, and the rest: "Re: Re: Lunch" -> ("Re", "Lunch")."""
        rest = _trim(subject)
        tag = ""
        while ":" in rest:
            colon = rest.index(":")
            head = _trim(rest[:colon]).lower()
            known = next((p for p in BriefMail.PREFIXES if p[0] == head), None)
            if known is None:
                break
            if not tag:
                tag = known[1]
            rest = _trim(rest[colon + 1:])
        return SplitPrefix(tag, subject) if not rest else SplitPrefix(tag, rest)

    @staticmethod
    def shown(needs: list[BriefNeed]) -> list[BriefMailShown]:
        """The lines to show, in importance order: the same subject from the same sender collapses into
        one line with ×N."""
        out: list[BriefMailShown] = []
        index: dict[str, int] = {}
        for need in BriefMail.important(needs):
            key, line = BriefMail._describing(need)
            at = index.get(key)
            if at is not None:
                # A cancellation (or decline, or update) must not hide behind its original.
                if line.tag in BriefMail.CHANGE_TAGS and out[at].tag not in BriefMail.CHANGE_TAGS:
                    tag = line.tag
                else:
                    tag = line.tag if not out[at].tag else out[at].tag
                out[at] = BriefMailShown(tag=tag, text=out[at].text, count=out[at].count + 1, subject=out[at].subject)
                continue
            index[key] = len(out)
            out.append(line)
        return out

    @staticmethod
    def describe(need: BriefNeed) -> str:
        """"Sender · subject", or the subject alone."""
        return BriefMail._describing(need)[1].line

    @staticmethod
    def _describing(need: BriefNeed) -> tuple[str, BriefMailShown]:
        """One email's line, and the key repeats of it share."""
        name = BriefMail.display_name(need.who)
        tag, split = BriefMail.split_prefix(need.title)
        subject = BriefMail.NO_SUBJECT if not _trim_all(split) else split
        return (name.lower() + "\x1f" + subject.lower(),
                BriefMailShown(tag=tag, text=subject if not name else f"{name} · {subject}", count=1, subject=subject))

    @staticmethod
    def row(overview: str, needing: list[BriefNeed]) -> str:
        """The MAIL row: what the inbox is about and how many emails need you ("Mostly event updates · 1
        needs you", "Nothing needs you · 12 new, mostly newsletters"). Counted as the details list them
        (repeats once, private emails included); newsletters and promos don't count."""
        n = len(BriefMail.shown(needing)) + BriefMail.private_count(needing)
        about = _trim_all(overview)
        if not about:
            return "Nothing needs you" if n == 0 else f"{n} need{'s' if n == 1 else ''} you"
        return f"Nothing needs you · {about}" if n == 0 else f"{about} · {n} need{'s' if n == 1 else ''} you"


@dataclass(frozen=True)
class BriefTextsPerson:
    name: str
    count: int
    latest: float | None


class BriefTexts:
    Person = BriefTextsPerson

    @staticmethod
    def name(need: BriefNeed) -> str:
        """Who sent a text: the service's sender, else the text's "Name: …" prefix (an older service sent
        only the text)."""
        if need.who:
            return BriefPlate.who(need.who)
        title = need.title
        at = title.find(": ")
        if at >= 0 and _count(title[:at]) <= 40:
            return title[:at]
        return "Someone"

    @staticmethod
    def waiting(needs: list[BriefNeed]) -> list[BriefTextsPerson]:
        """One entry per person still waiting, the most recent first. A conversation you've texted since
        is not waiting."""
        order: list[str] = []
        people: dict[str, BriefTextsPerson] = {}
        open_ = [n for n in needs if not n.replied and not n.is_placeholder and BriefTexts.name(n) != "Me"]
        open_.sort(key=lambda n: -(n.received if n.received is not None else -math.inf))
        for need in open_:
            name = BriefTexts.name(need)
            known = people.get(name)
            if known is not None:
                people[name] = BriefTextsPerson(name, known.count + 1, known.latest if known.latest is not None else need.received)
            else:
                order.append(name)
                people[name] = BriefTextsPerson(name, 1, need.received)
        return [people[n] for n in order]

    @staticmethod
    def row_overview(overview: str, people: list[BriefTextsPerson]) -> str:
        """The TEXTS row: what texts are about and how many people are waiting ("Mostly family check-ins
        · 2 waiting on you", "Quiet · nobody waiting")."""
        about = _trim_all(overview)
        waiting = "nobody waiting" if not people else f"{len(people)} waiting on you"
        if not about:
            return "Nobody waiting" if not people else waiting[:1].upper() + waiting[1:]
        return f"{about} · {waiting}"

    @staticmethod
    def unquoted(lines: list[str]) -> list[str]:
        """Summary lines with what anyone wrote cut off: "Priya · 2 messages, latest 1:40 PM — Priya:
        "…"" becomes "Priya · 2 messages, latest 1:40 PM". A line that still carries a quote mark is
        dropped."""
        out = []
        for line in lines:
            at = line.find(" — ")
            cut = line[:at] if at >= 0 else line
            text = _trim(cut)
            if not text or "“" in text or "”" in text or '"' in text:
                continue
            out.append(text)
        return out

    @staticmethod
    def conversation(line: str) -> str:
        """The conversation a summary line is about: the part before " · "."""
        at = line.find(" · ")
        return line[:at] if at >= 0 else ""

    @staticmethod
    def is_quiet(line: str) -> bool:
        return line.lower().startswith("no important recent messages")

    @staticmethod
    def age(since: float, now: float) -> str:
        """How long someone has been waiting: "12m", "3h", "2d"."""
        seconds = max(0.0, now - since)
        if seconds < 3600:
            return f"{max(1, int(seconds / 60))}m"
        if seconds < 86400:
            return f"{int(seconds / 3600)}h"
        return f"{int(seconds / 86400)}d"

    @staticmethod
    def row(people: list[BriefTextsPerson]) -> str:
        """"Maya is waiting on you", "Maya and Mom are waiting on you", "Maya, Mom and 2 others are
        waiting on you"."""
        names = [p.name for p in people]
        if not names:
            return "No texts need you"
        if len(names) == 1:
            return f"{names[0]} is waiting on you"
        if len(names) == 2:
            return f"{names[0]} and {names[1]} are waiting on you"
        if len(names) == 3:
            return f"{names[0]}, {names[1]} and {names[2]} are waiting on you"
        return f"{names[0]}, {names[1]} and {len(names) - 2} others are waiting on you"


# ---------------------------------------------------------------------------------------------------
# Tiles

class BriefTile(enum.Enum):
    """The Brief's four count tiles: Today, Mail, Messages and Events. Each tile's count and the list it
    opens come from one place, so the number on a tile is always what its list holds."""
    TODAY = "today"
    MAIL = "mail"
    MESSAGES = "messages"
    EVENTS = "events"

    @property
    def id(self) -> str:
        return self.value

    @property
    def title(self) -> str:
        return {BriefTile.TODAY: "Today", BriefTile.MAIL: "Mail", BriefTile.MESSAGES: "Messages",
                BriefTile.EVENTS: "Events"}[self]

    @property
    def shortcut(self) -> str:
        """The digit that toggles it from the keyboard."""
        return {BriefTile.TODAY: "1", BriefTile.MAIL: "2", BriefTile.MESSAGES: "3", BriefTile.EVENTS: "4"}[self]

    def moved(self, offset: int) -> BriefTile:
        """The tile `offset` places from this one, wrapping, for arrow keys."""
        every = list(BriefTile)
        at = every.index(self)
        return every[((at + offset) % len(every) + len(every)) % len(every)]


@dataclass(frozen=True)
class BriefTileContent:
    """One tile: its count, None while its source hasn't been read, and its list."""
    count: int | None
    detail: BriefDetail


@dataclass(frozen=True)
class BriefTodo:
    """One thing to do: a reminder or deadline with a due time, or a Day task."""
    id: str
    title: str
    due: float | None = None
    all_day: bool = False
    # A Day task's planned start, when it has one.
    start: float | None = None


class BriefTiles:
    # Most rows the Today list shows before "+N more · Show all".
    SHOWN = 8

    @staticmethod
    def todo(dated: list[BriefTodo], tasks: list[BriefTodo], now: float, day_start: float, day_end: float,
             is_today: bool) -> list[BriefTodo]:
        """What the person has to do today: what's overdue (today only), then what's due by the end of the
        day by its time, then the Day tab's tasks. A Day task made from a reminder ("Review: …" too) is
        listed once. Something due all day today is due today, not overdue."""
        timeline = _timeline()

        def usable(t: BriefTodo) -> bool:
            return not timeline.is_junk(t.title)

        def late(t: BriefTodo) -> bool:
            return BriefTiles.is_overdue(t, now, day_start)

        overdue = sorted((t for t in dated if usable(t) and late(t)), key=lambda t: t.due) if is_today else []
        reference = now if is_today else day_start
        due = []
        for t in dated:
            if not usable(t) or t.due is None or t.due > day_end:
                continue
            if is_today:
                if not late(t) and (t.due >= now or (t.all_day and t.due >= day_start)):
                    due.append(t)
            elif t.due >= reference:
                due.append(t)
        due.sort(key=lambda t: t.due)
        planned = sorted((t for t in tasks if usable(t)), key=lambda t: t.start if t.start is not None else math.inf)
        seen: set[str] = set()
        out = []
        for t in overdue + due + planned:
            key = BriefTiles.key(t.title)
            if key not in seen:
                seen.add(key)
                out.append(t)
        return out

    @staticmethod
    def key(title: str) -> str:
        """The same thing to do, however it's titled: "Review: PA 2" is "pa 2"."""
        text = _trim(title)
        if text.startswith("Review: "):
            text = text[len("Review: "):]
        return " ".join(_split(text, _is_white)).lower()

    @staticmethod
    def is_overdue(todo: BriefTodo, now: float, day_start: float) -> bool:
        """Past its due time, except something due all day today."""
        if todo.due is None or not todo.due < now:
            return False
        return not (todo.all_day and todo.due >= day_start)

    @staticmethod
    def today_detail(todos: list[BriefTodo], now: float, day_start: float, clock,
                     reminders: SourceAccess | None = None) -> BriefDetail:
        """The Today tile's list: the label column says overdue, when it's due, or when a task is planned."""
        # Unread reminders: what's listed may not be everything, so say so (and how to fix it) instead of
        # "Nothing to do today".
        unread = reminders if reminders is not None and not reminders.readable else None
        if not todos:
            if unread is not None:
                return BriefDetail.unread(unread, _source("reminders"))
            return BriefDetail(lines=[BriefDetailLine(id="empty", leading="", text="Nothing to do today", muted=True)],
                               source=_source("reminders"))
        rows = []
        for todo in todos:
            if BriefTiles.is_overdue(todo, now, day_start):
                label = "Overdue"
            elif todo.due is not None:
                label = "Today" if todo.all_day else "Due " + clock(todo.due)
            elif todo.start is not None:
                label = clock(todo.start)
            else:
                label = "To do"
            rows.append(BriefDetailLine(id="todo-" + todo.id, leading=label, text=todo.title))
        lines = BriefDetail.folding(rows, BriefTiles.SHOWN)
        if unread is not None:
            lines.append(BriefDetailLine(id="access", leading="", text=unread.headline, muted=True))
            return BriefDetail(lines=lines, source=_source("reminders"), action=fix_link(unread))
        return BriefDetail(lines=lines, source=_source("reminders"))

    @staticmethod
    def events_detail(today: list[BriefDetailLine], unsynced: bool, soon: list[UpcomingItem] | None, when,
                      access: SourceAccess | None = None) -> BriefDetail:
        """The Events tile's list: today's calendar, then what's coming up this week. Today's part says
        so when it's empty, so the tile opens on a zero count."""
        unread = access if access is not None and not access.readable else None
        if not today and unread is not None:
            return BriefDetail.unread(unread, _source("calendar"))
        lines = ([BriefDetailLine(id="empty", leading="",
                                  text="Reading your calendar…" if unsynced else "Nothing scheduled today", muted=True)]
                 if not today else list(today))
        if soon:
            lines.append(BriefDetailLine(id="soon-header", leading="", text="Coming up", muted=True))
            lines += [BriefDetailLine(id="soon-" + i.id, leading=when(i), text=i.title) for i in soon]
        return BriefDetail(lines=lines, source=_source("calendar"))

    @staticmethod
    def glance(lines: list, mail_prose: str | None) -> list[BriefDetailLine]:
        """The MAIL and TEXTS lines under the Top 3: the regular summaries (DayTimeline.brief_lines), with
        the written inbox summary in place of MAIL's one-liner when there is one. A source not read yet
        stays a dim line; the row style cuts each to two lines, and the tiles hold the rest."""
        prose = _trim_all(mail_prose) if mail_prose is not None else ""
        # SCHOOL, when school work is due, comes first (brief_lines puts it after CAL).
        out = []
        for line in lines:
            if line.tag not in ("MAIL", "TEXTS", "SCHOOL"):
                continue
            if line.tag == "MAIL" and not line.muted and prose:
                text = prose
            else:
                text = line.text if not line.trailing else f"{line.text} · {line.trailing}"
            out.append(BriefDetailLine(id="glance-" + line.tag,
                                       leading="Mail" if line.tag == "MAIL" else "School" if line.tag == "SCHOOL" else "Texts",
                                       text=text, muted=line.muted))
        return out

    @staticmethod
    def empty_top(unread: list[str], unchecked_mail: UncheckedMail | None = None) -> str:
        """The Top 3's line when it lists nothing: an all-clear only once every source behind it has been
        read, else which ones Harbor can't see."""
        if not unread:
            return "Nothing needs you right now"
        return SourceAccess.cant_see(unread, unchecked_mail if unchecked_mail is not None else UncheckedMail())

    @staticmethod
    def top(picked: list[NeedsYouRow], todos: list[BriefDetailLine], next: BriefDetailLine | None,
            limit: int = 3) -> list[BriefDetailLine]:
        """The default list under the tiles: the three things that matter most, from the service's pick
        (overdue, due, planned, then mail and texts from people), then today's to-dos, then the next
        event, each named once."""
        seen: set[str] = set()
        out: list[BriefDetailLine] = []
        candidates = ([BriefDetailLine(id="top-" + r.id, leading=r.label or "", text=r.text, need=r) for r in picked]
                      + [t for t in todos if not t.muted] + ([next] if next is not None else []))
        for line in candidates:
            if len(out) < limit:
                key = BriefTiles.key(line.text)
                if key not in seen:
                    seen.add(key)
                    out.append(line)
        return out


# ---------------------------------------------------------------------------------------------------
# BriefPlate

class BriefPlateUrgency(enum.Enum):
    """How soon a row is due, most urgent first; done rows go last."""
    OVERDUE = 0
    TODAY = 1
    TOMORROW = 2
    LATER = 3
    UNDATED = 4
    DONE = 5


@dataclass
class BriefPlateEntry:
    """One row of the list: a to-do or a piece of school work."""
    key: str
    title: str
    due: float | None
    all_day: bool = False
    # The service already called it overdue ("Overdue · 1 day").
    overdue: bool = False
    done: bool = False


class CourseSplit(NamedTuple):
    title: str
    course: str


class BriefPlate:
    """The proactive Brief's two zones: what needs you (cards, then mail and texts) and what is on your
    plate (school work and to-dos in one list)."""
    Urgency = BriefPlateUrgency
    Entry = BriefPlateEntry

    # Rows the list shows before "Show all": five side by side, two stacked (the normal panel).
    SHOWN_SIDE_BY_SIDE = 5
    SHOWN_STACKED = 2
    # The zones sit side by side from this content width, scaled with the text size; narrower, they stack.
    SIDE_BY_SIDE_WIDTH = 600.0

    @staticmethod
    def shown(side_by_side: bool) -> int:
        return BriefPlate.SHOWN_SIDE_BY_SIDE if side_by_side else BriefPlate.SHOWN_STACKED

    @staticmethod
    def side_by_side(width: float, text_scale: float) -> bool:
        return width >= BriefPlate.SIDE_BY_SIDE_WIDTH * max(text_scale, 1)

    @staticmethod
    def urgency(entry: BriefPlateEntry, now: float, day_start: float, today_end: float,
                tomorrow_end: float) -> BriefPlateUrgency:
        if entry.done:
            return BriefPlateUrgency.DONE
        if entry.overdue:
            return BriefPlateUrgency.OVERDUE
        if entry.due is None or not math.isfinite(entry.due):
            return BriefPlateUrgency.UNDATED
        # An all-day item is due for its whole day, not from its midnight.
        late = entry.due < day_start if entry.all_day else entry.due < now
        if late:
            return BriefPlateUrgency.OVERDUE
        if entry.due < today_end:
            return BriefPlateUrgency.TODAY
        if entry.due < tomorrow_end:
            return BriefPlateUrgency.TOMORROW
        return BriefPlateUrgency.LATER

    @staticmethod
    def order(entries: list[BriefPlateEntry], now: float, day_start: float, today_end: float,
              tomorrow_end: float) -> list[BriefPlateEntry]:
        """Overdue, then today, tomorrow, later and undated; ties by due time, then title, then the order
        they came in."""
        import functools
        ranked = [(i, e, BriefPlate.urgency(e, now, day_start, today_end, tomorrow_end).value)
                  for i, e in enumerate(entries)]

        def compare(a, b) -> int:
            if a[2] != b[2]:
                return -1 if a[2] < b[2] else 1
            x = a[1].due if a[1].due is not None else math.inf
            y = b[1].due if b[1].due is not None else math.inf
            if x != y:
                return -1 if x < y else 1
            before = _standard_before(a[1].title, b[1].title)
            if before is not None:
                return -1 if before else 1
            return -1 if a[0] < b[0] else 1 if a[0] > b[0] else 0

        return [e for _, e, _ in sorted(ranked, key=functools.cmp_to_key(compare))]

    @staticmethod
    def more_parts(hidden_todos: int, hidden_school: int) -> list[str]:
        """What the list's last line counts: "+3 to-dos", "+5 in Study"; only the parts that aren't zero."""
        parts = []
        if hidden_todos > 0:
            parts.append(f"+{hidden_todos} to-do" + ("" if hidden_todos == 1 else "s"))
        if hidden_school > 0:
            parts.append(f"+{hidden_school} in Study")
        return parts

    @staticmethod
    def heading(title: str, count: int) -> str:
        """The zone heading's count, as its chip shows it."""
        return f"{title} · {count}" if count > 0 else title

    @staticmethod
    def who(raw: str) -> str:
        """Who a to-do or a thread is from, as a row shows it. A text in a group arrives as "<speaker> in
        <group>"; an unnamed group's label lost its "Group" word on the way ("<speaker> in of 3 (…)"), and
        a group with no name at all left "<speaker> in" with nothing after it. Those read as "<speaker> in
        a group of 3 (…)" and "<speaker>"; a named group's leftover `Group "Name"` reads as the name."""
        text = _trim_all(raw)
        if not text:
            return ""
        # An unnamed group on its own: "of 3 (…)".
        group = BriefPlate._unnamed_group(text)
        if group is not None:
            return "A group " + group
        at = text.find(" in ")
        if at < 0:
            return _trim(text[:-3]) if text.endswith(" in") else text
        speaker = _trim(text[:at])
        label = _trim(text[at + 4:])
        if label.startswith("Group "):
            label = _trim_chars(label[len("Group "):], "\" ")
        if not speaker:
            return label
        if not label:
            return speaker
        group = BriefPlate._unnamed_group(label)
        if group is not None:
            return speaker + " in a group " + group
        return speaker + " in " + label

    @staticmethod
    def _unnamed_group(text: str) -> str | None:
        """"of 3 (A, B, …)" when the text is an unnamed group's label without its "Group" word; None otherwise."""
        if not text.startswith("of "):
            return None
        rest = text[3:]
        n = 0
        while n < len(rest) and rest[n].isnumeric():
            n += 1
        if n == 0:
            return None
        after = rest[n:]
        return text if not after or after.startswith(" (") else None

    @staticmethod
    def quote_repeats(quote: str, title: str) -> bool:
        """Whether a to-do's quoted source line says only what its title says: the same words (case,
        punctuation and quotes aside), or one holding the other with fewer than three words more. Such a
        quote is left out."""
        q, t = BriefPlate.words(quote), BriefPlate.words(title)
        if not q:
            return True
        if not t:
            return False
        if q == t:
            return True
        short, long = (q, t) if len(q) <= len(t) else (t, q)
        if len(long) - len(short) >= 3:
            return False
        # `short` appears in `long` as a run of whole words.
        return any(long[start:start + len(short)] == short for start in range(len(long) - len(short) + 1))

    @staticmethod
    def words(text: str) -> list[str]:
        """Lower-cased words without punctuation or quote marks."""
        return _words_of(text)

    @staticmethod
    def calendar_line(upcoming: list[str], all_day: list[str], earlier_today: int, calendar_unread: bool,
                      calendar_building: bool = False) -> str:
        """ON YOUR PLATE's calendar line, read against the same day the cards read: today's all-day events
        and what is still to come ("11:45 AM Hack Day"), at most three; with none left, "Nothing left on
        your calendar today" when something was on it earlier, else "Nothing on your calendar today".
        Never "else": nothing is listed above it."""
        # Back after a long gap and the calendar not in yet: no "nothing on your calendar".
        if calendar_building and not upcoming and not all_day:
            return "Calendar is still coming in"
        if calendar_unread and not upcoming and not all_day:
            return "Harbor can't see your calendar yet"
        named = ["All day: " + a for a in all_day] + upcoming
        if named:
            return " · ".join(named[:3])
        return "Nothing left on your calendar today" if earlier_today > 0 else "Nothing on your calendar today"

    @staticmethod
    def split_course(title: str) -> CourseSplit:
        """A to-do title that ends in its course's code in brackets ("Readings [CS 101]", "Readings (CS
        101)"): the title without it, and the code, which the row shows where it shows who a to-do is
        from, as a school row shows its course. Any other title is kept whole, with no course."""
        text = _trim(title)
        if not text or text[-1] not in "])":
            return CourseSplit(text, "")
        open_ = "[" if text[-1] == "]" else "("
        start = text.rfind(open_)
        if start <= 0:
            return CourseSplit(text, "")
        inner = _trim(text[start + 1:-1])
        head = _trim(text[:start])
        if not head or not BriefPlate.is_course_code(inner):
            return CourseSplit(text, "")
        return CourseSplit(head, inner)

    @staticmethod
    def is_course_code(text: str) -> bool:
        """"CS 101", "QNT 210A", "MATH-110": letters, then a number, at most a couple of words; not a time
        or an ordinary word in brackets."""
        parts = _split(text, lambda c: c in " -")
        if not 1 <= len(parts) <= 3 or _count(text) > 14:
            return False

        def upper(c: str) -> bool:
            return c.isalpha() and c.isupper()

        letters = parts[0]
        if not (all(upper(c) for c in letters) and 2 <= _count(letters) <= 5):
            # "CS101" in one word.
            one = [c for c in text if c not in " -"]
            lead = 0
            while lead < len(one) and upper(one[lead]):
                lead += 1
            tail = one[lead:]
            return 2 <= lead <= 5 and bool(tail) and tail[0].isnumeric() and all(c.isnumeric() or c.isupper() for c in tail)
        rest = "".join(parts[1:])
        return bool(rest) and rest[0].isnumeric() and all(c.isnumeric() or c.isupper() for c in rest)


# ---------------------------------------------------------------------------------------------------
# READY FOR YOU and YOUR LISTS

@dataclass(frozen=True)
class DueMaterialOpen:
    """Opens what was made for this assignment: "Open guide", "Open lesson"…"""
    CASE: ClassVar[str] = "open"
    id: str
    label: str


@dataclass(frozen=True)
class DueMaterialCourseGuide:
    """Opens the course's guide, which is not this assignment's."""
    CASE: ClassVar[str] = "courseGuide"
    id: str


@dataclass(frozen=True)
class DueMaterialMakeGuide:
    """Nothing made yet: switches to Study and makes a guide for it."""
    CASE: ClassVar[str] = "makeGuide"


@dataclass(frozen=True)
class DueMaterialNone:
    CASE: ClassVar[str] = "none"


DueMaterial = DueMaterialOpen | DueMaterialCourseGuide | DueMaterialMakeGuide | DueMaterialNone


class DueLink(NamedTuple):
    label: str
    help: str


class BriefReady:
    """The words of the Brief's READY FOR YOU zone: the tag that says what Harbor did for each prepared
    thing, the zone's read line and its one line when nothing is ready."""
    FOUND_TAG = "FOUND"
    SENDS_ON_TAP = "Sends only when you tap"
    COURSE_GUIDE_HELP = "Guide for this course, not this assignment"
    DueMaterial = DueMaterial

    @staticmethod
    def card_tag(method: str, has_draft: bool) -> str:
        """What Harbor did for a "Before you ask" card, from what its button does: a reply it wrote is
        DRAFTED, a free hour it found is FREE TIME, a thing it added by itself is ADDED; anything else it
        SPOTTED."""
        if method in ("email_reply", "text_reply"):
            return "DRAFTED"
        if method == "block_time":
            return "FREE TIME"
        if method in ("undo_add", "group"):
            return "ADDED"
        return "DRAFTED" if has_draft else "SPOTTED"

    @staticmethod
    def study_tag(id: str, opens_material: bool) -> str:
        """What Study did: made a quiz (or other material it opens), found the slides for what is coming
        up, or found a weak spot ("weak:" ids)."""
        if id.startswith("weak:"):
            return "WEAK SPOT"
        return "QUIZ MADE" if opens_material else "SLIDES"

    @staticmethod
    def due_tag(day: str) -> str | None:
        """A due-soon row's tag: DUE TODAY or DUE TMRW; None for any other day."""
        return {"today": "DUE TODAY", "tomorrow": "DUE TMRW"}.get(day)

    @staticmethod
    def due_material(id: str | None, kind: str, scope: str, can_make: bool) -> DueMaterial:
        """The material button: what was made for this assignment, else the course's guide, else Make a
        guide while Study can make one."""
        if id:
            if scope == "assignment":
                labels = {"guide": "Open guide", "lesson": "Open lesson", "flashcards": "Open cards", "quiz": "Open quiz"}
                if kind in labels:
                    return DueMaterialOpen(id=id, label=labels[kind])
            elif scope == "course" and kind == "guide":
                return DueMaterialCourseGuide(id=id)
        return DueMaterialMakeGuide() if can_make else DueMaterialNone()

    @staticmethod
    def due_link(url_kind: str | None) -> DueLink | None:
        """The link button's words and help for a url kind; None (no button) for any other kind."""
        if url_kind == "assignment":
            return DueLink("Open ↗", "Open the assignment in your browser")
        if url_kind == "quiz_page":
            return DueLink("Open quiz page ↗", "Opens the quiz's page. It does not start it.")
        return None

    @staticmethod
    def rows_shown(side_by_side: bool) -> int:
        """READY FOR YOU's rows before "+N more · Show all": three either way, as side by side a title
        that doesn't fit takes two lines."""
        return 3

    @staticmethod
    def source(read: int, at: str) -> str | None:
        """"from 49 emails and texts · 10:24 AM"; None before anything was read."""
        if read <= 0:
            return None
        text = f"from {read} email{'' if read == 1 else 's'} and texts"
        return text if not at else text + " · " + at

    @staticmethod
    def source_short(read: int, at: str) -> str | None:
        """"49 read · 10:24 AM": the read line short enough to keep its time."""
        if read <= 0:
            return None
        return f"{read} read" if not at else f"{read} read · " + at

    @staticmethod
    def source_forms(read: int, at: str, side_by_side: bool) -> list[str]:
        """The read line's forms, longest first: the sentence, then (side by side, where the header is
        narrow) the short form. The view shows the first that fits, so the time is never cut."""
        full = BriefReady.source(read, at)
        if full is None:
            return []
        short = BriefReady.source_short(read, at)
        if not side_by_side or short is None:
            return [full]
        return [full, short]

    @staticmethod
    def tag_column(tags: list[str], char_width: float) -> float:
        """The tag column: the widest tag's characters at `char_width`, plus the tag's padding and outline."""
        longest = max((_count(t) for t in tags), default=0)
        return float(math.ceil(longest * char_width)) + 12

    @staticmethod
    def empty_line(read: int, at: str, acting_today: int | None) -> str:
        """The zone's one line with nothing ready: what was checked and when, and what Harbor did today
        while it acts for you."""
        line = f"Nothing needs you yet. Harbor checked {read} email{'' if read == 1 else 's'} and texts"
        if at:
            line += " at " + at
        if acting_today is not None:
            line += f" · Acting for you · {acting_today} today"
        return line

    @staticmethod
    def context_line(context: str) -> str | None:
        """What a reply answers, on one line, shown above its drafted reply; None when the engine sent none."""
        line = " ".join(_split(context, lambda c: _is_white(c) or _is_newline(c)))
        return line or None

    @staticmethod
    def context_spoken(line: str) -> str:
        """How a screen reader says it."""
        return "They wrote: " + line

    @staticmethod
    def row_detail(context: str, sends_draft: bool, otherwise: str) -> str:
        """A row's muted line: for a reply, what it answers; else the card's own detail."""
        if not sends_draft:
            return otherwise
        line = BriefReady.context_line(context)
        return otherwise if line is None else line

    @staticmethod
    def draft_quote(draft: str) -> str | None:
        """A drafted reply as one quoted line: its lines joined, blank ones and runs of spaces gone, and
        Harbor's "Drafted with Harbor, an AI assistant." line (service/mail_mark.py) left out. None for an
        empty draft."""
        lines = [line for line in _split(draft, _is_newline) if not BriefReady.is_mail_draft_mark(line)]
        words = [w for line in lines for w in _split(line, _is_white)]
        if not words:
            return None
        return "“" + " ".join(words) + "”"

    @staticmethod
    def is_mail_draft_mark(line: str) -> bool:
        """A whole line that is the mail mark: any case, spaces around it, its full stop optional. Every
        run of spaces (no-break, narrow, figure, thin, zero-width) counts as one, as in
        service/mail_mark.py, so a copy pasted with odd spaces is still left out."""
        spaced = "".join(" " if ch in "\u200b\ufeff" else ch for ch in line)
        folded = " ".join(_split(spaced, _is_white)).lower()
        while folded.endswith("."):
            folded = folded[:-1]
        return folded == "drafted with harbor, an ai assistant"


class BriefLists:
    """YOUR LISTS' short lists: how many rows each shows and their headings."""
    # Mail and texts before All n ›.
    THREADS_SHOWN = 4

    @staticmethod
    def todos_shown(side_by_side: bool) -> int:
        """To-dos and school rows before All n › (three side by side, two stacked)."""
        return 3 if side_by_side else 2

    @staticmethod
    def school_shown(side_by_side: bool) -> int:
        return 3 if side_by_side else 2

    @staticmethod
    def school_heading(due_today: int, total: int) -> str:
        """"SCHOOL · 1 DUE TODAY", or "SCHOOL · 4" with nothing due today."""
        return f"SCHOOL · {due_today} DUE TODAY" if due_today > 0 else BriefPlate.heading("SCHOOL", total)

    @staticmethod
    def attention_heading(replies: int, total: int) -> str:
        """"NEEDS ATTENTION · 2 REPLIES", or "NEEDS ATTENTION · 5" with no reply owed."""
        if replies > 0:
            return f"NEEDS ATTENTION · {replies} REPL{'Y' if replies == 1 else 'IES'}"
        return BriefPlate.heading("NEEDS ATTENTION", total)

    @staticmethod
    def due_today(dues: list[float | None], day_start: float, day_end: float) -> int:
        """How many of these due times fall on the day shown."""
        return sum(1 for due in dues if due is not None and math.isfinite(due) and day_start <= due < day_end)

    @staticmethod
    def cut_line(count: int) -> str:
        """What a list says for the rows the service left out at its cap."""
        return f"{count} more not shown"

    @staticmethod
    def skipped_label(count: int, open: bool) -> str:
        """The skipped-newsletters control: "Skipped 12 newsletters · Show", or Hide once open."""
        return "Hide skipped" if open else f"Skipped {count} newsletter{'' if count == 1 else 's'} · Show"

    @staticmethod
    def not_listed(count: int) -> str:
        """Past the listed skipped rows (the service lists the newest 50)."""
        return f"+{count} older not listed"

    @staticmethod
    def due_word(label: str) -> str:
        """A to-do's due word as the one-line row shows it: "Tomorrow" is "Tmrw"."""
        trimmed = _trim_all(label)
        if trimmed.lower().startswith("tomorrow"):
            return "Tmrw" + trimmed[len("tomorrow"):]
        return trimmed


def _bind_timeline() -> None:
    """Makes DayTimeline.BriefSource, the type of BriefDetail.source, known to this module's annotations."""
    global BriefSource
    BriefSource = _timeline().BriefSource


try:
    _bind_timeline()
except ImportError:  # day_timeline is being imported and imports this module first; it binds on its own
    pass
