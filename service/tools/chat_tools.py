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

from service import hostplatform
from service.platforms import registry as platforms
from service.platforms.base import NO_WHATSAPP, PLATFORM_IDS, chat_app_names, words as _base_words


def words(text: str) -> str:
    if hostplatform.IS_LINUX:
        text = (text.replace("Harbor's notch \u203a Settings \u203a Accounts", "Harbor's Settings")
                    .replace("Open Settings \u203a Accounts", "Open Harbor's Settings")
                    .replace("Settings \u203a Accounts", "Harbor's Settings"))
    return _base_words(text)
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
        return words(f"({adapter.label} isn't connected. Connect it in Harbor's notch › Settings › Accounts.)")
    state = store.sync_state(adapter.id)
    if state == "syncing":
        return (f"Harbor is still syncing your {adapter.label} chats after launch, so I'm holding "
                "off rather than showing an incomplete result. Try again in a moment.")
    if state == "unavailable":
        reason, _kind = store.unavailable(adapter.id)
        return f"(Can't read {adapter.label}: {(reason or 'it could not be read').rstrip('.')}.)"
    return None


def _search_apps() -> list:
    """Every connected app with picked chats, for a read that names no app."""
    from service.platforms import selection
    out = []
    for pid in PLATFORM_IDS:
        adapter = platforms.get(pid)
        if adapter is None or not selection.selected(pid):
            continue
        if platforms.status(pid).connected:
            out.append(adapter)
    return out


async def view_chats_impl(app: str | None = None, channel: str | None = None, query: str | None = None,
                          period: str | None = None, day: str | None = None,
                          count: int | None = None, unread: bool = False) -> str:
    if not str(app or "").strip():
        return await _view_all_chats(channel, query, period, day, count, unread)
    adapter = platforms.resolve_app(app)
    if adapter is None and str(app).strip().casefold() == "whatsapp":
        return (f"({NO_WHATSAPP}, so it can't be read. Use one of "
                f"{', '.join(PLATFORM_IDS)}, or leave it out to search them all.)")
    if adapter is None:
        return f"(Unknown app {app!r}: use one of {', '.join(PLATFORM_IDS)}, or leave it out to search them all.)"
    return await _view_one_app(adapter, channel, query, period, day, count, unread)


async def _view_all_chats(channel, query, period, day, count, unread) -> str:
    """The same read across every connected app with picked chats: one list,
    newest last, each line naming its app and chat. An app that can't be read
    now says so in a note; it never hides what the others hold."""
    apps = _search_apps()
    if not apps:
        return words(f"(No {chat_app_names()} chats are connected and picked for Harbor to read. "
                     "Pick them in Harbor's notch › Settings › Accounts.)")
    # A period or day it can't read is the same for every app: say it once,
    # as the one-app read does, not once per app above a "nothing found".
    if period:
        try:
            resolve_span(period)
        except BadPeriod as e:
            return str(e)
    elif day:
        try:
            _day_bounds(day)
        except ValueError:
            return f"(couldn't understand the date {day!r} — use 'today', 'yesterday', or YYYY-MM-DD)"
    notes, rows, read = [], [], []
    for adapter in apps:
        found = await _chat_rows(adapter, channel, query, period, day, unread)
        if isinstance(found, str):
            notes.append(found)
        else:
            read.append(adapter)
            rows += [(adapter, m) for m in found[0]]
            if found[1]:
                notes.append(found[1].strip())
    head = "\n".join(n for n in notes if n)
    if not read:
        # Nothing was read, so nothing can be said to be missing from it.
        return head or words(f"(No {chat_app_names()} chats are connected and picked for Harbor to "
                             "read. Pick them in Harbor's notch › Settings › Accounts.)")
    head = head + "\n\n" if head else ""
    names = " or ".join(a.label for a in read)
    if not rows:
        what = f"matching {query!r} " if query else ""
        where = f" in a chat matching {channel!r}" if channel else ""
        return head + f"No {names} messages {what}were found{where} in the chats you picked."
    rows.sort(key=lambda pair: pair[1].timestamp)
    return head + _render_rows(rows, count, f"your picked {names} chats")


