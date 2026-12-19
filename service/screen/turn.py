"""The Ask turn a running app-control task belongs to.

A task raises cards and progress lines from inside the `use_app` tool, while it
runs. The agent loop owns both ends of that: the turn's approver (which shows a
card and waits for the answer) and its event stream. `scoped` wraps run_agent and
binds them for exactly one turn, in a ContextVar reset however the turn returns or
raises. A tool runs in the turn's own task, or in a task created from it, so it
sees the binding; anything outside a turn (a scheduled run, a test, a workflow
step) sees None, and then no card can be answered yes.

Where the turn started is kept apart from that (`started_here`). Only an /agent
request that did not come through the phone gateway (service/main.py's runner,
from the marker the gateway itself adds to the body it forwards) is "on this
Mac". Anything else, a phone turn and anything outside an /agent request,
reads as not on this Mac, and app control refuses it (REMOTE_REFUSAL): nobody
may be at the Mac to see what it does.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from typing import Any, Iterator

REMOTE_REFUSAL = "App control only runs when you ask on this Mac."


@dataclass(frozen=True)
class Turn:
    approver: Any = None
    emit: Any = None
    client: Any = None
    model: str = ""
    # The person's own message for this turn (the last user message run_agent was
    # given), "" when there is none. Added for service/screen/risk.py.
    prompt: str = ""


_TURN: ContextVar[Turn | None] = ContextVar("harbor_screen_turn", default=None)

# run_agent's leading positional parameters, in order.
_POSITIONAL = ("client", "model", "messages", "emit", "approver")


_ON_THIS_MAC: ContextVar[bool] = ContextVar("harbor_screen_on_this_mac", default=False)


# Inside a use_app call: the person's own words for the turn ("" when unknown). None
# outside one (unit tests, the bench), where the task alone is the request.
_PERSON: ContextVar[str | None] = ContextVar("harbor_screen_person_words", default=None)


def current() -> Turn | None:
    return _TURN.get()


def person_words() -> str | None:
    return _PERSON.get()


@contextmanager
def person_said(text: str) -> Iterator[None]:
    """Bind the person's own words while one use_app task runs (service/screen/tools.py)."""
    token = _PERSON.set(text if isinstance(text, str) else "")
    try:
        yield
    finally:
        _PERSON.reset(token)


def last_user_text(messages: Any) -> str:
    """The text of the last user message in a chat message list, or ""."""
    if not isinstance(messages, (list, tuple)):
        return ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(part.get("text", "") for part in content
                                if isinstance(part, dict) and isinstance(part.get("text"), str))
            return ""
    return ""


def on_this_mac() -> bool:
    """True only inside an /agent turn that was asked on this Mac (not the phone)."""
    return _ON_THIS_MAC.get() is True


@contextmanager
def started_here(on_mac: bool) -> Iterator[None]:
    """Mark the turn run inside this block as asked on this Mac (True) or not."""
    token = _ON_THIS_MAC.set(on_mac is True)
    try:
        yield
    finally:
        _ON_THIS_MAC.reset(token)


def bind(turn: Turn | None):
    return _TURN.set(turn)


def reset(token) -> None:
    _TURN.reset(token)


def scoped(function):
    """Bind run_agent's approver, emit, client and model for the turn it runs."""
    @wraps(function)
    async def wrapped(*args, **kwargs):
        given = dict(zip(_POSITIONAL, args))
        given.update({k: kwargs[k] for k in _POSITIONAL if k in kwargs})
        token = _TURN.set(Turn(approver=given.get("approver"), emit=given.get("emit"),
                               client=given.get("client"), model=str(given.get("model") or ""),
                               prompt=last_user_text(given.get("messages"))))
        try:
            return await function(*args, **kwargs)
        finally:
            _TURN.reset(token)
    return wrapped
