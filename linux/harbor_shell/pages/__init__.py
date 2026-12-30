"""Interface 3: what a page is, and what it may use (docs/linux/BUILD_PLAN.md).

A page is a package `linux/harbor_shell/pages/<id>/` whose `__init__.py` has

    PAGE = PageSpec(id="day", title="Day", order=30, wide=True, build=build)

and `build(ctx: PageContext) -> Gtk.Widget`. Pages are found by looking in this folder; nobody
keeps a list. `build` runs once, the first time the page opens, and its widget is kept, so load
data in `ctx.on_show`, not in `build`. Import GTK inside `build` or a submodule, never in the
page's `__init__.py`, so pages can be listed and their logic tested without a display.

`kit/fake.py` has a `FakeContext` for tests, and `python3 -m harbor_shell.kit.preview <id>`
draws a page with invented data.
"""
from __future__ import annotations

import importlib
import pkgutil
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

Done = Callable[[int, Any], Any]
SETTLE_SECONDS = 0.3
"""A press this soon after a question appears was meant for what was there before it."""


@dataclass(frozen=True)
class PageSpec:
    id: str
    title: str
    order: int
    build: Callable[["PageContext"], Any]
    wide: bool = False
    """May use the 840 px card when the person has chosen two columns."""
    tab: bool = True
    """In the tab strip. False for a page opened from elsewhere, such as Settings."""
    optional: bool = False
    """A tab the person chooses to have (Meet, Study, Ideate). Ask, Brief and Day are always there."""
    max_height: float = 1.0
    """The most of the screen's height it may use: Settings 0.6, Study and Ideate 0.5."""
    scrolls: bool = True
    """The card scrolls the page when it is too tall. False when the page scrolls inside itself."""
    unavailable: Callable[[], str] = field(default=lambda: "")
    """"" when the page can be used on this machine, else one sentence saying why not."""
    start: Callable[["PageContext"], Any] | None = None
    """Runs once, when the service first answers and whether or not the page is ever opened, with
    the same ctx `build` gets later. For a badge or a background read. Until the page is shown use
    only `api`, `events`, `badge`, `setting` and `open`, and no GTK."""

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", self.id):
            raise ValueError(f"page id {self.id!r} must be lower-case letters, digits and _")
        if not 0.2 <= self.max_height <= 1.0:
            raise ValueError(f"page {self.id}: max_height must be between 0.2 and 1")


@dataclass(frozen=True)
class ConfirmCard:
    """A question that needs a yes before anything happens.

    `preview` is shown word for word (the message, the script). `always` is the line saying what
    "Always allow" would cover; leave it empty to offer only this once."""

    title: str
    detail: str = ""
    preview: str = ""
    allow: str = "Allow once"
    deny: str = "Deny"
    always: str = ""
    danger: bool = False


@dataclass(frozen=True)
class Answer:
    """The reply to a ConfirmCard. False unless the person said yes: closing the card, Escape and
    Harbor quitting are all a no."""

    allowed: bool = False
    always: bool = False

    def __post_init__(self) -> None:
        if not self.allowed and self.always:    # a no is never remembered as a yes
            object.__setattr__(self, "always", False)

    def __bool__(self) -> bool:
        return self.allowed


class StreamHandle(Protocol):
    def cancel(self) -> None: ...


class Api(Protocol):
    """Calls the service off the main thread; callbacks run on the main loop.

    `done(status, json)`: the HTTP status and the decoded body (None when it is not JSON). Status 0
    means no answer came: the service could not be reached, or the reply was lost. A stream that
    opened ends with its status even when it broke off, so 0 there means nothing was received.

    The body is sent as JSON, except for `get`, where it is the query. A call may take minutes: it
    waits up to 15 for its answer."""

    def get(self, path: str, body: dict | None = None, done: Done | None = None) -> None: ...
    def post(self, path: str, body: Any = None, done: Done | None = None) -> None: ...
    def put(self, path: str, body: Any = None, done: Done | None = None) -> None: ...
    def patch(self, path: str, body: Any = None, done: Done | None = None) -> None: ...
    def delete(self, path: str, body: Any = None, done: Done | None = None) -> None: ...
    def stream(self, path: str, body: Any, event: Callable[[dict], Any], done: Done | None = None,
               method: str = "POST") -> StreamHandle:
        """`event(dict)` for each server-sent event, then `done` once. After `cancel()` neither runs."""
    def data(self, path: str, done: Callable[[int, bytes], Any]) -> None:
        """A GET whose answer is not JSON, such as a picture."""


