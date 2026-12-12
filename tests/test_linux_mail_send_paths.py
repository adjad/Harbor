"""Linux: every way Harbor can come to send an email, and that each one's card names the account it
leaves from. The last test reads the code, so a new way in can't be added without being listed here.

  Ask, "email X"          agent/loop.py            settle_send          send_email
  Ask, "email X at 6"     agent/loop.py            settle_send          schedule_send
  Ask, "reply to this"    agent/loop.py            prepare_reply_args   reply_to_email
  Ask, "forward this"     agent/loop.py            settle_send          forward_email
  a typed task            tasks/executor.py        settle_mail_send     send_email, schedule_send
  a typed reply task      tasks/reply_engine.py    prepare_reply_args   reply_to_email
  a report by email       workflows/executor.py    settle_mail_send     send_email, schedule_send
  the Brief's replies     assistant/email_reply_api.py (sealed envelope; also proactive cards)
  a scheduled email       assistant/scheduler.py   the account in its queue row
  the daily plan email    assistant/day_plan_email.py the account reviewed when it was turned on

Only the mail provider is a stand-in. All people and mail are invented."""
from __future__ import annotations

import asyncio
import importlib.util
import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from service import hostplatform
from service.assistant import outbound_queue as Q
from service.linux import executors
from service.providers.mail import accounts, compose, executor
from service.providers.mail.base import READ, SEND, SUCCEEDED, Account, Commit, SendResult
from service.tools import action_tools as A
from service.tools import registry
from service.tools.registry import REGISTRY

SAM, WORK = "sam@example.com", "work@example.org"
DANA = "dana@example.com"
RAW = (b"From: Lee Park <lee@example.org>\r\nTo: sam@example.com\r\nSubject: Boat plan\r\n"
       b"Date: Thu, 10 Dec 2026 09:00:00 +0000\r\nMessage-ID: <a1@example.org>\r\n\r\nThe boat leaves at nine.\r\n")
_SPEC = importlib.util.spec_from_file_location(
    "linux_mail_feature_send_paths", Path(__file__).resolve().parents[1] / "service/linux/features/mail.py")
mail_feature = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mail_feature)
TWIN = RAW.replace(b"Lee Park <lee@example.org>", b"Mallory <mallory@example.net>").replace(b"The boat", b"The scam")


@pytest.fixture
def box(monkeypatch, tmp_path):
    made = SimpleNamespace(have={a: Account(a, "imap", frozenset({READ, SEND})) for a in (SAM, WORK)}, chosen=SAM,
                           sent=[], mail={SAM: [RAW], WORK: []}, queue=Q.OutboundQueue(tmp_path / "queue.db"))

    class Provider:
        exact_raw = True

        def __init__(self, address):
            self.address = address

        async def copies(self, _rfc_id):
            return [str(n) for n in range(len(made.mail[self.address]))]

        async def raw(self, message_id, _limit):
            return made.mail[self.address][int(message_id)]

        async def send(self, outgoing, commit: Commit):
            assert commit.begin()
            made.sent.append((self.address, outgoing))
            return SendResult(SUCCEEDED)

        async def sync(self, part):
            pass
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(accounts, "everyone", lambda: dict(made.have))
    monkeypatch.setattr(accounts, "default_sender", lambda: made.have.get(made.chosen))
    monkeypatch.setattr(accounts, "provider", Provider)
    monkeypatch.setattr(executor, "holders", lambda _id: [])
    monkeypatch.setattr(Q, "outbound_queue", made.queue)
    monkeypatch.setattr(executors, "_handlers", {})
    executor.register()
    # The safety policy refuses a tool this computer can't run (policy._unavailable_tool). Mail's
    # tools answer as the mail feature does for these accounts; the rest of Linux isn't under test.
    monkeypatch.setattr(hostplatform, "mac_only_reason", lambda tool: mail_feature.tools().get(tool, ""))
    return made


def later() -> str:
    return (datetime.now().astimezone() + timedelta(hours=2)).isoformat()


