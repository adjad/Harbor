"""The notch's MAIL and TEXTS rows and Ask's texts digest keep important items:
unanswered texts for a week, every account's mail, a stale read said aloud,
low-priority rows after real asks. Invented texts and mail; no models or native sources."""
import os
import tempfile
from types import SimpleNamespace

_scratch = tempfile.TemporaryDirectory(prefix="harbor-notch-rows-tests-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)

from service.assistant import mail_gists as G
from service.tools import message_digest as D

NOW = 1_800_000_000.0
DAY = 86400.0


def _summary_row(ts, context, text, **marks):
    row = D.SummaryRow((ts, context, text), 0, 1)
    for name, value in marks.items():
        setattr(row, name, value)
    return row


def _texts(monkeypatch, priority, records):
    from service.tools import imessage_tools as im
    monkeypatch.setattr(im, "messages_sync_state", lambda: "ready")
    monkeypatch.setattr(im, "recent_priority_message_rows", lambda now=None, days=None: priority)
    monkeypatch.setattr(im, "_parse_records", lambda: records)


# --- TEXTS row ------------------------------------------------------------------------


def test_a_two_day_old_unanswered_question_stays_and_an_answered_one_goes(monkeypatch):
    priority = [
        _summary_row(NOW - 2 * DAY, "Wren Okafor", "Wren Okafor: Can you send the lease draft?",
                     summary_reason="direct_request"),
        _summary_row(NOW - 2 * DAY - 60, "Juno Park", "Juno Park: Could you check the boiler?",
                     summary_reason="direct_request"),
    ]
    records = [
        (NOW - 2 * DAY, "id-1", "Wren Okafor", "Wren Okafor: Can you send the lease draft?", False),
        (NOW - 2 * DAY - 60, "id-2", "Juno Park", "Juno Park: Could you check the boiler?", False),
        (NOW - DAY - 600, "id-2", "Juno Park", "Me: Done, all fixed", False),       # answered later
    ]
    _texts(monkeypatch, priority, records)
    labels = [c["label"] for c in G.recent_texts(NOW)]
    assert labels == ["Wren Okafor"]


def test_real_asks_come_before_low_priority_rows_and_a_cap_is_counted(monkeypatch):
    priority = [
        _summary_row(NOW - 60, "Group \"Book club\"", "Ines: who can bring chairs?",
                     summary_reason="direct_request", summary_group_request=True, summary_low_priority=True),
        _summary_row(NOW - 120, "Tobin Hale", "Tobin Hale: Please call the landlord today",
                     summary_reason="direct_request"),
    ]
    _texts(monkeypatch, priority, [])
    assert [c["label"] for c in G.recent_texts(NOW)] == ["Tobin Hale", "Book club"]
    monkeypatch.setattr(G, "_MAX_TEXT_CONVERSATIONS", 1)
    counted: dict = {}
    assert [c["label"] for c in G.recent_texts(NOW, counted=counted)] == ["Tobin Hale"]
    assert counted == {"more": 1}
    assert G.texts_fallback([{"label": "Tobin Hale"}], 1) == "Texts with Tobin Hale and 1 other"


def test_the_texts_overview_carries_how_many_were_left_out(monkeypatch, tmp_path):
    from pathlib import Path
    monkeypatch.setattr(G, "_PATH", Path(tmp_path) / "mail_gists.json")
    monkeypatch.setattr(G, "_cache", None)
    monkeypatch.setattr(G, "recent_texts", lambda now, counted=None: (
        counted.update(more=3) if counted is not None else None) or [{"label": "Tobin Hale"}, {"label": "Mom"}])
    workspace = {"source_coverage": [{"source": "messages", "ready": True}]}
    G.attach(workspace, NOW)
    assert workspace["texts_overview"] == {"text": "Texts with Tobin Hale, Mom and 3 others",
                                           "source": "summary", "more": 3}


# --- MAIL row -------------------------------------------------------------------------


def _mail(n, account, ago, origin_id):
    return dict(subject=f"Field trip form {n}", sender="Rosa Lind", sender_address="rosa@school.example",
                ts=NOW - ago, account=account, account_id=origin_id, message_id=f"<m{n}@example.test>",
                body="Please sign the form by Friday.")


def test_a_gmail_only_accounts_mail_reaches_the_mail_row(monkeypatch):
    from service.tools import email_tools as mail
    snapshot = SimpleNamespace(rows=[_mail(1, "Mail Work", 600, "mail-1")])
    monkeypatch.setattr(mail, "raw_email_snapshot", lambda *a, **k: snapshot)
    monkeypatch.setattr(mail, "_parse_raw", lambda: [_mail(2, "family@gmail.example", 300, "")])
    monkeypatch.setattr(mail, "header_rows", lambda **k: [])
    subjects = [r["subject"] for r in G.recent_mail(NOW)]
    assert subjects == ["Field trip form 2", "Field trip form 1"]


def test_no_snapshot_does_not_empty_the_mail_row(monkeypatch):
    from service.tools import email_tools as mail
    monkeypatch.setattr(mail, "raw_email_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(mail, "_parse_raw", lambda: [])
    header = dict(subject="Rent due Friday", sender="Ama Boateng", sender_address="ama@example.test",
                  ts=NOW - 900, account="Home", account_id="", message_id="")
    monkeypatch.setattr(mail, "header_rows", lambda **k: [header])
    rows = G.recent_mail(NOW)
    assert [r["subject"] for r in rows] == ["Rent due Friday"]
    assert G.mail_fallback(rows) != "No new mail today"


# --- status -----------------------------------------------------------------------------


def test_the_messages_status_says_texts_are_from_the_last_good_read(monkeypatch):
    from service.assistant import sync_status
    from service.tools import imessage_tools as im
    monkeypatch.setattr(im, "messages_sync_state", lambda: "ready")
    monkeypatch.setattr(im, "messages_stale", lambda: {"stale": True, "since": NOW - 300,
                                                      "last_read_at": NOW - 900, "reason": "database is locked"})
    status = sync_status.source_status("messages")
    assert status["state"] == "ready" and status["stale"] is True
    assert status["last_read_at"] == NOW - 900 and status["stale_reason"] == "database is locked"
    monkeypatch.setattr(im, "messages_stale", lambda: {"stale": False, "since": 0.0, "last_read_at": 0.0, "reason": ""})
    assert sync_status.source_status("messages")["stale"] is False


def test_the_mail_status_says_when_an_account_is_from_an_older_read(monkeypatch):
    from service.assistant import sync_status
    from service.tools import email_tools as mail
    details = [{"account": "Work", "source": "mail", "fresh": True, "last_success": NOW - 60, "error": ""},
               {"account": "Home", "source": "gmail", "fresh": False, "last_success": NOW - 7200, "error": "timeout"}]
    monkeypatch.setattr(mail, "email_source_details", lambda *a, **k: details)
    monkeypatch.setattr(mail, "email_sync_state", lambda: "ready")
    monkeypatch.setattr(mail, "email_reason_kind", lambda: "")
    monkeypatch.setattr(mail, "email_freshness_warning", lambda *a, **k: "Home: stale")
    monkeypatch.setattr(mail, "raw_email_scan_status", lambda *a, **k: {})
    status = sync_status.source_status("email")
    assert status["stale"] is True and status["last_read_at"] == NOW - 7200


# --- Ask's digest -----------------------------------------------------------------------------


def test_group_requests_are_marked_and_ranked_after_real_asks():
    rows = [
        _summary_row(NOW - 60, "Group \"Book club\"", "Ines: Can you bring chairs on Saturday?",
                     summary_reason="direct_request", summary_group_request=True, summary_low_priority=True),
        _summary_row(NOW - 120, "Tobin Hale", "Tobin Hale: Can you call the landlord tomorrow?",
                     summary_reason="direct_request"),
    ]
    groups = D.analyze(rows, ["", ""])
    assert [g.label for g in groups] == ["Tobin Hale", "Group \"Book club\""]
    out = D.render(groups, "the last three days")
    assert "(from a group; may be for you)" in out
    tobin = out.split("**Tobin Hale**")[1].split("**Group")[0]
    assert "may be for you" not in tobin
