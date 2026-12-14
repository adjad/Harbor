"""School work on the Brief and Day: the service's `study` summary, its cards and rows, the study-block
calendar add, and the rule an assignment link must pass.

Port of StudyDaySummary through StudyLinkRule (app/Sources/HarborApp/NotchDay.swift). The service's
JSON is read as the app reads it: every field on its own, a bad one falling back to its default and a
bad row in a list skipped, so an older or partial service never blanks the Brief.
"""
from __future__ import annotations

import enum
import json
import math
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Dict, List, NamedTuple, Optional, Set, Tuple, Union
from urllib.parse import quote

from .day_sources import HarborClock
from .day_types import DayCalendar


class DecodeError(Exception):
    """A value the app's decoder would have refused."""


# ---- reading the service's JSON, as the app's tolerant decoder does ----

def _trim(text: str) -> str:
    """Swift's whitespacesAndNewlines: Unicode separators, tab to carriage return, and NEL."""
    def blank(c: str) -> bool:
        return unicodedata.category(c).startswith("Z") or c in "\t\n\v\f\r\x85"
    start, end = 0, len(text)
    while start < end and blank(text[start]):
        start += 1
    while end > start and blank(text[end - 1]):
        end -= 1
    return text[start:end]


def _trim_inline(text: str) -> str:
    """Swift's whitespaces: spaces and tabs only."""
    def blank(c: str) -> bool:
        return unicodedata.category(c) == "Zs" or c == "\t"
    start, end = 0, len(text)
    while start < end and blank(text[start]):
        start += 1
    while end > start and blank(text[end - 1]):
        end -= 1
    return text[start:end]


def _parse(text: str) -> Any:
    def refuse(constant: str) -> Any:
        raise DecodeError(constant)
    try:
        return json.loads(text, parse_constant=refuse)
    except (ValueError, TypeError, RecursionError) as error:
        raise DecodeError(str(error)) from error


def _str(d: dict, key: str) -> Optional[str]:
    v = d.get(key)
    return v if isinstance(v, str) else None


def _as_int(v: Any) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if -2**63 <= v < 2**63 else None
    if isinstance(v, float) and math.isfinite(v) and v == int(v) and -2**63 <= v < 2**63:
        return int(v)
    return None


def _int(d: dict, key: str) -> Optional[int]:
    return _as_int(d.get(key))


def _double(d: dict, key: str) -> Optional[float]:
    v = d.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _bool(d: dict, key: str) -> Optional[bool]:
    v = d.get(key)
    return v if isinstance(v, bool) else None


def _id(d: dict, key: str) -> Optional[str]:
    """A string, or a whole number written as one; nil otherwise."""
    s = _str(d, key)
    if s is not None:
        return s
    i = _int(d, key)
    return str(i) if i is not None else None


def _object(value: Any) -> dict:
    if not isinstance(value, dict):
        raise DecodeError("not an object")
    return value


def _strict_list(value: Any, make: Callable[[Any], Any]) -> Optional[list]:
    """An array every row of which must decode; None when the field is missing, null or wrong."""
    if not isinstance(value, list):
        return None
    try:
        return [make(v) for v in value]
    except DecodeError:
        return None


def _lossy(value: Any, make: Callable[[Any], Any]) -> Optional[list]:
    """An array that keeps the rows that decode and skips the rest; None unless it is an array."""
    if not isinstance(value, list):
        return None
    out = []
    for v in value:
        try:
            out.append(make(v))
        except DecodeError:
            pass
    return out


def _lossy_ints(value: Any) -> Optional[List[int]]:
    def make(v: Any) -> int:
        i = _as_int(v)
        if i is None:
            raise DecodeError("not an integer")
        return i
    return _lossy(value, make)


# ---- the study summary ----

