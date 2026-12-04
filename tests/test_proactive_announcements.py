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
