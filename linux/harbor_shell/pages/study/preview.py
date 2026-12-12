"""Invented scenes for the Study page (kit/preview.py)."""
from __future__ import annotations

import time

from ..settings.fixtures.scenes import short, whole

HOUR = 3600.0
COURSE = "https://canvas.example.edu/courses/7"
PROVIDERS = [
    {"id": "openrouter", "label": "OpenRouter", "default_model": "a/one", "key_hint": "sk-or-…",
     "key_url": "https://openrouter.ai/keys",
     "models": [{"id": "a/one", "label": "Quick model"}, {"id": "a/two", "label": "Careful model"}]},
    {"id": "gemini", "label": "Gemini API", "default_model": "g", "key_hint": "AIza…",
     "key_url": "https://aistudio.google.com/apikey", "models": [{"id": "g", "label": "Gemini"}]}]


def _connector(ready: bool) -> dict:
    return {"provider": "openrouter", "model_id": "a/one", "ready": ready, "source": "study" if ready else "none",
            "providers": PROVIDERS}


def _full() -> dict:
    now = time.time()
    return {
        "connector": _connector(True), "sample": False, "last_import": now - 300,
        "courses": [{"id": "c1", "name": "Intro to Programming", "code": "CS 101", "grade": "B+", "score": 88},
                    {"id": "c2", "name": "Elementary Statistics", "code": "STAT 120", "grade": "A-", "score": 91},
                    {"id": "c3", "name": "Modern History", "active": False}],
        "assignments": [
            {"id": "a1", "course_id": "c1", "title": "Homework 5: Pointers", "due_ts": now + 5 * HOUR,
             "points": 20,
             "url": COURSE + "/assignments/5"},
            {"id": "a2", "course_id": "c2", "title": "Worksheet 8", "due_ts": now + 30 * HOUR, "points": 10},
            {"id": "a3", "course_id": "c1", "title": "Quiz 3", "kind": "quiz", "due_ts": now + 80 * HOUR},
            {"id": "a4", "course_id": "c2", "title": "Reading notes", "due_ts": now - 40 * HOUR,
             "status": "missing"},
            {"id": "a5", "course_id": "c1", "title": "Project plan", "due_ts": now + 300 * HOUR}],
        "materials": [
            {"id": "m1", "kind": "quiz", "title": "Pointers and memory", "course_id": "c1", "count": 2,
             "created_at": now - 2 * HOUR, "best_score": 0.75},
            {"id": "m2", "kind": "guide", "title": "Sampling, start to finish", "course_id": "c2", "count": 2,
             "created_at": now - 30 * HOUR}],
        "sources": [
            {"id": "s1", "course_id": "c1", "kind": "drive", "title": "Lecture 7: Pointers", "chars": 12_400,
             "url": "https://docs.google.com/presentation/d/1AbC/edit", "pages": 3, "deck_status": "ready"},
            {"id": "s2", "course_id": "c2", "kind": "slides", "title": "Week 8", "chars": 900,
             "url": "https://docs.google.com/presentation/d/2AbC/edit", "deck_status": "failed",
             "deck_error": "The file is too long."},
            {"id": "s3", "kind": "page", "title": "Syllabus", "chars": 4200}]}


def _ready(ctx, state: dict) -> None:
    now = time.time()
    ctx.api.reply("GET", "/setup/accounts", {"kinds": [{"id": "browser", "accounts": [
        {"id": "b", "state": "ok"}] if "courses" in state else []}]})
    ctx.api.reply("GET", "/study/state", state)
    ctx.api.reply("GET", "/study/settings", {"auto_prepare": True})
    ctx.api.reply("GET", "/assistant/today", {"generated_at": now, "blocks": [
        {"id": "study-block:a1", "kind": "study", "title": "Homework 5: Pointers", "start": now + HOUR,
         "end": now + 2 * HOUR, "added": False}]})


def _do(*actions):
    def then(page) -> None:
        for action, *value in actions:
            page.model.act(action, *value)
    return then


def first(ctx):
    _ready(ctx, {"connector": _connector(False)})


def home(ctx):
    _ready(ctx, _full())
    return _do((("due", "a1"),))


def course(ctx):
    _ready(ctx, _full())
    return _do((("course",), "c1"), (("ask", "material:m1"),))


def offline(ctx):
    ctx.api.reply("GET", "/study/state", None, 503)
    ctx.api.reply("GET", "/study/settings", None, 503)


def add_page(ctx):
    _ready(ctx, {"connector": _connector(True)})
    return _do((("screen", "paste"),), (("paste_send",),))


