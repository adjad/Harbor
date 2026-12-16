"""What the person does to the Brief's cards, to-dos and replies, and the pure rules the Brief page draws from.

Port of ProactiveActions and BriefReplyHook (ProactiveCards.swift 37-505), BriefReplyModel (the envelope
and send state of BriefReplyComposer.swift), ActForConsent (ActForMe.swift), and the decisions inside
ProactiveBriefSection (ProactiveCards.swift 510-3380) that choose content, order, labels, groups and which
buttons a card offers. Layout numbers and drawing are the page's.

Nothing here sends anything by itself. A card's request leaves only from `fire`, and `fire` runs only
from the person's press; a reply card's first press opens its draft and sends nothing. The request carries
the edited draft and the card's recipient, never a slot or an envelope. A reply's `envelope` is an opaque
string the service made: it is held and sent back unchanged, with the edited text. A fire or send with no
answer is shown as unconfirmed and is never offered again.

The model is a plain object driven by callbacks; no threads and no event loop. `api` has get, post and
delete taking (path, body, done) and calling done(status, json) once later, status 0 for no reply. `now`
returns epoch seconds. `later(seconds, fn)` returns a handle with cancel(). `changed()` says state moved.
The shell's api must wait at least 120 s on `/fire` for a reply and `/email_reply/send`, 90 s on
`/email_reply/draft`, 60 s on other `/fire` calls, 20 s on to-dos and analyze, and 15 s on dismiss.
"""
from __future__ import annotations

import enum
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, ClassVar, NamedTuple, Protocol, Union
from urllib.parse import quote
from zoneinfo import ZoneInfo

from . import proactive_models as pm
from .day_load import span as _span
from .day_sources import FIXED_LOCALE
from .day_types import DayCalendar, trimmed
from .proactive_models import (BriefKeptCard, BriefReplied, BriefTodoMark, CardAction, ProactiveCard,
                               ProactiveOutcome, ProactiveState, ProactiveThread, ProactiveTodo)


# ---- Transport and timers ---------------------------------------------------------------------------

class Timer(Protocol):
    def cancel(self) -> None: ...


class ServiceApi(Protocol):
    def get(self, path: str, body: Any, done: Callable[[int, Any], None]) -> None: ...
    def post(self, path: str, body: Any, done: Callable[[int, Any], None]) -> None: ...
    def delete(self, path: str, body: Any, done: Callable[[int, Any], None]) -> None: ...


def _noop() -> None:
    pass


def segment(id: str) -> str:
    """An id as one path segment: Foundation's path-allowed set without "/", "?" and "#"."""
    return quote(id, safe="!$&'()*+,;=:@")


def _ok_status(status: int) -> bool:
    return 200 <= status < 300


def _flag(value: Any) -> bool | None:
    """Swift's `as? Bool`: a boolean, or the number 0 or 1."""
    return pm._as_bool(value)


def _strings(value: Any) -> list[str] | None:
    """Swift's `as? [String]`."""
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    return None


# ---- ActForConsent -----------------------------------------------------------------------------------

class ConsentKind(enum.Enum):
    """One question per kind of thing Harbor could do on its own."""
    ADD = "add"
    HOLD = "hold"
    FOLLOW_UP = "follow_up"

    @property
    def raw_value(self) -> str:
        return self.value

    @property
    def question(self) -> str:
        """The one short question, no list."""
        return {"add": "Done. Want Harbor to add things like this on its own next time?",
                "hold": "Done. Want Harbor to hold time like this on its own next time?",
                "follow_up": "Done. Want Harbor to set reply reminders like this on its own next time?"}[self.value]


class ActForConsent:
    """The question asked right after the person taps a card action Harbor could have done on its own."""
    Kind = ConsentKind
    YES = "Yes"
    NOT_NOW = "Not now"
    # Said after Yes, briefly, before the card goes.
    THANKS = "On for this. Each one has an Undo."

    @staticmethod
    def kind(method: str, title: str) -> ConsentKind | None:
        """Which kind a tapped card's action belongs to, or None for one Harbor never does on its own (a
        reply, a read). Only the card's own method and title decide."""
        if method in ("block_time", "add_to_day"):
            return ConsentKind.HOLD
        if method == "calendar_event":
            return ConsentKind.ADD
        if method == "reminder":
            low = title.lower()
            return ConsentKind.FOLLOW_UP if low.startswith("reply to ") or "reminder to reply" in low else ConsentKind.ADD
        return None


class ConsentService(Protocol):
    """What the question needs from the "act for me" settings: `kind_to_ask` reads whether the kind is off
    and not put aside, and `set_kind` saves the answer. done gets the kind (or None), and the problem text
    (or None)."""
    def kind_to_ask(self, method: str, title: str, done: Callable[[ConsentKind | None], None]) -> None: ...
    def set_kind(self, kind: str, on: bool, done: Callable[[str | None], None]) -> None: ...


# ---- A fire's state ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class FireSending:
    CASE: ClassVar[str] = "sending"


@dataclass(frozen=True)
class FireDone:
    CASE: ClassVar[str] = "done"
    value: str


@dataclass(frozen=True)
class FireFailed:
    CASE: ClassVar[str] = "failed"
    value: str


@dataclass(frozen=True)
class FireConfirm:
    """Nothing was sent: the mail program reported other recipients than the card showed. The card shows
    them now, and Send waits for a fresh tap."""
    CASE: ClassVar[str] = "confirm"
    value: str


@dataclass(frozen=True)
class FireUnconfirmed:
    """A reply that may have gone out: the card says where to check and offers no second Send."""
    CASE: ClassVar[str] = "unconfirmed"
    value: str


Fire = Union[FireSending, FireDone, FireFailed, FireConfirm, FireUnconfirmed]


def is_sending(fire: Fire | None) -> bool:
    return isinstance(fire, FireSending)


def is_done(fire: Fire | None) -> bool:
    return isinstance(fire, FireDone)


def is_failed(fire: Fire | None) -> bool:
    return isinstance(fire, FireFailed)


def is_unconfirmed(fire: Fire | None) -> bool:
    """The reply may have gone out: the card shows no Send and no Try again."""
    return isinstance(fire, FireUnconfirmed)


NO_REPLY_LINE = "Harbor didn't answer. Try again."


# ---- One reply being written -----------------------------------------------------------------------

class ReplyPhase(enum.Enum):
    DRAFTING = "drafting"
    READY = "ready"
    SENDING = "sending"
    SENT = "sent"
    UNKNOWN = "unknown"


