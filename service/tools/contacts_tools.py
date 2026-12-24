"""Contacts writes, and birthdays/anniversaries.

Birthdays come from `imessage_tools.birthdays_raw()` — pushed by the SAME
ContactsReader.swift sync that already builds the phone/email -> name map
(see its `read()`), extended to also read `CNContactBirthdayKey`. Not a
second sync path: same cadence, same one-time Contacts permission grant.

`manage_contacts` writes via AppleScript (Contacts.app DOES have a working
scripting dictionary for creating/updating properties, unlike Podcasts/Books —
confirmed live; the earlier finding about Contacts being impractically SLOW
was specifically about ENUMERATING every contact one by one for a bulk read,
not about a single targeted create/update, which is fast).
"""
from __future__ import annotations

import datetime
import re
import subprocess

from service import hostplatform
from service.tools.imessage_tools import birthdays_raw
from service.tools.registry import not_done, register

# Contacts.app's AppleScript bridge is measurably slower than Mail/Messages/
# Notes' — even a single "make new person; save" timed out at the 20s this
# module started with, live on this machine. 45s is a real, measured budget,
# not a defensive guess.
_TIMEOUT = 45


def _osa(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["osascript", "-e", script], capture_output=True,
                          text=True, timeout=_TIMEOUT)


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def created_receipt(who: str, value: str = "") -> str:
    """What `create` reports. It makes the card and nothing else: its
    confirmation card (policy._contact_change) names only the new contact, so
    a number or address passed along is not written unseen. The receipt says
    so instead of implying it was saved, and names the action that saves it
    behind a card of its own."""
    extra = " ".join((value or "").split())
    if not extra:
        return f"Created contact {who}."
    kind, action = (("email address", "add_email") if "@" in extra else ("phone number", "add_phone"))
    return (f"Created contact {who}. The {kind} {extra} was NOT saved: create only makes the card. "
            f"Call manage_contacts again with action='{action}' to add it.")


def _run(coro):
    """Run a coroutine from a tool, which runs in a worker thread (or, in a test, on a loop)."""
    import asyncio
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _manage_contacts_linux(a: str, who: str, value: str):
    """manage_contacts on Linux: Harbor's own cards, and the writable places it is connected to
    (service/providers/contacts/write.py). Same refusals and receipts as the Mac."""
    from service.providers.contacts import write
    from service.providers.contacts.base import ContactsError
    from service.router.model_led import BuiltinCompletion
    if a == "create":
        try:
            _run(write.create(who, value))
        except ContactsError as exc:
            return f"(could not create contact: {exc})"
        return BuiltinCompletion(f"{created_receipt(who, value)} {write.HARBOR_ONLY}",
                                 tool_name="manage_contacts", completion_code=0)
    if a in ("add_phone", "add_email"):
        label = "phone" if a == "add_phone" else "email"
        if not value.strip():
            return not_done(f"(error: {a} needs `value`.)",
                            question=("What number should I add?" if a == "add_phone"
                                      else "What email address should I add?"))
        try:
            result = _run((write.add_phone if a == "add_phone" else write.add_email)(who, value))
        except ContactsError as exc:
            return f"(could not update {who}: {exc})"
        if not result.done:
            return not_done(result.message, question=result.question)
        text = f"Added {label} to {result.who}." + (f" {write.HARBOR_ONLY}" if result.harbor_only else "")
        return BuiltinCompletion(text, tool_name="manage_contacts", completion_code=0)
    return not_done(f"(error: unknown action {a!r}. Use create, add_phone, or add_email.)",
                    question="I can create a contact, or add a phone number or an email address to one. "
                             "Which would you like?")


def _birthday_in(year: int, month: int, day: int) -> datetime.date | None:
    """That birthday in `year`; Feb 29 is kept on Feb 28 in a year without one. None
    only for a day that never exists (13-01, 04-31)."""
    try:
        return datetime.date(year, month, day)
    except ValueError:
        if (month, day) == (2, 29):
            return datetime.date(year, 2, 28)
        return None


