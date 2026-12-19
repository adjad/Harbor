"""Store ads never become a card or a drafted reply, and mail that matters still shows.

A mailing's unsubscribe option reaches the service as "B2 epoch address kind" lines after the
folder rows. Every sender and message here is invented."""
from __future__ import annotations

import time

import pytest

from service.proactive import gist, guard, mail_known, sources, stable
from service.tools import email_tools as E

ME = "me@home.example"
NOW = time.time()
STORE = "pixelbarn@email.pixelbarn.com"
AD = "Unable to see images? View online\nThe 16-inch laptop delivers spectacular brightness, contrast and color."


def row(sender, address, subject, body="", ago=3600, **extra):
    return {"ts": NOW - ago, "sender": sender, "sender_address": address, "subject": subject, "body": body,
            "account": "Home", "account_id": "acct", "message_id": f"<{abs(hash((address, subject, ago)))}@x.example>",
            "to": ME, "cc": "", "unread": True, **extra}


def items(rows, **extra):
    return sources.mail_items(rows, mine={ME}, now=NOW, tz="America/Los_Angeles", linked=set(), own=ME, sent=[], **extra)


def mark(*pairs, kind="P"):
    return "".join(f"B2\x01{int(NOW - ago)}\x01{address}\x01{kind}\n" for address, ago in pairs)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(E, "_swift_folders", "")
    monkeypatch.setattr(E, "_external_accounts", {})
    monkeypatch.setattr(mail_known, "read_contact_addresses", lambda: {"ivy@friends.example"})


@pytest.mark.parametrize("body", ["", AD, "Our best laptop yet. Can you believe the price?"])
def test_a_store_writing_as_itself_is_never_an_item(body):
    assert items([row("Pixel Barn", STORE, 'Laptop 16" w/ 48GB memory $3499', body)]) == []


def test_a_persons_address_is_not_a_brand():
    for name, address in (("Kim Lee", "kim@mail.pixelbarn.com"), ("Pixel Barn", "pixelbarn@pixelbarn.com"),
                          ("Sam Smith", "smith@mail.smith.com"), ("Pat", "pat@mail.agency.gov"), ("", "")):
        assert not guard.brand_mailbox(name, address), address
    assert guard.brand_mailbox("Pixel Barn Deals", STORE)


def test_the_pictures_line_is_a_footer_and_no_question():
    for line in ("Unable to see images?", "Can't view this email? Click here", "Images not displaying?", "View online"):
        assert guard._BULK_FOOTER.search(line) and gist._BOILERPLATE.search(line), line
    for line in ("I can't see the images in your deck, can you resend?", "Are you unable to view the report?",
                 "Can you see the images I sent?", "I'm having trouble viewing the message board"):
        assert not guard._BULK_FOOTER.search(line), line


def test_marks_reach_every_copy_by_address_and_time(monkeypatch):
    monkeypatch.setattr(E, "_swift_folders", mark((STORE, 3600)) + "B2\x01bad\x01x\nB2\x01\nB2\n")
    rows = [row("Pixel Barn", STORE, "A"), row("Pixel Barn", STORE, "B", ago=3600 + 200),
            row("Pixel Barn", STORE, "C", ago=90000), row("Kim", "kim@work.example", "D")]
    assert [bool(r.get("unsubscribe")) for r in E.mark_unsubscribe(rows)] == [True, True, False, False]
    assert rows[0]["promotions"] and rows[1]["promotions"]
    E.cache_folder_headers(mark((STORE, 3600), kind=""))
    receipt = E.mark_unsubscribe([row("Pixel Barn", STORE, "A")])[0]
    assert receipt["unsubscribe"] and "promotions" not in receipt


def test_a_google_accounts_marks_count_too(monkeypatch):
    monkeypatch.setattr(E, "_external_accounts", {"g": {"folders": mark(("deals@shop.example", 3600))}})
    assert E.mark_unsubscribe([row("Shop", "deals@shop.example", "A")])[0]["unsubscribe"] is True


