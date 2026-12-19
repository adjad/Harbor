"""Store ads never become a card or a drafted reply, and mail that matters still shows.

A mailing's unsubscribe option reaches the service as "B2 epoch address kind subject" lines after the
folder rows. Every sender and message here is invented."""
from __future__ import annotations

import asyncio
import json
import re
import time

import pytest

from service.proactive import cycle, gist, guard, judge, mail_known, prepare, sources, stable, triage
from service.proactive.store import ProactiveStore
from service import model_only
from service.tools import email_tools as E, proactive_tools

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


def mark(*messages, kind="P"):
    return "".join(f"B2\x01{int(NOW - ago)}\x01{address}\x01{kind}\x01{subject}\n" for address, ago, subject in messages)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(E, "_swift_folders", "")
    monkeypatch.setattr(E, "_external_accounts", {})
    monkeypatch.setattr(sources, "user_addresses", lambda: {ME})
    monkeypatch.setattr(mail_known, "read_contact_addresses", lambda: {"ivy@friends.example"})


@pytest.mark.parametrize("body", ["", AD, "Our best laptop yet. Can you believe the price?"])
def test_a_store_writing_as_itself_is_never_answered_and_its_promotions_are_left_out(body):
    ad = row("Pixel Barn", STORE, 'Laptop 16" w/ 48GB memory $3499', body)
    assert all(guard.no_reply_expected(i) for i in items([ad]))
    assert items([{**ad, "unsubscribe": True, "promotions": True}]) == []


@pytest.mark.parametrize("subject", ["Your bill is due Friday", "Your invoice", "Your order is ready for pickup",
                                     "Application deadline Friday", "Interview times", "Appointment confirmed for Tuesday"])
@pytest.mark.parametrize("marks", [{}, {"unsubscribe": True}, {"unsubscribe": True, "promotions": True}])
def test_a_companys_own_address_still_brings_its_bills(subject, marks):
    assert len(items([row("Pixel Barn", STORE, subject, **marks)])) == 1


def test_a_persons_address_is_not_a_brand():
    for name, address in (("Kim Lee", "kim@mail.pixelbarn.com"), ("Pixel Barn", "pixelbarn@pixelbarn.com"),
                          ("Sam Smith", "smith@mail.smith.com"), ("Pat Lee", "pat@mail.pat.org"), ("Pat", "pat@mail.agency.gov"), ("", "")):
        assert not guard.brand_mailbox(name, address), address
    assert guard.brand_mailbox("Pixel Barn Deals", STORE)


def test_the_pictures_line_is_no_question():
    for line in ("Unable to see images?", "Can't view this email? Click here", AD, "Hello\nTrouble viewing this email?\nSale"):
        assert guard._BULK_FOOTER.search(line) and gist._BOILERPLATE.search(line), line


@pytest.mark.parametrize("name, address, body", [
    ("Dana Reyes, Program Manager", "dana@acme.example", "The agenda is ready, you can view it online. Can you approve it by Friday?"),
    ("Jane Roe", "jane@apple.com", "You can view it online. Can you send comments today?"),
    ("Jane Roe", "jane@mail.acme.example", "The images not loading on your page are mine. Can you swap them today?"),
    ("Jane Roe", "jane@apple.com", "Can't see the images? Let me know and I'll send them again."),
    ("Jane Roe", "jane@mail.acme.example", "I can't see the images in your deck, can you resend?"),
])
def test_a_person_writing_about_pictures_is_a_person(name, address, body):
    found = items([row(name, address, "Agenda", body)])
    assert len(found) == 1 and found[0]["person"] and not guard.no_reply_expected(found[0])


@pytest.mark.parametrize("gap", [" ", "\n", "\t", "\u00a0"])
def test_the_pictures_line_costs_no_time(gap):
    began = time.process_time()
    for text in ("can't view this email" + gap * 20_000 + "x", gap * 20_000, ("unable to see images" + gap) * 1_000):
        sources.bulk_signals(row("Kim", "kim@work.example", "Hi", text))
        gist._BOILERPLATE.search(text)
    assert time.process_time() - began < 1.5


