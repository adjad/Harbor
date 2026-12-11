"""What READY FOR YOU draws, as plain values.

The widgets in ready.py, emails.py and reply.py draw these and nothing else, so two equal values need no
redraw. A button is a `Btn`: what it says, and the presenter action (`ReadyPresenter.do(name, ref, arg)`) a
click runs. No display here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Union


@dataclass(frozen=True)
class Line:
    """A sentence under a card or row. `tone`: "bad", "warn", "muted" or "plain"."""
    text: str
    tone: str = "muted"


@dataclass(frozen=True)
class Btn:
    """A button. `style`: "primary", "quiet", "small", "link", "icon" (round, `icon` only) or "bare"."""
    do: str
    ref: str = ""
    arg: str = ""
    label: str = ""
    icon: str = ""
    tip: str = ""
    spoken: str = ""
    style: str = "quiet"
    enabled: bool = True
    # A small icon after the label (a chevron for something that opens).
    trail: str = ""
    # Set apart and quieter: a permanent Dismiss or Clear beside Send.
    faint: bool = False


@dataclass(frozen=True)
class Busy:
    """A spinner and what is going on."""
    text: str = ""
    spoken: str = ""


@dataclass(frozen=True)
class Done:
    """A finished action's words; `warns` draws the attention mark instead of the check."""
    text: str
    warns: bool = False


Item = Union[Btn, Busy, Done]


@dataclass(frozen=True)
class Seg:
    """One side of the Today | Earlier switch."""
    id: str
    title: str
    tip: str
    spoken: str
    enabled: bool


@dataclass(frozen=True)
class Switch:
    segments: tuple[Seg, ...]
    chosen: str


@dataclass(frozen=True)
class Pager:
    """"‹ 2 of 4 ›"."""
    text: str
    spoken: str
    back: Btn
    ahead: Btn


@dataclass(frozen=True)
class Head:
    """A large card's top. `rows` are the parts of each row, left to right (HeadPart values)."""
    tag: str
    meta: str
    # "NEW" or "EARLIER" before the meta line (Ready only), and which one.
    group_word: str
    group: str
    meta_tip: str
    rows: tuple[tuple[str, ...], ...]
    switch: Switch | None
    pager: Pager | None
    trailing: tuple[Item, ...]


@dataclass(frozen=True)
class Text:
    """A block of words. `kind`: "plain", "clamp" (cut at `lines` with More), "quote" (the drafted reply, set
    in), "context" (what a reply answers, one line), "source" (an email's own words, italic)."""
    text: str
    kind: str = "plain"
    lines: int = 0
    tip: str = ""
    spoken: str = ""


@dataclass(frozen=True)
class Who:
    """An email's sender line and when it arrived."""
    line: str
    spoken: str
    time: str


@dataclass(frozen=True)
class Member:
    """One thing a grouped "Harbor did this" card did, with its own Undo."""
    id: str
    title: str
    when: str
    item: Item | None
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class Consent:
    """The one question after a click Harbor could have done itself."""
    ref: str
    question: str
    yes: Btn
    not_now: Btn
    problem: str = ""


@dataclass(frozen=True)
class Draft:
    """A reply's draft open for editing. `text` is the person's or Harbor's; the editor keeps its own while
    it has the focus."""
    ref: str
    text: str
    editable: bool
    # What the reply answers (whole), or a quote from the source.
    context: str
    context_spoken: str
    source: str
    to: str
    original: str
    send: Item | None


@dataclass(frozen=True)
class Page:
    """One page of the large card: a card, a to-do or an email."""
    kind: str
    id: str
    spoken: str
    head: Head
    title: str
    who: Who | None = None
    from_line: str = ""
    subject: str = ""
    texts: tuple[Text, ...] = ()
    members: tuple[Member, ...] = ()
    notes: tuple[str, ...] = ()
    more: str = ""
    did: str = ""
    did_icon: str = "check"
    draft: Draft | None = None
    actions: tuple[Item, ...] = ()
    lock: str = ""
    lock_tip: str = ""
    consent: Consent | None = None
    lines: tuple[Line, ...] = ()
    # The thread whose reply composer is open under this page ("" for none).
    reply: str = ""