def test_marks_are_no_folder_mail(monkeypatch):
    E.cache_folder_headers(mark((STORE, 3600)))
    assert E.folder_rows() == [] and E.folder_cuts() == []


def test_an_unsubscribe_option_stops_a_reply_but_never_hides_mail():
    plain = row("Nadia Cole", "nadia@growth.example", "Quick question", "Do you have time this week?")
    assert not guard.no_reply_expected(items([plain])[0])
    marked = items([{**plain, "unsubscribe": True}])
    assert len(marked) == 1 and guard.no_reply_expected(marked[0])
    assert items([{**plain, "unsubscribe": True, "promotions": True}]) == []


@pytest.mark.parametrize("subject", ["Scholarship deadline Friday", "Your application", "Your order shipped",
                                     "Lease renewal", "Class registration opens", "Your refund", "RSVP by Monday"])
def test_promotions_naming_something_that_matters_still_show(subject):
    found = items([row("Nadia Cole", "nadia@growth.example", subject, "Details inside.", unsubscribe=True, promotions=True)])
    assert len(found) == 1 and guard.no_reply_expected(found[0])


@pytest.mark.parametrize("name, address, subject, body", [
    ("City Power", "billing@citypower.example", "Your bill is due Friday", "Amount due: $80"),
    ("Dental Care", "office@dental.example", "Appointment reminder for tomorrow", "See you at 9."),
    ("Acme Careers", "careers@acme.example", "Your application status has changed", "Sign in to see it."),
    ("My Bank", "service@mybank.example", "Suspicious activity on your card", "Did you make this purchase?"),
    ("Biology 10", "staff@biology.university.edu", "Quiz 2 due Friday", "Please submit by 5pm Friday."),
    ("Parks Office", "parks@city.gov", "Trail closures this week", "Two trails close on Monday."),
])
def test_important_mail_with_an_unsubscribe_option_still_shows_without_a_reply(name, address, subject, body):
    found = items([row(name, address, subject, body, unsubscribe=True, promotions=True)])
    assert len(found) == 1 and guard.no_reply_expected(found[0])


def test_a_class_list_stays_listed_without_a_reply():
    found = items([row("Prof Larkin", "larkin@university.edu", "Room change tomorrow", "We meet in Hall 4.", unsubscribe=True, promotions=True)])
    assert len(found) == 1 and guard.no_reply_expected(found[0])


def test_someone_the_user_knows_or_wrote_to_is_untouched():
    friend = items([row("Ivy Rowe", "ivy@friends.example", "Saturday", "Can you come at 5?", unsubscribe=True, promotions=True)])
    assert friend and friend[0]["person"] and not guard.no_reply_expected(friend[0])
    theirs = row("Nadia Cole", "nadia@growth.example", "Re: Lease", "Can you sign it today?", unsubscribe=True, promotions=True)
    mine = row("Me", ME, "Lease", "Here it is.", ago=7200)
    thread = items([mine, theirs])
    assert thread and thread[0]["person"] and not guard.no_reply_expected(thread[0])


def test_a_reply_card_goes_once_its_mail_is_found_to_be_mass_mail():
    item = {"id": "mail:a", "source": "mail", "account": "Home", "who": "Pixel Barn", "title": "Laptop", "text": "Laptop",
            "person": True, "received_ts": NOW - 3600, "ref": {"to": STORE}, "hash": "h"}
    card = {"id": "c", "account": "Home", "sources": [{"ref": "mail:a"}], "action": {"method": "email_reply", "draft": "Hi"}}
    def kept(it):
        return stable.carry([card], [], items={"mail:a": it}, withheld=set(), gone=set(), suppressed=set(),
                            done_todos={}, now=NOW, since=NOW - 60, limit=5)
    assert len(kept(item)) == 1
    assert kept({**item, "bulk_signs": ["unsubscribe"]}) == [] and kept({**item, "person": False}) == []
