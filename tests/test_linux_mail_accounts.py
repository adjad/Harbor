"""The list of connected mailboxes, and reading them into the caches the rest of Harbor uses
(service/providers/mail/{accounts,publish,reader}.py). Everything is invented and in tmp_path."""
from __future__ import annotations

import asyncio
import json

import pytest

from service import gmail_source as G
from service.providers.mail import accounts, parse, publish, reader
from service.providers.mail.base import READ, SEND, Account, AuthError, MailError
from service.tools import email_tools as E
from tests.fakes import linux_secrets

ADDRESS = "robin@example.test"
NOW = 1_900_000_000


@pytest.fixture
def keyring(monkeypatch, tmp_path):
    made = linux_secrets.install(monkeypatch)
    monkeypatch.setattr(accounts, "PATH", tmp_path / "mail_accounts.json")
    google: dict = {}
    monkeypatch.setattr(G, "connected_accounts", lambda cfg=None: dict(google))
    monkeypatch.setattr(G, "granted_scopes", lambda a, item=None: set((item or google[a]).get("scopes", [])))
    made.google = google
    for name in ("_external_accounts",):
        monkeypatch.setattr(E, name, {})
    monkeypatch.setattr(E, "_persist_composed_sources", lambda: None)
    monkeypatch.setattr(E, "_recompose_all", lambda: None)
    for store in (accounts._generations, accounts._providers, publish.last, publish._sent, publish._auth,
                  reader.errors, reader._locks, reader._shut):
        store.clear()
    return made


def imap(address=ADDRESS, **more) -> Account:
    return Account(address, "imap", more.pop("capabilities", frozenset({READ, SEND})),
                   detail={"imap": {"host": "imap.example.test", "port": 993}}, **more)


# --- the list ---------------------------------------------------------------------------------

def test_the_password_goes_to_the_keyring_and_nowhere_else(keyring):
    accounts.save(imap(name="Robin", aliases=("rw@alias.test",)), "invented-secret")
    assert keyring.held == {("com.harbor.mail", f"imap:{ADDRESS}"): "invented-secret"}
    text = accounts.PATH.read_text()
    assert "invented-secret" not in text and accounts.PATH.stat().st_mode & 0o777 == 0o600
    assert accounts.own() == {ADDRESS: imap(name="Robin", aliases=("rw@alias.test",))}
    assert accounts.secret(ADDRESS, "imap") == "invented-secret"
    assert accounts.identities() == {ADDRESS, "rw@alias.test"}


def test_nothing_is_saved_when_the_keyring_refuses(keyring):
    keyring.problem = keyring.SecretsLocked("Unlock your keyring first.")
    with pytest.raises(MailError, match="Unlock"):
        accounts.save(imap(), "invented-secret")
    assert accounts.own() == {} and not accounts.PATH.exists()


def test_a_locked_keyring_is_not_an_expired_sign_in(keyring):
    accounts.save(imap(), "x")
    keyring.problem = keyring.SecretsLocked("Unlock your keyring first.")
    with pytest.raises(MailError) as caught:
        accounts.secret(ADDRESS, "imap")
    assert caught.value.kind == "secret_store_locked" and not isinstance(caught.value, AuthError)


def test_an_address_has_one_provider(keyring):
    keyring.google[ADDRESS] = {}
    with pytest.raises(MailError, match="already connected"):
        accounts.save(imap(), "x")
    assert keyring.held == {}


def test_removing_forgets_the_account_its_secret_and_its_mail(keyring):
    accounts.save(imap(), "x")
    accounts.set_default_sender(ADDRESS)
    publish.sent(ADDRESS, [])
    before = accounts.generation(ADDRESS)
    assert accounts.remove(ADDRESS) is True
    assert accounts.own() == {} and keyring.held == {} and publish.sent_rows() == {}
    assert accounts.chosen_sender() == "" and accounts.generation(ADDRESS) != before
    assert accounts.remove(ADDRESS) is False


def test_a_password_that_stays_behind_is_said(keyring):
    accounts.save(imap(), "x")
    keyring.problem = keyring.SecretsLocked("Unlock your keyring first.")
    with pytest.raises(MailError, match="couldn't delete its saved password. Unlock"):
        accounts.remove(ADDRESS)
    assert accounts.own() == {}


@pytest.mark.parametrize("text", ["", "[]", "{", '{"accounts": []}', '{"accounts": {"A@B.test": {}, "x": {}, "a@b.test": 3}}',
                                  '{"accounts": null, "google": 4, "default_sender": null}'])
