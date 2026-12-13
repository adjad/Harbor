"""An invented day for pictures and tests: the same one the Mac app's own pictures use.

Nothing here comes from a real account. The Day page's pictures use `FixtureApi` too. Files named
preview.py are left out of the packages.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

from ...kit.fake import FakeApi
from ...logic.day_plan import day_interval_of, day_string

ZONE = "America/Los_Angeles"
# 10:32 AM on an invented Saturday.
DAY = "2026-10-17"
MIDNIGHT = day_interval_of(DAY, ZONE).start
NOW = MIDNIGHT + 10 * 3600 + 32 * 60
JUDGE = "judge.demo@gmail.com"


def at(hours: float) -> float:
    return MIDNIGHT + hours * 3600


def proactive_state(*, working: bool = False, many: bool = False, dana_today: bool = False, whenever: bool = False,
                    lone: bool = False) -> dict[str, Any]:
    """`workspace.proactive`: three things ready, one Harbor did, ten to-dos and six threads."""
    me = "me"

    cards = [
        {"id": "card-stat", "meta": "Due tomorrow · Reminders", "account": me,
         "title": "Worksheet 3 for QNT 210",
         "body": "You're free 2–3 PM after Hack Day. I'll hold that hour.",
         "why": "It's due tomorrow at 11:59 PM and nothing on your day covers it.",
         "sources": [{"kind": "reminders", "ref": "rem:stat7", "who": "", "quote": "QNT 210 worksheet 3"}],
         "action": {"method": "block_time", "button": "", "draft": "", "recipient": "",
                    "slot": {"start": at(14), "end": at(15)}, "event": None, "envelope": "opaque"}},
        {"id": "card-ed", "meta": "Waiting 1 day · Mail", "account": me,
         "title": "Reply to Dana's exam email",
         "body": "Dana asked if you can take Exam 1 early on Tuesday. You're free 9–11 AM, so I've drafted a yes.",
         "why": "Dana asked yesterday and you haven't replied.",
         "sources": [{"kind": "mail", "ref": "mail:ed-1", "who": "Dana Okafor",
                      "quote": "Would you be able to take Exam 1 early, Tuesday morning?"}],
         # Dana's thread's own message: the Brief shows this reply as the card only.
         "reply_ref": {"message_id": "<dana-1@example.edu>", "account": me, "account_id": "acct-1"},
         "action": {"method": "email_reply", "button": "Send the yes?",
                    "recipient": "Dana Okafor <dana.okafor@example.edu>",
                    "draft": "Hi Dana,\n\nYes, Tuesday morning works. I can come in at 9. Thanks for setting it up.\n\nBest,\nAlex",
                    "event": None, "envelope": "opaque"}},
        {"id": "card-exam", "meta": "Wednesday · Mail", "account": me,
         "title": "Remind me: Exam 1 Wed",
         "body": "Dana's email puts Exam 1 on Wednesday at 10 AM in Room 321. I'll remind you Tuesday at 7 PM to review.",
         "why": "An exam date in your mail isn't on your calendar or reminders.",
         "sources": [{"kind": "mail", "ref": "mail:ed-1", "who": "Dana Okafor", "quote": "Exam 1 is Wednesday at 10 in Room 321"}],
         "action": {"method": "reminder", "button": "Set the reminder?", "draft": "", "recipient": "",
                    "event": None, "envelope": "opaque"}},
        # What Harbor added by itself today (acting for you), with its Undo.
        {"id": "card-added", "meta": "Today · Messages", "account": me,
         "title": "CS 101 lab moved to Tue 2 PM", "when": "from Prof. Alvarez",
         "body": "Prof. Alvarez texted that the lab moved, so Harbor put it on your calendar.",
         "why": "A saved contact's text moved an event; you said Harbor may add those.",
         "sources": [{"kind": "messages", "ref": "msg:alvarez-1", "who": "Prof. Alvarez", "quote": "Lab moves to Tuesday at 2"}],
         "action": {"method": "undo_add", "button": "", "draft": "", "recipient": "",
                    "event": None, "envelope": "opaque"}},
    ]

    def todo(id, title, source, who="", quote="", due=None, label="", kind="task", card=None, account="me"):
        return {"id": id, "title": title, "source": source, "account": account, "who": who, "quote": quote,
                "due_ts": None if due is None else at(due), "due_label": label, "kind": kind, "done": False,
                "card_id": card, "fingerprint": "fp-" + id, "can_complete": source == "reminders" and due is not None}

    todos = [
        todo("todo-read-cse", "Readings", "reminders", who="CMP 140", due=17, label="5 PM"),
        todo("todo-read-stat", "Readings", "reminders", who="QNT 210", due=24 + 12, label="Tomorrow"),
        todo("todo-stat", "Worksheet 3", "reminders", who="QNT 210", due=24 + 23.98, label="Tomorrow", card="card-stat"),
        todo("todo-jo", "Call Jo", "messages", who="Jo Tanaka", quote="let's talk tmrw", due=24, label="Tomorrow", kind="call"),
        todo("todo-tj", "Go to Trader Joe's", "reminders", due=17.5, label="5:30 PM", kind="errand"),
        todo("todo-sam", "Coffee chat with Sam", "mail", who="Sam Rivera, recruiter",
             quote="30-minute coffee chat next week?", due=None, label="This week"),
        todo("todo-hack", "Hack Day", "calendar", due=11.75, label="11:45 AM", kind="event"),
        # Later in the week, so they show only once the list is opened
        # (brief-todos): a text in an unnamed group as the service labels
        # it, a quote that repeats its title, a course code in brackets.
        todo("todo-group", "Pick a time for the study group", "messages", who="Lee Park in of 3 (Dana, Lee Park, Sam)",
             quote="can everyone do Sunday?", due=24 * 3 + 19, label="Tue"),
        todo("todo-writeup", "Finish the lab writeup", "mail", who="Dana Okafor", quote="finish the lab writeup!",
             due=24 * 3 + 20, label="Tue"),
        todo("todo-cs-reading", "Chapter 4 reading [CS 101]", "reminders", due=24 * 3 + 21, label="Tue"),
    ]
    threads = [
        {"id": "t-ed", "source": "mail", "account": me, "who": "Dana", "title": "Exam 1 timing",
         "summary": "Asks if you can take Exam 1 early on Tuesday morning; the exam itself is Wednesday at 10.",
         "needs_reply": True, "received_ts": at(8) if dana_today else at(-14),
         "reply_ref": {"message_id": "<dana-1@example.edu>", "account": me, "account_id": "acct-1"}},
        {"id": "t-jo", "source": "messages", "account": me, "who": "Jo Tanaka", "title": "",
         "summary": "Wants to talk tomorrow; nothing urgent, just catching up.",
         "needs_reply": True, "received_ts": at(-15), "reply_ref": {}},
        {"id": "t-sam", "source": "mail", "account": me, "who": "Sam Rivera", "title": "Coffee chat next week?",
         "summary": "A recruiter confirmed your 30-minute coffee chat for Thursday at 3; a calendar invite is coming.",
         # The service's one-line gist for the Emails board (invented); the other threads have none.
         "gist": "Coffee chat confirmed for Thursday at 3; an invite is on its way.",
         "needs_reply": False, "received_ts": at(-36),
         "reply_ref": {"message_id": "<sam-1@example.com>", "account": me, "account_id": "acct-1"}},
        {"id": "t-lee-park", "source": "messages", "account": me, "who": "Lee Park", "title": "",
         "summary": "Sent the club pitch deck; says no rush on feedback.",
         "needs_reply": False, "received_ts": at(9.8), "reply_ref": {}},
        {"id": "t-lee", "source": "mail", "account": me, "who": "Prof. Marlow", "title": "Thesis meeting moved",
         "summary": "Moved your thesis meeting to Tuesday at 2 PM.",
         "needs_reply": False, "received_ts": at(8.5),
         "reply_ref": {"message_id": "<marlow-4@example.edu>", "account": me, "account_id": "acct-1"}},
        {"id": "t-hack", "source": "mail", "account": JUDGE, "who": "Hackathon Team", "title": "Judging schedule",
         "summary": "Judging starts at noon in Hall B; each demo gets five minutes plus questions.",
         "gist": "Judging starts at noon in Hall B, five minutes per demo.",
         "needs_reply": False, "received_ts": at(8),
         "reply_ref": {"message_id": "<hack-1@gmail.com>", "account": JUDGE}},
    ]

    def extra(id, who, title, reply, hours_ago):
        return {"id": id, "source": "mail", "account": me, "who": who, "title": title,
                "summary": "An invented email for the board's scroll.", "needs_reply": reply,
                "received_ts": at(10.4 - hours_ago),
                "reply_ref": {"message_id": f"<{id}@example.com>", "account": me, "account_id": "acct-1"}}

    def shaped(row, **changes):
        return {**row, **changes}

    if many:
        threads += [
        shaped(extra("t-x1", "Riley Chen", "Lab partner swap for next week", reply=True, hours_ago=3),
               gist="Wants to swap lab partners before Monday's session."),
        extra("t-x2", "Morgan Diaz", "Can you cover my Thursday shift?", reply=True, hours_ago=5),
        extra("t-x3", "Club Board", "Vote on the spring budget by Friday", reply=True, hours_ago=20),
        extra("t-x4", "Avery Brooks", "Notes from today's section", reply=False, hours_ago=1),
        shaped(extra("t-x5", "Library", "Your hold is ready for pickup", reply=False, hours_ago=2),
               summary="Library emailed: Your hold is ready for pickup."),
        shaped(extra("t-x6", "Campus Rec", "Intramural schedule posted", reply=False, hours_ago=6),
               summary="Note: the … for the spring season is now posted online."),
        extra("t-x7", "Housing Office", "Winter break move-out checklist", reply=False, hours_ago=72),
        extra("t-x8", "Career Center", "Resume review drop-in hours", reply=False, hours_ago=96),
        extra("t-x9", "Dining Services", "New hours over the holidays", reply=False, hours_ago=120),
        extra("t-x10", "Alumni Office", "Mentor program sign-ups open", reply=False, hours_ago=150),
    ]
    if whenever:
        # Only older emails to read: nothing drafted, nothing that needs an answer, nothing new.
        cards = [c for c in cards if c["action"]["method"] != "email_reply"]
        todos = [t for t in todos if t["source"] != "mail"]
        threads = [{**t, "needs_reply": False, "received_ts": at(-24 * 4)} if t["source"] == "mail" else t for t in threads]
    if lone:
        cards = [c for c in cards if c["id"] in ("card-ed", "card-added")]
        todos, threads = [], [t for t in threads if t["id"] == "t-ed"]
    return {
        "state": "working" if working else "ready", "as_of": at(10.4), "progress": {"done": 12, "total": 40},
        "accounts": [me, JUDGE], "owner": {"id": "me", "label": "Alex"},
        "lede": "Hack Day fills your midday, and Worksheet 3 is the one thing to get ahead of.", "summary": "",
        "stats": {"read": 49, "found": 3, "drafted": 1, "as_of": at(10.4)}, "cards": cards[:1] if working else cards,
        "todos": todos, "threads": [{**t, "fingerprint": "fp-" + t["id"]} for t in threads]}


def plan(proactive: dict[str, Any] | None = None, *, study: bool = False, facts: bool = True,
         calendar: bool = True) -> dict[str, Any]:
    """`/assistant/today`. `facts`: calendar events carry what Move and Cancel need. `calendar=False`:
    no calendar could be read. Without `proactive` it is the Brief from before anything was read."""
    def block(id, title, start, end, kind, task=None, pattern=None, evidence=None):
        made = {"id": id, "title": title, "start": at(start), "end": at(end), "kind": kind, "warnings": []}
        for key, value in (("task_id", task), ("pattern_id", pattern), ("evidence_id", evidence)):
            if value:
                made[key] = value
        return made

    def need(id, source, title, due=None, extra=None):
        return {"id": id, "source": source, "title": title, "reason": "", "quote": "",
                "due_ts": None if due is None else at(due), "priority": 1, "reference": source + ":" + id,
                "suggested_minutes": 25, "needs_review": source != "reminders", **(extra or {})}

    midday = ([block("lunch", "Lunch with Sam", 11.5, 12.5, "calendar"),
               block("lecture", "CMP 140 lecture", 14, 15.25, "calendar")] if proactive is None else
              [block("hackday", "Hack Day", 11.75, 14, "calendar"),
               block("hacktober", "Hacktoberfest", 12, 13, "calendar")])
    blocks = [*midday, block("club", "Startup club meeting", 18, 19, "calendar"),
              block("pa2-a", "Work on PA 2", 20, 21.5, "suggestion", evidence="pa2")]
    if facts:
        blocks = [{**b, "source_id": "qa-cal-" + b["id"], "all_day": False, "invitee_count": 0, "organizer_is_user": True,
                   "calendar_writable": True, "cancel_blocked": "", "move_blocked": ""} if b["kind"] == "calendar" else b
                  for b in blocks]
    if not calendar:
        blocks = [b for b in blocks if b["kind"] != "calendar"]

    workspace = {
        "attention": [
            need("pa2", "reminders", "PA 2", due=23.98),
            need("doordash", "reminders", "Get DoorDash order", due=-20),
            need("junk", "reminders", "nothing", due=12),
            need("jo", "messages", "Jo: are we still on for dinner at 7?", due=None,
                 extra={"sender": "Jo", "received_ts": at(12.6)}),
            need("jo-2", "messages", "Jo: lmk!", due=None, extra={"sender": "Jo", "received_ts": at(12.9)}),
            need("mom", "messages", "Mom: call me when you can", due=None, extra={"sender": "Mom", "received_ts": at(9.2)}),
            need("sam", "messages", "Sam: thanks!", due=None,
                 extra={"sender": "Sam", "received_ts": at(10), "replied": True}),
            need("club", "calendar", "NSU startup club, E2-506", due=24 * 4 + 18),
            need("essay", "reminders", "Essay outline", due=24 * 4 + 18),
            need("draft", "email", "Can you review my draft?", due=None,
                 extra={"sender": "Jordan Kim", "person": True, "received_ts": at(11)}),
            need("thesis", "email", "Thesis meeting", due=None,
                 extra={"sender": "Prof. Lee", "person": True, "received_ts": at(12.2)}),
            need("office-1", "email", "San Jose Community Office Hours", due=None,
                 extra={"sender": "John Quill <john@example.edu>", "person": True, "received_ts": at(10.5)}),
            need("office-2", "email", "Canceled: San Jose Community Office Hours", due=None,
                 extra={"sender": "John Quill <john@example.edu>", "person": True, "received_ts": at(10.4)}),
            need("private", "email", "Private details omitted.", due=None,
                 extra={"sender": "Bank", "person": False, "received_ts": at(9)}),
            need("techweek", "email", "Tech Week starts today", due=None,
                 extra={"sender": "NSU Events", "person": False, "received_ts": at(8)}),
            need("subscribed", "email", "You're subscribed: The Download", due=None,
                 extra={"sender": "MIT Technology Review", "person": False, "received_ts": at(7)}),
        ],
        "attention_omitted": 0,
        "needs_you": {"items": [
            {"id": "doordash", "kind": "overdue", "text": "Get DoorDash order", "due_ts": at(-20), "all_day": False},
            {"id": "pa2", "kind": "due", "text": "PA 2", "due_ts": at(23.98), "all_day": False},
            {"id": "thesis", "kind": "mail", "text": "“Thesis meeting” from Prof. Lee", "due_ts": None, "all_day": False},
            {"id": "draft", "kind": "mail", "text": "“Can you review my draft?” from Jordan Kim", "due_ts": None, "all_day": False},
        ], "more": 4},
        "source_coverage": [{"source": "email", "ready": True, "detail": "5 unread", "inspected": 5, "omitted": 0},
                            {"source": "messages", "ready": True, "detail": "", "inspected": 3, "omitted": 0}],
        "behavior_detail": "Tentative", "explanation": "",
        "mail_overview": {"text": "Mostly event updates and tech-week promos", "source": "model"},
        "texts_overview": {"text": "Mostly dinner plans and family check-ins", "source": "model"},
        "mail_summary": {"text": "Prof. Lee moved your thesis meeting to Tuesday and Jordan Kim wants feedback on an essay draft by Monday. John Quill canceled San Jose Community Office Hours. The rest is Tech Week promos and newsletters.", "source": "model"},
        "proposed_plan": {"blocks": blocks, "unscheduled": [{"task_id": "t-essay", "title": "Essay outline",
                                                            "reason": "Needs 45 min; the largest gap is 30 min"}],
                          "warnings": ["Reminders are not current; some deadlines may be missing."]},
    }
    if proactive is not None:
        workspace["proactive"] = proactive

    night = 23 + 59.0 / 60
    # Lab 5's block and deadline name the slides that cover it, and the
    # deadline offers a 15-minute review of them.
    list_slides = [{"source_id": "qa-deck-6", "deck": "Lecture 6: Lists", "pages": [2, 3, 4, 5, 6]}]
    lab5 = block("study-block:qa:lab5", "Study: Lab 5: Lists", 16.5, 17.25, "study")
    lab5["slides"] = list_slides
    lab5["covers_text"] = "Slides 2–6 of Lecture 6 cover it."
    # "Add to calendar": the service sets `added` on each study block. Lab 5's
    # is already on the calendar (Undo); Problem set 6 offers the add.
    lab5["added"] = True
    lab5["event_source_id"] = "qa-cal-event-lab5"
    pset6 = block("study-block:qa:pset6", "Study: Problem set 6", 15.5, 16.25, "study")
    pset6["added"] = False
    pset6["event_source_id"] = None
    study_blocks = [pset6, lab5]
    study_deadlines = [
        {"id": "study:qa:pset6", "title": "Problem set 6 · MATH 110", "due_ts": at(17), "source": "study"},
        {"id": "study:qa:lab5", "title": "Lab 5: Lists · CS 101", "due_ts": at(night), "source": "study",
         "slides": list_slides, "covers_text": "Slides 2–6 of Lecture 6 cover it.",
         "review": {"minutes": 15, "pages": [{"source_id": "qa-deck-6", "page": page} for page in (2, 3, 4, 5, 6)]}},
    ]
    school = {
        "due_today": [
            {"id": "qa:pset6", "title": "Problem set 6", "course_name": "MATH 110", "due_ts": at(17),
             "all_day": False, "kind": "assignment", "status": "upcoming"},
            {"id": "qa:lab5", "title": "Lab 5: Lists", "course_name": "CS 101", "due_ts": at(night),
             "all_day": False, "kind": "assignment", "status": "upcoming"},
        ],
        "due_tomorrow_count": 2, "due_week_count": 6, "missing_count": 1,
        "next_test": {"id": "qa:quiz3", "title": "Quiz 3: Loops", "course_name": "CS 101", "due_ts": at(24 + 10)},
        "line": "2 due today: Problem set 6 (MATH 110), Lab 5: Lists (CS 101)", "sample": False,
        # This week's open work, soonest first (today's two among it): the
        # Brief lists three, Day lists what isn't due today. One course has
        # no short label, so its row names the course.
        "upcoming": [
            {"id": "qa:pset6", "title": "Problem set 6", "course_name": "MATH 110", "course_label": "MATH 110",
             "due_ts": at(17), "all_day": False, "kind": "assignment", "status": "upcoming",
             "url": "https://canvas.example.edu/courses/110/assignments/6006", "url_kind": "assignment"},
            {"id": "qa:lab5", "title": "Lab 5: Lists", "course_name": "CS 101", "course_label": "CS 101",
             "due_ts": at(night), "all_day": False, "kind": "assignment", "status": "upcoming"},
            {"id": "qa:quiz3", "title": "Quiz 3: Loops", "course_name": "CS 101", "course_label": "CS 101",
             "due_ts": at(24 + 10), "all_day": False, "kind": "quiz", "status": "upcoming"},
            {"id": "qa:reading4", "title": "Reading response 4: Ways of seeing", "course_name": "Writing and Rhetoric: Voices and Global Perspectives",
             "course_label": "", "due_ts": at(24 + night), "all_day": False, "kind": "reading", "status": "upcoming"},
            {"id": "qa:pset7", "title": "Problem set 7", "course_name": "MATH 110", "course_label": "MATH 110",
             "due_ts": at(24 * 3), "all_day": True, "kind": "assignment", "status": "upcoming"},
            {"id": "qa:proposal", "title": "Project proposal", "course_name": "CS 101", "course_label": "CS 101",
             "due_ts": at(24 * 5 + 12), "all_day": False, "kind": "project", "status": "upcoming"},
        ],
        "upcoming_more": 1,
        # Due today and tomorrow, first in READY FOR YOU: one with its guide and its page,
        # one with only the course's guide and no page, one with a page and nothing made yet.
        "due_soon": [
            {"id": "qa:pset6", "title": "Problem set 6", "course_name": "MATH 110", "course_label": "MATH 110",
             "due_ts": at(17), "all_day": False, "kind": "assignment", "status": "upcoming", "day": "today",
             "url": "https://canvas.example.edu/courses/110/assignments/6006", "url_kind": "assignment",
             "material": {"id": "m-guide-pset6", "kind": "guide", "scope": "assignment",
                          "title": "Problem set 6 guide"}},
            {"id": "qa:lab5", "title": "Lab 5: Lists", "course_name": "CS 101", "course_label": "CS 101",
             "due_ts": at(night), "all_day": False, "kind": "assignment", "status": "upcoming", "day": "today",
             "url": None, "url_kind": None,
             "material": {"id": "m-guide-cs101", "kind": "guide", "scope": "course", "title": "CS 101 guide"}},
            {"id": "qa:reading4", "title": "Reading response 4: Ways of seeing",
             "course_name": "Writing and Rhetoric: Voices and Global Perspectives", "course_label": "",
             "due_ts": at(24 + night), "all_day": False, "kind": "reading", "status": "upcoming",
             "day": "tomorrow", "url": "https://canvas.example.edu/courses/77/assignments/7004",
             "url_kind": "assignment", "material": None},
        ],
        "due_soon_more": 0,
        # What Study got ready: a quiz it made, and an assignment's slides
        # (three decks, so the line says "+1"); then two weak topics.
        "ready": [
            {"id": "ready:qa:quiz3", "kind": "quiz", "assignment_id": "qa:quiz3", "course": "CS 101",
             "title": "Quiz 3: Loops", "due_ts": at(24 + 10),
             "text": "CS 101 quiz tomorrow. I made a 10-question quiz from weeks 5 and 6.", "material_id": "m-quiz",
             "slides": [{"source_id": "qa-deck-5", "deck": "Week 5: Loops", "pages": [2, 3, 4, 5]},
                        {"source_id": "qa-deck-w6", "deck": "Week 6: While loops", "pages": [1, 2, 6]}]},
            {"id": "ready:qa:pa3", "kind": "assignment", "assignment_id": "qa:pa3", "course": "CS 101",
             "title": "PA 3", "due_ts": at(24 * 4 + 23),
             "text": "PA 3 is due Friday. Lectures 7 and 8 cover it.", "material_id": None,
             "slides": [{"source_id": "qa-deck-7", "deck": "Lecture 7: Pointers", "pages": [4, 5, 6, 7, 8, 9]},
                        {"source_id": "qa-deck-8", "deck": "Lecture 8: Arrays", "pages": [2, 5, 7]},
                        {"source_id": "qa-deck-9", "deck": "Lecture 9: Strings", "pages": [1]}]},
        ],
        "weak": [
            {"id": "weak:qa:pointers", "course": "CS 101", "topic": "Pointers", "count": 3,
             "text": "You missed 3 on pointers; here are those two slides again.",
             "slides": [{"source_id": "qa-deck-7", "deck": "Lecture 7: Pointers", "pages": [6, 8]}]},
            {"id": "weak:qa:limits", "course": "MATH 110", "topic": "Limits", "count": 2,
             "text": "You missed 2 on limits.", "slides": []},
        ],
    }
    payload = {
        "day": DAY, "timezone": ZONE, "generated_at": at(13.1), "revision": 3, "provisional": False,
        "warnings": [], "tasks": [], "blocks": [], "deadlines": [],
        "all_day": [{"id": "allday", "title": "PA 2 [CMP-140-04]", "start": at(0), "kind": "calendar", "warnings": []}],
        "unscheduled": [],
        "sources": {"calendar": {"ready": True, "last_sync": at(13), "reason": "Up to date"}},
        "preferences": {"start_minute": 540, "end_minute": 1320, "not_before": None},
        "workspace": workspace,
    }
    if not calendar:
        payload["all_day"] = []
        payload["sources"] = {"calendar": {"ready": False, "last_sync": None, "state": "unavailable",
                                           "blocked": "calendar_access", "reason": "No calendar is connected."}}
        workspace["attention"] = [n for n in workspace["attention"] if n["source"] != "calendar"]
    if study:
        payload.update(blocks=study_blocks, deadlines=study_deadlines, study=school)
    return payload

def week(start: str) -> dict[str, Any]:
    """`/assistant/today/week`: today, a busy day, a free one, one whose calendar wasn't current, and the rest."""
    def ready(day: str, spans: list, due: int) -> dict[str, Any]:
        return {"day": day, "calendar_ready": True, "on_clock": len(spans), "due": due, "all_day": 0, "spans": spans,
                "on_clock_minutes": sum(s[1] - s[0] for s in spans)}

    ordinary = [[600, 675, "calendar"], [840, 900, "calendar"]]
    first = day_interval_of(start, ZONE).start
    days = [day_string(first + n * 86400 + 43200, ZONE) for n in range(7)]
    others = [d for d in days if d != DAY]
    shown = {
        DAY: ready(DAY, [[705, 840, "calendar"], [720, 780, "calendar"], [930, 975, "study"], [990, 1035, "study"],
                         [1080, 1140, "calendar"], [1140, 1200, "caught"], [1200, 1290, "suggestion"]], 4),
        others[0]: ready(others[0], [[540, 600, "calendar"], [600, 690, "calendar"], [780, 870, "calendar"],
                                     [900, 1020, "study"], [1080, 1170, "calendar"]], 2),
        others[1]: ready(others[1], [], 0),
        others[2]: {"day": others[2], "calendar_ready": False}}
    return {"start": start, "timezone": ZONE, "days": [shown.get(d) or ready(d, ordinary, 1) for d in days]}