class Events(Protocol):
    def on(self, kind: str, handler: Callable[[dict], Any]) -> Callable[[], None]:
        """Hub events whose `type` is `kind` ("*" for all). Returns a function that stops it.

        "service" is Harbor's own: {"state": "starting" | "ready" | "down", "detail": one line},
        sent when it changes; `shell.service()` has the state now. "abilities" follows a change in
        what `can()` says, and "hotkeys" one in what `shell.hotkeys()` says. "moved": the page has
        just moved, or come back from behind another window or a question, so a press may have been
        meant for what was there before. A button that does something for good should wait again:
        `kit.widgets.when_settled` with SETTLE_SECONDS.

        After Harbor was reset the card throws every page away and builds it again when it is next opened
        (`start` runs again too). The old one hears and sends nothing more, so it needs no event for it.
        What a page keeps outside its context and widgets, such as in its module, it must not keep."""


class Shell(Protocol):
    """What Settings and setup ask about the shell itself. Other pages should not need it."""

    first_run: bool

    def service(self) -> dict:
        """{"state": "starting" | "ready" | "down", "detail": one line for the person}. While the
        model downloads there is also "download", 0 to 1. "download_gb" comes with "down" when
        Harbor only waits for a yes to that download. "vault_question" comes with "down" when Harbor
        waits for the person's answer to a vault change: {"pending": "on" | "off", "title", "text",
        "yes", "no"}, the words to show and the two buttons' names. "vault_locked" comes with "down" when
        the vault is locked: {"needs": "passphrase" | "recovery" | "keyring", "recovery": bool,
        "passphrase_too": bool}. "recovery" when the recovery key may be offered instead; "passphrase_too"
        when the password file's passphrase goes with the key; "keyring" is a plain Retry, as the desktop asks."""

    def surface(self) -> dict:
        """{"rung": "layer-shell" | "x11" | "gnome" | "window", "sentence": why, in plain words}"""

    def hotkeys(self) -> list[dict]:
        """{"id", "label", "keys", "state": "on" | "off" | "failed" | "manual", "detail"} for ask, voice,
        look and search. `detail` is the config line or reason when the state is not "on"."""

    def set_hotkey(self, action: str, done: Callable[[dict], Any]) -> None:
        """Lets the person pick new keys; `done` gets that action's new `hotkeys()` row."""

    def extension(self) -> dict:
        """The GNOME extension: {"offered", "installed", "enabled", "needs_logout"}, all bool."""

    def install_extension(self, done: Callable[[str], Any]) -> None:
        """`done("")` when it worked, else one sentence."""

    def remove_extension(self) -> str:
        """Turns it off and deletes the copy in the home folder, which uninstalling a package can't reach.
        "" when it worked, else one sentence."""

    def autostart(self) -> bool: ...
    def set_autostart(self, on: bool) -> str:
        """"" when it worked, else one sentence, with the config line where the desktop needs one."""

    def restart_service(self, done: Callable[[str], Any], download: bool = False, vault: str | None = None,
                        question: dict | None = None, unlock: tuple | None = None) -> None:
        """`download=True` only from a button that names the download and its size; `vault="yes"` or
        `"no"` only from the vault question's own two buttons, with `question`, the question they were
        shown with. No command, setting or timer answers it. `unlock` only from the unlock box, while the
        vault is locked: ("passphrase", text) or ("recovery", key, passphrase or None), for one start; it
        is never kept, logged or tried again."""

    def look(self, region: str, done: Callable[[dict], Any]) -> None:
        """A picture of the screen without Harbor's card on it, which closes for the moment.
        `region`: "screen", "window" or "area". {"ok": True, "image": PNG bytes, "label", "warning",
        "must_confirm"} or {"ok": False, "reason": one sentence}."""