def test_a_damaged_list_is_an_empty_one(keyring, text):
    accounts.PATH.write_text(text)
    assert accounts.own() == {} and accounts.default_sender() is None


def test_who_sends_new_mail(keyring):
    assert accounts.default_sender() is None
    accounts.save(imap(), "x")
    assert accounts.default_sender().address == ADDRESS
    accounts.save(imap("work@example.test"), "x")
    assert accounts.default_sender() is None            # two, and no choice made
    accounts.set_default_sender("Work@Example.test")
    assert accounts.default_sender().address == "work@example.test"
    accounts.mark_expired("work@example.test", accounts.generation("work@example.test"))
    assert accounts.default_sender() is None            # never swapped for another silently
    accounts.save(imap("read@example.test", capabilities=frozenset({READ})), "x")
    with pytest.raises(MailError):
        accounts.set_default_sender("read@example.test")


def test_google_accounts_send_only_with_the_permission(keyring):
    keyring.google.update({"a@gmail.test": {"scopes": []}, "b@gmail.test": {"scopes": [accounts.GMAIL_SEND_SCOPE]}})
    assert accounts.default_sender().address == "b@gmail.test"
    accounts.update("b@gmail.test", name="Robin\r\nBcc: x")
    accounts.set_aliases("b@gmail.test", ["RW@alias.test", ADDRESS])
    found = accounts.everyone()["b@gmail.test"]
    assert found.name == "Robin Bcc: x" and found.aliases == ("rw@alias.test", ADDRESS)
    with pytest.raises(MailError):
        accounts.set_aliases("b@gmail.test", ["not an address"])
    with pytest.raises(TypeError):
        accounts.update("b@gmail.test", aliases=["rw@alias.test"])        # only set_aliases changes them


def test_an_old_failure_does_not_expire_a_new_sign_in(keyring):
    accounts.save(imap(), "x")
    old = accounts.generation(ADDRESS)
    accounts.save(imap(), "y")
    accounts.mark_expired(ADDRESS, old)
    assert not accounts.own()[ADDRESS].auth_expired


# --- reading ------------------------------------------------------------------------------------

def message(n=1, labels=("INBOX", "UNREAD"), sender="Dana <dana@example.org>", auth="", mid="") -> dict:
    raw = (f"From: {sender}\r\nTo: {ADDRESS}\r\nSubject: Note {n}\r\nMessage-ID: <{mid or f'm{n}@example.org'}>\r\n"
           + (f"Authentication-Results: {auth}\r\n" if auth else "") + "\r\nHello there\r\n").encode()
    return parse.gmail_shape(raw, id=f"id{n}", ts=NOW + n, labels=labels)


class Mailbox:
    def __init__(self):
        self.calls: list[str] = []
        self.found: list[dict] = []
        self.problem: Exception | None = None
        self.gate: asyncio.Event | None = None

    async def sync(self, part):
        self.calls.append(part)
        if self.gate:
            await self.gate.wait()
        if self.problem:
            raise self.problem
        if part == "headers":
            await publish.headers(ADDRESS, [message()])
        elif part == "sent":
            publish.sent(ADDRESS, [message(2, ("SENT",))])

    async def search(self, terms, *, start, end, limit, attachments_only=False):
        if self.problem:
            raise self.problem
        return self.found

    async def find(self, rfc_id):
        return self.found[0] if self.found else None


@pytest.fixture
def mailbox(keyring, monkeypatch):
    accounts.save(imap(), "x")
    made = Mailbox()
    monkeypatch.setattr(accounts, "provider", lambda _a: made)
    E._external_accounts[ADDRESS] = {}
    return made


def test_headers_land_in_the_cache_the_tools_read(mailbox):
    assert asyncio.run(reader.sync_part(ADDRESS, "headers")) is True
    rows = E._external_accounts[ADDRESS]["headers"].split("\n")
    assert rows[0].split("\x01")[0] == "H2" and "dana@example.org" in rows[0] and rows[1].startswith("C2\x01")
    assert publish.last[ADDRESS]["headers"] and reader.errors[ADDRESS] == ""


def test_sent_rows_name_their_account(mailbox):
    asyncio.run(reader.sync_part(ADDRESS, "sent"))
    [row] = reader.sent_rows()
    assert row["account"] == ADDRESS and row["subject"] == "Note 2"


