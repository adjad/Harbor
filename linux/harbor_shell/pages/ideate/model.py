"""What the Ideate page shows and does.

Ideate answers by polling: a turn is started with a POST, then `GET /ideate/ideas/<id>?after=<seq>`
is read about three times a second while it is being written (service/ideate/api.py has no stream).
Each idea the person opens gets a new `epoch`; an answer for an earlier one is dropped.
"""
from __future__ import annotations

import re
from typing import Any

from harbor_shell.pages.settings import spec

KINDS = ("brainstorm", "refine", "sketch", "write")
DEFAULT_KIND = "brainstorm"
PROMPT_LIMIT = 8000                 # service/ideate/config.py PROMPT_CHARS
KEEP = 12                           # messages kept on screen; the rest are counted
LONGEST_PROMPT = 600
POLL_SECONDS = 0.33
GIVE_UP_AFTER = 90                  # failed polls in a row: about thirty seconds
COPIED_SECONDS = 1.5
PAST_IDEAS = 8

TITLES = {"brainstorm": "Brainstorm", "refine": "Refine", "sketch": "Sketch", "write": "Write"}
SUBTITLES = {
    "brainstorm": "Name a topic or a problem. Ideate throws out a dozen different directions.",
    "refine": "Describe one idea. Ideate finds what's strong, what's shaky, and a sharper version.",
    "sketch": "Describe something to plan. Ideate sketches its rough shape: an outline, a flow or a layout.",
    "write": "Say what to draft. Ideate writes a first version and two other takes.",
}
STARTERS = {
    "brainstorm": ("Names for a plant shop", "A weekend project for two", "Ways to make mornings calmer"),
    "refine": ("A podcast about local history", "A study group app idea",
               "A gift for a friend who has everything"),
    "sketch": ("A birthday party plan", "A short film in five scenes", "A landing page for a bakery"),
    "write": ("The first line of a mystery", "A toast for my sister", "A tagline for a bike repair shop"),
}
PLACEHOLDERS = {
    "brainstorm": "What should we brainstorm?",
    "refine": "Describe the idea to sharpen…",
    "sketch": "What should we sketch out?",
    "write": "What should Ideate draft?",
}
FOLLOW_UPS = {
    "brainstorm": "Give me more ideas, different from the ones so far.",
    "refine": "Take the strongest idea so far and refine it.",
    "sketch": "Sketch out the strongest idea so far.",
    "write": "Write a first draft of the strongest idea so far.",
}
FOLLOW_LABELS = {"brainstorm": "More ideas", "refine": "Refine it", "sketch": "Sketch it", "write": "Draft it"}

TOO_LONG = "That's too long for Ideate: 8,000 characters at most."
GONE_LINE = "That idea isn't on this computer any more. Start a new one."
LOST_LINE = "Harbor lost touch with Ideate. Your conversation is kept; try again when it's back."
NOT_READY = "Ideate can't answer on this computer yet."
RETRY_TEXT = "Please try that again."
PROMPT, REPLY = "ideate_prompt", "ideate_reply"


def short_model_name(model_id: str) -> str:
    """"gemma-4-E4B-it-oQ4e-mtp" reads "Gemma 4 E4B": the family and size, without build tags."""
    tags = {"it", "mtp", "instruct", "mlx", "gguf", "chat"}
    words: list[str] = []
    for part in re.split(r"[-_]", model_id.split("/")[-1]):
        low = part.lower()
        if not part or low in tags or re.match(r"^(o?q\d.*|\d+bit|bf16|fp\d+|int\d+)$", low):
            continue
        words.append(part if len(part) <= 2 or any(c.isdigit() for c in part) else part[:1].upper() + part[1:])
        if len(words) == 3:
            break
    return " ".join(words)


def idea_status(raw: Any) -> str:
    raw = str(raw or "").lower()
    if raw in ("starting", "waiting"):
        return "running"
    return raw if raw in ("idle", "running", "done", "failed", "cancelled") else "idle"


