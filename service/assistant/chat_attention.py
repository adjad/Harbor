"""WhatsApp, Slack and Discord messages that need the owner, for the Brief and the Day.

The connected chat apps (service/platforms) are read here the way Messages is
read for the same surfaces (service/tools/imessage_tools.py), so a picked chat
counts like a text: the same noise rules, the same importance reasons, the same
redaction and the same window. Nothing here reads or writes the platforms; it
only reads `store.messages`, which holds nothing but the chats the owner picked
in Settings › Apps.

What needs the owner (`items`):
- a DM: an incoming message with a reason a text would be shown for
  (imessage_tools.important_message_reason, or a direct question to them);
- a group or a channel: only an incoming message that @mentions the owner, or
  a reply in a Slack thread the owner started or wrote in. Channel chatter
  addressed to nobody is never listed, however important it sounds. Not yet a
  WhatsApp group: WhatsApp stores a mention as the person's number or id
  ("@15550100999"), never a name, and Harbor doesn't know the owner's own;
  the reader (app WhatsAppReader.swift) would have to flag it.
- never noise (is_summary_noise_message: sign-in codes, promotions);
- gone once the owner wrote in that chat after it (direction "out"), or once it
  is older than the window an unanswered text keeps (a week).

Every body is text other people wrote: it is quoted, never followed. It reaches
these surfaces only through filter_summary_message_rows, which redacts with
redact_summary_codes exactly as it does for texts, whether the reader is on this
Mac or not. People's display names reach cloud masking through
store.sender_names (service/safety/cloud_mask.py), which this read loads.

Not a daily source: a chat app that is disconnected, still syncing or failing
adds nothing and makes nobody wait (sync_status keeps it out of
DAILY_SOURCE_IDS). With no chat app connected and picked, every reader returns
nothing without loading an adapter.

Acting for the owner (service/proactive/autoadd.py) reads only what
`addressed` returns, through proactive.sources.chat_items: a Slack or WhatsApp
DM's incoming lines, and a Slack group or channel line that mentions the owner's
account id. It only adds events and deadlines, under each app's own yes
(acting "add_chats" for Slack, "add_chats_whatsapp" for WhatsApp). Follow-ups, holds and drafts never read chats, and
proactive.sources.collect does not include them.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

# The Day's evidence source name for these items (daily_workspace.assess).
SOURCE = "chats"
# At most this many incoming messages per chat are classified per read.
MAX_CANDIDATES = 400
# A chat link a row may open: the platform's own web link or app scheme, nothing else.
_SAFE_URL = re.compile(
    r"^(?:https://(?:[a-z0-9-]+\.)*slack\.com/archives/[A-Za-z0-9]+/p\d+(?:\?[\w=&.%-]*)?"
    r"|https://(?:ptb\.|canary\.)?discord(?:app)?\.com/channels/\d+/\d+/\d+"
    r"|whatsapp://[\w/?=&%.+@-]+)$")
_MENTION = re.compile(r"@\s*([A-Za-z][\w'’.-]*)")
_BROADCAST = frozenset({"here", "channel", "everyone", "all", "role"})
_THREAD = re.compile(r"[?&]thread_ts=(\d+\.\d+)")
_LABELS = {"whatsapp": "WhatsApp", "slack": "Slack", "discord": "Discord"}


@dataclass(frozen=True)
class ChatItem:
    platform: str
    app: str                # "Slack"
    chat: str               # "#design", "Jo"
    context: str            # "Slack · #design": the conversation label shown
    channel_id: str
    channel_kind: str       # dm | group | channel
    message_id: str
    sender: str
    ts: float
    text: str               # "Sender: body", redacted for summaries
    url: str                # a safe link that opens the chat, or ""
    reason: str             # why it is listed
    low_priority: bool      # a plain question or a bare mention

    @property
    def body(self) -> str:
        return self.text.partition(":")[2].strip()

    @property
    def who(self) -> str:
        """The person, as Needs you names them: "Jo", or "Jo in #design"."""
        if self.channel_kind == "dm":
            return self.sender or self.chat
        return f"{self.sender} in {self.chat}" if self.sender else self.chat


def safe_url(url: str) -> str:
    url = str(url or "").strip()
    return url if len(url) <= 600 and _SAFE_URL.match(url) else ""


def platforms() -> tuple[str, ...]:
    """The chat apps to read now: connected, with chats picked, and read in
    this launch (ready, or stale within its grace). Cheap when none is: the
    selection file is read first, and adapters are only asked after that."""
    try:
        from service.platforms import selection
        from service.platforms.base import PLATFORM_IDS
        picked = [pid for pid in PLATFORM_IDS if selection.selected(pid)]
        if not picked:
            return ()
        from service.platforms import registry, store
        return tuple(pid for pid in picked
                     if registry.status(pid).connected and store.sync_state(pid) == "ready")
    except Exception:  # noqa: BLE001 - a broken chat app never takes a surface with it
        return ()


def _owner_names() -> list[str]:
    names = []
    try:
        from service.memory.identity import _preferred_name, user_name
        names = [user_name(), _preferred_name()]
    except Exception:  # noqa: BLE001
        pass
    return [n.strip() for n in names if n and n.strip()]


def _platform_owner_names(adapter) -> list[str]:
    """The owner's own names on that app (Slack real name, display name, handle),
    when the adapter knows them: a workspace name can differ from the Mac's."""
    names = getattr(adapter, "owner_names", None)
    if not callable(names):
        return []
    try:
        return [str(n).strip() for n in names() if n and str(n).strip()][:6]
    except Exception:  # noqa: BLE001
        return []


