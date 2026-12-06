"""Important email is never filtered out of what needs the person.

A false positive costs a glance; a silently dropped real email breaks trust.
Pinned here: the Brief's email selection sees beyond Mail's newest-bodies
snapshot (a Google-only account, the morning's mail by evening, an account
whose read failed); a stale Gmail snapshot does not hide newer Mail rows; one
unreadable Gmail message does not fail a sync; Mail's deeper history survives
a Gmail binding; people are not mistaken for machines or lists; critical life
mail (fraud checks, trip changes, a doctor's message, official and housing
notices) is kept; and "anything important?" picks its 20 after ranking.

Every account, person and message here is invented.
"""
from __future__ import annotations

import asyncio
import time

import pytest

from service import gmail_source as G
from service.assistant import daily_workspace as dw
from service.tools import email_tools as E

NOW = time.time()
FS, RS = E._RAW_FS, E._RAW_RS


def raw_record(ts, account, account_id, sender, subject, mid, body, unread=True):
    return FS.join([str(ts), "U" if unread else "R", account, account_id, sender, "me@work.example",
                    subject, mid, body, ""])


def header_line(ts, account, account_id, name, address, mid, subject, unread=True):
    return "\x01".join(["H2", str(int(ts)), "U" if unread else "R", account, account_id, name, address,
                        mid, subject, ""])


def snapshot(rows):
    return E.RawEmailSnapshot(generation=1, synced_at=NOW, rows=tuple(rows), accounts=("Work",),
                              failed_accounts=(), complete=True, decode_complete=True,
                              identity_complete=True, failure_reason="", raw_digest="synthetic")


def snap_row(ts, subject, mid, body, sender="Rosa Vintner <rosa@work.example>"):
    return {"ts": ts, "account": "Work", "account_id": "acct-work", "sender": sender, "to": "me@work.example",
            "subject": subject, "message_id": mid, "body": body, "unread": True}


@pytest.fixture
def caches(monkeypatch):
    def set_caches(raw="", headers=""):
        monkeypatch.setattr(E, "_raw_emails", raw)
        monkeypatch.setattr(E, "_headers", headers)
    set_caches()
    return set_caches


def subjects(pairs):
    return [row["subject"] for row, _ in pairs]


# --- 1 and 2: what the selection looks at -------------------------------------------------


def test_a_gmail_only_account_reaches_the_selection(caches):
    snap = snapshot([snap_row(NOW - 600, "Lunch?", "<w1@work.example>", "Can you make lunch Friday?")])
    caches(raw=raw_record(NOW - 900, "me@gmail.example", "me@gmail.example", "Theo Marsh <theo@friends.example>",
                          "Lease signing", "<g1@friends.example>", "Can you sign the lease by Thursday?"))
    picked = subjects(dw.important_email_rows(snap, now=NOW))
    assert "Lease signing" in picked and "Lunch?" in picked


def test_the_51st_message_of_the_day_is_still_selected_through_headers(caches):
    rows = [snap_row(NOW - 60 * i, f"Newsletter {i}", f"<n{i}@work.example>", "Weekly roundup.",
                     sender="Rosa Vintner <rosa@work.example>") for i in range(1, 51)]
    oldest = min(r["ts"] for r in rows)
    caches(headers=header_line(oldest - 6 * 3600, "Work", "acct-work", "Oak Apartments", "team@oakapts.example",
                               "<l1@oakapts.example>", "Water shut-off notice for Tuesday"))
    picked = dw.important_email_rows(snapshot(rows), now=NOW)
    landlord = [row for row, _ in picked if row["subject"] == "Water shut-off notice for Tuesday"]
    assert landlord and landlord[0]["_origin"] == "header"


def test_headers_never_duplicate_a_message_the_snapshot_has(caches):
    row = snap_row(NOW - 600, "Can you review this?", "<w1@work.example>", "Can you review the draft today?")
    caches(headers=header_line(NOW - 600, "Work", "acct-work", "Rosa Vintner", "rosa@work.example",
                               "w1@work.example", "Can you review this?"))
    rows = E.attention_mail_rows(snapshot([row]), now=NOW)
    assert [r["_origin"] for r in rows] == ["snapshot"]