class BriefReplyModel:
    """Draft and send state for one reply. The service holds the real recipients in an opaque `envelope`:
    it comes with the draft, goes back unchanged with the edited text, and nothing else is sent. A send
    whose outcome isn't known is `unknown`: no second Send is ever offered."""

    # How long the relabelled Send stays disabled after a recipient change.
    CONFIRM_HOLD = 1.5
    DRAFT_PATH = "/assistant/email_reply/draft"
    SEND_PATH = "/assistant/email_reply/send"
    Phase = ReplyPhase

    def __init__(self, api: ServiceApi, reply_ref: dict[str, str], account: str,
                 later: Callable[[float, Callable[[], None]], Timer], on_sent: Callable[[], None] = _noop,
                 changed: Callable[[], None] = _noop) -> None:
        self._api = api
        self._later = later
        self._on_sent = on_sent
        self._changed = changed
        self._reply_ref = dict(reply_ref)
        self.account = account
        self.text = ""
        self.phase = ReplyPhase.DRAFTING
        self.status = ""
        self.to: list[str] = []
        self.cc: list[str] = []
        self.bcc: list[str] = []
        # Set when the mail program's real recipients differ from the ones first shown: the button names them
        # and is held briefly so the second tap is deliberate.
        self.confirm_to: list[str] = []
        self.holding = False
        self.subject = ""
        self.can_send = False
        self.open_url: str | None = None
        self.open_label = ""
        self._envelope: str | None = None
        self._loaded = False

    @property
    def to_line(self) -> str:
        return ", ".join(self.to + self.cc + self.bcc)

    @property
    def send_label(self) -> str:
        return "Send" if not self.confirm_to else "Send to " + ", ".join(self.confirm_to)

    @property
    def editable(self) -> bool:
        return self.phase is ReplyPhase.READY

    @property
    def send_enabled(self) -> bool:
        return (self.phase is ReplyPhase.READY and self.can_send and self._envelope is not None
                and not self.holding and trimmed(self.text) != "")

    @property
    def holds_panel_open(self) -> bool:
        """Whether tucking the panel away now would hide work in progress: a draft being written, text that
        hasn't been sent, or a send with no answer yet."""
        if self.phase in (ReplyPhase.DRAFTING, ReplyPhase.SENDING):
            return True
        if self.phase is ReplyPhase.READY:
            return self.can_send and trimmed(self.text) != ""
        return False

    def _post(self, path: str, body: dict, done: Callable[[dict | None], None]) -> None:
        """The service's answer as an object; None for no reply, a non-2xx reply or anything not an object."""
        called = []

        def reply(status: int, obj: Any) -> None:
            if called:
                return
            called.append(True)
            done(obj if _ok_status(status) and isinstance(obj, dict) else None)

        self._api.post(path, body, reply)

    def load_draft(self, done: Callable[[], None] = _noop) -> None:
        if self._loaded:
            done()
            return
        self._loaded = True
        self.phase = ReplyPhase.DRAFTING
        self.status = ""
        self._changed()

        def got(obj: dict | None) -> None:
            self.apply_draft(obj)
            self._changed()
            done()

        self._post(self.DRAFT_PATH, {"reply_ref": self._reply_ref}, got)

    def apply_draft(self, obj: dict | None) -> None:
        """Applies a /draft response."""
        self.phase = ReplyPhase.READY
        if obj is None or _flag(obj.get("ok")) is not True:
            result = obj.get("result") if obj is not None else None
            self.status = result if isinstance(result, str) else "Harbor couldn't open this email for a reply."
            self.can_send = False
            return
        draft = obj.get("draft")
        self.text = draft if isinstance(draft, str) else ""
        self.to = _strings(obj.get("to")) or []
        self.cc = _strings(obj.get("cc")) or []
        self.bcc = _strings(obj.get("bcc")) or []
        subject = obj.get("subject")
        self.subject = subject if isinstance(subject, str) else ""
        label = obj.get("account")
        if isinstance(label, str) and label:
            self.account = label
        envelope = obj.get("envelope")
        self._envelope = envelope if isinstance(envelope, str) else None
        self.can_send = _flag(obj.get("can_send")) is True and self._envelope is not None
        self.open_url = pm.own_email_link(obj.get("open_url"))
        label = obj.get("open_label")
        self.open_label = label if isinstance(label, str) else ""
        if not self.can_send:
            reason = obj.get("reason") if isinstance(obj.get("reason"), str) else ""
            self.status = reason if reason else "Harbor can't send from this account."
            if self.open_url is not None:
                self.status += " The draft is copied when you open it."
        else:
            note = obj.get("draft_error")
            if isinstance(note, str) and note:
                self.status = note

    def send(self, done: Callable[[], None] = _noop) -> None:
        """Sends the edited text with the envelope. Only a ready reply with a usable envelope goes; a second
        tap while it is out, or after it ended unknown, sends nothing."""
        if not self.send_enabled or self._envelope is None:
            done()
            return
        self.phase = ReplyPhase.SENDING
        self.status = "Sending…"
        self._changed()

        def got(obj: dict | None) -> None:
            self.apply_send(obj)
            self._changed()
            done()

        # Only the envelope and the edited text: recipients live in the envelope.
        self._post(self.SEND_PATH, {"envelope": self._envelope, "body": self.text}, got)

    def apply_send(self, obj: dict | None) -> None:
        """Applies a /send response."""
        result = obj.get("result") if obj is not None and isinstance(obj.get("result"), str) else ""
        status = obj.get("status") if obj is not None and isinstance(obj.get("status"), str) else None
        if status == "sent" and obj is not None and _flag(obj.get("ok")) is True:
            self.phase = ReplyPhase.SENT
            self.status = "Sent ✓"
            self._on_sent()
        elif status == "confirm" and obj is not None:
            # The mail program's real reply goes to different people (a Reply-To, say). Nothing was sent:
            # show who it really goes to and wait for a new tap.
            self.to = _strings(obj.get("to")) or self.to
            self.cc = _strings(obj.get("cc")) or []
            self.bcc = _strings(obj.get("bcc")) or []
            self.confirm_to = self.to + self.cc + self.bcc
            subject = obj.get("subject")
            if isinstance(subject, str) and subject:
                self.subject = subject
            envelope = obj.get("envelope")
            self._envelope = envelope if isinstance(envelope, str) else None
            self.can_send = self._envelope is not None
            self.phase = ReplyPhase.READY
            self.status = result if result else f"Your mail program will send this to {self.to_line}. Tap Send to confirm."
            self.holding = True

            def release() -> None:
                self.holding = False
                self._changed()

            self._later(self.CONFIRM_HOLD, release)
        elif status == "refused" and obj is not None:
            # Nothing went out; the person may edit and try again unless the envelope is no longer usable.
            self.phase = ReplyPhase.READY
            self.status = result if result else "Not sent."
            error = obj.get("error")
            if isinstance(error, str) and error.startswith("envelope_"):
                self.can_send = False
        else:
            # Unknown outcome (or no answer): never offer a second Send.
            self.phase = ReplyPhase.UNKNOWN
            self.can_send = False
            if obj is None:
                self.status = "Harbor couldn't confirm the reply. Check your mail before trying again."
            else:
                self.status = result if result else "Your mail program didn't confirm the reply. Check your mail before trying again."

    def copy_draft(self) -> str | None:
        """The text the shell puts on the clipboard: the trimmed draft; None when it is blank."""
        draft = trimmed(self.text)
        return draft if draft else None


class BriefReplyHook:
    """Where the Brief's reply composer is plugged in: `composer(thread, close)` returns the shell's widget;
    `on_reply` is told whenever Reply is tapped."""
    composer: ClassVar[Callable[[ProactiveThread, Callable[[], None]], Any] | None] = None
    on_reply: ClassVar[Callable[[ProactiveThread], None] | None] = None


# ---- The actions -------------------------------------------------------------------------------------

