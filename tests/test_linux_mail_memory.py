"""Mail memory's reads on Linux (service/providers/mail/memory.py), through the same
bridge functions the Mac uses. Invented accounts and messages; no server."""
from __future__ import annotations

import asyncio
import time
import types

import pytest

from service import hostplatform
from service.mail_memory import bridge
from service.mail_memory.store import Store
from service.providers.mail import accounts, memory, parse
from service.providers.mail.base import Account, MailError, MessageGone

ME, WORK = "robin@example.test", "work@example.test"


def message(n: int, label="INBOX", extra="", days=1.0, to="dana@example.org") -> dict:
    raw = (f"From: Dana Holt <dana@example.org>\r\nTo: {to}\r\nSubject: Note {n}\r\nMessage-ID: <m{n}@example.org>\r\n"
           f"{extra}\r\n").encode()
    return parse.headers_shape(raw, id=f"id{n}", ts=time.time() - days * 86400, labels=(label,))


class Mailbox:
    def __init__(self, *messages):
        self.messages, self.reads, self.problem, self.raw_problem = list(messages), 0, None, None

    async def index(self, days, limit):
        self.reads += 1
        if self.problem:
            raise self.problem
        return self.messages, False

    async def raw(self, message_id, limit):
        if self.raw_problem:
            raise self.raw_problem
        return b"raw " + message_id.encode()


@pytest.fixture
def boxes(monkeypatch):
    made = {ME: Mailbox(message(1), message(2, "SENT", to='"Pat, x" <pat@example.org>, kim@example.org'))}
    made_expired: set[str] = set()
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(accounts, "everyone",
                        lambda: {a: Account(a, "imap", auth_expired=a in made_expired) for a in made})
    monkeypatch.setattr(accounts, "provider", lambda a: made[a])
    for store in (memory._cache, memory._known, memory._locks, accounts._generations):
        store.clear()
    made_expired_holder["set"] = made_expired
    return made


made_expired_holder: dict = {}


def test_rows_have_the_macs_fields(boxes):
    rows, capped = asyncio.run(bridge.read_index(30))
    assert not capped and sorted(r["box"] for r in rows) == ["inbox", "sent"]
    row = next(r for r in rows if r["box"] == "inbox")
    assert set(row) == {"rowid", "account", "box", "ts", "sent_ts", "message_id", "conversation_id", "subject", "sender",
                        "sender_name", "bulk", "category", "rfc_message_id"}
    assert bridge._rows({"rows": [row]}) == [row]           # what the Mac's own check accepts
    assert (row["sender"], row["sender_name"], row["account"]) == ("dana@example.org", "Dana Holt", ME)


def test_row_ids_stay_the_same_and_differ_between_accounts(boxes):
    first = {r["rfc_message_id"]: r["rowid"] for r in asyncio.run(bridge.read_index(30))[0]}
    memory._cache.clear()
    memory._known.clear()
    boxes[WORK] = Mailbox(message(1))
    rows = asyncio.run(bridge.read_index(30))[0]
    assert {r["rfc_message_id"]: r["rowid"] for r in rows if r["account"] == ME} == first
    assert len({r["rowid"] for r in rows}) == 3 and all(0 < r["rowid"] < 2 ** 63 for r in rows)


def test_mailing_lists_are_bulk_and_threads_share_a_number(boxes):
    boxes[ME].messages = [message(1), message(3, extra="References: <m1@example.org> <m2@example.org>\r\n"),
                          message(4, extra="List-Unsubscribe: <https://example.org/u>\r\n"),
                          message(5, extra="Precedence: bulk\r\n")]
    rows = {r["subject"]: r for r in asyncio.run(bridge.read_index(30))[0]}
    assert [rows[f"Note {n}"]["bulk"] for n in (1, 3, 4, 5)] == [False, False, True, True]
    assert rows["Note 1"]["conversation_id"] == rows["Note 3"]["conversation_id"] != rows["Note 4"]["conversation_id"]


def test_one_account_out_of_reach_leaves_an_incomplete_list(boxes):
    boxes[WORK] = Mailbox()
    boxes[WORK].problem = MailError("offline")
    rows, capped = asyncio.run(bridge.read_index(30))
    assert len(rows) == 2 and capped is True
    with pytest.raises(bridge.BridgeError):
        asyncio.run(bridge.read_sent(8))                    # "nothing was sent" is never guessed


def test_an_expired_account_never_looks_removed(boxes):
    boxes[WORK] = Mailbox(message(9))
    made_expired_holder["set"].add(WORK)
    rows, capped = asyncio.run(bridge.read_index(30))
    assert {r["account"] for r in rows} == {ME} and capped is True and boxes[WORK].reads == 0
    made_expired_holder["set"].add(ME)
    with pytest.raises(bridge.BridgeError, match="signin_expired"):
        asyncio.run(bridge.read_index(30))


