"""POST /assistant/sync/unchanged: the app read Messages or Mail again, got what it
last posted, and sends a hash instead of the payload. The service replays its own
last receipt only when it computed that hash itself in this process; anything
else answers applied false and changes nothing, so the app sends the full post.

Every person, number, address and message here is invented. No native reader,
model or network; the ASGI app runs in-process over a temporary HARBOR_HOME."""
import os
import tempfile

_scratch = tempfile.TemporaryDirectory(prefix="harbor-sync-unchanged-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)

import time

import pytest
from fastapi.testclient import TestClient

from service import main
from service.tools import email_tools as E
from service.tools import imessage_tools as M
from service.tools.sync_lanes import VECTOR_FIELDS, VECTOR_HEX, lane_hash

client = TestClient(main.app)

LINES = "\n".join([
    "V2 | 1764900000 | U | chat:1 | Ann Example | Ann Example: lunch at noon? call 555-0101",
    "V2 | 1764899000 | R | chat:2 | Bo Sample | Me: see you then",
])
OK_DIAG = {"available": True, "count": 2, "attempted": 2, "skipped": 0, "unreadable": 0}


def unchanged(lane, digest, **extra):
    return client.post("/assistant/sync/unchanged", json={"lane": lane, "hash": digest, **extra})


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for name, value in (("_lines", ""), ("_available", False), ("_unavailable_reason", ""),
                        ("_unavailable_kind", ""), ("_sync_completed", False), ("_lane_receipt", None),
                        ("_stale_since", 0.0), ("_stale_reason", ""), ("_records_memo", None),
                        ("_digits_blob", (None, ""))):
        monkeypatch.setattr(M, name, value)
    saves = []
    monkeypatch.setattr(M.cache_store, "save", lambda *a, **k: saves.append(a[0]))
    for name, value in (("_header_lane", None), ("_raw_lane", None), ("_swift_headers", ""),
                        ("_headers", ""), ("_headers_at", 0.0), ("_swift_folders", ""),
                        ("_swift_folders_at", 0.0), ("_swift_junk", ""), ("_swift_junk_at", 0.0),
                        ("_external_accounts", {}), ("_history", ""), ("_swift_history", "")):
        monkeypatch.setattr(E, name, value)
    return saves


def post_messages(lines=LINES, diag=OK_DIAG):
    assert client.post("/assistant/sync/messages", json={"lines": lines, "diagnostics": diag}).json()["ok"]


# --- hash definition ------------------------------------------------------

def test_hash_vector_is_pinned_for_swift_and_python():
    # The same vector is checked in tests/MessagesReaderRegression.swift (SyncLaneHash)
    # and tests/NativeMailIdentityFlowChecks.swift (MailReader.LaneAcks.hash).
    assert lane_hash(VECTOR_FIELDS) == VECTOR_HEX == \
        "d18070c797ed18b736d07292e417bf0eadfaa06e0b2e0c97dbabfdba51b35cf5"
    # Field name, U+001F, value, U+001E per present field, in lane order.
    import hashlib
    assert lane_hash([("headers", "a"), ("junk_headers", "")]) == hashlib.sha256(
        "headers\x1fa\x1ejunk_headers\x1f\x1e".encode()).hexdigest()
    assert lane_hash([("lines", "\ud800")]) is None


# --- messages lane ----------------------------------------------------------

def test_a_matching_hash_replays_the_receipt_without_reparsing_or_saving(fresh):
    post_messages()
    assert fresh == ["messages"]
    records = M._parse_records()
    memo = M._records_memo
    M._messages_digits()
    blob = M._digits_blob[1]
    generation, captured = M._snapshot_generation, M._snapshot_captured_at
    time.sleep(0.01)
    reply = unchanged("messages", lane_hash([("lines", LINES)]), diagnostics=OK_DIAG)
    assert reply.status_code == 200 and reply.json() == {"ok": True, "applied": True}
    assert M._snapshot_generation == generation + 1 and M._snapshot_captured_at > captured
    assert M._records_memo is memo and M._parse_records() == records
    assert M._digits_blob[0][0] == M._snapshot_generation and M._digits_blob[1] is blob
    assert fresh == ["messages"]                     # nothing written to disk again
    assert M.messages_sync_state() == "ready" and not M.messages_stale()["stale"]
    assert M._publication_authority.token() is not None


def test_a_wrong_hash_changes_nothing():
    post_messages()
    generation, captured = M._snapshot_generation, M._snapshot_captured_at
    assert unchanged("messages", "0" * 64, diagnostics=OK_DIAG).json() == {"ok": True, "applied": False}
    assert (M._snapshot_generation, M._snapshot_captured_at) == (generation, captured)


def test_a_restored_snapshot_or_a_fresh_process_never_replays(monkeypatch):
    digest = lane_hash([("lines", LINES)])
    assert unchanged("messages", digest, diagnostics=OK_DIAG).json()["applied"] is False
    # As if restored from disk at start-up: lines present, never received in this process.
    monkeypatch.setattr(M, "_lines", LINES)
    assert unchanged("messages", digest, diagnostics=OK_DIAG).json()["applied"] is False
    monkeypatch.setattr(M, "_available", True)
    monkeypatch.setattr(M, "_sync_completed", True)
    assert unchanged("messages", digest, diagnostics=OK_DIAG).json()["applied"] is False


def test_a_stale_or_failed_read_is_never_replayed():
    post_messages()
    digest = lane_hash([("lines", LINES)])
    M.cache_messages("", available=False, reason="database is locked", kind="transient")
    assert M.messages_stale()["stale"]
    generation = M._snapshot_generation
    assert unchanged("messages", digest, diagnostics=OK_DIAG).json()["applied"] is False
    assert M._snapshot_generation == generation and M.messages_stale()["stale"]
    # A permission loss clears the lane, too; and an unavailable unchanged body never applies.
    post_messages()
    assert unchanged("messages", digest, diagnostics={"available": False}).json()["applied"] is False
    M.cache_messages("", available=False, kind="full_disk_access")
    assert unchanged("messages", digest, diagnostics=OK_DIAG).json()["applied"] is False


def test_a_new_full_post_moves_the_lane_and_contacts_leave_it_alone():
    post_messages()
    old = lane_hash([("lines", LINES)])
    newer = LINES + "\nV2 | 1764898000 | U | chat:3 | Cy Person | Cy Person: on my way"
    post_messages(newer)
    assert unchanged("messages", old, diagnostics=OK_DIAG).json()["applied"] is False
    reply = client.post("/assistant/sync/messages", json={
        "contacts": {"+15555550101": "Ann Example"}, "birthdays": {},
        "contacts_enabled": True, "contacts_available": True})
    assert reply.status_code == 200
    assert unchanged("messages", lane_hash([("lines", newer)]), diagnostics=OK_DIAG).json()["applied"] is True
    # Empty lines are a complete read but nothing to replay.
    post_messages("")
    assert unchanged("messages", lane_hash([("lines", "")]), diagnostics=OK_DIAG).json()["applied"] is False


@pytest.mark.parametrize("body", [
    {"lane": "notes", "hash": "0" * 64, "diagnostics": {}},
    {"lane": "messages", "hash": "0" * 63, "diagnostics": {}},
    {"lane": "messages", "hash": "0" * 64},
    {"lane": "messages", "hash": "A" * 64, "diagnostics": {}},
    {"lane": "messages", "hash": "0" * 64, "diagnostics": {}, "lines": "x"},
    {"lane": "email_headers", "hash": "0" * 64, "diagnostics": []},
    {"lane": "email_raw", "hash": "0" * 64},
    {"lane": "email_raw", "hash": "0" * 64, "raw_coverage": {}, "diagnostics": {}},
    {"lane": "messages", "hash": "0" * 64, "diagnostics": {}, "account_addresses": {}},
])
def test_malformed_bodies_are_422(body):
    assert client.post("/assistant/sync/unchanged", json=body).status_code == 422


# --- mail lanes ---------------------------------------------------------------

def inbox_line(ts, subject):
    return "\x01".join(["H2", str(int(ts)), "U", "Home", "acct-home", "Ivy Rowe",
                        "ivy@friends.example", f"<{subject[:6]}@friends.example>", subject, "db:1"])


HEADERS = inbox_line(time.time() - 300, "Dinner Friday?") + "\n"
FOLDERS = "\x01".join(["H2", str(int(time.time() - 600)), "U", "Home", "acct-home", "Lake Bank",
                       "alerts@lakebank.example", "<stmt@lakebank.example>", "Statement", "db:7", "Finance"]) + "\n"
MAIL_DIAG = {"available": True, "reason": "", "syncing": False, "read_source": "mail_app"}


def test_headers_lane_replays_through_the_same_handler():
    body = {"headers": HEADERS, "folder_headers": FOLDERS, "junk_headers": "", "diagnostics": MAIL_DIAG}
    assert client.post("/assistant/sync/emails", json=body).json() == {"ok": True}
    digest = lane_hash([("headers", HEADERS), ("folder_headers", FOLDERS), ("junk_headers", "")])
    at, generation, folders_at = E._headers_at, E._headers_sync_generation, E._swift_folders_at
    time.sleep(0.01)
    # A hash over another set of fields (no junk sent) is a different lane content.
    assert unchanged("email_headers", lane_hash([("headers", HEADERS), ("folder_headers", FOLDERS)]),
                     diagnostics=MAIL_DIAG).json()["applied"] is False
    assert E._headers_sync_generation == generation
    reply = unchanged("email_headers", digest, diagnostics=MAIL_DIAG,
                      account_addresses={"acct-home": "me@example.com"})
    assert reply.json() == {"ok": True, "applied": True}
    assert E._headers_sync_generation == generation + 1 and E._headers_at > at
    assert E._swift_folders_at > folders_at and E._swift_headers == HEADERS
    assert E.email_sync_state() == "ready"
    # A later full post with other headers moves the lane.
    other = inbox_line(time.time() - 60, "New one") + "\n"
    client.post("/assistant/sync/emails", json={**body, "headers": other})
    assert unchanged("email_headers", digest, diagnostics=MAIL_DIAG).json()["applied"] is False


def test_a_headers_post_with_history_still_records_the_lane():
    body = {"headers": HEADERS, "history": HEADERS, "folder_headers": FOLDERS,
            "diagnostics": {**MAIL_DIAG, "read_source": "local_index"}}
    client.post("/assistant/sync/emails", json=body)
    digest = lane_hash([("headers", HEADERS), ("folder_headers", FOLDERS)])
    assert unchanged("email_headers", digest, diagnostics=MAIL_DIAG).json()["applied"] is True
    # A diagnostics-only post leaves the lane; a history-only post too.
    client.post("/assistant/sync/emails", json={"diagnostics": {"available": False, "reason": "x"}})
    client.post("/assistant/sync/emails", json={"history": ""})
    assert unchanged("email_headers", digest, diagnostics=MAIL_DIAG).json()["applied"] is True
    E.forget_sync_lanes()
    assert unchanged("email_headers", digest, diagnostics=MAIL_DIAG).json()["applied"] is False


def raw_record(subject):
    return "\x01".join([str(int(time.time() - 120)), "U", "Home", "acct-home", "Ivy Rowe <ivy@friends.example>",
                        "me@example.com", subject, f"<{subject[:5]}@friends.example>", "See you at 7.", ""]) + "\x02"


COVERAGE = {"version": 2, "account_inventory": [{"id": "acct-home", "label": "Home"}],
            "successful_account_ids": ["acct-home"], "failed_account_ids": [], "accounts": ["Home"],
            "failed_accounts": [], "complete": True, "decode_complete": True, "failure_diagnostics": []}


def test_raw_lane_replays_and_restamps_and_expiry_clears_it():
    raw = raw_record("Dinner Friday?")
    client.post("/assistant/sync/emails", json={"raw": raw, "raw_coverage": COVERAGE})
    digest = lane_hash([("raw", raw)])
    generation, stamp = E._raw_snapshot_generation, E._raw_emails_at
    time.sleep(0.01)
    assert unchanged("email_raw", "0" * 64, raw_coverage=COVERAGE).json()["applied"] is False
    reply = unchanged("email_raw", digest, raw_coverage=COVERAGE)
    assert reply.json() == {"ok": True, "applied": True}
    assert E._raw_snapshot_generation == generation + 1 and E._raw_emails_at > stamp
    assert E._raw_mail_snapshot is not None and E._raw_mail_snapshot.generation == E._raw_snapshot_generation
    assert [r["subject"] for r in E._parse_raw()] == ["Dinner Friday?"]
    # Bodies past their TTL are purged, and the lane with them.
    E._native_raw_at = time.time() - E._RAW_TTL_SECONDS - 60
    E._purge_raw_if_expired(persist=False)
    assert E._raw_lane is None
    assert unchanged("email_raw", digest, raw_coverage=COVERAGE).json()["applied"] is False


def test_a_failed_raw_scan_clears_the_raw_lane():
    raw = raw_record("Dinner Friday?")
    client.post("/assistant/sync/emails", json={"raw": raw, "raw_coverage": COVERAGE})
    client.post("/assistant/sync/emails", json={"raw": "", "raw_coverage": {
        "accounts": [], "failed_accounts": ["Mail unavailable"], "complete": False}})
    assert unchanged("email_raw", lane_hash([("raw", raw)]), raw_coverage=COVERAGE).json()["applied"] is False


# --- the lane hash runs off the event loop ---------------------------------------
# The handlers adopt the content first, hash that very object in a worker thread,
# and attach the digest only if the lane still holds it. A gated lane_hash lets a
# test hold one post's hash open while other writers run on the loop.

import asyncio
import threading
from types import SimpleNamespace

from service.tools import sync_lanes


@pytest.fixture
def gated(monkeypatch):
    """Content -> (entered, release) events; a gated value's hash waits for release."""
    gates, calls, real = {}, [], sync_lanes.lane_hash

    def slow(fields):
        fields = tuple(fields)
        calls.append(fields)
        for _, value in fields:
            if value in gates:
                entered, release = gates[value]
                entered.set()
                assert release.wait(10)
        return real(fields)

    def gate(value):
        gates[value] = (threading.Event(), threading.Event())
        return gates[value]

    monkeypatch.setattr(sync_lanes, "lane_hash", slow)
    monkeypatch.setattr(sync_lanes, "INLINE_HASH_MAX_CHARS", 0)   # every non-empty lane uses a thread
    yield SimpleNamespace(gate=gate, calls=calls)
    for _, release in gates.values():
        release.set()


async def entered(event):
    assert await asyncio.to_thread(event.wait, 10)


def messages_body(lines):
    return {"lines": lines, "diagnostics": OK_DIAG}


NEWER = LINES + "\nV2 | 1764898000 | U | chat:3 | Cy Person | Cy Person: on my way"


def test_a_newer_messages_post_wins_over_a_late_hash(gated):
    a_in, a_go = gated.gate(LINES)

    async def scenario():
        first = asyncio.create_task(main.assistant_sync_messages(messages_body(LINES)))
        await entered(a_in)
        # The loop is free while A hashes: B is applied, hashed and attached meanwhile.
        assert not M.replay_messages_receipt(lane_hash([("lines", LINES)]))
        await main.assistant_sync_messages(messages_body(NEWER))
        assert M._lane_receipt is not None and M._lane_receipt[0] is M._lines
        a_go.set()
        await first
    asyncio.run(scenario())
    assert M._lines == NEWER
    assert not M.replay_messages_receipt(lane_hash([("lines", LINES)]))
    assert M.replay_messages_receipt(lane_hash([("lines", NEWER)]))


def test_a_late_messages_hash_does_not_overwrite_a_newer_pending_one(gated):
    a_in, a_go = gated.gate(LINES)
    b_in, b_go = gated.gate(NEWER)

    async def scenario():
        first = asyncio.create_task(main.assistant_sync_messages(messages_body(LINES)))
        await entered(a_in)
        second = asyncio.create_task(main.assistant_sync_messages(messages_body(NEWER)))
        await entered(b_in)
        a_go.set()
        await first
        assert M._lane_receipt is None          # A finished first, but B is current
        b_go.set()
        await second
    asyncio.run(scenario())
    assert M._lane_receipt is not None and M._lane_receipt[0] is M._lines
    assert M.replay_messages_receipt(lane_hash([("lines", NEWER)]))


@pytest.mark.parametrize("kind", ["transient", "full_disk_access"])
def test_a_late_messages_hash_never_resurrects_a_failed_read(gated, kind):
    a_in, a_go = gated.gate(LINES)

    async def scenario():
        first = asyncio.create_task(main.assistant_sync_messages(messages_body(LINES)))
        await entered(a_in)
        M.cache_messages("", available=False, reason="database is locked", kind=kind)
        a_go.set()
        await first
    asyncio.run(scenario())
    # A transient failure keeps the same `_lines` object (served stale): identity
    # alone would accept the late digest; the generation and the stale mark refuse it.
    assert M._lines == (LINES if kind == "transient" else "") and M._lane_receipt is None
    assert not M.replay_messages_receipt(lane_hash([("lines", LINES)]))


def test_an_unchanged_request_before_the_hash_lands_falls_back_to_a_full_post(gated):
    a_in, a_go = gated.gate(LINES)
    digest = lane_hash([("lines", LINES)])

    async def scenario():
        first = asyncio.create_task(main.assistant_sync_messages(messages_body(LINES)))
        await entered(a_in)
        early = await main.assistant_sync_unchanged({"lane": "messages", "hash": digest, "diagnostics": OK_DIAG})
        a_go.set()
        await first
        late = await main.assistant_sync_unchanged({"lane": "messages", "hash": digest, "diagnostics": OK_DIAG})
        return early, late
    early, late = asyncio.run(scenario())
    assert early == {"ok": True, "applied": False} and late == {"ok": True, "applied": True}


def test_small_and_empty_lanes_are_hashed_on_the_loop_without_a_thread(monkeypatch):
    def no_thread(*a, **k):
        raise AssertionError("a small lane must not start a thread")
    monkeypatch.setattr(sync_lanes, "asyncio", SimpleNamespace(to_thread=no_thread))
    calls = []
    real = sync_lanes.lane_hash
    monkeypatch.setattr(sync_lanes, "lane_hash", lambda fields: calls.append(1) or real(fields))
    post_messages()                              # well under INLINE_HASH_MAX_CHARS
    assert M.replay_messages_receipt(lane_hash([("lines", LINES)]))
    calls.clear()
    post_messages("")                            # empty: nothing hashed, nothing to replay
    assert calls == [] and M._lane_receipt is None


def test_synchronous_callers_keep_the_inline_hash():
    assert M.cache_messages(LINES, available=True) is None
    assert M._lane_receipt == (M._lines, lane_hash([("lines", LINES)]))
    raw = raw_record("Inline")
    assert E.cache_raw_emails(raw, COVERAGE) is None
    assert E.raw_lane_value(lane_hash([("raw", raw)])) is raw
    E.cache_emails(HEADERS)
    E.remember_header_lane({"headers": E._swift_headers})
    assert E.header_lane_fields(lane_hash([("headers", HEADERS)])) == {"headers": HEADERS}


def test_a_newer_raw_post_wins_and_a_failed_scan_is_not_resurrected(gated):
    old, new = raw_record("Dinner Friday?"), raw_record("Lunch Monday?")
    a_in, a_go = gated.gate(old)
    b_in, b_go = gated.gate(new)

    async def scenario():
        first = asyncio.create_task(main.assistant_sync_emails({"raw": old, "raw_coverage": COVERAGE}))
        await entered(a_in)
        second = asyncio.create_task(main.assistant_sync_emails({"raw": new, "raw_coverage": COVERAGE}))
        await entered(b_in)
        b_go.set()
        await second                              # B attaches while A still hashes
        assert E.raw_lane_value(lane_hash([("raw", new)])) == new
        a_go.set()
        await first                               # A's late digest must not replace B's
        assert E.raw_lane_value(lane_hash([("raw", new)])) == new
        assert E.raw_lane_value(lane_hash([("raw", old)])) is None
        # Now a hash in flight, then a failed scan clears the lane: never resurrected.
        third = raw_record("Brunch Sunday?")
        c_in, c_go = gated.gate(third)
        pending = asyncio.create_task(main.assistant_sync_emails({"raw": third, "raw_coverage": COVERAGE}))
        await entered(c_in)
        await main.assistant_sync_emails({"raw": "", "raw_coverage": {
            "accounts": [], "failed_accounts": ["Mail unavailable"], "complete": False}})
        c_go.set()
        await pending
        assert E._raw_lane is None
        # And the TTL purge, likewise.
        fourth = raw_record("Tea Tuesday?")
        d_in, d_go = gated.gate(fourth)
        pending = asyncio.create_task(main.assistant_sync_emails({"raw": fourth, "raw_coverage": COVERAGE}))
        await entered(d_in)
        E._native_raw_at = time.time() - E._RAW_TTL_SECONDS - 60
        E._purge_raw_if_expired(persist=False)
        d_go.set()
        await pending
        assert E._raw_lane is None
    asyncio.run(scenario())


def test_a_newer_headers_post_wins_over_a_late_hash(gated):
    other = inbox_line(time.time() - 60, "New one") + "\n"
    a_in, a_go = gated.gate(HEADERS)

    async def scenario():
        first = asyncio.create_task(main.assistant_sync_emails({"headers": HEADERS, "diagnostics": MAIL_DIAG}))
        await entered(a_in)
        await main.assistant_sync_emails({"headers": other, "diagnostics": MAIL_DIAG})
        assert E.header_lane_fields(lane_hash([("headers", other)])) == {"headers": other}
        a_go.set()
        await first
    asyncio.run(scenario())
    assert E.header_lane_fields(lane_hash([("headers", other)])) == {"headers": other}
    assert E.header_lane_fields(lane_hash([("headers", HEADERS)])) is None


def test_a_mail_replay_never_hashes_again(gated):
    raw = raw_record("Dinner Friday?")
    client.post("/assistant/sync/emails", json={"headers": HEADERS, "diagnostics": MAIL_DIAG})
    client.post("/assistant/sync/emails", json={"raw": raw, "raw_coverage": COVERAGE})
    assert len(gated.calls) == 2
    assert unchanged("email_headers", lane_hash([("headers", HEADERS)]), diagnostics=MAIL_DIAG).json()["applied"]
    assert unchanged("email_raw", lane_hash([("raw", raw)]), raw_coverage=COVERAGE).json()["applied"]
    assert len(gated.calls) == 2
    # And the records survive their own replays.
    assert unchanged("email_raw", lane_hash([("raw", raw)]), raw_coverage=COVERAGE).json()["applied"]
