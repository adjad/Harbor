"""What a Discord bot can see: servers, text channels and threads, and the
bot's permissions in each (no message text).

Permission arithmetic follows Discord's documentation (Permissions): the
server owner has everything; otherwise @everyone's permissions OR the bot's
roles'; ADMINISTRATOR means everything; then the channel's overwrites in order:
@everyone's (deny, then allow), all of the bot's roles' together (deny, then
allow), the bot's own member overwrite (deny, then allow). Threads take their
parent channel's permissions, except that sending needs SEND_MESSAGES_IN_THREADS.
Permission values are strings (API v8+).

Channel types used: GUILD_TEXT 0, GUILD_ANNOUNCEMENT 5 (channels with
messages); ANNOUNCEMENT_THREAD 10, PUBLIC_THREAD 11, PRIVATE_THREAD 12 (threads;
GET /guilds/{id}/channels leaves them out, GET /guilds/{id}/threads/active
lists the active ones); forum 15 and media 16 hold only threads.
"""
from __future__ import annotations

from dataclasses import dataclass

from service.platforms.base import Channel
from service.platforms.discord_rest import DiscordError, DiscordREST

ADMINISTRATOR = 1 << 3
VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11
READ_MESSAGE_HISTORY = 1 << 16
SEND_MESSAGES_IN_THREADS = 1 << 38
ALL_PERMISSIONS = (1 << 64) - 1

TEXT_TYPES = {0, 5}
THREAD_TYPES = {10, 11, 12}
MAX_GUILDS = 100
MAX_GUILD_PAGES = 5


@dataclass(frozen=True)
class ChannelInfo:
    id: str
    guild_id: str
    guild_label: str
    label: str
    name: str           # the bare name ("general", a thread's own title)
    thread: bool
    readable: bool      # VIEW_CHANNEL and READ_MESSAGE_HISTORY
    can_send: bool

    def channel(self) -> Channel:
        return Channel(self.id, self.label, "channel", self.guild_id, self.guild_label)


@dataclass
class Discovery:
    guilds: dict[str, str]
    channels: dict[str, ChannelInfo]
    # Channels the bot can see but not read the history of.
    no_history: int = 0
    # More servers than one discovery covers: the servers not scanned keep
    # what was discovered for them before (see DiscordAdapter.list_channels).
    truncated: bool = False
    scanned: frozenset = frozenset()

    def readable(self) -> list[Channel]:
        rows = [c for c in self.channels.values() if c.readable]
        rows.sort(key=lambda c: (c.guild_label.casefold(), c.label.casefold()))
        return [c.channel() for c in rows]


MAX_NAME = 60   # per channel, thread or server name: a label stays under 200


def clean_name(value, fallback: str = "") -> str:
    """A Discord name made safe to show: no control, bidi-override or other
    format characters, whitespace collapsed, at most MAX_NAME characters.
    (Swap for the shared display-name sanitiser when it lands.)"""
    import unicodedata
    text = "".join(" " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch
                   for ch in str(value or "") if unicodedata.category(ch) not in ("Cf", "Cs", "Co"))
    text = " ".join(text.split())
    if len(text) > MAX_NAME:
        text = text[:MAX_NAME - 1].rstrip() + "…"
    return text or str(fallback or "")[:MAX_NAME]


def label_for(name: str, server: str, parent: str = "") -> str:
    """"#general in Garden Club", "#general › plans in Garden Club": the
    server is always in the label, so a card or a listing can't lose it."""
    where = f"#{parent} › {name}" if parent else f"#{name}"
    return f"{where} in {server}" if server else where


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def base_permissions(guild: dict, member_roles: list[str], bot_id: str) -> int:
    if str(guild.get("owner_id") or "") == bot_id:
        return ALL_PERMISSIONS
    roles = {str(r.get("id")): _int(r.get("permissions")) for r in guild.get("roles") or []
             if isinstance(r, dict)}
    perms = roles.get(str(guild.get("id") or ""), 0)
    for role in member_roles:
        perms |= roles.get(str(role), 0)
    return ALL_PERMISSIONS if perms & ADMINISTRATOR else perms


def channel_permissions(base: int, channel: dict, guild_id: str, member_roles: list[str],
                        bot_id: str) -> int:
    if base & ADMINISTRATOR:
        return ALL_PERMISSIONS
    perms = base
    overwrites = [o for o in channel.get("permission_overwrites") or [] if isinstance(o, dict)]
    for o in overwrites:
        if str(o.get("id")) == guild_id:
            perms = (perms & ~_int(o.get("deny"))) | _int(o.get("allow"))
    allow = deny = 0
    roles = {str(r) for r in member_roles}
    for o in overwrites:
        if _int(o.get("type")) == 0 and str(o.get("id")) in roles:
            allow |= _int(o.get("allow"))
            deny |= _int(o.get("deny"))
    perms = (perms & ~deny) | allow
    for o in overwrites:
        if _int(o.get("type")) == 1 and str(o.get("id")) == bot_id:
            perms = (perms & ~_int(o.get("deny"))) | _int(o.get("allow"))
    return perms


class IncompleteDiscovery(DiscordError):
    """Discovery could not cover every server: nothing may be retired from it."""