UPCOMING = {"commitments": [
    {"id": "u1", "title": "Work on PA 2", "when_ts": at(14), "source": "calendar", "kind": "event"},
    {"id": "u2", "title": "Essay outline", "when_ts": at(24 * 4 + 18), "source": "reminders", "kind": "reminder"},
    {"id": "u3", "title": "NSU startup club, E2-506", "when_ts": at(24 * 4 + 18), "source": "calendar", "kind": "event"},
    {"id": "u4", "title": "CMP 140 midterm", "when_ts": at(24 * 6 + 10), "source": "calendar", "kind": "exam"}]}

CAUGHT = {"settings": {"mode": "shadow", "daily_cap": 3}, "created_today": 0, "recent": [
    {"source_id": "msg-1", "state": "shadow", "title": "Dinner with Jo?", "event_ts": at(19), "decided_at": at(12),
     "when": "7 PM", "quote": "dinner at 7?", "undoable": False}]}

STALE = {"asks": [
    {"source_id": "s1", "title": "Return library book", "context": "Errands", "age_days": 9, "actions": ["keep", "delete"]},
    {"source_id": "s2", "title": "Look into summer internships", "context": "", "age_days": 12,
     "actions": ["keep", "delete"]}]}

# "Found in your mail": two deadlines in emails.
FOUND = {"mode": "live", "suggestions": [
    {"id": 1, "what": "Housing rent due", "due": "2026-10-23", "precision": "day", "quote": "", "from": "Campus Housing",
     "subject": "Rent reminder", "message_id": "<rent-11@example.edu>", "actions": ["accept", "dismiss"]},
    {"id": 2, "what": "StreamBox subscription expires", "due": "2026-10-26", "precision": "day", "quote": "",
     "from": "StreamBox", "subject": "Your plan renews soon", "message_id": "<plan-2@example.com>",
     "actions": ["accept", "dismiss"]}]}

