"""What the proactive engine caught up on before you asked, and the Brief's rules for showing it.

Port of app/Sources/HarborApp/ProactiveModels.swift: `GET /assistant/today` -> `workspace.proactive`
(ready-to-fire cards, the to-do list built from every source, one summary per mail thread or text
conversation) and the pure presentation rules of the Brief's READY FOR YOU zone: pages, groups, the Emails
board, gists, senders.

Decoding never fails. A missing, partial or malformed `proactive` object leaves defaults in place and
skips just the bad rows, so it can never take the rest of the day's plan down with it. The lenient helpers
(`lenient_*`, `lossy_list`) read parsed JSON the way the app's decoder does: a field of the wrong type is
as good as missing, a number written as a string is not a number, and a bad row of a list is skipped.

Swift's `extension BriefReady` is here as plain functions and types (`PageGroups`, `EmailColumn`,
`ReadyTab`, `email_threads`, ...); the rest of BriefReady is in brief_summary.
"""
from __future__ import annotations

import enum
import json as _json
import math
import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any, Callable, ClassVar, NamedTuple, Union

from .day_sources import SourceAccess, UncheckedMail
from .day_study import StudyDaySummary
from .day_types import (NEEDS_YOU_ROUTE, THREAD_ROUTE, TODO_ROUTE, DayCalendar, DayTodoInput, NeedsYouRow,
                        trimmed)


# ---- Swift's text and JSON helpers ---------------------------------------------------------------

def _trim_inline(text: str) -> str:
    """trimmingCharacters(in: .whitespaces): spaces and tabs only, no line breaks."""
    def blank(c: str) -> bool:
        return unicodedata.category(c) == "Zs" or c == "\t"
    start, end = 0, len(text)
    while start < end and blank(text[start]):
        start += 1
    while end > start and blank(text[end - 1]):
        end -= 1
    return text[start:end]


def _trim_set(text: str, extra: str) -> str:
    """trimmingCharacters in .whitespaces plus `extra`."""
    def blank(c: str) -> bool:
        return unicodedata.category(c) == "Zs" or c == "\t" or c in extra
    start, end = 0, len(text)
    while start < end and blank(text[start]):
        start += 1
    while end > start and blank(text[end - 1]):
        end -= 1
    return text[start:end]


def _timeline():
    from .day_timeline import DayTimeline
    return DayTimeline


def _plate_words():
    from .brief_summary import BriefPlate
    return BriefPlate


def _who(raw: str) -> str:
    from .brief_summary import BriefPlate
    return BriefPlate.who(raw)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def lenient_double(c: Any, key: str) -> float | None:
    """The number, or None when it is missing, null or the wrong type."""
    value = c.get(key) if isinstance(c, dict) else None
    return float(value) if _is_number(value) else None


def lenient_int(c: Any, key: str) -> int | None:
    """A whole number; 5.0 is 5, 5.5 is not a number here."""
    value = c.get(key) if isinstance(c, dict) else None
    if isinstance(value, bool) or not _is_number(value):
        return None
    if isinstance(value, int):
        return value
    return int(value) if math.isfinite(value) and value == math.floor(value) else None


def lenient_bool(c: Any, key: str) -> bool | None:
    value = c.get(key) if isinstance(c, dict) else None
    return value if isinstance(value, bool) else None


def lenient_str(c: Any, key: str) -> str | None:
    value = c.get(key) if isinstance(c, dict) else None
    return value if isinstance(value, str) else None


def lenient_string(c: Any, key: str) -> str | None:
    """A string, or a number written as one; None otherwise."""
    value = c.get(key) if isinstance(c, dict) else None
    if isinstance(value, str):
        return value
    whole = lenient_int(c, key)
    return str(whole) if whole is not None else None


def lenient_ref(c: Any, key: str) -> dict[str, str]:
    """A `{message_id, account, account_id}` reference: the string values of an object, or a bare string
    taken as the message id; empty otherwise."""
    value = c.get(key) if isinstance(c, dict) else None
    if isinstance(value, str):
        return {} if value == "" else {"message_id": value}
    if not isinstance(value, dict):
        return {}
    out: dict[str, str] = {}
    for k in value:
        text = lenient_string(value, k)
        if text is not None:
            out[k] = text
    return out


class Undecodable(Exception):
    """A row the app's decoder would refuse (not an object): a list of rows skips it."""


def lossy_list(c: Any, key: str, make: Callable[[Any], Any]) -> list | None:
    """An array that keeps the rows that decode and skips the rest; None when the field is not an array."""
    value = c.get(key) if isinstance(c, dict) else None
    if not isinstance(value, list):
        return None
    items = []
    for row in value:
        try:
            items.append(make(row))
        except Undecodable:
            continue
    return items


def _string_row(row: Any) -> str:
    if not isinstance(row, str):
        raise Undecodable()
    return row


def _strings(c: Any, key: str) -> list[str] | None:
    items = lossy_list(c, key, _string_row)
    return None if items is None else [s for s in items if s]


def _object(row: Any) -> dict:
    if not isinstance(row, dict):
        raise Undecodable()
    return row


def _finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


# ---- The proactive state ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FilteredRow:
    """One mail or text skipped as bulk: who, what, when. Never acted on."""
    id: str = ""
    source: str = ""
    sender: str = ""
    title: str = ""
    ts: float | None = None

    @classmethod
    def from_value(cls, value: Any) -> FilteredRow:
        c = _object(value)
        return cls(id=lenient_string(c, "id") or "", source=lenient_string(c, "source") or "",
                   sender=lenient_string(c, "sender") or "", title=lenient_string(c, "title") or "",
                   ts=lenient_double(c, "ts"))


@dataclass
class Stats:
    """The work behind the cards: what Harbor read, found and drafted."""
    read: int = 0
    found: int = 0
    drafted: int = 0
    filtered: int = 0
    as_of: float | None = None
    # What each source left out at its cap ("mail", "texts", "reminders", "notes", "threads"), so a cut
    # list says so; empty from an older service.
    cut: dict[str, int] = field(default_factory=dict)
    # The newest rows skipped as newsletters (`filtered_rows`, at most 50), listed read-only so a wrongly
    # skipped mail can be spotted; None from an older service, which only counts them.
    filtered_rows: list[FilteredRow] | None = None

    def cut_count(self, *sources: str) -> int:
        """How many a source left out at its cap; 0 when it cut nothing."""
        return sum(max(0, self.cut.get(s, 0)) for s in sources)


@dataclass
class Progress:
    done: int = 0
    total: int = 0


@dataclass(frozen=True)
class CardSource:
    kind: str = ""
    ref: str = ""
    who: str = ""
    quote: str = ""

    @classmethod
    def from_value(cls, value: Any) -> CardSource:
        c = _object(value)
        return cls(kind=lenient_string(c, "kind") or "", ref=lenient_string(c, "ref") or "",
                   who=lenient_string(c, "who") or "", quote=lenient_string(c, "quote") or "")


@dataclass(frozen=True)
class ActionSlot:
    start: float
    end: float


class ActionStep(enum.Enum):
    """What the card's main button does now."""
    OPEN_DRAFT = "openDraft"
    FIRE = "fire"


@dataclass(frozen=True)
class CardAction:
    """What a card's button does."""
    # "email_reply", "text_reply", "reminder", "calendar_event", "add_to_day", "block_time", "read", or
    # "undo_add": a "Harbor did this" card (meta "ADDED · CALENDAR"), whose button removes exactly what
    # Harbor added (service/proactive/autoadd.py). It fires through the same card route.
    method: str = ""
    # The one question-style button: "Reply & add to calendar?".
    button: str = ""
    # The verbatim draft the person can read and edit before firing.
    draft: str = ""
    recipient: str = ""
    # For "block_time": the hour Harbor would hold.
    slot: ActionSlot | None = None
    # "unknown" while the service holds the card locked: a send of it, or of another reply in its
    # conversation within the hour, wasn't confirmed. "not_delivered" once a text from it was marked Not
    # Delivered. The lock outlives a relaunch, and the service refuses a second send.
    locked: str = ""

    @classmethod
    def from_value(cls, value: Any) -> CardAction:
        c = _object(value)
        slot = None
        box = c.get("slot")
        if isinstance(box, dict):
            start, end = lenient_double(box, "start"), lenient_double(box, "end")
            if start is not None and end is not None and end > start:
                slot = ActionSlot(start=start, end=end)
        return cls(method=lenient_string(c, "method") or "", button=lenient_string(c, "button") or "",
                   draft=lenient_string(c, "draft") or "", recipient=lenient_string(c, "recipient") or "",
                   slot=slot, locked=lenient_string(c, "locked") or "")

    @property
    def label(self) -> str:
        """The button's words, never empty."""
        trimmed_button = trimmed(self.button)
        if trimmed_button:
            return trimmed_button
        return {"email_reply": "Send the reply?", "text_reply": "Send the reply?", "reminder": "Add the reminder?",
                "calendar_event": "Add to calendar?", "add_to_day": "Add to my day?",
                "block_time": "Block the time?", "undo_add": "Undo?"}.get(self.method, "Got it")

    @property
    def undo_label(self) -> str:
        """A done card's button undoes something that already happened, so it is not a question."""
        return "Undo"

    @property
    def sends_draft(self) -> bool:
        """Whether the draft is something the person sends, so it opens editable."""
        return self.method == "email_reply" or self.method == "text_reply"

    @property
    def is_unconfirmed(self) -> bool:
        """A reply the service holds locked: it may already have gone out, so the card offers no Send and
        says where to check, as after a send this session couldn't confirm."""
        return self.sends_draft and (self.locked == "unknown" or self.locked == "not_delivered")

    @property
    def locked_line(self) -> str | None:
        """What such a card says; None for any other."""
        if not self.is_unconfirmed:
            return None
        return NOT_DELIVERED_LINE if self.locked == "not_delivered" else unconfirmed_line(self.method)

    @property
    def fire_timeout(self) -> float:
        """How long the app waits for the service to answer a fire. A reply is two round trips to the mail
        program, each allowed 45 seconds, so it gets the room the Brief's reply composer gives its own
        send."""
        return 120 if self.sends_draft else 60

    def primary_step(self, draft_open: bool) -> ActionStep:
        """What the card's main button does now. A reply never sends a draft the person hasn't seen: its
        first tap opens the draft, and Send sits inside the shown draft."""
        return ActionStep.OPEN_DRAFT if self.sends_draft and not draft_open else ActionStep.FIRE

    def primary_label(self, draft_open: bool) -> str:
        """The main button's words for that step: the card's question until the draft is open, then
        "Send"."""
        if not self.sends_draft:
            return self.label
        return "Send" if draft_open else self.label


GROUP_METHOD = "harbor_did"
GROUP_ROWS = 4


