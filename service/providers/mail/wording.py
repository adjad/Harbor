"""Words the mail tools use on Linux, where there is no mail app to name.

On a Mac, Harbor reads Apple Mail through its app and sends through it; the tools say so.
On Linux Harbor's own service reads and sends from the accounts connected in its Settings,
so a sentence that points at "Mail", the app or System Settings would be wrong there.

Every function reads `hostplatform.IS_LINUX` when it is called, never at import, so a test can
switch the platform with monkeypatch. The Mac's own sentences stay where they are, in the
tools; this module holds only the Linux side and the small helpers that choose.
"""
from __future__ import annotations

from service import hostplatform

# Where a person connects or reconnects an account, as one clause to end a sentence with.
ACCOUNTS_PLACE = "Harbor's Settings, under Accounts"
CONNECT_HINT = f"Connect an account in {ACCOUNTS_PLACE}."
RECONNECT_HINT = f"Reconnect the account in {ACCOUNTS_PLACE}."
NO_ACCOUNT = f"No email account is connected. {CONNECT_HINT}"

# The place to look when a send was not confirmed. Said wherever an outcome is unknown.
CHECK_SENT = "Check your Sent mail before trying again"
# Said with it every time. Harbor files the Sent copy itself for many accounts, and only after the
# server confirmed the email, so an empty Sent mailbox is no sign that nothing went out.
MAY_HAVE_GONE = "It may have gone out even if your Sent mail doesn't show it."


def linux() -> bool:
    return hostplatform.IS_LINUX


def pick(mac: str, on_linux: str) -> str:
    """`mac` on a Mac, `on_linux` on Linux, chosen when called."""
    return on_linux if hostplatform.IS_LINUX else mac


# What the model is told each mail tool does, on Linux. The Mac's text stays with the tool
# that registers it (service/tools/email_tools.py, action_tools.py). These are read by
# `description(name, mac_text)`; nothing calls it until service/tools/registry.py asks
# for the platform's text when it builds a schema (see the report that came with this file).
LINUX_DESCRIPTIONS = {
    "contact_dates": (
        "List upcoming birthdays from the user's contacts, soonest first. Most saved dates "
        "have no year, so age isn't reported — only how many days away."),
    "manage_contacts": (
        "Create a new contact, or add a phone/email to an existing one. These are simple, "
        "single-target operations — for anything more elaborate (merging duplicates, editing "
        "addresses), the user does it where the contact is kept."),
    "summarize_emails": (
        "Read cached email headers and make one note per sender email address, "
        "showing counts and original subject lines. Subject urgency is a claim in "
        "the subject, not verified email content. Use for inbox summaries. "
        "ONLY scope it by date when the user actually named a time: `period` for a "
        "RANGE they named ('this month', 'last week'), `day` ('today', "
        "'yesterday', or an ISO date like '2026-07-14') for ONE day they named. "
        "For 'anything I need to reply to?', 'what's new?', 'anything important?' "
        "— which name no time — pass NEITHER and let it return the recent inbox. "
        "Both reach back roughly TWO YEARS. Pass `account` (e.g. the account's name) if the user "
        "asks about a SPECIFIC connected email account and more than one is connected — "
        "omit it otherwise. Header-only and deterministic; never reads bodies."),
    "view_emails": (
        "Get the RAW, verbatim content of the user's emails — full body text, "
        "sender/recipient email addresses, subject line, and exact time — not a "
        "summary. Use this instead of summarize_emails when the user needs a "
        "specific detail FROM an email: an order number, a confirmation code, an "
        "address, a pickup/delivery time, party details, exact wording to quote "
        "back, etc. A very long email comes back as a labelled, non-verbatim digest "
        "that lists its details and repeats the numbers, codes, dates and times it "
        "finds word for word. Pass `query` to search sender/recipient/subject/body for a "
        "keyword (e.g. a person's name, 'order', 'birthday'); pass `period` for a "
        "date RANGE ('this month', 'last week') or `day` for one specific day; "
        "pass `account` if the user asks about a SPECIFIC connected email account and "
        "more than one is connected; omit any/all for the most recent emails. Text: the "
        "newest ~50 Inbox emails per account. A query also searches older headers "
        "and archived mail; the result says what it searched. mailbox='sent' "
        "lists the user's OWN sent mail instead (recipient, subject, time; no "
        "bodies) from the connected accounts: the last week "
        "by default, up to a month back with day or period. An email with files "
        "attached starts with a line '[Attached: name (size), ...]'; that line only "
        "names the files. To read what is INSIDE them (pictures, PDFs, spreadsheets, "
        "documents), use read_email_attachments."),
    "email_triage": (
        "Tidy one email in the user's own mailbox: archive it (moves it out of the "
        "inbox into Archive — NOT a delete; a view_emails search still finds it), mark it read or "
        "unread, or flag/unflag it for follow-up. Needs the message's Message-ID, "
        "which view_emails prints for each email. It changes only the user's own mailbox; "
        "nothing is sent to anyone."),
    "draft_email": (
        "Open a NEW unsent email in the user's own mail app, filled in, for them to review and send. "
        "Only when they say draft, write-but-don't-send or let me check it first; a plain 'email "
        "X ...' is send_email. `to`: an address or a saved contact NAME."),
    "send_email": (
        "Send an email NOW from the user's connected email account. A plain 'email X ...' or "
        "'send X an email' is a "
        "send, not a draft: the confirmation card shows recipient, subject and body for approval. "
        "Use draft_email only when they say draft / don't send / let me check it; reply_to_email "
        "to answer a thread; schedule_send only when they name a later send time. `to`: an "
        "address or a saved contact NAME ('Mom'), resolved automatically, so no lookup_contact "
        "first; never invent an address, ask if it can't be resolved. Put the full subject and "
        "body in the arguments once, in the user's voice, no placeholders. To the user's OWN "
        "address it is refused once; retry with confirmed_self_send=true only if their own words "
        "just confirmed it."),
}

