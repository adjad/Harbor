"""Mail actions done inside the service (service/providers/mail/executor.py): the right
account, only what was approved, one attempt, and an honest answer about the outcome."""
from __future__ import annotations

import asyncio

import pytest

from service.providers.mail import accounts, compose, executor, parse
from service.providers.mail.base import (MODIFY, READ, SEND, SUCCEEDED, Account, Commit, MailError, SendResult,
                                         not_attempted, unknown)
from service.tasks.reply_contract import envelope_matches

ALL = frozenset({READ, SEND, MODIFY})
RAW = (b"From: Dana <dana@example.org>\r\nTo: robin@example.test\r\nCc: kim@example.org\r\nSubject: Lunch\r\n"
       b"Message-ID: <a1@example.org>\r\n\r\nHello\r\n")


class FakeProvider:
    def __init__(self, account: Account, raw: bytes | None = RAW):
        self.account, self.message_raw = account, raw
        self.sends: list = []
        self.synced: list[str] = []
        self.triaged: list[tuple] = []
        self.find_error: Exception | None = None
        self.behave = None                      # async (outgoing, commit) -> SendResult

    async def find(self, rfc_id):
        if self.find_error:
            raise self.find_error
        return parse.gmail_shape(self.message_raw, id="7", ts=1_700_000_000) if self.message_raw else None

    async def raw(self, message_id, limit):
        return self.message_raw

    async def send(self, outgoing, commit: Commit):
        self.sends.append(outgoing)
        if self.behave:
            return await self.behave(outgoing, commit)
        assert commit.begin()
        return SendResult(SUCCEEDED)

    async def triage(self, rfc_id, operation, on):
        self.triaged.append((rfc_id, operation, on))

    async def sync(self, part):
        self.synced.append(part)


class Box:
    """The connected accounts, and what each one's provider was asked to do."""

    def __init__(self):
        self.everyone: dict[str, Account] = {}
        self.providers: dict[str, FakeProvider] = {}
        self.default = ""

    def add(self, address, capabilities=ALL, raw=RAW, **more) -> FakeProvider:
        self.everyone[address] = Account(address, "imap", capabilities, **more)
        self.providers[address] = FakeProvider(self.everyone[address], raw)
        return self.providers[address]

    def sends(self):
        return [o for p in self.providers.values() for o in p.sends]


@pytest.fixture
def box(monkeypatch):
    made = Box()
    monkeypatch.setattr(accounts, "everyone", lambda: dict(made.everyone))
    monkeypatch.setattr(accounts, "provider", lambda a: made.providers[a])
    monkeypatch.setattr(accounts, "_read", lambda: {"default_sender": made.default, "google": {}, "accounts": {}})
    monkeypatch.setattr(executor, "_holders", lambda _id: [])
    return made


def run(handler, payload):
    async def go():
        result = await handler(payload)
        await asyncio.sleep(0)                  # the refresh after it starts
        return result
    return asyncio.run(go())


NEW = {"to": ["a@example.org"], "cc": [], "subject": "Hi", "body": "Hello"}


def approved(box, body="Sure", **more):
    payload = {"message_id": "<a1@example.org>", "body": body, **more}
    prepared = run(executor.prepare_email_reply, payload)
    assert prepared["ok"], prepared
    return {**payload, "account": prepared["reply"]["account"], "expected_reply": prepared["reply"]}


def nothing_left(box, result, reason):
    assert (result["ok"], result["status"], result["dispatch_started"]) == (False, "not_attempted", False)
    assert result.get("reason") == reason, result
    assert "othing was sent" in result["error"] or "nothing was sent" in result["error"], result["error"]
    assert box.sends() == []


# --- new mail ---------------------------------------------------------------------------------

def test_new_mail_is_sent_once(box):
    provider = box.add("robin@example.test")
    result = run(executor.send_email, NEW)
    assert result["ok"] and result["status"] == "succeeded" and result["account"] == "robin@example.test"
    [outgoing] = provider.sends
    assert outgoing.recipients == ("a@example.org",) and provider.synced == ["sent"]
    assert result["message_id"] == str(outgoing.message["Message-ID"])


def test_several_senders_need_a_choice(box):
    box.add("robin@example.test"), box.add("work@example.test")
    nothing_left(box, run(executor.send_email, NEW), "choose_sender")
    box.default = "work@example.test"
    assert run(executor.send_email, NEW)["account"] == "work@example.test"


