"""The Brief's email composer never writes an old email's "today" as if it were
today. Every name, address and message here is invented."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from service.assistant import email_reply_api as api
from service.proactive import cycle, draft_context
from service.mail_mark import mark_drafted_body as _marked  # the drafted-by-Harbor line

TZ = "America/Chicago"
ME = "robin@example.edu"


def _row(days_ago):
    sent = datetime.fromtimestamp(time.time(), ZoneInfo(TZ)).replace(hour=9, minute=0).timestamp() - days_ago * 86400
    return {"message_id": "m1@example.org", "account": "Home", "account_id": "", "subject": "Community meeting",
            "sender": "Alex Rivera <alex@example.org>", "to": ME, "ts": sent,
            "body": "Hi Robin, the community meeting is at 5 PM today. Can you make it?"}


@pytest.fixture
def mail(monkeypatch):
    rows = []
    monkeypatch.setattr(api, "_mail_rows", lambda: [dict(r) for r in rows])
    monkeypatch.setattr(api, "_header_rows", lambda: [])
    monkeypatch.setattr(api, "_native_accounts", lambda: [])
    monkeypatch.setattr(draft_context, "my_addresses", lambda: {ME})
    monkeypatch.setattr(draft_context, "on_device", lambda: False)
    monkeypatch.setattr(cycle, "_zone", lambda: TZ)
    return rows


class Model:
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    async def __call__(self, system, material):
        self.prompts.append(material)
        return self.replies.pop(0) if self.replies else ""


def draft(mail, monkeypatch, days_ago, *replies):
    mail.append(_row(days_ago))
    model = Model(*replies)
    monkeypatch.setattr(api, "_model_reply", model)
    out = asyncio.run(api.draft_reply({"message_id": "m1@example.org", "account": "Home", "account_id": ""}))
    return out, model


STALE = "Hi Alex, I can make it to the community meeting at 5 PM today."
NAMED = "Hi Alex, sorry I missed the community meeting on Monday. Can you share the notes?"


def test_the_composer_names_the_day_an_old_email_was_sent(mail, monkeypatch):
    out, model = draft(mail, monkeypatch, 3, NAMED)
    assert out["draft"] == _marked(NAMED) and len(model.prompts) == 1
    assert "The message to answer was sent on" in model.prompts[0]
    assert "Never write today, tonight or tomorrow" in model.prompts[0]


def test_a_composer_draft_saying_today_about_an_old_email_is_asked_again(mail, monkeypatch):
    out, model = draft(mail, monkeypatch, 3, STALE, NAMED)
    assert out["draft"] == _marked(NAMED) and len(model.prompts) == 2


def test_a_composer_draft_that_keeps_saying_today_leaves_the_box_empty(mail, monkeypatch):
    out, _model = draft(mail, monkeypatch, 3, STALE, STALE)
    assert out["draft"] == "" and out["draft_error"]


def test_an_email_from_today_gets_no_note_and_may_say_today(mail, monkeypatch):
    out, model = draft(mail, monkeypatch, 0, STALE)
    assert out["draft"] == _marked(STALE) and len(model.prompts) == 1
    assert "The message to answer was sent on" not in model.prompts[0]


def test_a_stale_draft_with_no_time_left_is_not_asked_again(mail, monkeypatch):
    """The composer stops waiting for a draft at 90 s. A cold model and a slow Mail
    read can use most of that on the first draft; a second try would answer nobody,
    and the composer would show neither Send nor Open in Mail."""
    clock = [1000.0]
    monkeypatch.setattr(api, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))

    class Slow(Model):
        async def __call__(self, system, material):
            clock[0] += 75.0
            return await super().__call__(system, material)

    mail.append(_row(3))
    model = Slow(STALE, NAMED)
    monkeypatch.setattr(api, "_model_reply", model)
    out = asyncio.run(api.draft_reply({"message_id": "m1@example.org", "account": "Home", "account_id": ""}))
    assert len(model.prompts) == 1
    assert out["draft"] == "" and out["draft_error"] and out["ok"]


def test_the_second_try_gets_only_the_time_that_is_left(mail, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(api, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))
    waits = []
    real_wait_for = asyncio.wait_for

    async def wait_for(awaitable, timeout):
        waits.append(timeout)
        return await real_wait_for(awaitable, timeout)
    monkeypatch.setattr(api.asyncio, "wait_for", wait_for)

    class Slow(Model):
        async def __call__(self, system, material):
            clock[0] += 50.0
            return await super().__call__(system, material)

    mail.append(_row(3))
    model = Slow(STALE, NAMED)
    monkeypatch.setattr(api, "_model_reply", model)
    out = asyncio.run(api.draft_reply({"message_id": "m1@example.org", "account": "Home", "account_id": ""}))
    assert out["draft"] == _marked(NAMED) and len(model.prompts) == 2
    assert waits == [api._DRAFT_REPLY_S - 50.0]


@pytest.fixture(autouse=True)
def _drafted_line_on(monkeypatch):
    """The drafted-by-Harbor line is off by default since 0.2.2; these tests check where it
    goes when the person has turned it on, so `mark_drafted_body` really adds it here."""
    from service import mail_mark
    monkeypatch.setattr(mail_mark, "enabled", lambda: True)