ACTING = {
    "enabled": True, "asked": True, "today": 1,
    "does": ["Adds an event or deadline you missed in a text from a saved contact to your calendar or reminders.",
             "Holds a free hour on your Day plan for work due today or in the next three days."],
    "does_short": ["Adds events and deadlines from your contacts' texts", "Holds time on your Day for work due soon"],
    "recent": [{"title": "CS 101 lab moved to Tue 2 PM", "who": "Prof. Alvarez", "at": NOW - 3 * 3600},
               {"title": "Held 3–4 PM for Worksheet 3 for QNT 210", "who": "", "at": NOW - 20 * 3600},
               {"title": "Held 9–9:30 AM for Week 8 Reading for CS 101", "who": "", "at": NOW - 40 * 3600},
               {"title": "Invented older action that should not show", "who": "", "at": NOW - 70 * 3600}]}

REPLY = {"ok": True, "draft": "Hi Sam,\n\nThursday at 3 works for me. See you then.\n\nThanks,\nAlex",
         "to": ["sam.rivera@example.com"], "cc": [], "subject": "Re: Coffee chat next week?", "account": "me",
         "envelope": "fixture", "can_send": True}

SUMMARY = """Good morning — Saturday, October 17. ☀️

**🧭 Keeping in mind**
- PA 2 is due tonight, and you said finishing CMP 140 strong matters this quarter.

**📅 Today**
- All day – PA 2 [CMP-140-04]

**📧 Inbox — 12 emails · 5 unread**
**Worth a look**
- Advisor: Thesis meeting moved to Tuesday
- Tech Week: starts today

**💬 Messages**
- **Jo** · 2 messages, latest 9:54 AM — Jo: “lmk!”
- **Mom** · 1 message, latest 9:12 AM — “call me when you can”

Let me know if you'd like me to dig into any of these or draft a reply."""


