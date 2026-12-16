"""The approval card names the address an email goes out from when it is an alias, not the
account's own address: new email, scheduled email, reply and forward (service/tools/action_tools.py
confirm_preview, service/tasks/reply_contract.py preview). Every address is invented; nothing is
sent and no account is read."""
from __future__ import annotations

import json

import pytest

from service import hostplatform
from service.tools import action_tools as A
from service.tools.registry import host_bound_arg

ACCOUNT = "sam@example.org"
ALIAS = "sam.lee@example.net"


@pytest.fixture(autouse=True)
def linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)


def outgoing(preview: str) -> list[str]:
    """The card's lines from the one naming what is sent on: the email itself comes after."""
    lines = preview.split("\n\n", 1)[0].splitlines()
    return lines


def test_a_new_email_names_its_from(monkeypatch):
    card = A.confirm_preview("send_email", {"to": "lee@example.org", "subject": "Hi", "body": "Plain words.",
                                            "sent_from": host_bound_arg(ALIAS)})
    assert outgoing(card)[:2] == [f"From: {ALIAS}", "To: lee@example.org"]


def test_a_scheduled_email_names_its_from():
    card = A.confirm_preview("schedule_send", {"channel": "email", "to": "lee@example.org", "when": "",
                                               "subject": "Hi", "body": "Plain words.",
                                               "sent_from": host_bound_arg(ALIAS)})
    assert f"From: {ALIAS}\nTo: lee@example.org" in card


def test_a_reply_names_its_from():
    envelope = {"message_id": "<m1@example.org>", "account": ACCOUNT, "account_id": ACCOUNT, "from": ALIAS,
                "to": ["lee@example.org"], "cc": [], "bcc": [], "subject": "Re: Hi", "content": "Thanks."}
    card = A.confirm_preview("reply_to_email", {"message_id": "<m1@example.org>", "body": "Thanks.",
                                                "expected_reply": envelope})
    assert f"Account: {ACCOUNT}" in card and f"From: {ALIAS}" in card


def _forward(sent_as: str) -> dict:
    return {"message_id": "<m1@example.org>", "to": "lee@example.org", "expected_forward": host_bound_arg(json.dumps(
        {"message_id": "<m1@example.org>", "provider_id": "7", "account": ACCOUNT, "from": sent_as,
         "to": ["lee@example.org"], "subject": "Hi", "sender": "Kim <kim@example.org>", "date": "", "files": [],
         "fingerprint": "0" * 64}))}


def test_a_forward_names_its_from_when_it_goes_as_an_alias():
    lines = A.confirm_preview("forward_email", _forward(ALIAS)).splitlines()
    out = lines.index("To: lee@example.org")
    assert lines[out - 1] == f"From: {ALIAS}"
    assert "From: Kim <kim@example.org>" in lines          # the email being forwarded, as before


def test_a_forward_from_the_account_itself_adds_no_second_from():
    lines = A.confirm_preview("forward_email", _forward(ACCOUNT)).splitlines()
    assert [line for line in lines if line.startswith("From: ")] == ["From: Kim <kim@example.org>"]