def approve(name, args, before=lambda: None):
    """The card Ask shows, what the person does meanwhile, then the approved call. (card, result)"""
    async def go():
        settled, problem = await A.settle_send(REGISTRY[name], args)
        if problem:
            return None, problem
        card = A.confirm_preview(name, settled)
        before()
        with A.human_reviewed_content():
            return card, await registry.run_tool(REGISTRY[name], settled)
    return asyncio.run(go())


# --- Ask ------------------------------------------------------------------------------------------

def test_a_new_email(box):
    card, result = approve("send_email", {"to": DANA, "subject": "Hi", "body": "Hello."},
                           lambda: setattr(box, "chosen", WORK))
    assert card.startswith(f"From: {SAM}\nTo: {DANA}") and result.startswith("Email sent")
    assert [(a, o.sender) for a, o in box.sent] == [(SAM, SAM)]


def test_an_email_no_card_named_an_account_for_is_not_sent(box, monkeypatch):
    """The tools stop by themselves; the mail code behind them refuses too (test_linux_mail_executor.py)."""
    async def never(*_a, **_k):
        raise AssertionError("it was handed over to be sent")
    monkeypatch.setattr(A, "app_request", never)
    for call in (A.send_email(to=DANA, subject="Hi", body="Hello."),
                 A.send_email(to=DANA, subject="Hi", body="Hello.", sent_from=SAM),
                 A.forward_email(message_id="<a1@example.org>", to=DANA),
                 A.schedule_send(channel="email", to=DANA, subject="Hi", body="Hello.", when=later())):
        result = asyncio.run(call)
        assert type(result) is registry._NotSentResult, result
    assert box.sent == [] and box.queue.pending() == []


def test_a_forward_shows_the_email_it_sends(box):
    card, result = approve("forward_email", {"message_id": "<a1@example.org>", "to": DANA, "note": "FYI."})
    assert card.startswith("Email: Boat plan\nFrom: Lee Park <lee@example.org>\nDate: Thu Dec 10, 2026")
    assert f"\nAccount: {SAM}\n" in card and f"\nTo: {DANA}" in card and result.startswith("Forwarded to")
    [(account, outgoing)] = box.sent
    assert account == SAM and b"The boat leaves at nine." in compose.wire_bytes(outgoing)


def test_a_second_email_with_the_same_id_is_never_the_one_forwarded(box):
    """What the audit did: the card showed one email, and another with its Message-ID was sent."""
    card, result = approve("forward_email", {"message_id": "<a1@example.org>", "to": DANA},
                           lambda: box.mail[SAM].append(TWIN))
    assert "Lee Park" in card and result.startswith("Forwarded to")
    assert b"scam" not in compose.wire_bytes(box.sent[0][1])
    box.sent.clear()
    card, result = approve("forward_email", {"message_id": "<a1@example.org>", "to": DANA})
    assert card is None and "same ID" in result and box.sent == []
    box.mail[SAM] = [RAW]
    card, result = approve("forward_email", {"message_id": "<a1@example.org>", "to": DANA},
                           lambda: box.mail.__setitem__(SAM, [TWIN]))
    assert "NOT sent" in result and "isn't the one you approved" in result and box.sent == []


def test_a_forward_too_large_with_its_note_gets_no_card(box, monkeypatch):
    monkeypatch.setattr(compose, "MAX_SEND_BYTES", 2500)
    asked = {"message_id": "<a1@example.org>", "to": DANA}
    card, result = approve("forward_email", {**asked, "note": "word " * 600})
    assert card is None and "NOT sent" in result and "larger than" in result and box.sent == []
    card, result = approve("forward_email", {**asked, "note": "FYI."})
    assert card and result.startswith("Forwarded to")


def test_a_forward_whose_account_is_unknown_gets_no_card(box):
    box.mail[SAM] = []
    card, result = approve("forward_email", {"message_id": "<a1@example.org>", "to": DANA})
    assert card is None and "NOT sent" in result


