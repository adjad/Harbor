"""The Discord bot's "ask my Harbor" path: the /ask slash command, mentions of
the bot in a server, and DMs to the bot. Each becomes a DelegateRequest for
service.delegate.handle(), and its DelegateReply is posted exactly as returned:

  None                 post nothing (a deferred /ask is deleted);
  visibility private   /ask: the ephemeral deferred reply (only the asker sees it);
                       a DM to the bot: the DM; a mention in a channel: NOTHING;
  visibility channel   /ask in a server: a channel message from the bot (if the
                       bot may post there; otherwise the private reply);
                       a mention: a reply to it; a DM: the DM.

Checked against Discord's developer documentation (Receiving and Responding;
Application Commands; Message resource):
  - Gateway INTERACTION_CREATE must be answered over HTTP, POST
    /interactions/{id}/{token}/callback, within 3 seconds: we defer first (type 5,
    DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE) with flags 64 (EPHEMERAL), the only
    flag a deferral takes, then edit PATCH /webhooks/{app}/{token}/messages/@original
    (the token lasts 15 minutes), or DELETE it to post nothing;
  - member.user in a server, user in a DM; context 0 GUILD, 1 BOT_DM;
  - a CHAT_INPUT command is type 1 with a required STRING (type 3) option;
    POST /applications/{id}/commands creates or overwrites one by name;
  - allowed_mentions {"parse": []} suppresses every ping; every post here uses it
    (a reply to a mention may ping only the person who asked).

Bots and the bot itself are ignored. A cheap per-asker flood guard sits in
front; the delegate does the real allow-listing and rate limiting. Nothing here
logs message text.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from typing import TYPE_CHECKING

from service.platforms.discord_rest import DiscordError

if TYPE_CHECKING:  # pragma: no cover
    from service.platforms.discord import DiscordAdapter

log = logging.getLogger("service.platforms.discord")

COMMAND = {
    "name": "ask",
    "type": 1,
    "description": "Ask the owner's Harbor assistant a question",
    "options": [{"type": 3, "name": "question", "description": "What do you want to ask?",
                 "required": True, "max_length": 1500}],
    "contexts": [0, 1],
    "integration_types": [0],
}
EPHEMERAL = 1 << 6
NO_PINGS = {"parse": []}
FLOOD_LIMIT = 5          # questions per asker
FLOOD_WINDOW_S = 60.0
DELEGATE_TIMEOUT_S = 600.0   # well inside the interaction token's 15 minutes
MAX_POST = 2000
SLOW_DOWN = "You've asked a lot at once. Try again in a minute."


class FloodGuard:
    def __init__(self, limit: int = FLOOD_LIMIT, window: float = FLOOD_WINDOW_S, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self._seen: dict[str, deque] = {}
        self._busy: set[str] = set()

    def admit(self, asker: str) -> bool:
        now = self.clock()
        times = self._seen.setdefault(asker, deque())
        while times and now - times[0] > self.window:
            times.popleft()
        if asker in self._busy or len(times) >= self.limit:
            return False
        times.append(now)
        self._busy.add(asker)
        if len(self._seen) > 5000:   # bounded
            for key in [k for k, v in self._seen.items() if not v][:1000]:
                self._seen.pop(key, None)
        return True

    def done(self, asker: str) -> None:
        self._busy.discard(asker)


async def register_command(adapter: "DiscordAdapter") -> bool:
    """Make sure /ask exists for the bot's application. Non-fatal on failure."""
    rest, app_id = adapter._rest, adapter._app_id
    if rest is None or not app_id:
        return False
    try:
        existing = await rest.request("GET", f"/applications/{app_id}/commands")
        for cmd in existing or []:
            if (isinstance(cmd, dict) and cmd.get("name") == COMMAND["name"]
                    and cmd.get("description") == COMMAND["description"]
                    and len(cmd.get("options") or []) == 1):
                return True
        await rest.request("POST", f"/applications/{app_id}/commands", json=COMMAND)
        return True
    except DiscordError:
        log.info("discord: couldn't register the /ask command")
        return False


