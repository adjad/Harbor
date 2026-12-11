"""What Study knows and how it says it: the service's answers made safe to show, the due list, and
every label with a number or a date in it. No GTK.

The service (service/study/) is trusted for shape but not for content: titles and text come from school
pages and a model, so they are only ever shown as text.
"""
from __future__ import annotations

import locale
import math
import os
import re
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import quote

KINDS = ("guide", "quiz", "lesson", "flashcards")
TITLES = {"guide": "Study guide", "quiz": "Quiz", "lesson": "Lesson", "flashcards": "Flash cards"}
LABELS = {"guide": "Guide", "quiz": "Practice quiz", "lesson": "Lesson", "flashcards": "Cards"}
VERBS = {"guide": "Writing your study guide…", "quiz": "Writing a quiz…", "lesson": "Writing a lesson…",
         "flashcards": "Making flash cards…"}
UNITS = {"guide": "section", "quiz": "question", "lesson": "step", "flashcards": "card"}
MAX_SOURCES = 20                    # source ids in one request
MAX_PAGES = 40                      # slides in one request
NOT_IN_COURSE = "Not in a course"


# --- reading the service's JSON -------------------------------------------------------

def text(data: dict, key: str, fallback: str = "") -> str:
    value = data.get(key)
    return value if isinstance(value, str) and value.strip() else fallback


def maybe(data: dict, key: str) -> str | None:
    return text(data, key) or None


def number(data: dict, key: str) -> float | None:
    value = data.get(key)
    good = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return float(value) if good else None


def whole(data: dict, key: str, fallback: int = 0) -> int:
    value = number(data, key)
    return fallback if value is None or abs(value) >= 1e9 else int(value)


