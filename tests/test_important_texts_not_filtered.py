"""Important texts are never filtered out of the Brief, Ask's digest or the
daily workspace. A false positive costs a glance; a silently dropped real
message breaks trust. Invented messages only: no native reader, model or network.
"""
from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from service.tools import imessage_tools as M


NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    from service.memory import identity
    from service.assistant import sync_status
    from service.publication_authority import Authority
    monkeypatch.setattr(identity, "user_name", lambda: "Hollis Marlow")
    for name, value in (("_contacts", {}), ("_lines", ""), ("_sync_completed", True), ("_available", True),
                        ("_reason_memo", (None, {})), ("_records_memo", None), ("_unavailable_reason", ""),
                        ("_unavailable_kind", ""), ("_stale_since", 0.0), ("_stale_reason", ""),
                        ("_snapshot_generation", 1), ("_snapshot_captured_at", NOW),
                        ("_issued_snapshot", None), ("_publication_expires_monotonic", 0.0)):
        monkeypatch.setattr(M, name, value)
    monkeypatch.setattr(M, "_publication_authority", Authority("native-messages"))
    monkeypatch.setattr(M.cache_store, "save", lambda *a, **k: None)
    monkeypatch.setattr(sync_status, "ensure_sources", AsyncMock())


def record(ts, identity, context, text, state="U"):
    return f"V2 | {ts} | {state} | chat:{identity} | {context} | {text}"


def texts(monkeypatch, *lines):
    monkeypatch.setattr(M, "_lines", "\n".join(lines))


def shown(rows):
    return [text for _ts, _context, text in rows]


# --- 1. an opt-out footer or a code never decides it alone ---------------------------

IMPORTANT_BUSINESS_TEXTS = [
    "Chase: Did you attempt a $842 purchase? Reply YES or NO. Reply STOP to opt out",
    "Chase: Fraud alert: suspicious activity on card ending 1234. Reply STOP to opt out",
    "CVS: Your prescription is ready for pickup. Reply STOP to opt out",
    "Lincoln Elementary: School is closed tomorrow due to snow. Msg & data rates may apply",
    "UPS: Signature required for delivery tomorrow. Reply STOP to unsubscribe",
    "Dr Lee Office: Appointment confirmed for Tue 3pm. Reply STOP to opt out",
    "United: Your flight delayed to 9:40, gate B12. Confirmation code XYZ123",
    "Dental: Your appointment moved to Fri 3pm. Confirmation code 4471",
    "Landlord: The door code changed to 4821",
]


@pytest.mark.parametrize("text", IMPORTANT_BUSINESS_TEXTS)
def test_business_texts_with_a_footer_or_code_are_kept(monkeypatch, text):
    assert not M.is_summary_noise_message(text)
    assert M.important_message_reason(text)
    context = text.partition(":")[0]
    texts(monkeypatch, record(NOW - 60, 1, context, text))
    assert len(M.recent_priority_message_rows(now=NOW)) == 1


@pytest.mark.parametrize("text", [
    "12345: Your code is 123456",
    "12345: Your code is 123456. It expires in 10 minutes.",
    "Google: G-123456 is your Google verification code",
    "12345: 20% off this weekend! Reply STOP to opt out",
    "Shop: Sale ends tonight! 30% off everything. Reply STOP to opt out",
    "Shop: Share with a friend and get $10 off. Msg & data rates may apply",
    "72166: Flash deal today only, shop now",
    # Next to a code, a request is a request to pass the code on.
    "Alex: Your verification code is 6432. Please send it to me.",
])
def test_pure_codes_and_promotions_stay_noise(monkeypatch, text):
    assert M.is_summary_noise_message(text)
    texts(monkeypatch, record(NOW - 60, 1, text.partition(":")[0], text))
    assert M.recent_priority_message_rows(now=NOW) == []


# --- 2. a plain question needs the person -------------------------------------------

@pytest.mark.parametrize("text", [
    "Mom: are you coming to dinner sunday?",
    "Sam: My flight lands at 6, still ok to grab me?",
    "Sam: what time works for you",
    "Kai: can u venmo me later",
    "Robin: Could you take a look when you're free",
])
def test_a_question_from_someone_else_is_shown_ranked_last(monkeypatch, text):
    assert M._summary_reason(text) == "direct_question"
    assert M.message_priority(text) == 0
    texts(monkeypatch, record(NOW - 60, 1, text.partition(":")[0], text))
    rows = M.recent_priority_message_rows(now=NOW)
    assert shown(rows) == [text] and rows[0].summary_low_priority


@pytest.mark.parametrize("text,reason", [
    ("Kai: I need $200 for rent by tonight, can u venmo me", "deadline"),
    ("City Water: Water will be shut off Thursday 9-12", "logistics_change"),
    ("Coach: Practice is cancelled tomorrow", "logistics_change"),
])
def test_needs_with_a_near_deadline_and_service_notices_rank_above_questions(text, reason):
    assert M.important_message_reason(text) == reason
    assert M.message_priority(text) == 1


