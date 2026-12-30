"""The Research page's model, driven the way a person would, and the export on real folders."""
import os
import stat
import sys
from pathlib import Path

import pytest

from tests.linux.pages.fakes import FakeContext, check_words, said, press, type_in
from harbor_shell.pages.research.model import ResearchModel, plan_problem, when, GIVE_UP_AFTER

PLAN = {"title": "Bike lanes", "objective": "Do bike lanes help?", "depth": "standard",
        "subquestions": [{"id": "Q1", "question": "Do they cut crashes?"}, {"id": "Q2", "question": "What do they cost?"}],
        "allowed_domains": [], "blocked_domains": []}


def job(state="awaiting_approval", **more):
    return {"id": "j1", "state": state, "plan": PLAN, "prompt": "bike lanes", "sources": [], "report": {},
            "report_md": "", "evidence_count": 0, "last_seq": 0, "pinned": False, "error": "", **more}


def row(i, state="complete", title="Bike lanes", pinned=False, updated=1000.0):
    return {"id": i, "state": state, "plan": {"title": title, "objective": "why"}, "prompt": "p",
            "updated_at": updated, "pinned": pinned}


def page(routes=None):
    ctx = FakeContext({"GET /research/jobs": {"jobs": []}, **(routes or {})})
    model = ResearchModel(ctx, now=lambda: ctx.clock, wall=lambda: 5000.0)
    ctx.clock = 0.0
    return ctx, model


def opened(state="awaiting_approval", **more):
    ctx, model = page({"GET /research/jobs/j1": job(state, **more), "GET /research/jobs": {"jobs": [row("j1")]}})
    ctx.show()
    model.act(("open", "j1"))
    return ctx, model


def test_library_lists_filters_and_is_empty_politely():
    ctx, model = page({"GET /research/jobs": {"jobs": [row("a", title="Tea", updated=2), row("b", "running", "Bikes", True, 3)]}})
    ctx.show()
    text = said(model)
    assert text.index("Bikes") < text.index("Tea")
    check_words(model)
    press(model, "filter", value="pinned")
    assert "Tea" not in said(model)
    type_in(model, "query", "zzz")
    press(model, "search")
    assert "No matching research" in said(model)
    ctx2, empty = page()
    ctx2.show()
    assert "No research yet" in said(empty)
    check_words(empty)


def test_library_failure_and_offline_say_what_to_do():
    ctx, model = page({"GET /research/jobs": (500, {})})
    ctx.show()
    assert "Try again" in said(model) and "Couldn't load" in said(model)
    ctx.routes["GET /research/jobs"] = (0, None)
    press(model, "refresh")
    assert "isn't answering" in said(model)
    check_words(model)


def test_late_library_answer_does_not_overwrite_a_later_one():
    ctx, model = page({"GET /research/jobs": {"jobs": [row("old", title="Old one")]}})
    ctx.slow = True
    ctx.show()
    ctx.routes["GET /research/jobs"] = {"jobs": [row("new", title="New one")]}
    model.refresh()
    first, second = ctx.waiting
    ctx.waiting = []
    second()
    first()
    assert "New one" in said(model) and "Old one" not in said(model)


def test_pin_and_delete_asks_first():
    ctx, model = page({"GET /research/jobs": {"jobs": [row("a", title="Tea")]},
                       "POST /research/jobs/a/pin": {}, "DELETE /research/jobs/a": {"deleted": "a"}})
    ctx.show()
    press(model, "pin", "a", True)
    assert ("POST", "/research/jobs/a/pin", {"pinned": True}) in ctx.sent
    press(model, "ask", "delete:a")
    assert "Tea" in said(model) and "can't be undone" in said(model)
    assert not [s for s in ctx.sent if s[0] == "DELETE"]
    press(model, "never_mind")
    assert "can't be undone" not in said(model)
    press(model, "ask", "delete:a")
    press(model, "delete", "a")
    assert ("DELETE", "/research/jobs/a", {}) in ctx.sent
    assert "Tea" not in said(model)


