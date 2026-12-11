"""Mail on Linux: the mail tools' state, and the parts that start with the service.

Harbor reads and sends mail itself here (service/providers/mail), from the accounts
connected in Settings: Google, or any address over IMAP and SMTP.
"""
from __future__ import annotations

import logging

AREA = "mail"
# The executor kinds each tool needs. Read as text by service/linux/capabilities.py, so written out.
TOOLS = {
    "view_emails": (),
    "summarize_emails": (),
    "triage_inbox": (),
    "scan_subscriptions": (),
    "read_email_attachments": (),
    "save_email_attachment": (),
    "send_email": ("send_email",),
    "reply_to_email": ("prepare_email_reply", "reply_to_email"),
    "forward_email": ("forward_email",),
    "email_triage": ("archive_email", "mark_email_read", "flag_email"),
    "draft_email": ("draft_email",),        # offered once the desktop can open a new email (draft.py)
}
log = logging.getLogger(__name__)

_CONNECT = "No email account is connected. Connect one in Harbor's Settings, under Accounts."
_RECONNECT = "The sign-in for your email account has expired. Reconnect it in Harbor's Settings, under Accounts."
_NO_SENDING = "Harbor can read your email but isn't allowed to send. Allow sending in Harbor's Settings, under Accounts."
_NO_CHANGES = "Harbor can read this email account but can't archive, flag or mark its mail."

READS = ("view_emails", "summarize_emails", "triage_inbox", "scan_subscriptions", "read_email_attachments",
         "save_email_attachment")
SENDS = ("send_email", "reply_to_email", "forward_email")


def _accounts() -> list:
    from service.providers.mail import accounts
    return list(accounts.everyone().values())


def _none() -> str:
    """Why there is no account to use: the only ones may be there, but locked away."""
    from service.providers.mail import reader
    return next(iter(reader.locked().values()), _CONNECT)


def tools() -> dict[str, str]:
    from service.providers.mail.base import MODIFY, SEND
    found = _accounts()
    working = [a for a in found if not a.auth_expired]
    # A draft opens in the person's own mail app, so it needs no account here.
    # Mail already read stays readable while a sign-in is expired; only new mail is missing.
    read = "" if found else _none()
    blocked = read if not found else "" if working else _RECONNECT
    send = blocked or ("" if any(SEND in a.capabilities for a in working) else _NO_SENDING)
    change = blocked or ("" if any(MODIFY in a.capabilities for a in working) else _NO_CHANGES)
    return {**dict.fromkeys(READS, read), **dict.fromkeys(SENDS, send), "draft_email": "", "email_triage": change}


def doctor() -> list[tuple[str, str, str]]:
    from service.providers.mail import reader
    from service.providers.mail.base import SEND
    found, locked = _accounts(), reader.locked()
    if not found:
        return [("Mail", "limited" if locked else "missing", _none())]
    expired = sum(a.auth_expired for a in found)
    count = f"{len(found)} email account{'s' if len(found) != 1 else ''} connected"
    if locked:
        return [("Mail", "limited", f"{count}, but {next(iter(locked))} can't be opened. {next(iter(locked.values()))}")]
    if expired:
        return [("Mail", "limited", f"{count}; {expired} need{'s' if expired == 1 else ''} signing in again.")]
    if not any(SEND in a.capabilities for a in found):
        return [("Mail", "limited", f"{count}, for reading only.")]
    return [("Mail", "ok", f"{count}.")]


def start(app) -> None:
    from service.linux import capabilities
    from service.providers.mail import draft, executor, reader, wording
    wording.apply()
    executor.register()
    if "messages" in capabilities.features():
        capabilities.changed("messages")        # its scheduled sends can go by email from now on
    capabilities.background(reader.run(), "mail sync")
    capabilities.background(draft.offer(), "email drafts")
    try:
        from service.providers.mail import connect
        connect.register()
    except Exception:  # noqa: BLE001 - without its Settings row, connected mail still works
        log.exception("the email row in Settings could not be added")
