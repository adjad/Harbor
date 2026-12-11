"""Invented scenes for the Research page (kit/preview.py)."""
from __future__ import annotations

import time

from ..settings.fixtures.scenes import short, whole

PLAN = {"title": "Do bike lanes make streets safer?", "objective": "Find what studies say about bike lanes and crashes.",
        "depth": "standard", "allowed_domains": [], "blocked_domains": [],
        "subquestions": [{"id": "Q1", "question": "Do protected lanes cut crashes?"},
                         {"id": "Q2", "question": "What do they cost to build?"}]}
SOURCES = [{"source_id": "s1", "title": "City street study", "url": "https://city.example.test/study",
            "domain": "city.example.test", "status": "read"},
           {"source_id": "s2", "title": "Cost of lanes", "url": "https://roads.example.test/cost",
            "domain": "roads.example.test", "status": "found"}]
REPORT = """## Short answer

Protected lanes cut crashes by about a third in the cities studied [1]. Painted lanes did much less.

## What they cost

- A painted lane is cheap and quick.
- A protected lane costs far more, mostly for moving drains [2].
"""


def _job(state: str, **more) -> dict:
    return {"id": "j1", "state": state, "prompt": "Are bike lanes worth it?", "plan": PLAN, "last_seq": 0,
            "updated_at": time.time() - 4000, "sources": [], "evidence_count": 0, **more}


def _library(ctx) -> None:
    ctx.api.reply("GET", "/research/jobs", {"jobs": [
        _job("running", pinned=True),
        {"id": "j2", "state": "complete", "prompt": "Best soil for tomatoes in pots", "updated_at": time.time() - 90000},
        {"id": "j3", "state": "awaiting_approval", "prompt": "How do heat pumps work in old houses?",
         "updated_at": time.time() - 400000}]})


def library(ctx):
    _library(ctx)


def empty(ctx):
    ctx.api.reply("GET", "/research/jobs", {"jobs": []})


def new(ctx):
    _library(ctx)
    return lambda page: page.model.act(("new",))


def _opened(ctx, job: dict):
    _library(ctx)
    ctx.api.reply("GET", "/research/jobs/j1", job)
    return lambda page: page.model.act(("open", "j1"))


def plan(ctx):
    return _opened(ctx, _job("awaiting_approval"))


def running(ctx):
    show = _opened(ctx, _job("running", sources=SOURCES, evidence_count=4))

    def after(page):
        show(page)
        ctx.api.streams[-1].send({"type": "query", "query": "protected bike lane crash study", "seq": 1},
                                 {"type": "status", "text": "Reading City street study", "seq": 2})
    return after


def report(ctx):
    cited = [{"n": 1, "title": "City street study", "url": "https://city.example.test/study",
              "claim": "Crashes fell by a third.", "quote": "a fall of 34 percent over three years"},
             {"n": 2, "title": "Cost of lanes", "url": "https://roads.example.test/cost", "claim": "Drains cost most."}]
    return _opened(ctx, _job("complete", sources=SOURCES, evidence_count=9, report_md=REPORT,
                             report={"sources": cited, "contradictions": []}))


SCENES = {**whole({"library": library, "empty": empty, "new": new, "plan": plan, "running": running, "report": report}), "plan-short": short(plan)}