def test_an_account_locked_away_is_named_until_it_opens(mailbox, monkeypatch):
    monkeypatch.setattr(reader.G, "locked_accounts", lambda: {"g@example.test": "Unlock to use this."})
    mailbox.problem = MailError("Your keyring is locked.", "secret_store_locked")
    assert asyncio.run(reader.sync_part(ADDRESS, "headers")) is False
    assert reader.locked() == {ADDRESS: "Your keyring is locked.", "g@example.test": "Unlock to use this."}
    assert E._external_accounts[ADDRESS]["headers_error"] == "Your keyring is locked."
    assert not reader.connected()[ADDRESS]["auth_expired"]
    mailbox.problem = None
    assert asyncio.run(reader.sync_part(ADDRESS, "headers")) is True
    assert ADDRESS not in reader.locked() and not E._external_accounts[ADDRESS]["headers_error"]


def test_a_refused_password_is_tried_once(mailbox):
    mailbox.problem = AuthError("The password wasn't accepted.")

    async def twice():
        return [await reader.sync_part(ADDRESS, "headers"), await reader.sync_part(ADDRESS, "headers")]
    assert asyncio.run(twice()) == [False, False] and mailbox.calls == ["headers"]
    assert reader.connected()[ADDRESS]["auth_expired"] is True
    assert E._external_accounts[ADDRESS]["headers_error"] == "The password wasn't accepted."


def test_an_unplanned_error_shows_nothing_private(mailbox, capsys):
    mailbox.problem = RuntimeError("secret server words")
    assert asyncio.run(reader.sync_part(ADDRESS, "headers")) is False
    assert "secret" not in reader.errors[ADDRESS] and "secret" not in capsys.readouterr().out


@pytest.mark.parametrize("again", [False, True])
def test_a_read_that_outlives_its_account_publishes_nothing(mailbox, again):
    async def go():
        mailbox.gate = asyncio.Event()
        tasks = [asyncio.create_task(reader.sync_part(ADDRESS, p)) for p in ("headers", "sent")]
        await asyncio.sleep(0.01)
        accounts.remove(ADDRESS)
        if again:
            accounts.save(imap(), "new")
        mailbox.gate.set()
        return await asyncio.gather(*tasks)
    assert asyncio.run(go()) == [False, False]
    assert "headers" not in E._external_accounts[ADDRESS] and publish.sent_rows() == {} and publish.last == {}


def test_refresh_reads_only_what_is_old(mailbox):
    async def go():
        await reader.refresh(("headers", "sent"))
        await reader.refresh(("headers", "sent"), max_age=60)
    asyncio.run(go())
    assert sorted(mailbox.calls) == ["headers", "sent"]


def test_search_leaves_out_spam_drafts_and_sent_mail(mailbox):
    mailbox.found = [message(1), message(2, ("SPAM",)), message(3, ("DRAFT",)), message(4, ("SENT",)), message(5, ())]
    rows = asyncio.run(reader.search_all_mail(["note"], start=None, end=None, limit=10, wanted=None))
    assert [(r["account"], r["in_inbox"]) for r in rows] == [(ADDRESS, True), (ADDRESS, False)]
    assert "Hello there" in rows[0]["record"]
    mailbox.problem = MailError("offline")
    assert asyncio.run(reader.search_all_mail(["note"], start=None, end=None, limit=10, wanted=None)) == []


def test_a_failed_attachment_search_is_the_error_callers_know(mailbox):
    mailbox.problem = MailError("The mail server couldn't be reached.")
    with pytest.raises(G.GmailError, match="couldn't be reached"):
        asyncio.run(reader.search_attachments(ADDRESS, ["x"], None, None, 5))


def test_a_forged_google_result_proves_nothing_here(mailbox):
    forged = "mx.google.com; dmarc=pass header.from=example.org"
    publish.remember_auth(ADDRESS, message(1, auth=forged))
    assert reader.auth_results_for(ADDRESS, "<m1@example.org>") == [forged]
    assert reader.authenticated_for(ADDRESS, "m1@example.org", "dana@example.org")[0] is False
    assert reader.authenticated_for(ADDRESS, "m1@example.org", "other@example.org")[0] is False
    assert reader.authenticated_for(ADDRESS, "unknown@example.org", "dana@example.org") is None


def test_two_messages_with_one_id_have_no_evidence(mailbox):
    for n in (1, 2, 1):
        publish.remember_auth(ADDRESS, message(n, mid="same@example.org", auth="x; dkim=pass"))
    assert publish.auth_entry(ADDRESS, "same@example.org") is None


def test_the_list_file_never_names_a_secret_field(keyring):
    accounts.save(imap(), "x")
    assert set(json.loads(accounts.PATH.read_text())["accounts"][ADDRESS]) == {
        "kind", "capabilities", "name", "aliases", "auth_expired", "detail"}
