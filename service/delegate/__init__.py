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
- It reads nothing and changes nothing until the owner turns the feature on;
  today it always answers NOT_ENABLED, privately when possible.
- The asker is never the owner's agent: nothing here sends on the owner's
  behalf, and nothing outside the delegate's own allow-list is disclosed.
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
    """Answer one question addressed to the bot. Placeholder: not enabled."""
    if not isinstance(request, DelegateRequest):
        return None
    return DelegateReply(NOT_ENABLED, "private" if request.private_possible else "channel")
