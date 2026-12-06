"""The quiet, once-only notification for the few mail and texts that cannot wait
(service/proactive/urgent_notice.py) and its app side (OverlayModel.handleAssistantEvent).

Synthetic items and a temporary store only; nothing native, no model, no hub.
"""
import asyncio
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_scratch = tempfile.TemporaryDirectory(prefix="harbor-urgent-notice-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)
os.environ.setdefault("MOE_DIR", _scratch.name)

import pytest

from service.proactive import cycle, stable, urgent_notice as U
from service.proactive.store import ProactiveStore
from service.tools.email_tools import critical_mail_title

ROOT = Path(__file__).resolve().parents[1]
TZ = "America/Los_Angeles"
NOW = datetime(2026, 11, 2, 10, 0, tzinfo=ZoneInfo(TZ)).timestamp()
ME = "owner@example.test"


def critical(n=1, kind="fraud_alert", ago=60.0, **extra):
    row = {"sender": "Example Bank <alerts@examplebank.test>", "sender_address": "alerts@examplebank.test",
           "subject": "Fraud alert on your card"}
    title = critical_mail_title(row, kind)
    return {"id": f"mail:critical{n}", "source": "mail", "account": ME, "raw_account": ME, "who": "Example Bank",
            "title": title, "text": f"Subject: {title}", "lines": [], "received_ts": NOW - ago, "replied": False,
            "ref": {"kind": "email", "message_id": f"<c{n}@x>", "to": "alerts@examplebank.test"},
            "unread": True, "person": False, "critical": True, "secret": False, "user_wrote": False,
            "hash": f"h{n}"} | extra


def notice(n=1, subject="Your flight UA 100 has been cancelled", line="We rebooked you on the next flight.",
           ago=60.0, **extra):
    return {"id": f"mail:notice{n}", "source": "mail", "account": ME, "raw_account": ME, "who": "Example Air",
            "title": subject, "text": f"Subject: {subject}\nFrom Example Air:\n{line}", "lines": [subject, line],
            "received_ts": NOW - ago, "replied": False,
            "ref": {"kind": "email", "message_id": f"<n{n}@x>", "to": "news@exampleair.test"},
            "unread": True, "person": False, "secret": False, "user_wrote": False, "recall": "notice",
            "hash": f"n{n}"} | extra


def text(n=1, line="Example Bank: Did you use your card at Store for $5? Reply YES or NO", ago=60.0, **extra):
    return {"id": f"messages:t{n}", "source": "messages", "account": "me", "raw_account": "", "who": "72000",
            "title": "72000", "text": f"Conversation: 72000\n72000: {line}", "lines": [line], "pending": [],
            "received_ts": NOW - ago, "replied": False, "group": False, "person": False, "automated": True,
            "important": "notice", "user_wrote": False, "hash": f"t{n}"} | extra


def person(n=1, ago=60.0):
    return {"id": f"messages:p{n}", "source": "messages", "account": "me", "who": "Sam", "title": "Sam",
            "text": "Sam: are you coming tonight?", "lines": ["are you coming tonight?"], "pending": [],
            "received_ts": NOW - ago, "replied": False, "group": False, "person": True, "hash": f"p{n}"}


OK = {"junk": False, "sensitive": False, "title": "", "summary": "", "asks_of_me": ""}


def s(item, result=None):
    return {"item": item, "result": dict(OK) if result is None else result}


# --- what qualifies ----------------------------------------------------------------------------------


def test_critical_alerts_of_the_named_classes_qualify_in_their_fixed_words():
    for kind in ("fraud_alert", "new_sign_in", "security_alert", "travel_change", "legal_notice", "housing_notice",
                 "exposed_secret", "account_locked"):
        item = critical(kind=kind)
        assert U.qualifies(item, OK) == item["title"], kind
        assert item["title"].startswith("Example Bank ") and item["title"].endswith("— review")
    # A repository's vulnerability alert, a failed subscription payment, a patient-portal message: Brief only.
    for kind in ("security_advisory", "payment_failed", "patient_portal"):
        assert U.qualifies(critical(kind=kind), OK) is None, kind


def _bulk_mail(subject, sender="Acme Outdoors <hello@acme-outdoors.example>"):
    from service.proactive import sources
    address = sender.partition("<")[2].rstrip(">")
    row = {"sender": sender, "sender_address": address, "subject": subject, "ts": NOW - 600, "account": ME,
           "message_id": "<b1@acme-outdoors.example>", "list_unsubscribe": f"<mailto:u@{address.partition('@')[2]}>",
           "body": "Great gear this week.\n\nTo stop these emails click Unsubscribe.", "unread": True}
    return sources.mail_items([row], mine={ME}, now=NOW, tz=TZ, linked=set(), own=ME, on_device=True)


# List mail that borrows a notice's words: a store's "Final notice", a podcast's "jury duty",
# a music service's Premium "past due". It was a critical home, court or trip alert.
LIST_PROMOS = [
    "FINAL NOTICE: your reward points expire Sunday", "Your Acme Music Premium payment is past due",
    "Final notice: free shipping ends at midnight", "Final notice: deals end tonight",
    "Your reservation has been changed: new hours", "Episode 12: jury duty stories",
    "Episode 12: the summons that changed everything", "Jury duty: what our readers said",
    "Your trip ideas changed? Plan again", "Your subscription is past due",
    "YOUR ACME MUSIC PREMIUM PAYMENT IS PAST DUE", "Your Premium membership is past due",
]


@pytest.mark.parametrize("subject", LIST_PROMOS)
def test_list_mail_borrowing_a_notice_word_is_no_critical_alert(subject):
    assert not any(i.get("critical") for i in _bulk_mail(subject)), subject


# Several are still recalled as an organization's notice (sources.recall_reason):
# urgent_notice._notice_class reads the class from the subject again, and leaves out what
# email_tools.life_mail_promo calls a promotion, so none goes out as a court, trip or home notice.
@pytest.mark.parametrize("subject", LIST_PROMOS)
def test_list_mail_borrowing_a_notice_word_is_not_announced(subject):
    assert all(U.qualifies(i, OK) is None for i in _bulk_mail(subject)), subject


_TRIP = "Example Air reported a change to your trip — review"
_COURT = "Example Air sent a court or official notice — review"
_HOME = "Example Air sent a notice about your home, rent or a bill — review"
_CHARGED = "Example Air asked about unusual activity on your account — review"


@pytest.mark.parametrize("subject,line,words", [
    # A real notice keeps its notification.
    ("Your flight EX 100 has been cancelled", "We rebooked you on the next flight.", _TRIP),
    ("Your train to Springfield has been delayed", "New departure 9:40.", _TRIP),
    ("Your itinerary has changed", "See the new times.", _TRIP),
    ("Gate change for flight EX 22", "Now boarding at B12.", _TRIP),
    ("Your reservation has been changed", "Check-in is now Friday.", _TRIP),
    ("Your reservation has been cancelled: points refunded", "Your points are back.", _TRIP),
    ("Your Premium room reservation has been changed", "Check-in is now Friday.", _TRIP),
    ("Your Premium Economy flight has been changed", "New seat 4A.", _TRIP),
    ("Jury summons: respond by Friday", "Report on Monday.", _COURT),
    ("Your jury duty service date", "Report on Monday.", _COURT),
    ("Notice to appear: podcast episode 4", "Bring this notice.", _COURT),
    ("Court date scheduled for case 2026-001", "Hearing at 9.", _COURT),
    ("Subpoena for records", "Respond within 10 days.", _COURT),
    ("Weekly update", "Your jury summons is attached.", _COURT),
    ("Lease renewal for unit 4B", "Please sign by the 30th.", _HOME),
    ("Rent is past due", "Please pay.", _HOME),
    ("Your Rewards Visa payment is past due", "Please pay.", _HOME),
    ("Final notice: disconnection scheduled", "Please pay.", _HOME),
    ("Past due notice", "Please pay.", _HOME),
    ("FINAL NOTICE", "Please pay.", _HOME),
    ("Your premium payment is past due", "Please pay.", _HOME),
    ("Monthly Premium Past Due", "Please pay.", _HOME),
    ("Your home policy premium is past due", "Please pay.", _HOME),
    ("Water service shut-off notice", "Service stops Friday.", _HOME),
    ("Your account is past due", "Please pay.", _HOME),
    ("Fraud alert: did you make this purchase?", "Reply YES or NO.", _CHARGED),
    ("Your appointment is confirmed", "See you Tuesday.", None),
    # A promotion, a podcast or a subscription that borrows a notice's words does not.
    ("Final notice: deals end tonight", "Shop now.", None),
    ("Final notice: free shipping ends at midnight", "Shop now.", None),
    ("FINAL NOTICE: your reward points expire Sunday", "Shop now.", None),
    ("Episode 12: jury duty stories", "Listen now.", None),
    ("Episode 12: the summons that changed everything", "Listen now.", None),
    ("Jury duty: what our readers said", "Read more.", None),
    ("Podcast news", "Jury duty stories this week.", None),
    ("Your trip ideas changed? Plan again", "Plan now.", None),
    ("Your reservation has been changed: new hours", "See you soon.", None),
    ("Your subscription is past due", "Update your card.", None),
    ("Your Acme Music Premium payment is past due", "Update your card.", None),
    ("Your Premium membership is past due", "Update your card.", None),
])
def test_a_recalled_notice_is_announced_unless_its_subject_borrows_the_notice_words(subject, line, words):
    assert U.qualifies(notice(subject=subject, line=line), OK) == words, subject


@pytest.mark.parametrize("subject", LIST_PROMOS)
def test_recalled_list_mail_can_tell_a_borrowed_notice_word_from_a_notice(subject):
    # Recalled mail is always bulk or list mail: the class _notice_class reads from its
    # subject is one email_tools.life_mail_promo tells apart from a promotion.
    from service.tools.email_tools import _CRITICAL_LIFE_MAIL, life_mail_promo
    kind = next((k for k, pattern in _CRITICAL_LIFE_MAIL if pattern.search(subject)), None)
    assert kind in ("travel_change", "legal_notice", "housing_notice") and life_mail_promo(kind, subject), subject


@pytest.mark.parametrize("subject", ["Your flight EX 100 has been cancelled", "Jury summons: respond by Friday",
                                     "Your Rewards Visa payment is past due", "Lease renewal for unit 4B",
                                     "Your Premium room reservation has been changed",
                                     "Your premium payment is past due", "Notice to appear: podcast episode 4"])
def test_a_real_notice_is_no_borrowed_notice_word(subject):
    from service.tools.email_tools import _CRITICAL_LIFE_MAIL, life_mail_promo
    kind = next((k for k, pattern in _CRITICAL_LIFE_MAIL if pattern.search(subject)), None)
    assert kind and not life_mail_promo(kind, subject), subject


@pytest.mark.parametrize("subject,words", [
    ("Past due notice", "Example Power sent a notice about your home, rent or a bill — review"),
    ("FINAL NOTICE", "Example Power sent a notice about your home, rent or a bill — review"),
    ("Final notice: disconnection scheduled", "Example Power sent a notice about your home, rent or a bill — review"),
    # A bank's own card bill that names its rewards card.
    ("Your Rewards Visa payment is past due", "Example Power sent a notice about your home, rent or a bill — review"),
    ("Your flight EX 100 has been cancelled", "Example Power reported a change to your trip — review"),
    # A trip's Premium room is the reader's own booking; an insurer's premium is a bill; a
    # notice to appear is a court's own document.
    ("Your Premium room reservation has been changed", "Example Power reported a change to your trip — review"),
    ("Your premium payment is past due", "Example Power sent a notice about your home, rent or a bill — review"),
    ("Notice to appear: podcast episode 4", "Example Power sent a court or official notice — review"),
])
def test_a_real_notice_from_list_mail_is_still_announced(subject, words):
    items = _bulk_mail(subject, sender="Example Power <alerts@email.examplepower.example>")
    assert [U.qualifies(i, OK) for i in items if i.get("critical")] == [words], subject


def test_a_critical_alert_is_announced_only_in_its_fixed_sentence_even_when_its_source_held_a_secret():
    item = critical(kind="exposed_secret", secret=True)
    words = U.qualifies(item, OK)
    assert words == item["title"] and "ghp_" not in words


def test_recalled_notices_qualify_only_for_the_urgent_classes_and_in_code_built_words():
    words = U.qualifies(notice(), OK)
    assert words == "Example Air reported a change to your trip — review"
    assert "UA 100" not in words and "rebooked" not in words
    assert U.qualifies(notice(subject="Your jury summons", line="Report on Monday."), OK) \
        == "Example Air sent a court or official notice — review"
    assert U.qualifies(notice(subject="Rent is past due", line="Please pay."), OK) is not None
    # An appointment, a bill, an application: the Brief shows them, no notification.
    assert U.qualifies(notice(subject="Your appointment is confirmed", line="See you Tuesday."), OK) is None
    assert U.qualifies(notice(subject="Your application was received", line="We will be in touch."), OK) is None
    # School mail, a course roll-up, a doc comment: not this rule.
    assert U.qualifies(notice(recall="school"), OK) is None
    assert U.qualifies(notice(digest=True), OK) is None


def test_automated_texts_qualify_only_for_a_charge_check_or_a_yes_no_reply():
    assert U.qualifies(text(), OK) == "72000 asked about a charge on your account — review"
    assert U.qualifies(text(line="Example Pharmacy: Reply Y to confirm pickup or N to cancel"), OK) \
        == "72000 asked for a YES or NO reply — review"
    assert U.qualifies(text(line="Example Pharmacy: your prescription is ready for pickup"), OK) is None
    # Only rescued automated texts.
    assert U.qualifies(text(automated=False), OK) is None
    assert U.qualifies(text(important=None), OK) is None
    # Never a one-time code.
    assert U.qualifies(text(line="Example Bank: your verification code is 482913. Did you make this login?"),
                       OK) is None


def test_nothing_else_qualifies():
    assert U.qualifies(person(), OK) is None, "an ordinary person waiting on a reply"
    assert U.qualifies(notice(recall=None, person=True), OK) is None
    newsletter = notice(recall=None, subject="Weekly travel deals: flights cancelled? We have you covered")
    assert U.qualifies(newsletter, OK) is None, "a newsletter"
    assert U.qualifies(critical(), {**OK, "junk": True}) is None, "anything triage marked junk"
    assert U.qualifies(notice(), {**OK, "sensitive": True}) is None
    assert U.qualifies(critical(replied=True), OK) is None, "already answered"
    assert U.qualifies(text(group=True), OK) is None
    assert U.qualifies({"source": "notes", "id": "notes:1", "title": "fraud alert"}, OK) is None
    assert U.qualifies({"source": "reminders", "id": "r", "title": "pay rent", "critical": True}, OK) is None


def test_a_withheld_item_is_never_announced():
    assert U.qualifies(notice(secret=True), OK) is None
    withheld = text(line="Example Bank: Did you use your card? Reply YES or NO")
    withheld["text"] = "Conversation: 72000\n72000: Authentication details omitted."
    withheld.pop("secret", None)
    assert U.qualifies(withheld, OK) is None


# --- limits ------------------------------------------------------------------------------------------


class Pub:
    def __init__(self, fail=False):
        self.events, self.fail = [], fail

    def __call__(self, event, key):
        if self.fail:
            raise RuntimeError("hub down")
        self.events.append((event, key))


@pytest.fixture
def store(tmp_path):
    return ProactiveStore(tmp_path / "proactive")


def run(store, survivors, *, at, quiet=False, on=True, pub=None, previous=None):
    pub = pub if pub is not None else Pub()
    out = U.step(survivors, now=at, previous_as_of=at - 120 if previous is None else previous, store=store,
                 quiet=lambda: quiet, switched_on=lambda: on, publish=pub)
    return out, pub


def baseline(store, at=NOW - 300):
    run(store, [], at=at)


def test_the_first_run_does_not_fire_for_the_backlog(store):
    out, pub = run(store, [s(critical())], at=NOW)
    assert out == [] and pub.events == []
    # Still nothing for it on the next cycle: it was there before.
    out, pub = run(store, [s(critical())], at=NOW + 120)
    assert out == []


def test_after_a_long_gap_only_the_backlog_is_recorded(store):
    baseline(store, at=NOW - 8 * 3600)
    out, _ = run(store, [s(critical(ago=3600))], at=NOW, previous=NOW - 8 * 3600)
    assert out == []
    out, _ = run(store, [s(critical(ago=3600)), s(critical(2, ago=30))], at=NOW + 120)
    assert out == [critical(2)["title"]], "something new after the gap still goes out"


def test_a_new_item_is_announced_once_and_never_again_after_a_restart(store):
    baseline(store)
    out, pub = run(store, [s(critical())], at=NOW)
    assert out == [critical()["title"]]
    event, key = pub.events[0]
    assert event["type"] == "urgent_notice" and event["body"] == critical()["title"]
    assert event["notice"] and key == "urgent:" + event["notice"]
    assert set(event) == {"type", "notice", "body", "received_ts"}, "no message words, no ids beyond the hash"
    assert stable.ask_key(critical()) not in json.dumps(event)
    # A restart: a fresh store object and module state reading the same files.
    again = ProactiveStore(store.base)
    out, pub = run(again, [s(critical())], at=NOW + 3600)
    assert out == [] and pub.events == []
    saved = (store.base / U.FILE)
    assert oct(saved.stat().st_mode & 0o777) == "0o600"


def test_a_new_message_in_the_same_thread_is_a_new_item(store):
    baseline(store)
    run(store, [s(critical())], at=NOW)
    newer = critical(ago=10)
    newer["received_ts"] = NOW + 3000
    out, _ = run(store, [s(newer)], at=NOW + 3600)
    assert out == [newer["title"]]


def test_quiet_hours_hold_then_deliver_while_still_relevant(store):
    baseline(store)
    out, pub = run(store, [s(critical())], at=NOW, quiet=True)
    assert out == [] and pub.events == []
    out, _ = run(store, [s(critical())], at=NOW + 4 * 3600, quiet=True)
    assert out == []
    # Quiet hours end eight hours later (a held one outlasts FRESH_S): it goes out now.
    out, _ = run(store, [s(critical())], at=NOW + 8 * 3600)
    assert out == [critical()["title"]]


def test_a_held_item_the_person_answered_or_cleared_is_dropped(store):
    baseline(store)
    run(store, [s(critical()), s(critical(2))], at=NOW, quiet=True)
    store.clear_item("thread:" + critical(2)["id"], "fp", NOW + 60, ask=stable.ask_key(critical(2)))
    out, _ = run(store, [s(critical(replied=True)), s(critical(2))], at=NOW + 3600)
    assert out == []
    # And it doesn't come back once the person's reply is no longer the latest.
    out, _ = run(store, [s(critical()), s(critical(2))], at=NOW + 7200)
    assert out == []


def test_a_dismissed_card_is_not_announced(store):
    baseline(store)
    item = critical()
    store.dismiss_card({"id": "card1", "fingerprints": [f"{item['id']}:{item['hash']}"],
                        "asks": [stable.ask_key(item)], "sources": [{"ref": item["id"]}]}, now=NOW - 30)
    out, _ = run(store, [s(item)], at=NOW)
    assert out == []


def test_at_most_three_a_day_and_ten_minutes_apart(store):
    baseline(store)
    items = [critical(n, ago=60 - n) for n in range(1, 6)]
    sent = []
    at = NOW
    out, _ = run(store, [s(i) for i in items], at=at)
    sent += out
    assert len(out) == 1, "one now, the next waits out the gap"
    out, _ = run(store, [s(i) for i in items], at=at + 300)
    assert out == [], "five minutes later: still inside the gap"
    for step in (601, 1202, 1803, 2404):
        out, _ = run(store, [s(i) for i in items], at=at + step)
        sent += out
    assert len(sent) == 3
    data = json.loads((store.base / U.FILE).read_text())
    assert len(data["sent"]) == 3 and len(data["settled"]) >= 2 and data["held"] == {}
    # Past the cap the rest are dropped, not saved for tomorrow.
    out, _ = run(store, [s(i) for i in items], at=at + 2 * 86400)
    assert out == []


def test_switched_off_with_mail_suggestions_sends_nothing_and_never_later(store):
    baseline(store)
    out, pub = run(store, [s(critical())], at=NOW, on=False)
    assert out == [] and pub.events == []
    out, _ = run(store, [s(critical())], at=NOW + 600, on=True)
    assert out == []


def test_a_failed_publish_is_tried_again(store):
    baseline(store)
    out, _ = run(store, [s(critical())], at=NOW, pub=Pub(fail=True))
    assert out == []
    out, _ = run(store, [s(critical())], at=NOW + 120)
    assert out == [critical()["title"]]


def test_an_unreadable_state_file_changes_nothing(store, monkeypatch):
    baseline(store)
    path = store.base / U.FILE
    before = path.read_text()
    monkeypatch.setattr(U, "_load", lambda p: None)
    out, pub = run(store, [s(critical())], at=NOW)
    assert out == [] and pub.events == [] and path.read_text() == before


# --- the cycle hook ---------------------------------------------------------------------------------


class Model:
    async def __call__(self, system, material, abort, tokens):
        return json.dumps({"summary": "", "items": []})


def test_the_cycle_announces_a_new_critical_alert_once(store, monkeypatch):
    found = []
    monkeypatch.setattr(U, "_publish", lambda event, key: found.append(event))
    monkeypatch.setattr(U, "_quiet", lambda: False)
    monkeypatch.setattr(U, "_switched_on", lambda: True)
    current: list = []
    monkeypatch.setattr(cycle.sources, "collect", lambda n, z, counts=None: [dict(i) for i in current])

    async def no_sent(now):
        return []
    monkeypatch.setattr(cycle.sources, "all_sent_rows", no_sent)

    def go(at):
        cycle._status.update(state="idle", progress={"done": 0, "total": 0}, error="")
        return asyncio.run(cycle.run_cycle(
            now=at, tz=TZ, force=True, reply_fn=Model(), abort=lambda: False,
            schedule_fn=lambda n, z: {"calendar": [], "reminders": []}, store=store, resolve=lambda i: None,
            linked=set(), own=ME, allowed=set(), freeze=lambda ref: None))

    assert go(NOW - 300)["status"] == "done"
    current.append(critical())
    assert go(NOW)["status"] == "done"
    assert [e["body"] for e in found] == [critical()["title"]]
    assert go(NOW + 600)["status"] == "done"
    assert len(found) == 1


def test_an_injected_collect_announces_nothing():
    src = (ROOT / "service/proactive/cycle.py").read_text()
    hook = src[src.index("if collect is None:\n        # The few items"):]
    assert "urgent_notice.after_cycle(survivors" in hook[:600]
    assert src.index("store.save_state(\n        as_of=now") < src.index("urgent_notice.after_cycle(")


# --- the app -----------------------------------------------------------------------------------------


def test_the_app_posts_the_notice_through_the_existing_helper_and_ignores_unknown_kinds():
    model = (ROOT / "app/Sources/HarborApp/OverlayModel.swift").read_text()
    start = model.index("private func handleAssistantEvent(_ ev: HarborClient.Event) async -> Bool {")
    handler = model[start:model.index("// --- behavior nudges", start)]
    assert "func post(title: String, body: String) async {" in handler
    case = handler[handler.index('case "urgent_notice":'):]
    case = case[:case.index("case \"create_apple_reminder\":")]
    assert 'guard !body.isEmpty, !ev.str("notice").isEmpty else { return false }' in case
    assert 'await post(title: "Needs your attention", body: body)' in case
    # An older app with no such case falls to default and posts nothing.
    assert "default:\n            return false" in handler
