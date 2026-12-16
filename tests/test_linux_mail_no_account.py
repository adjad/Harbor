"""Linux with no mailbox connected: the kind the Day, the Brief and Ask's fix button read.

A Mac learns "mail_not_configured" from its MailReader. Linux has none, so the mail code says it
itself while no account is listed in Harbor's Settings and no Google account is connected (one whose
sign-in is only locked counts as connected). The sentence names Harbor's Settings, never a Mac place.
Every address is invented; nothing is read from a real account.
"""
from __future__ import annotations

import re

import pytest

from service import gmail_source as G
from service import hostplatform
from service.providers.mail import accounts, wording
from service.tools import access_needed
from service.tools import email_tools as E

SENTENCE = "Connect an email account in Harbor's Settings, under Accounts."
MAC = re.compile(r"System Settings|Internet Accounts|Full Disk|Automation|Apple|\bMac\b|\bMail\b|notch")


@pytest.fixture
def box(monkeypatch):
    """Linux, no MailReader report, and three empty lists the test fills in."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    for name in ("_email_available", "_email_reason_kind", "_external_accounts"):
        monkeypatch.setattr(E, name, getattr(E, name))
    monkeypatch.setattr(E, "_email_available", None)
    monkeypatch.setattr(E, "_email_reason_kind", "")
    monkeypatch.setattr(E, "_external_accounts", {})
    lists = {"own": {}, "google": {}, "locked": {}}
    monkeypatch.setattr(accounts, "own", lambda: dict(lists["own"]))
    monkeypatch.setattr(G, "connected_accounts", lambda *a, **k: dict(lists["google"]))
    monkeypatch.setattr(G, "locked_accounts", lambda: dict(lists["locked"]))
    return lists


def test_no_mailbox_is_said_as_the_kind_the_day_and_brief_read(box):
    assert E.email_reason_kind() == "mail_not_configured"


@pytest.mark.parametrize("which", ["own", "google", "locked"])
def test_any_mailbox_even_a_locked_one_is_not_no_account(box, which):
    box[which]["sam@example.org"] = {} if which != "locked" else "Unlock your keyring."
    assert E.email_reason_kind() == ""


def test_a_look_that_fails_never_says_connect_an_account(box, monkeypatch):
    def broken():
        raise OSError("unreadable list")
    monkeypatch.setattr(accounts, "own", broken)
    assert E.email_reason_kind() == ""


def test_a_mailreader_report_wins(box, monkeypatch):
    # Only a Mac's MailReader reports; if one ever did, its own kind (or none) stands.
    monkeypatch.setattr(E, "_email_reason_kind", "mail_closed")
    assert E.email_reason_kind() == "mail_closed"
    monkeypatch.setattr(E, "_email_reason_kind", "")
    monkeypatch.setattr(E, "_email_available", True)
    assert E.email_reason_kind() == ""


def test_a_mac_never_looks_at_the_linux_lists(box, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(E, "_linux_no_mailbox", lambda: pytest.fail("looked on a Mac"))
    assert E.email_reason_kind() == ""
    monkeypatch.setattr(E, "_email_reason_kind", "mail_not_configured")
    assert E.email_reason_kind() == "mail_not_configured"


def test_the_linux_sentence_names_harbors_settings_and_is_noted(box):
    with access_needed.noting() as noted:
        fix = access_needed.need("email", "mail_not_configured")
    assert fix == SENTENCE and not MAC.search(fix)
    assert noted == [{"source": "email", "kind": "mail_not_configured"}]


def test_a_mac_keeps_its_own_sentence(box, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert access_needed.need("email", "mail_not_configured") == access_needed._HOW["mail_not_configured"]


def test_the_empty_inbox_answer_notes_the_fix_only_with_no_mailbox(box):
    with access_needed.noting() as noted:
        assert E._no_inbox_message() == wording.NO_ACCOUNT
    assert [n["kind"] for n in noted] == ["mail_not_configured"]
    # A Google account whose keyring is locked isn't read yet, but it is connected: no button.
    box["locked"]["sam@example.org"] = "Unlock your keyring."
    with access_needed.noting() as noted:
        E._no_inbox_message()
    assert noted == []


def test_the_day_marks_mail_unread_and_blocked(box, monkeypatch):
    from service.assistant import daily_workspace as W
    from service.assistant import scheduler
    from service.assistant import sync_status as S
    monkeypatch.setattr(scheduler, "_sync_status", {})
    monkeypatch.setattr(S, "source_status", lambda source: {"state": "ready", "reason": "",
                                                            "reason_kind": E.email_reason_kind()})
    evidence = {"email": dict(ready=True, records=[])}
    W._annotate_access(evidence, 0.0)
    assert evidence["email"]["ready"] is False and evidence["email"]["blocked"] == "mail_not_configured"
    box["own"]["sam@example.org"] = {}
    evidence = {"email": dict(ready=True, records=[])}
    W._annotate_access(evidence, 0.0)
    assert evidence["email"]["ready"] is True and "blocked" not in evidence["email"]
