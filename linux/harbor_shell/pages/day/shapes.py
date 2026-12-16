"""What the Day draws, as plain frozen values.

The presenter makes these from the store; the view draws them. Being values, two of them compare equal
when they would look the same, which is how the view redraws only what changed. An action is a tuple,
`("keep", item_id, 30)`: its first word names a `do_<word>` method on the presenter. No GTK here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

Do = tuple


@dataclass(frozen=True)
class Act:
    """A button or a menu line. `say` is what a screen reader says when the label alone is not enough."""
    label: str
    do: Do
    say: str = ""
    tip: str = ""
    enabled: bool = True
    primary: bool = False
    danger: bool = False


@dataclass(frozen=True)
class Line:
    """One line of words, with a button beside it when there is one. `tone` is a kit tone."""
    text: str
    tone: str = "secondary"
    act: Act | None = None
    key: str = ""


# ---- the top

@dataclass(frozen=True)
class WeekCard:
    day: str
    weekday: str
    number: int
    count: str
    short: str
    shown: bool
    today: bool
    segments: tuple[tuple[float, float, bool], ...]
    now: float | None
    has_load: bool
    spoken: str
    tip: str
    do: Do


@dataclass(frozen=True)
class Week:
    cards: tuple[WeekCard, ...]
    full: bool


@dataclass(frozen=True)
class Access:
    """A source Harbor cannot read: why, and the setting that fixes it."""
    icon: str
    headline: str
    detail: str
    fix: Act | None


@dataclass(frozen=True)
class AllDay:
    text: str
    more: int
    held: bool
    spoken: str
    tip: str


@dataclass(frozen=True)
class Head:
    access: tuple[Access, ...]
    blurb: str
    fix: Act | None
    all_day: AllDay | None


# ---- rows

@dataclass(frozen=True)
class Row:
    """One thing on the agenda, in the list or in Later today (`lane`)."""
    key: str
    top: str
    bottom: str
    title: str
    detail: str
    style: str
    icon: str = ""
    covers: str = ""
    status: str = ""
    status_bad: bool = False
    failure: str = ""
    over: bool = False
    struck: bool = False
    fraction: float | None = None
    lane: bool = False
    buttons: tuple[Act, ...] = ()
    menu: tuple[Act | None, ...] = ()
    busy: str = ""
    question: tuple[str, Act, Act] | None = None
    spoken: str = ""
    tip: str = ""


@dataclass(frozen=True)
class Free:
    text: str


@dataclass(frozen=True)
class NowMark:
    time: str


@dataclass(frozen=True)
class Next:
    """The card for the next thing on the clock, or the one line that says nothing is."""
    label: str
    free: str
    row: Row | None
    nothing: str = ""


@dataclass(frozen=True)
class Agenda:
    lane: bool
    earlier: Act | None
    earlier_text: str
    earlier_rows: tuple[Row, ...]
    rows: tuple[Row | Free | NowMark, ...]
    more: Act | None


@dataclass(frozen=True)
class Offer:
    text: str
    acts: tuple[Act, ...]


# ---- the side questions

@dataclass(frozen=True)
class StaleRow:
    title: str
    detail: str
    failure: str
    acts: tuple[Act, ...]
    busy: bool


@dataclass(frozen=True)
class Stale:
    keep_all: Act | None
    explanation: str
    rows: tuple[StaleRow, ...]
    more: Act | None


@dataclass(frozen=True)
class FitRow:
    icon: str
    title: str
    detail: str
    failure: str
    added: bool
    busy: bool
    acts: tuple[Act, ...]
    spoken: str


@dataclass(frozen=True)
class Fit:
    rows: tuple[FitRow, ...]
    more: str
    waiting: Act | None


@dataclass(frozen=True)
class SchoolRow:
    icon: str
    title: str
    course: str
    due: str
    tip: str


@dataclass(frozen=True)
class School:
    more: str
    rows: tuple[SchoolRow, ...]
    spoken: str
    open: Act


# ---- the evening check-in

@dataclass(frozen=True)
class Slot:
    label: str
    reason: str
    act: Act


@dataclass(frozen=True)
class Mover:
    """"Move to...": Harbor's free times, then a day and time of the person's own."""
    title: str
    now_label: str
    state: str                        # "loading", "failed", "none" or "slots"
    text: str
    retry: Act | None
    slots: tuple[Slot, ...]
    other: bool
    other_act: Act | None
    days: tuple[Act, ...]
    day_label: str
    times: tuple[Act, ...]
    time_label: str
    go: Act | None
    note: str
    back: Act


@dataclass(frozen=True)
class TaskRow:
    title: str
    carried: str
    acts: tuple[Act, ...]


@dataclass(frozen=True)
class EventRow:
    time: str
    title: str
    struck: bool
    text: str
    undo_text: str
    undo: Act | None
    countdown: float | None = field(compare=False)
    buttons: tuple[Act, ...]
    failure: str
    retry: Act | None
    quiet: str                        # a line in place of buttons: "Kept", "Cancelling…", a result
    tip: str
    id: str = ""


@dataclass(frozen=True)
class CheckIn:
    title: str
    headline: str
    first: str
    tasks: tuple[TaskRow, ...]
    events_line: str
    events: tuple[EventRow, ...]
    mover: Mover | None
    outcomes: tuple[Line, ...]
    error: str
    footer: str
    done: Act | None


@dataclass(frozen=True)
class Goal:
    goal: str
    line: str
    acts: tuple[Act, ...]
    note: str
    enabled: bool


# ---- the foot

@dataclass(frozen=True)
class AddRow:
    minutes: int
    options: tuple[Act, ...]
    add: Act
    error: str = ""


@dataclass(frozen=True)
class Choice:
    """A menu that shows what is chosen."""
    label: str
    options: tuple[Act, ...]
    tip: str
    enabled: bool = True


@dataclass(frozen=True)
class PlanTask:
    """One of the person's own tasks. `undo` alone once it was removed."""
    id: str
    title: str
    detail: str
    done: bool
    check: Act | None
    lengths: tuple[Act, ...]
    menu: tuple[Act, ...]
    failure: str = ""
    undo: Act | None = None


