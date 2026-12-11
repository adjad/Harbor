"""What the model reads about the calendar tools on Linux, where Harbor changes the
account itself and there is no Mac Calendar app. A Mac never calls install()."""
from __future__ import annotations

from service.providers.wording import say

_DESCRIPTIONS = {
    "add_calendar_event": (
        "Create a REAL event in the user's connected calendar (it appears on their other devices). Use "
        "this when the user wants an actual calendar event or meeting; add_reminder makes a reminder, not "
        "an event."),
    "get_upcoming": (
        "Read the user's upcoming calendar events, meetings, Canvas due dates and reminders from Harbor's "
        "local store, plus dated items Harbor's Brief found in email, texts and notes. Use for 'what's on "
        "my calendar/schedule', 'am I free', deadlines and what's coming up; for 'what should I do today' "
        "or planning the day use get_my_day_plan. Pass `account` for one linked calendar when several are "
        "linked."),
}
_NAMES = ("add_calendar_event", "update_event", "cancel_event", "get_upcoming", "get_past_events",
          "find_free_time", "plan_meeting", "commit_private_meeting")


def install():
    """Returns a function that puts the descriptions back (tests)."""
    from service.tools.registry import REGISTRY
    saved = {name: REGISTRY[name].description for name in _NAMES if name in REGISTRY}
    for name, text in saved.items():
        REGISTRY[name].description = _DESCRIPTIONS.get(name) or say(text)

    def undo() -> None:
        for name, text in saved.items():
            REGISTRY[name].description = text
    return undo
