"""Harbor's own sentences, said without Mac or Apple app names on Linux.

`said(text)` returns `text` unchanged unless this is Linux. On Linux it looks the
exact sentence up in a table and returns the Linux form; a sentence that is not in
the table comes back as it is. Never pass text that came from the person's data
(a subject, a name, a draft, a title): only Harbor's own constants and templates,
before any data is formatted in.

`open_link` is the same for a card's "open the email" link.
"""
from __future__ import annotations

from service import hostplatform

# Mac text -> Linux text. Exact match only.
_LINUX: dict[str, str] = {
    # everyday.py (daily_brief), task_evidence.py
    ("Apple Reminders unknown: missing, stale, partial, failed or syncing source evidence; no native items are "
     "listed or verified."):
        ("Your reminders unknown: missing, stale, partial, failed or syncing source evidence; no items from your "
         "reminders list are listed or verified."),
    "Apple Reminders: current cached incomplete-item read; completed items excluded.":
        "Your reminders: current cached incomplete-item read; completed items excluded.",
    "Harbor-only records kept for review; Apple copy/status unverified:":
        "Harbor-only records kept for review; not found in your reminders list, status unverified:",
    "older Harbor-only records withheld; Apple status unverified.":
        "older Harbor-only records withheld; status unverified.",
    "Harbor-only; Apple copy/status unverified": "Harbor-only; not found in your reminders list, status unverified",
    # search_coverage.py: the readers are service/providers/messages/feed.py and calendar/hub.py
    "Messages (iMessage/SMS): about 1 year back, up to roughly 20,000 messages.":
        "Texts, through your phone: about 1 year back, up to roughly 20,000 messages.",
    ("Calendar and reminders: up to about 1 year back, or however long Harbor has been syncing on this Mac if "
     "that's less."):
        ("Your calendar: up to about 1 year back. Your reminders: as long as Harbor has been keeping them on this "
         "computer, up to about 1 year."),
    # acting.py: what a yes covers
    ("Adds an event or deadline you missed in a one-to-one iMessage from someone saved in your Contacts to "
     "Calendar or Reminders."):
        ("Adds an event or deadline you missed in a one-to-one text from someone saved in your contacts to "
         "your calendar or reminders."),
    ("Does the same for a green-bubble text (SMS or RCS) or a group-chat message from someone saved in "
     "your Contacts, and for an email from someone you know that your mail provider verified (Google "
     "accounts you linked in Harbor). Never from an unknown number."):
        ("Does the same for an SMS or RCS text or a group-chat message from someone saved in "
         "your contacts, and for an email from someone you know that your mail provider verified (Google "
         "accounts you linked in Harbor). Never from an unknown number."),
    ("Adds a “Reply to <name>” reminder to Reminders when someone you email asked you something by "
     "email over a day ago and hasn't heard back (for now, only in Google accounts you linked in Harbor)."):
        ("Adds a “Reply to <name>” reminder to your reminders when someone you email asked you something by "
         "email over a day ago and hasn't heard back (for now, only in Google accounts you linked in Harbor)."),
    "Adds events and deadlines from your contacts' iMessages":
        "Adds events and deadlines from your contacts' texts",
    ("Adding from texts, emails and picked chats, and reply reminders from emails, cover only messages that arrive after "
     "you say yes, never older ones. "
     "Holding time is for deadlines on your calendar or in Reminders, including ones already there."):
        ("Adding from texts, emails and picked chats, and reply reminders from emails, cover only messages that arrive after "
         "you say yes, never older ones. "
         "Holding time is for deadlines on your calendar or in your reminders, including ones already there."),
    # where to look for a write that may have landed (acting.recent, autoadd)
    "Calendar": "your calendar",
    "Reminders": "your reminders",
    "Calendar and Reminders": "your calendar and reminders",
    # the app that holds a send, in "Check {where} before sending again"
    "Mail": "your mail",
    "Messages": "your messages",
    "Notes": "your notes",
    # api.py, autoadd.py
    "Only a dated reminder can be marked done in Reminders.":
        "Only a dated reminder can be marked done in your reminders.",
    "View-only mode: Calendar can't be changed.": "View-only mode: your calendar can't be changed.",
    # autoadd.contacts_note: the advice is to connect an account with contacts
    ("Harbor can't read Contacts, so it can't tell who is a saved contact: a text with a date gets a "
     "card to tap. Allow Contacts for Harbor in System Settings › Privacy & Security."):
        ("Harbor can't read your contacts, so it can't tell who is a saved contact: a text with a date gets a "
         "card to tap. Connect an account with contacts in Harbor's Settings."),
    ("Harbor hasn't read Contacts since it started, so for now a text with a date gets a card to "
     "tap. This clears by itself once Contacts has synced."):
        ("Harbor hasn't read your contacts since it started, so for now a text with a date gets a card to "
         "tap. Connect an account with contacts in Harbor's Settings."),
    ("Harbor has no contacts to check senders against (Contacts is empty or turned off for Harbor), "
     "so a text with a date gets a card to tap."):
        ("Harbor has no contacts to check senders against, so a text with a date gets a card to tap. "
         "Connect an account with contacts in Harbor's Settings."),
    # executor.py
    "Messages didn't confirm the text. Check Messages before trying again.":
        "The text wasn't confirmed. Check your messages before trying again.",
    "Messages shows it as Not Delivered. Check Messages before trying again.":
        "The text shows as Not Delivered. Check your messages before trying again.",
    ("Messages shows the last send as Not Delivered. Check Messages before sending again, "
     "or dismiss this card."):
        ("The last send shows as Not Delivered. Check your messages before sending again, "
         "or dismiss this card."),
    "Email replies from Harbor aren't available in this build. Open the email in Mail to reply.":
        "Email replies from Harbor aren't available in this build. Open the email in your mail app to reply.",
    # followups.py ("why" and "did" templates; {name}, {age}, {channel}, {when} are filled in after)
    "{name} asked {age} by {channel}, and there's no reply in Mail. Harbor can't see calls.":
        "{name} asked {age} by {channel}, and there's no reply in your mail. Harbor can't see calls.",
    "{name} asked {age} by {channel}, and there's no reply in Messages or Mail. Harbor can't see calls.":
        "{name} asked {age} by {channel}, and there's no reply in your messages or mail. Harbor can't see calls.",
    ("No reply yet in Mail, so I'll remind you {when}. If you answer before then, "
     "check it off. Harbor can't see calls: if you already called, Undo."):
        ("No reply yet in your mail, so I'll remind you {when}. If you answer before then, "
         "check it off. Harbor can't see calls: if you already called, Undo."),
    ("No reply yet in Messages or Mail, so I'll remind you {when}. If you answer before "
     "then, check it off. Harbor can't see calls: if you already called, Undo."):
        ("No reply yet in your messages or mail, so I'll remind you {when}. If you answer before "
         "then, check it off. Harbor can't see calls: if you already called, Undo."),
    # a link label with no label of its own
    "Open in Mail": "Open email",
}


def said(text: str) -> str:
    """`text` as it is on a Mac; its Linux form on Linux."""
    if hostplatform.IS_LINUX:
        return _LINUX.get(text, text)
    return text


GMAIL_LINK = "https://mail.google.com/mail/u/"     # email_reply_api.open_url's shape


def open_link(view) -> tuple[str, str]:
    """(url, label) of a view's "open the email" link.

    On a Mac this is the view's own link and label ("Open in Mail" when it has none).
    On Linux only Harbor's own link to Gmail opens anything: a message:// link opens
    nothing, and no other address is Harbor's, so there is no link and no label."""
    view = view if isinstance(view, dict) else {}
    url = view.get("open_url")
    label = view.get("open_label") or "Open in Mail"
    if not hostplatform.IS_LINUX:
        return url, label
    if not (isinstance(url, str) and url.startswith(GMAIL_LINK)):
        return "", ""
    return url, said(label)
