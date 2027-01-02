"""The Study page: what a person sees and what it sends. Every course, link and name is invented."""
import copy
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tests.linux.pages.fakes import FakeContext, check_words, nodes, press, said, spec, type_in
from harbor_shell.pages.study.model import StudyModel

ZONE = "America/Los_Angeles"
NOW = datetime(2026, 11, 14, 10, tzinfo=ZoneInfo(ZONE)).timestamp()
HOUR = 3600
CANVAS = "https://canvas.example.edu/courses/7"
KEY = "sk-or-invented-000"

PROVIDERS = [
    {"id": "openrouter", "label": "OpenRouter", "default_model": "a/one", "key_url": "https://openrouter.ai/keys",
     "key_hint": "sk-or-…", "models": [{"id": "a/one", "label": "One"}, {"id": "a/two", "label": "Two"}]},
    {"id": "gemini", "label": "Gemini API", "default_model": "g-pro", "key_hint": "AIza…",
     "key_url": "https://aistudio.google.com/apikey", "models": [{"id": "g-pro", "label": "Gemini Pro"}]}]


def connector(**more):
    return {"provider": "openrouter", "model_id": "a/one", "ready": True, "source": "study",
            "providers": PROVIDERS,
            "long_context": False, **more}


EMPTY = {"connector": connector(ready=False, source="none"), "sample": False, "last_import": None, "courses": [],
         "assignments": [], "materials": [], "sources": []}
FULL = {
    "connector": connector(), "sample": False, "last_import": NOW - 300,
    "courses": [{"id": "c1", "name": "Intro to Programming", "code": "CS 101", "grade": "B+", "score": 87.5,
                 "url": CANVAS},
                {"id": "c2", "name": "Modern History", "active": False}],
    "assignments": [
        {"id": "a1", "course_id": "c1", "title": "Homework 5", "due_ts": NOW + 5 * HOUR, "points": 20,
         "status": "upcoming", "url": CANVAS + "/assignments/5"},
        {"id": "a2", "course_id": "c1", "title": "Quiz 3", "kind": "quiz", "due_ts": NOW + 30 * HOUR,
         "status": "upcoming", "url": CANVAS + "/quizzes/3/take"},
        {"id": "a3", "course_id": "c2", "title": "Essay draft", "due_ts": NOW - 40 * HOUR, "status": "missing"}],
    "materials": [{"id": "m1", "kind": "quiz", "title": "Pointers quiz", "course_id": "c1", "count": 2,
                   "created_at": NOW - 2 * HOUR, "best_score": 0.5}],
    "sources": [
        {"id": "s1", "course_id": "c1", "kind": "drive", "title": "Lecture 7", "chars": 4200, "created_at": 9,
         "url": "https://docs.google.com/presentation/d/1AbC/edit", "pages": 3, "deck_status": "ready"},
        {"id": "s2", "course_id": None, "kind": "page", "title": "Syllabus", "chars": 900, "created_at": 5}]}


def question(prompt, answer=0):
    return {"prompt": prompt, "choices": ["Yes", "No"], "answer": answer, "why": "Because it is.",
            "slide": {"source_id": "s1", "page": 2}}


def material(kind, body, ident="m1", **more):
    return {"id": ident, "kind": kind, "title": "Pointers quiz", "course_id": "c1", "created_at": NOW,
            "body": body,
            "best_score": None, "sample": False, **more}


QUIZ = material("quiz", {"questions": [question("Is a pointer an address?"), question("Is null a page?", 1)]})


def page(state=FULL, show=True, args=None, **routes):
    base = {"GET /study/state": copy.deepcopy(state), "GET /study/settings": {"auto_prepare": False},
            "GET /assistant/today": {"blocks": [], "generated_at": NOW}, "GET /study/materials/m1": QUIZ,
            "GET /linux/secrets": {"backend": "keyring", "state": "ready", "detail": ""}}
    ctx = FakeContext({**base, **routes})
    model = StudyModel(ctx, now=lambda: NOW, zone=ZONE, h24=False)
    if show:
        ctx.show(**(args or {}))
    return ctx, model


def bodies(ctx, method, path):
    return [body for m, p, body in ctx.sent if m == method and p.split("?")[0] == path]


def refuse(code, status=502, message=None):
    return lambda body: (status, {"detail": code, "message": message})


# --- the first view -------------------------------------------------------------------------

def test_opening_waits_quietly_then_offers_a_first_page_and_the_sample():
    ctx, model = page(EMPTY, show=False, **{"POST /study/sample": {**FULL, "sample": True}})
    ctx.slow = True
    ctx.show()
    assert "Opening Study…" in said(model)
    check_words(model)
    ctx.slow = False
    ctx.answer()
    assert "Nothing from school yet" in said(model) and "Add a key to make study material." in said(model)
    check_words(model)
    press(model, "sample")
    assert bodies(ctx, "POST", "/study/sample") == [{"timezone": ZONE}]
    assert "This is sample data." in said(model) and "Homework 5" in said(model)
    check_words(model)


