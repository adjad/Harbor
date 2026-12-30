"""Invented scenes for the Learned page (kit/preview.py)."""
from __future__ import annotations

import time

from ..settings.fixtures.scenes import short, whole

PROFILE = {"name": "Sam", "about": "A student finishing a thesis.", "goals": ["Finish chapter two", "Run twice a week"],
           "struggles": ["Saying yes to too much"], "tone": "gentle", "detail": "short", "boundaries": "", "notes": "",
           "people": [{"name": "Maya", "relation": "sister", "note": "lives in Leeds"}]}


def _ready(ctx) -> None:
    ctx.api.reply("GET", "/profile", {"profile": PROFILE, "status": {"has_content": True, "local_only": True},
                                      "preview": ["Calls you Sam.", "Keeps one goal in view each morning."]})
    ctx.api.reply("GET", "/memory/status", {"count": 2, "proposals": 1, "unreviewed": 1, "capture_enabled": True,
                                            "worker": "idle", "jobs": {"queued": 0, "failed": 0}})
    ctx.api.reply("GET", "/memory/storage", {
        "local": True, "cloud": False, "sent_to": "", "vault": False,
        "line": "Stored locally on this computer · Never sent to cloud models"})
    ctx.api.reply("GET", "/memory/overview?limit=50", {
        "total": 2, "query": "", "offset": 0, "limit": 50, "mail_facts": True,
        "groups": [{"key": "people", "title": "People", "total": 1, "facts": [], "next_offset": None},
                   {"key": "preferences", "title": "Preferences & Habits", "total": 1, "facts": [], "next_offset": None}]})
    ctx.api.reply("GET", "/memory/mirror", {
        "enabled": False, "folder": "/home/sam/Documents/Harbor Memory", "two_way": False,
        "vault": False, "warning": "", "note": "", "default_folder": "/home/sam/Documents/Harbor Memory"})
    facts = [{"id": 1, "text": "Prefers trains to flying.", "category": "preference", "origin": "explicit",
              "status": "active", "pinned": True, "observed_at": 1796000000},
             {"id": 2, "text": "Maya's birthday is 3 March.", "category": "person", "origin": "automatic",
              "status": "active", "observed_at": 1796500000}]
    ctx.api.reply("GET", "/memory/facts?status=active&query=", {"facts": facts})
    ctx.api.reply("GET", "/memory/facts?status=proposed&query=", {"facts": [
        {"id": 3, "text": "Works from the library on Fridays.", "category": "routine", "origin": "automatic",
         "status": "proposed", "observed_at": 1796800000}]})
    ctx.api.reply("GET", "/behavior/settings", {"enabled": True, "env_override": None})
    ctx.api.reply("GET", "/behavior/patterns", {"patterns": [
        {"id": "p1", "kind": "habit", "statement": "You run on Tuesday evenings.", "confidence": 0.7, "support": 6,
         "opportunities": 8, "status": "confirmed"},
        {"id": "p2", "kind": "contact_rhythm", "statement": "You call Maya on Sundays.", "confidence": 0.4,
         "support": 3, "opportunities": 5, "status": "active"}]})
    ctx.api.reply("GET", "/behavior/predict?day=today", {"predictions": [
        {"kind": "habit", "subject": "Evening run", "ts": time.mktime((2026, 12, 8, 18, 30, 0, 0, 0, -1)), "because": "most Tuesdays"}]})


def about(ctx):
    _ready(ctx)


def _tab(name: str):
    def scene(ctx):
        _ready(ctx)
        return lambda page: page.model.act(("tab",), name)
    return scene


def offline(ctx):
    ctx.api.reply("GET", "/profile", None, 0)


SCENES = {**whole({"about": about, "facts": _tab("facts"), "review": _tab("review"), "habits": _tab("habits"),
          "offline": offline}), "about-short": short(about)}
