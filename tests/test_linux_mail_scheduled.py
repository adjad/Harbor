"""Linux: an email scheduled for later goes out from the account its card named, once, through the
real queue, scheduler, outbox and mail code. Only the mail provider is a stand-in. The Mac's queue
and cards are what they were. All people and mail are invented."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from service import hostplatform
from service.assistant import hub
from service.assistant import outbound_queue as Q
from service.assistant import scheduler
from service.linux import executors
from service.providers.mail import accounts, executor
from service.providers.mail.base import READ, SEND, SUCCEEDED, Account, SendResult, not_attempted, unknown
from service.tools import action_tools as A
from service.tools import registry
from service.tools.registry import REGISTRY

SAM, WORK = "sam@example.com", "work@example.org"


@pytest.fixture(params=[True, False], ids=["linux", "mac"])
def linux(request, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", request.param)
    return request.param


@pytest.fixture
def box(monkeypatch, tmp_path):
    made = SimpleNamespace(have={a: Account(a, "imap", frozenset({READ, SEND})) for a in (SAM, WORK)}, chosen=SAM,
                           sent=[], answer=SendResult(SUCCEEDED), queue=Q.OutboundQueue(tmp_path / "queue.db"),
                           events=[])

    class Provider:
        def __init__(self, address):
            self.address = address

        async def send(self, outgoing, commit):
            if made.answer.status != "not_attempted":
                assert commit.begin()
                made.sent.append((self.address, outgoing))
            return made.answer

        async def sync(self, part):
            pass

    async def publish(event, **_):
        made.events.append(event)
    monkeypatch.setattr(accounts, "everyone", lambda: dict(made.have))
    monkeypatch.setattr(accounts, "default_sender", lambda: made.have.get(made.chosen))
    monkeypatch.setattr(accounts, "provider", Provider)
    monkeypatch.setattr(Q, "outbound_queue", made.queue)
    monkeypatch.setattr(hub, "publish", publish)
    monkeypatch.setattr(executors, "_handlers", {})
    executor.register()
    return made


def ask(**more):
    when = (datetime.now().astimezone() + timedelta(hours=2)).isoformat()
    return {"channel": "email", "to": "dana@example.com", "when": when, "subject": "Lunch", "body": "Noon?", **more}


def schedule(args) -> tuple[str, str]:
    """The card, then the tool as an approval runs it."""
    args, problem = A.prepare_send_recipient(REGISTRY["schedule_send"], args)
    assert not problem, problem
    card = A.confirm_preview("schedule_send", args)
    return card, asyncio.run(A.schedule_send(**args))


def fire(box):
    """The scheduler's own pass, two hours on."""
    [row] = box.queue.pending()
    box.queue._db.execute("UPDATE scheduled_sends SET when_ts=?", (time.time() - 5,))
    asyncio.run(scheduler._fire_scheduled_sends())
    return box.queue.get(row["id"])


@pytest.fixture
def on_linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)


def test_it_leaves_from_the_account_on_its_card_whatever_settings_says_later(on_linux, box):
    card, said = schedule(ask())
    assert "\nFrom: sam@example.com\nTo: dana@example.com\n" in card and said.startswith("Scheduled: email")
    box.chosen = WORK
    row = fire(box)
    [(address, outgoing)] = box.sent
    assert (address, outgoing.sender, outgoing.recipients) == (SAM, SAM, ("dana@example.com",))
    assert outgoing.message["Subject"] == "Lunch" and "Noon?" in outgoing.message.get_body(("plain",)).get_content()
    assert row["status"] == "sent" and box.events[-1]["ok"] is True
    asyncio.run(scheduler._fire_scheduled_sends())
    assert len(box.sent) == 1


def test_one_that_cannot_start_in_time_never_starts(on_linux, box, monkeypatch):
    schedule(ask())
    monkeypatch.setattr(executor, "START_WITHIN_S", 0.05)
    late = []

    async def slow(self, _outgoing, commit):
        await asyncio.sleep(0.3)
        late.append(commit.begin())
        return SendResult(SUCCEEDED)
    monkeypatch.setattr(accounts.provider, "send", slow)
    [row] = box.queue.pending()
    box.queue._db.execute("UPDATE scheduled_sends SET when_ts=?", (time.time() - 5,))

    async def go():
        await scheduler._fire_scheduled_sends()
        await asyncio.sleep(0.5)
        await scheduler._fire_scheduled_sends()
    asyncio.run(go())
    row = box.queue.get(row["id"])
    assert row["status"] == "failed" and "nothing was sent" in row["error"] and late == [False]