def _name(user: dict, member: dict | None = None) -> str:
    member = member or {}
    from service.platforms.names import clean_name, register
    name = clean_name(member.get("nick") or user.get("global_name") or user.get("username"))
    if name:
        register("discord", [name])
    return name


def _clip(text: str) -> str:
    text = str(text or "").strip()
    return text if len(text) <= MAX_POST else text[:MAX_POST - 1] + "…"


async def _ask(adapter: "DiscordAdapter", request):
    from service import delegate
    try:
        reply = await asyncio.wait_for(delegate.handle(request), DELEGATE_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - handle() never raises; a timeout posts nothing
        return None
    if reply is None or not isinstance(reply, delegate.DelegateReply):
        return None
    if reply.visibility not in delegate.VISIBILITIES or not str(reply.text or "").strip():
        return None
    return reply


# -- /ask ----------------------------------------------------------------------

async def on_interaction(adapter: "DiscordAdapter", d: dict) -> None:
    from service.delegate import DelegateRequest
    rest, app_id = adapter._rest, adapter._app_id
    if rest is None or not isinstance(d, dict) or d.get("type") != 2:
        return
    data = d.get("data") or {}
    if data.get("name") != COMMAND["name"]:
        return
    member = d.get("member") or None
    user = (member or {}).get("user") or d.get("user") or {}
    asker = str(user.get("id") or "")
    if not asker or user.get("bot") or asker == adapter._bot_id:
        return
    iid, token = str(d.get("id") or ""), str(d.get("token") or "")
    application = str(d.get("application_id") or app_id)
    callback = f"/interactions/{iid}/{token}/callback"
    if not adapter._flood.admit(asker):
        try:
            await rest.request("POST", callback, json={
                "type": 4, "data": {"content": SLOW_DOWN, "flags": EPHEMERAL,
                                    "allowed_mentions": NO_PINGS}})
        except DiscordError:
            pass
        return
    try:
        # Acknowledge first (Discord's 3-second deadline): privately, so
        # nothing shows in the channel unless the reply says so.
        try:
            await rest.request("POST", callback, json={"type": 5, "data": {"flags": EPHEMERAL}})
        except DiscordError:
            log.info("discord: couldn't acknowledge /ask")
            return
        question = ""
        for option in data.get("options") or []:
            if isinstance(option, dict) and option.get("name") == "question":
                question = str(option.get("value") or "")
        guild_id = str(d.get("guild_id") or "")
        channel_id = str(d.get("channel_id") or (d.get("channel") or {}).get("id") or "")
        channel_type = (d.get("channel") or {}).get("type")
        request = DelegateRequest(
            platform="discord", workspace_id=guild_id, channel_id=channel_id,
            asker_id=asker, asker_name=_name(user, member), text=question.strip(),
            private_possible=True,
            thread_id=channel_id if channel_type in (10, 11, 12) else "")
        reply = await _ask(adapter, request)
        original = f"/webhooks/{application}/{token}/messages/@original"
        if reply is None:
            await _quiet(rest.request("DELETE", original))
            return
        text = _clip(reply.text)
        if reply.visibility == "channel" and guild_id and channel_id:
            try:
                await rest.request("POST", f"/channels/{channel_id}/messages",
                                   json={"content": text, "allowed_mentions": NO_PINGS})
                await _quiet(rest.request("DELETE", original))
                return
            except DiscordError as exc:
                if not exc.outcome_known:
                    # It may have been posted: never post it twice.
                    await _quiet(rest.request("DELETE", original))
                    return
                # Not allowed to post there: the asker still gets the answer,
                # privately (more private than asked, never less).
        await _quiet(rest.request("PATCH", original,
                                  json={"content": text, "allowed_mentions": NO_PINGS}))
    finally:
        adapter._flood.done(asker)


async def _quiet(call) -> None:
    try:
        await call
    except DiscordError:
        pass


# -- mentions and DMs ------------------------------------------------------------

def addresses_bot(d: dict, bot_id: str) -> bool:
    """A server message that mentions the bot (not a reply ping alone), or a DM to it."""
    if not d.get("guild_id"):
        return True
    mention = re.compile(rf"<@!?{re.escape(bot_id)}>")
    return bool(mention.search(str(d.get("content") or "")))


async def on_message(adapter: "DiscordAdapter", d: dict) -> None:
    """A message that addresses the bot (see addresses_bot), from a person."""
    from service.delegate import DelegateRequest
    rest = adapter._rest
    author = d.get("author") or {}
    asker = str(author.get("id") or "")
    if rest is None or not asker or asker == adapter._bot_id or author.get("bot") \
            or d.get("webhook_id") or d.get("type") not in (0, 19):
        return
    guild_id = str(d.get("guild_id") or "")
    channel_id = str(d.get("channel_id") or "")
    is_dm = not guild_id
    if not adapter._flood.admit(asker):
        return
    try:
        text = re.sub(rf"<@!?{re.escape(adapter._bot_id)}>", " ", str(d.get("content") or ""))
        request = DelegateRequest(
            platform="discord", workspace_id=guild_id, channel_id=channel_id, asker_id=asker,
            asker_name=_name(author, d.get("member")), text=" ".join(text.split()),
            private_possible=is_dm,
            thread_id=channel_id if adapter._is_thread(channel_id) else "")
        reply = await _ask(adapter, request)
        if reply is None:
            return
        if reply.visibility == "private" and not is_dm:
            # The only place to answer is the channel, which everyone sees.
            return
        body = {"content": _clip(reply.text), "allowed_mentions": dict(NO_PINGS)}
        if not is_dm:
            body["message_reference"] = {"message_id": str(d.get("id") or ""),
                                         "channel_id": channel_id, "guild_id": guild_id,
                                         "fail_if_not_exists": False}
            body["allowed_mentions"] = {"parse": [], "replied_user": True}
        try:
            await rest.request("POST", f"/channels/{channel_id}/messages", json=body)
        except DiscordError:
            log.info("discord: couldn't post the bot's answer")
    finally:
        adapter._flood.done(asker)


# -- later replies (service.delegate.drain) ----------------------------------------

DRAIN_INTERVAL_S = 60.0


async def deliver_drained(adapter: "DiscordAdapter") -> int:
    """Post each reply the delegate released since the last call privately: a
    DM from the bot to that asker, never a server channel. One that can't be
    delivered (the person blocks DMs from server members, left, ...) is
    dropped silently. Returns how many were posted. Only while connected."""
    rest = adapter._rest
    if rest is None or not adapter.status().connected:
        return 0
    from service import delegate
    items = await delegate.drain("discord")
    posted = 0
    for item in items or []:
        if getattr(item, "platform", "discord") != "discord":
            continue
        asker = str(getattr(item, "asker_id", "") or "")
        text = _clip(getattr(item, "text", "") or "")
        if not asker or not text or asker == adapter._bot_id:
            continue
        try:
            dm = await rest.request("POST", "/users/@me/channels", json={"recipient_id": asker})
            dm_id = str((dm or {}).get("id") or "")
            if not dm_id or (dm or {}).get("type") not in (1, None):
                continue
            await rest.request("POST", f"/channels/{dm_id}/messages",
                               json={"content": text, "allowed_mentions": NO_PINGS})
            posted += 1
        except DiscordError:
            log.info("discord: a later reply couldn't be delivered; dropped")
    return posted


async def drain_loop(adapter: "DiscordAdapter", interval: float = DRAIN_INTERVAL_S) -> None:
    """About once a minute while the listener runs (stop_listener cancels it)."""
    while True:
        await asyncio.sleep(interval)
        try:
            await deliver_drained(adapter)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad pass never ends the loop
            log.info("discord: delivering later replies failed")
