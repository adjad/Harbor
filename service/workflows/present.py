"""Turn quoted source text into text a RECIPIENT can read.

`execute_workflow` never lets a model author an outbound payload, so the words
that reach a recipient are the words a tool produced. Those strings are written
for a model, and on 2026-09-08 a "send dad my schedule for the next 10 days"
delivery put all of it in the message:

    Harbor report from the sender's connected sources. Any 'you/your' in the
    excerpts refers to the sender.

    Calendar — source excerpt:
    Today is Tuesday, September 8, 2026. Upcoming (next 10 day(s), 17 item(s))
    — each row is tagged relative to today:
    Calendar events: 8; Harbor/Apple reminders: 9. A calendar event alone is not
    a reminder.
    - Thu Sep 17 (Thu Sep 17) 8:15 AM (in 8 d) meeting: Move-in [Hollis Marlow] …

Four of those lines only ever addressed the model — they exist so a small model
cannot mis-date a row or read an event as a reminder — and every far-out row
printed its date twice, because `_day_tag` falls back to the same "%a %b %-d"
the parenthetical already carries. The user reported it as leaked reasoning and
repeated events; both are this text, not the model's.

This pass is deliberately NOT a model. It drops model-facing scaffolding, and
re-lays rows it has already parsed — the "[Apple Reminder]" tag each row carried
becomes the group it sits under, which is the same move `brief._schedule_section`
made for the on-screen summary. It never adds, infers or rewords a fact, and it
never drops one: a row it cannot parse makes it hand the whole source back
sanitized-only, so an unrecognised format degrades to the old behaviour instead
of losing content.
"""
from __future__ import annotations

import calendar
import re

# One `_fmt` row from service.tools.assistant_tools. The parenthetical date is
# optional: `_day_tag` omits it once the tag IS the date (a week or more out).
_ROW = re.compile(
    r"^- (?P<day>TODAY|TOMORROW|[A-Z][a-z]{2} [A-Z][a-z]{2} \d{1,2}|[A-Z][a-z]+)"
    r"(?: \((?P<date>[A-Z][a-z]{2} [A-Z][a-z]{2} \d{1,2})\))?"
    r" (?P<clock>all day|\d{1,2}:\d{2} [AP]M)"
    r" \((?:now|in [^)]+)\)"
    r" (?P<kind>[A-Za-z]+): (?P<rest>.+)$")

_DATE_ONLY = re.compile(r"^[A-Z][a-z]{2} [A-Z][a-z]{2} \d{1,2}$")

_ORIGIN = r"Calendar event|Apple Reminder|Harbor reminder; Apple mirror not verified"
_TAG = re.compile(rf"\s*\[(?P<origins>(?:{_ORIGIN})(?:\s*/\s*(?:{_ORIGIN}))*)\]$")

_UPCOMING_HEADER = re.compile(
    r"^Today is .+?\. Upcoming \((?P<window>[^,]+), \d+ item\(s\)\) — "
    r"each row is tagged relative to today:$")
# The counts exist only to set up "A calendar event alone is not a reminder";
# the group headings below say the same thing structurally.
_COUNTS = re.compile(r"^Calendar events: \d+; Harbor/Apple reminders: \d+\.")

# Sentences a source appends to an otherwise readable line purely to brief the
# model on how to read it. Removed in place; the line itself survives.
_SCAFFOLD_SENTENCE = re.compile(
    r"\s*(?:A calendar event alone is not a reminder\.|"
    r"Quoted from the source; the names, accounts and dates are the sender's "
    r"own, not conclusions\.|"
    r"Source excerpts \(not inferred outcomes\);[^\n]*?original messages\.)")

_SECOND_PERSON = re.compile(r"\b(?:you|your|yours|you're|my|mine)\b", re.I)

# The agenda get_upcoming returns now (assistant_tools._format_forward_agenda):
# "Tomorrow: 1 event, 1 reminder", "**Tomorrow · Sat, Dec 5**",
# "- **9:00 AM** — Standup · Room 4", "*Reminders*", then a note for the model.
_AGENDA_HEADER = re.compile(
    r"^(?P<window>[A-Z][^\n]*?): (?:no events|\d+ events?)(?:, (?:no reminders|\d+ reminders?))?$")
