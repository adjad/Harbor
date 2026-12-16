"""Every mailbox answers wherever Gmail does: service/gmail_source.py's mail functions, and the
tools that call them, for a person with Google only, another mail server only, or both, and when
one of the two fails or is locked. Then the same functions on a Mac.

Google's API and the other provider are fakes; nothing is on a network. All mail is invented."""
from __future__ import annotations

import asyncio
import base64
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from service import gmail_source as G
from service import hostplatform
from service import mail_attachments as M
from service.providers.contacts import correspondents
from service.providers.mail import accounts, parse, publish, reader, wording
from service.providers.mail.base import READ, Account, AuthError, MailError
from service.tools import email_tools as E
from tests.fakes import linux_secrets

GOOGLE, OTHER = "robin@example.org", "robin@example.test"
NOW = int(time.time()) - 3600
PEOPLE = {"gmail": [GOOGLE], "imap": [OTHER], "both": [GOOGLE, OTHER]}
LOCKED = "Your keyring is locked. Unlock it in Settings, then try again."
GONE = "The mail server couldn't be reached."


def mail(name, n=1, labels=("INBOX",), *, file=False, auth="", ts=None, mid="") -> dict:
    """One message in the shape both kinds of provider hand over."""
    head = (f"From: Dana <dana@example.com>\r\nTo: Sam <sam@example.com>\r\nSubject: {name} {n}\r\n"
            f"Message-ID: <{mid or f'{name}{n}@example.com'}>\r\n"
            + (f"Authentication-Results: {auth}\r\n" if auth else ""))
    body = ("MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n"
            "--b\r\nContent-Type: text/plain\r\n\r\nplans\r\n--b\r\nContent-Type: text/plain; name=plan.txt\r\n"
            "Content-Disposition: attachment; filename=plan.txt\r\n\r\ninside\r\n--b--\r\n"
            if file else "\r\nplans here\r\n")
    return parse.gmail_shape((head + body).encode(), id=f"{name}{n}", ts=NOW + n if ts is None else ts, labels=labels)


class Box:
    """The other provider: searches as a server does, newest first, up to `limit`."""

    def __init__(self):
        self.mail, self.problem, self.calls, self.slow = [mail("imap", file=True)], None, [], False

    async def _ask(self, name):
        self.calls.append(name)
        if self.slow:
            await asyncio.Event().wait()
        if self.problem:
            raise self.problem

    async def search(self, terms, *, start, end, limit, attachments_only=False):
        await self._ask("search")
        found = [m for m in self.mail if end is None or int(m["internalDate"]) / 1000 < end]
        return sorted(found, key=lambda m: -int(m["internalDate"]))[:limit]

    async def find(self, rfc_id):
        await self._ask("find")
        return next((m for m in self.mail if rfc_id.strip("<>") in G._header(m["payload"], "Message-ID")), None)

    async def attachment(self, message_id, attachment_id, limit):
        await self._ask("attachment")
        return b"from the other server"

    async def sync(self, part):
        await self._ask(part)
        if part == "headers":
            await publish.headers(OTHER, self.mail)
        elif part == "sent":
            publish.sent(OTHER, [mail("imapsent", labels=("SENT",))])


class Google:
    """Gmail's API at the one function every read goes through."""

    def __init__(self):
        self.mail, self.problem, self.slow, self.calls = [mail("gmail", file=True)], None, False, []

    async def get(self, _http, path, params=None):
        self.calls.append(path)
        if self.slow:
            await asyncio.Event().wait()
        if self.problem:
            raise self.problem
        if path == "messages":
            labels = [v for k, v in params or [] if k == "labelIds"]
            return {"messages": [{"id": m["id"]} for m in self.mail if set(labels) <= set(m["labelIds"])]}
        if "/attachments/" in path:
            return {"data": base64.urlsafe_b64encode(b"from Google").decode()}
        return next(m for m in self.mail if m["id"] == path.split("/")[1])


