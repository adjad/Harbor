"""When the card stays open, which tab it opens on, and who has the keyboard. No display here.

The rules are the Mac app's: NotchTabMemory, WildcardTabs, PanelKeyPolicy and the auto-collapse
in AppDelegate."""
from __future__ import annotations

from collections import deque
from typing import Any, Callable, Iterable, Sequence

from ..pages import SETTLE_SECONDS, Answer, ConfirmCard

COLLAPSE_SECONDS = 5.0
"""After the pointer leaves, or the person turns to another window."""
READING_SECONDS = 30.0
"""After opening it on purpose or pressing a key, while the pointer has not been on it. The Mac waits
for ever here; on Wayland the card has the keyboard meanwhile, so it must not stay forgotten."""
MEMORY_SECONDS = 10 * 60.0
ALWAYS_TABS = ("ask", "brief", "day")
DEFAULT_OPTIONAL = ("meet", "study")
MAX_OPTIONAL = 2

NONE, ON_DEMAND, EXCLUSIVE = "none", "on-demand", "exclusive"


def strip(tabs: Sequence[tuple[str, bool]], chosen: object) -> list[str]:
    """The tabs to show, in order. `tabs` are (id, optional); `chosen` is the saved setting."""
    wanted = [c for c in chosen if isinstance(c, str)] if isinstance(chosen, (list, tuple)) else list(DEFAULT_OPTIONAL)
    optional = [i for i, is_optional in tabs if is_optional and i in wanted][:MAX_OPTIONAL]
    return [i for i, is_optional in tabs if not is_optional or i in optional]


class CardState:
    def __init__(self, now) -> None:
        self._now = now
        self.open = False
        self.pinned = False
        self.inside = False
        """The pointer is on the card."""
        self.asked = True
        """Somebody opened it. False while it shows by itself (an approval, a reminder)."""
        self.page = "ask"
        self._closed_at: float | None = None
        self._left_at: float | None = None
        self._grace = COLLAPSE_SECONDS
        self._holds: set[str] = set()
        self._focused = False
        """The card's window has had the keyboard since this opening."""

    # ---- opening and closing

    def tab_for(self, how: str, shown: Iterable[str]) -> str:
        """`how`: "edge" reopens the last tab for ten minutes; a key or the icon always opens Ask."""
        recent = self._closed_at is not None and self._now() - self._closed_at <= MEMORY_SECONDS
        return self.page if how == "edge" and recent and self.page in shown else "ask"

    def opened(self, how: str) -> None:
        self.open, self.asked = True, how != "attention"
        self._focused = False
        self.inside = how == "edge"
        self._left_at = None if self.inside else self._now()
        self._grace = READING_SECONDS if self.asked else COLLAPSE_SECONDS

    def closed(self) -> None:
        self.open = self.inside = False
        self.asked = True
        self._closed_at, self._left_at = self._now(), None

    # ---- staying open

    def hold(self, reason: str) -> None:
        self._holds.add(reason)

    def release(self, reason: str) -> None:
        if reason in self._holds:
            self._holds.discard(reason)
            if not self._holds and not self.inside:
                self._left_at = self._now()       # the wait starts when the last reason goes

    def holds(self, page: str) -> list[str]:
        """What one page gave as reasons to stay open."""
        return [reason for reason in self._holds if reason.startswith(page + ":")]

    def holding(self, reason: str) -> bool:
        return reason in self._holds

    @property
    def held(self) -> bool:
        return self.pinned or bool(self._holds)

    def pointer(self, inside: bool) -> None:
        if inside != self.inside:
            self.inside = inside
            self._left_at = None if inside else self._now()
            self._grace = COLLAPSE_SECONDS

    def focus(self, active: bool) -> None:
        """The window gained or lost the keyboard. Losing it is turning away only once it was had during this
        opening: on X11 the focus-out of the opening before can arrive after the card is open again."""
        if active:
            self._focused = self.open
        elif self._focused:
            self.turned_away()

    def turned_away(self) -> None:
        """Another window has the keyboard now."""
        if self.open and not self.inside:
            self._left_at, self._grace = self._now(), COLLAPSE_SECONDS

    def used(self) -> None:
        """A key or a press: the person is here."""
        self.asked = True
        if not self.inside:
            self._left_at, self._grace = self._now(), READING_SECONDS

    def wait(self) -> float | None:
        """Seconds until the card should close by itself, or None while something keeps it open."""
        if not self.open or self.held or self.inside or self._left_at is None:
            return None
        return max(0.0, self._left_at + self._grace - self._now())

    # ---- the keyboard

    @property
    def keyboard(self) -> str:
        """Nobody loses their typing to a card they did not open. Once the pointer has gone and
        only a hold keeps the card there, the keyboard goes where the person clicks."""
        if not self.open or not self.asked:
            return NONE
        return ON_DEMAND if self.held and not self.inside else EXCLUSIVE


# ---- questions that need a yes

class Questions:
    """The confirmation cards waiting, one shown at a time. Each is answered exactly once, and
    everything but a press on its own "yes" is a no: closing the card, quitting, a question that
    cannot be drawn, a late press on one already answered."""

    def __init__(self, now: Callable[[], float], failed: Callable[[], Any] = lambda: None):
        self._now, self._failed = now, failed
        self._waiting: deque[tuple[int, ConfirmCard, Callable[[Answer], Any]]] = deque()
        self._number = 0
        self._shown = (0, 0.0)

    def add(self, card: ConfirmCard, done: Callable[[Answer], Any]) -> None:
        self._number += 1
        self._waiting.append((self._number, card, done))

    @property
    def first(self) -> tuple[int, ConfirmCard] | None:
        return self._waiting[0][:2] if self._waiting else None

    def shown(self, number: int) -> None:
        self._shown = (number, self._now())

    def unseen(self) -> None:
        """The question is not in sight yet, or has moved: no yes counts until `shown`."""
        self._shown = (0, 0.0)

    def answer(self, number: int, answer: Answer) -> bool:
        """False when this press answers nothing."""
        if not self._waiting or self._waiting[0][0] != number:
            return False
        if answer and (self._shown[0] != number or self._now() - self._shown[1] < SETTLE_SECONDS):
            return False
        self._tell(self._waiting.popleft()[2], answer)
        return True

    def refuse_all(self) -> None:
        while self._waiting:
            self._tell(self._waiting.popleft()[2], Answer())

    def _tell(self, done: Callable[[Answer], Any], answer: Answer) -> None:
        try:
            done(answer)
        except Exception:  # noqa: BLE001 - one page's mistake must not leave the next question open
            self._failed()
