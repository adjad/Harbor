"""Base windows reused by the scenes: each is 25 to 80 elements with a toolbar, a sidebar,
rows, static text, disabled items and a few similarly named controls. Every name, address
and file below is invented.
"""
from __future__ import annotations

from ..kit import Win

MAIL = "com.apple.mail"

SENDERS = [
    ("Priya Raman", "Venue shortlist for the offsite"), ("Lopez Print Shop", "Your proofs are ready"),
    ("Dana Example", "Lunch on Friday?"), ("Orchard Bank Alerts", "Statement available"),
    ("Tomas Weber", "Re: Garden irrigation quote"), ("Hollis Library", "Two items due soon"),
    ("Mina Park", "Photos from the trip"), ("Northside Gym", "Your class schedule"),
    ("Alder Street Books", "Order shipped"), ("Jordan Lee", "Agenda for Monday"),
    ("Sam Ortiz", "Re: Moving boxes"), ("Weekly Digest", "Ten things worth reading"),
]


def mail_main(*, rows: list[tuple[str, str]] | None = None, more: int = 0, selected: str | None = None) -> Win:
    w = Win("Mail", MAIL, "Inbox")
    w.toolbar(["Get Mail", "New Message", "Reply", "Reply All", "Forward", "Archive", "Junk", "Flag",
               "Mark as Unread"], disabled=["Reply All"])
    w.search("Search")
    w.heading("Mailboxes")
    w.sidebar(["Inbox", "VIPs", "Flagged", "Drafts", "Sent", "Junk", "Trash", "Archive"], selected="Inbox")
    w.add("list", "Messages", **({"more": more} if more else {}))
    for sender, subject in (rows if rows is not None else SENDERS):
        label = f"{sender}: {subject}"
        w.row(label, **({"selected": True} if selected and selected == sender else {}))
    w.text("12 messages, 3 unread")
    w.btn("Load Older Messages")
    return w


def mail_compose(*, body: str = "") -> Win:
    w = Win("Mail", MAIL, "New Message")
    w.toolbar(["Send", "Attach", "Photo Browser", "Show Fonts", "Save Draft", "Discard Draft"])
    w.field("To:", key="to")
    w.field("Cc:", key="cc")
    w.field("Subject:", key="subject")
    w.popup("From:", "me@example.test")
    w.popup("Signature", "None")
    w.area("Message body", key="body", **({"value": body} if body else {}))
    w.check("Encrypt", enabled=False)
    w.check("Request read receipt")
    w.text("Draft saved at 09:41")
    return w


NOTES = "com.apple.Notes"


def notes_main(*, selected: str = "Shopping list") -> Win:
    w = Win("Notes", NOTES, "Notes")
    w.toolbar(["New Note", "Delete", "Table", "Checklist", "Lock", "Share", "Attachments"])
    w.search("Search")
    w.heading("Folders")
    w.sidebar(["All iCloud", "Notes", "Recipes", "Trips", "Recently Deleted"], selected="Notes")
    w.add("list", "Notes")
    for name in ["Shopping list", "Trip ideas", "Lemon cake", "Passwords hint (not real)", "Meeting notes", "Garden"]:
        w.row(name, selected=(name == selected))
    w.heading("Shopping list")
    w.area("Note", key="note", value="Milk\nEggs\nLemons\nFlour")
    w.text("Edited today at 08:12")
    w.check("Show Folders", "on")
    w.check("Show Attachments Browser", "off")
    return w


SAFARI = "com.apple.Safari"


def safari_page(title: str = "Harvest Kitchen", *, links: list[str] | None = None,
                paragraphs: list[str] | None = None, more: int = 0) -> Win:
    w = Win("Safari", SAFARI, title)
    w.toolbar(["Back", "Forward", "Reload", "Show Sidebar", "Share", "New Tab", "Show Tab Overview"],
              disabled=["Forward"])
    w.field("Address", key="address", value=f"harvest.example.test/{title.lower().replace(' ', '-')}")
    w.add("webarea", title, key="page", **({"more": more} if more else {}))
    w.heading(title)
    w.many("link", links if links is not None else ["Recipes", "Seasonal", "About", "Contact", "Newsletter"])
    w.texts(paragraphs if paragraphs is not None else [
        "Fresh recipes every week from our test kitchen.",
        "This month: citrus, early greens and slow roasts.",
        "Cooking times are for a standard oven."])
    return w


