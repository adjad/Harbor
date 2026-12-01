"""email_triage names the Mail account when Harbor's cached copy of the message says
which one holds it, the way the reply path does; never when it can't tell. The app
refuses a Message-ID that more than one account holds unless the account is named.
Synthetic mail only; the app bridge is a fake."""
from __future__ import annotations

import asyncio

import pytest

from service.tools import action_tools, email_tools

FS, RS = email_tools._RAW_FS, email_tools._RAW_RS


def _raw(*rows):
    # Current 10-field raw record: ts, read flag, account, native account ID,
    # sender, to, subject, Message-ID, body, cc.
    return RS.join(FS.join(["1767000000", "U", account, account_id, "Ann <ann@example.test>",
                            "me@example.test", "Lunch", mid, "See you", ""])
                   for account, account_id, mid in rows)


@pytest.fixture
def sent(monkeypatch):
    calls = []

    async def fake(operation, payload, *args, **kwargs):
        calls.append((operation, payload))
        return {"ok": True}

    monkeypatch.setattr(action_tools, "app_request", fake)
    return calls


def test_one_account_is_named(monkeypatch, sent):
    monkeypatch.setattr(email_tools, "_swift_raw", _raw(("Work", "mail:ACCT-1", "m1@example.test"),
                                                        ("Home", "mail:ACCT-2", "m2@example.test")))
    assert asyncio.run(action_tools.email_triage("<M1@example.test>", "mark_read")) == "Marked as read."
    assert sent == [("mark_email_read", {"message_id": "<M1@example.test>", "read": True,
                                         "account": "Work", "account_id": "mail:ACCT-1"})]


def test_two_accounts_or_none_send_the_message_id_alone(monkeypatch, sent):
    monkeypatch.setattr(email_tools, "_swift_raw", _raw(("Work", "mail:ACCT-1", "m1@example.test"),
                                                        ("Home", "mail:ACCT-2", "m1@example.test")))
    asyncio.run(action_tools.email_triage("m1@example.test", "archive"))
    asyncio.run(action_tools.email_triage("unknown@example.test", "flag"))
    assert sent == [("archive_email", {"message_id": "m1@example.test"}),
                    ("flag_email", {"message_id": "unknown@example.test", "flagged": True})]


def test_an_old_record_without_an_account_id_names_the_account_only(monkeypatch, sent):
    old = FS.join(["1767000000", "R", "Work", "Ann", "me@example.test", "Lunch", "m3@example.test", "Hi"])
    monkeypatch.setattr(email_tools, "_swift_raw", old)
    asyncio.run(action_tools.email_triage("m3@example.test", "unflag"))
    assert sent == [("flag_email", {"message_id": "m3@example.test", "flagged": False, "account": "Work"})]