async def _chat_rows(adapter, channel, query, period, day, unread):
    """(rows, note) for one app, or a sentence when nothing can be read."""
    from service.platforms import selection, store
    if adapter.capabilities.native_reader:
        from service.assistant.sync_status import ensure_sources
        await ensure_sources((adapter.id,))
    if (problem := _unavailable(adapter)):
        return problem
    if not selection.selected(adapter.id):
        return ""
    rows = store.messages(adapter.id)
    if channel:
        rows = [m for m in rows if _channel_matches(m, channel)]
    if period:
        try:
            start, end, _span = resolve_span(period)
        except BadPeriod as e:
            return str(e)
        rows = [m for m in rows if start <= m.timestamp < end]
    elif day:
        try:
            start, end, _span = _day_bounds(day)
        except ValueError:
            return f"(couldn't understand the date {day!r} — use 'today', 'yesterday', or YYYY-MM-DD)"
        rows = [m for m in rows if start <= m.timestamp < end]
    note = ""
    if unread:
        known = [m for m in rows if m.unread is not None]
        if len(known) < len(rows):
            note = (f"({len(rows) - len(known)} {adapter.label} message(s) have no read state, "
                    "so they are left out rather than guessed.)")
        rows = [m for m in known if m.unread and m.direction == "in"]
    if query:
        rows = [m for m in rows if _query_matches(m, query)]
    elif not channel:
        rows = [m for m in rows if not _noise(m.sender_name, m.text)]
    return rows, note


def _query_matches(message, query: str) -> bool:
    q = query.casefold()
    return (q in message.text.casefold() or q in message.sender_name.casefold()
            or q in message.channel_label.casefold())


def _render_rows(pairs, count, label: str) -> str:
    """Lines "[when] Slack channel #design — Jo: text", the newest `count`, and
    a note when older ones are left out."""
    from service.platforms.names import clean_name
    try:
        count = max(1, min(int(count), 200)) if count is not None else DEFAULT_COUNT
    except (TypeError, ValueError):
        count = DEFAULT_COUNT
    note = ""
    if len(pairs) > count:
        note = (f"(showing the {count} most recent of {len(pairs)} messages in {label} — the "
                "earlier ones are NOT shown, so do not say nothing happened earlier. Raise "
                "`count` to see more.)\n\n")
    lines = []
    for adapter, m in pairs[-count:]:
        when = datetime.fromtimestamp(m.timestamp).strftime("%a %b %-d, %-I:%M %p")
        who = "Me" if m.direction == "out" else (clean_name(m.sender_name) or "Someone")
        lines.append(f"[{when}] {_chat_name(adapter, m)} — {who}: {_clean_text(m.text)}")
    return note + "\n".join(lines)


async def _view_one_app(adapter, channel, query, period, day, count, unread) -> str:
    from service.platforms import selection, store
    if adapter.capabilities.native_reader:
        from service.assistant.sync_status import ensure_sources
        await ensure_sources((adapter.id,))
    if (problem := _unavailable(adapter)):
        return problem
    if not selection.selected(adapter.id):
        return words(f"(No {adapter.label} chats are picked for Harbor to read. Pick them in "
                     "Harbor's notch › Settings › Accounts.)")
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
        rows = [m for m in rows if _query_matches(m, query)]
        if not rows:
            return note + f"No {adapter.label} messages matching {query!r} were found in {label}."
    elif not channel:
        rows = [m for m in rows if not _noise(m.sender_name, m.text)]
    if not rows:
        return note + f"No {adapter.label} messages found for {label}."
    return note + _render_rows([(adapter, m) for m in rows], count, label)


@register(
    "view_chats",
    f"Read or search the {chat_app_names()} chats the user picked: exact text, newest last. "
    "Leave out `app` to search every picked chat. iMessage/SMS: view_messages.",
    {"type": "object",
     "properties": {
         "app": {**APP_ARG, "description": "one app; leave out to search all picked chats"},
         "channel": {"type": "string", "description": "one chat, group or channel name"},
         "query": {"type": "string", "description": "keyword in text, sender or chat"},
         "period": PERIOD_ARG,
         "day": {"type": "string", "description": "'today', 'yesterday', or 'YYYY-MM-DD'"},
         "count": {"type": "integer", "description": "max messages (default 20)"},
         "unread": {"type": "boolean", "description": "only verified unread (unknown read state is said)"},
     },
     "required": []},
    category="chats_read",
    unavailable_reason=platforms.NOT_CONNECTED_REASON,
    # Retrieval text: service/tools/retrieval_pins.py.
    aliases=[*(["what did Priya say on whatsapp"] if "whatsapp" in PLATFORM_IDS else []),
             "what did Dana post in the design slack channel",
             "read the discord server's game night channel"],
)
async def view_chats(app: str | None = None, channel: str | None = None, query: str | None = None,
                     period: str | None = None, day: str | None = None,
                     count: int | None = None, unread: bool = False) -> str:
    return await view_chats_impl(app, channel, query, period, day, count, unread)