@dataclass
class ProactiveCard:
    """One ready-to-fire card: "Before you ask"."""
    id: str = ""
    # The caps line: "OVERDUE · 3 DAYS · MAIL".
    meta: str = ""
    title: str = ""
    # What Harbor did: "I checked… I've drafted…".
    body: str = ""
    why: str = ""
    account: str = ""
    sources: list[CardSource] = field(default_factory=list)
    action: CardAction | None = None
    # For a mail card: the thread's `{message_id, account, account_id}`, when the engine sent one.
    reply_ref: dict[str, str] = field(default_factory=dict)
    # A grouped "Harbor did this" card (service/proactive/autoadd.py group_done): everything Harbor did
    # today, or earlier, as one card. Each member is that thing's own card, and its Undo fires it.
    members: list[ProactiveCard] = field(default_factory=list)
    # Lines for writes Harbor could not confirm ("May have added ...: check your calendar"). No Undo.
    notes: list[str] = field(default_factory=list)
    # The day and time a done card is for ("Fri, Nov 13 at 7 PM"), shown on its row in a group.
    when: str = ""
    # For a reply: what it answers, one line built by the engine from the message itself
    # ("Community meeting — “Can you come Thursday at 5?”"). Empty from an older service.
    context: str = ""
    # When the email or text the card was made from arrived (`received_ts`), so Ready can put it in Today
    # or Earlier when its thread isn't listed. None from an older service or for a card made from no
    # message.
    received_ts: float | None = None

    GROUP_METHOD: ClassVar[str] = GROUP_METHOD
    GROUP_ROWS: ClassVar[int] = GROUP_ROWS

    @property
    def is_group(self) -> bool:
        return self.action is not None and self.action.method == GROUP_METHOD

    @classmethod
    def from_value(cls, value: Any) -> ProactiveCard:
        c = _object(value)
        action = None
        if "action" in c:
            try:
                action = CardAction.from_value(c["action"])
            except Undecodable:
                action = None
        received = lenient_double(c, "received_ts")
        return cls(id=lenient_string(c, "id") or "", meta=lenient_string(c, "meta") or "",
                   title=lenient_string(c, "title") or "", body=lenient_string(c, "body") or "",
                   why=lenient_string(c, "why") or "", account=lenient_string(c, "account") or "",
                   sources=lossy_list(c, "sources", CardSource.from_value) or [],
                   action=action, reply_ref=lenient_ref(c, "reply_ref"),
                   members=lossy_list(c, "members", ProactiveCard.from_value) or [],
                   notes=[n for n in (lossy_list(c, "notes", _string_row) or []) if n],
                   when=lenient_string(c, "when") or "", context=lenient_string(c, "context") or "",
                   received_ts=received if received is not None and math.isfinite(received) and received > 0
                   else None)

    @property
    def chip_title(self) -> str:
        """The card's name on a chip under the one shown."""
        return capitalized(self.meta_line) if not self.title else self.title

    @property
    def harbor_did_this(self) -> bool:
        """A "Harbor did this" card: Harbor already added the event or reminder, and the button undoes it."""
        return (self.action is not None and self.action.method == "undo_add") or self.is_group

    @staticmethod
    def did_this_line(meta: str) -> str:
        """The meta line of a "Harbor did this" card says who acted: "HARBOR DID THIS · CALENDAR"."""
        # "ADDED · CALENDAR" names the place after the dot; a plain "REMINDER" is the place itself.
        parts = [trimmed(p).upper() for p in meta.split("·") if p != ""]
        place = " · ".join(parts[1:]) if len(parts) > 1 else (parts[0] if parts else "")
        return "HARBOR DID THIS" if place == "" or place == "DONE" else "HARBOR DID THIS · " + place

    @property
    def meta_line(self) -> str:
        """The meta line, uppercased; built from the first source when the engine sent none."""
        if self.harbor_did_this:
            return ProactiveCard.did_this_line(self.meta)
        stripped = trimmed(self.meta)
        if stripped:
            return stripped.upper()
        kind = _timeline().source_name(self.sources[0].kind) if self.sources else ""
        return "BEFORE YOU ASK" if kind == "" else kind.upper()


def capitalized(text: str) -> str:
    """Foundation's `capitalized`: each word's first letter up, the rest down."""
    return re.sub(r"\w+(?:['’]\w+)*", lambda m: m.group(0)[:1].upper() + m.group(0)[1:].lower(), text)


@dataclass
class ProactiveTodo:
    """One to-do, from any source."""
    id: str = ""
    title: str = ""
    # "mail", "messages", "calendar", "reminders" or "notes".
    source: str = ""
    account: str = ""
    who: str = ""
    quote: str = ""
    due_ts: float | None = None
    due_label: str = ""
    kind: str = ""
    done: bool = False
    card_id: str | None = None
    # What Clear sends back (cycle.item_fingerprint); empty from an older service.
    fingerprint: str = ""
    # The email or conversation it was made from: its thread's id is "thread:" + ref, its card's source
    # carries it. Empty from an older service and for rule-made to-dos.
    ref: str = ""
    # A dated reminder Mark done can complete.
    can_complete: bool = False
    # The ask it is about now (the conversation and its latest incoming message): someone writing again
    # keeps the id and changes this (BriefTodoMark). Empty for a rule-made to-do and from an older service.
    ask: str = ""
    # The service added it to Day for the ask it is about now (cycle.snapshot's added_to_day): kept across a
    # relaunch, unlike the Brief's own marks.
    added_to_day: bool = False
    # Set for a row the Brief took from Day (DayTimeline.brief_tasks), which the engine never sent: a planner
    # task its check completes (TodayModel.edit), or a Needs you reminder its Mark done completes. Never
    # decoded.
    plan_task_id: str | None = None
    need_id: str | None = None

    @classmethod
    def from_value(cls, value: Any) -> ProactiveTodo:
        c = _object(value)
        card_id = lenient_string(c, "card_id")
        return cls(id=lenient_string(c, "id") or "", title=lenient_string(c, "title") or "",
                   source=lenient_string(c, "source") or "", account=lenient_string(c, "account") or "",
                   who=lenient_string(c, "who") or "", quote=lenient_string(c, "quote") or "",
                   due_ts=_finite(lenient_double(c, "due_ts")), due_label=lenient_string(c, "due_label") or "",
                   kind=lenient_string(c, "kind") or "", done=bool(lenient_bool(c, "done")),
                   card_id=card_id if card_id else None,
                   fingerprint=lenient_string(c, "fingerprint") or "", ref=lenient_string(c, "ref") or "",
                   can_complete=bool(lenient_bool(c, "can_complete")), ask=lenient_string(c, "ask") or "",
                   added_to_day=bool(lenient_bool(c, "added_to_day")))

    @property
    def action_row(self) -> NeedsYouRow:
        """Its trailing × (NeedsYouActionsModel): Clear for every to-do, Mark done only for an open dated
        reminder. A Day reminder answers on the Needs you route (the one Day's own Done uses) under its own
        id."""
        return NeedsYouRow(id=self.need_id if self.need_id is not None else self.id, label=None,
                           text=self.title, overdue=False,
                           fingerprint=self.fingerprint if self.fingerprint else None,
                           can_complete=self.can_complete and not self.done and self.source == "reminders",
                           route=TODO_ROUTE if self.need_id is None else NEEDS_YOU_ROUTE)

    @classmethod
    def from_day(cls, task: Any, fingerprint: str = "", can_complete: bool = False) -> ProactiveTodo:
        """A row for what Day holds that the to-do list doesn't (DayTimeline.brief_tasks). `fingerprint` and
        `can_complete` come from the workspace's Needs you item of the same id, when it lists one."""
        return cls(id=task.id, title=task.title, source="harbor" if task.need_id is None else "reminders",
                   who=task.note, due_ts=task.due, due_label=task.due_label,
                   kind="task" if task.need_id is None else "", fingerprint=fingerprint,
                   can_complete=can_complete, plan_task_id=task.task_id, need_id=task.need_id)

    @property
    def shown_who(self) -> str:
        """Who it is from as a row shows it ("Sam in a group of 3 (…)", not "Sam in of 3 (…)"); `who` stays
        as the service sent it (BriefPlate.who)."""
        return _who(self.who)

    @property
    def day_input(self) -> DayTodoInput:
        """As the Day tab's timeline takes it."""
        return DayTodoInput(id=self.id, title=self.title, source=self.source, who=self.shown_who,
                            due=self.due_ts, due_label=self.due_label, kind=self.kind, done=self.done)

    @property
    def can_add_to_day(self) -> bool:
        """A calendar event is already on the Day, and a row taken from Day is on it; anything else can be
        added to it."""
        return self.source != "calendar" and self.plan_task_id is None and self.need_id is None


def clean_gist(raw: str | None) -> str | None:
    """Trimmed; None for none or blank."""
    text = trimmed(raw or "")
    return text if text else None


@dataclass
class ProactiveThread:
    """One mail thread or text conversation, summarized."""
    id: str = ""
    # "mail" or "messages".
    source: str = ""
    account: str = ""
    who: str = ""
    title: str = ""
    summary: str = ""
    needs_reply: bool = False
    received_ts: float | None = None
    # What the reply composer drafts from: `{message_id, account, account_id}`, each optional.
    reply_ref: dict[str, str] = field(default_factory=dict)
    # What Clear sends back (cycle.item_fingerprint); empty from an older service.
    fingerprint: str = ""
    # When a deadline the email names is due (the service's "deadline" attention); None for none and from an
    # older service.
    deadline_ts: float | None = None
    # The service's one-sentence gist for the Emails board's row (no sender in it); None when it sent none, a
    # blank one or not a string.
    gist: str | None = None
    # Linux only: its mailbox is linked but isn't Google's, so there is no Gmail page to open.
    not_google: bool = field(default=False, metadata={"vector": False})

    def __post_init__(self) -> None:
        self.gist = clean_gist(self.gist)

    @classmethod
    def from_value(cls, value: Any) -> ProactiveThread:
        c = _object(value)
        return cls(id=lenient_string(c, "id") or "", source=lenient_string(c, "source") or "",
                   account=lenient_string(c, "account") or "", who=lenient_string(c, "who") or "",
                   title=lenient_string(c, "title") or "", summary=lenient_string(c, "summary") or "",
                   needs_reply=bool(lenient_bool(c, "needs_reply")),
                   received_ts=_finite(lenient_double(c, "received_ts")), reply_ref=lenient_ref(c, "reply_ref"),
                   fingerprint=lenient_string(c, "fingerprint") or "",
                   deadline_ts=_finite(lenient_double(c, "deadline_ts")), gist=lenient_str(c, "gist"))

    @property
    def shown_who(self) -> str:
        """Who it is from as a row shows it (BriefPlate.who); `who` stays as sent."""
        return _who(self.who)

    @property
    def action_row(self) -> NeedsYouRow:
        """Its trailing ×: Clear only. Nothing is marked read or answered."""
        return NeedsYouRow(id=self.id, label=None, text=self.title if not self.who else self.who + ": " + self.title,
                           overdue=False, fingerprint=self.fingerprint if self.fingerprint else None,
                           route=THREAD_ROUTE)

    @property
    def is_organization(self) -> bool:
        """From a team, company or mailer rather than a person, by its name."""
        name = self.who.lower()
        if not name:
            return False
        words = ["team", "inc", "llc", "noreply", "no-reply", "support", "newsletter", "news", "notification",
                 "events", "office", "admissions", "department", "university", "store", "billing", "digest",
                 "updates"]
        return any(w in name for w in words)

    @property
    def can_reply(self) -> bool:
        """Mail threads with a reference can be answered from the Brief."""
        return self.source in ("mail", "email") and (self.reply_ref.get("message_id") or "") != ""

    @property
    def reply_account(self) -> str:
        """The account the reply goes out from: the reference's, else the thread's."""
        return self.reply_ref.get("account") or self.account

    @property
    def reference(self) -> str:
        """A plain reference for Ask: the message id."""
        return self.reply_ref.get("message_id") or ""

    @property
    def line(self) -> str:
        """The line shown collapsed: the summary, else the subject."""
        return self.title if not self.summary else self.summary