def test_a_failed_account_or_missing_snapshot_does_not_zero_the_others(caches):
    # The snapshot is withheld (one account failed); the account that read fine
    # still left its bodies in the cache, and the other account its headers.
    caches(raw=raw_record(NOW - 900, "Work", "acct-work", "Rosa Vintner <rosa@work.example>",
                          "Budget", "<b1@work.example>", "Could you send the budget by noon?"),
           headers=header_line(NOW - 1200, "Home", "acct-home", "Dr. Lena Ortiz", "lena.ortiz@clinic.example",
                               "<c1@clinic.example>", "Test results are available"))
    picked = subjects(dw.important_email_rows(None, now=NOW))
    assert "Budget" in picked and "Test results are available" in picked


def test_an_account_whose_body_read_skipped_messages_counts_all_its_headers(caches, monkeypatch):
    rows = [snap_row(NOW - 600, "Lunch?", "<w1@work.example>", "Lunch Friday?"),
            snap_row(NOW - 7200, "Notes", "<w3@work.example>", "Notes attached.")]
    gap = header_line(NOW - 3600, "Work", "acct-work", "Rosa Vintner", "rosa@work.example",
                      "<w2@work.example>", "Urgent: sign by 5pm")
    caches(headers=gap)
    monkeypatch.setattr(E, "_raw_reference_scan", {})
    assert "Urgent: sign by 5pm" not in [r["subject"] for r in E.attention_mail_rows(snapshot(rows), now=NOW)]
    monkeypatch.setattr(E, "_raw_reference_scan", {"account_status": [
        {"id": "acct-work", "state": "skipped_messages", "complete": False, "read": 2, "skipped": 1}]})
    assert "Urgent: sign by 5pm" in [r["subject"] for r in E.attention_mail_rows(snapshot(rows), now=NOW)]


def test_a_mail_index_header_does_not_repeat_a_message_the_snapshot_has(caches, monkeypatch):
    # With Mail closed, headers come from Mail's own index and carry its numeric
    # message id, never the RFC Message-ID the snapshot row has. For an account
    # whose body read skipped messages, every header counted, so the same email
    # was listed twice: once from the snapshot, once from its header.
    rows = [snap_row(NOW - 600, "Budget review", "<w1@work.example>", "Can you review the budget today?"),
            snap_row(NOW - 7200, "Notes", "<w3@work.example>", "Notes attached.")]
    headers = "\n".join([
        # The snapshot's own two messages, under Mail's numeric ids.
        header_line(NOW - 600, "Work", "acct-work", "Rosa Vintner", "rosa@work.example",
                    "-4412345678901234567", "Budget review"),
        header_line(NOW - 7200, "Work", "acct-work", "Rosa Vintner", "rosa@work.example",
                    "2209876543210987654", "Re: Notes"),
        # A message the body read skipped, and one under the same subject a minute
        # later: both their own emails.
        header_line(NOW - 3600, "Work", "acct-work", "Rosa Vintner", "rosa@work.example",
                    "-1234567890123456789", "Urgent: sign by 5pm"),
        header_line(NOW - 540, "Work", "acct-work", "Rosa Vintner", "rosa@work.example",
                    "3456789012345678901", "Budget review"),
    ])
    caches(headers=headers)
    monkeypatch.setattr(E, "_raw_reference_scan", {"account_status": [
        {"id": "acct-work", "state": "skipped_messages", "complete": False, "read": 2, "skipped": 1}]})
    got = [(r["subject"], r["_origin"]) for r in E.attention_mail_rows(snapshot(rows), now=NOW)]
    assert got == [("Budget review", "header"), ("Budget review", "snapshot"),
                   ("Urgent: sign by 5pm", "header"), ("Notes", "snapshot")]
    # The Brief's selection sees the email once.
    caches(headers="\n".join(headers.split("\n")[:3]))
    picked = [row["subject"] for row, _ in dw.important_email_rows(snapshot(rows), now=NOW)]
    assert picked.count("Budget review") == 1, picked


