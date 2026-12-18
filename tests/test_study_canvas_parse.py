"""service/study/canvas_parse.py: captured Canvas page text -> courses and assignments."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from service.study import canvas_parse as cp

TZ = "America/Los_Angeles"
ZONE = ZoneInfo(TZ)


def at(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ZONE).timestamp()


NOW = at(2026, 11, 14, 15, 0)

DASHBOARD = """Account Dashboard Courses Calendar Inbox History Help
Skip To Content
Dashboard
Today
November 14
INTRODUCTION TO PROGRAMMING
INTRODUCTION TO PROGRAMMING ASSIGNMENT
Week 3 Reading: Functions
Week 3 Reading: Functions
10 pts
DUE: 11:59 PM
Missing
Assignment Week 3 Reading: Functions is not marked as done.
Tomorrow, November 15
STATISTICS
STATISTICS ASSIGNMENT
Worksheet 2
Due
5:00 PM

Monday, November 16
WRITING AND RHETORIC: VOICES AND PUBLIC ARGUMENT ASSIGNMENT
Upload personal essay here
STATISTICS CALENDAR EVENT
STAT 101-02 Office Hours with TA Sam
Zoom Online Meeting
STATISTICS ANNOUNCEMENT
Room change for Friday
STATISTICS ASSIGNMENT
HW2
20 pts   Due: 11:59 PM
Submitted
STATISTICS QUIZ
Chapter 6 Quiz
CS 101 LAB DISCUSSION
Introduce yourself
Tuesday, November 17
Show 2 completed items
My Grades
Introduction to Programming
87.5%
Statistics
No Grade
View Grades
"""


def by_title(page):
    return {a["title"]: a for a in page.assignments}


def test_dashboard_planner_list():
    page = cp.parse_page("https://canvas.example.edu/", "Dashboard", DASHBOARD, now=NOW, timezone=TZ)
    assert page.kind == "dashboard"
    items = by_title(page)
    assert set(items) == {"Week 3 Reading: Functions", "Worksheet 2", "Upload personal essay here", "HW2",
                          "Chapter 6 Quiz", "Introduce yourself"}
    reading = items["Week 3 Reading: Functions"]
    assert reading["due_ts"] == at(2026, 11, 14, 23, 59) and reading["all_day"] is False
    assert reading["kind"] == "reading" and reading["status"] == "missing" and reading["points"] == 10.0
    assert items["Worksheet 2"]["due_ts"] == at(2026, 11, 15, 17, 0)
    assert items["Upload personal essay here"]["due_ts"] == at(2026, 11, 16, 23, 59)
    assert items["HW2"]["status"] == "submitted" and items["HW2"]["points"] == 20.0
    assert items["Chapter 6 Quiz"]["kind"] == "quiz"
    assert items["Introduce yourself"]["kind"] == "discussion"  # DISCUSSION type label
    names = {c["name"]: c for c in page.courses}
    assert "Introduction to Programming" in names and "Statistics" in names
    assert "Writing and Rhetoric: Voices and Public Argument" in names
    assert names["Introduction to Programming"]["score"] == 87.5
    assert names["Statistics"]["score"] is None and names["Statistics"]["grade"] is None
    # No announcement, calendar event or office hours became an assignment.
    assert not any("Office Hours" in t or "Room change" in t for t in items)


def test_dashboard_ids_are_stable_and_name_keyed():
    one = cp.parse_page("https://canvas.example.edu/", "Dashboard", DASHBOARD, now=NOW, timezone=TZ)
    two = cp.parse_page("https://canvas.example.edu/", "Dashboard", DASHBOARD.upper().replace("MY GRADES", "My Grades"),
                        now=NOW, timezone=TZ)
    stats = next(c for c in one.courses if c["name"] == "Statistics")
    assert stats["id"].startswith("canvas:") and len(stats["id"]) == len("canvas:") + 12
    assert stats["merge_key"] == "statistics"
    # Same course, same id, whatever the case on the page.
    assert stats["id"] in {c["id"] for c in two.courses}
    for a in one.assignments:
        assert a["course_id"] in {c["id"] for c in one.courses}
        assert a["source"] == "canvas" and a["sample"] is False and a["details"] == ""


def test_mixed_case_label_for_a_known_course():
    text = """Dashboard
