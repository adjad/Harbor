"""Mail actions done inside the service (service/providers/mail/executor.py): the right
account, only what was approved, one attempt, and an honest answer about the outcome."""
from __future__ import annotations

import asyncio

import pytest

from service.linux import executors
from service.providers.mail import accounts, compose, executor, parse
from service.providers.mail.base import (MODIFY, READ, SEND, SUCCEEDED, Account, Commit, MailError, MessageGone,
                                         SendResult, not_attempted, unknown)
from tests.fakes.linux_action import action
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
        self.twins: list[bytes] = []            # other emails here with the same Message-ID
        self.fetched: list[str] = []
        self.behave_raw = None                  # async () -> None, before a message is handed over

    async def find(self, rfc_id):
        if self.find_error:
            raise self.find_error
        return parse.gmail_shape(self.message_raw, id="7", ts=1_700_000_000) if self.message_raw else None

    exact_raw = True

    async def copies(self, rfc_id):
        if self.find_error:
            raise self.find_error
        return [] if self.message_raw is None else [str(7 + n) for n in range(1 + len(self.twins))]

    async def raw(self, message_id, limit):
        self.fetched.append(message_id)
        if self.behave_raw:
            await self.behave_raw()
        found = [self.message_raw, *self.twins]
        if message_id == "7" and self.message_raw is None or int(message_id) - 7 >= len(found):
            raise MessageGone()
        return found[int(message_id) - 7]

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
    monkeypatch.setattr(executor, "holders", lambda _id: [])
    return made


def run(handler, payload):
    async def go():
        with action():              # the action a send runs in; nobody gives up on it here
            result = await handler(payload)
        await asyncio.sleep(0)                  # the refresh after it starts
        return result
    return asyncio.run(go())


NEW = {"to": ["a@example.org"], "cc": [], "subject": "Hi", "body": "Hello", "account": "robin@example.test"}
FORWARD = {"message_id": "<a1@example.org>", "to": ["pat@example.org"], "body": "FYI"}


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
    assert "Choose which one" in executor.new_mail_sender()
    box.default = "work@example.test"
    assert executor.new_mail_sender().address == "work@example.test"


@pytest.mark.parametrize("account", [None, "", "  "])
def test_an_email_whose_account_nobody_was_shown_never_goes_from_a_default(box, account):
    box.add("robin@example.test")
    box.default = "robin@example.test"
    nothing_left(box, run(executor.send_email, {**NEW, "account": account}), "no_account")


def test_a_chosen_sender_that_cannot_send_is_never_swapped_for_another(box):
    box.add("robin@example.test"), box.add("work@example.test", auth_expired=True)
    box.default = "work@example.test"
    assert "Choose which one" in executor.new_mail_sender()
    nothing_left(box, run(executor.send_email, {**NEW, "account": "work@example.test"}), "signin_expired")


def test_read_only_and_unknown_accounts_cannot_send(box):
    box.add("robin@example.test", frozenset({READ}))
    assert isinstance(executor.new_mail_sender(), str)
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


async def _refused_after_the_line(_outgoing, commit):
    commit.begin()
    return not_attempted("No.", "refused")


@pytest.mark.parametrize("behave, status", [
    (_hang_before, "not_attempted"), (_hang_after, "unknown"), (_raise_before, "not_attempted"),
    (_raise_after, "unknown"), (_says_yes_without_the_line, "unknown"), (_refuses, "not_attempted"),
    (_unsure, "unknown"), (_refused_after_the_line, "unknown")])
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
        with action():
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

TWIN = RAW.replace(b"Dana <dana@example.org>", b"Mallory <mallory@example.com>").replace(b"Hello", b"Pay me")


def card(**more) -> dict:
    """What an approved forward hands over: the card is made first, as the app does it."""
    made = {**FORWARD, **more}
    sealed = asyncio.run(executor.prepare_forward(made["message_id"], made["to"]))
    assert isinstance(sealed, dict), sealed
    return {**made, "expected_forward": sealed}


def test_a_forward_goes_only_where_it_was_approved(box):
    provider = box.add("robin@example.test")
    payload = card()
    assert provider.sends == []
    result = run(executor.forward_email, payload)
    assert result["ok"] and result["forward"] == {"message_id": "<a1@example.org>", "to": ["pat@example.org"]}
    [outgoing] = provider.sends
    assert outgoing.recipients == ("pat@example.org",) and b"Hello" in compose.wire_bytes(outgoing)