class ProactiveActions:
    """What the person did to cards and to-dos, shared by Brief and Day so a tab switch never loses a fire in
    flight or an edited draft. One request is in flight per card: a second fire, dismiss, to-do change or
    Analyze while one is out does nothing."""

    Fire = Fire
    Sending = FireSending
    Done = FireDone
    Failed = FireFailed
    Confirm = FireConfirm
    Unconfirmed = FireUnconfirmed

    # How long a fired card stays before it goes, and how long a calendar-hold warning stays up.
    HIDE_DELAY = 1.4
    WARNING_HOLD = 8.0
    NO_LINK = "Harbor has no link to this email. Open it in your mail app."
    CONSENT_YES_DELAY = 0.9
    CONSENT_NO_DELAY = 0.2
    # Analyze now counts as pending this long, and settles after this long ready.
    ANALYZE_PENDING = 30.0
    ANALYZE_QUICK = 8.0
    # Told about each verified send from the Brief, for the service's "mark replied" route.
    on_reply_sent: ClassVar[Callable[[ProactiveThread], None] | None] = None

    def __init__(self, api: ServiceApi, now: Callable[[], float],
                 later: Callable[[float, Callable[[], None]], Timer], changed: Callable[[], None] = _noop,
                 open_url: Callable[[str], None] | None = None, open_calendar: Callable[[], None] | None = None,
                 consent: ConsentService | None = None) -> None:
        self._api = api
        self._now = now
        self._later = later
        self._changed = changed
        self._open_url = open_url
        self._open_calendar = open_calendar
        self._consent = consent
        self.fires: dict[str, Fire] = {}
        # Drafts the person edited, by card id.
        self.drafts: dict[str, str] = {}
        self.open_drafts: set[str] = set()
        # Cards the service confirmed fired or dismissed; gone until it stops sending them.
        self.hidden: set[str] = set()
        # Cards whose tapped action Harbor could do on its own, with the one short question shown on them.
        self.consent_ask: dict[str, ConsentKind] = {}
        # Fired cards the Brief keeps after the plan drops them.
        self.kept: dict[str, BriefKeptCard] = {}
        self.dismissing: set[str] = set()
        self.card_errors: dict[str, str] = {}
        self.todo_busy: set[str] = set()
        # Local check-offs the service confirmed, ahead of the next plan, each for the ask it was made on.
        self.todo_done: dict[str, BriefTodoMark] = {}
        self.added_marks: dict[str, BriefTodoMark] = {}
        self._marked_today: Any = None
        self.todo_errors: dict[str, str] = {}
        # Analyze now was tapped and the engine hasn't reported working yet (epoch seconds).
        self.analyze_requested: float | None = None
        self.analyze_error = ""
        # The account chip; None is All.
        self.account: str | None = None
        self.expanded: set[str] = set()
        self.replying: str | None = None
        self.show_all_todos = False
        self.show_all_threads = False
        self.show_all_ready = False
        self.show_skipped = False
        self.show_acting_log = False
        # The card shown large; None is the first.
        self.hero_id: str | None = None
        # READY FOR YOU's tab (ReadyTab's raw value); None is Ready.
        self.ready_tab: str | None = None
        self.email_hero_id: str | None = None
        # The Emails board's open section (EmailColumn's raw value, or "folded"); None is the default.
        self.email_section: str | None = None
        self.on_emails_tab = False
        self.ready_groups = pm.PageGroups(today=[], earlier=[])
        self.ready_place: list[str] = []
        self.emails_tab_shown = False
        # The one of the Brief's rows that is open: "todos" or "threads".
        self.open_row: str | None = None
        self.reply_models: dict[str, BriefReplyModel] = {}
        self._reply_keys: dict[str, str] = {}
        # The email each reply answers, to show it by once the list has dropped it.
        self._reply_threads: dict[str, ProactiveThread] = {}
        # Threads answered from the Brief with a send the service verified (BriefReplied.key).
        self.replied_threads: set[str] = set()

    # -- Marks and replies

    @property
    def added_to_day(self) -> set[str]:
        """The to-dos added to Day from here that still ask what they asked then."""
        today = self._marked_today
        listed = today.current_plan.workspace.proactive.todos if _plan_has_proactive(today) else []
        return BriefTodoMark.held(self.added_marks, listed)

    def mark_replied(self, thread: ProactiveThread) -> None:
        """A reply from the Brief was sent and verified (BriefReplyModel's on_sent)."""
        self.replied_threads.add(BriefReplied.key(thread.id, thread.received_ts))
        if ProactiveActions.on_reply_sent is not None:
            ProactiveActions.on_reply_sent(thread)
        self._changed()

    def reply_model(self, thread: ProactiveThread) -> BriefReplyModel:
        """The reply for a thread: made on the first ask, the same one afterwards."""
        kept = self.reply_models.get(thread.id)
        if kept is not None:
            return kept
        made = BriefReplyModel(self._api, thread.reply_ref, thread.reply_account, self._later,
                               on_sent=lambda: self.mark_replied(thread), changed=self._changed)
        self.reply_models[thread.id] = made
        self._reply_keys[thread.id] = BriefReplied.key(thread.id, thread.received_ts)
        self._reply_threads[thread.id] = thread
        return made

    def _forget_reply(self, id: str) -> None:
        del self.reply_models[id]
        self._reply_keys.pop(id, None)
        self._reply_threads.pop(id, None)

    def unfinished_replies(self, listed: list[ProactiveThread]) -> list[ProactiveThread]:
        """The emails `listed` leaves out that still have a reply open or half written. They stay in sight, so
        what was typed is neither lost nor out of reach."""
        there = {t.id for t in listed}
        return [t for id, t in self._reply_threads.items() if id not in there
                and (id == self.replying or self.reply_models[id].holds_panel_open)]

    def close_reply(self, id: str) -> None:
        """Cancel, Done or Close reply. The reply is forgotten unless its send is still out or ended
        unconfirmed (the mail program may have sent it): that one is kept, so opening Reply again shows what
        happened to it instead of a new draft with a live Send."""
        if self.replying == id:
            self.replying = None
        kept = self.reply_models.get(id)
        if kept is not None and kept.phase not in (ReplyPhase.SENDING, ReplyPhase.UNKNOWN):
            self._forget_reply(id)

    def open_reply(self, id: str) -> None:
        """Reply on an email's own card: no row opens for it, so the card counts as the open row."""
        self.expanded.add(id)
        self.replying = id

    def showing_page(self, page: str | None) -> None:
        """The page in view became `page`: a reply whose email left view closes and stops holding the panel.
        What was typed, or a send still out, is kept for Reply to show again."""
        id = self.replying
        if id is None or page == pm.email_page_id(id):
            return
        self.expanded.discard(id)
        self.replying = None

    @property
    def reply_in_progress(self) -> bool:
        """Whether the open reply is unfinished: being drafted, holding text that hasn't been sent, or
        sending. The panel stays open for it."""
        id = self.replying
        if id is None or id not in self.expanded:
            return False
        model = self.reply_models.get(id)
        return model is not None and model.holds_panel_open

    def prune_replies(self, keeping: set[str], answered: set[str] | None = None) -> None:
        """Forget replies to threads the Brief no longer lists. One being drafted, half written or still being
        sent is kept whatever the list says, and so is the open one, until the person closes it and has read how
        it ended; an unconfirmed send is kept while its thread is listed, until the thread has a newer
        message."""
        for id, kept in list(self.reply_models.items()):
            if kept.holds_panel_open or (id == self.replying and id not in keeping):
                continue
            superseded = (kept.phase is ReplyPhase.UNKNOWN and answered is not None
                          and id in self._reply_keys and self._reply_keys[id] not in answered)
            if id in keeping and not superseded:
                continue
            self._forget_reply(id)
        if self.replying is not None and self.replying not in keeping and self.replying not in self.reply_models:
            self.replying = None
        self.replied_threads = BriefReplied.kept(self.replied_threads, keeping, answered)

    # -- What a card shows

    def draft(self, card: ProactiveCard) -> str:
        """The person's edit, else the card's own draft."""
        if card.id in self.drafts:
            return self.drafts[card.id]
        return card.action.draft if card.action is not None else ""

    def fire_state(self, card: ProactiveCard) -> Fire | None:
        """A card's fire as it shows: this session's, else the lock the service holds on a reply that may
        have gone out (kept across a relaunch, which forgets `fires`)."""
        fire = self.fires.get(card.id)
        if fire is not None:
            return fire
        line = card.action.locked_line if card.action is not None else None
        return None if line is None else FireUnconfirmed(line)

    def is_done(self, todo: ProactiveTodo) -> bool:
        return BriefTodoMark.state(self.todo_done.get(todo.id), todo, todo.done)

    def is_added_to_day(self, todo: ProactiveTodo) -> bool:
        return BriefTodoMark.state(self.added_marks.get(todo.id), todo, todo.added_to_day)

    # -- Requests

    def _request(self, path: str, body: dict, done: Callable[[ProactiveOutcome | None, Any], None],
                 sends: bool = False) -> None:
        """A POST. done gets the outcome (a non-2xx reply is a failed outcome carrying the service's own
        sentence, never a bare code), or None with the raw answer when there was no reply at all. `sends`:
        a 500 counts as no reply, because the service can fail after the message went out (the app's Swift
        offers a retry here)."""
        called = []

        def reply(status: int, obj: Any) -> None:
            if called:
                return
            called.append(True)
            if status == 0:
                done(None, obj)
            elif sends and status >= 500:
                done(None, None)
            elif not _ok_status(status):
                detail = obj.get("detail") if isinstance(obj, dict) and isinstance(obj.get("detail"), str) else None
                done(ProactiveOutcome(ok=False, message=detail if detail is not None else "Harbor couldn't do that. Try again."), None)
            else:
                done(ProactiveOutcome.from_value(obj), None)

        self._api.post(path, body, reply)

    @staticmethod
    def _refresh(today: Any, done: Callable[[], None]) -> None:
        # The day's own model answers with a result; nothing here needs it.
        today.refresh(after_mutation=True, done=lambda *_result: done())

    def fire(self, card: ProactiveCard, today: Any, done: Callable[[], None] = _noop) -> None:
        """Fire a card with the (possibly edited) draft. The card stays until the service reports success; a
        failure keeps it, with the reason. A reply is sent only from its shown draft: a tap while the draft
        is closed opens it and sends nothing."""
        action = card.action
        if action is None or is_sending(self.fires.get(card.id)):
            done()
            return
        # A reply that may already have gone out is never sent again from here: the card offers no Send, and
        # a stray call does nothing either (the service refuses a second send as well).
        if action.sends_draft and (is_unconfirmed(self.fires.get(card.id)) or action.is_unconfirmed):
            done()
            return
        if action.primary_step(card.id in self.open_drafts) is pm.ActionStep.OPEN_DRAFT:
            self.open_drafts.add(card.id)
            self._changed()
            done()
            return
        id = card.id
        self.fires[id] = FireSending()
        # The service drops a fired card and says so at once, so the next read of the plan can lose it before
        # this answer arrives: the card is kept, in its place, until the fire is over, or its question answered.
        plan_cards = today.current_plan.workspace.proactive.cards if _plan_has_proactive(today) else []
        self.kept[id] = BriefKeptCard.make(card, [c.id for c in plan_cards])
        self._changed()
        keep_shown = [False]

        def end() -> None:
            if not keep_shown[0]:
                self.kept.pop(id, None)
            self._changed()
            done()

        body: dict[str, Any] = {"draft": self.draft(card)}
        if action.recipient:
            body["recipient"] = action.recipient
        # The service books the slot it stored on the card and rechecks it; the request never carries one
        # (the fire route refuses unknown fields), and never an envelope.
        path = "/assistant/proactive/cards/" + segment(id) + "/fire"

        def answered(outcome: ProactiveOutcome | None, raw: Any) -> None:
            if outcome is None:
                self._no_answer(card, action, raw, today, end)
            elif not outcome.ok:
                self._refused(card, action, outcome, today, end)
            else:
                self._succeeded(card, action, outcome, today, end, keep_shown)

        self._request(path, body, answered, sends=action.sends_draft)

    def _no_answer(self, card: ProactiveCard, action: CardAction, raw: Any, today: Any, end: Callable[[], None]) -> None:
        # A request the app proves never reached the service is a plain failure. Anything else is no answer:
        # the service may still be sending, and a reply can go out after this. Never "Try again"; say where
        # to check, then show what the service holds (gone once sent, locked when it didn't confirm).
        if not action.sends_draft or (isinstance(raw, str) and pm.never_reached(raw)):
            self.fires[card.id] = FireFailed(NO_REPLY_LINE)
            end()
            return
        self.fires[card.id] = FireUnconfirmed(pm.unconfirmed_line(action.method))
        self._changed()
        self._refresh(today, end)

    def _refused(self, card: ProactiveCard, action: CardAction, outcome: ProactiveOutcome, today: Any,
                 end: Callable[[], None]) -> None:
        # A reply the service didn't send may have changed its card: other recipients after a confirm, or a
        # lock after an unconfirmed send. Read the plan again so the card shows, and the next tap repeats,
        # the recipient the service now holds. The draft stays open and keeps the person's edits.
        refusal = outcome.refusal(action.method)
        if isinstance(refusal, pm.RefusalConfirm):
            # Still "Sending…" until the card shows the new recipients, so no tap can repeat the old ones.
            def after() -> None:
                self.fires[card.id] = FireConfirm(refusal.value)
                end()

            self._refresh(today, after)
        elif isinstance(refusal, pm.RefusalUnconfirmed):
            self.fires[card.id] = FireUnconfirmed(refusal.value)
            self._changed()
            self._refresh(today, end)
        else:
            self.fires[card.id] = FireFailed(refusal.value)
            if action.sends_draft:
                self._changed()
                self._refresh(today, end)
            else:
                end()

    def _succeeded(self, card: ProactiveCard, action: CardAction, outcome: ProactiveOutcome, today: Any,
                   end: Callable[[], None], keep_shown: list[bool]) -> None:
        if outcome.handoff in ("open_in_mail", "open_in_gmail") and not outcome.url:
            self.fires[card.id] = FireFailed(self.NO_LINK)          # nothing opened, so it isn't said
            self._changed()
            end()
            return
        if outcome.url:
            if self._open_url is not None:
                self._open_url(outcome.url)
        elif outcome.handoff == "open_in_calendar" and self._open_calendar is not None:
            self._open_calendar()
        handed_back = bool(outcome.handoff) or bool(outcome.url)
        self.fires[card.id] = FireDone(outcome.done_line(handed_back))
        self._changed()
        if handed_back:
            end()
            return
        # The reply went out but its calendar hold didn't: the card keeps saying so (no question, no quick
        # hide) for long enough to read, then goes with the plan's next read.
        if outcome.event_failed:
            self.open_drafts.discard(card.id)
            self._changed()
            self._later(self.WARNING_HOLD, end)
            return

        def hide() -> None:
            self.hidden.add(card.id)
            self.open_drafts.discard(card.id)
            self._changed()
            self._refresh(today, end)

        def asked(kind: ConsentKind | None) -> None:
            # An action Harbor could do by itself next time: ask once, on this card, before it goes.
            if kind is not None:
                self.consent_ask[card.id] = kind
                keep_shown[0] = True
                end()
                return
            self._later(self.HIDE_DELAY, hide)

        if self._consent is None:
            asked(None)
        else:
            self._consent.kind_to_ask(action.method, card.title, asked)

    def answer_consent(self, card: ProactiveCard, yes: bool, today: Any, done: Callable[[], None] = _noop) -> None:
        """The answer to the inline question: Yes turns on only that kind, Not now holds the question for a
        week. Either way the card goes on its way, as it would have without the question."""
        kind = self.consent_ask.get(card.id)
        if kind is None or self._consent is None:
            done()
            return

        def saved(problem: str | None) -> None:
            # A yes that could not be saved keeps the question, with the reason, so it can be tried again.
            if yes and problem is not None:
                self.card_errors[card.id] = problem
                self._changed()
                done()
                return
            self.consent_ask.pop(card.id, None)
            self._changed()

            def hide() -> None:
                self.hidden.add(card.id)
                self.kept.pop(card.id, None)
                self.open_drafts.discard(card.id)
                self._changed()
                self._refresh(today, done)

            self._later(self.CONSENT_YES_DELAY if yes else self.CONSENT_NO_DELAY, hide)

        self._consent.set_kind(kind.raw_value, yes, saved)

    def dismiss(self, card: ProactiveCard, today: Any, done: Callable[[], None] = _noop) -> None:
        if card.id in self.dismissing:
            done()
            return
        self.dismissing.add(card.id)
        self._changed()

        def finish() -> None:
            self.dismissing.discard(card.id)
            self._changed()
            done()

        def answered(outcome: ProactiveOutcome | None, raw: Any) -> None:
            if outcome is None:
                self.card_errors[card.id] = NO_REPLY_LINE
                finish()
            elif outcome.ok:
                self.card_errors.pop(card.id, None)
                self.hidden.add(card.id)
                self._changed()
                self._refresh(today, finish)
            else:
                self.card_errors[card.id] = outcome.message if outcome.message else "Couldn't dismiss it."
                finish()

        self._request("/assistant/proactive/cards/" + segment(card.id) + "/dismiss", {}, answered)

    def toggle_done(self, todo: ProactiveTodo, today: Any, done: Callable[[], None] = _noop) -> None:
        """Check a to-do off (or back on)."""
        def mark() -> None:
            self.todo_done[todo.id] = BriefTodoMark.made(not self.is_done(todo), todo)

        self._change_todo(todo, {"done": not self.is_done(todo)}, today, mark, done)

    def complete_plan_task(self, task_id: str, key: str, today: Any, done: Callable[[], None] = _noop) -> None:
        """Check off a task the planner couldn't place, the way Day's own task list does. While another Day
        change is saving, the tap does nothing rather than say it didn't save."""
        task = None
        plan = getattr(today, "current_plan", None)
        if plan is not None:
            task = next((t for t in plan.tasks if t.id == task_id), None)
        if key in self.todo_busy or today.busy or task is None:
            done()
            return
        self.todo_busy.add(key)
        self._changed()

        def edited(ok: bool) -> None:
            self.todo_busy.discard(key)
            if ok:
                self.todo_errors.pop(key, None)
                self.todo_done[key] = BriefTodoMark.made(True, None)
            else:
                self.todo_errors[key] = "That didn't save."
            self._changed()
            done()

        today.edit(task, {"status": "done"}, edited)

    def add_to_day(self, todo: ProactiveTodo, today: Any, done: Callable[[], None] = _noop) -> None:
        def mark() -> None:
            self.added_marks[todo.id] = BriefTodoMark.made(True, todo)
            self._marked_today = today

        self._change_todo(todo, {"add_to_day": True}, today, mark, done)

    def _change_todo(self, todo: ProactiveTodo, body: dict, today: Any, on_success: Callable[[], None],
                     done: Callable[[], None]) -> None:
        if todo.id in self.todo_busy:
            done()
            return
        self.todo_busy.add(todo.id)
        self._changed()

        def finish() -> None:
            self.todo_busy.discard(todo.id)
            self._changed()
            done()

        def answered(outcome: ProactiveOutcome | None, raw: Any) -> None:
            if outcome is None:
                self.todo_errors[todo.id] = NO_REPLY_LINE
                finish()
            elif outcome.ok:
                self.todo_errors.pop(todo.id, None)
                on_success()
                self._changed()
                self._refresh(today, finish)
            else:
                self.todo_errors[todo.id] = outcome.message if outcome.message else "That didn't save."
                finish()

        self._request("/assistant/proactive/todos/" + segment(todo.id), body, answered)

    def analyze(self, today: Any, account: str | None, done: Callable[[], None] = _noop) -> None:
        """Analyze now: one cycle over everything (or one account), then the Brief polls while the engine
        reports progress."""
        if self.analyze_pending():
            done()
            return
        self.analyze_requested = self._now()
        self.analyze_error = ""
        self._changed()
        body: dict[str, Any] = {}
        if account is not None:
            body["account"] = account

        def answered(outcome: ProactiveOutcome | None, raw: Any) -> None:
            if outcome is None:
                self.analyze_error = NO_REPLY_LINE
                self.analyze_requested = None
                self._changed()
                done()
            elif not outcome.ok:
                self.analyze_error = outcome.message if outcome.message else "Harbor couldn't start reading. Try again."
                self.analyze_requested = None
                self._changed()
                done()
            else:
                self._refresh(today, done)

        self._request("/assistant/proactive/analyze", body, answered)

    def analyze_pending(self, now: float | None = None) -> bool:
        """Analyze now was tapped in the last 30 seconds and the engine hasn't picked it up yet."""
        if self.analyze_requested is None:
            return False
        return (self._now() if now is None else now) - self.analyze_requested < self.ANALYZE_PENDING

    def should_poll(self, state: ProactiveState, now: float | None = None) -> bool:
        """Whether the Brief should poll: the engine is working, building after a long gap, or Analyze now
        was just tapped and it hasn't started yet."""
        return state.is_working or state.building or self.analyze_pending(now)

    def settle_analyze(self, state: ProactiveState, now: float | None = None) -> None:
        """The engine took the request (it reports working), or it has stayed ready long enough after the
        tap that the cycle must have been quick."""
        asked = self.analyze_requested
        if asked is None:
            return
        moment = self._now() if now is None else now
        quick = state.state == "ready" and moment - asked > self.ANALYZE_QUICK
        if state.is_working or quick or not self.analyze_pending(moment):
            self.analyze_requested = None