Today
STATISTICS
STATISTICS ASSIGNMENT
HW2
Tomorrow, November 15
Statistics Quiz
Chapter 6 Quiz
Final Quiz Review Notes
"""
    page = cp.parse_page("https://canvas.example.edu/", "Dashboard", text, now=NOW, timezone=TZ)
    items = by_title(page)
    assert set(items) == {"HW2", "Chapter 6 Quiz"}
    assert items["Chapter 6 Quiz"]["kind"] == "quiz"
    assert items["Chapter 6 Quiz"]["due_ts"] == at(2026, 11, 15, 23, 59)


def test_display_name_title_cases_upper_labels():
    assert cp.display_name("INTRODUCTION TO PROGRAMMING") == "Introduction to Programming"
    assert cp.display_name("CS 101 INTRO TO DATA STRUCTURES") == "CS 101 Intro to Data Structures"
    assert cp.display_name("STAT 101 HW2 REVIEW") == "STAT 101 HW2 Review"
    assert cp.display_name("UNIV WRITING 2") == "UNIV Writing 2"
    assert cp.display_name("Already Mixed Case of Things") == "Already Mixed Case of Things"


def test_dashboard_year_boundary_resolves_to_nearest_date():
    now = at(2026, 12, 30, 9, 0)
    text = """Dashboard