@dataclass
class StudyDaySummary:
    """The `study` object of `/assistant/today`: what school work is due, for the Brief's SCHOOL line."""

    @dataclass
    class Due:
        """An open assignment: one due today (`due_today`), or one due from today through a week out
        (`upcoming`, which also carries `course_label`)."""

        @dataclass
        class Material:
            """What Study made that a due-soon row opens: one made for this assignment ("assignment"),
            or the course's newest guide ("course")."""
            id: str = ""
            kind: str = ""
            scope: str = ""
            title: str = ""

            @classmethod
            def from_value(cls, value: Any) -> "StudyDaySummary.Due.Material":
                d = _object(value)
                return cls(id=_str(d, "id") or "", kind=_str(d, "kind") or "",
                           scope=_str(d, "scope") or "", title=_str(d, "title") or "")

            @property
            def usable(self) -> bool:
                """Only a known scope with an id is something to open."""
                return bool(self.id) and self.scope in ("assignment", "course")

        id: str = ""
        title: str = ""
        course_name: str = ""
        # The course's short code ("CS 101"); empty when it has none.
        course_label: str = ""
        due_ts: Optional[float] = None
        all_day: bool = False
        kind: str = ""
        status: str = ""
        # The assignment's own page, checked by the service and again here (StudyLinkRule);
        # None when there is none or it must not be offered.
        url: Optional[str] = None
        # "assignment" or "quiz_page" (a quiz's landing page, never its attempt); None without a url.
        url_kind: Optional[str] = None
        # `due_soon` only: "today" or "tomorrow"; empty elsewhere.
        day: str = ""
        # `due_soon` only: the guide or other material made for it, or the course's guide.
        material: Optional["StudyDaySummary.Due.Material"] = None

        def __post_init__(self) -> None:
            self.url, self.url_kind = StudyDaySummary.Due.link(self.url, self.url_kind)
            if self.material is not None and not self.material.usable:
                self.material = None

        @staticmethod
        def link(url: Optional[str], kind: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
            """The url and its kind when both pass: a known kind, and the client's own check of the
            address (a stale or tampered payload cannot widen it)."""
            if url is None or kind is None or kind not in ("assignment", "quiz_page") or StudyLinkRule.check(url) is None:
                return (None, None)
            return (url, kind)

        @classmethod
        def from_value(cls, value: Any) -> "StudyDaySummary.Due":
            d = _object(value)
            made = d.get("material")
            try:
                material = StudyDaySummary.Due.Material.from_value(made) if made is not None else None
            except DecodeError:
                material = None
            return cls(id=_str(d, "id") or "", title=_str(d, "title") or "",
                       course_name=_str(d, "course_name") or "", course_label=_str(d, "course_label") or "",
                       due_ts=_double(d, "due_ts"), all_day=_bool(d, "all_day") or False,
                       kind=_str(d, "kind") or "", status=_str(d, "status") or "",
                       url=_str(d, "url"), url_kind=_str(d, "url_kind"), day=_str(d, "day") or "",
                       material=material)

        @property
        def course(self) -> str:
            """The course as a one-line row names it: the short label, else the course's name (the row
            truncates a long one)."""
            label = _trim(self.course_label)
            return label if label else _trim(self.course_name)

        @property
        def shown_title(self) -> str:
            """The title a row shows; "Untitled" for a blank one."""
            t = _trim(self.title)
            return t if t else "Untitled"

    @dataclass
    class Test:
        """The next quiz or exam within a week."""
        id: str = ""
        title: str = ""
        course_name: str = ""
        due_ts: Optional[float] = None

        @classmethod
        def from_value(cls, value: Any) -> "StudyDaySummary.Test":
            d = _object(value)
            return cls(id=_str(d, "id") or "", title=_str(d, "title") or "",
                       course_name=_str(d, "course_name") or "", due_ts=_double(d, "due_ts"))

    @dataclass
    class Ready:
        """Something Study got ready for an upcoming quiz, exam, lecture or assignment (`study.ready`):
        the line to show, the quiz it made (if any) and the slides that cover it."""
        id: str = ""
        # "quiz", "exam", "lecture" or "assignment"; any other kind is kept as sent.
        kind: str = ""
        assignment_id: str = ""
        course: str = ""
        title: str = ""
        due_ts: Optional[float] = None
        text: str = ""
        material_id: Optional[str] = None
        slides: List["SchoolSlides"] = field(default_factory=list)

        @classmethod
        def from_value(cls, value: Any) -> "StudyDaySummary.Ready":
            d = _object(value)
            material_id = _id(d, "material_id")
            if material_id is not None and _trim_inline(material_id) == "":
                material_id = None
            return cls(id=_id(d, "id") or "", kind=_str(d, "kind") or "", assignment_id=_id(d, "assignment_id") or "",
                       course=_str(d, "course") or "", title=_str(d, "title") or "", due_ts=_double(d, "due_ts"),
                       text=_str(d, "text") or "", material_id=material_id,
                       slides=_lossy(d.get("slides"), SchoolSlides.from_value) or [])

    @dataclass
    class Weak:
        """A topic recent quizzes missed (`study.weak`), and its slides."""
        id: str = ""
        course: str = ""
        topic: str = ""
        count: int = 0
        text: str = ""
        slides: List["SchoolSlides"] = field(default_factory=list)

        @classmethod
        def from_value(cls, value: Any) -> "StudyDaySummary.Weak":
            d = _object(value)
            return cls(id=_id(d, "id") or "", course=_str(d, "course") or "", topic=_str(d, "topic") or "",
                       count=max(0, _int(d, "count") or 0), text=_str(d, "text") or "",
                       slides=_lossy(d.get("slides"), SchoolSlides.from_value) or [])

    due_today: List["StudyDaySummary.Due"] = field(default_factory=list)
    due_tomorrow_count: int = 0
    due_week_count: int = 0
    missing_count: int = 0
    next_test: Optional["StudyDaySummary.Test"] = None
    # "2 due today: Lab 5 (CS 101), Essay draft"; empty when nothing is due today or tomorrow.
    line: str = ""
    sample: bool = False
    # Up to eight open assignments due from the start of today through the end of the seventh day
    # after it, soonest first (today's among them).
    upcoming: List["StudyDaySummary.Due"] = field(default_factory=list)
    # How many more the service left out of `upcoming`.
    upcoming_more: int = 0
    # Work Study got ready for what's coming (a quiz made, the slides that cover an assignment).
    ready: List["StudyDaySummary.Ready"] = field(default_factory=list)
    # Topics recent quizzes missed, with the slides behind them.
    weak: List["StudyDaySummary.Weak"] = field(default_factory=list)
    # Open work due today, then tomorrow (at most four), each with its link and the guide made for it:
    # READY FOR YOU's first rows.
    due_soon: List["StudyDaySummary.Due"] = field(default_factory=list)
    due_soon_more: int = 0

    # The Brief's SCHOOL rows show this many before "+N more in Study".
    brief_upcoming_limit: ClassVar[int] = 3
    # The Day tab's "School this week" shows this many before "+N more in Study".
    day_upcoming_limit: ClassVar[int] = 4
    # The SCHOOL headline when nothing is due today or tomorrow but work is due later this week.
    quiet_headline: ClassVar[str] = "Nothing due today or tomorrow"
    # The Brief shows this many ready items, then this many weak topics, before "+N more in Study".
    brief_ready_limit: ClassVar[int] = 2
    brief_weak_limit: ClassVar[int] = 1

    def __post_init__(self) -> None:
        self.upcoming_more = max(0, self.upcoming_more)
        self.due_soon = [d for d in self.due_soon if d.day in ("today", "tomorrow")]
        self.due_soon_more = max(0, self.due_soon_more)

    @classmethod
    def from_value(cls, value: Any) -> "StudyDaySummary":
        d = _object(value)

        def strict(key: str) -> list:
            return _strict_list(d.get(key), StudyDaySummary.Due.from_value) or []

        def lossy(key: str, make: Callable[[Any], Any]) -> list:
            return _lossy(d.get(key), make) or []

        try:
            next_test = StudyDaySummary.Test.from_value(d["next_test"]) if d.get("next_test") is not None else None
        except DecodeError:
            next_test = None
        return cls(due_today=strict("due_today"),
                   due_tomorrow_count=_int(d, "due_tomorrow_count") or 0,
                   due_week_count=_int(d, "due_week_count") or 0,
                   missing_count=_int(d, "missing_count") or 0,
                   next_test=next_test,
                   line=_trim(_str(d, "line") or ""),
                   sample=_bool(d, "sample") or False,
                   upcoming=strict("upcoming"),
                   upcoming_more=_int(d, "upcoming_more") or 0,
                   ready=lossy("ready", StudyDaySummary.Ready.from_value),
                   weak=lossy("weak", StudyDaySummary.Weak.from_value),
                   due_soon=lossy("due_soon", StudyDaySummary.Due.from_value),
                   due_soon_more=_int(d, "due_soon_more") or 0)

    @classmethod
    def decode(cls, json: str) -> Optional["StudyDaySummary"]:
        """The summary from the service's JSON text, or None when it isn't an object."""
        try:
            return cls.from_value(_parse(json))
        except DecodeError:
            return None

    @property
    def brief_line(self) -> Optional[str]:
        """The Brief's SCHOOL line, or None when there is nothing to say."""
        return None if self.line == "" else self.line

    @property
    def brief_headline(self) -> str:
        """The Brief's SCHOOL headline: the service's line; with none, but work due later this week,
        says nothing is due sooner (the rows below name it). Empty hides the row."""
        if self.line:
            return self.line
        return StudyDaySummary.quiet_headline if self.upcoming else ""

    @property
    def brief_upcoming(self) -> "StudyUpcomingRows":
        """The rows under the Brief's SCHOOL headline: the soonest three and how many more Study
        holds. None when the one item due this week is the one the headline already names."""
        if len(self.upcoming) + self.upcoming_more <= 1 and self.line:
            return StudyUpcomingRows()
        return StudyDaySummary.rows(self.upcoming, self.upcoming_more, StudyDaySummary.brief_upcoming_limit)

    @property
    def brief_plate(self) -> "StudyUpcomingRows":
        """The proactive Brief's school rows ("On your plate"): the soonest three of this week's work,
        today's among them, and how many more Study holds. With no headline above the list, the one
        item due today shows too."""
        return StudyDaySummary.rows(self.upcoming, self.upcoming_more, StudyDaySummary.brief_upcoming_limit)

    def day_upcoming(self, day_start: float, day_end: float, shown_ids: Optional[Set[str]] = None) -> "StudyUpcomingRows":
        """The Day tab's "School this week" for the day shown: what is due this week but not on that
        day (those are its own deadlines, by time or by `shown_ids`), the soonest four, and how many
        more Study holds."""
        shown = shown_ids or set()
        rest = []
        for item in self.upcoming:
            if item.id and item.id in shown:
                continue
            due = item.due_ts
            if due is None or not math.isfinite(due):
                rest.append(item)
                continue
            if not (day_start <= due < day_end):
                rest.append(item)
        return StudyDaySummary.rows(rest, self.upcoming_more, StudyDaySummary.day_upcoming_limit)

    @staticmethod
    def deadline_ids(ids: List[str]) -> Set[str]:
        """The Study assignment ids behind the Day's school deadlines ("study:<id>")."""
        return {i[len("study:"):] for i in ids if i.startswith("study:")}

    @staticmethod
    def rows(items: List["StudyDaySummary.Due"], extra: int, limit: int) -> "StudyUpcomingRows":
        shown = items[:max(0, limit)]
        return StudyUpcomingRows(items=shown, more=len(items) - len(shown) + max(0, extra))

    @property
    def brief_cards(self) -> "StudyBriefCards":
        """The Brief's study cards (today only): up to two ready items, then one weak topic, and how
        many more are only in Study. An item with no line to show is left out."""
        ready_cards = [c for c in (StudyBriefCard.from_ready(r) for r in self.ready) if c is not None]
        weak_cards = [c for c in (StudyBriefCard.from_weak(w) for w in self.weak) if c is not None]
        shown_ready = ready_cards[:StudyDaySummary.brief_ready_limit]
        shown_weak = weak_cards[:StudyDaySummary.brief_weak_limit]
        return StudyBriefCards(cards=shown_ready + shown_weak,
                               more=len(ready_cards) - len(shown_ready) + len(weak_cards) - len(shown_weak))


@dataclass(frozen=True)
class SchoolPage:
    """One slide (`{"source_id","page"}`), as a review or a make-from-pages request names it."""
    source_id: str
    page: int

    @classmethod
    def from_value(cls, value: Any) -> "SchoolPage":
        d = _object(value)
        source_id = _id(d, "source_id")
        page = _int(d, "page")
        if not source_id or page is None or page <= 0:
            raise DecodeError("not a slide")
        return cls(source_id=source_id, page=page)


@dataclass
class SchoolSlides:
    """Slides of one deck a Study item points at (`{"source_id","deck","pages"}`)."""
    source_id: str = ""
    deck: str = ""
    # 1-based page numbers, in order, without repeats.
    pages: List[int] = field(default_factory=list)

    @classmethod
    def from_value(cls, value: Any) -> "SchoolSlides":
        d = _object(value)
        seen: Set[int] = set()
        pages: List[int] = []
        for p in _lossy_ints(d.get("pages")) or []:
            if p > 0 and p not in seen:
                seen.add(p)
                pages.append(p)
        return cls(source_id=_id(d, "source_id") or "", deck=_trim(_str(d, "deck") or ""), pages=pages)


@dataclass
class SchoolReview:
    """A school deadline's "Review (15 min)" (`deadline.review`): how long, and which slides."""
    minutes: int = 15
    pages: List[SchoolPage] = field(default_factory=list)

    @classmethod
    def from_value(cls, value: Any) -> "SchoolReview":
        d = _object(value)
        given = _int(d, "minutes")
        given = 15 if given is None else given
        minutes = given if 0 < given <= 240 else 15
        seen: Set[SchoolPage] = set()
        pages: List[SchoolPage] = []
        for page in _lossy(d.get("pages"), SchoolPage.from_value) or []:
            if page not in seen:
                seen.add(page)
                pages.append(page)
        return cls(minutes=minutes, pages=pages[:SchoolSlidesText.page_cap])

    @classmethod
    def decode(cls, json: str) -> Optional["SchoolReview"]:
        try:
            return cls.from_value(_parse(json))
        except DecodeError:
            return None

    @property
    def label(self) -> str:
        """"Review (15 min)"."""
        return f"Review ({self.minutes} min)"

    @property
    def offered(self) -> bool:
        """Only a review with slides to make cards from is offered."""
        return bool(self.pages)


class SchoolSlidesText:
    """The words and page lists for slides on Brief cards and Day rows."""
    # /study/generate takes at most this many pages.
    page_cap: ClassVar[int] = 40
    # A card or row names this many decks before "+N".
    deck_limit: ClassVar[int] = 2

    @staticmethod
    def pages(slides: List[SchoolSlides]) -> List[SchoolPage]:
        """Every page of every deck, in order, once each, at most `page_cap`."""
        seen: Set[SchoolPage] = set()
        out: List[SchoolPage] = []
        for deck in slides:
            if not deck.source_id:
                continue
            for page in deck.pages:
                if page <= 0:
                    continue
                ref = SchoolPage(source_id=deck.source_id, page=page)
                if ref not in seen:
                    seen.add(ref)
                    out.append(ref)
                if len(out) == SchoolSlidesText.page_cap:
                    return out
        return out

    @staticmethod
    def line(slides: List[SchoolSlides], pages_text: Callable[[List[int]], str]) -> Optional[str]:
        """"Lecture 7 · pp. 4–9, Lecture 8 · p. 2 +1": two decks, each with its pages (`pages_text` is
        StudyText.slidePages), then how many more decks. None with no slides."""
        decks = [s for s in slides if s.source_id or s.deck]
        if not decks:
            return None
        named = []
        for deck in decks[:SchoolSlidesText.deck_limit]:
            name = deck.deck if deck.deck else "Slides"
            named.append(name if not deck.pages else name + " · " + pages_text(deck.pages))
        more = len(decks) - len(named)
        return ", ".join(named) + (f" +{more}" if more > 0 else "")

    @staticmethod
    def covers(text: Optional[str]) -> Optional[str]:
        """A school deadline's or study block's "Lectures 7 and 8 cover it.", or None."""
        t = _trim(text or "")
        return t if t else None


@dataclass
class StudyBriefCardOpen:
    """Open the material Study already made."""
    CASE: ClassVar[str] = "open"
    material_id: str


@dataclass
class StudyBriefCardReview:
    """Make flash cards from these slides (at most 40), titled `title`."""
    CASE: ClassVar[str] = "review"
    pages: List[SchoolPage]
    title: str


StudyBriefCardAction = Union[StudyBriefCardOpen, StudyBriefCardReview]


@dataclass
class StudyBriefCard:
    """One study card in the Brief: Study's line, the slides it is about, and one action."""
    id: str
    text: str
    slides: List[SchoolSlides] = field(default_factory=list)
    action: Optional[StudyBriefCardAction] = None

    # Flash cards a "Review slides" or "Review (15 min)" makes.
    review_count: ClassVar[int] = 8

    @property
    def action_title(self) -> Optional[str]:
        """"Open quiz" or "Review slides"; None with nothing to do."""
        if isinstance(self.action, StudyBriefCardOpen):
            return "Open quiz"
        if isinstance(self.action, StudyBriefCardReview):
            return "Review slides"
        return None

    @classmethod
    def from_ready(cls, ready: StudyDaySummary.Ready) -> Optional["StudyBriefCard"]:
        """A ready item: Open quiz when Study made one, else Review slides when it names slides.
        None when it has no line to show."""
        text = _trim(ready.text)
        if not text:
            return None
        pages = SchoolSlidesText.pages(ready.slides)
        title = _trim(ready.title)
        action: Optional[StudyBriefCardAction]
        if ready.material_id is not None:
            action = StudyBriefCardOpen(material_id=ready.material_id)
        elif pages:
            action = StudyBriefCardReview(pages=pages, title=title if title else "Review")
        else:
            action = None
        return cls(id="ready:" + (ready.id if ready.id else text), text=text, slides=ready.slides, action=action)

    @classmethod
    def from_weak(cls, weak: StudyDaySummary.Weak) -> Optional["StudyBriefCard"]:
        """A weak topic: Review slides when it names slides. None when it has no line to show."""
        text = _trim(weak.text)
        if not text:
            return None
        pages = SchoolSlidesText.pages(weak.slides)
        topic = _trim(weak.topic)
        return cls(id="weak:" + (weak.id if weak.id else text), text=text, slides=weak.slides,
                   action=StudyBriefCardReview(pages=pages, title=topic if topic else "Review") if pages else None)


@dataclass
class StudyBriefCards:
    """The Brief's study cards and how many more are only in Study."""
    cards: List[StudyBriefCard] = field(default_factory=list)
    more: int = 0

    @property
    def is_empty(self) -> bool:
        return not self.cards

    @property
    def more_line(self) -> Optional[str]:
        """"+2 more in Study", or None."""
        return f"+{self.more} more in Study" if self.more > 0 else None


@dataclass
class StudyUpcomingRows:
    """School work a Brief or Day row lists, and how many more are only in Study."""
    items: List[StudyDaySummary.Due] = field(default_factory=list)
    more: int = 0

    @property
    def is_empty(self) -> bool:
        return not self.items and self.more == 0

    @property
    def more_line(self) -> Optional[str]:
        """"+3 more in Study", or None."""
        return f"+{self.more} more in Study" if self.more > 0 else None


# ---- "Add to calendar" on a Day study block ----

class BlockOperation(enum.Enum):
    ADD = "add"
    UNDO = "undo"


@dataclass
class BlockPhaseIdle:
    CASE: ClassVar[str] = "idle"


@dataclass
class BlockPhaseAdding:
    CASE: ClassVar[str] = "adding"


@dataclass
class BlockPhaseAdded:
    """Added this session, until a snapshot says so too."""
    CASE: ClassVar[str] = "added"
    source_id: Optional[str]


@dataclass
class BlockPhaseAddFailed:
    CASE: ClassVar[str] = "addFailed"
    value: str


@dataclass
class BlockPhaseUndoing:
    CASE: ClassVar[str] = "undoing"


@dataclass
class BlockPhaseUndone:
    """Undone this session, until a snapshot says so too."""
    CASE: ClassVar[str] = "undone"


@dataclass
class BlockPhaseUndoFailed:
    CASE: ClassVar[str] = "undoFailed"
    value: str


BlockPhase = Union[BlockPhaseIdle, BlockPhaseAdding, BlockPhaseAdded, BlockPhaseAddFailed, BlockPhaseUndoing,
                   BlockPhaseUndone, BlockPhaseUndoFailed]


@dataclass
class BlockShowNone:
    CASE: ClassVar[str] = "none"


@dataclass
class BlockShowAdd:
    """"Add to calendar"; `busy` while the request runs; `error` under the row."""
    CASE: ClassVar[str] = "add"
    busy: bool
    error: Optional[str]


@dataclass
class BlockShowAdded:
    """"Added to calendar", with Undo when it can be undone."""
    CASE: ClassVar[str] = "added"
    undo: bool
    busy: bool
    error: Optional[str]


BlockShow = Union[BlockShowNone, BlockShowAdd, BlockShowAdded]


@dataclass
class BlockOutcomeSucceeded:
    CASE: ClassVar[str] = "succeeded"
    source_id: Optional[str]


@dataclass
class BlockOutcomeFailed:
    CASE: ClassVar[str] = "failed"
    value: str


@dataclass
class BlockOutcomeRouteMissing:
    """The route is not there (an older service): hide the action, say nothing."""
    CASE: ClassVar[str] = "routeMissing"


BlockOutcome = Union[BlockOutcomeSucceeded, BlockOutcomeFailed, BlockOutcomeRouteMissing]


@dataclass
class StudyBlock:
    """The facts of one study block the row needs."""
    id: str
    kind: str
    start: float
    # None: the service has no add flow (the key is missing).
    added: Optional[bool]
    event_source_id: Optional[str]


@dataclass
class _ReplyBody:
    ok: Optional[bool] = None
    status: Optional[str] = None
    error: Optional[str] = None
    source_id: Optional[str] = None


def _graphemes(text: str) -> List[str]:
    """Characters as a reader counts them: a mark, a joiner sequence or a flag pair stays with its base.
    Close to Swift's Character, not the full Unicode rule set."""
    out: List[str] = []
    joined = False
    for c in text:
        cat = unicodedata.category(c)
        extends = cat in ("Mn", "Me", "Mc") or c in "‍️" or 0x1F3FB <= ord(c) <= 0x1F3FF
        pair = (out and len(out[-1]) == 1 and 0x1F1E6 <= ord(c) <= 0x1F1FF and 0x1F1E6 <= ord(out[-1]) <= 0x1F1FF)
        if out and (extends or joined or pair or (c == "\n" and out[-1] == "\r")):
            out[-1] += c
        else:
            out.append(c)
        joined = c == "‍"
    return out


class StudyBlockCalendar:
    """"Add to calendar" on a Day study block: what a row offers, the request, and where each block's
    add stands. The service rebuilds the block from its own plan and books it through its verified
    calendar bridge (`POST /study/blocks/{id}/add`, `.../undo`); the shell never writes a calendar here.
    A block whose JSON has no `added` key comes from a service without that flow and offers nothing."""

    id_prefix: ClassVar[str] = "study-block:"
    fallback_error: ClassVar[str] = "Couldn't add that to your calendar."
    undo_fallback_error: ClassVar[str] = "Couldn't undo that."
    # Undo's "changed" reply without a sentence of its own.
    changed_fallback: ClassVar[str] = "The event was changed in your calendar, so Harbor left it there."
    added_text: ClassVar[str] = "Added to calendar"
    error_cap: ClassVar[int] = 160
    timeout: ClassVar[float] = 60

    Operation = BlockOperation
    Block = StudyBlock
    Phase = BlockPhase
    Show = BlockShow
    Outcome = BlockOutcome

    @staticmethod
    def path_segment(id: str) -> str:
        """The block id as ONE path segment: everything but unreserved characters is percent-encoded,
        ":" and "/" included."""
        return quote(id, safe="-._~")

    @staticmethod
    def path(operation: BlockOperation, block_id: str) -> str:
        return "/study/blocks/" + StudyBlockCalendar.path_segment(block_id) + ("/add" if operation == BlockOperation.ADD else "/undo")

    @staticmethod
    def body(operation: BlockOperation, day: str, timezone: str) -> Dict[str, str]:
        """Add sends the day and zone the Day reads `/assistant/today` with; undo sends `{}`."""
        return {"day": day, "timezone": timezone} if operation == BlockOperation.ADD else {}

    @staticmethod
    def error_line(text: Optional[str], fallback: str = "Couldn't add that to your calendar.") -> str:
        """The service's reason on one line, at most 160 characters, or the fallback."""
        parts = [p for p in re.split(r"\r\n|[\n\r\v\f\x85  ]", text or "") if p]
        flat = _trim(" ".join(parts))
        if not flat:
            return fallback
        chars = _graphemes(flat)
        cap = StudyBlockCalendar.error_cap
        return "".join(chars[:cap - 1]) + "…" if len(chars) > cap else flat

    @staticmethod
    def _reply(data: Optional[str]) -> Optional[_ReplyBody]:
        """`{"ok", "status", "error"?, "block_id"?, "source_id"?}`, read leniently; None when it
        isn't an object."""
        if data is None:
            return None
        try:
            text = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else data
            d = _object(_parse(text))
        except (DecodeError, UnicodeDecodeError):
            return None
        return _ReplyBody(ok=_bool(d, "ok"), status=_str(d, "status"), error=_str(d, "error"),
                          source_id=_str(d, "source_id"))

    @staticmethod
    def outcome(operation: BlockOperation, status: Optional[int], data: Optional[str]) -> BlockOutcome:
        """What a reply means. `status` None is a transport error (no reply). A 404 whose body is not
        this route's reply is a missing route; a 404 carrying `ok` is the route saying it couldn't
        find the block."""
        fallback = StudyBlockCalendar.fallback_error if operation == BlockOperation.ADD else StudyBlockCalendar.undo_fallback_error
        if status is None:
            return BlockOutcomeFailed(fallback)
        reply = StudyBlockCalendar._reply(data)
        if status == 404 and (reply is None or reply.ok is None):
            return BlockOutcomeRouteMissing()
        # Undo of an event already deleted from the calendar ("gone"): it is off the calendar, which
        # is what Undo asked for.
        if operation == BlockOperation.UNDO and reply is not None and reply.ok is True and reply.status == "gone":
            return BlockOutcomeSucceeded(None)
        if 200 <= status < 300 and reply is not None and reply.ok is True:
            return BlockOutcomeSucceeded(reply.source_id)
        # Undo of an event changed in the calendar ("changed"): the service left it alone and says so;
        # the row stays added, with Undo (Ledger.show).
        changed = operation == BlockOperation.UNDO and reply is not None and reply.status == "changed"
        return BlockOutcomeFailed(StudyBlockCalendar.error_line(
            reply.error if reply is not None else None,
            StudyBlockCalendar.changed_fallback if changed else fallback))


@dataclass
class StudyBlockLedger:
    """Every block's add this session, and whether the routes exist."""
    phases: Dict[str, BlockPhase] = field(default_factory=dict)
    # When each block's last request finished (seconds since 1970): a snapshot made after it is the
    # truth, whatever this session did.
    finished_at: Dict[str, float] = field(default_factory=dict)
    # A 404 from an older service hides the action for the session.
    route_missing: bool = False

    def phase(self, id: str) -> BlockPhase:
        return self.phases.get(id, BlockPhaseIdle())

    def show(self, block: StudyBlock, now: float, calendar_sync: bool = False) -> BlockShow:
        """`calendar_sync`: Day calendar sync is on, so it puts the block on the calendar itself and
        the old Add to calendar is hidden (a tap would make a second event). An added block keeps its
        line and Undo."""
        shown = self._show_ignoring_sync(block, now)
        if calendar_sync and isinstance(shown, BlockShowAdd):
            return BlockShowNone()
        return shown

    def _show_ignoring_sync(self, block: StudyBlock, now: float) -> BlockShow:
        if block.kind != "study" or not block.id.startswith(StudyBlockCalendar.id_prefix) or block.added is None:
            return BlockShowNone()
        can_act = not self.route_missing
        future = block.start > now
        phase = self.phase(block.id)
        if isinstance(phase, BlockPhaseAdding):
            return BlockShowAdd(busy=True, error=None)
        if isinstance(phase, BlockPhaseAddFailed):
            return BlockShowAdd(busy=False, error=phase.value) if can_act and future else BlockShowNone()
        if isinstance(phase, BlockPhaseAdded):
            return BlockShowAdded(undo=can_act and (phase.source_id is not None or block.event_source_id is not None),
                                  busy=False, error=None)
        if isinstance(phase, BlockPhaseUndoing):
            return BlockShowAdded(undo=True, busy=True, error=None)
        if isinstance(phase, BlockPhaseUndoFailed):
            return BlockShowAdded(undo=can_act, busy=False, error=phase.value)
        if isinstance(phase, BlockPhaseUndone):
            return BlockShowAdd(busy=False, error=None) if can_act and future else BlockShowNone()
        if block.added:
            return BlockShowAdded(undo=can_act and block.event_source_id is not None, busy=False, error=None)
        return BlockShowAdd(busy=False, error=None) if can_act and future else BlockShowNone()

    def begin(self, operation: BlockOperation, id: str) -> bool:
        """Starts a request; false when one is already running for the block or the route is gone."""
        if self.route_missing or isinstance(self.phase(id), (BlockPhaseAdding, BlockPhaseUndoing)):
            return False
        self.phases[id] = BlockPhaseAdding() if operation == BlockOperation.ADD else BlockPhaseUndoing()
        return True

    def finish(self, operation: BlockOperation, id: str, outcome: BlockOutcome, at: Optional[float] = None) -> None:
        self.finished_at[id] = time.time() if at is None else at
        if isinstance(outcome, BlockOutcomeRouteMissing):
            self.route_missing = True
            self.phases[id] = BlockPhaseIdle()
        elif operation == BlockOperation.ADD:
            self.phases[id] = (BlockPhaseAdded(source_id=outcome.source_id) if isinstance(outcome, BlockOutcomeSucceeded)
                               else BlockPhaseAddFailed(outcome.value))
        else:
            self.phases[id] = BlockPhaseUndone() if isinstance(outcome, BlockOutcomeSucceeded) else BlockPhaseUndoFailed(outcome.value)

    def settle(self, id: str, snapshot_added: Optional[bool], generated_at: Optional[float] = None) -> None:
        """A snapshot of the block: once it agrees with what this session did, it is the truth. One
        made after the last request finished (`generated_at`) is the truth even when it disagrees: an
        event added here and then deleted from the calendar comes back `added: false`, so the row
        offers Add again rather than keeping "Added to calendar". An error line stays while the
        snapshot agrees with it."""
        fresh = False
        if snapshot_added is not None and generated_at is not None:
            finished = self.finished_at.get(id)
            fresh = True if finished is None else generated_at >= finished
        phase = self.phase(id)
        if isinstance(phase, BlockPhaseAdded):
            if snapshot_added is True or fresh:
                self.phases[id] = BlockPhaseIdle()
        elif isinstance(phase, BlockPhaseUndone):
            if snapshot_added is False or fresh:
                self.phases[id] = BlockPhaseIdle()
        elif isinstance(phase, BlockPhaseAddFailed):
            if fresh and snapshot_added is True:
                self.phases[id] = BlockPhaseIdle()
        elif isinstance(phase, BlockPhaseUndoFailed):
            if fresh and snapshot_added is False:
                self.phases[id] = BlockPhaseIdle()

    def settle_blocks(self, blocks: List[StudyBlock], generated_at: float) -> None:
        """A fresh plan: every block this session acted on, against the plan's facts."""
        for block in blocks:
            if block.id in self.phases:
                self.settle(block.id, block.added, generated_at)


StudyBlockCalendar.Ledger = StudyBlockLedger  # type: ignore[attr-defined]


# ---- the rule an assignment link must pass ----

class LinkCheck(NamedTuple):
    url: str
    kind: str


_REFUSED_WORDS = frozenset({"take", "attempt", "attempts", "preview", "start", "history", "speedgrader",
                            "externaltools", "lti", "launch", "login", "logout", "signin", "signout", "sso",
                            "saml", "oauth"})
_SECRET_KEY_PARTS = frozenset({"token", "sig", "signature", "auth", "apikey", "key", "session", "sid", "otp",
                               "code", "nonce", "jwt", "ticket", "reset", "verify", "confirm", "login", "magic",
                               "hash", "secret", "password"})
_QUIZ_SEGMENTS = frozenset({"quizzes", "quiz", "exams", "exam", "assessments"})
# Characters the app's URL type percent-encodes in the path and query of the address it hands back.
_ENCODED_ON_OUTPUT = re.compile(r"[\"<>\[\\\]^`{|}]")
_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _is_word(c: str) -> bool:
    return c.isascii() and c.isalnum()


def _words(text: str) -> Set[str]:
    lower = text.lower()
    out = {w for w in re.split(r"[^A-Za-z0-9]+", "".join(c if _is_word(c) else " " for c in lower)) if w}
    out.add("".join(c for c in lower if _is_word(c)))
    return out


def _unquote(text: str) -> str:
    """Percent-decoded as UTF-8, a bad byte becoming U+FFFD."""
    out = bytearray()
    i = 0
    data = text.encode("utf-8")
    while i < len(data):
        if data[i] == 0x25:
            out.append(int(data[i + 1:i + 3], 16))
            i += 3
        else:
            out.append(data[i])
            i += 1
    return out.decode("utf-8", errors="replace")


class StudyLinkRule:
    """The rule an assignment link must pass before the Brief offers it or opens it, mirroring the
    service's (service/study/plan.py `link`): the person clicks it, so a quiz's landing page is
    allowed, but nothing that starts, takes, previews, submits or launches something, signs in or
    out, or carries credentials, a one-time key or a fragment."""

    # A path segment, query name or value made of (or run together from) one of these is refused.
    refused_words: ClassVar[frozenset] = _REFUSED_WORDS
    # A query name with one of these parts (split at _ and -) is a signed or one-time link.
    secret_key_parts: ClassVar[frozenset] = _SECRET_KEY_PARTS
    quiz_segments: ClassVar[frozenset] = _QUIZ_SEGMENTS

    @staticmethod
    def check(raw: str) -> Optional[LinkCheck]:
        """The url and "assignment" or "quiz_page", or None when it must not be opened."""
        if not raw.startswith("https://") or len(raw) > 2048:
            return None
        # Printable ASCII only: no spaces, controls, backslash or fragment.
        for c in raw:
            v = ord(c)
            if v < 0x21 or v > 0x7E or c == "\\" or c == "#":
                return None
        if _PERCENT.search(raw):
            return None
        rest = raw[len("https://"):]
        cut = len(rest)
        for stop in "/?":
            at = rest.find(stop)
            if at != -1:
                cut = min(cut, at)
        authority, remainder = rest[:cut], rest[cut:]
        if "@" in authority:
            return None
        if authority.startswith("["):
            close = authority.find("]")
            if close == -1:
                return None
            host, after = authority[:close + 1], authority[close + 1:]
        else:
            colon = authority.find(":")
            host, after = (authority, "") if colon == -1 else (authority[:colon], authority[colon:])
        # A port, empty ("host:") apart, is refused.
        if after not in ("", ":"):
            return None
        if not host or "%" in host or not host.isascii():
            return None
        if any(label.lower().startswith("xn--") for label in host.lower().split(".")):
            return None
        raw_path, _, raw_query = remainder.partition("?")
        has_query = "?" in remainder
        path = _unquote(raw_path)
        query = _unquote(raw_query) if has_query else ""
        if "%" in path or "%" in query:  # encoded twice: refused
            return None
        segments = [s for s in path.lower().split("/") if s]
        if any(not _words(s).isdisjoint(_REFUSED_WORDS) for s in segments):
            return None
        if any(a == "submissions" and b == "new" for a, b in zip(segments, segments[1:])):
            return None
        if query:
            if not _words(query).isdisjoint(_REFUSED_WORDS):
                return None
            for piece in raw_query.split("&"):
                name, eq, value = piece.partition("=")
                name = _unquote(name).lower()
                value_text = _unquote(value) if eq else ""
                if not _words(name).isdisjoint(_REFUSED_WORDS) or not _words(value_text).isdisjoint(_REFUSED_WORDS):
                    return None
                pieces = {p for p in re.split(r"[_-]", name) if p}
                if not pieces.isdisjoint(_SECRET_KEY_PARTS):
                    return None
        url = raw_to_url(raw, len("https://") + len(authority))
        return LinkCheck(url=url, kind="assignment" if _QUIZ_SEGMENTS.isdisjoint(segments) else "quiz_page")


def raw_to_url(raw: str, host_end: int) -> str:
    """The address as the app's URL type spells it: characters that may not stand in a path or query
    are percent-encoded."""
    return raw[:host_end] + _ENCODED_ON_OUTPUT.sub(lambda m: "%%%02X" % ord(m.group(0)), raw[host_end:])


# ---- Words the Study page shares with the Brief and the Day ----

def slide_pages(pages: List[int]) -> str:
    """"p. 4", "pp. 4–9", "pp. 2, 5, 7", "pp. 1–3, 8". Duplicates and pages below 1 are dropped."""
    runs: List[List[int]] = []
    for page in sorted({p for p in pages if p >= 1}):
        if runs and page == runs[-1][1] + 1:
            runs[-1][1] = page
        else:
            runs.append([page, page])
    if not runs:
        return ""
    if len(runs) == 1 and runs[0][0] == runs[0][1]:
        return f"p. {runs[0][0]}"
    return "pp. " + ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in runs)


