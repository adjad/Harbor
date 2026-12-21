"""Who may use the browser: only a turn the person started in Harbor's own window.

The rule is refusal. A turn is let in by two things the service itself does:

1. opened(): service/local_http.py wraps an /agent request that carried this launch's app
   key over a connection Harbor's card opened (service/linux/peers.py). `harbor` in a
   terminal connects by itself, and a phone has only the gateway's key. A workflow on a
   schedule, a proactive cycle, and a text or a chat message come with no such request.
2. running(): the agent loop wraps the one call it is making. A workflow or typed task that
   runs inside such a turn calls its tools another way, so it is refused as well.

A skill's words are someone else's, so a turn that uses one loses the browser for good.
What was read and what a card showed live here, and end with the turn.
"""
from __future__ import annotations

import importlib.util
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator

from service import hostplatform

TOOLS = frozenset({"read_browser_page", "browser_action"})
REFUSED = ("The browser can only be used when you ask in Harbor's own window, "
           "so nothing was read or done.")
NOT_IN_BUILD = "This version of Harbor can't use your browser yet."
SKILL = "The browser can't be used in an answer that uses a skill, so nothing was read or done."


class NotAllowed(Exception):
    """str() is a sentence for the person."""


@dataclass
class Turn:
    open: bool = True
    why_not: str = ""
    cloud: str = ""                                     # the server this turn's model is on
    read: bool = False                                  # a page's text was given to the model
    reading: Any = None                                 # tools.Reading: the page last read
    tabs: list = field(default_factory=list)            # what the numbers in the tab list mean
    settled: dict[str, Any] = field(default_factory=dict)    # a card's id -> what it showed


_turn: ContextVar[Turn | None] = ContextVar("harbor_browser_turn", default=None)
_calling: ContextVar[bool] = ContextVar("harbor_browser_call", default=False)


def available() -> bool:
    """Whether this build has the browser link: switched on by build_features.browser_link_enabled().
    On Linux, additionally requires service.linux.peers so requests are proven to come from Harbor's card.
    On macOS, requests are proven by AppKeyGuard's per-launch app key."""
    from service.build_features import browser_link_enabled
    if not browser_link_enabled():
        return False
    if hostplatform.IS_LINUX:
        return importlib.util.find_spec("service.linux.peers") is not None
    return True


@contextmanager
def opened(by_person: bool) -> Iterator[None]:
    """One /agent request. Work it leaves behind holds a turn that is closed."""
    if not (by_person and (hostplatform.IS_LINUX or available())):
        yield
        return
    turn = Turn()
    token = _turn.set(turn)
    try:
        yield
    finally:
        turn.open = False
        turn.settled.clear()
        turn.reading = None
        _turn.reset(token)


def refuse_for_skill() -> None:
    if (turn := _turn.get()) is not None:
        turn.why_not = SKILL


@contextmanager
def running(tool: Any, client: Any = None) -> Iterator[None]:
    """One call by the agent loop."""
    turn = _turn.get()
    if turn is None:
        yield
        return
    if tool.category == "skill_tool" or tool.name == "use_skill":
        refuse_for_skill()
    if tool.name not in TOOLS:
        yield
        return
    from service.vision import is_cloud
    if client is not None and is_cloud(client):
        from urllib.parse import urlsplit
        turn.cloud = urlsplit(str(getattr(client, "base_url", ""))).hostname or "a cloud provider"
    token = _calling.set(True)
    try:
        yield
    finally:
        _calling.reset(token)


def current() -> Turn:
    """This call's turn, or NotAllowed."""
    turn = _turn.get()
    if turn is None or not turn.open or not _calling.get():
        raise NotAllowed(REFUSED)
    if turn.why_not:
        raise NotAllowed(turn.why_not)
    return turn


def naming(emit):
    """`emit`, with the provider named in front of an answer that a cloud model gives after
    it was sent a page's text."""
    turn = _turn.get()
    if turn is None:
        return emit
    told = [False]

    async def wrapped(event: dict):
        kind = event.get("type")
        if kind == "clear_answer":
            told[0] = False
        elif kind in ("delta", "text") and event.get("text") and turn.read and turn.cloud and not told[0]:
            told[0] = True
            event = {**event, "text": f"(The text of this browser page was sent to {turn.cloud}.)\n\n{event['text']}"}
        await emit(event)
    return wrapped