# Settings › Models as the service reports it (/inference/cloud): Harbor on this computer, or Everything on a cloud model.
LOCAL_ONLY = {"enabled": False, "provider": "openrouter", "base_url": "https://openrouter.ai", "roles": [],
              "everything": False, "restart_required": False}
EVERYTHING = {**LOCAL_ONLY, "enabled": True, "roles": ["everything"], "everything": True}
# Everything turned off in Settings, with the service still running it until a restart.
UNTIL_RESTART = {**EVERYTHING, "everything": False, "restart_required": True}


class FixtureApi(FakeApi):
    """Answers like the service on the invented day. `reply(...)` still overrides any path, which is
    matched without its query; the query is added to the recorded body."""

    def __init__(self, day: dict[str, Any], **others: Any) -> None:
        super().__init__()
        self.over = False       # as the card's context api says while its page is in use (card/context.py)
        answers = {
            "/assistant/today": day, "/assistant/upcoming": UPCOMING, "/assistant/attention": CAUGHT,
            "/assistant/stale_reminders": {"asks": []}, "/assistant/proactive/act": ACTING, "/assistant/mail_memory": FOUND,
            "/assistant/today/week": lambda body: week(body["start"]), "/inference/cloud": LOCAL_ONLY}
        for path, body in {**answers, **{"/" + k.strip("/"): v for k, v in others.items()}}.items():
            self.reply("GET", path, body)
        self.reply("POST", "/assistant/email_reply/draft", REPLY)
        self.reply("POST", "/assistant/email_reply/send", {"ok": True, "status": "sent"})
        self.reply("POST", "/assistant/hours/offer", {"offer": None})

    def answer_instead(self, method: str, path: str, body: Any, status: int = 200) -> None:
        """From the next read on, `path` is answered with `body` in place of what was queued for it."""
        self._replies.pop((method.upper(), path), None)
        self.reply(method, path, body, status)

    def _call(self, method, path, body, done):
        parts = urlsplit("/" + path.lstrip("/"))
        if parts.query:
            body = {**(body or {}), **{k: v[0] for k, v in parse_qs(parts.query).items()}}
        if method == "POST" and (method, parts.path) not in self._replies \
                and parts.path.startswith("/assistant/proactive/"):
            # Cards, to-dos and Analyze now: answered here, never sent.
            self.reply("POST", parts.path, {"ok": True, "detail": "Done"})
        super()._call(method, parts.path, body, done)