@dataclass
class ProactiveState:
    """`workspace.proactive`."""
    # "ready", "working" or "unavailable".
    state: str = "ready"
    as_of: float | None = None
    progress: Progress | None = None
    accounts: list[str] = field(default_factory=list)
    # The owner's own bucket: this computer's texts, notes, reminders, calendar and mail. Linked Google
    # accounts only ever carry their own mail and calendar.
    owner_id: str = "me"
    owner_label: str = ""
    # A 2–3 sentence overview of the day.
    summary: str = ""
    # One sentence for the top of the Brief; else the summary's first.
    lede: str = ""
    # Why there is nothing yet, when the engine hasn't read anything.
    reason: str = ""
    # The sources the service says Harbor couldn't read (cycle.honest).
    unread: list[str] = field(default_factory=list)
    # Linked Google accounts whose mail Harbor read recently: connected (not expired or failing) with a
    # fresh sync. Mail counts as read through them, and only through them.
    mail_read_by: list[str] = field(default_factory=list)
    # Connected Google accounts Harbor couldn't check: while any is listed, mail is only partly read and
    # never an all-clear.
    mail_unread_by: list[str] = field(default_factory=list)
    # Why each of those wasn't checked: "reconnect" or "syncing".
    mail_unread_reasons: dict[str, str] = field(default_factory=dict)
    # Linux only: for each "locked" one, the sentence on what to do.
    mail_locked: dict[str, str] = field(default_factory=dict, metadata={"vector": False})
    # Linux only: the linked mailboxes that aren't Google's.
    mail_elsewhere: list[str] = field(default_factory=list, metadata={"vector": False})
    stats: Stats | None = None
    # Harbor is catching the Brief up after a long absence, so what shows is from before.
    updating: bool = False
    # Back after a long gap, the Brief's sources are still coming in: what shows is partial, and no row may
    # give an all-clear yet.
    building: bool = False
    # The sources not in yet: "email", "messages", "calendar", "reminders", "day", "drafts".
    building_for: list[str] = field(default_factory=list)
    # Past the wait's timeout, the sources that still haven't come in.
    late: list[str] = field(default_factory=list)
    cards: list[ProactiveCard] = field(default_factory=list)
    todos: list[ProactiveTodo] = field(default_factory=list)
    threads: list[ProactiveThread] = field(default_factory=list)

    @classmethod
    def from_value(cls, value: Any) -> ProactiveState:
        """Never fails: anything that isn't an object reads as unavailable, with nothing in it."""
        out = cls(state="unavailable")
        c = value
        if not isinstance(c, dict):
            return out
        out.state = lenient_string(c, "state") or "unavailable"
        out.as_of = lenient_double(c, "as_of")
        box = c.get("progress")
        if isinstance(box, dict):
            out.progress = Progress(done=lenient_int(box, "done") or 0, total=lenient_int(box, "total") or 0)
        out.accounts = _strings(c, "accounts") or []
        out.lede = lenient_string(c, "lede") or ""
        out.reason = lenient_string(c, "reason") or ""
        out.unread = _strings(c, "unread") or []
        out.mail_read_by = _strings(c, "mail_read_by") or []
        out.mail_unread_by = _strings(c, "mail_unread_by") or []
        reasons = c.get("mail_unread_reasons")
        out.mail_unread_reasons = (dict(reasons) if isinstance(reasons, dict)
                                   and all(isinstance(v, str) for v in reasons.values()) else {})
        locked = c.get("mail_locked")
        if isinstance(locked, dict):
            out.mail_locked = {a: v for a, v in locked.items() if isinstance(v, str)}
        owner = c.get("owner")
        if isinstance(owner, dict):
            out.owner_id = lenient_string(owner, "id") or "me"
            out.owner_label = lenient_string(owner, "label") or ""
        box = c.get("stats")
        if isinstance(box, dict):
            stats = Stats(read=lenient_int(box, "read") or 0, found=lenient_int(box, "found") or 0,
                          drafted=lenient_int(box, "drafted") or 0, filtered=lenient_int(box, "filtered") or 0,
                          as_of=lenient_double(box, "as_of"))
            cut = box.get("cut")
            if isinstance(cut, dict):
                for key in cut:
                    n = lenient_int(cut, key)
                    if n is not None and n > 0:
                        stats.cut[key] = n
            rows = lossy_list(box, "filtered_rows", FilteredRow.from_value)
            stats.filtered_rows = None if rows is None else [r for r in rows if r.sender or r.title]
            out.stats = stats
        out.summary = lenient_string(c, "summary") or ""
        out.updating = bool(lenient_bool(c, "updating"))
        out.building = bool(lenient_bool(c, "building"))
        out.building_for = _strings(c, "building_for") or []
        out.late = _strings(c, "late") or []
        out.cards = [x for x in (lossy_list(c, "cards", ProactiveCard.from_value) or []) if x.id]
        out.todos = [x for x in (lossy_list(c, "todos", ProactiveTodo.from_value) or []) if x.id and x.title]
        out.threads = [x for x in (lossy_list(c, "threads", ProactiveThread.from_value) or []) if x.id]
        out.mail_elsewhere = _strings(c, "mail_elsewhere") or []
        elsewhere = {a.casefold() for a in out.mail_elsewhere}
        for thread in out.threads:
            thread.not_google = thread.account.casefold() in elsewhere
        return out

    @property
    def unchecked_mail(self) -> UncheckedMail:
        return UncheckedMail.from_unread_by(self.mail_unread_by, self.mail_unread_reasons, self.mail_locked)

    @property
    def is_working(self) -> bool:
        return self.state == "working"

    @property
    def is_unavailable(self) -> bool:
        return self.state != "ready" and self.state != "working"

    @property
    def has_read_nothing(self) -> bool:
        """"Ready" with nothing read and no account is a cycle that never read anything (no source could be
        opened), not an all-clear."""
        read = self.stats.read if self.stats is not None else 0
        return (self.state == "ready" and read == 0 and not self.accounts and not self.cards
                and not self.todos and not self.threads)

    # -- Honesty about unread sources

    def unread_sources(self, coverage: list[SourceAccess]) -> list[SourceAccess]:
        """The day's sources Harbor couldn't read, from the workspace's coverage (`source_coverage`), in
        reading order. Mail follows SourceAccess.mail: read through a connected Google account
        (`mail_read_by`) counts, and any account left unchecked (`mail_unread_by`) makes mail only partly
        read."""
        out: list[SourceAccess] = []
        for source in ("calendar", "reminders", "email", "messages"):
            access = next((a for a in coverage if a.source == source), None)
            if access is None:
                continue
            if source == "email":
                access = SourceAccess.mail(access, self.mail_read_by, self.unchecked_mail)
            if not access.readable:
                out.append(access)
        return out

    def todo_line_unread(self, unread: list[SourceAccess]) -> str:
        """The collapsed to-do row, honest about what couldn't be read."""
        open_todos = [t for t in self.todos if not t.done]
        if not open_todos and unread:
            return "No to-dos in what Harbor could read" if not self.todos else "All to-dos done in what Harbor could read"
        return self.todo_line

    # -- Presentation

    @property
    def headline(self) -> str | None:
        """The Brief's one sentence: the engine's lede, else the summary's first sentence; None when it sent
        neither."""
        lede = trimmed(self.lede)
        if lede:
            return first_sentence(lede)
        summary = trimmed(self.summary)
        return None if not summary else first_sentence(summary)

    @property
    def work_line(self) -> str | None:
        """"Harbor read 132 emails and texts · skipped 120 newsletters · found 3 things · drafted 1 reply";
        None without stats or when nothing was read."""
        return self.work_line_for(False)

    def work_line_for(self, short: bool) -> str | None:
        """The work line; `short` leaves out what was found, for a row it shares."""
        stats = self.stats
        if stats is None or stats.read <= 0:
            return None
        parts = [f"Harbor read {stats.read} email{'' if stats.read == 1 else 's'} and texts"]
        if stats.filtered > 0:
            parts.append(f"skipped {stats.filtered} newsletter{'' if stats.filtered == 1 else 's'}")
        if not short:
            parts.append(f"found {stats.found} thing{'' if stats.found == 1 else 's'}")
        if stats.drafted > 0:
            parts.append(f"drafted {stats.drafted} repl{'y' if stats.drafted == 1 else 'ies'}")
        return " · ".join(parts)

    @property
    def foot_line(self) -> str | None:
        """The Brief's footer: "Harbor read 49 · skipped 3 · found 3"; the whole work line is its tooltip.
        None before anything was read."""
        stats = self.stats
        if stats is None or stats.read <= 0:
            return None
        parts = [f"Harbor read {stats.read}"]
        if stats.filtered > 0:
            parts.append(f"skipped {stats.filtered}")
        parts.append(f"found {stats.found}")
        return " · ".join(parts)

    @property
    def todo_line(self) -> str:
        """The collapsed to-do row: "4 to-dos · Readings ×2, Worksheet 3". Open to-dos only; the same title
        twice is counted once with ×n."""
        open_todos = [t for t in self.todos if not t.done]
        if not open_todos:
            return "No to-dos" if not self.todos else "All to-dos done"
        order: list[str] = []
        counts: dict[str, list] = {}
        for todo in open_todos:
            key = _timeline().todo_key(todo.title)
            if key in counts:
                counts[key][1] += 1
            else:
                order.append(key)
                counts[key] = [todo.title, 1]
        names = [f"{counts[k][0]} ×{counts[k][1]}" if counts[k][1] > 1 else counts[k][0] for k in order]
        return f"{len(open_todos)} to-do{'' if len(open_todos) == 1 else 's'} · " + ", ".join(names)

    @property
    def people_line(self) -> str:
        """The collapsed mail-and-texts row: "Mail and texts · Ed, Mom, Corin, +3", people waiting on a reply
        first."""
        names: list[str] = []
        for thread in self.ordered_threads:
            name = _trim_inline(thread.who)
            if name and name not in names:
                names.append(name)
        if not names:
            return "Mail and texts · nothing new"
        shown = ", ".join(names[:3])
        return "Mail and texts · " + shown + (f", +{len(names) - 3}" if len(names) > 3 else "")

    @property
    def progress_label(self) -> str:
        """"Reading 12 of 40…" while the engine works."""
        if self.progress is None or self.progress.total <= 0:
            return "Reading your mail and texts…"
        return f"Reading {min(self.progress.done, self.progress.total)} of {self.progress.total}…"

    @property
    def progress_fraction(self) -> float | None:
        """0…1 for a progress bar, or None when the engine hasn't said how far."""
        if self.progress is None or self.progress.total <= 0:
            return None
        return min(1.0, max(0.0, self.progress.done / self.progress.total))

    def belongs(self, account: str, to: str | None) -> bool:
        """Whether an item tagged `account` belongs to the chosen account. No choice shows everything; an
        untagged item (this computer's texts, reminders, notes) belongs to the owner's own bucket."""
        if to is None:
            return True
        owner = self.owner_id if account == "" else account
        return owner.lower() == to.lower()

    def only(self, chosen: str | None) -> ProactiveState:
        """The same state with only the chosen account's cards, to-dos and threads."""
        if chosen is None:
            return self
        return replace(self, cards=[c for c in self.cards if self.belongs(c.account, chosen)],
                       todos=[t for t in self.todos if self.belongs(t.account, chosen)],
                       threads=[t for t in self.threads if self.belongs(t.account, chosen)])

    @property
    def ordered_todos(self) -> list[ProactiveTodo]:
        """To-dos in the order to do them: open first, soonest due first, undated last; done ones keep their
        place at the bottom."""
        ranked = sorted(enumerate(self.todos), key=lambda p: (p[1].done, math.inf if p[1].due_ts is None
                                                              else p[1].due_ts, p[0]))
        return [t for _, t in ranked]

    @property
    def ordered_threads(self) -> list[ProactiveThread]:
        """Threads in the order they need you: a reply first, then people before organizations, then newest
        first."""
        ranked = sorted(enumerate(self.threads), key=lambda p: (not p[1].needs_reply, p[1].is_organization,
                                                                -(p[1].received_ts or 0), p[0]))
        return [t for _, t in ranked]

    def chip_name(self, account: str) -> str:
        """A short chip name for an account: the part before the @, unless two accounts share it."""
        if account == self.owner_id:
            return "You" if not self.owner_label else self.owner_label

        def local_of(text: str) -> str:
            pieces = [p for p in text.split("@") if p]
            return pieces[0] if pieces else text

        local = local_of(account)
        clashes = len([a for a in self.accounts if local_of(a) == local]) > 1
        return account if clashes or local == "" else local