@register(
    "contact_dates",
    "List upcoming birthdays from Contacts, soonest first. Needs birth dates "
    "saved in Contacts.app (most saved dates have no year, so age isn't "
    "reported — only how many days away). Pass `period` (e.g. 'this month', "
    "'next month', 'this week', '2026-11') to cover a named calendar window.",
    {"type": "object",
     "properties": {
         "days": {"type": "integer", "description": "How many days ahead to look. Default 30."},
         "period": {"type": "string",
                    "description": "Optional time range in words ('this month', 'next month', 'this week', 'next week', 'YYYY-MM'). Overrides days."},
     }},
    category="assistant_read",
    aliases=["whose birthday is coming up", "any birthdays this month",
             "who has a birthday soon", "which of my contacts has a birthday this month"],
)
def contact_dates(days: int = 30, period: str = "") -> str:
    try:
        window = max(1, min(366, int(days)))
    except (TypeError, ValueError):
        window = 30
    table = birthdays_raw()
    if not table and hostplatform.IS_LINUX:
        return ("No birthdays found: either none are saved in your contacts, or Harbor "
                "hasn't read your contacts yet.")
    if not table:
        return ("No birthdays found — either none are saved in Contacts, or "
                "Contacts hasn't synced yet on this Mac.")

    today = datetime.date.today()
    period_str = (period or "").strip()
    if period_str:
        from service.tools.timeranges import BadPeriod, resolve_span
        now_dt = datetime.datetime(today.year, today.month, today.day)
        try:
            lo, hi, label = resolve_span(period_str, now=now_dt, forward=True)
        except BadPeriod as exc:
            return f"(error: {exc})"
        start_date = datetime.datetime.fromtimestamp(lo).date()
        end_date = datetime.datetime.fromtimestamp(hi).date()  # exclusive
        upcoming = []
        for key, names in table.items():
            m = re.fullmatch(r"(\d{2})-(\d{2})", key)
            if not m:
                continue
            month, day = int(m.group(1)), int(m.group(2))
            for yr in range(start_date.year, end_date.year + 1):
                candidate = _birthday_in(yr, month, day)
                if candidate is not None and start_date <= candidate < end_date:
                    upcoming.append(((candidate - today).days, candidate, names))
        if not upcoming:
            return f"No birthdays in {label}."
        upcoming.sort(key=lambda t: t[1])
        lines = []
        for delta, when, names in upcoming:
            when_str = ("today" if delta == 0 else "tomorrow" if delta == 1
                       else when.strftime("%A, %B %-d"))
            lines.append(f"  {', '.join(names)} — {when_str}")
        return f"Birthdays ({label}):\n" + "\n".join(lines)

    upcoming = []
    for key, names in table.items():
        m = re.fullmatch(r"(\d{2})-(\d{2})", key)
        if not m:
            continue
        month, day = int(m.group(1)), int(m.group(2))
        this_year = _birthday_in(today.year, month, day)
        if this_year is None:
            continue  # not a real calendar day
        target = this_year if this_year >= today else _birthday_in(today.year + 1, month, day)
        delta = (target - today).days
        if delta <= window:
            upcoming.append((delta, target, names))
    if not upcoming:
        return f"No birthdays in the next {window} days."
    upcoming.sort(key=lambda t: t[0])
    lines = []
    for delta, when, names in upcoming:
        when_str = ("today" if delta == 0 else "tomorrow" if delta == 1
                   else when.strftime("%A, %B %-d"))
        lines.append(f"  {', '.join(names)} — {when_str}")
    return f"Upcoming birthdays (next {window} days):\n" + "\n".join(lines)