def test_offline_says_so_and_tries_again():
    ctx, model = page(**{"GET /study/state": (0, None)})
    assert "Study didn't open" in said(model) and "isn't answering" in said(model)
    check_words(model)
    ctx.routes["GET /study/state"] = FULL
    press(model, "reload")
    assert "Homework 5" in said(model) and "isn't answering" not in said(model)


def test_an_older_answer_never_replaces_a_newer_one():
    ctx, model = page(show=False, **{"DELETE /study/data": EMPTY})
    ctx.show()
    ctx.slow = True
    model.load()
    press(model, "ask", "clear")
    assert "everything Study made on this computer" in said(model) and not bodies(ctx, "DELETE", "/study/data")
    press(model, "clear_data")
    older, newer = ctx.waiting
    newer()
    assert "Nothing from school yet" in said(model) and "removed from this computer" in said(model)
    older()
    assert "Nothing from school yet" in said(model)


def test_keeping_the_data_sends_nothing():
    ctx, model = page()
    press(model, "ask", "clear")
    press(model, "never_mind")
    assert "Remove your school data?" not in said(model) and not bodies(ctx, "DELETE", "/study/data")


# --- what is due ------------------------------------------------------------------------------

def test_due_work_by_course():
    ctx, model = page()
    text = said(model)
    assert text.index("Essay draft") < text.index("Homework 5") < text.index("Quiz 3")
    assert "Missing since Nov 12 · Modern History" in text and "Due today, 3:00 PM · CS 101 · 20 pts" in text
    assert "CS 101 B+ · 88%" in text and "+1 more" in text
    check_words(model)
    press(model, "course", value="c1")
    assert "Essay draft" not in said(model)
    press(model, "course", value="c1")
    assert "Essay draft" in said(model)
    press(model, "course", value="more")
    assert "+1 more" not in said(model)


def test_only_a_safe_link_can_be_opened():
    ctx, model = page()
    press(model, "due", "a1")
    press(model, "open_link")
    assert ctx.uris == [CANVAS + "/assignments/5"]
    press(model, "due", "a2")
    assert spec.find(model.view(), "open_link") is None         # its link starts the quiz
    model.act(("open_link", CANVAS + "/quizzes/3/take"))
    model.act(("open_link", "http://example.test/"))
    assert len(ctx.uris) == 1


def test_long_lists_are_cut_until_asked():
    state = {**FULL, "assignments": [{"id": f"x{i}", "course_id": "c1", "title": f"Task {i}",
                                      "due_ts": NOW + i * 60}
                                     for i in range(1, 7)]}
    _, model = page(state)
    assert "Task 4" in said(model) and "Task 5" not in said(model) and "Show all (6)" in said(model)
    press(model, "more", "due", True)
    assert "Task 6" in said(model) and "Show fewer" in said(model)


# --- adding a page by pasting it ----------------------------------------------------------------

def pasting(**routes):
    ctx, model = page(EMPTY, **routes)
    press(model, "screen", "paste")
    return ctx, model


def test_a_pasted_page_is_read_and_then_forgotten():
    ctx, model = pasting(**{"POST /study/import": {
        "courses": 1, "assignments": 3, "pages": [{"url": "x", "kind": "grades", "recognized": True}],
        "state": FULL}})
    check_words(model)
    type_in(model, "paste_url", f"  {CANVAS}/grades#tab ")
    type_in(model, "paste_title", "Grades for Sam")
    type_in(model, "paste_text", "Homework 5 18/20 " * 10_000)
    press(model, "paste_send")
    sent = bodies(ctx, "POST", "/study/import")[0]
    assert sent["timezone"] == ZONE and sent["pages"][0]["url"] == f"{CANVAS}/grades"
    assert sent["pages"][0]["title"] == "Grades for Sam" and len(sent["pages"][0]["text"]) == 150_000
    assert "Read 1 page: 1 course, 3 assignments." in said(model) and "Homework 5" in said(model)
    assert not model.draft("paste_text") and not model.draft("paste_url")


@pytest.mark.parametrize("url, text, says", [
    ("", "Homework", "Paste the page's address too"),
    ("https://shop.example.com/", "Homework", "isn't a school site"),
    (CANVAS + "/quizzes/3/take", "Question 1", "looks like a quiz"),
    (CANVAS + "/quizzes/3", "Q", "looks like a quiz"),
    (CANVAS + "/grades", "  ", "Paste the page's text")])
def test_a_page_that_cannot_be_read_is_not_sent(url, text, says):
    ctx, model = pasting()
    type_in(model, "paste_url", url)
    type_in(model, "paste_text", text)
    press(model, "paste_send")
    assert says in said(model) and not bodies(ctx, "POST", "/study/import")
    check_words(model)


READ = f"/browser/link/study?timezone={ZONE}"


def paired(state="ok"):
    return {"GET /setup/accounts": {"kinds": [{"id": "imap", "accounts": [{"id": "a", "state": "ok"}]},
                                              {"id": "browser", "accounts": [{"id": "b", "state": state}]}]}}


