"""Find materials: sort a list of links for one course, then add the ones the person picks.

The links are pasted here. `texts` holds the words of course pages only the person's own browser can
open; today they are pasted too. A reader that walks a course in the browser would fill the same two
places: hand its links to `_resolve` and its page text to `texts`. Everything after that (what is never
opened, what asks first, adding) already works from them.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from harbor_shell.logic import study
from harbor_shell.logic.study_links import Asking, clean_title, pasted_links, refusal

from ..settings import spec
from .part import Part

BATCH = 60                          # items one add sends
TEXT_CHARS = 150_000                # service/study/find.py TEXT_CAP
SHOWN = 8                           # rows a group shows before "Show all"
HEADERS = {"slides": "Slides", "pdf": "PDFs", "notebook": "Notebooks", "doc": "Docs", "file": "Files",
           "article": "Articles", "page": "Course pages", "discussion": "Discussions", "video": "Videos",
           "other": "Can't open"}
REFUSED = {"quiz": "test or quiz", "survey": "survey or evaluation", "graded": "graded or proctored",
           "submission": "submission or upload", "start": "starts something", "timed": "timed",
           "payment": "payment or enrolment", "meeting": "meeting or live session",
           "account": "account or settings", "outside": "outside link", "tool": "outside tool",
           "assignment": "assignment"}
CONSENT = ("The course name, the links' titles and addresses, and the start of each item you add go to your "
           "Study model's provider, to check the links and label what you add. Google files are read with your "
           "Drive sign-in. Public articles are fetched without your sign-ins. Harbor never opens quizzes, "
           "assignments or outside tools. Your school's rules on AI tools and on sharing course material and "
           "classmates' posts apply. Check them before using Study.")


class Find(Part):
    def __init__(self, ctx: Any, home: Any):
        super().__init__(ctx, home)
        self.course: dict | None = None
        self.reset = self.ticket = 0
        self._start_over()

    def _start_over(self) -> None:
        self.phase = "paste"                # paste | sorting | found | adding | done
        self.items: list[dict] = []
        self.unopened: dict[str, str] = {}  # item id -> why Harbor never opens it
        self.texts: dict[str, str] = {}     # item id -> the page's words
        self.selected: set[str] = set()
        self.asking_first = Asking()
        self.writing = self.problem = ""
        self.dropped = self.added = 0
        self.reading = False
        self.failures: list[tuple[str, str]] = []

    def opened(self) -> None:
        course = self.home.course()
        if self.course is None or course is None or course["id"] != self.course["id"]:
            self.ticket += 1
            self._start_over()
            self.take("find_links")
            self.reset += 1
        self.course = course

    # sorting the links

    def do_find_look(self) -> None:
        links = pasted_links(self.draft("find_links"))
        good = [link for link in links if link["url"].startswith("https://")]
        if not good:
            self.problem = "Paste at least one link that starts with https."
            self.changed()
            return
        self._start_over()
        self._resolve(good, len(links))

    def _resolve(self, links: list[dict], given: int) -> None:
        self.phase = "sorting"
        self.ticket += 1
        mine = self.ticket

        def done(data: dict) -> None:
            if mine == self.ticket:
                self._take_items(study.with_id(study.rows(data, "items")))
                self.dropped = max(0, given - len(self.items))
                self.phase = "found"

        def failed(status: int, data: Any) -> None:
            if mine == self.ticket:
                self.phase, self.problem = "paste", study.problem(status, data)
        self.call("post", "/study/find/resolve", {"course_id": self.course["id"], "links": links}, done, failed)
        self.changed()

    def _take_items(self, raw: list[dict]) -> None:
        for r in raw:
            item = {"id": r["id"], "kind": study.text(r, "kind", "other"), "url": study.text(r, "url"),
                    "title": clean_title(study.text(r, "title")) or study.text(r, "url"),
                    "via": study.text(r, "via", "none"), "known": r.get("known") is True,
                    "reason": study.text(r, "reason"), "recording": r.get("recording") is True,
                    "ask": study.text(r, "ask")}
            self.items.append(item)
            if not item["reason"] and (why := refusal(item["title"], item["url"])):
                self.unopened[item["id"]] = why
        # What can be added without asking starts ticked.
        self.selected = {i["id"] for i in self.items if not self.blocker(i) and not i["ask"]}

    def needs_text(self, item: dict) -> bool:
        return (item["via"] == "browser" and not item["known"] and not item["reason"]
                and item["id"] not in self.unopened and item["kind"] not in ("video", "other")
                and not self.texts.get(item["id"]))

    def blocker(self, item: dict) -> str:
        """Why a row can't be ticked, "" when it can."""
        if item["reason"]:
            return "Can't open: " + REFUSED.get(item["reason"], "unknown type")
        if item["known"]:
            return "Added"
        if item["id"] in self.unopened:
            return "Not opened: " + self.unopened[item["id"]]
        if item["recording"] and item["via"] == "none":
            return ""                       # a lecture recording is added by title and link, never opened
        if item["via"] not in ("drive", "web", "browser") or item["kind"] in ("video", "other"):
            return "Harbor can't read this kind of link"
        return "Needs its text. Open the page, copy it and paste it here." if self.needs_text(item) else ""

    def group(self, item: dict) -> str:
        if item["reason"] or item["id"] in self.unopened:
            return "other"
        if item["recording"] or item["ask"] == "transcript":
            return "video"
        return item["kind"] if item["kind"] in HEADERS else "other"

    # picking

    def _pickable(self, item_id: str) -> dict | None:
        item = study.by_id(self.items, item_id)
        return item if item and self.phase == "found" and not self.blocker(item) else None

    def do_find_pick(self, item_id: str, on: bool) -> None:
        if item := self._pickable(item_id):
            self.asking_first.tap(item_id, bool(item["ask"]), self.selected)
        self.changed()

    def do_find_answer(self, item_id: str, yes: bool) -> None:
        if self._pickable(item_id):
            self.asking_first.answer(item_id, yes, self.selected)
        self.changed()

    def do_find_write(self, item_id: str) -> None:
        self.writing = "" if self.writing == item_id else item_id
        self.take("find_text")
        self.changed()

    def do_find_keep(self) -> None:
        """The pasted words of one course page."""
        item, words = study.by_id(self.items, self.writing), self.take("find_text").strip()
        if item and words and self.needs_text(item):
            self.texts[item["id"]] = words[:TEXT_CHARS]
            if not item["ask"]:
                self.selected.add(item["id"])
        self.writing = ""
        self.changed()

    def chosen(self) -> list[dict]:
        return [i for i in self.items if i["id"] in self.selected and not self.blocker(i)
                and self.asking_first.may_add(i["id"], bool(i["ask"]))]

    # adding

    def do_find_add(self) -> None:
        picks = self.chosen()
        if not picks or self.phase != "found" or self.home.busy:
            return
        self.phase, self.home.busy = "adding", f"Adding {study.plural(len(picks), 'item')}…"
        self.added, self.reading, self.problem, self.failures = 0, False, "", []
        self._send(picks)
        self.changed()

    def _send(self, picks: list[dict]) -> None:
        """A batch at a time, so a long list never runs out of time as one request."""
        batch, rest, mine = picks[:BATCH], picks[BATCH:], self.ticket
        body = {"course_id": self.course["id"], "items": [
            {"url": i["url"], "title": i["title"][:300], "kind": i["kind"]}
            | ({"text": self.texts[i["id"]]} if i["via"] == "browser" else {}) for i in batch]}

        def done(data: dict) -> None:
            self.home.set_state(data.get("state"))
            if mine == self.ticket:
                self._count(batch, data)
                if rest:
                    self._send(rest)
                    return
                self.phase = "done"
            self.home.busy = ""

        def failed(status: int, data: Any) -> None:
            self.home.busy = ""
            if mine == self.ticket:
                self.phase, self.problem = "done", study.problem(status, data)
        self.call("post", "/study/find/add", body, done, failed)

    def _count(self, batch: list[dict], data: dict) -> None:
        added, failed = study.rows(data, "added"), study.rows(data, "failed")
        self.added += len(added)
        self.reading = self.reading or any(a.get("deck_status") == "reading" for a in added)
        titles = {i["url"]: i["title"] for i in batch}
        bad = {study.text(f, "url") for f in failed}
        for f in failed:
            url = study.text(f, "url")
            self.failures.append((titles.get(url) or urlsplit(url).hostname or "A link",
                                  study.cleaned(f.get("message"), 300) or "Harbor couldn't read this one."))
        # The service may spell an address its own way. Only when every failure is one that was sent is
        # the rest of the batch known to be in.
        went_in = {study.text(a, "url") for a in added}
        for item in batch:
            if item["url"] in went_in or (bad <= set(titles) and item["url"] not in bad):
                item["known"] = True
                self.selected.discard(item["id"])

    def do_find_list(self) -> None:
        self.phase = "found"
        self.changed()

    def do_find_again(self) -> None:
        """New links, keeping what was pasted so it can be added to."""
        self._start_over()
        self.changed()

    # what it shows

    def blocks(self) -> tuple[Any, ...]:
        if self.course is None:
            return (spec.Empty("Pick a course first", "Go back, choose a course, then find its materials."),)
        title = spec.Text(f"Find materials for {self.course['short']}", "title")
        if self.phase == "sorting":
            return title, spec.Spinner("Sorting the links…")
        draw = {"paste": self._paste, "found": self._found, "done": self._done}
        return (title, *draw[self.phase]()) if self.phase in draw else (title,)

    def _paste(self) -> tuple[Any, ...]:
        problem = (spec.Note(self.problem, "warn"),) if self.problem else ()
        return (spec.Note("Paste links to slides, docs, PDFs, articles and course pages. Put each on its own "
                          "line, with its title if you have it. Nothing is added until you choose."),
                spec.Field("find_links", "Links", "Week 3 slides  https://…", multiline=True, reset=self.reset,
                           wide=True, show_label=True), *problem,
                spec.Controls((spec.Button("Sort these links", ("find_look",), "primary", icon="search"),)),
                spec.Note(CONSENT))

    def _found(self) -> tuple[Any, ...]:
        again = spec.Button("Paste other links", ("find_again",))
        if not self.items:
            return (spec.Empty("No course materials in those links",
                               "Use links to files, slides, articles or course pages.", (again,), icon="search"),)
        found: list[Any] = []
        if self.dropped:
            found.append(spec.Note(f"{study.plural(self.dropped, 'link')} left out. Harbor can't study from "
                                   f"{'it' if self.dropped == 1 else 'them'}."))
        for kind, header in HEADERS.items():
            if items := [i for i in self.items if self.group(i) == kind]:
                found.append(self._group(kind, header, items))
        n = len(self.chosen())
        found.append(spec.Controls((spec.Button(f"Add ({n})" if n else "Add", ("find_add",), "primary",
                                                enabled=bool(n) and not self.home.busy), again)))
        return tuple(found)

    def _group(self, kind: str, header: str, items: list[dict]) -> spec.Group:
        every = f"find-{kind}" in self.open
        rows: list[Any] = []
        for item in items if every else items[:SHOWN]:
            rows += self._rows(item)
        if len(items) > SHOWN:
            rows.append(spec.Controls((spec.Button("Show fewer" if every else f"Show all ({len(items)})",
                                                   ("more", f"find-{kind}", not every), "link"),)))
        return spec.Group(header, (spec.Card(tuple(rows)),), key=f"find-{kind}")

    def _rows(self, item: dict) -> list[Any]:
        blocked, host = self.blocker(item), urlsplit(item["url"]).hostname or "this site"
        note = blocked or ("Recording · link only" if item["recording"] else
                           "Transcript · asks first" if item["ask"] == "transcript" else
                           "Outside link · asks first" if item["ask"] else host)
        controls: tuple[Any, ...] = ()
        if self.needs_text(item):
            controls = (spec.Button("Paste its text", ("find_write", item["id"])),)
        elif not blocked:
            controls = (spec.Switch(f"Add {item['title']}", item["id"] in self.selected,
                                    ("find_pick", item["id"])),)
        rows: list[Any] = [spec.Row(item["title"], note, "good" if item["known"] else "plain", controls,
                                    key=item["id"])]
        if self.writing == item["id"]:
            rows += [spec.Field("find_text", f"Text of {item['title']}", "Paste the page here", multiline=True,
                                wide=True),
                     spec.Controls((spec.Button("Use this text", ("find_keep",), "primary"),
                                    spec.Button("Cancel", ("find_write", item["id"]))))]
        if self.asking_first.pending == item["id"]:
            rows.append(_ask_first(item, host))
        return rows

    def _done(self) -> tuple[Any, ...]:
        parts = [f"Added {self.added}", f"{len(self.failures)} couldn't be read" if self.failures else "",
                 "Reading slides…" if self.reading else ""]
        found: list[Any] = [spec.Text(" · ".join(p for p in parts if p), "heading")]
        if self.problem:
            found.append(spec.Note(self.problem, "warn"))
        if self.failures:
            found.append(spec.Card(tuple(spec.Row(title, why, "warn", key=f"failed-{i}")
                                         for i, (title, why) in enumerate(self.failures))))
        found.append(spec.Controls((spec.Button("Done", ("back",), "primary"),
                                    spec.Button("Back to the list", ("find_list",)))))
        return tuple(found)


def _ask_first(item: dict, host: str) -> spec.Confirm:
    words, page = ("transcript", "text file") if item["ask"] == "transcript" else ("link", "page")
    return spec.Confirm(
        f"Read this {words} from {host}?",
        f"When you press Add, Harbor downloads this {page} from {host} without your sign-ins, and never fills in "
        "or sends a form. Your Study model sees its title and address first.",
        spec.Button("Read it", ("find_answer", item["id"], True), "primary"),
        spec.Button("Not this one", ("find_answer", item["id"], False)))