def test_an_alias_a_forward_goes_out_under_is_on_its_card(box):
    box.have[SAM] = Account(SAM, "imap", frozenset({READ, SEND}), aliases=("sammy@example.com",))
    box.mail[SAM] = [RAW.replace(b"To: sam@", b"To: sammy@")]
    card, _ = approve("forward_email", {"message_id": "<a1@example.org>", "to": DANA})
    assert f"\nAccount: {SAM} (as sammy@example.com)\n" in card and box.sent[0][1].sender == "sammy@example.com"


def test_a_model_cannot_supply_the_email_to_forward(box):
    forged = {"message_id": "<a1@example.org>", "to": DANA, "expected_forward": '{"account": "work@example.org"}'}
    assert registry._validate_args(REGISTRY["forward_email"], forged, host_bound=True)
    assert "nothing will be sent" in A.confirm_preview("forward_email", forged)
    assert WORK not in approve("forward_email", forged)[0]


# --- typed tasks ----------------------------------------------------------------------------------

def task(box, when=""):
    from service.tasks import executor as T
    from service.tasks.compiler import compile_email_send
    from service.tasks.models import StepPlan
    plan = compile_email_send("email mom saying I landed safely", now=datetime(2026, 9, 8, 10, 0))
    plan.resolved_recipient = {"address": DANA, "channel": "email", "name": "Dana"}
    plan.temporal.absolute_iso = when
    args = {"to": DANA, "subject": "Hi", "body": "Hello there."}
    plan.steps = [StepPlan(id="send", tool="schedule_send" if when else "send_email", max_calls=1, effect=True,
                           args={"channel": "email", "when": when, **args} if when else args)]
    plan.status = "running"
    cards = []

    async def confirm(action):
        cards.append(action["preview"])
        box.chosen = WORK                   # changed while the card is open
        return True

    async def emit(_event):
        pass
    return cards, asyncio.run(T.execute_task(plan, emit, SimpleNamespace(confirm=confirm)))


def test_a_typed_task_to_send_an_email(box):
    cards, done = task(box)
    assert cards[0].startswith(f"From: {SAM}\nTo: ") and done.status == "completed", done
    assert [a for a, _ in box.sent] == [SAM]


def test_a_typed_task_to_send_one_later(box):
    cards, done = task(box, when=later())
    assert cards[0].startswith(f"From: {SAM}\nTo: ") and done.status == "completed", done
    assert [Q.sender_of(row) for row in box.queue.pending()] == [SAM] and box.sent == []


def test_a_typed_task_with_no_account_shows_no_card(box):
    box.chosen = ""
    cards, done = task(box)
    assert cards == [] and done.status == "failed" and "Choose which one" in done.response and box.sent == []


# --- workflows ------------------------------------------------------------------------------------

def workflow(box, tmp_path, delivery="send"):
    from service.memory.store import SessionStore
    from service.workflows import executor as E
    from service.workflows.models import WorkflowPlan
    store = SessionStore(tmp_path / "sessions.db")
    sid = store.create_session()
    plan = WorkflowPlan(recipient=DANA, channel="email", delivery=delivery, artifact_text="The boat leaves at nine.",
                        artifact_provenance="verified_tool_receipt", status="running",
                        **({"when": later()} if delivery == "scheduled" else {}))
    store.save_workflow(sid, plan.to_dict())
    cards = []

    async def confirm(action):
        cards.append(action["preview"])
        box.chosen = WORK
        return True

    async def emit(_event):
        pass
    done = asyncio.run(E.execute_workflow(plan, emit, SimpleNamespace(confirm=confirm), store=store, session_id=sid))
    return cards, done


@pytest.mark.parametrize("delivery", ["send", "scheduled"])
def test_a_report_by_email(box, tmp_path, delivery):
    cards, done = workflow(box, tmp_path, delivery)
    assert len(cards) == 1 and f"\nFrom: {SAM}\n" in cards[0], (cards, done)
    if delivery == "send":
        assert [a for a, _ in box.sent] == [SAM]
    else:
        assert [Q.sender_of(row) for row in box.queue.pending()] == [SAM] and box.sent == []