@pytest.fixture
def world(monkeypatch, tmp_path):
    made = SimpleNamespace(keyring=linux_secrets.install(monkeypatch), box=Box(), google=Google(), linked={}, locked={},
                           latched=[])
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(accounts, "PATH", tmp_path / "mail_accounts.json")
    monkeypatch.setattr(accounts, "provider", lambda _a: made.box)
    monkeypatch.setattr(G, "connected_accounts", lambda cfg=None: {a: dict(i) for a, i in made.linked.items()})
    monkeypatch.setattr(G, "locked_accounts", lambda: dict(made.locked))
    monkeypatch.setattr(G, "_get", made.google.get)
    monkeypatch.setattr(G, "_set_use_log_latch", lambda: made.latched.append(1))
    for name in ("_last", "_errors", "_sent", "_epochs", "_locks", "_raw"):
        monkeypatch.setattr(G, name, {})
    for name in ("_meta", "_auth"):
        monkeypatch.setattr(G, name, type(getattr(G, name))(100))
    monkeypatch.setattr(E, "_external_accounts", {})
    monkeypatch.setattr(E, "_persist_composed_sources", lambda: None)
    for store in (accounts._generations, accounts._providers, publish.last, publish._sent, publish._auth,
                  reader.errors, reader._locks, reader._shut):
        store.clear()

    def have(who):
        for address in PEOPLE[who]:
            if address == GOOGLE:
                made.linked[GOOGLE] = {"refresh_token": "invented", "client_id": "invented"}
            else:
                accounts.save(Account(OTHER, "imap", frozenset({READ})), "invented-password")
    made.have = have
    return made


def ask(**more):
    return asyncio.run(G.search_all_mail(["plans"], **more))


def expire():
    accounts.mark_expired(OTHER, accounts.generation(OTHER))


# --- which accounts there are -------------------------------------------------------------------

@pytest.mark.parametrize("who", PEOPLE)
def test_mail_accounts_has_every_mailbox(world, who):
    world.have(who)
    found = G.mail_accounts()
    assert sorted(found) == sorted(PEOPLE[who]) and set(G.connected_accounts()) == set(found) - {OTHER}
    if OTHER in found:
        assert found[OTHER] == {"auth_expired": False, "provider": "imap"}
        expire()
        assert G.mail_accounts()[OTHER]["auth_expired"] is True
    if GOOGLE in found:
        assert found[GOOGLE] == world.linked[GOOGLE]


def test_an_address_connected_both_ways_is_googles_and_counted_once(world):
    world.have("imap")
    world.linked[OTHER] = {"refresh_token": "invented", "client_id": "invented"}
    G._sent[OTHER] = [{"ts": NOW, "to": "sam@example.com", "subject": "Once"}]
    publish.sent(OTHER, [mail("twice", labels=("SENT",))])
    publish.last[OTHER]["headers"] = 5.0
    reader.errors[OTHER] = GONE
    assert "provider" not in G.mail_accounts()[OTHER] and [r["subject"] for r in G.sent_rows()] == ["Once"]
    assert len(ask()) == 1 and world.box.calls == [] and G.mail_last() == {} and G.mail_errors() == {}


@pytest.mark.parametrize("who", PEOPLE)
def test_last_read_and_errors_cover_both(world, who):
    world.have(who)
    for address in PEOPLE[who]:
        (G._last if address == GOOGLE else publish.last)[address] = {"sent": 5.0}
        (G._errors if address == GOOGLE else reader.errors)[address] = GONE
    assert G.mail_last() == {a: {"sent": 5.0} for a in PEOPLE[who]}
    assert G.mail_errors() == dict.fromkeys(PEOPLE[who], GONE)
    reader.errors[OTHER] = ""               # how a read that worked leaves it
    assert OTHER not in G.mail_errors()


def test_locked_accounts_of_both_kinds(world):
    world.have("imap")
    world.locked[GOOGLE] = LOCKED
    reader._shut[OTHER] = LOCKED
    assert G.mail_locked() == {GOOGLE: LOCKED, OTHER: LOCKED}


# --- sent mail ------------------------------------------------------------------------------------