# The short forms the model sees when terse schemas are on (service/tools/short_descriptions.py).
LINUX_SHORT = {
    "summarize_emails": "Per-sender overview of email headers, about 2 years back; never reads bodies.",
    "draft_email": "Open a NEW unsent email in the user's mail app; the user reviews and sends.",
}

# One argument's text, by (tool, argument).
LINUX_ARGUMENTS = {
    ("reply_to_email", "account"): (
        "optional: the connected email account whose copy of this message to reply from. A message "
        "you were cc'd on can exist in several accounts under one Message-ID; without this the reply "
        "goes from the first account that holds it."),
}

# What the Mac's text was, kept while Linux's is in place so `restore()` can put it back.
_kept: dict[tuple, object] = {}


def _swap(holder, key, text) -> None:
    _kept.setdefault((id(holder), key), (holder, key, holder[key]))
    holder[key] = text


def apply() -> list[str]:
    """On Linux, give the mail tools in the registry their Linux text (what the model reads).

    Called once at startup next to hostplatform.hide_mac_only_tools, which changes the
    same registry the same way. Does nothing on a Mac, so the Mac's text is never touched.
    Returns the names it changed."""
    if not hostplatform.IS_LINUX:
        return []
    import service.tools  # noqa: F401 - registers every built-in tool
    from service.tools import short_descriptions
    from service.tools.registry import REGISTRY
    changed = []
    for name, text in LINUX_DESCRIPTIONS.items():
        tool = REGISTRY.get(name)
        if tool is None or tool.description == text:
            continue
        _kept.setdefault((id(tool), "description"), (tool, "description", tool.description))
        tool.description = text
        changed.append(name)
    for name, text in LINUX_SHORT.items():
        if name in short_descriptions.SHORT:
            _swap(short_descriptions.SHORT, name, text)
    for (name, argument), text in LINUX_ARGUMENTS.items():
        tool = REGISTRY.get(name)
        prop = ((tool.parameters.get("properties") or {}).get(argument) if tool is not None else None)
        if isinstance(prop, dict) and prop.get("description") != text:
            _swap(prop, "description", text)
    return changed


def restore() -> None:
    """Put the Mac's text back (tests that switch the platform use this)."""
    for holder, key, text in list(_kept.values()):
        if isinstance(holder, dict):
            holder[key] = text
        else:
            setattr(holder, key, text)
    _kept.clear()
