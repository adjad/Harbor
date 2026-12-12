"""Linux: who a name means when no contact has it, texting or emailing oneself, and the sentences
the reply tasks, contact tools and drafts say there. The Mac says what it always did.
All people and mail are invented."""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from service import gmail_source as G
from service import hostplatform
from service.providers.contacts import correspondents
from service.providers.mail import wording
from service.tasks import reply_engine, source_readers
from service.tasks.references import SourceRef
from service.tools import action_tools as A
from service.tools import imessage_tools
from service.tools.registry import REGISTRY
from tests import test_typed_email_reply as typed_replies
from tests.test_typed_email_reply import stores  # noqa: F401 - a fixture


@pytest.fixture(params=[True, False], ids=["linux", "mac"])
def linux(request, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", request.param)
    return request.param


@pytest.fixture
def people(monkeypatch):
    monkeypatch.setattr(imessage_tools, "_name_handles", {"saved person": ["saved@example.com"]})
    monkeypatch.setattr(correspondents, "_received_rows",
                        lambda: [(3.0, "Mallory", "Mallory <mallory@example.net>")])
    monkeypatch.setattr(correspondents, "_identities", lambda: set())
    sent = [{"ts": 1, "to": "Dana Reed <dana@example.com>"}, {"ts": 2, "to": "Dana Cole <cole@example.org>"},
            {"ts": 3, "to": "Priya <priya@example.com>"}]
    monkeypatch.setattr(G, "sent_rows", lambda: sent)


def test_one_person_written_to_is_asked_about_never_used(linux, people):
    handle, problem = A._resolve_recipient("Priya", want_email=True)
    assert handle == ""
    assert ("priya@example.com" in problem) is linux
    if linux:
        assert problem.question == ("I don't have a saved contact for Priya. "
                                    "Did you mean Priya <priya@example.com>?")


def test_several_are_all_named(linux, people):
    handle, problem = A._resolve_recipient("Dana", want_email=True)
    assert handle == "" and ("cole@example.org" in problem and "dana@example.com" in problem) is linux


def test_someone_who_only_wrote_in_is_never_offered(linux, people):
    handle, problem = A._resolve_recipient("Mallory", want_email=True)
    assert handle == "" and "mallory@example.net" not in problem


def test_a_saved_contact_comes_first_and_texts_never_use_mail(linux, people):
    assert A._resolve_recipient("saved person", want_email=True) == ("saved@example.com", "")
    handle, problem = A._resolve_recipient("Priya")
    assert handle == "" and "priya@example.com" not in problem


def test_oneself(linux, people, monkeypatch):
    from service.memory import identity
    from service.tools import self_send
    monkeypatch.setattr(self_send, "named_self", lambda: True)
    monkeypatch.setattr(identity, "user_emails", lambda: ["sam@example.com"])
    assert A._resolve_recipient("me", want_email=True) == ("sam@example.com", "")
    handle, problem = A._resolve_recipient("me")
    if linux:
        assert handle == "" and problem.question == "I don't know your own phone number. What number should I use?"
        assert "@" not in problem
    else:
        assert (handle, problem) == ("sam@example.com", "")


def test_sentences(linux):
    assert reply_engine._sent_place() == ("your Sent mail" if linux else "Mail")
    assert reply_engine._may_have_gone() == (f" {wording.MAY_HAVE_GONE}" if linux else "")
    batch = source_readers.MailReader([], available=False).candidates(
        SourceRef(kind="email", query="plans"), now=datetime(2026, 12, 11, 9))
    assert ("Refresh Mail" in batch.reason) is not linux and "Nothing was sent." in batch.reason


def test_contact_tools_never_name_apples_app_on_linux(linux):
    try:
        wording.apply()
        for name in ("contact_dates", "manage_contacts"):
            assert ("Contacts.app" in REGISTRY[name].description) is not linux
    finally:
        wording.restore()
    assert "Contacts.app" in REGISTRY["manage_contacts"].description


@pytest.mark.parametrize("there", [True, False])
def test_messages_are_asked_again_once_email_can_be_sent(monkeypatch, there):
    from service.linux import capabilities
    from service.linux.features import mail
    from service.providers.mail import connect, executor
    order = []
    monkeypatch.setattr(capabilities, "features", lambda: {"messages": SimpleNamespace()} if there else {})
    monkeypatch.setattr(capabilities, "changed", lambda area=None: order.append(area))
    monkeypatch.setattr(capabilities, "background", lambda coro, name: coro.close())
    monkeypatch.setattr(executor, "register", lambda checks=None: order.append("registered"))
    monkeypatch.setattr(connect, "register", lambda: None)
    mail.start(None)
    assert order == (["registered", "messages"] if there else ["registered"])


# --- which account a new email goes out from ------------------------------------------------------

MAIL = {"to": "dana@example.com", "subject": "Lunch", "body": "Noon?"}


@pytest.fixture
def senders(monkeypatch):
    from service.providers.mail import accounts
    from service.providers.mail.base import READ, SEND, Account
    box = SimpleNamespace(have={a: Account(a, "imap", frozenset({READ, SEND}))
                                for a in ("sam@example.com", "work@example.org")}, chosen="sam@example.com", sent=[])
    monkeypatch.setattr(accounts, "everyone", lambda: dict(box.have))
    monkeypatch.setattr(accounts, "default_sender", lambda: box.have.get(box.chosen))

    async def request(kind, payload, **_):
        box.sent.append((kind, payload))
        return {"ok": True, "status": "succeeded", "dispatch_started": True}
    monkeypatch.setattr(A, "app_request", request)
    return box


def test_the_card_names_the_sender_and_a_later_choice_cant_move_it(linux, senders):
    import asyncio
    args, problem = A.prepare_send_recipient(REGISTRY["send_email"], dict(MAIL))
    card = A.confirm_preview("send_email", args)
    assert not problem and card.startswith("From: sam@example.com\nTo: dana@example.com\n") is linux
    assert linux or args == MAIL
    senders.chosen = "work@example.org"
    asyncio.run(A.send_email(**args))
    [(kind, payload)] = senders.sent
    assert kind == "send_email" and payload.get("account") == ("sam@example.com" if linux else None)


def test_a_model_cannot_choose_the_sender(linux, senders):
    import asyncio

    from service.tools import registry
    forged = {**MAIL, "sent_from": "work@example.org"}
    assert registry._validate_args(REGISTRY["send_email"], forged, host_bound=True)
    assert "work@" not in A.confirm_preview("send_email", forged)
    asyncio.run(A.send_email(**forged))
    if not linux:
        assert "account" not in senders.sent[0][1]
    else:
        assert senders.sent == []
        args, _ = A.prepare_send_recipient(REGISTRY["send_email"], forged)
        assert args["sent_from"] == "sam@example.com" and not registry._validate_args(
            REGISTRY["send_email"], args, host_bound=True)


def test_no_card_when_no_account_can_send_or_none_is_chosen(linux, senders):
    senders.chosen = ""
    _, problem = A.prepare_send_recipient(REGISTRY["send_email"], dict(MAIL))
    assert ("Choose which one" in (problem or "")) is linux
    senders.have.clear()
    _, problem = A.prepare_send_recipient(REGISTRY["send_email"], dict(MAIL))
    assert ("No connected email account" in (problem or "")) is linux and not senders.sent


def test_an_account_removed_after_the_card_sends_nothing(monkeypatch, senders):
    import asyncio

    from service.providers.mail import executor
    from tests.fakes.linux_action import action
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    del senders.have["sam@example.com"]
    senders.chosen = "work@example.org"
    async def go():
        with action():
            return await executor.send_email({"to": ["dana@example.com"], "subject": "x", "body": "y",
                                              "account": "sam@example.com"})
    out = asyncio.run(go())
    assert out["status"] == "not_attempted" and "isn't connected" in out["error"]


def test_a_typed_reply_already_attempted_says_it_may_have_gone(linux, stores):  # noqa: F811
    plan = asyncio.run(typed_replies.ready(stores)).plan
    assert stores[0].claim_effect_call(plan.id, f"task_{plan.id}_{plan.steps[0].id}_{plan.revision}",
                                       revision=plan.revision)
    for words, event in (("retry", "duplicate_blocked"), ("cancel", "cancellation_too_late")):
        said = typed_replies.turn(stores, words, typed_replies.reader(typed_replies.row()))
        assert said.event == event
        assert (wording.MAY_HAVE_GONE in said.response) is linux and ("Check Mail" in said.response) is not linux