def rows(data: dict, key: str) -> list[dict]:
    value = data.get(key)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def strings(data: dict, key: str) -> list[str]:
    value = data.get(key)
    return [item for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def with_id(items: list[dict]) -> list[dict]:
    return [item for item in items if text(item, "id")]


def course(raw: dict) -> dict:
    name = text(raw, "name", "Course")
    return {"id": raw["id"], "name": name, "short": text(raw, "code").strip() or short_name(name),
            "grade": maybe(raw, "grade"), "score": number(raw, "score"), "url": maybe(raw, "url"),
            "active": raw.get("active") is not False, "sample": raw.get("sample") is True}


def assignment(raw: dict) -> dict:
    return {"id": raw["id"], "course_id": text(raw, "course_id"), "course_name": text(raw, "course_name"),
            "title": text(raw, "title", "Untitled"), "kind": text(raw, "kind", "assignment"),
            "due": number(raw, "due_ts"), "all_day": raw.get("all_day") is True, "points": number(raw, "points"),
            "score": number(raw, "score"), "status": text(raw, "status", "upcoming"), "url": maybe(raw, "url")}


def summary(raw: dict) -> dict:
    return {"id": raw["id"], "kind": raw["kind"], "title": text(raw, "title", TITLES[raw["kind"]]),
            "course_id": maybe(raw, "course_id"), "created_at": number(raw, "created_at") or 0.0,
            "count": whole(raw, "count"), "best": number(raw, "best_score"), "sample": raw.get("sample") is True}


def source(raw: dict) -> dict:
    reason = next((r.strip() for r in (raw.get("deck_error"), raw.get("deck_message"))
                   if isinstance(r, str) and r.strip()), None)
    return {"id": raw["id"], "course_id": maybe(raw, "course_id"), "kind": text(raw, "kind", "drive"),
            "title": text(raw, "title", "Untitled"), "url": maybe(raw, "url"),
            "chars": max(0, whole(raw, "chars")),
            "created_at": number(raw, "created_at") or 0.0, "pages": max(0, whole(raw, "pages")),
            "deck_status": text(raw, "deck_status", "none"), "deck_error": reason}


def connector(raw: Any) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    providers = []
    for p in with_id(rows(raw, "providers")):
        models = [{"id": m["id"], "label": text(m, "label", m["id"])} for m in with_id(rows(p, "models"))]
        providers.append({"id": p["id"], "label": text(p, "label", p["id"]), "models": models,
                          "default_model": text(p, "default_model"), "key_url": text(p, "key_url"),
                          "key_hint": text(p, "key_hint")})
    return {"provider": text(raw, "provider"), "model_id": text(raw, "model_id"),
            "ready": raw.get("ready") is True, "source": text(raw, "source", "none"),
            "long_context": raw.get("long_context") is True, "providers": providers}


def state(raw: Any) -> dict:
    """GET /study/state. A row that can't be used is dropped, the rest kept."""
    raw = raw if isinstance(raw, dict) else {}
    made = [m for m in with_id(rows(raw, "materials")) if m.get("kind") in KINDS]
    return {"connector": connector(raw.get("connector")), "sample": raw.get("sample") is True,
            "last_import": number(raw, "last_import"),
            "courses": [course(c) for c in with_id(rows(raw, "courses"))],
            "assignments": [assignment(a) for a in with_id(rows(raw, "assignments"))],
            "materials": sorted((summary(m) for m in made), key=lambda m: -m["created_at"]),
            "sources": [source(s) for s in with_id(rows(raw, "sources"))]}


def has_data(now: dict) -> bool:
    return any(now[key] for key in ("courses", "assignments", "materials", "sources"))


def by_id(items: list[dict], wanted: str | None) -> dict | None:
    return next((item for item in items if item["id"] == wanted), None) if wanted else None


def slide(raw: Any) -> dict | None:
    if not isinstance(raw, dict) or not text(raw, "source_id") or whole(raw, "page") < 1:
        return None
    return {"source_id": raw["source_id"], "page": whole(raw, "page")}


def question(raw: Any) -> dict | None:
    """None when it can't be answered: no choices, or a right answer that isn't one of them."""
    if not isinstance(raw, dict):
        return None
    choices = [c if isinstance(c, str) else "" for c in raw.get("choices") or ()] \
        if isinstance(raw.get("choices"), list) else []
    answer = whole(raw, "answer", -1)
    if not choices or not 0 <= answer < len(choices):
        return None
    return {"prompt": text(raw, "prompt"), "choices": choices, "answer": answer, "why": text(raw, "why"),
            "slide": slide(raw.get("slide"))}


def _body(kind: str, raw: dict) -> dict:
    if kind == "quiz":
        return {"questions": [q for q in map(question, rows(raw, "questions")) if q]}
    if kind == "flashcards":
        return {"cards": [{"front": text(c, "front"), "back": text(c, "back"), "slide": slide(c.get("slide"))}
                          for c in rows(raw, "cards")]}
    if kind == "lesson":
        return {"steps": [{"title": text(s, "title"), "explain": text(s, "explain"),
                           "example": maybe(s, "example"), "check": question(s.get("check"))}
                          for s in rows(raw, "steps")]}
    return {"summary": text(raw, "summary"), "practice": strings(raw, "practice"),
            "sections": [{"heading": text(s, "heading"), "points": strings(s, "points")}
                         for s in rows(raw, "sections")],
            "key_terms": [{"term": text(t, "term"), "meaning": text(t, "meaning")}
                          for t in rows(raw, "key_terms")]}


PARTS = {"guide": "sections", "quiz": "questions", "lesson": "steps", "flashcards": "cards"}


def material(raw: Any) -> dict | None:
    """One whole guide, quiz, lesson or deck; None when this version can't show it."""
    if not isinstance(raw, dict) or not text(raw, "id") or raw.get("kind") not in KINDS:
        return None
    kind, body = raw["kind"], raw.get("body")
    body = _body(kind, body if isinstance(body, dict) else {})
    return {**summary({**raw, "count": len(body[PARTS[kind]])}), "body": body}


def deck_pages(raw: Any) -> list[dict]:
    """GET /study/sources/{id}/pages: in page order, one row a page."""
    found: dict[int, dict] = {}
    for p in rows(raw if isinstance(raw, dict) else {}, "pages"):
        page = whole(p, "page")
        if page >= 1 and page not in found:
            found[page] = {"page": page, "title": text(p, "title").strip(),
                           "points": [x.strip() for x in strings(p, "points")]}
    return [found[page] for page in sorted(found)]


# --- courses and sources --------------------------------------------------------------

def short_name(name: str, limit: int = 22) -> str:
    """The first three words, at most `limit` characters."""
    words = name.split()
    if not words:
        return name
    short, cut = " ".join(words[:3]), len(words) > 3
    if len(short) > limit:
        short, cut = short[:limit - 1].strip(), True
    return short + "…" if cut else short


def grouped_sources(now: dict, course_id: str | None = None) -> list[tuple[str, list[dict]]]:
    """Each course that has any, in course order, then the loose ones. With a course, its group and the
    loose one."""
    known = {c["id"] for c in now["courses"]}
    groups = [(c["short"], [s for s in now["sources"] if s["course_id"] == c["id"]])
              for c in now["courses"] if course_id in (None, c["id"])]
    groups.append((NOT_IN_COURSE, [s for s in now["sources"] if s["course_id"] not in known]))
    return [group for group in groups if group[1]]


def source_ids(now: dict, course_id: str | None, limit: int = MAX_SOURCES) -> list[str]:
    """What "Use my sources" sends: a course's own and the loose ones, or all of them. Newest first."""
    picked = [s for s in now["sources"] if not course_id or s["course_id"] in (None, course_id)]
    return [s["id"] for s in sorted(picked, key=lambda s: -s["created_at"])][:limit]


def source_chars(now: dict, ids: list[str]) -> int:
    return sum(s["chars"] for s in now["sources"] if s["id"] in ids)


def is_slides(s: dict) -> bool:
    return s["kind"] == "slides" or (s["kind"] == "drive" and "/presentation/" in (s["url"] or ""))


def kind_name(s: dict) -> str:
    if s["kind"] == "page":
        return "School page"
    if is_slides(s):
        return "Google Slides"
    if s["kind"] == "pdf" or (s["kind"] == "drive" and "drive.google.com/file/" in (s["url"] or "")):
        return "PDF"
    return {"article": "Article", "discussion": "Discussion", "video": "Video"}.get(s["kind"], "Google Doc")


def deck_state(s: dict) -> str:
    """none | reading | ready | failed."""
    if s["deck_status"] in ("reading", "failed"):
        return s["deck_status"]
    return "ready" if s["pages"] else "none"


def drive_file_id(s: dict) -> str | None:
    """The file in a Drive link, so it can be read again by the same add."""
    if s["kind"] not in ("drive", "slides", "pdf", "doc") or "/d/" not in (s["url"] or ""):
        return None
    found = re.match(r"[A-Za-z0-9_-]+", s["url"].split("/d/", 1)[1])
    return found[0] if found and len(found[0]) <= 200 else None


def can_read_again(s: dict) -> bool:
    return deck_state(s) == "failed" and drive_file_id(s) is not None


# --- due ------------------------------------------------------------------------------

def is_done(a: dict) -> bool:
    return a["status"] in ("submitted", "graded")


def _day(now: datetime, days: int = 0) -> datetime:
    """The start of a day, `days` from now's, by the calendar (a day can be 23 or 25 hours)."""
    return (now + timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)


def _when(ts: float, now: datetime) -> datetime:
    return datetime.fromtimestamp(ts, now.tzinfo)


def is_past(a: dict, now: datetime) -> bool:
    """An all-day item is due through the end of its day."""
    if a["due"] is None:
        return False
    if not a["all_day"]:
        return a["due"] <= now.timestamp()
    return _day(_when(a["due"], now), 1).timestamp() <= now.timestamp()


def is_missing(a: dict, now: datetime) -> bool:
    return not is_done(a) and (a["status"] == "missing" or is_past(a, now))


def due_groups(items: list[dict], now: datetime) -> list[tuple[str, list[dict]]]:
    """Missing, Today, Tomorrow, This week (the five days after tomorrow), Later, No date, each in due
    order and only when it has something. Work that is in and past its time is left out."""
    groups: dict[str, list[dict]] = {t: [] for t in
                                     ("Missing", "Today", "Tomorrow", "This week", "Later", "No date")}
    ends = (("Today", 1), ("Tomorrow", 2), ("This week", 7))
    for item in items:
        if is_missing(item, now):
            groups["Missing"].append(item)
        elif item["due"] is None:
            groups["No date"].append(item)
        elif not (is_done(item) and is_past(item, now)):
            title = next((t for t, days in ends if item["due"] < _day(now, days).timestamp()), "Later")
            groups[title].append(item)
    return [(title, sorted(found, key=lambda a: math.inf if a["due"] is None else a["due"]))
            for title, found in groups.items() if found]


_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_DAYS = "Mon Tue Wed Thu Fri Sat Sun".split()


def day_text(when: datetime, now: datetime, weekday: bool) -> str:
    """"Mon, Nov 16", with the year when it isn't this one."""
    said = f"{_MONTHS[when.month - 1]} {when.day}" + (f", {when.year}" if when.year != now.year else "")
    return f"{_DAYS[when.weekday()]}, {said}" if weekday else said


def clock(when: datetime, h24: bool = False) -> str:
    if h24:
        return f"{when.hour:02}:{when.minute:02}"
    return f"{when.hour % 12 or 12}:{when.minute:02} {'AM' if when.hour < 12 else 'PM'}"


def due(a: dict, now: datetime, h24: bool = False) -> str:
    """"Due today, 11:59 PM", "Due Mon, Nov 16", "Missing since Nov 12", "Submitted", "No due date"."""
    if is_missing(a, now):
        return "Missing" if a["due"] is None else \
            "Missing since " + day_text(_when(a["due"], now), now, weekday=False)
    if a["due"] is None:
        return "No due date"
    if is_done(a) and is_past(a, now):
        return "Graded" if a["status"] == "graded" else "Submitted"
    when = _when(a["due"], now)
    at = "" if a["all_day"] else ", " + clock(when, h24)
    if a["due"] < _day(now, 1).timestamp():
        return "Due today" + at
    if a["due"] < _day(now, 2).timestamp():
        return "Due tomorrow" + at
    return "Due " + day_text(when, now, weekday=True)


def uses_24h() -> bool:
    """Whether this computer writes times on a 24-hour clock. Unset (plain "C") says nothing, so no."""
    try:
        if (locale.getlocale(locale.LC_TIME)[0] or "C") == "C":
            return False
        pattern = locale.nl_langinfo(locale.T_FMT)
    except (ValueError, AttributeError):
        return False
    return any(code in pattern for code in ("%H", "%T", "%R"))


def zone_name(localtime: Path = Path("/etc/localtime")) -> str:
    """This computer's time zone as the service names it ("America/Los_Angeles")."""
    told = os.environ.get("TZ", "").lstrip(":")
    if "/" in told and not told.startswith("/"):
        return told
    try:
        _, found, name = str(localtime.resolve()).partition("zoneinfo/")
    except OSError:
        return "UTC"
    return name.removeprefix("posix/") if found else "UTC"


def moment(ts: float, zone: tzinfo) -> datetime:
    return datetime.fromtimestamp(ts, zone)


# --- labels ---------------------------------------------------------------------------

def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def percent(value: float) -> str:
    return f"{math.floor(value + 0.5)}%" if math.isfinite(value) else ""


def grade(c: dict) -> str | None:
    """"A- · 91%", "91%", "A-". A grade that is already a percentage is said once."""
    letter = (c["grade"] or "").strip()
    score = percent(c["score"]) if c["score"] is not None else None
    if not letter or "%" in letter:
        return score or letter or None
    return f"{letter} · {score}" if score else letter


def _points(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:.1f}"


def points(a: dict) -> str | None:
    said = [_points(v) for v in (a["score"], a["points"]) if v is not None]
    return " of ".join(said) + " pts" if said else None


def count(kind: str, n: int) -> str:
    return plural(n, UNITS[kind])


def best(score: float | None) -> str | None:
    return None if score is None else "Best " + percent(score * 100)


def _ago(seconds: float, verb: str) -> str:
    if seconds < 60:
        return f"{verb} just now"
    if seconds < 3600:
        return f"{verb} {plural(int(seconds / 60), 'minute')} ago"
    if seconds < 86_400:
        return f"{verb} {plural(int(seconds / 3600), 'hour')} ago"
    return f"{verb} yesterday" if seconds < 172_800 else f"{verb} {int(seconds / 86_400)} days ago"


def last_read(ts: float | None, now: float) -> str:
    return _ago(max(0.0, now - ts), "Read") if ts else "Not read yet"


def made(ts: float, now: float) -> str:
    return _ago(max(0.0, now - ts), "Made") if ts > 0 else ""


def edited(ts: float | None, now: datetime) -> str:
    if not ts or ts <= 0:
        return ""
    if ts >= _day(now).timestamp():
        return "Edited today"
    if ts >= _day(now, -1).timestamp():
        return "Edited yesterday"
    return "Edited " + day_text(_when(ts, now), now, weekday=False)


def chars(n: int) -> str:
    """"850 chars", "4.2k chars", "48k chars", "1.2M chars"."""
    n = max(0, n)
    if n < 1000:
        return f"{n} chars"
    if n < 9_950:
        return f"{n / 1000:.1f}".removesuffix(".0") + "k chars"
    if n < 999_500:
        return f"{math.floor(n / 1000 + 0.5)}k chars"
    return f"{n / 1_000_000:.1f}".removesuffix(".0") + "M chars"


def read_result(pages: int, courses: int, assignments: int) -> str:
    if not courses and not assignments:
        return (f"Harbor read {plural(pages, 'page')} but didn't find courses or assignments. "
                "Try your grades or assignments page.")
    return f"Read {plural(pages, 'page')}: {plural(courses, 'course')}, {plural(assignments, 'assignment')}."


def quiz_words(fraction: float) -> str:
    if fraction >= 0.85:
        return "Lovely work."
    return ("Good progress. A second pass will help." if fraction >= 0.6
            else "A good start. Try the lesson, then come back.")


def flash_result(total: int, again: int) -> str:
    if not again:
        return f"You knew all {plural(total, 'card')}."
    return f"All {plural(total, 'card')} known. {plural(again, 'card')} took another look."


def lesson_result(right: int, total: int) -> str:
    if not total:
        return "Nicely done. A practice quiz is a good next step."
    fraction = right / total
    words = ("Lovely work." if fraction >= 0.85 else "Good progress. The quiz will firm it up." if fraction >= 0.6
             else "A good start. Another read of the steps will help.")
    return f"{right} of {plural(total, 'check')} right. {words}"


def progress(kind: str, sources: int = 0, size: int = 0, whole_course: str = "", assignments: int = 0,
             long_context: bool = False) -> str:
    """What a request is reading, then what it writes: "Reading 3 sources (48k chars)… writing a quiz"."""
    read = plural(sources, "source") + (f" ({chars(size)})" if size > 0 else "") if sources else ""
    if whole_course:
        parts = [p for p in (read, plural(assignments, "assignment") if assignments else "",
                             "all at once" if long_context else "") if p]
        read = f"all of {whole_course}" + (": " + ", ".join(parts) if parts else "")
    if not read:
        return VERBS[kind]
    verb = VERBS[kind].rstrip("…")
    return f"Reading {read}… {verb[0].lower()}{verb[1:]}"


# --- slides ---------------------------------------------------------------------------

def page_header(page: dict) -> str:
    return f"p. {page['page']}" + (f" · {page['title']}" if page["title"] else "")


def pages_used(chosen: int, total: int) -> str:
    if chosen:
        return "Uses " + plural(min(chosen, MAX_PAGES), "page")
    return f"Uses the first {MAX_PAGES} pages" if total > MAX_PAGES else "Uses every page"


def pages_to_send(chosen: set[int], every: list[int]) -> list[int]:
    """The picked ones in deck order, or all of them; at most 40."""
    return [p for p in every if not chosen or p in chosen][:MAX_PAGES]


def slide_line(ref: dict, sources: list[dict]) -> str:
    """"From Lecture 7 · p. 7", or "Slide p. 7" when the deck is gone."""
    deck = by_id(sources, ref["source_id"])
    title = deck["title"].strip() if deck else ""
    return f"From {title} · p. {ref['page']}" if title else f"Slide p. {ref['page']}"


def deck_failure(reason: str | None, limit: int = 160) -> str:
    flat = plain(" ".join((reason or "").split()))
    if len(flat) > limit:
        flat = flat[:limit - 1].strip() + "…"
    return "Couldn't read the slides" + (f": {flat}" if flat else "")


# --- when something fails ---------------------------------------------------------------

CONNECT_DRIVE = "Connect Google in Settings and allow Drive, then try again."
KEY_UNREADABLE = "Harbor couldn't read your Study key. Unlock your saved passwords in Settings, then try again."
SOMETHING = "Something went wrong. Try again."
PROBLEMS = {
    "missing": "Add a Study key first. Study uses its own cloud model.",
    "rejected": "The Study key was turned down. Check it and try again.",
    "busy": "The Study model is busy right now. Try again in a minute.",
    "unreachable": "Harbor couldn't reach the Study model. Check your connection and try again.",
    "bad_reply": "The Study model sent back something Harbor couldn't use. Try again.",
    "no_private_provider": "OpenRouter found no provider for this model that meets Harbor's request not to keep "
                           "your data, or the model isn't available. Pick another model.",
    "not_found": "That isn't here anymore.",
    "google_missing": CONNECT_DRIVE,
    "google_error": "Google Drive didn't answer. Try again in a moment.",
    "too_large": "That file is too big for Google to export. Try a shorter one.",
    "bad_request": "Harbor couldn't send that. Try again.",
    "offline": "Harbor isn't answering right now. Try again in a moment.",
}
# The service's own sentence says more than ours for these.
_ITS_WORDS = ("google_error", "drive_off")
NOT_CONNECTED = ("google_missing", "drive_off")

_OTHER_COMPUTER = re.compile(
    r"\b(?:mac|macos|keychain|notch|safari|finder|apple|system settings|menu bar)\b", re.I)


def plain(said: str) -> str:
    """The service's sentence, or "" when it was written for another kind of computer. "Calendar" there
    is an app's name; here it is the person's calendar."""
    if _OTHER_COMPUTER.search(said):
        return ""
    said = re.sub(r"(^|[.!?] )Calendar\b", r"\1Your calendar", said)
    return re.sub(r"\b(in|from|to|Check|check) Calendar\b", r"\1 your calendar", said)


def cleaned(said: Any, limit: int = 200) -> str:
    """Trimmed, one line, at most `limit` characters; "" when it says nothing usable here."""
    flat = " ".join(said.split()) if isinstance(said, str) else ""
    flat = plain(flat)
    return flat[:limit - 1].strip() + "…" if len(flat) > limit else flat


def code_of(data: Any) -> str:
    """The service's error code, "" when it sent none (then a 404 means the route itself is missing)."""
    code = data.get("detail") if isinstance(data, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[a-z_]+", code) else ""


def problem(status: int, data: Any) -> str:
    """One sentence for a failed reply. Never a code."""
    code, raw = code_of(data), data.get("message") if isinstance(data, dict) else None
    if code == "missing" and isinstance(raw, str) and "keychain" in raw.lower():
        return KEY_UNREADABLE
    said = cleaned(raw)
    if code in _ITS_WORDS and said:
        return said
    if code == "drive_off":
        return CONNECT_DRIVE
    if code in PROBLEMS:
        return said or PROBLEMS[code] if code == "not_found" else PROBLEMS[code]
    if said:
        return said
    if status in (0, 503, 504):
        return PROBLEMS["offline"]
    return {404: PROBLEMS["not_found"], 422: PROBLEMS["bad_request"]}.get(status, SOMETHING)


def segment(value: str) -> str:
    """An id as one part of a path."""
    return quote(value, safe="-._~")