def use(ctx: Any, day: dict[str, Any], now: float = NOW, **others: Any) -> FixtureApi:
    """Gives `ctx` the invented day and stops its clock at `now`."""
    ctx.api = FixtureApi(day, **others)
    ctx.fixture_now, ctx.fixture_zone = now, ZONE
    return ctx.api


def variant(kind: str, *, proactive: bool = True) -> dict[str, Any]:
    """A day with nothing on it: "empty" (everything read), "blocked" (nothing can be read) or "building"
    (the first Brief, its sources still coming in)."""
    blocked = kind == "blocked"
    reasons = {"calendar": "calendar_access", "reminders": "reminders_access", "email": "mail_automation",
               "messages": "full_disk_access"}
    coverage = [{"source": source, "ready": not blocked, "detail": "", "inspected": 0, "omitted": 0,
                 **({"state": "unavailable", "blocked": why} if blocked else {})} for source, why in reasons.items()]
    workspace: dict[str, Any] = {
        "attention": [], "attention_omitted": 0, "needs_you": {"items": [], "more": 0}, "source_coverage": coverage,
        "behavior_detail": "", "explanation": "", "proposed_plan": {"blocks": [], "unscheduled": [], "warnings": []}}
    if proactive:
        read = {"read": 41, "found": 0, "drafted": 0, "filtered": 6} if kind == "empty" else {"read": 0, "found": 0, "drafted": 0}
        workspace["proactive"] = {
            "state": "ready", "as_of": at(10.3), "accounts": ["me"] if kind == "empty" else [],
            "owner": {"id": "me", "label": "Alex"}, "lede": "", "summary": "", "stats": read, "cards": [], "todos": [],
            "threads": [], "unread": list(reasons) if blocked else []}
        if kind == "building":
            workspace["proactive"] |= {"building": True, "building_for": ["email", "messages", "calendar"], "late": []}

    def source(name: str) -> dict[str, Any]:
        if blocked:
            return {"ready": False, "last_sync": None, "state": "unavailable", "blocked": name + "_access", "reason": ""}
        return {"ready": True, "last_sync": at(10.4), "reason": "Up to date", "state": "ready"}

    return {"day": DAY, "timezone": ZONE, "generated_at": at(10.5), "revision": 0, "provisional": blocked,
            "warnings": [], "tasks": [], "blocks": [], "deadlines": [], "all_day": [], "unscheduled": [],
            "sources": {"calendar": source("calendar"), "reminders": source("reminders")},
            "preferences": {"start_minute": 540, "end_minute": 1080, "not_before": None}, "workspace": workspace}