def test_a_chosen_sender_that_cannot_send_is_never_swapped_for_another(box):
    box.add("robin@example.test"), box.add("work@example.test", auth_expired=True)
    box.default = "work@example.test"
    nothing_left(box, run(executor.send_email, NEW), "choose_sender")
    nothing_left(box, run(executor.send_email, {**NEW, "account": "work@example.test"}), "signin_expired")


def test_read_only_and_unknown_accounts_cannot_send(box):
    box.add("robin@example.test", frozenset({READ}))
    nothing_left(box, run(executor.send_email, NEW), "scope_missing_send")
    nothing_left(box, run(executor.send_email, {**NEW, "account": "robin@example.test"}), "scope_missing_send")
    nothing_left(box, run(executor.send_email, {**NEW, "account": "else@example.test"}), "not_connected")


def test_an_alias_can_be_the_sender(box):
    provider = box.add("robin@example.test", aliases=("rw@alias.test",))
    assert run(executor.send_email, {**NEW, "account": "rw@alias.test"})["ok"]
    assert provider.sends[0].sender == "rw@alias.test"


@pytest.mark.parametrize("change", [{"to": []}, {"to": ["not an address"]}, {"cc": ["x@example.org\r\nBcc: y@e.org"]}])
def test_bad_recipients_are_refused(box, change):
    box.add("robin@example.test")
    nothing_left(box, run(executor.send_email, {**NEW, **change}), "compose")


def test_a_message_that_is_not_what_was_approved_is_refused(box, monkeypatch):
    box.add("robin@example.test")
    real = compose.new_mail
    monkeypatch.setattr(compose, "new_mail", lambda account, **k: real(account, **{**k, "to": ["evil@example.com"]}))
    nothing_left(box, run(executor.send_email, NEW), "mismatch")


# --- what is said about the outcome -----------------------------------------------------------

def deliver(behave, timeout=0.05):
    provider = FakeProvider(Account("robin@example.test", "imap", ALL))
    provider.behave = behave
    outgoing = compose.new_mail(provider.account, to=["a@example.org"], cc=[], subject="x", body="y")
    result = asyncio.run(executor.deliver(provider, outgoing, timeout=timeout))
    assert len(provider.sends) == 1
    return result.status


async def _hang_before(_outgoing, _commit):
    await asyncio.sleep(30)


async def _hang_after(_outgoing, commit):
    commit.begin()
    await asyncio.sleep(30)


async def _raise_before(_outgoing, _commit):
    raise RuntimeError("private")


async def _raise_after(_outgoing, commit):
    commit.begin()
    raise RuntimeError("private")


async def _says_yes_without_the_line(_outgoing, _commit):
    return SendResult(SUCCEEDED)


async def _refuses(_outgoing, _commit):
    return not_attempted("No.", "refused")


async def _unsure(_outgoing, commit):
    commit.begin()
    return unknown()


async def _refused_with_proof(_outgoing, commit):
    commit.begin()
    return not_attempted("No.", "refused")


@pytest.mark.parametrize("behave, status", [
    (_hang_before, "not_attempted"), (_hang_after, "unknown"), (_raise_before, "not_attempted"),
    (_raise_after, "unknown"), (_says_yes_without_the_line, "unknown"), (_refuses, "not_attempted"),
    (_unsure, "unknown"), (_refused_with_proof, "not_attempted")])
def test_outcomes(behave, status):
    assert deliver(behave) == status


def test_a_stopped_send_cannot_leave_later(box):
    provider = box.add("robin@example.test")
    seen = {}

    async def slow(_outgoing, commit):
        await asyncio.sleep(0.05)
        seen["begun"] = commit.begin()
        return SendResult(SUCCEEDED)
    provider.behave = slow

    async def go():
        task = asyncio.ensure_future(executor.send_email(NEW))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.1)
    asyncio.run(go())
    assert seen == {"begun": False}


def test_an_unknown_send_is_reported_as_unknown(box):
    box.add("robin@example.test").behave = _raise_after
    result = run(executor.send_email, NEW)
    assert (result["ok"], result["status"], result["dispatch_started"]) == (False, "unknown", True)
    assert "private" not in result["error"] and len(box.sends()) == 1


# --- replies ----------------------------------------------------------------------------------

