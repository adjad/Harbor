"""Announcements are never needs-reply and never drafted; real asks still are.

Invented rows only. Covers the rule detector (announce.py), cycle.needs_reply,
the judge's finalize gate and triage.validate.
"""
import os
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

_scratch = tempfile.TemporaryDirectory(prefix="harbor-announce-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)
os.environ.setdefault("MOE_DIR", _scratch.name)

import pytest

from service.proactive import announce, cycle, judge, sources, triage

TZ = "America/Los_Angeles"
NOW = datetime(2026, 10, 23, 10, 0, tzinfo=ZoneInfo(TZ)).timestamp()
ME = "rowan@example.com"
SCHED = {"calendar": [], "reminders": [], "past_calendar": []}


@pytest.fixture(autouse=True)
def user(monkeypatch):
    monkeypatch.setattr(triage, "user_names", lambda: ["Rowan Vale", "Rowan"])
    import service.memory.identity as identity
    monkeypatch.setattr(identity, "user_name", lambda: "Rowan Vale")
    monkeypatch.setattr(identity, "user_emails", lambda: [ME])


def row(sender, address, subject, body, to=ME, **extra):
    return dict(ts=NOW - 2 * 3600, account=ME, account_id="acct-1", sender=sender, sender_address=address,
                to=to, subject=subject, message_id=f"<{abs(hash((subject, body)))}@example.org>", body=body,
                unread=True) | extra


def items_for(r):
    return sources.mail_items([r], mine={ME}, now=NOW, tz=TZ, linked=set(), own=ME)


def finalize(item, result, action="reply"):
    return judge._finalize({"title": "", "action": action, "why": "", "due": "", "urgency": "high"},
                           {"kind": "item", "survivor": {"item": item, "result": result}}, [],
                           now=NOW, tz=TZ, sched=SCHED, suppressed=set(), allowed=set())


# What the model says for each: it asks something (the failure being fixed).
ASKS = {"asks_of_me": "Come to office hours", "summary": "x"}

ANNOUNCEMENTS = {
    "prof_announcement": row("Prof Larkin", "larkin@uni.example", "Announcement: midterm review room",
                             "Hello everyone,\nThe review session moves to Hall 4. Questions? Come to office hours.\nProf Larkin"),
    "class_canceled": row("Prof Larkin", "larkin@uni.example", "Reminder: class canceled Tuesday",
                          "Dear students,\nClass is canceled on Tuesday. See you Thursday."),
    "office_hours_moved": row("Teaching Assistant Ora", "ora@uni.example", "Office hours moved",
                              "Hi all, my office hours move to 3 PM on Wednesdays."),
    "undisclosed": row("Club Lead Miro", "miro@uni.example", "Meeting this week",
                       "The chess club meets in room 12 on Thursday at 6.", to="undisclosed-recipients:;"),
    "many_recipients": row("Dept Admin Pell", "pell@uni.example", "Seminar series fall schedule",
                           "The fall seminar schedule is attached. All are welcome.",
                           to="a@x.example, b@x.example, c@x.example, d@x.example, e@x.example, " + ME),
    "canvas_notification": row("Canvas Course Updates", "notifications@canvas.example",
                               "New Announcement: Bio 101 lab schedule",
                               "Prof Larkin posted a new announcement in Bio 101. Lab groups are posted."),
    "dept_newsletter": row("Dr. Aldous Finch", "finch@uni.example", "Department newsletter, October",
                           "Greetings colleagues,\nThis month: new hires, a grant award and the colloquium lineup."),
    "event_invite_all": row("Student Office Wren", "wren@uni.example", "Fall mixer",
                            "Please join us for the fall mixer on Friday at 5. Everyone is invited."),
    "ed_post": row("Ed Discussion", "no-reply@edstem.example", "[CS 101] Announcement: project 2 released",
                   "Project 2 is now released. Good luck!"),
}


@pytest.mark.parametrize("name", sorted(ANNOUNCEMENTS))
def test_announcement_is_not_needs_reply_or_drafted(name):
    found = items_for(ANNOUNCEMENTS[name])
    if not found:
        return                       # dropped as mass mail before triage: also never a reply
    item = found[0]
    assert announce.announcement(item), name
    assert not cycle.needs_reply(item, ASKS, NOW), name
    assert finalize(item, ASKS) is None, name       # the judge's reply card is never made


def test_enough_announcements_reach_the_gate():
    reached = [n for n, r in ANNOUNCEMENTS.items() if items_for(r)]
    assert len(reached) >= 4, reached


def test_triage_clears_asks_for_announcement():
    item = items_for(ANNOUNCEMENTS["prof_announcement"])[0]
    reply = ('{"title": "Review room", "summary": "The review session moves to Hall 4.", "junk": false, '
             '"fyi": false, "sensitive": false, "asks_of_me": "Come to office hours"}')
    result = triage.validate(reply, item, allowed=set())
    assert result is not None and result["asks_of_me"] == "" and result.get("fyi")
    assert not cycle.needs_reply(item, result, NOW)


REAL_ASKS = {
    "prof_to_student": row("Prof Larkin", "larkin@uni.example", "Your project proposal",
                           "Hi Rowan,\nCan you send me a short outline of your proposal? I would like to read it first."),
    "friend_question": row("Juno Tarn", "juno@example.net", "Dinner",
                           "Are you free Saturday evening? Thinking of the new ramen place."),
    "ta_one_to_one": row("Teaching Assistant Ora", "ora@uni.example", "Lab 3 grade",
                         "Hey, I looked at your Lab 3 and have a question: did you run the second trial?"),
    "recruiter_reply": row("Pat Quill", "pat@example.org", "Interview times",
                           "Could you let me know which of these times works for you?"),
    "colleague_question": row("Dana Ostrow", "dana@example.org", "Budget",
                              "Quick one: is the budget sheet final? I need to send it on."),
}


@pytest.mark.parametrize("name", sorted(REAL_ASKS))
def test_real_ask_is_still_needs_reply_and_gets_a_card(name):
    item = items_for(REAL_ASKS[name])[0]
    result = {"asks_of_me": "Answer their question", "summary": "x"}
    assert not announce.announcement(item), name
    assert cycle.needs_reply(item, result, NOW), name
    made = finalize(item, result)
    assert made is not None and made["kind"] == "reply", name


def test_task_with_deadline_is_not_an_announcement():
    r = row("Dana Ostrow", "dana@example.org", "Form", "Please submit your timesheet by Friday so payroll can close.")
    item = items_for(r)[0]
    assert announce.asks_me(item) and not announce.announcement(item)


CROWD = "a@x.example, b@x.example, c@x.example, d@x.example, e@x.example, " + ME


def crowd_item(body):
    return items_for(row("Prof Larkin", "larkin@uni.example", "Course update", body, to=CROWD))[0]


# A deadline stated to the whole class is the user's deadline too: a to-do, never a reply.
DEADLINES_TO_A_CROWD = [
    "Hi all, problem set 4 is due Friday at 11:59 PM.",
    "Hi all, HW4 due Friday Oct 30 11:59 PM. Good luck!",
    "Hi all, your essays are due Friday at noon.",
    "Hi all, final projects must be submitted by Friday.",
    "Hello everyone, lab reports are due by 5 PM on Monday.",
    "Dear students, the reading response is due tomorrow before class.",
    "Hi all, essays should be uploaded to Canvas by Oct 30.",
    "Hi all, the deadline to register is Friday.",
    "Hello everyone,\nDeadline: Nov 2 at 5 PM for the abstracts.",
    "Hi all, project proposals are due this week.",
    "Hi all, the form is due on the 15th.",
    "Hi all, don't forget that problem set 5 is due Wednesday.",
    "Hi all, the due date for the lab is Nov 3.",
    "Hi all, timesheets are due: Friday 5 PM.",
    "Hi all, HW4 isn't due Friday anymore; it's due Monday.",
    "Hi all, lab writeups are due Thurs. at noon.",
    "Hi all, the paper is due Tues 5 PM.",
    "Hi all, quizzes are due Sundays at 9 PM.",
    "Hi all, the poster is due Sept. 14.",
]

# Near misses: each was an announcement before and still is (no deadline for the user in it).
NOT_A_DEADLINE_FOR_ME = [
    "Hi all, class will be canceled Thursday. Any questions?",
    "Hi all, due to the storm, class is canceled Friday.",
    "Hi all, there is no homework due this week.",
    "Hi all, nothing is due over break. Enjoy!",
    "Thanks to everyone who submitted by Friday!",
    "Hi all, graded exams will be returned by Friday.",
    "Hi all, grades will be posted by Monday.",
    "Hi all, the new lab equipment is due to arrive Friday.",
    "Hi all, the library books are due back Friday.",
    "Hi all, the newsletter is due out Monday.",
    "Hi all, the bus is due at 8 AM Saturday.",
    "Hi all, our guest speaker is due at 3 PM.",
    "Hello everyone, the review session moves to Hall 4. Questions? Come to office hours.",
    "Hi all, the midterm is on Friday in Hall 4.",
    "Dear students, the assignment deadline has been extended.",
    "Hi all, the due date for HW4 has moved to Monday.",
    "Hi all, the deadline was Friday; late work is not accepted.",
    "Hi all, the deadline is approaching.",
    "Hi all, our baby is due in March!",
    "Hi all, rent is past due for some units.",
    "Hi all, the office is closed Friday due to the holiday.",
    "Hello everyone, HW4 is not due until Monday.",
    "Hi all, HW 3 was due Friday; solutions are posted.",
    "Hi all, reminder that the club dues are $20.",
    "Hi all, please join us for the fall mixer on Friday at 5. Everyone is invited.",
    "Hello everyone, Project 2 is now released. Good luck!",
    "Hi all, no new assignments will be due this week.",
    "Hi all, the shuttle is due at 7 PM tonight.",
    "Hi all, the essays were due on Friday, thanks for turning them in.",
    # Words that only start like a day: not a day.
    "Hi all, membership fees are due monthly.",
    "Hi all, the hiking group is due at Sunset Point.",
    "Hi all, thanks are due Friendly Farms for the pies.",
]


@pytest.mark.parametrize("body", DEADLINES_TO_A_CROWD)
def test_a_deadline_stated_to_a_crowd_is_a_todo_not_a_reply(body):
    item = crowd_item(body)
    asks = {"asks_of_me": "Submit the work by its deadline", "summary": "x"}
    assert announce.is_broadcast_mail(item) and announce.asks_me(item) and not announce.announcement(item), body
    assert not cycle.needs_reply(item, asks, NOW), body
    made = finalize(item, asks)
    assert made is not None and made["kind"] == "task", body


@pytest.mark.parametrize("body", NOT_A_DEADLINE_FOR_ME)
def test_a_crowd_mail_without_a_deadline_for_the_user_stays_an_announcement(body):
    item = crowd_item(body)
    assert announce.is_broadcast_mail(item) and announce.announcement(item), body


def test_triage_keeps_the_ask_of_a_deadline_sent_to_a_crowd():
    item = crowd_item("Hi all, problem set 4 is due Friday at 11:59 PM.")
    reply = ('{"title": "Problem set 4", "summary": "Prof Larkin says problem set 4 is due Friday.", "junk": false, '
             '"fyi": true, "sensitive": false, "asks_of_me": "Submit problem set 4 by Friday"}')
    result = triage.validate(reply, item, allowed=set())
    assert result is not None and result["asks_of_me"] == "Submit problem set 4 by Friday" and not result.get("fyi")
    assert not cycle.thread_only(result)               # it reaches the judge, and auto-add
    assert not cycle.needs_reply(item, result, NOW)    # still never waiting on a reply


# A date told to the whole list that the model reads as asking nothing of the user stays
# something to read, as it was before a stated deadline counted as the user's.
@pytest.mark.parametrize("body,summary", [
    ("Hi all, the next newsletter is due Friday.", "Prof Larkin says the next newsletter is due Friday."),
    ("Hi all, the baby is due March 5!", "Prof Larkin says the baby is due March 5."),
    ("Hi all, problem set 4 is due Friday at 11:59 PM.", "Prof Larkin says problem set 4 is due Friday."),
])
@pytest.mark.parametrize("fyi", ["true", "false"])
def test_triage_keeps_a_crowd_date_with_no_ask_as_something_to_read(body, summary, fyi):
    item = crowd_item(body)
    assert announce.asks_me(item) and not announce.announcement(item), body
    reply = ('{"title": "Course update", "summary": "' + summary + '", "junk": false, '
             '"fyi": ' + fyi + ', "sensitive": false, "asks_of_me": ""}')
    result = triage.validate(reply, item, allowed=set())
    assert result is not None and result["asks_of_me"] == "" and result.get("fyi"), body
    assert cycle.thread_only(result), body              # a thread to read, not for the judge


def test_a_crowd_deadline_naming_the_user_is_left_to_the_judge():
    item = crowd_item("Hi all, Rowan, your slides are due Friday.")
    reply = ('{"title": "Slides", "summary": "Prof Larkin says the slides are due Friday.", "junk": false, '
             '"fyi": true, "sensitive": false, "asks_of_me": ""}')
    result = triage.validate(reply, item, allowed=set())
    assert result is not None and not result.get("fyi")   # named: as before, not marked as only to read


# A first name that is also an everyday word: only the name's own uses name the user.
WORD_NAME_MAIL = [
    # (first name, body, names the user)
    ("Will", "Hi all, class will be canceled Thursday. Any questions?", False),
    ("Will", "Hello everyone,\nWill everyone please bring a laptop on Friday?", False),
    ("Will", "We will meet in room 12. It will be fun.", False),
    ("Will", "Hi all, the lab will be closed Friday, and we will reopen Monday.", False),
    ("Will", "Will you all bring your laptops?", False),
    ("May", "Hi all, you may pick up graded exams in Hall 4.", False),
    ("May", "May I remind everyone that the lab closes at 5.", False),
    ("May", "Hi all, students may bring one page of notes. Questions may go to the TA.", False),
    ("Mark", "Mark your calendars: the mixer is Friday at 5.", False),
    ("Mark", "Please mark the date on your calendars.", False),
    ("Hope", "Hope everyone had a restful break.", False),
    ("Hope", "I hope you can all make it.", False),
    ("Hope", "Hope to see you all there!", False),
    ("Grace", "There is a grace period until Monday.", False),
    ("Don", "Don't forget the potluck on Friday.", False),
    ("Max", "Hi all, max 20 people per team.", False),
    ("Summer", "Hi all, enjoy the summer break!", False),
    ("Patience", "Thanks for your patience while we fix the portal.", False),
    ("Pat", "Hi all, give yourselves a pat on the back!", False),
    # A month or season said as a date, even capitalised mid-sentence.
    ("May", "Hi all, the final is on May 12.", False),
    ("May", "Hi all, grades are posted by the end of May.", False),
    ("June", "Hi all, the lab reopens in June.", False),
    ("April", "Hi all, see you April 3 for the review.", False),
    ("August", "Hi all, no class from August 2 until mid-August.", False),
    ("Summer", "Hi all, Summer 2027 registration opens Monday.", False),
    ("Summer", "Hi all, the course runs again this Summer.", False),
    # The everyday word in lower case, whatever follows it.
    ("Mark", "Hi all, the passing mark is 60%.", False),
    ("Mark", "Hi all, the top mark was a 98, and the median was 81.", False),
    ("Hope", "Hi all, our hope is to finish the unit by Friday.", False),
    ("Will", "Hi all, we will, as always, meet in Hall 4.", False),
    ("Joy", "Hi all, our joy and thanks to everyone who came.", False),
    # A word that takes a whole clause, contraction and all.
    ("Hope", "Hope you're all rested after the break.", False),
    ("Hope", "Hope everyone's ready for Friday.", False),
    ("Hope", "Hope you'll join us Friday.", False),
    ("Hope", "Hope that's helpful.", False),
    ("Hope", "Hope this'll help.", False),
    ("Hope", "Hope that'll work for everyone.", False),
    ("Hope", "Hope that helps.", False),
    ("Hope", "Hope it's useful.", False),
    ("Hope", "Hope there's enough pizza.", False),
    # A possessive after the everyday word is still its own company, not a clause said to the name.
    ("Will", "Will everyone's slides be ready Friday?", False),
    ("Will", "Will someone's car be moved?", False),
    ("Mark", "Mark everyone's attendance on the sheet.", False),
    ("Will", "Will anyone's parents be joining?", False),
    ("Will", "Will everybody's badge work Monday?", False),
    ("Mark", "Mark someone's name if they are absent.", False),
    ("May", "May everyone's travels be safe.", False),
    ("Will", "Hello all,\nWill everyone's projects be graded by Friday?", False),
    ("Will", "Will someone please take notes?", False),
    ("Will", "Will there be snacks?", False),
    ("Will", "Will anybody's parents be joining?", False),
    ("Will", "Will somebody's laptop be free Friday?", False),
    ("Will", "Will nobody's name be left off the list?", False),
    ("Will", "Will anybody bring chairs?", False),
    ("Will", "Will nobody volunteer?", False),
    ("Hope", "Hope someone'll be there early.", False),
    ("Hope", "Hope anybody's welcome to join.", False),
    # The name itself: it named the user before and still does.
    ("Will", "Hi Will, can you take the QA checklist?", True),
    ("Will", "Will, can you take the QA checklist?", True),
    ("Will", "Thanks, Will! The slides look great.", True),
    ("Will", "Will and Priya will lead the review session.", True),
    ("Will", "Will is leading QA this week.", True),
    ("Will", "hi will, can you send the notes?", True),
    ("Will", "Everyone will get an email from Will Park about the schedule.", True),
    ("Will", "Hello all,\nWill's slides are attached.", True),
    ("Will", "Sounds good, will!", True),
    ("Will", "Me and Will are leading QA this week.", True),
    ("Will", "Hi all, Will is out sick today, so the lab is canceled.", True),
    ("May", "Hi May, could you send the notes?", True),
    ("May", "May, please confirm your slot.", True),
    ("Mark", "Mark will present first, then Priya.", True),
    ("Mark", "Thanks Mark for the notes.", True),
    ("Hope", "Hope, can you lead the warmup?", True),
    ("Hope", "Hope is bringing the snacks.", True),
    ("Grace", "Hi Grace, thanks for organizing!", True),
    ("Don", "Don, can you bring chairs?", True),
    ("Don", "Hi all, don't forget the potluck. Don will bring plates.", True),
    ("May", "Hi all, the final is on May 12. May, can you proctor it?", True),
    ("May", "Hi all, May will proctor the final on May 12.", True),
    ("June", "Thanks June for the notes from June 3.", True),
    ("Mark", "Hi all, here is the order.\nMark you're up first, then Priya.", True),
    ("Drew", "Drew you'll present first.", True),
    ("Mark", "Mark it's your turn to present.", True),
    ("Mark", "Mark that's your slot, okay?", True),
    ("Mark", "Mark we're starting at 5.", True),
    ("Will", "Will, everyone's slides are due Friday.", True),
    ("Will", "Hi Will, everyone's slides are due Friday.", True),
    ("Hope", "Hope, that's a great idea.", True),
    ("Hope", "Thanks Hope, that's helpful.", True),
    ("Hope", "Hope is bringing the snacks. Hope that's okay.", True),
    ("Will", "Will and Priya will check everyone's slides.", True),
    # Any other contraction of everyone/someone… is a clause said to the name, as before.
    ("Will", "Will everyone'll be there?", True),
    ("Will", "Will everybody've finished?", True),
    ("Will", "Will someone'd better call.", True),
    ("Mark", "Mark anybody're welcome to join.", True),
    ("Will", "Will nobody'll mind if you start.", True),
    ("Rowan", "i asked rowan to take QA", True),           # not an everyday word: as before
    ("Rowan", "Rowan you should take QA", True),
]


@pytest.mark.parametrize("first,body,named", WORD_NAME_MAIL)
def test_a_first_name_that_is_an_everyday_word_names_the_user_only_as_a_name(monkeypatch, first, body, named):
    monkeypatch.setattr(triage, "user_names", lambda: [first + " Park", first])
    item = crowd_item(body)
    assert announce.names_me(item) is named, body
    assert announce.to_crowd_unnamed(item) is not named, body


def test_class_mail_to_a_user_named_will_is_still_an_announcement(monkeypatch):
    monkeypatch.setattr(triage, "user_names", lambda: ["Will Park", "Will"])
    item = crowd_item("Hi all, class will be canceled Thursday. Any questions?")
    assert announce.announcement(item)
    assert not cycle.needs_reply(item, ASKS, NOW)
    assert finalize(item, ASKS) is None


def test_announcement_that_asks_the_user_is_a_todo_not_a_reply():
    item = items_for(row("Prof Larkin", "larkin@uni.example", "Announcement: sign-ups",
                         "Hello everyone,\nRowan, please confirm your section by Friday."))[0]
    assert announce.is_broadcast_mail(item) and announce.asks_me(item)
    made = finalize(item, {"asks_of_me": "Confirm your section by Friday", "summary": "x"})
    assert made is not None and made["kind"] == "task"


def test_plain_update_subject_one_to_one_stays_a_reply():
    item = items_for(row("Dana Ostrow", "dana@example.org", "Update on the deck",
                         "I trimmed the intro. Can you send me the final chart by tonight?"))[0]
    result = {"asks_of_me": "Send the final chart", "summary": "x"}
    assert not announce.is_broadcast_mail(item)
    assert cycle.needs_reply(item, result, NOW)
    made = finalize(item, result)
    assert made is not None and made["kind"] == "reply"


def test_announcement_asking_everyone_a_question_is_not_needs_reply():
    item = items_for(row("Prof Larkin", "larkin@uni.example", "Announcement: lab moved",
                         "Hello everyone,\nLab moves to Room 9 this week. Do you have any questions? Let me know."))[0]
    assert announce.is_broadcast_mail(item) and announce.asks_me(item)
    assert not cycle.needs_reply(item, {"asks_of_me": "Let them know any questions", "summary": "x"}, NOW)
    made = finalize(item, {"asks_of_me": "Let them know any questions", "summary": "x"})
    assert made is None or made["kind"] != "reply"


def test_group_thread_naming_the_user_still_needs_reply():
    item = items_for(row("Dana Ostrow", "dana@example.org", "Launch plan",
                         "Rowan, can you take the QA checklist?",
                         to="a@x.example, b@x.example, c@x.example, d@x.example, e@x.example, " + ME))[0]
    assert cycle.needs_reply(item, {"asks_of_me": "Take the QA checklist", "summary": "x"}, NOW)