def _plan_has_proactive(today: Any) -> bool:
    plan = getattr(today, "current_plan", None)
    workspace = getattr(plan, "workspace", None)
    return getattr(workspace, "proactive", None) is not None


def brief_row_todo(todo: ProactiveTodo) -> pm.NeedsYouRow:
    """The row a to-do's controls act on, with Later tied to its id and due time."""
    return todo.action_row.later_tied(todo.due_ts)


def brief_row_thread(thread: ProactiveThread) -> pm.NeedsYouRow:
    return thread.action_row.later_tied(thread.received_ts)


# ---- What READY FOR YOU holds ---------------------------------------------------------------------

@dataclass(frozen=True)
class PageCard:
    CASE: ClassVar[str] = "card"
    value: ProactiveCard

    @property
    def id(self) -> str:
        return self.value.id


@dataclass(frozen=True)
class PageTodo:
    CASE: ClassVar[str] = "todo"
    value: ProactiveTodo

    @property
    def id(self) -> str:
        return pm.todo_page_id(self.value.id)


@dataclass(frozen=True)
class PageEmail:
    CASE: ClassVar[str] = "email"
    value: ProactiveThread

    @property
    def id(self) -> str:
        return pm.email_page_id(self.value.id)


ReadyPage = Union[PageCard, PageTodo, PageEmail]