def decode_state(json: str) -> ProactiveState | None:
    """The state from the service's JSON text; None when the text is not JSON."""
    try:
        value = _json.loads(json, parse_constant=_refuse)
    except (ValueError, TypeError, RecursionError):
        return None
    return ProactiveState.from_value(value)


def _refuse(constant: str) -> Any:
    raise ValueError(constant)


def decode_card(json: str) -> ProactiveCard | None:
    try:
        return ProactiveCard.from_value(_json.loads(json, parse_constant=_refuse))
    except (ValueError, TypeError, RecursionError, Undecodable):
        return None


def decode_thread(json: str) -> ProactiveThread | None:
    try:
        return ProactiveThread.from_value(_json.loads(json, parse_constant=_refuse))
    except (ValueError, TypeError, RecursionError, Undecodable):
        return None


def decode_todo(json: str) -> ProactiveTodo | None:
    try:
        return ProactiveTodo.from_value(_json.loads(json, parse_constant=_refuse))
    except (ValueError, TypeError, RecursionError, Undecodable):
        return None


def first_sentence(text: str) -> str:
    """Up to the first sentence end (". ", "! ", "? ") that isn't inside a number like "2.5" or a clock
    like "4:15"; the whole text when there's none."""
    i = 0
    while i < len(text) - 1:
        if text[i] in ".!?" and text[i + 1] == " ":
            # "Dr. Lee", "St. Mary's": a title's period isn't an end.
            words = [w for w in text[:i].split(" ") if w]
            before = words[-1].lower() if words else ""
            abbreviation = text[i] == "." and before in ("dr", "mr", "mrs", "ms", "st", "prof", "jr", "sr", "vs",
                                                         "e.g", "i.e")
            if not abbreviation:
                return text[:i + 1]
        i += 1
    return text


def attention_empty_line(unread: list[SourceAccess]) -> str | None:
    """The mail-and-texts list's line when it lists nothing: an all-clear only once both were read; None
    otherwise (the unread rows say why)."""
    if any(a.source == "email" or a.source == "messages" for a in unread):
        return None
    return "Nothing in your inbox or texts needs you."


def empty_day_line(calendar_unread: bool, earlier_today: int = 0) -> str:
    """The calendar row's line when nothing is left on today (BriefPlate.calendar_line)."""
    from .brief_summary import BriefPlate
    return BriefPlate.calendar_line(upcoming=[], all_day=[], earlier_today=earlier_today,
                                    calendar_unread=calendar_unread)


# ---- What the service said about a fire ------------------------------------------------------------

NOT_DELIVERED_LINE = "Your messages show it as Not Delivered. Check your messages before trying again."


def unconfirmed_line(method: str) -> str:
    """What a reply card says when nothing answered whether it was sent."""
    if method == "text_reply":
        return "Harbor couldn't confirm the text. Check your messages before trying again."
    return "Harbor couldn't confirm the reply. Check your mail before trying again."


@dataclass(frozen=True)
class RefusalRetry:
    """Nothing happened. The reason, and the button to try again."""
    CASE: ClassVar[str] = "retry"
    value: str


@dataclass(frozen=True)
class RefusalConfirm:
    """Nothing was sent: the mail program reported other recipients than the card showed. The card shows
    them, and Send waits for a fresh tap."""
    CASE: ClassVar[str] = "confirm"
    value: str


@dataclass(frozen=True)
class RefusalUnconfirmed:
    """A reply that may have gone out. The same send is never offered again."""
    CASE: ClassVar[str] = "unconfirmed"
    value: str


Refusal = Union[RefusalRetry, RefusalConfirm, RefusalUnconfirmed]


def _as_bool(value: Any) -> bool | None:
    """Swift's `as? Bool` over parsed JSON: a boolean, or the number 0 or 1."""
    if isinstance(value, bool):
        return value
    if _is_number(value) and value in (0, 1):
        return bool(value)
    return None


def _is_sentence(text: str) -> bool:
    """Words for a person, not a code like "recipients_changed" or "KeyError"."""
    return " " in text


GMAIL_LINK = "https://mail.google.com/mail/u/"


def own_email_link(value: Any) -> str | None:
    """The link to an email, only in the one shape the service builds for Linux. Anything else (a file, a Mac's
    message:// link, another site) opens nothing."""
    return value if isinstance(value, str) and value.startswith(GMAIL_LINK) else None


@dataclass(frozen=True)
class ProactiveOutcome:
    """What the service said about a fire, dismiss or to-do change."""
    ok: bool
    message: str
    # "open_in_calendar", "open_in_gmail", … when the engine handed the step back.
    handoff: str = ""
    url: str = ""
    # The service's word for how a fire ended ("sent", "confirm", "refused", "unknown", "locked", "blocked",
    # …); empty when it sent none.
    status: str = ""
    # A reply that also promised a calendar hold went out, but the hold wasn't added (the service's
    # `event.ok` is false). The send stands, so `ok` does too.
    event_failed: bool = False

    HOLD_FAILED_LINE: ClassVar[str] = "Sent, but not added to your calendar"

    def done_line(self, handed_back: bool) -> str:
        """What a card says once its fire went through: the service's sentence, else "Opened to finish" for a
        step handed back, else "Done". A reply whose calendar hold wasn't added says so instead, never
        "Done"."""
        if self.event_failed:
            return self.HOLD_FAILED_LINE
        if self.message:
            return self.message
        return "Opened to finish" if handed_back else "Done"

    @staticmethod
    def done_warns(line: str) -> bool:
        """Whether a card's done line is a warning rather than a success: the reply went out but its calendar
        hold didn't. Drawn with the attention mark."""
        return line == ProactiveOutcome.HOLD_FAILED_LINE

    @classmethod
    def from_value(cls, obj: Any) -> ProactiveOutcome:
        if not isinstance(obj, dict):
            obj = {}
        error = obj.get("error") if isinstance(obj.get("error"), str) else ""
        said = _as_bool(obj.get("ok"))
        ok = said if said is not None else error == ""
        strings = [obj.get(k) for k in ("detail", "message", "error")]
        message = next((s for s in strings if isinstance(s, str) and s), "")
        handoff = next((s for s in (obj.get("result"), obj.get("handoff")) if isinstance(s, str)
                        and s.startswith("open_")), "")
        url = next((s for s in (obj.get("open_url"), obj.get("url")) if isinstance(s, str) and s), "")
        url = own_email_link(url) or ""
        if not ok and not _is_sentence(message):
            # A reply that wasn't sent names a code in `error` ("recipients_changed", "unconfirmed") and says
            # it in `result`. A card never shows the code.
            result = obj.get("result") if isinstance(obj.get("result"), str) else ""
            message = result if _is_sentence(result) and not result.startswith("open_") else ""
        event = obj.get("event")
        event_failed = isinstance(event, dict) and _as_bool(event.get("ok")) is False
        status = obj.get("status") if isinstance(obj.get("status"), str) else ""
        return cls(ok=ok, message=message, handoff=handoff, url=url, status=status, event_failed=event_failed)

    @classmethod
    def parse(cls, data: str) -> ProactiveOutcome:
        """A 2xx reply is a success unless it says `ok: false` (or names an error). Text that is not a JSON
        object is a bare success."""
        try:
            obj = _json.loads(data, parse_constant=_refuse)
        except (ValueError, TypeError, RecursionError):
            obj = {}
        return cls.from_value(obj)

    def refusal(self, method: str) -> Refusal:
        """How a card takes this outcome when it isn't `ok`. `method` is the card's own ("email_reply",
        "text_reply", "reminder", …): only a reply can be waiting for a confirm, or be out with no answer."""
        reply = method == "email_reply" or method == "text_reply"
        if reply and self.status == "confirm":
            return RefusalConfirm(self.message if self.message
                                  else "The recipients changed. Check them, then tap Send to confirm.")
        if reply and self.status in ("unknown", "locked", "not_delivered"):
            fallback = NOT_DELIVERED_LINE if self.status == "not_delivered" else unconfirmed_line(method)
            return RefusalUnconfirmed(self.message if self.message else fallback)
        return RefusalRetry(self.message if self.message else "That didn't go through. Try again.")


def never_reached(code: str) -> bool:
    """Whether a fire's error proves the request never reached the service (nothing was listening, or there
    was no address to ask), so nothing can have been sent. A timeout or a dropped connection proves nothing:
    the service may still be sending. `code` names the error the way the app's URL errors do."""
    return code in ("cannotConnectToHost", "cannotFindHost", "badURL")


# ---- Marks the person made, ahead of the next plan -------------------------------------------------

@dataclass(frozen=True)
class BriefTodoMark:
    """A check-off or Add to Day made here, shown ahead of the next plan. A to-do is named by its
    conversation, so the mark holds for the ask it was made on, as the service's own done mark does:
    someone writing again is a new ask, and the plan's word stands for it. A mark or a to-do with no ask
    holds by id."""
    # Checked off (or added to Day), or not.
    value: bool
    # The to-do's ask when it was marked (ProactiveTodo.ask).
    ask: str = ""

    @classmethod
    def made(cls, value: bool, todo: ProactiveTodo | None) -> BriefTodoMark:
        return cls(value=value, ask=todo.ask if todo is not None else "")

    def holds(self, todo: ProactiveTodo) -> bool:
        """Whether the mark is about the to-do as the plan lists it now."""
        return self.ask == "" or todo.ask == "" or self.ask == todo.ask

    @staticmethod
    def state(mark: BriefTodoMark | None, of: ProactiveTodo, plan: bool) -> bool:
        """A to-do's state: its mark while that holds, else what the plan says."""
        if mark is None or not mark.holds(of):
            return plan
        return mark.value

    @staticmethod
    def held(marks: dict[str, BriefTodoMark], listed: list[ProactiveTodo]) -> set[str]:
        """The ids marked on whose mark holds for the plan's to-do of that id; an id the plan doesn't list
        keeps its mark."""
        out: set[str] = set()
        for id_, mark in marks.items():
            if not mark.value:
                continue
            todo = next((t for t in listed if t.id == id_), None)
            if todo is not None and not mark.holds(todo):
                continue
            out.add(id_)
        return out


@dataclass(frozen=True)
class BriefKeptCard:
    """A card fired from the Brief, kept on it after the service drops it. A fired card leaves the service's
    store at once and the next read of the plan no longer lists it, while the card still asks its one
    question (ActForConsent) or says its calendar hold failed. Kept, it stays in its place until let go."""
    card: ProactiveCard
    # The ids listed before it when it was fired.
    before: list[str]

    @classmethod
    def make(cls, card: ProactiveCard, listed: list[str]) -> BriefKeptCard:
        before: list[str] = []
        for id_ in listed:
            if id_ == card.id:
                break
            before.append(id_)
        return cls(card=card, before=before)

    @staticmethod
    def merged(cards: list[ProactiveCard], kept: list[BriefKeptCard],
               belongs: Callable[[ProactiveCard], bool]) -> list[ProactiveCard]:
        """The plan's cards with each kept card the plan no longer lists, and that belongs to the chosen
        account, back after the last card listed before it (else first)."""
        out = list(cards)
        for held in sorted(kept, key=lambda k: (len(k.before), k.card.id)):
            if not belongs(held.card) or any(c.id == held.card.id for c in out):
                continue
            at = 0
            for index in range(len(out) - 1, -1, -1):
                if out[index].id in held.before:
                    at = index + 1
                    break
            out.insert(at, held.card)
        return out


# ---- Lists --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PlateTodo:
    """A to-do on the Brief's "On your plate" list."""
    CASE: ClassVar[str] = "todo"
    value: ProactiveTodo

    @property
    def id(self) -> str:
        return "todo:" + self.value.id

    @property
    def is_school(self) -> bool:
        return False