def _mentions_owner(body: str, owners: list[str]) -> bool:
    """An @mention of the owner by name (full or first name). @here, @channel
    and @everyone address everybody: never the owner in particular."""
    from service.tools.imessage_tools import _same_person
    for mention in _MENTION.findall(body):
        if mention.casefold() in _BROADCAST:
            continue
        if any(_same_person(mention, owner) for owner in owners):
            return True
    return False


def _thread(message) -> str:
    match = _THREAD.search(message.url or "")
    return match.group(1) if match else ""


def _sender(message) -> str:
    from service.proactive import planted
    if planted.found(message.sender_name):
        return ""                        # the name itself is written to an assistant
    name = " ".join(str(message.sender_name or "").replace(":", " ").split())[:80]
    # "Me" is how a text marks the owner's own line; nobody else may claim it.
    return "" if name.casefold() in {"me", "you"} else name


# Senders that are an app, not a person, even where a platform files them as a user.
_APP_SENDERS = frozenset({"USLACKBOT"})


def addressed(messages) -> set[str]:
    """The message ids of the incoming lines written to the owner that acting for the
    owner may read (proactive sources.chat_items). Stricter than `items`, which only
    shows: here who wrote a line and whom it names must be the platform's own facts.

    - A Slack or WhatsApp DM: every incoming line from a person.
    - A Slack group or channel: only a line whose own mention markup names the owner's
      account id (ChatMessage.mentions_owner, never a name in the text, so a lookalike
      name counts for nothing). A reply in the owner's thread that doesn't mention them
      is shown (`items`), never read here: the "add_chats" (Slack) yes doesn't name it.
    - Never a Discord channel (Harbor reads Discord as a bot and does not know the
      owner's own Discord id) or a WhatsApp group (Harbor doesn't know the owner's own
      WhatsApp number, which is how a mention there names them).
    - Never an app or bot: Slack and Discord drop bot, app and webhook messages as they
      read them; Slackbot and Harbor's own Discord bot are left out here too.
    - Never noise (sign-in codes, promotions)."""
    from service.tools.imessage_tools import is_summary_noise_message
    out = set()
    for m in messages:
        body = " ".join(str(m.text or "").split())
        if (m.direction != "in" or not body or m.sender_id in _APP_SENDERS
                or str(m.sender_name or "").endswith("(your bot)")
                or is_summary_noise_message(f"{_sender(m) or 'Someone'}: {body}")):
            continue
        if m.channel_kind == "dm":
            if m.platform in ("slack", "whatsapp"):
                out.add(m.message_id)
            continue
        if m.platform == "slack" and m.mentions_owner is True:
            out.add(m.message_id)
    return out


def _candidates(messages, owners: list[str], now: float, window: float):
    """(message, reason, low) for each incoming message that needs the owner."""
    from service.tools.imessage_tools import (_is_direct_question, important_message_reason,
                                              is_summary_noise_message)
    last_out: dict[str, float] = {}
    owner_threads: dict[str, set[str]] = {}
    for m in messages:
        if m.direction == "out":
            last_out[m.channel_id] = max(last_out.get(m.channel_id, 0.0), m.timestamp)
            thread = _thread(m) or m.message_id.rpartition(":")[2]
            owner_threads.setdefault(m.channel_id, set()).add(thread)
    # The newest incoming messages in the window, capped per chat, so one busy channel
    # (or the owner's own replies) never pushes an unanswered DM out of view.
    recent, per_chat = [], {}
    for m in reversed(messages):
        if m.direction != "in" or not now - window <= m.timestamp <= now + 300:
            continue
        if per_chat.get(m.channel_id, 0) < MAX_CANDIDATES:
            per_chat[m.channel_id] = per_chat.get(m.channel_id, 0) + 1
            recent.append(m)
    out = []
    for m in reversed(recent):
        if last_out.get(m.channel_id, float("-inf")) > m.timestamp:
            continue   # the owner wrote in this chat afterwards: answered
        sender = _sender(m) or "Someone"
        body = " ".join(str(m.text or "").split())
        if not body:
            continue
        line = f"{sender}: {body}"
        if is_summary_noise_message(line):
            continue
        reason = important_message_reason(line) or ("direct_question" if _is_direct_question(line) else None)
        if m.channel_kind == "dm":
            if reason:
                out.append((m, reason, reason == "direct_question"))
            continue
        thread = _thread(m)
        if _mentions_owner(body, owners):
            out.append((m, reason or "mention", reason in (None, "direct_question")))
        elif thread and thread in owner_threads.get(m.channel_id, set()):
            out.append((m, reason or "thread_reply", reason in (None, "direct_question")))
    return out


