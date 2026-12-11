"""The Study page: what is due, what Study made, and what it made it from.

This model holds the service's state and draws the first view. Everything opened from it is a part with
its own file: an opened material (reader), a slide deck (deck), and the forms for a school page (paste),
a Drive file (drive), links (find) and the Study key (key). One screen shows at a time.

One slow thing runs at a time (`busy`), as on the service.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable
from urllib.parse import quote
from zoneinfo import ZoneInfo

from harbor_shell.logic import study
from harbor_shell.logic.study_links import check_link

from ..settings import spec
from .blocks import Blocks
from .deck import Deck
from .drive import Drive
from .find import Find
from .key import Key
from .part import Part
from .paste import Paste
from .reader import Reader

LOOK_SECONDS = 4.0                  # between looks while slides are being read
MOST_LOOKS = 150                    # about ten minutes, then the next time the page opens
DUE_ROWS, MADE_ROWS, SOURCE_ROWS = 4, 3, 4
EVERY = "all"


def _zone(name: str):
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return ZoneInfo("UTC")


class StudyModel(Part):
    def __init__(self, ctx: Any, *, now: Callable[[], float] = time.time, zone: str | None = None,
                 h24: bool | None = None):
        super().__init__(ctx)
        self.now, self.zone = now, zone or study.zone_name()
        self.h24 = study.uses_24h() if h24 is None else h24
        self.state: dict | None = None
        self.loading = False
        self.busy = ""                      # what is being done, as the page says it
        self.browser = False                # a connected browser can hand over the open school pages
        self.tone = "warn"                  # of the notice
        self.screen, self.visit = "home", 0
        self.course_id: str | None = None
        self.expanded = ""                  # the due row whose buttons are showing
        self.use_sources = False
        self.auto_prepare: bool | None = None   # None: the service has no such setting
        self.topic_reset = self.ticket = self.looks = 0
        self.looking = False
        self.seen_args: Any = None
        self.reader, self.deck, self.study_blocks = Reader(ctx, self), Deck(ctx, self), Blocks(ctx, self)
        self.screens = {"paste": Paste(ctx, self), "key": Key(ctx, self), "drive": Drive(ctx, self),
                        "find": Find(ctx, self)}
        for part in (self.reader, self.deck, self.study_blocks, *self.screens.values()):
            self.adopt(part)
        ctx.on_show(self._shown)
        ctx.on_hide(self._hidden)

    # what the parts ask

    def moment(self) -> datetime:
        return study.moment(self.now(), _zone(self.zone))

    def sources(self) -> list[dict]:
        return self.state["sources"] if self.state else []

    def course(self) -> dict | None:
        return study.by_id(self.state["courses"], self.course_id) if self.state else None

    def may_open(self, url: str | None) -> bool:
        return check_link(url) is not None

    def do_open_link(self, url: str) -> None:
        if self.may_open(url):
            self.ctx.open_uri(url)

    def say(self, words: str, tone: str = "muted") -> None:
        self.notice, self.tone = words, tone

    def failed(self, status: int, data: Any) -> None:
        self.say(study.problem(status, data), "warn")
        if study.code_of(data) == "missing" and status == 409:
            self._ask_for_key()

    def _ask_for_key(self) -> None:
        words = self.notice
        self.do_screen("key")
        self.say(words, "warn")

    # getting about

    def go_to(self, screen: str) -> None:
        """Every move counts, so an answer that comes after the person moved on never pulls them back."""
        self.screens["key"].forget()
        self.screen, self.asking, self.notice = screen, "", ""
        self.visit += 1

    def do_screen(self, name: str) -> None:
        if self.state is None:
            return
        self.go_to(name)
        self.screens[name].opened()
        self.changed()

    def do_back(self) -> None:
        self.reader.close()
        self.go_to("home")
        self.changed()

    # loading

    def _shown(self) -> None:
        if self.tone == "warn":
            self.notice = ""
        args = self.ctx.args
        new = bool(args) and args is not self.seen_args
        if new and args.get("make"):
            self.go_to("home")
        # What to make needs the courses and the key's state, so it waits for them.
        self.load(after=(lambda: self._make_asked(args)) if new and args.get("make") else None)
        self._load_settings()
        if new:
            self.seen_args = args
            if isinstance(args.get("material"), str):
                self.reader.do_material_show(args["material"])
            elif isinstance(args.get("assignment"), str):
                self.go_to("home")
                self.course_id, self.expanded = None, args["assignment"]
                self.open.add("due")

    def _make_asked(self, args: dict) -> None:
        """Another page's button, such as the Brief's "Make flash cards": `make` is the kind, from an
        `assignment` or from slide `pages` ({"source_id", "page"}), with a `title` and a `count`."""
        kind = args["make"]
        if self.state is None or kind not in study.KINDS:
            return
        if isinstance(args.get("assignment"), str):
            self.do_make_for(args["assignment"], kind)
            return
        pages = [{"source_id": p["source_id"], "page": p["page"]} for p in study.rows(args, "pages")
                 if isinstance(p.get("source_id"), str) and type(p.get("page")) is int]
        if not pages:
            return
        body: dict[str, Any] = {"kind": kind, "pages": pages[:study.MAX_PAGES]}
        if topic := str(args.get("title") or "").strip()[:300]:
            body["topic"] = topic
        if type(args.get("count")) is int and 1 <= args["count"] <= 30:
            body["count"] = args["count"]
        self.generate(body, study.VERBS[kind])

    def _hidden(self) -> None:
        self.looking, self.looks = False, 0
        self.screens["key"].forget()
        self.changed()                          # the box itself is emptied only by a redraw

    def load(self, after: Callable[[], None] | None = None, quiet: bool = False) -> None:
        self.ticket += 1
        mine, self.loading = self.ticket, True

        def done(data: dict) -> None:
            if mine == self.ticket:
                self.set_state(data)
                if not quiet:
                    self._load_blocks()
                    self._ask_browser()
            if after:
                after()

        def failed(status: int, data: Any) -> None:
            if mine == self.ticket:
                self.loading = False
                if not quiet:
                    self.say(study.problem(status, data), "warn")
            self._watch_decks()
        self.call("get", "/study/state", None, done, failed)

    def do_reload(self) -> None:
        self.notice = ""
        self.load()
        self._load_settings()
        self.changed()

    def set_state(self, raw: Any) -> None:
        """The service's state, from whichever call sent it. An older answer still on its way is dropped."""
        if not isinstance(raw, dict):
            self.load(quiet=True)
            return
        self.ticket += 1
        self.state, self.loading = study.state(raw), False
        if self.course() is None:
            self.course_id = None
        self._watch_decks()

    def _load_blocks(self) -> None:
        if self.state["assignments"] and not self.state["sample"]:
            self.study_blocks.load()
        else:
            self.study_blocks.found = []

    def _load_settings(self) -> None:
        def done(data: dict) -> None:
            self.auto_prepare = data.get("auto_prepare") is True

        def failed(status: int, data: Any) -> None:
            if status == 404:
                self.auto_prepare = None
        self.call("get", "/study/settings", None, done, failed)

    def _watch_decks(self) -> None:
        """Looks again every few seconds while the service is still reading a deck and the page is open."""
        reading = any(study.deck_state(s) == "reading" for s in self.sources())
        if not reading:
            self.looks = 0
        elif not self.looking and self.looks < MOST_LOOKS and self.ctx.visible:
            self.looking, self.looks = True, self.looks + 1
            self.ctx.after(LOOK_SECONDS, self._look)

    def _look(self) -> None:
        self.looking = False
        self.load(quiet=True)

    def set_best(self, material_id: str, best: float) -> None:
        if self.state and (found := study.by_id(self.state["materials"], material_id)):
            found["best"] = best

    # the browser extension

    def _ask_browser(self) -> None:
        """Whether a browser is paired. If none is, or Harbor can't say, only the button is left out."""
        def answer(status: int, data: Any) -> None:
            kinds = study.rows(data, "kinds") if status == 200 and isinstance(data, dict) else []
            self.browser = any(account.get("state") == "ok" for kind in kinds if kind.get("id") == "browser"
                               for account in study.rows(kind, "accounts"))
            self.changed()
        self.ctx.api.get("/setup/accounts", None, answer)

    def do_read_browser(self) -> None:
        if self.busy:
            return
        self.busy = "Reading your open course pages…"
        self.say("")

        def done(data: dict) -> None:
            self.busy = ""
            if not self.imported(data, ""):
                self.say("Harbor read your open pages but didn't find courses or assignments. "
                         "Open your grades or assignments page, then try again.", "warn")

        def failed(status: int, data: Any) -> None:
            self.busy = ""
            self.say(spec.problem(status, data), "warn")
        self.call("post", f"/browser/link/study?timezone={quote(self.zone)}", {}, done, failed)
        self.changed()

    def imported(self, data: dict, host: str) -> bool:
        """The answer to POST /study/import. False when the page wasn't one Study knows."""
        self.set_state(data.get("state"))
        pages = study.rows(data, "pages")
        read = [p for p in pages if p.get("recognized") is True]
        if not read:
            return False
        self.go_to("home")
        self.say(study.read_result(len(read), study.whole(data, "courses"), study.whole(data, "assignments")),
                 "good")
        self.study_blocks.load()
        return True

    # changes that answer with the new state

    def _change(self, line: str, method: str, path: str, body: dict | None, key: str = "",
                said: str = "") -> None:
        if self.busy:
            return
        self.busy, self.asking, self.notice = line, "", ""

        def done(data: dict) -> None:
            self.busy = ""
            self.set_state(data.get(key) if key else data)
            if said:
                self.say(said, "good")

        def failed(status: int, data: Any) -> None:
            self.busy = ""
            self.failed(status, data)
        self.call(method, path, body, done, failed)
        self.changed()

    def do_sample(self) -> None:
        self._change("Loading the sample…", "post", "/study/sample", {"timezone": self.zone})

    def do_clear_data(self) -> None:
        self.study_blocks.found = []
        self._change("Removing your school data…", "delete", "/study/data", {},
                     said="School data removed from this computer.")

    def do_source_remove(self, source_id: str) -> None:
        self._change("Removing it…", "delete", f"/study/sources/{study.segment(source_id)}", {}, "state")

    def do_source_again(self, source_id: str) -> None:
        """Adds the same Drive file again, which reads its slides again."""
        source = study.by_id(self.sources(), source_id)
        if source is None or not study.can_read_again(source):
            return
        body = {"file_id": study.drive_file_id(source), "course_id": source["course_id"]}
        # One Find materials saved keeps its own kind only when it is named.
        if source["kind"] != "drive":
            body["source_id"] = source_id
        self._change("Reading that file…", "post", "/study/drive/add", body, "state")

    def do_material_delete(self, material_id: str) -> None:
        if self.busy:
            return
        self.busy, self.asking, self.notice = "Removing it…", "", ""

        def done(data: dict) -> None:
            self.busy = ""
            self.state["materials"] = [m for m in self.state["materials"] if m["id"] != material_id]
            self.load(quiet=True)

        def failed(status: int, data: Any) -> None:
            self.busy = ""
            self.failed(status, data)
            self.load(quiet=True)
        self.call("delete", f"/study/materials/{study.segment(material_id)}", {}, done, failed)
        self.changed()

    def do_auto_prepare(self, on: bool) -> None:
        self.auto_prepare = on

        def failed(status: int, data: Any) -> None:
            self.auto_prepare = not on
            self.failed(status, data)
        self.call("post", "/study/settings", {"auto_prepare": on}, lambda data: None, failed)
        self.changed()

    # choosing

    def do_course(self, course_id: str) -> None:
        if course_id == "more":
            self.open.add("courses")
        else:
            again = course_id in (EVERY, self.course_id)
            self.course_id, self.expanded = None if again else course_id, ""
            self.open -= {"due", "made"}
        self.changed()

    def do_due(self, assignment_id: str) -> None:
        self.expanded = "" if self.expanded == assignment_id else assignment_id
        self.changed()

    def do_use_sources(self, on: bool) -> None:
        self.use_sources = on
        self.changed()

    # making something

    def _source_ids(self, course_id: str | None) -> list[str]:
        return study.source_ids(self.state, course_id) if self.use_sources else []

    def _make(self, kind: str, course: dict | None, fields: dict, course_id: str | None) -> None:
        body, ids = {"kind": kind, **fields}, self._source_ids(course_id)
        if course:
            body["course_id"] = course["id"]
        if ids:
            body["source_ids"] = ids
        self.generate(body, study.progress(kind, len(ids), study.source_chars(self.state, ids)))

    def do_make(self, kind: str | None = None) -> None:
        topic = self.draft("topic").strip()
        if not topic and self.course() is None:
            self.say("Type a topic, or pick a course, then choose what to make.")
            self.changed()
            return
        self._make(kind or "guide", self.course(), {"topic": topic[:300]} if topic else {}, self.course_id)

    def do_make_for(self, assignment_id: str, kind: str) -> None:
        item = study.by_id(self.state["assignments"], assignment_id)
        if item:
            # An assignment's course may have no row of its own; then only the assignment is named.
            course = study.by_id(self.state["courses"], item["course_id"])
            self._make(kind, course, {"assignment_id": assignment_id}, item["course_id"] or None)

    def do_make_whole(self) -> None:
        course = self.course()
        if course:
            mine = [s["id"] for s in self.sources() if s["course_id"] == course["id"]]
            work = sum(a["course_id"] == course["id"] for a in self.state["assignments"])
            self.generate({"kind": "guide", "course_id": course["id"], "whole_course": True},
                          study.progress("guide", len(mine), study.source_chars(self.state, mine),
                                         course["short"], work, self.state["connector"]["long_context"]))

    def generate(self, body: dict, line: str) -> None:
        """POST /study/generate, then open what came back, unless the person has moved on by then."""
        if self.busy:
            return
        if not self.state["connector"]["ready"]:
            self.say(study.PROBLEMS["missing"], "warn")
            self._ask_for_key()
            return
        self.busy, self.notice, visit = line, "", self.visit

        def done(data: dict) -> None:
            self.busy = ""
            if body.get("topic") and body["topic"] == self.draft("topic").strip()[:300]:
                self.take("topic")
                self.topic_reset += 1
            if visit == self.visit:
                self.go_to("material")
                self.reader.open_item(data)
            else:
                self.say(f"{study.text(data, 'title', 'What you asked for')} is ready in Made for you.", "good")
            self.load(quiet=True)

        def failed(status: int, data: Any) -> None:
            self.busy = ""
            self.failed(status, data)
        self.call("post", "/study/generate", body, done, failed)
        self.changed()

    # what it shows

    def view(self) -> spec.View:
        top: tuple[Any, ...] = ()
        if self.screen != "home":
            top = (spec.Controls((spec.Button("Study", ("back",), "link", icon="chevron-left",
                                              hint="Back to Study"),)),)
        parts = {"material": self.reader, "deck": self.deck, **self.screens}
        body = parts[self.screen].blocks() if self.screen != "home" else self._home()
        return spec.View((*self._news(), *body), top=top)

    def _news(self) -> tuple[Any, ...]:
        # Before anything has loaded, the empty page says what went wrong itself.
        shown = self.notice and (self.state or self.screen != "home")
        notice = (spec.Note(self.notice, self.tone),) if shown else ()
        return (*notice, *((spec.Spinner(self.busy),) if self.busy else ()))

    def _home(self) -> tuple[Any, ...]:
        if self.state is None:
            if self.loading:
                return (spec.Spinner("Opening Study…"),)
            return (spec.Empty("Study didn't open", self.notice or study.PROBLEMS["offline"],
                               (spec.Button("Try again", ("reload",), "primary"),), icon="study"),)
        if not study.has_data(self.state):
            return (*self._welcome(), *self._settings(False))
        return (*self._header(), *self.study_blocks.blocks(), *self._due(), *self._making(), *self._made(),
                *self._sources(), *self._settings(True))

    def _ways_to_add(self, style: str = "pill") -> tuple[spec.Button, ...]:
        """How school pages get in: from the connected browser when there is one, or pasted."""
        paste = spec.Button("Add a school page", ("screen", "paste"), "pill" if self.browser else style,
                            icon="plus", enabled=not self.busy)
        if not self.browser:
            return (paste,)
        return (spec.Button("Read my open course pages", ("read_browser",), style, enabled=not self.busy), paste)

    def _welcome(self) -> tuple[Any, ...]:
        return (spec.Empty(
            "Nothing from school yet",
            "Study keeps your courses and what's due on this computer, and turns your coursework into guides, "
            "practice quizzes, lessons and flash cards. "
            + ("Open your grades or assignments page in your browser to begin." if self.browser
               else "Paste your grades or assignments page to begin."),
            (*self._ways_to_add("primary"),
             spec.Button("Try with sample data", ("sample",), icon="sparkles", enabled=not self.busy)),
            icon="study"),
            spec.Note("Harbor only reads these pages. It never submits or changes anything on your school site."),
            spec.Controls((self._drive_button(),)))

    def _header(self) -> tuple[Any, ...]:
        now = self.state
        found: list[Any] = [spec.Card((spec.Row("Sample data" if now["sample"] else "Your school work",
                                                study.last_read(now["last_import"], self.now()),
                                                controls=self._ways_to_add(), icon="study"),), key="header")]
        if now["sample"]:
            found.append(spec.Note("This is sample data. Add a page from your school site to see your own."))
        if now["courses"]:
            shown = [c for c in now["courses"]
                     if c["active"] or c["id"] == self.course_id or "courses" in self.open]
            options = [(EVERY, "All"), *((c["id"], " ".join(x for x in (c["short"], study.grade(c)) if x))
                                         for c in shown)]
            if folded := len(now["courses"]) - len(shown):
                options.append(("more", f"+{folded} more"))
            found.append(spec.Chips("Courses", tuple(options), self.course_id or EVERY, ("course",)))
        return tuple(found)

    def _show_all(self, name: str, total: int, shown: int) -> tuple[Any, ...]:
        if total <= shown:
            return ()
        every = name in self.open
        return (spec.Controls((spec.Button("Show fewer" if every else f"Show all ({total})",
                                           ("more", name, not every), "link"),)),)

    def _cut(self, name: str, items: list, shown: int) -> list:
        return items if name in self.open else items[:shown]

    def _due(self) -> tuple[Any, ...]:
        items = [a for a in self.state["assignments"] if self.course_id in (None, a["course_id"])]
        found = [(title, a) for title, group in study.due_groups(items, self.moment()) for a in group]
        if not found:
            return (spec.Group("Coming up", (spec.Note("Nothing is due soon."),), key="due"),)
        rows = [self._due_row(title == "Missing", a) for title, a in self._cut("due", found, DUE_ROWS)]
        return (spec.Group("Coming up", (spec.Card(tuple(rows)), *self._show_all("due", len(found), DUE_ROWS)),
                           key="due"),)

    def _due_row(self, missing: bool, a: dict) -> spec.Row:
        course = study.by_id(self.state["courses"], a["course_id"])
        parts = (study.due(a, self.moment(), self.h24), course["short"] if course else a["course_name"],
                 study.points(a))
        controls: tuple[Any, ...] = ()
        if self.expanded == a["id"]:
            controls = tuple(spec.Button(study.LABELS[k], ("make_for", a["id"], k), enabled=not self.busy)
                             for k in study.KINDS)
            if self.may_open(a["url"]):
                controls += (spec.Button("Open in browser", ("open_link", a["url"]), "link", icon="open"),)
        return spec.Row(a["title"], " · ".join(p for p in parts if p), "warn" if missing else "plain", controls,
                        under=True, action=("due", a["id"]), key=a["id"])

    def _making(self) -> tuple[Any, ...]:
        course, now = self.course(), self.state
        placeholder = f"Make something for {course['short']}…" if course else "Make something on any topic…"
        found: list[Any] = [
            spec.Field("topic", "Topic", placeholder, submit=("make", "guide"), reset=self.topic_reset,
                       wide=True),
            spec.Controls(tuple(spec.Button(study.LABELS[k], ("make", k), enabled=not self.busy)
                                for k in study.KINDS))]
        rows, ids = [], study.source_ids(now, self.course_id)
        if ids:
            rows.append(spec.Row("Use my sources", f"Reads {study.plural(len(ids), 'source')} first", controls=(
                spec.Switch("Use my sources", self.use_sources, ("use_sources",)),), key="use-sources"))
        if course and any(x["course_id"] == course["id"] for x in (*now["sources"], *now["assignments"])):
            detail = "A study guide from everything in this course"
            if now["connector"]["long_context"]:
                detail += ". Gemini reads it all at once."
            rows.append(spec.Row("Whole course", detail, controls=(
                spec.Button("Make the guide", ("make_whole",), enabled=not self.busy),), key="whole"))
        if rows:
            found.append(spec.Card(tuple(rows), key="make-options"))
        return (spec.Group("Make something", tuple(found), key="make"),)

    def _made(self) -> tuple[Any, ...]:
        items = [m for m in self.state["materials"] if self.course_id in (None, m["course_id"])]
        if not items:
            return (spec.Group("Made for you", (spec.Note(
                "Nothing made yet. Choose a course or an assignment, then pick what to make."),), key="made"),)
        rows: list[Any] = []
        for m in self._cut("made", items, MADE_ROWS):
            meta = (study.TITLES[m["kind"]], study.count(m["kind"], m["count"]),
                    study.made(m["created_at"], self.now()), study.best(m["best"]))
            rows.append(spec.Row(m["title"], " · ".join(x for x in meta if x), controls=(
                spec.Button(f"Remove {m['title']}", ("ask", f"material:{m['id']}"), "icon", "trash"),),
                action=("material_show", m["id"]), key=m["id"]))
            if self.asking == f"material:{m['id']}":
                rows.append(_confirm(f"Remove \"{m['title']}\"?", "Its scores go too. This can't be undone.",
                                     ("material_delete", m["id"])))
        return (spec.Group("Made for you", (spec.Card(tuple(rows)),
                                            *self._show_all("made", len(items), MADE_ROWS)), key="made"),)

    def _drive_button(self) -> spec.Button:
        return spec.Button("Add from Google Drive", ("screen", "drive"), icon="drive", enabled=not self.busy)

    def _sources(self) -> tuple[Any, ...]:
        groups = study.grouped_sources(self.state, self.course_id)
        flat = [(title, s) for title, group in groups for s in group]
        cards: dict[str, list[Any]] = {}                # a course's sources stay together, under its name
        for title, s in self._cut("sources", flat, SOURCE_ROWS):
            cards.setdefault(title, []).extend(self._source_rows(s))
        found: list[Any] = []
        for title, rows in cards.items():
            if len(groups) > 1:
                found.append(spec.Note(title))
            found.append(spec.Card(tuple(rows), key=f"sources:{title}"))
        course = self.course()
        add = (self._drive_button(),)
        if course and not course["sample"]:
            add += (spec.Button("Find materials", ("screen", "find"), icon="search", enabled=not self.busy),)
        found = found or [spec.Note("Add the slides, docs and pages you study from.")]
        return (spec.Group("Sources", (*found, *self._show_all("sources", len(flat), SOURCE_ROWS),
                                       spec.Controls(add)), key="sources"),)

    def _source_rows(self, s: dict) -> list[Any]:
        deck, tone = study.deck_state(s), "plain"
        status = {"reading": "Reading slides…", "ready": study.plural(s["pages"], "page")}.get(deck, "")
        if deck == "failed":
            status, tone = study.deck_failure(s["deck_error"]), "warn"
        controls: tuple[Any, ...] = ()
        if deck == "ready":
            controls = (spec.Button("Pages", ("deck_show", s["id"])),)
        elif study.can_read_again(s):
            controls = (spec.Button("Try again", ("source_again", s["id"]), enabled=not self.busy),)
        controls += (spec.Button(f"Remove {s['title']}", ("ask", f"source:{s['id']}"), "icon", "trash"),)
        meta = (study.kind_name(s), study.words(s["chars"]), status)
        rows: list[Any] = [spec.Row(s["title"], " · ".join(x for x in meta if x), tone, controls, key=s["id"])]
        if self.asking == f"source:{s['id']}":
            kept = ("Nothing changes on your school site." if s["kind"] == "page"
                    else "The original stays where it is.")
            rows.append(_confirm(f"Remove \"{s['title']}\" from Study?", kept, ("source_remove", s["id"])))
        return rows

    def _settings(self, has_data: bool) -> tuple[Any, ...]:
        now = self.state["connector"]
        rows: list[Any] = [self._model_row(now)]
        if has_data and self.auto_prepare is not None:
            rows.append(spec.Row(
                "Get ready for quizzes automatically",
                "Harbor makes a practice quiz from your slides before a quiz or exam. Uses your Study model.",
                controls=(spec.Switch("Get ready for quizzes automatically", self.auto_prepare,
                                      ("auto_prepare",)),), key="auto"))
        if has_data:
            rows.append(spec.Row(
                "Remove school data", "Courses, assignments and everything Study made.",
                controls=(spec.Button("Remove", ("ask", "clear"), enabled=not self.busy),),
                key="clear"))
            if self.asking == "clear":
                rows.append(_confirm(
                    "Remove your school data?", "This removes your courses, assignments, sources and everything "
                    "Study made on this computer. This can't be undone.", ("clear_data",)))
        return (spec.Group("Study settings", (spec.Card(tuple(rows)),), key="settings"),)

    def _model_row(self, now: dict) -> spec.Row:
        provider = study.by_id(now["providers"], now["provider"])
        model = study.by_id(provider["models"], now["model_id"]) if provider else None
        if not now["ready"]:
            return spec.Row("Study model", "Add a key to make study material.", controls=(
                spec.Button("Add a key", ("screen", "key"), icon="key"),), key="model")
        named = " · ".join(x["label"] for x in (model, provider) if x) or now["model_id"]
        if now["source"] == "cloud":
            named = "Study is using this computer's cloud connection. Add a Study key to keep them separate."
        return spec.Row("Study model", named, controls=(spec.Button("Change", ("screen", "key")),), key="model")


def _confirm(title: str, message: str, yes: tuple) -> spec.Confirm:
    return spec.Confirm(title, message, spec.Button("Remove", yes, "danger"),
                        spec.Button("Keep", ("never_mind",)))
