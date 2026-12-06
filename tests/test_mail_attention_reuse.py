"""Needs-you mail scoring reuses work instead of repeating it, with the same answers.

- important_email_rows classifies each request line once per mail snapshot
  (daily_workspace._request_lines), like the Messages memo in imessage_tools.
- mass_mail_filter judges each listed row once.
- attention_runner.capture_sources adapts a row on its own only when it has to.
- exclusions.screen answers a repeated item from its verdict memo.

Each change is checked against the unchanged per-line, per-row definitions.
Every account, person and message here is invented.
"""
from __future__ import annotations

import time

import pytest

from service.assistant import attention_runner as runner
from service.assistant import daily_workspace as dw
from service.tools import imessage_tools

NOW = time.time()


def row(i, subject, body, sender="Avery Lindqvist", address="avery.lindqvist@example.org",
        account_id="acct-example"):
    return {"ts": NOW - i * 60, "account": "Example", "account_id": account_id, "sender": sender,
            "sender_address": address, "to": ["me@example.com"], "subject": subject,
            "message_id": f"<m{i}@example.org>", "body": body, "unread": True}


ROWS = [
    row(1, "Field trip form", "Hi,\nCould you send the signed form by Friday?\nThanks"),
    row(2, "Quarterly plan", "The review moved to room 214 on Tuesday.\nSee you there"),
    row(3, "Lunch", "No action needed, just keeping you posted."),
    row(4, "Weekly digest", "Top stories this week\nUnsubscribe here", sender="News Desk",
        address="newsletter@news.example.com"),
    row(5, "Midterm exam room change", "Your CS 101 midterm exam moved to Hall B at 3pm.\nBring ID.",
        sender="Prof. Okafor", address="okafor@cs.example.edu"),
    row(6, "Re: invoice 4471", "Please pay the invoice by June 3.\n> Could you send it again?"),
    row(7, "Field trip form", "Hi,\nCould you send the signed form by Friday?\nThanks"),   # same lines again
]


def reference_rows(rows):
    """important_email_rows as it read before the memo: every line, every call."""
    from service.tools.email_tools import (_MARKETING_SUBJECT, _NEWSLETTER_RE, critical_account_mail,
                                           digest_category)
    out = []
    ordered = sorted(rows, key=lambda r: r["ts"], reverse=True)[:200]
    for r in ordered:
        if critical_account_mail(r):
            out.append((r, []))
            continue
        if dw.not_a_need(r) or (((r.get("sender_address") or "").casefold(),
                                 str(r.get("subject") or "").strip().casefold())
                                in {((x.get("sender_address") or "").casefold(),
                                     str(x.get("subject") or "").strip().casefold())
                                    for x in ordered if dw.not_a_need(x)} - {("", "")}):
            continue
        body = dw._QUOTED_HISTORY.split(r.get("body", "") or "")[0]
        category = digest_category(r)
        identity = f"{r.get('sender', '') or ''} {r.get('sender_address', '') or ''}"
        bulk = (category == "social" or bool(_MARKETING_SUBJECT.search(r.get("subject", "") or ""))
                or bool(_NEWSLETTER_RE.search(identity)) or bool(dw._BULK_BODY.search(body)))
        lines = [] if bulk else [line for line in body.splitlines()
                                 if imessage_tools.important_message_reason("Sender: " + line)]
        if category not in {"attention", "school"} and not lines:
            continue
        out.append((r, lines))
    return out


@pytest.fixture(autouse=True)
def fresh_memo(monkeypatch):
    monkeypatch.setattr(dw, "_request_line_memo", (None, {}))


def counted(monkeypatch):
    seen: list[str] = []
    real = imessage_tools.important_message_reason

    def classify(text):
        seen.append(text)
        return real(text)
    monkeypatch.setattr(imessage_tools, "important_message_reason", classify)
    return seen


def test_rows_match_the_per_line_definition():
    expected = reference_rows(ROWS)
    assert dw.important_email_rows(ROWS) == expected
    assert dw.important_email_rows(ROWS) == expected          # and again, from the memo
    subjects = {r["subject"] for r, _ in expected}
    assert "Field trip form" in subjects and "Weekly digest" not in subjects


def test_each_line_is_classified_once_per_snapshot(monkeypatch):
    seen = counted(monkeypatch)
    first = dw.important_email_rows(ROWS)
    assert len(seen) == len(set(seen))                        # repeated lines: one classification
    seen.clear()
    assert dw.important_email_rows(ROWS) == first
    assert seen == []                                         # an unchanged cache: nothing again
    newer = ROWS + [row(0, "Carpool", "Can you drive on Thursday?")]
    dw.important_email_rows(newer)
    assert seen == ["Sender: Can you drive on Thursday?"]     # only the new mail's line


def test_a_replaced_classifier_is_never_answered_from_the_memo(monkeypatch):
    dw.important_email_rows(ROWS)
    monkeypatch.setattr(imessage_tools, "important_message_reason", lambda text: None)
    assert all(lines == [] for _r, lines in dw.important_email_rows(ROWS))