def test_a_footer_after_blank_lines_is_still_found():
    for text in ("See you.\n\n  \nUnsubscribe", "Hi\n\n\nunsubscribe here", "Done.  Manage your preferences", "unsubscribe",
                 "Hi \t\n\t\n you are subscribed to this"):
        assert E._LIST_FOOTER.search(E._QUOTED_MAIL_HISTORY.split(text)[0]), repr(text)
    for text in ("Please unsubscribe me", "Hi\n\n\nOn Monday Kim wrote:\nunsubscribe", "Hi\n\n > unsubscribe"):
        assert not E._LIST_FOOTER.search(E._QUOTED_MAIL_HISTORY.split(text)[0]), repr(text)


def test_a_mark_is_one_messages(monkeypatch):
    monkeypatch.setattr(E, "_swift_folders", mark((STORE, 3600, "Big  sale")) + "B2\x01bad\x01x\x01P\x01s\nB2\x01\nB2\n")
    rows = [row("Pixel Barn", STORE, "Big sale"), row("Pixel Barn", STORE, "RE: big sale", ago=3600 + 60),
            row("Pixel Barn", STORE, "Big sale", ago=3600 + 200), row("Pixel Barn", STORE, "Your ticket"),
            row("Kim", "kim@work.example", "Big sale")]
    assert [bool(r.get("promotions")) for r in E.mark_unsubscribe(rows)] == [True, True, False, False, False]
    E.cache_folder_headers(mark((STORE, 3600, "A"), kind=""))
    receipt = E.mark_unsubscribe([row("Pixel Barn", STORE, "A")])[0]
    assert receipt["unsubscribe"] and "promotions" not in receipt


@pytest.mark.parametrize("subject", ["Hello", ""])
def test_an_ad_never_hides_a_later_message_of_the_same_subject(subject):
    ad = row("Nadia Cole", "nadia@growth.example", subject, "Big sale", ago=4 * 86400, unsubscribe=True, promotions=True)
    found = items([ad, row("Nadia Cole", "nadia@growth.example", subject, "Can you meet Tuesday?")])
    assert len(found) == 1 and "Tuesday" in found[0]["text"] and not guard.no_reply_expected(found[0])


def test_a_google_accounts_marks_count_too(monkeypatch):
    monkeypatch.setattr(E, "_external_accounts", {"g": {"folders": mark(("deals@shop.example", 3600, "A"))}})
    assert E.mark_unsubscribe([row("Shop", "deals@shop.example", "A")])[0]["unsubscribe"] is True


def test_marks_are_no_folder_mail(monkeypatch):
    E.cache_folder_headers(mark((STORE, 3600, "A")))
    assert E.folder_rows() == [] and E.folder_cuts() == []


def test_an_unsubscribe_option_stops_a_reply_but_never_hides_mail():
    plain = row("Nadia Cole", "nadia@growth.example", "Quick question", "Do you have time this week?")
    assert not guard.no_reply_expected(items([plain])[0])
    marked = items([{**plain, "unsubscribe": True}])
    assert len(marked) == 1 and guard.no_reply_expected(marked[0])
    assert items([{**plain, "unsubscribe": True, "promotions": True}]) == []


@pytest.mark.parametrize("subject", ["Scholarship deadline Friday", "Your application", "Your order shipped",
                                     "Lease renewal", "Class registration opens", "Your refund", "RSVP by Monday",
                                     "Your appointments this week", "Your bills for October", "New invoices",
                                     "Your statements are ready", "Two interviews to confirm", "Your prescriptions are ready",
                                     "Your trial ends tomorrow", "Here are your tickets",
                                     "Action required: confirm your attendance", "Last day to send the form",
                                     "Your warranty ends soon", "Your car is ready", "Waitlist update", "Your visa",
                                     "Vote by Tuesday"])
def test_promotions_naming_something_that_matters_still_show(subject):
    found = items([row("Nadia Cole", "nadia@growth.example", subject, "Details inside.", unsubscribe=True, promotions=True)])
    assert len(found) == 1 and guard.no_reply_expected(found[0])


