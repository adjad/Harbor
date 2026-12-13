"""What a page shows, as plain data.

Settings, setup, Ideate, Study, Meet, Research and Learned each have a model with no `gi`
in it. `model.view()` returns the nodes below; `render.py` turns them into the kit's
widgets and redraws only the blocks that changed. So what a page says and does is tested
without a display, and the look lives in one file.

IMPORTANT rules:
- An action is a tuple: a verb, then its arguments. A control adds its new value when it
  has one. Nodes are compared to decide what to redraw, so never put a function in one.
- What someone types is kept by the model as a draft (`Model.draft`) without a redraw, so
  the cursor never jumps. A password is taken with `Model.take`, which forgets it.
- Words are short and plain, and say "this computer".
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from .. import SETTLE_SECONDS

Action = tuple
TONES = ("plain", "muted", "good", "warn", "bad")


# --- controls -----------------------------------------------------------------------

@dataclass(frozen=True)
class Button:
    label: str
    action: Action
    style: str = "pill"             # pill | primary | danger | link | icon
    icon: str = ""                  # a kit icon name; with style "icon" the label is read aloud
    enabled: bool = True
    hint: str = ""                  # tooltip


@dataclass(frozen=True)
class Switch:
    label: str                      # read aloud; the row's title shows it
    on: bool
    action: Action                  # gets the new bool
    enabled: bool = True
    amber: bool = False             # a switch that lets Harbor do more without asking


@dataclass(frozen=True)
class Chips:
    """One choice of a few, all visible."""
    label: str
    options: tuple[tuple[str, str], ...]        # (value, words)
    chosen: str
    action: Action                              # gets the value
    enabled: bool = True


@dataclass(frozen=True)
class Toggles:
    """Several of a few: each chip turns on and off by itself."""
    label: str
    options: tuple[tuple[str, str], ...]
    chosen: tuple[str, ...]
    action: Action                              # gets the value pressed
    enabled: bool = True


@dataclass(frozen=True)
class Dropdown:
    label: str
    options: tuple[tuple[str, str], ...]
    chosen: str
    action: Action
    enabled: bool = True


@dataclass(frozen=True)
class Stepper:
    label: str
    value: str                                  # as shown: "7:30 AM"
    less: Action | None                         # None: at the end
    more: Action | None


@dataclass(frozen=True)
class Field:
    id: str                                     # the draft it edits
    label: str
    placeholder: str = ""
    secret: bool = False
    multiline: bool = False
    submit: Action | None = None                # Enter
    reset: int = 0                              # raise it to load the draft into the box again
    wide: bool = False
    show_label: bool = False
    help: str = ""


@dataclass(frozen=True)
class Progress:
    fraction: float | None                      # None: length unknown
    label: str = ""


@dataclass(frozen=True)
class Spinner:
    label: str = "Working"


Control = Any


# --- blocks ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Row:
    title: str
    detail: str = ""
    tone: str = "plain"                         # of the detail
    controls: tuple[Control, ...] = ()
    icon: str = ""
    under: bool = False                         # controls on their own line below
    action: Action | None = None                # the whole row is pressed (opens something)
    key: str = ""


@dataclass(frozen=True)
class Note:
    text: str
    tone: str = "muted"


@dataclass(frozen=True)
class Confirm:
    """A question asked in place. Never a dialog."""
    title: str
    message: str
    yes: Button
    no: Button


@dataclass(frozen=True)
class Card:
    rows: tuple[Any, ...]                       # Row, Note, Confirm, Field, Controls, More…
    key: str = ""


@dataclass(frozen=True)
class Controls:
    """A line of controls, wrapping when the window is narrow."""
    items: tuple[Control, ...]
    align: str = "start"                        # start | center | end | spread


@dataclass(frozen=True)
class Group:
    title: str
    blocks: tuple[Any, ...]
    key: str = ""


@dataclass(frozen=True)
class More:
    """A part that starts closed. The model keeps whether it is open."""
    title: str
    open: bool
    action: Action                              # gets the new bool
    blocks: tuple[Any, ...] = ()


@dataclass(frozen=True)
class Text:
    text: str
    style: str = "body"                         # title | heading | body | footnote | mono
    tone: str = "plain"
    selectable: bool = False


@dataclass(frozen=True)
class Markdown:
    """Model-written text. Links are only opened through ("open_link", url)."""
    text: str
    streaming: bool = False


@dataclass(frozen=True)
class Bubble:
    """One chat message."""
    who: str                                    # me | harbor
    text: str
    streaming: bool = False
    note: str = ""                              # "Stopped.", an error
    controls: tuple[Control, ...] = ()
    key: str = ""


@dataclass(frozen=True)
class Composer:
    id: str                                     # its draft
    placeholder: str
    send: Action
    stop: Action | None = None                  # set while an answer is being written
    enabled: bool = True
    reset: int = 0


@dataclass(frozen=True)
class Steps:
    """Where a person is in a short series of pages."""
    names: tuple[str, ...]
    now: int
    done: tuple[int, ...] = ()
    action: Action | None = None                # gets the index pressed


@dataclass(frozen=True)
class Keys:
    """A keyboard shortcut, drawn as keys."""
    keys: tuple[str, ...]


@dataclass(frozen=True)
class Qr:
    text: str
    label: str = "QR code"


@dataclass(frozen=True)
class Level:
    """How loud the microphone is now, 0 to 1."""
    value: float
    label: str = "Microphone level"


@dataclass(frozen=True)
class Empty:
    title: str
    detail: str = ""
    controls: tuple[Control, ...] = ()
    icon: str = ""


@dataclass(frozen=True)
class Tabs:
    """The sections of a page, above everything else."""
    options: tuple[tuple[str, str], ...]
    chosen: str
    action: Action


@dataclass(frozen=True)
class View:
    """A whole page: `top` and `bottom` stay put while `body` scrolls."""
    body: tuple[Any, ...]
    top: tuple[Any, ...] = ()
    bottom: tuple[Any, ...] = ()
    follow: bool = False                        # keep the end in sight (a chat)


# --- models ---------------------------------------------------------------------------

class Model:
    """Base for a page's model. Everything runs on the main thread."""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.drafts: dict[str, str] = {}
        self.open: set[str] = set()             # which More blocks are open
        self._asking: dict[str, Any] = {"what": "", "drawn": None}     # drawn: (what, when it was painted)
        self._now: Callable[[], float] = time.monotonic
        self.notice: str = ""                   # one line about the last thing that failed
        self.parts: list[Model] = []
        self._changed: Callable[[], None] = lambda: None

    def adopt(self, part: "Model") -> "Model":
        """Put another model's blocks in this page (its `blocks()`). They share drafts, open
        blocks and the one question on screen, and a verb this model lacks goes to the part
        that has it, so a part's verbs start with its own name ("account_remove")."""
        part.drafts, part.open, part._asking = self.drafts, self.open, self._asking
        part.on_change(lambda: self.changed())
        self.parts.append(part)
        return part

    @property
    def asking(self) -> str:
        """Which Confirm is up, "" for none."""
        return self._asking["what"]

    @asking.setter
    def asking(self, what: str) -> None:
        self._asking["what"] = what

    # The renderer
    def on_change(self, draw: Callable[[], None]) -> None:
        self._changed = draw

    def changed(self) -> None:
        self._changed()

    def view(self) -> View:
        raise NotImplementedError

    def act(self, action: Action, *value: Any) -> None:
        """Run `do_<verb>` with the action's arguments, then the control's value. `draft`
        is the one verb that never redraws."""
        verb, *args = action
        if verb == "draft":
            self.drafts[args[0]] = value[0]
            return
        if verb == "confirm_drawn":         # the renderer: this question (its title) is on screen now
            self._asking["drawn"] = (args[0], self._now())
            return
        if verb == "confirm_moved":         # a question is new, moved or came back into sight: wait again
            self._asking["drawn"] = None
            return
        if verb == "confirm_yes":           # the renderer: Yes was pressed on this question
            if self.settled(args[0]):
                self.act(args[1], *args[2:], *value)
            return
        self._doer(verb)(*args, *value)

    def settled(self, title: str) -> bool:
        """The question `title` has been in sight for SETTLE_SECONDS, unmoved, so a press on its Yes was
        meant for it and not for what was there a moment before."""
        drawn = self._asking.get("drawn")
        return drawn is not None and drawn[0] == title and self._now() - drawn[1] >= SETTLE_SECONDS

    def _doer(self, verb: str) -> Callable[..., None]:
        for model in (self, *self.parts):
            doer = getattr(model, f"do_{verb}", None)
            if doer is not None:
                return doer
            if model is not self and model.parts:
                try:
                    return model._doer(verb)
                except LookupError:
                    pass
        raise LookupError(f"no page part does {verb!r}")

    # Verbs every page has
    def do_more(self, name: str, is_open: bool) -> None:
        (self.open.add if is_open else self.open.discard)(name)
        self.changed()

    def do_ask(self, what: str) -> None:
        self.asking = what
        self.changed()

    def do_never_mind(self) -> None:
        self.asking = ""
        self.changed()

    def do_open_link(self, url: str) -> None:
        if url.startswith("https://"):
            self.ctx.open_uri(url)

    def do_go(self, page: str) -> None:
        self.ctx.open(page)

    # Drafts
    def draft(self, name: str) -> str:
        return self.drafts.get(name, "")

    def take(self, name: str) -> str:
        """The draft, forgotten as it is read."""
        return self.drafts.pop(name, "")

    # The service
    def get(self, path: str, done: Callable[[dict], None], failed: Callable[[str], None] | None = None) -> None:
        self.ctx.api.get(path, None, self._answer(done, failed))

    def post(self, path: str, body: dict, done: Callable[[dict], None] | None = None,
             failed: Callable[[str], None] | None = None) -> None:
        self.ctx.api.post(path, body, self._answer(done, failed))

    def put(self, path: str, body: dict, done: Callable[[dict], None] | None = None,
            failed: Callable[[str], None] | None = None) -> None:
        self.ctx.api.put(path, body, self._answer(done, failed))

    def patch(self, path: str, body: dict, done: Callable[[dict], None] | None = None,
              failed: Callable[[str], None] | None = None) -> None:
        self.ctx.api.patch(path, body, self._answer(done, failed))

    def delete(self, path: str, done: Callable[[dict], None] | None = None,
               failed: Callable[[str], None] | None = None) -> None:
        self.ctx.api.delete(path, {}, self._answer(done, failed))    # {}: some routes refuse a change that isn't JSON

    def _answer(self, done, failed):
        def answer(status: int, data: Any) -> None:
            if 200 <= status < 300 and isinstance(data, dict):
                self.notice = ""
                if done:
                    done(data)
            else:
                says = problem(status, data)
                if failed:
                    failed(says)
                else:
                    self.notice = says
            self.changed()
        return answer