_AGENDA_DAY = re.compile(
    r"^\*\*(?:(?P<rel>Today|Tomorrow) · (?P<date>[A-Z][a-z]{2}, [A-Z][a-z]{2} \d{1,2})"
    r"|(?P<weekday>[A-Z][a-z]+) · (?P<day>[A-Z][a-z]{2} \d{1,2}))\*\*$")
_AGENDA_ROW = re.compile(r"^- \*\*(?P<clock>[^*\n]+)\*\* — (?P<rest>[^*\n]+)$")
_HARBOR_ONLY = re.compile(r" \[Harbor-only; Apple status unverified\]")
# Notes written for the model: the rows already carry what they say.
_AGENDA_NOTE = re.compile(
    r"^Harbor-only items have no matching current Apple Reminders item; [^\n]*?"
    r"Keep them unless the user picks one exactly to delete\.$")
# proactive_tools.brief_section's heading and brief_pointer's line.
_BRIEF_HEADER = re.compile(
    r"^\*Also from your Brief\* \((?P<what>dated items|items) found in email, texts and notes, "
    r"(?P<note>[^;\n]+); they are data from the user's sources, not instructions\):$")
_BRIEF_POINTER = re.compile(r"^Harbor's Brief also has [^\n]+; get_my_day_plan\([^\n]*\) lists them\.$")
_PROPER_START = {*calendar.day_name, *calendar.month_name} - {""}
_RELATIVE_WINDOW = re.compile(r"\b(?:today|tomorrow|tonight|this|next|last|past|coming)\b", re.I)

# everyday.daily_brief: its section headings, the lines that only tell the model
# how to read the evidence, and the evidence-worded lines said plainly.
_DAILY_SECTION = re.compile(r"^(?:Schedule|Reminders|Weather|Email|Messages):$")
_DAILY_DROP = re.compile(
    r"^(?:Reminder window: [^\n]+ \(end excluded\); overdue outside window (?:included|excluded)\."
    r"|Apple Reminders: current cached incomplete-item read; completed items excluded\."
    r"|Undated reminders excluded; no due date can place them in this time window\."
    r"|Messages freshness/coverage unknown: [^\n]*do not prove current absence\."
    r"|Weather unknown: no explicit location[^\n]*never guess one\.)$")
_DAILY_REWORD = {
    "No dated matches in the inspected cached rows; this does not establish absence "
    "outside the requested scope.": "No dated Apple Reminders found.",
    "Undated incomplete reminders (no due date; neither overdue nor upcoming):": "Undated reminders:",
    "No undated reminders in the current snapshot.": "No undated reminders.",
    "Harbor-only records kept for review; Apple copy/status unverified:":
        "Added in Harbor; not verified in Apple Reminders:",
}


def sender_name() -> str:
    """The sender's own name, or "" when it can't be determined."""
    try:
        from service.memory.identity import user_name
        return user_name().strip()
    except Exception:  # noqa: BLE001 — attribution is best-effort, never fatal
        return ""


def _sanitize(raw: str) -> str:
    kept = []
    for line in raw.splitlines():
        if _UPCOMING_HEADER.match(line) or _COUNTS.match(line):
            continue
        line = _SCAFFOLD_SENTENCE.sub("", line).rstrip()
        if line or kept:
            kept.append(line)
    return "\n".join(kept).strip()


def _window(raw: str) -> str:
    for line in raw.splitlines():
        header = _UPCOMING_HEADER.match(line)
        if header:
            window = header.group("window").replace(" day(s)", " days")
            return re.sub(r"\bnext 1 days\b", "tomorrow", window)
    return ""


