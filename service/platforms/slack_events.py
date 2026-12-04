"""Pure helpers for the Slack adapter: message shapes, text clean-up, the bot
mention, and the per-asker flood guard. No network, no tokens, no logging.
"""
from __future__ import annotations

import html
import re
import time
import unicodedata
from collections import OrderedDict, deque

# Message subtypes that are someone's own words. Everything else (joins,
# topic changes, bot posts, pins, reminders...) is noise. message_changed and
# message_deleted are handled as edits and deletes.
KEPT_SUBTYPES = frozenset({"", "thread_broadcast", "file_share", "me_message"})
EDIT, DELETE = "message_changed", "message_deleted"

_MENTION = re.compile(r"<@([UW][A-Z0-9]+)(?:\|([^>]*))?>")
_CHANNEL = re.compile(r"<#([CGD][A-Z0-9]+)(?:\|([^>]*))?>")
_LINK = re.compile(r"<((?:https?|mailto):[^|>]+)(?:\|([^>]*))?>")
_SPECIAL = re.compile(r"<!(here|channel|everyone)(?:\|[^>]*)?>")
_SUBTEAM = re.compile(r"<!subteam\^[A-Z0-9]+(?:\|([^>]*))?>")
_OTHER = re.compile(r"<![^>]*>")


def ts_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def is_noise(message: dict, bot_user_id: str = "") -> bool:
    """A bot's or the system's message, or one with no human author."""
    if not isinstance(message, dict):
        return True
    # A message an app posted with a person's user token (Harbor's own sends)
    # carries that person as `user` and no bot_id: it counts as theirs.
    if message.get("bot_id") or message.get("bot_profile"):
        return True
    subtype = str(message.get("subtype") or "")
    if subtype not in KEPT_SUBTYPES:
        return True
    user = str(message.get("user") or "")
    return not user or (bool(bot_user_id) and user == bot_user_id)


def plain_text(text: str, name_of=None) -> str:
    """Slack's markup as a person reads it: @names, #channels, link labels,
    and &amp;/&lt;/&gt; unescaped. `name_of(user_id)` gives a cached name."""
    text = str(text or "")

    def mention(match):
        name = match.group(2) or (name_of(match.group(1)) if name_of else "") or match.group(1)
        return "@" + name
    text = _MENTION.sub(mention, text)
    text = _CHANNEL.sub(lambda m: "#" + (m.group(2) or m.group(1)), text)
    text = _LINK.sub(lambda m: (f"{m.group(2)} ({m.group(1)})" if m.group(2) and m.group(2) != m.group(1)
                                else m.group(1)), text)
    text = _SPECIAL.sub(lambda m: "@" + m.group(1), text)
    text = _SUBTEAM.sub(lambda m: "@" + (m.group(1) or "group").lstrip("@"), text)
    text = _OTHER.sub("", text)
    return html.unescape(text)


def strip_mention(text: str, bot_user_id: str) -> str:
    """The question with the bot's own @mention taken out."""
    if bot_user_id:
        text = re.sub(rf"<@{re.escape(bot_user_id)}(?:\|[^>]*)?>", " ", str(text or ""))
    return " ".join(str(text or "").split())


def message_id(channel_id: str, ts: str) -> str:
    return f"{channel_id}:{ts}"


def permalink(workspace_url: str, channel_id: str, ts: str, thread_ts: str = "") -> str:
    """Slack's archive link for a message (the shape chat.getPermalink returns)."""
    if not workspace_url.startswith("https://") or not channel_id or not ts:
        return ""
    base = workspace_url.rstrip("/") + f"/archives/{channel_id}/p{str(ts).replace('.', '')}"
    if thread_ts and thread_ts != ts:
        base += f"?thread_ts={thread_ts}&cid={channel_id}"
    return base


def mpim_label(name: str) -> str:
    """"mpdm-ana--ben--cy-1" -> "ana, ben, cy"."""
    core = str(name or "")
    if core.startswith("mpdm-"):
        core = core[5:]
    core = re.sub(r"-\d+$", "", core)
    parts = [p for p in core.split("--") if p]
    return ", ".join(parts) if parts else (name or "Group message")


