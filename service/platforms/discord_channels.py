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
from service.platforms.discord_rest import AuthError, DiscordError, DiscordREST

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
    archived: bool = False   # a thread Discord archived (it went quiet): not posted to

    def channel(self) -> Channel:
        return Channel(self.id, self.label, "channel", self.guild_id, self.guild_label)


@dataclass
class Discovery:
    guilds: dict[str, str]
    channels: dict[str, ChannelInfo]
    # Channels the bot can see but not read the history of.
    no_history: int = 0
    # Whether every server was listed and read in full, and which ones were
    # (base.Discovery: nothing outside them is retired or erased).
    complete: bool = True
    complete_groups: frozenset = frozenset()

    def readable(self) -> list[Channel]:
        rows = [c for c in self.channels.values() if c.readable]
        rows.sort(key=lambda c: (c.guild_label.casefold(), c.label.casefold()))
        return [c.channel() for c in rows]

    def shared(self):
        """The base.Discovery the selection merges."""
        from service.platforms.base import Discovery as Shared
        return Shared(tuple(self.readable()), complete=self.complete,
                      complete_groups=frozenset(self.complete_groups))


NAME_LIMIT = 45   # per channel or thread name: "#parent › thread" fits LABEL_LIMIT (100)


def clean_name(value, fallback: str = "", limit: int = NAME_LIMIT) -> str:
    """names.clean_name (the shared boundary for untrusted names), with a
    fallback (an id) when nothing is left."""
    from service.platforms.names import clean_name as shared_clean
    return shared_clean(value, limit) or shared_clean(fallback, limit)


def server_name(value) -> str:
    from service.platforms.names import NAME_LIMIT as SHARED_LIMIT
    return clean_name(value, "Server", SHARED_LIMIT)


def label_for(name: str, parent: str = "") -> str:
    """"#general" or "#general › plans". The server is NOT in the label: it is
    the Channel's group_label, and names.describe_channel adds "in <server>"."""
    return f"#{parent} › {name}" if parent else f"#{name}"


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
    """Discord answered with something unreadable."""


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
                guilds[str(g["id"])] = server_name(g.get("name"))
        if len(page) < 200:
            finished = True
            break
        after = str(page[-1].get("id") or "")
    if complete is not None:
        complete.append(finished)
    return guilds


async def discover(rest: DiscordREST, bot_id: str, picked: dict | None = None) -> Discovery:
    """Every server the bot is in and the text channels/threads it can see.
    `picked` ({channel id: server id}) are the owner's picked channels: one
    missing from its server's listing is looked up, because a thread that went
    quiet is archived and left out of the active list but still exists."""
    complete: list = []
    guilds = await list_guilds(rest, complete=complete)
    scan = list(guilds.items())[:MAX_GUILDS]
    # Servers past the cap, or a server list cut short: not listed in full.
    found = Discovery(guilds=guilds, channels={},
                      complete=bool(complete[0]) and len(guilds) <= MAX_GUILDS)
    read_in_full: set[str] = set()
    for guild_id, guild_label in scan:
        # One server failing (403, 404, 5xx, a timeout, a rate limit, an
        # unreadable answer) leaves only that server not read in full: the
        # healthy ones still refresh, and nothing is retired from it.
        try:
            guild = await rest.request("GET", f"/guilds/{guild_id}")
            member = await rest.request("GET", f"/guilds/{guild_id}/members/{bot_id}")
            channels = await rest.request("GET", f"/guilds/{guild_id}/channels")
        except AuthError:
            raise
        except DiscordError:
            found.complete = False
            continue
        if not isinstance(guild, dict) or not isinstance(member, dict) \
                or not isinstance(channels, list):
            found.complete = False
            continue
        threads_read = True
        try:
            active = await rest.request("GET", f"/guilds/{guild_id}/threads/active")
        except AuthError:
            raise
        except DiscordError:
            active, threads_read = {}, False
        if not isinstance(active, dict):
            active, threads_read = {}, False
        if threads_read:
            read_in_full.add(guild_id)
        else:
            found.complete = False
        roles = [str(r) for r in (member or {}).get("roles") or []]
        base = base_permissions(guild or {}, roles, bot_id)
        by_id = {str(c.get("id")): c for c in channels or [] if isinstance(c, dict)}
        perms_of: dict[str, int] = {}
        for cid, channel in by_id.items():
            perms_of[cid] = channel_permissions(base, channel, guild_id, roles, bot_id)
            if _int(channel.get("type")) not in TEXT_TYPES:
                continue
            perms = perms_of[cid]
            name = clean_name(channel.get("name"), cid, 60)
            info = ChannelInfo(cid, guild_id, guild_label, label_for(name), name, False,
                               bool(perms & VIEW_CHANNEL and perms & READ_MESSAGE_HISTORY),
                               bool(perms & VIEW_CHANNEL and perms & SEND_MESSAGES))
            if perms & VIEW_CHANNEL and not perms & READ_MESSAGE_HISTORY:
                found.no_history += 1
            found.channels[cid] = info
        for thread in (active or {}).get("threads") or [] if isinstance(active, dict) else []:
            info = _thread_info(thread, guild_id, guild_label, by_id, perms_of)
            if info is not None:
                found.channels[info.id] = info
        for cid in sorted(c for c, g in (picked or {}).items()
                          if g == guild_id and c not in found.channels):
            try:
                thread = await rest.request("GET", f"/channels/{cid}")
            except AuthError:
                raise
            except DiscordError as exc:
                if exc.status not in (403, 404):
                    # Not known to be gone: nothing in this server is retired.
                    read_in_full.discard(guild_id)
                    found.complete = False
                continue
            info = _thread_info(thread, guild_id, guild_label, by_id, perms_of)
            if info is not None and info.id == cid:
                found.channels[cid] = info
    found.complete_groups = frozenset(read_in_full)
    found.complete = found.complete and read_in_full == {g for g, _ in scan}
    return found


def _thread_info(thread, guild_id: str, guild_label: str, by_id: dict,
                 perms_of: dict) -> ChannelInfo | None:
    """A thread of a listed channel (permissions from its parent), or None."""
    if not isinstance(thread, dict) or _int(thread.get("type")) not in THREAD_TYPES:
        return None
    tid, parent_id = str(thread.get("id")), str(thread.get("parent_id") or "")
    parent = by_id.get(parent_id)
    if parent is None:
        return None
    perms = perms_of.get(parent_id, 0)
    meta = thread.get("thread_metadata") or {}
    open_ = not meta.get("archived") and not meta.get("locked")
    name = clean_name(thread.get("name"), tid)
    parent_name = clean_name(parent.get("name"), parent_id)
    return ChannelInfo(
        tid, guild_id, guild_label, label_for(name, parent_name), name, True,
        bool(perms & VIEW_CHANNEL and perms & READ_MESSAGE_HISTORY),
        bool(open_ and perms & VIEW_CHANNEL and perms & SEND_MESSAGES_IN_THREADS),
        bool(meta.get("archived")))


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
    archived = False
    if thread:
        meta = channel.get("thread_metadata") or {}
        archived = bool(meta.get("archived"))
        can_send = bool(not meta.get("archived") and not meta.get("locked")
                        and perms & VIEW_CHANNEL and perms & SEND_MESSAGES_IN_THREADS)
        label = label_for(name, clean_name(source.get("name"), ""))
    else:
        can_send = bool(perms & VIEW_CHANNEL and perms & SEND_MESSAGES)
        name = clean_name(channel.get("name"), channel_id, 60)
        label = label_for(name)
    return ChannelInfo(channel_id, guild_id, guild_label, label, name, thread, readable, can_send,
                       archived)
