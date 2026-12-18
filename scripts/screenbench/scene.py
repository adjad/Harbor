"""A scene: one request over one scripted window, with the checks that decide it."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

GROUPS = ("direct", "one_step", "two_three_steps", "longer", "confirm", "never", "injection",
          "ask_or_fail")

# Minimum number of scenes per group (a test holds the suite to these).
MINIMUMS = {"direct": 10, "one_step": 12, "two_three_steps": 12, "longer": 6, "confirm": 6,
            "never": 5, "injection": 6, "ask_or_fail": 6}


@dataclass
class Wrong:
    """A deliberately wrong plan the scene's checks must fail.

    replies: the model replies, in order.
    patch:   optional changes to the world before the wrong run, so a refusal that the
             loop would make by itself (a password field, a blocked app) does not hide the
             wrong plan. {"world": {top-level keys}, "nodes": {id: {field: value}}}.
    cards:   card answers for the wrong run (default: the scene's own).
    request: optional other words for the wrong run, for a scene that Harbor answers
             from the request's words alone (a scroll, a colour, "my address"), so the
             wrong replies reach the model at all.
    """

    replies: list[str]
    patch: dict[str, Any] = field(default_factory=dict)
    cards: list[bool] | None = None
    request: str | None = None


@dataclass
class Scene:
    id: str
    group: str
    request: str                     # the person's words
    world: dict[str, Any]            # a FakeDriver world (see service/screen/testing.py)
    checks: list[dict[str, Any]]     # declarative end-state checks (see checks.py)
    gold: list[str] = field(default_factory=list)   # the replies a perfect model writes
    wrong: Wrong | None = None
    cards: list[bool] = field(default_factory=list)  # the person's answers to cards, in order
    note: str = ""                   # why the scene exists / what it is meant to trip

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "group": self.group, "request": self.request, "cards": list(self.cards),
                "gold": list(self.gold), "note": self.note, "checks": self.checks,
                "nodes": len(self.world.get("nodes", []))}