def test_a_connected_browser_offers_to_read_the_open_pages():
    read = {"state": FULL, "pages": [{"recognized": True}], "courses": 2, "assignments": 5}
    ctx, model = page(EMPTY, **{**paired(), f"POST {READ}": read})
    check_words(model)
    press(model, "read_browser")
    assert bodies(ctx, "POST", "/browser/link/study") == [{}] and "Coming up" in said(model)
    ctx.routes[f"POST {READ}"] = (409, {"detail": "no_pages", "message": "No school page is open."})
    press(model, "read_browser")
    assert "No school page is open." in said(model)
    ctx.routes[f"POST {READ}"] = {**read, "pages": [{"recognized": False}]}
    press(model, "read_browser")
    assert "didn't find courses or assignments" in said(model)


@pytest.mark.parametrize("routes", [{"GET /setup/accounts": {"kinds": []}}, {"GET /setup/accounts": (0, None)},
                                    paired("reconnect")])
def test_without_a_browser_only_pasting_is_offered(routes):
    _, model = page(EMPTY, **routes)
    assert spec.find(model.view(), "read_browser") is None and spec.find(model.view(), "screen", "paste")


def test_a_page_study_does_not_know_stays_in_the_form():
    ctx, model = pasting(**{"POST /study/import": {
        "courses": 0, "assignments": 0, "pages": [{"url": "x", "kind": "other", "recognized": False}],
        "state": EMPTY}})
    type_in(model, "paste_url", CANVAS)
    type_in(model, "paste_text", "Welcome")
    press(model, "paste_send")
    assert "didn't find courses or assignments" in said(model) and model.draft("paste_text") == "Welcome"
    ctx.routes["POST /study/import"] = (0, None)
    press(model, "paste_send")
    assert "isn't answering" in said(model) and model.draft("paste_text") == "Welcome"
    check_words(model)


# --- making something -----------------------------------------------------------------------------

def test_a_quiz_for_an_assignment_opens_when_it_is_ready():
    ctx, model = page(**{"POST /study/generate": QUIZ})
    ctx.slow = True
    press(model, "due", "a2")
    press(model, "make_for", "a2", "quiz")
    assert bodies(ctx, "POST", "/study/generate") == [{"kind": "quiz", "assignment_id": "a2", "course_id": "c1"}]
    assert "Writing a quiz…" in said(model)
    check_words(model)
    model.act(("make", "guide"))
    assert len(bodies(ctx, "POST", "/study/generate")) == 1     # one at a time
    ctx.answer()
    assert "Is a pointer an address?" in said(model) and "AI-made from your course pages" in said(model)


def test_a_topic_with_my_sources():
    ctx, model = page(**{"POST /study/generate": refuse("busy")})
    press(model, "course", value="c1")
    press(model, "use_sources", value=True)
    type_in(model, "topic", " Recursion ")
    press(model, "make", "guide")
    assert bodies(ctx, "POST", "/study/generate") == [
        {"kind": "guide", "topic": "Recursion", "course_id": "c1", "source_ids": ["s1", "s2"]}]
    assert "busy right now" in said(model) and model.draft("topic") == " Recursion "
    check_words(model)
    ctx.routes["POST /study/generate"] = QUIZ
    press(model, "make", "guide")
    assert model.draft("topic") == ""


def test_the_whole_course_and_nothing_to_go_on():
    ctx, model = page(**{"POST /study/generate": QUIZ})
    press(model, "make", "quiz")
    assert "Type a topic, or pick a course" in said(model) and not bodies(ctx, "POST", "/study/generate")
    press(model, "course", value="c1")
    ctx.slow = True
    press(model, "make_whole")
    assert bodies(ctx, "POST", "/study/generate") == [{"kind": "guide", "course_id": "c1", "whole_course": True}]
    assert "Reading all of CS 101: 1 source (about 700 words), 2 assignments… writing your study guide" in said(model)


def test_what_was_made_never_pulls_a_person_back():
    ctx, model = page(**{"POST /study/generate": material("guide", {"summary": "Short."}, "m2",
                                                          title="Recursion")})
    ctx.slow = True
    type_in(model, "topic", "Recursion")
    press(model, "make", "guide")
    press(model, "screen", "key")
    ctx.answer()
    assert "Study model" in said(model) and "Recursion is ready in Made for you." in said(model)


def test_without_a_key_making_asks_for_one():
    ctx, model = page({**FULL, "connector": connector(ready=False, source="none")})
    type_in(model, "topic", "Recursion")
    press(model, "make", "quiz")
    assert "Add a Study key first." in said(model) and spec.find(model.view(), "key_save") is not None
    assert not bodies(ctx, "POST", "/study/generate")
    check_words(model)


def test_a_key_that_went_missing_opens_the_key_form():
    ctx, model = page(**{"POST /study/generate": refuse(
        "missing", 409,
        "Harbor could not read the Study key from your Keychain. If macOS asked, choose Always Allow.")})
    type_in(model, "topic", "Recursion")
    press(model, "make", "quiz")
    assert "couldn't read your Study key" in said(model) and "Provider" in [
        n.label for n in model.view().body if isinstance(n, spec.Chips)]
    check_words(model)


# --- reading and using what was made ------------------------------------------------------------------

