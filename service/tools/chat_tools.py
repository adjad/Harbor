"""view_chats: read WhatsApp, Slack and Discord chats the owner picked.

One read tool for every connected platform (the platform is an argument), so
the model's tool budget grows by one schema, not three. It mirrors
view_messages (service/tools/imessage_tools.py): exact text, newest last, the
same period/day/count/unread arguments, truncation announced, never a guess.

Everything here is text other people wrote: category "chats_read" is an
untrusted read (safety/policy.UNTRUSTED_CONTENT_CATEGORIES). Secret values are
masked with the Messages helpers before the model sees them, and sign-in codes
and promotions are left out of an unfiltered catch-up the way Messages does.

Not offered at all while no platform is connected (platforms/registry
.sync_tool_availability sets unavailable_reason). The send counterpart,
send_chat, lives in action_tools with the other sends.
"""
from __future__ import annotations

from datetime import datetime

from service.platforms import registry as platforms
from service.platforms.base import PLATFORM_IDS
from service.tools.registry import register
from service.tools.timeranges import PERIOD_ARG, BadPeriod, resolve_span

APP_ARG = {"type": "string", "enum": list(PLATFORM_IDS)}
DEFAULT_COUNT = 20


def _clean_text(text: str) -> str:
    from service.safety.redaction import scrub
    from service.tools.imessage_tools import redact_secret_values
    return redact_secret_values(scrub(str(text or ""))[0])


def _noise(sender: str, text: str) -> bool:
    from service.tools.imessage_tools import is_summary_noise_message
    return is_summary_noise_message(f"{sender}: {text}")


def _channel_matches(message, wanted: str) -> bool:
    wanted = wanted.casefold().lstrip("#@")
    return (message.channel_id.casefold() == wanted
            or wanted in message.channel_label.casefold().lstrip("#@"))


_KIND_SHORT = {"dm": "DM with", "group": "group", "channel": "channel"}


def _chat_name(adapter, message) -> str:
    """"Slack DM with Sam", "WhatsApp group Family", "Discord channel #general":
    the kind from the platform's field, the name cleaned (names.clean_name), so
    a person called "#general" still reads as a DM with a person."""
    from service.platforms.names import clean_name
    kind = _KIND_SHORT.get(message.channel_kind, "channel")
    name = clean_name(message.channel_label) or clean_name(message.channel_id, 40)
    line = f"{adapter.label} {kind} {name}"
    # Two servers or workspaces can each have a "#general": name which one,
    # from the discovered chat, when the label does not already say it.
    from service.platforms import selection
    known = selection.channel(adapter.id, message.channel_id)
    group = clean_name(getattr(known, "group_label", "") or "", 60)
    if group and message.channel_kind != "dm" and group.casefold() not in name.casefold():
        line += f" in {group}"
    return line


def _day_bounds(day: str) -> tuple[float, float, str]:
    from service.tools.imessage_tools import _day_bounds as messages_day_bounds
    return messages_day_bounds(day)


def _unavailable(adapter) -> str | None:
    from service.platforms import store
    status = platforms.status(adapter.id)
    if not status.connected:
        return f"({adapter.label} isn't connected. Connect it in Harbor's notch › Settings › Apps.)"
    state = store.sync_state(adapter.id)
    if state == "syncing":
        return (f"Harbor is still syncing your {adapter.label} chats after launch, so I'm holding "
                "off rather than showing an incomplete result. Try again in a moment.")
    if state == "unavailable":
        reason, _kind = store.unavailable(adapter.id)
        return f"(Can't read {adapter.label}: {(reason or 'it could not be read').rstrip('.')}.)"
    return None


