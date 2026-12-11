"""'Let Harbor act for me' (service/proactive/acting.py): the one yes behind everything Harbor does
without being asked. Off until the person says yes; a yes covers only messages that arrive after it; off
stops everything at once. What Harbor does once it is on is the service's own list (`does`), shown word
for word, so no page can claim more than is built. Unknown state stays unknown, never a guess.

The yes can also come one kind at a time, right after the person clicks something Harbor could have done
itself (`kind_to_ask`, `set_kind`: what ProactiveActions asks of a ConsentService).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .proactive_actions import ActForConsent, ConsentKind

TITLE = "Let Harbor act for me"
PATH = "/assistant/proactive/act"
NO_REPLY = "Harbor isn't answering yet. Try again in a moment."


def _ignore(*_args: Any) -> None:
    pass


def _lines(value: Any) -> list[str]:
    """A list of strings, or nothing when any entry is something else (a whole-list cast)."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return []
    return [v for v in value if v]


def _yes(value: Any, missing: bool = False) -> bool:
    return value if isinstance(value, bool) else missing


def _when(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


@dataclass(frozen=True)
class Done:
    id: int
    title: str
    who: str
    at: float
    undone: bool
    # Not empty when Harbor began this and never learned the outcome: where to look for it.
    check: str


@dataclass(frozen=True)
class Kind:
    on: bool
    ask: bool


@dataclass(frozen=True)
class ActForMe:
    enabled: bool
    enabled_at: float | None = None
    asked: bool = False
    does: list[str] = field(default_factory=list)
    never: str = "Harbor never sends anything by itself."
    # What the yes reaches, in the service's words.
    scope: str = "Adding covers only messages that arrive after you say yes."
    # While on: what the person's yes named, and what Harbor can do now that it did not name.
    agreed: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    does_short: list[str] = field(default_factory=list)
    agreed_short: list[str] = field(default_factory=list)
    new_short: list[str] = field(default_factory=list)
    # Not empty when something Harbor agreed to do can't work right now.
    note: str = ""
    # How many things Harbor did in the last day.
    today: int = 0
    recent: list[Done] = field(default_factory=list)
    kinds: dict[str, Kind] = field(default_factory=dict)

    @staticmethod
    def parse(obj: Any) -> ActForMe | None:
        if not isinstance(obj, dict) or not isinstance(obj.get("enabled"), bool):
            return None

        def text(key: str, missing: str) -> str:
            value = obj.get(key)
            return value if isinstance(value, str) else missing

        def short(key: str, full: list[str]) -> list[str]:
            lines = _lines(obj.get(key))
            return lines if len(lines) == len(full) else full

        does, agreed, new = _lines(obj.get("does")), _lines(obj.get("agreed")), _lines(obj.get("new"))
        rows = obj.get("recent")
        recent = []
        for index, row in enumerate(rows if isinstance(rows, list) else []):
            if not isinstance(row, dict) or not isinstance(row.get("title"), str) or not row["title"]:
                continue
            who, check = row.get("who"), row.get("check")
            recent.append(Done(index, row["title"], who if isinstance(who, str) else "", _when(row.get("at")) or 0,
                               _yes(row.get("undone")), check if isinstance(check, str) else ""))
        kinds = obj.get("kinds")
        count = obj.get("today")
        return ActForMe(
            enabled=obj["enabled"], enabled_at=_when(obj.get("enabled_at")), asked=_yes(obj.get("asked")), does=does,
            never=text("never", ActForMe.never), scope=text("scope", ActForMe.scope), agreed=agreed, new=new,
            does_short=short("does_short", does), agreed_short=short("agreed_short", agreed),
            new_short=short("new_short", new), note=text("note", ""),
            today=max(0, count) if isinstance(count, int) and not isinstance(count, bool) else 0, recent=recent,
            kinds={name: Kind(_yes(row.get("on")), _yes(row.get("ask")))
                   for name, row in (kinds.items() if isinstance(kinds, dict) else ()) if isinstance(row, dict)})

    @property
    def line(self) -> str:
        """The one line under the title."""
        if not self.enabled:
            return "Off. Harbor does none of this without your click."
        if not self.new:
            start = "On. "
        else:
            waiting = "one more action asks" if len(self.new) == 1 else f"{len(self.new)} more actions ask"
            start = (("On, but nothing is agreed yet; " if not self.agreed else "On for what you agreed to; ") + waiting
                     + " you first, the first time it comes up (or turn this off and on to say yes to all). ")
        return start + "Harbor shows each thing it does in the Brief as “Harbor did this”, with an Undo. " + self.never

    @property
    def brief_on(self) -> str:
        return f"Harbor is acting for you · {self.today} today"

    @property
    def confirmation(self) -> str:
        """For a row with no room: compact, and explicit that a yes covers only what arrives after it."""
        return ("Without asking first, Harbor: " + " · ".join(self.does) + ". " + self.scope
                + " Each one has an Undo. " + self.never)

    @property
    def consent(self) -> str:
        """What the person agrees to: the service's list, the limits, then what never happens."""
        def bullets(lines: list[str]) -> str:
            return "\n".join("• " + line for line in lines)

        if self.enabled and self.new:
            agreed = "• Nothing yet." if not self.agreed else bullets(self.agreed)
            listed = agreed + "\n\nWaiting for your yes:\n" + bullets(self.new)
        else:
            listed = bullets(self.does)
        return ("Without asking first, Harbor:\n" + listed + "\n\n" + self.scope
                + " Never from unknown numbers or promotions. Each one shows in the Brief as “Harbor did this” with an "
                "Undo. " + self.never + " You can turn this off at any time.")


class ActForMeModel:
    """Reads and changes the switch. `last_on` and `save_last_on` keep the service's last yes or no
    between launches, so the Brief can hold the box's room until the first read lands; it is never shown
    as the state."""

    def __init__(self, api: Any, changed: Callable[[], None] = _ignore,
                 last_on: bool = False, save_last_on: Callable[[bool], None] = _ignore) -> None:
        self._api, self._changed = api, changed
        self.state: ActForMe | None = None
        self.pending = False
        self.problem = ""
        self.read_attempted = False
        self.last_known_on = last_on
        self._save_last_on = save_last_on

    def _apply(self, state: ActForMe | None) -> bool:
        """The same answer again changes nothing, so a read on each open never redraws the Brief."""
        if state is None:
            return False
        if state != self.state:
            self.state = state
            if state.enabled != self.last_known_on:
                self.last_known_on = state.enabled
                self._save_last_on(state.enabled)
        return True

    @staticmethod
    def _refusal(status: int, body: Any) -> str:
        if status == 0:
            return NO_REPLY
        detail = body.get("detail") if isinstance(body, dict) else None
        return detail if isinstance(detail, str) and detail else "Harbor couldn't do that. Try again."

    def refresh(self, done: Callable[[], Any] = _ignore) -> None:
        def answered(status: int, body: Any) -> None:
            before, tried = self.state, self.read_attempted
            if 200 <= status < 300:
                self._apply(ActForMe.parse(body))
            self.read_attempted = True
            if self.state != before or not tried:
                self._changed()
            done()

        self._api.get(PATH, None, answered)

    def _change(self, method: str, path: str, body: dict[str, Any], done: Callable[[str | None], Any]) -> None:
        if self.pending:
            done(None)
            return
        self.pending, self.problem = True, ""
        self._changed()

        def answered(status: int, reply: Any) -> None:
            def finish() -> None:
                self.pending = False
                self._changed()
                done(self.problem or None)

            if 200 <= status < 300 and self._apply(ActForMe.parse(reply)):
                finish()
                return
            self.problem = self._refusal(status, reply)
            # The switch shows what is true, never what was asked for.
            self.refresh(finish)

        getattr(self._api, method)(path, body, answered)

    def set(self, on: bool, only_new: bool = False, done: Callable[[str | None], Any] = _ignore) -> None:
        """`only_new` adds to a yes that is in force, and is refused if everything was turned off since."""
        self._change("put", PATH, {"enabled": True, "only_new": True} if on and only_new else {"enabled": on}, done)

    def set_kind(self, kind: str, on: bool, done: Callable[[str | None], Any] = _ignore) -> None:
        """Yes to one kind, or "Not now" for it (the service holds the question for a week)."""
        self._change("put", PATH + "/kind", {"kind": kind, "enabled": on}, done)

    def put_aside(self, done: Callable[[str | None], Any] = _ignore) -> None:
        """The question was shown and put aside without a yes: it is not asked again."""
        self._change("post", PATH + "/asked", {}, done)

    def kind_to_ask(self, method: str, title: str, done: Callable[[ConsentKind | None], Any]) -> None:
        """Whether to ask after this clicked card: the kind is off and not put aside."""
        kind = ActForConsent.kind(method, title)
        if kind is None:
            done(None)
            return

        def read() -> None:
            row = self.state.kinds.get(kind.raw_value) if self.state else None
            done(kind if row is not None and not row.on and row.ask else None)

        self.refresh(read)
