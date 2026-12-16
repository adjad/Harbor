"""The text of the window in front, read through the desktop's accessibility service.

The card takes the keyboard when it opens, so this is done in two parts:

    target = document.active_window()        # before the card opens; at most 0.3 seconds
    reader = document.Reader(target)         # then, from an idle callback:
    while not reader.step(): ...             # each step is short, so the card stays live
    page = reader.page

`read_active_document()` does both at once for a caller that can wait. It only ever reads,
except `Page.reveal`, which scrolls the app to a passage the person clicked. Password fields
are skipped. Nothing is imported from `gi` until the first read.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

HARBOR = "com.harbor.assistant"

# One question to another app may wait this long; an app that is stuck answers nothing.
CALL_MS = 100
MAX_NODES = 12_000
MAX_DEPTH = 60
MAX_CHARS = 400_000
MIN_CHARS = 40
# Frames looked at to find the active one. A desktop with more than this is not read.
MAX_FRAMES = 400
_CHILD = "\ufffc"

NO_SERVICE = ("Harbor can't read this window because the desktop's accessibility service isn't "
              "running. Installing the at-spi2-core package adds it.")
NO_WINDOW = "Harbor couldn't tell which window is in front."
NO_TEXT = ("This app doesn't share its text with other apps. Browsers and some apps only do so "
           "when they are started with accessibility turned on.")


def _atspi():
    """The accessibility library, ready to use, or None."""
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except (ImportError, ValueError):
        return None
    # 0: ready, 1: already set up. Anything else: no accessibility bus.
    if Atspi.init() not in (0, 1):
        return None
    Atspi.set_timeout(CALL_MS, CALL_MS)
    return Atspi


@dataclass
class Target:
    """A window to read: what was in front when the person asked."""
    atspi: object = None
    frame: object = None
    title: str = ""
    app: str = ""
    pid: int = 0
    reason: str = ""          # why there is nothing to read


@dataclass
class Page:
    ok: bool = False
    title: str = ""
    app: str = ""
    pid: int = 0
    text: str = ""
    path: str = ""            # a file on this computer the window shows: the service reads it
    url: str = ""             # a web page's address
    partial: bool = False     # stopped at a limit: there is more than `text`
    reason: str = ""
    # (start, end, the element's text, the element), by position in `text`.
    anchors: list = field(default_factory=list, repr=False)
    atspi: object = field(default=None, repr=False)

    def as_dict(self) -> dict:
        return {"ok": self.ok, "title": self.title, "app": self.app, "text": self.text,
                "path": self.path, "url": self.url, "partial": self.partial, "reason": self.reason}

    def reveal(self, offset: int, length: int) -> bool:
        """Scroll the app to the passage at `offset` of `text` and select it. False when the
        app did neither, and the card then shows the passage itself."""
        found = next((a for a in self.anchors if a[0] <= offset < a[1]), None)
        if found is None:
            return False
        start, end, shown, element = found
        first = offset - start
        last = min(first + max(length, 1), end - start)
        passage = shown[first:last]
        moved = False
        text = _quiet(element.get_text_iface)
        if text is not None:
            span = _toolkit_span(self.atspi, text, shown, first, last, passage)
            if span is not None:
                moved = bool(_quiet(self.atspi.Text.set_selection, text, 0, *span)
                             or _quiet(self.atspi.Text.add_selection, text, *span))
        component = _quiet(element.get_component_iface)
        if component is not None:
            moved = bool(_quiet(self.atspi.Component.scroll_to, component,
                                self.atspi.ScrollType.ANYWHERE)) or moved
        return moved


def _quiet(function, *args):
    """Call another app, or None: it may have closed, hung or refused."""
    try:
        return function(*args)
    except Exception:  # noqa: BLE001 - GLib.Error, and TypeError from a missing interface
        return None


def _toolkit_span(atspi, text, shown: str, first: int, last: int, passage: str):
    """(start, end) in the app's own character counting. Some toolkits count UTF-16 units, and
    `shown` was trimmed, so a span is used only if the app returns the passage for it."""
    whole = _quiet(atspi.Text.get_text, text, 0, -1) or ""
    lead = whole.find(shown)
    if lead < 0:
        return None
    units = lambda s: len(s.encode("utf-16-le", "surrogatepass")) // 2  # noqa: E731
    for count in (len, units):
        span = count(whole[:lead + first]), count(whole[:lead + last])
        if _quiet(atspi.Text.get_text, text, *span) == passage:
            return span
    return None


def active_window(timeout: float = 0.3, *, atspi=None) -> Target:
    """The window in front now, never one of Harbor's own."""
    deadline = time.monotonic() + timeout
    atspi = atspi or _atspi()
    if atspi is None:
        return Target(reason=NO_SERVICE)
    desktop = _quiet(atspi.get_desktop, 0)
    if desktop is None:
        return Target(reason=NO_SERVICE)
    looked = 0
    for a in range(_quiet(desktop.get_child_count) or 0):
        app = _quiet(desktop.get_child_at_index, a)
        if app is None:
            continue
        pid = _quiet(app.get_process_id) or 0
        if pid == os.getpid():
            continue
        for w in range(_quiet(app.get_child_count) or 0):
            looked += 1
            if looked > MAX_FRAMES or time.monotonic() > deadline:
                return Target(reason=NO_WINDOW)
            frame = _quiet(app.get_child_at_index, w)
            states = _quiet(frame.get_state_set) if frame is not None else None
            if states is None or not states.contains(atspi.StateType.ACTIVE):
                continue
            name = _quiet(app.get_name) or ""
            if name == HARBOR:
                continue
            return Target(atspi, frame, _quiet(frame.get_name) or "", name, pid)
    return Target(reason=NO_WINDOW)


