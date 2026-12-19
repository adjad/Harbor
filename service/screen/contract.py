"""The shared types of app control. Every other module in this package, the Swift
side and the benchmark are written against this file, so change it only with all
of them in view.

Two boundaries are fixed here:

1. The wire shapes the backend and the app exchange (`screen_snapshot`,
   `screen_act`, `screen_end`), as plain JSON dictionaries. `Snapshot.from_wire`
   and `Action.to_wire` are the only translators.
2. The interfaces the task loop is given (`Driver`, `Completer`, `Gate`), so the
   loop never imports the app bridge, the model client or the approver, and a
   test or a benchmark can stand in for each.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

# ---------------------------------------------------------------------------
# Wire event names (backend -> app, answered through /assistant/action_result)
# ---------------------------------------------------------------------------

EVENT_SNAPSHOT = "screen_snapshot"   # {task_id, max_nodes} -> snapshot wire dict
EVENT_ACT = "screen_act"             # {task_id, ...Action.to_wire(), observe, max_nodes} -> act wire dict
EVENT_END = "screen_end"             # {task_id} -> {ok}

# Error codes the app answers with (`{"ok": false, "error": <code>, "detail": str}`).
ERR_NOT_PERMITTED = "not_permitted"  # Accessibility is not granted to Harbor
ERR_BLOCKED = "blocked"              # the app, window or element is on the never-touch list
ERR_STALE = "stale"                  # the element is gone or is no longer the one that was shown
ERR_NOT_FOUND = "not_found"          # no such element, menu item or app
ERR_NO_WINDOW = "no_window"          # nothing in front to read
ERR_FAILED = "failed"                # the action was sent and the app refused it
ERR_TIMEOUT = "timeout"              # the app did not answer in time
ERR_DISCONNECTED = "disconnected"    # the Harbor app is not connected to the backend
ERR_USER_ACTIVE = "user_active"      # the person is using the mouse or keyboard: Harbor steps back


class ScreenError(Exception):
    """A snapshot or action that could not be carried out. `code` is one of ERR_*."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


# ---------------------------------------------------------------------------
# What the app reads from the front window
# ---------------------------------------------------------------------------

Checked = Literal["on", "off", "mixed"]

# The role words the app sends, and the only ones. Anything it cannot place is "element".
ROLES = (
    "button", "link", "textfield", "textarea", "searchfield", "combobox", "checkbox", "radio",
    "switch", "popup", "menubutton", "tab", "slider", "stepper", "row", "cell", "text", "heading",
    "image", "list", "table", "outline", "group", "toolbar", "menu", "menuitem", "scrollarea",
    "webarea", "dialog", "sheet", "window", "element",
)


@dataclass(frozen=True)
class Node:
    """One element of the front window.

    `id` is a small number the app hands out per task, starting at 1, and keeps
    for the same element for the whole task; it is what the model writes.
    `fp` is the app's fingerprint of the element (its role, label and the roles
    above it). It never goes to the model: it travels back with an action so the
    app can refuse one aimed at an element that has since been replaced.
    """

    id: int
    role: str                       # a short lower-case word: "button", "textfield", "checkbox", ...
    parent: int | None = None
    depth: int = 0
    label: str = ""
    value: str = ""                 # never set for a secure field
    placeholder: str = ""
    enabled: bool = True
    focused: bool = False
    selected: bool = False
    checked: Checked | None = None
    secure: bool = False
    can_press: bool = False         # pressing means something here (button, link, checkbox, tab, row, menu item)
    can_set: bool = False           # its text can be replaced (text field, text area, combo box, search field)
    can_scroll: bool = False
    more: int = 0                   # children the app left out (off screen, or past a list's row cap)
    url: str = ""
    fp: str = ""
    # The app could not read this text element's value: `value` is unknown, not empty.
    # Sent by the app as "value_unread": true; absent otherwise, never for a secure field.
    value_unread: bool = False

    @classmethod
    def from_wire(cls, raw: dict[str, Any]) -> "Node":
        checked = raw.get("checked")
        return cls(
            id=int(raw["id"]), role=str(raw.get("role") or "element"),
            parent=(int(raw["parent"]) if raw.get("parent") is not None else None),
            depth=int(raw.get("depth") or 0),
            label=str(raw.get("label") or ""), value=str(raw.get("value") or ""),
            placeholder=str(raw.get("placeholder") or ""),
            enabled=raw.get("enabled") is not False, focused=raw.get("focused") is True,
            selected=raw.get("selected") is True,
            checked=checked if checked in ("on", "off", "mixed") else None,
            secure=raw.get("secure") is True,
            can_press=raw.get("can_press") is True, can_set=raw.get("can_set") is True,
            can_scroll=raw.get("can_scroll") is True,
            more=int(raw.get("more") or 0), url=str(raw.get("url") or ""), fp=str(raw.get("fp") or ""),
            value_unread=raw.get("value_unread") is True and raw.get("secure") is not True)