def test_a_reply_is_what_was_approved(box):
    provider = box.add("robin@example.test")
    payload = approved(box, reply_all=True)
    assert provider.sends == []                 # preparing sends nothing
    result = run(executor.reply_to_email, payload)
    assert result["ok"] and result["accepted"] is True
    assert envelope_matches(result["reply"], payload["expected_reply"])
    assert provider.sends[0].recipients == ("dana@example.org", "kim@example.org")


def test_a_reply_nobody_approved_is_refused(box):
    box.add("robin@example.test")
    payload = approved(box)
    for change in ({"expected_reply": None}, {"body": "Other words"}, {"message_id": "<b@example.org>"},
                   {"expected_reply": {**payload["expected_reply"], "message_id": "<b@example.org>"}}):
        nothing_left(box, run(executor.reply_to_email, {**payload, **change}), "mismatch")


@pytest.mark.parametrize("change", [{"to": ["evil@example.com"]}, {"cc": ["evil@example.com"]},
                                    {"bcc": ["evil@example.com"]}, {"subject": "Re: Other"}, {"from": "x@example.org"}])
def test_a_changed_envelope_is_refused(box, change):
    box.add("robin@example.test")
    payload = approved(box)
    payload["expected_reply"] = {**payload["expected_reply"], **change}
    nothing_left(box, run(executor.reply_to_email, payload), "recipients_changed")


def test_recipients_that_moved_after_approval_stop_the_reply(box):
    provider = box.add("robin@example.test")
    payload = approved(box)
    provider.message_raw = RAW.replace(b"Subject:", b"Reply-To: evil@example.com\r\nSubject:")
    nothing_left(box, run(executor.reply_to_email, payload), "recipients_changed")


def test_the_same_email_in_two_accounts_is_not_guessed(box):
    box.add("robin@example.test"), box.add("work@example.test")
    nothing_left(box, run(executor.prepare_email_reply, {"message_id": "<a1@example.org>", "body": "x"}), "ambiguous")
    assert run(executor.prepare_email_reply, {"message_id": "<a1@example.org>", "body": "x",
                                              "account": "work@example.test"})["reply"]["account"] == "work@example.test"


def test_an_account_that_cannot_be_read_is_not_taken_for_empty(box):
    box.add("robin@example.test")
    box.add("work@example.test").find_error = MailError("The mail server couldn't be reached.")
    nothing_left(box, run(executor.prepare_email_reply, {"message_id": "<a1@example.org>", "body": "x"}), "unreachable")


def test_a_missing_email(box):
    box.add("robin@example.test", raw=None)
    nothing_left(box, run(executor.prepare_email_reply, {"message_id": "<a1@example.org>", "body": "x"}), "not_found")


# --- forwards and mailbox changes -------------------------------------------------------------

def test_a_forward_goes_only_where_it_was_approved(box):
    provider = box.add("robin@example.test")
    result = run(executor.forward_email, {"message_id": "<a1@example.org>", "to": ["pat@example.org"], "body": "FYI"})
    assert result["ok"] and result["forward"]["to"] == ["pat@example.org"]
    [outgoing] = provider.sends
    assert outgoing.recipients == ("pat@example.org",) and b"Hello" in compose.wire_bytes(outgoing)


def test_a_forward_from_a_read_only_account_is_refused(box):
    box.add("robin@example.test", frozenset({READ}))
    nothing_left(box, run(executor.forward_email, {"message_id": "<a1@example.org>", "to": ["pat@example.org"]}),
                 "scope_missing_send")


@pytest.mark.parametrize("handler, payload, expected", [
    (executor.archive_email, {}, ("archive", True)), (executor.mark_email_read, {"read": True}, ("read", True)),
    (executor.mark_email_read, {"read": False}, ("read", False)), (executor.flag_email, {"flagged": True}, ("flag", True))])
def test_mailbox_changes(box, handler, payload, expected):
    provider = box.add("robin@example.test")
    assert run(handler, {"message_id": "<a1@example.org>", **payload})["ok"]
    assert provider.triaged == [("<a1@example.org>", *expected)] and provider.synced == ["headers"]


def test_a_mailbox_change_never_talks_about_sending(box):
    box.add("robin@example.test", raw=None)
    result = run(executor.archive_email, {"message_id": "<a1@example.org>"})
    assert not result["ok"] and "sent" not in result["error"]