def messages_from(events: dict[int, dict], draft: str, note: str) -> tuple[list[dict], int]:
    """What the page shows, oldest first, and how many earlier ones are left out."""
    out: list[dict] = []
    for seq in sorted(events):
        event = events[seq]
        kind, text = event["kind"], event["text"].strip()
        if kind == "user" and text:
            shown = text if len(text) <= LONGEST_PROMPT else text[:LONGEST_PROMPT - 1] + "…"
            out.append({"seq": seq, "role": "me", "text": shown, "mode": event["mode"]})
        elif kind == "text" and text:
            out.append({"seq": seq, "role": "harbor", "text": text})
        elif kind == "stopped":
            out.append({"seq": seq, "role": "note", "text": "Stopped.", "bad": False})
        elif kind == "error":
            out.append({"seq": seq, "role": "note", "text": text or "Something went wrong.", "bad": True})
    if draft.strip():
        out.append({"seq": -1, "role": "harbor", "text": draft})
    if note.strip():
        out.append({"seq": -2, "role": "note", "text": note.strip(), "bad": True})
    extra = max(0, len(out) - KEEP)
    return out[extra:], extra


class IdeateModel(spec.Model):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.kind = self._starting_kind()
        self.known = False                      # the service has answered /ideate/status once
        self.available, self.reason = False, ""
        self.model_id, self.on_device = "", True
        self.ideas: list[dict] = []
        self.current: dict | None = None        # {id, name, kind}
        self.status = "idle"
        self.events: dict[int, dict] = {}
        self.draft_text, self.thinking = "", False
        self.lost = ""                          # the page's own line for a turn it lost
        self.last_seq = 0
        self.failures = 0
        self.epoch = 0                          # raised whenever the open idea changes
        self.resets = {PROMPT: 0, REPLY: 0}
        self.copied = 0
        self.checking = False
        self.shown = False
        self._timer = None
        self._copy_timer = None
        self._waiting: int | None = None        # the epoch of a poll in flight
        ctx.on_show(self._on_show)
        ctx.on_hide(self._on_hide)

    # --- showing and hiding ---------------------------------------------------------------

    def _on_show(self) -> None:
        self.shown = True
        self.refresh()
        text = self.ctx.args.get("prompt") or self.ctx.args.get("text")
        if isinstance(text, str) and text.strip():
            self.open_with(text, self.ctx.args.get("kind"))

    def _on_hide(self) -> None:
        self.shown = False
        self._stop_timer()
        self._copy_timer, self.copied = None, 0

    def _stop_timer(self) -> None:
        if self._timer:
            self._timer()
            self._timer = None

    def _starting_kind(self) -> str:
        saved = self.ctx.setting("harbor.ideate.kind")
        return saved if saved in KINDS else DEFAULT_KIND

    @property
    def active(self) -> bool:
        return self.status == "running"

    # --- the service ---------------------------------------------------------------------

    def refresh(self, finished=None) -> None:
        def got_status(status: int, data: Any) -> None:
            if 200 <= status < 300 and isinstance(data, dict):
                self.known, self.notice = True, ""
                self.available = bool(data.get("available"))
                self.reason = str(data.get("reason") or "")
                self.model_id = str(data.get("model") or "")
                self.on_device = bool(data.get("on_device", True))
            elif not self.known:
                self.notice = spec.problem(status, data)
            if finished:
                finished()
            self.changed()

        def got_ideas(status: int, data: Any) -> None:
            if 200 <= status < 300 and isinstance(data, dict):
                rows = [row for row in data.get("ideas") or [] if isinstance(row, dict) and row.get("id")]
                self.ideas = sorted(rows, key=lambda row: row.get("updated_at") or 0, reverse=True)
                self.changed()

        self.ctx.api.get("/ideate/status", None, got_status)
        self.ctx.api.get("/ideate/ideas", None, got_ideas)
        if self.current:
            self._poll()

    def _poll(self) -> None:
        if not self.current or self._waiting == self.epoch:
            return
        epoch, idea_id = self.epoch, self.current["id"]
        self._waiting = epoch

        def got(status: int, data: Any) -> None:
            if self._waiting == epoch:
                self._waiting = None
            if epoch != self.epoch:
                return                      # the person went to another idea meanwhile
            if 200 <= status < 300 and isinstance(data, dict):
                self.failures, self.notice, self.lost = 0, "", ""
                self._apply(data)
            elif self.active:
                self._poll_failed(status, data)
            self.changed()
            self._schedule()

        self.ctx.api.get(f"/ideate/ideas/{idea_id}?after={self.last_seq}", None, got)

    def _poll_failed(self, status: int, data: Any) -> None:
        self.failures += 1
        line = GONE_LINE if status == 404 else LOST_LINE if self.failures >= GIVE_UP_AFTER else ""
        if line:
            self.failures, self.status, self.lost = 0, "failed", line
            self.draft_text, self.thinking, self.notice = "", False, ""
        else:
            self.notice = spec.problem(status, data)

    def _schedule(self) -> None:
        if self.shown and self.active and self.current and self._timer is None:
            self._timer = self.ctx.after(POLL_SECONDS, self._tick)

    def _tick(self) -> None:
        self._timer = None
        if self.shown and self.active:
            self._poll()

    def _apply(self, data: dict) -> None:
        self.status = idea_status(data.get("status"))
        name = data.get("name")
        if self.current and isinstance(name, str) and name:
            self.current["name"] = name
        for raw in data.get("events") or []:
            event = _event(raw)
            if event and event["seq"] not in self.events:
                self.events[event["seq"]] = event
        self.last_seq = max([self.last_seq, *self.events])
        self.draft_text = str(data.get("draft") or "") if self.active else ""
        self.thinking = self.active and bool(data.get("thinking")) and not self.draft_text

    def _reset_to(self, idea: dict | None) -> None:
        self._stop_timer()
        self.epoch += 1
        self.current = {"id": idea["id"], "name": idea.get("name") or "Untitled idea",
                        "kind": idea.get("kind")} if idea else None
        self.status = idea_status(idea.get("status")) if idea else "idle"
        self.events, self.draft_text, self.thinking = {}, "", False
        self.lost, self.last_seq, self.failures, self.notice = "", 0, 0, ""

    # --- what a person does -----------------------------------------------------------------

    @property
    def can_start(self) -> bool:
        return not self.active and not (self.known and not self.available)

    def start(self, text: str, kind: str) -> bool:
        """False when nothing was started, so what was typed stays in the box."""
        text = text.strip()
        if not text or self.active:
            return False
        if len(text) > PROMPT_LIMIT:
            self.notice = TOO_LONG
            self.changed()
            return False
        self.kind, self.notice = kind, ""
        before, epoch = self.status, self.epoch
        self.status = "running"

        def done(status: int, data: Any) -> None:
            if epoch != self.epoch:
                return
            if 200 <= status < 300 and isinstance(data, dict) and data.get("id"):
                self.drafts.pop(PROMPT, None)
                self.resets[PROMPT] += 1
                self._reset_to(data)
                self._apply(data)
                self._poll_after_start()
            else:
                self.status = "idle" if before == "running" else before
                self.notice = spec.problem(status, data)
            self.changed()

        self.ctx.api.post("/ideate/ideas", {"prompt": text, "kind": kind}, done)
        self.changed()
        return True

    def _poll_after_start(self) -> None:
        if self.status == "idle":
            self.status = "running"
        self._schedule()

    def send(self, text: str, kind: str | None = None) -> bool:
        text = text.strip()
        if not self.current or not text or self.active:
            return False
        if len(text) > PROMPT_LIMIT:
            self.notice = TOO_LONG
            self.changed()
            return False
        mode = kind or self.kind
        self.kind, self.notice = mode, ""
        before, epoch = self.status, self.epoch
        self.status = "running"

        def done(status: int, data: Any) -> None:
            if epoch != self.epoch:
                return                      # a reply for an idea the person has left
            if 200 <= status < 300 and isinstance(data, dict):
                self.lost = ""
                self.drafts.pop(REPLY, None)
                self.resets[REPLY] += 1
                self._apply(data)
                self._poll_after_start()
            else:
                self.status = "idle" if before == "running" else before
                self.notice = spec.problem(status, data)
            self.changed()

        self.ctx.api.post(f"/ideate/ideas/{self.current['id']}/message", {"text": text, "kind": mode}, done)
        self.changed()
        return True

    def open_with(self, text: str, kind: str | None = None) -> None:
        """A prompt handed over from Ask: start an idea with it, or leave it in the box."""
        text = text.strip()
        if not text:
            return
        mode = kind if kind in KINDS else self.kind
        if self.current and not self.active:
            self._reset_to(None)
        if self.current or not self.can_start or len(text) > PROMPT_LIMIT:
            self.kind = mode
            self.drafts[PROMPT] = text
            self.resets[PROMPT] += 1
            self.notice = TOO_LONG if len(text) > PROMPT_LIMIT else ""
            self.changed()
            return
        self.start(text, mode)

    def do_begin(self) -> None:
        self.start(self.draft(PROMPT), self.kind)

    def do_reply(self) -> None:
        self.send(self.draft(REPLY))

    def do_retry(self) -> None:
        self.send(RETRY_TEXT)

    def do_follow(self, kind: str) -> None:
        if kind in KINDS:
            self.send(FOLLOW_UPS[kind], kind)

    def do_kind(self, kind: str) -> None:
        if kind in KINDS and not self.active:
            self.kind = kind
            self.changed()

    def do_starter(self, text: str) -> None:
        self.drafts[PROMPT] = text
        self.resets[PROMPT] += 1
        self.changed()

    def do_open_idea(self, idea_id: str) -> None:
        idea = next((row for row in self.ideas if row.get("id") == idea_id), None)
        if idea is None or self.active:
            return
        self._reset_to(idea)
        if idea.get("kind") in KINDS:
            self.kind = idea["kind"]
        self.changed()
        self._poll()

    def do_new_idea(self) -> None:
        if self.active:
            return
        self._reset_to(None)
        self.kind = self._starting_kind()
        self.changed()
        self.refresh()

    def do_stop(self) -> None:
        if not (self.current and self.active):
            return
        epoch, idea_id = self.epoch, self.current["id"]

        def done(status: int, data: Any) -> None:
            if epoch != self.epoch:
                return
            if not 200 <= status < 300:
                self.notice = spec.problem(status, data)
            self.changed()
            self._poll()

        self.ctx.api.post(f"/ideate/ideas/{idea_id}/cancel", {}, done)

    def do_check_again(self) -> None:
        self.checking = True
        self.changed()
        self.refresh(finished=self._checked)

    def _checked(self) -> None:
        self.checking = False

    def do_copy(self, seq: int) -> None:
        event = self.events.get(seq)
        if not event:
            return
        self.ctx.copy(event["text"])
        self.copied = seq
        if self._copy_timer:
            self._copy_timer()
        self._copy_timer = self.ctx.after(COPIED_SECONDS, self._uncopy)
        self.changed()

    def _uncopy(self) -> None:
        self._copy_timer, self.copied = None, 0
        self.changed()

    def last_reply(self) -> str:
        replies = [e for s, e in sorted(self.events.items()) if e["kind"] == "text" and e["text"].strip()]
        return replies[-1]["text"].strip() if replies else ""

    def do_to_ask(self) -> None:
        text = self.last_reply()
        if text:
            self.ctx.open("ask", prompt=text)

    # --- the view ------------------------------------------------------------------------------

    def view(self) -> spec.View:
        if self.current:
            return self._conversation()
        if self.known and not self.available:
            return self._not_ready()
        return self._home()

    def _notice(self) -> tuple:
        return (spec.Note(self.notice, "warn"),) if self.notice else ()

    def _home(self) -> spec.View:
        kind, busy = self.kind, self.active
        body: list[Any] = [
            spec.Chips("How Ideate works on it", tuple((k, TITLES[k]) for k in KINDS), kind, ("kind",),
                       enabled=not busy),
            spec.Text(SUBTITLES[kind], tone="muted"),
            spec.Controls(tuple(spec.Button(text, ("starter", text), hint=text) for text in STARTERS[kind])),
        ]
        if busy:
            body.append(spec.Spinner("Starting"))
        if self.ideas:
            rows = tuple(spec.Row(row.get("name") or "Untitled idea", TITLES.get(row.get("kind"), ""),
                                  action=("open_idea", row["id"]), key=f"idea-{row['id']}")
                         for row in self.ideas[:PAST_IDEAS])
            body.append(spec.Group("Past ideas", (spec.Card(rows),)))
        body += self._notice()
        if self.known:
            body.append(spec.Text(self._footer(), "footnote", "muted"))
        composer = spec.Composer(PROMPT, PLACEHOLDERS[kind], ("begin",), enabled=not busy,
                                 reset=self.resets[PROMPT])
        return spec.View(body=tuple(body), bottom=(composer,))

    def _footer(self) -> str:
        name = short_model_name(self.model_id) or "Harbor's General model"
        place = "on this computer" if self.on_device else "with your cloud model"
        return f"Uses {name}, {place} · for ideas, not actions"

    def _not_ready(self) -> spec.View:
        again = spec.Button("Checking…" if self.checking else "Check again", ("check_again",),
                            icon="refresh", enabled=not self.checking)
        return spec.View(body=(spec.Empty("Ideate isn't ready", self.reason or NOT_READY, (
            spec.Button("Open Settings", ("models",), "primary"), again)),
                               *self._notice()))

    def _conversation(self) -> spec.View:
        assert self.current
        shown, extra = messages_from(self.events, self.draft_text, self.lost)
        body: list[Any] = []
        if extra:
            body.append(spec.Note("1 earlier message" if extra == 1 else f"{extra} earlier messages"))
        body += [self._message(item) for item in shown]
        if self.thinking or (self.active and (not shown or shown[-1]["role"] != "harbor")):
            body.append(spec.Spinner("Thinking…"))
        body += self._notice()
        return spec.View(body=tuple(body), top=self._header(shown), bottom=self._bottom(), follow=True)

    def do_models(self) -> None:
        self.ctx.open("settings", section="models")

    def _header(self, shown: list[dict]) -> tuple:
        writing = bool(shown) and shown[-1]["seq"] == -1
        detail = ("Writing…" if writing else "Thinking…") if self.active else ""
        controls: list[Any] = []
        if not self.active:
            if self.last_reply():
                controls.append(spec.Button("Ask about this", ("to_ask",), icon="message"))
            controls.append(spec.Button("New idea", ("new_idea",), icon="plus"))
        line = spec.Controls((spec.Text(self.current["name"], "heading"), *controls), "spread")
        return (line, spec.Text(detail, "footnote", "muted")) if detail else (line,)

    def _message(self, item: dict) -> Any:
        seq = item["seq"]
        if item["role"] == "note":
            return spec.Note(item["text"], "bad" if item["bad"] else "muted")
        if item["role"] == "me":
            return spec.Bubble("me", item["text"], note=TITLES.get(item.get("mode"), ""), key=f"m{seq}")
        controls = ()
        if seq > 0 and not self.active:
            controls = (spec.Button("Copied" if self.copied == seq else "Copy", ("copy", seq), style="link"),)
        return spec.Bubble("harbor", item["text"], streaming=seq == -1, controls=controls, key=f"m{seq}")

    def _bottom(self) -> tuple:
        if self.active:
            return (spec.Composer(REPLY, "Ideate is answering…", ("reply",), ("stop",),
                                  reset=self.resets[REPLY]),)
        failed = self.status in ("failed", "cancelled")
        steps = ((spec.Button("Try again", ("retry",), style="primary", icon="refresh"),) if failed else
                 tuple(spec.Button(FOLLOW_LABELS[k], ("follow", k), hint=FOLLOW_UPS[k]) for k in KINDS))
        return (spec.Controls(steps),
                spec.Chips("How Ideate works on it", tuple((k, TITLES[k]) for k in KINDS), self.kind, ("kind",)),
                spec.Composer(REPLY, "Reply, or say what to change…", ("reply",), reset=self.resets[REPLY]))


def _event(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").lower()
    seq = raw.get("seq")
    if kind not in ("user", "text", "done", "error", "stopped") or not isinstance(seq, (int, float)):
        return None
    mode = raw.get("mode")
    return {"seq": int(seq), "kind": kind, "text": str(raw.get("text") or ""),
            "mode": mode if mode in KINDS else None}