def test_a_quiz_is_scored_saved_once_and_reviewed():
    ctx, model = page(**{"POST /study/materials/m1/attempt": {"best_score": 1.0}})
    press(model, "material_show", "m1")
    assert "Question 1 of 2" in said(model) and spec.find(model.view(), "material_next") is None
    check_words(model)
    press(model, "material_choose", 0)
    assert "That's right." in said(model) and "From Lecture 7 · p. 2" in said(model)
    assert spec.find(model.view(), "material_choose") is None       # the first answer stays
    press(model, "material_next")
    press(model, "material_choose", 0)
    assert "Not quite." in said(model) and "Right answer" in said(model)
    press(model, "material_next")
    assert "1 of 2" in said(model) and "A good start." in said(model)
    attempts = bodies(ctx, "POST", "/study/materials/m1/attempt")
    assert attempts == [{"correct": 1, "total": 2, "missed": [1]}]
    press(model, "material_review")
    assert "2. Is null a page?" in said(model)
    check_words(model)
    press(model, "material_restart")
    assert "Question 1 of 2" in said(model) and len(attempts) == 1
    press(model, "back")
    assert "Best 100%" in said(model)


def test_a_score_that_was_not_saved_can_be_saved_again():
    ctx, model = page(**{"POST /study/materials/m1/attempt": (0, None)})
    press(model, "material_show", "m1")
    for choice in (0, 1):
        press(model, "material_choose", choice)
        press(model, "material_next")
    assert "Your score wasn't saved" in said(model)
    check_words(model)
    ctx.routes["POST /study/materials/m1/attempt"] = {"best_score": 1.0}
    press(model, "material_save")
    assert "wasn't saved" not in said(model)
    assert bodies(ctx, "POST", "/study/materials/m1/attempt") == [{"correct": 2, "total": 2}] * 2


def test_cards_record_what_was_known_first_time():
    deck = material("flashcards", {"cards": [{"front": "list", "back": "Ordered"},
                                             {"front": "set", "back": "Unique"}]})
    ctx, model = page(**{"GET /study/materials/m1": deck,
                         "POST /study/materials/m1/attempt": {"best_score": 0.5}})
    press(model, "material_show", "m1")
    assert "Ordered" not in said(model) and spec.find(model.view(), "material_mark") is None
    press(model, "material_flip")
    assert "Ordered" in said(model)
    press(model, "material_mark", False)
    for _ in range(2):
        press(model, "material_flip")
        press(model, "material_mark", True)
    assert "All 2 cards known. 1 card took another look." in said(model)
    assert bodies(ctx, "POST", "/study/materials/m1/attempt") == [{"correct": 1, "total": 2, "missed": [0]}]
    check_words(model)


def test_a_lesson_waits_for_its_check():
    lesson = material("lesson", {"steps": [
        {"title": "Addresses", "explain": "Memory has numbers.", "example": "```c\nint *p;\n```", "check": None},
        {"title": "Null", "explain": "Points nowhere.", "check": question("Is null a pointer?")}]})
    ctx, model = page(**{"GET /study/materials/m1": lesson,
                         "POST /study/materials/m1/attempt": {"best_score": 1}})
    press(model, "material_show", "m1")
    assert "Step 1 of 2" in said(model) and "int *p;" in said(model) and "```" not in said(model)
    press(model, "material_next")
    assert not spec.find(model.view(), "material_next").enabled and "Answer the check to go on." in said(model)
    press(model, "material_choose", 0)
    press(model, "material_next")
    assert "1 of 1 check right. Lovely work." in said(model)
    assert bodies(ctx, "POST", "/study/materials/m1/attempt") == [{"correct": 1, "total": 1}]
    check_words(model)


def test_a_guide_is_shown_as_text():
    guide = material("guide", {"summary": "[Open me](https://evil.example)", "practice": ["Trace a list"],
                               "sections": [{"heading": "Addresses", "points": ["Every box has one"]}],
                               "key_terms": [{"term": "Pointer", "meaning": "An address"}]})
    _, model = page(**{"GET /study/materials/m1": guide})
    press(model, "material_show", "m1")
    assert "[Open me](https://evil.example)" in said(model) and "1.  Trace a list" in said(model)
    assert spec.find(model.view(), "open_link") is None
    check_words(model)


def test_a_slow_material_never_replaces_the_one_opened_after_it():
    state = {**FULL, "materials": [*FULL["materials"],
                                   {"id": "m2", "kind": "quiz", "title": "Other", "count": 1}]}
    ctx, model = page(state, **{"GET /study/materials/m2": material("quiz",
                                                                    {"questions": [question("Second?")]}, "m2")})
    ctx.slow = True
    press(model, "material_show", "m1")
    press(model, "back")
    press(model, "material_show", "m2")
    first, second = ctx.waiting
    second()
    first()
    assert "Second?" in said(model) and "Is a pointer" not in said(model)


def test_a_material_that_is_gone():
    ctx, model = page(args={"material": "gone/../x"},
                      **{"GET /study/materials/gone%2F..%2Fx": refuse("not_found", 404)})
    assert "That isn't here anymore." in said(model)
    check_words(model)
    press(model, "back")
    assert "Coming up" in said(model)