@pytest.mark.parametrize("name, address, subject, body", [
    ("City Power", "billing@citypower.example", "Your bill is due Friday", "Amount due: $80"),
    ("Dental Care", "office@dental.example", "Appointment reminder for tomorrow", "See you at 9."),
    ("Acme Careers", "careers@acme.example", "Your application status has changed", "Sign in to see it."),
    ("My Bank", "service@mybank.example", "Suspicious activity on your card", "Did you make this purchase?"),
    ("Biology 10", "staff@biology.university.edu", "Quiz 2 due Friday", "Please submit by 5pm Friday."),
    ("Landlord", "office@homes.example", "An update", "Your deposit of $300 is due Friday."),
    ("Admissions", "office@college.example", "An update", "The application deadline is Friday, March 3."),
    ("Pixel Barn", STORE, "An update", "Your order is ready for pickup until Friday."),
    ("Nadia Cole", "nadia@growth.example", "An update", "Please sign the form by Friday."),
    ("Council", "parks@city.gov.uk", "Trail closures this week", "Two trails close on Monday."),
    ("Base Office", "news@navy.mil", "Gate hours", "The gate closes at 6."),
    ("State Office", "desk@dept.state.ca.us", "Office hours", "We close at 4."),
    ("Parks Office", "parks@city.gov", "Trail closures this week", "Two trails close on Monday."),
])
def test_important_mail_with_an_unsubscribe_option_still_shows_without_a_reply(name, address, subject, body):
    found = items([row(name, address, subject, body, unsubscribe=True, promotions=True)])
    assert len(found) == 1 and guard.no_reply_expected(found[0])


def test_a_class_list_stays_listed_without_a_reply():
    found = items([row("Prof Larkin", "larkin@university.edu", "Room change tomorrow", "We meet in Hall 4.", unsubscribe=True, promotions=True)])
    assert len(found) == 1 and guard.no_reply_expected(found[0])


def test_the_day_is_not_cut_by_an_unsubscribe_option(monkeypatch):
    from service.assistant import daily_workspace
    ask = row("Oak Street Office", "support@oakst.example", "Form", "Can you send us the signed form by Friday?")
    monkeypatch.setattr(E, "_swift_folders", mark(("support@oakst.example", 3600, "Form")))
    assert len(daily_workspace.important_email_rows([ask])) == 1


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


def test_a_saved_contact_at_their_own_domain_can_be_answered(monkeypatch):
    monkeypatch.setattr(mail_known, "read_contact_addresses", lambda: {"kim@mail.kim.org"})
    found = items([row("Kim", "kim@mail.kim.org", "Saturday", "Can you come at 5?")])
    assert found and found[0]["person"] and not guard.no_reply_expected(found[0])


@pytest.mark.parametrize("name, address, subject, body, marked", [
    ("Nadia Cole", "nadia@growth.example", "Tuesday", "Can you meet Tuesday at the library?", True),
    ("Nadia Cole", "nadia@growth.example", "Lease", "Please sign the lease and send it back to me.", True),
    ("Oak Homes", "oak@homes.example", "Keys", "Please call me to pick up your keys.", True),
    ("Pixel Barn", STORE, "Your order is ready for pickup", "Can you come today?", False),
    ("Pixel Barn", STORE, "Interview times", "Can you do Tuesday at 3?", False),
])
def test_mail_that_only_cant_be_answered_reaches_the_brief(name, address, subject, body, marked):
    """All the way: the item, the model's reading, the rule reading without a model, the thread."""
    [item] = items([row(name, address, subject, body, **({"unsubscribe": True} if marked else {}))])
    read = triage.validate(json.dumps({"junk": False, "fyi": False, "sensitive": False, "title": subject,
                                       "summary": "", "asks_of_me": ""}), item)
    assert read and not read["junk"]
    assert item["person"] and not triage.withheld(item)            # cycle keeps a neutral thread for it
    for result in (read, triage.fallback(item) or triage.neutral_result(item)):
        assert not result["junk"]
        [thread] = cycle._threads([{"item": item, "result": {**result, "asks_of_me": body}}], now=NOW)
        assert thread["needs_reply"] is False and thread["automated"] is True


def test_a_bill_from_a_companys_own_address_keeps_its_date():
    [item] = items([row("Pixel Barn", STORE, "Your bill is due tomorrow", "Your bill is due tomorrow.")])
    assert cycle._promotion(item) is False
    assert cycle.mentioned_deadline(item, NOW, "America/Los_Angeles")


def test_a_no_reply_address_is_still_no_person():
    [item] = items([row("Dental Care", "noreply@dental.example", "Appointment reminder for tomorrow", "See you at 9.")])
    assert item["person"] is False


SOFT = [("Nadia Cole", "nadia@growth.example", True), ("Pixel Barn", STORE, False)]