Thursday, December 31
LINEAR ALGEBRA ASSIGNMENT
Problem Set 9
Saturday, January 2
LINEAR ALGEBRA ASSIGNMENT
Problem Set 10
Due: 9:00 AM
"""
    page = cp.parse_page("https://school.instructure.com/", "Dashboard", text, now=now, timezone=TZ)
    items = by_title(page)
    assert items["Problem Set 9"]["due_ts"] == at(2026, 12, 31, 23, 59)
    assert items["Problem Set 10"]["due_ts"] == at(2027, 1, 2, 9, 0)
    assert page.courses[0]["name"] == "Linear Algebra"


def test_parse_due_formats():
    assert cp.parse_due("Nov 14 by 11:59pm", now=NOW, timezone=TZ) == at(2026, 11, 14, 23, 59)
    assert cp.parse_due("Nov 16 at 11:59pm", now=NOW, timezone=TZ) == at(2026, 11, 16, 23, 59)
    assert cp.parse_due("November 16", now=NOW, timezone=TZ) == at(2026, 11, 16, 23, 59)
    assert cp.parse_due("Mon Nov 16, 2026 11:59pm", now=NOW, timezone=TZ) == at(2026, 11, 16, 23, 59)
    assert cp.parse_due("Sept 3 at 9am", now=NOW, timezone=TZ) == at(2026, 9, 3, 9, 0)
    assert cp.parse_due("Dec 2 at 12pm", now=NOW, timezone=TZ) == at(2026, 12, 2, 12, 0)
    assert cp.parse_due("Jan 5 at 8:30am", now=NOW, timezone=TZ) == at(2027, 1, 5, 8, 30)
    assert cp.parse_due("no date here", now=NOW, timezone=TZ) is None


ALL_GRADES = """Account Dashboard Courses Calendar Inbox History Help
Grades
Courses I'm Taking
Course
Grade
Introduction to Programming
87.5%
Statistics
no grade
Writing and Rhetoric
A- (90.5%)
Ocean Sciences
--
"""


def test_all_courses_grades():
    page = cp.parse_page("https://canvas.example.edu/grades", "Grades", ALL_GRADES, now=NOW, timezone=TZ)
    assert page.kind == "grades" and page.assignments == []
    names = {c["name"]: c for c in page.courses}
    assert set(names) == {"Introduction to Programming", "Statistics", "Writing and Rhetoric",
                          "Ocean Sciences"}
    assert names["Introduction to Programming"]["score"] == 87.5
    assert names["Writing and Rhetoric"]["score"] == 90.5
    assert names["Writing and Rhetoric"]["grade"] == "A-"
    assert names["Statistics"]["score"] is None
    # A name-keyed course here matches the Dashboard's id for the same course.
    dash = cp.parse_page("https://canvas.example.edu/", "Dashboard", DASHBOARD, now=NOW, timezone=TZ)
    dash_ids = {c["name"]: c["id"] for c in dash.courses}
    assert names["Statistics"]["id"] == dash_ids["Statistics"]


COURSE_GRADES = """Account Dashboard Courses Calendar Inbox History Help
CS-101-01
Grades
Grades for Jordan Example
Course
CS 101: Introduction to Programming
Arrange By
Due Date
Apply
Name
Due
Submitted
Status
Score
Out of
Lab 4: Loops
Labs
Nov 7 by 11:59pm
Nov 6 at 10:12pm
18
/ 20
Click to test a different score
Lab 5: Lists
Labs
Nov 14 by 11:59pm
missing
-
/ 20
Midterm Exam
Exams
Nov 20 by 2pm
-
/ 100
Essay: Why Python
Nov 2 by 11:59pm
Oct 31 at 4:00pm
late
45
/ 50
Labs
90%
18.00 / 20.00
Total: 87.5% (B+)
182.28 / 200.00
"""


def test_one_course_grades_table():
    page = cp.parse_page("https://canvas.example.edu/courses/12345/grades",
                         "Grades for Jordan Example: CS 101: Introduction to Programming",
                         COURSE_GRADES, now=NOW, timezone=TZ)
    assert page.kind == "course_grades"
    assert len(page.courses) == 1
    course = page.courses[0]
    assert course["id"] == "canvas:12345" and course["code"] == "CS 101"
    assert course["name"] == "CS 101: Introduction to Programming"
    assert course["score"] == 87.5 and course["grade"] == "B+"
    assert course["url"] == "https://canvas.example.edu/courses/12345"
    items = by_title(page)
    assert set(items) == {"Lab 4: Loops", "Lab 5: Lists", "Midterm Exam", "Essay: Why Python"}
    lab4 = items["Lab 4: Loops"]
    assert lab4["score"] == 18.0 and lab4["points"] == 20.0 and lab4["status"] == "graded"
    assert lab4["due_ts"] == at(2026, 11, 7, 23, 59)
    lab5 = items["Lab 5: Lists"]
    assert lab5["status"] == "missing" and lab5["score"] is None and lab5["points"] == 20.0
    assert items["Midterm Exam"]["kind"] == "exam" and items["Midterm Exam"]["due_ts"] == at(2026, 11, 20, 14, 0)
    assert items["Midterm Exam"]["status"] == "upcoming"
    essay = items["Essay: Why Python"]
    assert essay["status"] == "late" and essay["kind"] == "project" and essay["score"] == 45.0
    for a in page.assignments:
        assert a["id"].startswith("canvas:12345:") and a["course_id"] == "canvas:12345"
    # Stable ids across re-reads.
    again = cp.parse_page("https://canvas.example.edu/courses/12345/grades", "Grades for Jordan Example: CS 101",
                          COURSE_GRADES, now=NOW + 3600, timezone=TZ)
    assert {a["id"] for a in again.assignments} == {a["id"] for a in page.assignments}


# --- a score cell that is not a number ----------------------------------------------------

def _grade_rows(text):
    page = cp.parse_page("https://canvas.example.edu/courses/12345/grades", "Grades for Jordan Example: Statistics",
                         text, now=NOW, timezone=TZ)
    return sorted((a["title"], a["due_ts"], a["points"], a["score"], a["status"]) for a in page.assignments)


GRADES_HEAD = "Name\nDue\nSubmitted\nStatus\nScore\nOut of\n"
GRADES_NEXT = "Lab 2\nLabs\nNov 9 by 11:59pm\n8\n/ 10\nTotal: 90% (A-)\n"
LAB2 = ("Lab 2", at(2026, 11, 9, 23, 59), 10.0, 8.0, "graded")
WORD_GRADES = ["EX", "ex", "Ex", "A-", "A", "B+", "C", "D-", "F", "E", "Incomplete", "incomplete"]


@pytest.mark.parametrize("cell", WORD_GRADES)
def test_course_grades_an_excused_letter_or_incomplete_score_is_the_rows_grade(cell):
    due = at(2026, 11, 7, 23, 59)
    after_due = f"{GRADES_HEAD}Homework 3\nHomework\nNov 7 by 11:59pm\n{cell}\n/ 10\n{GRADES_NEXT}"
    assert _grade_rows(after_due) == [("Homework 3", due, 10.0, None, "graded"), LAB2]
    no_group = f"{GRADES_HEAD}Homework 3\n{cell}\n/ 10\n{GRADES_NEXT}"
    assert _grade_rows(no_group) == [("Homework 3", None, 10.0, None, "graded"), LAB2]
    after_score = f"{GRADES_HEAD}Homework 3\nHomework\nNov 7 by 11:59pm\n9\n/ 10\n{cell}\n{GRADES_NEXT}"
    assert _grade_rows(after_score) == [("Homework 3", due, 10.0, 9.0, "graded"), LAB2]


# Cells and next-row titles that were read right before this change, and still.
@pytest.mark.parametrize("cell, homework", [
    ("Excused", ("Homework 3", at(2026, 11, 7, 23, 59), 10.0, None, "graded")),
    ("excused", ("Homework 3", at(2026, 11, 7, 23, 59), 10.0, None, "graded")),
    ("Complete", ("Homework 3", at(2026, 11, 7, 23, 59), 10.0, None, "submitted")),
    ("-", ("Homework 3", at(2026, 11, 7, 23, 59), 10.0, None, "upcoming")),
    ("9", ("Homework 3", at(2026, 11, 7, 23, 59), 10.0, 9.0, "graded")),
    ("missing", ("Homework 3", at(2026, 11, 7, 23, 59), 10.0, None, "missing")),
    ("late", ("Homework 3", at(2026, 11, 7, 23, 59), 10.0, None, "late")),
    ("graded", ("Homework 3", at(2026, 11, 7, 23, 59), 10.0, None, "graded")),
])
def test_course_grades_other_score_cells_read_as_before(cell, homework):
    text = f"{GRADES_HEAD}Homework 3\nHomework\nNov 7 by 11:59pm\n{cell}\n/ 10\n{GRADES_NEXT}"
    assert _grade_rows(text) == [homework, LAB2]


@pytest.mark.parametrize("title", ["Extra credit", "Exam 1", "EX 2", "A+ work", "A1", "AB", "a", "G"])
def test_course_grades_a_short_next_title_still_starts_a_row(title):
    text = f"{GRADES_HEAD}Homework 3\nHomework\nNov 7 by 11:59pm\n{title}\n/ 10\n{GRADES_NEXT}"
    assert _grade_rows(text) == sorted([("Homework 3", at(2026, 11, 7, 23, 59), None, None, "upcoming"),
                                        (title, None, 10.0, None, "upcoming"), LAB2])


def test_course_grades_word_scores_make_no_rows_of_their_own():
    text = (f"{GRADES_HEAD}Homework 3\nNov 7 by 11:59pm\nEX\n/ 10\nEssay 1\nNov 8 by 11:59pm\nA-\n/ 100\n"
            "Lab 2\nNov 9 by 11:59pm\nIncomplete\n/ 5\nLab 5: Lists\nNov 14 by 11:59pm\nmissing\n-\n/ 20\n"
            "Total: 87.5% (B+)\n")
    rows = {r[0]: r for r in _grade_rows(text)}
    assert set(rows) == {"Homework 3", "Essay 1", "Lab 2", "Lab 5: Lists"}
    assert [rows[t][2:] for t in ("Homework 3", "Essay 1", "Lab 2", "Lab 5: Lists")] == [
        (10.0, None, "graded"), (100.0, None, "graded"), (5.0, None, "graded"), (20.0, None, "missing")]


ASSIGNMENTS = """Account Dashboard Courses Calendar Inbox History Help
Search for Assignment
Show By Date
Show By Type
Upcoming Assignments
Assignment
Lab 6: Dictionaries
Due Nov 21 at 11:59pm
-/20 pts
Quiz
Quiz 3
Not available until Nov 18 at 12am
Due
Nov 19 at 10am
10 pts
Undated Assignments
Final Project Proposal
-/30 pts
Past Assignments
Lab 4: Loops
Due Nov 7 at 11:59pm
18/20 pts
Lab 5: Lists
Due Nov 14 at 11:59pm
Missing
-/20 pts
"""


def test_assignments_list():
    page = cp.parse_page("https://school.instructure.com/courses/777/assignments",
                         "Assignments: Data Structures", ASSIGNMENTS, now=NOW, timezone=TZ)
    assert page.kind == "assignments"
    assert page.courses[0]["id"] == "canvas:777" and page.courses[0]["name"] == "Data Structures"
    items = by_title(page)
    assert set(items) == {"Lab 6: Dictionaries", "Quiz 3", "Final Project Proposal", "Lab 4: Loops", "Lab 5: Lists"}
    assert items["Lab 6: Dictionaries"]["due_ts"] == at(2026, 11, 21, 23, 59)
    assert items["Lab 6: Dictionaries"]["points"] == 20.0 and items["Lab 6: Dictionaries"]["score"] is None
    assert items["Quiz 3"]["kind"] == "quiz" and items["Quiz 3"]["due_ts"] == at(2026, 11, 19, 10, 0)
    assert items["Quiz 3"]["points"] == 10.0
    assert items["Final Project Proposal"]["due_ts"] is None and items["Final Project Proposal"]["kind"] == "project"
    assert items["Lab 4: Loops"]["status"] == "graded" and items["Lab 4: Loops"]["score"] == 18.0
    assert items["Lab 5: Lists"]["status"] == "missing"


def test_course_home_coming_up_and_dashboard_todo():
    home = """Account Dashboard Courses Calendar Inbox History Help
