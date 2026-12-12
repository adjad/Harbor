"""What the reminder tools gain on Linux, where Harbor keeps the reminders itself: they
repeat, and one time of a repeating reminder can be moved without moving the rest.

The tools stay the ones in service/tools/assistant_tools.py. install() puts a thin layer
in front of two of them and gives the model their Linux descriptions; a Mac never calls it.
"""
from __future__ import annotations

import asyncio
import copy
import functools
import time
from datetime import datetime

from service.providers.tasks import feed, repeats
from service.providers.tasks.store import StoreError, due, reminders, source_id
from service.providers.wording import say
from service.tools.registry import REGISTRY, not_done

_REPEAT = ("How often it repeats, only when the user says so: daily, weekdays, weekly, monthly, yearly, "
           "'every 2 weeks', 'every Monday and Thursday'.")
_ADD = ("Create a reminder. Harbor notifies the user on this computer at that time. Use when the user "
        "asks to be reminded of something or to track a deadline. Not a ringing timer or alarm "
        "(set_timer), a calendar appointment (add_calendar_event), a note (create_note) or a saved fact "
        "(remember). Use all_day=true with a YYYY-MM-DD date for an explicitly all-day reminder; it has no "
        "timed alert. A part of the day is a time (morning 09:00).")
_UPDATE = (" For a repeating reminder, when_iso moves every later time too; set this_time_only=true to move "
           "just the next one. repeat='never' stops it repeating.")
_SEARCH = ("The user's to-dos, tasks and reminders, open and overdue, from Harbor and Google Tasks; calendar "
           "events are excluded. An empty query lists all; a query matches title words or a date, and "
           "'urgent' lists what is overdue or due soon. Only to list or look up: update_reminder, "
           "complete_reminder and clear_reminders find the reminder themselves.")
_CANNOT_REPEAT = ("I can repeat a reminder every few hours, days, weeks, months or years, or on certain "
                  "weekdays. How often should it repeat?")


def _find(title: str, expected_id: str = "") -> list[dict]:
    """Open reminders the title names: an exact title before a partial one; with no title,
    the one made last."""
    rows = reminders.open()
    if not title.strip():
        return [max(rows, key=lambda row: row.get("created_ts") or 0)] if rows and not expected_id else []
    wanted = " ".join(title.split()).casefold()
    named = [(" ".join(row["title"].split()).casefold(), row) for row in rows]
    return ([row for name, row in named if name == wanted]
            or [row for name, row in named if wanted in name])