@dataclass(frozen=True)
class PlateSchool:
    """School work on the same list (R6)."""
    CASE: ClassVar[str] = "school"
    value: StudyDaySummary.Due

    @property
    def id(self) -> str:
        return "school:" + (self.value.title if self.value.id == "" else self.value.id)

    @property
    def is_school(self) -> bool:
        return True


PlateItem = Union[PlateTodo, PlateSchool]


def plate(todos: list[ProactiveTodo], school: list[StudyDaySummary.Due], is_done: Callable[[ProactiveTodo], bool],
          now: float, day_start: float, today_end: float, tomorrow_end: float,
          named: list[str] | None = None) -> list[PlateItem]:
    """School work and to-dos as one list, most urgent first (BriefPlate.order). `named`: the events the
    calendar line above the list names; a to-do that only restates one of them is left out
    (restates_calendar)."""
    from .brief_summary import BriefPlate
    named = named or []
    items: dict[str, PlateItem] = {}
    entries = []
    for todo in todos:
        if restates_calendar(todo, named):
            continue
        item = PlateTodo(todo)
        items[item.id] = item
        entries.append(BriefPlate.Entry(key=item.id, title=todo.title, due=todo.due_ts,
                                        overdue="overdue" in todo.due_label.lower(), done=is_done(todo)))
    for due in school:
        item = PlateSchool(due)
        if item.id in items:
            continue
        items[item.id] = item
        entries.append(BriefPlate.Entry(key=item.id, title=due.title, due=due.due_ts, all_day=due.all_day))
    ordered = BriefPlate.order(entries, now=now, day_start=day_start, today_end=today_end,
                               tomorrow_end=tomorrow_end)
    return [items[e.key] for e in ordered if e.key in items]


def restates_calendar(todo: ProactiveTodo, named: list[str]) -> bool:
    """Whether a to-do only restates an event the calendar line already names: a calendar event, by its
    title (case and punctuation aside). It is left out of the list, so nothing shows twice in ON YOUR
    PLATE; an event the line doesn't name (tomorrow's, a fourth one today) stays."""
    if not (todo.kind == "event" or todo.source == "calendar"):
        return False
    words = _plate_words()
    key = words.words(todo.title)
    return bool(key) and any(words.words(n) == key for n in named)


def threads_covered_by(threads: list[ProactiveThread], cards: list[ProactiveCard]) -> list[ProactiveThread]:
    """Mail and texts without the ones a reply card already holds: a thread is the card's when the card
    sends a drafted reply and names that thread (its source ref is the thread's item, or its reply
    reference is the thread's message). Everything else stays."""
    refs: set[str] = set()
    messages: set[str] = set()
    for card in cards:
        if card.action is not None and card.action.sends_draft:
            for source in card.sources:
                if source.ref:
                    refs.add(source.ref)
            message = card.reply_ref.get("message_id")
            if message:
                messages.add(message)
    if not refs and not messages:
        return threads
    kept = []
    for thread in threads:
        item = thread.id[len("thread:"):] if thread.id.startswith("thread:") else thread.id
        if item in refs or thread.id in refs:
            continue
        message = thread.reply_ref.get("message_id") or ""
        if message == "" or message not in messages:
            kept.append(thread)
    return kept


# ---- Threads answered from the Brief ---------------------------------------------------------------

class BriefReplied:
    """A thread answered from the Brief (ProactiveActions.replied_threads) leaves the list once its reply is
    closed: while the reply is open its row stays, showing "Sent ✓". Only a send the service verified marks
    it."""

    @staticmethod
    def key(id: str, received_ts: float | None) -> str:
        """What a reply answered: the thread and its latest message. A text conversation keeps its id, so a
        new message from the same person (a later received_ts) is a new key and shows again."""
        return id + "|" + ("" if received_ts is None else repr(float(received_ts)))

    @staticmethod
    def listed(id: str, received_ts: float | None, replied: set[str], replying: str | None) -> bool:
        return BriefReplied.key(id, received_ts) not in replied or replying == id

    @staticmethod
    def kept(replied: set[str], listed: set[str], answered: set[str] | None) -> set[str]:
        """The replied keys still worth keeping: those the Brief lists now (`answered`), or, without that,
        those whose thread is still listed."""
        if answered is not None:
            return replied & answered
        out = set()
        for key in replied:
            bar = key.rfind("|")
            if (listed and key in listed) if bar < 0 else key[:bar] in listed:
                out.add(key)
        return out


def replied_key(id: str, received_ts: float | None) -> str:
    return BriefReplied.key(id, received_ts)


def replied_listed(id: str, received_ts: float | None, replied: set[str], replying: str | None) -> bool:
    return BriefReplied.listed(id, received_ts, replied, replying)


def replied_kept(replied: set[str], listed: set[str], answered: set[str] | None) -> set[str]:
    return BriefReplied.kept(replied, listed, answered)


class EventRow(NamedTuple):
    start: float
    end: float | None
    title: str


def events_same(a: list[EventRow], b: list[EventRow]) -> bool:
    """The rest of today's calendar as the Brief's section is given it, and whether two lists read the same:
    every field, so a moved end time redraws the section without waiting on the next minute or plan load."""
    return len(a) == len(b) and all(x.start == y.start and x.end == y.end and x.title == y.title
                                    for x, y in zip(a, b))


class HeldPlan(NamedTuple):
    key: str
    plan: Any


def hold_key(day: str, zone: str) -> str:
    return day + "|" + zone


def hold_pick(current: Any | None, held: HeldPlan | None, key: str, failed: bool) -> Any | None:
    """What the Brief shows: the current plan, else the held one for this key. Never after a failed read,
    and never for another day or time zone."""
    if current is not None:
        return current
    if failed or held is None or held.key != key:
        return None
    return held.plan


# ---- The Brief while it is still building ---------------------------------------------------------

class BriefBuilding:
    """The Brief while it is still building after a long gap, and after its wait timed out
    (service/proactive/brief_warmup.py)."""
    # One cycle, one status: Analyze now runs this same cycle, so no Analyze now control shows beside it.
    LABEL = "Building your Brief…"
    # A zone or list with nothing in it yet: never "nothing needs you".
    EMPTY_LINE = "Still building · this fills in as your sources come in."

    @staticmethod
    def names(ids: list[str]) -> list[str]:
        """Each source's name, in the order given; Day is left out beside Calendar or Reminders (it plans
        from them), and unknown ids are dropped."""
        labels = {"email": "Mail", "messages": "Messages", "calendar": "Calendar", "reminders": "Reminders",
                  "day": "Day", "drafts": "Drafts"}
        planned = "calendar" in ids or "reminders" in ids
        seen: set[str] = set()
        out: list[str] = []
        for id_ in ids:
            if id_ not in labels or (id_ == "day" and planned) or id_ in seen:
                continue
            seen.add(id_)
            out.append(labels[id_])
        return out

    @staticmethod
    def joined(names: list[str]) -> str:
        if not names:
            return ""
        if len(names) == 1:
            return names[0]
        if len(names) == 2:
            return names[0] + " and " + names[1]
        return ", ".join(names[:-1]) + " and " + names[-1]

    @staticmethod
    def waiting_line(ids: list[str]) -> str | None:
        """The row's tooltip while building: "Waiting for Mail and Messages"."""
        names = BriefBuilding.names(ids)
        return None if not names else "Waiting for " + BriefBuilding.joined(names)

    @staticmethod
    def calendar_pending(building: bool, building_for: list[str], late: list[str]) -> bool:
        """Calendar isn't in: still waited for, or late (silent, or missing after the timeout). The calendar
        line then never says the day is empty."""
        return (building and "calendar" in building_for) or "calendar" in late

    @staticmethod
    def late_line(ids: list[str]) -> str | None:
        """After the timeout: what is shown, and what didn't come in."""
        names = BriefBuilding.names(ids)
        if not names:
            return None
        return ("Showing what's here · " + BriefBuilding.joined(names)
                + (" hasn't" if len(names) == 1 else " haven't") + " come in yet")


# ---- READY FOR YOU's pages ------------------------------------------------------------------------

def todo_page_id(id: str) -> str:
    """A to-do's page id, apart from any card's."""
    return "todo:" + id


def message_todos(todos: list[ProactiveTodo], card_ids: set[str],
                  is_open: Callable[[ProactiveTodo], bool]) -> list[ProactiveTodo]:
    """The emails and texts Day's Still to fit used to list: the open to-dos made from mail or texts, each
    once, none a card already shows. One per title, except that different emails or conversations (each its
    own ref) with one title are all kept, so a later deadline is never hidden."""
    timeline = _timeline()
    refs_by_title: dict[str, set[str]] = {}
    out = []
    for todo in todos:
        if not timeline.is_message_source(todo.source) or not is_open(todo):
            continue
        if todo.card_id is not None and todo.card_id in card_ids:
            continue
        key = timeline.todo_key(todo.title)
        if key in refs_by_title:
            refs = refs_by_title[key]
            if not (todo.ref != "" and "" not in refs and todo.ref not in refs):
                continue
        refs_by_title.setdefault(key, set()).add(todo.ref)
        out.append(todo)
    return out


def todo_tag(todo: ProactiveTodo, now: float) -> str:
    """Its tag: OVERDUE, DUE when it has a date, else TO DO."""
    if todo.due_ts is None:
        return "TO DO"
    return "OVERDUE" if todo.due_ts < now else "DUE"


def todo_meta(todo: ProactiveTodo) -> str:
    """"MAIL · TODAY": where it came from and its due line."""
    parts = [_timeline().source_name(todo.source), todo.due_label]
    return " · ".join(p for p in parts if p).upper()


def todo_from(todo: ProactiveTodo) -> str | None:
    """Who sent it, or None."""
    who = _trim_inline(todo.shown_who)
    return None if not who else "From " + who


def todo_did(todo: ProactiveTodo, added_to_day: bool) -> str:
    """What Harbor already did with it."""
    if added_to_day:
        return "Added to your Day"
    source = "this text" if _timeline().source_name(todo.source) == "Texts" else "this email"
    return "Harbor made a to-do from " + source


class PageGroup(str, enum.Enum):
    """Which group a page of Ready's large card is in: what arrived since local midnight, or before it."""
    TODAY = "today"
    EARLIER = "earlier"

    @property
    def title(self) -> str:
        """The switch's word: "Today", "Earlier"."""
        return "Today" if self is PageGroup.TODAY else "Earlier"

    @property
    def meta_word(self) -> str:
        """The meta line's leading word: "NEW · MAIL", "EARLIER · MAIL"."""
        return "NEW" if self is PageGroup.TODAY else "EARLIER"


def page_group(arrived: float | None, now: float, calendar: DayCalendar) -> PageGroup:
    """Today when the source item arrived at or after the start of `now`'s day in `calendar` (its time
    zone); a time still ahead counts as Today. No usable time (missing, zero or less, not finite) is
    Earlier."""
    if arrived is None or not math.isfinite(arrived) or arrived <= 0:
        return PageGroup.EARLIER
    return PageGroup.TODAY if arrived >= calendar.start_of_day(now) else PageGroup.EARLIER


def thread_item(thread: ProactiveThread) -> str:
    """A thread's item id: its id without "thread:" (what a card's source and a to-do's ref carry)."""
    return thread.id[len("thread:"):] if thread.id.startswith("thread:") else thread.id


def arrival_thread(thread: ProactiveThread) -> float | None:
    """When an email or text arrived: its own received time."""
    return thread.received_ts


def arrival_card(card: ProactiveCard, threads: list[ProactiveThread]) -> float | None:
    """When a card's source arrived: the latest received time of the threads it names (a source ref is the
    thread's item, or its reply reference is the thread's message); with none listed, the card's own
    `received_ts` (what the service stamps on a card made from a message); else None (Earlier)."""
    refs = {s.ref for s in card.sources if s.ref}
    message = card.reply_ref.get("message_id") or ""
    times = [t.received_ts for t in threads
             if (thread_item(t) in refs or t.id in refs or (message != "" and t.reply_ref.get("message_id") == message))
             and t.received_ts is not None and math.isfinite(t.received_ts) and t.received_ts > 0]
    if times:
        return max(times)
    own = card.received_ts
    return own if own is not None and math.isfinite(own) and own > 0 else None


