"""What the Linux build says about itself, to the model and to the person, built from what
works on this computer now (service/linux/capabilities.py) and not from a fixed list.

With nothing connected the two texts say what the minimum build said; each feature that
starts working moves from the "not available" side to the "can" side by itself.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class _Ability:
    name: str                   # as it reads in "Not available here yet: ..."
    can: str                    # as it reads in "I can also ..."
    tools: tuple[str, ...]      # it works when any of these does
    listed: bool = True         # named among the missing even with no reason of its own
    part_of: str = ""           # an ability that, when missing, already says this one is


_ABILITIES = (
    _Ability("mail", "read and search your mail", ("view_emails", "summarize_emails")),
    _Ability("sending mail", "send mail after you confirm", ("send_email", "reply_to_email"), part_of="mail"),
    _Ability("messages", "read your messages", ("view_messages", "summarize_messages")),
    _Ability("sending messages", "send messages after you confirm", ("send_message",), part_of="messages"),
    _Ability("contacts", "look up your contacts", ("lookup_contact", "list_contacts")),
    _Ability("calendar", "read your calendar", ("get_upcoming",)),
    _Ability("changing calendar events", "add, move and cancel calendar events",
             ("add_calendar_event", "update_event", "cancel_event"), part_of="calendar"),
    _Ability("reminders", "keep your reminders", ("add_reminder",)),
    _Ability("timers", "set timers", ("set_timer",)),
    _Ability("notes", "search and write notes", ("search_notes", "create_note")),
    _Ability("browser history", "search your browser history", ("search_browser_history",)),
    _Ability("the day brief", "sum up your day", ("daily_brief",)),
    _Ability("skills", "use skills", ("use_skill",)),
    _Ability("controlling apps or settings", "open and control apps and settings",
             ("open_app", "quit_app", "window_control", "toggle_setting")),
    # Named only when a feature says what would make them work: the minimum build never did.
    _Ability("finding files by name", "find files by name", ("find_files",), listed=False),
    _Ability("running commands", "run commands", ("run_shell",), listed=False),
    _Ability("the clipboard", "read and set the clipboard", ("clipboard_read", "clipboard_write"), listed=False),
    _Ability("looking at the screen", "look at your screen", ("screen_capture",), listed=False),
    _Ability("reading aloud", "read text aloud", ("text_to_speech",), listed=False),
    _Ability("Study", "help you study", ("study_make", "study_slides"), listed=False),
)

# What a working one of these reads or sends through an account of the person's own.
_ACCOUNT_ABILITIES = {"mail", "messages", "contacts", "calendar"}


def _and(items: list[str], word: str = "and") -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {word} {items[-1]}"


def _sorted_abilities() -> tuple[list[_Ability], list[str], list[str]]:
    """(those that work, the names this build doesn't have, the sentences of those that
    could work here and what each needs)."""
    from service.linux import capabilities
    named = capabilities.states()
    working: list[_Ability] = []
    absent: list[str] = []
    needs: dict[str, list[str]] = {}        # sentence -> the abilities it is about
    missing: set[str] = set()
    for ability in _ABILITIES:
        reasons = [capabilities.reason(tool) for tool in ability.tools]
        if not all(reasons):
            working.append(ability)
            continue
        missing.add(ability.name)
        if ability.part_of in missing:
            continue
        own = next((why for tool, why in zip(ability.tools, reasons) if tool in named), "")
        if own:
            needs.setdefault(own, []).append(ability.name)
        elif ability.listed or ability.part_of:
            absent.append(ability.name)
    return working, absent, [f"{_and(names)}: {why}" for why, names in needs.items()]


def index_note() -> str:
    """Said to the model with its list of tools, so a question about something this
    computer can't do gets that answer and not an invented inbox or calendar."""
    working, absent, needs = _sorted_abilities()
    text = "This is Harbor's Linux build."
    if absent:
        text += (f" Not available here yet: {_and(absent)}. If asked for one of these, say it is "
                 "not available in the Linux build yet.")
    if needs:
        text += (" Not working on this computer now; if asked, say what the sentence says. "
                 + " ".join(needs))
    text += (" Never invent emails, events, reminders or messages, and never claim to have sent, "
             "scheduled or changed one")
    return text + (" unless a tool did it." if working else ".")


def about() -> str:
    """The fixed answer to "who are you", "what can you do", "is my data private" and "how
    do I use you" on Linux. The macOS answers (service/harbor_about.py) describe the Mac app."""
    working, absent, needs = _sorted_abilities()
    private = ("What you ask stays here unless it needs a lookup; then only what the web search, page, "
               "weather, stock, place or route lookup needs goes out.")
    if accounts := [ability.name for ability in working if ability.name in _ACCOUNT_ABILITIES]:
        private += f" Your {_and(accounts)} {'go' if len(accounts) > 1 or accounts[0] in ('messages', 'contacts') else 'goes'} only between this computer and the accounts you connected."
    parts = [
        "I'm Harbor, running as the Linux build. My model runs on this computer through llama.cpp. " + private,
        "Here I can answer questions, search and read the web, check the weather and stock prices, "
        "look up places and drive times, do arithmetic and unit and time-zone conversions, read and "
        "write files and documents in your home folder, and remember things you ask me to keep."]
    if working:
        parts.append(f"I can also {_and([ability.can for ability in working])}.")
    if needs:
        parts.append("Not working on this computer now:\n" + "\n".join(f"- {line[0].upper()}{line[1:]}"
                                                                          for line in needs))
    if absent:
        parts.append(f"Not in the Linux build yet: {_and(absent)}.")
    parts.append("Ask with `harbor ask \"your question\"`, or open the window with `harbor window`.")
    return "\n\n".join(parts)


def ability_answer(tool_name: str) -> str:
    """One sentence for "can you ...?" about what `tool_name` does."""
    from service.linux import capabilities
    if why := capabilities.reason(tool_name):
        return why
    ability = next((ability for ability in _ABILITIES if tool_name in ability.tools), None)
    return f"Yes, I can {ability.can}." if ability else ""


# The tools that read each personal source (the scopes of model_led.fresh_personal_obligation).
_SOURCES = {"calendar": ("get_upcoming",), "messages": ("view_messages",), "mail": ("view_emails",),
            "communications": ("view_messages", "view_emails"),
            "": ("get_upcoming", "view_messages", "view_emails", "search_reminders")}


def personal_source(scope: str = "") -> bool:
    """Whether this computer has a source to read for a question about the person's own
    `scope` (any source, with no scope)."""
    from service.linux import capabilities
    return any(not capabilities.reason(tool) for tool in _SOURCES.get(scope, _SOURCES[""]))


NO_SWITCHES = ("I can't change that myself, and the Linux build has no settings screen yet. "
               "Nothing was changed.")