Home
Welcome to the course
Coming Up
View Calendar
Lab 6: Dictionaries
20 points
Nov 21 at 11:59pm
Reading Quiz 4
5 points • Nov 18 at 9am
"""
    page = cp.parse_page("https://canvas.example.edu/courses/777", "Course Home: Data Structures", home,
                         now=NOW, timezone=TZ)
    assert page.kind == "calendar"
    items = by_title(page)
    assert items["Lab 6: Dictionaries"]["due_ts"] == at(2026, 11, 21, 23, 59)
    assert items["Lab 6: Dictionaries"]["points"] == 20.0
    assert items["Reading Quiz 4"]["kind"] == "quiz" and items["Reading Quiz 4"]["points"] == 5.0
    assert all(a["course_id"] == "canvas:777" for a in page.assignments)

    cards = """Dashboard
Introduction to Programming
CS-101-01
Fall 2026
To Do
Turn in Lab 6: Dictionaries
CS 101
20 points • Nov 21 at 11:59pm
"""
    dash = cp.parse_page("https://canvas.example.edu/", "Dashboard", cards, now=NOW, timezone=TZ)
    assert dash.kind == "dashboard"
    assert [a["title"] for a in dash.assignments] == ["Lab 6: Dictionaries"]
    assert dash.assignments[0]["points"] == 20.0


# --- a title that names a day is a title, not the item before it's due date ---------------

def _rows(page):
    return sorted((a["title"], a["due_ts"], a["points"]) for a in page.assignments)


# Titles with a day in them, and titles without one (which were always read right).
DATED_TITLES = ["Warm-up Nov 16", "Quiz Nov 6", "Quiz on Nov 16", "Reading for Nov 16",
                "Week of Nov 16 reflection", "Lab 7 (Nov 16)", "Exit ticket - Nov 16", "Homework due Nov 16",
                "HW 4: Mon Nov 16", "Saturn Nov 16", "Field trip form Nov 16", "Notes from Nov 16 lecture"]
PLAIN_TITLES = ["Warm-up 16", "Chapter 11 review", "Lab 4: Loops", "Mayday drill"]

# A status or lock word before the date still makes a date line, not a title.
STATUS_DATE_LINES = [
    ("Late Nov 12", at(2026, 11, 12, 23, 59)),
    ("Overdue Nov 12", at(2026, 11, 12, 23, 59)),
    ("Missing Nov 12", at(2026, 11, 12, 23, 59)),
    ("Excused Nov 12", at(2026, 11, 12, 23, 59)),
    ("Completed Nov 12", at(2026, 11, 12, 23, 59)),
    ("Past due Nov 12", at(2026, 11, 12, 23, 59)),
    ("Locked until Nov 18", at(2026, 11, 18, 23, 59)),
    ("Unlocked Nov 12 at 9am", at(2026, 11, 12, 9, 0)),
    ("Late - Submitted Nov 6", at(2026, 11, 6, 23, 59)),
]


@pytest.mark.parametrize("title", DATED_TITLES + PLAIN_TITLES)
def test_assignments_list_a_title_with_a_day_is_its_own_item(title):
    text = ("Upcoming Assignments\nAssignment\nHomework 3\nDue Nov 14 at 11:59pm\n-/10 pts\nAssignment\n"
            f"{title}\nDue Nov 16 at 8am\n-/2 pts\n")
    page = cp.parse_page("https://canvas.example.edu/courses/12345/assignments", "Assignments: Statistics",
                         text, now=NOW, timezone=TZ)
    assert _rows(page) == sorted([("Homework 3", at(2026, 11, 14, 23, 59), 10.0),
                                  (title, at(2026, 11, 16, 8, 0), 2.0)])


# Date lines read as the open item's due date before this change, and still.
@pytest.mark.parametrize("line, due", [
    ("Nov 21 at 11:59pm", at(2026, 11, 21, 23, 59)),
    ("Mon Nov 16, 2026 11:59pm", at(2026, 11, 16, 23, 59)),
    ("Monday, Nov 16 at 9am", at(2026, 11, 16, 9, 0)),
    ("November 16", at(2026, 11, 16, 23, 59)),
    ("Nov 16", at(2026, 11, 16, 23, 59)),
    ("Due: Nov 21 at 11:59pm", at(2026, 11, 21, 23, 59)),
    ("Due Date: Nov 21", at(2026, 11, 21, 23, 59)),
    ("Due by Nov 21 at 11:59pm", at(2026, 11, 21, 23, 59)),
    ("20 pts • Due Nov 21 at 11:59pm", at(2026, 11, 21, 23, 59)),
    ("Nov 21 by 11:59pm", at(2026, 11, 21, 23, 59)),
    ("Sept 3 at 9am", at(2026, 9, 3, 9, 0)),
    ("Dec 2 at 12pm", at(2026, 12, 2, 12, 0)),
    ("Tue, Nov 17 at 11:59pm", at(2026, 11, 17, 23, 59)),
    ("Thurs. Nov 19 at 10am", at(2026, 11, 19, 10, 0)),
    ("Nov 21 at 11:59pm | 20 pts", at(2026, 11, 21, 23, 59)),
    ("Nov 21, 2026 at 11:59pm", at(2026, 11, 21, 23, 59)),
] + STATUS_DATE_LINES)
def test_assignments_list_date_lines_still_set_the_due_date(line, due):
    text = f"Upcoming Assignments\nAssignment\nHomework 3\n{line}\n-/10 pts\n"
    page = cp.parse_page("https://canvas.example.edu/courses/12345/assignments", "Assignments: Statistics",
                         text, now=NOW, timezone=TZ)
    assert _rows(page) == [("Homework 3", due, 10.0)]


@pytest.mark.parametrize("title", DATED_TITLES + PLAIN_TITLES)
def test_course_grades_a_title_with_a_day_is_its_own_row(title):
    text = ("Name\nDue\nSubmitted\nStatus\nScore\nOut of\nLab 4: Loops\nLabs\nNov 7 by 11:59pm\n"
            f"Nov 6 at 10:12pm\n18\n/ 20\n{title}\nQuizzes\nNov 16 by 11:59pm\n5\n/ 10\nTotal: 90% (A-)\n")
    page = cp.parse_page("https://canvas.example.edu/courses/12345/grades",
                         "Grades for Jordan Example: Statistics", text, now=NOW, timezone=TZ)
    assert _rows(page) == sorted([("Lab 4: Loops", at(2026, 11, 7, 23, 59), 20.0),
                                  (title, at(2026, 11, 16, 23, 59), 10.0)])
    assert sorted((a["due_ts"], a["score"]) for a in page.assignments) == [(at(2026, 11, 7, 23, 59), 18.0),
                                                                           (at(2026, 11, 16, 23, 59), 5.0)]


@pytest.mark.parametrize("line, due", [
    ("Nov 7 by 11:59pm", at(2026, 11, 7, 23, 59)),
    ("Due Nov 7 by 11:59pm", at(2026, 11, 7, 23, 59)),
    ("Mon Nov 7, 2026 11:59pm", at(2026, 11, 7, 23, 59)),
    ("November 7", at(2026, 11, 7, 23, 59)),
    ("Due: Nov 7", at(2026, 11, 7, 23, 59)),
    ("Submitted Nov 6 at 10:12pm", at(2026, 11, 6, 22, 12)),
] + STATUS_DATE_LINES)
def test_course_grades_date_cells_still_read(line, due):
    text = (f"Name\nDue\nSubmitted\nStatus\nScore\nOut of\nLab 4: Loops\nLabs\n{line}\nNov 6 at 10:12pm\n18\n"
            "/ 20\nTotal: 90% (A-)\n")
    page = cp.parse_page("https://canvas.example.edu/courses/12345/grades",
                         "Grades for Jordan Example: Statistics", text, now=NOW, timezone=TZ)
    assert _rows(page) == [("Lab 4: Loops", due, 20.0)]


@pytest.mark.parametrize("title", DATED_TITLES + PLAIN_TITLES)
def test_coming_up_a_title_with_a_day_is_its_own_item(title):
    text = f"Home\nComing Up\nView Calendar\nHomework 3\nNov 14 at 11:59pm\n{title}\n2 points • Nov 16 at 8am\n"
    page = cp.parse_page("https://canvas.example.edu/courses/777", "Course Home: Data Structures", text,
                         now=NOW, timezone=TZ)
    assert _rows(page) == sorted([("Homework 3", at(2026, 11, 14, 23, 59), None),
                                  (title, at(2026, 11, 16, 8, 0), 2.0)])


@pytest.mark.parametrize("title", DATED_TITLES + PLAIN_TITLES)
def test_dashboard_to_do_a_title_with_a_day_is_its_own_item(title):
    text = (f"Dashboard\nTo Do\nTurn in Homework 3\nCS 101\n10 points • Nov 14 at 11:59pm\nTurn in {title}\n"
            "CS 101\n2 points • Nov 16 at 8am\n")
    page = cp.parse_page("https://canvas.example.edu/", "Dashboard", text, now=NOW, timezone=TZ)
    assert _rows(page) == sorted([("Homework 3", at(2026, 11, 14, 23, 59), 10.0),
                                  (title, at(2026, 11, 16, 8, 0), 2.0)])


@pytest.mark.parametrize("line, due, points", [
    ("Nov 21 at 11:59pm", at(2026, 11, 21, 23, 59), None),
    ("5 points • Nov 21 at 9am", at(2026, 11, 21, 9, 0), 5.0),
    ("Due Nov 21 at 11:59pm", at(2026, 11, 21, 23, 59), None),
    ("Mon, Nov 16 at 9am", at(2026, 11, 16, 9, 0), None),
    ("November 21", at(2026, 11, 21, 23, 59), None),
] + [(line, due, None) for line, due in STATUS_DATE_LINES])
def test_coming_up_due_lines_still_read(line, due, points):
    text = f"Home\nComing Up\nView Calendar\nLab 6: Dictionaries\n{line}\n"
    page = cp.parse_page("https://canvas.example.edu/courses/777", "Course Home: Data Structures", text,
                         now=NOW, timezone=TZ)
    assert _rows(page) == [("Lab 6: Dictionaries", due, points)]


def test_coming_up_an_availability_line_is_still_never_a_title():
    text = "Home\nComing Up\nQuiz 3\nNot available until Nov 18 at 12am\nNov 19 at 10am\n"
    page = cp.parse_page("https://canvas.example.edu/courses/777", "Course Home: Data Structures", text,
                         now=NOW, timezone=TZ)
    assert {a["title"] for a in page.assignments} == {"Quiz 3"}
    assert at(2026, 11, 19, 10, 0) in {a["due_ts"] for a in page.assignments}


def test_unrecognised_and_non_school_pages():
    assert cp.parse_page("https://example.com/", "Example", "Hello", now=NOW, timezone=TZ).kind == "other"
    assert cp.parse_page("http://canvas.example.edu/grades", "Grades", ALL_GRADES, now=NOW, timezone=TZ).kind == "other"
    page = cp.parse_page("https://www.example.edu/admissions", "Admissions", "Apply now\nVisit campus",
                         now=NOW, timezone=TZ)
    assert page == cp.ParsedPage("other", [], [])
    # Another LMS is left to the model-assisted path.
    assert cp.parse_page("https://classroom.google.com/u/0/h", "Classes", "Stream", now=NOW, timezone=TZ).kind == "other"
    # A Canvas dashboard with nothing planned is still recognised.
    empty = cp.parse_page("https://school.instructure.com/", "Dashboard", "Dashboard\nNothing Planned Yet",
                          now=NOW, timezone=TZ)
    assert empty.kind == "dashboard" and empty.assignments == []


@pytest.mark.parametrize("url, ok", [
    ("https://school.instructure.com/courses/1", True),
    ("https://canvas.example.edu/", True),
    ("https://canvas.example.org/", True),
    ("https://classroom.google.com/u/0/h", True),
    ("https://district.schoology.com/home", True),
    ("https://x.powerschool.com/", True),
    ("https://learn.blackboard.com/", True),
    ("https://uni.brightspace.com/d2l/home", True),
    ("https://uni.d2l.com/", True),
    ("https://moodle.example.org/", True),
    ("https://moodle2.example.ac.uk/my", True),
    ("https://moodlecloud.example.org/", True),
    ("https://notmoodle.example.org/", False),
    ("https://us.edstem.org/courses", True),
    ("https://www.gradescope.com/courses/1", True),
    ("https://www.example.edu/", True),
    ("https://portal.springfield.k12.or.us/", True),
    ("http://canvas.example.edu/", False),
    ("https://example.com/", False),
    ("https://instructure.com.evil.net/", False),
    ("https://notedu.com/", False),
    ("https://www.example.ac.in/", True),
    ("https://my.example.edu.au/", True),
    ("https://www.example.kent.sch.uk/", True),
    ("https://ac.uk/", False),
    ("https://example.ac.com/", False),
    ("not a url", False),
    ("", False),
])
def test_is_school_url(url, ok):
    assert cp.is_school_url(url) is ok


def test_kind_mapping():
    assert cp._kind("Midterm 2") == "exam"
    assert cp._kind("Final Exam Review") == "exam"
    assert cp._kind("Chapter 3 Test") == "quiz"
    assert cp._kind("Research Paper Draft") == "project"
    assert cp._kind("Week 2 Reading") == "reading"
    assert cp._kind("Weekly Discussion 4") == "discussion"
    assert cp._kind("Lab 1") == "assignment"


GRADES_ROWS = """Name
Due
Score
Out of
Lab 4: Loops
Nov 7 by 11:59pm
18
/ 20
Total: 90% (A-)
"""


@pytest.mark.parametrize("url, title", [
    ("https://canvas.example.edu/courses/12345/grades", "Grades for Jordan Example: Statistics"),
    ("https://canvas.example.edu/courses/12345/assignments", "Assignments: Statistics"),
    ("https://canvas.example.edu/courses/12345/assignments", "Course Assignments: Statistics"),
    ("https://canvas.example.edu/courses/12345", "Statistics"),
    ("https://canvas.example.edu/courses/12345", "Modules: Statistics"),
    ("https://canvas.example.edu/courses/12345", "Course Modules: Statistics"),
    ("https://canvas.example.edu/courses/12345/grades", "Grades: Statistics"),
])
def test_each_title_form_names_the_course(url, title):
    text = ASSIGNMENTS if url.endswith("/assignments") else (
        GRADES_ROWS if url.endswith("/grades") else "Coming Up\nLab 6\nNov 21 at 11:59pm")
    page = cp.parse_page(url, title, text, now=NOW, timezone=TZ)
    assert page.kind != "other"
    assert [c["name"] for c in page.courses] == ["Statistics"]
    assert page.courses[0]["id"] == "canvas:12345" and page.courses[0]["merge_key"] == "statistics"


def test_a_bare_title_names_only_a_course_home_page():
    # An assignment's own page with a To Do sidebar: its title is the assignment, not the course.
    page = cp.parse_page("https://canvas.example.edu/courses/12345/assignments/9", "Lab 6: Dictionaries",
                         "To Do\nLab 6\nNov 21 at 11:59pm", now=NOW, timezone=TZ)
    assert all(c["name"] == "" for c in page.courses)
    for title in ("Dashboard", "Grades", "Grades for Jordan Example", "Assignments"):
        assert cp._course_from_title(title, plain=True) is None


def test_the_text_names_the_course_when_the_title_does_not():
    # The grades page's "Course" picker (the breadcrumb's bare code is passed over).
    page = cp.parse_page("https://canvas.example.edu/courses/12345/grades", "", COURSE_GRADES,
                         now=NOW, timezone=TZ)
    assert page.courses[0]["name"] == "CS 101: Introduction to Programming"
    # The breadcrumb: the line before the page's own crumb.
    crumbs = ("Account Dashboard Courses Calendar Inbox History Help\nStatistics\nAssignments\n"
              "Home\nAnnouncements\nAssignments\nGrades\n" + ASSIGNMENTS)
    page = cp.parse_page("https://canvas.example.edu/courses/12345/assignments", "", crumbs, now=NOW, timezone=TZ)
    assert page.courses[0]["name"] == "Statistics"
    # The course menu is not a breadcrumb: a school's own tool sits before "Grades" there.
    menu = "Home\nAnnouncements\nLecture Videos\nGrades\nPeople\n" + GRADES_ROWS
    page = cp.parse_page("https://canvas.example.edu/courses/12345/grades", "", menu, now=NOW, timezone=TZ)
    assert page.courses[0]["name"] == ""


def test_a_course_page_with_no_title_and_no_heading_has_an_empty_name():
    for url, text in (("https://canvas.example.edu/courses/12345/grades", GRADES_ROWS),
                      ("https://canvas.example.edu/courses/12345/assignments", ASSIGNMENTS)):
        page = cp.parse_page(url, "", text, now=NOW, timezone=TZ)
        assert len(page.courses) == 1
        course = page.courses[0]
        assert course["id"] == "canvas:12345" and course["name"] == "" and course["merge_key"] == ""
        assert course["url"] == "https://canvas.example.edu/courses/12345"


def test_the_parser_and_the_store_share_one_name_normalisation():
    from service.study import course_names, store
    assert cp._norm is course_names.merge_key is store.merge_key
    assert cp._norm("WRIT 1 Writing & Rhetoric: Section 04") == "writ 1 writing rhetoric section 04"


def test_this_file_is_in_the_simulation_manifest():
    from pathlib import Path
    manifest = (Path(__file__).resolve().parents[1] / "scripts" / "run_simulation_qa.py").read_text()
    assert '"tests/test_study_canvas_parse.py"' in manifest
