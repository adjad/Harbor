"""What the Brief says for one plan on Linux (logic/brief_content.py): the cases of tests/BriefTimeChecks.swift,
and a whole invented day. The app's BriefContent has no check program of its own, so there is no
recorded answer to hold it to."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell.logic.brief_content import (BriefContent, BriefFollowsToday, BriefTimeContext, Period,  # noqa: E402
                                              day_clock, updated_at)
from harbor_shell.logic.brief_summary import BriefTile, ComposedBrief  # noqa: E402
from harbor_shell.logic.day_load import LoadEvent, Verdict  # noqa: E402
from harbor_shell.logic.day_plan import TodayPlan  # noqa: E402

LA = "America/Los_Angeles"


def at(hour: int, minute: int = 0, day: int = 22, zone: str = LA) -> float:
    return datetime(2026, 10, day, hour, minute, tzinfo=ZoneInfo(zone)).timestamp()


def ctx(hour: int, minute: int = 0) -> BriefTimeContext:
    return BriefTimeContext(at(hour, minute), LA)


def test_parts_of_the_day():
    for hour, minute, want in [(0, 0, Period.NIGHT), (4, 59, Period.NIGHT), (5, 0, Period.MORNING),
                               (11, 59, Period.MORNING), (12, 0, Period.AFTERNOON), (16, 59, Period.AFTERNOON),
                               (17, 0, Period.EVENING), (20, 59, Period.EVENING), (21, 0, Period.NIGHT)]:
        assert ctx(hour, minute).period is want
    assert BriefTimeContext(at(8) + 37, LA).minute_start == at(8)


def test_wording_around_midnight():
    assert ctx(0, 56).due_phrase(True) == "later today" and ctx(23, 59).due_phrase(True) == "today"
    assert ctx(8).due_phrase(False) == "that day"
    early, late = ctx(0, 56).suggestions(True), ctx(23, 59).suggestions(True)
    assert "morning of Thursday, October 22, 2026" in early[1].prompt and early[0].title == "Show today’s essentials"
    assert "morning of Friday, October 23, 2026" in late[1].prompt
    assert late[0].title == "What’s left tonight?" and "before midnight on Thursday, October 22, 2026" in late[0].prompt
    assert "Friday, October 23, 2026" in ctx(18).suggestions(True)[2].prompt
    for hour in (8, 14, 18, 23):
        assert len({s.id for s in ctx(hour).suggestions(True)}) == 3 and ctx(hour).suggestions(False) == []


def test_openings_never_claim_what_the_calendar_did_not_say():
    for hour in (8, 14, 18, 23):
        unknown = ctx(hour).opening("Thursday", True, None)
        assert not any(w in unknown for w in ("light", "clear", "quiet"))
        assert ctx(hour).opening("Thursday", False, Verdict.LIGHT) is None
    assert ctx(8).opening("Thursday", True, Verdict.BUSY) == "A busy Thursday ahead."
    night = ctx(0, 56)
    started = "A new Thursday is getting started."
    assert night.opening("Thursday", True, Verdict.PACKED) == started
    assert night.opening("Thursday", True, Verdict.LIGHT, [LoadEvent("Exam", night.date + 300, night.date + 3900)]) == started
    assert night.opening("Thursday", True, Verdict.LIGHT, [LoadEvent("Late call", night.date - 1800)]) == started
    over = [LoadEvent("Finished call", night.date - 3600, night.date - 60), LoadEvent("Exam", at(6), at(7))]
    assert night.opening("Thursday", True, Verdict.LIGHT, over) == "A quiet start to Thursday."


def test_times_on_another_day():
    assert day_clock(at(17), LA, "en_US") == "Thu 5 PM" and day_clock(at(0, 5), LA, "en_US") == "Thu 12:05 AM"
    assert day_clock(at(17, 30), LA, "de_DE") == "Thu 17:30"


def need(id, source, title, **extra):
    return {"id": id, "source": source, "title": title, "reason": "", "quote": "", "priority": 1, "reference": "",
            "suggested_minutes": 15, "needs_review": False, **extra}


def covered(source, ready=True):
    return {"source": source, "ready": ready, "detail": "", "inspected": 1, "omitted": 0,
            **({} if ready else {"state": "unavailable"})}


def plan(*, calendar_ready=True, blocks=(), attention=(), needs_you=None, coverage=None, **extra) -> TodayPlan:
    ready = {"ready": True, "last_sync": 1, "reason": ""}
    return TodayPlan.from_value({
        "day": "2026-10-22", "timezone": LA, "generated_at": at(8), "sources": {
            "calendar": {**ready, "ready": calendar_ready, **({} if calendar_ready else {"state": "unavailable"})}, "reminders": ready},
        "workspace": {"attention": list(attention), "needs_you": needs_you,
                      "source_coverage": coverage if coverage is not None else [
                          covered(s) for s in ("email", "messages", "reminders")],
                      "proposed_plan": {"blocks": list(blocks), "unscheduled": [], "warnings": []}}, **extra})


def model(now=at(8), **extra):
    return SimpleNamespace(**{
        "now": now, "timezone": LA, "clock_locale": "en_US", "day_interval": (at(0), at(0, day=23)),
        "is_showing_current_day": True, "selected_date": now, "upcoming_reply": None, "stored_brief_checked": True,
        "brief_schedule": None, "clock": lambda t: day_clock(t, LA, "en_US")[4:], **extra})


def event(id, title, start, end):
    return {"id": id, "title": title, "start": start, "end": end, "kind": "calendar", "warnings": []}


def test_a_whole_day():
    day = plan(blocks=[event("e1", "Design review", at(14), at(15)), event("e0", "Standup", at(10), at(10, 30))],
               attention=[need("r1", "reminders", "Send the grant form", due_ts=at(17)),
                          need("m1", "email", "Can you join Thursday?", sender="Priya Nair", person=True, received_ts=at(7)),
                          need("t1", "messages", "dinner?", sender="Sam", person=True, received_ts=at(7))],
               needs_you={"items": [{"id": "r1", "kind": "due", "text": "Send the grant form", "due_ts": at(17),
                                     "fingerprint": "f", "can_complete": True}], "more": 0})
    got = BriefContent.make(day, model(), None)
    assert got.lede.startswith("A steady Thursday ahead.") and "Send the grant form is due today" in got.lede
    assert {t: c.count for t, c in got.tiles.items()} == {BriefTile.TODAY: 1, BriefTile.MAIL: 1, BriefTile.MESSAGES: 1,
                                                          BriefTile.EVENTS: 2}
    assert [line.text for line in got.top] == ["Send the grant form", "Standup"], "the reminder is named once"
    assert [line.leading for line in got.tiles[BriefTile.EVENTS].detail.lines] == ["10 AM–10:30 AM", "2 PM–3 PM"]
    assert got.unread == [] and got.unchecked_mail.is_empty
    assert [line.leading for line in got.glance] == ["Mail", "Texts"]


def test_what_could_not_be_read_is_never_an_all_clear():
    unread = [covered(s, False) for s in ("email", "messages")]
    got = BriefContent.make(plan(calendar_ready=False, coverage=unread), model(), None)
    assert got.unread == ["calendar", "email", "messages"]
    assert "Nothing needs you" not in got.lede
    assert got.tiles[BriefTile.MAIL].count is None and got.tiles[BriefTile.EVENTS].count is None
    # A calendar whose events are on screen isn't called unseen.
    shown = BriefContent.make(plan(calendar_ready=False, blocks=[event("e", "Standup", at(10), at(11))]), model(), None)
    assert "calendar" not in shown.unread and shown.tiles[BriefTile.EVENTS].count == 1


def test_no_summary_yet_is_said_only_once_it_was_looked_for():
    def first(checked):
        lines = BriefContent.make(plan(), model(stored_brief_checked=checked), None).tiles[BriefTile.MAIL].detail.lines
        return lines[0].id
    assert first(True) == "no-summary" and first(False) != "no-summary"
    composed = ComposedBrief.parse("")
    assert BriefContent.make(plan(), model(), composed).summary == []


def test_updated_at_is_the_newer():
    assert updated_at(plan(), at(9)) == at(9) and updated_at(plan(), at(7)) == at(8)
    assert updated_at(None, None) is None


def test_the_brief_puts_the_day_back():
    moves = []
    today = SimpleNamespace(follows_today=False, selected_date=at(9, day=25),
                            return_to_today=lambda: moves.append("today"), select_date=moves.append)
    memory = BriefFollowsToday()
    assert memory.pin(today) and memory.restore(today) and not memory.restore(today)
    assert moves == ["today", at(9, day=25)]
    assert not memory.pin(SimpleNamespace(follows_today=True))