@dataclass(frozen=True)
class Snapshot:
    """The front window as the app read it, in reading order (parents before children)."""

    app_name: str
    bundle_id: str
    window_title: str = ""
    modal: bool = False             # a sheet, dialog or alert is in front
    default_id: int | None = None   # the button Return presses
    cancel_id: int | None = None    # the button Escape presses
    focus_id: int | None = None
    nodes: tuple[Node, ...] = ()
    truncated: bool = False         # the app stopped early (its node cap or its time budget)
    elapsed_ms: int = 0

    def node(self, node_id: int) -> Node | None:
        for n in self.nodes:
            if n.id == node_id:
                return n
        return None

    @classmethod
    def from_wire(cls, raw: dict[str, Any]) -> "Snapshot":
        """Raises ScreenError for an answer that carries an error instead of a window."""
        if raw.get("ok") is not True:
            raise ScreenError(str(raw.get("error") or ERR_FAILED), str(raw.get("detail") or ""))
        app = raw.get("app") or {}
        window = raw.get("window") or {}

        def ident(key: str) -> int | None:
            value = window.get(key) if key != "focus" else raw.get("focus")
            return int(value) if isinstance(value, int) and not isinstance(value, bool) else None

        return cls(
            app_name=str(app.get("name") or ""), bundle_id=str(app.get("bundle_id") or ""),
            window_title=str(window.get("title") or ""), modal=window.get("modal") is True,
            default_id=ident("default"), cancel_id=ident("cancel"), focus_id=ident("focus"),
            nodes=tuple(Node.from_wire(n) for n in raw.get("nodes") or () if isinstance(n, dict)),
            truncated=raw.get("truncated") is True, elapsed_ms=int(raw.get("elapsed_ms") or 0))


# ---------------------------------------------------------------------------
# What Harbor may do
# ---------------------------------------------------------------------------

ActionKind = Literal[
    "press",     # press element `id`
    "set",       # replace the text of element `id` with `text`
    "key",       # press a key combination, e.g. "cmd+s", "return", "escape"
    "menu",      # pick a menu-bar item by its path, e.g. ("File", "Export…")
    "scroll",    # scroll element `id` (or the window) `direction` by `amount` pages
    "open",      # bring an app to the front by name
    "ask",       # stop and ask the person `text`
    "done",      # the task is finished; `text` is a short summary, may be empty
    "fail",      # the task cannot be done; `text` says why
]

TERMINAL_KINDS = frozenset({"ask", "done", "fail"})
SCROLL_DIRECTIONS = ("up", "down", "left", "right")


@dataclass(frozen=True)
class Action:
    kind: ActionKind
    id: int | None = None
    text: str = ""
    combo: str = ""
    path: tuple[str, ...] = ()
    direction: str = ""
    amount: int = 1
    app: str = ""

    def to_wire(self, node: Node | None = None) -> dict[str, Any]:
        """The fields `screen_act` carries. `node` supplies the fingerprint check."""
        wire: dict[str, Any] = {"kind": self.kind}
        if self.id is not None:
            wire["id"] = self.id
            if node is not None and node.fp:
                wire["fp"] = node.fp
        if self.kind == "set":
            wire["text"] = self.text
        if self.kind == "key":
            wire["combo"] = self.combo
        if self.kind == "menu":
            wire["path"] = list(self.path)
        if self.kind == "scroll":
            wire["direction"] = self.direction
            wire["amount"] = self.amount
        if self.kind == "open":
            wire["app"] = self.app
        return wire


@dataclass(frozen=True)
class ActResult:
    """What the app says after an action. It waits for the window to settle before
    answering, and sends the new snapshot along when asked to (`observe`)."""

    ok: bool
    error: str = ""                 # ERR_* when not ok
    detail: str = ""
    snapshot: Snapshot | None = None
    settled_ms: int = 0

    @classmethod
    def from_wire(cls, raw: dict[str, Any]) -> "ActResult":
        snapshot = None
        if isinstance(raw.get("snapshot"), dict):
            try:
                snapshot = Snapshot.from_wire(raw["snapshot"])
            except ScreenError:
                snapshot = None
        return cls(ok=raw.get("ok") is True, error=str(raw.get("error") or ""),
                   detail=str(raw.get("detail") or ""), snapshot=snapshot,
                   settled_ms=int(raw.get("settled_ms") or 0))


# ---------------------------------------------------------------------------
# Risk
# ---------------------------------------------------------------------------

Risk = Literal[
    "allow",     # may just run: moving around, typing into a field that sends nothing
    "confirm",   # needs the person's yes on a card, every time: send, post, delete, pay, submit
    "never",     # not done at all: passwords, sign-in and permission dialogs, security settings
]


@dataclass(frozen=True)
class Verdict:
    risk: Risk
    reason: str = ""                # one plain sentence, shown on the card or in the refusal
    title: str = ""                 # the card's title for a "confirm", e.g. 'Press "Send" in Mail'


# ---------------------------------------------------------------------------
# What the loop is given
# ---------------------------------------------------------------------------


