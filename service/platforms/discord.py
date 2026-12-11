"""Discord adapter: the owner's own Discord bot, over the Gateway and the HTTP API.

Official bot only. The owner creates a Discord application with a bot, turns on
the Message Content intent, invites the bot to their servers, and pastes its
token in Settings › Apps (saved in the login Keychain, account discord-bot, read
here only through credentials.read_token_async). Harbor never uses a person's
own account token ("self-bot"): Discord forbids it.

So, plainly: Harbor sees the server channels the BOT can see, not the owner's
personal DMs or group DMs, and everything it sends is posted BY THE BOT, not as
the owner.

Everything runs on this Mac: HTTPS requests to discord.com (discord_rest) and
one outbound Gateway websocket (discord_gateway). No inbound port, no relay.

  discord_rest.py      the HTTP client: bot auth, rate-limit buckets, 429s
  discord_gateway.py   the Gateway session: heartbeat, identify, resume, reconnect
  discord_channels.py  servers, channels, threads and the bot's permissions
  discord_bot.py       /ask, mentions and DMs → service.delegate

Privacy: the token is held in memory only while connected and is never logged
or returned; message text is never logged; nothing from an unselected channel
is stored or fetched (selection.is_selected before every store.add and every
history request; the store checks again).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import Any, Callable

from service.platforms import credentials, selection, store
from service.platforms.base import (AdapterStatus, Capabilities, Channel, CredentialField,
                                    PlatformAdapter, SendResult, Setup, words)
from service.platforms.discord_bot import FloodGuard
from service.platforms.discord_channels import server_name
from service.platforms.names import clean_name
from service.platforms.discord_rest import AuthError, DiscordError, DiscordREST

log = logging.getLogger("service.platforms.discord")

PLATFORM = "discord"
ACCOUNT = "discord-bot"
MESSAGE_URL = "https://discord.com/channels/{guild}/{channel}/{message}"
# Application flags (GET /applications/@me): the Message Content intent turned
# on, for a bot in 100+ servers (approved) or under 100 (the Bot page toggle).
FLAG_MESSAGE_CONTENT = 1 << 18
FLAG_MESSAGE_CONTENT_LIMITED = 1 << 19
MAX_TEXT = 2000
BACKFILL_MESSAGES = 50
# After a gap, history is read forward 100 at a time, at most this many pages.
BACKFILL_PAGES = 5
# Ids of the last posts send() made for the owner: theirs ("out") when stored.
MAX_SENT_IDS = 200
# Message types that are people talking: DEFAULT and REPLY. Joins, pins,
# boosts, thread starters and the rest are system noise.
CHAT_TYPES = (0, 19)
DISCORD_EPOCH_MS = 1420070400000

INTENT_PLACE = ("the Discord Developer Portal › your application › Bot › Privileged Gateway "
                "Intents")
NO_INTENT = (f"Turn on the Message Content intent in {INTENT_PLACE}, save, then connect again. "
             "Harbor needs it to read the channels you pick.")
BAD_TOKEN = ("Discord didn't accept the bot token. In the Discord Developer Portal › your "
             "application › Bot, reset the token and paste the new one here.")
NO_TOKEN = "No Discord bot token is saved. Paste the bot's token here first."
UNREACHABLE = words("Couldn't reach Discord. Check the Mac's internet connection and try again.")
SCOPE_NOTE = ("Harbor sees the server channels the bot can see, not your own DMs, and anything "
              "it sends is posted by the bot, not as you.")
NO_SERVER = ("The bot isn't in any server yet. Invite it with the bot and applications.commands "
             "scopes (see Harbor's Discord setup steps).")
NO_PERMISSION = ("The bot can't read any text channel. In each server's channel settings, give "
                 "the bot View Channels and Read Message History.")
MISSED_HISTORY = "Some recent history couldn't be fetched from Discord."


def _snowflake_time(value: str) -> float:
    try:
        return ((int(value) >> 22) + DISCORD_EPOCH_MS) / 1000.0
    except (TypeError, ValueError):
        return 0.0


def _id_number(value: Any) -> int:
    """A snowflake id as a number, for ordering (0 when it isn't one)."""
    value = str(value or "")
    return int(value) if value.isdigit() else 0


def _parse_time(raw: Any, message_id: str) -> float:
    if isinstance(raw, str) and raw:
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return _snowflake_time(message_id)


class DiscordAdapter(PlatformAdapter):
    id = PLATFORM
    label = "Discord"
    capabilities = Capabilities(can_read=True, can_send=True, has_channels=True, delegate=True)
    setup = Setup(kind="tokens", fields=(
        CredentialField(ACCOUNT, "Bot token",
                        help="Developer Portal › your application › Bot › Reset Token. Harbor "
                             "reads and posts as this bot, never as you."),
    ), steps=(
        "In the Discord Developer Portal, create an application; on its Bot page, turn on the "
        "Message Content intent, then turn off Public Bot (so only you can add the bot to a "
        "server) and Requires OAuth2 Code Grant. You are the bot's developer, under Discord's "
        "Developer Terms of Service and Developer Policy.",
        "Invite the bot to your servers (OAuth2 › URL Generator: scopes bot and "
        "applications.commands; permissions View Channels, Send Messages, Send Messages in "
        "Threads, Read Message History).",
        "Paste the bot token here; it is saved in your Keychain. Harbor sees what the bot can "
        "see, not your own DMs, and anything it sends comes from the bot.",
    ))

    def __init__(self, *, transport=None, ws_connect: Callable | None = None,
                 sleep: Callable | None = None, pause: Callable | None = None,
                 jitter: Callable[[], float] | None = None, drain_interval: float = 60.0):
        # Test seams: an httpx transport, a websocket factory, and waits.
        self._transport = transport
        self._ws_connect = ws_connect
        self._sleep = sleep
        self._pause = pause
        self._jitter = jitter
        self.drain_interval = drain_interval
        self._reset()

    def _reset(self) -> None:
        self._token = ""
        self._rest: DiscordREST | None = None
        self._status = AdapterStatus(detail="Discord isn't connected.")
        self._bot_id = ""
        self._bot_name = ""
        self._app_id = ""
        self._guilds: dict[str, str] = {}
        self._channels: dict = {}
        self._threads: set[str] = set()
        self._gateway = None
        self._gateway_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._sink: Callable | None = None
        self._flood = FloodGuard()
        self._backfill_running = False
        self._backfill_again = False
        self._picked_now: set[str] = set()   # picked while connected: read first next pass
        self._sent: dict[str, None] = {}
        self.permission_note = ""     # from discovery: channels the bot can't read
        self.backfill_note = ""       # from backfill: picked channels it can't read

    # -- connection ------------------------------------------------------------
    async def connect(self) -> AdapterStatus:
        await self.disconnect()
        self._status = AdapterStatus(state="connecting", detail="Connecting to Discord…")
        token = await credentials.read_token_async(ACCOUNT)
        if not token:
            self._status = AdapterStatus(state="error", detail=NO_TOKEN)
            return self._status
        rest = DiscordREST(token, transport=self._transport, sleep=self._sleep)
        try:
            me = await rest.request("GET", "/users/@me")
            app = await rest.request("GET", "/applications/@me")
            from service.platforms.discord_channels import list_guilds
            guilds = await list_guilds(rest)
        except AuthError:
            await rest.aclose()
            self._status = AdapterStatus(state="error", detail=BAD_TOKEN)
            return self._status
        except DiscordError as exc:
            await rest.aclose()
            detail = UNREACHABLE if exc.status in (0,) or exc.status >= 500 else \
                f"Discord refused the connection: {exc}"
            self._status = AdapterStatus(state="error", detail=detail)
            return self._status
        flags = int((app or {}).get("flags") or 0)
        if not flags & (FLAG_MESSAGE_CONTENT | FLAG_MESSAGE_CONTENT_LIMITED):
            await rest.aclose()
            self._status = AdapterStatus(state="error", detail=NO_INTENT)
            return self._status
        self._token, self._rest = token, rest
        self._bot_id = str((me or {}).get("id") or "")
        self._bot_name = clean_name((me or {}).get("global_name")
                                    or (me or {}).get("username")) or "your bot"
        self._app_id = str((app or {}).get("id") or "")
        self._guilds = guilds
        self._set_connected()
        # Off connect's path (registry.start_all gives connect 30 s): /ask is
        # registered in the background; failure only means no slash command.
        from service.platforms import discord_bot
        self._spawn(discord_bot.register_command(self))
        return self._status

    def _account_label(self) -> str:
        count = len(self._guilds)
        return f"{self._bot_name} (bot) · {count} server{'' if count == 1 else 's'}"

    def _set_connected(self, note: str = "") -> None:
        if not self._guilds:
            note = NO_SERVER
        detail = " ".join(x for x in (
            f"Connected as the bot {self._bot_name}.", note or self.permission_note,
            self.backfill_note, SCOPE_NOTE)
            if x)
        self._status = AdapterStatus(connected=True, state="connected", detail=detail,
                                     account_label=self._account_label())

    async def disconnect(self) -> None:
        await self.stop_listener()
        rest = self._rest
        self._reset()
        if rest is not None:
            await rest.aclose()

    def status(self) -> AdapterStatus:
        return self._status

    # -- channels --------------------------------------------------------------
    async def list_channels(self):
        """A base.Discovery: complete only when every server was listed and
        read in full; complete_groups names the servers that were."""
        if self._rest is None or not self._status.connected:
            return []
        from service.platforms.discord_channels import discover
        chosen = selection.selected(PLATFORM)
        picked = {c.id: c.group_id for c in selection.discovered(PLATFORM) if c.id in chosen}
        try:
            found = await discover(self._rest, self._bot_id, picked)
        except AuthError:
            await self._fatal(BAD_TOKEN)
            raise
        # A failure of the server list itself propagates: the caller keeps the
        # old list. One server failing only makes the discovery partial.
        self._guilds = found.guilds
        self._channels = {**self._channels, **found.channels}
        self._threads |= {c.id for c in found.channels.values() if c.thread}
        readable = found.readable()
        if self._guilds and not readable and found.complete:
            self.permission_note = NO_PERMISSION
        elif found.no_history:
            self.permission_note = (
                f"The bot can see {found.no_history} channel"
                f"{'' if found.no_history == 1 else 's'} it can't read: give it Read Message "
                "History there to pick them.")
        else:
            self.permission_note = ""
        self._set_connected()
        return found.shared()

    def _is_thread(self, channel_id: str) -> bool:
        return channel_id in self._threads

    def _channel(self, channel_id: str) -> Channel | None:
        for channel in selection.discovered(PLATFORM):
            if channel.id == channel_id:
                return channel
        return None

    # -- listening -------------------------------------------------------------
    async def start_listener(self, sink) -> None:
        if self._rest is None or not self._status.connected or self._gateway_task is not None:
            return
        self._sink = sink
        from service.platforms.discord_gateway import (DEFAULT_GATEWAY, GatewaySession,
                                                       safe_gateway_url, websockets_connect)
        try:
            info = await self._rest.request("GET", "/gateway/bot")
            url = str((info or {}).get("url") or "")
            if not safe_gateway_url(url):
                url = DEFAULT_GATEWAY
        except AuthError:
            await self._fatal(BAD_TOKEN)
            return
        except DiscordError:
            url = DEFAULT_GATEWAY
        kwargs = {}
        if self._jitter is not None:
            kwargs["jitter"] = self._jitter
        if self._pause is not None:
            kwargs["pause"] = self._pause
        self._gateway = GatewaySession(self._token, url,
                                       connect=self._ws_connect or websockets_connect,
                                       on_dispatch=self._on_dispatch, on_state=self._on_state,
                                       **kwargs)
        self._gateway_task = asyncio.create_task(self._gateway.run())
        from service.platforms import discord_bot
        self._spawn(discord_bot.drain_loop(self, self.drain_interval))

    async def stop_listener(self) -> None:
        gateway, task = self._gateway, self._gateway_task
        self._gateway = self._gateway_task = None
        if gateway is not None:
            await gateway.stop()
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        tasks = list(self._tasks)
        self._tasks.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _on_state(self, state: str, code: int | None) -> None:
        if state == "fatal":
            if code == 4004:
                detail = BAD_TOKEN
            elif code == 4014:
                detail = NO_INTENT
            else:
                detail = "Discord closed the connection and asked Harbor not to retry."
            self._spawn(self._fatal(detail))
        elif state == "reconnecting":
            store.mark_unavailable(PLATFORM, "Reconnecting to Discord.", "network")
        elif state == "resumed":
            # Discord replays what was missed on a resume: no gap to fill.
            store.mark_ready(PLATFORM)
        elif state == "ready":
            # A new session (first connect, or the old one couldn't resume):
            # fetch what may have been missed.
            self._spawn(self.backfill())

    async def _fatal(self, detail: str) -> None:
        store.mark_unavailable(PLATFORM, detail, "auth")
        gateway, self._gateway = self._gateway, None
        self._gateway_task = None
        if gateway is not None:
            await gateway.stop()
        rest, self._rest, self._token = self._rest, None, ""
        if rest is not None:
            await rest.aclose()
        self._status = AdapterStatus(state="error", detail=detail)
        try:
            from service.platforms import registry
            registry.sync_tool_availability()
        except Exception:  # noqa: BLE001
            pass

    async def _on_dispatch(self, kind: str, d: Any) -> None:
        if not isinstance(d, dict):
            return
        if kind == "READY":
            user = d.get("user") or {}
            self._bot_id = str(user.get("id") or self._bot_id)
            self._app_id = str((d.get("application") or {}).get("id") or self._app_id)
        elif kind == "MESSAGE_CREATE":
            self._on_message(d)
        elif kind == "MESSAGE_UPDATE":
            self._on_edit(d)
        elif kind == "MESSAGE_DELETE":
            self._forget(str(d.get("channel_id") or ""), [str(d.get("id") or "")])
        elif kind == "MESSAGE_DELETE_BULK":
            self._forget(str(d.get("channel_id") or ""), [str(i) for i in d.get("ids") or []])
        elif kind == "INTERACTION_CREATE":
            from service.platforms import discord_bot
            self._spawn(discord_bot.on_interaction(self, d))
        elif kind == "GUILD_CREATE" and d.get("id") and not d.get("unavailable"):
            self._guilds[str(d["id"])] = server_name(d.get("name"))
            self._set_connected()
        elif kind == "GUILD_DELETE" and d.get("id") and not d.get("unavailable"):
            self._guilds.pop(str(d["id"]), None)
            self._set_connected()
        elif kind in ("THREAD_CREATE", "THREAD_UPDATE") and d.get("id"):
            self._threads.add(str(d["id"]))

    def _on_message(self, d: dict) -> None:
        from service.platforms import discord_bot
        author = d.get("author") or {}
        own = str(author.get("id") or "") == self._bot_id
        if (not own and not author.get("bot") and not d.get("webhook_id")
                and self._bot_id and discord_bot.addresses_bot(d, self._bot_id)):
            self._spawn(discord_bot.on_message(self, d))
        channel_id = str(d.get("channel_id") or "")
        if not d.get("guild_id") or not selection.is_selected(PLATFORM, channel_id):
            return
        record = self._record(d)
        if record is not None and self._sink is not None:
            self._sink(record)

    def _on_edit(self, d: dict) -> None:
        channel_id = str(d.get("channel_id") or "")
        message_id = str(d.get("id") or "")
        if "content" not in d or not selection.is_selected(PLATFORM, channel_id):
            return
        for held in store.messages(PLATFORM, channel_id):
            if held.message_id == message_id:
                merged = {**held.to_dict()}
                text = self._text(d)
                if not text:
                    return
                merged["text"] = text
                record = store.ChatMessage.from_dict(merged)
                if record is not None and self._sink is not None:
                    self._sink(record)
                return

    def _forget(self, channel_id: str, ids: list[str]) -> None:
        """A message deleted on Discord is deleted here too."""
        if not channel_id or not selection.is_selected(PLATFORM, channel_id):
            return
        gone = {i for i in ids if i}
        store.remove(PLATFORM, gone)

    # -- records ---------------------------------------------------------------
    def _text(self, d: dict) -> str:
        text = str(d.get("content") or "")
        for user in d.get("mentions") or []:
            if isinstance(user, dict) and user.get("id"):
                name = _display(user, user.get("member"))
                text = re.sub(rf"<@!?{re.escape(str(user['id']))}>", f"@{name}", text)
        labels = {c.id: c.label for c in selection.discovered(PLATFORM)}
        text = re.sub(r"<#(\d+)>", lambda m: labels.get(m.group(1), "#channel"), text)
        text = re.sub(r"<@&\d+>", "@role", text)
        files = [str(a.get("filename") or "file") for a in d.get("attachments") or []
                 if isinstance(a, dict)]
        if files:
            text = (text + " " if text else "") + " ".join(f"[attachment: {f}]" for f in files[:5])
        return text.strip()

    def _record(self, d: dict) -> store.ChatMessage | None:
        author = d.get("author") or {}
        own = str(author.get("id") or "") == self._bot_id
        if d.get("type") not in CHAT_TYPES or d.get("webhook_id") or (author.get("bot") and not own):
            return None
        message_id = str(d.get("id") or "")
        channel_id = str(d.get("channel_id") or "")
        guild_id = str(d.get("guild_id") or "")
        text = self._text(d)
        if not message_id or not text:
            return None
        channel = self._channel(channel_id)
        name = _display(author, d.get("member"))
        if own:
            name = f"{name} (your bot)"
        # A post send() made for the owner is the owner's reply, so it answers
        # earlier messages in that channel (chat_attention). The bot's other
        # posts (answers to people who ask it) are not the owner's words.
        direction = "out" if own and message_id in self._sent else "in"
        return store.ChatMessage(
            platform=PLATFORM, channel_id=channel_id,
            channel_label=channel.label if channel else "", channel_kind="channel",
            sender_id=str(author.get("id") or ""), sender_name=name, direction=direction,
            timestamp=_parse_time(d.get("timestamp"), message_id), text=text,
            message_id=message_id,
            url=MESSAGE_URL.format(guild=guild_id, channel=channel_id, message=message_id)
            if guild_id else "")

    # -- backfill --------------------------------------------------------------
    def on_selection_changed(self, added: list[str]) -> None:
        """Channels picked while connected: their history is fetched now, not
        at the next new Gateway session, ahead of the channels already read."""
        if added and self._rest is not None and self._sink is not None \
                and self._gateway_task is not None:
            self._picked_now.update(str(c) for c in added)
            self._spawn(self.backfill())

    async def backfill(self) -> int:
        """Recent history of the selected channels (at connect, after a
        session that could not resume, and when channels are picked). One at a
        time: a request during a running one asks for one more pass after it.
        Returns how many records were passed on."""
        if self._rest is None:
            return 0
        if self._backfill_running:
            self._backfill_again = True
            return 0
        self._backfill_running = True
        passed = 0
        try:
            while True:
                self._backfill_again = False
                passed += await self._backfill_pass()
                if not self._backfill_again or self._rest is None:
                    return passed
        finally:
            self._backfill_running = False

    async def _backfill_pass(self) -> int:
        passed = 0
        problem = ""
        missed = False
        # Every picked channel, however many (a server's "All" picks them at
        # once); the ones just picked first, so they show at once.
        chosen = selection.selected(PLATFORM)
        first = sorted(self._picked_now & chosen)
        self._picked_now = set()
        for channel_id in first + sorted(chosen.difference(first)):
            if not selection.is_selected(PLATFORM, channel_id):
                continue
            channel = self._channel(channel_id)
            guild_id = channel.group_id if channel else ""
            held = store.messages(PLATFORM, channel_id)
            after = max(held, key=lambda m: _id_number(m.message_id)).message_id if held else ""
            try:
                rows = await self._history(channel_id, after)
            except AuthError:
                await self._fatal(BAD_TOKEN)
                return passed
            except DiscordError as exc:
                if exc.status in (403, 404):
                    problem = ("The bot can't read some channels you picked. Give it View "
                               "Channels and Read Message History there.")
                    continue
                # A 5xx, a timeout or a long rate limit on one channel: the
                # Gateway is live and storing messages, so the other channels
                # are still read and Discord stays readable.
                missed = True
                continue
            for row in rows:
                row = {**row, "guild_id": row.get("guild_id") or guild_id}
                if not selection.is_selected(PLATFORM, channel_id):
                    break
                record = self._record(row)
                if record is not None and self._sink is not None:
                    self._sink(record)
                    passed += 1
        note = " ".join(x for x in (problem, MISSED_HISTORY if missed else "") if x)
        if note != self.backfill_note:
            self.backfill_note = note
            if self._status.connected:
                self._set_connected()
        store.mark_ready(PLATFORM)
        return passed

    async def _history(self, channel_id: str, after: str) -> list[dict]:
        """What a backfill passes on, oldest first: the newest BACKFILL_MESSAGES
        when nothing is held, else everything after `after`, read forward a
        page at a time (Discord answers `after` with the 100 right after it).
        A gap longer than BACKFILL_PAGES pages also gets the newest messages,
        so what is missing then lies in the middle, never at the end."""
        path = f"/channels/{channel_id}/messages"
        rows: list = []
        if after:
            for _ in range(BACKFILL_PAGES):
                page = await self._rest.request("GET", path, params={"limit": 100, "after": after})
                page = [r for r in page or [] if isinstance(r, dict)]
                rows += page
                newest = max((_id_number(r.get("id")) for r in page), default=0)
                if len(page) < 100 or not newest or not selection.is_selected(PLATFORM, channel_id):
                    break
                after = str(newest)
            else:
                rows += await self._rest.request(
                    "GET", path, params={"limit": BACKFILL_MESSAGES}) or []
        else:
            rows = await self._rest.request("GET", path, params={"limit": BACKFILL_MESSAGES}) or []
        unique = {str(r.get("id") or ""): r for r in rows if isinstance(r, dict)}
        return sorted(unique.values(), key=lambda r: _id_number(r.get("id")))

    # -- sending ---------------------------------------------------------------
    def _posts_as(self) -> str:
        return f"the bot {self._bot_name or 'you connected'}"

    def describe_target(self, target_id: str) -> str:
        """"Discord channel #general in Garden Club, posted as the bot Helper
        Bot, not as you": the card's and the receipt's line for a bound send."""
        from service.platforms.names import describe_channel
        channel = self._channel(target_id)
        if channel is None:
            return ""
        return describe_channel(self.label, channel, posts_as=self._posts_as())

    def _display(self, channel: Channel) -> str:
        return self.describe_target(channel.id)

    def resolve_target(self, to: str) -> tuple[str, str] | str:
        def norm(value: str) -> str:
            return " ".join(str(value or "").replace("#", " ").split()).casefold()

        wanted = norm(to)
        if not wanted:
            return "Which Discord channel should it go to?"
        chosen = selection.selected(PLATFORM)
        matches = []
        for c in selection.discovered(PLATFORM):
            if c.id not in chosen:
                continue
            label, server = norm(c.label), norm(c.group_label)
            suffix = f" in {server}"
            if server and label.endswith(suffix):
                label = label[:-len(suffix)]
            names = {label}
            if "›" in label:
                names.add(norm(label.split("›", 1)[1]))
            keys = {c.id.casefold()}
            for n in names:
                keys |= {n, f"{n} in {server}", f"{n} on {server}", f"{n} ({server})",
                         f"{server} {n}", f"{server} / {n}", f"{server}/{n}"}
            if wanted in keys:
                matches.append(c)
        if len(matches) == 1:
            return matches[0].id, self._display(matches[0])
        if len(matches) > 1:
            options = "; ".join(f"{c.label} in {c.group_label}" if c.group_label else c.label
                                for c in matches[:5])
            return f"More than one Discord channel you picked is called {to!r} ({options}). Which one?"
        return (words("Harbor can only post to Discord channels you picked in Settings › Apps, and ")
                + f"none is called {to!r}.")

    async def send(self, target: str, text: str) -> SendResult:
        rest = self._rest
        channel = self._channel(target)
        display = self._display(channel) if channel else target
        if rest is None or not self._status.connected:
            return SendResult("not_sent", "Discord isn't connected.", dispatch_started=False,
                              display=display)
        if channel is None or not selection.is_selected(PLATFORM, target):
            return SendResult("not_sent", "Harbor only posts to Discord channels you picked.",
                              dispatch_started=False, display=display)
        if selection.is_missing(PLATFORM, target):
            return SendResult("not_sent", "Discord no longer lists that channel for the bot.",
                              dispatch_started=False, display=display)
        text = str(text or "").strip()
        if not text:
            return SendResult("not_sent", "The message is empty.", dispatch_started=False,
                              display=display)
        if len(text) > MAX_TEXT:
            return SendResult("not_sent", "Discord messages can be at most 2,000 characters.",
                              dispatch_started=False, display=display)
        info = self._channels.get(target)
        if info is None:
            # Not discovered in this launch (e.g. just after a restart): look
            # up this one channel's permissions before anything is posted.
            from service.platforms.discord_channels import channel_info
            try:
                info = await channel_info(rest, self._bot_id, target, channel.group_label)
            except DiscordError:
                info = None
            if info is None:
                return SendResult("not_sent", "Harbor couldn't check that the bot may post in "
                                  f"{channel.label}. Try again in a moment.",
                                  dispatch_started=False, display=display)
            self._channels[target] = info
        elif info.thread and not info.can_send:
            # A thread that was archived or locked when it was cached may be
            # active again (Discord unarchives it when someone posts): ask
            # again, and keep the earlier refusal if the check itself fails.
            from service.platforms.discord_channels import channel_info
            try:
                fresh = await channel_info(rest, self._bot_id, target, channel.group_label)
            except DiscordError:
                fresh = None
            if fresh is not None:
                info = self._channels[target] = fresh
        if not info.can_send:
            if info.archived:
                return SendResult("not_sent", f"{channel.label} is an archived thread on Discord; "
                                  "Harbor doesn't post to it.", dispatch_started=False,
                                  display=display)
            return SendResult("not_sent", f"The bot isn't allowed to post in {channel.label}.",
                              dispatch_started=False, display=display)
        # No pings at all: not @everyone, @here or roles, and not a <@id>
        # either. The confirm card shows the raw text, not a resolved name,
        # so a mention copied from someone else's message must not ping.
        mentions = {"parse": []}
        try:
            sent = await rest.request("POST", f"/channels/{target}/messages",
                                      json={"content": text, "allowed_mentions": mentions})
        except DiscordError as exc:
            if not exc.dispatched:
                return SendResult("not_sent", str(exc), dispatch_started=False, display=display)
            if not exc.outcome_known:
                return SendResult("unknown", "Discord didn't confirm the message.",
                                  display=display)
            if exc.refused and 400 <= exc.status < 500:
                # Discord's own readable 4xx answer to this request (every
                # earlier attempt of it was a 429, also a refusal): nothing
                # was posted.
                return SendResult("not_sent", str(exc), display=display,
                                  refused_by_platform=True)
            # A 5xx or an unreadable answer: not proven either way.
            return SendResult("unknown", "Discord didn't confirm the message.", display=display)
        message_id = str((sent or {}).get("id") or "")
        if not message_id:
            return SendResult("unknown", "Discord didn't confirm the message.", display=display)
        self._mark_sent(target, message_id)
        link = MESSAGE_URL.format(guild=channel.group_id, channel=target, message=message_id)
        return SendResult("sent", permalink=link, display=display,
                          extra={"message_id": message_id, "posted_by": "bot"})

    def _mark_sent(self, channel_id: str, message_id: str) -> None:
        """Remember a post made for the owner. The Gateway's copy of it may
        already be stored (it can arrive before Discord answers the post):
        that record becomes the owner's too."""
        self._sent[message_id] = None
        while len(self._sent) > MAX_SENT_IDS:
            self._sent.pop(next(iter(self._sent)))
        for held in store.messages(PLATFORM, channel_id):
            if held.message_id == message_id and held.direction != "out":
                record = store.ChatMessage.from_dict({**held.to_dict(), "direction": "out"})
                if record is not None and self._sink is not None:
                    self._sink(record)
                return


def _display(user: dict, member: dict | None = None) -> str:
    member = member if isinstance(member, dict) else {}
    name = clean_name(member.get("nick") or user.get("global_name") or user.get("username"))
    if name:
        # Every name resolved here (senders and mentioned people) is masked
        # before anything goes to a cloud model.
        from service.platforms.names import register
        register(PLATFORM, [name])
    return name or "Someone"


ADAPTER = DiscordAdapter()