def test_new_question_makes_a_plan_and_a_late_one_is_dropped():
    ctx, model = page({"POST /research/jobs": job()})
    ctx.show()
    press(model, "new")
    type_in(model, "question", "Do bike lanes help?")
    press(model, "depth", value="deep")
    ctx.slow = True
    press(model, "make_plan")
    assert "Drafting a plan" in said(model)
    press(model, "back")
    ctx.slow = False
    ctx.answer()
    assert model.mode == "library" and model.job_id == ""
    assert ("POST", "/research/jobs", {"prompt": "Do bike lanes help?", "depth": "deep"}) in ctx.sent


def test_plan_failure_keeps_the_question():
    ctx, model = page({"POST /research/jobs": (400, {"detail": "research prompt is required"})})
    ctx.show()
    press(model, "new")
    type_in(model, "question", "Anything")
    press(model, "make_plan")
    assert "Make a plan" in said(model) and "Harbor couldn't make a plan" in said(model)
    assert model.draft("question") == "Anything"


def test_plan_is_edited_checked_and_started():
    ctx, model = opened()
    assert "Review the plan" in said(model)
    check_words(model)
    type_in(model, "q1", "")
    press(model, "start")
    assert "at least two questions" in said(model)
    type_in(model, "q1", "What do they cost?")
    press(model, "add_question")
    type_in(model, "q2", "Who rides them?")
    type_in(model, "allowed", "example.test, other.test")
    ctx.routes["PATCH /research/jobs/j1/plan"] = job(**{"plan": {**PLAN, "allowed_domains": ["example.test"]}})
    ctx.routes["POST /research/jobs/j1/start"] = job("running")
    press(model, "start")
    patch = next(s for s in ctx.sent if s[0] == "PATCH")[2]["plan"]
    assert [q["question"] for q in patch["subquestions"]] == ["Do they cut crashes?", "What do they cost?", "Who rides them?"]
    assert patch["allowed_domains"] == ["example.test", "other.test"]
    assert model.phase == "running"
    assert ctx.streams and ctx.sent[-1][1].endswith("events?after=0")


def test_too_many_or_too_long_questions_are_refused_before_sending():
    assert "at most 6" in plan_problem("x", ["a"] * 7)
    assert "Question 2 is too long" in plan_problem("x", ["a", "b" * 401])
    ctx, model = opened()
    for _ in range(4):
        press(model, "add_question")
    assert model.nq == 6
    with pytest.raises(AssertionError):     # the button is off now
        press(model, "add_question")
    model.act(("add_question",))
    assert model.nq == 6


def test_start_failure_says_so_and_stays_on_the_plan():
    ctx, model = opened()
    ctx.routes["PATCH /research/jobs/j1/plan"] = job()
    ctx.routes["POST /research/jobs/j1/start"] = (500, {})
    press(model, "start")
    assert "couldn't start" in said(model).lower() and model.phase == "review"
    ctx.routes["PATCH /research/jobs/j1/plan"] = (422, {"detail": "A research plan needs at least two subquestions."})
    press(model, "start")
    assert "at least two" in said(model)


def test_progress_events_fill_the_page_and_pause_cancel_steer_work():
    ctx, model = opened("running")
    stream = ctx.streams[-1]
    for seq, ev in enumerate([{"type": "query", "query": "bike crashes"},
                              {"type": "source_found", "source_id": "s1", "title": "City report",
                               "url": "https://example.test/r", "domain": "example.test"},
                              {"type": "source_read", "source_id": "s1", "title": "City report",
                               "url": "https://example.test/r", "quality_class": "primary_source"},
                              {"type": "evidence"}], 1):
        stream.event({**ev, "seq": seq})
    text = said(model)
    assert "Searched: bike crashes" in text and "1 piece of evidence" in text and "1 source read" in text
    check_words(model)
    stream.event({"type": "query", "query": "again", "seq": 2})          # a repeat is ignored
    assert model.activity.count("Searched: again") == 0
    ctx.routes["POST /research/jobs/j1/pause"] = job("paused")
    press(model, "pause")
    assert model.phase == "paused" and "Resume" in said(model)
    ctx.routes["POST /research/jobs/j1/start"] = job("running")
    press(model, "pause")
    assert model.phase == "running"
    ctx.routes["POST /research/jobs/j1/steer"] = job("running")
    type_in(model, "steering", "Focus on cities")
    press(model, "steer")
    assert ("POST", "/research/jobs/j1/steer", {"text": "Focus on cities"}) in ctx.sent
    assert "Steered: Focus on cities" in said(model)
    ctx.routes["POST /research/jobs/j1/cancel"] = job("running")
    press(model, "cancel")
    assert "Cancelling" in said(model)