def test_a_forward_nobody_approved_is_refused(box):
    box.add("robin@example.test")
    payload = card()
    for change in ({"expected_forward": None}, {"to": ["evil@example.com"]}, {"message_id": "<b@example.org>"},
                   {"expected_forward": {**payload["expected_forward"], "to": ["evil@example.com"]}},
                   {"expected_forward": {**payload["expected_forward"], "fingerprint": ""}}):
        nothing_left(box, run(executor.forward_email, {**payload, **change}), "mismatch")


def test_another_email_with_the_same_id_gets_no_card(box):
    box.add("robin@example.test").twins = [TWIN]
    said = asyncio.run(executor.prepare_forward("<a1@example.org>", ["pat@example.org"]))
    assert "different emails that carry the same ID" in said and "othing was sent" in said


def test_another_email_with_the_same_id_that_comes_later_is_never_forwarded(box):
    provider = box.add("robin@example.test")
    payload = card()
    provider.twins, provider.fetched = [TWIN], []
    assert run(executor.forward_email, payload)["ok"]
    assert provider.fetched == ["7"] and b"Pay me" not in compose.wire_bytes(provider.sends[0])


@pytest.mark.parametrize("other", [
    TWIN, RAW.replace(b"Hello", b"Hullo"), RAW.replace(b"Lunch", b"Dinner"), RAW.replace(b"dana@", b"dina@")])
@pytest.mark.parametrize("exact", [True, False])
def test_an_email_that_is_not_the_one_on_the_card_is_never_forwarded(box, other, exact):
    provider = box.add("robin@example.test")
    provider.exact_raw = exact
    payload = card()
    provider.message_raw = other
    nothing_left(box, run(executor.forward_email, payload), "changed")


def test_a_changed_attachment_is_noticed():
    def mail(data, name="plan.pdf"):
        return (RAW.split(b"\r\n\r\n")[0] + b"\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=x\r\n\r\n"
                b"--x\r\nContent-Type: text/plain\r\n\r\nHello\r\n--x\r\nContent-Type: application/pdf\r\n"
                b"Content-Disposition: attachment; filename=" + name.encode()
                + b"\r\nContent-Transfer-Encoding: base64\r\n\r\n" + data + b"\r\n--x--\r\n")
    said = {compose.content_digest(m) for m in (mail(b"QUJD"), mail(b"QUJE"), mail(b"QUJD", "other.pdf"))}
    assert len(said) == 3
    assert compose.content_digest(b"Received: by somewhere\r\n" + mail(b"QUJD")) == compose.content_digest(mail(b"QUJD"))


def test_two_copies_of_one_email_are_one_email(box):
    box.add("robin@example.test").twins = [b"Received: by another server\r\n" + RAW]
    assert run(executor.forward_email, card())["ok"]


def test_an_email_gone_since_the_card_is_not_forwarded(box):
    provider = box.add("robin@example.test")
    payload = card()
    provider.message_raw = None
    nothing_left(box, run(executor.forward_email, payload), "not_found")


def test_a_card_names_the_email_its_files_and_its_account(box):
    raw = (RAW.split(b"\r\n\r\n")[0] + b"\r\nDate: Thu, 10 Dec 2026 09:00:00 +0000\r\nMIME-Version: 1.0\r\n"
           b"Content-Type: multipart/mixed; boundary=x\r\n\r\n--x\r\nContent-Type: text/plain\r\n\r\nHi\r\n"
           b"--x\r\nContent-Type: application/pdf; name=plan.pdf\r\nContent-Disposition: attachment; filename=plan.pdf\r\n"
           b"\r\nX\r\n--x--\r\n")
    box.add("robin@example.test", raw=raw)
    sealed = card()["expected_forward"]
    assert (sealed["account"], sealed["from"], sealed["subject"], sealed["files"]) == (
        "robin@example.test", "robin@example.test", "Lunch", ["plan.pdf"])
    assert sealed["sender"] == "Dana <dana@example.org>" and sealed["date"].startswith("Thu, 10 Dec 2026")


def test_no_card_when_the_account_is_not_certain(box):
    box.add("robin@example.test"), box.add("work@example.test")
    ask = lambda: asyncio.run(executor.prepare_forward("<a1@example.org>", ["pat@example.org"]))  # noqa: E731
    assert "more than one" in ask()
    box.providers["work@example.test"].find_error = MailError("The mail server couldn't be reached.")
    assert "couldn't be reached" in ask()
    box.providers["work@example.test"].find_error = None
    for provider in box.providers.values():
        provider.message_raw = None
    assert isinstance(ask(), str)
    assert box.sends() == []


