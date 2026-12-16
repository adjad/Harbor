"""Adding a school page by pasting its address and its text. The page is read once and nothing is sent
back to the school site."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from harbor_shell.logic import study
from harbor_shell.logic.study_links import check_link, is_school

from ..settings import spec
from .part import Part

PAGE_CHARS = 150_000                # service/study/api.py PAGE_CHARS
NEED_ADDRESS = "Paste the page's address too, starting with https."
NOT_SCHOOL = ("That isn't a school site Harbor knows. "
              "Use a page from Canvas, Google Classroom or your school's own site.")
NOT_READ = ("That looks like a quiz or sign-in page, so Harbor won't read it. "
            "Paste your grades or assignments page.")
NEED_TEXT = "Paste the page's text. On the page, select everything and copy it."
FIELDS = ("paste_url", "paste_title", "paste_text")


class Paste(Part):
    def __init__(self, ctx: Any, home: Any):
        super().__init__(ctx, home)
        self.problem = ""
        self.reset = 0

    def opened(self) -> None:
        self.problem = ""

    def _refused(self, url: str, words: str) -> str:
        if not url.startswith("https://"):
            return NEED_ADDRESS
        if not is_school(url):
            return NOT_SCHOOL
        if check_link(url) != "assignment":
            return NOT_READ
        return "" if words else NEED_TEXT

    def do_paste_send(self) -> None:
        if self.home.busy:
            return
        # What follows "#" only says where on the page to look.
        url = self.draft("paste_url").strip().split("#", 1)[0]
        words = self.draft("paste_text").strip()
        self.problem = self._refused(url, words)
        if self.problem:
            self.changed()
            return
        page = {"url": url, "title": self.draft("paste_title").strip()[:1000], "text": words[:PAGE_CHARS]}
        self.home.busy = "Reading that page…"
        sent = {name: self.draft(name) for name in FIELDS}

        def done(data: dict) -> None:
            self.home.busy = ""
            if self.home.imported(data, urlsplit(url).hostname or ""):
                self._clear(sent)
            else:
                self.problem = ("Harbor read that page but didn't find courses or assignments. "
                                "Try your grades or assignments page.")

        def failed(status: int, data: Any) -> None:
            self.home.busy, self.problem = "", study.problem(status, data)
        self.call("post", "/study/import", {"pages": [page], "timezone": self.home.zone}, done, failed)
        self.changed()

    def _clear(self, sent: dict[str, str]) -> None:
        """Forget what was read, not something pasted since."""
        for name, value in sent.items():
            if self.draft(name) == value:
                self.take(name)
        self.reset += 1

    def blocks(self) -> tuple[Any, ...]:
        found: list[Any] = [
            spec.Text("Add a school page", "title"),
            spec.Note("Open your grades, assignments or dashboard page in your browser. Select everything on it, "
                      "copy it, and paste it here."),
            spec.Field("paste_url", "Page address", "https://", reset=self.reset, wide=True, show_label=True),
            spec.Field("paste_title", "Page title", "Grades for Sam", reset=self.reset, wide=True,
                       show_label=True, help="You can leave this empty."),
            spec.Field("paste_text", "Page text", "Paste the page here", multiline=True, reset=self.reset,
                       wide=True, show_label=True)]
        if self.problem:
            found.append(spec.Note(self.problem, "warn"))
        found += [spec.Controls((spec.Button("Read this page", ("paste_send",), "primary",
                                             enabled=not self.home.busy),)),
                  spec.Note("Harbor only reads what you paste. It never submits or changes anything on your "
                            "school site. If it can't tell what a page is, your Study model reads it.")]
        return tuple(found)