OFFLINE = "Harbor isn't answering. Give it a moment, then try again."


def problem(status: int, data: Any) -> str:
    """The service's own sentence when it sent one, else a plain one. Never a code."""
    if isinstance(data, dict):
        for key in ("message", "detail"):
            says = data.get(key)
            if isinstance(says, dict):
                says = says.get("message")
            if isinstance(says, str) and " " in says.strip() and len(says) <= 400:
                return says.strip()
    return OFFLINE if status in (0, 502, 503, 504) else "That didn't work. Try again."


def words(node: Any) -> list[str]:
    """Every word a node shows, in order, for tests and for the wording check."""
    if isinstance(node, (list, tuple)):
        return [w for item in node for w in words(item)]
    if not hasattr(node, "__dataclass_fields__"):
        return []
    found: list[str] = []
    for name in node.__dataclass_fields__:
        value = getattr(node, name)
        if name in ("action", "send", "stop", "submit", "less", "more", "id", "key", "icon", "style",
                    "tone", "align", "who", "path", "chosen", "done"):
            continue
        if isinstance(value, str) and value:
            found.append(value)
        elif name in ("options", "names", "keys"):
            found += [item[1] if isinstance(item, tuple) else item for item in value]
        else:
            found += words(value)
    return found


def find(node: Any, verb: str, *args: Any) -> Any:
    """The first control whose action starts with (verb, *args), or None."""
    wanted = (verb, *args)
    if isinstance(node, (list, tuple)):
        for item in node:
            if (hit := find(item, verb, *args)) is not None:
                return hit
        return None
    if not hasattr(node, "__dataclass_fields__"):
        return None
    for name in ("action", "send", "stop", "submit", "less", "more"):
        action = getattr(node, name, None)
        if isinstance(action, tuple) and action[:len(wanted)] == wanted:
            return node
    for name in node.__dataclass_fields__:
        value = getattr(node, name)
        if isinstance(value, tuple) or hasattr(value, "__dataclass_fields__"):
            if (hit := find(value, verb, *args)) is not None:
                return hit
    return None
