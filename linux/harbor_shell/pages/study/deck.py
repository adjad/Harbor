"""The pages of one slide deck: read what is on them, then make something from some or all."""
from __future__ import annotations

from typing import Any

from harbor_shell.logic import study

from ..settings import spec
from .part import Part

KINDS = ("flashcards", "quiz", "guide")


class Deck(Part):
    def __init__(self, ctx: Any, home: Any):
        super().__init__(ctx, home)
        self.source: dict | None = None
        self.pages: list[dict] = []
        self.picked: set[int] = set()
        self.loading, self.problem, self.ticket = False, "", 0

    def do_deck_show(self, source_id: str) -> None:
        source = study.by_id(self.home.sources(), source_id)
        if source is None:
            return
        self.source, self.pages, self.picked = source, [], set()
        self.loading, self.problem = True, ""
        self.ticket += 1
        mine = self.ticket
        self.home.go_to("deck")

        def done(data: dict) -> None:
            if mine == self.ticket:
                self.loading, self.pages = False, study.deck_pages(data)

        def failed(status: int, data: Any) -> None:
            if mine == self.ticket:
                self.loading, self.problem = False, study.problem(status, data)
        self.call("get", f"/study/sources/{study.segment(source_id)}/pages", None, done, failed)
        self.changed()

    def do_deck_pick(self, page: int, on: bool) -> None:
        (self.picked.add if on else self.picked.discard)(page)
        self.changed()

    def do_deck_make(self, kind: str) -> None:
        pages = study.pages_to_send(self.picked, [p["page"] for p in self.pages])
        if not pages:
            return
        body = {"kind": kind, "pages": [{"source_id": self.source["id"], "page": p} for p in pages]}
        if topic := self.source["title"].strip()[:300]:
            body["topic"] = topic
        self.home.generate(body, study.VERBS[kind])

    def blocks(self) -> tuple[Any, ...]:
        title = spec.Text(self.source["title"], "title")
        if self.loading:
            return title, spec.Spinner("Reading the pages…")
        if self.problem:
            return title, spec.Empty("The pages didn't open", self.problem,
                                     (spec.Button("Try again", ("deck_show", self.source["id"])),), icon="file")
        if not self.pages:
            return title, spec.Empty("No pages to show", icon="file")
        free = not self.home.busy
        make = spec.Controls(tuple(spec.Button(study.LABELS[k], ("deck_make", k), enabled=free) for k in KINDS))
        return (title, spec.Group("Make something from this deck", (
            spec.Note(study.pages_used(len(self.picked), len(self.pages))), make)),
            spec.Card(tuple(self._row(p) for p in self.pages), key="pages"))

    def _row(self, page: dict) -> spec.Row:
        header = study.page_header(page)
        return spec.Row(header, "\n".join("•  " + point for point in page["points"][:4]),
                        controls=(spec.Switch(f"Use {header}", page["page"] in self.picked,
                                              ("deck_pick", page["page"])),), key=f"page-{page['page']}")
