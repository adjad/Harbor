"""Mail memory never filters out important mail (the owner's rule): a false positive
costs a glance, a silently dropped bill or deadline breaks trust. Every email here
is invented. Counter-examples (pure promotions, newsletters with no obligation) must
still be skipped or held."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from service.mail_memory import extract, importance, runner
from service.mail_memory import store as store_mod
from service.mail_memory.store import Store
from tests.test_mail_memory import NOW, TZ, _row, quiet, ticking  # noqa: F401 — fixtures

TODAY = date(2026, 10, 26)


def _raw(subject: str, body: str, *, sender: str = "Office <office@school.example>") -> bytes:
    return (f"From: {sender}\r\nTo: Sam <sam@example.com>\r\nSubject: {subject}\r\n"
            "Date: Mon, 26 Oct 2026 09:00:00 -0700\r\nMessage-ID: <k@x.example>\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n\r\n" + body.replace("\n", "\r\n")).encode()


def _inbox(subject: str, body: str) -> extract.Email:
    return extract.parse_raw(_raw(subject, body), 0, reminders=True, sent_by_user=False)


# --- 1. the prefilter ----------------------------------------------------------------

@pytest.mark.parametrize("row", [
    # A domain renewal Mail filed under Promotions.
    {"category": 3, "bulk": True, "subject": "Your domain quayside-example.net expires in 30 days"},
    # A membership expiry with no category, from a sender whose subject reads like a sale.
    {"category": 3, "bulk": True, "subject": "Membership renewal: save 10% when you renew by Dec 1"},
    {"category": 3, "bulk": True, "subject": "Invoice #2041 from Lumen Hosting"},
])
def test_a_promotion_with_an_obligation_is_read_last_not_dropped(row):
    assert extract.tier({"box": "inbox", **row}) == extract.LOW


def test_gmail_tabs_never_drop_an_obligation_and_forums_are_read_last():
    promos = frozenset({"<renew@club.example>", "<sale@shop.example>"})
    forums = frozenset({"<class@groups.example>", "<digest@groups.example>"})
    tier = lambda mid, subject: extract.tier(  # noqa: E731
        {"box": "inbox", "category": 0, "rfc_message_id": mid, "subject": subject}, promos, forums)
    assert tier("<renew@club.example>", "Your membership expires Nov 30") == extract.LOW
    assert tier("<sale@shop.example>", "New arrivals just dropped") is None              # still a sale
    # A class-cancelled notice or a permission-form deadline through a Google Group.
    assert tier("<class@groups.example>", "Thursday class cancelled") == extract.LOW
    assert tier("<digest@groups.example>", "Weekly digest") == extract.LOW            # read, last


def test_a_bulk_offer_letter_to_sign_is_read():
    # An applicant-tracking system's bulk mail: "offer" alone used to make it a promotion.
    row = {"box": "inbox", "bulk": True, "subject": "Your offer from Acme, please sign by Friday"}
    assert extract.tier(row) == 3


@pytest.mark.parametrize("row", [
    {"category": 3, "bulk": True, "subject": "40% off this weekend"},
    {"category": 3, "bulk": True, "subject": "Free shipping on your next order"},
    {"category": 3, "subject": "Your order shipped"},
    {"bulk": True, "subject": "Black Friday deals start now"},
    {"bulk": True, "subject": "Fall sale: 30% off"},
])
def test_pure_promotions_are_still_skipped(row):
    assert extract.tier({"box": "inbox", **row}) is None


def test_a_category_recorded_later_re_tiers_a_skipped_message(tmp_path):
    st = Store(tmp_path / "c.db")
    st.upsert_index([_row(1, subject="Club news", category=3, bulk=True)], extract.tier, now=1,
                    prefilter=extract.PREFILTER)
    assert st.message("<m1@x>")["state"] == "skipped"
    got = st.upsert_index([_row(1, subject="Club news", category=1, bulk=True)], extract.tier, now=2,
                          prefilter=extract.PREFILTER)
    row = st.message("<m1@x>")
    assert got["requeued"] == 1 and row["state"] == "pending" and row["tier"] == 3 and row["note"] == ""


def test_old_prefilter_skips_of_recent_mail_are_reconsidered_once(tmp_path):
    st = Store(tmp_path / "v.db")
    recent, old = NOW - 3 * 86400, NOW - 40 * 86400
    rows = [_row(1, ts=recent, bulk=True, subject="Your offer from Acme, please sign by Friday"),
            _row(2, ts=old, bulk=True, subject="Your offer from Initech, please sign by Friday"),
            _row(3, ts=recent, bulk=True, subject="Fall sale: 30% off")]
    st.upsert_index(rows, lambda r: None, now=1, prefilter=1)            # the old rules dropped all three
    assert {st.message(f"<m{i}@x>")["state"] for i in (1, 2, 3)} == {"skipped"}
    # Gmail's tabs unknown: nothing is looked at again yet.
    assert "requeued" not in st.upsert_index(rows, extract.tier, now=2, prefilter=2, reconsider_since=None)
    got = st.upsert_index(rows, extract.tier, now=3, prefilter=2, reconsider_since=NOW - 14 * 86400)
    assert got["requeued"] == 1
    assert st.message("<m1@x>")["state"] == "pending"                    # recent, and an obligation
    assert st.message("<m2@x>")["state"] == "skipped"                    # outside the window
    assert st.message("<m3@x>")["state"] == "skipped" and st.message("<m3@x>")["prefilter"] == 2
    # Once: the sale, looked at under version 2, is not looked at again.
    assert "requeued" not in st.upsert_index(rows, extract.tier, now=4, prefilter=2,
                                             reconsider_since=NOW - 14 * 86400)


def test_mail_gone_from_disk_is_never_reconsidered(tmp_path):
    st = Store(tmp_path / "g.db")
    st.upsert_index([_row(1, ts=NOW)], extract.tier, now=1, prefilter=1)
    st.finish("<m1@x>", "skipped", "not_on_disk")
    assert "requeued" not in st.upsert_index([_row(1, ts=NOW, category=0)], extract.tier, now=2, prefilter=2,
                                             reconsider_since=0)
    assert st.message("<m1@x>")["state"] == "skipped"


def test_the_prefilter_column_is_added_to_an_existing_file_without_losing_rows(tmp_path):
    path = tmp_path / "old.db"
    Store(path).upsert_index([_row(1, ts=NOW, subject="Your sale", bulk=True)], extract.tier, now=1)
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE messages DROP COLUMN prefilter")              # as an earlier build left it
    db.commit()
    db.close()
    st = Store(path)
    row = st.message("<m1@x>")
    assert row["prefilter"] == 0 and row["state"] == "skipped" and row["subject"] == "Your sale"


async def test_a_late_gmail_tab_list_keeps_a_renewal_pending(ticking, monkeypatch):
    st = ticking
    rows = [_row(1, ts=NOW, rfc="<sale@shop.example>", subject="New arrivals"),
            _row(2, ts=NOW, rfc="<renew@club.example>", subject="Your membership expires Nov 30")]
    st.upsert_index(rows, extract.tier, now=1, prefilter=extract.PREFILTER)      # tabs not known yet

    async def index(days):
        return rows, False

    async def tabs():
        return frozenset({"<sale@shop.example>", "<renew@club.example>"})
    monkeypatch.setattr(runner, "read_index", index)
    monkeypatch.setattr(runner, "_gmail_excluded", tabs)
    await runner.tick(now=NOW + 1)
    assert st.message("<sale@shop.example>")["state"] == "skipped"
    assert st.message("<renew@club.example>")["state"] == "pending"


async def test_the_index_is_read_hourly_on_power_and_six_hourly_on_battery(ticking, monkeypatch):
    st = ticking
    reads = []

    async def index(days):
        reads.append(1)
        return [], False
    monkeypatch.setattr(runner, "read_index", index)
    st.set_meta("last_index", str(NOW - 2 * 3600))
    monkeypatch.setattr(runner, "_power", lambda: (False, 80, False))
    monkeypatch.setattr(runner, "_probe", {})
    await runner.tick(now=NOW)
    assert reads == []                                                    # battery: six hours
    monkeypatch.setattr(runner, "_power", lambda: (True, 80, False))
    monkeypatch.setattr(runner, "_probe", {})
    await runner.tick(now=NOW)
    assert reads == [1]


# --- 2. the importance bar -------------------------------------------------------------

def _judge(what, evidence, *, subject="Hello", sender="no-reply@x.example", bulk=True, category=-1):
    return importance.judge({"what": what, "evidence": evidence, "date_phrase": "Dec 4"},
                            {"box": "inbox", "bulk": bulk, "category": category, "subject": subject,
                             "sender": sender})


@pytest.mark.parametrize("what,evidence,subject,category,want", [
    ("Send the closing documents", "documents due Dec 4", "Home sale closing", 2, (True, "deadline")),
    ("Send the closing documents", "documents due Dec 4", "Home sale closing", -1, (True, "low:bulk_deadline")),
    ("Sign the offer letter", "please sign by Friday", "Offer letter from Acme", -1,
     (True, "low:bulk_deadline")),
    ("Pay the invoice", "invoice of $84 due Dec 4", "Special offer inside", 2, (True, "money")),
    ("Renew the domain", "your domain expires Dec 4", "Save 20% on renewals", 3, (True, "account")),
    ("Permission slip", "return the permission slip by Dec 4", "Field trip deals", -1, (True, "appointment")),
    # A plain deadline in a newsletter: shown, last.
    ("Submit the form", "the form is due Dec 4", "PTA newsletter", -1, (True, "low:bulk_deadline")),
])
def test_obligations_win_over_promotional_words(what, evidence, subject, category, want):
    assert _judge(what, evidence, subject=subject, category=category) == want


@pytest.mark.parametrize("what,evidence,subject", [
    ("Use the discount", "$20 off, ends Dec 4", "Flash sale"),
    ("Shop the sale", "last day to save 40% is Dec 4", "Black Friday sale"),
    ("Claim it", "offer ends Dec 4", "Fall sale: 30% off"),
])
def test_pure_promotions_are_still_held(what, evidence, subject):
    assert _judge(what, evidence, subject=subject, category=2) == (False, "held:promotional")


def test_a_newsletter_with_no_obligation_is_still_held():
    assert _judge("Read the update", "new features ship Dec 4", subject="Product news", category=2) == (
        False, "held:no_signal")


def _item(what, due, why, important):
    return {"what": what, "date_phrase": "x", "due": due, "precision": "day", "evidence": "x",
            "important": important, "why": why}


def test_low_suggestions_come_last_and_held_ones_are_reachable(tmp_path):
    st = Store(tmp_path / "h.db")
    st.upsert_index([_row(1)], extract.tier, now=1)
    st.add_items("<m1@x>", [_item("Form", "2026-10-28", "low:bulk_deadline", True),
                            _item("Rent", "2026-11-01", "money", True),
                            _item("Webinar", "2026-10-29", "held:no_signal", False),
                            {**_item("Phish", "2026-10-29", "held:suspicious", False), "suspicious": True}],
                 "v1", now=NOW)
    shown = st.suggestions("2026-10-26", horizon="2026-11-25")
    assert [s["what"] for s in shown] == ["Rent", "Form"]
    assert [h["what"] for h in st.held("2026-10-26", horizon="2026-11-25")] == ["Webinar"]


def test_held_recent_counts_the_last_fourteen_days(tmp_path, monkeypatch):
    st = Store(tmp_path / "r.db")
    st.upsert_index([_row(1)], extract.tier, now=1)
    st.add_items("<m1@x>", [_item("New", "2026-11-02", "held:no_signal", False)], "v1", now=NOW)
    st.add_items("<m1@x>", [_item("Old", "2026-11-03", "held:no_signal", False)], "v1", now=NOW - 20 * 86400)
    st.add_items("<m1@x>", [{**_item("Phish", "2026-11-04", "held:suspicious", False), "suspicious": True}],
                 "v1", now=NOW)
    monkeypatch.setattr(store_mod.time, "time", lambda: NOW)
    assert st.stats()["held_recent"] == 1


# --- 3. the body cleaner ---------------------------------------------------------------

def test_a_forwarded_permission_slip_is_kept_and_labelled():
    email = _inbox("Fwd: field trip", "Can you handle this?\n\nBegin forwarded message:\n\nFrom: Office\n"
                   "Subject: Field trip\n\nPermission slip due Friday.")
    assert email.body.startswith("Can you handle this?")
    assert extract.FORWARDED_LABEL in email.body and "Permission slip due Friday." in email.body
    # Every other reader keeps the old cut.
    assert extract.parse_raw(_raw("Fwd: field trip", "Can you handle this?\n\nBegin forwarded message:\n\n"
                                  "Permission slip due Friday."), 0).body == "Can you handle this?"


def test_a_forward_in_the_users_own_sent_mail_is_still_cut():
    email = extract.parse_raw(_raw("Fwd: x", "Look at this.\n\nBegin forwarded message:\n\nI'll pay it Friday."),
                              0, reminders=True, sent_by_user=True)
    assert email.body == "Look at this."


def test_a_receiving_this_banner_at_the_top_does_not_blank_the_mail():
    body = "You are receiving this because you have an account with us.\nYour bill of $84 is due Dec 3."
    assert "Your bill of $84 is due Dec 3." in _inbox("Your bill", body).body
    assert extract.parse_raw(_raw("Your bill", body), 0).body == ""          # the old cut, kept for others


def test_a_footer_at_the_bottom_is_still_cut():
    body = ("Your water bill of $42.10 is due Nov 20. Pay online or by phone, whichever is easier for you.\n"
            "Thanks for being a customer.\n\nUnsubscribe | Manage preferences")
    assert "Unsubscribe" not in _inbox("Water bill", body).body


def test_text_after_an_interleaved_quote_is_kept():
    email = _inbox("Re: Monday", "Hi,\n> Monday works?\nYes. Also rent is due Dec 1")
    assert "rent is due Dec 1" in email.body


def test_a_run_of_quoted_lines_is_dropped_but_the_reply_below_it_kept():
    email = _inbox("Re: plans", "Sounds good.\n> old line one about March 3\n>\n> old line two\n"
                   "New: the deposit is due Dec 5.")
    assert "March 3" not in email.body and "the deposit is due Dec 5." in email.body


def test_an_attribution_line_still_ends_the_reply():
    email = _inbox("Re: lease", "Your lease ends on August 31, 2027. Notice by July 2, 2027.\n\n"
                   "On Tue, May 19, 2026 at 9:00 AM Sam wrote:\n> old quoted text about March 3")
    assert "July 2, 2027" in email.body and "March 3" not in email.body


def test_a_short_cleaned_inbox_body_falls_back_to_the_whole_text():
    email = _inbox("Re: rent", "Ok!\n\nOn Mon, Oct 26, 2026 Dana wrote:\n> Rent is due Dec 1, can you pay?")
    assert len(email.body) >= extract.MIN_BODY and "Rent is due Dec 1" in email.body


# --- 4. failures, order, overdue --------------------------------------------------------

def test_failed_mail_is_retried_with_backoff_and_counted(tmp_path):
    st = Store(tmp_path / "f.db")
    st.upsert_index([_row(1, ts=NOW)], extract.tier, now=1)
    now = NOW
    st.fail("<m1@x>", "bad_json", now)
    now += store_mod.RETRY_S
    st.fail("<m1@x>", "bad_json", now)
    assert st.message("<m1@x>")["state"] == "failed" and st.stats()["unchecked"] == 1
    assert st.next_pending(now + 3600) is None
    for wait in (1, 2, 4):                                          # a day, two, four
        assert st.next_pending(now + wait * 86400 - 60) is None
        now += wait * 86400
        assert st.next_pending(now)["key"] == "<m1@x>"
        st.fail("<m1@x>", "bad_json", now)
    assert st.message("<m1@x>")["attempts"] == store_mod.MAX_TRIES
    assert st.next_pending(now + 365 * 86400) is None              # the bound: given up on
    st2 = Store(tmp_path / "f2.db")
    st2.upsert_index([_row(1, ts=NOW)], extract.tier, now=1)
    st2.fail("<m1@x>", "x", NOW)
    st2.fail("<m1@x>", "x", NOW + store_mod.RETRY_S)
    st2.finish("<m1@x>", "done")                                    # a retry that worked
    assert st2.stats()["unchecked"] == 0


def test_todays_mail_is_read_before_older_primary_mail(tmp_path):
    st = Store(tmp_path / "o.db")
    st.upsert_index([_row(1, ts=NOW - 20 * 86400, category=0),            # an old person-to-person email
                     _row(2, ts=NOW - 3600, category=2, bulk=True),       # today's bill, Updates
                     _row(3, ts=NOW - 30 * 86400, box="sent")], extract.tier, now=1)
    order = []
    while (row := st.next_pending(NOW)) is not None:
        order.append(row["rowid"])
        st.finish(row["key"], "done")
    assert order == [2, 3, 1]


def test_an_overdue_bill_is_kept_for_thirty_days_and_marked(tmp_path):
    email = _inbox("Your bill", "Your electric bill of $84 was due October 10, 2026. Please pay it now.")
    items = [{"what": "Pay the electric bill", "date_phrase": "October 10, 2026",
              "evidence": "Your electric bill of $84 was due October 10, 2026"},
             {"what": "Join the webinar", "date_phrase": "October 10, 2026", "evidence": "Please pay it now"}]
    kept, dropped = extract.validate(items, email, tz=TZ, today=TODAY, month_first=True)
    assert [k["what"] for k in kept] == ["Pay the electric bill"]
    assert kept[0]["due"] == "2026-10-10"
    st = Store(tmp_path / "d.db")
    st.upsert_index([_row(1)], extract.tier, now=1)
    st.add_items("<m1@x>", [{**kept[0], "important": True, "why": "money"},
                            _item("Webinar", "2026-10-10", "deadline", True),
                            _item("Ancient bill", "2026-09-01", "money", True)], "v1")
    assert st.expire(TODAY.isoformat()) == 2
    shown = st.suggestions(TODAY.isoformat(), horizon="2026-11-25")
    assert [s["what"] for s in shown] == ["Pay the electric bill"]
    from service.mail_memory import api
    assert api._view(shown[0], TODAY)["overdue"] is True


def test_a_plain_item_a_week_past_is_still_dropped():
    email = _inbox("Lunch", "Lunch was on October 10, 2026 at the usual place, thanks for coming.")
    kept, dropped = extract.validate([{"what": "Lunch", "date_phrase": "October 10, 2026",
                                       "evidence": "Lunch was on October 10, 2026 at the usual place"}],
                                     email, tz=TZ, today=TODAY, month_first=True)
    assert kept == [] and dropped == {"past": 1}


async def test_a_forwarded_deadline_reaches_the_model_and_the_brief(ticking, monkeypatch):
    st = ticking
    st.set_meta("last_index", str(NOW + 86400))
    st.upsert_index([_row(5, mid="<k@x.example>", ts=NOW)], extract.tier, now=1)
    raw = _raw("Fwd: field trip", "Can you handle this?\n\nBegin forwarded message:\n\nFrom: Office\n\n"
               "The permission slip is due November 6, 2026.", sender="Dana <dana@x.example>")

    async def body(rowid):
        return raw, ""
    seen = {}

    async def reply(msgs):
        seen["user"] = msgs[1]["content"]
        return ('{"items": [{"what": "Return the permission slip", "date_phrase": "November 6, 2026",'
                ' "evidence": "The permission slip is due November 6, 2026", "suspicious": false}]}')
    monkeypatch.setattr(runner, "read_body", body)
    monkeypatch.setattr(runner, "_reply", reply)
    monkeypatch.setattr(runner, "facts_enabled", lambda path=None: False)
    await runner.tick(now=NOW + 1)
    assert extract.FORWARDED_LABEL in seen["user"] and "permission slip is due" in seen["user"]
    shown = st.suggestions("2026-10-26", horizon="2026-11-25")
    assert [s["what"] for s in shown] == ["Return the permission slip"]
