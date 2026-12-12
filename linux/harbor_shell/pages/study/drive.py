"""Adding a Google Doc, a Slides deck or a PDF from the person's own Drive. Only the one picked is read."""
from __future__ import annotations

from typing import Any

from harbor_shell.logic import study

from ..settings import spec
from .part import Part

KIND_LABELS = {"slides": "Slides", "pdf": "PDF"}
SHOWN = 6
NOT_CONNECTED = "Google isn't connected yet."
NO_DRIVE = "Google is connected without Drive."


class Drive(Part):
    def __init__(self, ctx: Any, home: Any):
        super().__init__(ctx, home)
        self.status: dict | None = None
        self.files: list[dict] | None = None
        self.loading, self.blocker, self.problem, self.searched = False, "", "", ""
        self.course = ""
        self.ticket = 0

    def opened(self) -> None:
        self.course = self.home.course_id or ""
        self.take("drive_query")
        self.searched = ""
        self.do_drive_check()

    def _next(self) -> int:
        """A new question to Drive: answers to earlier ones are dropped."""
        self.ticket += 1
        self.loading, self.problem = True, ""
        return self.ticket

    def do_drive_check(self) -> None:
        mine, self.blocker, self.files = self._next(), "", None

        def done(data: dict) -> None:
            if mine != self.ticket:
                return
            self.status = {"account": study.text(data, "account"), "accounts": study.strings(data, "accounts")}
            if data.get("connected") is True and data.get("drive") is True:
                self._list()
            else:
                self.loading = False
                self.blocker = NO_DRIVE if data.get("connected") is True else NOT_CONNECTED
        self.call("get", "/study/drive/status", None, done, self._failed(mine))
        self.changed()

    def _failed(self, mine: int):
        def failed(status: int, data: Any) -> None:
            if mine != self.ticket:
                return
            self.loading = False
            code, said = study.code_of(data), study.problem(status, data)
            if code in study.NOT_CONNECTED:
                self.blocker = NOT_CONNECTED if code == "google_missing" or said == study.CONNECT_DRIVE else said
            else:
                self.problem = said
        return failed

    def _list(self) -> None:
        mine, self.searched = self._next(), self.draft("drive_query").strip()[:100]

        def done(data: dict) -> None:
            if mine == self.ticket:
                self.loading = False
                self.files = [{"id": f["id"], "name": study.text(f, "name", "Untitled"),
                               "url": study.maybe(f, "url"), "kind": study.text(f, "kind"),
                               "modified": study.number(f, "modified")}
                              for f in study.with_id(study.rows(data, "files"))]
        self.call("get", "/study/drive/files", {"q": self.searched, "limit": 25}, done, self._failed(mine))

    def do_drive_search(self) -> None:
        self._list()
        self.changed()

    def do_drive_account(self, account: str) -> None:
        mine, self.files = self._next(), None
        self.status = {**self.status, "account": account}

        def done(data: dict) -> None:
            if mine == self.ticket:
                self._list()
        self.call("post", "/study/drive/account", {"account": account}, done, self._failed(mine))
        self.changed()

    def do_drive_course(self, course: str) -> None:
        self.course = course
        self.changed()

    def do_drive_add(self, file_id: str) -> None:
        if self.home.busy:
            return
        self.home.busy, self.problem = "Reading that file…", ""

        def done(data: dict) -> None:
            self.home.busy = ""
            self.home.set_state(data.get("state"))

        def failed(status: int, data: Any) -> None:
            self.home.busy = ""
            if study.code_of(data) in study.NOT_CONNECTED:
                self._failed(self.ticket)(status, data)
            else:
                self.problem = study.problem(status, data)
        body = {"file_id": file_id, "course_id": self.course or None}
        self.call("post", "/study/drive/add", body, done, failed)
        self.changed()

    def blocks(self) -> tuple[Any, ...]:
        found: list[Any] = [spec.Text("Add from Google Drive", "title")]
        if self.blocker:
            return (*found, spec.Empty(self.blocker, study.CONNECT_DRIVE,
                                       (spec.Button("Open Settings", ("go", "settings"), "primary"),
                                        spec.Button("Try again", ("drive_check",))), icon="drive"))
        found.append(spec.Note("Only the file you pick is read, and its text goes only to your Study model."))
        if self.status and len(self.status["accounts"]) > 1:
            found.append(spec.Dropdown("Google account", tuple((a, a) for a in self.status["accounts"]),
                                       self.status["account"], ("drive_account",)))
        courses = self.home.state["courses"] if self.home.state else []
        if courses:
            found.append(spec.Dropdown("Course", (("", "No course"), *((c["id"], c["short"]) for c in courses)),
                                       self.course, ("drive_course",)))
        found.append(spec.Controls((
            spec.Field("drive_query", "Search Docs and Slides", "Search Docs and Slides",
                       submit=("drive_search",),
                       wide=True),
            spec.Button("Search", ("drive_search",), icon="search"))))
        if self.problem:
            found += [spec.Note(self.problem, "warn"),
                      spec.Controls((spec.Button("Try again", ("drive_check",)),))]
        if self.loading:
            found.append(spec.Spinner("Looking in your Drive…"))
        elif self.files is not None:
            found += self._rows()
        return tuple(found)

    def _rows(self) -> list[Any]:
        if not self.files:
            return [spec.Note("Nothing matches that. Try another word." if self.searched
                              else "No Google Docs or Slides found.")]
        have = {s["url"] for s in self.home.sources() if s["url"]}
        now, rows = self.home.moment(), []
        for f in self.files[:SHOWN]:
            added = f["url"] in have
            detail = " · ".join(x for x in (KIND_LABELS.get(f["kind"], "Doc"), study.edited(f["modified"], now),
                                            "Added" if added else "") if x)
            add = () if added else (spec.Button("Add", ("drive_add", f["id"]), enabled=not self.home.busy),)
            rows.append(spec.Row(f["name"], detail, controls=add, icon="file", key=f["id"]))
        more = [spec.Note("Showing the newest. Search to find others.")] if len(self.files) > SHOWN else []
        return [spec.Card(tuple(rows), key="files"), *more]
