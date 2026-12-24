"""P2.2 deterministic outage banners, calendar overlaps, and cross-source math tests."""
from __future__ import annotations

import os
import tempfile
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

_scratch = tempfile.TemporaryDirectory(prefix="harbor-brief-grounding-det-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)
os.environ.setdefault("MOE_DIR", _scratch.name)

import pytest

from service.assistant import brief, today
from service.proactive import cross_source, cycle, guard, judge

TZ = "America/Los_Angeles"
ZONE = ZoneInfo(TZ)
NOW = datetime(2026, 10, 23, 9, 0, tzinfo=ZONE).timestamp()  # Friday Oct 23, 2026 9:00 AM


def _at(hour: int, minute: int = 0, day: int = 23) -> float:
    return datetime(2026, 10, day, hour, minute, tzinfo=ZONE).timestamp()


# --- detect_overlaps -----------------------------------------------------------------


def test_detect_overlaps_handles_planner_blocks_and_calendar_rows():
    blocks = [
        {"id": "e1", "title": "Standup", "start": _at(10, 0), "end": _at(11, 0)},
        {"id": "e2", "title": "Dentist", "start": _at(10, 30), "end": _at(11, 30)},
        {"id": "e3", "title": "Lunch", "start": _at(11, 30), "end": _at(12, 30)},  # touches e2, no overlap
        {"id": "e4", "title": "All-day Offsite", "start": _at(0, 0), "end": _at(23, 59), "all_day": True},
        {"id": "e5", "title": "No End", "start": _at(10, 15), "end": None},
    ]
    overlaps = today.detect_overlaps(blocks)
    assert overlaps == {0: ["Dentist"], 1: ["Standup"]}

    # Also works on calendar commitment dicts using when_ts / end_ts.
    cal = [
        {"id": "c1", "title": "Design Review", "when_ts": _at(14, 0), "end_ts": _at(15, 0), "all_day": False},
        {"id": "c2", "title": "Client Call", "when_ts": _at(14, 30), "end_ts": _at(15, 30), "all_day": False},
    ]
    assert today.detect_overlaps(cal) == {0: ["Client Call"], 1: ["Design Review"]}


def test_brief_agenda_row_and_schedule_section_surface_overlaps(monkeypatch):
    ev1 = {"id": "c1", "source": "calendar", "title": "Design Review",
           "when_ts": _at(14, 0), "end_ts": _at(15, 0), "all_day": False}
    ev2 = {"id": "c2", "source": "calendar", "title": "Client Call",
           "when_ts": _at(14, 30), "end_ts": _at(15, 30), "all_day": False}
    ev3 = {"id": "c3", "source": "calendar", "title": "Wrap-up",
           "when_ts": _at(16, 0), "end_ts": _at(16, 30), "all_day": False}

    row_with_conflict = brief._agenda_row(ev1, NOW, show_account=False, overlaps=["Client Call"])
    assert "overlaps Client Call" in row_with_conflict

    monkeypatch.setattr(brief, "_agenda", lambda now: {
        "events": [ev1, ev2, ev3],
        "reminders": [],
        "states": {
            "calendar": {"state": "ready"},
            "reminders": {"state": "ready"},
        },
        "show_account": False,
    })
    section = brief._schedule_section(NOW)
    lines = {title: next(line for line in section.splitlines() if f"· {title}" in line)
             for title in ("Design Review", "Client Call", "Wrap-up")}
    assert "overlaps Client Call" in lines["Design Review"]
    assert "overlaps Design Review" in lines["Client Call"]
    assert "overlaps" not in lines["Wrap-up"]


def test_cycle_deterministic_todos_surfaces_calendar_overlaps():
    sched = {
        "calendar": [
            {"id": "c1", "title": "Design Review", "when_ts": _at(14, 0), "end_ts": _at(15, 0),
             "all_day": False, "account": "me@example.com"},
            {"id": "c2", "title": "Client Call", "when_ts": _at(14, 30), "end_ts": _at(15, 30),
             "all_day": False, "account": "me@example.com"},
            {"id": "c3", "title": "Solo Focus", "when_ts": _at(16, 0), "end_ts": _at(17, 0),
             "all_day": False, "account": "me@example.com"},
        ],
        "reminders": [],
    }
    todos = cycle.deterministic_todos(sched, [], NOW, TZ)
    by_title = {t["title"]: t for t in todos}
    assert by_title["Design Review"]["overlaps"] == ["Client Call"]
    assert by_title["Design Review"]["warnings"] == ["Overlaps Client Call"]
    assert by_title["Client Call"]["overlaps"] == ["Design Review"]
    assert "warnings" not in by_title["Solo Focus"]


# --- outage banner & partial coverage ------------------------------------------------


def test_brief_outage_banner_surfaces_unavailable_sources_and_unchecked_accounts(monkeypatch):
    # Healthy: no banner.
    monkeypatch.setattr("service.assistant.sync_status.source_status",
                        lambda src: {"id": src, "label": src.title(), "state": "ready"})
    monkeypatch.setattr(cycle, "google_mail_status", lambda now=None: (["home@gmail.com"], [], {}))
    assert brief._outage_banner(NOW) == ""

    # Unavailable Calendar + unchecked work@gmail.com -> banner appears in _render_brief.
    monkeypatch.setattr("service.assistant.sync_status.source_status", lambda src: {
        "id": src,
        "label": src.title(),
        "state": "unavailable" if src in ("calendar", "messages") else "ready",
    })
    monkeypatch.setattr(cycle, "google_mail_status",
                        lambda now=None: (["home@gmail.com"], ["work@gmail.com"], {"work@gmail.com": "reconnect"}))
    banner = brief._outage_banner(NOW)
    assert "**⚠️ Partial coverage**" in banner
    assert "Calendar" in banner and "Messages" in banner
    assert "work@gmail.com" in banner

    monkeypatch.setattr(brief, "_first_day_section", lambda now: "")
    monkeypatch.setattr(brief, "_keeping_in_mind", lambda now: "")
    monkeypatch.setattr(brief, "_schedule_section", lambda now: "**📅 Today**\n- Calendar unavailable.")
    monkeypatch.setattr(brief, "_email_section", lambda now: "**📧 Inbox**\n- Quiet.")
    rendered = brief._render_brief(NOW, "- Messages unavailable.")
    assert banner in rendered
    assert rendered.count("**") % 2 == 0


def test_cycle_honest_adds_partial_coverage_clause_for_sources_and_accounts():
    # Healthy -> no coverage_notice, summary unchanged.
    ok = cycle.honest({"summary": "One event today.", "lede": "Standup at 10am."},
                      [{"source": "calendar", "ready": True}, {"source": "email", "ready": True}],
                      google_mail=["home@gmail.com"], google_unread=[])
    assert "coverage_notice" not in ok
    assert ok["summary"] == "One event today."

    # Unavailable Messages + unchecked Google account work@gmail.com -> clause appended to summary.
    partial = cycle.honest(
        {"summary": "One event today.", "lede": "Standup at 10am."},
        [{"source": "calendar", "ready": True}, {"source": "email", "ready": True},
         {"source": "messages", "ready": False}],
        google_mail=["home@gmail.com"],
        google_unread=["work@gmail.com"],
        unread_reasons={"work@gmail.com": "reconnect"},
    )
    assert "coverage_notice" in partial
    assert "Messages" in partial["coverage_notice"]
    assert "work@gmail.com" in partial["coverage_notice"]
    assert partial["coverage_notice"] in partial["summary"]

    # Calendar unread still preserves CALENDAR_UNREAD_SENTENCE on lede and start of summary.
    no_cal = cycle.honest(
        {"summary": cycle.NO_EVENTS_SENTENCE, "lede": cycle.NO_EVENTS_SENTENCE},
        [{"source": "calendar", "ready": False}, {"source": "email", "ready": True}],
    )
    assert no_cal["lede"] == cycle.CALENDAR_UNREAD_SENTENCE
    assert no_cal["summary"].startswith(cycle.CALENDAR_UNREAD_SENTENCE)
    assert "Calendar" in no_cal["coverage_notice"]


# --- cross_source pre-judge facts ----------------------------------------------------


def _survivor(sid_num: int, *, who: str, title: str, text: str, asks: str = "", summary: str = "",
              source: str = "mail", sender_address: str = "") -> dict:
    return {
        "item": {
            "id": f"{source}:{sid_num}",
            "hash": f"h{sid_num}",
            "source": source,
            "account": "me@example.com",
            "who": who,
            "sender_address": sender_address,
            "title": title,
            "text": text,
            "lines": [line for line in text.splitlines() if line.strip()],
            "received_ts": NOW - 1800,
            "replied": False,
            "person": True,
        },
        "result": {
            "junk": False,
            "sensitive": False,
            "title": title,
            "summary": summary or title,
            "asks_of_me": asks,
        },
    }


def test_cross_source_calendar_vs_ask_conflicts_and_judge_injection():
    sched = {
        "calendar": [
            {"id": "cal-1", "title": "Dentist Appointment", "when_ts": _at(14, 0), "end_ts": _at(15, 0),
             "all_day": False, "source": "calendar"},
            {"id": "cal-2", "title": "Project Sync with Dana", "when_ts": _at(16, 0), "end_ts": _at(17, 0),
             "all_day": False, "source": "calendar"},
        ],
        "reminders": [],
    }
    sam = _survivor(
        1, who="Sam Lee", title="Coffee chat",
        text="Can we meet today at 2:30 PM for coffee?",
        asks="Meet Sam Lee today at 2:30 PM",
    )
    # Same-event confirmation should NOT produce a conflict with itself.
    dana = _survivor(
        2, who="Dana Reyes", title="Project Sync with Dana",
        text="Confirming our Project Sync with Dana today at 4:00 PM.",
        asks="Confirm Project Sync with Dana today at 4:00 PM",
    )
    # Non-overlapping time should NOT produce a conflict.
    alex = _survivor(
        3, who="Alex Chen", title="Quick call",
        text="Can we call today at 11:00 AM?",
        asks="Call Alex today at 11:00 AM",
    )

    material, ids = judge.build_input([sam, dana, alex], sched, NOW, TZ)
    assert "VERIFIED FACTS" in material
    fact_lines = [line for line in material.splitlines() if "[FACT]" in line]
    assert len(fact_lines) == 1
    assert "Dentist Appointment" in fact_lines[0]
    assert "Sam Lee" in fact_lines[0]
    assert "2:30 PM" in fact_lines[0]
    assert "Project Sync" not in fact_lines[0]
    assert "Alex" not in fact_lines[0]


def test_cross_source_invoice_vs_quote_exact_dollar_deltas():
    assert cross_source.format_dollar_delta(Decimal("1200.00"), Decimal("1450.00")) == "+$250.00 / +20.8%"
    assert cross_source.format_dollar_delta(Decimal("1000.00"), Decimal("850.00")) == "-$150.00 / -15.0%"

    quote_surv = _survivor(
        1, who="Acme Plumbing", sender_address="billing@acmeplumbing.example",
        title="Kitchen sink repair quote",
        text="Hi, our written quote for the kitchen sink repair is $1,200.00.",
        summary="Acme Plumbing quoted $1,200.00 for kitchen sink repair.",
    )
    invoice_surv = _survivor(
        2, who="Acme Plumbing", sender_address="billing@acmeplumbing.example",
        title="Invoice #402 — Kitchen sink repair",
        text="Please pay Invoice #402 for the kitchen sink repair. Amount due: $1,450.00.",
        asks="Pay Acme Plumbing invoice of $1,450.00",
        summary="Acme Plumbing sent Invoice #402 for $1,450.00.",
    )
    # Unrelated vendor/topic must NOT be cross-paired with Acme Plumbing.
    unrelated = _survivor(
        3, who="Joe Auto Shop", sender_address="service@joeauto.example",
        title="Brake pad invoice",
        text="Final invoice for brake replacement is $850.00.",
        asks="Pay Joe Auto Shop $850.00",
    )

    sched = {"calendar": [], "reminders": []}
    material, _ids = judge.build_input([quote_surv, invoice_surv, unrelated], sched, NOW, TZ)
    fact_lines = [line for line in material.splitlines() if "[FACT]" in line]
    assert len(fact_lines) == 1
    assert "$1,450.00" in fact_lines[0]
    assert "$1,200.00" in fact_lines[0]
    assert "+$250.00 / +20.8%" in fact_lines[0]
    assert "Joe" not in fact_lines[0]

    # Grounding check accepts the verified delta figures present in material.
    summary = "Acme Plumbing billed you $250.00 (+20.8%) above the $1,200.00 quote."
    assert guard.grounded(summary, material, allowed=set())


def test_cross_source_invoice_vs_quote_within_single_thread():
    single = _survivor(
        1, who="Bright Roofing",
        title="Roof inspection",
        text=(
            "Original estimate was $2,000.00.\n"
            "Final invoice total is $2,300.00 due Friday."
        ),
        asks="Pay roof invoice of $2,300.00 by Friday",
    )
    facts = cross_source.invoice_quote_deltas([single])
    assert len(facts) == 1
    assert "+$300.00 / +15.0%" in facts[0]