@dataclass(frozen=True)
class TaskEditor:
    key: str
    heading: str
    zone: str
    kind: Choice
    minutes: Choice
    priority: Choice
    due: tuple[Choice, Choice] | None
    due_toggle: Act
    pin: Choice | None
    pin_toggle: Act
    save: Act
    cancel: Act
    error: str


@dataclass(frozen=True)
class Example:
    """The email as it would read today. `refused`: why it can't be turned on."""
    route: str
    subject: str
    body: str
    explanation: str
    refused: str


@dataclass(frozen=True)
class Email:
    about: str
    state: str
    lines: tuple[Line, ...]
    to: Choice | None
    time: Choice | None
    zone: Choice | None
    example: Example | None
    go: Act | None
    pause: Act | None
    refresh: Act
    error: str


@dataclass(frozen=True)
class Planning:
    day: Choice
    start: Choice
    end: Choice
    use: Act
    hours_note: str
    tasks: tuple[PlanTask, ...]
    new: Act
    editor: TaskEditor | None
    error: str
    email: Email | None
    email_toggle: Act


@dataclass(frozen=True)
class Foot:
    make: Act
    plan: Act
    replan: Act | None
    menu: tuple[Act | None, ...]


@dataclass(frozen=True)
class Report:
    """The open problem report, under the Day: what it is about (`key`), the person's note, planner details
    (None when there are none to include), the exact text Save writes, and how the last save went."""
    key: str
    note: str
    details: bool | None
    preview: str
    status: str
    saved: bool


@dataclass(frozen=True)
class Lead:
    warning: Line | None
    after_hours: Line | None
    offer: Offer | None
    mover: Mover | None
    next: Next | None
    agenda: Agenda | None
    stale: Stale | None


@dataclass(frozen=True)
class Rest:
    fit: Fit | None
    school: School | None


@dataclass(frozen=True)
class Page:
    """The whole Day. `loading` is a line of words while there is no plan to draw; `faded` while the day
    shown is a stand-in for the one being read."""
    notices: tuple[Line, ...]
    week: Week
    checkin: CheckIn | None
    goal: Goal | None
    head: Head | None
    lead: Lead | None
    rest: Rest | None
    loading: str
    faded: bool
    add: AddRow | None
    planning: Planning | None
    foot: Foot