def _local_path(address: str) -> str:
    """The absolute path of a file:// address on this computer, or ""."""
    try:
        parts = urlsplit(address)
    except ValueError:
        return ""
    if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
        return ""
    path = unquote(parts.path)
    return path if path.startswith("/") and "\0" not in path else ""


class Reader:
    """Walks one window in document order, a short step at a time."""

    def __init__(self, target: Target, timeout: float = 1.5):
        self.page = Page(title=target.title, app=target.app, pid=target.pid,
                         reason=target.reason, atspi=target.atspi)
        self._atspi = target.atspi
        self._deadline = time.monotonic() + timeout
        self._stack = [] if target.frame is None else [(target.frame, 0)]
        self._parts: list[str] = []
        self._length = 0
        self._visited = 0
        self._done = False

    def step(self, budget: float = 0.01) -> bool:
        """Read for about `budget` seconds. True when finished; `page` is then complete."""
        until = time.monotonic() + budget
        while self._stack and not self._done:
            if (time.monotonic() >= self._deadline or self._visited >= MAX_NODES
                    or self._length >= MAX_CHARS):
                self.page.partial = True
                break
            self._visit(*self._stack.pop())       # at least one a step, so it always ends
            if self._stack and time.monotonic() >= until:
                return False
        if not self._done:
            self._finish()
        return True

    def _visit(self, element, depth: int) -> None:
        self._visited += 1
        atspi, role = self._atspi, _quiet(element.get_role)
        roles = atspi.Role
        if role is None or role in (roles.PASSWORD_TEXT, roles.MENU_BAR, roles.TOOL_BAR,
                                    roles.STATUS_BAR, roles.SCROLL_BAR, roles.PAGE_TAB_LIST):
            return
        states = _quiet(element.get_state_set)
        if depth and states is not None and not states.contains(atspi.StateType.VISIBLE):
            return
        if not (self.page.path or self.page.url) and _quiet(element.get_document_iface):
            self._address(element)
        count = _quiet(element.get_child_count) or 0
        text = self._own_text(element)
        # _CHILD in a text stands for a child. Nothing else in it: a container, whose children
        # have the words. Otherwise a sentence with a link or bold words inside, kept whole.
        if text and not (count and not text.replace(_CHILD, "").strip()):
            self._add(self._with_children(element, text, count), element)
            return
        if depth < MAX_DEPTH:
            for index in range(min(count, MAX_NODES) - 1, -1, -1):
                child = _quiet(element.get_child_at_index, index)
                if child is not None:
                    self._stack.append((child, depth + 1))
                if time.monotonic() >= self._deadline:
                    break

    def _with_children(self, element, text: str, count: int, depth: int = 0) -> str:
        pieces = text.split(_CHILD)
        out = [pieces[0]]
        for index, piece in enumerate(pieces[1:]):
            child = None
            if index < count and depth < 4 and time.monotonic() < self._deadline:
                child = _quiet(element.get_child_at_index, index)
            if child is not None and _quiet(child.get_role) != self._atspi.Role.PASSWORD_TEXT:
                self._visited += 1
                inner = self._own_text(child)
                out.append(self._with_children(child, inner, _quiet(child.get_child_count) or 0,
                                               depth + 1))
            out.append(piece)
        return "".join(out)

    def _own_text(self, element) -> str:
        text = _quiet(element.get_text_iface)
        if text is not None:
            size = _quiet(self._atspi.Text.get_character_count, text) or 0
            if size > 0:
                room = MAX_CHARS - self._length
                self.page.partial = self.page.partial or size > room
                return _quiet(self._atspi.Text.get_text, text, 0, min(size, room)) or ""
        if _quiet(element.get_role) in (self._atspi.Role.LABEL, self._atspi.Role.STATIC,
                                        self._atspi.Role.HEADING):
            return _quiet(element.get_name) or ""
        return ""

    def _address(self, element) -> None:
        document = _quiet(element.get_document_iface)
        for name in ("DocURL", "URI"):
            address = _quiet(self._atspi.Document.get_document_attribute_value, document, name) or ""
            if path := _local_path(address):
                self.page.path = path
                return
            if address.startswith(("http://", "https://")):
                self.page.url = address
                return

    def _add(self, text: str, element) -> None:
        trimmed = text.strip()
        if not trimmed:
            return
        # Positions count Unicode code points, as search results do.
        end = self._length + len(trimmed)
        self.page.anchors.append((self._length, end, trimmed, element))
        gap = "\n\n" if len(trimmed) > 60 else "\n"
        self._parts += (trimmed, gap)
        self._length = end + len(gap)

    def _finish(self) -> None:
        self._done = True
        self.page.text = "".join(self._parts)
        self.page.ok = bool(self.page.path) or len(self.page.text.strip()) > MIN_CHARS
        if not self.page.ok and not self.page.reason:
            self.page.reason = NO_TEXT


def read_active_document(timeout: float = 0.3, *, atspi=None) -> dict:
    """{ok, title, app, text, path, url, partial, reason} of the window in front now."""
    started = time.monotonic()
    target = active_window(timeout, atspi=atspi)
    reader = Reader(target, max(timeout - (time.monotonic() - started), 0.05))
    while not reader.step(timeout):
        pass
    return reader.page.as_dict()
