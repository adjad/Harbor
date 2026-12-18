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
_DESCRIPTIONS["route_to_arrive"] = (
    "Work out when to leave by car to arrive by a deadline: the drive time with no traffic, less an optional "
    "buffer. It has no live traffic, and the answer says so. Needs a starting address: ask for it, never "
    "infer home or a city. Requires the destination's IANA timezone (for Paris, Europe/Paris).")
_DESCRIPTIONS["travel_time"] = (
    "How far and how long it takes to DRIVE from one place to another. NOTE: this is a free-flow estimate "
    "from speed limits; it does NOT account for live traffic, and the answer says so. Driving only; for "
    "walking or transit, say so.")
# The terse version, where the Mac's promises traffic (service/tools/short_descriptions.py).
_SHORT = {"route_to_arrive": "When to leave to arrive by a deadline (drive time without traffic); never invent an origin."}
_ORIGIN = "Exact starting address. Harbor doesn't know the current location."
_NAMES = ("route_to_arrive", "travel_time", "add_calendar_event", "update_event", "cancel_event", "get_upcoming", "get_past_events",
          "find_free_time", "plan_meeting", "commit_private_meeting")


def install():
    """Returns a function that puts the descriptions back (tests)."""
    from service.tools.registry import REGISTRY
    from service.tools.short_descriptions import SHORT
    terse = {name: SHORT.get(name) for name in _SHORT}
    origin = REGISTRY["route_to_arrive"].parameters["properties"]["origin"]
    mac_origin = origin["description"]
    saved = {name: REGISTRY[name].description for name in _NAMES if name in REGISTRY}
    for name, text in saved.items():
        REGISTRY[name].description = _DESCRIPTIONS.get(name) or say(text)
    SHORT.update(_SHORT)
    origin["description"] = _ORIGIN

    def undo() -> None:
        for name, text in saved.items():
            REGISTRY[name].description = text
        SHORT.update(terse)
        origin["description"] = mac_origin
    return undo