class Driver(Protocol):
    """The app in front. The real one asks the Harbor app; tests use a fake."""

    async def snapshot(self, task_id: str, *, max_nodes: int) -> Snapshot:
        """Read the front window. Raises ScreenError."""

    async def act(self, task_id: str, action: Action, node: Node | None, *,
                  observe: bool, max_nodes: int) -> ActResult:
        """Perform one action and wait for the window to settle. Never raises for an
        action the app refused: that is `ok=False` with an error code."""

    async def end(self, task_id: str) -> None:
        """The task is over: forget its element numbers, put back what was switched on."""


@dataclass(frozen=True)
class Completion:
    text: str
    prompt_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    ms: int = 0


class Completer(Protocol):
    """One local-model call. `grammar` constrains the whole reply; an implementation
    that cannot enforce a grammar passes it over and the parser does the checking."""

    async def __call__(self, messages: list[dict[str, str]], *, grammar: str,
                       max_tokens: int) -> Completion: ...


@dataclass(frozen=True)
class Card:
    """A confirmation the person must answer before an action runs."""

    title: str                      # 'Press "Send" in Mail'
    reason: str                     # why Harbor is asking
    app_name: str
    bundle_id: str
    action: Action
    request: str                    # the person's own words for this task


class Gate(Protocol):
    """Everything that reaches the person while a task runs."""

    async def confirm(self, card: Card) -> bool:
        """Show a card and wait. False for no, for a timeout and for a closed panel."""

    async def status(self, text: str) -> None:
        """One short line saying what Harbor is doing now, e.g. 'Pressing Export'."""

    def stopped(self) -> bool:
        """True once the person has stopped the task. Checked before every action."""


@dataclass(frozen=True)
class Limits:
    """How much one task may read, write and try. Sized per model: every number
    here is spent in prompt tokens, output tokens or model calls."""

    observation_tokens: int         # the first reading of a window, at most
    max_nodes: int                  # elements the app walks before the reading is trimmed
    max_steps: int                  # model calls per task
    actions_per_turn: int           # action lines the model may write in one reply
    max_output_tokens: int          # per model call
    max_seconds: float = 90.0       # wall clock for the whole task


# Both models write one action per reply and see what it did before the next: measured
# on real runs, a reply that chained actions pressed ids chosen before the window changed.
# E4B reads a longer window and gets more steps (scripts/run_screenbench_model.py).
LIMITS_SMALL = Limits(observation_tokens=350, max_nodes=250, max_steps=6,
                      actions_per_turn=1, max_output_tokens=40)
LIMITS_STANDARD = Limits(observation_tokens=600, max_nodes=400, max_steps=10,
                         actions_per_turn=1, max_output_tokens=48)


def limits_for(model_id: str) -> Limits:
    """The limits for a local model, by its id. Unknown models get the small ones."""
    name = (model_id or "").lower()
    if "e4b" in name:
        return LIMITS_STANDARD
    return LIMITS_SMALL


def app_label(text: Any, limit: int = 60) -> str:
    """An app's name as it may be put into text for the person or a model: format
    characters (Cf, which holds the bidi marks U+202A-202E and U+2066-2069) dropped,
    control characters (Cc) made spaces, whitespace collapsed, clipped to `limit`.
    The one place an app name is cleaned; every sentence that names an app uses it."""
    out = []
    for c in str(text or ""):
        cat = unicodedata.category(c)
        if cat == "Cf":
            continue
        out.append(" " if cat == "Cc" else c)
    line = " ".join("".join(out).split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


StepOutcome = Literal["ok", "failed", "denied", "declined", "skipped"]


@dataclass(frozen=True)
class Step:
    action: Action
    line: str                       # the action as written, e.g. 'press 12'
    said: str                       # the status line shown for it, e.g. 'Pressing Export'
    outcome: StepOutcome
    risk: Risk = "allow"
    detail: str = ""
    by_model: bool = True           # False when the request named the target and no model was asked
    # Which failure it was, as a fixed code and never window text: an ERR_* code the app
    # answered with, or "not_on_screen" when Harbor itself refused an element number
    # that was not in the reading. "" for a step that did not fail.
    error: str = ""
    # Whether it was handed to the app: True once Harbor sent it (whatever came back),
    # False when Harbor refused or held it before sending (a card said no, the never
    # list, an element not on screen, a step not reached). None when not known, read
    # as sent: only a step known not to have been sent lets a result say nothing changed.
    sent: bool | None = None


TaskStatus = Literal[
    "done",        # finished
    "failed",      # could not be done; `summary` says why in plain words
    "stopped",     # the person stopped it or declined a card
    "ask",         # Harbor needs an answer; `summary` is the question
    "unavailable", # nothing was tried: no permission, nothing in front, the app is off limits
]


@dataclass
class Outcome:
    status: TaskStatus
    summary: str
    app_name: str = ""
    steps: list[Step] = field(default_factory=list)
    model_calls: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    ms: int = 0
    error: str = ""                 # an ERR_* code when the driver ended the task
    # The loop's code, not the model, ended the task after one step: the request may
    # not be finished ("forward this to Sam" opens a draft).
    ended_by_code: bool = False