def test_a_forward_too_large_to_send_gets_no_card(box, monkeypatch):
    """Its size as it would go out, with the note: the original alone still fits."""
    box.add("robin@example.test")
    ask = lambda note: asyncio.run(executor.prepare_forward("<a1@example.org>", ["pat@example.org"], note))  # noqa: E731
    built = compose.forward(box.everyone["robin@example.test"], parse.gmail_shape(RAW, id="7", ts=0.0), RAW,
                            to=["pat@example.org"], note="")
    monkeypatch.setattr(compose, "MAX_SEND_BYTES", len(compose.wire_bytes(built)) + 200)
    assert isinstance(ask(""), dict) and isinstance(ask("FYI"), dict)
    said = ask("word " * 100)
    assert isinstance(said, str) and "larger than" in said and "nothing was sent" in said
    assert box.sends() == []


def test_a_forward_from_a_read_only_account_is_refused(box):
    box.add("robin@example.test")
    payload = card()
    box.add("robin@example.test", frozenset({READ}))
    nothing_left(box, run(executor.forward_email, payload), "scope_missing_send")
    assert "isn't allowed to send" in asyncio.run(executor.prepare_forward("<a1@example.org>", ["pat@example.org"]))


# --- nothing starts after the person was answered -------------------------------------------------

def ask_outbox(monkeypatch, kind, payload, timeout, after=0.0):
    """Through the real outbox, which gives up after `timeout`; then `after` seconds more."""
    from service import hostplatform
    from service.assistant import outbox
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(executors, "_handlers", {})
    executor.register()

    async def go():
        answer = await outbox.request(kind, payload, timeout)
        await asyncio.sleep(after)
        return answer
    return asyncio.run(go())


@pytest.mark.parametrize("kind", ["send_email", "reply_to_email", "forward_email"])
def test_a_slow_send_never_starts_once_the_outbox_gave_up(box, monkeypatch, kind):
    provider = box.add("robin@example.test")
    begun = []

    async def slow(_outgoing, commit):
        await asyncio.sleep(0.15)
        begun.append(commit.begin())
        return SendResult(SUCCEEDED) if begun[-1] else not_attempted("Given up.", "timeout")
    provider.behave = slow
    payload = {"send_email": NEW, "reply_to_email": None, "forward_email": None}[kind] or (
        approved(box) if kind == "reply_to_email" else card())
    answer = ask_outbox(monkeypatch, kind, payload, 0.05, 0.4)
    assert answer["status"] == "not_attempted" and begun == [False]


def test_a_forward_still_fetching_when_the_outbox_gave_up_never_starts(box, monkeypatch):
    provider = box.add("robin@example.test")
    payload = card()
    begun = []

    async def send(_outgoing, commit):
        begun.append(commit.begin())
        return SendResult(SUCCEEDED) if begun[-1] else not_attempted("Given up.", "timeout")
    provider.behave, provider.behave_raw = send, lambda: asyncio.sleep(0.15)
    assert ask_outbox(monkeypatch, "forward_email", payload, 0.05, 0.4)["status"] == "not_attempted"
    assert True not in begun


def test_a_send_that_had_begun_when_the_outbox_gave_up_is_unknown(box, monkeypatch):
    async def slow(_outgoing, commit):
        assert commit.begin()
        await asyncio.sleep(0.15)
        return SendResult(SUCCEEDED)
    provider = box.add("robin@example.test")
    provider.behave = slow
    assert ask_outbox(monkeypatch, "send_email", NEW, 0.05, 0.4)["status"] == "unknown" and len(provider.sends) == 1


def test_a_send_outside_an_action_is_refused(box):
    """Nobody could take it back, so nothing goes."""
    box.add("robin@example.test")
    with pytest.raises(RuntimeError):
        asyncio.run(executor.send_email(NEW))
    assert box.sends() == []


def test_a_send_never_starts_once_whoever_asked_has_stopped(box, monkeypatch):
    from service import hostplatform
    from service.assistant import outbox
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(executors, "_handlers", {})
    executor.register()
    begun = []

    async def slow(_outgoing, commit):
        await asyncio.sleep(0.1)
        begun.append(commit.begin())
        return not_attempted("Given up.", "timeout")
    box.add("robin@example.test").behave = slow

    async def go():
        asking = asyncio.ensure_future(outbox.request("send_email", NEW, 5))
        await asyncio.sleep(0.03)
        asking.cancel()
        await asyncio.wait({asking})
        await asyncio.sleep(0.3)
    asyncio.run(go())
    assert begun == [False]