def test_two_index_headers_of_one_message_are_one_row(caches, monkeypatch):
    line = header_line(NOW - 900, "Work", "acct-work", "Rosa Vintner", "rosa@work.example",
                       "-4412345678901234567", "Budget review")
    caches(headers=line + "\n" + line)
    monkeypatch.setattr(E, "_raw_reference_scan", {})
    rows = E.attention_mail_rows(None, now=NOW)
    assert [(r["subject"], r["_origin"]) for r in rows] == [("Budget review", "header")]


def test_rows_given_directly_are_read_as_given(caches):
    caches(headers=header_line(NOW - 60, "Home", "acct-home", "Theo Marsh", "theo@friends.example",
                               "<x@friends.example>", "Urgent: call me"))
    given = [snap_row(NOW - 600, "Can you call?", "<w1@work.example>", "Can you call me today?")]
    assert subjects(dw.important_email_rows(given, now=NOW)) == ["Can you call?"]


# --- 3: a stale Gmail snapshot, one bad metadata fetch ------------------------------------


def test_a_stale_gmail_snapshot_does_not_hide_newer_native_rows(monkeypatch):
    address = "me@gmail.example"
    old = header_line(NOW - 7200, address, address, "Theo Marsh", "theo@friends.example", "<o@x>", "Old")
    native = header_line(NOW - 60, "Google", "native-g", "Rosa Vintner", "rosa@work.example", "<n@x>", "New today")
    item = {"headers": old, "headers_at": NOW - 7200, "headers_verified": True, "headers_error": "HTTP 500",
            "mail_account_id": "native-g", "inferred_native_id": "", "auth_expired": False}
    monkeypatch.setattr(E, "_external_accounts", {address: item})
    monkeypatch.setattr(E, "_swift_headers", native)
    monkeypatch.setattr(E, "_native_headers_at", NOW - 30)
    monkeypatch.setattr(E, "_native_source", "mail_app")
    assert "New today" in E._compose_source(native, "headers")
    # A recent Google error, within the snapshot's own freshness window, still keeps it.
    item.update(headers_at=NOW - 120)
    assert "New today" not in E._compose_source(native, "headers")


def test_native_history_older_than_gmail_history_is_kept(monkeypatch):
    address = "me@gmail.example"
    gmail = "\n".join(header_line(NOW - 86400 * d, address, address, "Theo Marsh", "theo@friends.example",
                                  f"<g{d}@x>", f"Gmail {d}") for d in range(1, 4))
    native = "\n".join(header_line(NOW - 86400 * d, "Google", "native-g", "Theo Marsh", "theo@friends.example",
                                   f"<g{d}@x>", f"Mail {d}") for d in (2, 400, 800))
    item = {"history": gmail, "history_at": NOW - 60, "history_verified": True, "history_error": "",
            "mail_account_id": "native-g", "inferred_native_id": "", "auth_expired": False}
    monkeypatch.setattr(E, "_external_accounts", {address: item})
    composed = E._compose_source(native, "history")
    assert "Gmail 1" in composed and "Mail 400" in composed and "Mail 800" in composed
    assert "Mail 2" not in composed, "inside Gmail's span, Gmail's copy stands alone"


def _meta_payload(mid):
    return {"id": mid, "internalDate": str(int(NOW * 1000)), "labelIds": ["INBOX"],
            "payload": {"headers": [{"name": "From", "value": "Theo Marsh <theo@friends.example>"},
                                    {"name": "Subject", "value": f"Message {mid}"},
                                    {"name": "Message-ID", "value": f"<{mid}@friends.example>"}]}}


def _run_meta(monkeypatch, failing, error):
    monkeypatch.setattr(G, "_meta", G._Bounded(100))
    monkeypatch.setattr(G, "_current", lambda: ("me@gmail.example", {}, 0))

    async def fake_get(http, path, params=None):
        mid = path.rsplit("/", 1)[-1]
        if mid in failing:
            raise error
        return _meta_payload(mid)
    monkeypatch.setattr(G, "_get", fake_get)
    return asyncio.run(G._ensure_meta(None, ["a", "b", "c"]))


def test_one_bad_metadata_fetch_does_not_fail_the_sync(monkeypatch):
    failed = _run_meta(monkeypatch, {"b"}, G.GmailError("messages/b: HTTP 500"))
    assert failed == ["b"]
    assert ("me@gmail.example", "a") in G._meta and ("me@gmail.example", "c") in G._meta


