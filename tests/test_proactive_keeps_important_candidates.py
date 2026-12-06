"""Important mail and texts are never filtered out of the Brief's candidates.

A false positive costs a glance; a silently dropped real message breaks trust.
Mail is dropped as bulk only on a decisive sign or two independent ones; a
thread the user wrote in, or mail from someone they know, is never filtered by
its sender; automated mail and texts that need the user are read anyway; what
is still dropped or cut by a cap is counted and listable.

Invented people, addresses, numbers and messages only; nothing native, nothing live.
"""
import os
import tempfile
import time
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

_scratch = tempfile.TemporaryDirectory(prefix="harbor-keeps-important-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)
os.environ.setdefault("MOE_DIR", _scratch.name)

import pytest

from service.proactive import guard, handled, mail_known, sources, triage

TZ = "America/Los_Angeles"
NOW = datetime(2026, 11, 30, 10, 0, tzinfo=ZoneInfo(TZ)).timestamp()
ME = "river.example@example.org"
H = 3600.0
D = 86400.0
FOOTER = "\n\nYou're receiving this because you subscribed. Unsubscribe | Manage preferences"


@pytest.fixture(autouse=True)
def user_is_river(monkeypatch):
    import service.memory.identity as identity
    monkeypatch.setattr(identity, "user_name", lambda: "River Example")
    monkeypatch.setattr(identity, "user_emails", lambda: [ME])
    monkeypatch.setattr(triage, "user_names", lambda: ["River Example", "River"])
    monkeypatch.setattr(sources, "sent_rows", lambda: [])
    monkeypatch.setattr(sources, "cached_native_sent", lambda: [])
    monkeypatch.setattr(mail_known, "read_contact_addresses", lambda: set())


def mail(mid, sender, address, subject, body="", ago_h=3.0, **extra):
    return dict(ts=NOW - ago_h * H, account=ME, account_id="acct-1", sender=sender, sender_address=address,
                to=ME, cc="", subject=subject, message_id=mid, body=body, unread=True) | extra


def items(rows, **kw):
    counts = {}
    got = sources.mail_items(rows, mine={ME}, now=NOW, tz=TZ, linked=set(), own="me", counts=counts, **kw)
    return got, counts


def whos(rows, **kw):
    return [i["who"] for i in items(rows, **kw)[0]]


# --- 1. mail from people is not filtered by its sender's looks ---------------------------------

PEOPLE = [
    mail("<p1@x>", "Hannah Newsome", "hnewsome@gmail.example", "Draft", "Can you send me the draft tonight?"),
    mail("<p2@x>", "Jane Doe", "jane@apple.com", "Coffee", "Are you free for coffee Thursday?"),
    mail("<p3@x>", "Lee Park", "lee@amazon.com", "Hiking", "Want to hike Saturday?"),
    mail("<p4@x>", "Acme Help", "support@acme.example", "Your ticket", "Could you send your order number?"),
    mail("<p5@x>", "Rosa's Daycare", "info@rosasdaycare.example", "Pickup", "Can you pick Mia up by 4 today?"),
    mail("<p6@x>", "Landlord", "billing@landlord.example", "Rent", "Can you confirm the new rent amount?"),
    mail("<p7@x>", "Dana, Program Manager", "dana@nonprofit.example", "Grant", "Can you review the budget?"),
    mail("<p8@x>", "Pat (Housing)", "pat@univ.example.edu", "Room", "Can you confirm your move-in date?"),
    mail("<p9@x>", "Kim Lee", "kim.lee@city.example.gov", "Permit", "Can you send the site plan?"),
    mail("<p10@x>", "Kim Ortiz", "kim@mail.company.example", "Offsite", "Can you join the offsite on Friday?"),
    # The company in the name and in the domain is one fact, not two signs.
    mail("<p11@x>", "Jane (Apple)", "jane@apple.com", "Interview", "Can you do a call Tuesday at 2?"),
    mail("<p12@x>", "Sam at Zoom", "sam@zoom.us", "Renewal call", "Could you join a quick call this week?"),
    mail("<p13@x>", "Rosa's Daycare", "info@rosasdaycare.com", "Field trip", "Can you sign the permission slip?"),
]


@pytest.mark.parametrize("row", PEOPLE, ids=lambda r: r["sender"])
def test_a_person_is_never_dropped_by_a_name_brand_role_or_host(row):
    got, counts = items([row])
    assert [i["who"] for i in got] == [row["sender"]] and got[0]["person"] is True
    assert counts["me"]["filtered"] == 0


def test_signs_about_the_sender_count_once_and_need_an_independent_second():
    jane = mail("<i1@x>", "Jane (Apple)", "jane@apple.com", "Interview", "Can you do a call Tuesday?")
    assert {"sender_domain", "sender_name"} <= sources.bulk_signals(jane) and not sources.bulk_mail(jane)
    # A brand's sender with a list's unsubscribe footer: two independent kinds, dropped.
    promo = mail("<i2@x>", "Apple", "news@apple.com", "Meet the new lineup", "See what's new." + FOOTER)
    assert sources.bulk_mail(promo)
    got, counts = items([promo])
    assert got == [] and counts["me"]["filtered"] == 1


def test_name_rules_match_whole_words_and_a_brand_or_role_alone_is_only_a_hint():
    assert not guard.bulk_sender("Hannah Newsome", "hnewsome@gmail.example")
    assert guard.bulk_sender("Campus News", "editor@campus.example")
    assert guard.bulk_sender("", "noreply@shop.example")
    for name, address in (("Jane Doe", "jane@apple.com"), ("", "support@acme.example"),
                          ("Pat (Housing)", "pat@univ.example.edu"), ("", "kim@mail.company.example"),
                          ("Kim Lee", "kim.lee@city.example.gov")):
        assert not guard.bulk_sender(name, address), (name, address)
        assert guard.bulk_sender_hint(name, address), (name, address)


@pytest.mark.parametrize("extra", [dict(to="ana@example.org", cc=""),                  # a blind copy
                                   dict(to="team@family.example", cc=""),              # a family list
                                   dict(to="river@forwarding.example", cc="")])        # a forwarding address
def test_mail_not_addressed_to_a_known_address_is_kept(extra):
    row = mail("<b1@x>", "Sam Lee", "sam@example.org", "Saturday", "Can everyone bring a dish?", **extra)
    assert sources.bulk_signals(row) == {"not_addressed"}
    assert whos([row]) == ["Sam Lee"]


def test_a_reply_in_a_thread_the_user_started_is_never_sender_filtered():
    mine = mail("<t1@x>", "River Example", ME, "Order 1042 never arrived", "It has been two weeks.", 30,
                to="support@shop.example")
    agent = mail("<t2@x>", "Shop Support", "support@shop.example", "Re: Order 1042 never arrived",
                 "Sorry about that! Could you send the order number from your receipt?" + FOOTER, 2)
    assert sources.bulk_mail(agent)
    got, counts = items([mine, agent])
    assert [i["who"] for i in got] == ["Shop Support"] and got[0]["person"] is True and got[0]["user_wrote"]
    assert got[0]["replied"] is False and counts["me"]["filtered"] == 0


def test_mail_from_a_saved_contact_or_someone_the_user_wrote_to_is_never_sender_filtered(monkeypatch):
    aunt = mail("<k1@x>", "Aunt May", "aunt@example.org", "Family reunion", "Can you bring chairs?" + FOOTER,
                to="cousins@family.example")
    coach = mail("<k2@x>", "Club Team", "team@club.example", "Practice moved", "Can you drive Sunday?" + FOOTER)
    assert sources.bulk_mail(aunt) and sources.bulk_mail(coach)
    assert whos([aunt, coach]) == []
    monkeypatch.setattr(mail_known, "read_contact_addresses", lambda: {"aunt@example.org"})
    sent = [dict(ts=NOW - 5 * D, to="team@club.example", subject="Carpool", account=ME)]
    assert sorted(whos([aunt, coach], sent=sent)) == ["Aunt May", "Club Team"]


# --- 2. automated mail that needs the user is read anyway --------------------------------------

NOTICES = [
    mail("<n1@x>", "Bank Alerts", "alerts@e.bank.example", "Fraud alert: did you make this purchase?",
         "We noticed a charge of $412.00. Reply in the app." + FOOTER),
    mail("<n2@x>", "Air Example", "notifications@air.example", "Your flight AE 210 has been cancelled",
         "We have rebooked you on a later flight." + FOOTER),
    mail("<n3@x>", "MyChart", "noreply@mychart.example", "You have a new message in your patient portal",
         "Log in to read a message from your care team."),
    mail("<n4@x>", "Superior Court", "jury@court.example.gov", "Jury summons: response required",
         "You have been summoned for jury service." + FOOTER),
    mail("<n5@x>", "Oak Apartments", "leasing@e.oakapts.example", "Your lease renewal offer",
         "Your lease ends January 31. Please review the renewal terms." + FOOTER),
]


@pytest.mark.parametrize("row", NOTICES, ids=lambda r: r["subject"][:20])
def test_bulk_looking_notices_that_need_the_user_become_items(row):
    assert sources.bulk_mail(row)
    got, counts = items([row])
    assert len(got) == 1 and got[0]["person"] is False
    assert got[0].get("recall") == "notice" or got[0].get("critical")
    assert counts["me"]["filtered"] == 0


# --- 3. real junk is still dropped, and what was dropped stays listable ------------------------

JUNK = [
    mail("<j1@x>", "Campus Weekly", "noreply@news.campus.example", "This week on campus",
         "Ten things happening this week." + FOOTER, 4),
    mail("<j2@x>", "Shop", "deals@shop.example", "Flash sale: 40% off everything", "Shop now." + FOOTER, 5),
    mail("<j3@x>", "Daily Digest", "digest@list.example", "Your daily digest", "Read more." + FOOTER, 6),
]


def test_a_newsletter_and_a_promo_are_still_dropped_and_listed():
    got, counts = items(JUNK)
    assert got == []
    row = counts["me"]
    assert row["filtered"] == 3
    listed = row["filtered_rows"]
    assert [e["title"] for e in listed] == ["This week on campus", "Flash sale: 40% off everything",
                                            "Your daily digest"]
    assert all(set(e) == {"id", "source", "sender", "title", "ts"} and e["source"] == "mail" for e in listed)
    assert listed[0]["sender"] == "Campus Weekly"


def test_the_dropped_list_keeps_the_newest_fifty_and_never_a_secret():
    rows = [mail(f"<l{n}@x>", "Campus Weekly", "noreply@news.campus.example", f"Issue {n}", "News." + FOOTER,
                 1 + n * 0.1) for n in range(60)]
    rows.append(mail("<s1@x>", "Shop", "noreply@shop.example", "Your code is 492013", "Your code is 492013", 0.5))
    _, counts = items(rows)
    listed = counts["me"]["filtered_rows"]
    assert counts["me"]["filtered"] == 61 and len(listed) == sources.MAX_FILTERED_ROWS
    assert listed[0]["title"] == "Issue 0" and all("492013" not in e["title"] for e in listed)


# --- 4. a message with no subject is an item ----------------------------------------------------

def test_mail_with_no_subject_is_kept_per_message():
    rows = [mail("<ns1@x>", "Sam Lee", "sam@example.org", "", "Photos from Saturday attached!", 3),
            mail("<ns2@x>", "Ana Ruiz", "ana@example.org", "", "Running ten minutes late", 2)]
    got, counts = items(rows)
    assert sorted(i["who"] for i in got) == ["Ana Ruiz", "Sam Lee"]
    assert {i["title"] for i in got} == {"(no subject)"} and len({i["id"] for i in got}) == 2
    assert counts["me"]["mail"] == 2


# --- 5. caps count what they leave out, and fall on bulk/FYI first -----------------------------

def test_the_mail_cap_is_counted_and_keeps_a_person_over_a_notice(monkeypatch):
    monkeypatch.setattr(sources, "MAX_MAIL_THREADS", 2)
    rows = [mail(f"<c{n}@x>", "City Dental", "noreply@dental.example", f"Appointment confirmed for Dec {n + 1}",
                 ago_h=1 + n * 0.1) for n in range(3)]
    rows.append(mail("<cp@x>", "Ola Placeholder", "ola@example.org", "Still open", "Can you sign?", 40))
    got, counts = items(rows)
    assert "Ola Placeholder" in {i["who"] for i in got} and len(got) == 2
    assert counts["me"]["cut"] == {"mail": 2}


def test_the_text_cap_is_counted_and_keeps_the_person_over_automated_texts():
    records = [(NOW - H - n * 60, f"7226{n:02d}", f"7226{n:02d}: Your appointment is tomorrow at 3 PM. Reply C to "
                f"confirm", "") for n in range(sources.MAX_CONVERSATIONS + 1)]
    records.append((NOW - 2 * D, "Lee Placeholder", "Lee Placeholder: can you call me about the lease?", ""))
    counts = {}
    kept = sources.text_items(records, now=NOW, own="me", counts=counts, acknowledged={})
    assert len(kept) == sources.MAX_CONVERSATIONS
    assert "Lee Placeholder" in {i["who"] for i in kept}
    assert counts["me"]["cut"] == {"texts": 2}


def test_the_notes_and_undated_reminder_caps_are_counted(monkeypatch):
    from service.tools import notes_tools
    body = "\n".join(f"- [ ] task {n}" for n in range(sources.MAX_NOTE_TODOS + 5))
    snapshot = SimpleNamespace(origin="live", records=[{"reference": "note-1", "title": "Todo", "body": body}])
    monkeypatch.setattr(notes_tools, "raw_notes_snapshot", lambda *a, **k: snapshot)
    counts = {}
    assert len(sources.note_items(own="me", counts=counts)) == sources.MAX_NOTE_TODOS
    assert counts["me"]["cut"] == {"notes": 5}

    class Store:
        def upcoming(self, *_a, **_k):
            return []

        def hidden_commitment_ids(self, _now):
            return set()

        def undated_reminders(self):
            return [{"title": f"Call office {n}", "source_id": str(n)} for n in range(25)]

        def calendar_events_overlapping(self, *_a):
            return []
    counts = {}
    sched = sources.schedule(Store(), NOW, TZ, own="me", linked=set(), counts=counts)
    assert len(sched["reminders"]) == sources.MAX_UNDATED_REMINDERS
    assert counts["me"]["cut"] == {"reminders": 5}


def test_a_note_todo_keeps_its_id_when_lines_above_it_change(monkeypatch):
    # A done mark is kept by a to-do's id. Deleting or adding a line above must not hand
    # one to-do's id (and its done mark) to whatever line slides into its place.
    # The references here are held fixed to test the id alone: a real one
    # (notes_tools.raw_notes_snapshot) changes whenever the note does, see below.
    from service.tools import notes_tools

    def todos(*notes):
        records = [{"reference": ref, "title": "Todo", "body": body} for ref, body in notes]
        snapshot = SimpleNamespace(origin="live", records=records)
        monkeypatch.setattr(notes_tools, "raw_notes_snapshot", lambda *a, **k: snapshot)
        return [(i["title"], i["id"]) for i in sources.note_items(own="me")]

    before = dict(todos(("note-1", "- [ ] Buy milk\n- [ ] Call the plumber")))
    assert len(set(before.values())) == 2
    deleted = todos(("note-1", "- [ ] Call the plumber"))
    assert deleted == [("Call the plumber", before["Call the plumber"])]
    inserted = todos(("note-1", "Groceries\n- [ ] Pay the water bill\n- [ ] Buy milk\n- [ ] Call the plumber"))
    assert inserted[1:] == [("Buy milk", before["Buy milk"]), ("Call the plumber", before["Call the plumber"])]
    assert inserted[0][1] not in before.values()
    # The same words twice in one note, or in two notes, are still separate to-dos.
    twice = todos(("note-1", "- [ ] Water plants\nTODO: water plants"), ("note-2", "- [ ] Water plants"))
    assert len({ident for _t, ident in twice}) == 3


# Real references, as notes_tools.raw_notes_snapshot builds them from the app's carrier:
# a hash of the whole note plus its place in a newest-modified-first list. Editing any
# note changes them, so a mark carries over only while the notes have not changed.
_FS, _RS = "\x01", "\x02"


def _note(stamp, title, body):
    return _FS.join([str(stamp), title, "Notes", body])


def _real_note_items(monkeypatch, *notes):
    from service.tools import notes_tools
    monkeypatch.setattr(notes_tools, "_notes", _RS.join(notes) + _RS)
    monkeypatch.setattr(notes_tools, "_notes_origin", "live")
    monkeypatch.setattr(notes_tools, "_notes_at", time.time())
    monkeypatch.setattr(notes_tools, "_issued_snapshot", None)
    return sources.note_items(own="me")


def _titled(items, title):
    return next(i for i in items if i["title"] == title)


def _old_marks(store, item):
    # Marks as 0.1.10 left them: done, cleared and handled under the line-number id.
    from service.proactive.cycle import deterministic_todos, item_fingerprint
    todo = deterministic_todos({}, [{**item, "id": item["legacy_id"]}], NOW, TZ)[0]
    store.set_todo_done(todo, True, now=NOW)
    store.clear_item(todo["id"], item_fingerprint(item["title"], None), now=NOW)
    return todo


ERRANDS = _note(1000, "Errands", "Saturday\n- [ ] Return the ladder\n- [ ] Buy stamps")
GROCERIES = _note(900, "Groceries", "- [ ] Milk")


def test_an_old_line_number_mark_carries_over_while_the_notes_are_unchanged(tmp_path, monkeypatch):
    from service.proactive.prepare import todo_id
    from service.proactive.store import ProactiveStore
    store = ProactiveStore(tmp_path / "proactive")
    items = _real_note_items(monkeypatch, ERRANDS, GROCERIES)
    ladder = _titled(items, "Return the ladder")
    assert ladder["ref"]["reference"].startswith("notes-local:")
    old = _old_marks(store, ladder)
    # The update lands; Notes is read again, unchanged.
    items = _real_note_items(monkeypatch, ERRANDS, GROCERIES)
    assert store.adopt_note_marks(items) == 3
    new = todo_id(ladder["id"])
    assert store.is_done(new) and not store.is_done(old["id"])
    assert f"{ladder['id']}:{ladder['hash']}" in store.suppressed_fingerprints()
    assert new in store.cleared() and old["id"] not in store.cleared()
    assert store.adopt_note_marks(items) == 0          # once
    assert not store.is_done(todo_id(_titled(items, "Buy stamps")["id"]))


@pytest.mark.parametrize("after", [
    # Another note edited since: it sorts first, so every reference after it changes.
    (_note(2000, "Groceries", "- [ ] Milk\n- [ ] Eggs"), ERRANDS),
    # A line added above in the same note.
    (_note(1001, "Errands", "Saturday\n- [ ] Buy stamps\n- [ ] Return the ladder"), GROCERIES),
    # The list reordered with nothing in either note changed.
    (GROCERIES, ERRANDS),
], ids=["other-note-edited", "line-added-above", "reordered"])
def test_an_old_mark_after_a_notes_change_moves_nothing_and_hides_nothing(tmp_path, monkeypatch, after):
    # The known limit: a reference is not a stable note identity, so the finished to-do
    # shows again once. Never the other way: no mark lands on another to-do.
    from service.proactive.prepare import todo_id
    from service.proactive.store import ProactiveStore
    store = ProactiveStore(tmp_path / "proactive")
    _old_marks(store, _titled(_real_note_items(monkeypatch, ERRANDS, GROCERIES), "Return the ladder"))
    items = _real_note_items(monkeypatch, *after)
    assert store.adopt_note_marks(items) == 0
    for item in items:
        assert not store.is_done(todo_id(item["id"]))
        assert f"{item['id']}:{item['hash']}" not in store.suppressed_fingerprints()
        assert todo_id(item["id"]) not in store.cleared()


def test_a_repeated_note_todo_gets_no_old_id(monkeypatch):
    items = _real_note_items(monkeypatch, _note(1000, "Errands", "- [ ] Buy stamps\n- [ ] Buy stamps\n- [ ] Call Sam"))
    assert [("legacy_id" in i) for i in items] == [False, False, True]


def test_a_new_format_note_mark_is_left_as_it_is(tmp_path, monkeypatch):
    from service.proactive.cycle import deterministic_todos
    from service.proactive.prepare import todo_id
    from service.proactive.store import ProactiveStore
    store = ProactiveStore(tmp_path / "proactive")
    items = _real_note_items(monkeypatch, ERRANDS)
    todo = deterministic_todos({}, items, NOW, TZ)[0]
    store.set_todo_done(todo, True, now=NOW)
    before = store.decisions()
    assert store.adopt_note_marks(items) == 0
    assert store.decisions()["done"] == before["done"] and store.is_done(todo_id(items[0]["id"]))
    assert store.decisions()["suppressed"] == before["suppressed"]


def test_the_cycle_moves_old_note_marks_before_it_reads_them():
    import inspect

    from service.proactive import cycle
    source = inspect.getsource(cycle._cycle)
    collect = source.index("items = await asyncio.to_thread(collect")
    adopt = source.index("store.adopt_note_marks(")
    assert collect < adopt < source.index("store.triage_get(") and adopt < source.index("store.suppressed_fingerprints()")


# --- 6. texts from unknown senders --------------------------------------------------------------

KEPT_TEXTS = [
    ("72265", "Bank Fraud Alert: Did you use card ending 1234 for $50.00 at Store? Reply YES or NO. "
              "Reply STOP to end texts."),
    ("80001", "Your prescription is ready for pickup at Main St Pharmacy."),
    ("67283", "District alert: schools are closed today due to snow."),
    ("44321", "Delivery attempt failed: signature required. Reschedule in the app."),
    ("33445", "New sign-in to your account from a Mac. Was this you?"),
    ("90210", "Your flight AE 210 is delayed to 5:40 PM."),
]


@pytest.mark.parametrize("handle,text", KEPT_TEXTS, ids=[t[0] for t in KEPT_TEXTS])
def test_a_short_code_that_needs_the_user_is_kept_as_not_a_person(handle, text):
    kept = sources.text_items([(NOW - 60, handle, f"{handle}: {text}", "")], now=NOW, own="me", acknowledged={})
    assert len(kept) == 1 and kept[0]["person"] is False and kept[0]["automated"] is True
    assert kept[0]["important"]


def test_a_relative_on_an_apple_id_address_is_a_person():
    handle = "aunt.may@icloud.example"
    kept = sources.text_items([(NOW - 60, handle, f"{handle}: Hi it's Aunt May, can you call me tonight?", "")],
                              now=NOW, own="me", acknowledged={})
    assert len(kept) == 1 and kept[0]["person"] is True


def test_a_friend_on_a_new_number_who_sends_a_link_is_kept():
    kept = sources.text_items([(NOW - 60, "+15551230000", "+15551230000: look at this https://example.org/pic", "")],
                              now=NOW, own="me", acknowledged={})
    assert len(kept) == 1 and kept[0]["person"] is False


def test_a_long_text_from_a_new_number_is_kept():
    text = "Hi River, it's Jordan from the climbing gym. " * 8
    kept = sources.text_items([(NOW - 60, "+15551230001", f"+15551230001: {text}", "")],
                              now=NOW, own="me", acknowledged={})
    assert len(kept) == 1


@pytest.mark.parametrize("handle,text", [
    ("55123", "Flash sale! 40% off today only at Shop. Reply STOP to opt out"),
    ("22000", "123456 is your verification code. Don't share it."),
    ("+15551239999", "Your login code is 884213. It expires in 10 minutes."),
    ("36726", "Vote YES on Measure I by Nov. 3!"),
])
def test_a_promo_or_a_one_time_code_is_still_dropped_and_counted(handle, text):
    counts = {}
    kept = sources.text_items([(NOW - 60, handle, f"{handle}: {text}", "")], now=NOW, own="me", counts=counts,
                              acknowledged={})
    assert kept == [] and counts["me"]["filtered"] == 1


def test_a_dropped_promo_text_is_listed():
    counts = {}
    sources.text_items([(NOW - 60, "55123", "55123: Flash sale! 40% off today only. Reply STOP to opt out", "")],
                       now=NOW, own="me", counts=counts, acknowledged={})
    [entry] = counts["me"]["filtered_rows"]
    assert entry["source"] == "texts" and entry["sender"] == "55123" and entry["title"].startswith("Flash sale")


def test_a_code_text_is_never_listed():
    counts = {}
    sources.text_items([(NOW - 60, "22000", "22000: 123456 is your verification code.", "")],
                       now=NOW, own="me", counts=counts, acknowledged={})
    assert counts["me"]["filtered"] == 1 and counts["me"].get("filtered_rows", []) == []


# --- 7. windows: a long gap and an ask further back -----------------------------------------------

def test_the_look_back_reaches_the_last_cycle_after_a_gap_but_not_past_fourteen_days():
    assert sources.lookback(sources.TEXT_WINDOW_S, NOW, None) == sources.TEXT_WINDOW_S
    assert sources.lookback(sources.TEXT_WINDOW_S, NOW, NOW - 1 * D) == sources.TEXT_WINDOW_S
    assert sources.lookback(sources.TEXT_WINDOW_S, NOW, NOW - 5 * D) >= 5 * D
    assert sources.lookback(sources.MAIL_WINDOW_S, NOW, NOW - 40 * D) == sources.MAX_LOOKBACK_S


def test_a_text_from_the_first_day_of_a_gap_is_read_with_the_wider_window():
    records = [(NOW - 4.5 * D, "Mom", "Mom: can you call Grandpa for his birthday?", "")]
    assert sources.text_items(records, now=NOW, own="me", acknowledged={}) == []
    window = sources.lookback(sources.TEXT_WINDOW_S, NOW, NOW - 5 * D)
    kept = sources.text_items(records, now=NOW, own="me", acknowledged={}, window=window)
    assert [i["who"] for i in kept] == ["Mom"]


def test_an_ask_further_back_than_the_last_lines_is_kept_until_answered():
    records = [(NOW - 3 * H, "Sam", "Sam: can you bring the tent Saturday?", "")]
    records += [(NOW - 2 * H + n * 60, "Sam", f"Sam: lol {n}", "") for n in range(sources.MAX_TEXT_LINES + 1)]
    [item] = sources.text_items(records, now=NOW, own="me", acknowledged={})
    assert "can you bring the tent Saturday?" in item["lines"]
    assert len(item["lines"]) == sources.MAX_TEXT_LINES + 1
    answered = records[:1] + [(NOW - 2.5 * H, "Sam", "Me: yes!", "")] + records[1:]
    [item] = sources.text_items(answered, now=NOW, own="me", acknowledged={})
    assert "can you bring the tent Saturday?" not in item["lines"]


# --- 8. "replied" never hides a later message ---------------------------------------------------

def test_mail_that_arrived_after_the_users_reply_is_not_replied():
    rows = [mail("<o3@x>", "Sam Lee", "sam@example.org", "Re: Plans", "One more thing: can you bring cups?", 1),
            mail("<o1@x>", "Sam Lee", "sam@example.org", "Plans", "Dinner Friday?", 5),
            mail("<o2@x>", "River Example", ME, "Re: Plans", "Yes!", 3, to="sam@example.org")]
    [item] = items(rows)[0]
    assert item["replied"] is False and item["received_ts"] == NOW - 1 * H


def test_a_later_request_in_a_group_is_a_candidate_and_the_users_line_answers_only_what_came_before():
    group = 'Group "Camping"'
    records = [(NOW - 3 * H, group, "Ana: who is driving?", ""),
               (NOW - 2 * H, group, "Me: I can drive", ""),
               (NOW - 1 * H, group, "Sam: River can you bring the cooler?", "")]
    [item] = sources.text_items(records, now=NOW, own="me", acknowledged={})
    assert item["group"] is True and item["replied"] is False and item["person"] is True
    seen = {item["id"]: handled.seen_entry(item)}
    assert handled.answered_times(seen, texts={group: NOW - 2 * H}, sent=[]) == {}
    assert item["id"] in handled.answered_times(seen, texts={group: NOW - 30 * 60}, sent=[])


# --- 9. a tapback answers only what it reached --------------------------------------------------

def test_a_tapback_answers_the_message_it_acknowledged_and_not_a_later_one():
    guid = "iMessage;-;+15551110000"
    records = [(NOW - 2 * H, "Mom", "Mom: dinner at 6?", guid), (NOW - 1 * H, "Mom", "Mom: can you bring bread?", guid)]
    [item] = sources.text_items(records, now=NOW, own="me", acknowledged={guid: NOW - 1 * H + 0.001})
    assert item["replied"] is True
    [item] = sources.text_items(records, now=NOW, own="me", acknowledged={guid: NOW - 2 * H + 0.001})
    assert item["replied"] is False
    assert handled.latest_sent_texts(records, acknowledged={guid: NOW - 2 * H + 0.001})["Mom"] < NOW - 1 * H


# --- 10. a code word without a value is no secret ------------------------------------------------

def test_the_word_code_needs_a_value_with_a_digit():
    assert not guard.source_sensitive("the code is ready for review")
    assert not guard.source_sensitive("I pushed the code yesterday")
    assert guard.source_sensitive("your code is 492013")
    assert guard.source_sensitive("code: A1B2C3")
    assert guard.source_sensitive("password: hunter")
