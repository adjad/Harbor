"""The Ask turn a running app-control task belongs to.

A task raises cards and progress lines from inside the `use_app` tool, while it
runs. The agent loop owns both ends of that: the turn's approver (which shows a
card and waits for the answer) and its event stream. `scoped` wraps run_agent and
binds them for exactly one turn, in a ContextVar reset however the turn returns or
raises. A tool runs in the turn's own task, or in a task created from it, so it
sees the binding; anything outside a turn (a scheduled run, a test, a workflow
step) sees None, and then no card can be answered yes.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from typing import Any


@dataclass(frozen=True)
class Turn:
    approver: Any = None
    emit: Any = None
    client: Any = None
    model: str = ""


_TURN: ContextVar[Turn | None] = ContextVar("harbor_screen_turn", default=None)

# run_agent's leading positional parameters, in order.
_POSITIONAL = ("client", "model", "messages", "emit", "approver")


def current() -> Turn | None:
    return _TURN.get()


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
                               client=given.get("client"), model=str(given.get("model") or "")))
        try:
            return await function(*args, **kwargs)
        finally:
            _TURN.reset(token)
    return wrapped