@dataclass(frozen=True)
class Row:
    """A compact row: tag, title and a muted line, then its buttons."""
    key: str
    tag: str
    title: str
    detail: str
    tip: str
    spoken: str
    items: tuple[Item, ...]
    lines: tuple[Line, ...] = ()
    consent: Consent | None = None


@dataclass(frozen=True)
class More:
    """"+2 more · Show all" and "+1 more in Study"."""
    show: Btn | None
    study: Btn | None


@dataclass(frozen=True)
class Notes:
    """What Found in your mail couldn't check or held back."""
    failed: str = ""
    failed_tip: str = ""
    retry: Btn | None = None
    held: str = ""
    held_toggle: Btn | None = None
    held_open: bool = False
    held_rows: tuple[Row, ...] = ()
    held_line: str = ""
    held_retry: Btn | None = None
    unchecked: str = ""


@dataclass(frozen=True)
class Log:
    icon: str
    text: str
    ago: str


@dataclass(frozen=True)
class Added:
    """One thing Harbor did: a row with its Undo, or a group of them."""
    row: Row | None
    members: tuple[Member, ...] = ()
    notes: tuple[str, ...] = ()
    more: str = ""


@dataclass(frozen=True)
class Acting:
    """The box at the foot: "ON Acting for you · 3 today", what Harbor added with its Undo, and the log. With
    `on` false only what Harbor added shows, without the box."""
    on: bool
    count: str
    spoken: str
    tip: str
    log_button: Btn | None
    added: tuple[Added, ...]
    log_open: bool
    log: tuple[Log, ...]
    log_empty: str
    # Stacked with one thing added: the label, it and Log share a line.
    one_line: bool


@dataclass(frozen=True)
class Tabs:
    chosen: str
    ready: int
    emails: int


@dataclass(frozen=True)
class Header:
    count: int
    source: tuple[str, ...]
    source_spoken: str
    accounts: tuple[Btn, ...]
    account: str
    analyze: Btn | None


@dataclass(frozen=True)
class Progress:
    text: str
    fraction: float | None


@dataclass(frozen=True)
class Empty:
    """With nothing ready: one line, Analyze now under it, the acting log and what Found in your mail held."""
    line: str
    analyze: Btn | None
    accounts: tuple[Btn, ...]
    account: str
    acting_log: Btn | None
    log_open: bool
    log: tuple[Log, ...]
    log_empty: str
    notes: Notes | None


@dataclass(frozen=True)
class ReadyBody:
    page: Page | None
    rows: tuple[Row, ...]
    more: More | None
    found_confirmation: str
    notes: Notes | None
    acting: Acting | None


@dataclass(frozen=True)
class Panel:
    """Everything READY FOR YOU draws now."""
    empty: Empty | None
    header: Header | None
    tabs: Tabs | None
    progress: Progress | None
    analyze_error: str
    ready: ReadyBody | None
    board: "Board | None"
    # The Emails tab has the Brief to itself: no lists beside it.
    emails_alone: bool
    # An email on the board, or a card on Ready, has a reply composer open.
    replying: bool = False


@dataclass(frozen=True)
class BoardRow:
    id: str
    sender: str
    gist: str
    drafted: bool
    open: bool
    tip: str
    spoken: str
    hint: str


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    count: int
    tail: str
    open: bool
    warm: bool
    preview: str
    empty_line: str
    tip: str
    spoken: str
    hint: str
    rows: tuple[BoardRow, ...]
    more: Btn | None


@dataclass(frozen=True)
class Board:
    """The Emails tab: the opened email above, then three sections."""
    opened: Page | None
    sections: tuple[Section, ...]


@dataclass(frozen=True)
class ReplyView:
    """The reply composer under an email: who it goes to, the draft, how it stands and what can be done."""
    ref: str
    header: str
    recipients: tuple[tuple[str, str], ...]
    subject: str
    drafting: bool
    text: str
    editable: bool
    status: str
    tone: str
    items: tuple[Item, ...]
    # Ctrl+Enter in the draft sends (None when it can't).
    send: Btn | None


@dataclass(frozen=True)
class Found:
    """Found in your mail on its own, for the Brief without the engine's cards."""
    rows: tuple[Row, ...]
    confirmation: str
    notes: Notes | None