def arrival_todo(todo: ProactiveTodo, threads: list[ProactiveThread]) -> float | None:
    """When the email or text a to-do was made from arrived: its thread's received time (by the to-do's
    ref). Its due time is not when it arrived, so a to-do with no listed thread is None."""
    if not todo.ref:
        return None
    times = [t.received_ts for t in threads if (thread_item(t) == todo.ref or t.id == todo.ref)
             and t.received_ts is not None]
    return max(times) if times else None


class HeadPart(enum.Enum):
    """A part of a large card's top row, left to right."""
    TAG = "tag"
    META = "meta"
    GROUP_SWITCH = "groupSwitch"
    PAGER = "pager"
    TRAILING = "trailing"


# How many of the card's own buttons the row keeps room for beside the switch (Later and ✕ on a to-do; ✕
# alone on a card), so the switch and the pager don't shift between a page with one and a page with two.
HEAD_BUTTON_SLOTS = 2


def grouped_meta(group: PageGroup, meta: str) -> str:
    """"NEW · MAIL": the group's word ahead of a page's meta line."""
    rest = meta_after_group(meta)
    return group.meta_word if rest == "" else group.meta_word + " · " + rest


def meta_after_group(meta: str) -> str:
    """A page's meta line as it reads after its group's word. The service starts a fresh item's line with
    "NEW" (service/proactive/prepare.py meta_line), which beside the group's word read "NEW · NEW · MAIL" on
    a Today page and "EARLIER · NEW · MAIL" on an Earlier one. The group's word already says which it is, so
    that leading "NEW" is dropped."""
    parts = meta.split(" · ")
    if parts and _trim_inline(parts[0]).lower() == "new":
        parts.pop(0)
    return " · ".join(parts)


class PageArrival(NamedTuple):
    id: str
    arrived: float | None


class Counter(NamedTuple):
    position: int
    count: int


@dataclass(frozen=True)
class PageGroups:
    """Ready's large card's pages split into Today and Earlier, each in the pages' own order. Turning steps
    through Today then Earlier and wraps, so Next past Today's last page is Earlier's first, Previous before
    Earlier's first is Today's last, Previous on Today's first is Earlier's last (Today's last with Earlier
    empty) and Next on Earlier's last is Today's first (Earlier's first with Today empty).

    On Ready (`grouped`) the Today | Earlier switch shows whenever there is more than one page, even with one
    group empty (its segment then reads "Today 0" and can't be chosen); the counter is within the shown
    page's group; and every page's meta line leads with its group's word, a lone page's too. The Emails tab's
    pager is one plain list (`ungrouped`)."""
    today: list[str]
    earlier: list[str]
    # Ready's Today and Earlier; false for a plain list (the Emails tab).
    grouped: bool = True

    @staticmethod
    def ungrouped(pages: list[str]) -> PageGroups:
        """One plain list: no switch, no group words, a counter over every page."""
        return PageGroups(today=list(pages), earlier=[], grouped=False)

    @staticmethod
    def partition(pages: list[PageArrival], now: float, calendar: DayCalendar) -> PageGroups:
        """A stable partition of `pages` (id, when its source arrived) by `page_group`."""
        today: list[str] = []
        earlier: list[str] = []
        for page in pages:
            (today if page_group(page.arrived, now, calendar) is PageGroup.TODAY else earlier).append(page.id)
        return PageGroups(today=today, earlier=earlier)

    @property
    def order(self) -> list[str]:
        """Every page in turning order: Today's, then Earlier's."""
        return self.today + self.earlier

    @property
    def shows_switch(self) -> bool:
        """The switch shows on Ready whenever there is more than one page, even when every page is in one
        group."""
        return self.grouped and len(self.order) > 1

    def ids_in(self, group: PageGroup) -> list[str]:
        return self.today if group is PageGroup.TODAY else self.earlier

    def is_empty(self, group: PageGroup) -> bool:
        """A group with no pages: its segment shows "Today 0", muted, and does nothing."""
        return not self.ids_in(group)

    def group_of(self, id: str) -> PageGroup | None:
        if id in self.today:
            return PageGroup.TODAY
        if id in self.earlier:
            return PageGroup.EARLIER
        return None

    def first_of(self, group: PageGroup) -> str | None:
        """The page a group's segment shows: its first; None for an empty group."""
        ids = self.ids_in(group)
        return ids[0] if ids else None

    @property
    def opening(self) -> str | None:
        """The page shown with nothing chosen: Today's first, else Earlier's first."""
        order = self.order
        return order[0] if order else None

    def shown(self, hero: str | None, remembered: list[str]) -> str | None:
        """The page to show: the chosen one while it is a page; when it left, the next one still here after
        it in the order it was last shown in (`remembered`), wrapping; else the opening page. Always a page
        that is here, so never in an empty group."""
        here = self.order
        if hero is None:
            return self.opening
        if hero in here:
            return hero
        if hero in remembered:
            at = remembered.index(hero)
            for candidate in remembered[at + 1:] + remembered[:at]:
                if candidate in here:
                    return candidate
        return self.opening

    def step_from(self, id: str, by: int) -> str | None:
        """The page `by` steps away from `id` in turning order, wrapping at either end. An empty group has
        no pages, so a step never lands in it."""
        here = self.order
        if not here:
            return None
        at = here.index(id) if id in here else 0
        return here[(at + by) % len(here)]

    def counter(self, id: str) -> Counter:
        """Where `id` is: 1-based within its group and the group's size on Ready, else within every page."""
        group = self.group_of(id) if self.grouped else None
        lst = self.ids_in(group) if group is not None else self.order
        return Counter((lst.index(id) if id in lst else 0) + 1, len(lst))

    def counter_text(self, id: str) -> str:
        """"2 of 4"."""
        at = self.counter(id)
        return f"{at.position} of {at.count}"

    def counter_label(self, id: str) -> str:
        """"Today, card 2 of 4" on Ready; else "Card 2 of 4"."""
        at = self.counter(id)
        group = self.group_of(id)
        if not self.grouped or group is None:
            return f"Card {at.position} of {at.count}"
        return f"{group.title}, card {at.position} of {at.count}"

    def arrow_label(self, id: str, by: int) -> str:
        """"Next card", or "Next card, Earlier" when the step goes to the other group."""
        base = "Previous card" if by < 0 else "Next card"
        here = self.group_of(id)
        if not self.grouped or here is None:
            return base
        nxt = self.step_from(id, by)
        there = self.group_of(nxt) if nxt is not None else None
        if there is None or there is here:
            return base
        return base + ", " + there.title

    def segment_title(self, group: PageGroup) -> str:
        """A segment's words: "Today 4", "Today 0"."""
        return f"{group.title} {len(self.ids_in(group))}"

    def segment_help(self, group: PageGroup, chosen: bool) -> str:
        """A segment's tooltip: what a tap shows ("Show what arrived before today"), what is showing for the
        chosen one, or why an empty one does nothing."""
        if self.is_empty(group):
            return "Nothing arrived today" if group is PageGroup.TODAY else "Nothing from before today"
        what = "what arrived today" if group is PageGroup.TODAY else "what arrived before today"
        return ("Showing " if chosen else "Show ") + what

    def segment_label(self, group: PageGroup) -> str:
        """A segment's spoken label: "Today, 4 cards"; "Today, no pages" when empty."""
        count = len(self.ids_in(group))
        if count <= 0:
            return f"{group.title}, no pages"
        return f"{group.title}, {count} card" + ("" if count == 1 else "s")

    def meta_group(self, id: str) -> PageGroup | None:
        """The meta line's leading group for `id`: on Ready always (one group or both, one page or many);
        never on a plain list."""
        return self.group_of(id) if self.grouped else None


def head_rows(pages: int, groups: PageGroups, side_by_side: bool) -> list[list[HeadPart]]:
    """The top of a large card, as rows of parts left to right. What it holds depends only on how many pages
    there are, whether Ready is grouped and the panel's layout; never on which group the page shown is in,
    what kind of page it is or how long its meta line is. So a Today page and an Earlier page have the same
    head, with the switch, the pager and the card's own buttons in the same places. Stacked (the full-width
    card): one row. Side by side, the half-width card can't hold the switch, the pager and two buttons on one
    row, so the switch always has the row above."""
    switched = pages > 1 and groups.shows_switch
    row = [HeadPart.TAG, HeadPart.META]
    if switched and not side_by_side:
        row.append(HeadPart.GROUP_SWITCH)
    if pages > 1:
        row.append(HeadPart.PAGER)
    row.append(HeadPart.TRAILING)
    return [[HeadPart.GROUP_SWITCH], row] if switched and side_by_side else [row]


# ---- Analyze now -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class AnalyzeControl:
    """Analyze now's words: its label, tooltip and what a screen reader says, and whether a tap can start a
    cycle."""
    label: str
    help: str
    spoken: str
    enabled: bool
    # The small spinner beside "Analyzing…".
    spinner: bool


ANALYZE_HELP = "Analyze your mail and texts now"


def analyze_control(busy: bool) -> AnalyzeControl:
    """Idle, "Analyze now"; while a cycle runs or a tap is waiting for the engine to pick it up (`busy`),
    "Analyzing…", disabled, so a second tap can't start a second cycle. The header's sparkle reads the same
    words."""
    if busy:
        return AnalyzeControl(label="Analyzing…", help="Harbor is reading your mail and texts",
                              spoken="Analyzing your mail and texts", enabled=False, spinner=True)
    return AnalyzeControl(label="Analyze now", help=ANALYZE_HELP, spoken=ANALYZE_HELP, enabled=True, spinner=False)


def shows_analyze_button(building: bool) -> bool:
    """Whether READY FOR YOU's empty line carries the labelled Analyze now button: wherever a cycle can be
    asked for (nothing read yet, sources unreadable, all clear), but not while the Brief is still being built
    at launch (its sources aren't in; the line says so)."""
    return shows_analyze(building, False)


def shows_analyze(building: bool, busy: bool) -> bool:
    """Whether any Analyze now control shows, labelled or the header's sparkle: never while the Brief is
    building (the first one after setup, or after a long gap) or a cycle is running or about to. That cycle
    is what Analyze now would start, and its own line already says so; a second control beside it reads as a
    second, different thing."""
    return not building and not busy


def empty_line(line: str, with_button: bool) -> str:
    """The empty line beside that button: a sentence pointing at it ("Tap Analyze now.", "Tap ✦ to read your
    mail and texts.") is left out, since the button is right there. Without the button, the line is as
    given."""
    if not with_button:
        return line
    kept = _trim_inline(re.sub(r"\s*Tap (?:Analyze now|✦)[^.!]*[.!]?", "", line, flags=re.IGNORECASE))
    return line if kept == "" else kept


# ---- The Emails tab --------------------------------------------------------------------------------

class ReadyTab(str, enum.Enum):
    """READY FOR YOU's two tabs: what Harbor got ready, and the emails to read."""
    READY = "ready"
    EMAILS = "emails"


def email_page_id(id: str) -> str:
    """An email's page id, apart from any card's or to-do's."""
    return "mail:" + id


def is_email(source: str) -> bool:
    """Mail, not texts."""
    source = source.lower()
    return source == "mail" or source == "email"


def email_threads(threads: list[ProactiveThread]) -> list[ProactiveThread]:
    """The emails Harbor flagged that are still open, in the Brief's order (replies first): the Emails tab's
    pages. Texts stay in NEEDS ATTENTION."""
    return [t for t in threads if is_email(t.source)]


