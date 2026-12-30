"""What the Learned page shows and does: About you, remembered facts, and habits.

Routes: /profile (service/memory/profile_api.py), /memory/* (service/memory/api.py) and
/behavior/* (service/behavior_api.py). Nothing here polls: each tab loads when it is shown and after
a change. Typed text lives in drafts, which a refresh never touches until the person saves or leaves.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime
from typing import Any

from harbor_shell.logic import study
from harbor_shell.pages.settings import spec

TABS = (("about", "About you"), ("facts", "Facts"), ("review", "To review"), ("habits", "Habits"))
FACT_FILTERS = {"facts": (("active", "Saved"), ("superseded", "Corrections")),
                "review": (("proposed", "Waiting"), ("deferred", "Later"))}
CATEGORIES = {"fact": "Fact", "preference": "Preference", "person": "Person", "project": "Project",
              "routine": "Routine"}
ORIGINS = {"explicit": "You asked", "automatic": "Noticed in a chat", "historical": "From an old chat",
           "connection": "Linked", "mail": "From email", "legacy": "Saved earlier"}
TONES = (("gentle", "Gentle"), ("warm", "Upbeat"), ("direct", "Straight to the point"))
DETAILS = (("thorough", "Full answers"), ("short", "Short"))
TEXT_FIELDS = (("name", "p_name"), ("about", "p_about"), ("boundaries", "p_boundaries"), ("notes", "p_notes"))
MAX_GOALS, MAX_STRUGGLES, MAX_PEOPLE = 5, 6, 8

SECTIONS = (
    ("routines", "Routines", ("habit",)), ("people", "People", ("contact_rhythm",)),
    ("days", "Your days", ("day_shape",)), ("writing", "How you write", ("writing_style",)),
    ("habits", "Your habits", ("send_timing", "reminder_habit")),
    ("changes", "Cancelling and moving", ("cancel_propensity", "habit_protection")),
    ("harbor", "How you use Harbor", ("harbor_usage", "usage_stat")),
)
USAGE_PHRASES = {"brief": "your brief", "calendar": "checking your calendar", "reminders": "your reminders",
                 "email": "checking email", "messages": "your messages", "weather": "checking the weather",
                 "notes": "your notes", "news": "the news", "music": "music", "web": "a web lookup"}

SAVE_FAILED = "That didn't save. Your changes are still here; try again."
PROFILE_OFFLINE = "Harbor didn't answer, so your answers can't be shown yet. Nothing has changed."
FORGET_HABITS = "Forgot what Harbor learned."
MIRROR_NOTE = ("Facts learned from mail are never mirrored. Lines you add without a harbor id are not kept. "
               "With two-way sync on, anyone who can change these files can change what Harbor remembers.")
BACKFILL_MIN, BACKFILL_MAX, BACKFILL_STEP = 1, 100, 5


def _linux_words(text: str) -> str:
    """Keep wording natural on Linux when a shared service sentence names a Mac."""
    text = re.sub(r"\b(?:your|this) Mac\b", "this computer", text)
    text = re.sub(r"\bon a Mac\b", "on this computer", text)
    return text


def _abbreviate_home(path: str) -> str:
    home = os.path.expanduser("~")
    if path == home:
        return "~"
    if path.startswith(home + os.sep):
        return "~" + path[len(home):]
    return path


def mirror_sync_line(mirror: dict) -> str:
    """Last sync status line for the Markdown mirror card, or '' when none yet."""
    problem = str(mirror.get("error") or "").strip()
    if problem:
        return _linux_words(problem)
    when_ts = mirror.get("last_sync")
    if when_ts is None:
        return ""
    try:
        clock = study.clock(datetime.fromtimestamp(float(when_ts)), study.uses_24h())
    except (OverflowError, ValueError, OSError, TypeError):
        return ""
    parts = [f"Last synced {clock}"]
    edited = int(mirror.get("edited") or 0)
    forgot = int(mirror.get("forgot") or 0)
    if edited > 0:
        parts.append(f"{edited} corrected from the files")
    if forgot > 0:
        parts.append(f"{forgot} forgotten from the files")
    held = [str(h) for h in (mirror.get("held") or ()) if h]
    if held:
        parts.append(f"{', '.join(held)} lost most of its lines at once, so nothing was forgotten")
    skipped = [str(s) for s in (mirror.get("skipped") or ()) if s]
    if skipped:
        parts.append(skipped[0] if len(skipped) == 1 else f"{skipped[0]} (and {len(skipped) - 1} more)")
    return " · ".join(parts)


def memory_overview_summary(overview: dict | None) -> str:
    """Plain-language breakdown of remembered facts by group from GET /memory/overview."""
    if not isinstance(overview, dict):
        return ""
    groups = [g for g in (overview.get("groups") or ()) if isinstance(g, dict) and int(g.get("total") or 0) > 0]
    if not groups:
        return ""
    return " · ".join(f"{g.get('title') or g.get('key')}: {int(g['total'])}" for g in groups)


def when(ts: float) -> str:
    moment = datetime.fromtimestamp(ts)
    return study.day_text(moment, moment, False) + f", {moment.year}"


def strength(confidence: float) -> str:
    return "Strong" if confidence >= 0.6 else "Likely" if confidence >= 0.35 else "Emerging"


def evidence(pattern: dict) -> str:
    label = str((pattern.get("stats") or {}).get("evidence_label") or "").strip()
    if label:
        return label
    opportunities = int(pattern.get("opportunities") or 0)
    return f"{int(pattern.get('support') or 0)} of the last {opportunities} times" if opportunities else ""


def headline(prediction: dict) -> str:
    kind, subject = prediction["kind"], prediction["subject"]
    if kind == "cancel_risk":
        return f"The schedule for {subject} may change"
    if kind == "habit_conflict":
        return f"{subject} clashes with a routine"
    if kind == "contact":
        return f"Possible contact window with {subject}"
    if kind == "usage":
        phrase = USAGE_PHRASES.get(subject, f"asking about {subject}")
        return phrase[:1].upper() + phrase[1:] + " with Harbor"
    return subject


class LearnedModel(spec.Model):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.tab = "about"
        self.touched: set[str] = set()          # fields the person has typed in since the last load
        self.resets: dict[str, int] = {}
        self.busy = False
        self.shown = False
        # About you
        self.profile: dict = {}
        self.pstatus: dict = {}
        self.preview: list[str] = []
        self.loaded = False
        self.load_failed = False
        self.lists: dict[str, list] = {"goals": [], "struggles": [], "people": []}
        self.lists_changed: set[str] = set()
        self.tone = self.detail = ""
        self.saved = False
        # Facts and review
        self.facts: list[dict] = []
        self.facts_state = "loading"            # loading | ready | failed
        self.filters = {"facts": "active", "review": "proposed"}
        self.query = ""
        self.memory: dict = {}
        self.storage: dict | None = None
        self.overview: dict | None = None
        self.mirror: dict | None = None
        self.mirror_busy = False
        self.mirror_error = ""
        self.backfill_sessions = 20
        self.backfill_note = ""
        self.details: dict[int, dict] = {}
        self.editing = 0
        self.list_token = 0
        # Habits
        self.habits = "loading"                 # loading | off | ready | failed
        self.enabled_by_launch: bool | None = None
        self.patterns: list[dict] = []
        self.today: list[dict] = []
        self.habit_token = 0
        self.working: set[str] = set()
        ctx.on_show(self._on_show)
        ctx.on_hide(self._on_hide)

    def act(self, action, *value) -> None:
        if action[0] == "draft":
            self.touched.add(action[1])
        super().act(action, *value)

    def _on_show(self) -> None:
        self.shown = True
        self.notice = ""
        self._load_tab()

    def _on_hide(self) -> None:
        self.shown = False

    def _load_tab(self) -> None:
        {"about": self.load_profile, "facts": self.load_facts, "review": self.load_facts,
         "habits": self.load_habits}[self.tab]()
        self.changed()

    def do_tab(self, tab: str) -> None:
        if tab in dict(TABS) and tab != self.tab:
            self.tab, self.asking, self.editing = tab, "", 0
            self._load_tab()

    def _bump(self, name: str) -> None:
        self.resets[name] = self.resets.get(name, 0) + 1

    def _fail(self, status: int, data: Any, line: str = "") -> None:
        self.notice = spec.problem(status, data) if not line else line

    # --- About you -----------------------------------------------------------------------

    def load_profile(self) -> None:
        def got(status: int, data: Any) -> None:
            if 200 <= status < 300 and isinstance(data, dict) and isinstance(data.get("profile"), dict):
                self.load_failed, self.notice = False, ""
                self._adopt(data)
            elif not self.loaded:
                self.load_failed = True
            else:
                self._fail(status, data)
            self.changed()

        self.ctx.api.get("/profile", None, got)

    def _adopt(self, envelope: dict, sent: dict | None = None) -> None:
        """Take the service's profile. A field the person is typing in keeps their text."""
        self.profile = envelope["profile"]
        self.pstatus = envelope.get("status") or {}
        self.preview = [str(line) for line in envelope.get("preview") or []]
        self.loaded = True
        for key, name in TEXT_FIELDS:
            if sent is not None and key in sent and self.draft(name) == sent[key]:
                self.touched.discard(name)
            if name not in self.touched:
                self._seed(name, str(self.profile.get(key) or ""))
        for key in self.lists:
            if sent is not None and key in sent and not self._pending_after(key, sent):
                self.lists_changed.discard(key)
            if key not in self.lists_changed:
                self.lists[key] = [dict(x) if isinstance(x, dict) else x for x in self.profile.get(key) or []]
        for key in ("tone", "detail"):
            if sent is not None and key in sent and getattr(self, key) == sent[key]:
                self.touched.discard(key)
            if key not in self.touched:
                setattr(self, key, str(self.profile.get(key) or ""))

    def _pending_after(self, key: str, sent: dict) -> bool:
        return self.lists[key] != sent[key]

    def _seed(self, name: str, value: str) -> None:
        if self.drafts.get(name, "") != value:
            self.drafts[name] = value
            self._bump(name)

    def _wanted(self) -> dict:
        """The profile as it would be saved now: the fields that differ from what the service has."""
        want: dict[str, Any] = {}
        for key, name in TEXT_FIELDS:
            if name in self.touched and self.draft(name).strip() != str(self.profile.get(key) or ""):
                want[key] = self.draft(name).strip()
        for key, draft, limit in (("goals", "p_goal", MAX_GOALS), ("struggles", "p_struggle", MAX_STRUGGLES)):
            items = list(self.lists[key])
            extra = self.draft(draft).strip()
            if extra and extra not in items and len(items) < limit:
                items.append(extra)
            if items != list(self.profile.get(key) or []):
                want[key] = items
        people = self.lists["people"] + self._pending_person()
        if people != list(self.profile.get("people") or []):
            want["people"] = people
        for key in ("tone", "detail"):
            if getattr(self, key) != self.profile.get(key):
                want[key] = getattr(self, key)
        return want

    def _pending_person(self) -> list[dict]:
        name = self.draft("p_pname").strip()
        if not name or len(self.lists["people"]) >= MAX_PEOPLE:
            return []
        if any(p["name"].casefold() == name.casefold() for p in self.lists["people"]):
            return []
        return [{"name": name, "relation": self.draft("p_prel").strip(), "note": self.draft("p_pnote").strip()}]

    def do_save(self) -> None:
        want = self._wanted()
        if not self.loaded or self.busy or not want:
            return
        self.busy, self.saved = True, False

        def done(status: int, data: Any) -> None:
            self.busy = False
            if 200 <= status < 300 and isinstance(data, dict) and isinstance(data.get("profile"), dict):
                self.notice, self.saved = "", True
                for key, names in (("goals", ("p_goal",)), ("struggles", ("p_struggle",)),
                                   ("people", ("p_pname", "p_prel", "p_pnote"))):
                    if key in want:
                        [self._clear_draft(name) for name in names]
                self.lists_changed.difference_update(want)
                self._adopt(data, want)
            else:
                self._fail(status, data, SAVE_FAILED if status in (0, 502, 503, 504) else "")
            self.changed()

        self.ctx.api.patch("/profile", want, done)
        self.changed()

    def _clear_draft(self, name: str) -> None:
        if self.drafts.pop(name, None) is not None:
            self._bump(name)
        self.touched.discard(name)

    def do_add(self, key: str) -> None:
        draft, limit = {"goals": ("p_goal", MAX_GOALS), "struggles": ("p_struggle", MAX_STRUGGLES)}.get(
            key, ("", 0))
        if key == "people":
            person = self._pending_person()
            if person:
                self.lists["people"].append(person[0])
                self.lists_changed.add("people")
                for name in ("p_pname", "p_prel", "p_pnote"):
                    self._clear_draft(name)
        elif draft:
            text = self.draft(draft).strip()
            if text and text not in self.lists[key] and len(self.lists[key]) < limit:
                self.lists[key].append(text)
                self.lists_changed.add(key)
            self._clear_draft(draft)
        self.changed()

    def do_remove(self, key: str, index: int) -> None:
        if key in self.lists and 0 <= index < len(self.lists[key]):
            del self.lists[key][index]
            self.lists_changed.add(key)
            self.changed()

    def do_tone(self, value: str) -> None:
        self._choose("tone", value, TONES)

    def do_detail(self, value: str) -> None:
        self._choose("detail", value, DETAILS)

    def _choose(self, key: str, value: str, options) -> None:
        if value in dict(options):
            setattr(self, key, value)
            self.touched.add(key)
            self.changed()

    def do_erase_profile(self) -> None:
        self.asking = ""

        def done(status: int, data: Any) -> None:
            self.busy = False
            if 200 <= status < 300 and isinstance(data, dict) and isinstance(data.get("profile"), dict):
                self.touched.clear()
                self.lists_changed.clear()
                for name in ("p_goal", "p_struggle", "p_pname", "p_prel", "p_pnote"):
                    self._clear_draft(name)
                self.saved, self.notice = False, ""
                self._adopt(data)
            else:
                self._fail(status, data, "That didn't erase. Try again.")
            self.changed()

        self.busy = True
        self.ctx.api.delete("/profile", {}, done)

    def _where_it_lives(self) -> str:
        if self.pstatus.get("local_only", True):
            nodes = [str(n) for n in self.pstatus.get("tailnet_nodes") or []]
            if not nodes:
                return "Stays on this computer"
            names = nodes[0] if len(nodes) == 1 else ", ".join(nodes[:-1]) + " and " + nodes[-1]
            return f"Stays on this computer and your {names} on your private network"
        sent = self.pstatus.get("sent_to")
        return f"Sent with your questions to {sent}" if sent else "Sent with your questions to your cloud model"

    # --- Facts and review ---------------------------------------------------------------------

    @property
    def scope(self) -> str:
        return "review" if self.tab == "review" else "facts"

    def load_facts(self, then=None) -> None:
        self.list_token += 1
        token, scope = self.list_token, self.scope
        status, query = self.filters[scope], self.query
        from urllib.parse import urlencode
        path = "/memory/facts?" + urlencode({"status": status, "query": query})

        def got_facts(code: int, data: Any) -> None:
            if token != self.list_token:
                return                      # the person asked for something else since
            if 200 <= code < 300 and isinstance(data, dict):
                self.facts = [f for f in data.get("facts") or [] if isinstance(f, dict) and "id" in f]
                self.facts_state, self.notice = "ready", ""
                if self.editing and not any(f["id"] == self.editing for f in self.facts):
                    self.editing = 0
            else:
                self.facts_state = "failed"
            self.changed()

        def got_status(code: int, data: Any) -> None:
            if 200 <= code < 300 and isinstance(data, dict):
                self.memory = data
                self.changed()

        def got_storage(code: int, data: Any) -> None:
            if 200 <= code < 300 and isinstance(data, dict):
                self.storage = data
                self.changed()

        def got_overview(code: int, data: Any) -> None:
            if token == self.list_token and 200 <= code < 300 and isinstance(data, dict):
                self.overview = data
                if isinstance(data.get("storage"), dict) and self.storage is None:
                    self.storage = data["storage"]
                self.changed()

        def got_mirror(code: int, data: Any) -> None:
            if 200 <= code < 300 and isinstance(data, dict) and "enabled" in data:
                self.mirror = data
                self.mirror_error = ""
                self.changed()

        self.ctx.api.get("/memory/status", None, got_status)
        self.ctx.api.get("/memory/storage", None, got_storage)
        if scope == "facts":
            self.ctx.api.get("/memory/overview?limit=50", None, got_overview)
            self.ctx.api.get("/memory/mirror", None, got_mirror)
        self.ctx.api.get(path, None, got_facts)

    def do_filter(self, value: str) -> None:
        if value in dict(FACT_FILTERS[self.scope]):
            self.filters[self.scope] = value
            self.facts, self.facts_state, self.editing = [], "loading", 0
            self.load_facts()
            self.changed()

    def do_search(self) -> None:
        self.query = self.draft("f_search").strip()
        self.facts_state = "loading"
        self.load_facts()
        self.changed()

    def _mutate(self, method: str, path: str, body: dict | None, then=None) -> None:
        if self.busy:
            return
        self.busy = True

        def done(status: int, data: Any) -> None:
            self.busy = False
            if 200 <= status < 300 and isinstance(data, dict) and data.get("ok", True):
                self.notice = ""
                if then:
                    then()
                self.load_facts()
            elif 200 <= status < 300:
                self.notice = "That memory isn't there any more. It has been refreshed."
                self.load_facts()
            else:
                self._fail(status, data)
            self.changed()

        getattr(self.ctx.api, method)(path, body, done)
        self.changed()

    def do_pin(self, fid: int, pinned: bool) -> None:
        self._mutate("post", f"/memory/facts/{fid}/pin", {"pinned": pinned})

    def do_forget(self, fid: int) -> None:
        self.asking = ""
        self.details.pop(fid, None)
        self._mutate("delete", f"/memory/facts/{fid}", {})

    def do_keep(self, fid: int) -> None:
        self._mutate("post", f"/memory/facts/{fid}/review", {"decision": "confirm"})

    def do_later(self, fid: int) -> None:
        self._mutate("post", f"/memory/facts/{fid}/review", {"decision": "later"})

    def do_edit(self, fid: int) -> None:
        fact = next((f for f in self.facts if f["id"] == fid), None)
        if fact:
            self.editing = fid
            self.drafts["f_edit"] = str(fact.get("text") or "")
            self.touched.add("f_edit")
            self._bump("f_edit")
            self.changed()

    def do_cancel_edit(self) -> None:
        self.editing = 0
        self.drafts.pop("f_edit", None)
        self.changed()

    def do_save_edit(self) -> None:
        text = self.draft("f_edit").strip()
        fact = next((f for f in self.facts if f["id"] == self.editing), None)
        if not text or not fact or text == fact.get("text"):
            return
        fid = self.editing
        self._mutate("post", f"/memory/facts/{fid}/review", {"decision": "edit", "text": text},
                     then=self.do_cancel_edit)

    def do_details(self, fid: int) -> None:
        if fid in self.details:
            del self.details[fid]
            self.changed()
            return

        def got(status: int, data: Any) -> None:
            if 200 <= status < 300 and isinstance(data, dict) and isinstance(data.get("fact"), dict):
                self.details[fid] = data["fact"]
            else:
                self._fail(status, data)
            self.changed()

        self.ctx.api.get(f"/memory/facts/{fid}", None, got)

    def do_capture(self, on: bool) -> None:
        def got(status: int, data: Any) -> None:
            if 200 <= status < 300 and isinstance(data, dict):
                self.memory, self.notice = data, ""
            else:
                self._fail(status, data)
            self.changed()

        self.ctx.api.post("/memory/capture", {"enabled": bool(on)}, got)

    # --- Markdown mirror ----------------------------------------------------------------------

    def _mirror_put(self, body: dict, *, on_conflict_vault: bool = False) -> None:
        if self.mirror_busy:
            return
        self.mirror_busy, self.mirror_error = True, ""

        def done(code: int, data: Any) -> None:
            self.mirror_busy = False
            if 200 <= code < 300 and isinstance(data, dict) and "enabled" in data:
                self.mirror, self.mirror_error = data, ""
            elif code == 409 and on_conflict_vault:
                self._reload_mirror(ask_plaintext=True)
            else:
                self.mirror_error = _linux_words(spec.problem(code, data))
            self.changed()

        self.ctx.api.put("/memory/mirror", body, done)
        self.changed()

    def _reload_mirror(self, *, ask_plaintext: bool = False) -> None:
        def got(code: int, data: Any) -> None:
            if 200 <= code < 300 and isinstance(data, dict) and "enabled" in data:
                self.mirror = data
                if ask_plaintext and data.get("vault"):
                    self.mirror_error = ""
                    self.asking = "mirror_plaintext"
            self.changed()

        self.ctx.api.get("/memory/mirror", None, got)

    def do_mirror_toggle(self, on: bool) -> None:
        if self.mirror is None or self.mirror_busy:
            return
        if on:
            if self.mirror.get("vault"):
                self.asking = "mirror_plaintext"
                self.changed()
                return
            self._mirror_put({"enabled": True}, on_conflict_vault=True)
        else:
            self.asking = "mirror_off"
            self.changed()

    def do_mirror_enable_plaintext(self) -> None:
        self.asking = ""
        self._mirror_put({"enabled": True, "acknowledge_plaintext": True})

    def do_mirror_disable(self, remove_files: bool) -> None:
        self.asking = ""
        body: dict[str, Any] = {"enabled": False}
        if remove_files:
            body["remove_files"] = True
        self._mirror_put(body)

    def do_mirror_two_way(self, on: bool) -> None:
        self._mirror_put({"two_way": bool(on)})

    def do_mirror_folder(self) -> None:
        if self.mirror_busy:
            return

        def picked(path: str | None) -> None:
            if path:
                self._mirror_put({"folder": path})

        self.ctx.choose_folder("Choose where Harbor mirrors your memory as Markdown files", picked)

    def do_mirror_sync(self) -> None:
        if self.mirror_busy:
            return
        self.mirror_busy, self.mirror_error = True, ""

        def done(code: int, data: Any) -> None:
            self.mirror_busy = False
            if 200 <= code < 300 and isinstance(data, dict):
                if isinstance(data.get("status"), dict):
                    self.mirror = data["status"]
                else:
                    self._reload_mirror()
                if data.get("ok") is False and data.get("error"):
                    self.mirror_error = _linux_words(str(data["error"]))
                else:
                    self.mirror_error = ""
            else:
                self.mirror_error = _linux_words(spec.problem(code, data))
            self.changed()

        self.ctx.api.post("/memory/mirror/sync", {}, done)
        self.changed()

    # --- Backfill & queue retry ---------------------------------------------------------------

    def do_backfill_sessions(self, count: int) -> None:
        self.backfill_sessions = max(BACKFILL_MIN, min(BACKFILL_MAX, int(count)))
        self.changed()

    def do_backfill_start(self) -> None:
        if self.busy:
            return
        self.busy, self.backfill_note = True, ""

        def done(code: int, data: Any) -> None:
            self.busy = False
            if 200 <= code < 300 and isinstance(data, dict):
                self.memory, self.notice = data, ""
                queued = int(data.get("queued") or 0)
                self.backfill_note = (
                    f"Queued {queued} turn{'' if queued == 1 else 's'} from older conversations for review."
                    if queued else "No unindexed turns were found in those conversations.")
            else:
                self._fail(code, data)
            self.changed()

        self.ctx.api.post("/memory/backfill", {"sessions": self.backfill_sessions}, done)
        self.changed()

    def do_backfill_cancel(self) -> None:
        if self.busy:
            return
        self.busy, self.backfill_note = True, ""

        def done(code: int, data: Any) -> None:
            self.busy = False
            if 200 <= code < 300 and isinstance(data, dict):
                self.memory, self.notice = data, ""
                cancelled = int(data.get("cancelled") or 0)
                self.backfill_note = (
                    f"Cancelled {cancelled} pending backfill turn{'' if cancelled == 1 else 's'}."
                    if cancelled else "No pending backfill turns to cancel.")
            else:
                self._fail(code, data)
            self.changed()

        self.ctx.api.post("/memory/backfill/cancel", {}, done)
        self.changed()

    def do_memory_retry(self) -> None:
        if self.busy:
            return
        self.busy, self.backfill_note = True, ""

        def done(code: int, data: Any) -> None:
            self.busy = False
            if 200 <= code < 300 and isinstance(data, dict):
                self.memory, self.notice = data, ""
                retried = int(data.get("retried") or 0)
                self.backfill_note = f"Retried {retried} failed job{'' if retried == 1 else 's'}."
            else:
                self._fail(code, data)
            self.changed()

        self.ctx.api.post("/memory/retry", {}, done)
        self.changed()

    # --- Habits --------------------------------------------------------------------------------

    def load_habits(self) -> None:
        self.habit_token += 1
        token = self.habit_token

        def got_settings(status: int, data: Any) -> None:
            if token != self.habit_token:
                return
            if not (200 <= status < 300 and isinstance(data, dict)):
                self.habits = "failed"
            elif not data.get("enabled", True):
                self.habits, self.patterns, self.today = "off", [], []
                self.enabled_by_launch = data.get("env_override")
            else:
                self.enabled_by_launch = data.get("env_override")
                self.ctx.api.get("/behavior/patterns", None, got_patterns)
                self.ctx.api.get("/behavior/predict?day=today", None, got_today)
            self.changed()

        def got_patterns(status: int, data: Any) -> None:
            if token != self.habit_token:
                return
            if 200 <= status < 300 and isinstance(data, dict):
                self.patterns = [p for p in data.get("patterns") or [] if isinstance(p, dict) and p.get("id")]
                self.habits = "ready"
            elif status == 409:
                self.habits, self.patterns = "off", []
            else:
                self.habits = "failed"
            self.changed()

        def got_today(status: int, data: Any) -> None:
            if token == self.habit_token and 200 <= status < 300 and isinstance(data, dict):
                now = time.time()
                self.today = sorted((p for p in data.get("predictions") or []
                                     if isinstance(p, dict) and {"kind", "subject", "ts"} <= set(p)
                                     and (p["ts"] >= now or p["kind"] == "contact")), key=lambda p: p["ts"])
                self.changed()

        self.ctx.api.get("/behavior/settings", None, got_settings)

    def do_learning(self, on: bool) -> None:
        if "learning" in self.working:
            return
        self.working.add("learning")

        def finished(status: int, data: Any) -> None:
            self.working.discard("learning")
            if 200 <= status < 300 and isinstance(data, dict):
                self.notice = ""
                self.load_habits()
            else:
                self._fail(status, data)
            self.changed()

        def checked(status: int, data: Any) -> None:
            epoch = data.get("control_epoch") if isinstance(data, dict) else None
            if 200 <= status < 300 and epoch:
                self.ctx.api.put("/behavior/settings", {"enabled": True, "control_epoch": epoch}, finished)
            else:
                finished(status or 0, data)

        if on:
            self.ctx.api.post("/behavior/settings/check", {}, checked)
        else:
            self.ctx.api.put("/behavior/settings", {"enabled": False}, finished)
        self.changed()

    def do_pattern(self, pid: str, status: str) -> None:
        if pid in self.working:
            return
        self.working.add(pid)

        def done(code: int, data: Any) -> None:
            self.working.discard(pid)
            if 200 <= code < 300 and isinstance(data, dict):
                self.notice = ""
                self.load_habits()
            else:
                self._fail(code, data, "Couldn't update that. Try again.")
            self.changed()

        self.ctx.api.post(f"/behavior/patterns/{pid}", {"status": status}, done)
        self.changed()

    def do_forget_habits(self) -> None:
        self.asking = ""
        self.working.add("forget")

        def done(status: int, data: Any) -> None:
            self.working.discard("forget")
            if 200 <= status < 300 and isinstance(data, dict):
                self.notice = FORGET_HABITS if data.get("ok", True) else (
                    "Some files couldn't be deleted. Harbor will try again later.")
                self.load_habits()
            else:
                self._fail(status, data, "That didn't forget. Try again.")
            self.changed()

        # The service wants a JSON body with confirm set, not a query.
        self.ctx.api.delete("/behavior/data", {"confirm": True}, done)
        self.changed()

    # --- the view ------------------------------------------------------------------------------

    def view(self) -> spec.View:
        review = self.memory.get("unreviewed") or 0
        tabs = tuple((k, f"{v} ({review})" if k == "review" and review else v) for k, v in TABS)
        top = (spec.Tabs(tabs, self.tab, ("tab",)),)
        make = {"about": self._about, "facts": self._facts, "review": self._facts, "habits": self._habits}
        body = make[self.tab]()
        note = (spec.Note(self.notice, "warn"),) if self.notice else ()
        return spec.View(body=(*body, *note), top=top)

    def _field(self, name: str, label: str, placeholder: str = "", **more) -> spec.Field:
        return spec.Field(name, label, placeholder, reset=self.resets.get(name, 0), **more)

    def _about(self) -> tuple:
        if self.load_failed and not self.loaded:
            return (spec.Empty("Can't show your answers", PROFILE_OFFLINE,
                               (spec.Button("Try again", ("tab_reload",)),)),)
        if not self.loaded:
            return (spec.Spinner("Loading your answers"),)
        body: list[Any] = [spec.Text("What you told Harbor about yourself, and how it uses it. Change anything, "
                                     "or erase it all.", tone="muted"),
                           spec.Text(self._where_it_lives(), "footnote", "muted")]
        if self.pstatus.get("stale") and self.pstatus.get("days_since_update") is not None:
            body.append(spec.Note(f"It's been {self.pstatus['days_since_update']} days since you changed this. "
                                  "Still true?", "warn"))
        if self.pstatus.get("has_content") and self.preview:
            body.append(spec.Group("What Harbor does with this",
                                   (spec.Card(tuple(spec.Note(line, "plain") for line in self.preview)),)))
        body += [
            spec.Group("What to call you", (self._field("p_name", "Name", "Your first name, or a nickname"),)),
            spec.Group("Who you are, in your own words", (self._field(
                "p_about", "About you", "A student finishing a thesis. A founder with two kids.",
                multiline=True),)),
            self._list("goals", "What you're working toward", "Up to five. One is kept in view each morning.",
                       "p_goal", "Add a goal in your own words"),
            self._list("struggles", "What tends to get in your way",
                       "When a day shows the pattern, your brief mentions it once, gently.",
                       "p_struggle", "Add one in your own words"),
            self._people(),
            spec.Group("How you like to be talked to", (
                spec.Chips("Tone", TONES, self.tone, ("tone",)),
                spec.Chips("Length", DETAILS, self.detail, ("detail",)))),
            spec.Group("What Harbor should be careful about", (self._field(
                "p_boundaries", "Be careful about", "Please don't bring up… / Never… / On a bad day, just…",
                multiline=True),)),
            spec.Group("Anything else", (self._field("p_notes", "Anything else", "Anything at all",
                                                     multiline=True),)),
            self._about_actions(),
        ]
        return tuple(body)

    def _list(self, key: str, title: str, detail: str, draft: str, placeholder: str) -> spec.Group:
        rows = tuple(spec.Row(item, controls=(spec.Button(f"Remove {item}", ("remove", key, i), style="icon",
                                                          icon="close"),), key=f"{key}-{i}")
                     for i, item in enumerate(self.lists[key]))
        limit = MAX_GOALS if key == "goals" else MAX_STRUGGLES
        add = ()
        if len(self.lists[key]) < limit:
            add = (spec.Controls((self._field(draft, title, placeholder, submit=("add", key), wide=True),
                                  spec.Button("Add", ("add", key)))),)
        return spec.Group(title, (spec.Note(detail), *((spec.Card(rows, key=key),) if rows else ()), *add))

    def _people(self) -> spec.Group:
        rows = tuple(spec.Row(p["name"], " · ".join(x for x in (p.get("relation"), p.get("note")) if x),
                              controls=(spec.Button(f"Remove {p['name']}", ("remove", "people", i),
                                                    style="icon", icon="close"),), key=f"person-{i}")
                     for i, p in enumerate(self.lists["people"]))
        add = ()
        if len(self.lists["people"]) < MAX_PEOPLE:
            def box(name: str, label: str, hint: str) -> spec.Field:
                return self._field(name, label, hint, submit=("add", "people"), wide=True)
            add = (spec.Controls((box("p_pname", "Name", "Name"),
                                  box("p_prel", "Who they are to you", "Who they are to you"))),
                   spec.Controls((box("p_pnote", "A note", "A note, if it helps"),
                                  spec.Button("Add", ("add", "people")))))
        return spec.Group("People who matter to you", (
            spec.Note("When they show up in your day, your morning brief points it out. This never changes what "
                      "Harbor alerts you about."), *((spec.Card(rows, key="people"),) if rows else ()), *add))

    def _about_actions(self) -> spec.Card:
        rows: list[Any] = [spec.Controls((
            spec.Button("Save changes", ("save",), style="primary",
                        enabled=not self.busy and bool(self._wanted())),
            spec.Button("Erase everything", ("ask", "erase_profile"),
                        enabled=not self.busy and bool(self.pstatus.get("has_content"))))),
            ]
        if self.asking == "erase_profile":
            rows.append(spec.Confirm(
                "Erase everything Harbor knows about you from these questions?",
                "Your brief and replies go back to knowing only what your sources show. Facts and habits are "
                "not touched.", spec.Button("Erase", ("erase_profile",), style="danger"),
                spec.Button("Keep", ("never_mind",))))
        if self.saved and not self.notice:
            rows.append(spec.Note("Saved. In effect for your next reply and brief."))
        return spec.Card(tuple(rows))

    def do_tab_reload(self) -> None:
        self._load_tab()

    # facts

    def _storage_card(self) -> list[Any]:
        if not self.storage:
            return []
        line = _linux_words(str(self.storage.get("line") or "Stored locally on this computer"))
        detail = "Encrypted at rest in HarborVault." if self.storage.get("vault") else ""
        return [spec.Card((spec.Row(line, detail, "good" if not self.storage.get("cloud") else "muted",
                                    key="memory-storage"),), key="memory-storage")]

    def _mirror_group(self) -> list[Any]:
        m = self.mirror
        if m is None:
            return []
        enabled = bool(m.get("enabled"))
        folder = str(m.get("folder") or m.get("default_folder") or "")
        rows: list[Any] = [
            spec.Row(
                "Mirror memory to Markdown folder",
                "Keeps a readable copy of what Harbor knows about you as Markdown files.",
                controls=(spec.Switch("Mirror memory to Markdown folder", enabled, ("mirror_toggle",),
                                      enabled=not self.mirror_busy),),
                key="mirror-enabled"),
        ]
        if m.get("vault") and m.get("warning"):
            rows.append(spec.Note(_linux_words(str(m["warning"])), "bad"))
        if self.asking == "mirror_plaintext":
            rows.append(spec.Confirm(
                "Mirror memory as plain text?",
                _linux_words(str(m.get("warning") or "HarborVault is on, but this mirror writes your memories as plain text outside the encrypted vault.")),
                spec.Button("Mirror as plain text", ("mirror_enable_plaintext",), style="danger"),
                spec.Button("Cancel", ("never_mind",))))
        elif self.asking == "mirror_off":
            rows.append(spec.Confirm(
                "Turn off the Markdown mirror?",
                f"The files in {_abbreviate_home(folder)} still hold your memories as plain text. Harbor stops "
                "updating them when the mirror is off, so memories you forget later stay in them.",
                spec.Button("Turn off and delete files", ("mirror_disable", True), style="danger"),
                spec.Button("Cancel", ("never_mind",))))
            rows.append(spec.Controls((
                spec.Button("Turn off, keep files", ("mirror_disable", False), enabled=not self.mirror_busy),)))
        folder_controls: list[Any] = [spec.Button("Choose…", ("mirror_folder",), enabled=not self.mirror_busy)]
        if enabled:
            folder_controls.append(
                spec.Spinner("Syncing…") if self.mirror_busy
                else spec.Button("Sync now", ("mirror_sync",), enabled=not self.mirror_busy))
        rows.append(spec.Row("Folder", _abbreviate_home(folder) or "No folder chosen",
                             controls=tuple(folder_controls), key="mirror-folder"))
        rows.append(spec.Row(
            "Two-way sync",
            "Editing a line corrects the memory; deleting a line forgets it.",
            controls=(spec.Switch("Two-way sync", bool(m.get("two_way")), ("mirror_two_way",),
                                  enabled=enabled and not self.mirror_busy, amber=True),),
            key="mirror-two-way"))
        if enabled:
            sync_line = mirror_sync_line(m)
            if sync_line:
                rows.append(spec.Note(sync_line, "bad" if m.get("error") else "muted"))
        rows.append(spec.Note(MIRROR_NOTE))
        if self.mirror_error:
            rows.append(spec.Note(self.mirror_error, "bad"))
        return [spec.Group("Markdown mirror", (spec.Card(tuple(rows), key="memory-mirror"),), key="memory-mirror")]

    def _backfill_block(self) -> list[Any]:
        jobs = self.memory.get("jobs") if isinstance(self.memory.get("jobs"), dict) else {}
        queued = int(jobs.get("queued") or 0)
        failed = int(jobs.get("failed") or 0)
        worker = str(self.memory.get("worker") or "")
        less = ("backfill_sessions", max(BACKFILL_MIN, self.backfill_sessions - BACKFILL_STEP)) \
            if self.backfill_sessions > BACKFILL_MIN else None
        more = ("backfill_sessions", min(BACKFILL_MAX, self.backfill_sessions + BACKFILL_STEP)) \
            if self.backfill_sessions < BACKFILL_MAX else None
        rows: list[Any] = [
            spec.Note("Historical statements become review candidates, never automatic facts. Old chats may "
                      "contain tests or outdated information. At most 2,000 user turns are queued per run."),
            spec.Row("Conversations to scan", f"Latest {self.backfill_sessions} conversations",
                     controls=(spec.Stepper("Conversations to scan", f"{self.backfill_sessions}", less, more),),
                     key="backfill-sessions"),
        ]
        if worker or queued or failed:
            parts = []
            if worker:
                parts.append(f"Worker: {worker}")
            if queued or failed:
                parts.append(f"Queued: {queued} · Failed: {failed}")
            rows.append(spec.Note(" · ".join(parts)))
        buttons: list[Any] = [
            spec.Button("Index older conversations", ("backfill_start",), style="primary", enabled=not self.busy),
            spec.Button("Cancel pending", ("backfill_cancel",), enabled=not self.busy),
        ]
        if failed > 0:
            buttons.append(spec.Button("Retry failed", ("memory_retry",), enabled=not self.busy))
        rows.append(spec.Controls(tuple(buttons)))
        if self.backfill_note:
            rows.append(spec.Note(self.backfill_note, "plain"))
        rows.append(spec.Note("Capture must be enabled and the agent model already loaded for queued work to run."))
        return [spec.More("Index older conversations", "memory_backfill" in self.open, ("more", "memory_backfill"),
                          (spec.Card(tuple(rows), key="memory-backfill"),))]

    def _facts(self) -> tuple:
        scope = self.scope
        count, waiting = self.memory.get("count"), self.memory.get("proposals")
        jobs = self.memory.get("jobs") if isinstance(self.memory.get("jobs"), dict) else {}
        queued, failed = int(jobs.get("queued") or 0), int(jobs.get("failed") or 0)
        body: list[Any] = [
            *self._storage_card(),
            spec.Card((spec.Row("Remember new things I say", controls=(spec.Switch(
                "Remember new things I say", bool(self.memory.get("capture_enabled", False)), ("capture",),
                enabled=bool(self.memory)),)),)),
            spec.Chips("Show", FACT_FILTERS[scope], self.filters[scope], ("filter",)),
            spec.Controls((self._field("f_search", "Search what Harbor remembers", "Search", submit=("search",),
                                       wide=True), spec.Button("Search", ("search",)))),
        ]
        if count is not None:
            stats = f"{count} saved · {waiting or 0} waiting for review"
            worker = str(self.memory.get("worker") or "")
            if worker:
                stats += f" · {worker}"
            if queued > 0 or failed > 0:
                stats += f" · Queued: {queued} · Failed: {failed}"
            body.append(spec.Text(stats, "footnote", "muted"))
            if failed > 0:
                body.append(spec.Controls((spec.Button("Retry failed", ("memory_retry",), enabled=not self.busy),)))
        if scope == "facts":
            breakdown = memory_overview_summary(self.overview)
            if breakdown:
                body.append(spec.Text(breakdown, "footnote", "muted"))
        if self.facts_state == "loading" and not self.facts:
            body.append(spec.Spinner("Loading"))
        elif self.facts_state == "failed" and not self.facts:
            body.append(spec.Empty("Can't show this", "Harbor isn't answering. Give it a moment, then try again.",
                                   (spec.Button("Try again", ("tab_reload",)),)))
        elif not self.facts:
            body.append(spec.Empty(self._empty_line()))
        body += [self._fact_card(f) for f in self.facts]
        if scope == "review":
            body += self._backfill_block()
        if scope == "facts":
            body += self._mirror_group()
        body.append(spec.Text("Forgetting removes a memory and every correction of it.", "footnote", "muted"))
        return tuple(body)

    def _empty_line(self) -> str:
        if self.query:
            return "Nothing matches that."
        return {"active": "Nothing saved yet.", "superseded": "No corrections yet.",
                "proposed": "Nothing to review.", "deferred": "Nothing set aside."}[self.filters[self.scope]]

    def _fact_card(self, fact: dict) -> spec.Card:
        fid, status = fact["id"], fact.get("status", "active")
        rows: list[Any] = [spec.Text(str(fact.get("text") or ""), selectable=True)]
        meta = [CATEGORIES.get(fact.get("category"), "Fact"), ORIGINS.get(fact.get("origin"), "")]
        if fact.get("observed_at"):
            meta.append(when(fact["observed_at"]))
        rows.append(spec.Text(" · ".join(m for m in meta if m), "footnote", "muted"))
        if fact.get("explanation"):
            rows.append(spec.Note(str(fact["explanation"])))
        if self.editing == fid:
            rows += [self._field("f_edit", "Correct this memory", multiline=True, wide=True),
                     spec.Controls((spec.Button("Save correction", ("save_edit",), style="primary"),
                                    spec.Button("Cancel", ("cancel_edit",))))]
        buttons: list[Any] = [spec.Button("History" if status == "superseded" else "Details", ("details", fid))]
        if status == "active":
            pinned = bool(fact.get("pinned"))
            buttons.append(spec.Button("Unpin" if pinned else "Pin", ("pin", fid, not pinned)))
        if status in ("proposed", "deferred"):
            buttons.append(spec.Button("Keep", ("keep", fid), style="primary"))
            buttons.append(spec.Button("Later", ("later", fid)))
        if status != "superseded" and self.editing != fid:
            buttons.append(spec.Button("Edit", ("edit", fid)))
        buttons.append(spec.Button("Forget", ("ask", f"fact:{fid}")))
        rows.append(spec.Controls(tuple(_off(b) if self.busy else b for b in buttons)))
        if self.asking == f"fact:{fid}":
            rows.append(spec.Confirm("Forget this memory?", "Harbor will stop using it, along with every earlier "
                                     "version of it. The chat it came from stays in your history.",
                                     spec.Button("Forget", ("forget", fid), style="danger"),
                                     spec.Button("Keep", ("never_mind",))))
        if fid in self.details:
            rows += self._evidence(self.details[fid])
        return spec.Card(tuple(rows), key=f"fact-{fid}")

    def _evidence(self, fact: dict) -> list[Any]:
        rows: list[Any] = []
        for item in fact.get("evidence") or []:
            rows.append(spec.Text(f"{item.get('label') or 'Source'} · {when(item.get('observed_at') or 0)}",
                                  "footnote", "muted"))
            rows.append(spec.Text(str(item.get("quote") or ""), selectable=True))
        if not rows:
            rows.append(spec.Note("No source passage is kept for this one."))
        if fact.get("supersedes"):
            rows.append(spec.Note("This corrects something you said earlier."))
        if fact.get("superseded_by"):
            rows.append(spec.Note("You corrected this later."))
        return rows

    # habits

    def _habits(self) -> tuple:
        if self.habits == "loading":
            return (spec.Spinner("Loading what Harbor noticed"),)
        if self.habits == "failed":
            return (spec.Empty("Can't show this", "Harbor isn't answering. Give it a moment, then try again.",
                               (spec.Button("Try again", ("tab_reload",)),)),)
        on = self.habits == "ready"
        body: list[Any] = [spec.Card((spec.Row("Learn my routines", controls=(spec.Switch(
            "Learn my routines", on, ("learning",),
            enabled="learning" not in self.working and self.enabled_by_launch is None),)),))]
        if self.enabled_by_launch is not None:
            body.append(spec.Note("Harbor was started with this fixed, so it can't be changed here."))
        if not on:
            body.append(spec.Text("Turn this on and Harbor starts noticing your routines from how you use it. "
                                  "It keeps them on this computer. When a cloud model answers you, a short "
                                  "list of them can go with your question.", tone="muted"))
        else:
            body += self._pattern_blocks()
        body += self._forget_block()
        return tuple(body)

    def _pattern_blocks(self) -> list[Any]:
        active = [p for p in self.patterns if p.get("status") != "rejected"]
        rejected = [p for p in self.patterns if p.get("status") == "rejected"]
        active.sort(key=lambda p: (p.get("status") != "confirmed", -float(p.get("confidence") or 0)))
        blocks: list[Any] = []
        if not self.patterns:
            blocks.append(spec.Empty("Nothing noticed yet",
                                     "Routines appear here as Harbor sees them."))
        if self.today:
            blocks.append(spec.Group("Coming up today", (spec.Card(tuple(
                spec.Row(headline(p), (study.clock(datetime.fromtimestamp(p["ts"]), study.uses_24h())
                                       + (f" · {p['because']}" if p.get("because") else "")),
                         key=f"today-{i}") for i, p in enumerate(self.today))),)))
        known = {kind for _, _, kinds in SECTIONS for kind in kinds}
        for _, title, kinds in (*SECTIONS, ("other", "Other", None)):
            rows = [p for p in active if (p.get("kind") in kinds if kinds else p.get("kind") not in known)]
            if rows:
                blocks.append(spec.Group(title, (spec.Card(tuple(self._pattern_row(p) for p in rows)),)))
        if rejected:
            blocks.append(spec.More(f"Marked not true ({len(rejected)})", "rejected" in self.open,
                                    ("more", "rejected"),
                                    (spec.Card(tuple(self._pattern_row(p) for p in rejected)),)))
        return blocks

    def _pattern_row(self, pattern: dict) -> spec.Row:
        pid, status = pattern["id"], pattern.get("status", "active")
        free = pid not in self.working
        detail = " · ".join(x for x in (strength(float(pattern.get("confidence") or 0)), evidence(pattern)) if x)
        if status == "rejected":
            buttons = (spec.Button("Restore", ("pattern", pid, "active"), enabled=free),)
        else:
            buttons = ((spec.Button("That's right", ("pattern", pid, "confirmed"), enabled=free),)
                       if status != "confirmed" else ()) + (
                spec.Button("Not true", ("pattern", pid, "rejected"), enabled=free),)
            if status == "confirmed":
                detail += " · you confirmed it"
        return spec.Row(str(pattern.get("statement") or ""), detail, controls=buttons, under=True,
                        key=f"pattern-{pid}")

    def _forget_block(self) -> list[Any]:
        rows: list[Any] = [spec.Controls((spec.Button(
            "Forget everything Harbor learned", ("ask", "forget_habits"),
            enabled="forget" not in self.working),))]
        if self.asking == "forget_habits":
            rows.append(spec.Confirm(
                "Forget everything Harbor learned?",
                "Harbor deletes every routine and habit it noticed, and takes back reminders it added that you "
                "haven't touched. This can't be undone.",
                spec.Button("Forget everything", ("forget_habits",), style="danger"),
                spec.Button("Keep", ("never_mind",))))
        return [spec.Card(tuple(rows))]


def _off(button: spec.Button) -> spec.Button:
    return spec.Button(button.label, button.action, button.style, button.icon, False, button.hint)