def _due_day(ts: float, now: float, calendar: DayCalendar, weekday: bool) -> str:
    at, today = calendar.components(ts), calendar.components(now)
    names = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return ((names[at.weekday - 1] + ", " if weekday else "") + f"{months[at.month - 1]} {at.day}"
            + ("" if at.year == today.year else f", {at.year}"))


def due_short(item: "StudyDaySummary.Due", now: float, calendar: DayCalendar, locale: str) -> str:
    """"Today 11:59 PM", "Tomorrow", "Mon, Nov 16", "No date"; for work that is past, "Missing since Nov 12",
    "Submitted" or "Graded"."""
    due, done = item.due_ts, item.status in ("submitted", "graded")
    # An all-day item is due through the end of its day.
    past = due is not None and (calendar.add_days(calendar.start_of_day(due), 1) if item.all_day else due) <= now
    if not done and (item.status == "missing" or past):
        return "Missing" if due is None else "Missing since " + _due_day(due, now, calendar, False)
    if due is None:
        return "No date"
    if past:
        return "Graded" if item.status == "graded" else "Submitted"
    at = calendar.components(due)
    if item.all_day:
        clock = ""
    elif HarborClock.uses_24_hour(locale):
        clock = f" {at.hour:02d}:{at.minute:02d}"
    else:
        clock = f" {at.hour % 12 or 12}:{at.minute:02d} {'AM' if at.hour < 12 else 'PM'}"
    start = calendar.start_of_day(now)
    if due < calendar.add_days(start, 1):
        return "Today" + clock
    if due < calendar.add_days(start, 2):
        return "Tomorrow" + clock
    return _due_day(due, now, calendar, True)