@dataclass(frozen=True)
class ItemCard:
    CASE: ClassVar[str] = "card"
    value: ProactiveCard

    @property
    def id(self) -> str:
        return "card:" + self.value.id


@dataclass(frozen=True)
class ItemStudy:
    CASE: ClassVar[str] = "study"
    value: Any

    @property
    def id(self) -> str:
        return "study:" + self.value.id


@dataclass(frozen=True)
class ItemFound:
    CASE: ClassVar[str] = "found"
    value: Any

    @property
    def id(self) -> str:
        return f"found:{self.value.id}"


@dataclass(frozen=True)
class ItemDue:
    CASE: ClassVar[str] = "due"
    value: Any

    @property
    def id(self) -> str:
        return "due:" + self.value.id


ReadyItem = Union[ItemCard, ItemStudy, ItemFound, ItemDue]


@dataclass
class Ready:
    """What READY FOR YOU holds: the cards that ask (the large one among them), the "Harbor did this" cards,
    what Study got ready and what was found in mail."""
    asks: list[ProactiveCard]
    did: list[ProactiveCard]
    study: list[Any]
    found: list[Any]
    due: list[Any] = field(default_factory=list)
    # Emails and texts that became to-dos: each a page of the large card.
    mail: list[ProactiveTodo] = field(default_factory=list)
    # The emails Harbor flagged that are still open: the Emails tab, one page each.
    emails: list[ProactiveThread] = field(default_factory=list)
    # Reply cards and to-dos made from email: pages of the Emails tab.
    email_cards: list[ProactiveCard] = field(default_factory=list)
    email_todos: list[ProactiveTodo] = field(default_factory=list)
    # The email to-dos Ready shows: every one whose email Ready does not already show.
    ready_email_todos: list[ProactiveTodo] = field(default_factory=list)
    # Every open to-do, for the board.
    board_todos: list[ProactiveTodo] = field(default_factory=list)
    # Every thread the plan lists, for when each page's email or text arrived.
    threads: list[ProactiveThread] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.asks) + len(self.study) + len(self.found) + len(self.due) + len(self.mail) + len(self.email_pages)

    @property
    def important_emails(self) -> list[ProactiveThread]:
        """The emails important enough for Ready too: the ones waiting on a reply."""
        return [t for t in self.emails if t.needs_reply]

    @property
    def ready_count(self) -> int:
        """Ready's own count: every page of its large card plus its rows."""
        return len(self.pages) + len(self.study) + len(self.found) + len(self.due)

    @property
    def email_pages(self) -> list[ReadyPage]:
        """The Emails tab's pages, most important first: drafted replies, the threads, then to-dos."""
        return ([PageCard(c) for c in self.email_cards] + [PageEmail(t) for t in self.emails]
                + [PageTodo(t) for t in self.email_todos])

    @property
    def pages(self) -> list[ReadyPage]:
        """The large card's pages, one at a time: what asks, the drafted replies and the emails waiting on a
        reply, then each email or text Harbor made a to-do of."""
        return ([PageCard(c) for c in self.asks] + [PageCard(c) for c in self.email_cards]
                + [PageEmail(t) for t in self.important_emails] + [PageTodo(t) for t in self.mail]
                + [PageTodo(t) for t in self.ready_email_todos])