def finder_window(*, files: list[str] | None = None, more: int = 0) -> Win:
    w = Win("Finder", "com.apple.finder", "Documents")
    w.toolbar(["Back", "Forward", "View as List", "Group", "Share", "Tags", "Action"], disabled=["Forward"])
    w.search("Search")
    w.heading("Favorites")
    w.sidebar(["AirDrop", "Recents", "Applications", "Desktop", "Documents", "Downloads", "Pictures"],
              selected="Documents")
    w.add("table", "Files", **({"more": more} if more else {}))
    for name in (files if files is not None else [
            "Budget 2026.xlsx", "Invoice-0412.pdf", "Lemon cake.txt", "Resume draft.pages",
            "Trip photos", "Old backups", "Taxes", "Notes.txt"]):
        w.row(name)
    w.text("8 items, 214 GB available")
    w.check("Show Path Bar", "off")
    w.check("Show Status Bar", "on")
    return w


PREVIEW = "com.apple.Preview"


def preview_doc(*, page: int = 3, total: int = 12) -> Win:
    w = Win("Preview", PREVIEW, "Annual report.pdf")
    w.toolbar(["Sidebar", "Zoom In", "Zoom Out", "Actual Size", "Markup", "Rotate", "Previous Page", "Next",
               "Share"])
    w.field("Go to page", key="goto", placeholder="Page number")
    w.text(f"Page {page} of {total}", key="pager")
    w.heading("Annual report")
    w.add("list", "Thumbnails")
    for i in range(1, total + 1):
        w.row(f"Page {i}", selected=(i == page))
    w.texts(["Revenue grew in every region this year.", "Costs were flat.", "Outlook: steady."])
    return w


def calendar_main() -> Win:
    w = Win("Calendar", "com.apple.iCal", "December 2026")
    w.toolbar(["New Event", "Previous Month", "Next Month", "Today", "Calendars", "Inbox"])
    w.add("tab", "Day"); w.add("tab", "Week", selected=True); w.add("tab", "Month"); w.add("tab", "Year")
    w.search("Search")
    w.heading("December 2026")
    w.add("list", "Events")
    for e in ["Dentist, 09:00", "Team lunch, 12:30", "Piano lesson, 17:00", "Book club, 19:30"]:
        w.row(e)
    w.many("checkbox", ["Home", "Work", "Birthdays", "Holidays"], checked="on")
    return w


SLACK = "com.tinyspeck.slackmacgap"


def slack_main(*, extra_messages: list[str] | None = None) -> Win:
    w = Win("Slack", SLACK, "#kitchen-crew")
    w.btn("Threads"); w.btn("Huddles"); w.btn("Drafts & sent"); w.btn("More")
    w.heading("Channels")
    w.sidebar(["#general", "#kitchen-crew", "#random", "#suppliers"], selected="#kitchen-crew")
    w.heading("Direct messages")
    w.sidebar(["Dana Example", "Jordan Lee", "Priya Raman"])
    w.add("list", "Messages", can_scroll=True, key="msgs")
    w.texts(extra_messages if extra_messages is not None else [
        "Jordan Lee 09:02  Prep list is on the fridge",
        "Priya Raman 09:10  Delivery is late by an hour",
        "Dana Example 09:12  Thanks, I will move the lunch slot"])
    w.field("Message #kitchen-crew", key="compose")
    w.btn("Attach"); w.btn("Emoji"); w.btn("Format")
    return w


def textedit_doc(*, paragraphs: list[str] | None = None) -> Win:
    w = Win("TextEdit", "com.apple.TextEdit", "Letter.rtf")
    w.toolbar(["Bold", "Italic", "Underline", "Align Left", "Align Center", "Align Right", "Bullets", "Save",
               "Save As…", "Print…"])
    w.popup("Font", "Helvetica"); w.popup("Size", "12")
    w.add("scrollarea", "Document")
    w.texts(paragraphs if paragraphs is not None else [
        "Dear Ms. Alder,", "Thank you for the sample basket. We enjoyed every item.",
        "The marmalade was the favourite. Please send the price list.", "Kind regards,", "Jordan"])
    w.area("Text", key="body")
    return w


def settings_window(pane: str, *, rows: list[str] | None = None) -> Win:
    """System Settings on a harmless pane (nothing about privacy or security)."""
    w = Win("System Settings", "com.apple.systempreferences", pane)
    w.search("Search")
    w.sidebar(rows if rows is not None else [
        "Wi-Fi", "Bluetooth", "Network", "Notifications", "Sound", "Focus", "Appearance",
        "Desktop & Dock", "Displays", "Wallpaper", "Battery", "Keyboard", "Mouse", "Printers & Scanners"],
        selected=pane)
    w.heading(pane)
    return w
