"""One search of one window's text. No GTK. The rules are the Mac app's SearchModel.

Each kind of result arrives at its own time and is kept apart, so a late one never moves a row
out from under the arrow keys. They are put together only to be shown."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

DEBOUNCE = 0.18
"""Long enough that a fast typist sends one request, short enough to feel immediate."""


@dataclass(frozen=True)
class Hit:
    kind: str
    prefix: str
    match: str
    suffix: str
    start: int
    end: int
    line: int


@dataclass(frozen=True)
class Citation:
    n: int
    start: int
    end: int
    preview: str


def _int(row: dict, key: str) -> int:
    value = row.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _text(row: dict, key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _hits(raw: Any, kind: str) -> list[Hit]:
    rows = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
    return [Hit(_text(r, "kind") or kind, _text(r, "prefix"), _text(r, "match"), _text(r, "suffix"),
                _int(r, "start"), _int(r, "end"), _int(r, "line")) for r in rows]


def same_hit(a: Hit, b: Hit) -> bool:
    """They overlap, or start within a few characters of each other."""
    return abs(a.start - b.start) < 4 or (a.start < b.end and b.start < a.end)


class SearchModel:
    def __init__(self, ctx: Any, changed: Callable[[], Any]):
        self.ctx, self.changed = ctx, changed
        self.query = self.text = self.title = self.status = self.problem = ""
        self.reading = False
        self._page: Any = None
        self._stream: Any = None
        self._wait: Callable[[], None] | None = None
        self._turn = 0
        self._clear()

    def _clear(self) -> None:
        self.literal: list[Hit] = []
        self.lexical: list[Hit] = []
        self.semantic: list[Hit] = []
        self.answer = self.scope = self.error = self.indexing = ""
        self.citations: list[Citation] = []
        self.selected = 0
        self.busy = self.answering = self.not_found = self.can_widen = False
        self.words_only = self.stronger = False
        self.open_citation = 0
        self.can_jump = True

    # ---- the window's text

    def start_reading(self, title: str) -> None:
        self.cancel()
        self._clear()
        self.query = self.text = self.problem = ""
        self._page, self.title, self.reading = None, title, True
        self.status = "Reading the window…"
        self.changed()

    def read(self, page: Any) -> None:
        """What `desktop.document` found. A file it names is read by the service."""
        self.title, self._page = page.title, page
        self.status = " · ".join(p for p in (page.title, page.app, "the first part" if page.partial else "") if p)
        if len(page.text.strip()) > 40 or not page.path:
            self._have(page.text if page.ok else "", page.reason)
            return
        turn = self._turn

        def answered(status: int, reply: Any) -> None:
            if turn != self._turn:
                return
            ok = status == 200 and isinstance(reply, dict) and reply.get("ok") is True
            why = _text(reply, "error") if isinstance(reply, dict) else ""
            if ok:
                self._page = None       # its places are in the file, not in the window
                self.status = " · ".join(p for p in (_text(reply, "title"), page.app) if p)
            self._have(_text(reply, "text") if ok else "", why)

        self.ctx.api.post("/desktop/document", {"path": page.path}, answered)

    def _have(self, text: str, why: str) -> None:
        self.reading, self.text = False, text
        if not text.strip():
            self.text = ""
            self.problem = why or "Harbor couldn't read any text in this window."
        else:
            # Long documents take a while to index: start while the question is being typed.
            self.ctx.api.post("/search/prewarm", {"text": text})
            if self.query.strip():
                self._run()
        self.changed()

    def leave(self) -> None:
        """The page was left. A window half read is read again the next time."""
        self.cancel()
        if self.reading:
            self.reading, self.status = False, ""

    # ---- searching

    def cancel(self) -> None:
        self._turn += 1
        if self._stream:
            self._stream.cancel()
        if self._wait:
            self._wait()
        self._stream = self._wait = None
        self.busy = self.answering = self.stronger = False
        self.indexing = ""

    def typed(self, query: str) -> None:
        if query == self.query:
            return
        self.query = query
        reading = self.reading
        if not reading:
            self.cancel()
        self._clear()
        if query.strip() and self.text:
            self._wait = self.ctx.after(DEBOUNCE, self._run)
        self.changed()

    def ask_anyway(self) -> None:
        """Ctrl+Enter: an answer even when the words do not look like a question."""
        self._run(force=True)

    def read_everything(self) -> None:
        self._run(force=True, everything=True)

    def _run(self, force: bool = False, everything: bool = False) -> None:
        self.cancel()
        if not self.text or not self.query.strip():
            return
        self._clear()
        self.busy = True
        turn = self._turn

        def done(status: int, reply: Any) -> None:
            if turn != self._turn:
                return
            if self.busy:
                self.error = "Search couldn't finish."
            self._stream = None
            self._over()
            self.changed()

        self._stream = self.ctx.api.stream(
            "/search", {"text": self.text, "query": self.query, "want_answer": True, "force_answer": force,
                        "force_global": everything}, lambda event: turn == self._turn and self._event(event), done)
        self.changed()

    def _over(self) -> None:
        self.busy = self.answering = self.stronger = False
        self.indexing = ""

    def _event(self, event: dict) -> None:
        kind = event.get("event")
        if kind in ("literal", "lexical", "semantic"):
            setattr(self, kind, _hits(event.get("results"), kind))
            if kind == "semantic":
                self.indexing = ""
        elif kind == "indexing":
            self.indexing = f"reading {_int(event, 'chunks')} passages…"
        elif kind == "semantic_unavailable":
            self.words_only, self.indexing = True, ""
        elif kind == "answering":
            self.answering, self.scope = True, _text(event, "scope")
        elif kind == "upgrading_model":
            self.stronger = True
        elif kind == "answer":
            self.answering = self.stronger = False
            self.error, self.scope, self.answer = "", _text(event, "scope"), _text(event, "text")
            rows = event.get("citations")
            self.citations = [Citation(_int(c, "n"), _int(c, "start"), _int(c, "end"), _text(c, "preview"))
                              for c in (rows if isinstance(rows, list) else []) if isinstance(c, dict)]
        elif kind == "answer_not_found":
            self.answering = self.stronger = False
            self.not_found, self.can_widen = True, event.get("can_widen") is True
        elif kind == "answer_error":
            self.answering = self.stronger = False
            self.error = "Harbor couldn't write an answer."
        elif kind == "error":
            self._over()
            self.error = _text(event, "message") or "Search couldn't finish."
        elif kind == "done":
            self._over()
        else:
            return
        self.changed()

    # ---- the rows

    @property
    def rows(self) -> list[Hit]:
        """Exact matches first and all of them, then what the other ways found that is new."""
        found = list(self.literal)
        for hit in self.lexical + self.semantic:
            if not any(same_hit(hit, other) for other in found):
                found.append(hit)
        return found

    @property
    def line(self) -> str:
        parts = [self.status, "exact words only" if self.words_only else "", self.indexing]
        return " · ".join(p for p in parts if p)

    def move(self, step: int) -> None:
        rows = self.rows
        if rows:
            self.choose(max(0, min(len(rows) - 1, self.selected + step)))

    def choose(self, index: int) -> None:
        rows = self.rows
        if 0 <= index < len(rows):
            self.selected = index
            self._reveal(rows[index].start, rows[index].end)
            self.changed()

    def _reveal(self, start: int, end: int) -> bool:
        return self._page is not None and bool(self._page.reveal(start, max(1, end - start)))

    def show_source(self, citation: Citation) -> None:
        """Scrolls the app there when it can, and always shows the passage here."""
        self.can_jump = self._reveal(citation.start, citation.end)
        self.open_citation = 0 if self.open_citation == citation.n else citation.n
        self.changed()

    @property
    def copied_answer(self) -> str:
        source = f"\n\nSource: \"{self.citations[0].preview}\"" if self.citations else ""
        return self.answer + source + (f"\n— {self.title}" if self.title else "")
