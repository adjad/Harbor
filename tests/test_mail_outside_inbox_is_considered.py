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
import re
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
    monkeypatch.setattr(E, "_swift_junk", "")
    monkeypatch.setattr(E, "_swift_junk_at", 0.0)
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


# A non-Gmail IMAP or Exchange account names its system mailboxes in its own language.
LOCALIZED_SYSTEM = ["Papierkorb", "Spamverdacht", "Entwürfe", "Gelöscht", "Gelöschte Elemente", "Junk-E-Mail",
                    "Gesendet", "Corbeille", "Éléments supprimés", "Courrier indésirable", "Brouillons", "Envoyés",
                    "Papelera", "Correo no deseado", "Borradores", "Enviados", "Cestino", "Posta indesiderata",
                    "Bozze", "Posta inviata", "Lixeira", "Itens Excluídos", "Lixo Eletrônico", "Prullenbak",
                    "Ongewenste e-mail", "Skräppost", "Papperskorgen", "INBOX/Papierkorb", "ENTWURFE", "Bozze/2025"]


@pytest.mark.parametrize("folder", LOCALIZED_SYSTEM)
def test_a_system_mailbox_in_another_language_never_becomes_a_candidate(mail, folder):
    E.cache_folder_headers(folder_line(NOW - 3600, "Verify your account now", folder) + "\n")
    assert "Verify your account now" not in subjects(E.attention_mail_rows(None, now=NOW))
    assert "Verify your account now" not in subjects(sources.mail_rows(NOW, set()))


# The person's own folders, accented or near a system name, stay folders (as before).
PERSONAL = ["Finance", "School", "Reçus", "Factures", "Rechnungen", "Work/Receipts", "Corbeille Studio",
            "Papierkorb alt", "Lixo antigo", "Kladde", "Concepts", "Spam filters", "Trashed ideas", "Sentiments",
            "Projects/Corbeille Studio", "Rêves", "Élèves", "Café", "Équipe/Réunions", "Steuer", "Inbox Zero",
            "Archiv", "Binder", "Draftsmen", "Bulk", "Importante"]


@pytest.mark.parametrize("folder", PERSONAL)
def test_a_personal_folder_near_a_system_name_stays_a_candidate(mail, folder):
    assert not E._system_folder(folder)
    E.cache_folder_headers(folder_line(NOW - 3600, "Your card payment is overdue", folder) + "\n")
    rows = [r for r in E.attention_mail_rows(None, now=NOW) if r["subject"] == "Your card payment is overdue"]
    assert rows and rows[0]["folder"] == folder


def test_the_app_and_the_service_know_the_same_system_mailboxes():
    reader = (ROOT / "app/Sources/HarborApp/MailDBReader.swift").read_text()
    body = reader.split("static let systemMailboxNames: Set<String> = [", 1)[1].split("]", 1)[0]
    swift = set(re.findall(r'"([^"]*)"', body))
    assert swift == set(E._SYSTEM_FOLDERS) - {"[gmail]", "[google mail]"}
    junk = reader.split("static func isJunkMailbox(url: String) -> Bool {", 1)[1].split("\n    }\n", 1)[0]
    for name in ("junk-e-mail", "spamverdacht", "courrier indesirable", "correo no deseado",
                 "posta indesiderata", "lixo eletronico", "ongewenste e-mail", "skrappost"):
        assert f'"{name}"' in junk, name
    for name in ("papierkorb", "corbeille", "entwurfe", "gesendet"):
        assert f'"{name}"' not in junk, name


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


def _fake_gmail(monkeypatch, *, folder_fails=False, folder_ids=("f1",), junk_fails=False, junk_ids=()):
    published: list[dict] = []
    messages = {"i1": _message("i1", "Inbox note", ["INBOX", "UNREAD"]),
                "f1": _message("f1", "Card payment overdue", ["Label_9", "UNREAD"]),
                "f2": _message("f2", "Second", ["Label_9", "UNREAD"]),
                "s1": _message("s1", "Are you still looking for a flat?", ["SPAM", "UNREAD"])}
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
            if q == G.JUNK_QUERY:
                if junk_fails:
                    raise G.GmailError("messages: HTTP 500")
                assert ("labelIds", "INBOX") not in params and ("includeSpamTrash", "true") in params
                assert ("labelIds", "SPAM") in params
                assert ("maxResults", str(G.JUNK_LIMIT)) in params
                return {"messages": [{"id": i} for i in junk_ids]}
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
    assert "Inbox note" in published[0]["headers"]
    assert not any("folders" in p for p in published), "a failed folder read publishes nothing"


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
    assert "readFolderHeadersAndMarks(accounts: Set(accounts.keys))" in sync
    regression = (ROOT / "tests/MailDBReaderRegression.swift").read_text()
    assert "personalFolderName" in regression and "readFolderHeaders" in regression