# ---- pictures ---------------------------------------------------------------------------------------

def _ready(ctx: Any) -> None:
    use(ctx, plan(proactive_state(), study=True))


def _emails(ctx: Any) -> Any:
    use(ctx, plan(proactive_state(many=True), study=True))

    def choose(page: Any) -> None:
        page.store.actions.ready_tab = "emails"
        page.store.changed()
    return choose


def _text_opened(ctx: Any) -> Any:
    use(ctx, plan(proactive_state(), study=True))

    def press(page: Any) -> None:
        state = page.store.brief_plan.workspace.proactive
        texts = [t for t in state.ordered_threads if t.source == "messages"]
        page.store.actions.expanded.add(texts[0].id)
        page.store.changed()
    return press


def _tiles(ctx: Any) -> None:
    use(ctx, plan(study=True))


def _tile_open(ctx: Any) -> Any:
    from ...logic.brief_summary import BriefTile

    use(ctx, plan(study=True))
    return lambda page: page.tiles.toggle(BriefTile.MAIL)


def _blocked(ctx: Any) -> None:
    use(ctx, variant("blocked"))


def _panel(name: str, ref: str = "", arg: str = "", **state: bool) -> Any:
    """The Brief with this state, after a click on the panel."""
    def scene(ctx: Any) -> Any:
        use(ctx, plan(proactive_state(**state), study=True))
        return (lambda page: page.ready.presenter.do(name, ref, arg)) if name else None
    return scene


