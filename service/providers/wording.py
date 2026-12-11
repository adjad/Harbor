"""The calendar and reminder tools' fixed wording, for a computer without Apple's apps.

say() is given only Harbor's own sentences, never a title, a name or anything a person or
a server wrote, so it can't change what somebody's reminder says."""
from __future__ import annotations

from service import hostplatform

_LINUX = (
    (" [Harbor-only; Apple status unverified]", ""),
    ("Harbor/Reminders.app", "Harbor"),
    ("Harbor/Apple reminder", "reminder"),
    ("in Apple Reminders and Harbor", "in Reminders"),
    ("a Harbor or Apple reminder", "a Harbor reminder"),
    ("an Apple Reminders to-do", "a to-do"),
    ("no Calendar or Apple Reminders copy", "no other copy"),
    ("Apple Reminders'", "Reminders'"),
    ("Apple Reminders", "Reminders"),
    ("Apple reminder", "reminder"),
    ("no matching current Apple Reminders item", "no matching current reminder"),
    ("confirmed Apple copy", "confirmed copy"),
    ("older Apple mirrors", "older copies"),
    ("Apple copy", "copy"),
    ("user's macOS Calendar", "user's calendar"),
    ("from this Mac", "from here"),
    ("this Mac's", "this computer's"),
    ("this Mac", "this computer"),
    ("Move it in Calendar", "Move it in your calendar app"),
    ("Cancel it in Calendar", "Cancel it in your calendar app"),
    ("move it in Calendar", "move it in your calendar app"),
    ("cancel it in Calendar", "cancel it in your calendar app"),
    ("decline it in Calendar", "decline it in your calendar app"),
    ("propose a new time in Calendar", "propose a new time in your calendar app"),
    ("Calendar doesn't say who", "The calendar doesn't say who"),
    ("your synced Calendar", "your synced calendar"),
)


def say(text: str) -> str:
    if hostplatform.IS_LINUX:
        for mac, linux in _LINUX:
            text = text.replace(mac, linux)
    return text
