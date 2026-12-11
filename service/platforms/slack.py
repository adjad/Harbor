"""Slack adapter: the owner's own Slack app, run entirely from this Mac.

Tokens (login Keychain, service com.harbor.platforms, read only through
credentials.read_token_async):
  slack-user  xoxp-  reads the owner's chats and sends as the owner (required)
  slack-bot   xoxb-  the "ask my Harbor" bot (optional)
  slack-app   xapp-  Socket Mode, the one outbound websocket (optional)

Reading: with an app token, events arrive live over Socket Mode (owner
messages through "events on behalf of users", the bot's @mentions and DMs
through bot events); each hello is followed by a modest backfill of the
picked channels, so a reconnect fills the gap. Without one (or while Socket
Mode keeps failing), the picked channels are polled gently, less often on
battery or while the owner is away. Only picked channels are ever fetched or
stored: selection.is_selected is checked before every history call and every
store write.

Sending: chat.postMessage with the user token, so it is the owner's message.
Bot: an @mention or a DM to the bot goes to service.delegate.handle(); its
reply is posted exactly as returned (private = ephemeral, or the DM itself).

Never logged or returned: a token, a message's text. docs/platforms.md has the
owner's setup steps.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field

from service.platforms import credentials, selection
from service.platforms.base import (AdapterStatus, Capabilities, Channel, CredentialField,
                                    Discovery, PlatformAdapter, SendResult, Setup, words)
from service.platforms.names import clean_name, describe_channel
from service.platforms.names import register as register_names
from service.platforms.slack_api import (AUTH_ERRORS, DispatchUnknown, NotDispatched,
                                         RateLimited, SlackError, SlackHTTP)
from service.platforms.slack_events import (DELETE, EDIT, FloodGuard, SeenSet, channel_kind,
                                            escape_outbound, event_kind, is_noise, message_id,
                                            mpim_label, permalink, plain_text, strip_mention,
                                            ts_float)

PLATFORM = "slack"
_MENTIONED = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>")

# What the owner's user token needs, by what it is for.
USER_SCOPES = {
    "channels:read": "list public channels", "groups:read": "list private channels",
    "im:read": "list direct messages", "mpim:read": "list group messages",
    "channels:history": "read public channels", "groups:history": "read private channels",
    "im:history": "read direct messages", "mpim:history": "read group messages",
    "users:read": "show people's names", "chat:write": "send as you",
}
BOT_SCOPES = {"app_mentions:read": "hear @mentions", "chat:write": "answer",
              "im:history": "read DMs to the bot", "im:write": "send later answers by DM"}
_CONVERSATION_TYPES = (("public_channel", "channels:read"), ("private_channel", "groups:read"),
                       ("mpim", "mpim:read"), ("im", "im:read"))
_HISTORY_SCOPE = {"channel": "channels:history", "group": "mpim:history", "dm": "im:history"}

MAX_LIST_PAGES = 40          # per conversation type, 200 per page
MAX_DM_NAME_LOOKUPS = 400
# Name lookups (one users.info per DM) in one listing stop after this long: the
# notch waits 60 s for the whole listing. The rest show the person's id until
# the next refresh.
DM_NAME_BUDGET_S = 25.0
BACKFILL_DAYS = 2
BACKFILL_LIMIT = 100         # newest messages per picked channel
MAX_THREADS_PER_CHANNEL = 5  # threads whose new replies a backfill or poll reads
# conversations.history holds only top-level messages: a new reply to an older
# thread, or an edit of an older message, shows only on that message. So a
# chat's whole backfill window is read again this often (else only newer).
THREAD_RESCAN_S = 600.0
POLL_S = 120.0               # polling, on AC with the owner present
QUIET_POLL_S = 600.0         # on battery or while the owner is away
SOCKET_FAILURES_BEFORE_POLLING = 3
SOCKET_RETRY_S = 15 * 60.0   # while polling, try Socket Mode again this often
MAX_BACKOFF_S = 300.0
MAX_SEND_CHARS = 12000
DELEGATE_TIMEOUT_S = 90.0
# A Socket Mode connection must stay up this long before a drop counts as
# normal (backoff reset, refresh reconnects at once); shorter is a failure.
STABLE_SOCKET_S = 120.0
# History reads (conversations.history + .replies) allowed per hour, all channels.
HISTORY_CALLS_PER_HOUR = 1200
# Slack ok:false codes to chat.postMessage that prove nothing was posted. Every
# other code (fatal_error, internal_error, request_timeout,
# service_unavailable...) may have posted: the outcome is unknown.
NOT_POSTED_CODES = frozenset({
    "channel_not_found", "not_in_channel", "is_archived", "msg_too_long", "no_text",
    "missing_scope", "invalid_auth", "not_authed", "account_inactive", "token_revoked",
    "token_expired", "ratelimited",
})
DRAIN_S = 60.0               # later delegate answers (service.delegate.drain) are posted this often
MAX_QUESTION_CHARS = 4000
# connect() makes at most two auth.test calls and nothing else (no channel or
# name lookups), so it fits registry.start_all's 30 s budget.
CONNECT_CALL_TIMEOUT_S = 10.0


def _quiet() -> bool:
    """On battery or the owner away (only known while Save power is on)."""
    try:
        from service.inference import power_tier
        return power_tier.on_battery() or power_tier.away()
    except Exception:  # noqa: BLE001 - unknown: behave as present on AC
        return False


@dataclass
class _BudgetSpent(Exception):
    """This hour's history reads are used up; the next cycle continues."""


@dataclass
class _Conn:
    user_token: str
    team_id: str
    team_name: str
    user_id: str
    user_name: str
    url: str
    user_scopes: frozenset | None = None
    bot_token: str = ""
    bot_user_id: str = ""
    bot_scopes: frozenset | None = None
    app_token: str = ""