def live_cards(shown: ProactiveState, kept: list[BriefKeptCard], hidden: set[str], chosen: str | None) -> list[ProactiveCard]:
    """The cards still to show: one the service confirmed fired or dismissed has gone (a fired one kept while
    its question or warning shows), and a grouped "Harbor did this" card goes once every one of its rows has
    been undone."""
    merged = BriefKeptCard.merged(shown.cards, kept, lambda c: shown.belongs(c.account, chosen))
    return [c for c in merged
            if c.id not in hidden and not (c.is_group and not c.notes and all(m.id in hidden for m in c.members))]


def build_ready(shown: ProactiveState, cards: list[ProactiveCard], study: list[Any], found: list[Any],
                due: list[Any], is_open: Callable[[ProactiveTodo], bool],
                listed: list[ProactiveThread]) -> Ready:
    """READY FOR YOU's contents. `cards` are the live cards; `due` the due-soon school rows; `listed` the
    threads as the Brief lists them."""
    from .brief_summary import BriefReady
    live = [c for c in cards if not c.harbor_did_this]
    email_cards = [c for c in live if pm.is_email_card(c)]
    asks = [c for c in live if not pm.is_email_card(c)]
    messages = pm.message_todos(shown.todos, {c.id for c in live}, is_open)
    mail = pm.other_todos(messages)
    emails = pm.email_threads(listed)
    return Ready(asks=asks, did=[c for c in cards if c.harbor_did_this], study=study, found=found,
                 due=[d for d in due if BriefReady.due_tag(d.day) is not None], mail=mail, emails=emails,
                 email_cards=email_cards, email_todos=pm.email_todos(messages, emails, email_cards),
                 ready_email_todos=pm.email_todos(messages, [t for t in emails if t.needs_reply], email_cards),
                 board_todos=messages, threads=shown.threads)


def ready_items(held: Ready) -> list[ReadyItem]:
    """The rows under the large card: what is due, Study's, then mail's."""
    return ([ItemDue(d) for d in held.due] + [ItemStudy(s) for s in held.study] + [ItemFound(f) for f in held.found])


def chosen_tab(held: Ready, chosen: str | None) -> pm.ReadyTab | None:
    """READY FOR YOU's tab: None without emails, Emails when nothing else is ready."""
    tab = None
    if chosen is not None:
        try:
            tab = pm.ReadyTab(chosen)
        except ValueError:
            tab = None
    return pm.tab(tab, len(held.pages) + len(ready_items(held)) + len(held.did), len(held.email_pages))


def page_arrivals(pages: list[ReadyPage], threads: list[ProactiveThread]) -> list[pm.PageArrival]:
    """Each page by when its email or text arrived: a thread's own time, a card's or to-do's thread's (none:
    Earlier)."""
    out = []
    for page in pages:
        if isinstance(page, PageCard):
            out.append(pm.PageArrival(page.id, pm.arrival_card(page.value, threads)))
        elif isinstance(page, PageTodo):
            out.append(pm.PageArrival(page.id, pm.arrival_todo(page.value, threads)))
        else:
            out.append(pm.PageArrival(page.id, pm.arrival_thread(page.value)))
    return out


def page_groups(pages: list[ReadyPage], threads: list[ProactiveThread], now: float,
                calendar: DayCalendar) -> pm.PageGroups:
    return pm.PageGroups.partition(page_arrivals(pages, threads), now, calendar)


def pager_groups(pages: list[str], on_emails_tab: bool, ready_groups: pm.PageGroups) -> pm.PageGroups:
    """The groups the pager turns through: Ready's, else every page as one plain list."""
    if not on_emails_tab and ready_groups.order == pages:
        return ready_groups
    return pm.PageGroups.ungrouped(pages)


def remember_ready_place(groups: pm.PageGroups, hero: str | None, place: list[str]) -> list[str]:
    """The turning order to keep for when the chosen page leaves."""
    if hero is not None and hero in groups.order:
        return groups.order
    return place


def card_tag(card: ProactiveCard) -> str:
    from .brief_summary import BriefReady
    action = card.action
    return BriefReady.card_tag(action.method if action is not None else "", bool(action.draft if action is not None else ""))


def analyze_busy(state: ProactiveState, pending: bool) -> bool:
    """A cycle is running, or Analyze now was tapped and the engine hasn't picked it up."""
    return state.is_working or pending


def shows_analyze(state: ProactiveState, busy: bool) -> bool:
    return pm.shows_analyze(state.building, busy)


