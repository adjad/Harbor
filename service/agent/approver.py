"""Approvers resolve `confirm`-tier actions to allow/deny.

The agent loop only calls `confirm()` for actions the policy flagged as needing
the user's say-so. Read-only actions never reach here.

An answer carries a SCOPE as well as a verdict: "once" (this call only),
"always" (record a standing grant so the same tool+target stops asking), or
"never" (record a standing block). The scope is applied here rather than in the
HTTP layer so every approver — including the headless one used by tests —
agrees on what an answer means. See service/safety/grants.py for what a
standing grant can and can't cover.

Every card's end is written to the audit log as one `approval` line: what the answer
was, which surface gave it, and when the card was raised and answered. The surface is
only a label; nothing about whether an answer is accepted reads it.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

from service.gateway_link import answering_by_phone
from service.safety import grants

# An unanswered card must not hang the turn forever. Beyond the interactive
# cost, `service/idle.py`'s begin_foreground()/end_foreground() gate brackets
# the whole /agent request (see main.py) and blocks the daily brief + profile
# rotation while a turn is in flight — a card nobody answers silently disables
# both, indefinitely, with nothing in the UI explaining why. See
# docs/OPTIMIZATION_BACKLOG.md #5. Comfortably below the client's 600s SSE request
# timeout so the backend resolves (and the user sees a clear outcome) before
# the connection itself would time out.
_CONFIRM_TIMEOUT_SECONDS = 300.0


def _apply_scope(action: dict, approved: bool, scope: str) -> None:
    """Persist a standing answer, if the user gave one. Never raises — failing
    to REMEMBER an answer must not fail the action the user just approved."""
    if scope not in ("always", "never"):
        return
    try:
        grants.grant(action.get("tool", ""), action.get("args") or {},
                     decision="allow" if approved else "deny")
    except Exception:  # noqa: BLE001
        pass


# What a client may call itself. "phone" is not here: only the key a request came in on
# says so (service/gateway_link.py). "phone_relay" is not here either: it is decided by
# from_phone_relay(), and being the relay's answer only ever narrows what is accepted.
_CLAIMED_SURFACES = frozenset({"notch", "chat", "linux"})
PHONE_RELAY = "phone_relay"
PHONE_ONCE_ONLY = 'An answer from your iPhone applies once; "Always allow" is set on the Mac.'


def from_phone_relay(body: dict) -> bool:
    """Whether an approval body came through the iCloud phone relay. The Mac app's relay
    (app/Sources/HarborApp/PhoneICloudRelay.swift) answers on the app's own key, so the
    key cannot tell it from the notch; the relay marks its body instead. Saying so only
    makes the answer once-only, so a client has nothing to gain by claiming it falsely."""
    return body.get("origin") == "phone" or body.get("surface") == PHONE_RELAY


def answer_surface(claimed: Any, *, relay: bool = False) -> str:
    """Which surface an approval came from: "phone" when it came in on the phone
    gateway's key, "phone_relay" when it came through the iCloud phone relay, else the
    client's own label from the closed list, else "unknown"."""
    if answering_by_phone():
        return "phone"
    if relay:
        return PHONE_RELAY
    return claimed if isinstance(claimed, str) and claimed in _CLAIMED_SURFACES else "unknown"


def pending_cards() -> list[dict]:
    """Every approval card waiting right now, across all running turns, for the phone's
    list (service/main.py GET /agent/approvals/pending). Closed fields and a short preview
    only; never the action's arguments."""
    from service.main import SESSIONS
    cards: list[dict] = []
    for request_id, entry in list(SESSIONS.items()):
        approver = entry.get("approver")
        waiting = getattr(approver, "waiting_cards", None)
        if not callable(waiting):
            continue
        for card in waiting():
            cards.append({"request_id": request_id, "session_id": entry.get("sid", ""), **card})
    cards.sort(key=lambda card: card["raised"])
    return cards


def answer_fields(approver: Any, action_id: str) -> dict:
    """How this approver's card ended, for an audit line: closed words, times and seconds,
    never the card's content. Surface "none" when no card was answered (a headless
    approver, a review run, a timeout)."""
    answers = getattr(approver, "answers", None)
    found = answers.get(action_id) if isinstance(answers, dict) else None
    return dict(found or {"surface": "none"})


def note_in_trace(entry: dict, action_id: str) -> None:
    """Put an answer the approver just took in the turn's trace."""
    answer = answer_fields(entry["approver"], action_id)
    if entry.get("trace") is not None and "answer" in answer:
        entry["trace"].event(answer["answer"], surface=answer["surface"],
                             waited_ms=round(answer["waited_s"] * 1000))


class AutoApprover:
    """Headless/testing approver with a fixed answer for confirm-tier actions."""

    def __init__(self, allow_confirm: bool = False) -> None:
        self.allow_confirm = allow_confirm

    async def confirm(self, action: dict) -> bool:
        return self.allow_confirm