def test_a_sign_in_error_still_fails_the_sync(monkeypatch):
    with pytest.raises(G.GmailError):
        _run_meta(monkeypatch, {"b"}, G.GmailError("Google sign-in expired; reconnect this account in Settings ▸ Privacy"))
    with pytest.raises(G.GmailError):
        _run_meta(monkeypatch, {"b"}, G.GmailError("messages/b: unauthorized"))


def test_every_fetch_failing_is_the_accounts_failure(monkeypatch):
    with pytest.raises(G.GmailError):
        _run_meta(monkeypatch, {"a", "b", "c"}, G.GmailError("messages/x: HTTP 503"))


# --- 4: people are not machines ------------------------------------------------------------


@pytest.mark.parametrize("sender", [
    "priya@apple.com", "Priya Shah <priya@apple.com>", "sam@zoom.us", "Sam <sam@zoom.us>",
    "info@smithplumbing.com", "Dana Alert <dana@friends.example>", "Hannah Newsome <hnewsome@gmail.com>",
    "Marie Alerte <marie@exemple.fr>", "Ravi Kumar <ravi@infosys.com>", "ravi@infosys.com",
    "support@acme.com", "billing@landlord.example", "j.doe@agency.gov", "kim@mail.company.com",
    "Dana, Program Manager", "Pat (Housing)", "Jo Billings <jo@billings.example>", "Alex Sales <alex@x.example>",
    "anna.li@mail.utoronto.ca", "Promod Rao <promod@x.example>",
])
def test_a_person_is_not_a_machine_sender(sender):
    assert not E.is_machine_sender(sender)


@pytest.mark.parametrize("sender", [
    "no-reply@accounts.google.com", "Google <no-reply@accounts.google.com>", "newsletter@substack.com",
    "Chase Alerts <alerts@chase.com>", "Netflix <info@mailer.netflix.com>", "GitHub <notifications@github.com>",
    "Weather Alerts <info@weather.example>", "Weather Alerts", "Canvas Notifications", "Glassdoor Jobs", "Phil @ ZipRecruiter",
])
def test_automated_senders_stay_machine(sender):
    assert E.is_machine_sender(sender)


@pytest.mark.parametrize("address,name", [
    ("anna.li@mail.utoronto.ca", "Anna Li"), ("hello@littlesprouts.com", ""), ("team@oakapts.com", ""),
    ("hello@littlesprouts.com", "Little Sprouts Daycare"), ("kim@mail.company.ca", "Kim Park"),
])
def test_people_and_small_businesses_are_not_broadcast(address, name):
    row = {"sender": f"{name} <{address}>" if name else address, "sender_address": address,
           "message_id": "<1@example.test>", "subject": "Pickup moved to 4pm", "body": "See you then."}
    assert not E.is_broadcast(row)


def test_bulk_mail_stays_broadcast():
    assert E.is_broadcast({"sender": "Deals", "sender_address": "deals@mail.store.example"})
    assert E.is_broadcast({"sender": "Store", "sender_address": "hello@store.example",
                           "body": "New arrivals.\n\nUnsubscribe"}), "a shared mailbox with a list footer"
    assert E.is_broadcast({"sender": "Store", "sender_address": "hello@store.example",
                           "message_id": "<abc@mail12.mcsv.net>"})
    assert E.is_broadcast({"sender": "Events", "sender_address": "events@store.example"})


def test_a_landlord_and_a_daycare_reach_the_person_not_news():
    for address in ("team@oakapts.com", "hello@littlesprouts.com", "info@smithplumbing.com"):
        row = {"sender": address, "sender_address": address, "subject": "Quick question", "unread": True}
        assert E.digest_category(row) == "attention", address
    promo = {"sender": "deals@store.example", "sender_address": "deals@store.example",
             "subject": "Quick question", "unread": True}
    assert E.digest_category(promo) != "attention"


# --- (b): critical life mail ---------------------------------------------------------------