def ready_empty_line(state: ProactiveState, unread_any: bool, at: str, acting_today: int | None,
                     needs_you_line: str) -> str:
    """The one line when READY FOR YOU holds nothing: what Harbor checked and when, and what it did today;
    or, while it is reading or couldn't, the reason (never an all-clear for a source it couldn't read).
    `needs_you_line` is `needs_you_empty_line`'s."""
    from .brief_summary import BriefReady
    stats = state.stats
    if state.building:
        return pm.BriefBuilding.EMPTY_LINE
    if unread_any or state.is_unavailable or state.has_read_nothing or stats is None or stats.read <= 0:
        return needs_you_line
    return BriefReady.empty_line(stats.read, at, acting_today)


def needs_you_empty_line(state: ProactiveState, unread: list[Any]) -> str:
    """NEEDS YOU's one line when it holds nothing: Harbor still reading, why it couldn't, or an all-clear only
    for what it could read."""
    if state.is_working:
        return "Cards land here as Harbor reads."
    if state.building:
        return pm.BriefBuilding.EMPTY_LINE
    if state.is_unavailable or state.has_read_nothing:
        reason = trimmed(state.reason)
        return reason if reason else "Not caught up yet. Tap ✦ to read your mail and texts."
    clear = pm.attention_empty_line(unread)
    if clear is not None:
        return clear
    return "Nothing to get ahead of in what Harbor could read."


# ---- Buttons ----------------------------------------------------------------------------------------

def button_label(action: CardAction, zone: str, locale: str = FIXED_LOCALE) -> str:
    """The button's words; a block-time card without any names its hour."""
    if action.method == "block_time" and pm._trim_inline(action.button) == "" and action.slot is not None:
        return "Block " + _span(action.slot.start, action.slot.end, zone, locale) + "?"
    return action.label


class FireButtonKind(enum.Enum):
    WORKING = "working"
    DONE = "done"
    UNDO = "undo"
    PRIMARY = "primary"


@dataclass(frozen=True)
class FireButton:
    """What a card's fire button is: a spinner and its words, the done line, the quiet Undo, or the main
    button."""
    kind: FireButtonKind
    label: str
    help: str = ""
    warns: bool = False


def fire_button(card: ProactiveCard, action: CardAction, fire: Fire | None, draft_open: bool,
                zone: str, locale: str = FIXED_LOCALE) -> FireButton:
    """The large card's button for one state. A failed fire reads "Try again"; a reply's Send is the
    question until its draft is open, and says what it sends."""
    if isinstance(fire, FireSending):
        return FireButton(FireButtonKind.WORKING, "Sending…" if action.sends_draft else "Working…")
    if isinstance(fire, FireDone):
        return FireButton(FireButtonKind.DONE, fire.value, warns=ProactiveOutcome.done_warns(fire.value))
    if action.method == "undo_add":
        return FireButton(FireButtonKind.UNDO, "Try again" if is_failed(fire) else action.undo_label,
                          "Removes exactly what Harbor added, and Harbor won't add it again")
    if is_failed(fire) and (draft_open or not action.sends_draft):
        label = "Try again"
    elif action.sends_draft:
        label = action.primary_label(draft_open)
    else:
        label = button_label(action, zone, locale)
    if action.sends_draft:
        help = ("Sends exactly the draft above, as it reads now" if draft_open
                else "Shows the draft first; nothing is sent until you tap Send")
    else:
        help = card.why
    return FireButton(FireButtonKind.PRIMARY, label, help)


def compact_fire(card: ProactiveCard, action: CardAction, fire: Fire | None, zone: str,
                 locale: str = FIXED_LOCALE) -> FireButton:
    """A row's own button, small: the same fire as its large card's button."""
    if isinstance(fire, FireSending):
        return FireButton(FireButtonKind.WORKING, "Working")
    if isinstance(fire, FireDone):
        return FireButton(FireButtonKind.DONE, fire.value, warns=ProactiveOutcome.done_warns(fire.value))
    undo = action.method == "undo_add"
    label = "Try again" if is_failed(fire) else action.undo_label if undo else button_label(action, zone, locale)
    help = ("Removes exactly what Harbor added, and Harbor won't add it again" if undo
            else (card.title if not card.why else card.why))
    return FireButton(FireButtonKind.UNDO if undo else FireButtonKind.PRIMARY, label, help)


class RowActionKind(enum.Enum):
    NONE = "none"
    SHOW_DRAFT = "showDraft"
    FIRE = "fire"


@dataclass(frozen=True)
class RowAction:
    kind: RowActionKind
    button: FireButton | None = None
    help: str = ""


def card_row_action(card: ProactiveCard, fire: Fire | None, zone: str, locale: str = FIXED_LOCALE) -> RowAction:
    """A compact row's button. None for a reply that may have gone out. A reply with nothing fired shows its
    draft first (the page opens it as the large card's draft and sends nothing); anything else fires like
    the large card's button."""
    action = card.action
    if action is None or is_unconfirmed(fire):
        return RowAction(RowActionKind.NONE)
    if action.sends_draft and fire is None:
        label = action.primary_label(False)
        return RowAction(RowActionKind.SHOW_DRAFT, FireButton(FireButtonKind.PRIMARY, label),
                         "Shows the draft first; nothing is sent until you tap Send")
    return RowAction(RowActionKind.FIRE, compact_fire(card, action, fire, zone, locale))


class DismissState(enum.Enum):
    WORKING = "working"
    SHOWN = "shown"
    HIDDEN = "hidden"


def card_dismiss(dismissing: bool, fire: Fire | None) -> DismissState:
    """A card's ✕: a spinner while it dismisses; hidden while it sends or once it is done."""
    if dismissing:
        return DismissState.WORKING
    if is_sending(fire) or is_done(fire):
        return DismissState.HIDDEN
    return DismissState.SHOWN


class GroupRows(NamedTuple):
    members: list[ProactiveCard]
    notes: list[str]
    more: int


def group_rows(card: ProactiveCard, hidden: set[str]) -> GroupRows:
    """The rows of a grouped "Harbor did this" card: what was done (each its own Undo), then the notes, up to
    GROUP_ROWS in all, and how many more there are."""
    members = [m for m in card.members if m.id not in hidden]
    shown_members = members[:ProactiveCard.GROUP_ROWS]
    shown_notes = card.notes[:max(0, ProactiveCard.GROUP_ROWS - len(shown_members))]
    more = len(members) + len(card.notes) - len(shown_members) - len(shown_notes)
    return GroupRows(shown_members, shown_notes, more)


EDITED_LINE = "Edited — Harbor sends your version."
SENDS_ON_TAP = "Sends only when you tap"


def draft_edited(card: ProactiveCard, drafts: dict[str, str]) -> bool:
    """Whether the person changed the draft, so the card says what is sent."""
    action = card.action
    return action is not None and card.id in drafts and drafts[card.id] != action.draft


# ---- To-do rows -------------------------------------------------------------------------------------

class CheckRoute(enum.Enum):
    PLAN_TASK = "planTask"
    NEEDS_YOU = "needsYou"
    ENGINE = "engine"


def check_route(todo: ProactiveTodo) -> CheckRoute:
    """The check: an engine to-do through the engine; a planner task through Day's own task edit; a Day
    reminder through Needs you's Mark done."""
    if todo.plan_task_id is not None:
        return CheckRoute.PLAN_TASK
    if todo.need_id is not None:
        return CheckRoute.NEEDS_YOU
    return CheckRoute.ENGINE