def test_mass_mail_filter_matches_not_a_need_per_row():
    skip = dw.mass_mail_filter(ROWS)
    flagged = {((r.get("sender_address") or "").casefold(), str(r.get("subject") or "").strip().casefold())
               for r in ROWS if dw.not_a_need(r)} - {("", "")}
    outsider = row(9, "Weekly digest", "Top stories", sender="News Desk", address="newsletter@news.example.com")
    for r in ROWS + [outsider, dict(ROWS[0])]:               # a row it wasn't given, and an equal copy
        key = ((r.get("sender_address") or "").casefold(), str(r.get("subject") or "").strip().casefold())
        assert skip(r) == (dw.not_a_need(r) or key in flagged)


def capture_rows_reference(available, selected, school):
    from service.attention.event_capture import mail_items
    out = []
    for r in available:
        adapted, _ = mail_items([r])
        if id(r) in selected or (adapted and adapted[0].id in school):
            out.append(dict(r))
    return out


@pytest.mark.parametrize("with_school", [False, True])
def test_capture_sources_keeps_the_same_rows(monkeypatch, with_school):
    from service.attention import event_capture
    from service.tools import email_tools
    available = [dict(r) for r in ROWS]
    monkeypatch.setattr(imessage_tools, "structured_messages_snapshot", lambda: {"state": "ready", "records": []})
    monkeypatch.setattr(email_tools, "raw_email_snapshot", lambda: None)
    monkeypatch.setattr(email_tools, "attention_mail_rows", lambda mail, now: available)
    monkeypatch.setattr(dw, "important_email_rows", lambda rows, now=None: [(available[0], [])])
    real = event_capture.mail_items
    calls = []

    def mail_items(rows):
        calls.append(len(rows))
        items, school = real(rows)
        return items, (school if with_school else set())
    monkeypatch.setattr(event_capture, "mail_items", mail_items)
    _records, rows, _feed, _mail = runner.capture_sources()
    if not with_school:
        assert calls == [len(available)]                      # no per-row pass without school mail
    _items, school = mail_items(available)
    assert rows == capture_rows_reference(available, {id(available[0])}, school)


SCREENED = [
    ("messages", "+15550100", "Can you pick up the kids at 4?"),
    ("messages", "+15550100", "Call me back at 555-010-0199 today"),
    ("messages", "72345", "Your code is 4471"),
    ("messages", "+15550101", "URGENT: verify your account at bit.ly/x9 now"),
    ("mail", "avery.lindqvist@example.org", "Grades posted: canvas.school.example/x"),
    ("mail", "no-reply@shop.example.com", "50% off everything this weekend"),
    ("mail", "okafor@cs.example.edu", "Midterm moved to Hall B"),
]


def screen_items():
    from service.attention.corpus import Item
    return [Item(id=f"t:{i}", source=src, ts=NOW, direction="incoming", sender=who,
                 conversation=who, text=text) for i, (src, who, text) in enumerate(SCREENED)]


@pytest.fixture
def fresh_verdicts(monkeypatch):
    from collections import OrderedDict

    from service.attention import exclusions
    monkeypatch.setattr(exclusions, "_verdicts", OrderedDict())
    return exclusions


@pytest.mark.parametrize("own", [(), ("school.example",)])
def test_screen_memo_matches_the_unmemoised_verdict(fresh_verdicts, monkeypatch, own):
    ex = fresh_verdicts
    monkeypatch.setattr(ex, "_own_account_suffixes", lambda: own)
    for contact_ok in (False, True):
        for item in screen_items():
            expected = ex._screen(item, item.text, contact_ok, own)
            assert ex.screen(item, contact_ok=contact_ok) == expected
            assert ex.screen(item, contact_ok=contact_ok) == expected      # and from the memo


def test_screen_answers_a_repeat_without_running_the_rules(fresh_verdicts, monkeypatch):
    ex = fresh_verdicts
    runs = []
    real = ex._screen
    monkeypatch.setattr(ex, "_screen", lambda *a: runs.append(a[0].id) or real(*a))
    items = screen_items()
    for item in items + items:
        ex.screen(item)
    assert runs == [item.id for item in items]


def test_screen_never_reuses_a_verdict_reached_with_other_own_domains(fresh_verdicts, monkeypatch):
    ex = fresh_verdicts
    item = screen_items()[4]                         # a link on the user's own school domain
    monkeypatch.setattr(ex, "_own_account_suffixes", lambda: ())
    assert ex.screen(item) == "contact_vector"
    monkeypatch.setattr(ex, "_own_account_suffixes", lambda: ("school.example",))
    assert ex.screen(item) is None
    monkeypatch.setattr(ex, "_own_account_suffixes", lambda: ())
    assert ex.screen(item) == "contact_vector"


def test_screen_reads_the_own_domains_once_for_key_and_verdict(fresh_verdicts, monkeypatch):
    """The domains in a verdict's key are the ones it was reached with, even when the
    user's accounts change between two reads."""
    ex = fresh_verdicts
    answers = iter([(), ("school.example",), ("school.example",)])
    monkeypatch.setattr(ex, "_own_account_suffixes", lambda: next(answers))
    item = screen_items()[4]
    assert ex.screen(item) == "contact_vector"       # reached with (), stored under ()
    assert ex.screen(item) is None                   # ("school.example",): a fresh verdict


def test_screen_memo_is_bounded(fresh_verdicts, monkeypatch):
    ex = fresh_verdicts
    monkeypatch.setattr(ex, "_VERDICTS_MAX", 3)
    for item in screen_items():
        ex.screen(item)
    assert len(ex._verdicts) == 3