@pytest.mark.parametrize("subject,kind", [
    ("Did you make this purchase?", "fraud_alert"),
    ("Unusual activity on your card ending 0000", "fraud_alert"),
    ("Your flight to Denver has been cancelled", "travel_change"),
    ("Gate change for UA 000", "travel_change"),
    ("Your trip has been changed", "travel_change"),
    ("New message from Dr. Ortiz", "patient_portal"),
    ("You have a new test result", "patient_portal"),
    ("Jury summons: respond by Friday", "legal_notice"),
    ("Your court date", "legal_notice"),
    ("Lease renewal for unit 4B", "housing_notice"),
    ("Water service shut-off scheduled", "housing_notice"),
    ("Final notice: account past due", "housing_notice"),
])
def test_critical_life_mail_is_kept(subject, kind):
    row = {"sender": "Service <alerts@service.example>", "sender_address": "alerts@service.example",
           "subject": subject}
    assert E.critical_account_mail(row) == kind
    assert E.critical_mail_title(row, kind)


@pytest.mark.parametrize("subject", [
    "Flight deals to Paris", "Don't miss out: unusual savings", "Trip ideas for the weekend",
    "Court-side seats: 20% off", "New results from your saved search: sale",
])
def test_look_alike_promotions_are_not_critical(subject):
    row = {"sender": "Store <deals@store.example>", "sender_address": "deals@store.example", "subject": subject}
    assert E.critical_account_mail(row) is None


# List mail whose subject borrows a notice's words ("Final notice", "past due", "jury duty",
# "reservation changed") is a promotion, a podcast or a subscription, not a notice.
BULK_PROMO_SUBJECTS = [
    "FINAL NOTICE: your reward points expire Sunday", "Your Acme Music Premium payment is past due",
    "Final notice: free shipping ends at midnight", "Final notice: deals end tonight",
    "Your reservation has been changed: new hours", "Episode 12: jury duty stories",
    "Episode 12: the summons that changed everything", "Jury duty: what our readers said",
    "Your trip ideas changed? Plan again", "Your subscription is past due",
    # A subscription's Premium tier: a name before it or a plan word after it.
    "YOUR ACME MUSIC PREMIUM PAYMENT IS PAST DUE", "Your Premium membership is past due",
    "Acme+ Premium: payment past due",
]
BULK_SENDERS = [
    {"sender": "Acme Outdoors <hello@acme-outdoors.example>", "sender_address": "hello@acme-outdoors.example",
     "list_unsubscribe": "<mailto:u@acme-outdoors.example>", "body": "Great gear this week.\n\nUnsubscribe"},
    {"sender": "Example Shop <store@email.exampleshop.example>", "sender_address": "store@email.exampleshop.example"},
    # Only the List-Unsubscribe header says it is list mail: the footer is not the last words.
    {"sender": "Acme Outdoors <hello@acme-outdoors.example>", "sender_address": "hello@acme-outdoors.example",
     "list_unsubscribe": "<mailto:u@acme-outdoors.example>", "body": "Great gear. To stop these emails click Unsubscribe."},
]


@pytest.mark.parametrize("sender", BULK_SENDERS, ids=["list-footer", "sending-host", "list-header"])
@pytest.mark.parametrize("subject", BULK_PROMO_SUBJECTS)
def test_bulk_mail_with_a_notice_word_and_a_promo_word_is_not_critical(subject, sender):
    assert E.critical_account_mail({**sender, "subject": subject}) is None


def test_the_promo_words_are_read_only_on_list_mail():
    # A notice from a mailbox that is not list mail keeps its words as they are.
    row = {"sender": "Oak Apartments <office@oakapts.example>", "sender_address": "office@oakapts.example",
           "subject": "Final notice: leasing office new hours"}
    assert not E.is_broadcast(row)
    assert E.critical_account_mail(row) == "housing_notice"
    assert E.critical_account_mail({**row, "list_unsubscribe": "<mailto:u@oakapts.example>"}) is None


