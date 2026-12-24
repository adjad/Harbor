"""Agent tools over the assistant commitments store.

These make schedule questions ("what's on my calendar today?", "what's due this
week?") answerable from the local store in milliseconds — instead of the agent
improvising AppleScript against Calendar.app, which is slow, permission-fragile
(the exact failure the user hit), and unaware of manual reminders. The store is
fed by the app's CalendarReader (EventKit) plus manual additions.
"""
from __future__ import annotations

from service.assistant.verified_reminders import expected_date_fields

import math
import re
import contextlib
import contextvars
import time
from datetime import date, datetime, timedelta, timezone

from service import calendar_names, hostplatform
from service.assistant.store import assistant_store
from service.providers.wording import say as _say
from service.tools.registry import EVENT_UPDATE_UNAVAILABLE, not_done, register
from service.tools.timeranges import WHEN_ARG

_KIND_LABEL = {"exam": "EXAM", "assignment": "due", "meeting": "meeting",
               "event": "event", "reminder": "reminder"}


def _access_fixes(unavailable: list[dict]) -> str:
    """Where to allow each unreadable source, named exactly, as sentences that
    end in a space. Each one is also noted for the Ask reply's fix button
    (access_needed), so the button never depends on the model's wording. A
    source that failed for another reason gets the general pointer."""
    from service.tools import access_needed
    fixes = [access_needed.need(row["id"], row.get("reason_kind") or "") for row in unavailable]
    named = list(dict.fromkeys(fix for fix in fixes if fix))
    if len(named) < len(fixes):
        named.append("Check its access in Settings.")
    return " ".join(named) + " " if named else ""


def _calendar_local_start(when_iso: str) -> tuple[datetime, datetime]:
    """Validate a proposed local wall time against what EventKit will show."""
    from service.tasks.temporal import normalize_iso_datetime, unambiguous_local_time
    start = datetime.fromisoformat(normalize_iso_datetime(when_iso))
    if start.second or start.microsecond:
        raise ValueError("sub-minute Calendar start is not shown in approval")
    if not unambiguous_local_time(start):
        raise ValueError("invalid or ambiguous local time")
    native_local = datetime.fromtimestamp(start.timestamp(), tz=timezone.utc).astimezone()
    if not unambiguous_local_time(native_local.replace(tzinfo=None)):
        raise ValueError("ambiguous local Calendar wall time")
    if start.tzinfo and (start.replace(tzinfo=None) != native_local.replace(tzinfo=None)
                         or start.utcoffset() != native_local.utcoffset()):
        raise ValueError("offset does not match local Calendar time")
    return start, native_local


def calendar_time_problem(when_iso: str) -> str | None:
    try:
        _calendar_local_start(when_iso)
    except (TypeError, ValueError, OverflowError, OSError):
        return _say("(error: Calendar start time is invalid, ambiguous, has hidden seconds, "
                    "or has an offset that does not match this Mac's local time; nothing changed.)")
    return None


def bind_calendar_local_start(when_iso: str) -> str:
    """Keep an approved wall time tied to this Mac's current UTC offset.

    The offset-bearing value fails validation if the Mac's zone changes while
    an approval card is open, instead of silently saving a different instant.
    """
    _, local_start = _calendar_local_start(when_iso)
    return local_start.isoformat()


def calendar_interval_label(when_iso: str, duration_min: int) -> str:
    """Show both endpoints as the native Calendar will display them."""
    try:
        start, local_start = _calendar_local_start(when_iso)
    except (TypeError, ValueError, OverflowError, OSError):
        return f"invalid or ambiguous local time, offset, or hidden seconds: {when_iso}"
    try:
        minutes = int(duration_min)
        local_end = datetime.fromtimestamp(start.timestamp() + minutes * 60,
                                           tz=timezone.utc).astimezone()
    except (TypeError, ValueError, OverflowError, OSError):
        return f"invalid Calendar duration: {duration_min} min"
    return (f"{local_start:%a %b %-d, %Y %-I:%M %p %Z%z} to "
            f"{local_end:%a %b %-d, %Y %-I:%M %p %Z%z} ({minutes} min)")


def _day_tag(event_day: date, today: date) -> str:
    """Absolute-safe day label the model can echo verbatim without doing any
    date arithmetic of its own — the whole point is that a small model (the summarizer)
    kept miscomputing which item was 'today'. Anchors every row explicitly."""
    delta = (event_day - today).days
    if delta == 0:
        return "TODAY"
    if delta == 1:
        return "TOMORROW"
    if 2 <= delta <= 6:
        return event_day.strftime("%A")          # e.g. "Monday"
    return event_day.strftime("%a %b %-d")        # far out — full date


def _local_day_bounds(now: float) -> tuple[float, float]:
    """Return the current local calendar day as a half-open epoch interval."""
    today = datetime.fromtimestamp(now).date()
    start = datetime.combine(today, datetime.min.time()).timestamp()
    end = datetime.combine(today + timedelta(days=1), datetime.min.time()).timestamp()
    return start, end


def _fmt(c: dict, now: float, *, show_account: bool = False,
         day_start: float | None = None) -> str:
    when = datetime.fromtimestamp(c["when_ts"])
    today = datetime.fromtimestamp(now).date()
    started_before_day = day_start is not None and c["when_ts"] < day_start
    tag, absolute = _day_tag(when.date(), today), when.strftime('%a %b %-d')
    if started_before_day:
        tag = f"TODAY (started {when.strftime('%a %b %-d')})"
    # A week or more out `_day_tag` already IS the absolute date, and printing
    # it twice ("Thu Sep 17 (Thu Sep 17)") is what a delivered schedule read as
    # repeated events.
    day = tag if started_before_day else (
        absolute if tag == absolute else f"{tag} ({absolute})")
    clock = ("all day" if c.get("all_day") else
             f"started {when.strftime('%a %-I:%M %p')}" if started_before_day else
             when.strftime("%-I:%M %p"))
    delta = c["when_ts"] - now
    if started_before_day:
        rel = "continued into today"
    elif c.get("all_day"):
        rel = ""
    elif delta < -300:
        rel = "earlier today"
    elif delta < 300:
        rel = "now"
    elif delta < 3600:
        rel = f"in {int(delta // 60)} min"
    elif delta < 86400:
        rel = f"in {delta / 3600:.1f} h"
    else:
        rel = f"in {int(delta // 86400)} d"
    # `organizer` is a real person (never the user themselves — see
    # CalendarReader.swift) so it's shown as "with <person>". `context` is
    # just the calendar's name (e.g. "Work", or often the user's own name for
    # a personal calendar) — showing it the same way used to read as "meeting
    # with yourself". Only fall back to it when there's no real organizer.
    who = f" with {c['organizer']}" if c.get("organizer") else \
          (f" [{c['context']}]" if c.get("context") else "")
    loc = f" @ {c['location']}" if c.get("location") else ""
    label = _KIND_LABEL.get(c["kind"], c["kind"])
    # `account` (which linked Calendar account this came from — e.g. "iCloud"
    # vs a work Google calendar) is only worth showing when more than one is
    # actually in play; with a single account it'd just be noise on every row.
    acct = f" ({c['account']})" if show_account and c.get("account") else ""
    relative = f" ({rel})" if rel else ""
    return f"- {day} {clock}{relative} {label}: {c['title']}{who}{loc}{acct}"


def _rel_past(delta_s: float) -> str:
    delta_s = abs(delta_s)
    if delta_s < 3600:
        return f"{int(delta_s // 60)} min ago"
    if delta_s < 86400:
        return f"{delta_s / 3600:.1f} h ago"
    return f"{int(delta_s // 86400)} d ago"


def _fmt_past(c: dict, now: float, *, show_account: bool = False) -> str:
    when = datetime.fromtimestamp(c["when_ts"])
    clock = "all day" if c.get("all_day") else when.strftime("%-I:%M %p")
    who = f" with {c['organizer']}" if c.get("organizer") else \
          (f" [{c['context']}]" if c.get("context") else "")
    loc = f" @ {c['location']}" if c.get("location") else ""
    label = _KIND_LABEL.get(c["kind"], c["kind"])
    acct = f" ({c['account']})" if show_account and c.get("account") else ""
    rel = _rel_past(c["when_ts"] - now)
    return (f"- {when.strftime('%a %b %-d, %Y')} {clock} ({rel}) {label}: "
            f"{c['title']}{who}{loc}{acct}")


def _filter_account(items: list[dict], account: str | None) -> list[dict]:
    if not account:
        return items
    q = account.lower()
    return [c for c in items if q in (c.get("account") or "").lower()]


_HOLIDAY_CALENDAR_RE = calendar_names.HOLIDAYS


def _is_holiday_calendar_item(item: dict) -> bool:
    """True only for events supplied by a calendar explicitly named Holidays.

    Filtering by the calendar name, rather than by event titles such as
    "Christmas" or "Labor Day", keeps similarly named personal events intact.
    The macOS subscribed calendar in the reported trace is named
    ``US Holidays`` and stores that name in ``context``.
    """
    if item.get("source") != "calendar":
        return False
    source_id = str(item.get("source_id") or "")
    if source_id.startswith("gcal:"):
        # A Google row is read-only to Harbor whatever its calendar, so only
        # Google's own holiday calendars count, never a name (dev8 delta review).
        from service.google_calendar_source import HOLIDAY_MARK
        return source_id.split(":", 2)[-1].startswith(HOLIDAY_MARK)
    calendar_names = (item.get("context"), item.get("calendar"),
                      item.get("calendar_name"))
    return any(_HOLIDAY_CALENDAR_RE.search(str(name or ""))
               for name in calendar_names)


# The Mac's built-in Birthdays calendar (Contacts' birthdays), by its plural name in
# the languages it most often appears in. A singular "Birthday party" calendar is
# not it.
_BIRTHDAY_CALENDAR_RE = calendar_names.BIRTHDAYS


def _is_birthday_calendar_item(item: dict) -> bool:
    """True only for an EventKit event from a calendar named Birthdays. A Google row
    never counts by its calendar's name, as for holidays above: every one is read-only
    to Harbor, so a user's own Google calendar of that name can't be told apart."""
    if item.get("source") != "calendar":
        return False
    from service.google_calendar_source import PREFIX
    if str(item.get("source_id") or "").startswith(PREFIX):
        return False
    return any(_BIRTHDAY_CALENDAR_RE.search(str(item.get(key) or ""))
               for key in ("context", "calendar", "calendar_name"))


def _without_holiday_calendars(items: list[dict], *, include_holidays: bool) -> list[dict]:
    if include_holidays:
        return items
    return [item for item in items if not _is_holiday_calendar_item(item)]


def _schedule_sources(item: dict) -> set[str]:
    """All sources represented by a (possibly already-collapsed) row."""
    return {item.get("source", "")} | set(item.get("duplicate_sources") or [])


def _is_harbor_only(item: dict) -> bool:
    """A Harbor record with no current Apple Reminders or Calendar copy."""
    sources = _schedule_sources(item)
    return "manual" in sources and not ({"reminders", "calendar"} & sources)


def _without_withheld_sources(items: list[dict], withheld: set[str]) -> list[dict]:
    """Hide rows from sources that could not be verified for this answer.

    A deduped Harbor winner must not keep that source's provenance either, so it
    is presented as Harbor-only. The stored rows remain untouched.
    """
    visible = []
    for item in items:
        if item.get("source") in withheld:
            continue
        if withheld.intersection(item.get("duplicate_sources") or []):
            item = dict(item)
            item["duplicate_sources"] = [source for source in
                                         item.get("duplicate_sources") or []
                                         if source not in withheld]
            item.pop("duplicate_ids", None)
        visible.append(item)
    return visible


def _calendar_occurrence_key(item: dict) -> tuple | None:
    """Native occurrence identity, never a title/time similarity guess."""
    import math
    native_id, when = item.get("source_id"), item.get("when_ts")
    if (not isinstance(native_id, str) or not native_id.strip()
            or type(when) not in (int, float) or not math.isfinite(when)):
        return None
    account, context = item.get("account"), item.get("context")
    if any(value is not None and not isinstance(value, str) for value in (account, context)):
        return None
    return (native_id, when, account, context)