def test_steer_failure_gives_the_words_back():
    ctx, model = opened("running")
    ctx.routes["POST /research/jobs/j1/steer"] = (500, {})
    type_in(model, "steering", "More on cost")
    press(model, "steer")
    assert model.draft("steering") == "More on cost" and "Couldn't send" in said(model)


def test_pause_that_lands_after_the_job_finished_is_ignored():
    ctx, model = opened("running")
    ctx.slow = True
    press(model, "pause")
    ctx.streams[-1].event({"type": "report", "report": "Done.", "state": "complete", "seq": 1})
    ctx.slow = False
    ctx.answer()
    assert model.phase == "complete"


def test_stream_ending_early_reads_the_job_once_and_listens_again():
    ctx, model = opened("running")
    ctx.streams[-1].done(200, {})
    assert ctx.sent[-1][:2] == ("GET", "/research/jobs/j1")
    assert ctx.timers and "Reconnecting" in said(model)
    ctx.tick()
    assert len(ctx.streams) == 2


def test_stream_ending_on_a_finished_job_stops():
    ctx, model = opened("running")
    ctx.routes["GET /research/jobs/j1"] = job("complete", report_md="# Done", last_seq=9)
    ctx.streams[-1].done(200, {})
    assert model.phase == "complete" and not ctx.timers


def test_hiding_drops_the_stream_and_showing_picks_it_up():
    ctx, model = opened("running")
    first = ctx.streams[-1]
    ctx.hide()
    assert first.cancelled
    ctx.show()
    assert len(ctx.streams) == 2 and not ctx.streams[-1].cancelled


def test_a_job_that_is_gone_or_unreachable_ends_with_a_sentence():
    ctx, model = opened("running")
    ctx.streams[-1].done(404, {})
    assert "isn't on this computer any more" in said(model)
    ctx2, model2 = opened("running")
    ctx2.routes["GET /research/jobs/j1"] = (0, None)
    for _ in range(GIVE_UP_AFTER):
        ctx2.streams[-1].done(200, {})
        if not ctx2.timers:
            break
        ctx2.tick()
    assert "lost touch" in said(model2)
    check_words(model2)


def test_report_shows_markdown_sources_as_links_and_open_link_only_goes_to_the_web():
    data = job("complete", report_md="# Bike lanes\nThey help [1].", last_seq=4,
               sources=[{"source_id": "s1", "title": "City report", "url": "https://example.test/r",
                         "domain": "example.test", "status": "read"}],
               report={"sources": [{"n": 1, "title": "City report", "url": "https://example.test/r",
                                    "claim": "Crashes fell.", "quote": "Fell by a third."}],
                       "contradictions": [{"description": "One study disagrees."}]})
    ctx, model = opened("complete", **{k: v for k, v in data.items() if k not in ("id", "state")})
    assert "They help [1]." in said(model) and "Crashes fell." in said(model)
    check_words(model)
    press(model, "open_link", "https://example.test/r")
    model.act(("open_link", "file:///etc/passwd"))
    model.act(("open_link", "javascript:alert(1)"))
    assert ctx.uris == ["https://example.test/r"]