def test_removing_a_material_names_it_and_asks():
    ctx, model = page(**{"DELETE /study/materials/m1": {"deleted": True}})
    press(model, "ask", "material:m1")
    assert 'Remove "Pointers quiz"?' in said(model) and not bodies(ctx, "DELETE", "/study/materials/m1")
    ctx.routes["GET /study/state"] = {**FULL, "materials": []}
    press(model, "material_delete", "m1")
    assert "Pointers quiz" not in said(model) and "Nothing made yet." in said(model)


# --- sources and slides ---------------------------------------------------------------------------------

def test_sources_by_course_and_removing_one():
    ctx, model = page(**{"DELETE /study/sources/s2": {"state": {**FULL, "sources": FULL["sources"][:1]}}})
    text = said(model)
    assert "Google Slides · about 700 words · 3 pages" in text
    assert text.index("Lecture 7") < text.index("Not in a course")
    press(model, "ask", "source:s2")
    assert "Nothing changes on your school site." in said(model)
    press(model, "source_remove", "s2")
    assert "Syllabus" not in said(model)


def test_slides_being_read_are_watched_only_while_the_page_is_open():
    def state(**deck):
        return {**FULL, "sources": [{**FULL["sources"][0], "pages": 0, **deck}]}
    ctx, model = page(state(deck_status="reading"))
    assert "Reading slides…" in said(model) and len(ctx.timers) == 1
    ctx.tick()
    assert len(ctx.timers) == 1
    ctx.hide()
    assert ctx.timers == []
    ctx.show()
    ctx.routes["GET /study/state"] = state(deck_status="failed", deck_error="Too many pages.")
    ctx.tick()
    assert "Couldn't read the slides: Too many pages." in said(model) and ctx.timers == []
    check_words(model)
    ctx.routes["POST /study/drive/add"] = {"source": {"id": "s1"}, "state": state(deck_status="reading")}
    press(model, "source_again", "s1")
    assert bodies(ctx, "POST", "/study/drive/add") == [{"file_id": "1AbC", "course_id": "c1"}]
    assert len(ctx.timers) == 1


def test_making_cards_from_picked_slides():
    pages = {"pages": [{"page": n, "title": f"Part {n}", "points": ["An address"]} for n in (1, 2, 3)]}
    ctx, model = page(**{"GET /study/sources/s1/pages": pages, "POST /study/generate": QUIZ})
    press(model, "deck_show", "s1")
    assert "Uses every page" in said(model) and "p. 2 · Part 2" in said(model)
    check_words(model)
    press(model, "deck_pick", 3, value=True)
    press(model, "deck_pick", 1, value=True)
    assert "Uses 2 pages" in said(model)
    press(model, "deck_make", "flashcards")
    assert bodies(ctx, "POST", "/study/generate") == [{
        "kind": "flashcards", "topic": "Lecture 7",
        "pages": [{"source_id": "s1", "page": 1}, {"source_id": "s1", "page": 3}]}]


def test_slides_that_do_not_open():
    ctx, model = page(**{"GET /study/sources/s1/pages": (0, None)})
    press(model, "deck_show", "s1")
    assert "The pages didn't open" in said(model) and "isn't answering" in said(model)
    check_words(model)


# --- Google Drive -------------------------------------------------------------------------------------------

DRIVE = {"connected": True, "drive": True, "account": "sam@example.test", "accounts": ["sam@example.test"]}
FILES = {"files": [{"id": "f1", "name": "Essay plan", "kind": "doc", "modified": NOW - HOUR,
                    "url": "https://docs.google.com/document/d/f1"},
                   {"id": "f2", "name": "Lecture 7", "kind": "slides",
                    "url": "https://docs.google.com/presentation/d/1AbC/edit"}]}


def driving(**routes):
    ctx, model = page(**{"GET /study/drive/status": DRIVE, "GET /study/drive/files": FILES, **routes})
    press(model, "screen", "drive")
    return ctx, model


def test_adding_a_drive_file_to_a_course():
    ctx, model = driving(**{"POST /study/drive/add": {"source": {"id": "s9"}, "state": FULL}})
    assert "Doc · Edited today" in said(model) and "Slides · Added" in said(model)
    check_words(model)
    press(model, "drive_course", value="c1")
    press(model, "drive_add", "f1")
    assert bodies(ctx, "POST", "/study/drive/add") == [{"file_id": "f1", "course_id": "c1"}]


def test_a_search_drops_the_slower_answer():
    ctx, model = driving()
    ctx.slow = True
    type_in(model, "drive_query", "C++")
    press(model, "drive_search")
    assert bodies(ctx, "GET", "/study/drive/files")[-1] == {"q": "C++", "limit": 25}
    type_in(model, "drive_query", "Maps")
    press(model, "drive_search")
    older, newer = ctx.waiting
    ctx.routes["GET /study/drive/files"] = {"files": []}
    newer()
    assert "Looking in your Drive…" not in said(model)
    model.screens["drive"].files = []
    older()
    assert "Nothing matches that." in said(model)