def _collapse_schedule_rows(items: list[dict]) -> list[dict]:
    """Keep native Calendar occurrences separate from manual/Reminder mirrors.

    Missing native identity and conflicting descriptions remain separate. The
    same occurrence can arrive through both the raw and normal store reads;
    an absent field on one read is not a contradictory field value.
    """
    by_key: dict[tuple, dict] = {}
    calendar: dict[tuple, list[int]] = {}
    calendar_rows: list[dict] = []
    rank = {"manual": 0, "reminders": 1, "calendar": 2}
    for item in items:
        if item.get("source") == "calendar":
            identity = _calendar_occurrence_key(item)
            peers = calendar.setdefault(identity, []) if identity is not None else []
            fields = ("title", "kind", "end_ts", "all_day", "location", "organizer", "url", "status")
            compatible = [index for index in peers
                          if all(item.get(field) == calendar_rows[index].get(field)
                                 for field in fields
                                 if item.get(field) is not None
                                 and calendar_rows[index].get(field) is not None)]
            if len(compatible) == 1:
                index = compatible[0]
                peer = calendar_rows[index]
                additions = {field: item[field] for field in fields
                             if peer.get(field) is None and item.get(field) is not None}
                if additions:
                    calendar_rows[index] = {**peer, **additions}
                continue
            # More than one compatible description is ambiguous, not proof
            # that this row denotes either of those conflicting events.
            peers.append(len(calendar_rows))
            calendar_rows.append(item)
            continue
        title = " ".join(str(item.get("title") or "").split()).casefold()
        when = item.get("when_ts")
        if item.get("source") == "google_tasks" and item.get("id"):
            # Each Google task is its own record, never a mirror of another row: two
            # tasks, or a task and an Apple reminder, may share a title and a date.
            key = ("google_tasks", str(item["id"]), 0)
        elif not title or when is None:
            key = ("unkeyed", id(item), 0)
        else:
            key = (title, int(float(when) // 60), bool(item.get('all_day')))
        current = by_key.get(key)
        if current is None or rank.get(item.get("source"), 9) < rank.get(current.get("source"), 9):
            by_key[key] = item
    return sorted(calendar_rows + list(by_key.values()),
                  key=lambda item: float(item.get("when_ts") or 0))


def _agenda_day_label(when: datetime, today: date) -> str:
    if when.date() == today:
        return f"Today · {when.strftime('%a, %b %-d')}"
    if when.date() == today + timedelta(days=1):
        return f"Tomorrow · {when.strftime('%a, %b %-d')}"
    return when.strftime("%A · %b %-d")


# `*` and backtick open Markdown runs in the chat renderer, and titles and
# locations are written by other people (see brief._clean).
_AGENDA_MD_RUN = re.compile(r"[*`]+")


def _agenda_text(value: object) -> str:
    return _AGENDA_MD_RUN.sub("", " ".join(str(value or "").split())).strip()


def _agenda_clock(when: datetime, now: float) -> str:
    """A wall-clock time; the zone appears only when it differs from now's.

    Every row is already local time, so "PDT-0700" on each line was noise.
    Across a DST change it is a fact (it also separates the two 1:30 AMs of a
    fall-back night), so it is kept exactly there.
    """
    current = datetime.fromtimestamp(now, tz=timezone.utc).astimezone().utcoffset()
    clock = when.strftime("%-I:%M %p")
    return clock if when.utcoffset() == current else f"{clock} {when.strftime('%Z')}"


def _valid_interval_end(item: dict) -> float | None:
    start, end = item.get("when_ts"), item.get("end_ts")
    if (isinstance(start, (int, float)) and not isinstance(start, bool)
            and isinstance(end, (int, float)) and not isinstance(end, bool)
            and math.isfinite(start) and math.isfinite(end) and float(end) > float(start)):
        return float(end)
    return None


def _agenda_conflict_map(items: list[dict], *, now: float) -> dict[int, list[str]]:
    """Map each later overlapping timed item's index to deterministic conflict notes."""
    timed: list[tuple[int, float, float, str]] = []
    for idx, item in enumerate(items):
        if item.get("all_day") or item.get("state") == "suggested":
            continue
        end = _valid_interval_end(item)
        if end is None:
            continue
        title = _agenda_text(item.get("title")) or "Untitled"
        timed.append((idx, float(item["when_ts"]), end, title))
    timed.sort(key=lambda row: (row[1], row[2], row[3], row[0]))
    conflicts: dict[int, list[str]] = {}
    for i, (idx1, s1, e1, t1) in enumerate(timed):
        for idx2, s2, e2, t2 in timed[i + 1:]:
            if s2 >= e1:
                break
            w1 = datetime.fromtimestamp(s1, tz=timezone.utc).astimezone()
            w2 = datetime.fromtimestamp(e1, tz=timezone.utc).astimezone()
            span = (f"{_agenda_clock(w1, now)}–{_agenda_clock(w2, now)}"
                    if w2.date() == w1.date()
                    else f"{_agenda_clock(w1, now)}–{w2.strftime('%a')} {_agenda_clock(w2, now)}")
            label = span if t1.casefold() == t2.casefold() else f"{t1} ({span})"
            conflicts.setdefault(idx2, []).append(label)
    return conflicts


def _agenda_item(item: dict, *, now: float | None = None,
                 display_day_start: float | None = None,
                 conflicts: list[str] | None = None) -> str:
    now = time.time() if now is None else now
    when = datetime.fromtimestamp(float(item["when_ts"]), tz=timezone.utc).astimezone()
    end_ts = _valid_interval_end(item)
    started_before_day = (display_day_start is not None
                          and float(item["when_ts"]) < display_day_start
                          and (end_ts or 0) > display_day_start)
    in_progress = (not started_before_day and item.get("source") == "calendar"
                   and float(item["when_ts"]) < now <= (end_ts or 0))
    if item.get("all_day"):
        clock = "All day"
    elif started_before_day:
        clock = f"Started {when.strftime('%a')} {_agenda_clock(when, now)}"
    else:
        start_clock = _agenda_clock(when, now)
        if end_ts is not None:
            end_dt = datetime.fromtimestamp(end_ts, tz=timezone.utc).astimezone()
            end_clock = (_agenda_clock(end_dt, now) if end_dt.date() == when.date()
                         else f"{end_dt.strftime('%a')} {_agenda_clock(end_dt, now)}")
            span = f"{start_clock}–{end_clock}"
        else:
            span = start_clock
        clock = f"{span} (in progress)" if in_progress else span
    location = _agenda_text(item.get("location"))
    suffix = f" · {location}" if location else ""
    if item.get("source") == "day":
        # Day's own block or due item (service/assistant/day_agenda.py), in time order with the calendar.
        from service.assistant import day_agenda
        suffix += f" · {day_agenda.note(item)}"
    if _is_harbor_only(item):
        suffix += _say(" [Harbor-only; Apple status unverified]")
    if item.get("source") == "google_tasks":
        suffix += " · Google Tasks"
    if conflicts:
        suffix += f" · Conflicts: overlaps {', '.join(conflicts)}"
    continued = ""
    if started_before_day:
        display_date = datetime.fromtimestamp(display_day_start).date()
        label = "today" if display_date == datetime.fromtimestamp(time.time()).date() else display_date.isoformat()
        continued = f" (continued into {label})"
    return f"- **{clock}** — {_agenda_text(item.get('title')) or 'Untitled'}{suffix}{continued}"


def _agenda_count(n: int, noun: str) -> str:
    return f"no {noun}s" if not n else f"{n} {noun}" + ("" if n == 1 else "s")


def _format_forward_agenda(items: list[dict], *, now: float, window_label: str,
                           apple_reminders_checked: bool = True,
                           display_day_start: float | None = None,
                           reminders_read: bool = True) -> str:
    """Render an agenda the user can read as-is.

    Deterministic calendar reads (workflows.reads.execute_read) show this text
    with no model pass, so it must not carry model-facing scaffolding: the old
    "Upcoming — this week (9 item(s))" / "[Calendar event] and [Reminder] are
    shown in separate sections." header reached the user verbatim. The summary
    line still states both counts in words ("9 events, no reminders"), which
    router._edit_reference_subset reads to scope a follow-up edit, and every
    day keeps calendar events and reminders apart so neither reader takes an
    event for a reminder. "no reminders" is said only when `reminders_read`:
    a calendar-only or withheld Reminders read is not evidence of none.
    """
    today = datetime.fromtimestamp(now).date()
    days: dict[date, dict[str, list[dict]]] = {}
    for item in items:
        when = datetime.fromtimestamp(float(item["when_ts"]))
        day = when.date()
        if (display_day_start is not None and item["when_ts"] < display_day_start
                and float(item.get("end_ts") or 0) > display_day_start):
            day = datetime.fromtimestamp(display_day_start).date()
        bucket = days.setdefault(day, {"events": [], "reminders": []})
        # A merged row may carry both calendar and reminder provenance. Keep
        # it visible once; each Harbor-only item is clearly marked on its line.
        bucket["events" if _schedule_sources(item) & {"calendar", "day"} else "reminders"].append(item)

    blocks: list[str] = []
    for day, bucket in days.items():
        heading = _agenda_day_label(datetime.combine(day, datetime.min.time()), today)
        lines = [f"**{heading}**"]
        event_conflicts = _agenda_conflict_map(bucket["events"], now=now)
        lines.extend(_agenda_item(item, now=now, display_day_start=display_day_start,
                                  conflicts=event_conflicts.get(idx))
                     for idx, item in enumerate(bucket["events"]))
        if bucket["reminders"]:
            if bucket["events"]:
                lines.append("*Reminders*")
            lines.extend(_agenda_item(item, now=now, display_day_start=display_day_start)
                         for item in bucket["reminders"])
        blocks.append("\n".join(lines))
    # Day's planned blocks are on the schedule beside the calendar's events, so they count with them.
    calendar_count = sum(bool(_schedule_sources(item) & {"calendar", "day"}) for item in items)
    reminder_count = sum(bool(_schedule_sources(item) & {"manual", "reminders", "google_tasks"})
                         for item in items)
    counts = [_agenda_count(calendar_count, "event")]
    if reminder_count or reminders_read:
        counts.append(_agenda_count(reminder_count, "reminder"))
    notes = []
    if any(_is_harbor_only(item) for item in items):
        notes.append(_say(
            "Harbor-only items have no matching current Apple Reminders item; "
            "some may be older Apple mirrors and others live Harbor reminders. "
            "Keep them unless the user picks one exactly to delete."
            if apple_reminders_checked else
            "Apple Reminders could not be checked, so Harbor reminders are "
            "listed without a confirmed Apple copy; they may still be active."))
    window = re.sub(r"\bnext 1 day\(s\)", "next day", window_label)
    window = window.replace("day(s)", "days")
    header = f"{window[:1].upper()}{window[1:]}: {', '.join(counts)}"
    return (header + "\n\n" + "\n\n".join(blocks)
            + ("\n\n" + " ".join(notes) if notes else ""))


def _match_schedule_query(rows: list[dict], query: str) -> list[dict]:
    """Bounded assessment synonyms; ordinary event queries retain literal matching.

    Never choose the first of several assessments. Return all candidates with
    their original identity/time so the caller can clarify the intended event.
    """
    from difflib import SequenceMatcher
    normalize = lambda value: re.sub(r"[\W_]+", "", value.casefold())
    ordinals = {"one":"1","two":"2","three":"3","four":"4","five":"5","six":"6","seven":"7","eight":"8","nine":"9","ten":"10","eleven":"11","twelve":"12"}
    tokenize = lambda text: [ordinals.get(w,w) for w in re.findall(r"[a-z]+|[0-9]+",text.casefold())]
    words = tokenize(query)
    types = {"test", "exam", "examination", "assessment", "midterm", "final", "quiz"}
    requested = types & set(words)
    if not requested:
        return [row for row in rows if normalize(query) in normalize(str(row.get("title") or ""))]
    ignored = {"when", "what", "time", "day", "is", "are", "my", "the", "next", "upcoming", "a", "an", "of", "for"}
    subjects = [w for w in words if w not in types | ignored]
    specific = requested & {"midterm", "final", "quiz"}
    allowed = specific or (types if "assessment" in requested else types - {"quiz"})
    results = []
    for row in rows:
        title = str(row.get("title") or "")
        tokens = tokenize(title)
        if not allowed & set(tokens):
            continue
        # A study session or review is not the assessment itself.
        if {"practice", "prep", "preparation", "review", "study"} & set(tokens) and not set(subjects) & {"practice", "prep", "preparation", "review", "study"}:
            continue
        def matches(subject):
            return subject in tokens or (len(subject) >= 4 and any(
                len(token) >= 4 and SequenceMatcher(None, subject, token).ratio() >= .84
                for token in tokens if token not in types))
        if all(matches(subject) for subject in subjects):
            results.append(row)
    return results


def _format_calendar_end_times(items: list[dict], *, now: float, window_label: str) -> str:
    """Scheduled end times the user can read as-is, in the agenda's style.

    Like _format_forward_agenda, deterministic reads show this with no model
    pass, so the old "Scheduled Calendar end times (...); these do not verify
    actual completion." / "Multiple matching events; ..." lines and the
    "%Y-%m-%d %-I:%M %p %Z%z" stamps reached the user verbatim. The summary
    line keeps the agenda's "<window>: N events" shape, which
    router._edit_reference_subset reads to scope a follow-up edit. Each row
    still names its start so two same-titled events stay distinct, and the
    caveat is one plain sentence: a calendar end is not proof it finished.
    """
    today = datetime.fromtimestamp(now).date()
    lines = []
    for item in items:
        title = _agenda_text(item.get("title")) or "Untitled"
        start = datetime.fromtimestamp(float(item["when_ts"]), tz=timezone.utc).astimezone()
        start_day = _agenda_day_label(start, today)
        end_ts = item.get("end_ts")
        if item.get("all_day"):
            starts = f"{start_day}, all day"
        else:
            starts = f"{start_day}, {_agenda_clock(start, now)}"
        if end_ts is None or float(end_ts) < float(item["when_ts"]):
            ends = "has no end time on the calendar"
        elif item.get("all_day"):
            # The stored end is the exclusive midnight after the last day.
            last = datetime.fromtimestamp(max(float(end_ts) - 1, float(item["when_ts"]))).date()
            ends = "is all day, with no set finish time"
            if last != start.date():
                ends += f"; it runs through **{last.strftime('%a, %b %-d')}**"
        else:
            end = datetime.fromtimestamp(float(end_ts), tz=timezone.utc).astimezone()
            clock = _agenda_clock(end, now)
            ends = (f"ends at **{clock}**" if end.date() == start.date() else
                    f"ends **{_agenda_day_label(end, today)}, {clock}**")
        lines.append(f"- {title} ({starts}) {ends}")
    window = re.sub(r"\bnext 1 day\(s\)", "next day", window_label).replace("day(s)", "days")
    header = f"{window[:1].upper()}{window[1:]}: {_agenda_count(len(items), 'event')}"
    caveat = ("These are scheduled end times from your calendar, not a record of "
              "when anything actually ended.")
    return header + "\n\n" + "\n".join(lines) + "\n\n" + caveat


@register(
    "get_upcoming",
    "Read the user's upcoming calendar events, meetings, Canvas due dates and reminders from "
    "Harbor's local store, plus dated items Harbor's Brief found in email, texts and notes. Use "
    "for 'what's on my calendar/schedule', 'am I free', deadlines and "
    "what's coming up; for 'what should I do today' or planning the day use get_my_day_plan. "
    "Pass `account` for one linked calendar when several are linked. Do NOT script "
    "Calendar.app.",
    {"type": "object",
     "properties": {
         "days": {"type": "integer",
                  "description": "how many days ahead to look (default 7, max 60)"},
         "period": {"type": "string", "description": "Exact calendar range, e.g. tomorrow, this week, this month. Overrides days."},
         "calendar_only": {"type": "boolean", "description": "Only actual calendar events, leaving reminders out: never for a question about reminders (search_reminders answers those). Dated Brief items from email and texts are still listed apart."},
         "boundary": {"type": "string", "enum": ["start", "end"], "description": "Named Calendar time question: end returns scheduled end timestamps, never actual completion. Requires calendar_only and query. Default start preserves the agenda."},
         "query": {"type": "string", "description": "Filter titles within the requested range; bounded subject typos and test/exam synonyms are supported. Multiple matches remain distinct; ask which instead of selecting one."},
         "account": {"type": "string",
                     "description": "only include this linked calendar account (only useful when more than one is linked)"},
         "include_holidays": {"type": "boolean",
                     "description": "include subscribed holiday calendars only when the user explicitly asks for holidays; default false"},
     }},
    category="assistant_read",
)
async def get_upcoming(days: int = 7, account: str | None = None,
                       include_holidays: bool = False, period: str = "",
                       calendar_only: bool = False, query: str = "",
                       boundary: str = "start", *, _covered_until: float | None = None) -> str:
    """``_covered_until`` (internal, never in the schema) cuts the window at the end of
    the Calendar read's verified coverage, for a caller that shows a partly covered range."""
    if boundary not in {"start", "end"} or (boundary == "end" and (not calendar_only or not query)):
        return "(error: scheduled end projection requires a named Calendar-only query)"
    from service.assistant.sync_status import ensure_sources
    readiness = await ensure_sources(("calendar",) if calendar_only else
                                     ("calendar", "reminders"))
    if boundary == "end":
        calendar_sources = [source for source in readiness.get('sources', ())
                            if source.get('id') == 'calendar']
        if not calendar_sources or any(source.get('state') != 'ready' for source in calendar_sources):
            return "Harbor could not verify Calendar readiness; no scheduled end time has been checked."
    # A Reminders round trip that has not posted back yet must not hide a
    # current Calendar answer. Its native rows are withheld (never shown from
    # the previous snapshot) and the answer says so.
    reminders_pending = (not calendar_only and
                         not readiness.get("reminders_fresh", True))
    pending = [s["label"].lower() for s in readiness["sources"]
               if s["state"] == "syncing"]
    if pending:
        names = " and ".join(pending)
        return (f"Harbor is still syncing your {names} after launch, so I’m "
                "holding off rather than showing an incomplete schedule. "
                "Try again in a moment.")
    days = max(1, min(int(days or 7), 60))
    now = time.time()
    # Anchor "today" IN the tool output so the narrating model never has to
    # infer the current date (a verified the summarizer failure — it mislabeled Jul 17
    # items as "today"). Each row is also tagged TODAY/TOMORROW/<weekday>.
    today_str = datetime.fromtimestamp(now).strftime("%A, %B %-d, %Y")
    window_label = f"next {days} day(s)"
    today_start, today_end = _local_day_bounds(now)
    today_period = False
    if period:
        from service.tools.timeranges import resolve_span, BadPeriod
        try:
            start, end, window_label = resolve_span(period, forward=True)
        except BadPeriod as exc:
            return f"(error: {exc})"
        today_period = start == today_start and end == today_end
        if _covered_until is not None and start < _covered_until < end:
            end = _covered_until
        # A named period such as "this month" describes the forward agenda
        # from this moment, not a historical month-to-date dump. Preserve the
        # period's end/boundary semantics while removing elapsed entries.
        forward_start = brief_start = max(start, now)
        # Calendar appointments can begin before a requested range and still
        # occupy it. Today includes the entire day; other explicit periods
        # retain ongoing and future appointments without elapsed history.
        calendar_rows = assistant_store.calendar_events_overlapping(
            start if today_period else forward_start, end)
        rows = [row for row in assistant_store.active_between(forward_start, end)
                if row.get("source") != "calendar"
                and forward_start <= float(row.get("when_ts") or 0) < end]
    else:
        import math
        # upcoming() collapses by title/minute before account filtering. Read
        # raw Calendar occurrences instead, retaining the existing inclusive
        # elapsed-seconds horizon (explicit periods remain half-open).
        end = now + days * 86400
        if _covered_until is not None and now < _covered_until < end:
            end = _covered_until
        brief_start = now
        calendar_rows = assistant_store.calendar_events_overlapping(
            now, math.nextafter(end, math.inf))
        rows = assistant_store.upcoming(now=now, days=days)
    # Calendar comes from exactly one raw read. The independent legacy read
    # above contributes other sources only, never a later/deleted occurrence
    # or Calendar provenance attached to a manual display-dedupe winner.
    rows = calendar_rows + _without_withheld_sources(rows, {"calendar"})
    items = _filter_account(rows, account)
    if calendar_only:
        # Raw occurrences are available above. A manual winner carrying
        # Calendar display-dedupe provenance is not another native event.
        items = [row for row in items if row.get("source") == "calendar"]
    if query:
        items = _match_schedule_query(items, query)
    items = _without_holiday_calendars(items, include_holidays=bool(include_holidays))
    unavailable = [s for s in readiness["sources"] if s["state"] == "unavailable"]
    unavailable_ids = {s["id"] for s in unavailable}
    withheld = unavailable_ids | ({"reminders"} if reminders_pending else set())
    items = _without_withheld_sources(items, withheld)
    notice = ("Harbor could not check " + " and ".join(s["label"] for s in unavailable) + ". "
              + _access_fixes(unavailable) + "This schedule may be incomplete.\n") if unavailable else ""
    # A pending Reminders sync is secondary to a calendar question, so it trails
    # the answer instead of leading it. A source Harbor could NOT check stays first:
    # that can make the whole schedule incomplete.
    reminder_note = ""
    if reminders_pending and "reminders" not in unavailable_ids:
        reminder_note = _say("\nHarbor has not received a current Reminders read yet, so Apple "
                             "Reminders items are not shown here. Try again in a moment.")
    # The Day tab and the calendar are one schedule: Day's planned blocks (study time, kept
    # tasks, suggested time) and what is due that day join the calendar's events, in time
    # order and each once. Read whether or not the calendar sync is on. Not for another
    # account's calendar, nor a question about one event's end time.
    if boundary != "end" and not account:
        from service.assistant import day_agenda
        day_rows = await day_agenda.rows((start if today_period else forward_start) if period else now,
                                         end, now=now)
        if query:
            day_rows = _match_schedule_query(day_rows, query)
        # Day's time wins for a reminder Day placed as a block that day: the raw Reminders row
        # (and Day's own "due" line for it) would list it a second time, at a time Day does not show.
        from service.tools import day_plan_view
        day_rows = day_plan_view.own_rows(day_rows)
        items = [{**item, "title": day_plan_view.shown_title(item)} if item.get("source") == "day" else item
                 for item in day_agenda.merge(day_plan_view.drop_superseded(items, day_rows), day_rows)]
    # The owner's Google Tasks with a due date in the window: reminders from the second
    # back end of the one to-do list (service/google_tasks_source.py).
    if not calendar_only and boundary != "end" and not account:
        from service import google_tasks_source
        lo = ((start if today_period else forward_start) if period else now)
        google = [row for row in google_tasks_source.rows()
                  if row["when_ts"] is not None and lo <= row["when_ts"] < end]
        items += _match_schedule_query(google, query) if query else google
        gaps = google_tasks_source.gap_notes()
        if gaps:
            # Old or capped Google Tasks copy: say so, never present it as complete.
            reminder_note += "\n" + " ".join(gaps)
    # `upcoming()` normally makes this redundant, but the tool must not
    # describe a just-elapsed entry as "upcoming" when a source returns one.
    # A Calendar event already under way (started, not yet over) is still on the schedule:
    # "what's next" during a long meeting must not skip the one the user is in.
    items = _collapse_schedule_rows(
        [item for item in items
         if float(item.get("when_ts") or 0) >= now
         or (item.get("source") == "calendar" and float(item.get("end_ts") or 0) >= now)
         or ((period or boundary == "end") and item.get("source") in ("calendar", "day")
             and (item.get("kind") != "due" or item.get("source") == "calendar"))])
    # Dated to-dos the Brief read from mail, texts and notes (a family lunch
    # on Saturday, a homework due time) are not calendar rows, but a day or
    # week answer without them is wrong. calendar_only keeps them too: the
    # model sets it for "what's my plan this week", and they are listed apart,
    # never counted or labelled as calendar events. A named end-time question
    # is about one Calendar event only.
    brief = ""
    if boundary != "end":
        from service.tools import proactive_tools
        snap = proactive_tools.read_brief_snapshot(now)
        found = proactive_tools.dated_brief_items(snap, brief_start, end, account=account)
        if query:
            found = _match_schedule_query(found, query)
        shown = {_agenda_text(item.get("title")).casefold() for item in items}
        brief = proactive_tools.brief_section(
            [todo for todo in found if _agenda_text(todo.get("title")).casefold() not in shown])
        if not query:
            # Overdue items and people waiting have no date in the range; say
            # so and name the read that lists them, rather than hide them.
            more = proactive_tools.brief_pointer(snap, now=now, day=period or "this_week")
            brief = "\n".join(part for part in (brief, more) if part)
    if not items:
        if brief:
            what = "on your calendar" if calendar_only else "on your calendar or reminders"
            return (notice + f"Today is {today_str}. Nothing {what} in {window_label}.\n\n"
                    + brief + reminder_note)
        if notice or reminder_note:
            return (notice + "No scheduled items were found in the sources that could be checked."
                    + reminder_note)
        return f"Today is {today_str}. Nothing scheduled in {window_label}."
    if boundary == "end":
        return notice + _format_calendar_end_times(items, now=now, window_label=window_label)
    return notice + _format_forward_agenda(
        items, now=now, window_label=window_label,
        apple_reminders_checked="reminders" not in withheld,
        reminders_read=not calendar_only and "reminders" not in withheld,
        display_day_start=max(start, today_start) if period else None) + (
            "\n\n" + brief if brief else "") + reminder_note


@register(
    "get_past_events",
    "Read what was on the user's calendar in the PAST — up to about a year "
    "back. Use for questions like 'what did I have last week' / 'when did I "
    "last meet with X' / 'what was on my calendar in March'. Pass `period` "
    "('yesterday', 'last week', 'last month', '2026-07', 'last 3 weeks') "
    "instead of computing days by hand. Pass `account` if the user asks about "
    "a SPECIFIC linked calendar account and more than one is linked. This is "
    "the past-facing counterpart to get_upcoming.",
    {"type": "object",
     "properties": {
         "days": {"type": "integer",
                  "description": "how many days back to look (default 30, max 365)"},
         "period": {"type": "string",
                    "description": "Past time range in words ('yesterday', 'last week', 'last month', 'last 3 weeks', 'YYYY-MM', 'YYYY-MM-DD'). Overrides days."},
         "query": {"type": "string",
                   "description": "keyword to filter titles/context by (e.g. a person or project name)"},
         "account": {"type": "string",
                     "description": "only include this linked calendar account (only useful when more than one is linked)"},
         "include_holidays": {"type": "boolean",
                     "description": "include subscribed holiday calendars only when the user explicitly asks for holidays; default false"},
     }},
    category="assistant_read",
)
async def get_past_events(days: int = 30, query: str | None = None,
                          account: str | None = None,
                          include_holidays: bool = False,
                          period: str = "") -> str:
    from service.assistant.sync_status import ensure_sources
    readiness = await ensure_sources(("calendar",))
    if any(s["state"] == "syncing" for s in readiness["sources"]):
        return ("Harbor is still syncing your calendar after launch, so I’m "
                "holding off rather than showing incomplete history. Try "
                "again in a moment.")
    unavailable = [s for s in readiness["sources"] if s["state"] == "unavailable"]
    if unavailable:
        return "Harbor could not check Calendar. " + _access_fixes(unavailable) + "Then try again."
    now = time.time()
    today_str = datetime.fromtimestamp(now).strftime("%A, %B %-d, %Y")
    period_str = (period or "").strip()
    if period_str:
        from service.tools.timeranges import BadPeriod, resolve_span
        try:
            start, end, window_label = resolve_span(period_str, now=datetime.fromtimestamp(now), forward=False)
        except BadPeriod as exc:
            return f"(error: {exc})"
        end = min(end, now)
        if start >= end:
            return f"Today is {today_str}. {window_label} is in the future — use get_upcoming instead."
        span_days = max(1, min(int((now - start) // 86400) + 2, 366))
        raw_items = [c for c in assistant_store.history(now=now, days=span_days)
                     if start <= float(c.get("when_ts") or 0) < end]
    else:
        days = max(1, min(int(days or 30), 365))
        window_label = f"the past {days} day(s)"
        raw_items = assistant_store.history(now=now, days=days)
    items = _filter_account(raw_items, account)
    items = _without_holiday_calendars(items, include_holidays=bool(include_holidays))
    if query:
        q = query.lower()
        items = [c for c in items if q in c["title"].lower() or q in (c.get("context") or "").lower()]
    if not items:
        return (f"Today is {today_str}. Nothing found in {window_label}"
                + (f" matching {query!r}" if query else "") + ". "
                "(Calendar history only reaches back to whenever Harbor started "
                "syncing it, up to about a year.)")
    show_account = len({c.get("account") for c in items if c.get("account")}) > 1
    lines = [_fmt_past(c, now, show_account=show_account) for c in items]
    heading = (f"{window_label[:1].upper()}{window_label[1:]}" if period_str
               else f"Past {days} day(s)")
    return (f"Today is {today_str}. {heading}, {len(items)} item(s), most recent first:\n"
            + "\n".join(lines))


def _reminder_due_time(when_iso: str) -> tuple[float, str]:
    """Resolve one reminder instant before either native or local effects.

    Naive values name Mac-local wall times and must identify exactly one
    instant. An explicit ISO offset already identifies an instant; the native
    reminder bridge receives its epoch, not Calendar-style local components.
    """
    from math import isfinite
    from service.tasks.temporal import normalize_iso_datetime, unambiguous_local_time

    when_iso = normalize_iso_datetime(when_iso)
    # Preserve datetime.fromisoformat's clock formats (including a space
    # separator), while refusing every date-only form it accepts as midnight.
    try:
        date.fromisoformat(when_iso)
    except (TypeError, ValueError):
        pass
    else:
        raise ValueError("timed reminders require an explicit clock; use all_day for a date")
    when = datetime.fromisoformat(when_iso)
    if when.tzinfo is None and not unambiguous_local_time(when):
        raise ValueError("invalid or ambiguous local reminder time")
    ts = when.timestamp()
    if not isfinite(ts):
        raise ValueError("non-finite reminder time")
    if when.tzinfo is not None:
        local = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()
        label = local.strftime("%a %b %-d at %-I:%M %p %Z%z")
    else:
        label = when.strftime("%a %b %-d at %-I:%M %p")
    return ts, label


@register(
    "add_reminder",
    "Create a reminder in Harbor's local commitment store. Harbor will notify the "
    "user at the right time and show a countdown. Use when the user asks to be "
    "reminded of something, asks for an alarm/nudge, or to track a deadline. "
    "Pass `when` in the user's own words ('in 20 minutes', 'tomorrow at 9am', "
    "'tonight') instead of computing an ISO datetime; `when_iso` is also accepted. "
    "This creates a Harbor notification and requests an Apple Reminders mirror, "
    "not a ringing Clock alarm. A calendar appointment (add_calendar_event), a "
    "note (create_note) or a saved fact (remember) is not a reminder. Use all_day=true with a YYYY-MM-DD date or `when` for an explicitly "
    "all-day reminder; it has no timed alarm. A part of the day is a time (morning 09:00).",
    {"type": "object",
     "properties": {
         "title": {"type": "string", "description": "what to remind about"},
         "when": WHEN_ARG,
         "when_iso": {"type": "string",
                      "description": "local datetime ISO format, e.g. 2026-07-13T16:00 (optional if `when` is given)"},
         "kind": {"type": "string",
                  "enum": ["reminder", "assignment", "exam", "meeting", "event"],
                  "description": "defaults to reminder"},
         "all_day": {"type": "boolean", "description": "Explicit date-only reminder; when_iso must be YYYY-MM-DD. No clock alert."},
         "task_list": {"type": "string",
                       "description": "Only when the user names Google Tasks: 'Google' or a Google Tasks list name. Omit for Apple Reminders."},
         "notes": {"type": "string", "description": "Google Tasks only: the task's notes."},
     },
     "required": ["title"]},
    category="assistant_write",
)
async def add_reminder(title: str, when_iso: str = "", kind: str = "reminder", all_day: bool = False,
                       task_list: str = "", notes: str = "", when: str = "") -> str:
    if isinstance(when, str) and when.strip() and not (isinstance(when_iso, str) and when_iso.strip()):
        from service.tools.timeranges import BadPeriod, BadWhen, resolve_span, resolve_when
        try:
            if all_day:
                lo, _, _ = resolve_span(when.strip(), forward=True)
                when_iso = datetime.fromtimestamp(lo).date().isoformat()
            else:
                resolved_dt, _ = resolve_when(when.strip())
                when_iso = resolved_dt.isoformat(timespec="seconds")
        except (BadWhen, BadPeriod) as exc:
            return not_done(f"(error: {exc}; nothing was added.)",
                            question="I couldn't read that time, so I didn't add the reminder. What date and time should I use?")
    if isinstance(task_list, str) and task_list.strip():
        return await _add_google_task(title, when_iso, task_list, notes if isinstance(notes, str) else "")
    if isinstance(when_iso, str) and not when_iso.strip():
        return not_done("(error: add_reminder needs `when` (e.g. 'tomorrow at 9am', 'in 20 minutes') or `when_iso`; nothing was added.)",
                        question="What date and time should I set the reminder for?")
    from service.assistant.verified_reminders import valid_due_date, due_timestamp
    if type(all_day) is not bool or (all_day and not valid_due_date(when_iso)):
        return not_done('(error: all-day reminders require an explicit YYYY-MM-DD date; nothing was added.)',
                        question="I didn't add that reminder: an all-day reminder needs a date. What date should I use?")
    try:
        if all_day:
            ts, when_str = due_timestamp({'all_day': True, 'due_date': when_iso}), ''
        else:
            ts, when_str = _reminder_due_time(when_iso)
    except (TypeError, ValueError, OverflowError, OSError):
        return not_done(f"(bad when_iso {when_iso!r} — use a valid, unambiguous local ISO "
                        "time, e.g. 2026-07-13T16:00, or an explicit UTC offset; nothing was added.)",
                        question="I couldn't read that time, so I didn't add the reminder. What date and time should I use?")
    if ((datetime.fromisoformat(when_iso).date() < datetime.now().date()) if all_day
            else ts < time.time() - 60):
        return not_done(f"({when_iso} is in the past — not added)",
                        question="That time has already passed, so I didn't add the reminder. What date and time should I use?")
    clean_title = title.strip() if isinstance(title, str) else ''
    if not clean_title:
        return not_done("(error: a reminder title is required; nothing was added.)",
                        question="What should the reminder say?")
    if not isinstance(kind, str) or kind not in {"reminder", "assignment", "exam", "meeting", "event"}:
        return not_done("(error: unsupported reminder kind; nothing was added.)")
    from service.assistant.outbox import app_connected, request as app_request
    from service.assistant.hub import hub
    if all_day:
        when_str = datetime.fromisoformat(when_iso).strftime('%a %b %-d, %Y') + ' (all day; no timed alarm)'
    payload = {"title": clean_title, "commitment_kind": kind,
               **({'all_day': True, 'due_date': when_iso} if all_day else {'due_ts': ts})}
    if not await app_connected(via=hub):
        # Nothing is sent now, but an earlier attempt at this exact reminder
        # may already exist natively (unknown outcome or verified success). A
        # local twin would alert twice, so fall back only when none can exist.
        # Harbor still notifies at the due time.
        from service.assistant.outbox import reminder_create_fallback_allowed
        if not reminder_create_fallback_allowed(payload):
            return _say("(error: the Harbor app is not connected and an earlier Apple Reminders "
                    "write for this reminder is unconfirmed or already exists; nothing was "
                    "added. Reopen Harbor to reconcile it.)")
        return await _add_local_reminder(
            clean_title, ts, kind, when_str, "the Harbor app is not connected",
            **({'all_day': True, 'due_date': when_iso} if all_day else {}))
    result = await app_request("create_reminder", payload)
    if result.get("ok") is not True:
        if result.get("status") == "failed":
            # The app verified the write never happened (for example, no
            # Reminders access). An unknown outcome never falls back: the
            # native item may exist, and a local twin would alert twice.
            return await _add_local_reminder(
                clean_title, ts, kind, when_str,
                str(result.get("error") or _say("Apple Reminders declined the write")),
                **({'all_day': True, 'due_date': when_iso} if all_day else {}))
        return f"(error: {result.get('error') or 'Reminders creation was not verified'}; nothing was confirmed.)"
    if all_day:
        from service.assistant.verified_reminders import validate_result
        try:
            validate_result('create_reminder', payload, result)
        except (KeyError, TypeError, ValueError):
            return '(error: the all-day reminder date was not verified; check Reminders before retrying.)'
    await hub.publish({"type": "changed"})
    return f"Reminder set: “{clean_title}” — {when_str} {_say('in Apple Reminders and Harbor')}."


async def _add_google_task(title: str, when_iso: str, task_list: str, notes: str) -> str:
    """add_reminder into Google Tasks. Google keeps a date, never a time: a timed
    when_iso keeps its date, an empty one makes an undated task."""
    from service import google_tasks_source as T
    clean_title = title.strip() if isinstance(title, str) else ""
    if not clean_title:
        return not_done("(error: a task title is required; nothing was added.)",
                        question="What should the task say?")
    due_date = None
    if isinstance(when_iso, str) and when_iso.strip():
        from service.tasks.temporal import normalize_iso_datetime
        try:
            due = datetime.fromisoformat(normalize_iso_datetime(when_iso.strip()))
        except ValueError:
            return not_done(f"(bad when_iso {when_iso!r} — use a date such as 2026-07-13; nothing was added.)",
                            question="I couldn't read that date, so I didn't add the task. What date should I use?")
        if due.tzinfo is not None:
            due = due.astimezone()
        if due.date() < datetime.now().date():
            return not_done(f"({when_iso} is in the past — not added)",
                            question="That date has already passed, so I didn't add the task. What date should I use?")
        due_date = due.date().isoformat()
    target = T.resolve_list(task_list)
    if isinstance(target, str):
        return not_done(f"(error: {target} Nothing was added.)", question=target)
    ok, message = await T.create(clean_title, due_date, notes or "", target)
    return message


async def _add_local_reminder(title: str, ts: float, kind: str, when_str: str,
                              reason: str, *, all_day: bool = False, due_date: str | None = None) -> str:
    from service.assistant.hub import hub
    c = assistant_store.add_manual(title, ts, kind=kind, **({'all_day': True, 'due_date': due_date} if all_day else {}))
    try:
        await hub.publish({"type": "changed"})
    except Exception:  # noqa: BLE001
        pass
    if hostplatform.IS_LINUX:
        return f"Reminder set: “{c['title']}” — {when_str}."
    return (f"Reminder set: “{c['title']}” — {when_str} in Harbor only; "
            f"Apple Reminders was not changed ({reason.rstrip('.')}).")


@register(
    "update_reminder",
    "Reschedule or rename an existing Harbor/Apple reminder or Google task, matched by part of "
    "its current title (no search_reminders first; a calendar event is "
    "update_event). For an immediate correction such as 'I mean today' right "
    "after creating one, omit title and the latest reminder is updated. Give "
    "`when` in words ('tomorrow at 9am', 'in 2 hours'), `when_iso` for an exact "
    "time, day='today'/'tomorrow' to keep its time of day, or only new_title to rename it.",
    {"type": "object",
     "properties": {
         "title": {"type": "string",
                   "description": "Current title text to match. Omit only for an immediate correction of the latest reminder."},
         "when": WHEN_ARG,
         "when_iso": {"type": "string",
                      "description": "Exact new local datetime, e.g. 2026-08-27T09:00."},
         "day": {"type": "string", "enum": ["today", "tomorrow"],
                 "description": "Move to this local day while preserving the existing time of day."},
         "new_title": {"type": "string", "description": "Optional replacement title."},
         "expected_id": {"type": "string",
                         "description": "optional typed-plan guard: exact visible reminder id selected before execution"},
         "notes": {"type": "string", "description": "Google Tasks only: replacement notes."},
     },
     "required": []},
    category="assistant_write",
    aliases=["I mean today", "make that reminder today instead",
             "move my reminder to tomorrow", "change the reminder time",
             "reschedule my reminder"],
)
async def update_reminder(title: str = "", when_iso: str = "", day: str = "",
                          new_title: str = "", expected_id: str = "", notes: str = "",
                          when: str = "") -> str:
    if isinstance(when, str) and when.strip() and not (isinstance(when_iso, str) and when_iso.strip()):
        from service.tools.timeranges import BadWhen, resolve_when
        try:
            resolved_dt, _ = resolve_when(when.strip())
            when_iso = resolved_dt.isoformat(timespec="seconds")
        except BadWhen as exc:
            return not_done(f"(error: {exc}; the reminder was not changed.)")
    google = await _update_google_task(title, when_iso, day, new_title, expected_id,
                                       notes if isinstance(notes, str) else "")
    if google is not None:
        return google
    # A rename alone keeps the reminder's time (toolbench 2026-10-31: "rename
    # water the plants to water the garden" was refused as missing a time).
    rename_only = not when_iso and day not in {"today", "tomorrow"} and bool(new_title.strip())
    if not when_iso and day not in {"today", "tomorrow"} and not rename_only:
        return not_done("(error: pass when_iso, or day='today'/'tomorrow', or new_title to rename; "
                        "the reminder was not changed.)")

    # Rescheduling a hidden overdue reminder by name is allowed (it un-hides it by moving
    # its due time); a list or search never shows it.
    candidates = reminders_matching("all", title, include_stale=True)
    if expected_id:
        candidates = [c for c in candidates
                      if str(c.get("id") or "") == expected_id
                      or expected_id in {str(value) for value in c.get("duplicate_ids") or []}]
    # An incomplete Apple reminder with no due date is a reminder too: find it in the
    # current undated list (it is never in the dated rows above).
    undated = _undated_targets(title, expected_id, candidates) if (title.strip() or expected_id) else []
    if undated:
        if title.strip():
            wanted = " ".join(title.split()).casefold()
            exact_dated = [c for c in candidates if " ".join(c["title"].split()).casefold() == wanted]
            exact_undated = [u for u in undated if " ".join(u["title"].split()).casefold() == wanted]
            if exact_dated or exact_undated:
                candidates, undated = exact_dated, exact_undated
        if len(candidates) + len(undated) > 1:
            choices = "; ".join(
                [f"{c['title']} ({datetime.fromtimestamp(c['when_ts']).strftime('%a %-I:%M %p')})"
                 for c in candidates[:5]] + [f"{u['title']} (no due date)" for u in undated[:5]])
            return not_done(f"Several reminders match “{title}”: {choices}. Which one?")
        if undated:
            return await _update_undated_reminder(undated[0], when_iso, day, new_title)
    if not candidates:
        if expected_id:
            return not_done("(error: the selected reminder changed before it could be updated; "
                            "nothing was changed.)")
        return (f"Nothing active matches reminder {title!r}." if title.strip()
                else "Nothing active matches the reminder correction.")

    if title.strip():
        exact = [c for c in candidates
                 if " ".join(c["title"].split()).casefold()
                 == " ".join(title.split()).casefold()]
        if exact:
            candidates = exact
        if len(candidates) > 1:
            choices = "; ".join(
                f"{c['title']} ({datetime.fromtimestamp(c['when_ts']).strftime('%a %-I:%M %p')})"
                for c in candidates[:5])
            return not_done(f"Several reminders match “{title}”: {choices}. Which one?")
        current = candidates[0]
    else:
        # This branch is intentionally limited by the tool description and the
        # router's correction fast path to immediate follow-ups. ``created_at``
        # identifies what Harbor just created without asking the small model to
        # reconstruct a title from conversational prose.
        current = max(candidates,
                      key=lambda c: (c.get("created_at") or 0.0,
                                     c.get("updated_at") or 0.0,
                                     c.get("id") or ""))

    from service.assistant.verified_reminders import valid_due_date, validate_result
    date_only = bool(current.get('all_day')) and (not when_iso or valid_due_date(when_iso))
    old_when = float(current["when_ts"])
    if when_iso:
        from service.tasks.temporal import normalize_iso_datetime
        when_iso = normalize_iso_datetime(when_iso)
        if valid_due_date(when_iso) and not date_only:
            return not_done('(error: a timed update requires a clock; nothing was changed.)')
        try:
            target = datetime.fromisoformat(when_iso)
        except ValueError:
            return not_done(f"(error: bad when_iso {when_iso!r} — use e.g. 2026-08-27T09:00)")
    elif rename_only:
        target = datetime.fromtimestamp(old_when)
    else:
        old_local = datetime.fromtimestamp(old_when)
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        target_day = today + timedelta(days=1 if day == "tomorrow" else 0)
        target = target_day.replace(hour=old_local.hour, minute=old_local.minute)

    new_when = target.timestamp()
    if date_only:
        from service.assistant.verified_reminders import due_timestamp
        new_when = due_timestamp({'all_day': True, 'due_date': target.date().isoformat()})
        target = datetime.fromtimestamp(new_when)
    if not rename_only and ((target.date() < datetime.now().date()) if date_only
                            else new_when < time.time() - 60):
        return not_done(f"(error: preserving the old time would put the reminder in the past "
                        f"({target:%a %b %-d at %-I:%M %p}); ask what time today to use. "
                        "The reminder was not changed.)")

    group = [current] + [row for row in
                         (assistant_store.get(cid)
                          for cid in current.get("duplicate_ids") or []) if row]
    final_title = new_title.strip() or current["title"]
    when_label = target.strftime('%a %b %-d, %Y') + ' (all day; no timed alarm)' if date_only else target.strftime('%a %b %-d at %-I:%M %p')
    date_flags = {'all_day': date_only, **({'due_date': target.date().isoformat()} if date_only else {})} if current.get('all_day') or date_only else {}
    reminder_rows = [row for row in group if row.get("source") == "reminders"]
    if not reminder_rows:
        # No native twin exists (a pre-A18 or Harbor-only reminder), so a local
        # move changes nothing outside Harbor and needs no native receipt.
        manual_ids = [row["id"] for row in group if row.get("source") == "manual"]
        if not manual_ids:
            return not_done(_say("(error: this item is not a Harbor or Apple reminder; nothing was changed.)"))
        if assistant_store.update_schedule(manual_ids, new_when, final_title, **date_flags) < 1:
            return "(error: the reminder changed before it could be updated; try again.)"
        from service.assistant.hub import hub
        await hub.publish({"type": "changed"})
        return f"Reminder updated: “{final_title}” — {when_label} in Harbor."
    if len(reminder_rows) > 1:
        return not_done("(error: several native reminders share this item; select an exact reminder before changing it.)")
    if any(not row.get("source_id") for row in reminder_rows):
        return not_done("(error: exact Reminders identity is unavailable; nothing was changed.)")
    from service.assistant.outbox import request as app_request
    from service.assistant.hub import hub
    for row in reminder_rows:
        payload = {
            "source_id": row["source_id"], "expected_title": row["title"],
            "expected_due_ts": row["when_ts"], **expected_date_fields(row), "title": final_title,
            **({'all_day': True, 'due_date': target.date().isoformat()} if date_only else {'due_ts': new_when})}
        result = await app_request("update_reminder", payload)
        if result.get("ok") is not True:
            return f"(error: {result.get('error') or 'Reminder update was not verified'}; check the exact reminder before another attempt.)"
        if date_only:
            try:
                validate_result('update_reminder', payload, result)
            except (KeyError, TypeError, ValueError):
                return '(error: the updated all-day date was not verified; check Reminders before retrying.)'
    manual_ids = [row["id"] for row in group if row["source"] == "manual"]
    if manual_ids:
        assistant_store.update_schedule(manual_ids, new_when, final_title, **date_flags)
    await hub.publish({"type": "changed"})

    return f"Reminder updated: “{final_title}” — {when_label}."


def _choice_line(row: dict) -> str:
    if row.get("source") == "google_tasks":
        from service import google_tasks_source as T
        return f"{row['title']} ({T.due_label(row)}, {T.where(row)})"
    if row.get("when_ts") is None:
        return f"{row['title']} (no due date)"
    return f"{row['title']} ({datetime.fromtimestamp(float(row['when_ts'])).strftime('%a %-I:%M %p')})"


async def _update_google_task(title: str, when_iso: str, day: str, new_title: str,
                              expected_id: str, notes: str) -> str | None:
    """update_reminder for a Google task, or None when the call is about an Apple or
    Harbor reminder (or matches nothing in Google Tasks). A title that matches both
    back ends asks which one; an exact title beats a partial one."""
    from service import google_tasks_source as T
    if not (title or "").strip() and not expected_id:
        # An immediate correction ("I mean today") is about the to-do Harbor created
        # last, whichever back end holds it: a Google task only when it is newer than
        # every Harbor/Apple reminder.
        newest_apple = max((float(c.get("created_at") or 0.0)
                            for c in reminders_matching("all", "", include_stale=True)), default=0.0)
        latest = T.last_created(since=newest_apple)
        if latest is None:
            if T.created_since(newest_apple):
                # The to-do Harbor created last is a Google task it no longer shows;
                # the correction is about that task, never an older reminder.
                return not_done("(error: the Google task Harbor just added isn't shown in Harbor, "
                                "so it can't be corrected here; nothing was changed.)")
            return None
        hits = [latest[0]]
        expected_id = latest[0]["id"]
    else:
        hits = T.find(title, expected_id)
    if not hits:
        return None
    if not expected_id:
        apple = reminders_matching("all", title, include_stale=True)
        apple += _undated_targets(title, "", apple)
        wanted = " ".join(title.split()).casefold()
        exact_apple = [r for r in apple if " ".join(r["title"].split()).casefold() == wanted]
        exact_google = [r for r in hits if " ".join(r["title"].split()).casefold() == wanted]
        if exact_apple and not exact_google:
            return None
        if exact_google and not exact_apple:
            apple = []
        if apple or len(hits) > 1:
            choices = "; ".join(_choice_line(r) for r in (apple[:5] + hits[:5]))
            return not_done(f"Several reminders match “{title}”: {choices}. Which one?")
    row = hits[0]
    due = ...  # Ellipsis: keep the current date
    if when_iso:
        from service.tasks.temporal import normalize_iso_datetime
        try:
            target = datetime.fromisoformat(normalize_iso_datetime(when_iso))
        except ValueError:
            return not_done(f"(error: bad when_iso {when_iso!r} — use e.g. 2026-08-27)")
        if target.tzinfo is not None:
            target = target.astimezone()
        due = target.date().isoformat()
    elif day in {"today", "tomorrow"}:
        due = (datetime.now() + timedelta(days=1 if day == "tomorrow" else 0)).date().isoformat()
    if due is not ... and due < datetime.now().date().isoformat():
        return not_done("(error: that date has passed; the task was not changed.)")
    if due is ... and not (new_title or "").strip() and not notes.strip():
        return not_done("(error: pass when_iso, or day='today'/'tomorrow', or new_title or notes; "
                        "the task was not changed.)")
    ok, message = await T.update(row, title=new_title or None, due_date=due,
                                 notes=notes if notes.strip() else None)
    return message


def _undated_targets(title: str, expected_id: str, dated: list[dict]) -> list[dict]:
    """Undated Apple reminders an update may target: from a CURRENT undated list only
    (a stale list could name one that already changed), matching the title words or the
    exact selected id, and never a native id that also has an active dated row."""
    try:
        view = assistant_store.undated_view()
        if view.get("freshness") != "current":
            return []
        rows = (assistant_store.undated_reminders(title if not expected_id else "")
                + assistant_store.undated_reminders(title if not expected_id else "", policy_hidden=True))
    except Exception:  # noqa: BLE001 - no undated list is no undated target
        return []
    if expected_id:
        rows = [r for r in rows if r["source_id"] == expected_id]
    dated_ids = {str(c.get("source_id") or "") for c in dated}
    try:
        dated_ids |= {str(c.get("source_id") or "") for c in reminders_matching("all", "", include_stale=True)}
    except Exception:  # noqa: BLE001
        pass
    seen, out = set(), []
    for row in rows:
        if row["source_id"] in dated_ids or row["source_id"] in seen:
            continue
        seen.add(row["source_id"])
        out.append(row)
    return out


async def _update_undated_reminder(row: dict, when_iso: str, day: str, new_title: str) -> str:
    """Give an undated Apple reminder a due time (and optionally a new title). The native
    writer checks it still has this title, still has no due date and is still open; the
    target says so with expected_due_ts null."""
    from service.assistant.verified_reminders import valid_due_date, due_timestamp, validate_result
    if not when_iso:
        if day in {"today", "tomorrow"}:
            return not_done(f"“{row['title']}” has no due time to keep; what time {day} should it be?",
                            question=f"What time {day} should “{row['title']}” be due?")
        return not_done(f"(error: “{row['title']}” is a reminder with no due date, and Harbor can "
                        "only change it by giving it a due date or time; pass when_iso. Nothing "
                        "was changed.)")
    from service.tasks.temporal import normalize_iso_datetime
    when_iso = normalize_iso_datetime(when_iso)
    date_only = valid_due_date(when_iso)
    try:
        target = datetime.fromisoformat(when_iso)
    except ValueError:
        return not_done(f"(error: bad when_iso {when_iso!r} — use e.g. 2026-08-27T09:00)")
    if date_only:
        new_when = due_timestamp({'all_day': True, 'due_date': target.date().isoformat()})
        if target.date() < datetime.now().date():
            return not_done("(error: that date has passed; the reminder was not changed.)")
    else:
        new_when = target.timestamp()
        if new_when < time.time() - 60:
            return not_done(f"(error: {target:%a %b %-d at %-I:%M %p} is in the past; the reminder "
                            "was not changed.)")
    final_title = new_title.strip() or row["title"]
    payload = {"source_id": row["source_id"], "expected_title": row["title"],
               "expected_due_ts": None, "title": final_title,
               **({'all_day': True, 'due_date': target.date().isoformat()} if date_only
                  else {'due_ts': new_when})}
    from service.assistant.outbox import request as app_request
    from service.assistant.hub import hub
    result = await app_request("update_reminder", payload)
    if result.get("ok") is not True:
        return f"(error: {result.get('error') or 'Reminder update was not verified'}; check the exact reminder before another attempt.)"
    try:
        validate_result('update_reminder', payload, result)
    except (KeyError, TypeError, ValueError):
        return '(error: the reminder update was not verified; check Reminders before retrying.)'
    await hub.publish({"type": "changed"})
    when_label = (target.strftime('%a %b %-d, %Y') + ' (all day; no timed alarm)' if date_only
                  else target.strftime('%a %b %-d at %-I:%M %p'))
    return f"Reminder updated: “{final_title}” — {when_label}."


@register(
    "add_calendar_event",
    "Create a REAL event in the user's macOS Calendar (it syncs to their other "
    "devices via iCloud/Google). Use this when the user wants an actual calendar "
    "event or meeting — add_reminder makes an Apple Reminders to-do, not an event. "
    "Pass `when` in natural words ('tomorrow 6-7pm', 'friday at 3pm') so Harbor "
    "computes exact start and duration in Python; `when_iso` is also accepted. "
    "The Harbor app performs the write, so it also appears in the "
    "upcoming list on the next sync.",
    {"type": "object",
     "properties": {
         "title": {"type": "string"},
         "when": {"type": "string",
                  "description": "Natural start time or range, e.g. 'tomorrow 6-7pm', 'friday at 3pm'. Harbor resolves start and duration in Python."},
         "when_iso": {"type": "string",
                      "description": "local START datetime, e.g. 2026-07-14T15:00; for 6–7 PM use 18:00 (optional if `when` is given)"},
         "duration_min": {"type": "integer", "description": "event length in minutes; inferred from a range in `when` or default 60"},
         "location": {"type": "string", "description": "optional location"},
     },
     "required": ["title"]},
    # calendar_write, not assistant_write — see policy.py's
    # _ALWAYS_CONFIRM_CALENDAR for why this and cancel_event are gated
    # separately from add_reminder (2026-08-18: a bulk operation created a
    # wrongly-dated duplicate event with no confirmation of any kind).
    category="calendar_write",
)
async def add_calendar_event(title: str, when_iso: str = "",
                             duration_min: int | None = None, location: str = "",
                             when: str = "") -> str:
    if isinstance(when, str) and when.strip() and not (isinstance(when_iso, str) and when_iso.strip()):
        from service.tools.timeranges import BadWhen, resolve_when_range
        try:
            resolved_dt, parsed_dur, _ = resolve_when_range(when.strip())
        except BadWhen as exc:
            return not_done(f"(error: {exc}; nothing changed.)",
                            question="I couldn't use that time, so I didn't add the event. What date and time should I use?")
        when_iso = resolved_dt.replace(second=0, microsecond=0).isoformat()
        if duration_min is None and parsed_dur is not None:
            duration_min = parsed_dur
    if duration_min is None:
        duration_min = 60
    if not isinstance(when_iso, str) or not when_iso.strip():
        return not_done("(error: add_calendar_event needs `when` (e.g. 'tomorrow 6-7pm') or `when_iso`; nothing changed.)",
                        question="What date and time should I use?")
    if problem := calendar_time_problem(when_iso):
        return not_done(problem, question="I couldn't use that time, so I didn't add the event. What date and time should I use?")
    when_dt, _ = _calendar_local_start(when_iso)
    if when_dt.timestamp() < time.time() - 60:
        return not_done(f"({when_iso} is in the past — not added)",
                        question="That time has already passed, so I didn't add the event. What date and time should I use?")
    if (not isinstance(title, str) or not title.strip()
            or type(duration_min) is not int or not 1 <= duration_min <= 10080):
        return not_done("(error: a title and duration of 1–10080 minutes are required; nothing changed.)")
    interval = calendar_interval_label(when_iso, duration_min)
    from service.assistant.outbox import request as app_request
    result = await app_request("create_calendar_event", {
        "title": title.strip(), "when_ts": when_dt.timestamp(),
        "duration_min": duration_min, "location": location or "",
    })
    if not result.get("ok"):
        return f"(error: {result.get('error') or 'Calendar creation was not confirmed'}.)"
    return f"Added “{title}” to your calendar for {interval}."



def event_move_plan(title: str, when_iso: str = "", duration_min: int | None = None,
                    location: str = "", new_title: str = "", current_when_iso: str = "",
                    *, now: float | None = None, when: str = "",
                    shift_minutes: int | None = None) -> dict:
    """What update_event would do, without doing it: the exact synced occurrence, its
    new start and length, and the native payload. {"error": text} when it can't run.

    Shared by the tool and its confirmation card, so the card names the same event
    and times the move will use."""
    if (location or "").strip() or (new_title or "").strip():
        return {"error": "Harbor can move an event to a new time, but it can't rename an "
                         "event or change its location. Nothing was changed; edit that in Calendar."}
    now = time.time() if now is None else now
    has_iso = bool((when_iso or "").strip())
    has_when = bool((when or "").strip())
    has_shift = shift_minutes is not None
    if sum((has_iso, has_when, has_shift)) > 1:
        return {"error": "(error: pass one of `when`, `when_iso`, or `shift_minutes`, not multiple; nothing was moved.)"}
    if not (has_iso or has_when or has_shift):
        return {"error": "(error: pass `when`, `when_iso`, or `shift_minutes` for the new time; nothing was moved.)"}
    if has_shift:
        if type(shift_minutes) is not int or shift_minutes == 0 or not -525600 <= shift_minutes <= 525600:
            return {"error": "(error: shift_minutes must be a non-zero integer within ±525600 minutes; nothing was moved.)"}
    if has_when:
        from service.tools.timeranges import BadWhen, resolve_when_range
        try:
            resolved_dt, parsed_dur, _ = resolve_when_range(when.strip(), now=datetime.fromtimestamp(now))
        except BadWhen as exc:
            return {"error": f"(error: {exc}; nothing was moved.)"}
        when_iso = resolved_dt.replace(second=0, microsecond=0).isoformat()
        if duration_min is None and parsed_dur is not None:
            duration_min = parsed_dur
    if duration_min is not None and (type(duration_min) is not int or not 1 <= duration_min <= 10080):
        return {"error": "(error: a new length must be 1–10080 minutes; nothing was moved.)"}
    if not has_shift:
        if problem := calendar_time_problem(when_iso):
            return {"error": problem}
        when_dt, _ = _calendar_local_start(when_iso)
        if when_dt.timestamp() < now - 60:
            return {"error": f"({when_iso} is in the past — nothing was moved.)"}
    current = None
    if (current_when_iso or "").strip():
        if calendar_time_problem(current_when_iso):
            return {"error": "(error: the event's current start time is invalid; nothing was moved.)"}
        current = _calendar_local_start(current_when_iso)[0].timestamp()
    found = assistant_store.calendar_move_target(title, now=now, current_start=current)
    if "error" in found:
        return {"error": found["error"]}
    row = found["row"]
    if has_shift:
        shifted_ts = float(row["when_ts"]) + shift_minutes * 60
        shifted_local = datetime.fromtimestamp(shifted_ts, tz=timezone.utc).astimezone().replace(second=0, microsecond=0)
        when_iso = shifted_local.isoformat()
        if problem := calendar_time_problem(when_iso):
            return {"error": problem}
        when_dt, _ = _calendar_local_start(when_iso)
        if when_dt.timestamp() < now - 60:
            return {"error": f"({when_iso} is in the past — nothing was moved.)"}
    # A subscribed or otherwise read-only calendar: the app would refuse the write, so the
    # confirmation card is never shown. 0/1 from the store, or None when the app didn't say.
    if row.get("calendar_writable") is not None and not row["calendar_writable"]:
        return {"error": f"“{row['title']}” is on a read-only calendar; Harbor can't change it "
                         + _say("from this Mac. Nothing was moved. Move it in Calendar if it is yours to move.")}
    # Invitees: only the organizer may move such an event, and Calendar then sends them
    # the new time; the card says so. Unknown either way is refused, never guessed.
    invitees, organizer = row.get("invitee_count"), row.get("organizer_is_user")
    if invitees is None:
        return {"error": f"Harbor can't tell yet whether “{row['title']}” has invitees (Calendar "
                         "hasn't synced that); nothing was moved. Try again shortly or move it in Calendar."}
    # Someone else's event never moves, whatever its invitee count (an invitation can list
    # only the user as attendee). organizer_is_user is 0/1 from the store, or None.
    if organizer is not None and not organizer:
        return {"error": f"Only the organizer can move “{row['title']}”; nothing was moved. "
                         "Ask them, or propose a new time in Calendar."}
    if invitees and organizer is None:
        return {"error": f"Harbor can't tell who organizes “{row['title']}”, so it won't move an "
                         "event with invitees; nothing was moved. Move it in Calendar."}
    if row["end_ts"] is not None and row["end_ts"] >= row["when_ts"]:
        length = duration_min if duration_min is not None else max(1, round((row["end_ts"] - row["when_ts"]) / 60))
    else:
        length = duration_min
    if abs(when_dt.timestamp() - row["when_ts"]) < 60 and duration_min is None:
        return {"error": f"“{row['title']}” already starts then; nothing was moved."}
    return {"row": row, "when_ts": when_dt.timestamp(), "when_iso": when_iso, "length_min": length,
            "duration_min": duration_min,
            "payload": {"source_id": row["source_id"], "expected_title": row["title"],
                        "expected_start_ts": row["when_ts"], "when_ts": when_dt.timestamp(),
                        "duration_min": duration_min, "invitee_count": invitees}}


# The occurrence the user confirmed, set by the agent loop around the approved call
# (see prepare_event_move). update_event then moves exactly that occurrence and never
# re-resolves the title, so the card and the write can't name different events.
_MOVE_BINDING: contextvars.ContextVar[dict | None] = contextvars.ContextVar("event_move_binding", default=None)


@contextlib.contextmanager
def bound_event_move(binding: dict | None):
    token = _MOVE_BINDING.set(binding)
    try:
        yield
    finally:
        _MOVE_BINDING.reset(token)


def prepare_event_move(args: dict) -> dict:
    """Resolve an update_event call once, before its confirmation card.

    Returns {"error": text} (no card: the text is the tool result) or {"args": args with
    the start pinned to this Mac's UTC offset, "binding": the exact occurrence and native
    payload, "preview": the card line}."""
    plan = event_move_plan(
        args.get("title", ""), args.get("when_iso", ""), args.get("duration_min"),
        args.get("location", ""), args.get("new_title", ""),
        args.get("current_when_iso", ""),
        when=args.get("when", ""), shift_minutes=args.get("shift_minutes"),
    )
    if "error" in plan:
        return {"error": plan["error"]}
    bound = {**args, "when_iso": bind_calendar_local_start(plan["when_iso"])}
    bound.pop("when", None)
    bound.pop("shift_minutes", None)
    if plan["duration_min"] is not None:
        bound["duration_min"] = plan["duration_min"]
    row = plan["row"]
    old = datetime.fromtimestamp(row["when_ts"])
    new = (calendar_interval_label(bound["when_iso"], plan["length_min"]) if plan["length_min"]
           else datetime.fromtimestamp(plan["when_ts"]).strftime("%a %b %-d, %Y %-I:%M %p"))
    once = " (this occurrence only)" if row["recurring"] else ""
    invitees = plan["payload"]["invitee_count"]
    notice = (f" Its {invitees} invitee{'s' if invitees != 1 else ''} will be notified of the new time."
              if invitees else "")
    return {"args": bound,
            "binding": {"payload": plan["payload"], "title": row["title"], "recurring": row["recurring"]},
            "preview": f"Move: {row['title']} — from {old:%a %b %-d %-I:%M %p} to {new}{once}.{notice}"}


@register(
    "update_event",
    "Move an existing event in the user's macOS Calendar to a new time (reschedule "
    "it); a reminder is update_reminder. Matched by its title; pass `current_when_iso` only to pick one of several "
    "same-titled events. Pass `when` ('tomorrow at 3pm', 'friday 2-3pm'), `shift_minutes` "
    "(+60 to push back an hour, -30 for 30 min earlier), or `when_iso`. Only the time changes: notes, location, attendees, alerts "
    "and calendar are kept, and for a repeating event only that one occurrence moves. "
    "The length stays the same unless `duration_min` is given. Always confirmed. It "
    "cannot rename an event or change its location, and an event with invitees moves "
    "only when the user organizes it (Calendar then notifies them).",
    {"type": "object",
     "properties": {
         "title": {"type": "string", "description": "the event's current title (any distinctive part)"},
         "when": {"type": "string", "description": "NEW time or range in natural words, e.g. 'tomorrow at 3pm', 'friday 2-3pm'."},
         "shift_minutes": {"type": "integer", "description": "Relative offset in minutes from the event's current start, e.g. 60 to push back an hour, -30 for 30 min earlier."},
         "when_iso": {"type": "string", "description": "NEW local start datetime, e.g. 2026-07-14T15:00"},
         "duration_min": {"type": "integer",
                          "description": "new length in minutes, only when the user asks for one; omit to keep it"},
         "current_when_iso": {"type": "string",
                              "description": "the event's CURRENT local start, only when several events share the title"},
         # No location or new_title: a move changes only the time, and event_move_plan
         # refuses either one, so offering them only invited a call that must fail.
     },
     "required": ["title"]},
    category="calendar_write",
    aliases=["move my dentist appointment to 3pm", "reschedule the meeting to tomorrow",
             "push my lunch back an hour", "move the standup to 10am"],
    retrieval_description=(
        "Move an existing calendar event to a new time — reschedule it — keeping its "
        "details. Matched by its current title, like cancel_event."),
)
async def update_event(title: str, when_iso: str = "", duration_min: int | None = None,
                       location: str = "", new_title: str = "", current_when_iso: str = "",
                       when: str = "", shift_minutes: int | None = None) -> str:
    # A native, verified move of one exact occurrence (CalendarReader.moveEvent): the app
    # checks the event still has this title and start, changes only its start and end,
    # and reads back that nothing else changed. Never cancel + recreate.
    binding = _MOVE_BINDING.get()
    if binding is not None:
        # The approved call: move exactly the confirmed occurrence, if it is still there
        # as the card showed it, to exactly the confirmed start.
        payload, row = binding["payload"], binding
        if (calendar_time_problem(when_iso)
                or abs(_calendar_local_start(when_iso)[0].timestamp() - payload["when_ts"]) >= 1
                or not assistant_store.calendar_occurrence_current(
                    payload["source_id"], payload["expected_start_ts"], payload["expected_title"])):
            return not_done(f"(couldn't move “{binding['title']}”: it changed after you confirmed. "
                            "Nothing was changed.)")
    else:
        # Only the agent loop's confirmed, bound call may move an event; any other caller
        # (a direct run_tool, a workflow executor) gets the reason and nothing runs.
        plan = event_move_plan(title, when_iso, duration_min, location, new_title, current_when_iso,
                               when=when, shift_minutes=shift_minutes)
        if "error" in plan:
            return not_done(plan["error"])
        return not_done("(error: a Calendar move needs the user's confirmation of the exact event; "
                        "nothing was moved.)")
    from service.assistant.outbox import app_connected, request as app_request
    if not await app_connected():
        return not_done(EVENT_UPDATE_UNAVAILABLE)
    result = await app_request("move_calendar_event", payload)
    if result.get("ok") is not True:
        if result.get("status") == "unknown":
            return (f"(not confirmed: Calendar may have moved “{row['title']}”; check it in "
                    "Calendar before trying again.)")
        return f"(couldn't move “{row['title']}”: {result.get('error') or 'Calendar did not confirm the move'}. Nothing was changed.)"
    from service.assistant.hub import hub
    await hub.publish({"type": "changed"})
    start = datetime.fromtimestamp(result["when_ts"])
    end = datetime.fromtimestamp(result["end_ts"])
    once = " Only this occurrence moved." if row["recurring"] else ""
    notified = " Invitees were notified of the new time." if payload["invitee_count"] else ""
    return f"Moved “{row['title']}” to {start:%a %b %-d, %-I:%M %p}–{end:%-I:%M %p}.{once}{notified}"


def _norm_title(text: object) -> str:
    return " ".join(str(text or "").split()).casefold()


def _cancel_matches(title: str, when_iso: str = "", *, now: float | None = None,
                    when: str = ""
                    ) -> tuple[list[dict], list[dict], str | None]:
    """(matches, upcoming rows, problem) for one cancel request.

    Upcoming FIRST, then the past. Searching only `upcoming` is what made
    "delete all of my old reminders" impossible: past-due items are by
    definition not upcoming (2026-08-18: the model then proposed six cancels
    against the user's FUTURE events, all correctly denied). Every future item
    counts, with a five-minute grace and no horizon. A reminder the stale policy
    hides is still cancellable by name: hiding must never stop a removal.

    An exact title wins over a partial one, so "Standup" never also matches
    "Standup prep". `when_iso` or `when` (the item's current local start or due time)
    picks one of several same-titled items, to the minute."""
    now = time.time() if now is None else now
    q = _norm_title(title)
    upcoming = assistant_store.active_between(now - 300, None, include_stale=True)
    if not q:
        return [], upcoming, None
    if (when or "").strip() and not (when_iso or "").strip():
        from service.tools.timeranges import BadWhen, resolve_when_range
        try:
            resolved_dt, _, _ = resolve_when_range(when.strip(), now=datetime.fromtimestamp(now))
            when_iso = resolved_dt.replace(second=0, microsecond=0).isoformat()
        except BadWhen:
            return [], upcoming, "(error: the item's current time is invalid; nothing was cancelled.)"
    at = None
    if (when_iso or "").strip():
        if calendar_time_problem(when_iso):
            return [], upcoming, "(error: the item's current time is invalid; nothing was cancelled.)"
        at = _calendar_local_start(when_iso)[0].timestamp()

    def pick(rows: list[dict]) -> list[dict]:
        found = [c for c in rows if q in _norm_title(c["title"])]
        found = [c for c in found if _norm_title(c["title"]) == q] or found
        if at is not None:
            found = [c for c in found if c.get("when_ts") is not None
                     and abs(float(c["when_ts"]) - at) < 60]
        return found
    matches = pick(upcoming) or pick(assistant_store.history(days=365, include_stale=True))
    return matches, upcoming, None


def _cancel_group(c: dict) -> list[dict]:
    return [c] + [t for t in (assistant_store.get(i) for i in c.get("duplicate_ids") or []) if t]


def _series_count(source_id: str) -> int:
    """How many active synced occurrences share this Calendar identifier (EventKit
    gives every occurrence of a repeating event the same one)."""
    with assistant_store.transaction(write=False) as db:
        row = db.execute("SELECT COUNT(*) AS n FROM scheduled_commitments WHERE source='calendar' "
                         "AND status='active' AND source_id=?", (source_id,)).fetchone()
    return int(row["n"] if row is not None else 0)


def _when_words(c: dict) -> str:
    when = c.get("when_ts")
    if when is None:
        return "no date"
    at = datetime.fromtimestamp(float(when))
    if c.get("all_day"):
        return at.strftime("%a %b %-d, %Y") + " (all day)"
    return at.strftime("%a %b %-d, %Y %-I:%M %p")


def cancel_plan(title: str, when_iso: str = "", *, now: float | None = None,
                when: str = "") -> dict:
    """What cancel_event would remove, without removing it.

    Returns {"error": text, "needs_input": bool} when it can't run, else {"row": the
    collapsed item, "group": every stored copy of it, "calendar": the synced Calendar
    occurrence or None, "recurring": bool, "native": "calendar"|"reminders"|"harbor",
    "preview": the confirmation card line naming the exact item}. Shared by the tool
    and its card, so the card names what the approved call removes."""
    q = _norm_title(title)
    if not q:
        return {"error": "Which event or reminder should I cancel?", "needs_input": True}
    now_val = time.time() if now is None else now
    if (when or "").strip() and not (when_iso or "").strip():
        from service.tools.timeranges import BadWhen, resolve_when_range
        try:
            resolved_dt, _, _ = resolve_when_range(when.strip(), now=datetime.fromtimestamp(now_val))
            when_iso = resolved_dt.replace(second=0, microsecond=0).isoformat()
        except BadWhen:
            return {"error": "(error: the item's current time is invalid; nothing was cancelled.)", "needs_input": True}
    matches, upcoming, problem = _cancel_matches(title, when_iso, now=now_val)
    if problem:
        return {"error": problem, "needs_input": True}
    # The owner's Google Tasks: the same one-item delete, on the same card. A date in
    # the request narrows them like a time narrows the rest; an exact title in one
    # back end beats a partial one in the other; exact (or partial) in both asks.
    from service import google_tasks_source as T
    google_hits = T.cancel_candidates(title, when_iso)
    if matches and google_hits:
        exact_here = any(_norm_title(c["title"]) == q for c in matches)
        exact_google = [r for r in google_hits if T.is_exact(r, title)]
        if exact_google and not exact_here:
            matches, google_hits = [], exact_google
        elif exact_here and not exact_google:
            google_hits = []
        else:
            choices = "; ".join([f"{c['title']} ({_when_words(c)})" for c in matches[:5]]
                                + [f"{r['title']} ({T.due_label(r)}, {T.where(r)})" for r in google_hits[:5]])
            return {"error": f"Several items match “{title}”: {choices}. Which one?", "needs_input": True}
    if not matches:
        google = T.cancel_plan(title, when_iso, google_hits)
        if google is not None:
            return google
        from service.tools.title_match import near_miss_note
        at = " at that time" if (when_iso or "").strip() else ""
        return {"error": f"Nothing upcoming or past matches “{title}”{at}." + near_miss_note(
            title, [c["title"] for c in upcoming]), "needs_input": True}
    upcoming_ids = {c.get("id") for c in upcoming}
    if len(matches) > 1:
        # Several occurrences of ONE repeating Calendar event: the next one, like a move.
        # The card states its date and "this occurrence only"; never the series.
        ids = {(c.get("source"), c.get("source_id")) for c in matches}
        if (len(ids) == 1 and next(iter(ids))[0] == "calendar" and next(iter(ids))[1]
                and all(c.get("id") in upcoming_ids for c in matches)
                and not any(c.get("duplicate_ids") for c in matches)):
            matches = [min(matches, key=lambda c: float(c["when_ts"]))]
        else:
            lst = "; ".join(f"{c['title']} ({_when_words(c)})" for c in matches[:5])
            return {"error": f"Several items match “{title}”: {lst}. Which one? Please be more "
                             "specific, or give its current date and time.", "needs_input": True}
    c = matches[0]
    read_only = _read_only_calendar_row(c)
    if read_only:
        return {"error": f"“{read_only['title']}” is on a read-only calendar; Harbor can't change it "
                         + _say("from this Mac. Nothing was cancelled. Cancel it in Calendar if it is yours to cancel."),
                "needs_input": False}
    group = _cancel_group(c)
    natives = [row for row in group if row.get("source") in {"calendar", "reminders"}]
    if len(natives) > 1:
        return {"error": f"“{c['title']}” is stored as several Calendar/Reminders items; nothing was "
                         "cancelled. Remove the one you mean in Calendar or Reminders.", "needs_input": False}
    calendar = None
    recurring = False
    native = "harbor"
    where = "in Harbor only (no Calendar or Reminders copy)"
    notice = ""
    for row in natives:
        if not row.get("source_id") or row.get("when_ts") is None:
            return {"error": f"Harbor doesn't have the exact {'Calendar' if row['source'] == 'calendar' else 'Reminders'} "
                             f"identity of “{row['title']}”, so nothing was cancelled.", "needs_input": False}
        if row["source"] == "calendar":
            calendar, reason = _calendar_cancel_check(row)
            if reason:
                return {"error": reason, "needs_input": False}
            recurring = _series_count(row["source_id"]) > 1
            native = "calendar"
            cal = str(row.get("context") or "").strip()
            where = f"from Calendar{f' (calendar “{cal}”)' if cal else ''}"
            invitees = int(calendar["invitee_count"] or 0)
            if invitees:
                notice = (f" Its {invitees} invitee{'s' if invitees != 1 else ''} will be sent the "
                          "cancellation.")
        else:
            native = "reminders"
            lst = str(row.get("context") or "").strip()
            where = f"from {_say('Apple Reminders')}{f' (list “{lst}”)' if lst else ''}"
    once = " — this occurrence only; the rest of the series stays" if recurring else ""
    verb = "Cancel" if native == "calendar" else "Delete"
    return {"row": c, "group": group, "calendar": calendar, "recurring": recurring, "native": native,
            "preview": f"{verb}: {c['title']} — {_when_words(c)}, {where}{once}.{notice}"}


def prepare_event_cancel(args: dict) -> dict:
    """Resolve a cancel_event call once, before its confirmation card.

    {"error": text} (no card: the text is the tool result) or {"preview": the card line,
    "binding": the exact item the approved call may remove}."""
    plan = cancel_plan(str(args.get("title") or ""), str(args.get("when_iso") or ""),
                       when=str(args.get("when") or ""))
    if "error" in plan:
        return {"error": plan["error"]}
    row = plan["row"]
    return {"preview": plan["preview"],
            "binding": {"id": row["id"], "title": row["title"], "when_ts": row.get("when_ts")}}


# The item the user confirmed, set by the agent loop around the approved call (see
# prepare_event_cancel). cancel_event then removes it only while the same title still
# resolves to exactly that item, so the card and the delete can't name different things.
_CANCEL_BINDING: contextvars.ContextVar[dict | None] = contextvars.ContextVar("event_cancel_binding", default=None)


@contextlib.contextmanager
def bound_event_cancel(binding: dict | None):
    token = _CANCEL_BINDING.set(binding)
    try:
        yield
    finally:
        _CANCEL_BINDING.reset(token)


@register(
    "cancel_event",
    "Cancel or delete ONE event or reminder by part of its title (no search first); also "
    "removed from Calendar or Apple Reminders (one occurrence of a repeat). Move an event: "
    "update_event. Finish a reminder: complete_reminder. Delete many reminders: clear_reminders.",
    {"type": "object",
     "properties": {
         "title": {"type": "string",
                   "description": "the event/reminder to cancel (any distinctive part of its title)"},
         "when": {"type": "string",
                  "description": "its CURRENT time in words (e.g. 'tomorrow at 3pm'), only to pick one of several same-titled items"},
         "when_iso": {"type": "string",
                      "description": "its CURRENT local start, only to pick one of several same-titled items"},
     },
     "required": ["title"]},
    category="calendar_write",
)
async def cancel_event(title: str, when_iso: str = "", when: str = "") -> str:
    plan = cancel_plan(title, when_iso, when=when)
    if "error" in plan:
        return not_done(plan["error"])
    c = plan["row"]
    binding = _CANCEL_BINDING.get()
    if binding is not None and (
            binding.get("id") != c.get("id") or _norm_title(binding.get("title")) != _norm_title(c["title"])
            or (binding.get("when_ts") is None) != (c.get("when_ts") is None)
            or (c.get("when_ts") is not None and abs(float(binding["when_ts"]) - float(c["when_ts"])) >= 1)):
        return not_done(f"(couldn't cancel “{binding.get('title')}”: it changed after you confirmed. "
                        "Nothing was cancelled.)")
    if plan["native"] == "google_tasks":
        from service import google_tasks_source as T
        _, message = await T.delete(c)
        return message
    from service.assistant.hub import hub
    error = await _retire(c)
    if error:
        return f"(error: {error})"
    await hub.publish({"type": "changed"})
    when = _when_words(c)
    if plan["native"] == "calendar":
        cal = plan["calendar"] or {}
        once = " Only this occurrence was removed; the rest of the series is unchanged." if plan["recurring"] else ""
        sent = (" Calendar sent its invitees the cancellation." if int(cal.get("invitee_count") or 0) else "")
        return f"Cancelled “{c['title']}” ({when}). It was removed from Calendar.{once}{sent}"
    if plan["native"] == "reminders":
        return f"Cancelled “{c['title']}” ({when}). It was deleted from {_say('Apple Reminders')}."
    return (f"Cancelled “{c['title']}” ({when}) in Harbor. It had {_say('no Calendar or Apple Reminders copy')}, "
            "so nothing else changed.")


def _google_read_only(row: dict) -> bool:
    """A Google Calendar event read over the web, which a Mac can only read. On Linux
    Harbor can write there too, and the row's own writable flag says whether it may."""
    return not hostplatform.IS_LINUX and str(row.get("source_id") or "").startswith("gcal:")


def _read_only_calendar_row(c: dict) -> dict | None:
    """The calendar row of this item (or its collapsed twins) that this Mac can't
    change: a subscribed/read-only EventKit calendar (writable=0), or a Google
    Calendar event read over the API (source_id gcal:..., never in EventKit)."""
    ids = [c.get("id")] + list(c.get("duplicate_ids") or [])
    for cid in ids:
        row = c if cid == c.get("id") else assistant_store.get(cid)
        if not row or row.get("source") != "calendar":
            continue
        if _google_read_only(row):
            return row
        with assistant_store.transaction(write=False) as db:
            flag = db.execute("SELECT writable FROM calendar_event_writable WHERE commitment_id=?",
                              (cid,)).fetchone()
        if flag is not None and not flag["writable"]:
            return row
    return None


def _calendar_cancel_check(row: dict) -> tuple[dict | None, str]:
    """(the synced occurrence to cancel with the invitee count to send, why not or "").

    The Day tab's rules (checkin.cancel_block_reason): never a read-only calendar or
    someone else's event, and with invitees only when the user organizes it. An
    invitee count not synced yet is sent as 0: the app compares it with the live
    event and refuses on any difference, so an event with invitees is never cancelled
    on a guess, and an event Harbor just created (none) can be undone before the next
    sync."""
    from service.assistant.checkin import cancel_block_reason
    if _google_read_only(row):
        return None, (f"“{row['title']}” is a Google Calendar event Harbor reads over the web; it "
                      "can't be changed from this Mac. Nothing was cancelled.")
    occurrence = assistant_store.calendar_occurrence(row["source_id"], row["when_ts"])
    if occurrence is None:
        return None, f"“{row['title']}” is no longer in your synced Calendar; nothing was cancelled."
    if occurrence["invitee_count"] is None:
        occurrence = {**occurrence, "invitee_count": 0}
    if (reason := cancel_block_reason(occurrence)):
        return None, f"{reason.rstrip('.')}. Nothing was cancelled."
    return occurrence, ""


async def _cancel_calendar_row(row: dict) -> str | None:
    """Cancel one exact synced Calendar occurrence through the app's verified path (the
    same one the Day tab's Cancel uses): the app finds it by identifier AND start, checks
    it still has this title and invitee count, refuses a read-only calendar or someone
    else's event, removes only this occurrence, and reads back that it is gone. None on a
    verified result, else why not."""
    if not row.get("source_id") or row.get("when_ts") is None:
        return "Calendar identity is incomplete; cancellation was not confirmed."
    occurrence, reason = _calendar_cancel_check(row)
    if reason:
        return reason
    from service.assistant.outbox import request as app_request
    result = await app_request("cancel_calendar_event", {
        "source_id": occurrence["source_id"], "expected_title": occurrence["title"],
        "expected_start_ts": occurrence["when_ts"], "invitee_count": occurrence["invitee_count"]})
    if result.get("ok") is not True:
        if result.get("status") == "unknown":
            return (f"Calendar did not confirm whether “{row['title']}” was cancelled. Check Calendar "
                    "before trying again")
        return str(result.get("error") or "Calendar did not confirm the cancellation").rstrip(". ")
    return None


async def _retire(c: dict) -> str | None:
    """Remove one commitment everywhere it exists.

    `upcoming`/`history` collapse a commitment that exists under two sources
    into one row (the manual row of a reminder Harbor mirrored into
    Reminders.app, say) — retire every row of that group, or the shadowed twin
    simply becomes visible again and the cancellation looks like it silently
    failed.
    """
    group = _cancel_group(c)
    if sum(row["source"] in {"calendar", "reminders"} for row in group) > 1:
        return "Several native records share this item; select one exact record before cancelling."
    # Native writes finish first. A failure cannot retire the local twin or
    # claim the whole group was cancelled. The verified native receipt marks the
    # synced row dismissed (AssistantStore.complete_calendar_action).
    from service.assistant.outbox import request as app_request
    for row in group:
        if row["source"] == "calendar":
            if (error := await _cancel_calendar_row(row)):
                return error
        elif row["source"] == "reminders":
            if not row.get("source_id") or row.get("when_ts") is None:
                return "Reminders identity is incomplete; cancellation was not confirmed."
            result = await app_request("delete_reminder", {
                "source_id": row["source_id"], "expected_title": row["title"],
                "expected_due_ts": row["when_ts"], **expected_date_fields(row)})
            if result.get("ok") is not True:
                return str(result.get("error") or "Reminders cancellation was not confirmed")
    for row in group:
        if row["source"] == "calendar":
            # The verified receipt has already dismissed this occurrence, before the
            # request returned (assistant_action_result records it first).
            continue
        elif row["source"] == "manual":
            assistant_store.delete(row["id"])
        else:
            # A synced source re-inserts its rows wholesale on the next
            # sync_source, so deleting would only last until then; 'dismissed'
            # is preserved across syncs by design (see the ON CONFLICT clause),
            # and survives the round trip even if the app's own delete races
            # the next sync. Once the upstream item is gone, sync_source prunes
            # the row outright.
            assistant_store.set_status(row["id"], "dismissed")


def past_due_matching(query: str = "", days: int = 365) -> list[dict]:
    """Past-due commitments, newest first, optionally filtered by title.

    Shared by clear_past_reminders and by the confirmation preview the agent
    loop builds for it — the card has to list the SAME items the call will
    actually clear, so both read through here rather than each doing their own
    filtering.
    """
    # Includes reminders the stale policy hides: "clear my old reminders" is exactly how
    # they should leave, and the confirmation card reads through this same helper.
    items = assistant_store.history(days=max(1, min(int(days or 365), 3650)), include_stale=True)
    # Reminders only. A Calendar event is not a reminder, and neither is the Calendar
    # twin of one (same title and minute): neither is listed nor cancelled.
    kept = []
    for c in items:
        if c.get("source") == "calendar":
            continue
        if "calendar" in (c.get("duplicate_sources") or []):
            twins = [(i, s) for i, s in zip(c.get("duplicate_ids") or [],
                                            c.get("duplicate_sources") or []) if s != "calendar"]
            c = {k: v for k, v in c.items() if k not in ("duplicate_ids", "duplicate_sources")}
            if twins:
                c["duplicate_ids"] = [i for i, _ in twins]
                c["duplicate_sources"] = [s for _, s in twins]
        kept.append(c)
    items = kept
    q = (query or "").lower().strip()
    if q:
        items = [c for c in items if q in c["title"].lower()]
    return items


@register(
    "clear_past_reminders",
    "Delete the user's PAST-DUE reminders (not events) in one go — everything "
    "whose time has already gone by. This is the tool for 'delete my old "
    "reminders', 'clear out my past due stuff', 'get rid of the overdue "
    "ones'. Do NOT call cancel_event over and over for that: it takes one "
    "title at a time and there are often dozens. Pass `query` only to narrow "
    "it to matching titles. Nothing upcoming is touched, and the user "
    "sees the full list and confirms before anything is deleted.",
    {"type": "object",
     "properties": {
         "query": {"type": "string",
                   "description": "optional — only clear past items whose "
                                  "title contains this text. Omit to clear "
                                  "all past-due items."},
         "days": {"type": "integer",
                  "description": "how far back to reach, in days (default 365)"},
         "expected_ids": {"type": "array", "items": {"type": "string"},
                          "description": "leave out: Harbor sets the ids the confirmation card shows"},
     },
     "required": []},
    # calendar_write, so it inherits _ALWAYS_CONFIRM_CALENDAR and the
    # never-grantable rule. A bulk irreversible delete is the last thing that
    # should ever be pre-approvable.
    category="calendar_write",
)
async def clear_past_reminders(query: str = "", days: int = 365,
                               expected_ids: list[str] | None = None) -> str:
    items = past_due_matching(query, days)
    if expected_ids is not None:
        # The agent loop binds the call to the items its card listed. Every
        # minute the card is open, more items go past due, and a sync can bring
        # some in; then the set differs and nothing is deleted.
        expected = {str(value) for value in expected_ids if value}
        actual = {str(item.get("id") or "") for item in items}
        if actual != expected:
            return ("(error: the past-due set changed after preview; nothing was "
                    "deleted. Ask the user to review the updated list.)")
    if not items:
        return ("Nothing past-due to clear"
                + (f" matching {query!r}" if query else "") + ".")
    from service.assistant.hub import hub
    for done, c in enumerate(items):
        error = await _retire(c)
        if error and done:
            # The items before this one are already gone: say so.
            await hub.publish({"type": "changed"})
            return (f"(error: stopped before completing all removals: {error.rstrip('. ')}. "
                    f"{done} of {len(items)} past-due item(s) were already cleared.)")
        if error:
            return f"(error: stopped before completing all removals: {error})"
    await hub.publish({"type": "changed"})
    return (f"Cleared {len(items)} past-due item(s)"
            + (f" matching {query!r}" if query else "") + ".")


_REMINDER_SOURCES = frozenset({"manual", "reminders"})
# A Harbor-only record has no Apple copy to reconcile against, so deleting the
# reminder in Reminders.app never retires it. Once it is this far overdue it is
# kept (clear_reminders / clear_past_reminders still see it) but no longer
# listed as a current reminder by a read.
STALE_HARBOR_ONLY_DAYS = 14
_REMINDER_SCOPES = frozenset({"today", "tomorrow", "past_due", "upcoming", "all"})
_LISTING_WORDS = frozenset({"all", "*", "any", "everything", "reminder", "reminders", "my reminders",
                            "tasks", "task", "to-dos", "todos", "to do", "todo", "due", "due soon",
                            "upcoming", "overdue", "open", "pending", "incomplete"})


def reminders_matching(scope: str = "all", query: str = "",
                       *, now: float | None = None, include_stale: bool = False,
                       listing_words: bool = False) -> list[dict]:
    """Active Harbor/Reminders.app items in a deterministic time scope.

    Calendar events are excluded. A Harbor reminder can carry a task-like kind,
    so source provenance—not the display kind—is the safe boundary.

    ``listing_words=True`` is for READS only: a query like "all", "tasks" or "todo"
    then means "list them", not a title. A removal (clear_reminders and its
    confirmation preview) keeps the words literal, so "clear my todo reminders"
    never widens into deleting every reminder.
    """
    scope = (scope or "all").strip().lower()
    if scope not in _REMINDER_SCOPES:
        return []
    now = time.time() if now is None else float(now)
    local_now = datetime.fromtimestamp(now)
    today = local_now.replace(hour=0, minute=0, second=0, microsecond=0)

    if scope == "today":
        start, end = today.timestamp(), (today + timedelta(days=1)).timestamp()
    elif scope == "tomorrow":
        start = (today + timedelta(days=1)).timestamp()
        end = (today + timedelta(days=2)).timestamp()
    elif scope == "past_due":
        start, end = None, now
    elif scope == "upcoming":
        start, end = now, None
    else:
        start = end = None

    items = assistant_store.active_between(start, end, include_stale=include_stale)
    items = [c for c in items
             if c.get("source") in _REMINDER_SOURCES
             or bool(_REMINDER_SOURCES & set(c.get("duplicate_sources") or []))]
    needle = (query or "").strip().lower()
    # "all", "*" or "everything" from the model means list them all, not a
    # reminder titled "all" (2026-10-29 Ask run: "you have no reminders").
    if listing_words and needle in _LISTING_WORDS:
        needle = ""
    if needle:
        items = [c for c in items if needle in (c.get("title") or "").lower()]
    return items


def _split_stale_harbor_only(items: list[dict], now: float | None = None
                             ) -> tuple[list[dict], list[dict]]:
    """(kept, long-overdue Harbor-only records), in input order."""
    cutoff = (time.time() if now is None else float(now)) - STALE_HARBOR_ONLY_DAYS * 86400
    kept, older = [], []
    for item in items:
        sources = {str(item.get("source") or "")} | set(item.get("duplicate_sources") or [])
        harbor_only = "manual" in sources and not ({"reminders", "calendar"} & sources)
        (older if harbor_only and float(item.get("when_ts") or 0) < cutoff else kept).append(item)
    return kept, older


def _drop_stale_harbor_only(items: list[dict], now: float | None = None
                          ) -> tuple[list[dict], int]:
    """Split off long-overdue Harbor-only records; return (kept, hidden count)."""
    kept, older = _split_stale_harbor_only(items, now)
    return kept, len(older)


_UNDATED_NOT_INCLUDED = ("Reminders without a due date were not included in the latest read, "
                         "so none are listed or verified.")


def _undated_report(query: str, scope: str) -> tuple[str, str]:
    """(section, caveat) for the incomplete Apple reminders that have no due date.

    The stored list is only believed when it was written from the very native snapshot
    the Reminders receipt records as the latest one. Otherwise (never received, or a
    later read left it behind) nothing from it is listed and the caveat says so. A list
    the app had to cut at its cap is reported as "k of N", never as exhaustive. They belong
    to no time window, so only scope 'all' lists them; a narrower scope counts them.
    """
    view, rows = assistant_store.undated_listing(query)
    if view["freshness"] != "current":
        return "", _UNDATED_NOT_INCLUDED
    truncated = view["status"] == "truncated"
    stored, total = view["stored"], view["total"]
    plural = lambda n: "s" if n != 1 else ""  # noqa: E731
    if scope == "all":
        if rows:
            lines = [f"- {item['title']}" + (f" ({item['context']})" if item.get("context") else "")
                     for item in rows]
            header = (_say("Apple Reminders with no due date (incomplete)")
                      + (f", showing {stored} of {total}; the rest were not synced:" if truncated else ":"))
            return header + "\n" + "\n".join(lines), ""
        if truncated:
            return "", (f"No match among the {stored} of {total} reminders with no due date that "
                        f"were synced; the other {total - stored} were not checked.")
        return "", ""
    if not truncated:
        count = len(rows)
        if not count:
            return "", ""
        return (f"{count} incomplete {_say('Apple reminder')}{plural(count)} with no due date "
                f"{'are' if count != 1 else 'is'} not in this time window; ask for all reminders to see "
                f"{'them' if count != 1 else 'it'}."), ""
    if not (query or "").strip():
        return (f"{total} incomplete {_say('Apple reminder')}{plural(total)} with no due date "
                f"{'are' if total != 1 else 'is'} not in this time window; ask for all reminders to see "
                f"{'them' if total != 1 else 'it'}."), ""
    return (f"{len(rows)} of the {stored} synced reminders with no due date match (of {total} in all); "
            "they are not in this time window; ask for all reminders to see them."), ""


def _stale_note(hidden: int) -> str:
    if not hidden:
        return ""
    return (f"\n{hidden} older Harbor-only record{'s' if hidden != 1 else ''} overdue by more "
            f"than {STALE_HARBOR_ONLY_DAYS} days {'are' if hidden != 1 else 'is'} not listed "
            + _say("(no Apple Reminders copy is confirmed). Ask to clear past-due items to remove them."))


def _older_harbor_section(items: list[dict]) -> str:
    """A direct read lists the long-overdue Harbor-only records too, apart and labelled."""
    if not items:
        return ""
    lines = [f"- {item['title']} — {datetime.fromtimestamp(float(item['when_ts'])):%a %b %-d, %Y at %-I:%M %p}"
             for item in items]
    return (f"\nOlder Harbor-only records, overdue by more than {STALE_HARBOR_ONLY_DAYS} days "
            + _say("(no Apple Reminders copy is confirmed; Harbor no longer brings them up on its own). Ask to "
                   "clear past-due items to remove them:\n") + "\n".join(lines))


def _quiet_reminders(scope: str, query: str, shown: list[dict]) -> list[dict]:
    """Reminders in scope that the stale-reminder policy keeps out of briefs, nudges and
    plans (a week or more overdue, never marked Keep). A direct read still lists them."""
    shown_ids = {item.get("id") for item in shown}
    return [item for item in reminders_matching(scope, query, include_stale=True, listing_words=True)
            if item.get("id") not in shown_ids]


def _quiet_undated(query: str, scope: str) -> str:
    """Undated Apple reminders a week old or more that the stale policy keeps quiet."""
    if scope != "all":
        return ""
    try:
        view, rows = assistant_store.undated_listing(query, policy_hidden=True)
    except Exception:  # noqa: BLE001
        return ""
    if view.get("freshness") != "current" or not rows:
        return ""
    lines = [f"- {item['title']}" + (f" ({item['context']})" if item.get("context") else "")
             for item in rows]
    return (_say("Older Apple Reminders with no due date (a week old or more and not marked Keep; "
                 "Harbor no longer brings them up on its own, but they are still open):\n") + "\n".join(lines))


# "important", "urgent" or "priority" from the model is a request to see what needs
# attention, not a title word. Apple's priority and flag are not part of the synced
# reminder rows, so the browse is by due time: overdue first, then due soon, plus any
# reminder whose title carries the word itself.
_PRIORITY_WORDS = frozenset({
    "important", "urgent", "priority", "priorities", "high priority", "high-priority",
    "important reminders", "urgent reminders", "priority reminders", "important tasks",
    "urgent tasks", "most important", "critical", "asap", "flagged", "pressing"})
PRIORITY_SOON_DAYS = 3


def _is_priority_browse(query: str) -> bool:
    return (query or "").strip().lower() in _PRIORITY_WORDS


# A time word passed as the query is a time scope, not a title: "overdue" listed
# every reminder and the model called them all overdue (0.5.0 dev8 audit).
_OVERDUE_WORDS = frozenset({"overdue", "past due", "past-due", "late", "missed"})
_DUE_SOON_WORDS = frozenset({"due soon", "due", "upcoming", "coming up", "soon", "next"})
DUE_SOON_DAYS = 7


def _reminder_query_scope(query: str, scope: str) -> tuple[str, str, int | None]:
    """(query, scope, horizon in days) with a time word in the query applied as a
    scope: "overdue" → past_due, "due soon" → upcoming within DUE_SOON_DAYS."""
    needle = (query or "").strip().lower()
    if needle in _PRIORITY_WORDS:
        return "", scope, None
    if (scope or "all").strip().lower() == "all":
        if needle in _OVERDUE_WORDS:
            return "", "past_due", None
        if needle in _DUE_SOON_WORDS:
            return "", "upcoming", DUE_SOON_DAYS
    return query, scope, None


@register(
    "search_reminders",
    "The user's to-dos, tasks and reminders: open, pending, overdue, due soon. Leave query "
    "empty to list them; set it only to words from a reminder's title (never 'due', 'tasks' "
    "or a date; 'urgent' lists overdue/due). Searches Apple Reminders, Google Tasks and retained Harbor-only records by title, overdue "
    "included; calendar events are excluded. A Harbor-only record may mirror a deleted Apple "
    "item: show it separately, never as a current Apple item. Source labels do not say who "
    "created a reminder. Brief to-dos from email, texts and notes are listed apart; they are not "
    "reminders. Only to list or look up: update_reminder, complete_reminder and "
    "cancel_event match by title themselves.",
    {"type": "object",
     "properties": {
         "query": {"type": "string", "description": "title words to match; empty lists every reminder in scope"},
         "scope": {"type": "string",
                   "enum": ["today", "tomorrow", "past_due", "upcoming", "all"],
                   "description": "time scope; all includes overdue active reminders"},
     },
     "required": []},
    category="assistant_read",
    aliases=["when is my vaccine reminder", "find my dentist reminder",
             "what does my reminder say"],
)
async def search_reminders(query: str = "", scope: str = "all") -> str:
    text = await _search_reminders(query, scope)
    google = await _google_tasks_section(query, scope)
    brief = _reminders_brief(query, scope)
    return text + ("\n\n" + google if google else "") + ("\n\n" + brief if brief else "")


async def _google_tasks_section(query: str, scope: str) -> str:
    """The owner's Google Tasks in the same scope: the second back end of one to-do
    list (service/google_tasks_source.py). A bounded refresh first; the cached copy
    answers when Google is slow."""
    from service import google_tasks_source as T
    from service.tools.self_send import turn_text
    try:
        await T.refresh_if_stale()
        priority_word = (query or "").strip() if _is_priority_browse(query) else ""
        words, normalized, horizon = _reminder_query_scope(query, scope)
        # "my Google tasks" names the back end, not a title.
        asked = T.asked_about_google(turn_text(), query)
        words = re.sub(r"\b(?:in\s+|on\s+|my\s+)?(?:google|gtasks?)(?:\s+tasks?)?\b", " ", words or "", flags=re.I).strip()
        if (words or "").strip().lower() in _LISTING_WORDS:
            words = ""
        normalized = (normalized or "all").strip().lower()
        return T.search_section(words, normalized if normalized in _REMINDER_SCOPES else "all", horizon,
                                asked_google=asked, priority_word=priority_word,
                                soon_days=PRIORITY_SOON_DAYS)
    except Exception as exc:  # noqa: BLE001 — never hide the Apple answer behind it
        return f"Google Tasks couldn't be read just now ({type(exc).__name__}); none are listed."


def _reminders_brief(query: str, scope: str) -> str:
    """The Brief's open to-dos from mail, texts and notes in the same scope.
    They are not reminders: listed apart, and no reminder tool changes them."""
    from service.tools import proactive_tools
    query, scope, horizon = _reminder_query_scope(query, scope)
    now = time.time()
    today_start, today_end = _local_day_bounds(now)
    window = {"start": now, "end": now + (horizon or 14) * 86400}
    if scope in ("today", "tomorrow"):
        bounds = (today_start, today_end) if scope == "today" else _local_day_bounds(today_end + 1)
        window = {"start": max(bounds[0], today_start), "end": bounds[1]}
    elif scope == "past_due":
        window = {"overdue_before": today_start}
    elif scope == "all":
        window = {"start": now, "end": now + 60 * 86400, "overdue_before": today_start, "undated": True}
    return proactive_tools.brief_block(now, query=query, note="not reminders; reminder tools cannot change them",
                                       **window)


async def _search_reminders(query: str, scope: str) -> str:
    priority_word = (query or "").strip() if _is_priority_browse(query) else ""
    query, scope, horizon = _reminder_query_scope(query, scope)
    from service.assistant.sync_status import ensure_sources
    readiness = await ensure_sources(("reminders",), timeout_seconds=4.0)
    state = next((source["state"] for source in readiness["sources"]
                  if source["id"] == "reminders"), "unavailable")
    if state == "unavailable":
        rows = [source for source in readiness["sources"] if source["id"] == "reminders"]
        notice = (_say("Harbor could not check Apple Reminders. ") + _access_fixes(rows)
                  + _say("No Apple Reminders item is listed or verified."))
    elif not readiness.get("reminders_fresh", True):
        notice = _say("I haven't received a current Reminders read yet, so no Apple "
                  "Reminders item is listed or verified. Try again in a moment.")
    elif state != "ready":
        notice = _say("Apple Reminders is still syncing or waiting for access, so no "
                  "Apple Reminders item is listed or verified yet. Try again in a moment.")
    else:
        notice = ""
    # Harbor's own records remain searchable while Apple Reminders cannot be
    # verified; only the native snapshot is withheld.
    shown = reminders_matching(scope, query, listing_words=True)
    # The stale-reminder policy keeps these out of briefs and nudges; a read lists them.
    quiet = _quiet_reminders(scope, query, shown)
    if notice:
        quiet = _without_withheld_sources(quiet, {"reminders"})
    items, older = _split_stale_harbor_only(shown)
    if horizon is not None:
        cutoff = time.time() + horizon * 86400
        items = [c for c in items if float(c.get("when_ts") or 0) <= cutoff]
        quiet = [c for c in quiet if float(c.get("when_ts") or 0) <= cutoff]
    priority_note = ""
    if priority_word:
        soon = time.time() + PRIORITY_SOON_DAYS * 86400
        needle = priority_word.lower()

        def pressing(c: dict) -> bool:
            return (float(c.get("when_ts") or 0) <= soon
                    or needle in (c.get("title") or "").lower())
        items = [c for c in items if pressing(c)]
        priority_note = (f"Asked for {priority_word!r} reminders: {_say("Apple Reminders'")} priority and flag "
                         "are not synced to Harbor, so this lists what is overdue or due in the next "
                         f"{PRIORITY_SOON_DAYS} days (plus any titled {priority_word!r}), soonest first.")
    stale_note = _older_harbor_section(older)
    if quiet:
        quiet_lines = [f"- {c['title']} — {datetime.fromtimestamp(float(c['when_ts'])):%a %b %-d, %Y at %-I:%M %p}"
                       for c in quiet]
        stale_note += ("\nOverdue a week or more and not marked Keep (Harbor no longer brings these "
                       "up on its own, but they are still open):\n" + "\n".join(quiet_lines))
    if notice:
        items = _without_withheld_sources(items, {"reminders"})
        harbor_lines = []
        for item in items:
            when = datetime.fromtimestamp(float(item["when_ts"]))
            harbor_lines.append(f"- {item['title']} — {when:%a %b %-d, %Y at %-I:%M %p}")
        if not harbor_lines:
            return notice + f"\nNo Harbor-only reminder record matches {query!r}." + stale_note
        return (notice + _say("\nHarbor-only records (Apple copy not confirmed because "
                              "Apple Reminders couldn't be checked; they may still be active):\n")
                + "\n".join(harbor_lines) + stale_note)
    undated_section, undated_caveat = _undated_report(query, scope)
    if priority_word and undated_section and scope == "all":
        # Nothing undated is due, so none is pressing by time; count them instead of
        # burying the overdue and due-soon ones under the whole undated list.
        count = undated_section.count("\n- ")
        undated_section = (f"{count} {_say('Apple reminder')}{'s' if count != 1 else ''} with no due date "
                           f"{'are' if count != 1 else 'is'} not listed here; ask for all reminders "
                           f"to see {'them' if count != 1 else 'it'}.")
    elif not notice:
        quiet_undated = _quiet_undated(query, scope)
        if quiet_undated:
            stale_note += "\n" + quiet_undated
    filtered = ("Only reminders already overdue (due before now) are listed." if scope == "past_due"
                and not query else f"Only reminders due in the next {horizon} days are listed."
                if horizon is not None else "")
    if not items and not undated_section and filtered:
        return ("A current Reminders read found " + ("no overdue reminders." if scope == "past_due"
                else f"nothing due in the next {horizon} days.") + stale_note)
    if not items and not undated_section:
        return (f"A current Reminders read found no active match for {query!r}"
                + (" among reminders with a due date" if undated_caveat else "") + ". "
                "An older remembered item does not establish a current reminder."
                + (("\n" + undated_caveat) if undated_caveat else "") + stale_note)
    native_lines, harbor_lines = [], []
    for item in items:
        sources = {str(item.get("source") or "")}
        sources.update(str(value) for value in item.get("duplicate_sources") or [])
        when = datetime.fromtimestamp(float(item["when_ts"]))
        line = f"- {item['title']} — {when:%a %b %-d, %Y at %-I:%M %p}"
        (native_lines if "reminders" in sources else harbor_lines).append(line)
    sections = [_say("A fresh Apple Reminders read supersedes older remembered claims. ")
                + "These lists describe storage, not who created an item."]
    if priority_note:
        sections.append(priority_note)
    if filtered:
        sections.append(filtered)
    sections.append(_say("Apple Reminders incomplete-item matches:\n") +
                    ("\n".join(native_lines) if native_lines else
                     "None with a due date." if undated_section else "None."))
    if undated_section:
        sections.append(undated_section)
    if harbor_lines:
        sections.append(_say("Harbor-only records, kept for review: these are not "
                             "verified active Apple Reminders items. Some may be older "
                             "Apple mirrors and others live Harbor reminders. Do not "
                             "delete them without exact user selection.\n")
                        + "\n".join(harbor_lines))
    if undated_caveat:
        sections.append(undated_caveat)
    return "\n".join(sections) + stale_note


@register(
    "clear_reminders",
    "Delete active Harbor/Reminders.app reminders in one explicit time scope: 'today', "
    "'tomorrow', 'past_due' (overdue), 'upcoming' (future), or 'all' only when the user "
    "explicitly asks for every reminder. Calendar events are excluded; timers and alarms are "
    "manage_timers. The user sees the exact list and confirms first.",
    {"type": "object",
     "properties": {
         "scope": {"type": "string",
                   "enum": ["today", "tomorrow", "past_due", "upcoming", "all"],
                   "description": "which active reminders to delete"},
         "query": {"type": "string",
                   "description": "optional title text to narrow within the scope"},
         "expected_ids": {"type": "array", "items": {"type": "string"},
                          "description": "optional typed-plan guard: the exact visible reminder ids approved for deletion"},
     },
     "required": ["scope"]},
    category="calendar_write",
    aliases=["delete my reminders for today", "clear all of my reminders",
             "remove tomorrow's reminders", "delete every active reminder"],
)
async def clear_reminders(scope: str, query: str = "",
                          expected_ids: list[str] | None = None) -> str:
    normalized = (scope or "").strip().lower()
    if normalized not in _REMINDER_SCOPES:
        return ("(error: scope must be today, tomorrow, past_due, upcoming, "
                "or all — no reminders were deleted.)")
    # A removal reaches reminders the stale policy hides; the confirmation previews in
    # agent/loop.py read with the same flag, so the card and the deletion agree.
    items = reminders_matching(normalized, query, include_stale=True)
    label = normalized.replace("_", " ")
    if expected_ids is not None:
        expected = {str(value) for value in expected_ids if value}
        actual = {str(item.get("id") or "") for item in items}
        if actual != expected:
            return ("(error: the selected reminder set changed after preview; "
                    "no reminders were deleted. Ask the user to review the updated list.)")
    if not items:
        return (f"No active reminders found for {label}"
                + (f" matching {query!r}" if query else "") + ".")
    from service.assistant.hub import hub
    for c in items:
        # Retire only the reminder rows of a collapsed group: a Calendar event
        # that shares a reminder's title and minute is not a reminder.
        twins = [i for i in c.get("duplicate_ids") or []
                 if (row := assistant_store.get(i)) and row.get("source") != "calendar"]
        error = await _retire({**c, "duplicate_ids": twins})
        if error:
            return f"(error: stopped before completing all removals: {error})"
    await hub.publish({"type": "changed"})
    return (f"Cleared {len(items)} reminder(s) for {label}"
            + (f" matching {query!r}" if query else "") + ".")


