"""When the card stays open, which tab it opens on, and who has the keyboard. No display here.

The rules are the Mac app's: NotchTabMemory, WildcardTabs, PanelKeyPolicy and the auto-collapse
in AppDelegate."""
from __future__ import annotations

from typing import Iterable, Sequence

COLLAPSE_SECONDS = 5.0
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
        self._holds: set[str] = set()

    # ---- opening and closing

    def tab_for(self, how: str, shown: Iterable[str]) -> str:
        """`how`: "edge" reopens the last tab for ten minutes; a key or the icon always opens Ask."""
        recent = self._closed_at is not None and self._now() - self._closed_at <= MEMORY_SECONDS
        return self.page if how == "edge" and recent and self.page in shown else "ask"

    def opened(self, how: str) -> None:
        self.open, self.asked = True, how != "attention"
        self.inside = how == "edge"
        self._left_at = None if self.inside else self._now()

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

    def holding(self, reason: str) -> bool:
        return reason in self._holds

    @property
    def held(self) -> bool:
        return self.pinned or bool(self._holds)

    def pointer(self, inside: bool) -> None:
        if inside != self.inside:
            self.inside = inside
            self._left_at = None if inside else self._now()

    def used(self) -> None:
        """A key or a press: the person is here."""
        self.asked = True
        if not self.inside:
            self._left_at = self._now()

    def wait(self) -> float | None:
        """Seconds until the card should close by itself, or None while something keeps it open."""
        if not self.open or self.held or self.inside or self._left_at is None:
            return None
        return max(0.0, self._left_at + COLLAPSE_SECONDS - self._now())

    # ---- the keyboard

    @property
    def keyboard(self) -> str:
        """Nobody loses their typing to a card they did not open. Once the pointer has gone and
        only a hold keeps the card there, the keyboard goes where the person clicks."""
        if not self.open or not self.asked:
            return NONE
        return ON_DEMAND if self.held and not self.inside else EXCLUSIVE