def is_email_card(card: ProactiveCard) -> bool:
    """A drafted reply to an email: a card that sends a draft and whose sources are all mail. It keeps its
    draft and Send on the Emails tab. (A reminder made from mail stays on Ready.)"""
    return (card.action is not None and card.action.sends_draft and bool(card.sources)
            and all(is_email(s.kind) for s in card.sources))


def _sender_key(who: str) -> str:
    """"Sam Rivera, recruiter" and "Sam Rivera" are one sender."""
    text = _who(who).lstrip(",")
    return _trim_inline(text.split(",", 1)[0]).lower()


def email_todos(todos: list[ProactiveTodo], besides: list[ProactiveThread],
                cards: list[ProactiveCard]) -> list[ProactiveTodo]:
    """The open to-dos made from email that no thread or reply card already shows (the same email), so an
    email is never two pages. Another email from the same sender is its own page."""
    shown = {_sender_key(t.who) for t in besides}
    for card in cards:
        for source in card.sources:
            shown.add(_sender_key(source.who))
    shown.discard("")
    # Each email by its item id: a thread's id is "thread:" + it, a card's source carries it.
    refs = {thread_item(t) for t in besides}
    for card in cards:
        for source in card.sources:
            if source.ref:
                refs.add(source.ref)
    refs.discard("")
    out = []
    for todo in todos:
        if not is_email(todo.source):
            continue
        # An older service sends no ref: the same sender stands for the same email.
        if (_sender_key(todo.who) not in shown) if todo.ref == "" else (todo.ref not in refs):
            out.append(todo)
    return out


def other_todos(todos: list[ProactiveTodo]) -> list[ProactiveTodo]:
    """The to-dos not made from email (texts, anything else): they stay on Ready."""
    return [t for t in todos if not is_email(t.source)]


def tab(chosen: ReadyTab | None, ready_items: int, emails: int) -> ReadyTab | None:
    """The tab showing, or None for no tabs (no email is open). The Emails tab stays while any email is open;
    it shows by itself when nothing else is ready."""
    if emails <= 0:
        return None
    if ready_items == 0:
        return ReadyTab.EMAILS
    return chosen if chosen is not None else ReadyTab.READY


def emails_alone(chosen: ReadyTab | None, shown: ReadyTab | None) -> bool:
    """Whether the Emails tab has the Brief to itself, YOUR LISTS and the footer left out: only when it is
    showing because the person chose it. Shown because nothing else is ready, it sits beside YOUR LISTS, so
    texts, to-dos and school stay in reach."""
    return chosen is ReadyTab.EMAILS and shown is ReadyTab.EMAILS


def email_tag(thread: ProactiveThread) -> str:
    """REPLY when it needs an answer, else TO READ."""
    return "REPLY" if thread.needs_reply else "TO READ"


def email_meta(thread: ProactiveThread, time: str) -> str:
    """"MAIL · 9:14 AM"."""
    return " · ".join(p for p in ["Mail", time] if p).upper()


def email_title(thread: ProactiveThread) -> str:
    """Its heading: the subject, else the summary."""
    from .brief_summary import BriefMail
    title = _trim_inline(thread.title)
    if title:
        return title
    return BriefMail.NO_SUBJECT if not thread.summary else thread.summary


def email_summary(thread: ProactiveThread) -> str | None:
    """The summary under the heading, unless the heading already is it."""
    summary = _trim_inline(thread.summary)
    return None if summary == "" or summary == email_title(thread) else summary


def email_did(thread: ProactiveThread) -> str:
    """What Harbor already did with it."""
    return "Harbor flagged this as needing your reply" if thread.needs_reply else "Harbor flagged this as worth reading"


class EmailColumn(str, enum.Enum):
    """The Emails tab's three columns: every email at once, by what it needs and when, in place of paging
    through them one card at a time."""
    ACT_NOW = "actNow"
    THIS_WEEK = "thisWeek"
    WHENEVER = "whenever"

    @property
    def id(self) -> str:
        return self.value

    @property
    def title(self) -> str:
        return {"actNow": "ACT NOW", "thisWeek": "THIS WEEK", "whenever": "WHENEVER"}[self.value]

    @property
    def spoken(self) -> str:
        return {"actNow": "Act now", "thisWeek": "This week", "whenever": "Whenever"}[self.value]

    @property
    def help(self) -> str:
        """What lands there, as the column heading's tooltip."""
        return {"actNow": "Replies, and anything due in the next two days",
                "thisWeek": "To-dos due this week, and emails from the last two days to read",
                "whenever": "Older reads and things due later: no rush"}[self.value]

    @property
    def empty(self) -> str:
        """What an empty column says."""
        return {"actNow": "Nothing waiting on you", "thisWeek": "Nothing for this week",
                "whenever": "Nothing else"}[self.value]


EMAIL_COLUMNS = list(EmailColumn)

# Due within this long (or overdue): Act now.
ACT_NOW_WINDOW = 2 * 86_400.0
# Due within this long: This week; later: Whenever.
THIS_WEEK_WINDOW = 7 * 86_400.0
# An email to read this recent stays in This week; older, Whenever.
FRESH_READ_WINDOW = 2 * 86_400.0
# Rows a column shows at once; the rest scroll, under an "N more" button.
COLUMN_ROWS = 3


def column_card(card: ProactiveCard) -> EmailColumn:
    """A drafted reply always waits on you: Act now."""
    return EmailColumn.ACT_NOW


def column_thread(thread: ProactiveThread, now: float) -> EmailColumn:
    """A reply is Act now; something to read is This week while it is fresh, else Whenever. One that names a
    deadline goes by it as a to-do does, unless being fresh is sooner."""
    if thread.needs_reply:
        return EmailColumn.ACT_NOW
    if thread.received_ts is not None and now - thread.received_ts < FRESH_READ_WINDOW:
        read = EmailColumn.THIS_WEEK
    else:
        read = EmailColumn.WHENEVER
    due = thread.deadline_ts
    if due is None:
        return read
    if due - now < ACT_NOW_WINDOW:
        return EmailColumn.ACT_NOW
    return EmailColumn.THIS_WEEK if due - now < THIS_WEEK_WINDOW else read


def column_thread_todos(thread: ProactiveThread, todos: list[ProactiveTodo], now: float) -> EmailColumn:
    """The same, with the email's own dated to-dos counted too (email_todos leaves them off the board, as the
    same email): the soonest column of them all."""
    item = thread_item(thread)
    best = column_thread(thread, now)
    for todo in todos:
        if (is_email(todo.source) and not todo.done and todo.due_ts is not None and todo.ref != ""
                and todo.ref == item):
            own = column_todo(todo, now)
            if EMAIL_COLUMNS.index(own) < EMAIL_COLUMNS.index(best):
                best = own
    return best


def column_todo(todo: ProactiveTodo, now: float) -> EmailColumn:
    """A to-do goes by its due date: overdue or within two days, Act now; within a week, or no date, This
    week; later, Whenever."""
    if todo.due_ts is None:
        return EmailColumn.THIS_WEEK
    if todo.due_ts - now < ACT_NOW_WINDOW:
        return EmailColumn.ACT_NOW
    return EmailColumn.THIS_WEEK if todo.due_ts - now < THIS_WEEK_WINDOW else EmailColumn.WHENEVER


class ReplyState(enum.Enum):
    """How an email's reply stands, the board's clearest mark: Harbor already wrote it (one tap to read and
    send), Harbor can write it when you tap Reply, or neither."""
    DRAFTED = "drafted"
    CAN_DRAFT = "canDraft"
    NONE = "none"


def reply_state_card(card: ProactiveCard) -> ReplyState:
    """A drafted reply card (is_email_card) with a draft in it."""
    # A locked reply may already have gone out: it is no draft one tap from sending.
    if card.action is not None and card.action.is_unconfirmed:
        return ReplyState.NONE
    draft = card.action.draft if card.action is not None else ""
    return ReplyState.NONE if trimmed(draft) == "" else ReplyState.DRAFTED


def reply_state_thread(thread: ProactiveThread) -> ReplyState:
    """An email that needs a reply and that Harbor can answer from (its message id)."""
    return ReplyState.CAN_DRAFT if thread.needs_reply and thread.can_reply else ReplyState.NONE


def reply_mark(state: ReplyState) -> str | None:
    """The words on that mark."""
    return {ReplyState.DRAFTED: "Reply drafted", ReplyState.CAN_DRAFT: "Harbor can draft"}.get(state)


def reply_mark_help(state: ReplyState) -> str | None:
    """The mark's tooltip: what a tap does, and that nothing goes out without one."""
    if state is ReplyState.DRAFTED:
        return "Harbor already wrote a reply. Open it to read, change or send it; it sends only when you tap Send."
    if state is ReplyState.CAN_DRAFT:
        return "Tap Reply on it and Harbor writes a draft for you to edit. Nothing sends by itself."
    return None


def drafted_count(count: int) -> str | None:
    """"2 drafted" beside ACT NOW's heading, or None with none."""
    return f"{count} drafted" if count > 0 else None


# ---- The Emails tab as an accordion ---------------------------------------------------------------

def open_section(chosen: EmailColumn | None, counts: dict[EmailColumn, int]) -> EmailColumn:
    """The section open on the board: the one chosen, while it holds an email; else Act now, or the first
    section with an email in it when Act now is empty. An empty section never opens (its header says it is
    empty). The person can also fold every section (shown_section, tap_section)."""
    if chosen is not None and counts.get(chosen, 0) > 0:
        return chosen
    return next((c for c in EMAIL_COLUMNS if counts.get(c, 0) > 0), EmailColumn.ACT_NOW)


@dataclass(frozen=True)
class SectionUnset:
    """Nothing chosen yet (the default section opens)."""
    CASE: ClassVar[str] = "unset"


@dataclass(frozen=True)
class SectionOpen:
    """One section chosen."""
    CASE: ClassVar[str] = "open"
    value: EmailColumn


@dataclass(frozen=True)
class SectionAllFolded:
    """Every section folded."""
    CASE: ClassVar[str] = "allFolded"


# What the person chose on the board, kept as a string in ProactiveActions.email_section: None, a column's
# raw value, or FOLDED_RAW.
SectionChoice = Union[SectionUnset, SectionOpen, SectionAllFolded]

# email_section's value for "every section folded".
FOLDED_RAW = "folded"


def section_choice(raw: str | None) -> SectionChoice:
    if raw is None:
        return SectionUnset()
    if raw == FOLDED_RAW:
        return SectionAllFolded()
    try:
        return SectionOpen(EmailColumn(raw))
    except ValueError:
        return SectionUnset()


def section_raw(choice: SectionChoice) -> str | None:
    if isinstance(choice, SectionOpen):
        return choice.value.value
    if isinstance(choice, SectionAllFolded):
        return FOLDED_RAW
    return None


def shown_section(choice: SectionChoice, counts: dict[EmailColumn, int]) -> EmailColumn | None:
    """The section open on the board, or None with every one folded. Folded by the person, the board stays
    folded (the default never springs back); otherwise as open_section."""
    if isinstance(choice, SectionAllFolded):
        return None
    if isinstance(choice, SectionOpen):
        return open_section(choice.value, counts)
    return open_section(None, counts)


@dataclass(frozen=True)
class SectionTap:
    """A tap on a section's header (or chevron): what the board does."""
    # The choice after the tap.
    choice: SectionChoice
    # The opened email's card closes with it (as its ✕ does: nothing sent).
    closes_email: bool


def tap_section(tapped: EmailColumn, choice: SectionChoice, counts: dict[EmailColumn, int],
                email_in: EmailColumn | None) -> SectionTap | None:
    """The open section's header folds it (every section folded); a folded one's opens it and folds the
    rest; an empty one does nothing (None). The opened email (`email_in`: the section its email is in, None
    for none open) closes when its section folds, and when another section opens: it stays only while its
    own section is the one open."""
    if counts.get(tapped, 0) <= 0:
        return None
    if tapped == shown_section(choice, counts):
        return SectionTap(choice=SectionAllFolded(), closes_email=email_in == tapped)
    return SectionTap(choice=SectionOpen(tapped), closes_email=email_in is not None and email_in != tapped)