def test_an_account_removed_meanwhile_sends_nothing_and_says_so(on_linux, box):
    schedule(ask())
    del box.have[SAM]
    box.chosen = WORK
    row = fire(box)
    assert row["status"] == "failed" and "isn't connected" in row["error"] and box.sent == []
    assert box.events[-1]["ok"] is False


def test_an_unsure_outcome_is_unknown_and_never_tried_again(on_linux, box):
    schedule(ask())
    box.answer = unknown()
    assert fire(box)["status"] == "unknown"
    asyncio.run(scheduler._fire_scheduled_sends())
    assert len(box.sent) == 1


def test_a_refusal_is_failed_and_not_tried_again(on_linux, box):
    schedule(ask())
    box.answer = not_attempted("The server said no, so nothing was sent.", "refused")
    assert fire(box)["status"] == "failed"
    box.answer = SendResult(SUCCEEDED)
    asyncio.run(scheduler._fire_scheduled_sends())
    assert box.sent == []


def test_nothing_is_scheduled_without_an_account_that_can_send(on_linux, box):
    box.chosen = ""
    _, problem = A.prepare_send_recipient(REGISTRY["schedule_send"], ask())
    assert "NOT scheduled" in problem and "Choose which one" in problem
    _, problem = A.prepare_send_recipient(REGISTRY["schedule_send"], ask(channel="message", to="+15550100199"))
    assert not problem                          # a text needs no email account


def test_a_model_cannot_choose_the_sender(linux, box):
    forged = ask(sent_from=WORK)
    assert registry._validate_args(REGISTRY["schedule_send"], forged, host_bound=True)
    assert WORK not in A.confirm_preview("schedule_send", forged)
    said = asyncio.run(A.schedule_send(**ask(sent_from=WORK)))
    assert ("NOT scheduled" in said and box.queue.pending() == []) if linux else (
        Q.sender_of(box.queue.pending()[0]) == "")


def test_an_email_without_an_account_is_neither_queued_nor_fired(on_linux, box, monkeypatch):
    with pytest.raises(ValueError):
        box.queue.add(channel="email", recipient="a@example.com", body="x", when_ts=time.time())
    with monkeypatch.context() as patch:            # one queued before accounts were kept
        patch.setattr(hostplatform, "IS_LINUX", False)
        box.queue.add(channel="email", recipient="a@example.com", body="x", when_ts=time.time())
    row = fire(box)
    assert row["status"] == "failed" and "which account to send this from" in row["error"] and box.sent == []
    assert box.events[-1]["ok"] is False


def test_the_queue_shows_the_account(on_linux, box):
    schedule(ask())
    assert f"From: {SAM}" in asyncio.run(A.list_scheduled_sends())


def test_a_mac_card_and_database_are_unchanged(monkeypatch, box):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    card, _ = schedule(ask())
    assert "From:" not in card
    assert "sender" not in {r["name"] for r in box.queue._db.execute("PRAGMA table_info(scheduled_sends)")}
    payloads = []

    async def request(kind, payload, **_):
        payloads.append(payload)
        return {"ok": True}

    async def connected(*_):
        return True
    monkeypatch.setattr("service.assistant.outbox.request", request)
    monkeypatch.setattr("service.assistant.outbox.app_connected", connected)
    assert fire(box)["status"] == "sent"
    assert payloads == [{"to": ["dana@example.com"], "cc": [], "subject": "Lunch", "body": "Noon?"}]


def test_an_older_queue_gains_the_column_and_keeps_its_rows(box, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    old = box.queue.add(channel="email", recipient="a@example.com", body="x", when_ts=1.0)
    new = box.queue.add(channel="email", recipient="a@example.com", body="x", when_ts=1.0, sender=SAM)
    assert [Q.sender_of(box.queue.get(i)) for i in (old, new)] == ["", SAM]