def todo_sub(todo: ProactiveTodo) -> str:
    """Who it is from and what they said: "Jo Tanaka · “let's talk tmrw”". With no sender, the course a title
    ended in ("Readings [CS 101]"); a quote that only repeats the title is left out."""
    from .brief_summary import BriefPlate
    split = BriefPlate.split_course(todo.title)
    from_ = split.course if not todo.shown_who else todo.shown_who
    quote = "" if BriefPlate.quote_repeats(todo.quote, split.title) else "“" + todo.quote + "”"
    return " · ".join(p for p in [from_, quote] if p)


def todo_title(todo: ProactiveTodo) -> str:
    """The title as the row shows it: without a course code in brackets at its end."""
    from .brief_summary import BriefPlate
    return BriefPlate.split_course(todo.title).title


class TodoLine(NamedTuple):
    title: str
    due: str
    sender: str
    overdue: bool
    help: str


def todo_line(todo: ProactiveTodo, done: bool) -> TodoLine:
    """The row's text: the title, then the due word ("Tmrw", "Overdue") and who it is from, muted. Everything
    is in the tooltip."""
    from .brief_summary import BriefLists
    due = "" if done else BriefLists.due_word(todo.due_label)
    sender = "" if done else todo_sub(todo)
    return TodoLine(todo_title(todo), due, sender, "overdue" in todo.due_label.lower(),
                    "\n".join(p for p in [todo.title, todo.due_label, todo_sub(todo)] if p))


class AddToDayIcon(enum.Enum):
    NONE = "none"
    ON_DAY = "onDay"
    ADD = "add"


def add_to_day_icon(todo: ProactiveTodo, done: bool, added: bool) -> AddToDayIcon:
    """Nothing for a row that can't be added or is done; "On your Day" once added; else the Add to Day button."""
    if not todo.can_add_to_day or done:
        return AddToDayIcon.NONE
    return AddToDayIcon.ON_DAY if added else AddToDayIcon.ADD


def list_todos(todos: list[ProactiveTodo], day_todos: list[ProactiveTodo], needs_you: list[tuple[str, str]],
               is_hidden: Callable[[ProactiveTodo], bool], is_done: Callable[[ProactiveTodo], bool],
               now: float, day_start: float, today_end: float, tomorrow_end: float,
               named: list[str]) -> list[ProactiveTodo]:
    """Open to-dos, most urgent first, none just cleared and none that only restates an event the calendar
    line names. What the Needs you section above already shows isn't also a to-do, and texts and mail are
    cards, not rows. `needs_you` is the (id, text) pairs it shows; `day_todos` what Day holds that the
    engine's to-dos don't."""
    tl = pm._timeline()
    name_keys = {tl.todo_key(text) for _, text in needs_you}
    listed = ([t for t in todos if not is_hidden(t) and tl.todo_key(t.title) not in name_keys
               and not tl.is_message_source(t.source)] + [t for t in day_todos if not is_hidden(t)])
    items = pm.plate(listed, [], is_done, now, day_start, today_end, tomorrow_end, named)
    return [i.value for i in items if isinstance(i, pm.PlateTodo)]


def day_todos(tasks: list[Any], completable: dict[str, tuple[str, bool]]) -> list[ProactiveTodo]:
    """Day's tasks as to-do rows. `tasks` come from DayTimeline.brief_tasks; `completable` maps a Needs you
    id to (its fingerprint, True) for the items Mark done can complete."""
    out = []
    for task in tasks:
        item = completable.get(task.need_id) if task.need_id is not None else None
        out.append(ProactiveTodo.from_day(task, item[0] if item is not None else "", item is not None))
    return out


def calendar_named(all_day: list[str], event_titles: list[str]) -> list[str]:
    """The events the calendar line names (its first three), which the list then leaves out."""
    return (all_day + event_titles)[:3]


def calendar_line(events: list[tuple[float, str]], all_day: list[str], earlier_today: int, calendar_unread: bool,
                  building: bool, building_for: list[str], late: list[str], clock: Callable[[float], str],
                  todos_empty: str | None) -> tuple[str, bool]:
    """The calendar row's line and whether it is quiet (nothing on it): today's all-day events first, then
    what is left; with no to-dos either, that goes on the same line."""
    from .brief_summary import BriefPlate
    upcoming = [clock(start) + " " + title for start, title in events]
    pending = pm.BriefBuilding.calendar_pending(building, building_for, late)
    line = BriefPlate.calendar_line(upcoming, all_day, earlier_today, calendar_unread, pending)
    return (line if todos_empty is None else line + " · " + todos_empty), not events and not all_day


# ---- Thread rows ------------------------------------------------------------------------------------

def listed_threads(shown: ProactiveState, cards: list[ProactiveCard], is_hidden: Callable[[ProactiveThread], bool],
                   replied: set[str], replying: str | None) -> list[ProactiveThread]:
    """Mail and texts as listed: none just cleared, none already answered from here, none a reply card holds."""
    open_ = [t for t in shown.ordered_threads
             if not is_hidden(t) and BriefReplied.listed(t.id, t.received_ts, replied, replying)]
    return pm.threads_covered_by(open_, cards)


def is_linked_gmail(account: str, owner_id: str) -> bool:
    """A linked Google account other than the person's own reads in Gmail, not the computer's mail."""
    return account != "" and account != owner_id


def app_name(thread: ProactiveThread, owner_id: str) -> str:
    """Where a thread opens: "Messages" for a text, "Gmail" for a linked Google account, else "Mail"."""
    if thread.source == "messages":
        return "Messages"
    return "Gmail" if not thread.not_google and is_linked_gmail(thread.account, owner_id) else "Mail"


def open_label(thread: ProactiveThread, owner_id: str) -> str:
    """The "Open … ↗" button's words, naming the place without an app's brand."""
    name = app_name(thread, owner_id)
    return "Open Gmail ↗" if name == "Gmail" else "Open your messages ↗" if name == "Messages" else "Open your mail ↗"


class OpenTarget(NamedTuple):
    kind: str
    url: str = ""


def open_source(thread: ProactiveThread, owner_id: str) -> OpenTarget:
    """What opening a thread's source does: the texts, a Gmail page for a linked account, or the mail."""
    if thread.source == "messages":
        return OpenTarget("messages")
    if not thread.not_google and is_linked_gmail(thread.account, owner_id):
        return OpenTarget("url", "https://mail.google.com/mail/u/?authuser=" + quote(thread.account, safe="!$&'()*+,;=:@/?"))
    return OpenTarget("mail")


def thread_badge(hot: bool) -> tuple[str, str]:
    """The badge's words and what a screen reader says."""
    return ("REPLY", "Needs a reply") if hot else ("FYI", "For your information")


def thread_who(thread: ProactiveThread) -> str:
    return "Someone" if not thread.shown_who else thread.shown_who


def thread_help(thread: ProactiveThread) -> str:
    return ("" if not thread.shown_who else thread.shown_who + ": ") + thread.line


def thread_detail_title(thread: ProactiveThread) -> str | None:
    """The subject under an opened thread, unless it is the line already."""
    return thread.title if thread.title and thread.title != thread.line else None


def reply_button_label(replying: bool) -> str:
    return "Close reply" if replying else "Reply"


def time_label(ts: float | None, day_start: float, zone: str, clock: Callable[[float], str]) -> str:
    """"9:12 AM" today, "Wed" this week, "Oct 12" before that."""
    if ts is None:
        return ""
    if ts >= day_start:
        return clock(ts)
    moment = datetime.fromtimestamp(ts, ZoneInfo(zone))
    if day_start - ts < 6 * 86400:
        return moment.strftime("%a")
    return moment.strftime("%b ") + str(moment.day)


def needs_attention_foot(hidden: int) -> str:
    from .brief_summary import BriefLists
    return BriefLists.cut_line(hidden)