def channel_kind(conversation: dict) -> str:
    if conversation.get("is_im"):
        return "dm"
    if conversation.get("is_mpim"):
        return "group"
    return "channel"


def event_kind(channel_type: str) -> str:
    return {"im": "dm", "mpim": "group"}.get(str(channel_type or ""), "channel")


class FloodGuard:
    """A cheap gate in front of the delegate: at most `per_asker` questions per
    asker and `total` overall in `window` seconds. Past it, Harbor does nothing
    at all (no model, no reply), so a spammer cannot keep the Mac busy."""

    def __init__(self, per_asker: int = 4, total: int = 20, window: float = 60.0,
                 clock=time.monotonic, max_askers: int = 500):
        self.per_asker, self.total, self.window = per_asker, total, window
        self.clock = clock
        self.max_askers = max_askers
        self._askers: OrderedDict[str, deque] = OrderedDict()
        self._all: deque = deque()

    def allow(self, asker: str) -> bool:
        now = self.clock()
        cutoff = now - self.window
        while self._all and self._all[0] < cutoff:
            self._all.popleft()
        hits = self._askers.get(asker)
        if hits is None:
            hits = self._askers[asker] = deque()
        self._askers.move_to_end(asker)
        while hits and hits[0] < cutoff:
            hits.popleft()
        while len(self._askers) > self.max_askers:
            self._askers.popitem(last=False)
        if len(hits) >= self.per_asker or len(self._all) >= self.total:
            return False
        hits.append(now)
        self._all.append(now)
        return True


class SeenSet:
    """The last few thousand ids seen (Slack redelivers an event it thinks was missed)."""

    def __init__(self, size: int = 2000):
        self.size = size
        self._ids: OrderedDict[str, None] = OrderedDict()

    def add(self, key: str) -> bool:
        """True when new."""
        if not key:
            return True
        if key in self._ids:
            return False
        self._ids[key] = None
        while len(self._ids) > self.size:
            self._ids.popitem(last=False)
        return True


# -- outbound text ----------------------------------------------------------------

# Slack's broadcast and group pings: <!here>, <!channel>, <!everyone>, <!subteam^S…>
# (with or without a |label). Sent as typed they notify a whole channel or group.
_BROADCAST_OUT = re.compile(r"<!(?:here|channel|everyone|subteam\^[^>|]*)(?:\|[^>]*)?>", re.I)


def neutralise_broadcasts(text: str) -> str:
    """Escape broadcast pings so they post as plain text and notify no one.
    Sent with parse "none" and link_names off, a plain "@here" stays plain too."""
    return _BROADCAST_OUT.sub(lambda m: m.group(0).replace("<", "&lt;").replace(">", "&gt;"),
                              str(text or ""))


# -- names and labels -------------------------------------------------------------

def clean_name(value, *, person: bool = False, limit: int = 80) -> str:
    """A display name safe to show: no control, format (bidi) or private-use
    characters, whitespace collapsed, clipped. A person's name never starts
    with # or @, so a DM can't pass for a channel."""
    text = "".join(ch for ch in str(value or "") if not unicodedata.category(ch).startswith("C"))
    text = " ".join(text.split())
    if person:
        text = text.lstrip("#@＃＠ ").strip()
    return text[:limit].strip()


def chat_label(kind: str, name: str, workspace: str, *, private: bool = False) -> str:
    """The picker's and the card's label: name, kind and workspace."""
    where = clean_name(workspace, limit=60) or "Slack"
    if kind == "dm":
        return f"{name} (DM, {where})"
    if kind == "group":
        return f"Group: {name} ({where})"
    return f"#{name} ({'private, ' if private else ''}{where})"


_LABEL_TAIL = re.compile(r"\s*\([^()]*\)$")


def label_name(label: str) -> str:
    """The bare name in a chat_label: "#general (Example Team)" -> "general"."""
    core = _LABEL_TAIL.sub("", str(label or "")).strip()
    if core.casefold().startswith("group: "):
        core = core[7:]
    return core.casefold().lstrip("#@").strip()