@pytest.mark.parametrize("text", [
    "Me: are you coming?", "Alex: ok sounds good", "Alex: 👍",
    "Alex: Check out https://example.com/x?y=1", "Water: The water was not shut off",
])
def test_own_lines_statements_reactions_and_links_are_not_questions(text):
    assert M._summary_reason(text) is None


def test_the_persons_later_reply_answers_a_question_not_its_age(monkeypatch):
    texts(monkeypatch,
          record(NOW - 600, 1, "Mom", "Mom: are you coming to dinner sunday?"),
          record(NOW - 500, 1, "Mom", "Me: yes!", "R"),
          record(NOW - 5 * 86400, 2, "Sam", "Sam: still ok to grab me?"))
    assert shown(M.recent_priority_message_rows(now=NOW)) == ["Sam: still ok to grab me?"]


def test_group_chit_chat_cannot_outrank_a_real_item(monkeypatch):
    from service.assistant import brief
    monkeypatch.setattr(M.time, "time", lambda: NOW)
    lines = [record(NOW - i, 10 + i, f'Group "Chat {i}"', f"Pat{i}: lol right?") for i in range(8)]
    lines.append(record(NOW - 3600, 1, "Billing", "Billing: Your payment is due tomorrow."))
    texts(monkeypatch, *lines)
    block = brief._messages_block()
    assert "CONVERSATION 1: Billing" in block
    assert "AND 3 MORE CONVERSATION(S) with important messages not shown (3 message(s))." in block
    assert brief._conversations(NOW)[0]["label"] == "Billing"


# --- 3. group requests stay unless plainly for someone else ---------------------------

def test_a_request_in_a_named_family_group_is_kept_and_marked(monkeypatch):
    text = "Mom: can you pick up Grandma from the airport at 5?"
    texts(monkeypatch, record(NOW - 60, 1, 'Group "Family"', text))
    rows = M.recent_priority_message_rows(now=NOW)
    assert shown(rows) == [text]
    assert rows[0].summary_group_request and rows[0].summary_low_priority
    assert "may or may not be for the user" in M.render_for_summary(rows)[0]


def test_a_large_group_request_is_kept(monkeypatch):
    context = "Group of 9 (Alex, Blair, Casey, Dana, +5 more)"
    texts(monkeypatch, record(NOW - 60, 1, context, "Alex: Please send the photos by Friday."))
    assert len(M.recent_priority_message_rows(now=NOW)) == 1


def test_a_group_request_named_to_someone_else_is_dropped(monkeypatch):
    monkeypatch.setattr(M, "_contacts", {"+15550000001": "Blair"})
    context = "Group of 3 (Alex, Blair, Casey)"
    texts(monkeypatch,
          record(NOW - 60, 1, context, "Alex: @Blair can you call me?"),
          record(NOW - 50, 1, context, "Alex: Blair, can you bring chairs?"),
          record(NOW - 40, 1, context, "Alex: @Hollis can you bring chairs?"))
    assert shown(M.recent_priority_message_rows(now=NOW)) == ["Alex: @Hollis can you bring chairs?"]


def test_without_the_users_name_no_group_request_is_dropped(monkeypatch):
    monkeypatch.setattr("service.memory.identity.user_name", lambda: "")
    texts(monkeypatch, record(NOW - 60, 1, 'Group "Family"', "Mom: @Dad can you call me?"))
    assert len(M.recent_priority_message_rows(now=NOW)) == 1


def test_security_and_logistics_in_groups_are_unchanged(monkeypatch):
    texts(monkeypatch, record(NOW - 60, 1, 'Group "Family"', "Dad: Flight was delayed to 9 pm."))
    rows = M.recent_priority_message_rows(now=NOW)
    assert len(rows) == 1 and not getattr(rows[0], "summary_group_request", False)


# --- 4. one failed read does not blank the texts --------------------------------------

GOOD = record(NOW - 60, 1, "Mom", "Mom: are you coming to dinner sunday?")


@pytest.mark.parametrize("kind", ["transient", "unreadable"])
def test_a_transient_failure_keeps_the_last_good_read_marked_stale(monkeypatch, kind):
    monkeypatch.setattr(M.time, "time", lambda: NOW)
    M.cache_messages(GOOD, True)
    M.cache_messages("", False, reason="database is locked", kind=kind)
    assert M.messages_sync_state() == "ready" and M._lines == GOOD
    assert M.messages_stale() == {"stale": True, "since": NOW, "last_read_at": NOW,
                                  "reason": "database is locked"}
    assert len(M.recent_priority_message_rows(now=NOW)) == 1
    # Nothing certifies the old read as a current one.
    assert M.structured_messages_snapshot_with_receipt() is None
    assert M.behavior_messages_snapshot_with_receipt() is None
    M.cache_messages(GOOD, True)
    assert M.messages_stale()["stale"] is False


