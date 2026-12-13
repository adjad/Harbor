"""Mail on Linux: the mail tools' state, and the parts that start with the service.

Harbor reads and sends mail itself here (service/providers/mail), from the accounts
connected in Settings: Google, or any address over IMAP and SMTP.
"""
from __future__ import annotations

import logging
import threading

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

# Each executor kind -> the tool whose answer says whether it could work now (its can_run).
RUNS_AS = {"send_email": "send_email", "prepare_email_reply": "reply_to_email", "reply_to_email": "reply_to_email",
           "forward_email": "forward_email", "archive_email": "email_triage", "mark_email_read": "email_triage",
           "flag_email": "email_triage"}
# What tools() last found: tool -> whether an account could do it now. executors.ready() reads
# it on the event loop, so a check opens no store, file or network itself. Empty until tools()
# has answered, and after it failed: "not now".
_could: dict[str, bool] = {}
_known = threading.Lock()
_turns = [0, 0]                 # tools() calls begun, and the newest whose answer is kept


def _accounts() -> list:
    from service.providers.mail import accounts
    return list(accounts.everyone().values())


def _none() -> str:
    """Why there is no account to use: the only ones may be there, but locked away."""
    from service.providers.mail import reader
    return next(iter(reader.locked().values()), _CONNECT)


def _check(tool: str):
    def can_run() -> bool:
        return _could.get(tool) is True
    can_run.__name__ = f"can_run_{tool}"
    return can_run


# One function per kind, made once: registering again with the same check is allowed.
CHECKS = {kind: _check(tool) for kind, tool in RUNS_AS.items()}


def _keep(turn: int, could: dict[str, bool]) -> None:
    """Keep this tools() answer for the checks, unless a later call's answer is already kept."""
    global _could
    with _known:
        if turn > _turns[1]:
            _turns[1] = turn
            _could = could


def tools() -> dict[str, str]:
    with _known:
        _turns[0] += 1
        turn = _turns[0]
    try:
        answer = _answer()
    except BaseException:
        _keep(turn, {})           # it couldn't tell, so nothing could run
        raise
    _keep(turn, {tool: not answer[tool] for tool in set(RUNS_AS.values())})
    return answer


def _answer() -> dict[str, str]:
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


def routers() -> list:
    """Settings' mail routes: a pasted Google sign-in address, and each account's other addresses."""
    from service.providers.mail.routes import router
    return [router]


def start(app) -> None:
    from service.linux import capabilities
    from service.providers.mail import draft, executor, reader, wording
    wording.apply()
    executor.register(CHECKS)
    if "messages" in capabilities.features():
        capabilities.changed("messages")        # its scheduled sends can go by email from now on
    capabilities.background(reader.run(), "mail sync")
    capabilities.background(draft.offer(), "email drafts")
    try:
        from service.providers.mail import connect
        connect.register()
    except Exception:  # noqa: BLE001 - without its Settings row, connected mail still works
        log.exception("the email row in Settings could not be added")