# Real notices come from bulk-mail hosts too (an airline, a bank, a utility, a court's mailer),
# and some of them carry a loyalty or product word.
@pytest.mark.parametrize("subject,kind", [
    ("Past due notice", "housing_notice"), ("FINAL NOTICE", "housing_notice"),
    ("Final notice: disconnection scheduled", "housing_notice"), ("Final notice: account past due", "housing_notice"),
    ("Water service shut-off scheduled", "housing_notice"), ("Lease renewal for unit 4B", "housing_notice"),
    ("Your insurance premium is past due", "housing_notice"), ("Your rent is past due", "housing_notice"),
    ("Your flight to Denver has been cancelled", "travel_change"),
    ("Your flight EX 100 is delayed 3 hours", "travel_change"), ("Gate change for EX 100", "travel_change"),
    ("Your trip has been changed", "travel_change"), ("Your reservation has been rescheduled", "travel_change"),
    ("Your hotel reservation has been changed", "travel_change"),
    ("Jury summons: respond by Friday", "legal_notice"), ("Your court date", "legal_notice"),
    ("Jury duty summons for December", "legal_notice"),
    # A promo-looking word in the reader's own flight, train, bill, court date or rent notice.
    ("Your Premium Economy flight to Denver has been changed", "travel_change"),
    ("Your flight was cancelled and your points were refunded", "travel_change"),
    ("Rewards booking: your itinerary has changed", "travel_change"),
    ("Your train EX 12 is delayed 2 hours", "travel_change"),
    ("Your reservation was cancelled: points refunded", "travel_change"),
    ("Premium past due on your home policy", "housing_notice"),
    ("Your Rewards Visa payment is past due", "housing_notice"),
    ("Your Rewards card payment is past due", "housing_notice"),
    ("Your Rewards Mastercard payment is past due", "housing_notice"),
    ("Your points card balance is past due", "housing_notice"),
    ("Rewards account past due notice", "housing_notice"),
    ("Your Premium membership payment is past due on your account", "housing_notice"),
    ("Rent is past due: rewards members get a grace period", "housing_notice"),
    ("Court date moved: new hours for the clerk's office", "legal_notice"),
    # Premium is a subscription's tier only in a home or bill notice: a trip's Premium room or
    # booking is the reader's own.
    ("Your Premium room reservation has been changed", "travel_change"),
    ("Your Premium hotel booking was cancelled", "travel_change"),
    # An insurer's premium with no insurance or policy word: a bill, so it keeps its notice.
    ("Your premium payment is past due", "housing_notice"), ("Your Premium Payment Is Past Due", "housing_notice"),
    ("YOUR PREMIUM IS PAST DUE", "housing_notice"), ("Monthly Premium Past Due", "housing_notice"),
    ("Final Notice: Your Premium Is Past Due", "housing_notice"),
    ("Your Acme Insurance Premium is past due", "housing_notice"),
    # A notice to appear is a court's own document, whatever else the subject names.
    ("Notice to appear: podcast episode 4", "legal_notice"),
])
def test_bulk_mail_real_notices_stay_critical(subject, kind):
    for sender in ({"sender": "Example Notices <alerts@email.examplenotices.example>",
                    "sender_address": "alerts@email.examplenotices.example"},
                   {"sender": "Example Notices <alerts@examplenotices.example>",
                    "sender_address": "alerts@examplenotices.example",
                    "list_unsubscribe": "<mailto:u@examplenotices.example>"}):
        assert E.critical_account_mail({**sender, "subject": subject}) == kind, sender


# --- (c): "anything important?" picks after ranking ---------------------------------------


def test_recent_summary_chooses_after_ranking():
    rows = [{"ts": NOW - 60 * i, "account": "Work", "sender": "Daily Brew", "sender_address": "news@brew.example",
             "subject": f"Brew {i}", "unread": True} for i in range(1, 31)]
    rows.append({"ts": NOW - 60 * 40, "account": "Work", "sender": "Rosa Vintner",
                 "sender_address": "rosa@work.example", "subject": "Can we talk today?", "unread": True})
    chosen, passed = E._recent_by_importance(rows, 20)
    assert len(chosen) == 20 and passed == 11
    assert "Can we talk today?" in [r["subject"] for r in chosen]
    assert [r["ts"] for r in chosen] == sorted((r["ts"] for r in chosen), reverse=True)
    assert E._recent_by_importance(rows[:5], 20) == (sorted(rows[:5], key=lambda r: -r["ts"]), 0)