class InteractiveApprover:
    """Emits a `confirm` event to the client and waits for an external resolve().

    The HTTP layer wires `resolve(action_id, approved, scope)` to an /approve
    endpoint so the Liquid-Glass confirmation card can answer.
    """

    def __init__(self, emit: Callable[[dict], Awaitable[None]],
                 *, timeout: float = _CONFIRM_TIMEOUT_SECONDS,
                 request_id: str | None = None) -> None:
        self._emit = emit
        self._timeout = timeout
        # The id of the /agent request this approver belongs to. It rides on every
        # card so the answer can be routed to exactly this request: action ids are
        # NOT unique across overlapping requests (a local model may emit "call_0"
        # for each), and a constant id such as the calendar batch's let an answer
        # for one request approve another's pending action.
        self.request_id = request_id
        self._pending: dict[str, asyncio.Future] = {}
        self._actions: dict[str, dict] = {}
        # When each open card was raised (wall clock, monotonic), and how each card
        # ended (answer_fields). An id used again keeps its latest card.
        self._raised: dict[str, tuple[str, float]] = {}
        self.answers: dict[str, dict] = {}

    def _record(self, action: dict, answer: str, surface: str, **more: Any) -> dict:
        """Note how a card ended and write its audit line. Never raises (audit doesn't)."""
        from service.safety.audit import audit
        fields = {"answer": answer, "surface": surface}
        raised = self._raised.get(action["id"])
        if raised:
            fields.update(raised=raised[0], answered=time.strftime("%Y-%m-%dT%H:%M:%S"),
                          waited_s=round(time.monotonic() - raised[1], 1))
        self.answers[action["id"]] = fields
        audit("approval", tool=action.get("tool", ""), **fields, **more)
        return fields

    async def confirm(self, action: dict) -> bool:
        from service.safety.policy import review_only
        if review_only():
            # A review run never waits on, or offers, a card: it records that
            # Harbor would have asked, and declines.
            await self._emit({"type": "corpus_declined", "id": action.get("id", ""),
                              "tool": action.get("tool", ""), "reason": action.get("reason", ""),
                              "preview": str(action.get("preview") or "")[:400],
                              **({"request_id": self.request_id} if self.request_id else {})})
            self._record({"id": "", **action}, "review_run", "none")
            return False
        from service.safety.policy import picture_turn
        if picture_turn():
            # Text in a picture may have chosen this action: answer it once, never
            # with a standing "Always allow" that later turns would honour.
            action = {**action, "grantable": False}
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._raised[action["id"]] = (time.strftime("%Y-%m-%dT%H:%M:%S"), time.monotonic())
        self._pending[action["id"]] = fut
        # Argument-aware, not just name-based: run_shell is grantable in
        # general but never for an irreversible bulk delete (see
        # grants.is_grantable). Kept on the stored action so resolve() turns an
        # "always" for a card that offered none into a one-time answer.
        # An action can only narrow this (a picture-proposed write passes False).
        grantable = (action.get("grantable", True) is not False
                     and grants.is_grantable(action.get("tool", ""), action.get("args") or {}))
        action = {**action, "grantable": grantable}
        self._actions[action["id"]] = action
        # `grantable` tells the card whether to offer an "Always allow" button
        # at all — sending mail/messages never gets one (grants._NEVER_GRANTABLE),
        # and showing a button that silently does nothing would be worse than
        # not showing it.
        await self._emit({
            "type": "confirm",
            "scope_hint": grants.scope_for(action.get("tool", ""), action.get("args") or {}),
            **({"request_id": self.request_id} if self.request_id else {}),
            **action,
        })
        try:
            return await asyncio.wait_for(fut, timeout=self._timeout)
        except asyncio.TimeoutError:
            # Deny, not allow — an unattended action must fail safe. Told to
            # the client separately from a real "user denied" so a still-open
            # card can be cleared instead of sitting there answering into the
            # void.
            ended = self._record(action, "timeout", "none")
            await self._emit({"type": "confirm_timeout", "id": action["id"],
                              "waited_ms": round(ended["waited_s"] * 1000),
                              **({"request_id": self.request_id} if self.request_id else {})})
            return False
        except asyncio.CancelledError:
            if not fut.done() or fut.cancelled():
                self._record(action, "cancelled", "none")      # the turn ended with the card open
            raise
        finally:
            self._pending.pop(action["id"], None)
            self._actions.pop(action["id"], None)
            self._raised.pop(action["id"], None)

    def has_pending(self, action_id: str) -> bool:
        fut = self._pending.get(action_id)
        return bool(fut and not fut.done())

    def waiting_cards(self) -> list[dict]:
        """The cards still waiting for an answer: closed fields and a short preview."""
        cards = []
        for action_id, fut in list(self._pending.items()):
            if fut.done():
                continue
            action = self._actions.get(action_id, {})
            raised = self._raised.get(action_id)
            cards.append({"action_id": action_id, "tool": str(action.get("tool") or ""),
                          "reason": str(action.get("reason") or "")[:400],
                          "preview": str(action.get("preview") or "")[:400],
                          "raised": raised[0] if raised else ""})
        return cards

    def resolve(self, action_id: str, approved: bool, scope: str = "once",
                surface: str = "unknown") -> bool:
        fut = self._pending.get(action_id)
        if fut and not fut.done():
            action = self._actions.get(action_id, {})
            if (approved and scope == "never") or (not approved and scope == "always"):
                # A verdict and a scope that contradict each other ("allow" with
                # "never", "deny" with "always") are no card's answer: the app
                # never sends that pair. Nothing standing is recorded and the
                # action is declined (pentest #24).
                approved, scope = False, "once"
            if action.get("grantable") is False and scope == "always":
                # The card offered no "Always allow" (a picture proposed this
                # write); a client sending one anyway gets a one-time answer.
                scope = "once"
            _apply_scope(action, approved, scope)
            fut.set_result(approved)
            self._record({**action, "id": action_id}, "approved" if approved else "denied",
                         surface, scope=scope)
            return True
        return False