def items(now: float | None = None) -> list[ChatItem]:
    """Every picked-chat message that needs the owner now, newest first."""
    now = time.time() if now is None else now
    chosen = platforms()
    if not chosen:
        return []
    from service.platforms import registry, selection, store
    from service.tools.imessage_tools import _UNANSWERED_SUMMARY_DAYS, filter_summary_message_rows
    owners = _owner_names()
    window = _UNANSWERED_SUMMARY_DAYS * 86400
    meta: dict[tuple[float, str], tuple] = {}
    rows = []
    for pid in chosen:
        adapter = registry.get(pid)
        app = adapter.label if adapter is not None else _LABELS.get(pid, pid)
        # The store keeps picked chats only; checked again so no slip can show another.
        picked = selection.selected(pid)
        held = [m for m in store.messages(pid) if m.channel_id in picked]
        for m, reason, low in _candidates(held, owners + _platform_owner_names(adapter), now, window):
            chat = " ".join(str(m.channel_label or "").split())[:60] or _sender(m) or app
            context = f"{app} · {chat}"
            line = f"{_sender(m) or 'Someone'}: {' '.join(str(m.text).split())}"
            stamp = float(m.timestamp)
            while (stamp, context) in meta:   # two at one instant stay two
                stamp += 1e-6
            meta[(stamp, context)] = (pid, app, chat, m, reason, low)
            rows.append((stamp, context, line))
    out = []
    for row in filter_summary_message_rows(sorted(rows, key=lambda r: r[0])):
        ts, context, text = row
        found = meta.get((ts, context))
        if found is None:
            continue
        pid, app, chat, m, reason, low = found
        out.append(ChatItem(platform=pid, app=app, chat=chat, context=context, channel_id=m.channel_id,
                            channel_kind=m.channel_kind, message_id=m.message_id, sender=_sender(m),
                            ts=float(m.timestamp), text=text, url=safe_url(m.url), reason=reason,
                            low_priority=low))
    return sorted(out, key=lambda item: item.ts, reverse=True)


def conversations(now: float | None = None) -> list[dict]:
    """items grouped by chat, as the Brief's Messages section lists texts:
    {label, count, ts, speaker, body, strong, url}; chats with more than a
    plain question or a bare mention first, newest first within each."""
    from service.proactive import planted
    grouped: dict[str, dict] = {}
    for item in items(now):
        convo = grouped.get(item.context)
        if convo is None:
            convo = grouped[item.context] = dict(label=item.context, count=0, ts=item.ts,
                                                 speaker=item.sender if item.channel_kind != "dm" else "",
                                                 body=planted.shown(item.body), strong=False, url=item.url)
        convo["count"] += 1
        convo["strong"] = convo["strong"] or not item.low_priority
    return sorted(grouped.values(), key=lambda convo: (not convo["strong"], -convo["ts"]))


def day_evidence(now: float) -> dict | None:
    """The Day's evidence for these items (daily_workspace.collect_evidence), or
    None when no chat app is connected and read: then the Day has no row for it."""
    chosen = platforms()
    if not chosen:
        return None
    from service.assistant.daily_workspace import clean, key
    from service.proactive import planted
    found = items(now)
    records = []
    for item in found[:100]:
        said = planted.shown_line(item.text)
        records.append(dict(
            id=key(SOURCE, (item.platform, item.channel_id, item.message_id)),
            title=said, quote=said,
            reference=f"{item.platform}:{item.channel_id}:{item.message_id}",
            original_timestamp=item.ts, received_ts=item.ts,
            sender=clean(item.who, 80), person=True, replied=False,
            app=item.app, chat=clean(item.chat, 60), url=item.url,
            review_reason=f"Needs you in {item.app}; review the original before choosing an action."))
    labels = ", ".join(_LABELS.get(pid, pid) for pid in chosen)
    return dict(ready=True, records=records, inspected=min(100, len(found)),
                omitted=max(0, len(found) - 100),
                detail=f"Picked {labels} chats only; DMs that need you, and mentions or thread "
                       "replies to you in groups and channels.")