@pytest.mark.parametrize("who", PEOPLE)
def test_sent_rows_and_correspondents_count_each_message_once(world, who):
    world.have(who)
    for address in PEOPLE[who]:
        if address == GOOGLE:
            G._sent[GOOGLE] = [{"ts": NOW, "to": "Sam <sam@example.com>", "subject": "g", "message_id": "g"}]
        else:
            publish.sent(OTHER, [mail("imapsent", labels=("SENT",))])
    assert sorted(r["account"] for r in G.sent_rows()) == sorted(PEOPLE[who])
    [sam] = [c for c in correspondents.correspondents(mine=set()) if c.address == "sam@example.com"]
    assert sam.sent_count == len(PEOPLE[who])
    assert bool(world.latched) == (GOOGLE in PEOPLE[who])       # Google's latch is for Google's data


def test_sent_rows_when_one_is_locked_or_gone(world):
    world.have("imap")
    world.locked[GOOGLE] = LOCKED
    G._sent[GOOGLE] = [{"ts": NOW, "to": "x@example.com"}]
    publish.sent(OTHER, [mail("imapsent", labels=("SENT",))])
    assert [r["account"] for r in G.sent_rows()] == [OTHER]
    accounts.remove(OTHER)
    assert G.sent_rows() == []


# --- searching all mail ---------------------------------------------------------------------------

@pytest.mark.parametrize("who", PEOPLE)
def test_search_covers_every_mailbox(world, who):
    world.have(who)
    missing: dict = {}
    rows = ask(missing=missing)
    assert sorted(r["account"] for r in rows) == sorted(PEOPLE[who]) and missing == {}
    assert all(r["in_inbox"] and "plans" in r["record"] for r in rows)
    assert bool(world.latched) == (GOOGLE in PEOPLE[who])


def test_search_can_be_for_one_account(world):
    world.have("both")
    world.locked["shut@example.org"] = LOCKED
    for account in (GOOGLE, OTHER):
        missing: dict = {}
        assert [r["account"] for r in ask(accounts={account.upper()}, missing=missing)] == [account] and missing == {}


FAILURES = [(MailError(GONE), GONE), (RuntimeError("private words"), "Harbor couldn't search this mailbox."),
            (AuthError("Refused."), f"Refused. {wording.RECONNECT_HINT}"),
            (MailError(LOCKED, "secret_store_locked"), LOCKED)]


@pytest.mark.parametrize("problem,why", FAILURES)
def test_search_names_the_other_server_when_it_fails(world, problem, why, capsys):
    world.have("both")
    world.box.problem = problem
    missing: dict = {}
    assert [r["account"] for r in ask(missing=missing)] == [GOOGLE]
    assert missing == {OTHER: why} and "private" not in capsys.readouterr().out


@pytest.mark.parametrize("problem,why", [(G.GmailError("Google said no."), "Google said no."),
                                         (httpx.ReadTimeout("x"), "Google took too long to answer."),
                                         (httpx.ConnectError("private words"), "Google could not be reached.")])
def test_search_names_google_when_it_fails(world, problem, why):
    world.have("both")
    world.google.problem = problem
    missing: dict = {}
    assert [r["account"] for r in ask(missing=missing)] == [OTHER] and missing == {GOOGLE: why}


@pytest.mark.parametrize("slow", ["box", "google"])
def test_a_slow_account_costs_only_its_own_results(world, slow, monkeypatch):
    world.have("both")
    getattr(world, slow).slow = True        # its answer never comes (an Event that is never set)
    # Each side has its own limit: only the slow one's is short, so the other never runs out of
    # time however busy the machine is.
    short, long = (reader, G) if slow == "box" else (G, reader)
    monkeypatch.setattr(short, "SEARCH_TIMEOUT_S", 0.05)
    monkeypatch.setattr(long, "SEARCH_TIMEOUT_S", 60.0)
    missing: dict = {}
    kept, lost = (GOOGLE, OTHER) if slow == "box" else (OTHER, GOOGLE)
    assert [r["account"] for r in ask(missing=missing)] == [kept]
    assert list(missing) == [lost] and "too long" in missing[lost]


