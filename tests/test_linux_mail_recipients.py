"""Linux: who a name means when no contact has it, texting or emailing oneself, and the sentences
the reply tasks, contact tools and drafts say there. The Mac says what it always did.
All people and mail are invented."""
from __future__ import annotations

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
    monkeypatch.setattr(executor, "register", lambda: order.append("registered"))
    monkeypatch.setattr(connect, "register", lambda: None)
    mail.start(None)
    assert order == (["registered", "messages"] if there else ["registered"])
