"""Study time in today's plan, and putting it on the calendar. The plan is Day's own answer; the
service books a block from it, so this sends only which block and which day."""
from __future__ import annotations

from typing import Any

from harbor_shell.logic import study
from harbor_shell.logic.study_blocks import PREFIX, Ledger, Show, outcome, path

from ..settings import spec
from .part import Part


def _clean(raw: dict) -> dict | None:
    start, end = study.number(raw, "start"), study.number(raw, "end")
    if raw.get("kind") != "study" or not study.text(raw, "id").startswith(PREFIX) or start is None or end is None:
        return None
    return {"id": raw["id"], "kind": "study", "title": study.text(raw, "title", "Study time"), "start": start,
            "end": end, "added": raw.get("added"), "event_source_id": study.maybe(raw, "event_source_id")}


class Blocks(Part):
    def __init__(self, ctx: Any, home: Any):
        super().__init__(ctx, home)
        self.found: list[dict] = []
        self.ledger = Ledger()
        self.ticket = 0

    def _today(self) -> dict:
        return {"day": self.home.moment().date().isoformat(), "timezone": self.home.zone}

    def load(self) -> None:
        """Quietly: a day that can't be read only means no study time is shown."""
        self.ticket += 1
        mine = self.ticket

        def done(data: dict) -> None:
            if mine != self.ticket:
                return
            self.found = [b for b in map(_clean, study.rows(data, "blocks")) if b]
            self.ledger.settle(self.found, study.number(data, "generated_at") or 0.0)
        self.call("get", "/assistant/today", self._today(), done, lambda status, data: None)

    def do_blocks_add(self, block_id: str) -> None:
        self._send("add", block_id, self._today())

    def do_blocks_undo(self, block_id: str) -> None:
        self._send("undo", block_id, {})

    def _send(self, operation: str, block_id: str, body: dict) -> None:
        if not self.ledger.begin(operation, block_id):
            return

        def answer(status: int, data: Any) -> None:
            self.ledger.finish(operation, block_id, outcome(operation, status, data), self.home.now())
            self.load()
        self.call("post", path(operation, block_id), body, lambda data: answer(200, data), answer)
        self.changed()

    def blocks(self) -> tuple[Any, ...]:
        now = self.home.now()
        ahead = [b for b in self.found if b["end"] > now]
        rows = tuple(self._row(b, self.ledger.show(b, now)) for b in ahead)
        return (spec.Group("Study time today", (spec.Card(rows),), key="blocks"),) if rows else ()

    def _row(self, block: dict, show: Show) -> spec.Row:
        zone, h24 = self.home.moment().tzinfo, self.home.h24
        start, end = (study.clock(study.moment(block[key], zone), h24) for key in ("start", "end"))
        controls: tuple[Any, ...] = ()
        if show.kind and show.busy:
            controls = (spec.Spinner("Taking it off your calendar…" if show.kind == "added"
                                     else "Adding it to your calendar…"),)
        elif show.kind == "add":
            controls = (spec.Button("Add to calendar", ("blocks_add", block["id"]), icon="calendar"),)
        elif show.undo:
            controls = (spec.Button("Undo", ("blocks_undo", block["id"])),)
        said = [f"{start} to {end}", "Added to calendar" if show.kind == "added" else ""]
        problem = study.cleaned(show.error) or (study.SOMETHING if show.error else "")
        return spec.Row(block["title"], problem or " · ".join(s for s in said if s),
                        "warn" if problem else "plain", controls, icon="clock", key=block["id"])