def test_expired_and_locked_accounts_are_named_and_not_asked(world):
    world.have("both")
    world.linked[GOOGLE]["auth_expired"] = 1
    world.locked["shut@example.org"] = LOCKED
    expire()
    missing: dict = {}
    assert ask(missing=missing) == [] and world.box.calls == [] and world.google.calls == []
    assert set(missing) == {GOOGLE, OTHER, "shut@example.org"} and wording.RECONNECT_HINT in missing[OTHER]
    assert missing["shut@example.org"] == LOCKED and "Privacy" not in missing[GOOGLE]


def test_sent_mail_never_crowds_out_what_was_received(world):
    """Thirty sent messages newer than the three received ones: all three are still found."""
    world.have("imap")
    world.box.mail = ([mail("sent", n, ("SENT",)) for n in range(100, 130)] + [mail("got", n) for n in range(1, 4)]
                      + [mail("junk", 50, ("SPAM",))])
    rows = ask(limit=2)
    assert ["got 3" in rows[0]["record"], "got 2" in rows[1]["record"], len(rows)] == [True, True, 2]
    assert len(ask(limit=10)) == 3


def test_paging_stops_when_a_whole_page_is_one_second(world):
    world.have("imap")
    world.box.mail = [mail("sent", n, ("SENT",), ts=NOW) for n in range(5)] + [mail("got", 1, ts=NOW - 9)]
    assert ask(limit=3) == [] and len(world.box.calls) == 2


def test_a_copy_in_a_second_folder_is_one_result(world):
    world.have("imap")
    world.box.mail = [mail("got", 1, mid="same@example.com", ts=NOW),
                      mail("copy", 1, (), mid="same@example.com", ts=NOW), mail("old", 1, ts=NOW - 50)]
    assert len(ask(limit=3)) == 2


def test_what_was_found_is_kept_when_looking_further_fails(world):
    world.have("imap")
    world.box.mail = [mail("got", 9)] + [mail("sent", n, ("SENT",)) for n in range(3, 6)]
    first = world.box.search

    async def once(*a, **k):
        if "search" in world.box.calls:
            raise MailError(GONE)
        return await first(*a, **k)
    world.box.search = once
    missing: dict = {}
    assert len(ask(limit=2, missing=missing)) == 1 and missing == {OTHER: GONE}, "older mail may be missing"


def test_an_account_removed_during_a_search_gives_nothing(world):
    world.have("imap")
    first = world.box.search

    async def removed(*a, **k):
        found = await first(*a, **k)
        accounts.remove(OTHER)
        return found
    world.box.search = removed
    assert ask() == [] and publish._auth == {}


def test_an_account_removed_before_the_next_page_gives_nothing(world):
    world.have("imap")
    world.box.mail = [mail("got", 9)] + [mail("sent", n, ("SENT",)) for n in range(3, 6)]
    first = world.box.search

    async def removed(*a, **k):
        if "search" in world.box.calls:
            accounts.remove(OTHER)
            raise MailError(GONE)
        return await first(*a, **k)
    world.box.search = removed
    missing: dict = {}
    assert ask(limit=2, missing=missing) == [] and missing == {}


# --- attachments ------------------------------------------------------------------------------------

@pytest.mark.parametrize("account,data", [(GOOGLE, b"from Google"), (OTHER, b"from the other server")])
@pytest.mark.parametrize("who", PEOPLE)
def test_files_are_found_and_fetched_from_their_own_account(world, who, account, data):
    world.have(who)

    async def go():
        [row] = await G.search_attachments(account, ["plans"], None, None)
        again = await G.find_by_rfc_id(account, row["rfc_message_id"])
        return row, again, await G.attachment_bytes(account, row["message_id"], "part-1")
    if account not in PEOPLE[who]:
        with pytest.raises(G.GmailError):
            asyncio.run(go())
        return
    row, again, got = asyncio.run(go())
    assert row == again and row["account"] == account and row["attachments"][0]["name"] == "plan.txt" and got == data
    assert bool(world.box.calls) == (account == OTHER) and bool(world.google.calls) == (account == GOOGLE)