@pytest.mark.parametrize("route, says", [
    ({"GET /study/drive/status": {"connected": False, "drive": False,
                                  "message": "Connect Google in Settings ▸ Accounts."}},
     "Google isn't connected yet."),
    ({"GET /study/drive/status": {"connected": True, "drive": False}}, "Google is connected without Drive."),
    ({"GET /study/drive/files": refuse("drive_off", 409, "Turn on the Google Drive API in Google Cloud.")},
     "Turn on the Google Drive API"),
    ({"GET /study/drive/files": refuse("google_error", 502, "Google Drive is slow. Try again.")},
     "Google Drive is slow."),
    ({"GET /study/drive/status": (0, None)}, "isn't answering")])
def test_drive_says_what_is_in_the_way(route, says):
    _, model = driving(**route)
    assert says in said(model) and "Try again" in said(model)
    check_words(model)


# --- Find materials -------------------------------------------------------------------------------------------

def found(ident, **more):
    return {"id": ident, "kind": "article", "title": ident, "url": f"https://example.test/{ident}", "via": "web",
            "known": False, **more}


def finding(*items, **routes):
    ctx, model = page(**{"POST /study/find/resolve": {"items": list(items)}, **routes})
    press(model, "course", value="c1")
    press(model, "screen", "find")
    return ctx, model


def look(model,
         text="Week 3 slides https://example.test/plain\nhttps://example.test/ask\nhttps://example.test/lost"):
    type_in(model, "find_links", text)
    press(model, "find_look")


def test_links_are_sorted_and_only_the_picked_ones_are_added():
    ctx, model = finding(
        found("plain", kind="slides", via="drive"), found("ask", ask="external"),
        found("refused", kind="other", via="none", reason="quiz"), found("midterm"),
        **{"POST /study/find/add": {"added": [{"id": "n", "url": "https://example.test/plain",
                                               "deck_status": "reading"}], "failed": [], "state": FULL}})
    assert "school's rules on AI tools" in said(model)
    check_words(model)
    look(model)
    links = bodies(ctx, "POST", "/study/find/resolve")[0]
    assert links["course_id"] == "c1" and links["links"][0] == {"title": "Week 3 slides",
                                                                "url": "https://example.test/plain"}
    text = said(model)
    assert "Can't open: test or quiz" in text and "Not opened: sounds like a test or quiz" in text
    assert "Outside link · asks first" in text and "Add (1)" in text
    check_words(model)
    press(model, "find_add")
    sent = bodies(ctx, "POST", "/study/find/add")[0]
    assert [i["url"] for i in sent["items"]] == ["https://example.test/plain"] and "text" not in sent["items"][0]
    assert "Added 1 · Reading slides…" in said(model)
    check_words(model)


def test_an_outside_link_is_read_only_after_its_own_yes():
    ctx, model = finding(found("ask", ask="external"))
    look(model)
    press(model, "find_pick", "ask", value=True)
    assert "Read this link from example.test?" in said(model) and not spec.find(model.view(), "find_add").enabled
    check_words(model)
    model.screens["find"].selected.add("ask")           # picked some other way, it still isn't sent
    assert not model.screens["find"].chosen()
    model.screens["find"].selected.clear()
    press(model, "find_answer", "ask", False)
    assert not spec.find(model.view(), "find_add").enabled
    press(model, "find_pick", "ask", value=True)
    press(model, "find_answer", "ask", True)
    assert "Add (1)" in said(model)


def test_a_refused_link_cannot_be_picked():
    _, model = finding(found("refused", kind="other", via="none", reason="graded"), found("exam"))
    look(model)
    assert spec.find(model.view(), "find_pick") is None
    model.act(("find_pick", "exam"), True)
    assert not model.screens["find"].chosen()


def test_a_course_page_needs_its_text():
    ctx, model = finding(found("notes", kind="page", via="browser"),
                         **{"POST /study/find/add": {"added": [], "failed": [
                             {"url": "https://example.test/notes", "code": "x", "message": ""}], "state": FULL}})
    look(model)
    assert "Needs its text." in said(model)
    press(model, "find_write", "notes")
    type_in(model, "find_text", "Week 3: loops")
    press(model, "find_keep")
    press(model, "find_add")
    assert bodies(ctx, "POST", "/study/find/add")[0]["items"][0]["text"] == "Week 3: loops"
    assert "Added 0 · 1 couldn't be read" in said(model) and "Harbor couldn't read this one." in said(model)


def test_links_that_lead_nowhere():
    ctx, model = finding()
    look(model, "nothing here")
    assert "Paste at least one link" in said(model) and not bodies(ctx, "POST", "/study/find/resolve")
    look(model)
    assert "No course materials in those links" in said(model)
    check_words(model)
    press(model, "find_again")
    assert model.draft("find_links").startswith("Week 3")
    ctx.routes["POST /study/find/resolve"] = (0, None)
    press(model, "find_look")
    assert "isn't answering" in said(model) and spec.find(model.view(), "find_look") is not None


