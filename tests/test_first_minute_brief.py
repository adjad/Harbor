"""Item 5A, the first minute: once Calendar, Reminders or Mail is allowed in first-run
setup, the window shows today's Brief while the model still downloads. The preview
(app/Sources/HarborApp/OnboardingBrief.swift) reads `/assistant/today`, which the
service builds from what the app's readers post, with no model.

Driven through the real sync routes the readers post to (the world of
tests/test_day_changes_sources.py), with invented data only: no model, no network,
no real ~/.moe. The reply is saved as tests/fixtures/onboarding_brief_today.json
when WRITE_ONBOARDING_BRIEF_FIXTURE=1, and tests/OnboardingBriefChecks.swift parses that
file, so a change on either side that drops a section fails one of them."""
from __future__ import annotations

import json
import os
import time as _time
from pathlib import Path

import pytest

from tests.test_day_changes_sources import (  # noqa: F401  (`world` is a fixture)
    DAY, HOUR, NOW, ZONE, event, header, raw_row, reminder, world)

FIXTURE = Path(__file__).parent / "fixtures" / "onboarding_brief_today.json"

EVENT = "Made-up study group"
REMINDER = "Return the made-up library books"
TODO = "Email Sam the lab notes"
SUBJECT = "Budget numbers for the club"


def _grant_everything(world) -> None:
    """What the readers post the moment their access is granted."""
    world.calendar(event(EVENT, start=NOW + 2 * HOUR, end=NOW + 3 * HOUR))
    world.reminders(reminder(REMINDER, due=NOW + 5 * HOUR))
    world.notes(("Club", f"Things for this week\nTODO: {TODO}\nThe rest is plain text."))
    world.mail(headers=header(NOW - HOUR, SUBJECT), raw=raw_row(NOW - HOUR, SUBJECT))


def _today(world) -> dict:
    reply = world.local.get("/assistant/today", params=dict(day=DAY, timezone=ZONE))
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_today_after_a_grant_has_what_the_first_minute_preview_shows(world):
    started = _time.perf_counter()
    _grant_everything(world)
    plan = _today(world)
    elapsed = _time.perf_counter() - started
    # The service's part of "the Brief is visible within 10 s": syncs plus one read, far under it.
    assert elapsed < 5, f"sync and read took {elapsed:.2f} s"
    blocks = [b for b in plan["blocks"] + plan["workspace"]["proposed_plan"]["blocks"] if b["kind"] == "calendar"]
    assert any(b["title"] == EVENT for b in blocks), blocks
    attention = plan["workspace"]["attention"]
    sources = {(a["source"], a["title"]) for a in attention}
    assert ("reminders", REMINDER) in sources or any(
        d["source"] == "reminders" and d["title"] == REMINDER for d in plan["deadlines"]), sources
    assert ("notes", TODO) in sources, sources
    assert any(source == "email" and SUBJECT in title for source, title in sources), sources
    # Nothing in it came from a model: the inbox line, when there is one, is the built sentence.
    overview = plan["workspace"].get("mail_overview")
    assert overview is None or overview.get("source") != "model"
    if os.environ.get("WRITE_ONBOARDING_BRIEF_FIXTURE") == "1":
        FIXTURE.write_text(json.dumps(plan, indent=1, sort_keys=True) + "\n")


def test_the_committed_fixture_is_still_what_the_service_sends(world):
    """The Swift check reads the committed file: its sections must still be in a fresh reply."""
    _grant_everything(world)
    plan = _today(world)
    saved = json.loads(FIXTURE.read_text())
    for key in ("blocks", "deadlines", "all_day", "sources"):
        assert key in plan and key in saved, key
    for key in ("attention", "source_coverage", "proposed_plan"):
        assert key in plan["workspace"] and key in saved["workspace"], key
    fresh = {(a["source"], a["title"]) for a in plan["workspace"]["attention"]}
    kept = {(a["source"], a["title"]) for a in saved["workspace"]["attention"]}
    assert kept <= fresh, kept - fresh


def test_before_any_grant_today_answers_and_says_what_it_is_still_reading(world):
    """The preview's "Reading…" rows come from the service's own source health, not a guess."""
    plan = _today(world)
    assert set(plan["sources"]) >= {"calendar", "reminders"}
    for name in ("calendar", "reminders"):
        assert plan["sources"][name]["ready"] is False
    coverage = {row["source"]: row for row in plan["workspace"]["source_coverage"]}
    assert {"notes", "email"} <= set(coverage)


def _setup_source() -> str:
    return (Path(__file__).parents[1] / "app/Sources/HarborApp/FirstRunSetupView.swift").read_text()


def test_the_window_reads_today_only_on_your_apps_and_never_in_a_render_fixture():
    """Review of PR 303: a render fixture with Calendar allowed must not reach the service on this
    Mac (it would draw the owner's real day), and the heavy read stops off Your apps."""
    setup = _setup_source()
    polls = setup[setup.index("private var briefPolls: Bool {"):]
    polls = polls[:polls.index("\n    }\n")]
    assert "onYourApps: step == .permissions" in polls and "qaFixture: qaFixture" in polls
    sync = setup[setup.index("private func syncBriefLoader() {"):]
    assert "if briefPolls { brief.start() } else { brief.stop() }" in sync[:200]
    # Every start goes through the rule: no bare brief.start() elsewhere, a grant only while polling.
    assert setup.count("brief.start()") == 1
    assert "if granted && briefPolls {" in setup
    step_change = setup[setup.index(".onChange(of: step) { _, next in"):]
    assert "syncBriefLoader()" in step_change[:120]
    # A fixture without its own Brief never shows one; the lede only claims a download that runs.
    assert "briefFixed || !qaFixture && OnboardingBriefPace.shows(" in setup
    assert "modelArriving: brain.isArriving" in setup
    # The first read of a reopened window is not a grant.
    assert "OnboardingBriefPace.isNewGrant(before:" in setup