@pytest.mark.parametrize("problem,advice", [(MailError(GONE), ""), (AuthError("Refused."), wording.RECONNECT_HINT),
                                            (MailError(LOCKED, "secret_store_locked"), LOCKED)])
def test_a_refusal_carries_what_would_help(world, problem, advice):
    world.have("both")
    world.box.problem = problem
    for call in (lambda: G.search_attachments(OTHER, ["x"], None, None),
                 lambda: G.find_by_rfc_id(OTHER, "a@example.com"), lambda: G.attachment_bytes(OTHER, "m", "a")):
        with pytest.raises(G.GmailError) as caught:
            asyncio.run(call())
        assert str(caught.value) == str(problem) and caught.value.advice == advice


def test_a_refused_password_is_not_tried_by_a_read(world):
    world.have("imap")
    expire()
    for call in (lambda: G.search_attachments(OTHER, ["x"], None, None),
                 lambda: G.find_by_rfc_id(OTHER, "a@example.com"), lambda: G.attachment_bytes(OTHER, "m", "a")):
        with pytest.raises(G.GmailError, match="no longer accepts"):
            asyncio.run(call())
    assert world.box.calls == []


def find(account=None):
    return asyncio.run(M._find_core("plans", None, None, None, account, 5, "mail", 10, True))


@pytest.mark.parametrize("who", PEOPLE)
def test_the_attachment_tool_looks_in_every_mailbox(world, who):
    world.have(who)
    found = find()
    assert sorted(a for e in found.chosen for a in e.gmail) == sorted(PEOPLE[who]) and found.notes == []
    for email in found.chosen:
        data, _where = asyncio.run(M.fetch(email, email.files[0], deadline=time.monotonic() + 30))
        assert data.strip() in (b"inside", b"from Google", b"from the other server")


def test_the_attachment_tool_says_who_is_missing_and_why(world):
    world.have("both")
    world.locked["shut@example.org"] = LOCKED
    for problem, says in ((MailError(GONE), "just now"), (AuthError("Refused."), "reconnecting it"),
                          (MailError(LOCKED, "secret_store_locked"), LOCKED)):
        world.box.problem = problem
        found = find()
        assert [e.gmail for e in found.chosen] == [[GOOGLE]] and found.accounts == [GOOGLE, OTHER]
        [other] = [n for n in found.notes if n.startswith(OTHER)]
        assert says in other and f"shut@example.org couldn't be searched. {LOCKED}" in found.notes
    named = find("shut@")
    assert named.chosen == [] and named.notes == [f"shut@example.org couldn't be searched. {LOCKED}"]


def test_with_only_a_locked_account_the_tool_does_not_say_none_is_connected(world):
    world.locked[GOOGLE] = LOCKED
    assert find().notes == [f"{GOOGLE} couldn't be searched. {LOCKED}"]
    world.locked.clear()
    assert find().notes == [wording.NO_ACCOUNT]


@pytest.mark.parametrize("problem,says,silent", [
    (MailError(GONE), "couldn't give it up.", "Reconnect"), (AuthError("Refused."), wording.RECONNECT_HINT, "keyring"),
    (MailError(LOCKED, "secret_store_locked"), LOCKED, "Reconnect")])
def test_a_file_that_cant_be_fetched_gets_the_right_advice(world, problem, says, silent):
    world.have("imap")
    world.box.problem = problem
    email = M._Email("k", NOW, rfc="imap1@example.com")
    held = M._File("plan.txt", 6, gmail_account=OTHER, gmail_message="m", gmail_attachment="a")
    for f in (held, M._File("plan.txt", 6)):
        with pytest.raises(M._Unreadable) as caught:
            asyncio.run(M.fetch(email, f, deadline=time.monotonic() + 30))
        text = str(caught.value)
        assert (says in text or f is not held and says == "couldn't give it up.") and silent not in text
        assert "Gmail" not in text