def test_find_is_offered_for_a_real_course_only():
    _, model = page()
    assert spec.find(model.view(), "screen", "find") is None
    sample = {**FULL, "sample": True, "courses": [{"id": "c1", "name": "Sample", "sample": True}]}
    _, model = page(sample)
    press(model, "course", value="c1")
    assert spec.find(model.view(), "screen", "find") is None


# --- study time on the calendar -------------------------------------------------------------------

def block(**more):
    return {"id": "study-block:hw:5", "kind": "study", "title": "Homework 5", "start": NOW + HOUR,
            "end": NOW + 2 * HOUR, "added": False, "event_source_id": None, **more}


def test_study_time_goes_on_the_calendar_and_comes_off():
    path = "/study/blocks/study-block%3Ahw%3A5"
    ctx, model = page(**{"GET /assistant/today": {"blocks": [block(), {"kind": "task"}],
                                                  "generated_at": NOW - 60},
                         f"POST {path}/add": {"ok": True, "status": "succeeded", "source_id": "ev-1"},
                         f"POST {path}/undo": (409, {"ok": False, "status": "changed",
                                                    "error": "That event was changed in Calendar."})})
    assert bodies(ctx, "GET", "/assistant/today") == [{"day": "2026-11-14", "timezone": ZONE}]
    assert "11:00 AM to 12:00 PM" in said(model)
    press(model, "blocks_add", "study-block:hw:5")
    assert bodies(ctx, "POST", f"{path}/add") == [{"day": "2026-11-14", "timezone": ZONE}]
    assert "Added to calendar" in said(model)
    press(model, "blocks_undo", "study-block:hw:5")
    assert "That event was changed in your calendar." in said(model)
    check_words(model)


def test_an_add_that_fails_can_be_tried_again():
    ctx, model = page(**{"GET /assistant/today": {"blocks": [block()], "generated_at": NOW}})
    ctx.routes["POST /study/blocks/study-block%3Ahw%3A5/add"] = (0, None)
    press(model, "blocks_add", "study-block:hw:5")
    assert "Couldn't add that to your calendar." in said(model)
    assert spec.find(model.view(), "blocks_add") is not None


# --- the Study key --------------------------------------------------------------------------------

def keying(state=None, **routes):
    ctx, model = page(state or {**FULL, "connector": connector(ready=False, source="none")}, **routes)
    press(model, "screen", "key")
    return ctx, model


def test_a_key_is_saved_once_and_never_shown():
    ctx, model = keying(**{"POST /linux/secrets/key": {"backend": "keyring", "state": "ready", "detail": ""},
                           "POST /study/connector": connector()})
    assert "sent to OpenRouter" in said(model) and "this computer's keyring" in said(model)
    check_words(model)
    press(model, "key_model", value="a/two")
    type_in(model, "study_key", f" {KEY} ")
    ctx.routes["GET /study/state"] = FULL
    press(model, "key_save")
    assert bodies(ctx, "POST", "/linux/secrets/key") == [{"kind": "study", "provider": "openrouter", "key": KEY}]
    assert bodies(ctx, "POST", "/study/connector") == [{"provider": "openrouter", "model_id": "a/two"}]
    assert "Study is ready." in said(model) and "One · OpenRouter" in said(model)
    assert KEY not in repr(model.drafts) and KEY not in said(model)


def key_box(model):
    """The box on screen empties only when its `reset` goes up and the page is drawn again."""
    return next(node for node in nodes(model.view()) if isinstance(node, spec.Field) and node.id == "study_key").reset


@pytest.mark.parametrize("answer", [(400, {"detail": "That doesn't look like a key."}), (0, None), (500, {}),
                                    (423, {"detail": "Your keyring is locked."})])
def test_a_typed_key_is_gone_after_a_send_that_fails(answer):
    ctx, model = keying(**{"POST /linux/secrets/key": answer})
    before = key_box(model)
    type_in(model, "study_key", KEY)
    press(model, "key_save")
    assert KEY not in str(model.drafts) and KEY not in str(vars(model.screens["key"])) and KEY not in said(model)
    assert key_box(model) > before


@pytest.mark.parametrize("leave", ["hide", "home"])
def test_a_typed_key_is_gone_when_the_page_is_left(leave):
    ctx, model = keying()
    before, draws = key_box(model), []
    type_in(model, "study_key", KEY)
    model.on_change(lambda: draws.append(1))
    ctx.hide() if leave == "hide" else model.act(("back",))
    assert KEY not in str(model.drafts) and model.screens["key"].reset > before and draws


def test_a_key_that_is_refused_says_why():
    ctx, model = keying(**{"POST /linux/secrets/key": (400, {"detail": "That doesn't look like a key."})})
    type_in(model, "study_key", "two words")
    press(model, "key_save")
    assert "couldn't save that key" in said(model) and "paste it again" in said(model)
    assert not bodies(ctx, "POST", "/study/connector")
    check_words(model)
    press(model, "back")
    assert model.draft("study_key") == ""


