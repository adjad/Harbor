"""Unread mail that one of the person's own Mail rules or Gmail filters moved out
of the Inbox ("Finance", "School") is a candidate for the Brief.

Harbor's header sync reads only each account's Inbox. The app now also posts the
last week's unread mail in the person's own folders (MailDBReader.readFolderHeaders,
`folder_headers` on /assistant/sync/emails), and a linked Google account adds its
labelled, skip-the-Inbox mail (gmail_source._sync_folders). Pinned here: such a row
reaches the Brief's candidates and the proactive mail rows, carrying its folder; a
Junk, Trash or Sent row never does, nor a read one; inbox counts and Ask's inbox
listing do not change; what the cap cut is counted; a failing folder read leaves the
Inbox sync intact; Gmail's query leaves the system labels out.

Every account, person and message here is invented.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from service import gmail_source as G
from service.proactive import sources
from service.tools import email_tools as E

NOW = time.time()
ROOT = Path(__file__).resolve().parents[1]


def folder_line(ts, subject, folder, *, unread=True, account="Home", account_id="acct-home",
                name="Lake Bank", address="alerts@lakebank.example", mid=None):
    return "\x01".join(["H2", str(int(ts)), "U" if unread else "R", account, account_id, name, address,
                        mid or f"<{subject[:8].replace(' ', '-')}@lakebank.example>", subject, "db:7", folder])


def inbox_line(ts, subject, *, unread=True):
    return "\x01".join(["H2", str(int(ts)), "U" if unread else "R", "Home", "acct-home", "Ivy Rowe",
                        "ivy@friends.example", f"<{subject[:6]}@friends.example>", subject, "db:1"])


@pytest.fixture
def mail(monkeypatch):
    monkeypatch.setattr(E, "_raw_emails", "")
    monkeypatch.setattr(E, "_headers", inbox_line(NOW - 300, "Dinner Friday?") + "\n")
    monkeypatch.setattr(E, "_swift_headers", E._swift_headers)
    monkeypatch.setattr(E, "_headers_at", E._headers_at)
    monkeypatch.setattr(E, "_swift_folders", "")
    monkeypatch.setattr(E, "_swift_folders_at", 0.0)
    monkeypatch.setattr(E, "_external_accounts", {})
    monkeypatch.setattr(E, "_raw_reference_scan", {})
    monkeypatch.setattr(sources, "gmail_accounts", lambda: set())
    monkeypatch.setattr(sources, "own_account", lambda: "me")
    return E


def subjects(rows):
    return sorted(r["subject"] for r in rows)


def test_an_unread_folder_row_is_a_brief_candidate_with_its_folder(mail):
    E.cache_folder_headers(folder_line(NOW - 3600, "Your card payment is overdue", "Finance") + "\n")
    rows = E.attention_mail_rows(None, now=NOW)
    folder = [r for r in rows if r["subject"] == "Your card payment is overdue"]
    assert folder and folder[0]["folder"] == "Finance" and folder[0]["unread"] is True
    assert "Dinner Friday?" in subjects(rows), "the Inbox rows still stand"
    proactive = sources.mail_rows(NOW, set())
    assert [r["folder"] for r in proactive if r["subject"] == "Your card payment is overdue"] == ["Finance"]


@pytest.mark.parametrize("folder", ["Junk", "Trash", "Sent Messages", "Deleted Items", "Spam", "INBOX",
                                    "Drafts", "Archive", "[Gmail]/All Mail", "Outbox", "Junk E-mail"])
def test_a_system_mailbox_row_never_becomes_a_candidate(mail, folder):
    E.cache_folder_headers(folder_line(NOW - 3600, "Verify your account now", folder) + "\n")
    assert "Verify your account now" not in subjects(E.attention_mail_rows(None, now=NOW))
    assert "Verify your account now" not in subjects(sources.mail_rows(NOW, set()))


def test_a_read_folder_row_is_not_a_candidate(mail):
    E.cache_folder_headers(folder_line(NOW - 3600, "Statement ready", "Finance", unread=False) + "\n")
    assert "Statement ready" not in subjects(E.attention_mail_rows(None, now=NOW))


def test_an_old_or_stale_folder_read_is_not_used(mail, monkeypatch):
    E.cache_folder_headers(folder_line(NOW - 9 * 86400, "Old notice", "Finance") + "\n")
    assert "Old notice" not in subjects(E.attention_mail_rows(None, now=NOW))
    E.cache_folder_headers(folder_line(NOW - 3600, "Field trip form due", "School") + "\n")
    monkeypatch.setattr(E, "_swift_folders_at", time.time() - E.FOLDER_MAX_AGE - 60)
    assert "Field trip form due" not in subjects(E.attention_mail_rows(None, now=NOW))


def test_inbox_counts_and_listing_do_not_change(mail):
    before_rows = E.header_rows()
    before_unread = E._unread_rows(E._parse_lines())[0]
    E.cache_folder_headers(folder_line(NOW - 3600, "Your card payment is overdue", "Finance") + "\n"
                           + "F2\x01Home\x01acct-home\x0112\n")
    assert E.header_rows() == before_rows
    assert E._unread_rows(E._parse_lines())[0] == before_unread
    assert subjects(E.header_rows()) == ["Dinner Friday?"]


def test_the_cap_is_counted_per_account(mail, monkeypatch):
    monkeypatch.setattr(E, "_external_accounts", {"me@gmail.example": {
        "folders": folder_line(NOW - 600, "Permission slip", "School", account="me@gmail.example",
                               account_id="me@gmail.example") + "\nF2\x01me@gmail.example\x01me@gmail.example\x014",
        "folders_at": time.time()}})
    E.cache_folder_headers(folder_line(NOW - 3600, "Overdue", "Finance") + "\nF2\x01Home\x01acct-home\x017\n")
    counts: dict = {}
    rows = sources.mail_rows(NOW, {"me@gmail.example"}, counts=counts)
    assert {"Overdue", "Permission slip"} <= set(subjects(rows))
    assert counts["me"]["cut"]["mail"] == 7
    assert counts["me@gmail.example"]["cut"]["mail"] == 4


def test_the_sync_handler_keeps_folder_rows_apart(mail):
    from service.main import assistant_sync_emails
    asyncio.run(assistant_sync_emails({"headers": inbox_line(NOW - 60, "New inbox mail") + "\n",
                                       "folder_headers": folder_line(NOW - 60, "Tuition due", "School") + "\n"}))
    assert "Tuition due" not in subjects(E.header_rows())
    assert "Tuition due" in subjects(E.attention_mail_rows(None, now=NOW))
    # An older app sends no folder rows: nothing changes for the Inbox.
    asyncio.run(assistant_sync_emails({"headers": inbox_line(NOW - 30, "Another") + "\n"}))
    assert "Another" in subjects(E.header_rows())


# --- Gmail ------------------------------------------------------------------------------------


def test_the_gmail_query_leaves_system_labels_out():
    q = G.FOLDER_QUERY
    for term in ("is:unread", "newer_than:7d", "has:userlabels", "-in:inbox", "-in:spam", "-in:trash",
                 "-in:sent", "-in:drafts", "-category:promotions", "-category:social"):
        assert term in q.split()
    assert G.FOLDER_LIMIT == 60


def _message(mid, subject, labels):
    return {"id": mid, "internalDate": str(int((NOW - 600) * 1000)), "labelIds": labels,
            "payload": {"headers": [{"name": "From", "value": "Lake Bank <alerts@lakebank.example>"},
                                    {"name": "Subject", "value": subject},
                                    {"name": "Message-ID", "value": f"<{mid}@lakebank.example>"}]}}


def _fake_gmail(monkeypatch, *, folder_fails=False, folder_ids=("f1",)):
    published: list[dict] = []
    messages = {"i1": _message("i1", "Inbox note", ["INBOX", "UNREAD"]),
                "f1": _message("f1", "Card payment overdue", ["Label_9", "UNREAD"]),
                "f2": _message("f2", "Second", ["Label_9", "UNREAD"])}
    queries: list[list] = []

    async def get(http, path, params=None):
        params = list(params or [])
        if path == "messages":
            queries.append(params)
            q = dict(params).get("q", "")
            if q == G.FOLDER_QUERY:
                if folder_fails:
                    raise G.GmailError("messages: HTTP 500")
                assert ("labelIds", "INBOX") not in params
                return {"messages": [{"id": i} for i in folder_ids]}
            return {"messages": [{"id": "i1"}]}
        if path == "labels":
            return {"labels": [{"id": "Label_9", "name": "Finance", "type": "user"},
                               {"id": "INBOX", "name": "INBOX", "type": "system"}]}
        return messages[path.split("/", 1)[1]]

    async def publish(account, **parts):
        published.append(parts)

    monkeypatch.setattr(G, "_get", get)
    monkeypatch.setattr(G, "_publish_mail", publish)
    monkeypatch.setattr(G, "_still_connected", lambda: True)
    monkeypatch.setattr(G, "_current", lambda: ("me@gmail.example", {}, 0))
    monkeypatch.setattr(G, "_meta", {})
    monkeypatch.setattr(G, "_label_names", {})
    monkeypatch.setattr(G, "FOLDER_LIMIT", 1)
    return published, queries


def test_gmail_folder_rows_carry_the_label_and_count_the_cut(monkeypatch):
    published, _ = _fake_gmail(monkeypatch, folder_ids=("f1", "f2"))
    asyncio.run(G._sync_headers(None, "me@gmail.example"))
    assert "headers" in published[0] and "Inbox note" in published[0]["headers"]
    lines = published[1]["folders"].split("\n")
    fields = lines[0].split("\x01")
    assert len(fields) == 11 and fields[2] == "U" and fields[8] == "Card payment overdue" and fields[10] == "Finance"
    assert lines[1] == "F2\x01me@gmail.example\x01me@gmail.example\x011"


def test_a_failing_gmail_folder_read_leaves_the_inbox_sync_intact(monkeypatch):
    published, _ = _fake_gmail(monkeypatch, folder_fails=True)
    asyncio.run(G._sync_headers(None, "me@gmail.example"))
    assert len(published) == 1 and "Inbox note" in published[0]["headers"]


def test_gmail_folder_rows_reach_the_candidates_but_not_the_inbox(mail, monkeypatch):
    address = "me@gmail.example"
    monkeypatch.setattr(E, "_external_accounts", {address: {"headers": "", "folders": None}})
    E.cache_external_emails(account=address, folders=folder_line(NOW - 600, "Card payment overdue", "Finance",
                                                                  account=address, account_id=address))
    assert "Card payment overdue" in subjects(E.attention_mail_rows(None, now=NOW))
    assert "Card payment overdue" not in subjects(E.header_rows())
    E.configure_external_accounts({address: {}})
    assert E._external_accounts[address]["folders"], "a reconfigure keeps the last folder read"
    E.configure_external_accounts({})
    assert "Card payment overdue" not in subjects(E.attention_mail_rows(None, now=NOW)), \
        "a disconnected account's folder rows are gone"


# --- the app ------------------------------------------------------------------------------------


def test_the_app_reads_only_personal_folders_and_posts_them_apart():
    reader = (ROOT / "app/Sources/HarborApp/MailDBReader.swift").read_text()
    sync = (ROOT / "app/Sources/HarborApp/MailReader.swift").read_text()
    assert "static func personalFolderName(url: String) -> String?" in reader
    assert "AND m.read = 0" in reader and "folderLimitPerAccount = 60" in reader and "folderDays = 7" in reader
    assert 'payload["folder_headers"] = folders' in sync
    assert "readFolderHeaders(accounts: Set(accounts.keys))" in sync
    regression = (ROOT / "tests/MailDBReaderRegression.swift").read_text()
    assert "personalFolderName" in regression and "readFolderHeaders" in regression