def test_files_read_before_are_searched_by_account(world, monkeypatch):
    from service import attachment_store
    world.have("both")
    jobs = []
    monkeypatch.setattr(attachment_store, "search_checked", lambda words, **k: jobs.append(k) or ([], False))
    M._search_inside("plans", None, None, None, "example.test", "mail")
    assert [j.get("account") for j in jobs if j["source"] == "gmail"] == [OTHER]


# --- who sent it --------------------------------------------------------------------------------------

FORGED = "mx.google.com; dmarc=pass header.from=example.com"


@pytest.mark.parametrize("who", PEOPLE)
def test_a_sender_is_proven_only_by_its_own_provider(world, who):
    world.have(who)
    for address in PEOPLE[who]:
        if address == GOOGLE:
            G._remember_auth(GOOGLE, "g1", G.parse_metadata(mail("same", auth=FORGED)))
        else:
            publish.remember_auth(OTHER, mail("same", auth=FORGED))
        assert G.auth_results_for(address.upper(), "<same1@example.com>") == [FORGED]
        verdict = G.authenticated_for(address, "same1@example.com", "dana@example.com")
        assert verdict[0] is (address == GOOGLE)
        assert G.authenticated_for(address, "same1@example.com", "else@example.com")[0] is False
        assert G.authenticated_for(address, "never-seen@example.com", "dana@example.com") is None


def test_googles_evidence_is_never_used_for_another_servers_account(world):
    world.have("imap")
    G._remember_auth(OTHER, "g1", G.parse_metadata(mail("same", auth=FORGED)))      # left from an earlier sign-in
    assert G.authenticated_for(OTHER, "same1@example.com", "dana@example.com") is None
    assert G.auth_results_for(OTHER, "same1@example.com") is None


# --- refreshing ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("who", PEOPLE)
def test_a_refresh_reads_every_mailbox(world, who, monkeypatch):
    world.have(who)
    read = []

    async def google(account, parts):
        read.append((account, *parts))
        return True
    monkeypatch.setattr(G, "_sync_account", google)
    asyncio.run(G.refresh_if_stale(parts=("headers", "sent")))
    assert read == [(GOOGLE, p) for p in ("headers", "sent") if GOOGLE in PEOPLE[who]]
    assert sorted(world.box.calls) == (["headers", "sent"] if OTHER in PEOPLE[who] else [])
    assert sorted(E._external_accounts) == sorted(PEOPLE[who])
    asyncio.run(G.refresh_if_stale(parts=("headers",)))
    assert len(world.box.calls) in (0, 2)           # fresh: not read again


def test_one_failing_refresh_leaves_the_other(world, monkeypatch):
    world.have("both")
    world.box.problem = MailError(GONE)

    async def google(account, parts):
        G._last.setdefault(account, {})[parts[0]] = time.time()
        return True
    monkeypatch.setattr(G, "_sync_account", google)
    asyncio.run(G.refresh_if_stale())
    assert G.mail_last()[GOOGLE]["headers"] and OTHER not in G.mail_last() and G.mail_errors() == {OTHER: GONE}


def test_a_refresh_does_not_wait_for_a_stuck_background_read(world, monkeypatch):
    world.have("imap")
    waited = []
    real = asyncio.wait_for

    async def short(work, timeout):
        waited.append(timeout)
        return await real(work, min(timeout, 0.1))
    monkeypatch.setattr(reader.asyncio, "wait_for", short)

    async def go():
        async with reader._locks.setdefault((OTHER, "headers"), asyncio.Lock()):     # a read that never ends
            await G.refresh_if_stale(timeout=3)
    asyncio.run(go())
    assert waited == [4.0] and world.box.calls == [] and G.mail_errors() == {}


# --- the mail tools --------------------------------------------------------------------------------------

@pytest.mark.parametrize("who", PEOPLE)
def test_the_cache_knows_whose_each_mailbox_is(world, who):
    world.have(who)
    asyncio.run(E._ensure_email_cache())
    assert {a: i.get("provider") for a, i in E._external_accounts.items()} == {
        a: "imap" if a == OTHER else None for a in PEOPLE[who]}