def test_the_same_send_goes_when_somebody_still_waits(box, monkeypatch):
    box.add("robin@example.test")
    assert ask_outbox(monkeypatch, "send_email", NEW, 5)["status"] == "succeeded"


def test_a_send_stops_itself_before_the_outbox_gives_up():
    from service.assistant import outbox
    assert executor.START_WITHIN_S + 4 < outbox.DEFAULT_TIMEOUT_S


@pytest.mark.parametrize("kind", ["send_email", "reply_to_email", "forward_email"])
def test_a_send_that_cannot_start_in_time_says_nothing_was_sent_and_never_starts(box, monkeypatch, kind):
    """Mail's own limit runs out while the outbox still waits. (A scheduled email's is in
    test_linux_mail_scheduled.py, the daily plan's in test_day_plan_email.py.)"""
    provider = box.add("robin@example.test")
    payload = {"send_email": NEW}.get(kind) or (approved(box) if kind == "reply_to_email" else card())
    monkeypatch.setattr(executor, "START_WITHIN_S", 0.05)
    late = []

    async def slow(_outgoing, commit):
        await asyncio.sleep(0.3)
        late.extend([commit.begin(), executors.start().begin()])
        return SendResult(SUCCEEDED)
    provider.behave = slow
    answer = ask_outbox(monkeypatch, kind, payload, 5, 0.5)
    assert answer["status"] == "not_attempted" and "nothing was sent" in answer["error"]
    assert late == [False, False]


def test_a_request_past_its_limit_can_never_begin():
    """Nothing else has given it up here: the time alone must stop it."""
    with action() as start:
        request = executor.Request()
        commit = Commit(request.wanted)
        request.end = executor.time.monotonic() - 0.001
        assert commit.begin() is False and commit.begun is False
        assert start.give_up() is True                  # proof that nothing started
    with action() as start:
        assert Commit(executor.Request().wanted).begin() is True and start.give_up() is False


def test_a_limit_that_runs_out_after_something_started_is_unknown(box, monkeypatch):
    """Only the action's own start check can say that nothing was sent."""
    monkeypatch.setattr(executor, "SEND_TIMEOUT_S", 0.1)

    async def slow(_outgoing, _commit):
        assert executors.start().begin()
        await asyncio.sleep(30)
    box.add("robin@example.test").behave = slow
    assert run(executor.send_email, NEW)["status"] == "unknown"           # mail's own answer
    assert ask_outbox(monkeypatch, "send_email", NEW, 5)["status"] == "unknown"


@pytest.mark.parametrize("never_left, status", [(True, "not_attempted"), (False, "unknown")])
def test_after_the_line_only_a_connection_never_made_is_proof(box, monkeypatch, never_left, status):
    async def lost(_outgoing, commit):
        assert commit.begin()
        return not_attempted("It couldn't be reached, so nothing was sent.", "unreachable", never_left=never_left)
    box.add("robin@example.test").behave = lost
    answer = ask_outbox(monkeypatch, "send_email", NEW, 5)
    assert answer["status"] == status and ("nothing was sent" in answer["error"]) is never_left


@pytest.mark.parametrize("begun", [False, True])
def test_a_send_that_breaks_is_unknown_only_after_it_began(box, monkeypatch, begun):
    """An error that escapes a send before begin() is proof that nothing left; after, it isn't."""
    box.add("robin@example.test")

    async def breaks(event):
        if begun:
            executors.begin()
        raise ValueError("invented fault")
    monkeypatch.setitem(executor.HANDLERS, "send_email", breaks)
    answer = ask_outbox(monkeypatch, "send_email", NEW, 5)
    assert answer["status"] == ("unknown" if begun else "not_attempted"), answer
    if not begun:
        assert "nothing was sent" in answer["error"]


def test_every_send_declares_that_it_begins_and_nothing_else_does(monkeypatch):
    said = {}
    monkeypatch.setattr(executors, "register", lambda kind, _handler, calls_begin=False, can_run=None: said.update({kind: calls_begin}))
    executor.register()
    assert {kind for kind, begins in said.items() if begins} == {"send_email", "reply_to_email", "forward_email"}


def test_a_send_that_began_in_time_is_waited_for(box, monkeypatch):
    monkeypatch.setattr(executor, "START_WITHIN_S", 0.05)

    async def slow(_outgoing, commit):
        assert commit.begin()
        await asyncio.sleep(0.2)
        return SendResult(SUCCEEDED)
    box.add("robin@example.test").behave = slow
    assert ask_outbox(monkeypatch, "send_email", NEW, 5)["status"] == "succeeded"


# --- mailbox changes ------------------------------------------------------------------------------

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