def _reply(ctx: Any) -> Any:
    """Sam's email opened on the Emails tab, and a reply to it open under it."""
    use(ctx, plan(proactive_state(), study=True))

    def press(page: Any) -> None:
        for step in (("tab", "", "emails"), ("toggle_email", "mail:t-sam"), ("reply", "t-sam")):
            page.ready.presenter.do(*step)
    return press


def _reply_left(ctx: Any) -> Any:
    """The same reply, to a long list of people and half written, after its email left the list."""
    press = _reply(ctx)
    names = [f"{name}.{family}@a-long-department-name.example.edu" for family in ("rivera", "okafor", "tanaka", "marlow")
             for name in ("sam", "dana", "jo")]
    ctx.api.replace("POST", "/assistant/email_reply/draft", {**REPLY, "to": names[:5], "cc": names[5:]})

    def leave(page: Any) -> None:
        press(page)
        page.ready.presenter.edit_reply("t-sam", "Hi Sam,\n\nThursday at 3 works, and I'd like to")
        ctx.api.replace("GET", "/assistant/today", without(plan(proactive_state(), study=True), "t-sam"))
        page.store.today.refresh()
    return leave


def without(day: dict[str, Any], thread: str) -> dict[str, Any]:
    """The same day with one email gone from its list."""
    proactive = day["workspace"]["proactive"]
    proactive["threads"] = [t for t in proactive["threads"] if t["id"] != thread]
    return day


def _cloud(ctx: Any, settings: dict[str, Any]) -> None:
    """Settings › Models answers with `settings` from the first read on, in place of LOCAL_ONLY."""
    ctx.api.answer_instead("GET", "/inference/cloud", settings)


SCENES = {
    "draft-open": _panel("draft_open", "card-ed", dana_today=True), "reply": _reply, "reply-left": _reply_left,
    "working": _panel("", working=True), "accounts": _panel("", many=True), "all-ready": _panel("show_all"),
    "acting-log": _panel("log"),
    "ready": _ready, "emails": _emails, "text-opened": _text_opened, "tiles": _tiles, "tile-open": _tile_open,
    "blocked": _blocked, "blocked-tiles": lambda ctx: use(ctx, variant("blocked", proactive=False)) and None,
    "building": lambda ctx: use(ctx, variant("building")) and None,
    "empty": lambda ctx: use(ctx, variant("empty")) and None,
    "cloud": lambda ctx: _ready(ctx) or _cloud(ctx, EVERYTHING),
    "cloud-until-restart": lambda ctx: _ready(ctx) or _cloud(ctx, UNTIL_RESTART),
}