def test_nothing_connected_is_an_error_not_an_empty_mailbox(boxes):
    boxes.clear()
    with pytest.raises(bridge.BridgeError, match="no_mail_account"):
        asyncio.run(bridge.read_index(30))


def test_bodies(boxes):
    rowid = next(r["rowid"] for r in asyncio.run(bridge.read_index(30))[0] if r["box"] == "inbox")
    assert asyncio.run(bridge.read_body(rowid)) == (b"raw id1", "")
    boxes[ME].raw_problem = MessageGone()
    assert asyncio.run(bridge.read_body(rowid)) == (None, "not_on_disk")
    boxes[ME].raw_problem = MailError("big", "too_large")
    assert asyncio.run(bridge.read_body(rowid)) == (None, "too_large")


def test_a_body_that_may_come_later_is_never_marked_read(boxes):
    rowid = asyncio.run(bridge.read_index(30))[0][0]["rowid"]
    boxes[ME].raw_problem = MailError("offline")
    with pytest.raises(bridge.BridgeError):
        asyncio.run(bridge.read_body(rowid))
    with pytest.raises(bridge.BridgeError, match="unknown_row"):
        asyncio.run(bridge.read_body(12345))


def test_sent_mail_names_its_recipients(boxes):
    [row] = asyncio.run(bridge.read_sent(8))[0]
    assert row["to"] == ["pat@example.org", "kim@example.org"] and row["recipients"] == 2 and row["account"] == ME


def test_the_list_is_reused_within_a_minute_and_by_shorter_spans_only(boxes):
    async def go():
        await bridge.read_index(30)
        await bridge.read_sent(8)
        await bridge.read_index(60)
    asyncio.run(go())
    assert boxes[ME].reads == 2


def test_the_mac_only_reads_have_nothing_to_add(boxes):
    assert asyncio.run(bridge.read_archive(["x"])) == ([], False)
    assert asyncio.run(bridge.read_attachment_index([], 0, 0, [], 5)) == ([], False)
    assert asyncio.run(bridge.read_attachment(1, "1")) == (None, "", "not_found")


def test_erasing_an_account_leaves_the_others(tmp_path):
    store = Store(tmp_path / "m.db")
    base = {"box": "inbox", "ts": 1.0, "sent_ts": 1.0, "conversation_id": 0, "subject": "s", "sender": "", "sender_name": "",
            "bulk": False, "message_id": "", "category": -1}
    store.upsert_index([{**base, "rowid": 1, "account": ME, "rfc_message_id": "<a>"},
                        {**base, "rowid": 2, "account": WORK, "rfc_message_id": "<b>"}], lambda _r: 1)
    store.add_items("<a>", [{"what": "w", "date_phrase": "d", "due": "2030-01-01", "precision": "day", "evidence": "e"}], "x")
    assert store.erase_account(ME) == 1 and store.message("<a>") is None and store.message("<b>") is not None
    assert store.suggestions("2029-12-31", horizon="2030-02-01") == []


def test_a_listing_begun_before_a_disconnect_is_erased_again(boxes, tmp_path, monkeypatch):
    from service.mail_memory import store as S
    from service.memory import facts
    db = Store(tmp_path / "m.db")
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(S, "store", lambda: db)
    monkeypatch.setattr(facts, "store", types.SimpleNamespace(
        forget_source=lambda *a, **k: {"forgotten": 0, "evidence_removed": 0}))
    monkeypatch.setattr(memory, "_erased", set())
    boxes[WORK] = Mailbox(message(7))
    rows = asyncio.run(bridge.read_index(30))[0]
    db.upsert_index(rows, lambda _r: 1)
    box = boxes.pop(ME)
    assert memory.erase(ME) == "erased 2"
    db.upsert_index(rows, lambda _r: 1)                     # the listing that was already under way
    memory.erase_returned(db)
    assert set(db.account_newest()) == {WORK}
    item = {"what": "w", "date_phrase": "d", "due": "2030-01-01", "precision": "day", "evidence": "e"}
    assert db.add_items("<m1@example.org>", [item], "x", known_only=True) == 0      # and so was this reading
    assert db.add_items("<m7@example.org>", [item], "x", known_only=True) == 1
    boxes[ME] = box                                         # connected again: kept
    db.upsert_index(rows, lambda _r: 1)
    memory.erase_returned(db)
    assert set(db.account_newest()) == {ME, WORK}