def test_a_report_with_no_account_shows_no_card(box, tmp_path):
    box.chosen = ""
    cards, _done = workflow(box, tmp_path)
    assert cards == [] and box.sent == []


# --- replies, wherever they are tapped ------------------------------------------------------------

def test_every_reply_card_names_the_account(box, monkeypatch):
    from service.assistant import email_reply_api as R
    from service.proactive import prepare
    from service.providers.mail import parse
    from service.tasks.reply_contract import preview
    original = parse.gmail_shape(RAW, id="0", ts=0)
    envelope = compose.reply_envelope(box.have[SAM], original, "Sure", reply_all=False, message_id="<a1@example.org>")
    assert preview(envelope).startswith(f"Account: {SAM}\nFrom: {SAM}\n")
    # The Brief's composer, and a proactive card, which carries the email's own account.
    ref = {"account": SAM, "message_id": "<a1@example.org>"}
    monkeypatch.setattr(R, "_parse_ref", lambda _r: ref)
    monkeypatch.setattr(R, "_find_row", lambda _r: {"subject": "Boat plan"})
    monkeypatch.setattr(R, "_reply_recipient", lambda _row: ("lee@example.org", False))
    monkeypatch.setattr(R, "send_identity", lambda _r: (SAM, SAM))
    monkeypatch.setattr(R, "_predicted_envelope", lambda *_a: {**envelope, "content": ""})
    view = R.freeze_reply(ref)
    assert view["account"] == SAM and view["can_send"]
    assert '"account": item.get("account", "")' in Path(prepare.__file__).read_text()


# --- nothing leaves before begin(), by every kind of send ------------------------------------------

class Wire:
    """An SMTP server's side of a send, as smtp.py drives it. `log` also holds each begin()."""

    def __init__(self, at_data=lambda: None):
        self.log, self.at_data, self.esmtp_features, self.sock = [], at_data, {}, self

    def has_extn(self, _name):
        return False

    def mail(self, *_a):
        self.log.append("MAIL")
        return 250, b""

    def rcpt(self, _address):
        self.log.append("RCPT")
        return 250, b""

    def docmd(self, _command):
        self.log.append("DATA")
        self.at_data()
        return 354, b""

    def settimeout(self, _seconds):
        pass

    def sendall(self, _data):
        self.log.append("the email")

    def getreply(self):
        return 250, b""

    def close(self):
        pass


KINDS = ("new", "reply", "forward", "scheduled", "daily plan")


def send_one(kind, box, monkeypatch, store) -> str:
    """One approved send of this kind through its real path and outbox. Its own answer."""
    from service.assistant import outbox, scheduler
    ask = {"to": [DANA], "cc": [], "subject": "Hi", "body": "Hello.", "account": SAM}
    if kind == "new":
        return asyncio.run(outbox.request("send_email", ask, 5))["status"]
    if kind == "reply":
        mid = {"message_id": "<a1@example.org>", "body": "Sure"}
        made = asyncio.run(executor.prepare_email_reply(mid))["reply"]
        return asyncio.run(outbox.request("reply_to_email", {**mid, "account": SAM, "expected_reply": made}, 5))["status"]
    if kind == "forward":
        sealed = asyncio.run(executor.prepare_forward("<a1@example.org>", [DANA]))
        return asyncio.run(outbox.request("forward_email", {
            "message_id": "<a1@example.org>", "to": [DANA], "body": "", "expected_forward": sealed}, 5))["status"]
    if kind == "scheduled":
        box.queue.add(channel="email", recipient=DANA, body="Hello.", subject="Hi", when_ts=1.0, sender=SAM)
        [row] = box.queue.pending()
        box.queue._db.execute("UPDATE scheduled_sends SET when_ts=?", (datetime.now().timestamp() - 5,))
        asyncio.run(scheduler._fire_scheduled_sends())
        return {"sent": "succeeded", "failed": "not_attempted"}.get(box.queue.get(row["id"])["status"], "unknown")
    from tests import test_day_plan_email as D
    real, provider = outbox.request, accounts.provider
    daily = D._linux_daily(store, monkeypatch)
    monkeypatch.setattr(outbox, "request", real)
    monkeypatch.setattr(accounts, "provider", provider)
    store.enable(daily.preview()["token"], D.identity(daily.now), confirmed=True, now=daily.now)
    said = daily.fire()
    return "succeeded" if said == "submitted" else said


