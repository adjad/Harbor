"""Harbor's IMAP mailbox (service/providers/mail/imap.py) against an in-process server: what it
reads, what it refuses, and that it neither changes mail by reading it nor gives a secret away."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import random
import re
import ssl
import sys
import threading
import time
import traceback
import types

import pytest

from service import gmail_source as G
from service.providers.mail import accounts, compose, imap, parse, publish, smtp, tls
from service.providers.mail.base import (MODIFY, READ, SEND, SUCCEEDED, Account, AuthError, Commit, MailError,
                                         MessageGone, Outgoing, SendResult, unknown)
from tests.fakes import imap_server, smtp_server
from tests.fakes.imap_server import PASSWORD, USER, ImapServer

pytestmark = pytest.mark.skipif(not smtp_server.have_openssl(), reason="needs the openssl command")
NOW = time.time()
DAY = 86400


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    return smtp_server.authority(tmp_path_factory.mktemp("certs"))


@pytest.fixture(autouse=True)
def world(monkeypatch, certs):
    """The saved password, what is published, and which sign-ins were marked as refused."""
    monkeypatch.setattr(tls, "EXTRA_CA_FILE", certs[0])
    state = types.SimpleNamespace(password=PASSWORD, expired=[], published={}, cloud=False, generation=1)
    monkeypatch.setattr(accounts, "secret", lambda address, kind: state.password)
    monkeypatch.setattr(accounts, "mark_expired",
                        lambda address, generation: state.expired.append((address, generation)))
    monkeypatch.setattr(accounts, "generation", lambda address: state.generation)
    monkeypatch.setattr(G, "_cloud", lambda: state.cloud)
    monkeypatch.setattr(G, "_cached_history_lines", lambda account: {})

    async def store(account, **parts):
        state.published.update(parts)
    monkeypatch.setattr(publish, "_store", store)
    publish.forget(USER)
    yield state
    publish.forget(USER)


@pytest.fixture
def server(certs):
    with ImapServer(certs[1], certs[2]) as made:
        yield made


def account(server, *, security="tls", host="localhost", capabilities=(READ, SEND, MODIFY), **detail) -> Account:
    return Account(USER, "imap", frozenset(capabilities), name="Robin Wren", detail={
        "imap": {"host": host, "port": server.port, "security": security},
        "smtp": {"host": "localhost", "port": 1, "security": "tls"},
        "username": USER, "auth": "password", "sent_copy": "append", "fingerprint": "", **detail})


@pytest.fixture
def box(server):
    return imap.ImapProvider(account(server))


def mail(subject="Lunch", body="See you at noon", sender="Dana <dana@example.org>", to=USER, mid="", extra="") -> bytes:
    mid = mid or f"{abs(hash((subject, body, sender))):x}@example.org"
    return (f"From: {sender}\r\nTo: {to}\r\nSubject: {subject}\r\nMessage-ID: <{mid}>\r\n{extra}"
            f"\r\n{body}\r\n").encode()


def big(size=600_000, mid="big@example.org") -> bytes:
    import base64
    data = base64.encodebytes(b"\x01\x02" * (size // 2)).replace(b"\n", b"\r\n")
    return (b"From: Dana <dana@example.org>\r\nTo: robin@example.test\r\nSubject: Plans\r\nMessage-ID: <" + mid.encode()
            + b">\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=\"aa\"\r\n\r\npreamble\r\n--aa\r\n"
            b"Content-Type: multipart/alternative; boundary=\"bb\"\r\n\r\n--bb\r\nContent-Type: text/plain; "
            b"charset=\"iso-8859-1\"\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\nCaf=E9 at noon\r\n--bb\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n"
            b"Content-Transfer-Encoding: base64\r\n\r\nPGI+Q2Fmw6k8L2I+\r\n--bb--\r\n"
            b"\r\n--aa\r\nContent-Type: application/pdf; name*=utf-8''Pl%C3%A4ne.pdf\r\n"
            b"Content-Transfer-Encoding: base64\r\n"
            b"Content-Disposition: attachment;\r\n filename*=utf-8''Pl%C3%A4ne.pdf\r\n\r\n" + data
            + b"--aa\r\nContent-Type: message/rfc822\r\n\r\nFrom: kim@example.org\r\n"
            b"Subject: Inner\r\n\r\ninner text\r\n"
            b"--aa\r\nContent-Type: text/plain\r\nContent-Disposition: attachment\r\n\r\na text file\r\n--aa--\r\n")


def shape_of(part: dict):
    return (part["partId"], part["mimeType"], part["filename"], part["body"].get("attachmentId"),
            part["body"].get("data"), [shape_of(p) for p in part.get("parts", [])])


def lines(block: str) -> list[list[str]]:
    return [row.split("\x01") for row in block.split("\n") if row]


# --- signing in ----------------------------------------------------------------------------------

@pytest.mark.parametrize("without", [(), ("AUTH=PLAIN",), ("AUTH=PLAIN", "LITERAL+")])
async def test_signs_in_and_looks_without_changing_anything(server, monkeypatch, without):
    server.capabilities = [c for c in server.capabilities if c not in without]
    server.folder("INBOX").add(mail())
    checked = []

    async def smtp_check(account, password):
        checked.append(password == PASSWORD)
    monkeypatch.setattr(smtp, "check", smtp_check)
    await imap.ImapProvider(account(server)).check()
    assert checked == [True]
    assert server.commands[-1] == "EXAMINE INBOX" and not server.folder("INBOX").flags_of(1)
    await imap.ImapProvider(account(server, capabilities=(READ,))).check()
    assert checked == [True]


async def test_a_refused_password_is_asked_once_and_marked(server, world):
    world.password = "invented-wrong-password"
    box = imap.ImapProvider(account(server))
    for _ in range(3):
        with pytest.raises(AuthError) as caught:
            await box.sync("headers")
        assert caught.value.kind == "imap_auth_failed"
    assert server.count("AUTHENTICATE") == 1 and world.expired == [(USER, 1)] and not world.published


@pytest.mark.parametrize("answer", [b"NO [UNAVAILABLE] later", b"NO [INUSE] busy", b"NO [LIMIT] slow down",
                                    b"NO Too many simultaneous connections", b"BAD what"])
async def test_not_now_is_not_a_refused_password(server, world, answer):
    server.answers["AUTHENTICATE"] = answer
    box = imap.ImapProvider(account(server))
    with pytest.raises(MailError) as caught:
        await box.sync("headers")
    assert not isinstance(caught.value, AuthError) and not world.expired
    del server.answers["AUTHENTICATE"]
    await box.sync("headers")


@pytest.mark.parametrize("password", ["pässwörd-invented", 'quo"te\\slash', "x" * 2000])
async def test_passwords_with_unusual_characters_arrive_whole(server, world, monkeypatch, password):
    monkeypatch.setattr(imap_server, "PASSWORD", password)
    world.password = password
    for words in (server.capabilities, [c for c in server.capabilities if c != "AUTH=PLAIN"], ["IMAP4rev1"]):
        server.capabilities = words
        await imap.check(account(server), password)


async def test_no_password_without_encryption(certs, world):
    with ImapServer(certs[1], certs[2], implicit=False) as server:
        box = imap.ImapProvider(account(server, security="starttls"))
        await box.sync("headers")
        assert server.commands[:3] == ["CAPABILITY", "STARTTLS", "CAPABILITY"] and not server.plain_auth
        server.capabilities.remove("STARTTLS")
        before = len(server.commands)
        with pytest.raises(MailError) as caught:
            await imap.check(account(server, security="starttls"), PASSWORD)
        assert caught.value.kind == "certificate" and server.commands[before:] == ["CAPABILITY"]
        server.capabilities.append("STARTTLS")
        for after in (b"* CAPABILITY IMAP4rev1\r\n",):          # words slipped in before the encryption
            server.after_starttls = after
            with pytest.raises(MailError):
                await imap.check(account(server, security="starttls"), PASSWORD)
        assert not server.plain_auth


async def test_a_greeting_that_skips_the_sign_in_is_refused(server):
    server.greeting = b"* PREAUTH welcome"
    with pytest.raises(MailError):
        await imap.check(account(server), PASSWORD)
    assert "AUTHENTICATE" not in server.commands


async def test_certificates_are_always_checked(server, tmp_path, certs, monkeypatch):
    der = ssl.PEM_cert_to_DER_cert(open(certs[1], encoding="ascii").read())
    good = hashlib.sha256(der).hexdigest()
    with pytest.raises(MailError) as caught:            # the right authority, the wrong name
        await imap.check(account(server, host="127.0.0.1"), PASSWORD)
    assert caught.value.kind == "certificate"
    monkeypatch.setattr(tls, "EXTRA_CA_FILE", smtp_server.authority(tmp_path, "other")[0])
    for fingerprint in ("", "0" * 64):
        with pytest.raises(MailError) as caught:
            await imap.check(account(server, fingerprint=fingerprint), PASSWORD)
        assert caught.value.kind == "certificate"
    assert not server.count("AUTHENTICATE")
    await imap.check(account(server, fingerprint=good), PASSWORD)       # a bridge on this computer
    context, _check = imap.ssl_context_for({"host": "mail.example.org"}, good)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


async def test_the_password_and_server_words_stay_out_of_errors_and_logs(server, world):
    world.password = "invented-wrong-password"
    shown = io.StringIO()
    with contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown):
        for words in (server.capabilities, [c for c in server.capabilities if c != "AUTH=PLAIN"]):
            server.capabilities = words
            box = imap.ImapProvider(account(server))
            with pytest.raises(MailError) as caught:
                await box.sync("headers")
            error = caught.value
            seen = "".join(traceback.format_exception(error)) + repr(box.__dict__) + repr(error)
            while error := (error.__cause__ or error.__context__):
                seen += repr(error) + repr(error.args)
            assert world.password not in seen and "AUTHENTICATIONFAILED" not in seen
        world.password = PASSWORD
        box = imap.ImapProvider(account(server))
        await box.sync("headers")
        held = box._connection
        assert PASSWORD not in repr(vars(held)) and PASSWORD not in repr(vars(box))
    assert "invented" not in shown.getvalue()


@pytest.mark.parametrize("server_detail", [{}, {"host": "localhost", "port": 1, "security": "none"},
                                           {"host": "localhost", "port": "993", "security": "tls"}])
async def test_settings_that_make_no_sense(server, server_detail):
    broken = account(server)
    broken.detail["imap"] = server_detail
    with pytest.raises(MailError):
        await imap.check(broken, PASSWORD)


# --- ids ---------------------------------------------------------------------------------------------

def test_ids_round_trip_and_are_safe():
    for name in (b"INBOX", b"Work/Invoices.2026 (old)", imap_server.utf7("Réunions 会议"), b'a"b\\c', b"x" * 900):
        made = imap.make_id(name, 4294967295, 7)
        assert G._SAFE_ID.match(made) and imap.split_id(made) == (name, 4294967295, 7)
    for wrong in ("", "INBOX", "SU5CT1g.1", "SU5CT1g.0.1", "SU5CT1g.1.0", "SU5CT1g.1.4294967296", "SU5CT1g.1.1\r\nX",
                  "SU5CT1h.1.1.1", "DQo.1.1", "SU5CT1g.01.1", "SU5CT1h=.1.1", None, "SU5CT1g.1.1\n"):
        with pytest.raises(MailError):
            imap.split_id(wrong)


async def test_an_id_from_before_the_folder_was_renumbered_is_gone(server, box):
    inbox = server.folder("INBOX")
    inbox.add(mail("First", mid="one@example.org"))
    found = await box.find("<one@example.org>")
    assert await box.raw(found["id"], 10_000) == inbox.mail[0].raw
    inbox.validity = 2
    await box.sync("sent")                  # another folder is opened in between
    for ask in (box.raw(found["id"], 10_000), box.attachment(found["id"], "1", 10_000)):
        with pytest.raises(MessageGone):
            await ask
    inbox.validity = 1
    await box.sync("sent")
    inbox.mail.clear()
    with pytest.raises(MessageGone):
        await box.raw(found["id"], 10_000)


# --- syncing --------------------------------------------------------------------------------------------

async def test_headers_newest_first_then_a_quiet_inbox_costs_two_questions(server, box, world, monkeypatch):
    monkeypatch.setattr(G, "HEADERS_LIMIT", 3)
    inbox = server.folder("INBOX")
    for n in range(5):
        inbox.add(mail(f"Note {n}"), NOW - 5 * DAY + n * 100, {rb"\Seen"} if n == 4 else ())
    inbox.flags_of(4).add(rb"\Deleted")
    await box.sync("headers")
    rows = lines(world.published["headers"])
    assert [r[8] for r in rows[:-1]] == ["Note 4", "Note 2"] and [r[2] for r in rows[:-1]] == ["R", "U"]
    assert rows[0][1] == str(int(NOW - 5 * DAY + 400)) and rows[0][6] == "dana@example.org"
    assert rows[-1][-3:] == ["2", "0", "1"]
    assert all(m.flags <= {rb"\Seen", rb"\Deleted"} for m in inbox.mail) and not inbox.flags_of(3)
    inbox.flags_of(5).clear()
    server.commands.clear()
    await box.sync("headers")
    assert lines(world.published["headers"])[0][2] == "U"
    asked = [c for c in server.commands if c.startswith("UID")]
    assert len(asked) == 2 and asked[0].startswith("UID SEARCH") and asked[1] == "UID FETCH 3:5 (UID FLAGS)"


async def test_an_empty_inbox(server, box, world):
    for part in ("headers", "raw", "history", "sent"):
        await box.sync(part)
    assert lines(world.published["headers"])[-1][-3:] == ["0", "0", "0"] and world.published["raw"] == ""
    assert (await box.index(30, 10)) == ([], False)


async def test_a_renumbered_inbox_is_read_again(server, box, world):
    inbox = server.folder("INBOX")
    inbox.add(mail("Old", mid="same@example.org"))
    await box.sync("headers")
    await box.sync("raw")
    inbox.mail.clear()
    inbox.validity, inbox.next_uid = 9, 1
    inbox.add(mail("New", mid="same@example.org"))
    await box.sync("headers")
    await box.sync("raw")
    assert [r[8] for r in lines(world.published["headers"])[:-1]] == ["New"]
    assert world.published["raw"].split("\x01")[6] == "New"
    assert all(".9." in key for key in (*box._meta, *box._records))
    assert publish.auth_entry(USER, "<same@example.org>")["provider_id"] == imap.make_id(b"INBOX", 9, 1)


async def test_filed_mail_and_spam_come_with_the_headers(server, box, world, monkeypatch):
    monkeypatch.setattr(G, "FOLDER_LIMIT", 2)
    money = server.make("Finanzen & Büro")
    money.add(mail("Bill"), NOW - 100)
    money.add(mail("Read already"), NOW - 50, {rb"\Seen"})
    money.add(mail("Ancient"), NOW - 20 * DAY)
    school = server.make("INBOX/School")
    school.add(mail("Trip"), NOW - 300)
    school.add(mail("Older trip"), NOW - 400)
    for hidden in ("Archive", "Trash", "Drafts", "Sent"):
        server.folder(hidden).add(mail(f"In {hidden}"), NOW - 10)
    server.folder("Junk").add(mail("Spam"), NOW - 10)
    await box.sync("headers")
    rows = lines(world.published["folders"])
    assert [(r[8], r[-1]) for r in rows[:-1]] == [("Bill", "Finanzen & Büro"), ("Trip", "School")]
    assert rows[-1][0] == "F2" and rows[-1][-1] == "1"
    assert [r[8] for r in lines(world.published["junk"])] == ["Spam"]


async def test_trouble_outside_the_inbox_leaves_the_inbox_published(server, box, world):
    server.answers["STATUS"] = b"BAD no"
    server.folder("INBOX").add(mail())
    server.make("Work")
    server.raw_answers["LIST"] = b'* LIST (\\HasNoChildren) "/" Nowhere\r\n* LIST (\\Junk) "/" Gone'
    await box.sync("headers")
    assert len(lines(world.published["headers"])) == 2


async def test_bodies_are_fetched_once_and_read_state_is_kept_current(server, box, world, monkeypatch):
    monkeypatch.setattr(G, "RAW_LIMIT", 1)
    inbox = server.folder("INBOX")
    inbox.add(mail("Ancient", "left out"), NOW - 60 * DAY)
    inbox.add(mail("Week", "from this week"), NOW - 3 * DAY)
    inbox.add(mail("Today", "from today"), NOW - 60)
    await box.sync("raw")
    records = [r.split("\x01") for r in world.published["raw"].split("\x02")]
    assert [(r[6], r[8], r[1]) for r in records] == [("Today", "from today", "U"), ("Week", "from this week", "U")]
    assert not any(m.flags for m in inbox.mail)
    inbox.flags_of(3).add(rb"\Seen")
    server.commands.clear()
    await box.sync("raw")
    assert [r.split("\x01")[1] for r in world.published["raw"].split("\x02")] == ["R", "U"]
    assert not any("BODY" in c for c in server.commands)


async def test_cloud_passes_are_capped_and_go_on_where_they_stopped(server, box, world, monkeypatch):
    world.cloud = True
    for name in ("CLOUD_RAW_FETCHES_PER_PASS", "CLOUD_HISTORY_FETCHES_PER_PASS"):
        monkeypatch.setattr(G, name, 2)
    for n in range(3):
        server.folder("INBOX").add(mail(f"Note {n}"), NOW - 1000 + n)
    await box.sync("raw")
    await box.sync("history")
    assert [r.split("\x01")[6] for r in world.published["raw"].split("\x02")] == ["Note 2", "Note 1"]
    rows = lines(world.published["history"])
    assert [r[8] for r in rows[:-1]] == ["Note 2", "Note 1"] and rows[-1][-1] == "1"
    assert not {"raw", "history"} & set(publish.last.get(USER, {}))
    await box.sync("raw")
    await box.sync("history")
    assert world.published["raw"].count("\x02") == 2 and lines(world.published["history"])[-1][-3:] == ["3", "0", "0"]
    assert {"raw", "history"} <= set(publish.last[USER])


async def test_history_goes_on_from_the_saved_lines_after_a_restart(server, box, world, monkeypatch):
    inbox = server.folder("INBOX")
    for n, sender in enumerate(("=?utf-8?q?Zo=C3=AB=2C_Work?= <zoe@example.org>", '"Wren, Kim" <kim@example.org>',
                                "dana@example.org")):
        inbox.add(mail(f"=?utf-8?q?Caf=C3=A9_{n}?=", sender=sender), NOW - 1000 + n)
    await box.sync("history")
    before = world.published["history"]
    kept = {row.split("\x01")[9]: row for row in before.split("\n")[:-1]}
    monkeypatch.setattr(G, "_cached_history_lines", lambda account: kept)
    server.commands.clear()
    await imap.ImapProvider(account(server)).sync("history")
    assert world.published["history"] == before and not server.count("UID FETCH")


async def test_sent_mail_and_the_memory_index(server, box):
    server.folder("Sent").add(mail("Mine", sender=f"Robin <{USER}>", to="dana@example.org"), NOW - 60, {rb"\Seen"})
    server.folder("Sent").add(mail("Mine, long ago"), NOW - 30 * DAY, {rb"\Seen"})
    server.folder("INBOX").add(mail("Theirs"), NOW - 120)
    await box.sync("sent")
    assert [(r["subject"], r["to"]) for r in publish.sent_rows()[USER]] == [("Mine", "dana@example.org")]
    rows, capped = await box.index(10, 50)
    assert [(G.parse_metadata(r)["subject"], r["labelIds"]) for r in rows] == [
        ("Mine", ["SENT"]), ("Theirs", ["INBOX", "UNREAD"])] and not capped
    assert (await box.index(10, 1))[1]


async def test_sent_is_read_whole_from_the_server_or_not_at_all(server, box):
    kept = server.folders.pop(b"Sent")
    with pytest.raises(MailError) as caught:
        await box.sent(10, 50)
    assert caught.value.kind == "no_sent_mailbox"
    server.folders[b"Sent"], box._folders = kept, (0.0, [])
    server.folder("Sent").add(mail("Mine"), NOW - 60, {rb"\Seen"})
    server.folder("Sent").add(mail("Mine, long ago"), NOW - 30 * DAY, {rb"\Seen"})
    server.folder("INBOX").add(mail("Theirs"), NOW - 120)
    assert [G.parse_metadata(r)["subject"] for r in await box.sent(10, 50)] == ["Mine"]
    server.folder("Sent").add(mail("Just now"), NOW - 5, {rb"\Seen"})           # answered from a phone
    assert [G.parse_metadata(r)["subject"] for r in await box.sent(10, 50)] == ["Just now", "Mine"]
    with pytest.raises(MailError) as caught:
        await box.sent(10, 1)
    assert caught.value.kind == "sent_incomplete"


async def test_nothing_is_published_for_an_account_that_changed_meanwhile(server, world):
    server.folder("INBOX").add(mail())
    server.hold["UID FETCH"] = threading.Event()
    for part in ("headers", "raw", "history"):
        server.hold["UID FETCH"].clear()
        task = asyncio.create_task(imap.ImapProvider(account(server)).sync(part))
        await asyncio.sleep(0.05)
        world.generation += 1
        server.hold["UID FETCH"].set()
        await task
    assert not world.published and not publish.last.get(USER)


async def test_one_message_the_server_chokes_on_is_skipped(server, box, world, monkeypatch):
    for n in range(4):
        server.folder("INBOX").add(mail(f"Note {n}"), NOW - 100 + n)
    real = imap._Connection.fetch

    def fetch(self, uids, items, *, each=0):
        if b"HEADER.FIELDS" in items and 2 in uids:
            raise imap._TooBig
        return real(self, uids, items, each=each)
    monkeypatch.setattr(imap._Connection, "fetch", fetch)
    await box.sync("headers")
    rows = lines(world.published["headers"])
    assert [r[8] for r in rows[:-1]] == ["Note 3", "Note 2", "Note 0"] and rows[-1][-2] == "1"


# --- a difficult line -----------------------------------------------------------------------------------

async def test_answers_in_tiny_pieces_with_noise_between(server, box, world):
    server.fragment = 3
    server.noise = (b"* 1 RECENT\r\n* OK [ALERT] hello {not a size}\r\n* 1 FETCH (FLAGS (\\Seen))\r\n"
                    b"* 99 FETCH (UID 77 FLAGS (\\Seen) BODY[] \"no\")\r\n* VENDOR (((")
    server.folder("INBOX").add(mail("Pieces", "a body {5}\r\nwith (brackets\" in it"))
    await box.sync("headers")
    await box.sync("raw")
    assert "with (brackets\" in it" in world.published["raw"] and len(lines(world.published["headers"])) == 2


@pytest.mark.parametrize("verb", ["EXAMINE", "UID SEARCH", "UID FETCH"])
async def test_a_dropped_connection_is_made_again_once(server, box, world, verb):
    server.folder("INBOX").add(mail())
    server.drop_on[verb] = 1
    await box.sync("history")
    assert server.sessions == 2 and len(lines(world.published["history"])) == 2
    server.drop_on[verb] = 2
    with pytest.raises(MailError) as caught:
        await imap.ImapProvider(account(server)).sync("history")
    assert caught.value.kind == "unreachable" and server.sessions == 4
    server.hang_up()                        # while nobody was using it
    await box.sync("history")


async def test_an_unused_connection_is_tried_before_it_is_trusted(server, box, monkeypatch):
    await box.sync("sent")
    monkeypatch.setattr(imap, "IDLE_CHECK_S", -1)
    await box.sync("sent")
    assert server.count("NOOP") == 1 and server.sessions == 1
    server.drop_on["NOOP"] = 1
    await box.sync("sent")
    assert server.sessions == 2


async def test_a_silent_server_is_left_and_the_caller_can_leave_first(server, box, monkeypatch):
    server.folder("INBOX").add(mail())
    server.hold["UID SEARCH"] = threading.Event()
    monkeypatch.setattr(imap, "IO_TIMEOUT_S", 0.2)
    begun = time.monotonic()
    with pytest.raises(MailError):
        await box.sync("history")
    assert time.monotonic() - begun < 2 and server.sessions == 1
    monkeypatch.setattr(imap, "IO_TIMEOUT_S", 20)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(box.sync("history"), 0.2)
    server.hold["UID SEARCH"].set()
    await box.sync("history")


async def test_jobs_wait_their_turn_on_one_connection(server, box):
    for n in range(20):
        server.folder("INBOX").add(mail(f"Note {n}", mid=f"n{n}@example.org"))
    results = await asyncio.gather(*(box.find(f"<n{n}@example.org>") for n in range(10)),
                                   box.sync("raw"), box.sync("headers"))
    assert [G.parse_metadata(m)["subject"] for m in results[:10]] == [f"Note {n}" for n in range(10)]
    assert server.sessions == 1


@pytest.mark.parametrize("answer", [
    b"* 1 FETCH (UID 1 FLAGS () BODY[] {99999999999}\r\n", b"* 1 FETCH (UID 1 BODY[] {" + b"9" * 5000 + b"}\r\n",
    b"* 1 FETCH (UID 1 " + b"(" * 5000, b"* 1 FETCH (UID 1 FLAGS (\\Seen", b"nonsense", b"\x00\xff\xfe",
    b"* 1 FETCH (UID 1 INTERNALDATE \"99-Foo-0000 99:99:99 +9999\" RFC822.SIZE -5)",
    b"* 1 FETCH (UID 1 RFC822.SIZE 99999999999999999999 BODY[ NIL)", b"* 1 FETCH NIL", b"* BYE going",
    b"* 1 FETCH (UID 1 BODY[] NIL)", b"X" * 20_000_000],
    ids=range(12))
async def test_answers_no_server_should_give(server, box, answer):
    server.folder("INBOX").add(mail(mid="one@example.org"))
    await box.sync("headers")
    server.raw_answers["UID FETCH"] = answer
    begun = time.monotonic()
    for ask in (box.raw(imap.make_id(b"INBOX", 1, 1), 1000), box.sync("raw"), box.search(["noon"])):
        try:
            await ask
        except MailError as exc:
            assert len(str(exc)) < 120 and "FETCH" not in str(exc)
    assert time.monotonic() - begun < 10
    server.raw_answers.clear()
    assert (await box.find("<one@example.org>"))["payload"]["body"]["data"]


async def test_more_than_was_asked_for_is_not_read(server, box, monkeypatch):
    server.folder("INBOX").add(mail(body="x" * 50_000, mid="one@example.org"))
    one = imap.make_id(b"INBOX", 1, 1)
    with pytest.raises(MailError) as caught:
        await box.raw(one, 1000)
    assert caught.value.kind == "too_large"
    server.raw_answers["UID FETCH"] = b"* 1 FETCH (UID 1 RFC822.SIZE 10 BODY[] {90000000}\r\n"
    with pytest.raises(MailError) as caught:                # it said 10 bytes, then sends 90 million
        await box.raw(one, 1000)
    assert caught.value.kind == "too_large"


def test_the_readers_survive_anything():
    chance = random.Random(7)
    good = (b'1 (UID 1 FLAGS (\\Seen) BODYSTRUCTURE ((("text" "plain" ("charset" "utf-8") NIL NIL'
            b' "7bit" 5 1 NIL NIL NIL NIL)'
            b'("text" "html" NIL NIL NIL "base64" 9 1) "alternative" ("boundary" "b"))'
            b' ("application" "pdf" ("name" "a{3}.pdf")'
            b' "<c@x>" NIL "base64" 780 NIL ("attachment" ("filename" "a.pdf")) NIL NIL) "mixed"))')
    root = imap._structure(imap._fetched([good])[1]["BODYSTRUCTURE"])
    assert [(n.path, n.mime) for n in imap._leaves(root)] == [
        ("1.1", "text/plain"), ("1.2", "text/html"), ("2", "application/pdf")]
    assert imap._has_files(root) and imap._decoded_size(root.children[1]) == 570
    for _ in range(6000):
        data = bytearray(good)
        for _ in range(chance.randint(1, 8)):
            at = chance.randrange(len(data))
            action = chance.randrange(4)
            if action == 0:
                data[at] = chance.choice(b'()"\\{}[] \x00\xff1N')
            elif action == 1:
                del data[at:at + chance.randint(1, 30)]
            elif action == 2:
                data[at:at] = data[chance.randrange(len(data)):][:chance.randint(1, 60)]
            else:
                data[at:at] = bytes(chance.randrange(256) for _ in range(4))
        for row in imap._fetched([bytes(data)]).values():
            try:
                node = imap._structure(row.get("BODYSTRUCTURE"))
            except imap._Malformed:
                continue
            for leaf in imap._leaves(node):
                part = imap._part_message(leaf, None)
                assert not any(re.search(r"[\r\n](?![ \t])", v) for _n, v in part.raw_items())
                parse._is_body(part)
        imap._folder_list([bytes(data)])
    deep = [b"text", b"plain", b"NIL", b"NIL", b"NIL", b"7bit", b"1"]
    for _ in range(500):
        deep = [deep, imap._Text(b"mixed")]
    for wrong in (deep, [[b"text"] * 7] * 5000 + [b"mixed"], None, [], [[]], [b"a"], b"NIL"):
        with pytest.raises(imap._Malformed):
            imap._structure(wrong)


def test_every_byte_moves_the_reader_on():
    for code in range(256):
        try:
            assert len(imap._tokens([b"1 a" + bytes([code]) + b"b"])) <= 3
        except imap._Malformed:
            assert code in b'()"['


def test_dates_in_every_zone():
    for same in (b" 1-Mar-2026 12:00:00 +0130", b"01-mar-2026 10:30:00 +0000"):
        assert imap._timestamp(same) == 1772361000
    for wrong in (b"31-Feb-2026 12:00:00 +0000", b"1-Mar-2026", b"", None, [b"x"], b"1-Mar-0000 00:00:00 +0000"):
        assert imap._timestamp(wrong) == 0.0


def test_message_sets_stay_short():
    assert imap._sets([5, 3, 4, 9]) == [b"3:5,9"]
    many = imap._sets(range(1, 40_001, 2))
    assert len(many) > 10 and all(len(s) <= imap._SET_LENGTH for s in many)


# --- folders ---------------------------------------------------------------------------------------------

def roles(*rows: bytes) -> dict[str, str]:
    return {f.name: f.role for f in imap._folder_list(list(rows))}


def test_what_each_folder_is_for():
    assert roles(b'() "/" INBOX', b'(\\Sent) "/" "Outgoing"', b'() "/" "Sent"', b'() "/" "Trash"',
                 b'() "/" "Trash/Old"',
                 b'(\\Noselect) "/" "[Gmail]"', b'(\\All) "/" "[Gmail]/All Mail"', b'() "/" "Projects/Sent"') == {
        "INBOX": "inbox", "Outgoing": "sent", "Sent": "", "Trash": "trash", "Trash/Old": "trash",
        "[Gmail]/All Mail": "all", "Projects/Sent": ""}
    assert roles(b'() "." inbox', b'() "." INBOX.Papierkorb', b'() "." INBOX.Entw&APw-rfe', b'() "." INBOX.Spam',
                 b'() "." INBOX.Junk', b'() "." INBOX.Archiv', b'() "." INBOX.Kunden.Neu') == {
        "INBOX": "inbox", "Papierkorb": "trash", "Entwürfe": "drafts", "Spam": "junk", "Junk": "junk",
        "Archiv": "archive",
        "Kunden/Neu": ""}
    assert roles(b"() NIL Odd", b"garbage (", b"", b'() "/" "two\r\nlines"', b'() "/" "nul\x00"') == {
        "INBOX": "inbox", "Odd": ""}
    assert imap._utf7(b"&-&ZeVnLIqe-") == "&日本語"
    assert all(imap._utf7(odd) for odd in (b"&2D0-", b"&AAAA-x", b"&"))


async def test_servers_that_mark_folders_only_when_asked_or_never(server, box, monkeypatch):
    first = b'* LIST () "/" INBOX\r\n* LIST () "/" Postausgang'
    real = imap._Connection.run

    def run(self, *words, allow=0):
        second = b'* LIST (\\Sent) "/" Postausgang' if b"SPECIAL" in words[0] else b"* 0 RECENT"
        server.raw_answers = {"LIST": first + b"\r\n" + second}
        return real(self, *words, allow=allow)
    monkeypatch.setattr(imap._Connection, "run", run)
    assert {f.name: f.role for f in await box._run(box._list)} == {"INBOX": "inbox", "Postausgang": "sent"}


async def test_folders_named_to_break_out_of_a_command(server, box):
    for n, name in enumerate(('we"ird\\ {5}', "Réunions 会议", "a (b) %*")):
        server.make(name).add(mail("Found", "needle", mid=f"{n}@example.org"))
    raw8 = imap_server.Folder("Überall".encode())
    server.folders[raw8.raw] = raw8
    raw8.add(mail("Eight bit", "needle", mid="8@example.org"))
    assert len(await box.search(["needle"])) == 4
    assert (await box.find("8@example.org"))["payload"]["headers"]


async def test_a_message_removed_while_it_is_asked_for_is_gone(server, box):
    server.folder("INBOX").add(mail(mid="one@example.org"))
    found = await box.find("<one@example.org>")
    server.answers["UID FETCH"] = b"NO [EXPUNGEISSUED] some are gone"
    with pytest.raises(MessageGone):
        await box.raw(found["id"], 10_000)
    await box.sync("raw")


def test_a_line_break_never_reaches_the_server():
    connection = imap._Connection.__new__(imap._Connection)
    sent = []
    connection.send = sent.append
    connection.capabilities = ()
    for word in (b"x\r\ny", b"a\nb", b"a\x00"):
        with pytest.raises(ValueError):
            connection.run(b"NOOP", word)
    assert not sent and isinstance(imap._string(b"a\r\nb"), imap._Literal)
    with pytest.raises(ValueError):
        imap._string(b"\0")


# --- messages ----------------------------------------------------------------------------------------------

async def test_a_large_message_is_shown_without_its_files(server, box):
    raw = big()
    server.folder("INBOX").add(raw)
    server.sent_bytes = 0
    found = await box.find("<big@example.org>")
    whole = parse.gmail_shape(raw, id=found["id"], ts=0)
    assert server.sent_bytes < 20_000
    assert shape_of(found["payload"]) == shape_of(whole["payload"])
    assert found["payload"]["headers"] == whole["payload"]["headers"]
    assert G.extract_body(found["payload"]) == "Café at noon"
    sizes = [[a["size"] for a in G.attachment_parts(m["payload"])] for m in (found, whole)]
    assert [a["name"] for a in G.attachment_parts(found["payload"])] == [
        "Pläne.pdf", "Attached email.eml", "attachment 1"]
    assert all(abs(a - b) < 60 for a, b in zip(*sizes, strict=True))
    for path in ("2", "3", "4"):
        assert await box.attachment(found["id"], path, 700_000) == parse.part_bytes(raw, path)
    for path, kind in (("2", "too_large"), ("9", "not_found"), ("1.1\r\n", "invalid"), ("", "invalid"),
                       ("HEADER", "invalid")):
        with pytest.raises(MailError) as caught:
            await box.attachment(found["id"], path, 1000)
        assert caught.value.kind == kind
    assert not server.folder("INBOX").flags_of(1)


async def test_part_headers_the_server_wont_send_are_rebuilt(server, box, monkeypatch):
    raw = big()
    server.folder("INBOX").add(raw)
    real = imap._Connection.fetch

    def fetch(self, uids, items, *, each=0):
        rows = real(self, uids, items, each=each)
        return {uid: {k: v for k, v in row.items() if "MIME" not in k} for uid, row in rows.items()}
    monkeypatch.setattr(imap._Connection, "fetch", fetch)
    found = await box.find("<big@example.org>")
    assert shape_of(found["payload"]) == shape_of(parse.gmail_shape(raw, id="", ts=0)["payload"])
    assert await box.attachment(found["id"], "2", 700_000) == parse.part_bytes(raw, "2")


async def test_large_messages_of_one_part_or_with_no_usable_description(server, box, monkeypatch):
    inbox = server.folder("INBOX")
    inbox.add(mail("Long", "word " * 80_000, mid="long@example.org"))
    inbox.add(big(mid="odd@example.org"))
    inbox.add(mail("File", "QUJD\r\n" * 60_000, mid="file@example.org",
                   extra="Content-Type: application/zip; name=a.zip\r\nContent-Transfer-Encoding: base64\r\n"))
    found = await box.find("<long@example.org>")
    assert G.extract_body(found["payload"]).startswith("word word") and found["payload"]["partId"] == ""
    file = await box.find("<file@example.org>")
    assert file["payload"]["filename"] == "a.zip" and file["payload"]["body"]["attachmentId"] == "1"
    assert await box.attachment(file["id"], "1", 10 ** 6) == b"ABC" * 60_000
    monkeypatch.setattr(imap_server, "structure", lambda part, text: b"(NIL NIL)")
    odd = await box.find("<odd@example.org>")
    assert G.extract_body(odd["payload"]) == "Café at noon"
    assert await box.attachment(odd["id"], "2", 700_000) == parse.part_bytes(inbox.mail[1].raw, "2")


async def test_small_messages_and_their_files(server, box):
    raw = big(3000)
    server.folder("INBOX").add(raw)
    found = await box.find("big@example.org")
    assert found == parse.gmail_shape(raw, id=found["id"], ts=int(found["internalDate"]) / 1000,
                                       labels=["INBOX", "UNREAD"])
    assert await box.attachment(found["id"], "2", 10_000) == b"\x01\x02" * 1500
    with pytest.raises(MailError):
        await box.attachment(found["id"], "2", 100)


async def test_finding_by_message_id(server, box):
    server.folder("Junk").add(mail(mid="spam@example.org"))
    server.folder("Trash").add(mail(mid="trash@example.org"))
    server.make("Work").add(mail("Filed", mid="filed@example.org"))
    server.folder("INBOX").add(mail("Longer", mid="xfiled@example.org"))        # SEARCH matches part of a value
    found = await box.find("<filed@example.org>")
    assert G.parse_metadata(found)["subject"] == "Filed" and found["labelIds"] == ["UNREAD"]
    for missing in ("<spam@example.org>", "<trash@example.org>", "", "<a b>", "x\r\nLOGOUT", "é@example.org"):
        assert await box.find(missing) is None


async def test_copies_lists_every_email_with_the_id_but_no_hidden_one(server, box):
    server.make("Work")
    for n, name in enumerate(("INBOX", "INBOX", "Work", "Sent", "Junk", "Trash")):
        server.folder(name).add(mail(f"Copy {n}", mid="same@example.org"))
    server.folder("INBOX").add(mail("Longer", mid="xsame@example.org"))
    found = await box.copies("<same@example.org>")
    said = [G.parse_metadata(parse.gmail_shape(await box.raw(i, 10 ** 6), id=i, ts=0))["subject"] for i in found]
    assert said == ["Copy 0", "Copy 1", "Copy 2", "Copy 3"]
    for n in range(10):
        server.folder("INBOX").add(mail(f"More {n}", mid="same@example.org"))
    assert len(await box.copies("<same@example.org>")) == 6
    assert await box.copies("<nowhere@example.org>") == [] and await box.copies("<a b>") == []


# --- searching ------------------------------------------------------------------------------------------------

def subjects(found) -> list[str]:
    return [G.parse_metadata(m)["subject"] for m in found]


async def test_search_reads_every_folder_but_the_hidden_ones(server, box):
    for n, name in enumerate(("INBOX", "Archive", "Sent", "Junk", "Trash", "Drafts")):
        server.folder(name).add(mail(f"In {name}", "the harbour lights"), NOW - 1000 + n)
    server.folder("INBOX").add(mail("Deleted", "harbour"), NOW, {rb"\Deleted"})
    found = await box.search(["harbour", "LIGHTS"])
    assert subjects(found) == ["In Sent", "In Archive", "In INBOX"]
    assert [m["labelIds"] for m in found] == [["SENT", "UNREAD"], ["UNREAD"], ["INBOX", "UNREAD"]]
    assert subjects(await box.search(["harbour"], limit=1)) == ["In Sent"]
    for term in ("dana@example.org", USER, "In INBOX"):
        assert "In INBOX" in subjects(await box.search([term]))
    assert await box.search([]) == [] and await box.search(["\r\n", ""]) == [] and await box.search(["nowhere"]) == []
    assert not any(m.flags - {rb"\Deleted"} for f in server.folders.values() for m in f.mail)


async def test_search_between_two_moments(server, box):
    for n in range(5):
        server.folder("INBOX").add(mail(f"Note {n}"), NOW - n * 3600)
    found = await box.search(["note"], start=NOW - 3.5 * 3600, end=NOW - 1800)
    assert subjects(found) == ["Note 1", "Note 2", "Note 3"]


async def test_received_mail_is_found_behind_a_pile_of_sent_mail(server, box, monkeypatch):
    """reader.search_all_mail wants no sent-only mail, which the server counts in what it finds."""
    from service.providers.mail import reader
    monkeypatch.setattr(reader, "_mine", lambda: {USER: box.account})
    monkeypatch.setattr(reader, "_provider", lambda _a: box)
    for n in range(25):
        server.folder("Sent").add(mail(f"Note sent {n}"), NOW - n)
    for n in range(3):
        server.folder("INBOX").add(mail(f"Note got {n}"), NOW - DAY - n)
    missing: dict = {}
    rows = await reader.search_all_mail(["note"], start=None, end=None, limit=10, wanted=None, missing=missing)
    assert [re.search(r"Note got \d", row["record"])[0] for row in rows] == [f"Note got {n}" for n in range(3)]
    assert missing == {} and server.count("AUTHENTICATE") == 1


@pytest.mark.parametrize("plus", [True, False])
async def test_search_in_any_script(server, box, plus):
    if not plus:
        server.capabilities.remove("LITERAL+")
    server.folder("INBOX").add(mail("=?utf-8?q?R=C3=A9union?=", "会议 tomorrow").replace(
        b"\r\n\r\n", b"\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n", 1))
    server.folder("INBOX").add(mail("Other", "tomorrow"))
    for terms in (["réunion"], ["会议", "tomorrow"]):
        assert len(await box.search(terms)) == 1
    assert any("CHARSET UTF-8" in c for c in server.commands)
    server.no_charset = True
    server.commands.clear()
    for terms in (["réunion"], ["会议", "tomorrow"], ["会议", "absent"]):
        assert len(await box.search(terms)) == (0 if "absent" in terms else 1)
    assert sum("CHARSET" in c for c in server.commands) == 1         # refused once, not asked again


async def test_search_terms_cannot_become_commands(server, box):
    server.folder("INBOX").add(mail())
    for term in ('x" ALL', "x\r\nA1 LOGOUT", "{5}", "\\", '"', "(", "*"):
        await box.search([term])
    assert not server.count("LOGOUT") and not any(c.startswith("A1") for c in server.commands)


async def test_only_mail_with_files(server, box):
    inbox = server.folder("INBOX")
    inbox.add(mail("Plain", "plans"), NOW)
    inbox.add(big(3000), NOW - 10)
    inbox.add(mail("Plans too", extra="Content-Type: application/pdf; name=a.pdf\r\n"), NOW - 20)
    assert subjects(await box.search(["plans"], attachments_only=True)) == ["Plans", "Plans too"]
    assert len(await box.search([], attachments_only=True)) == 2


async def test_a_folder_of_all_mail_repeats_nothing(server, box):
    raw, mine = mail("Both", "needle", mid="both@example.org"), mail("Mine", "needle", mid="mine@example.org")
    server.make("[Gmail]/All Mail", (rb"\All",))
    for name in ("INBOX", "[Gmail]/All Mail"):
        server.folder(name).add(raw, NOW - 5)
    for name in ("Sent", "[Gmail]/All Mail"):
        server.folder(name).add(mine, NOW - 4)
    server.folder("[Gmail]/All Mail").add(mail("A draft", "needle"), NOW, {rb"\Draft"})
    server.make("Label").add(raw, NOW - 5)
    found = await box.search(["needle"])
    assert [(s, m["labelIds"][0]) for s, m in zip(subjects(found), found, strict=True)] == [
        ("Mine", "SENT"), ("Both", "INBOX")]


async def test_a_slow_search_answers_with_what_it_has(server, box, monkeypatch):
    server.folder("INBOX").add(mail("Quick", "needle"))
    monkeypatch.setattr(imap, "SEARCH_BUDGET_S", 0.6)
    real = imap._Connection.folder

    def folder(self, raw, **more):
        if raw == b"Archive":
            time.sleep(0.5)
        return real(self, raw, **more)
    monkeypatch.setattr(imap._Connection, "folder", folder)
    begun = time.monotonic()
    assert subjects(await box.search(["needle"])) == ["Quick"] and time.monotonic() - begun < 2


# --- changing mail -----------------------------------------------------------------------------------------------

async def test_marking_read_and_flagging(server, box):
    inbox = server.folder("INBOX")
    inbox.add(mail(mid="one@example.org"))
    inbox.add(mail("Other", mid="two@example.org"))
    await box.triage("<one@example.org>", "read", True)
    await box.triage("one@example.org", "flag", True)
    assert inbox.flags_of(1) == {rb"\Seen", rb"\Flagged"} and not inbox.flags_of(2)
    await box.triage("<one@example.org>", "read", False)
    assert inbox.flags_of(1) == {rb"\Flagged"}
    for wrong in (("one@example.org", "delete", True), ("one@example.org", "archive", False)):
        with pytest.raises(MailError):
            await box.triage(*wrong)
    with pytest.raises(MessageGone):
        await box.triage("<none@example.org>", "read", True)


@pytest.mark.parametrize("without", [(), ("MOVE",), ("MOVE", "UIDPLUS")])
async def test_archiving_never_removes_anything_else(server, box, world, without):
    server.capabilities = [c for c in server.capabilities if c not in without]
    inbox = server.folder("INBOX")
    inbox.add(mail("Keep", mid="keep@example.org"), flags={rb"\Deleted"})       # marked by another mail app
    inbox.add(mail("Done", mid="done@example.org"))
    await box.triage("<done@example.org>", "archive", True)
    assert [m.raw for m in server.folder("Archive").mail] == [mail("Done", mid="done@example.org")]
    assert inbox.mail[0].uid == 1 and not server.count("EXPUNGE")
    assert [m.uid for m in inbox.mail] == ([1, 2] if "UIDPLUS" in without else [1])
    await box.sync("headers")
    assert len(lines(world.published["headers"])) == 1                          # gone from the Inbox either way
    await box.triage("<done@example.org>", "archive", True)                     # already there: nothing to do
    assert len(server.folder("Archive").mail) == 1


@pytest.mark.parametrize("verb", ["UID MOVE", "UID COPY", "UID STORE"])
async def test_a_change_is_never_asked_for_twice(server, box, verb):
    if verb != "UID MOVE":
        server.capabilities.remove("MOVE")
    server.folder("INBOX").add(mail(mid="one@example.org"))
    server.drop_after[verb] = 1
    with pytest.raises(MailError) as caught:
        await box.triage("<one@example.org>", "archive", True)
    assert server.count(verb) == 1 and len(server.folder("Archive").mail) == 1 and "Check" in str(caught.value)


async def test_changes_the_server_wont_make(server, box):
    inbox = server.folder("INBOX")
    inbox.add(mail(mid="one@example.org"))
    server.answers["UID MOVE"] = b"NO [OVERQUOTA] secret words"
    with pytest.raises(MailError) as caught:
        await box.triage("<one@example.org>", "archive", True)
    assert "secret" not in str(caught.value) and len(inbox.mail) == 1
    inbox.readonly = True
    with pytest.raises(MailError) as caught:
        await box.triage("<one@example.org>", "read", True)
    assert caught.value.kind == "scope_missing_modify" and not inbox.flags_of(1)
    inbox.readonly = False
    del server.folders[b"Archive"]
    with pytest.raises(MailError) as caught:
        await imap.ImapProvider(account(server)).triage("<one@example.org>", "archive", True)
    assert "Archive" in str(caught.value) and len(inbox.mail) == 1


# --- sending ------------------------------------------------------------------------------------------------------

def outgoing(box) -> Outgoing:
    return compose.new_mail(box.account, to=["dana@example.org"], cc=[], subject="Hi", body="Héllo")


async def test_a_sent_message_is_filed_once(server, box, monkeypatch):
    given = []

    async def send(account, password, message, commit):
        given.append((password == PASSWORD, commit.begin()))
        return SendResult(SUCCEEDED)
    monkeypatch.setattr(smtp, "send", send)
    for plus in (True, False):
        if not plus:
            server.capabilities.remove("LITERAL+")
            await box.close()
        assert (await box.send(outgoing(box), Commit())).status == SUCCEEDED
    filed = server.folder("Sent").mail
    assert given == [(True, True)] * 2 and len(filed) == 2 and filed[0].flags == {rb"\Seen"}
    assert b"Subject: Hi\r\n" in filed[0].raw and b"\n" not in filed[0].raw.replace(b"\r\n", b"")
    box.account.detail["sent_copy"] = "server"
    await box.send(outgoing(box), Commit())
    assert len(filed) == 2


async def test_a_copy_the_provider_filed_itself_is_not_filed_again(server, box, monkeypatch):
    message = outgoing(box)

    async def send(account, password, message, commit):
        server.folder("Sent").add(compose.wire_bytes(message))
        return SendResult(SUCCEEDED)
    monkeypatch.setattr(smtp, "send", send)
    await box.send(message, Commit())
    assert len(server.folder("Sent").mail) == 1 and not server.count("APPEND")


async def test_a_copy_that_cant_be_filed_changes_nothing(server, box, world, monkeypatch, capsys):
    async def send(account, password, message, commit):
        return result
    monkeypatch.setattr(smtp, "send", send)
    result = SendResult(SUCCEEDED)
    for fault in ("answers", "drop_after"):
        setattr(server, fault, {"APPEND": b"NO secret words" if fault == "answers" else 1})
        assert await box.send(outgoing(box), Commit()) is result
        setattr(server, fault, {})
    assert server.count("APPEND") == 2 and len(server.folder("Sent").mail) == 1
    server.hold["APPEND"] = threading.Event()
    monkeypatch.setattr(imap, "APPEND_WAIT_S", 0.1)
    assert await box.send(outgoing(box), Commit()) is result            # slow: the answer doesn't wait for it
    server.hold["APPEND"].set()
    await asyncio.gather(*box._appending)
    assert len(server.folder("Sent").mail) == 2
    result = unknown()
    assert await box.send(outgoing(box), Commit()) is result and len(server.folder("Sent").mail) == 2
    assert "even if your Sent mail doesn't show it" in result.error     # no copy was filed, and it may have gone
    assert "secret" not in capsys.readouterr().out


async def test_no_saved_password_means_nothing_was_sent(server, box, monkeypatch):
    def locked(address, kind):
        raise MailError("The password store is locked.", "secret_store_locked")
    monkeypatch.setattr(accounts, "secret", locked)
    result = await box.send(outgoing(box), Commit())
    assert result.status == "not_attempted" and result.reason == "secret_store_locked"


async def test_closing_and_coming_back(server, box):
    await box.sync("sent")
    await box.close()
    await box.close()
    await box.sync("sent")
    assert server.sessions == 2


def test_runs_on_the_python_harbor_ships():
    assert sys.version_info >= (3, 13)