@dataclass
class _Runtime:
    conn: _Conn | None = None
    state: str = "not_connected"
    detail: str = ""
    http: SlackHTTP = field(default_factory=SlackHTTP)
    task: asyncio.Task | None = None
    sink: object = None
    mode: str = ""                      # "socket" | "polling" while listening
    names: dict = field(default_factory=dict)        # user id -> display name
    aliases: dict = field(default_factory=dict)      # user id -> every name, casefolded
    dm_users: dict = field(default_factory=dict)     # DM channel id -> user id
    kinds: dict = field(default_factory=dict)        # channel id -> kind
    bot_dms: dict = field(default_factory=dict)      # channel id -> is the bot's DM
    last_ts: dict = field(default_factory=dict)      # channel id -> newest parent ts read
    rescanned: dict = field(default_factory=dict)    # channel id -> when its window was read
    rescan_since: dict = field(default_factory=dict)  # channel id -> last_ts as that read began
    threads: dict = field(default_factory=dict)      # channel id -> {thread ts: reply read to}
    picks: dict = field(default_factory=dict)        # channel id -> times picked again
    missing: set = field(default_factory=set)        # user scopes Slack said were missing
    bot_missing: set = field(default_factory=set)
    seen: SeenSet = field(default_factory=SeenSet)
    mentions: SeenSet = field(default_factory=SeenSet)
    guard: FloodGuard = field(default_factory=FloodGuard)
    bot_slots: asyncio.Semaphore | None = None
    queue: asyncio.Queue | None = None
    side_tasks: set = field(default_factory=set)
    app_token_bad: bool = False
    greeted_at: float = 0.0             # when the current socket said hello
    last_uptime: float = 0.0            # how long the last socket stayed up after hello
    read_lock: asyncio.Lock | None = None
    backfill_task: asyncio.Task | None = None
    backfill_again: bool = False
    history_calls: deque = field(default_factory=deque)
    truncated: int = 0                  # chats left out of the picker past MAX_CHANNELS
    unreadable: set = field(default_factory=set)     # picked chats Slack refused on the last read
    missed_history: bool = False        # the last read couldn't reach Slack for some chats