@pytest.fixture
def daily_store(tmp_path):
    from service.assistant.day_plan_email import EmailStore
    made = EmailStore(tmp_path / "daily" / "email.sqlite3", process="test-process")
    yield made
    made.close()


@pytest.fixture
def wire(box, monkeypatch):
    from service.assistant import hub
    from service.providers.mail import parse, smtp
    made = Wire()
    begin = executors.Start.begin

    def noted(self):
        went = begin(self)
        made.log.append("begin" if went else "refused")
        return went

    class Provider(accounts.provider):
        async def find(self, _rfc_id):
            return parse.gmail_shape(RAW, id="0", ts=0) if self.address == SAM else None

        async def send(self, outgoing, commit):
            return await smtp.send(Account(self.address, "imap", frozenset({SEND})), "", outgoing, commit)

    async def publish(_event, **_):
        pass
    monkeypatch.setattr(executors.Start, "begin", noted)
    monkeypatch.setattr(smtp, "_open", lambda *_a: made)
    monkeypatch.setattr(accounts, "provider", Provider)
    monkeypatch.setattr(hub, "publish", publish)
    return made


@pytest.mark.parametrize("kind", KINDS)
def test_begin_comes_right_before_the_email(kind, box, wire, monkeypatch, daily_store):
    assert send_one(kind, box, monkeypatch, daily_store) == "succeeded"
    assert wire.log == ["MAIL", "RCPT", "DATA", "begin", "the email"]


@pytest.mark.parametrize("kind", KINDS)
def test_one_given_up_at_the_last_moment_never_leaves(kind, box, wire, monkeypatch, daily_store):
    """The person is answered while the server is already waiting for the email."""
    def give_up():
        [action_id] = executors._starts
        assert executors.give_up(action_id) is True
    wire.at_data = give_up
    assert send_one(kind, box, monkeypatch, daily_store) == "not_attempted"
    assert wire.log == ["MAIL", "RCPT", "DATA", "refused"]


# --- the list above is all of it ------------------------------------------------------------------

ROOT = Path(hostplatform.__file__).parent


def files(pattern) -> set[str]:
    return {str(p.relative_to(ROOT)) for p in ROOT.rglob("*.py") if re.search(pattern, p.read_text(encoding="utf-8"))}


def test_only_the_listed_places_ask_for_an_email_to_be_sent():
    asked = files(r'(?:request|sender)\(\s*"(?:send_email|reply_to_email|forward_email)"')
    assert asked == {"tools/action_tools.py", "assistant/scheduler.py", "assistant/day_plan_email.py"}


def test_only_the_listed_places_run_a_tool():
    assert files(r"\brun_tool\(") - {"tools/registry.py"} == {
        "agent/loop.py",                # settle_send, prepare_reply_args
        "tasks/executor.py", "workflows/executor.py",               # settle_mail_send
        "vision.py",                    # only add_reminder and add_calendar_event (proposal_call)
        "workflows/reads.py",           # reads
    }
    assert files(r"\bsettle_send\(") == {"agent/loop.py", "tools/action_tools.py"}
    assert files(r"\bsettle_mail_send\(") == {"tasks/executor.py", "workflows/executor.py", "tools/action_tools.py"}
    assert files(r"\boutbound_queue\.add\(") == {"tools/action_tools.py"}
    assert files(r"\bsend_reviewed_reply\(") == {"assistant/email_reply_api.py", "proactive/executor.py"}