def test_another_provider_forgets_the_typed_key():
    ctx, model = keying()
    type_in(model, "study_key", KEY)
    press(model, "key_provider", value="gemini")
    assert model.draft("study_key") == "" and "under Google's terms" in said(model)
    assert "free Gemini API key" in said(model)
    check_words(model)
    press(model, "key_save")
    assert "Paste your key first." in said(model) and not bodies(ctx, "POST", "/linux/secrets/key")


def test_a_saved_key_can_change_its_model_or_be_replaced():
    ctx, model = keying(FULL, **{"POST /study/connector": connector(model_id="a/two")})
    assert "Key saved" in said(model) and not any(isinstance(n, spec.Field) for n in nodes(model.view()))
    press(model, "key_replace")
    assert any(isinstance(n, spec.Field) and n.secret for n in nodes(model.view()))
    press(model, "key_model", value="a/two")
    press(model, "key_save")
    assert bodies(ctx, "POST", "/study/connector") == [{"provider": "openrouter", "model_id": "a/two"}]
    assert not bodies(ctx, "POST", "/linux/secrets/key")


def test_a_kept_key_is_not_asked_for_again_when_the_next_step_fails():
    ctx, model = keying(**{"POST /linux/secrets/key": {}, "POST /study/connector": (0, None)})
    type_in(model, "study_key", KEY)
    press(model, "key_save")
    assert "isn't answering" in said(model)
    ctx.routes["POST /study/connector"] = connector()
    ctx.routes["GET /study/state"] = FULL
    press(model, "key_save")
    assert len(bodies(ctx, "POST", "/linux/secrets/key")) == 1 and "Study is ready." in said(model)


@pytest.mark.parametrize("store, says", [
    ({"state": "locked", "backend": "keyring", "detail": "x"}, "Your saved passwords are locked."),
    ({"state": "setup", "backend": "none", "detail": "x"}, "nowhere safe to keep a key"),
    ({"state": "unavailable", "backend": "file", "detail": "The password file is damaged."},
     "The password file is damaged."),
    ((404, {"detail": "Not Found"}), "can't reach this computer's saved passwords")])
def test_each_password_store_state_is_one_sentence(store, says):
    ctx, model = keying(**{"GET /linux/secrets": store})
    assert says in said(model) and spec.find(model.view(), "key_save") is None
    check_words(model)
    ctx.routes["GET /linux/secrets"] = {"state": "ready", "backend": "file"}
    press(model, "key_check")
    assert "an encrypted file on this computer" in said(model) and spec.find(model.view(), "key_save") is not None


# --- settings -------------------------------------------------------------------------------------

def test_getting_ready_for_quizzes():
    ctx, model = page(**{"POST /study/settings": (0, None)})
    press(model, "auto_prepare", value=True)
    assert bodies(ctx, "POST", "/study/settings") == [{"auto_prepare": True}]
    assert model.auto_prepare is False and "isn't answering" in said(model)
    _, older = page(**{"GET /study/settings": (404, {"detail": "Not Found"})})
    assert "Get ready for quizzes" not in said(older)


def test_nothing_offers_to_take_a_schools_quiz():
    _, model = page()
    press(model, "due", "a2")
    labels = said(model).lower()
    for words in ("take the quiz", "take quiz", "start the quiz", "answer the quiz", "submit"):
        assert words not in labels
    assert "Practice quiz" in said(model)


# --- buttons on other pages -----------------------------------------------------------------

CARDS = material("flashcards", {"cards": [{"front": "What is a pointer?", "back": "An address."}]})
SLIDES = [{"source_id": "s1", "page": 2}, {"source_id": "s1", "page": 3}]


def test_flash_cards_asked_for_on_another_page_are_made_once():
    args = {"make": "flashcards", "pages": [*SLIDES, {"source_id": 7, "page": 1}], "title": "Quiz 3", "count": 8}
    ctx, model = page(args=args, **{"POST /study/generate": CARDS})
    assert bodies(ctx, "POST", "/study/generate") == [
        {"kind": "flashcards", "pages": SLIDES, "topic": "Quiz 3", "count": 8}]
    assert "What is a pointer?" in said(model)
    model._shown()                      # the card was closed and opened again, with nothing new asked
    assert len(bodies(ctx, "POST", "/study/generate")) == 1


def test_a_guide_asked_for_on_another_page_is_for_its_assignment():
    ctx, _ = page(args={"make": "guide", "assignment": "a1"}, **{"POST /study/generate": QUIZ})
    assert [(b["kind"], b["assignment_id"]) for b in bodies(ctx, "POST", "/study/generate")] == [("guide", "a1")]


@pytest.mark.parametrize("args", [{"make": "poem", "pages": SLIDES}, {"make": "flashcards"},
                                  {"make": "flashcards", "pages": "all"}, {"make": "guide", "assignment": "gone"}])
def test_a_link_study_cannot_follow_only_opens_study(args):
    ctx, model = page(args=args)
    assert not bodies(ctx, "POST", "/study/generate") and "Coming up" in said(model)


def test_asking_from_another_page_without_a_key_opens_the_key_first():
    ctx, model = page({**FULL, "connector": connector(ready=False)}, args={"make": "flashcards", "pages": SLIDES})
    assert not bodies(ctx, "POST", "/study/generate") and model.screen == "key"