def soft(name, address, marked, subject, body, **more):
    return row(name, address, subject, body, **({"unsubscribe": True} if marked else {}), **more)


@pytest.mark.parametrize("name, address, marked", SOFT)
@pytest.mark.parametrize("ask, body", [
    ("Sign the lease and send it back", "Please sign the lease and send it back to me."),
    ("Pick up your order", "Please pick up your order at the store."),
    ("Send the notes", "Can you send me the notes?"),
])
def test_an_undated_request_keeps_its_to_do_without_a_reply(name, address, marked, ask, body):
    [item] = items([soft(name, address, marked, "Hello", body)])
    assert guard.only_reply_blocked(item)
    survivor = {"item": item, "result": {"junk": False, "title": "Hello", "summary": "", "asks_of_me": ask}}
    common = dict(now=NOW, tz="UTC", sched={}, suppressed=set(), allowed=set())
    made = judge.by_rule([survivor], **common)
    for action in ("task", "reply", "meet", "call"):
        one = judge._finalize({"title": f"Reply to {name}", "action": action, "why": "", "due": "", "urgency": "high"},
                              {"kind": "item", "survivor": survivor}, [], **common)
        assert one, action
        made.append(one)
    assert len(made) == 5
    for todo in made:
        assert todo["kind"] in ("task", "errand") and not todo["title"].startswith(("Reply", "Meet", "Call"))
        method, _plan = prepare.choose(todo, now=NOW, tz="UTC", linked=set(), handle=None,
                                       freeze=lambda ref: {"to": [address], "subject": "Hello"})
        assert method not in ("email_reply", "imessage_reply")


@pytest.mark.parametrize("name, address, marked", SOFT)
def test_a_question_stays_after_it_is_read(name, address, marked):
    ask = "Can you send me the notes?"
    def served(**more):
        [item] = items([soft(name, address, marked, "Hello", ask, ago=30 * 3600, read=True, unread=False)])
        [thread] = cycle._threads([{"item": {**item, "unread": False, **more}, "result": {"asks_of_me": ask, "title": "Hello"}}],
                                  now=NOW)
        return cycle._attended(thread, NOW, "UTC")
    kept = served()
    assert not kept["needs_reply"] and kept["attention"] == "fyi" and kept["attention_reason"] == "asked you a question"
    assert not cycle.read_fyi_expired(kept, NOW)
    assert cycle.read_fyi_expired(served(person=False, automated=True), NOW)
    plain = {"attention": "fyi", "received_ts": NOW}
    assert cycle.order_threads([plain, kept, {"attention": "deadline"}])[1] is kept


def test_an_unsubscribe_option_does_not_cost_mail_its_place():
    rows = [row(f"Person {i}", f"p{i}@work.example", f"Note {i}", "Can you look?", ago=7200 + i) for i in range(sources.MAX_MAIL_THREADS)]
    found = items([*rows, soft("Nadia Cole", "nadia@growth.example", True, "Lease", "Please sign the lease today.", ago=60)])
    assert len(found) == sources.MAX_MAIL_THREADS and found[0]["who"] == "Nadia Cole"


def test_a_mark_that_arrives_later_is_judged_again():
    item = {"id": "mail:a", "source": "mail", "hash": "h", "person": True, "title": "Hi", "text": "Hi", "ref": {"to": "kim@work.example"}}
    key = lambda it: cycle._key_items([{"item": it, "result": {}}])  # noqa: E731
    assert key(item) != key({**item, "bulk_signs": ["unsubscribe"]})


def test_only_the_soft_signs_are_soft():
    item = {"source": "mail", "person": True, "title": "Hi", "text": "Hi", "ref": {"to": "kim@work.example"}}
    assert guard.only_reply_blocked({**item, "bulk_signs": ["unsubscribe", "sender_brand", "sender_domain"]})
    for signs in ([], ["promotions", "unsubscribe"], ["notice", "unsubscribe"], ["footer", "promo", "unsubscribe"]):
        assert not guard.only_reply_blocked({**item, "bulk_signs": signs}), signs
    assert not guard.only_reply_blocked({**item, "bulk_signs": ["unsubscribe"], "person": False})