class SlackAdapter(PlatformAdapter):
    id = "slack"
    label = "Slack"
    capabilities = Capabilities(can_read=True, can_send=True, has_channels=True, delegate=True)
    setup = Setup(kind="tokens", fields=(
        CredentialField("slack-user", "User token", prefix="xoxp-",
                        help="From your Slack app's OAuth & Permissions page. Reads and sends as you."),
        CredentialField("slack-bot", "Bot token", prefix="xoxb-", optional=True,
                        help="Only for letting people ask Harbor."),
        CredentialField("slack-app", "App-level token", prefix="xapp-", optional=True,
                        help="Socket Mode token with connections:write. Live messages and the bot."),
    ), steps=(
        "Create a Slack app for your workspace at api.slack.com/apps (From scratch). Installing it "
        "may need your workspace admin's permission, and on a work Slack your employer's rules apply.",
        "Add the user scopes, install it to your workspace, and paste the User OAuth Token here.",
        "For live messages and the bot: turn on Socket Mode, add the events, and paste the "
        "app-level and bot tokens.",
        "Tokens are saved in your Keychain and sent only to Slack.",
    ))

    # Test seams: an httpx transport, a websocket opener, and the clock/sleep.
    transport = None
    ws_connect = None
    sleep = None
    clock = None
    delegate_handle = None
    delegate_drain = None

    # -- runtime state (lazy, so a subclass need not call __init__) ---------
    @property
    def _rt(self) -> _Runtime:
        rt = self.__dict__.get("_runtime")
        if rt is None:
            rt = self.__dict__["_runtime"] = _Runtime()
            rt.http = SlackHTTP(transport=self.transport, sleep=self._sleep, clock=self._now)
            rt.guard = FloodGuard(clock=self._now)
        return rt

    def _now(self) -> float:
        return (self.clock or time.monotonic)()

    async def _sleep(self, seconds: float) -> None:
        await (self.sleep or asyncio.sleep)(seconds)

    async def _call(self, method: str, token: str, params: dict | None = None, **kw):
        return await self._rt.http.call(method, token, params, **kw)

    # -- connection --------------------------------------------------------
    async def connect(self) -> AdapterStatus:
        rt = self._rt
        await self.stop_listener()
        rt.conn = None
        rt.state, rt.detail = "connecting", "Connecting to Slack…"
        rt.missing.clear()
        rt.bot_missing.clear()
        rt.app_token_bad = False
        user_token = await credentials.read_token_async("slack-user")
        if not user_token:
            return self._fail("Paste your Slack user token (xoxp-) in Settings › Apps.",
                              "not_connected")
        if not user_token.startswith("xoxp-"):
            return self._fail("That isn't a Slack user token. It starts with xoxp-.")
        try:
            who = await self._call("auth.test", user_token, retries=0,
                                   timeout=CONNECT_CALL_TIMEOUT_S)
        except (NotDispatched, DispatchUnknown):
            return self._fail("Couldn't reach Slack. Check the connection and try again.")
        except RateLimited:
            return self._fail("Slack asked Harbor to slow down. Try again in a minute.")
        except SlackError as err:
            return self._fail(self._token_problem("user", err.code))
        data = who.data
        conn = _Conn(user_token=user_token, team_id=str(data.get("team_id") or ""),
                     team_name=str(data.get("team") or "Slack"), user_id=str(data.get("user_id") or ""),
                     user_name=str(data.get("user") or ""), url=str(data.get("url") or ""),
                     user_scopes=who.scopes)
        if conn.user_scopes is not None:
            rt.missing.update(s for s in USER_SCOPES if s not in conn.user_scopes)
        await self._connect_bot(conn)
        app_token = await credentials.read_token_async("slack-app")
        if app_token and app_token.startswith("xapp-"):
            conn.app_token = app_token
        rt.conn = conn
        rt.state = "connected"
        rt.detail = ""
        return self.status()

    async def _connect_bot(self, conn: _Conn) -> None:
        rt = self._rt
        bot_token = await credentials.read_token_async("slack-bot")
        if not bot_token:
            return
        if not bot_token.startswith("xoxb-"):
            rt.bot_missing.add("a bot token starting with xoxb-")
            return
        try:
            who = await self._call("auth.test", bot_token, retries=0,
                                   timeout=CONNECT_CALL_TIMEOUT_S)
        except (NotDispatched, DispatchUnknown, RateLimited):
            rt.bot_missing.add("a bot token Slack could check (try Connect again)")
            return
        except SlackError as err:
            rt.bot_missing.add("a working bot token" if err.code in AUTH_ERRORS
                               else "a bot token Slack accepts")
            return
        if str(who.data.get("team_id") or "") != conn.team_id:
            rt.bot_missing.add("a bot token from the same workspace")
            return
        conn.bot_token = bot_token
        conn.bot_user_id = str(who.data.get("user_id") or "")
        conn.bot_scopes = who.scopes
        if who.scopes is not None:
            rt.bot_missing.update(s for s in BOT_SCOPES if s not in who.scopes)

    def _fail(self, detail: str, state: str = "error") -> AdapterStatus:
        rt = self._rt
        rt.conn = None
        rt.state, rt.detail = state, detail
        return self.status()

    @staticmethod
    def _token_problem(which: str, code: str) -> str:
        if code in {"token_revoked", "token_expired", "account_inactive"}:
            return (f"The Slack {which} token was revoked or has expired. Reinstall your Slack app "
                    "and paste the new token.")
        if code in AUTH_ERRORS:
            return f"Slack didn't accept the {which} token. Paste it again from your Slack app."
        if code == "missing_scope":
            return f"The Slack {which} token is missing a scope it needs."
        return "Slack couldn't check the token. Try again in a moment."

    async def disconnect(self) -> None:
        rt = self._rt
        await self.stop_listener()
        await rt.http.aclose()
        self.__dict__.pop("_runtime", None)

    def status(self) -> AdapterStatus:
        rt = self._rt
        conn = rt.conn
        if conn is None:
            return AdapterStatus(state=rt.state if rt.state != "connecting" else "not_connected",
                                 detail=rt.detail or "Slack isn't connected.")
        parts = []
        if rt.mode == "socket":
            parts.append("Reading your picked channels live.")
        elif rt.mode == "polling":
            parts.append("Checking your picked channels every few minutes.")
        if conn.bot_token and not rt.bot_missing:
            parts.append("People can @mention the bot or DM it.")
        if conn.bot_token and not conn.app_token:
            parts.append("The bot needs the app-level token (Socket Mode) to hear people.")
        if rt.app_token_bad:
            parts.append("Slack didn't accept the app-level token, so Harbor checks every few "
                         "minutes instead.")
        if rt.truncated:
            parts.append(f"Slack lists more chats than the picker holds; {rt.truncated} aren't "
                         "shown. Every chat you picked is kept.")
        if rt.unreadable and rt.unreadable & selection.selected(PLATFORM):
            parts.append("Slack won't let Harbor read some chats you picked, such as ones you "
                         "left or that were archived or deleted.")
        if rt.missed_history:
            parts.append("Some recent history couldn't be fetched from Slack.")
        if rt.missing:
            parts.append("Add these user scopes to your Slack app and reinstall it: "
                         + ", ".join(sorted(rt.missing)) + ".")
        if rt.bot_missing:
            parts.append("For the bot, add " + ", ".join(sorted(rt.bot_missing)) + ".")
        label = conn.team_name + (f" · {conn.user_name}" if conn.user_name else "")
        return AdapterStatus(connected=True, state="connected", detail=" ".join(parts),
                             account_label=label)

    # -- names ---------------------------------------------------------------
    async def _user_name(self, user_id: str, *, retries: int = 1) -> str:
        rt = self._rt
        if not user_id:
            return ""
        if user_id in rt.names:
            return rt.names[user_id]
        if user_id == "USLACKBOT":
            rt.names[user_id] = "Slackbot"
            return "Slackbot"
        conn = rt.conn
        if conn is None or "users:read" in rt.missing:
            return user_id
        try:
            info = await self._call("users.info", conn.user_token, {"user": user_id},
                                    retries=retries)
        except SlackError as err:
            if err.code == "missing_scope":
                rt.missing.add("users:read")
            return user_id
        user = info.data.get("user") or {}
        profile = user.get("profile") or {}
        names = [str(profile.get("real_name") or user.get("real_name") or ""),
                 str(profile.get("display_name") or ""), str(user.get("name") or "")]
        names = [clean_name(n) for n in names]
        best = next((n for n in names if n), user_id)
        rt.names[user_id] = best
        rt.aliases[user_id] = {n.casefold().lstrip("#@").strip() for n in names if n}
        register_names(PLATFORM, [n for n in names if n])   # cloud masking covers them
        return best

    def owner_names(self) -> list[str]:
        """The owner's own Slack names (real name, display name, handle), once
        resolved by the listener; [] before that. For recognising mentions of
        the owner (an incoming <@owner> is stored as "@<real name>")."""
        rt = self.__dict__.get("_runtime")
        conn = rt.conn if rt else None
        if conn is None or conn.user_id not in rt.names:
            return []
        first = rt.names[conn.user_id]
        others = sorted(a for a in rt.aliases.get(conn.user_id, set()) if a != first.casefold())
        return [first, *others]

    def owner_user_id(self) -> str:
        rt = self.__dict__.get("_runtime")
        return rt.conn.user_id if rt and rt.conn else ""

    def _cached_name(self, user_id: str) -> str:
        return self._rt.names.get(user_id, "")

    # -- channels -------------------------------------------------------------
    async def list_channels(self) -> list[Channel]:
        rt = self._rt
        conn = rt.conn
        if conn is None:
            return []
        found: list[Channel] = []
        any_ok = False
        complete = True
        names_until = self._now() + DM_NAME_BUDGET_S
        for kind, scope in _CONVERSATION_TYPES:
            cursor = ""
            try:
                for _page in range(MAX_LIST_PAGES):
                    page = await self._call("users.conversations", conn.user_token,
                                            {"types": kind, "limit": 200, "exclude_archived": "true",
                                             "cursor": cursor or None})
                    for convo in page.data.get("channels") or []:
                        channel = await self._channel(convo, conn, names_until)
                        if channel is not None:
                            found.append(channel)
                    cursor = str((page.data.get("response_metadata") or {}).get("next_cursor") or "")
                    if not cursor:
                        break
                if cursor:
                    complete = False          # more pages than Harbor reads
                any_ok = True
                rt.missing.discard(scope)
            except SlackError as err:
                if err.code in AUTH_ERRORS:
                    raise
                if err.code == "missing_scope":
                    rt.missing.add(scope)
                # A type that couldn't be listed: what was seen is partial, so
                # nothing outside it is retired (selection.set_discovered).
                complete = False
        if not any_ok:
            raise SlackError("missing_scope", needed=",".join(s for _k, s in _CONVERSATION_TYPES))
        picked = selection.selected(PLATFORM)
        chosen = [c for c in found if c.id in picked]
        others = [c for c in found if c.id not in picked]
        room = max(0, selection.MAX_CHANNELS - len(chosen))
        rt.truncated = max(0, len(others) - room)
        if rt.truncated:
            complete = False
        order = {"channel": 0, "group": 1, "dm": 2}
        kept = chosen + others[:room]
        kept.sort(key=lambda c: (order.get(c.kind, 3), c.label.casefold()))
        rt.kinds = {c.id: c.kind for c in kept}
        return Discovery(tuple(kept), complete=complete,
                         complete_groups=frozenset({conn.team_id}) if complete else frozenset())

    async def _channel(self, convo: dict, conn: _Conn,
                       names_until: float = float("inf")) -> Channel | None:
        rt = self._rt
        cid = str(convo.get("id") or "")
        if not cid or convo.get("is_archived") or convo.get("is_user_deleted"):
            return None
        kind = channel_kind(convo)
        if kind == "dm":
            other = str(convo.get("user") or "")
            rt.dm_users[cid] = other
            if other == conn.user_id:
                name = "You, notes to self"
            elif other in rt.names or (len(rt.dm_users) <= MAX_DM_NAME_LOOKUPS
                                       and self._now() < names_until
                                       and rt.http.wait_left("users.info") <= 0):
                # A 429 is not waited out here: that name, and the ones after
                # it while Slack's window lasts, come with the next refresh.
                name = await self._user_name(other, retries=0)
            else:
                name = other
            label = clean_name(name) or other
        elif kind == "group":
            label = clean_name(mpim_label(str(convo.get("name") or "")))
        else:
            label = "#" + (clean_name(convo.get("name")) or cid)
        # Bare names: the kind and the workspace come from Channel.kind and
        # group_label (names.describe_channel), never from the label.
        return Channel(cid, label, kind, conn.team_id, clean_name(conn.team_name))

    def _kind(self, channel_id: str, channel_type: str = "") -> str:
        kind = self._rt.kinds.get(channel_id)
        if kind:
            return kind
        for channel in selection.discovered(PLATFORM):
            if channel.id == channel_id:
                return channel.kind
        return event_kind(channel_type)

    # -- turning Slack messages into ChatMessages ----------------------------
    async def _emit(self, channel_id: str, raw: dict, sink, *, channel_type: str = "") -> bool:
        """Hand one human message of a PICKED channel to the sink."""
        from service.platforms.store import ChatMessage
        rt = self._rt
        conn = rt.conn
        if conn is None or sink is None or not selection.is_selected(PLATFORM, channel_id):
            return False
        if is_noise(raw, conn.bot_user_id):
            return False
        ts = str(raw.get("ts") or "")
        when = ts_float(ts)
        if when <= 0:
            return False
        user = str(raw.get("user") or "")
        name = "You" if user == conn.user_id else await self._user_name(user)
        mentioned_ids = list(dict.fromkeys(_MENTIONED.findall(str(raw.get("text") or ""))))
        for mentioned in mentioned_ids[:10]:
            await self._user_name(mentioned)   # cached; named in the text and masked
        thread_ts = str(raw.get("thread_ts") or "")
        text = plain_text(raw.get("text") or "", self._cached_name)
        if not text.strip() and raw.get("files"):
            text = "(shared a file)"
        record = ChatMessage(
            platform=PLATFORM, channel_id=channel_id,
            channel_label=selection.channel_label(PLATFORM, channel_id) or channel_id,
            channel_kind=self._kind(channel_id, channel_type), sender_id=user, sender_name=name,
            direction="out" if user == conn.user_id else "in", timestamp=when, text=text,
            message_id=message_id(channel_id, ts),
            url=permalink(conn.url, channel_id, ts, thread_ts),
            # By the owner's account id in Slack's own <@id> markup, never by a name.
            mentions_owner=bool(conn.user_id) and conn.user_id in mentioned_ids)
        if not selection.is_selected(PLATFORM, channel_id):   # deselected while names resolved
            return False
        try:
            sink(record)
        except Exception:  # noqa: BLE001 - one bad record never stops reading
            return False
        return True

    @staticmethod
    def _remove(channel_id: str, ts: str) -> None:
        """A message deleted in Slack is deleted here too."""
        from service.platforms import store
        if ts:
            store.remove(PLATFORM, [message_id(channel_id, ts)])

    # -- reading: history (backfill and polling) -----------------------------
    async def _read_channel(self, channel_id: str, sink, *, initial_days: float = BACKFILL_DAYS) -> int:
        rt = self._rt
        conn = rt.conn
        if conn is None or not selection.is_selected(PLATFORM, channel_id):
            return 0
        window = time.time() - initial_days * 86400
        since = rt.last_ts.get(channel_id) or window        # newer than this is new
        rescan = (channel_id not in rt.last_ts
                  or self._now() - rt.rescanned.get(channel_id, float("-inf")) >= THREAD_RESCAN_S)
        oldest = min(since, window) if rescan else since
        # A reply or an edit is new when the last whole-window read could not
        # have seen it: polls since then have moved `since` past it.
        changed = min(since, rt.rescan_since.get(channel_id, window)) if rescan else since
        # Taken before any await: a chat picked again meanwhile gets fresh read
        # state, and this read's cursors, of the erased messages, are not kept.
        pick = rt.picks.get(channel_id, 0)
        seen = rt.threads.setdefault(channel_id, {})       # thread ts -> replies read to
        self._spend_history()
        page = await self._call("conversations.history", conn.user_token,
                                {"channel": channel_id, "oldest": f"{oldest:.6f}",
                                 "limit": BACKFILL_LIMIT, "inclusive": "false"}, retries=1)
        kept = 0
        threads = []
        newest = since
        for raw in reversed(page.data.get("messages") or []):
            ts = ts_float(raw.get("ts"))
            newest = max(newest, ts)
            latest = ts_float(raw.get("latest_reply"))
            if raw.get("reply_count") and latest > seen.get(str(raw.get("ts")), changed):
                threads.append((latest, str(raw.get("ts"))))
            edited = raw.get("edited")
            if ts > since or (isinstance(edited, dict) and ts_float(edited.get("ts")) > changed):
                kept += await self._emit(channel_id, raw, sink)
        threads.sort()
        for _latest, thread_ts in threads[:-MAX_THREADS_PER_CHANNEL]:
            seen.setdefault(thread_ts, changed)              # left for a later read
        for latest, thread_ts in threads[-MAX_THREADS_PER_CHANNEL:]:
            if not selection.is_selected(PLATFORM, channel_id):
                break
            self._spend_history()
            replies = await self._call("conversations.replies", conn.user_token,
                                       {"channel": channel_id, "ts": thread_ts,
                                        "oldest": f"{seen.get(thread_ts, changed):.6f}",
                                        "limit": BACKFILL_LIMIT},
                                       retries=1)
            for raw in replies.data.get("messages") or []:
                if str(raw.get("ts")) != thread_ts:
                    kept += await self._emit(channel_id, raw, sink)
            seen[thread_ts] = latest
        for thread_ts in [t for t in seen if ts_float(t) < window]:
            del seen[thread_ts]                              # out of the window: forgotten
        if rt.picks.get(channel_id, 0) != pick:
            return kept
        if rescan:
            rt.rescanned[channel_id] = self._now()
            rt.rescan_since[channel_id] = since
        rt.last_ts[channel_id] = newest
        return kept

    def on_selection_changed(self, added: list[str]) -> None:
        """Chats just picked: a chat picked again had its messages erased when
        it was unpicked, so what was read of it is forgotten and its next read
        takes its whole window again. While listening, that read starts now
        (with Socket Mode up, the next one would wait for the next hello)."""
        rt = self.__dict__.get("_runtime")
        if rt is None:
            return
        for channel_id in added:
            rt.picks[channel_id] = rt.picks.get(channel_id, 0) + 1
            rt.last_ts.pop(channel_id, None)
            rt.rescanned.pop(channel_id, None)
            rt.rescan_since.pop(channel_id, None)
            rt.threads.pop(channel_id, None)
        if (added and rt.conn is not None and rt.sink is not None and rt.mode
                and rt.task is not None and not rt.task.done()):
            self._request_backfill()

    def _spend_history(self) -> None:
        rt = self._rt
        now = self._now()
        while rt.history_calls and rt.history_calls[0] < now - 3600:
            rt.history_calls.popleft()
        if len(rt.history_calls) >= HISTORY_CALLS_PER_HOUR:
            raise _BudgetSpent()
        rt.history_calls.append(now)

    def _request_backfill(self) -> None:
        """One backfill at a time: a hello during a running one asks for one
        more pass after it, never a second concurrent one."""
        rt = self._rt
        if rt.backfill_task is not None and not rt.backfill_task.done():
            rt.backfill_again = True
            return

        async def passes():
            while True:
                rt.backfill_again = False
                await self._read_picked(rt.sink)
                if not rt.backfill_again or rt.conn is None:
                    return
        rt.backfill_task = asyncio.create_task(passes())
        rt.side_tasks.add(rt.backfill_task)
        rt.backfill_task.add_done_callback(rt.side_tasks.discard)

    async def _read_picked(self, sink) -> bool:
        """Read every picked channel once (never two reads at once). True when
        all could be read."""
        rt = self._rt
        if rt.read_lock is None:
            rt.read_lock = asyncio.Lock()
        async with rt.read_lock:
            return await self._read_picked_locked(sink)

    async def _read_picked_locked(self, sink) -> bool:
        from service.platforms import store
        rt = self._rt
        ok = True
        unreadable = set()
        missed = reached = False
        for channel_id in sorted(selection.selected(PLATFORM)):
            if rt.conn is None:
                return False
            if not selection.is_selected(PLATFORM, channel_id):
                continue
            try:
                await self._read_channel(channel_id, sink)
                reached = True
            except _BudgetSpent:
                return False   # quietly: the next cycle continues where this stopped
            except RateLimited as err:
                await self._sleep(min(err.retry_after, MAX_BACKOFF_S))
                return False
            except (NotDispatched, DispatchUnknown):
                if rt.mode != "socket":
                    store.mark_unavailable(PLATFORM, "Slack couldn't be reached", "network")
                    return False
                # Socket Mode is live and storing messages, and the next read
                # is at the next hello: one chat's timeout or 5xx leaves only
                # its own gap, never the other chats unread.
                missed = True
                ok = False
            except SlackError as err:
                reached = True
                if err.code == "missing_scope":
                    rt.missing.add(_HISTORY_SCOPE.get(self._kind(channel_id), "channels:history")
                                   if not err.needed else err.needed)
                elif err.code in AUTH_ERRORS:
                    store.mark_unavailable(PLATFORM, self._token_problem("user", err.code), "auth")
                    return False
                else:
                    unreadable.add(channel_id)
                ok = False   # not_in_channel, channel_not_found...: skip that one
            await self._sleep(0.5)   # gentle on Slack and on the Mac
        if missed and not reached:
            store.mark_unavailable(PLATFORM, "Slack couldn't be reached", "network")
            return False
        # A picked chat Slack refuses (left, deleted, a scope missing: named in
        # status) holds back none of the others: what could be read is current.
        rt.unreadable = unreadable
        rt.missed_history = missed
        store.mark_ready(PLATFORM)
        return ok

    # -- listening ----------------------------------------------------------
    async def start_listener(self, sink) -> None:
        rt = self._rt
        if rt.conn is None or (rt.task is not None and not rt.task.done()):
            return
        rt.sink = sink
        rt.queue = asyncio.Queue(maxsize=2000)
        rt.bot_slots = asyncio.Semaphore(2)
        rt.task = asyncio.create_task(self._run(), name="slack-listener")

    async def stop_listener(self) -> None:
        rt = self._rt
        task, rt.task = rt.task, None
        tasks = [t for t in [task, *rt.side_tasks] if t is not None and not t.done()]
        rt.side_tasks.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=3.0)
        rt.mode = ""
        rt.sink = None

    def _spawn(self, coro) -> None:
        rt = self._rt
        task = asyncio.create_task(coro)
        rt.side_tasks.add(task)
        task.add_done_callback(rt.side_tasks.discard)

    async def _run(self) -> None:
        rt = self._rt
        self._spawn(self._drain())
        if rt.conn is not None:
            self._spawn(self._user_name(rt.conn.user_id))   # owner_names(), mentions of them
        if rt.conn is not None and rt.conn.bot_token:
            self._spawn(self._deliver_loop())
        backoff = 1.0
        failures = 0
        socket_after = 0.0
        while rt.conn is not None:
            conn = rt.conn
            if conn.app_token and not rt.app_token_bad and self._now() >= socket_after:
                rt.greeted_at = rt.last_uptime = 0.0
                reason = await self._socket_once()
                if rt.greeted_at:
                    rt.last_uptime = self._now() - rt.greeted_at
                if reason == "disabled" or reason == "bad_token":
                    socket_after = self._now() + SOCKET_RETRY_S
                    continue
                if reason in ("refresh", "closed") and rt.last_uptime >= STABLE_SOCKET_S:
                    backoff, failures = 1.0, 0      # it ran a good while: a normal drop
                    if reason == "refresh":
                        continue                     # Slack asked: reconnect at once
                else:
                    failures += 1                    # refused, or dropped soon after hello
                if failures >= SOCKET_FAILURES_BEFORE_POLLING:
                    failures = 0
                    socket_after = self._now() + SOCKET_RETRY_S
                    continue
                await self._sleep(backoff * (0.8 + 0.4 * random.random()))
                backoff = min(backoff * 2, MAX_BACKOFF_S)
                continue
            rt.mode = "polling"
            await self._read_picked(rt.sink)
            await self._sleep(QUIET_POLL_S if _quiet() else POLL_S)

    async def _socket_once(self) -> str:
        """One Socket Mode connection. Returns why it ended: refresh (Slack asked
        for a new one), disabled, bad_token, closed (after a hello) or error."""
        rt = self._rt
        conn = rt.conn
        try:
            opened = await self._call("apps.connections.open", conn.app_token, retries=1)
        except RateLimited as err:
            await self._sleep(min(err.retry_after, MAX_BACKOFF_S))
            return "error"
        except (NotDispatched, DispatchUnknown):
            return "error"
        except SlackError as err:
            if err.code in AUTH_ERRORS or err.code in {"missing_scope", "invalid_app_token"}:
                rt.app_token_bad = True
                return "bad_token"
            return "error"
        url = str(opened.data.get("url") or "")
        if not url.startswith("wss://"):
            return "error"
        greeted = False
        try:
            async with self._open_ws(url) as ws:
                async for raw in ws:
                    try:
                        frame = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(frame, dict):
                        continue
                    kind = frame.get("type")
                    if kind == "hello":
                        greeted = True
                        rt.greeted_at = self._now()
                        rt.mode = "socket"
                        self._request_backfill()   # fill the gap since the last
                        continue
                    if kind == "disconnect":
                        return "disabled" if frame.get("reason") == "link_disabled" else "refresh"
                    envelope = frame.get("envelope_id")
                    if envelope:
                        # Acknowledge first, always: the work happens after.
                        await ws.send(json.dumps({"envelope_id": envelope}))
                        if kind == "events_api":
                            self._accept(frame.get("payload") or {})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a dropped or refused socket: reconnect with backoff
            return "closed" if greeted else "error"
        return "closed" if greeted else "error"

    def _open_ws(self, url: str):
        if self.ws_connect is not None:
            return self.ws_connect(url)
        from websockets.asyncio.client import connect
        return connect(url, open_timeout=15, ping_interval=30, ping_timeout=20,
                       max_size=4 * 1024 * 1024, user_agent_header=None)

    def _accept(self, payload: dict) -> None:
        """Route one events_api payload without waiting on it."""
        rt = self._rt
        if not isinstance(payload, dict) or payload.get("type") != "event_callback":
            return
        conn = rt.conn
        if conn is None or (payload.get("team_id") and payload.get("team_id") != conn.team_id):
            return
        if not rt.seen.add(str(payload.get("event_id") or "")):
            return   # a redelivery
        event = payload.get("event") or {}
        if not isinstance(event, dict):
            return
        if event.get("type") == "app_mention":
            self._maybe_ask(event, in_dm=False)
            return
        if event.get("type") != "message":
            return
        if (event.get("channel_type") == "im" and conn.bot_token and not event.get("subtype")
                and not is_noise(event, conn.bot_user_id)):
            self._spawn(self._maybe_bot_dm(event))
        if selection.is_selected(PLATFORM, str(event.get("channel") or "")):
            try:
                rt.queue.put_nowait(event)
            except (asyncio.QueueFull, AttributeError):
                pass   # a burst past 2,000: the next backfill fills it in

    async def _drain(self) -> None:
        """Store live events in order (an edit never overtakes its message)."""
        rt = self._rt
        while True:
            event = await rt.queue.get()
            try:
                await self._store_event(event)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad event never stops the listener
                pass

    async def _store_event(self, event: dict) -> None:
        rt = self._rt
        channel_id = str(event.get("channel") or "")
        if not selection.is_selected(PLATFORM, channel_id):
            return
        subtype = str(event.get("subtype") or "")
        if subtype == DELETE:
            self._remove(channel_id, str(event.get("deleted_ts") or ""))
            return
        raw = event.get("message") if subtype == EDIT else event
        if not isinstance(raw, dict):
            return
        if subtype == EDIT and raw.get("subtype") == "tombstone":
            self._remove(channel_id, str(raw.get("ts") or ""))
            return
        await self._emit(channel_id, raw, rt.sink, channel_type=str(event.get("channel_type") or ""))

    # -- the bot ("ask my Harbor") ---------------------------------------------
    async def _maybe_bot_dm(self, event: dict) -> None:
        if await self._is_bot_dm(str(event.get("channel") or "")):
            self._maybe_ask(event, in_dm=True)

    async def _is_bot_dm(self, channel_id: str) -> bool:
        """Whether this DM is someone's DM with the bot (the owner's DMs with
        other people come through the same event and are not questions)."""
        rt = self._rt
        conn = rt.conn
        if not channel_id or conn is None or not conn.bot_token:
            return False
        if channel_id in rt.bot_dms:
            return rt.bot_dms[channel_id]
        if channel_id in rt.dm_users and rt.dm_users[channel_id] != conn.bot_user_id:
            rt.bot_dms[channel_id] = False      # one of the owner's own DMs with a person
            return False
        try:
            info = await self._call("conversations.info", conn.bot_token, {"channel": channel_id},
                                    retries=1)
            convo = info.data.get("channel") or {}
            answer = bool(convo.get("is_im"))
        except (NotDispatched, DispatchUnknown, RateLimited):
            return False   # not known now; asked again next time
        except SlackError:
            answer = False
        if len(rt.bot_dms) > 5000:
            rt.bot_dms.clear()
        rt.bot_dms[channel_id] = answer
        return answer

    def _maybe_ask(self, event: dict, *, in_dm: bool) -> None:
        rt = self._rt
        conn = rt.conn
        if conn is None or not conn.bot_token or not conn.bot_user_id:
            return
        if is_noise(event, conn.bot_user_id):
            return   # the bot itself, other bots, system messages
        channel_id = str(event.get("channel") or "")
        ts = str(event.get("ts") or "")
        if not channel_id or not rt.mentions.add(message_id(channel_id, ts)):
            return
        asker = str(event.get("user") or "")
        if not rt.guard.allow(asker):
            return   # flooding: do nothing at all
        self._spawn(self._ask(event, in_dm=in_dm))

    async def _ask(self, event: dict, *, in_dm: bool) -> None:
        from service import delegate
        rt = self._rt
        conn = rt.conn
        if conn is None:
            return
        channel_id = str(event.get("channel") or "")
        asker = str(event.get("user") or "")
        ts = str(event.get("ts") or "")
        thread_ts = str(event.get("thread_ts") or "")
        question = plain_text(strip_mention(event.get("text") or "", conn.bot_user_id),
                              self._cached_name)[:MAX_QUESTION_CHARS]
        bot_can_write = conn.bot_scopes is None or "chat:write" in conn.bot_scopes
        request = delegate.DelegateRequest(
            platform=PLATFORM, workspace_id=conn.team_id, channel_id=channel_id, asker_id=asker,
            asker_name=await self._user_name(asker), text=question,
            private_possible=bot_can_write, thread_id=thread_ts or ("" if in_dm else ts))
        handle = self.delegate_handle or delegate.handle
        if rt.bot_slots is None:
            rt.bot_slots = asyncio.Semaphore(2)
        async with rt.bot_slots:
            try:
                reply = await asyncio.wait_for(handle(request), DELEGATE_TIMEOUT_S)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - handle() should never raise; post nothing if it does
                return
        if reply is None or rt.conn is None:
            return
        text = str(getattr(reply, "text", "") or "")
        visibility = getattr(reply, "visibility", "")
        if not text.strip() or visibility not in delegate.VISIBILITIES:
            return
        try:
            if visibility == "private":
                if not bot_can_write:
                    return   # private isn't possible: post nothing
                if in_dm:
                    await self._call("chat.postMessage", conn.bot_token, retries=0,
                                     json_body=_outbound(channel_id, text, thread_ts=thread_ts))
                else:
                    await self._call("chat.postEphemeral", conn.bot_token, retries=0,
                                     json_body={**_outbound(channel_id, text, thread_ts=thread_ts),
                                                "user": asker})
            else:
                await self._call("chat.postMessage", conn.bot_token, retries=0,
                                 json_body=_outbound(channel_id, text, thread_ts=(
                                     thread_ts or ts if not in_dm or thread_ts else "")))
        except SlackError:
            return   # never fall back to a more public reply

    # -- later answers (service.delegate.drain) -----------------------------------
    async def _deliver_loop(self) -> None:
        """While the bot is connected, post the delegate's later answers about
        once a minute. Ends with the listener (stop_listener, disconnect)."""
        while True:
            try:
                await self._deliver_pending()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a bad item never stops later ones
                pass
            await self._sleep(DRAIN_S)

    async def _deliver_pending(self) -> int:
        from service import delegate
        rt = self._rt
        conn = rt.conn
        if conn is None or not conn.bot_token or rt.task is None:
            return 0
        items = await (self.delegate_drain or delegate.drain)(PLATFORM)
        sent = 0
        for item in items or []:
            if rt.conn is not conn:
                break   # disconnected mid-way: the rest are dropped, never posted later elsewhere
            sent += await self._deliver_privately(item, conn)
        return sent

    async def _deliver_privately(self, item, conn: _Conn) -> bool:
        """One Delivery as a DM from the bot to its asker, or nothing at all.
        Never posted in the channel it was asked in."""
        rt = self._rt
        asker = str(getattr(item, "asker_id", "") or "")
        text = str(getattr(item, "text", "") or "")
        if (getattr(item, "platform", "") != PLATFORM or not asker or not text.strip()
                or str(getattr(item, "workspace_id", "") or "") not in ("", conn.team_id)
                or asker in (conn.bot_user_id, conn.user_id)):
            return False
        if "im:write" in rt.bot_missing or "chat:write" in rt.bot_missing:
            return False
        try:
            opened = await self._call("conversations.open", conn.bot_token, {"users": asker},
                                      retries=1)
            dm = str((opened.data.get("channel") or {}).get("id") or "")
            if not dm.startswith("D"):
                return False   # not a 1:1 DM: dropped
            await self._call("chat.postMessage", conn.bot_token, retries=0,
                             json_body=_outbound(dm, text))
        except SlackError as err:
            if err.code == "missing_scope":
                rt.bot_missing.add(err.needed if err.needed in BOT_SCOPES else "im:write")
            return False
        return True

    # -- sending as the owner ---------------------------------------------------
    def resolve_target(self, to: str) -> tuple[str, str] | str:
        """A PICKED chat's id (send_chat binds that id on the card and send()
        gets exactly it), or a sentence saying why not. A person is matched
        by their name or handle among picked DMs; two matches are refused,
        never guessed between."""
        wanted = " ".join(str(to or "").split()).casefold().lstrip("#@").strip()
        if not wanted:
            return "Who should it go to?"
        chosen = selection.selected(PLATFORM)
        known = selection.discovered(PLATFORM)
        picked = [c for c in known if c.id in chosen]
        rt = self.__dict__.get("_runtime")
        dm_users = rt.dm_users if rt else {}
        aliases = rt.aliases if rt else {}

        def label_key(channel: Channel) -> str:
            return clean_name(channel.label).casefold().lstrip("#@").strip()

        def names(channel: Channel) -> set:
            found = {label_key(channel), channel.id.casefold()}
            if channel.kind == "dm":
                found |= aliases.get(dm_users.get(channel.id, ""), set())
            return found

        exact = [c for c in picked if wanted in names(c)]
        if " " not in wanted:
            # A single word ("Sam") also matches first names; a handle that is
            # one person's exact name does not win over another Sam.
            exact += [c for c in picked if c.kind == "dm" and c not in exact
                      and label_key(c).split(" ", 1)[0] == wanted]
        if len(exact) == 1:
            return exact[0].id, exact[0].label
        if len(exact) > 1:
            listed = ", ".join(sorted(c.label for c in exact)[:4])
            return f"More than one Slack chat you picked matches {to!r} ({listed}). Which one?"
        if any(wanted in names(c) for c in known):
            return (f"{to!r} isn't one of the Slack chats you picked for Harbor. "
                    + words("Pick it in Settings › Apps first."))
        return (words("I can only send to Slack chats you picked in Settings › Apps, and none ")
                + f"matches {to!r}.")

    def describe_target(self, target_id: str) -> str:
        """"Slack channel #general in Example Team", "Slack direct message with
        Sam Rivera in Example Team": the kind from Channel.kind, never from the
        name. Sent as the owner (user token), so no posts_as."""
        channel = selection.channel(PLATFORM, target_id)
        return describe_channel(self.label, channel) if channel is not None else ""

    async def send(self, target: str, text: str) -> SendResult:
        rt = self._rt
        conn = rt.conn
        if conn is None:
            return SendResult("not_sent", "Slack isn't connected.", dispatch_started=False)
        known = {c.id: c for c in selection.discovered(PLATFORM)}
        channel = known.get(str(target or ""))
        if channel is None or not selection.is_selected(PLATFORM, channel.id):
            return SendResult("not_sent", "That Slack chat isn't one you picked for Harbor.",
                              dispatch_started=False)
        text = str(text or "")
        if not text.strip():
            return SendResult("not_sent", "The message is empty.", dispatch_started=False)
        if len(text) > MAX_SEND_CHARS:
            return SendResult("not_sent", "The message is too long for Slack.", dispatch_started=False)
        if "chat:write" in rt.missing:
            return SendResult("not_sent", "Your Slack app needs the chat:write user scope to send.",
                              dispatch_started=False, display=channel.label)
        wait = rt.http.wait_left("chat.postMessage")
        if wait > 0:
            return SendResult("not_sent", f"Slack asked Harbor to wait {int(wait) + 1} s before sending.",
                              dispatch_started=False, display=channel.label)
        try:
            posted = await self._call("chat.postMessage", conn.user_token, retries=0,
                                      json_body=_outbound(channel.id, text))
        except NotDispatched:
            return SendResult("not_sent", "Slack couldn't be reached.", dispatch_started=False,
                              display=channel.label)
        except RateLimited as err:
            # A 429 to this one request, not retried (sends never are): Slack's
            # own answer that it did not post it.
            return SendResult("not_sent", f"Slack is rate limiting; it said to wait "
                              f"{int(err.retry_after)} s (ratelimited).", display=channel.label,
                              refused_by_platform=True, extra={"slack_error": "ratelimited"})
        except DispatchUnknown:
            # A timeout, a dropped connection, a 5xx or an unreadable answer.
            return SendResult("unknown", "Slack didn't confirm the message.", display=channel.label)
        except SlackError as err:
            if err.code == "missing_scope":
                rt.missing.add("chat:write")
            if err.code in NOT_POSTED_CODES or err.code.startswith("restricted_action"):
                # Slack's own answer to this exact request that it posted nothing.
                reason = _SEND_ERRORS.get(err.code, "Slack refused the message.")
                return SendResult("not_sent", f"{reason} ({err.code})", display=channel.label,
                                  refused_by_platform=True, extra={"slack_error": err.code})
            # fatal_error, internal_error, request_timeout, service_unavailable or a
            # code not known to prove anything: it may have been posted.
            return SendResult("unknown", f"Slack answered {err.code}; it may have posted it.",
                              display=channel.label, extra={"slack_error": err.code})
        ts = str(posted.data.get("ts") or "")
        if not ts:
            return SendResult("unknown", "Slack didn't confirm the message.", display=channel.label)
        link = ""
        try:
            got = await self._call("chat.getPermalink", conn.user_token,
                                   {"channel": str(posted.data.get("channel") or channel.id),
                                    "message_ts": ts}, retries=0)
            link = str(got.data.get("permalink") or "")
        except SlackError:
            link = ""
        if not link.startswith("https://"):
            link = permalink(conn.url, channel.id, ts)
        return SendResult("sent", dispatch_started=True, action_id=message_id(channel.id, ts),
                          permalink=link, display=channel.label)


def _outbound(channel: str, text: str, *, thread_ts: str = "") -> dict:
    """A chat.post* body: &, < and > escaped (broadcast pings, links with their
    own label, channel links), Slack's own parsing off, so what posts is the
    text the card showed and text copied from someone else's message can't
    notify a whole channel."""
    body = {"channel": channel, "text": escape_outbound(text), "parse": "none",
            "link_names": False}
    if thread_ts:
        body["thread_ts"] = thread_ts
    return body


_SEND_ERRORS = {
    "channel_not_found": "Slack couldn't find that chat.",
    "not_in_channel": "You aren't in that Slack channel.",
    "is_archived": "That Slack channel is archived.",
    "restricted_action": "Your workspace doesn't let you post there.",
    "msg_too_long": "The message is too long for Slack.",
    "no_text": "The message is empty.",
    "missing_scope": "Your Slack app needs the chat:write user scope to send.",
    "invalid_auth": "Slack didn't accept your user token.",
    "token_revoked": "Your Slack user token was revoked.",
    "token_expired": "Your Slack user token expired.",
    "account_inactive": "That Slack account is inactive.",
}


ADAPTER = SlackAdapter()
