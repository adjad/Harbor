"""Study blocks from the day's plan: which offer "Add to calendar", and where each add stands. No GTK.

The service books a block from its own plan (service/study/blocks_api.py); this only keeps what a row
shows until the next plan says the same.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

PREFIX = "study-block:"
ADD_FAILED = "Couldn't add that to your calendar."
UNDO_FAILED = "Couldn't undo that."
CHANGED = "The event was changed in your calendar, so Harbor left it there."
ERROR_LIMIT = 160


@dataclass(frozen=True)
class Outcome:
    ok: bool = False
    source_id: str | None = None
    error: str = ""
    route_missing: bool = False         # an older service: hide the action, say nothing


@dataclass(frozen=True)
class Show:
    """kind: "" (nothing to offer) | add | added."""
    kind: str = ""
    busy: bool = False
    error: str = ""
    undo: bool = False


def path(operation: str, block_id: str) -> str:
    """The whole id is one part of the path, ":" and "/" included."""
    return f"/study/blocks/{quote(block_id, safe='-._~')}/{operation}"


def error_line(text: Any, fallback: str = ADD_FAILED) -> str:
    flat = " ".join(text.split()) if isinstance(text, str) else ""
    if not flat:
        return fallback
    return flat[:ERROR_LIMIT - 1] + "…" if len(flat) > ERROR_LIMIT else flat


def outcome(operation: str, status: int, data: Any) -> Outcome:
    """What a reply means. A 404 without "ok" is a missing route; with it, the block is gone from the plan."""
    reply = data if isinstance(data, dict) else {}
    ok, state = reply.get("ok"), reply.get("status")
    if status == 404 and not isinstance(ok, bool):
        return Outcome(route_missing=True)
    if operation == "undo" and ok is True and state == "gone":
        return Outcome(ok=True)         # already off the calendar, which is what Undo asked for
    if 200 <= status < 300 and ok is True:
        source = reply.get("source_id")
        return Outcome(ok=True, source_id=source if isinstance(source, str) else None)
    fallback = ADD_FAILED if operation == "add" else CHANGED if state == "changed" else UNDO_FAILED
    return Outcome(error=error_line(reply.get("error"), fallback))


class Ledger:
    """Every block's add this session. A phase is idle, adding, added, add_failed, undoing, undone or
    undo_failed."""

    def __init__(self):
        self.phases: dict[str, tuple[str, str | None]] = {}     # phase, and its event id or error
        self.finished_at: dict[str, float] = {}
        self.route_missing = False

    def phase(self, block_id: str) -> str:
        return self.phases.get(block_id, ("idle", None))[0]

    def show(self, block: dict, now: float) -> Show:
        added = block.get("added")
        ours = block.get("kind") == "study" and str(block.get("id")).startswith(PREFIX)
        if not ours or not isinstance(added, bool):
            return Show()
        phase, extra = self.phases.get(block["id"], ("idle", None))
        can_act = not self.route_missing
        offer = can_act and block["start"] > now
        event = block.get("event_source_id")
        if phase == "adding":
            return Show("add", busy=True)
        if phase == "undoing":
            return Show("added", busy=True, undo=True)
        if phase == "undo_failed":
            return Show("added", error=extra or "", undo=can_act)
        if phase == "added" or (phase == "idle" and added):
            return Show("added", undo=can_act and bool(extra or event))
        return Show("add", error=(extra or "") if phase == "add_failed" else "") if offer else Show()

    def begin(self, operation: str, block_id: str) -> bool:
        """False when a request is already running for the block, or the route is gone."""
        if self.route_missing or self.phase(block_id) in ("adding", "undoing"):
            return False
        self.phases[block_id] = ("adding" if operation == "add" else "undoing", None)
        return True

    def finish(self, operation: str, block_id: str, result: Outcome, at: float) -> None:
        self.finished_at[block_id] = at
        if result.route_missing:
            self.route_missing = True
            self.phases[block_id] = ("idle", None)
        elif result.ok:
            self.phases[block_id] = ("added", result.source_id) if operation == "add" else ("undone", None)
        else:
            self.phases[block_id] = (f"{operation}_failed", result.error)

    def settle(self, blocks: list[dict], generated_at: float) -> None:
        """A fresh plan. Once it agrees with this session it is the truth, and one made after the last
        request is the truth even when it disagrees (the event was deleted in the calendar)."""
        for block in blocks:
            phase, added = self.phase(block["id"]), block.get("added")
            if not isinstance(added, bool):
                continue
            fresh = generated_at >= self.finished_at.get(block["id"], 0.0)
            agrees = (phase, added) in (("added", True), ("undone", False))
            overruled = fresh and (phase in ("added", "undone")
                                   or (phase, added) in (("add_failed", True), ("undo_failed", False)))
            if agrees or overruled:
                self.phases[block["id"]] = ("idle", None)