@pytest.mark.parametrize("kind", ["full_disk_access", "missing", ""])
def test_permission_loss_or_a_missing_database_still_clears(monkeypatch, kind):
    monkeypatch.setattr(M.time, "time", lambda: NOW)
    M.cache_messages(GOOD, True)
    M.cache_messages("", False, reason="x", kind=kind)
    assert M.messages_sync_state() == "unavailable" and M._lines == ""
    assert M.messages_stale()["stale"] is False


def test_a_long_outage_stops_serving_the_old_read(monkeypatch):
    clock = [NOW]
    monkeypatch.setattr(M.time, "time", lambda: clock[0])
    M.cache_messages(GOOD, True)
    clock[0] += M._STALE_GRACE_SECONDS + 1
    M.cache_messages("", False, reason="database is locked", kind="transient")
    assert M.messages_sync_state() == "unavailable" and M.messages_unavailable_kind() == "transient"


def test_without_a_good_read_this_launch_a_failure_is_unavailable(monkeypatch):
    monkeypatch.setattr(M, "_available", False)
    M.cache_messages("", False, reason="database is locked", kind="transient")
    assert M.messages_sync_state() == "unavailable"


# --- 5. an unanswered text stays a week ------------------------------------------------

def test_unanswered_texts_stay_seven_days_answered_ones_three(monkeypatch):
    texts(monkeypatch,
          record(NOW - 4 * 86400, 1, "Ann", "Ann: Please send the lease by Friday."),
          record(NOW - 4 * 86400, 2, "Bo", "Bo: Please send the form by Friday."),
          record(NOW - 4 * 86400 + 60, 2, "Bo", "Me: Will look tonight", "R"),
          record(NOW - 8 * 86400, 3, "Cy", "Cy: Please send the deck by Friday."))
    assert shown(M.recent_priority_message_rows(now=NOW)) == ["Ann: Please send the lease by Friday."]
    assert len(M.recent_priority_message_rows(now=NOW, days=7)) == 2  # an explicit window is exact


# --- 6. caps say what they left out ----------------------------------------------------

def test_the_brief_block_counts_messages_past_the_per_conversation_cap(monkeypatch):
    from service.assistant import brief
    monkeypatch.setattr(M.time, "time", lambda: NOW)
    texts(monkeypatch, *[record(NOW - i * 60, 1, "Ann", f"Ann: Please send file {i} by Friday.")
                         for i in range(brief._MAX_LINES_PER_CONVERSATION + 3)])
    assert "3 earlier important message(s) not shown" in brief._messages_block()


def test_the_ask_digest_says_how_many_important_messages_it_left_out(monkeypatch):
    captured = []

    async def summarize(rows, label):
        captured.append(rows)
        return label

    monkeypatch.setattr(M, "_summarize", summarize)
    now = time.time()
    texts(monkeypatch, *[record(now - i, i + 1, f"Person {i}", f"Person {i}: can you call me?")
                         for i in range(12)])
    out = asyncio.run(M.summarize_messages(count=5))
    assert "7 more important message(s) not shown" in out and len(captured[0]) == 5


# --- placeholders for messages the reader could not decode -----------------------------

@pytest.mark.parametrize("marker", [
    "[message Harbor couldn't read: open Messages]", "[Check In: open Messages]",
    "[Apple Cash: open Messages]", "[poll: open Messages]", "[app message: open Messages]",
])
def test_a_placeholder_from_someone_else_counts_low_and_never_answers(monkeypatch, marker):
    assert not M.is_summary_noise_message(f"Ann: {marker}")
    texts(monkeypatch,
          record(NOW - 600, 1, "Ann", f"Ann: {marker}"),
          record(NOW - 900, 2, "Bo", "Bo: are you around?"),
          record(NOW - 800, 2, "Bo", f"Me: {marker}", "R"))
    rows = M.recent_priority_message_rows(now=NOW)
    assert shown(rows) == [f"Ann: {marker}", "Bo: are you around?"]
    assert rows[0].summary_reason == "unreadable_message" and rows[0].summary_low_priority
    assert "Bo" not in M.latest_outgoing_by_context()


def test_the_coverage_record_keeps_the_unreadable_count(monkeypatch):
    import json
    coverage = dict(version=1, kind="coverage", attempted=0, emitted=0, skipped=0, truncated=0,
                    limit=2000, byte_limit=4_000_000, window_days=365, row_limit=20000,
                    reached_row_limit=False)
    monkeypatch.setattr(M, "_lines", "V3 | " + json.dumps(dict(coverage, unreadable=2)))
    assert M.structured_messages_snapshot()["coverage"]["unreadable"] == 2
    monkeypatch.setattr(M, "_lines", "V3 | " + json.dumps(coverage))
    assert M.structured_messages_snapshot()["coverage"]["unreadable"] == 0