# --- Junk/Spam: only a sender the person already knows ---------------------------------------

LANDLORD = "maria.ortiz@lettings.example"


def junk_line(ts, subject, *, name="Maria Ortiz", address=LANDLORD, mid=None):
    return folder_line(ts, subject, "Junk", name=name, address=address,
                       mid=mid or f"<{subject[:8].replace(' ', '-')}@lettings.example>")


@pytest.fixture
def known(mail, monkeypatch):
    """The person wrote to LANDLORD two days ago; Contacts hold one other address."""
    from service.proactive import mail_known
    monkeypatch.setattr(mail_known, "read_contact_addresses", lambda: {"ivy@friends.example"})
    monkeypatch.setattr(sources, "sent_rows", lambda: [{"ts": NOW - 2 * 86400, "to": LANDLORD,
                                                        "subject": "Viewing", "account": "Home"}])
    monkeypatch.setattr(sources, "cached_native_sent", lambda: [])
    return mail


def test_junk_from_someone_the_person_wrote_to_is_a_candidate_marked_junk(known):
    E.cache_junk_headers(junk_line(NOW - 3600, "Lease ready to sign") + "\n")
    rows = [r for r in sources.mail_rows(NOW, set(), mine={"me@home.example"}) if r["subject"] == "Lease ready to sign"]
    assert rows and rows[0]["junk"] is True and rows[0]["folder"] == "Junk"
    items = sources.mail_items(rows, mine={"me@home.example"}, now=NOW, tz="UTC", linked=set(), own="me")
    assert items and items[0]["junk"] is True and items[0]["folder"] == "Junk"
    assert items[0]["reply_ref"] is None, "no reply is prepared for Junk mail"


def test_junk_from_a_saved_contact_is_a_candidate(known):
    E.cache_junk_headers(junk_line(NOW - 3600, "Photos from Sunday", name="Ivy Rowe",
                                   address="ivy@friends.example") + "\n")
    assert "Photos from Sunday" in subjects(sources.mail_rows(NOW, set(), mine={"me@home.example"}))


def test_junk_from_an_unknown_address_is_dropped_uncounted(known):
    E.cache_junk_headers(junk_line(NOW - 3600, "You won a prize", name="Prize Desk",
                                   address="winner@prizes.example") + "\nF2\x01Home\x01acct-home\x015\n")
    counts: dict = {}
    assert "You won a prize" not in subjects(sources.mail_rows(NOW, set(), counts=counts, mine={"me@home.example"}))
    assert counts == {}, "the rest of Junk is never counted as filtered or cut"


def test_a_lookalike_of_a_contact_with_another_address_is_dropped(known):
    E.cache_junk_headers(junk_line(NOW - 3600, "Urgent: new bank details", name="Maria Ortiz",
                                   address="maria.ortiz@lettings-secure.example") + "\n"
                         + junk_line(NOW - 3500, "Pay now", name=LANDLORD, address="x@evil.example") + "\n")
    got = subjects(sources.mail_rows(NOW, set(), mine={"me@home.example"}))
    assert "Urgent: new bank details" not in got and "Pay now" not in got


def test_junk_never_reaches_inbox_counts_or_the_daily_selection(known):
    before = E.header_rows()
    E.cache_junk_headers(junk_line(NOW - 3600, "Lease ready to sign") + "\n")
    assert E.header_rows() == before
    assert "Lease ready to sign" not in subjects(E.attention_mail_rows(None, now=NOW))
    assert "Lease ready to sign" not in subjects(E.folder_rows())


