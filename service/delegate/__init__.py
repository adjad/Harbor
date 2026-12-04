"""The "ask my Harbor" seam: what the Slack and Discord bots call when someone
addresses them.

Contract (the delegate builder replaces the body of handle(), nothing else):

    reply = await handle(DelegateRequest(...))

DelegateRequest carries who asked and where:
  platform         "slack" | "discord"
  workspace_id     the Slack team id or Discord server (guild) id
  channel_id       where the question was asked
  asker_id         the platform's user id of the person asking
  asker_name       their display name, as the platform shows it
  text             the question, with the bot mention removed
  private_possible whether the adapter can answer privately (a Slack
                   ephemeral message or DM, a Discord DM); False means any
                   reply is seen by the whole channel
  thread_id        the thread to answer in, if any

DelegateReply says what to post:
  text             the answer, plain text, already safe to show the asker
  visibility       "private" (only the asker sees it) or "channel"; an adapter
                   that cannot honour "private" must not post at all
  follow_up        an opaque handle when the answer waits on the owner (e.g.
                   an approval); "" otherwise. The adapter passes it back
                   unchanged on a later handle() call if it needs to.

Rules the adapters rely on:
- handle() never raises and never blocks for long; it returns a reply or None
  (None: post nothing).
- It reads nothing, changes nothing and returns None (post nothing) until the owner
  turns the feature on, for that app, in Settings › Apps.
- The asker is never the owner's agent: nothing here sends on the owner's
  behalf, and nothing outside the delegate's own allow-list is disclosed.

Replies that come later (an answer after the owner approves the asker, a meeting the
owner accepted, "they're free now"): `await drain(platform)` returns them as
`Delivery(platform, workspace_id, channel_id, asker_id, thread_id, text, follow_up)`,
removing them as it does. Post each one privately to the asker; drop one that can't be.
An adapter that never calls drain() just leaves the asker to ask again.

The implementation lives in service/delegate/engine.py; docs/platforms.md describes
the boundary.
"""
from __future__ import annotations

from dataclasses import dataclass

VISIBILITIES = ("private", "channel")
NOT_ENABLED = "Harbor isn't answering questions here yet."


@dataclass(frozen=True)
class DelegateRequest:
    platform: str
    workspace_id: str
    channel_id: str
    asker_id: str
    asker_name: str
    text: str
    private_possible: bool = False
    thread_id: str = ""


@dataclass(frozen=True)
class DelegateReply:
    text: str
    visibility: str = "private"
    follow_up: str = ""


async def handle(request: DelegateRequest) -> DelegateReply | None:
    """Answer one question addressed to the bot. Never raises."""
    if not isinstance(request, DelegateRequest) or request.platform not in ("slack", "discord"):
        return None
    if not all(isinstance(getattr(request, f), str) for f in
               ("workspace_id", "channel_id", "asker_id", "asker_name", "text", "thread_id")):
        return None
    try:
        from service.delegate import engine
        reply = await engine.handle(request)
    except Exception:  # noqa: BLE001 - a failure posts nothing
        import logging
        logging.getLogger(__name__).warning("delegate question failed", exc_info=True)
        return None
    if reply is None or not isinstance(reply, DelegateReply) or reply.visibility not in VISIBILITIES:
        return None
    return reply


async def drain(platform: str) -> list:
    """Replies waiting to be posted privately on `platform` (engine.Delivery). Never raises."""
    try:
        from service.delegate import engine
        return await engine.drain(platform)
    except Exception:  # noqa: BLE001
        return []