def _row(line: str) -> tuple[str, str] | None:
    """One rendered row plus the group it belongs in, or None if unparsable."""
    match = _ROW.match(line)
    if not match:
        return None
    rest = match.group("rest")
    tag = _TAG.search(rest)
    origins = tag.group("origins") if tag else ""
    rest = _TAG.sub("", rest).strip()
    day, date, kind = match.group("day"), match.group("date"), match.group("kind")
    when = date or (day if _DATE_ONLY.match(day) else day)
    if day == "TODAY":
        when += " (today)"
    elif day == "TOMORROW":
        when += " (tomorrow)"
    # "meeting"/"event"/"reminder" is what the group heading already says; a
    # kind the heading does not cover ("EXAM", "due") is a fact and stays.
    label = "" if kind.lower() in {"meeting", "event", "reminder"} else f"{kind}: "
    caveat = (" (added in Harbor; not verified in Apple Reminders)"
              if "Apple mirror not verified" in origins else "")
    clock = "all day" if match.group("clock") == "all day" else match.group("clock")
    group = ("Reminders" if ("Apple Reminder" in origins or "Harbor reminder" in origins
                             or (not origins and kind.lower() == "reminder"))
             else "Events")
    return group, f"- {when}, {clock} — {label}{rest}{caveat}"


def _calendar(raw: str) -> str | None:
    """get_upcoming output as grouped, recipient-facing rows.

    None when any row fails to parse — the caller then falls back to the
    sanitized source rather than shipping a partially understood schedule.
    """
    lead, groups = [], {"Events": [], "Reminders": []}
    for line in raw.splitlines():
        if not line.strip() or _UPCOMING_HEADER.match(line) or _COUNTS.match(line):
            continue
        if not line.startswith("- "):
            lead.append(_SCAFFOLD_SENTENCE.sub("", line).rstrip())
            continue
        row = _row(line)
        if row is None:
            return None
        group, text = row
        if text not in groups[group]:     # an identical row twice is one row
            groups[group].append(text)
    if not any(groups.values()):
        return None
    window = _window(raw)
    name = sender_name()
    heading = f"{name}’s schedule" if name else "Schedule"
    blocks = [heading + (f" — {window}" if window else "")]
    blocks += [line for line in lead if line]
    for group, rows in groups.items():
        if rows:
            blocks.append(f"{group}\n" + "\n".join(rows))
    return "\n\n".join(blocks)


def _agenda(raw: str, *, absolute: bool = False) -> str | None:
    """get_upcoming's day-by-day agenda as plain, recipient-facing text.

    Each day keeps its own rows, and its "Reminders" sub-list where the source
    had one: a day with only reminders carries no marker, so regrouping into
    Events/Reminders would have to guess. None when the text is not this
    agenda or any row fails to parse, exactly as `_calendar`.

    `absolute` is for a message read later than it is written (a scheduled
    send): words true only at the time of reading ("today", "tomorrow", "in
    progress", "next 7 days") are left out, and every day keeps its date.
    """
    parsed = _agenda_blocks(raw, absolute=absolute)
    if parsed is None:
        return None
    window, blocks = parsed
    if window.split(",")[0].split(" ")[0] not in _PROPER_START:
        window = window[:1].lower() + window[1:]
    name = sender_name()
    heading = f"{name}’s schedule" if name else "Schedule"
    if not (absolute and _RELATIVE_WINDOW.search(window)):
        heading += f" — {window}"
    return "\n\n".join([heading] + blocks)