def test_a_junk_item_never_qualifies_for_the_urgent_notice_nor_auto_acts(known):
    from service.proactive import autoadd, followups, urgent_notice
    E.cache_junk_headers(junk_line(NOW - 3600, "Can we move the viewing to Friday at 5pm?") + "\n"
                         + junk_line(NOW - 3000, "Your account password was changed") + "\n")
    rows = sources.mail_rows(NOW, set(), mine={"me@home.example"})
    items = sources.mail_items(rows, mine={"me@home.example"}, now=NOW, tz="UTC", linked=set(), own="me",
                               sent=sources.sent_rows())
    assert items and all(not i.get("critical") for i in items), "Junk is never a critical alert"
    item = next(i for i in items if "viewing" in i["title"])
    assert item["junk"] is True
    # A security alert's sender in Junk is unproven: never the critical-alert path.
    alert = {"ts": NOW - 600, "account": "Home", "account_id": "acct-home", "sender": "Lake Bank",
             "sender_address": "security@lakebank.example", "subject": "New sign-in to your account",
             "message_id": "<a1@lakebank.example>", "unread": True, "junk": True, "folder": "Junk"}
    assert not any(i.get("critical") for i in sources.mail_items([alert], mine={"me@home.example"}, now=NOW,
                                                                    tz="UTC", linked=set(), own="me"))
    plain = {**alert, "junk": False, "folder": ""}
    from service.tools.email_tools import critical_account_mail
    assert critical_account_mail(plain), "fixture: the same alert outside Junk is a critical one"
    assert any(i.get("critical") for i in sources.mail_items([plain], mine={"me@home.example"}, now=NOW,
                                                                tz="UTC", linked=set(), own="me")), \
        "the same alert outside Junk still is one (the guard is Junk's alone)"
    assert urgent_notice.qualifies({**item, "critical": True, "title": item["title"]}, {}) is None
    assert urgent_notice.qualifies(item, {}) is None
    assert autoadd.plan_for(item, {}, now=NOW, tz="UTC") == (None, "in Junk")
    assert followups.plan_for(item, now=NOW, tz="UTC", since_ts=NOW - 86400) == (None, "in Junk")


def test_the_gmail_junk_query_is_spam_and_capped(monkeypatch):
    assert G.JUNK_QUERY.split() == ["in:spam", "is:unread", "newer_than:7d"] and G.JUNK_LIMIT == 30
    published, _ = _fake_gmail(monkeypatch, junk_ids=("s1",))
    asyncio.run(G._sync_headers(None, "me@gmail.example"))
    junk = [p["junk"] for p in published if "junk" in p]
    fields = junk[0].split("\x01")
    assert len(fields) == 11 and fields[8] == "Are you still looking for a flat?" and fields[10] == "Junk"


def test_a_failing_junk_read_leaves_the_inbox_and_folder_syncs_intact(monkeypatch):
    published, _ = _fake_gmail(monkeypatch, junk_fails=True)
    asyncio.run(G._sync_headers(None, "me@gmail.example"))
    assert "Inbox note" in published[0]["headers"]
    assert any("Card payment overdue" in (p.get("folders") or "") for p in published)
    assert not any("junk" in p for p in published)


def test_gmail_junk_rows_are_kept_apart_and_go_with_the_account(mail):
    address = "me@gmail.example"
    E._external_accounts[address] = {"headers": ""}
    E.cache_external_emails(account=address, junk=junk_line(NOW - 600, "Lease ready to sign"))
    assert subjects(E.junk_rows()) == ["Lease ready to sign"] and E.junk_rows()[0]["junk"] is True
    assert "Lease ready to sign" not in subjects(E.header_rows()) + subjects(E.attention_mail_rows(None, now=NOW))
    E.configure_external_accounts({address: {}})
    assert E.junk_rows(), "a reconfigure keeps the last Junk read"
    E.configure_external_accounts({})
    assert E.junk_rows() == []


def test_the_sync_handler_and_the_app_post_junk_apart(mail):
    from service.main import assistant_sync_emails
    asyncio.run(assistant_sync_emails({"junk_headers": junk_line(NOW - 60, "Lease ready to sign") + "\n"}))
    assert subjects(E.junk_rows()) == ["Lease ready to sign"]
    assert "Lease ready to sign" not in subjects(E.header_rows())
    reader = (ROOT / "app/Sources/HarborApp/MailDBReader.swift").read_text()
    sync = (ROOT / "app/Sources/HarborApp/MailReader.swift").read_text()
    assert "static func isJunkMailbox(url: String) -> Bool" in reader and "junkLimitPerAccount = 30" in reader
    assert 'payload["junk_headers"] = junk' in sync
    assert "readJunkHeaders(accounts: Set(accounts.keys))" in sync
    for check in ("tests/NativeMailIdentityFlowChecks.swift", "tests/NativeMailObserverFlowChecks.swift"):
        assert "func readJunkHeaders(accounts: Set<String>? = nil) -> String?" in (ROOT / check).read_text()
