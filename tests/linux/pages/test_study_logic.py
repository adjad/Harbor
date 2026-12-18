"""The rules the Study page applies, against the cases in the Swift checks they were ported from:
tests/StudyChecks.swift, tests/StudyFindChecks.swift, tests/BriefSummaryChecks.swift (the link rule) and
tests/NotchDayChecks.swift (study blocks). "Now" is Saturday 14 November 2026, 10:00 in Los Angeles."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tests.linux.pages import fakes  # noqa: F401  puts linux/ on the path
from harbor_shell.logic import study as S
from harbor_shell.logic import study_blocks as B
from harbor_shell.logic import study_links as K
from harbor_shell.logic.study_runs import FlashRun, LessonRun, QuizRun, missed_to_send

ZONE = ZoneInfo("America/Los_Angeles")


def at(day, hour=0, minute=0, month=11, year=2026):
    return datetime(year, month, day, hour, minute, tzinfo=ZONE)


NOW = at(14, 10)
TS = NOW.timestamp()


def work(name, when=None, status="upcoming", all_day=False, **more):
    return S.assignment({"id": name, "course_id": "c", "title": name, "due_ts": when and when.timestamp(),
                         "all_day": all_day, "status": status, **more})


def ids(groups):
    return {title: [a["id"] for a in items] for title, items in groups}


# --- which addresses -------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://canvas.example.edu/courses/1", "https://school.instructure.com/", "https://classroom.google.com/u/0",
    "https://app.schoology.com/home", "https://district.powerschool.com/", "https://learn.d2l.com/",
    "https://moodle.school.org/my", "https://edstem.org/us/dashboard", "https://www.gradescope.com/",
    "https://my.example.edu/", "https://district.k12.ca.us/grades", "https://blackboard.example.com/",
    "https://moodle2.example.ac.uk/my", "https://moodlecloud.example.org/",
    "https://www.example.ac.in/", "https://my.example.edu.au/", "https://www.example.kent.sch.uk/"])
def test_school_sites_are_recognised(url):
    assert K.is_school(url)


@pytest.mark.parametrize("url", [
    "http://canvas.example.edu/", "https://example.com/", "https://google.com/classroom",
    "https://canvasfake.com/",
    "https://edu.example.com/", "file:///Users/x/edu", "not a url", "https://k12.ca.us/", "https://ac.uk/",
    "https://instructure.com.evil.net/", "https://notmoodle.example.org/", "https://[bad"])
def test_other_sites_are_not(url):
    assert not K.is_school(url)


C = "https://canvas.example.edu/courses/12/"
LINKS = [
    (C + "assignments/34", "assignment"), (C + "assignments/34/", "assignment"),
    ("https://CANVAS.Example.edu/courses/12/assignments/34", "assignment"),
    (C + "assignments/34?module_item_id=56", "assignment"),
    (C + "quizzes/78", "quiz_page"), (C + "quizzes/78/", "quiz_page"),
    (C + "quizzes/78/take", None), (C + "quizzes/78/Take/", None), (C + "quizzes/78/take?user_id=1", None),
    (C + "quizzes/78?preview=1", None), (C + "quizzes/78/history?quiz_submission_id=9", None),
    (C + "quizzes/78/attempts/2", None), (C + "quizzes/78/start", None),
    (C + "assignments/34/submissions/new", None),
    (C + "gradebook/speed_grader?assignment_id=34", None), (C + "external_tools/90", None),
    (C + "assignments/34?display=lti_launch", None), ("https://canvas.example.edu/login/oauth2/auth", None),
    ("https://canvas.example.edu/logout", None), (C + "assignments/34?token=abc", None),
    (C + "assignments/34#comments", None), (C + "%2574ake", None),
    ("https://canvas.example.edu:8443/courses/12/assignments/34", None),
    ("https://student:pw@canvas.example.edu/courses/12/assignments/34", None),
    ("https://student@canvas.example.edu/courses/12/assignments/34", None),
    ("http://canvas.example.edu/courses/12/assignments/34", None),
    ("HTTPS://canvas.example.edu/courses/12/assignments/34", None), ("javascript:alert(1)", None),
    ("https://canvas.xn--exmple-cua.edu/courses/12/assignments/34", None), (C + "assignments/34 x", None),
    (C + "assignments/34\tx", None), (C + "assignments/café", None),
    ("https://canvas%2eexample.edu/courses/12/assignments/34", None),
    ("https://canvas.example.edu\\@evil.example.com/courses/12", None), ("", None), (None, None),
    (C + "%74ake", None), (C + "assignments/34?x=%ff", None)]


@pytest.mark.parametrize("url, kind", LINKS)
def test_the_link_rule(url, kind):
    assert K.check_link(url) == kind


P = "https://canvas.example.edu/courses/1/"
OPEN = [
    ("Week 3 slides", P + "modules/items/5", "Page"),
    ("Lecture 4: Sampling distributions", "https://docs.google.com/presentation/d/1AbC/edit?usp=sharing", None),
    ("Colab: regression notebook", "https://colab.research.google.com/drive/1xyz", None),
    ("News: The housing story", "https://news.example.com/2026/10/01/housing.html", None),
    ("Discussion: framing", P + "discussion_topics/7", "Discussion"),
    ("Worked examples", P + "pages/worked-examples", "Page"),
    ("Reading: Chapter 2", P + "files/12/preview", None),
    ("Midterm review", P + "pages/midterm-review", "Page"),
    ("Midterm review slides", P + "pages/midterm-review-slides", "Page"),
    ("Final study guide", P + "pages/final-study-guide", "Page"),
    ("Mid-term lecture notes", P + "pages/mid-term-notes", "Page"),
    ("Final outline", P + "discussion_topics/3", "Discussion"),
    ("MidtermReview", P + "pages/x", "Page")]
NEVER = [
    ("Midterm", P + "pages/midterm", "Page"), ("Final", P + "pages/week-15", "Page"),
    ("Week 9", P + "pages/midterm", "Page"), ("Midterm review quiz", P + "pages/a", "Page"),
    ("Midterm exam review slides", P + "pages/a", "Page"), ("Practice test review", P + "pages/a", "Page"),
    ("Midterm review answers", P + "pages/a", "Page"), ("Final review: your results", P + "pages/a", "Page"),
    ("Midterm review attempt", P + "pages/a", "Page"), ("Final notes submission", P + "pages/a", "Page"),
    ("Midterm review: start here", P + "pages/a", "Page"),
    ("Midterm review slides", P + "modules/items/20", "Quiz"),
    ("Final study guide", P + "modules/items/21", "Assignment"),
    ("Lecture notes", P + "modules/items/22", "Assignment submission"),
    ("Review notes", P + "modules/items/23", "New Quiz"), ("Quiz 3", P + "modules/items/9", "Quiz"),
    ("Essay 1", P + "modules/items/10", "Assignment"), ("Unit 2 tool", P + "modules/items/11", "ExternalTool"),
    ("Course feedback", "https://forms.gle/abc", None),
    ("Reading reflection", "https://docs.google.com/forms/d/1x/viewform", None),
    ("Join lecture", "https://school.zoom.us/j/123", None), ("Start here", P + "pages/start-here", "Page"),
    ("Pay lab fee", "https://school.touchnet.net/x", None), ("Turn in your draft", "https://example.com/a", None),
    ("Hand in lab 2", "https://example.com/b", None),
    ("Homework 2", "https://www.webassign.net/web/Student/x", None),
    ("Final Exam Info", P + "pages/info", "Page"), ("MidtermExam", P + "pages/x", "Page"),
    ("notes", P + "pages/finalexam-notes", "Page"), ("Sign-in sheet", "https://example.com/a", None),
    ("Quiz3", "https://example.com/q", None), ("Due in 3 days", "https://example.com/d", None),
    ("notes", "https://example.com/d?due_in_3", None),
    ("Account settings", "https://canvas.example.edu/profile/settings", None),
    ("notes", P + "pages/a%25zz", "Page"), ("notes", P + "pages/qu%2569z", "Page")]


@pytest.mark.parametrize("title, url, kind", OPEN)
def test_course_materials_are_allowed(title, url, kind):
    assert K.refusal(title, url, kind) is None


@pytest.mark.parametrize("title, url, kind", NEVER)
def test_tests_and_anything_important_are_refused(title, url, kind):
    assert K.refusal(title, url, kind)


def test_refusals_say_why():
    assert K.refusal("Quiz 3", "https://example.com") == "sounds like a test or quiz"
    assert K.refusal("Course survey", "https://example.com") == "survey or evaluation"
    assert K.fully_decoded("a%2520b") == "a b" and K.fully_decoded("a%zz") is None
    assert {K.type_key(t) for t in ("External URL", "external_url", "ExternalUrl")} == {"externalurl"}


@pytest.mark.parametrize("raw, wanted", [
    ("Lecture 3 Instructor Notes Links to an external site.", "Lecture 3 Instructor Notes"),
    ("Worksheet 2 (opens in a new tab)", "Worksheet 2"), ("Slides Link to an external site", "Slides"),
    ("Reading (Links to an external site.)", "Reading"),
    ("Notes Links to an external site. (opens in new window)", "Notes"), ("Plain title", "Plain title"),
    ("  Padded  ", "Padded")])
def test_clean_titles(raw, wanted):
    assert K.clean_title(raw) == wanted


def test_an_outside_link_needs_its_own_yes():
    asking, picked = K.Asking(), {"plain"}
    asking.tap("out", True, picked)
    assert asking.pending == "out" and "out" not in picked and not asking.may_add("out", True)
    asking.answer("other", True, picked)
    assert asking.pending == "out" and picked == {"plain"}
    asking.answer("out", False, picked)
    assert asking.pending == "" and picked == {"plain"}
    asking.tap("out", True, picked)
    asking.answer("out", True, picked)
    assert "out" in picked and asking.may_add("out", True)
    asking.tap("second", True, picked)
    assert asking.pending == "second" and not asking.may_add("second", True)
    asking.tap("out", True, picked)
    assert "out" not in picked and not asking.may_add("out", True)
    asking.tap("plain", False, picked)
    assert "plain" not in picked
    asking.tap("plain", False, picked)
    assert "plain" in picked and asking.may_add("plain", False)


def test_pasted_links_keep_the_words_beside_them():
    found = K.pasted_links("Week 3 slides - https://example.test/a\n\n* https://example.test/b,\n"
                           "https://example.test/c https://example.test/d\nhttps://example.test/a\nno link here")
    assert found == [{"title": "Week 3 slides", "url": "https://example.test/a"},
                     {"title": "", "url": "https://example.test/b"},
                     {"title": "", "url": "https://example.test/c"},
                     {"title": "", "url": "https://example.test/d"}]


# --- due --------------------------------------------------------------------------------

def test_due_groups():
    groups = S.due_groups([
        work("later", at(21)), work("week-end", at(20, 23, 59)), work("tomorrow-late", at(15, 23, 59)),
        work("tomorrow", at(15)), work("today", at(14, 23, 59)), work("today-done", at(14, 18), "submitted"),
        work("past-undone", at(14, 9)), work("missing", at(12, 23, 59), "missing"),
        work("graded", at(10, 12), "graded"), work("submitted-missing", at(11, 12), "submitted"),
        work("late", at(13, 12), "late"), work("undated"), work("undated-missing", None, "missing"),
        work("monday", at(16, 9))], NOW)
    assert list(ids(groups).items()) == [
        ("Missing", ["missing", "late", "past-undone", "undated-missing"]), ("Today", ["today-done", "today"]),
        ("Tomorrow", ["tomorrow", "tomorrow-late"]), ("This week", ["monday", "week-end"]), ("Later", ["later"]),
        ("No date", ["undated"])]
    assert S.due_groups([], NOW) == []


def test_due_groups_around_midnight_and_for_whole_days():
    late = S.due_groups([work("a", at(14, 23, 55)), work("b", at(15, 0, 5)), work("c", at(14, 23, 40))],
                        at(14, 23, 50))
    assert ids(late) == {"Missing": ["c"], "Today": ["a"], "Tomorrow": ["b"]}
    days = S.due_groups([work("yesterday", at(13, 23, 59), all_day=True),
                         work("today", at(14, 23, 59), all_day=True),
                         work("handed-in", at(13, 23, 59), "submitted", all_day=True)], NOW)
    assert ids(days) == {"Missing": ["yesterday"], "Today": ["today"]}


@pytest.mark.parametrize("item, said", [
    (work("a", at(14, 23, 59)), "Due today, 11:59 PM"), (work("a", at(14), all_day=True), "Due today"),
    (work("a", at(15), all_day=True), "Due tomorrow"),
    (work("a", at(13, 23, 59), all_day=True), "Missing since Nov 13"),
    (work("a", at(14, 23, 59), all_day=True), "Due today"),
    (work("a", at(15, 23, 59), all_day=True), "Due tomorrow"),
    (work("a", at(15, 9, 30)), "Due tomorrow, 9:30 AM"), (work("a", at(16, 9)), "Due Mon, Nov 16"),
    (work("a", at(4, 9, 0, 1, 2027)), "Due Mon, Jan 4, 2027"),
    (work("a", at(12, 23, 59), "missing"), "Missing since Nov 12"),
    (work("a", at(13, 9)), "Missing since Nov 13"),
    (work("a"), "No due date"), (work("a", None, "missing"), "Missing"),
    (work("a", at(13, 9), "submitted"), "Submitted"), (work("a", at(13, 9), "graded"), "Graded")])
def test_due_words(item, said):
    assert S.due(item, NOW) == said


def test_due_on_a_24_hour_clock_and_through_the_last_minute():
    assert S.due(work("a", at(15, 9, 30)), NOW, h24=True) == "Due tomorrow, 09:30"
    assert S.clock(at(14, 23, 59), True) == "23:59" and S.clock(at(14, 0, 5)) == "12:05 AM"
    whole_day = work("a", at(14, 23, 59), all_day=True)
    assert S.due(whole_day, at(14, 23, 59)) == "Due today" and S.due(whole_day, at(15)) == "Missing since Nov 14"


# --- labels -------------------------------------------------------------------------------

def test_grades_points_and_names():
    def grade(letter, score):
        return S.grade(S.course({"id": "c", "name": "Course", "grade": letter, "score": score}))
    assert [grade("B+", 87.5), grade(None, 87.5), grade("B+", None), grade(None, 113.4), grade("87.5%", 87.5),
            grade(" ", None)] == ["B+ · 88%", "88%", "B+", "113%", "88%", None]
    assert S.short_name("Writing 100") == "Writing 100"
    assert S.short_name("Calculus for Science, Business and Economics") == "Calculus for Science,…"
    assert S.short_name("Introductory Microeconomics Workshop") == "Introductory Microeco…"
    assert S.course({"id": "c", "name": "Writing and Rhetoric", "code": " "})["short"] == "Writing and Rhetoric"
    assert S.course({"id": "c", "active": False})["active"] is False
    assert [S.points(work("a", points=20, score=18)), S.points(work("a", points=20)),
            S.points(work("a", points=10, score=8.5)), S.points(work("a"))] \
        == ["18 of 20 pts", "20 pts", "8.5 of 10 pts", None]


def test_counts_scores_and_ages():
    assert [S.count("quiz", 8), S.count("flashcards", 12), S.count("lesson", 5), S.count("guide", 5),
            S.count("quiz", 1)] == ["8 questions", "12 cards", "5 steps", "5 sections", "1 question"]
    assert [S.best(0.875), S.best(None), S.best(1)] == ["Best 88%", None, "Best 100%"]
    ages = {None: "Not read yet", 10: "Read just now", 60: "Read 1 minute ago", 300: "Read 5 minutes ago",
            3 * 3600: "Read 3 hours ago", 30 * 3600: "Read yesterday", 4 * 86400: "Read 4 days ago",
            -100: "Read just now"}
    assert {gap: S.last_read(None if gap is None else TS - gap, TS) for gap in ages} == ages
    assert S.made(TS - 7200, TS) == "Made 2 hours ago"
    assert [S.words(n) for n in (850, 0, 3, 60, 4200, 48_000, 12_345, 1_200_000)] == [
        "about 140 words", "", "", "about 10 words", "about 700 words", "about 8,000 words", "about 2,100 words",
        "about 200,000 words"]
    assert [S.edited(t, NOW) for t in (TS - 3600, TS - 90_000, at(3, 9).timestamp(), None)] == [
        "Edited today", "Edited yesterday", "Edited Nov 3", ""]


def test_what_a_request_says_it_is_reading():
    assert S.progress("quiz") == "Writing a quiz…"
    assert S.progress("guide", 3, 48_000) == "Reading 3 sources (about 8,000 words)… writing your study guide"
    assert S.progress("flashcards", 1, 900) == "Reading 1 source (about 150 words)… making flash cards"
    assert S.progress("guide", 2, 120_000, "BIO 10", 5, True) == (
        "Reading all of BIO 10: 2 sources (about 20,000 words), 5 assignments, all at once… writing your study guide")
    assert S.progress("lesson", whole_course="History") == "Reading all of History… writing a lesson"
    assert S.progress("guide", whole_course="History",
                      assignments=1).startswith("Reading all of History: 1 assignment…")


# --- the service's answers -----------------------------------------------------------------

def src(**more):
    return S.source({"id": "s1", "kind": "drive", "title": "Lecture 7", "chars": 900,
                     "url": "https://docs.google.com/presentation/d/1AbC-d_9/edit", **more})


def test_sources_group_by_course_and_choose_what_to_send():
    now = S.state({"courses": [{"id": "c1", "name": "Biology", "code": "BIO 10"},
                               {"id": "c2", "name": "History"}],
                   "sources": [{"id": "a", "course_id": "c1", "chars": 12000, "created_at": 300.0},
                               {"id": "b", "course_id": None, "chars": 36000, "created_at": 200.0},
                               {"id": "c", "course_id": "c2", "kind": "page", "chars": 800, "created_at": 100.0},
                               {"id": "d", "course_id": "gone", "created_at": 50}, {"title": "no id, dropped"}]})
    names = [(title, [s["id"] for s in items]) for title, items in S.grouped_sources(now)]
    assert names == [("BIO 10", ["a"]), ("History", ["c"]), ("Not in a course", ["b", "d"])]
    assert [title for title, _ in S.grouped_sources(now, "c1")] == ["BIO 10", "Not in a course"]
    assert S.source_ids(now, None) == ["a", "b", "c", "d"] and S.source_ids(now, "c1") == ["a", "b"]
    assert S.source_ids(now, None, 2) == ["a", "b"] and S.source_chars(now, ["a", "b", "nope"]) == 48000
    assert S.has_data(now) and not S.has_data(S.state({"sources": "nope", "connector": {"long_context": "yes"}}))


def test_what_a_deck_row_knows():
    states = [S.deck_state(src()), S.deck_state(src(deck_status="reading")),
              S.deck_state(src(deck_status="ready", pages=12)), S.deck_state(src(deck_status="ready", pages=0)),
              S.deck_state(src(deck_status="sideways", pages=3)), S.deck_state(src(deck_status="failed"))]
    assert states == ["none", "reading", "ready", "none", "ready", "failed"]
    assert src(deck_error="  Too many pages.  ")["deck_error"] == "Too many pages."
    assert src(deck_error="", deck_message="Fallback")["deck_error"] == "Fallback"
    assert src(deck_error=7)["deck_error"] is None
    assert S.drive_file_id(src()) == "1AbC-d_9" and S.can_read_again(src(deck_status="failed"))
    assert not S.can_read_again(src(deck_status="reading"))
    assert not S.can_read_again(src(deck_status="failed", kind="page", url="https://canvas.example/d/x"))
    assert not S.can_read_again(src(deck_status="failed", url="https://docs.google.com/x"))
    assert [S.kind_name(src()), S.kind_name(src(kind="pdf", url="https://drive.google.com/file/d/1")),
            S.kind_name(src(url="https://drive.google.com/file/d/1/view")), S.kind_name(src(kind="page")),
            S.kind_name(src(url="https://docs.google.com/document/d/x/edit"))] \
        == ["Google Slides", "PDF", "PDF", "School page", "Google Doc"]
    assert S.deck_failure(None) == S.deck_failure("  \n ") == "Couldn't read the slides"
    assert S.deck_failure("Too\nlarge") == "Couldn't read the slides: Too large"
    assert len(S.deck_failure("a" * 400)) == len("Couldn't read the slides: ") + 160


def test_slides_as_pages():
    pages = S.deck_pages({"pages": [
        {"page": 2, "title": " Pointers ", "points": ["An address", " ", "Use * to follow"]},
        {"page": 1, "title": "Lecture 7", "points": []}, {"title": "no page"}, {"page": 2, "title": "dupe"}]})
    assert [p["page"] for p in pages] == [1, 2] and pages[1]["points"] == ["An address", "Use * to follow"]
    assert S.page_header(pages[1]) == "p. 2 · Pointers" and S.page_header({"page": 5, "title": ""}) == "p. 5"
    assert [S.pages_used(0, 12), S.pages_used(0, 55), S.pages_used(3, 12)] == [
        "Uses every page", "Uses the first 40 pages", "Uses 3 pages"]
    assert len(S.pages_to_send(set(), list(range(1, 46)))) == 40
    assert S.pages_to_send({9, 2}, list(range(1, 46))) == [2, 9]
    ref = {"source_id": "s1", "page": 7}
    assert S.slide_line(ref, [src()]) == "From Lecture 7 · p. 7" and S.slide_line(ref, []) == "Slide p. 7"


def test_a_material_that_cannot_be_answered_is_dropped():
    made = S.material({"id": "m", "kind": "quiz", "body": {"questions": [
        {"prompt": "What does * do?", "choices": ["Dereferences", "Multiplies only"], "answer": 0,
         "slide": {"source_id": "src-7", "page": 7}},
        {"prompt": "Which?", "choices": ["a"], "answer": 4}, {"prompt": "None", "choices": []}, "junk",
        {"prompt": "Where does malloc allocate?", "choices": ["Stack", "Heap"], "answer": 1,
         "slide": {"page": 3}}]}})
    assert made["count"] == 2 and made["body"]["questions"][0]["slide"] == {"source_id": "src-7", "page": 7}
    assert made["body"]["questions"][1]["slide"] is None
    assert S.material({"id": "m", "kind": "poster", "body": {}}) is None and S.material([]) is None


def test_every_failure_is_a_sentence_for_this_computer():
    def refused(code, said=None, status=502):
        return S.problem(status, {"detail": code, "message": said})
    assert refused("google_error", "Google Drive took too long to answer. Try again in a minute.") \
        == "Google Drive took too long to answer. Try again in a minute."
    assert refused("google_error", "  \n ") == S.PROBLEMS["google_error"]
    assert len(refused("google_error", "word " * 80)) <= 200
    assert refused("drive_off", "Turn on the Google Drive API in Google Cloud.", 409).startswith("Turn on the")
    assert refused("busy", "Rate limited by provider", 429) == S.PROBLEMS["busy"]
    assert refused("weird", "A short reason.", 500) == "A short reason."
    assert refused("weird", None, 404) == S.PROBLEMS["not_found"]
    assert S.problem(500, None) == S.SOMETHING and S.problem(0, None) == S.PROBLEMS["offline"]
    assert refused("missing", "Harbor could not read the Study key from your Keychain.", 409) == S.KEY_UNREADABLE
    assert refused("native", "Change this from Harbor's notch.", 403) == S.SOMETHING
    assert S.plain("That event was changed in Calendar, so Harbor left it alone. Remove it in Calendar.") \
        == "That event was changed in your calendar, so Harbor left it alone. Remove it in your calendar."


def test_the_time_zone_is_this_computers(tmp_path, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    target = tmp_path / "zoneinfo" / "Europe" / "Paris"
    target.parent.mkdir(parents=True)
    target.touch()
    (tmp_path / "localtime").symlink_to(target)
    absent = tmp_path / "timezone"                   # never this machine's /etc/timezone
    assert S.zone_name(tmp_path / "localtime", absent) == "Europe/Paris"
    assert S.zone_name(tmp_path / "none", absent) == "UTC"
    absent.with_name("named").write_text("Asia/Kolkata\n")
    assert S.zone_name(tmp_path / "none", absent.with_name("named")) == "Asia/Kolkata"
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert S.zone_name(tmp_path / "localtime") == "Asia/Tokyo"


# --- one pass through ------------------------------------------------------------------------

def ask(prompt, answer, n=4):
    return {"prompt": prompt, "choices": [str(i) for i in range(n)], "answer": answer, "why": "", "slide": None}


def test_a_quiz_locks_the_first_answer_and_scores_it():
    run = QuizRun([ask("First index?", 0), ask("Second?", 1), ask("Third?", 2)])
    run.next()
    run.choose(9)
    assert run.index == 0 and run.chosen is None and not run.finished
    run.choose(0)
    run.choose(1)
    assert run.chosen == 0 and run.is_correct and run.correct == 1
    run.next()
    run.choose(3)
    assert run.is_correct is False and not run.is_last and run.missed == [1]
    run.next()
    assert run.is_last and run.progress_text == "Question 3 of 3"
    run.choose(2)
    run.next()
    assert run.finished and run.current is None and run.score_text == "2 of 3" and run.answers == [0, 3, 2]
    run.next()
    assert run.finished and run.index == 2
    run.restart()
    assert run.answers == [None] * 3 and run.correct == 0 and run.missed == [] and not run.finished
    assert QuizRun([]).finished and QuizRun([]).fraction == 0
    assert missed_to_send([3, 1, 1, -1, 9], 5) == [1, 3] and missed_to_send([], 5) == []


def test_cards_come_back_until_they_are_known():
    cards = FlashRun([{"front": f} for f in ("list", "dict", "set")])
    cards.flip()
    assert cards.flipped
    cards.mark(True)
    assert cards.known == {0} and cards.current["front"] == "dict" and not cards.flipped
    cards.mark(False)
    assert cards.current["front"] == "set" and cards.remaining == 2 and cards.again == [1]
    cards.mark(True)
    cards.mark(False)
    assert cards.current["front"] == "dict" and cards.again == [1] and not cards.finished
    cards.mark(True)
    assert cards.finished and cards.first_pass_known == 2
    assert S.flash_result(3, 1) == "All 3 cards known. 1 card took another look."
    cards.mark(True)
    cards.flip()
    assert cards.finished and not cards.flipped
    cards.restart()
    assert cards.remaining == 3 and cards.again == [] and S.flash_result(3, 0) == "You knew all 3 cards."


def test_a_lesson_waits_for_its_check():
    run = LessonRun([{"check": None}, {"check": ask("Which?", 1)}, {"check": ask("And?", 0)}])
    run.next()
    run.next()
    assert run.index == 1 and not run.can_go_on
    run.choose(0)
    run.choose(1)
    assert run.chosen == 0 and run.can_go_on
    run.back()
    assert run.index == 0
    run.next()
    run.next()
    run.choose(0)
    run.next()
    assert run.finished and (run.right, len(run.checks), run.missed) == (1, 2, [1])


def test_score_words():
    assert [S.quiz_words(f) for f in (0.85, 0.6, 0.59)] == [
        "Lovely work.", "Good progress. A second pass will help.",
        "A good start. Try the lesson, then come back."]
    assert S.lesson_result(0, 0) == "Nicely done. A practice quiz is a good next step."
    assert S.lesson_result(2, 3) == "2 of 3 checks right. Good progress. The quiz will firm it up."


# --- study blocks on the calendar ---------------------------------------------------------------

T = 1_000_000.0
BLOCK = "study-block:canvas:12"


def block(ident=BLOCK, start=T + 3600, added=None, event=None, kind="study"):
    return {"id": ident, "kind": kind, "start": start, "added": added, "event_source_id": event}


def test_block_paths_are_one_segment():
    assert B.path("add", "study-block:canvas:12/3") == "/study/blocks/study-block%3Acanvas%3A12%2F3/add"
    assert B.path("undo", "study-block:a b?#%") == "/study/blocks/study-block%3Aa%20b%3F%23%25/undo"


def test_which_blocks_offer_the_calendar():
    show = B.Ledger().show
    assert show(block(), T) == B.Show() and show(block(added=False), T) == B.Show("add")
    assert show(block(start=T - 60, added=False), T) == show(block(start=T, added=False), T) == B.Show()
    assert show(block("block:x", added=False), T) == show(block(added=False, kind="task"), T) == B.Show()
    assert show(block(added=True, event="ev1"), T) == B.Show("added", undo=True)
    assert show(block(added=True), T) == B.Show("added")


def test_calendar_replies():
    assert B.outcome("add", 200, {"ok": True, "source_id": "ev9"}) == B.Outcome(ok=True, source_id="ev9")
    assert B.outcome("add", 200, {"ok": False,
                                  "error": "That time is taken now."}).error == "That time is taken now."
    assert B.outcome("add", 404, {"detail": "Not Found"}).route_missing
    assert B.outcome("undo", 404, None).route_missing
    assert B.outcome("add", 404, {"ok": False, "error": "That block left your plan."}).error \
        == "That block left your plan."
    for status, data in ((0, None), (500, "oops"), (200, {"ok": False, "error": "  "})):
        assert B.outcome("add", status, data).error == B.ADD_FAILED
    assert B.error_line("one\ntwo") == "one two" and len(B.error_line("x" * 300)) == 160
    assert B.outcome("undo", 200, {"ok": False, "status": "changed"}).error == B.CHANGED
    for status in (200, 404):
        assert B.outcome("undo", status, {"ok": True, "status": "gone"}) == B.Outcome(ok=True)


def test_a_block_from_added_to_undone():
    ledger = B.Ledger()
    assert ledger.begin("add", BLOCK) and not ledger.begin("add", BLOCK)
    assert ledger.show(block(added=False), T) == B.Show("add", busy=True)
    ledger.finish("add", BLOCK, B.Outcome(ok=True, source_id="ev1"), T)
    assert ledger.show(block(added=False), T) == B.Show("added", undo=True)
    ledger.settle([block(added=False)], T - 30)
    assert ledger.phase(BLOCK) == "added"
    ledger.settle([block(added=True)], T - 30)
    assert ledger.phase(BLOCK) == "idle"
    ours = block(added=True, event="ev1")
    assert ledger.begin("undo", BLOCK) and ledger.show(ours, T) == B.Show("added", busy=True, undo=True)
    ledger.finish("undo", BLOCK, B.Outcome(error="It said no."), T)
    assert ledger.show(ours, T) == B.Show("added", error="It said no.", undo=True)
    ledger.settle([ours], T + 5)
    assert ledger.show(ours, T).error == "It said no."
    ledger.begin("undo", BLOCK)
    ledger.finish("undo", BLOCK, B.Outcome(ok=True), T)
    assert ledger.show(ours, T) == B.Show("add")


def test_a_newer_plan_wins_and_a_missing_route_hides_the_action():
    ledger = B.Ledger()
    ledger.begin("add", BLOCK)
    ledger.settle([block(added=False)], T + 60)
    assert ledger.phase(BLOCK) == "adding"
    ledger.finish("add", BLOCK, B.Outcome(ok=True, source_id="ev2"), T)
    ledger.settle([block(added=False)], T + 60)
    assert ledger.show(block(added=False), T) == B.Show("add")
    ledger.begin("add", BLOCK)
    ledger.finish("add", BLOCK, B.Outcome(error=B.ADD_FAILED), T)
    assert ledger.show(block(added=False), T) == B.Show("add", error=B.ADD_FAILED)
    ledger.settle([block(added=True)], T + 60)
    assert ledger.phase(BLOCK) == "idle"
    ledger.begin("add", BLOCK)
    ledger.finish("add", BLOCK, B.Outcome(route_missing=True), T)
    assert ledger.show(block(added=False), T) == B.Show() and not ledger.begin("add", "study-block:other")
    assert ledger.show(block(added=True, event="ev1"), T) == B.Show("added")


def test_a_locked_store_is_said_in_its_own_words():
    said = "Your keyring is locked. Unlock it in Settings, then try again."
    assert S.problem(409, {"detail": "missing", "message": said}) == said
    assert S.problem(409, {"detail": "missing"}) == S.PROBLEMS["missing"]
