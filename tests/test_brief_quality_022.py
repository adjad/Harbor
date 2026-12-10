"""0.2.2 Brief / Emails-board quality: five bugs from the owner's installed build.

1. A startup newsletter and a car-wash welcome offer landed in "Act now" with a
   drafted reply. Promotions, newsletters and no-reply mail are never a reply.
2. An office's automated survey reminder got a drafted reply, then "OVERDUE · 1 DAY"
   after the survey closed. A passed date on an automated notice drops the to-do.
3. A quoted snippet read "instructors.You can": the space between two joined
   paragraphs is put back, never inside "e.g.", "3.5", "report.pdf" or a link.
4. A Ready card's body said "I checked the email from … and your calendar for today
   (0 events). Open it when you have a minute." and its tag row "NEW · NEW".
5. A 6-digit short code's text was listed as needing a reply.
Also: a reply to-do for "One Tap Away" read "Reply to One".

Invented senders, subjects and numbers only; fake model; nothing native or live.
"""
import os
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

_scratch = tempfile.TemporaryDirectory(prefix="harbor-brief-022-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)
os.environ.setdefault("MOE_DIR", _scratch.name)

import pytest

from service.proactive import cycle, guard, judge, prepare, sources, triage

TZ = "America/Los_Angeles"
ZONE = ZoneInfo(TZ)
NOW = datetime(2026, 11, 14, 10, 0, tzinfo=ZONE).timestamp()        # Sat Nov 14 2026, 10 AM
ME = "pat.user@example.org"
NAMES = ["Pat User", "Pat"]


@pytest.fixture(autouse=True)
def user_is_pat(monkeypatch):
    monkeypatch.setattr(triage, "user_names", lambda: list(NAMES))
    import service.memory.identity as identity
    monkeypatch.setattr(identity, "user_name", lambda: "Pat User")
    monkeypatch.setattr(identity, "user_emails", lambda: [ME])
    from service.proactive import mail_known
    monkeypatch.setattr(mail_known, "read_contact_addresses", lambda: set())


def mail(mid, sender, address, subject, body="", ago_h=3, **extra):
    return dict(ts=NOW - ago_h * 3600, account=ME, account_id="acct-1", sender=sender,
                sender_address=address, to=ME, subject=subject, message_id=mid, body=body, unread=True) | extra


def items_for(rows):
    return sources.mail_items(rows, mine={ME}, now=NOW, tz=TZ, linked=set(), own="me", counts={})


def survivor(item, asks="", summary=""):
    return {"item": item, "result": {"asks_of_me": asks, "summary": summary, "title": item.get("title", "")}}


# --- 1. promotions and no-reply mail are never a reply -------------------------------------

NEWSLETTER = mail("m-news", "Brightloop", "founders@brightloop.example", "Brightloop founders built something new",
                  "Hey there! We spent the summer building something new for teams like yours. "
                  "Would you like an early look? Reply and tell us what you think.\n\n"
                  "Brightloop Inc, 12 Invented Way\nUnsubscribe | View in browser")
CARWASH = mail("m-wash", "Sudsy Lane Car Wash", "hello@sudsylane.example", "Welcome to Sudsy Lane!",
               "Thanks for joining! Enjoy 20% off your first wash. Can we see you this week? Show this email "
               "at the counter.")
PERSON = mail("m-dana", "Dana Reyes", "dana.reyes@example.net", "Lunch on Tuesday?",
              "Hi Pat, are you free for lunch on Tuesday at noon? Let me know.")


def test_promotional_and_no_reply_mail_never_needs_a_reply():
    got = {i["who"]: i for i in items_for([NEWSLETTER, CARWASH, PERSON])}
    # The newsletter carries one sign of mass mail (its footer): before 0.2.2 it was read as a person.
    assert "Brightloop" in got
    for who in ("Brightloop", "Sudsy Lane Car Wash"):
        if who not in got:
            continue                                   # dropped as bulk: also fine
        item = got[who]
        assert item["person"] is False and item.get("automated") is True
        assert guard.no_reply_expected(item)
        assert not cycle.needs_reply(item, {"asks_of_me": "Reply with feedback?"}, NOW)
        thread = cycle._threads([survivor(item, "Reply with feedback?")], NOW, TZ)[0]
        assert thread["needs_reply"] is False
        assert cycle.attention(thread | {"deadline": cycle.mentioned_deadline(item, NOW, TZ)}, NOW, TZ)[0] == "fyi"
    dana = got["Dana Reyes"]
    assert dana["person"] is True and not dana.get("automated")
    assert cycle.needs_reply(dana, {"asks_of_me": "Are you free for lunch Tuesday?"}, NOW)


def test_no_reply_addresses_never_get_a_reply_todo_or_draft():
    for address in ("donotreply-trips@airline.example", "noreply@shop.example", "no-reply@bank.example",
                    "mailer-daemon@mx.example", "notifications@app.example", "newsletter@brand.example"):
        assert guard.unanswered_mailbox(address), address
        item = dict(id="mail:x", source="mail", account="me", who="Skyway Air", title="Your trip is confirmed",
                    text="Your trip is confirmed. Can you check in?", lines=[], received_ts=NOW - 3600,
                    replied=False, person=True, ref={"to": address}, reply_ref={"message_id": "m1"}, hash="h1")
        assert guard.no_reply_expected(item)
        made = judge._finalize({"title": "Reply to Skyway Air", "action": "reply", "why": "", "due": "",
                                "urgency": "high"}, {"kind": "item", "survivor": survivor(item, "Can you check in?")},
                               [], now=NOW, tz=TZ, sched={}, suppressed=set(), allowed=set())
        assert made is None or (made["kind"] != "reply" and not made["title"].startswith("Reply to"))
        method, _plan = prepare.choose({"source": "mail", "kind": "reply", "item": item, "title": "x"},
                                       now=NOW, tz=TZ, linked=set(), handle=None,
                                       freeze=lambda ref: {"ok": True, "can_send": True, "envelope": {"x": 1},
                                                           "to": ["a@b.example"]})
        assert method != "email_reply"
    for address in ("dana.reyes@example.net", "info@daycare.example", "sam@newsome.example"):
        assert not guard.unanswered_mailbox(address), address


def test_promotional_reads_footer_and_sales_words_only():
    assert guard.promotional("Brightloop", "x@brightloop.example", "Unsubscribe | View in browser")
    assert guard.promotional("Sudsy Lane", "hello@sudsylane.example", "Enjoy 20% off your first wash")
    assert not guard.promotional("Dana Reyes", "dana@example.net", "Are you free Tuesday? I can book the room.")
    assert guard.automated_sender("Campus Survey Office", "surveys@uni.example.edu",
                                  "Reminder: course feedback survey closes Friday")


def test_waiting_list_skips_automated_texts_and_mail():
    promo = dict(id="mail:p", source="mail", account="me", who="Brightloop", title="New", text="Thoughts?",
                 lines=["Thoughts?"], received_ts=NOW - 3600, replied=False, person=True,
                 ref={"to": "noreply@brightloop.example"})
    debug = []
    out = cycle.with_waiting_people([], [survivor(promo, "Thoughts?")], {}, now=NOW, tz=TZ, suppressed=set(),
                                    allowed=set(), debug=debug)
    assert out == [] and debug[0]["reason"] == "not a person"


# --- 2. an automated survey reminder: no draft, and never "overdue" -------------------------

def _survey_item():
    return dict(id="mail:survey", source="mail", account="me", who="Course Feedback Office",
                title="Reminder: course feedback survey closes Friday",
                text="Subject: Reminder: course feedback survey closes Friday\nThis is an automated reminder. "
                     "Please share your feedback before the survey closes Friday.",
                lines=["Please share your feedback before the survey closes Friday."],
                received_ts=NOW - 5 * 86400, replied=False, person=True,
                ref={"to": "course-feedback@uni.example.edu"}, reply_ref={"message_id": "m-s"}, hash="h2")


def test_automated_survey_reminder_gets_no_draft_and_drops_once_closed():
    item = _survey_item()
    assert guard.no_reply_expected(item)
    assert not cycle.needs_reply(item, {"asks_of_me": "Provide feedback?"}, NOW)
    friday = datetime(2026, 11, 13, 17, 0, tzinfo=ZONE).timestamp()          # yesterday: closed
    ranked = {"source": "mail", "kind": "task", "item": item, "title": "Complete the course feedback survey",
              "primary": item["id"], "due_ts": friday, "fingerprints": ["f"], "account": "me", "who": item["who"]}
    method, _ = prepare.choose(ranked | {"kind": "reply"}, now=NOW, tz=TZ, linked=set(), handle=None,
                               freeze=lambda ref: {"ok": True, "can_send": True, "envelope": {"x": 1}, "to": ["a@b"]})
    assert method not in ("email_reply", "text_reply")
    todo = cycle.todo_from_item(ranked, {})
    assert todo.get("notice") is True
    assert cycle.without_passed_notices({todo["id"]: todo}, NOW) == {}
    # Still open (closes next Friday): kept.
    open_todo = {**todo, "due_ts": NOW + 86400}
    assert cycle.without_passed_notices({todo["id"]: open_todo}, NOW) == {todo["id"]: open_todo}
    # The judge never makes a to-do from a closed notice.
    made = judge._finalize({"title": "Complete the course feedback survey", "action": "task", "why": "",
                            "due": "Friday", "urgency": "medium"}, {"kind": "item", "survivor": survivor(item, "Complete the survey by Friday")},
                           [], now=NOW, tz=TZ, sched={}, suppressed=set(), allowed=set())
    assert made is None or made["due_ts"] is None or made["due_ts"] >= NOW


def test_users_own_late_work_from_a_course_system_stays_overdue():
    item = {**_survey_item(), "title": "Homework 4 due Friday", "person": False, "recall": "school",
            "ref": {"to": "notifications@courses.example"}}
    ranked = {"source": "mail", "kind": "task", "item": item, "title": "Submit Homework 4", "primary": item["id"],
              "due_ts": NOW - 86400, "fingerprints": ["f"], "account": "me", "who": "Courses"}
    todo = cycle.todo_from_item(ranked, {})
    assert not todo.get("notice")
    assert cycle.without_passed_notices({todo["id"]: todo}, NOW) == {todo["id"]: todo}


# --- 3. a joined paragraph break gets its space back ------------------------------------------

def test_run_on_sentences_get_their_space_back():
    assert guard.mend_run_on("Thanks to all instructors.You can now see grades.") == \
        "Thanks to all instructors. You can now see grades."
    assert guard.mend_run_on("Done already?Great news") == "Done already? Great news"
    for kept in ("Bring snacks, e.g. fruit.", "The average was 3.5 points.", "See report.pdf for details.",
                 "Visit https://example.org/Path.Html now", "Mr.Smith said hi", "Write to me@Mail.Example.com",
                 "Use www.example.com.Thanks"):
        assert guard.mend_run_on(kept) == kept, kept


def test_mail_excerpt_and_quotes_keep_the_space():
    row = mail("m-c", "Jordan Park", "jordan.park@example.net", "Grades posted",
               "Grades are posted thanks to all instructors.You can review them before Friday. Any questions?")
    item = items_for([row])[0]
    assert "instructors. You can" in item["text"]
    assert any("instructors." in q for q in item["lines"]) and not any("instructors.You" in q for q in item["lines"])
    from service.assistant import mail_gists
    assert "instructors. You can" in mail_gists._excerpt(row) or mail_gists._cloud()


# --- 4. no filler in a Ready card's body, no "NEW · NEW" ------------------------------------

def test_card_body_has_no_self_narration_or_event_count():
    item = {"source": "mail", "kind": "read", "who": "Riley Chen", "title": "Field trip form", "why": "",
            "item": {"source": "mail", "title": "Field trip form", "who": "Riley Chen", "text": "", "lines": []},
            "result": {}}
    text = prepare.body(item, "read", {"open_url": "message://x"}, {"calendar": []}, NOW, TZ)
    assert "I checked" not in text and "event" not in text and "when you have a minute" not in text
    item["why"] = "Riley needs the signed field trip form by Monday."
    text = prepare.body(item, "read", {"open_url": "message://x"}, {"calendar": []}, NOW, TZ)
    assert text == "Riley needs the signed field trip form by Monday."
    reply = prepare.body({**item, "kind": "reply"}, "email_reply", {}, {"calendar": []}, NOW, TZ)
    assert reply == "Riley needs the signed field trip form by Monday. I've drafted a reply to Riley Chen."
    # A stored body from an older build is cleaned as it is served.
    old = ("I checked the email from Riley Chen and your calendar for today (0 events). "
           "Open it when you have a minute.")
    assert prepare.plain_body(old) == ""
    assert prepare.plain_body("Riley asked about Monday. I checked your calendar for today (2 events).") == \
        "Riley asked about Monday."
    assert prepare.plain_body("From Maya's text today: “can you come?”\nI added it.") == \
        "From Maya's text today: “can you come?”\nI added it."


def test_meta_line_never_repeats_new():
    item = {"source": "mail", "kind": "read", "item": {"received_ts": NOW - 600}}
    assert prepare.meta_line(item, NOW, TZ) == "MAIL"
    assert prepare.clean_meta("NEW · NEW · MAIL") == "MAIL"
    assert prepare.clean_meta("OVERDUE · overdue · 2 DAYS · MAIL") == "OVERDUE · 2 DAYS · MAIL"
    served = cycle._public({"id": "c", "meta": "NEW · MAIL", "body": "Dana asked. I checked your mail."})
    assert served["meta"] == "MAIL" and served["body"] == "Dana asked."


# --- 5. short codes and service texts never need a reply -------------------------------------

def _texts(context, lines, *, me_first=False):
    records = []
    t = NOW - 3 * 3600
    if me_first:
        records.append((t - 60, context, "Me: STOP", "SMS;-;" + context, False, "SMS", ""))
    for n, line in enumerate(lines):
        records.append((t + n, context, line, "SMS;-;" + context, True, "SMS", context))
    return records


def test_short_code_text_never_needs_a_reply():
    for me_first in (False, True):
        got = sources.text_items(_texts("123456", ["123456: You cancelled your order. Can we help? Reply HELP"],
                                        me_first=me_first), now=NOW, own="me", acknowledged={})
        for item in got:
            assert item["person"] is False
            assert guard.no_reply_expected(item)
            assert not cycle.needs_reply(item, {"asks_of_me": "Can we help?"}, NOW)
    assert guard.short_code("123456") and guard.short_code("72975") and guard.short_code("BANKCO")
    assert not guard.short_code("+14155550142") and not guard.short_code("(415) 555-0142")
    assert not guard.short_code("riley@example.net")
    assert guard.automated_text("Your verification code is 482913. Do not share this code.")
    assert guard.automated_text("Your package was delivered to the front door.")


def test_a_real_persons_text_with_digits_still_needs_a_reply():
    item = dict(id="messages:m", source="messages", account="me", who="Riley Chen", title="Riley Chen",
                text="Riley: can you grab 2 tickets for the 7:30 show? It's 12 each",
                lines=["can you grab 2 tickets for the 7:30 show? It's 12 each"], pending=[],
                received_ts=NOW - 3600, replied=False, group=False, person=True, unread=True,
                handle="+14155550142", ref={"conversation": "Riley Chen"})
    assert not guard.no_reply_expected(item)
    assert cycle.needs_reply(item, {}, NOW)
    # A contact saved under capitals ("MOM") is no sender id: only the literal handle is read.
    mom = {**item, "who": "MOM", "title": "MOM", "ref": {"conversation": "MOM"}}
    assert not guard.no_reply_expected(mom) and cycle.needs_reply(mom, {}, NOW)


# --- reply names: a brand keeps its whole name ------------------------------------------------

def test_reply_title_keeps_a_brands_full_name():
    assert guard.reply_name("One Tap Away") == "One Tap Away"
    assert guard.reply_name("Dana Reyes") == "Dana"
    assert guard.reply_name("Mom") == "Mom"
    assert guard.reply_name("Acme Rewards Team") == "Acme Rewards Team"
    assert judge._first("One Tap Away") == "One Tap Away"
    assert prepare._first_name("One Tap Away") == "One Tap Away"
    item = dict(id="mail:o", source="mail", account="me", who="One Tap Away", title="Quick question",
                text="Hi Pat, could you send the signed form back?", lines=[], received_ts=NOW - 3600,
                replied=False, person=True, ref={"to": "jo@onetapaway.example"})
    assert judge.reply_title(item, {"title": ""}, NAMES) == "Reply to One Tap Away"


# --- review repairs: one footer or one sales phrase is not mass mail ---------------------------

def _mail_item(who, address, title, text, **extra):
    return dict(id="mail:" + title, source="mail", account="me", who=who, title=title, text=text, lines=[],
                received_ts=NOW - 3600, replied=False, person=True, ref={"to": address},
                reply_ref={"message_id": "m-" + title}, hash="h") | extra


def test_a_mentors_mail_with_one_footer_line_still_needs_a_reply():
    text = ("Hi Pat, could you send me the signed internship form by Friday? Thanks!\n"
            "Sent from the Mentor Hub app. To unsubscribe from Mentor Hub digests, visit your settings.")
    item = _mail_item("Morgan Ellis", "morgan.ellis@example.net", "Internship form", text, bulk_signs=["footer"])
    assert not guard.promotional(item["who"], "morgan.ellis@example.net", text)
    assert not guard.no_reply_expected(item)
    assert cycle.needs_reply(item, {"asks_of_me": "Send the signed form by Friday?"}, NOW)


def test_a_role_mailbox_newsletter_with_unsubscribe_is_still_promotional():
    text = "Our autumn issue is here: five stories from the studio.\nUnsubscribe"
    assert guard.promotional("Fernwood Studio", "news@fernwood.example", text)
    item = _mail_item("Fernwood Studio", "news@fernwood.example", "Autumn issue", text,
                      bulk_signs=["footer", "sender_local"])
    assert guard.no_reply_expected(item)


def test_a_person_mentioning_a_sale_still_needs_a_reply():
    text = "The bakery on Elm has 20% off croissants today, want to go at 4?"
    item = _mail_item("Jamie Fox", "jamie.fox@example.net", "Bakery?", text)
    assert not guard.promotional("Jamie Fox", "jamie.fox@example.net", text)
    assert not guard.no_reply_expected(item)
    assert cycle.needs_reply(item, {"asks_of_me": "Want to go to the bakery at 4?"}, NOW)


def test_an_advising_office_reminder_is_a_person_but_an_automated_survey_is_not():
    text = "Reminder: bring your signed form Thursday.\nHi Pat, can you confirm your 2 PM slot?"
    office = _mail_item("Advising Office", "advising@uni.example.edu",
                        "Reminder: bring your signed form Thursday", text)
    assert not guard.automated_sender("Advising Office", "advising@uni.example.edu", text)
    assert not guard.no_reply_expected(office)
    assert cycle.needs_reply(office, {"asks_of_me": "Confirm your 2 PM slot?"}, NOW)
    survey = "Reminder: the course evaluation survey closes Friday."
    for address in ("noreply@uni.example.edu", "evaluations@lists.uni.example.edu"):
        assert guard.automated_sender("Course Evaluations Office", address, survey), address


def _notice_todo(title, due_ts):
    item = _mail_item("Notices", "notifications@service.example", title, title, person=False)
    ranked = {"source": "mail", "kind": "task", "item": item, "title": title, "primary": item["id"],
              "due_ts": due_ts, "fingerprints": ["f"], "account": "me", "who": "Notices"}
    return cycle.todo_from_item(ranked, {})


def test_a_passed_pickup_or_library_notice_stays_but_a_closed_survey_or_sale_drops():
    past = NOW - 86400
    for title in ("Prescription ready, pick up by Friday", "Library book overdue: return by Friday"):
        todo = _notice_todo(title, past)
        assert not todo.get("notice"), title
        assert cycle.without_passed_notices({todo["id"]: todo}, NOW) == {todo["id"]: todo}, title
        assert not judge._informational({"title": title}, title)
    for title in ("Course feedback survey closes Friday", "Flash sale ends tonight", "Early bird registration"):
        todo = _notice_todo(title, past)
        assert todo.get("notice") is True, title
        assert cycle.without_passed_notices({todo["id"]: todo}, NOW) == {}, title


def test_a_passed_thing_to_do_with_a_window_word_in_it_stays():
    """Bare "register", "offer", "feedback" or "sale" is not a closing window."""
    past = NOW - 86400
    for title in ("Register your vehicle by Dec 1", "Offer letter: sign by Friday",
                  "Feedback requested on your pull request", "Sale deed documents due",
                  "Registration form for the field trip", "Enrollment paperwork due Monday"):
        assert not judge._informational({"title": title}, title), title
        todo = _notice_todo(title, past)
        assert not todo.get("notice"), title
        assert cycle.without_passed_notices({todo["id"]: todo}, NOW) == {todo["id"]: todo}, title
    for title in ("Welcome offer ends Sunday", "Winter sale ends tonight", "RSVP by Thursday for the mixer",
                  "Registration closes Friday", "Early bird tickets", "Webinar: tide tables for beginners",
                  "Course evaluation survey", "Last chance to enter the giveaway"):
        assert judge._informational({"title": title}, title), title


def test_a_person_at_an_agency_or_brand_address_with_one_footer_line_still_needs_a_reply():
    """The sender's domain alone is no second sign for promotional()."""
    text = "Hi Pat, can you send the signed permit form by Friday?\nUnsubscribe from these notices"
    for who, address in (("Dana Reyes", "dana.reyes@harborworks.gov"), ("Lee Moran", "lee.moran@apple.com")):
        assert not guard.promotional(who, address, text), address
        item = _mail_item(who, address, "Permit form", text, bulk_signs=["footer", "sender_domain"])
        assert not guard.no_reply_expected(item), address
    # A role mailbox or a list's display name is still a second sign.
    assert guard.promotional("Harborworks News", "news@harborworks.gov", text)