async def list_guilds(rest: DiscordREST, *, complete: list | None = None) -> dict[str, str]:
    guilds: dict[str, str] = {}
    after = ""
    finished = False
    for _ in range(MAX_GUILD_PAGES):
        params = {"limit": 200, **({"after": after} if after else {})}
        page = await rest.request("GET", "/users/@me/guilds", params=params)
        if not isinstance(page, list):
            raise IncompleteDiscovery("Discord answered the server list unreadably.")
        for g in page:
            if isinstance(g, dict) and g.get("id"):
                guilds[str(g["id"])] = clean_name(g.get("name"), "Server")
        if len(page) < 200:
            finished = True
            break
        after = str(page[-1].get("id") or "")
    if complete is not None:
        complete.append(finished)
    return guilds


async def discover(rest: DiscordREST, bot_id: str) -> Discovery:
    """Every server the bot is in and the text channels/threads it can see."""
    complete: list = []
    guilds = await list_guilds(rest, complete=complete)
    scan = list(guilds.items())[:MAX_GUILDS]
    found = Discovery(guilds=guilds, channels={},
                      truncated=not complete[0] or len(guilds) > MAX_GUILDS,
                      scanned=frozenset(g for g, _ in scan))
    for guild_id, guild_label in scan:
        # Any failure for one server fails the whole discovery (the caller
        # keeps the old list): a list missing a server's channels or threads
        # would deselect and erase the owner's picks.
        guild = await rest.request("GET", f"/guilds/{guild_id}")
        member = await rest.request("GET", f"/guilds/{guild_id}/members/{bot_id}")
        channels = await rest.request("GET", f"/guilds/{guild_id}/channels")
        active = await rest.request("GET", f"/guilds/{guild_id}/threads/active")
        if not isinstance(guild, dict) or not isinstance(member, dict) \
                or not isinstance(channels, list) or not isinstance(active, dict):
            raise IncompleteDiscovery("Discord answered a server's channel list unreadably.")
        roles = [str(r) for r in (member or {}).get("roles") or []]
        base = base_permissions(guild or {}, roles, bot_id)
        by_id = {str(c.get("id")): c for c in channels or [] if isinstance(c, dict)}
        perms_of: dict[str, int] = {}
        for cid, channel in by_id.items():
            perms_of[cid] = channel_permissions(base, channel, guild_id, roles, bot_id)
            if _int(channel.get("type")) not in TEXT_TYPES:
                continue
            perms = perms_of[cid]
            name = clean_name(channel.get("name"), cid)
            info = ChannelInfo(cid, guild_id, guild_label, label_for(name, guild_label), name, False,
                               bool(perms & VIEW_CHANNEL and perms & READ_MESSAGE_HISTORY),
                               bool(perms & VIEW_CHANNEL and perms & SEND_MESSAGES))
            if perms & VIEW_CHANNEL and not perms & READ_MESSAGE_HISTORY:
                found.no_history += 1
            found.channels[cid] = info
        for thread in (active or {}).get("threads") or [] if isinstance(active, dict) else []:
            if not isinstance(thread, dict) or _int(thread.get("type")) not in THREAD_TYPES:
                continue
            tid, parent_id = str(thread.get("id")), str(thread.get("parent_id") or "")
            parent = by_id.get(parent_id)
            if parent is None:
                continue
            perms = perms_of.get(parent_id, 0)
            meta = thread.get("thread_metadata") or {}
            open_ = not meta.get("archived") and not meta.get("locked")
            name = clean_name(thread.get("name"), tid)
            parent_name = clean_name(parent.get("name"), parent_id)
            found.channels[tid] = ChannelInfo(
                tid, guild_id, guild_label, label_for(name, guild_label, parent_name), name, True,
                bool(perms & VIEW_CHANNEL and perms & READ_MESSAGE_HISTORY),
                bool(open_ and perms & VIEW_CHANNEL and perms & SEND_MESSAGES_IN_THREADS))
    return found


async def channel_info(rest: DiscordREST, bot_id: str, channel_id: str,
                       guild_label: str = "") -> ChannelInfo | None:
    """One channel's (or thread's) permissions for the bot, without discovering
    every server: what send() needs right after a restart. None when it isn't
    a server text channel or thread. Raises DiscordError."""
    channel = await rest.request("GET", f"/channels/{channel_id}")
    if not isinstance(channel, dict) or not channel.get("guild_id"):
        return None
    kind = _int(channel.get("type"))
    thread = kind in THREAD_TYPES
    if kind not in TEXT_TYPES and not thread:
        return None
    guild_id = str(channel["guild_id"])
    source = channel
    if thread:
        source = await rest.request("GET", f"/channels/{channel.get('parent_id')}")
        if not isinstance(source, dict):
            return None
    guild = await rest.request("GET", f"/guilds/{guild_id}")
    member = await rest.request("GET", f"/guilds/{guild_id}/members/{bot_id}")
    roles = [str(r) for r in (member or {}).get("roles") or []]
    perms = channel_permissions(base_permissions(guild or {}, roles, bot_id), source, guild_id,
                                roles, bot_id)
    name = clean_name(channel.get("name"), channel_id)
    readable = bool(perms & VIEW_CHANNEL and perms & READ_MESSAGE_HISTORY)
    if thread:
        meta = channel.get("thread_metadata") or {}
        can_send = bool(not meta.get("archived") and not meta.get("locked")
                        and perms & VIEW_CHANNEL and perms & SEND_MESSAGES_IN_THREADS)
        label = label_for(name, guild_label, clean_name(source.get("name"), ""))
    else:
        can_send = bool(perms & VIEW_CHANNEL and perms & SEND_MESSAGES)
        label = label_for(name, guild_label)
    return ChannelInfo(channel_id, guild_id, guild_label, label, name, thread, readable, can_send)