async def view_chats_impl(app: str, channel: str | None = None, query: str | None = None,
                          period: str | None = None, day: str | None = None,
                          count: int | None = None, unread: bool = False) -> str:
    from service.platforms import selection, store
    adapter = platforms.resolve_app(app)
    if adapter is None:
        return f"(Unknown app {app!r}: use one of {', '.join(PLATFORM_IDS)}.)"
    if adapter.capabilities.native_reader:
        from service.assistant.sync_status import ensure_sources
        await ensure_sources((adapter.id,))
    if (problem := _unavailable(adapter)):
        return problem
    if not selection.selected(adapter.id):
        return (f"(No {adapter.label} chats are picked for Harbor to read. Pick them in "
                "Harbor's notch › Settings › Apps.)")
    from service.platforms.names import clean_name
    rows = store.messages(adapter.id)
    label = f"your recent {adapter.label} chats"
    if channel:
        rows = [m for m in rows if _channel_matches(m, channel)]
        if not rows:
            return f"No {adapter.label} chat you picked matches {channel!r}."
        label = _chat_name(adapter, rows[-1])
    if period:
        try:
            start, end, span = resolve_span(period)
        except BadPeriod as e:
            return str(e)
        rows = [m for m in rows if start <= m.timestamp < end]
        label += f", {span}"
    elif day:
        try:
            start, end, span = _day_bounds(day)
        except ValueError:
            return f"(couldn't understand the date {day!r} — use 'today', 'yesterday', or YYYY-MM-DD)"
        rows = [m for m in rows if start <= m.timestamp < end]
        label += f", {span}"
    note = ""
    if unread:
        known = [m for m in rows if m.unread is not None]
        if len(known) < len(rows):
            note += (f"({len(rows) - len(known)} message(s) have no read state from "
                     f"{adapter.label}, so they are left out rather than guessed.)\n\n")
        rows = [m for m in known if m.unread and m.direction == "in"]
        label = "UNREAD in " + label
    if query:
        q = query.casefold()
        rows = [m for m in rows if q in m.text.casefold() or q in m.sender_name.casefold()
                or q in m.channel_label.casefold()]
        if not rows:
            return note + f"No {adapter.label} messages matching {query!r} were found in {label}."
    elif not channel:
        rows = [m for m in rows if not _noise(m.sender_name, m.text)]
    if not rows:
        return note + f"No {adapter.label} messages found for {label}."
    try:
        count = max(1, min(int(count), 200)) if count is not None else DEFAULT_COUNT
    except (TypeError, ValueError):
        count = DEFAULT_COUNT
    if len(rows) > count:
        note += (f"(showing the {count} most recent of {len(rows)} messages in {label} — the "
                 "earlier ones are NOT shown, so do not say nothing happened earlier. Raise "
                 "`count` to see more.)\n\n")
    lines = []
    for m in rows[-count:]:
        when = datetime.fromtimestamp(m.timestamp).strftime("%a %b %-d, %-I:%M %p")
        who = "Me" if m.direction == "out" else (clean_name(m.sender_name) or "Someone")
        lines.append(f"[{when}] {_chat_name(adapter, m)} — {who}: {_clean_text(m.text)}")
    return note + "\n".join(lines)


@register(
    "view_chats",
    "Read the user's picked WhatsApp, Slack or Discord chats, newest last. `app` required. "
    "iMessage/SMS: view_messages.",
    {"type": "object",
     "properties": {
         "app": APP_ARG,
         "channel": {"type": "string", "description": "one chat, group or channel name"},
         "query": {"type": "string", "description": "keyword in text, sender or chat"},
         "period": PERIOD_ARG,
         "day": {"type": "string", "description": "'today', 'yesterday', or 'YYYY-MM-DD'"},
         "count": {"type": "integer", "description": "max messages (default 20)"},
         "unread": {"type": "boolean", "description": "only verified unread (unknown read state is said)"},
     },
     "required": ["app"]},
    category="chats_read",
    unavailable_reason=platforms.NOT_CONNECTED_REASON,
    # Retrieval keeps the text routing was validated on (PR #39), so trimming
    # what the model reads moves no lexical rank or embedding.
    retrieval_description=(
        "Read the WhatsApp, Slack or Discord chats the user picked: exact text, newest last. `app` "
        "required. iMessage/SMS is view_messages, not this."),
    aliases=["what did Priya say on whatsapp", "what did Dana post in the design slack channel",
             "read the discord server's game night channel"],
)
async def view_chats(app: str, channel: str | None = None, query: str | None = None,
                     period: str | None = None, day: str | None = None,
                     count: int | None = None, unread: bool = False) -> str:
    return await view_chats_impl(app, channel, query, period, day, count, unread)