def test_an_address_that_moves_to_google_loses_its_old_provider(world):
    world.have("imap")
    E.configure_external_accounts({})
    assert E._external_accounts[OTHER]["provider"] == "imap"
    world.linked[OTHER] = {"refresh_token": "invented", "client_id": "invented"}
    E.configure_external_accounts(G.connected_accounts())
    assert "provider" not in E._external_accounts[OTHER]


@pytest.mark.parametrize("who", PEOPLE)
def test_a_search_past_the_inbox(world, who):
    world.have(who)
    assert "archived mail in your connected accounts" in E._beyond_reach_text()
    rows, archive, notes = asyncio.run(E._search_beyond_inbox("plans", None, None, None))
    assert sorted(r["account"] for r in rows) == sorted(PEOPLE[who]) and archive == [] and notes == []


def test_a_search_past_the_inbox_says_who_is_missing(world):
    world.have("both")
    world.box.problem = MailError(GONE)
    world.locked["shut@example.org"] = LOCKED
    rows, _, notes = asyncio.run(E._search_beyond_inbox("plans", None, None, None))
    assert [r["account"] for r in rows] == [GOOGLE]
    assert notes == [f"Archived mail in {OTHER} couldn't be searched in full: {GONE[:-1]}",
                     f"Archived mail in shut@example.org couldn't be searched in full: {LOCKED[:-1]}"]
    _, _, notes = asyncio.run(E._search_beyond_inbox("plans", GOOGLE, None, None))
    assert notes == []                      # not asked about the others
    world.linked.clear()
    accounts.remove(OTHER)
    _, _, notes = asyncio.run(E._search_beyond_inbox("plans", None, None, None))
    assert len(notes) == 1 and "shut@" in notes[0]


@pytest.mark.parametrize("who", PEOPLE)
def test_the_sent_mail_tool(world, who):
    world.have(who)
    for address in PEOPLE[who]:
        if address == GOOGLE:
            G._sent[GOOGLE] = [{"ts": NOW, "to": "sam@example.com", "subject": "from-google", "message_id": "g"}]
            G._last[GOOGLE] = {"sent": time.time()}
        else:
            publish.sent(OTHER, [mail("from-imap", labels=("SENT",))])
    text = asyncio.run(E.sent_emails_view())
    assert ("from-google" in text) == (GOOGLE in PEOPLE[who]) and ("from-imap" in text) == (OTHER in PEOPLE[who])
    assert "hasn't been read" not in text and "couldn't" not in text


def test_the_sent_mail_tool_says_what_it_has_not_read(world):
    world.have("both")
    G._last[GOOGLE] = {"sent": time.time()}
    world.locked["shut@example.org"] = LOCKED
    text = asyncio.run(E.sent_emails_view())
    assert f"{OTHER}'s sent mail hasn't been read yet." in text and GOOGLE + "'s" not in text
    assert f"shut@example.org's sent mail couldn't be read. {LOCKED}" in text
    assert "shut@" not in asyncio.run(E.sent_emails_view(account=GOOGLE))
    world.linked.clear()
    accounts.remove(OTHER)
    assert asyncio.run(E.sent_emails_view()) == LOCKED
    world.locked.clear()
    assert asyncio.run(E.sent_emails_view()) == wording.NO_ACCOUNT


def test_google_wording_stays_googles(world):
    """Another mail account is not a Google account: Harbor must not say it reads its Calendar."""
    from service import harbor_about
    world.have("imap")
    assert harbor_about._google_connected() is False


# --- a Mac --------------------------------------------------------------------------------------------------


def test_whats_my_address_names_every_mailbox(world):
    from service.tools import misc_t1
    world.have("imap")
    said = misc_t1._accounts_report()
    assert f"Other email accounts connected to Harbor: {OTHER} (work or school)." in said
    assert "Work or school addresses (not a personal mail provider): " + OTHER in said
    assert "(Settings links one)" in said and "Apple" not in said and "▸" not in said


