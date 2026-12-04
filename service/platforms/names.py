"""Names that come from a chat platform, made safe to show.

Every chat, channel, workspace, server and person name here was chosen by
somebody else on WhatsApp, Slack or Discord, so it is attacker-controlled: it
can carry control characters, right-to-left overrides that reorder what the
owner reads on a confirm card, zero-width characters that hide a second name,
newlines that fake a second row, or a thousand characters that push the real
recipient off the card.

clean_name() is the one boundary every adapter and every tool goes through
before a name is stored (base.Channel.from_dict, store.ChatMessage) or shown
(the send_chat card and receipt, view_chats lines, the notch's Apps rows, a
log line). It never decides what a row looks like: a Slack person called
"#general" is still shown as a direct message with a person, because the kind
of chat comes from the platform's own field (Channel.kind), never from the
name (describe_channel).

The masking registry (register / registered) is how adapters hand every name
they resolve (DM partners, members, mention targets, not only the senders of
stored messages) to the cloud masking source (store.sender_names), so a name
that only appears in a channel label or a mention is masked too. In memory
only, bounded, erased with the platform.
"""
from __future__ import annotations

import threading
import unicodedata

NAME_LIMIT = 80
_ELLIPSIS = "…"
# Unicode categories removed outright: Cc (controls, including newlines and
# tabs, which become spaces first), Cf (format: the bidi embeddings, overrides
# and isolates U+202A-202E and U+2066-2069, LRM/RLM/ALM, zero-width space and
# joiners, word joiner, BOM, soft hyphen, tag characters), Co (private use),
# Cs (lone surrogates) and Cn (unassigned).
_DROP_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})
# Spaces of every width become one ordinary space.
_SPACE_CATEGORIES = frozenset({"Zs", "Zl", "Zp"})
_WHITESPACE_CONTROLS = frozenset("\t\n\r\v\f\x1c\x1d\x1e\x1f\x85")


def clean_name(text, limit: int = NAME_LIMIT) -> str:
    """`text` as one plain line safe to show: control, format and bidi
    characters removed, any run of whitespace one space, trimmed, and at most
    `limit` characters (cut with an ellipsis). Never raises; "" for nothing."""
    if text is None:
        return ""
    raw = text if isinstance(text, str) else str(text)
    out: list[str] = []
    for ch in raw:
        if ch in _WHITESPACE_CONTROLS:
            out.append(" ")
            continue
        category = unicodedata.category(ch)
        if category in _SPACE_CATEGORIES:
            out.append(" ")
        elif category not in _DROP_CATEGORIES:
            out.append(ch)
    cleaned = " ".join("".join(out).split())
    limit = max(1, int(limit))
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 1].rstrip() + _ELLIPSIS
    return cleaned


_KIND_WORDS = {"dm": "direct message with", "group": "group chat", "channel": "channel"}


def describe_channel(app_label: str, channel, *, number: str = "", posts_as: str = "") -> str:
    """The card/receipt description of one chat, decided by the platform's own
    fields: "Slack direct message with Sam in Acme", "WhatsApp group chat
    Family", "Discord channel #general in Garden Club". `channel` is a
    base.Channel (or anything with id, label, kind, group_label). `number` is a
    phone number to show (WhatsApp); `posts_as` names who the message is posted
    as when that is not the owner ("the bot Helper Bot").
    Each name is bounded on its own (DESCRIBE_LIMITS), so the whole line always
    fits DESCRIPTION_LIMIT and nothing (above all who it posts as) is ever cut
    off by a later bound."""
    kind = getattr(channel, "kind", "channel")
    kind = kind if kind in _KIND_WORDS else "channel"
    name = clean_name(getattr(channel, "label", ""), DESCRIBE_LIMITS["name"]) \
        or clean_name(getattr(channel, "id", ""), DESCRIBE_LIMITS["name"]) or "an unnamed chat"
    parts = [clean_name(app_label, DESCRIBE_LIMITS["app"]), _KIND_WORDS[kind], name]
    number = clean_name(number, DESCRIBE_LIMITS["number"])
    if number and number not in name:
        parts.append(f"({number})")
    group = clean_name(getattr(channel, "group_label", ""), DESCRIBE_LIMITS["group"])
    if group:
        parts.append(f"in {group}")
    text = " ".join(p for p in parts if p)
    posts_as = clean_name(posts_as, DESCRIBE_LIMITS["posts_as"])
    if posts_as:
        text += f"{POSTS_AS_LEAD}{posts_as}{POSTS_AS_TAIL}"
    return text


POSTS_AS_LEAD = ", posted as "
POSTS_AS_TAIL = ", not as you"
# The chat name and the workspace/server keep the platforms' own bounds
# (base.LABEL_LIMIT, NAME_LIMIT), so a stored label is never shortened again.
DESCRIBE_LIMITS = {"app": 16, "name": 100, "number": 24, "group": NAME_LIMIT, "posts_as": 48}
# The longest line describe_channel can make, and the card's bound for any
# adapter's description.
DESCRIPTION_LIMIT = (sum(DESCRIBE_LIMITS.values()) + len(max(_KIND_WORDS.values(), key=len))
                     + len(POSTS_AS_LEAD) + len(POSTS_AS_TAIL) + 12)


def fit_description(text, limit: int = DESCRIPTION_LIMIT) -> str:
    """An adapter's description cleaned and bounded WITHOUT ever cutting off
    who it posts as: when it says ", posted as X, not as you", that part is
    kept whole (X bounded on its own) and only what comes before it is cut."""
    text = clean_name(text, 10_000)
    if len(text) <= limit:
        return text
    cut = text.rfind(POSTS_AS_LEAD)
    if cut < 0:
        return clean_name(text, limit)
    who = text[cut + len(POSTS_AS_LEAD):]
    if who.endswith(POSTS_AS_TAIL):
        who = who[: -len(POSTS_AS_TAIL)]
    tail = f"{POSTS_AS_LEAD}{clean_name(who, DESCRIBE_LIMITS['posts_as'])}{POSTS_AS_TAIL}"
    return clean_name(text[:cut], max(20, limit - len(tail))) + tail


# -- names for cloud masking ---------------------------------------------------

MAX_REGISTERED = 5000
_registered: dict[str, dict[str, None]] = {}
_lock = threading.Lock()


def register(platform: str, names) -> None:
    """Remember display names an adapter resolved on `platform` (people, DM
    partners, members, mention targets) so cloud masking covers them even when
    no stored message was sent by them. Cleaned and bounded; memory only."""
    if isinstance(names, str):
        names = [names]
    with _lock:
        held = _registered.setdefault(str(platform), {})
        for raw in names or ():
            name = clean_name(raw)
            if len(name) >= 2:
                held.pop(name, None)
                held[name] = None
        while len(held) > MAX_REGISTERED:
            held.pop(next(iter(held)))


def registered() -> list[str]:
    with _lock:
        return sorted({n for held in _registered.values() for n in held})


def forget(platform: str) -> None:
    """Disconnect & erase: drop the platform's registered names."""
    with _lock:
        _registered.pop(str(platform), None)