def _at(title: str, when: float | None, day: str | None) -> dict | None:
    """The reminder just written, by its title and time."""
    found = [row for row in reminders.open() if row["title"] == title and (
        row.get("due_date") == day if day else
        when is not None and not row.get("due_date") and due(row) is not None
        and int(due(row) // 60) == int(when // 60))]
    return max(found, key=lambda row: row.get("updated_ts") or 0) if found else None


async def _repeat(row: dict, rule: str) -> str:
    """Set it and say so, or say that only this part failed."""
    try:
        changed = await asyncio.to_thread(reminders.set_repeat, source_id(row), rule)
    except (StoreError, ValueError):
        changed = None
    if changed is None:
        return " Harbor couldn't set how it repeats, so it will remind you once."
    feed.refresh_soon()
    return f" It repeats {repeats.describe(changed['repeat'])}." if rule else " It no longer repeats."


def _several(title: str, rows: list[dict]) -> str:
    listed = "; ".join(f"{row['title']} ({_when(row)})" for row in rows[:5])
    return not_done(f"Several reminders match “{title}”: {listed}. Which one?")


def _when(row: dict) -> str:
    when = due(row)
    if when is None:
        return "no due date"
    return datetime.fromtimestamp(when).strftime("%a %b %-d" if row.get("due_date") else "%a %b %-d at %-I:%M %p")


def _with_repeat(add):
    @functools.wraps(add)
    async def add_reminder(title: str, when_iso: str, kind: str = "reminder", all_day: bool = False,
                           task_list: str = "", notes: str = "", repeat: str = "") -> str:
        rule = repeats.parse(repeat)
        if rule is None:
            return not_done(f"(error: {repeat!r} is not a way a reminder can repeat; nothing was added.)",
                            question=_CANNOT_REPEAT)
        if rule and isinstance(task_list, str) and task_list.strip():
            return not_done("(error: a Google task can't be made to repeat from here; nothing was added.)",
                            question="Google Tasks can't repeat from here. Should I make it a Harbor reminder?")
        result = await add(title, when_iso, kind, all_day, task_list, notes)
        if not rule or not str(result).startswith("Reminder set:"):
            return result
        when = None if all_day else datetime.fromisoformat(when_iso).timestamp()
        row = await asyncio.to_thread(_at, title.strip(), when, when_iso if all_day else None)
        return result + (await _repeat(row, rule) if row else
                         " Harbor couldn't set how it repeats, so it will remind you once.")
    return add_reminder


def _once(row: dict, when_iso: str, day: str) -> float | str:
    """The new time for one occurrence, or why not."""
    if row.get("due_date"):
        return not_done("(error: an all-day reminder has no time to move for one day; nothing was changed.)")
    try:
        if when_iso:
            target = datetime.fromisoformat(when_iso)
        else:
            from datetime import timedelta
            at = datetime.fromtimestamp(due(row))
            today = datetime.now() + timedelta(days=1 if day == "tomorrow" else 0)
            target = at.replace(year=today.year, month=today.month, day=today.day)
        when = target.timestamp()
    except (ValueError, OverflowError, OSError):
        return not_done(f"(error: bad when_iso {when_iso!r} — use e.g. 2026-08-27T09:00)")
    if when < time.time() - 60:
        return not_done("(error: that time has passed; the reminder was not changed.)")
    return when


def _with_repeat_change(update):
    @functools.wraps(update)
    async def update_reminder(title: str = "", when_iso: str = "", day: str = "", new_title: str = "",
                              expected_id: str = "", notes: str = "", repeat: str = "",
                              this_time_only: bool = False) -> str:
        said = isinstance(repeat, str) and bool(repeat.strip())
        rule = repeats.parse(repeat) if said else ""
        if rule is None:
            return not_done(f"(error: {repeat!r} is not a way a reminder can repeat; nothing was changed.)",
                            question=_CANNOT_REPEAT)
        moves = bool(when_iso) or day in {"today", "tomorrow"}
        if not said and not (this_time_only is True and moves):
            return await update(title, when_iso, day, new_title, expected_id, notes)
        try:
            found = await asyncio.to_thread(_find, title, expected_id)
        except StoreError as exc:
            return not_done(f"(error: {exc} Nothing was changed.)")
        if len(found) > 1:
            return _several(title, found)
        if not found:
            # Not one Harbor keeps (a Google task, an older record): the ordinary tool answers.
            if moves or new_title.strip():
                return await update(title, when_iso, day, new_title, expected_id, notes)
            return f"Nothing active matches reminder {title!r}."
        row, notice = found[0], ""
        if this_time_only is True and moves and row.get("repeat") and not new_title.strip() and not said:
            when = _once(row, when_iso, day)
            if isinstance(when, str):
                return when
            try:
                changed = await asyncio.to_thread(reminders.snooze, source_id(row), when)
            except StoreError as exc:
                return not_done(f"(error: {exc} Nothing was changed.)")
            if changed is None:
                return not_done("(error: the reminder changed before it could be updated; nothing was changed.)")
            feed.refresh_soon()
            return (f"Reminder updated: “{row['title']}” — {_when(changed)}, this time only. "
                    f"It still repeats {repeats.describe(row['repeat'])}.")
        if moves or new_title.strip():
            result = await update(title, when_iso, day, new_title, expected_id, notes)
            if not said or not str(result).startswith("Reminder updated:"):
                return result
            notice = result
        fresh = await asyncio.to_thread(reminders.get, source_id(row))
        if fresh is None:
            return notice or "(error: the reminder changed before it could be updated.)"
        if rule and due(fresh) is None:
            return not_done(f"“{fresh['title']}” has no due time to repeat from.",
                            question=f"When should “{fresh['title']}” first be due?")
        return (notice or f"Reminder updated: “{fresh['title']}”.") + await _repeat(fresh, rule)
    return update_reminder


def install():
    """Returns a function that puts the tools back (tests)."""
    saved = {}

    def change(name: str, description=None, func=None, properties=None) -> None:
        tool = REGISTRY[name]
        saved[name] = (tool.description, tool.parameters, tool.func)
        tool.parameters = copy.deepcopy(tool.parameters)
        tool.description = description or say(tool.description)
        for prop in tool.parameters.get("properties", {}).values():
            if isinstance(prop.get("description"), str):
                prop["description"] = say(prop["description"])
        tool.parameters.setdefault("properties", {}).update(properties or {})
        if func is not None:
            tool.func = func(tool.func)

    change("add_reminder", _ADD, _with_repeat, {"repeat": {"type": "string", "description": _REPEAT}})
    change("update_reminder", say(REGISTRY["update_reminder"].description) + _UPDATE, _with_repeat_change, {
        "repeat": {"type": "string", "description": _REPEAT + " 'never' stops it."},
        "this_time_only": {"type": "boolean", "description": "Move only the next time of a repeating reminder."}})
    change("search_reminders", _SEARCH)
    for name in ("complete_reminder", "clear_reminders", "clear_past_reminders"):
        change(name)

    def undo() -> None:
        for name, (description, parameters, func) in saved.items():
            tool = REGISTRY[name]
            tool.description, tool.parameters, tool.func = description, parameters, func
    return undo