def key(ctx):
    _ready(ctx, {"connector": _connector(False)})
    ctx.api.reply("GET", "/linux/secrets", {"backend": "keyring", "state": "ready", "detail": ""})
    return _do((("screen", "key"),))


def drive(ctx):
    _ready(ctx, _full())
    ctx.api.reply("GET", "/study/drive/status", {"connected": True, "drive": True, "account": "sam@example.test",
                                                 "accounts": ["sam@example.test", "sam.school@example.test"]})
    ctx.api.reply("GET", "/study/drive/files", {"files": [
        {"id": "f1", "name": "Essay plan", "kind": "doc", "modified": time.time() - HOUR},
        {"id": "f2", "name": "Lecture 7: Pointers", "kind": "slides",
         "url": "https://docs.google.com/presentation/d/1AbC/edit"}]})
    return _do((("screen", "drive"),))


def find(ctx):
    _ready(ctx, _full())
    items = [
        {"id": "f_1", "kind": "slides", "title": "Week 9 slides", "url": "https://docs.google.com/a",
         "via": "drive"},
        {"id": "f_2", "kind": "article", "title": "Why arrays start at zero",
         "url": "https://news.example.test/b",
         "via": "web", "ask": "external"},
        {"id": "f_3", "kind": "page", "title": "Worked examples", "url": COURSE + "/pages/examples",
         "via": "browser"},
        {"id": "f_4", "kind": "other", "title": "Quiz 4", "url": COURSE + "/quizzes/4", "via": "none",
         "reason": "quiz"}]
    ctx.api.reply("POST", "/study/find/resolve", {"items": items})
    return _do((("course",), "c1"), (("screen", "find"),), (("draft", "find_links"), "https://docs.google.com/a"),
               (("find_look",),), (("find_pick", "f_2"), True))


def deck(ctx):
    _ready(ctx, _full())
    ctx.api.reply("GET", "/study/sources/s1/pages", {"pages": [
        {"page": 1, "title": "What a pointer is", "points": ["An address", "It has a type"]},
        {"page": 2, "title": "Following one", "points": ["Use * to read what it points at"]},
        {"page": 3, "title": "Null", "points": ["Points at nothing", "Check before you follow it"]}]})
    return _do((("deck_show", "s1"),), (("deck_pick", 2), True))


def _open(ctx, kind: str, body: dict, *actions):
    _ready(ctx, _full())
    ctx.api.reply("GET", "/study/materials/m1", {
        "id": "m1", "kind": kind, "title": "Pointers and memory", "course_id": "c1", "best_score": 0.75,
        "body": body})
    ctx.api.reply("POST", "/study/materials/m1/attempt", {"best_score": 0.75})
    return _do((("material_show", "m1"),), *actions)


def _question(prompt: str, answer: int) -> dict:
    return {"prompt": prompt, "choices": ["An address", "A number", "A file"], "answer": answer,
            "why": "A pointer holds where a value lives.", "slide": {"source_id": "s1", "page": 1}}


QUIZ = {"questions": [_question("What does a pointer hold?", 0), _question("What is NULL used for?", 1)]}


def quiz(ctx):
    return _open(ctx, "quiz", QUIZ, (("material_choose", 1),))


def score(ctx):
    return _open(ctx, "quiz", QUIZ, (("material_choose", 0),), (("material_next",),), (("material_choose", 0),),
                 (("material_next",),), (("material_review",),))


def cards(ctx):
    return _open(ctx, "flashcards", {"cards": [{"front": "Pointer", "back": "A value that holds an address"},
                                               {"front": "NULL", "back": "Points at nothing"}]},
                 (("material_flip",),))


def lesson(ctx):
    return _open(ctx, "lesson", {"steps": [
        {"title": "Make one", "explain": "Put a star in the type, and & before the value.",
         "example": "```c\nint n = 4;\nint *p = &n;\n```", "check": _question("What is in p?", 0)}]})


def guide(ctx):
    return _open(ctx, "guide", {
        "summary": "A pointer says where a value lives.", "practice": ["Draw the memory for int *p = &n;"],
        "sections": [{"heading": "Addresses", "points": ["Every value has one", "& gives you it"]},
                     {"heading": "Following", "points": ["* reads what is there"]}],
        "key_terms": [{"term": "Pointer", "meaning": "A value that holds an address"}]})


SCENES = {**whole({"first": first, "home": home, "course": course, "offline": offline, "add-page": add_page,
                   "key": key, "drive": drive, "find": find, "deck": deck, "quiz": quiz, "score": score,
                   "cards": cards, "lesson": lesson, "guide": guide}), "home-short": short(home)}