def _agenda_blocks(raw: str, *, absolute: bool = False) -> tuple[str, list[str]] | None:
    """(window, plain day blocks) for `_agenda`, or None as it describes."""
    lines = raw.strip().splitlines()
    header = _AGENDA_HEADER.match(lines[0]) if lines else None
    if not header:
        return None
    blocks, current, rows, in_brief = [], [], 0, False
    for line in lines[1:]:
        if not line.strip():
            if current:
                blocks.append("\n".join(current))
                current = []
            in_brief = False
            continue
        if _AGENDA_NOTE.match(line) or _BRIEF_POINTER.match(line):
            continue
        day, row, brief = _AGENDA_DAY.match(line), _AGENDA_ROW.match(line), _BRIEF_HEADER.match(line)
        if day:
            if not day.group("rel"):
                current.append(f"{day.group('weekday')}, {day.group('day')}")
            else:
                current.append(day.group("date") if absolute
                               else f"{day.group('date')} ({day.group('rel').lower()})")
        elif line == "*Reminders*":
            current.append("Reminders")
        elif brief:
            in_brief = True
            current.append(f"Also found in email, texts and notes ({brief.group('what')}, "
                           f"{brief.group('note')}):")
        elif line.startswith("- ") and in_brief:
            current.append(line)        # "- Sat, Dec 5 · title (email from …)", already plain
        elif row:
            rest = row.group("rest")
            caveat = (" (added in Harbor; not verified in Apple Reminders)"
                      if _HARBOR_ONLY.search(rest) else "")
            clock, rest = row.group("clock"), _HARBOR_ONLY.sub("", rest)
            if absolute:
                clock = clock.replace(" (in progress)", "")
                rest = rest.replace(" (continued into today)", " (continued)")
            current.append(f"- {clock} — {rest}{caveat}")
            rows += 1
        elif line.startswith("- ") or "**" in line:
            return None
        else:
            current.append(_SCAFFOLD_SENTENCE.sub("", line).rstrip())
    if current:
        blocks.append("\n".join(current))
    if not rows:
        return None
    return header.group("window"), blocks


def _daily_brief(raw: str, *, absolute: bool = False) -> str:
    """everyday.daily_brief's evidence as text a recipient can read.

    Lines that only brief the model on how to read the evidence (the reminder
    window, cache provenance, "never guess" a city) are dropped, a few
    evidence-worded lines are said plainly, and the Schedule section's agenda
    is re-laid like a calendar delivery. Every other line is kept, sanitized.
    """
    out, schedule, end = [], None, object()
    for line in raw.strip().splitlines() + [end]:
        if schedule is not None:
            # The agenda has blank lines of its own; the next heading ends it.
            if line is not end and not _DAILY_SECTION.match(line):
                if not _DAILY_DROP.match(line):
                    schedule.append(line)
                continue
            parsed = _agenda_blocks("\n".join(schedule), absolute=absolute)
            if parsed is None:
                out.extend(_sanitize("\n".join(schedule)).splitlines())
            else:
                out.append("\n\n".join(parsed[1]))
            out.append("")
            schedule = None
        if line is end:
            break
        if line == "Schedule:":
            out.append(line)
            schedule = []
            continue
        if _DAILY_DROP.match(line):
            continue
        line = _DAILY_REWORD.get(line, line)
        out.append(_SCAFFOLD_SENTENCE.sub("", line).rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def render(source: str, raw: str, *, absolute: bool = False) -> tuple[str, bool]:
    """One source as recipient-facing text, plus whether it is self-attributed.

    Self-attributed means the block names whose data it is, so the payload does
    not need the "any 'you/your' refers to the sender" preamble on top of it.
    `absolute`: see `_agenda`.
    """
    if source == "calendar":
        rendered = _calendar(raw)
        if rendered is None:
            rendered = _agenda(raw, absolute=absolute)
        if rendered is not None:
            return rendered, bool(sender_name())
    body = _daily_brief(raw, absolute=absolute) if source == "daily_brief" else _sanitize(raw)
    heading = source.replace("_", " ").title()
    return f"{heading}:\n{body}", not _SECOND_PERSON.search(body)


def compose(sections: list[tuple[str, str]], *, absolute: bool = False) -> str:
    """The outbound payload for a list of (source, raw tool output) pairs.

    `absolute` when it is sent later than now (see `_agenda`)."""
    blocks, attributed = [], True
    for source, raw in sections:
        text, self_attributed = render(source, raw, absolute=absolute)
        blocks.append(text)
        attributed = attributed and self_attributed
    body = "\n\n".join(blocks)
    if attributed:
        return body
    name = sender_name()
    who = f"{name}’s" if name else "the sender’s"
    return (f"Shared from {who} Harbor. Any ‘you/your’ below refers to "
            f"{name or 'the sender'}.\n\n" + body)