def test_cancelled_error_and_missing_jobs_have_views():
    ctx, model = opened("cancelled")
    assert "cancelled" in said(model).lower()
    ctx, model = opened("failed", error="The model stopped.")
    assert "The model stopped." in said(model) and "Load it again" in said(model)
    ctx, model = page({"GET /research/jobs/j9": (404, {"detail": "research job not found"})})
    ctx.show()
    model.act(("open", "j9"))
    assert "Couldn't open" in said(model)
    check_words(model)


def test_the_report_is_saved_where_the_person_picked(tmp_path):
    ctx, model = opened("complete", report_md="# Bike lanes\nBody", last_seq=2)
    press(model, "export")                  # the save window was closed
    assert list(tmp_path.iterdir()) == [] and ctx.notices == []
    ctx.save_path = str(tmp_path / "Bike lanes.md")
    press(model, "export")
    saved = tmp_path / "Bike lanes.md"
    assert saved.read_text() == "# Bike lanes\nBody" and stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert ctx.notices == ["Report saved."]


def test_a_report_that_cannot_be_saved_says_so(tmp_path):
    ctx, model = opened("complete", report_md="Body", last_seq=2)
    ctx.save_path = str(tmp_path / "gone" / "x.md")
    press(model, "export")
    assert "Couldn't save the report" in said(model)
    check_words(model)


def test_the_clock_counts_only_running_time():
    ctx, model = opened("running")
    ctx.clock = 30.0
    assert model.seconds() == 30
    ctx.streams[-1].event({"type": "status", "stage": "paused", "text": "Paused", "seq": 1})
    ctx.clock = 90.0
    assert model.seconds() == 30
    ctx.hide()
    assert not ctx.timers


def test_when_words():
    assert when(4990, 5000) == "just now" and when(5000 - 7300, 5000) == "2 hours ago"
    assert when(5000 - 90000, 5000) == "yesterday"


def test_ask_opens_it_with_a_question_or_a_saved_job_once():
    ctx, model = page({"GET /research/jobs/j1": job("complete", report_md="Done.")})
    ctx.show(prompt="Do bike lanes help?")
    assert model.drafts["question"] == "Do bike lanes help?" and "Make a plan" in said(model)
    assert not [s for s in ctx.sent if s[0] == "POST"]         # nothing starts by itself
    type_in(model, "question", "Do wide bike lanes help?")
    args = ctx.args
    ctx.hide()
    ctx.visible, ctx.args = True, args                         # the card opened again
    for fn in ctx.shown:
        fn()
    assert model.drafts["question"] == "Do wide bike lanes help?"
    ctx.show(job="j1")
    assert "Done." in said(model)


def test_a_citation_without_a_quote_shows_no_empty_quote_marks():
    _, model = opened("complete", report_md="Done.")
    model.citations = [{"n": 1, "title": "A study", "claim": "Crashes fell.", "quote": "", "url": ""}]
    assert "“" not in said(model)


def test_research_sse_stream_uses_get_method():
    """GET /research/jobs/{id}/events is GET-only on the service; POST would 405 and reconnect forever."""
    ctx, model = opened("running")
    assert len(ctx.streams) == 1
    assert ctx.streams[-1].method == "GET"
    assert ctx.streams[-1].path == "/research/jobs/j1/events?after=0"

    # Also verify through kit.fake.FakeContext, which records Call.http_method and FakeStream.method.
    from harbor_shell.kit.fake import FakeContext as KitFakeContext

    kit_ctx = KitFakeContext()
    kit_ctx.api.reply("GET", "/research/jobs", {"jobs": [row("j1", state="running")]})
    kit_ctx.api.reply("GET", "/research/jobs/j1", job("running"))
    kit_model = ResearchModel(kit_ctx)
    kit_ctx.show()
    kit_model.act(("open", "j1"))
    stream_calls = [c for c in kit_ctx.api.calls if c.method == "STREAM"]
    assert len(stream_calls) == 1
    assert stream_calls[0].path == "/research/jobs/j1/events?after=0"
    assert stream_calls[0].http_method == "GET"
    assert kit_ctx.api.streams[-1].method == "GET"