def brief(folder, item, ask, *, judged, model=True):
    """The whole build on one email, and what the app is then shown."""
    async def reply(system, material, abort, tokens):
        if "ONE email thread or text conversation" in system:
            return json.dumps({"junk": False, "fyi": False, "sensitive": False, "title": item["title"],
                               "summary": "", "asks_of_me": ask})
        if "You pick what the user should act on next" in system:
            refs = re.findall(r"^\W*(\w+)\W", material, re.M)
            return json.dumps({"summary": "", "items": [{"id": ref, "title": ask, "action": "reply", "why": "", "due": "",
                                                         "urgency": "medium"} for ref in refs] if judged else []})
        return "Sounds good."
    cycle._status.update(state="idle", progress={"done": 0, "total": 0}, error="")
    store, nothing = ProactiveStore(folder), lambda n, z: {"calendar": [], "reminders": []}
    done = asyncio.run(cycle.run_cycle(
        now=NOW, tz="UTC", force=True, reply_fn=reply if model else None, abort=lambda: not model,
        collect=lambda n, z: [dict(item)], schedule_fn=nothing, store=store, resolve=lambda i: None, linked=set(), own=ME,
        allowed=set(), freeze=lambda ref: {"ok": True, "can_send": True, "envelope": "sealed", "to": ["a@b.example"], "cc": [],
                            "subject": item["title"], "expires_at": NOW + 10_000_000}))
    assert done.get("ok"), done
    return cycle.snapshot(now=NOW, tz="UTC", store=store, own=ME, linked=set(), schedule_fn=nothing)


@pytest.mark.parametrize("name, address, marked", SOFT)
@pytest.mark.parametrize("ago", [3600, 30 * 3600, 5 * 86400])
@pytest.mark.parametrize("judged", [True, False])
@pytest.mark.parametrize("ask, body", [
    ("Sign the lease and send it back", "Please sign the lease and send it back to me."),
    ("Send the notes", "Can you send me the notes?"),
    ("Pick an interview time", "Please pick an interview time."),
    ("Pay the bill", "Your bill is due in 3 days. Please pay the bill by then."),
])
def test_the_whole_brief_loses_only_the_reply(tmp_path, name, address, marked, ago, judged, ask, body):
    [item] = items([soft(name, address, marked, "Hello", body, ago=ago, read=True, unread=False)])
    item["unread"] = False
    plain = {**item, "bulk_signs": [s for s in item.get("bulk_signs", []) if s not in guard.REPLY_ONLY_SIGNS]}
    assert guard.only_reply_blocked(item) and not guard.no_reply_expected(plain)
    now_, before = (brief(tmp_path / n, it, ask, judged=judged) for n, it in (("soft", item), ("plain", plain)))
    assert len(now_["threads"]) >= len(before["threads"]) and len(now_["todos"]) >= (1 if judged else 0)
    if judged:
        assert len(now_["todos"]) >= len(before["todos"])
    if ask == "Send the notes":          # the unmarked mail is offered a reply, so the next lines mean something
        assert any(t["title"].startswith("Reply to") for t in before["todos"])
    assert all(c["action"]["method"] != "email_reply" for c in now_["cards"])
    assert not any(t["title"].startswith("Reply to") for t in now_["todos"])
    assert not any(t.get("needs_reply") or t["attention"] == "reply" for t in now_["threads"])


@pytest.mark.parametrize("name, address, marked", SOFT)
def test_ask_names_it_when_asked_which_emails_need_a_reply(tmp_path, name, address, marked):
    ask = "Can you send me the notes?"
    [item] = items([soft(name, address, marked, "Hello", ask)])
    shown = brief(tmp_path, item, ask, judged=True)
    day = proactive_tools.render_day_plan(shown, now=NOW, tz="UTC")
    week = proactive_tools.render_range_plan(shown, now=NOW, tz="UTC", start=NOW, end=NOW + 7 * 86400, label="this week")
    for plan in (day, week):
        waiting = plan.split(model_only._PLAN_WAITING_HEAD)[1].splitlines()[1]
        assert waiting.startswith(f"- {name} (")
    assert "1 person waiting on a reply" in proactive_tools.brief_pointer(shown, now=NOW, day="today")
    answered = {**shown, "todos": [], "cards": [], "threads": [{**t, "replied": True} for t in shown["threads"]]}
    assert model_only._PLAN_WAITING_HEAD not in proactive_tools.render_day_plan(answered, now=NOW, tz="UTC")