def test_a_mac_answers_from_google_alone(world, monkeypatch):
    """With another mailbox on disk and in memory, which a Mac never has, so anything that looked shows."""
    world.have("both")
    publish.sent(OTHER, [mail("imapsent", labels=("SENT",))])
    publish.remember_auth(OTHER, mail("same", auth=FORGED))
    reader.errors[OTHER] = GONE
    world.locked["shut@example.org"] = LOCKED
    G._sent[GOOGLE] = [{"ts": NOW, "to": "sam@example.com", "subject": "g"}]
    G._last[GOOGLE] = {"headers": time.time(), "sent": 5.0}
    G._errors[GOOGLE] = "x"
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    for name in ("connected", "owns", "locked", "sent_rows", "search_all_mail", "search_attachments", "find_by_rfc_id",
                 "attachment_bytes", "auth_results_for", "authenticated_for", "refresh"):
        monkeypatch.setattr(reader, name, lambda *a, _n=name, **k: pytest.fail(f"a Mac asked reader.{_n}"))
    assert G.mail_accounts() == G.connected_accounts() == world.linked
    assert G.mail_last() is G._last and G.mail_errors() is G._errors and G.mail_locked() == {}
    assert G.sent_rows() == [{"ts": NOW, "to": "sam@example.com", "subject": "g", "account": GOOGLE}]
    missing: dict = {}
    assert [r["account"] for r in ask(missing=missing)] == [GOOGLE] and missing == {}
    world.google.problem = G.GmailError("x")
    assert ask(missing=missing) == [] and missing == {}
    assert G.auth_results_for(OTHER, "same1@example.com") is None
    assert G.authenticated_for(OTHER, "same1@example.com", "dana@example.com") is None
    for call in (lambda: G.search_attachments(OTHER, ["x"], None, None),
                 lambda: G.find_by_rfc_id(OTHER, "a@example.com"), lambda: G.attachment_bytes(OTHER, "m", "a")):
        with pytest.raises(G.GmailError, match="not connected"):
            asyncio.run(call())
    asyncio.run(G.refresh_if_stale())
    assert list(E._external_accounts) == [GOOGLE] and "provider" not in E._external_accounts[GOOGLE]
    assert correspondents._sent_rows() == [(NOW, "sam@example.com")]


MAC = """
import asyncio, sys
from service import hostplatform
hostplatform.IS_LINUX = False
from service import gmail_source as G
async def go():
    assert G.mail_accounts() == {} and G.mail_last() == {} and G.mail_errors() == {} and G.mail_locked() == {}
    assert G.sent_rows() == [] and await G.search_all_mail(["plans"]) == []
    assert G.auth_results_for("a@example.org", "m") is None and G.authenticated_for("a@example.org", "m", "b") is None
    for call in (G.search_attachments("a@example.org", ["x"], None, None),
                 G.find_by_rfc_id("a@example.org", "m@example.org"), G.attachment_bytes("a@example.org", "m", "a")):
        try:
            await call
        except G.GmailError as exc:
            assert "not connected" in str(exc)
        else:
            raise AssertionError("answered")
before = {m for m in sys.modules if m.startswith("service.providers.mail")}
asyncio.run(go())
print("gmail_source", sorted(before | {m for m in sys.modules if m.startswith("service.providers.mail")}))
async def tools():
    await G.refresh_if_stale()
    from service import mail_attachments as M
    from service.tools import email_tools as E
    from service.providers.contacts import correspondents
    E.configure_external_accounts(G.mail_accounts())
    E._beyond_reach_text()
    assert correspondents._sent_rows() == []
    assert M._search_inside("plans", None, None, None, "a@example.org", "mail") == []
asyncio.run(tools())
print("tools", sorted(m for m in sys.modules if m.startswith("service.providers.mail")))
"""


def test_a_mac_never_loads_the_other_providers(tmp_path):
    """A fresh process. The tools load the package for its wording, as they did before; nothing that reads mail."""
    env = {**os.environ, "HARBOR_HOME": str(tmp_path), "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, "-c", MAC], cwd=Path(__file__).parents[1], env=env, capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    lines = [line for line in done.stdout.splitlines() if line.startswith(("gmail_source", "tools"))]
    assert lines == ["gmail_source []", "tools ['service.providers.mail', 'service.providers.mail.wording']"]