def section_drafted(column: EmailColumn, drafted: int) -> str | None:
    """"· 5 drafted" after Act now's count; None for another section or none drafted."""
    if column != EmailColumn.ACT_NOW:
        return None
    count = drafted_count(drafted)
    return None if count is None else "· " + count


def section_header(column: EmailColumn, count: int, drafted: int) -> str:
    """A header as one line of text: "ACT NOW 7 · 5 drafted"."""
    tail = section_drafted(column, drafted)
    return " ".join([column.title, str(count)] + ([tail] if tail is not None else []))


def section_spoken(column: EmailColumn, count: int, drafted: int, open: bool) -> str:
    """How a screen reader says a header: "Act now, 7 emails, 5 drafted, expanded"."""
    parts = [column.spoken, "1 email" if count == 1 else f"{count} emails"]
    if column == EmailColumn.ACT_NOW and drafted > 0:
        parts.append(f"{drafted} drafted")
    parts.append("expanded" if open else "collapsed")
    return ", ".join(parts)


# Distinct senders shown in a folded section's preview.
PREVIEW_SENDERS = 3


class SenderPreview(NamedTuple):
    names: list[str]
    more: int


def sender_preview(senders: list[str], limit: int = PREVIEW_SENDERS) -> SenderPreview:
    """A folded section's preview: the first few distinct senders in order, and how many of its emails are
    from someone else (+N). Blank names are skipped."""
    names: list[str] = []
    for raw in senders:
        name = trimmed(raw)
        if name == "" or name in names:
            continue
        if len(names) == limit:
            break
        names.append(name)
    covered = len([s for s in senders if trimmed(s) in names])
    return SenderPreview(names, len(senders) - covered)


def sender_preview_text(senders: list[str], limit: int = PREVIEW_SENDERS) -> str:
    """"A, B, C +6"; "" with no names."""
    preview = sender_preview(senders, limit)
    names = ", ".join(preview.names)
    if preview.more <= 0:
        return names
    return f"+{preview.more}" if names == "" else names + f" +{preview.more}"


_BLANK = re.compile("[\t\n\x0b\x0c\r \x85\xa0  -     　]+")


def one_line(text: str) -> str:
    """Text on one line: line breaks and runs of spaces as one space."""
    return " ".join(p for p in _BLANK.split(text) if p)


def first_text(candidates: list[str]) -> str:
    """The first of `candidates` with words in it, on one line; "" for none."""
    for candidate in candidates:
        line = one_line(candidate)
        if line:
            return line
    return ""


def row_gist_card(card: ProactiveCard, thread: ProactiveThread | None, sender: str = "") -> str:
    """A row's gist of a drafted reply: what the EMAIL says, never the draft: its thread's summary, else what
    the reply answers, else the quoted line, else the card's title; the thread's own gist from the service
    before all of them. Each as gist_text cleans it, the row's `sender` already shown before it."""
    if thread is not None and thread.gist is not None:
        return one_line(thread.gist)
    quote = card.sources[0].quote if card.sources else ""
    return gist([thread.summary if thread is not None else "", answers(card.context), quote, card.title], sender)


def row_gist_thread(thread: ProactiveThread, sender: str = "") -> str:
    """An email's gist: the service's own gist, else its summary, else its subject."""
    if thread.gist is not None:
        return one_line(thread.gist)
    return gist([thread.summary, thread.title], sender)


def row_gist_todo(todo: ProactiveTodo, sender: str = "") -> str:
    """A mail to-do's gist: the quoted line, else its title."""
    return gist([todo.quote, todo.title], sender)


def gist(candidates: list[str], sender: str) -> str:
    """The first candidate gist_text keeps; when it keeps none, the first with words in it as it is (a row
    never goes blank over a rule)."""
    for candidate in candidates:
        text = gist_text(candidate, sender)
        if text is not None:
            return text
    return first_text(candidates)


# Verbs the service's summaries open with after the sender's name ("Ed emailed: …",
# triage.template_summary; "… emailed you — details withheld").
GIST_VERBS = ["emailed", "wrote", "sent", "texted", "messaged", "says", "said", "asks", "asked", "replied",
              "forwarded", "shared"]


def gist_text(raw: str, sender: str) -> str | None:
    """One gist candidate made fit for "Sender — gist", or None to try the next: on one line; "<Sender>
    emailed:" (or wrote, sent, texted… with "you" or a dash in place of the colon) dropped when it names the
    row's sender; None when nothing but that is left ("Ed emailed you.") and for text with a hole in it (an
    ellipsis before more words; one at the end is fine)."""
    text = one_line(raw)
    name = one_line(sender)
    if name and text.lower().startswith(name.lower()):
        rest = text[len(name):]
        verbs = "|".join(GIST_VERBS)
        match = re.match(r"\s+(?:" + verbs + r")(?:\s+you)?\s*(?::|—|–|-(?=\s))\s*", rest, re.IGNORECASE)
        if match:
            text = rest[match.end():]
        elif re.match(r"\s+(?:" + verbs + r")(?:\s+you)?\s*[.!]?$", rest, re.IGNORECASE):
            return None
    text = _trim_inline(text)
    if text == "" or has_hole(text):
        return None
    return text


def has_hole(text: str) -> bool:
    """An ellipsis ("…" or "...") with words after it: the summary left a gap."""
    body = _trim_set(text, ".…!?\"'”’)]")
    return "…" in body or "..." in body


def answers(context: str) -> str:
    """What a drafted reply answers, as the service writes it ("Subject — “quote”", or "Subject — Mon:
    “quote”"): one of the two, since the row already has a dash after its sender. The quote when it says
    something (three words or more, no hole, not just the subject again), else the subject. Anything else is
    kept as it is."""
    text = one_line(context)
    at = text.find(" — ")
    if at < 0 or not text.endswith("”"):
        return text
    subject = _trim_inline(text[:at])
    quote = _trim_inline(text[at + 3:])
    open_at = quote.find("“")
    if open_at < 0:
        return text
    words = _trim_inline(quote[open_at + 1:][:-1])
    says = len([w for w in words.split(" ") if w]) >= 3 and not has_hole(words) and words.lower() != subject.lower()
    return quote if says or subject == "" else subject


def row_spoken(reply: ReplyState, sender: str, gist: str) -> str:
    """How a screen reader says a row: "Reply drafted. Sender. Gist"."""
    mark = reply_mark(ReplyState.DRAFTED) if reply is ReplyState.DRAFTED else None
    return ". ".join(p for p in [mark, sender, gist] if p)


def section_rows(email_open: bool) -> int:
    """Rows an open section shows at once: fewer while an email is open above the board, so the two fit; the
    rest wait under "N more"."""
    return 3 if email_open else 6


class RowsShown(NamedTuple):
    shown: int
    more: int


def rows_shown(total: int, limit: int) -> RowsShown:
    """Of `total` rows, how many show and how many wait under "N more"."""
    shown = min(max(0, total), max(0, limit))
    return RowsShown(shown, max(0, total) - shown)


# ---- The Emails tab's opened email -----------------------------------------------------------------

class OpenedKind(enum.Enum):
    """Which kind of page is open above the board."""
    CARD = "card"
    TODO = "todo"
    EMAIL = "email"


@dataclass(frozen=True)
class ControlWords:
    """A control's words: its tooltip and what a screen reader says."""
    help: str
    spoken: str


CLOSE_EMAIL = "Close this email"


def head_glyph(kind: OpenedKind, on_board: bool) -> ControlWords | None:
    """The large card's ✕. Opened on the Emails board it only closes the email (the board stays, nothing is
    sent to the service); on Ready it is Dismiss for a card and Clear for a to-do, as always. An email page
    on Ready has none."""
    if on_board:
        return ControlWords(help=CLOSE_EMAIL, spoken=CLOSE_EMAIL)
    return let_go(kind)


def let_go(kind: OpenedKind) -> ControlWords | None:
    """Dismiss (a card) or Clear (a to-do): the ✕ on Ready, and a quiet text button in the action row of an
    email opened on the board. An email page has Done for that already, so none."""
    if kind is OpenedKind.CARD:
        return ControlWords(help="Dismiss: Harbor won't bring this one back", spoken="Dismiss")
    if kind is OpenedKind.TODO:
        return ControlWords(help="Clear: take it off your to-dos", spoken="Clear")
    return None


def address(raw: str) -> str:
    """The address in "Name <address>", or a bare address; "" for none."""
    text = trimmed(raw)
    open_at, close_at = text.rfind("<"), text.rfind(">")
    if open_at >= 0 and close_at >= 0 and open_at < close_at:
        inner = _trim_inline(text[open_at + 1:close_at])
        return inner if "@" in inner else ""
    return text if "@" in text and " " not in text else ""


def address_name(raw: str) -> str:
    """The name in "Name <address>"; "" when it is only an address."""
    text = trimmed(raw)
    open_at = text.rfind("<")
    if open_at < 0:
        return "" if "@" in text else text
    return _trim_set(text[:open_at], "\" ")


class CardSender(NamedTuple):
    name: str
    address: str


def card_sender(card: ProactiveCard) -> CardSender:
    """Who a drafted reply answers: its source's sender, and the address the reply goes to (the sender's own,
    for an email reply). The service sends no sender address of its own, so a card that isn't an email reply
    has none."""
    recipient = card.action.recipient if card.action is not None and card.action.method == "email_reply" else ""
    source = _who(card.sources[0].who if card.sources else "")
    name = address_name(recipient) if source == "" else source
    return CardSender(name, address(recipient))


def sender_line(name: str, address: str) -> str | None:
    """"Dana Okafor · dana@example.edu", either part alone, or None for neither."""
    name = _trim_inline(name)
    address = _trim_inline(address)
    parts = [p for p in [name, "" if address.lower() == name.lower() else address] if p]
    return " · ".join(parts) if parts else None


def sender_spoken(name: str, address: str) -> str | None:
    """"From Dana Okafor, dana@example.edu", for a screen reader."""
    line = sender_line(name, address)
    return None if line is None else "From " + line.replace(" · ", ", ")


def arrived_line(time: str) -> str | None:
    """"Arrived 9:14 AM" (or "Arrived Mon"); None with no time."""
    time = _trim_inline(time)
    return None if time == "" else "Arrived " + time


def card_thread(card: ProactiveCard, threads: list[ProactiveThread]) -> ProactiveThread | None:
    """The thread a drafted reply answers, the latest of those it names (as `arrival_card` matches them): its
    subject, summary and time."""
    refs = {s.ref for s in card.sources if s.ref}
    message = card.reply_ref.get("message_id") or ""
    named = [t for t in threads if thread_item(t) in refs or t.id in refs
             or (message != "" and t.reply_ref.get("message_id") == message)]
    if not named:
        return None
    return max(named, key=lambda t: -math.inf if t.received_ts is None else t.received_ts)


def card_subject(card: ProactiveCard, thread: ProactiveThread | None) -> str | None:
    """The subject line under a drafted reply's title: the email's own subject, whole; None when there is
    none or the title already says it."""
    subject = one_line(thread.title if thread is not None else "")
    return None if subject == "" or subject == one_line(card.title) else subject


def card_excerpt(card: ProactiveCard, thread: ProactiveThread | None) -> str | None:
    """What the opened reply's email says, above the draft (up to OPENED_EXCERPT_LINES): the same choice as
    the row's gist, less the title."""
    quote = card.sources[0].quote if card.sources else ""
    text = first_text([thread.summary if thread is not None else "", card.context, quote])
    return None if text == "" else text


# Lines the opened email's summary shows before More, and its drafted reply.
OPENED_EXCERPT_LINES = 4
OPENED_DRAFT_LINES = 3
