"""Which sources a tool couldn't read because macOS hasn't allowed them yet.

Ask shows the same fix button under its reply that the Brief and Day show
("Allow in Harbor…", "Open Calendar settings ↗"). The button must not depend on
the model repeating a phrase, so a tool that stops for lack of access calls
``need(source, kind)`` and the agent loop attaches what was noted to that
call's ``tool_result`` event as ``needs_access``. The kinds are the Brief's own
(today.source_access's ``blocked``, the readers' ``reason_kind``), so the app
maps them with the code that already drives those buttons.

Every path that answers Ask collects this way: ``run_agent`` for the whole
turn (``start``/``drain``/``finish``), and the deterministic read, workflow and task
executors per call (``noting``/``payload``). Inert anywhere else: the scheduler
and the Brief read the same sources and have no reply to attach a button to.
"""
from __future__ import annotations

import contextlib
import contextvars

# What the app has a fix for (SourceAccess.fix(for:) and Permissions.askFix).
FIXABLE = frozenset({"calendar_access", "reminders_access", "contacts_access", "full_disk_access",
                     "mail_automation", "mail_closed", "notes_closed", "mail_not_configured",
                     "no_accounts"})

_PANE = "System Settings > Privacy & Security > "
_IN_HARBOR = "Harbor's Settings > Privacy > Mac permissions > Review"

# The exact place that fixes each kind, in a sentence the model can pass on.
def _mac_how() -> dict[str, str]:
    from service import hostplatform
    if hostplatform.uses_files_and_folders():
        fda_place = hostplatform.files_access_path(">")
        fda_fix = f"Grant Harbor folder access in {fda_place}."
        mail_closed = f"Open Mail, or grant Harbor folder access in {fda_place}."
        notes_closed = f"Open Notes, or grant Harbor folder access in {fda_place}."
    else:
        fda_fix = f"Turn Harbor on in {_PANE}Full Disk Access."
        mail_closed = f"Open Mail, or turn Harbor on in {_PANE}Full Disk Access."
        notes_closed = f"Open Notes, or turn Harbor on in {_PANE}Full Disk Access."
    return {
        "calendar_access": f"Click Allow next to Calendar in {_IN_HARBOR}, or turn Harbor on in {_PANE}Calendars.",
        "reminders_access": f"Click Allow next to Reminders in {_IN_HARBOR}, or turn Harbor on in {_PANE}Reminders.",
        "contacts_access": f"Click Allow next to Contacts in {_IN_HARBOR}, or turn Harbor on in {_PANE}Contacts.",
        "full_disk_access": fda_fix,
        "mail_closed": mail_closed,
        "notes_closed": notes_closed,
        "mail_automation": f"Click Allow next to Mail & Notes in {_IN_HARBOR}, or turn on Mail for Harbor in {_PANE}Automation.",
        "mail_not_configured": "Add an account in System Settings > Internet Accounts.",
        "no_accounts": "Add an account in System Settings > Internet Accounts.",
    }


_HOW = {
    "calendar_access": f"Click Allow next to Calendar in {_IN_HARBOR}, or turn Harbor on in {_PANE}Calendars.",
    "reminders_access": f"Click Allow next to Reminders in {_IN_HARBOR}, or turn Harbor on in {_PANE}Reminders.",
    "contacts_access": f"Click Allow next to Contacts in {_IN_HARBOR}, or turn Harbor on in {_PANE}Contacts.",
    "full_disk_access": f"Turn Harbor on in {_PANE}Full Disk Access.",
    "mail_closed": f"Open Mail, or turn Harbor on in {_PANE}Full Disk Access.",
    "notes_closed": f"Open Notes, or turn Harbor on in {_PANE}Full Disk Access.",
    "mail_automation": f"Click Allow next to Mail & Notes in {_IN_HARBOR}, or turn on Mail for Harbor in {_PANE}Automation.",
    "mail_not_configured": "Add an account in System Settings > Internet Accounts.",
    "no_accounts": "Add an account in System Settings > Internet Accounts.",
}

# The only ones used on Linux, where Harbor reads the accounts itself (service/providers): the
# Mac's name places Linux doesn't have. An account that is only offline isn't here: there is
# nothing to press.
_LINUX_HOW = {
    "calendar_not_connected": "Connect a calendar in Harbor's Settings.",
    "oauth_expired": "Reconnect Google in Harbor's Settings.",
    "calendar_scope_missing": "Reconnect Google in Harbor's Settings and allow it to see your calendar.",
    "caldav_auth_failed": "Connect the calendar account again in Harbor's Settings.",
    "keyring_locked": "Unlock your keyring in Harbor's Settings.",
    "eds_unavailable": "Harbor's Settings show what this computer's calendars need.",
    "notes_folder_not_set": "Choose a notes folder in Harbor's Settings.",
    "notes_folder_unreadable": "Check that your notes folder still exists, or choose it again in Harbor's Settings.",
    "mail_not_configured": "Connect an email account in Harbor's Settings, under Accounts.",
}

_noted: contextvars.ContextVar[list[dict] | None] = contextvars.ContextVar("_access_needed", default=None)


def start() -> tuple[list[dict], contextvars.Token]:
    """Begin collecting for one agent turn. Tools run in tasks copied from this
    context share the same list, so a note from any of them is seen. Returns
    the list and the token ``finish`` takes when the turn ends."""
    collected: list[dict] = []
    return collected, _noted.set(collected)


def finish(token: contextvars.Token) -> None:
    """End the turn ``start`` began: the collector before it (or none) is back."""
    _noted.reset(token)


def need(source: str, kind: str) -> str:
    """Note that ``source`` couldn't be read for lack of access and return the
    sentence naming where to fix it. A kind the app has no fix for (a read that
    failed for another reason, or no kind at all) notes nothing and returns "",
    so a passing failure never offers a permission button."""
    from service import hostplatform
    how = _LINUX_HOW if hostplatform.IS_LINUX else _mac_how()
    if kind not in how:
        return ""
    collected = _noted.get()
    if collected is not None and not any(n["source"] == source and n["kind"] == kind for n in collected):
        collected.append({"source": source, "kind": kind})
    return how[kind]


def drain(collected: list[dict]) -> list[dict]:
    """What was noted since the last drain, for the next tool_result event."""
    out = list(collected)
    collected.clear()
    return out


@contextlib.contextmanager
def noting():
    """Collect for exactly one tool call, so its note can't ride on another
    call's result. The outer collector (if any) is restored afterwards."""
    collected: list[dict] = []
    token = _noted.set(collected)
    try:
        yield collected
    finally:
        _noted.reset(token)


def payload(collected: list[dict]) -> dict:
    """The ``needs_access`` field for a tool_result event, or nothing."""
    return {"needs_access": list(collected)} if collected else {}


def merged(event: dict, collected: list[dict]) -> dict:
    """``event`` with ``collected`` added to any ``needs_access`` it carries."""
    if not collected:
        return event
    have = list(event.get("needs_access") or [])
    have += [n for n in drain(collected) if n not in have]
    return {**event, "needs_access": have}