class PageContext(Protocol):
    shell: Shell
    api: Api
    events: Events
    page: PageSpec
    args: dict[str, Any]
    """What the last `open(page_id, **args)` passed, set before `on_show` runs."""
    wide: bool
    """Whether the card is showing two columns now; `on_wide` tells of a change."""
    visible: bool

    def on_show(self, fn: Callable[[], Any]) -> None: ...
    def on_hide(self, fn: Callable[[], Any]) -> None: ...
    def on_wide(self, fn: Callable[[bool], Any]) -> None: ...

    def after(self, seconds: float, fn: Callable[[], Any]) -> Callable[[], None]:
        """Runs `fn` once on the main loop, later. Returns a function that cancels it. It is also
        cancelled when the page is hidden, so start it again in `on_show`."""

    def hold(self, reason: str) -> None: ...
    def release(self, reason: str) -> None: ...
    def open(self, page_id: str, **args: Any) -> None: ...
    def can(self, what: str) -> bool:
        """Whether a page is here and usable ("ideate"), or an ability: "look", "voice"."""
    def attention(self, sentence: str) -> None:
        """Harbor is waiting for the person on this page. A closed card stays closed: the desktop
        shows a notification that opens this page, and the icon is marked. An open card tells a
        screen reader. While another page is open, this page's tab is marked and a line under that
        page leads here, until `attention_over`."""
    def attention_over(self) -> None:
        """It waits no longer. Harmless when it never did."""
    def resize(self) -> None: ...

    def confirm(self, card: ConfirmCard, done: Callable[[Answer], Any] | None = None) -> Answer | None:
        """Shows the card. Give `done` and it returns at once, calling `done(answer)` later: the
        way to use it from a click. Without `done` it waits and returns the Answer, while the rest
        of Harbor keeps running, so check that your page has not moved on before acting on it."""

    def notice(self, text: str, *, bad: bool = False) -> None:
        """A short line under the header that goes away by itself."""

    def badge(self, count: int) -> None:
        """The number beside this page's tab; 0 removes it. Day's is also on the tray icon."""

    def copy(self, text: str) -> None: ...

    def open_uri(self, uri: str) -> None:
        """Opens a web page or a file the person asked for in its own application."""

    def choose_files(self, title: str, done: Callable[[list[str]], Any], *, patterns: list[str] | None = None,
                     multiple: bool = False) -> None: ...
    def choose_folder(self, title: str, done: Callable[[str | None], Any]) -> None: ...
    def save_file(self, title: str, name: str, done: Callable[[str | None], Any]) -> None: ...

    def setting(self, key: str, default: Any = None) -> Any:
        """The shell's own settings (shell.json), under the Mac app's key names."""

    def save_setting(self, key: str, value: Any) -> None: ...


def discover(package: str = __name__) -> tuple[list[PageSpec], dict[str, str]]:
    """Every page in the folder, in order, and the ones that failed to load with why.

    One broken page never stops Harbor opening with the rest."""
    found: list[PageSpec] = []
    problems: dict[str, str] = {}
    root = importlib.import_module(package)
    for entry in sorted(pkgutil.iter_modules(root.__path__), key=lambda e: e.name):
        if not entry.ispkg or entry.name.startswith("_"):
            continue
        try:
            page = getattr(importlib.import_module(f"{package}.{entry.name}"), "PAGE", None)
            if not isinstance(page, PageSpec):
                raise TypeError("it has no PAGE = PageSpec(...)")
            if page.id != entry.name:
                raise ValueError(f"its PAGE id is {page.id!r}; it must match the folder name")
        except (Exception, SystemExit) as error:  # noqa: BLE001 - a page's own import may raise anything
            problems[entry.name] = f"{type(error).__name__}: {error}"
            continue
        found.append(page)
    return sorted(found, key=lambda p: (p.order, p.id)), problems
