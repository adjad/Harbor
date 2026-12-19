"""What Ask holds and does: the chat, the turn being answered, and the cards it waits on.

No widgets. `view.py` draws this and calls it; `changed()` runs after every change.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ...kit.markdown_text import read_out, whole
from .. import SETTLE_SECONDS
from . import rules
from .rules import Attachment, Prompt

IDLE, ROUTING, WORKING, STREAMING, CONFIRMING = "idle", "routing", "working", "streaming", "confirming"
TURN_LIMIT = 600
"""Seconds an unanswered turn keeps the card open by itself; then it may close over it."""
RETRY_AFTER = 8
LOOP_BEAT, SILENCE_BEAT = 1.5, 8.0      # seconds between the two kinds of heartbeat


def _text(event: dict, key: str) -> str:
    value = event.get(key)
    return value if isinstance(value, str) else ""


@dataclass
class Details:
    """How a reply was made, for its Details box."""

    model: str = ""
    role: str = ""
    source: str = ""
    reason: str = ""
    started: float = 0
    first_token: float = 0
    finished: float = 0
    chars: int = 0
    stream_started: float = 0
    tools: int = 0
    beats: int = 0

    @property
    def headline(self) -> str:
        parts = [self.model, self.role + (f" ({self.source})" if self.role and self.source else "")]
        if self.finished and self.started:
            parts.append(f"{self.finished - self.started:.1f}s")
        if self.first_token and self.started:
            parts.append(f"{self.first_token - self.started:.1f}s to first token")
        if self.rate:
            parts.append(f"{self.rate} tok/s")
        if self.tools:
            parts.append(f"{self.tools} tool call{'' if self.tools == 1 else 's'}")
        if self.beats:
            parts.append(f"{self.beats} heartbeats")
        return " · ".join(p for p in parts if p)

    @property
    def rate(self) -> int:
        took = self.finished - self.stream_started if self.stream_started else 0
        return int(self.chars / 4 / took) if took > 0.3 else 0


@dataclass
class Turn:
    role: str
    text: str
    activity: list[str] = field(default_factory=list)
    error: bool = False
    detail: str = ""
    details: Details | None = None
    trace: str = ""
    stopped: bool = False
    rolls: bool = False
    """The reply came in one piece and is written out, not shown at once."""
    draft: int = 0


@dataclass(eq=False)
class VaultAsk:
    """A vault change waiting for the person's yes (docs/linux/vault.md), as the launcher worded it.
    A new question is a new one of these, so a press meant for the last one never answers it."""
    question: dict
    drawn: float | None = None
    """When it came into sight, or None while it is not: see `_settled`."""


@dataclass(eq=False)
class VaultLock:
    """The vault is locked and Harbor needs what `needs` says to open it: "passphrase" or "recovery".
    `recovery` when the recovery key may be offered instead; `passphrase_too` when the password file's
    passphrase must go with the key. What the person types stays in the box until Open is pressed and is
    never kept here."""
    needs: str
    recovery: bool = False
    passphrase_too: bool = False
    drawn: float | None = None


@dataclass
class Confirm:
    session: str
    action: str
    request: str
    tool: str
    reason: str
    grantable: bool = False
    scope: str = ""
    preview: str = ""
    earlier_allow: bool = False
    drawn: float | None = None
    """When it came into sight, or None while it is not: see `_settled`."""


@dataclass
class Draft:
    id: int
    to: str
    text: str
    editing: bool = False
    state: str = "draft"
    """"draft", "sending", "sent", "failed" or "unknown" (may have gone out: never sent again)."""
    status: str = ""
    drawn: float | None = None

    @property
    def can_send(self) -> bool:
        return self.state in ("draft", "failed") and bool(self.text.strip())

    @property
    def line(self) -> str:
        """What the chat says about it."""
        who = self.to or "the recipient"
        if self.state == "discarded":
            return f"The text to {who} was discarded. It was not sent."
        return f"Text to {who}: {self.status}" if self.status else f"Drafted a text to {who}. It goes only when you press Send."


@dataclass(frozen=True)
class Chat:
    id: str
    title: str


class AskModel:
    def __init__(self, ctx: Any, changed: Callable[[], Any] = lambda: None, *,
                 now: Callable[[], float] = time.monotonic):
        self.ctx, self.changed, self._now = ctx, changed, now
        self.say: Callable[[str], Any] = lambda words: None
        """Tells a screen reader, for what appears without the person moving there. The view sets it."""
        self.unlocked: Callable[[Callable[[], Any]], Any] = lambda then: then()
        """Runs something unless the screen is locked. The view sets it."""
        self.box = ""
        self.attachment: Attachment | None = None
        self.reading = False
        """A file is being read; it belongs to the next question."""
        self.session = ""
        self.title = ""
        self.turns: list[Turn] = []
        self.chats: list[Chat] = []
        self.queue = rules.Queue()
        self.recall = rules.Recall()
        self.set_aside: list[Prompt] = []
        self.personal: list[str] | None = None
        self.unreadable: set[str] | None = None
        self.name = ""
        self.service = "starting"
        self.download_gb: float | None = None       # the model is missing, and this is its size
        self.vault: VaultAsk | None = None          # a vault change waits for the person's yes
        self._vault_answering = False
        self.lock: VaultLock | None = None           # the vault is locked: the unlock box shows
        self.service_detail = ""
        self.pending: Confirm | None = None
        self.draft: Draft | None = None
        self._drafts = 0
        self._stream: Any = None
        self._held: list[Prompt] = []
        self._retried: set[str] = set()
        self._retry: Callable[[], None] | None = None
        self._chat_load = 0
        self._clear_turn()

    def _clear_turn(self) -> None:
        self.phase = IDLE
        self.answer = self.reasoning = self.status = ""
        self.rolls = False
        self.activity: list[str] = []
        self.beats = 0
        self.loop_turn = False
        self.details = Details()
        self.trace = ""
        self._drafted: Draft | None = None
        self._spoken = False
        self.started = 0.0

    # ---- what the view asks

    @property
    def busy(self) -> bool:
        return self.phase != IDLE

    @property
    def in_flight(self) -> bool:
        """Being answered, and not for so long that the card should stay open for it."""
        return self.busy and self._now() - self.started < TURN_LIMIT

    @property
    def working_line(self) -> str:
        if self.status:
            return self.status
        if self.phase == ROUTING:
            return "Routing…"
        seconds = int(self.beats * (LOOP_BEAT if self.loop_turn else SILENCE_BEAT))
        base = "Thinking…" if self.phase != WORKING else "Running tools…" if self.activity else "Working…"
        return f"{base} ({seconds}s)" if seconds else base

    @property
    def chat_title(self) -> str:
        if self.title:
            return self.title
        first = next((t.text for t in self.turns if t.role == "user"), "")
        return (first[:39].rstrip() + "…" if len(first) > 40 else first) or "New chat"

    @property
    def queue_label(self) -> str:
        return f"{len(self._held)} waiting for Harbor to start" if self._held else self.queue.label

    @property
    def starters(self) -> list[str]:
        """The questions under an empty Ask; none until the service has said which are the person's."""
        if self.personal is None:
            return []
        asked = {t.text.strip().lower() for t in self.turns if t.role == "user"}
        wanted = self.personal or rules.starters(self.unreadable)
        return [s for s in wanted if s.strip().lower() not in asked]

    @property
    def commands(self) -> list[rules.Command]:
        return [c for c in rules.COMMANDS if (not c.page or self.ctx.can(c.page))
                and (c.name != "screen" or self.ctx.can("look"))]

    def can_retry(self, turn: Turn) -> bool:
        """An error that ran nothing, last in the chat, after a question sent without an attachment."""
        if not turn.error or turn.activity or self.busy or len(self.turns) < 2 or self.turns[-1] is not turn:
            return False
        before = self.turns[-2]
        return before.role == "user" and not rules.ends_with_marker(before.text)

    def can_copy(self, turn: Turn) -> str:
        return "" if turn.error or turn.draft or turn.role == "user" else turn.text.strip()

    # ---- opening

    def refresh(self) -> None:
        """When Ask comes on screen."""
        if self.service != "ready":
            return
        self.ctx.api.get("/chats", {"limit": 8}, self._chats)
        if not self.turns:
            self.ctx.api.get("/assistant/ask/suggestions", None, self._suggestions)

    def _chats(self, status: int, body: Any) -> None:
        rows = body.get("chats") if status == 200 and isinstance(body, dict) else None
        if isinstance(rows, list):
            self.chats = [Chat(r["id"], _text(r, "title") or "Untitled chat") for r in rows
                          if isinstance(r, dict) and _text(r, "id")][:8]
            self.changed()

    def _suggestions(self, status: int, body: Any) -> None:
        found = rules.suggested(body) if status == 200 else None
        if found is None:
            self.personal = self.personal or []
        else:
            self.personal, again = found
            if again:
                self.ctx.after(6, lambda: None if self.turns else self.ctx.api.get(
                    "/assistant/ask/suggestions", None, self._suggestions_again))
        self.changed()

    def _suggestions_again(self, status: int, body: Any) -> None:
        found = rules.suggested(body) if status == 200 else None
        if found and found[0]:
            self.personal = found[0]
            self.changed()

    def service_changed(self, state: str, detail: str = "", download_gb: float | None = None,
                        vault_question: dict | None = None, vault_locked: dict | None = None) -> None:
        self.download_gb = download_gb
        # Each time Harbor asks, even the same question again after Not now or a failed answer, is a new
        # question: its buttons wait again, so a press meant for the last one never answers it.
        self.vault = VaultAsk(dict(vault_question)) if vault_question and state == "down" else None
        # The same for a locked vault: a box that asks again, after a wrong passphrase, waits again.
        needs = (vault_locked or {}).get("needs") if state == "down" else None
        self.lock = (VaultLock(needs, bool(vault_locked.get("recovery")), bool(vault_locked.get("passphrase_too")))
                     if needs in ("passphrase", "recovery") else None)
        was, self.service, self.service_detail = self.service, state, detail
        if state == "ready" and was != "ready":
            self.refresh()
            for prompt in self._held:
                self._submit(prompt)
            self._held.clear()
        self.changed()

    # ---- sending

    def submit(self, by_voice: bool = False) -> None:
        """Return, and the send button."""
        text = self.box.strip()
        if self.reading:
            self.ctx.notice("Harbor is still reading that file.")
            return
        if not text and self.attachment:
            text = self.attachment.question
        if not text:
            self._submit_empty()
            return
        command = rules.match(text, self.commands) if not self.attachment else None
        if command:
            self.box = ""
            self.run(command)
            return
        if not self.attachment and rules.suggestions(text, self.commands):
            return          # part of a command: the list is showing
        prefix = rules.route_prefix(text)
        if prefix:
            route, body = prefix
            if route == "ideate" and self.ctx.can("ideate") and not self.attachment:
                self.box = ""
                self.ctx.open("ideate", **({"idea": body} if body else {}))
                self.changed()
                return
            if not body:
                return
            text = body
        prompt = Prompt(text, self.attachment, by_voice)
        self.box, self.attachment = "", None
        self.recall.end()
        if self.service != "ready":
            self._held.append(prompt)
            self.ctx.notice("Harbor is still starting. I'll send this as soon as it's ready."
                            if self.service == "starting" else
                            "Harbor is waiting for your answer about the vault. I'll send this after."
                            if self.vault else
                            "Harbor's vault is locked. I'll send this once it's open."
                            if self.lock else
                            "Harbor has no model yet. I'll send this once you've downloaded it."
                            if self.download_gb else
                            "Harbor's service isn't running. I'll send this when it's back.")
            self.changed()
            return
        self._submit(prompt)

    def _submit_empty(self) -> None:
        if self.set_aside:
            back = self.set_aside.pop()
            self.box, self.attachment = back.text, back.attachment
        else:
            following = self.queue.resume()
            if following:
                self._start(*following)
        self.changed()

    def _submit(self, prompt: Prompt) -> None:
        started = self.queue.submit(prompt)
        if started:
            self._start(*started)
        self.changed()

    def offer(self, prompt: str) -> None:
        """Another page's words for the box, never sent from here. The person's own words stay."""
        if not prompt.strip() or prompt.strip() == self.box.strip():
            return
        if self.box.strip():
            self.ctx.notice("Your message is still here. Send or clear it, then try again.")
        else:
            self.box = prompt.lstrip()

    def pick(self, question: str) -> None:
        """A suggestion was pressed. Whatever is in the box is the person's and stays."""
        if self.box.strip() or self.attachment or self.reading:
            self.ctx.notice("Send or clear what's in the box first, then pick a question.")
            return
        self.box = question
        self.submit()

    def try_again(self, turn: Turn) -> None:
        if not self.can_retry(turn):
            return
        if self.box.strip() or self.attachment or self.reading:
            self.ctx.notice("Send or clear what's in the box first, then try again.")
            return
        question = self.turns[-2].text
        del self.turns[-2:]
        self.box = question
        self.submit()

    def arrow(self, key: str) -> str | None:
        """"up" or "down" in the box: the text to put there, or None when the key is the box's own."""
        text = self.recall.step(key, self.box, lambda: rules.Recall.history(
            [t.text for t in self.turns if t.role == "user"]))
        if text is not None:
            self.box = text
        return text

    def run(self, command: rules.Command) -> None:
        if command.name == "new":
            self.new_chat()
        elif command.name == "screen":
            self.ctx.open("ask", look=True)
        elif command.name == "resetharbor":
            self.ctx.open("settings", focus="reset")
        else:
            self.ctx.open(command.page)
        self.changed()

    def _start(self, turn: int, prompt: Prompt) -> None:
        if self._retry:
            self._retry()
            self._retry = None
        self.turns.append(Turn("user", prompt.shown))
        self._clear_turn()
        self.pending = None
        if self.draft and self.draft.state == "sent":
            self.draft = None       # any other is still the person's to send, read or throw away
        self.phase, self.started = ROUTING, self._now()
        self.details.started = self.started
        self._spoken = prompt.by_voice
        if self.ctx.can("voice"):
            self.ctx.api.post("/voice/speak/stop", {})      # the last answer, if it is still being read
        self._open(turn, prompt, again=True)

    def _open(self, turn: int, prompt: Prompt, *, again: bool) -> None:
        body: dict[str, Any] = {"prompt": prompt.text, "debug": False}
        if self.session:
            body["session_id"] = self.session
        if prompt.attachment:
            body.update(prompt.attachment.fields)
        self._stream = self.ctx.api.stream(
            "/agent", body, lambda event: self._event(turn, event),
            lambda status, reply: self._ended(turn, prompt, status, reply, again))

    def stop(self) -> None:
        """Stops the answer and keeps what is already there. Anything a tool did stays done."""
        turn = self.queue.active
        if turn is None:
            return
        self._decline_pending()
        if self._stream:
            self._stream.cancel()
        kept = Turn("assistant", self.answer.strip() or "Stopped.", self.activity, stopped=True)
        self._finish(turn, kept)

    # ---- the answer

    def _event(self, turn: int, event: dict) -> None:
        if self.queue.active != turn:
            return
        kind, d = event.get("type"), self.details
        if _text(event, "trace_id"):
            self.trace = _text(event, "trace_id")
        if kind != "status":
            self.status = ""
        if kind in ("reasoning", "delta", "text", "tool_call") and not d.first_token:
            d.first_token = self._now()
        if kind == "session":
            self.session = _text(event, "id")
        elif kind == "status":
            self.status = _text(event, "text")
        elif kind == "routed":
            d.model, d.role = _text(event, "model"), _text(event, "role")
            d.source, d.reason = _text(event, "route_source"), _text(event, "reason")
            self.loop_turn = event.get("needs_tools") is True
            self.phase = WORKING if self.loop_turn else STREAMING
        elif kind == "tool_call":
            mark = {"allow": "ok", "confirm": "needs ok", "deny": "blocked"}.get(_text(event, "decision"), "")
            self.activity.append(_text(event, "name") + (f" ({mark})" if mark else ""))
            d.tools += 1
        elif kind == "tool_result":
            if event.get("internal") is not True:
                self.activity.append("→ " + " ".join(_text(event, "result").split())[:60])
        elif kind == "clear_answer":
            # What was written before a tool call was not the answer.
            self.answer, self.rolls = "", False
            d.chars, d.stream_started, d.first_token = 0, 0, 0
        elif kind == "confirm":
            self.pending = Confirm(self.session, _text(event, "id"), _text(event, "request_id"),
                                   _text(event, "tool"), _text(event, "reason") or "Harbor needs your approval.",
                                   event.get("grantable") is True, _text(event, "scope_hint").strip(),
                                   _text(event, "preview"))
            self.phase = CONFIRMING
            # A closed card must not leave the turn waiting on an answer nobody can see.
            self.ctx.attention("Harbor needs your approval.")
        elif kind == "confirm_timeout":
            if self.pending and self.pending.action == _text(event, "id"):
                self.pending = None
                self.phase = WORKING
                self.activity.append("No answer in time, so it was declined")
        elif kind == "message_draft":
            self._drafts += 1
            self._put_away_draft()
            self.draft = self._drafted = Draft(self._drafts, whole(_text(event, "to")), whole(_text(event, "text")))
            self.phase = STREAMING
        elif kind == "heartbeat":
            self.beats += 1
            d.beats += 1
        elif kind == "reasoning":
            self.reasoning, self.phase = _text(event, "text"), STREAMING
        elif kind in ("delta", "text"):
            piece = _text(event, "text")
            if not d.stream_started:
                d.stream_started = self._now()
            if not self.answer:
                self.rolls = kind == "text"
            d.chars += len(piece)
            self.answer += piece
            if not self.pending:
                self.phase = STREAMING
        elif kind == "error":
            self._error(turn, _text(event, "code"), _text(event, "message"), _text(event, "detail"))
        elif kind == "done":
            self._done(turn)
        self.changed()

    def _done(self, turn: int) -> None:
        if self.answer.strip():
            reply = Turn("assistant", self.answer.strip(), self.activity, rolls=self.rolls)
        elif self._drafted:
            reply = Turn("assistant", self._drafted.line, self.activity, draft=self._drafted.id)
        else:
            reply = Turn("assistant", "The model returned an empty answer.", self.activity, error=True)
        self._finish(turn, reply)

    def _answered(self, reply: Turn) -> None:
        """Harbor's own voice reads the answer when the person wants that, else a screen reader is told."""
        text = reply.text
        if self._drafted and not reply.draft:
            text += "\n\n" + self._drafted.line
        words = ("Harbor couldn't answer: " if reply.error else "Harbor: ") + read_out(text)

        def spoken(status: int, answer: Any) -> None:
            speaking = status == 200 and isinstance(answer, dict) and answer.get("speaking") is True
            if not speaking and any(turn is reply for turn in self.turns):      # the chat may be gone by now
                self.say(words)

        if not reply.error and self.ctx.can("voice"):
            # The service knows whether the person wants answers read aloud.
            ask = {"text": text, "asked_by_voice": self._spoken}
            self.unlocked(lambda: self.ctx.api.post("/voice/speak", ask, spoken))
        else:
            self.say(words)

    def _finish(self, turn: int, reply: Turn) -> None:
        self.details.finished = self._now()
        reply.details, reply.trace = self.details, self.trace
        self.turns.append(reply)
        if not reply.stopped:
            self._answered(reply)
        if self._drafted and not reply.draft:       # the answer had words of its own
            self.turns.append(Turn("assistant", self._drafted.line, draft=self._drafted.id))
        self._settle()
        following = self.queue.complete(turn)
        if following:
            self._start(*following)
        elif self.service == "ready":
            self.ctx.api.get("/chats", {"limit": 8}, self._chats)
        self.changed()

    def _settle(self) -> None:
        """The request is over, so nothing can reach a card it raised. A draft stays."""
        self._stream, self.pending = None, None
        self._clear_turn()

    def _box_in_use(self) -> bool:
        return bool(self.box.strip() or self.attachment or self.reading)

    def _drop_question(self) -> None:
        if self.turns and self.turns[-1].role == "user":
            self.turns.pop()

    def _error(self, turn: int, code: str, message: str, detail: str) -> None:
        kind = rules.not_ready(code, message)
        if kind and not self.answer and not self.activity and not self._box_in_use():
            # Nothing ran, so this is not an error: the question goes back in the box.
            back = self.queue.drop(turn)
            self._settle()
            self._drop_question()
            self.box, self.attachment = back.text, back.attachment
            retry = kind == "starting" and back.text not in self._retried
            if retry:
                self._retried.add(back.text)
                self._retry = self.ctx.after(RETRY_AFTER, lambda: self._send_again(back))
            self.ctx.notice(rules.not_ready_notice(kind, retry))
            if kind == "setup" and self.ctx.can("setup"):
                self.ctx.open("setup")
            return
        self._finish(turn, Turn("assistant", message or "Something went wrong.", self.activity, error=True,
                                detail=detail))

    def _send_again(self, back: Prompt) -> None:
        self._retry = None
        if self.box == back.text and self.attachment == back.attachment and not self.busy and self.service == "ready":
            self.submit()

    def _ended(self, turn: int, prompt: Prompt, status: int, reply: Any, again: bool) -> None:
        """The stream closed. After `done` or `error` the turn is already over."""
        if self.queue.active != turn:
            return
        opened = status == 200
        if not opened and again and (status == 0 or status >= 500):
            # No stream was ever opened, so nothing ran and it is safe to send once more.
            self.ctx.after(0.8, lambda: self.queue.active == turn and self._open(turn, prompt, again=False))
            return
        if 400 <= status < 500:
            said = reply.get("detail") if isinstance(reply, dict) else ""
            self._finish(turn, Turn("assistant", said if isinstance(said, str) and said else
                                    f"Harbor couldn't take that message (it returned {status}).", error=True))
            return
        if self.answer or self.activity or self.details.role:
            text = self.answer.strip()
            self._finish(turn, Turn("assistant", (text + "\n\n" if text else "") + "The answer was cut off.",
                                    self.activity, error=True))
            return
        why = "Harbor isn't running right now." if status == 0 else f"Harbor couldn't take that message (it returned {status})."
        place = "box"
        if not self._box_in_use():
            back = self.queue.drop(turn)
            self.box, self.attachment = back.text, back.attachment
        elif not opened:
            self.queue.drop_to_front(turn)
            place = "queued"
        else:
            # The stream had begun, so a tool may have run: never sent again by itself.
            self.set_aside.append(self.queue.drop(turn))
            place = "aside"
        self._settle()
        self._drop_question()
        self.ctx.notice(rules.put_back_notice(why, unsent=not opened, waiting=len(self.queue), place=place,
                                              set_aside=len(self.set_aside)), bad=True)
        self.changed()

    # ---- cards

    def resolve(self, allow: bool, always: bool = False, *, of: Confirm | None = None) -> None:
        """`of` is the card that was pressed: a late press on an old one never answers the next."""
        card = self.pending
        if card is None or (of is not None and of is not card) or (allow and not self._settled(card)):
            return
        self.pending, self.phase = None, WORKING
        self._answer(card, allow, always, retried=False)
        self.changed()

    def answer_vault(self, yes: bool, *, of: VaultAsk) -> None:
        """Only the question's own two buttons call this. A press counts once the question has been in
        sight for a moment, only for the question it was shown with, and only once until Harbor answers."""
        if of is not self.vault or not self._settled(of) or self._vault_answering:
            return
        self._vault_answering = True

        def done(problem: str) -> None:
            self._vault_answering = False
            if problem:
                self.ctx.notice(problem, bad=True)
            self.changed()

        self.ctx.shell.restart_service(done, vault="yes" if yes else "no", question=dict(of.question))
        self.changed()

    def unlock(self, typed: str, passphrase: str | None = None, *, of: VaultLock) -> bool:
        """Only the unlock box's Open calls this, with what is typed in it: the passphrase, or the recovery
        key and, when Harbor asks for it too, the password file's passphrase. Counted like a yes: once the box has been in sight for a
        moment, for the box it was typed in, once until Harbor answers. True when it was sent, so the
        box clears; nothing typed is kept here, and nothing is tried again by itself."""
        if of is not self.lock or not self._settled(of) or self._vault_answering or not typed.strip():
            return False
        if of.needs == "recovery" and of.passphrase_too and not (passphrase or "").strip():
            return False
        unlock = (("passphrase", typed) if of.needs == "passphrase" else
                  ("recovery", typed, passphrase if of.passphrase_too else None))
        self._vault_answering = True

        def done(problem: str) -> None:
            self._vault_answering = False
            if problem:
                self.ctx.notice(problem, bad=True)
            self.changed()

        self.ctx.shell.restart_service(done, unlock=unlock)
        self.changed()
        return True

    def use_recovery_key(self, *, of: VaultLock) -> None:
        """"Use the recovery key instead": a new box, which waits again. The password file is locked, as
        Harbor asked for its passphrase, so the passphrase goes with the key."""
        if of is self.lock and of.needs == "passphrase" and of.recovery and not self._vault_answering:
            self.lock = VaultLock("recovery", passphrase_too=True)
            self.changed()

    def drawn(self, card: "Confirm | Draft | VaultAsk | VaultLock", *, in_sight: bool = True) -> None:
        """The view says when this card came into sight, and when it left it or moved."""
        card.drawn = self._now() if in_sight else None

    def _settled(self, card: "Confirm | Draft | VaultAsk | VaultLock") -> bool:
        """False while nobody has seen the card, or a press may still have been meant for what was
        there before it."""
        return card.drawn is not None and self._now() - card.drawn >= SETTLE_SECONDS

    def _answer(self, card: Confirm, allow: bool, always: bool, *, retried: bool) -> None:
        body = {"session_id": card.session, "action_id": card.action, "approved": allow,
                "scope": "always" if always and allow else "once", "surface": "linux"}
        if card.request:
            body["request_id"] = card.request

        def replied(status: int, reply: Any) -> None:
            outcome = rules.approval_outcome(status, reply)
            if outcome == "delivered":
                return
            if outcome == "no_reply" and not retried:
                # The service takes an answer once, so sending it twice can't run anything twice.
                self._later(0.5, lambda: self._answer(card, allow, always, retried=True))
                return
            if self.pending or self.phase != WORKING:
                return
            if outcome == "ended":
                self.ctx.notice(rules.approval_gone(allow, card.earlier_allow, retried), bad=True)
                return
            card.earlier_allow = card.earlier_allow or (allow and (retried or outcome == "no_reply"))
            self.pending, self.phase = card, CONFIRMING
            self.ctx.notice(rules.NO_REPLY if card.earlier_allow else "Harbor didn't get that answer. Try again.",
                            bad=True)
            self.changed()

        self.ctx.api.post("/agent/approve", body, replied)

    def _later(self, seconds: float, fn: Callable[[], Any]) -> None:
        """An answer is delivered whether or not Ask is still on screen."""
        if self.ctx.visible:
            self.ctx.after(seconds, fn)
        else:
            fn()

    def _decline_pending(self) -> None:
        """A card left behind is declined, never allowed and never left to time out."""
        card, self.pending = self.pending, None
        if card:
            self.ctx.api.post("/agent/approve", {
                "session_id": card.session, "action_id": card.action, "approved": False, "scope": "once",
                "surface": "linux", **({"request_id": card.request} if card.request else {})})

    def _outdated(self, pressed: Draft | None) -> bool:
        """`of` is the draft whose card was pressed: a late press on an old one never acts on the next."""
        if pressed is None or pressed is self.draft:
            return False
        self.ctx.notice("That draft isn't here any more. Nothing was done.")
        return True

    def edit_draft(self, *, of: Draft | None = None) -> None:
        if self._outdated(of):
            return
        if self.draft and self.draft.state in ("draft", "failed"):
            self.draft.editing = not self.draft.editing
            self.changed()

    def discard_draft(self, *, of: Draft | None = None) -> None:
        if self._outdated(of):
            return
        if self.draft and self.draft.state != "sending":
            self._put_away_draft()
            self.changed()

    def _put_away_draft(self) -> None:
        """The chat never goes on saying that a text waits for Send when its card has gone."""
        draft, self.draft = self.draft, None
        if draft and draft.state in ("draft", "failed"):
            draft.state = "discarded"
            self._say_of(draft)

    def _say_of(self, draft: Draft) -> None:
        for turn in self.turns:
            if turn.draft == draft.id:
                turn.text = draft.line

    def send_draft(self, *, of: Draft | None = None) -> None:
        if self._outdated(of):
            return
        draft = self.draft
        if draft is None or not draft.can_send or not self._settled(draft):
            return
        draft.editing, draft.state, draft.status = False, "sending", "Sending…"
        self.changed()

        def replied(status: int, body: Any) -> None:
            draft.state, draft.status = rules.draft_outcome(status, body)
            self._say_of(draft)
            if self.draft is not draft:
                self.ctx.notice(draft.line, bad=draft.state != "sent")
            self.changed()

        self.ctx.api.post("/assistant/send_message_draft", {"to": draft.to, "text": draft.text}, replied)

    # ---- chats

    def new_chat(self) -> None:
        self._leave()
        self.session = self.title = ""
        self.turns.clear()
        self.refresh()
        self.changed()

    def _leave(self) -> None:
        self._decline_pending()
        if self._stream:
            self._stream.cancel()
        if self._retry:
            self._retry()
            self._retry = None
        self.queue.reset()
        self.recall.end()
        self.set_aside.clear()
        self._held.clear()
        self.draft = None
        self._chat_load += 1
        self._settle()

    def open_chat(self, chat: Chat) -> None:
        if chat.id == self.session:
            return
        self._leave()
        self.session, self.title = chat.id, chat.title
        self.turns.clear()
        load = self._chat_load

        def loaded(status: int, body: Any) -> None:
            if load != self._chat_load:
                return
            rows = body.get("turns") if status == 200 and isinstance(body, dict) and body.get("ok") is True else None
            if not isinstance(rows, list):
                self.session = self.title = ""
                self.ctx.notice("Harbor couldn't open that chat.", bad=True)
            else:
                saved = [Turn(r["role"], _text(r, "content")) for r in rows
                         if isinstance(r, dict) and r.get("role") in ("user", "assistant") and _text(r, "content")]
                self.turns[:0] = saved
            self.changed()

        self.ctx.api.get(f"/sessions/{chat.id}", None, loaded)
        self.changed()

    # ---- attachments

    def attach(self, attachment: Attachment | None) -> None:
        self.attachment, self.reading = attachment, False
        self.changed()