@register(
    "manage_contacts",
    "Create a new contact, or add a phone/email to an existing one. Contacts "
    "writes are simple, single-target operations here — for anything more "
    "elaborate (merging duplicates, editing addresses), open Contacts.app "
    "directly.",
    {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["create", "add_phone", "add_email"]},
            "name": {"type": "string", "description": "Contact's full name."},
            "value": {"type": "string",
                      "description": "Phone number or email address, for add_phone/add_email."},
        },
        "required": ["action", "name"],
    },
    category="messages_write",
    aliases=["add a new contact for John", "save this number as a new contact",
             "save this number to Dan's contact card"],
)
def manage_contacts(action: str, name: str, value: str = "") -> str:
    from service.router.model_led import BuiltinCompletion
    a = (action or "").strip().lower()
    who = (name or "").strip()
    # Every not_done below returns before anything is written to Contacts, so
    # it is proof nothing changed and the chat stays free for the correction.
    # A failed or unreadable osascript run is not: it stays a plain string.
    if not who:
        return not_done("(error: manage_contacts needs a `name`.)",
                        question="What's the contact's name?")

    if hostplatform.IS_LINUX:
        return _manage_contacts_linux(a, who, value)

    if a == "create":
        parts = who.split(None, 1)
        given, family = parts[0], (parts[1] if len(parts) > 1 else "")
        script = (f'tell application "Contacts"\n'
                  f'  set p to make new person with properties '
                  f'{{first name:"{_esc(given)}", last name:"{_esc(family)}"}}\n'
                  f'  save\n'
                  f'end tell')
        p = _osa(script)
        if p.returncode != 0:
            return f"(could not create contact: {(p.stderr or '').strip()})"
        return BuiltinCompletion(created_receipt(who, value), tool_name="manage_contacts",
                                 completion_code=p.returncode)

    if a in ("add_phone", "add_email"):
        prop = "phones" if a == "add_phone" else "emails"
        label = "phone" if a == "add_phone" else "email"
        if not value.strip():
            return not_done(f"(error: {a} needs `value`.)",
                            question=("What number should I add?" if a == "add_phone"
                                      else "What email address should I add?"))
        # The exact name first: "Sam Lee" is inside "Sam Leeds", so the name
        # picked from the "which one?" list would only ever match both again.
        script = (
            f'tell application "Contacts"\n'
            f'  set hits to (every person whose name is "{_esc(who)}")\n'
            f'  if (count of hits) is 0 then set hits to (every person whose name contains "{_esc(who)}")\n'
            f'  if (count of hits) is 0 then return "NONE"\n'
            f'  if (count of hits) > 1 then\n'
            f'    set out to ""\n'
            f'    repeat with p in hits\n      set out to out & (name of p) & "\\n"\n'
            f'    end repeat\n    return "MANY:" & out\n'
            f'  end if\n'
            f'  set target to item 1 of hits\n'
            f'  tell target to make new {label} at end of {prop} '
            f'with properties {{value:"{_esc(value.strip())}"}}\n'
            f'  save\n  return "OK:" & (name of target)\n'
            f'end tell')
        p = _osa(script)
        if p.returncode != 0:
            return f"(could not update {who}: {(p.stderr or '').strip()})"
        out = p.stdout.strip()
        # NONE and MANY: the script returned before its `make new`.
        if out == "NONE":
            return not_done(f"No contact matches {who!r}. Use action='create' to add one.",
                            question=f"I couldn't find a contact matching “{who}”, so nothing was added. "
                                     "Should I create a new one?")
        if out.startswith("MANY:"):
            names = [n for n in out[5:].splitlines() if n.strip()]
            listed = "\n".join(f"  - {n}" for n in names[:8])
            return not_done(f"Several contacts match {who!r} — which one?\n{listed}",
                            question=f"Several contacts match “{who}”, so nothing was added. Which one?\n{listed}")
        text = f"Added {label} to {out[3:] if out.startswith('OK:') else who}."
        return (BuiltinCompletion(text, tool_name="manage_contacts", completion_code=p.returncode)
                if out.startswith("OK:") and out[3:].strip() else text)

    return not_done(f"(error: unknown action {a!r}. Use create, add_phone, or add_email.)",
                    question="I can create a contact, or add a phone number or an email address to one. "
                             "Which would you like?")
