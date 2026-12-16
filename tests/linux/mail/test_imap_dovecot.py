"""Harbor's IMAP mailbox (service/providers/mail/imap.py) against a real Dovecot: the same promises
tests/test_linux_imap_provider.py checks against a stand-in, where only a real server can say
whether the stand-in was right."""
from __future__ import annotations

import base64
import time
import types

import pytest

from service import gmail_source as G
from service.providers.mail import accounts, compose, imap, parse, publish, smtp, tls
from service.providers.mail.base import (MODIFY, READ, SEND, SUCCEEDED, Account, AuthError, Commit, MailError,
                                         MessageGone, SendResult)

FILED = "Réunions & \"Büro\" 会议"


def account(server, *, security: str = "tls") -> Account:
    port = server.tls_port if security == "tls" else server.port
    return Account(server.user, "imap", frozenset({READ, SEND, MODIFY}), name="Robin Wren", detail={
        "imap": {"host": "localhost", "port": port, "security": security},
        "smtp": {"host": "localhost", "port": 1, "security": "tls"},
        "username": server.user, "auth": "password", "sent_copy": "append", "fingerprint": ""})


@pytest.fixture
def world(monkeypatch, tls_mail_server):
    """The running server, its saved password, and what Harbor published from it."""
    server = tls_mail_server
    monkeypatch.setattr(tls, "EXTRA_CA_FILE", server.authority)
    state = types.SimpleNamespace(server=server, password=server.password, expired=[], published={})
    monkeypatch.setattr(accounts, "secret", lambda address, kind: state.password)
    monkeypatch.setattr(accounts, "mark_expired", lambda address, generation: state.expired.append(address))
    monkeypatch.setattr(G, "_cloud", lambda: False)
    monkeypatch.setattr(G, "_cached_history_lines", lambda address: {})

    async def store(address, **parts):
        state.published.update(parts)
    monkeypatch.setattr(publish, "_store", store)
    publish.forget(server.user)
    yield state
    publish.forget(server.user)


@pytest.fixture
def box(world):
    return imap.ImapProvider(account(world.server))


def mail(subject: str, body: str = "See you at noon", mid: str = "", extra: str = "") -> bytes:
    return (f"From: Dana <dana@example.org>\r\nTo: robin@example.test\r\nSubject: {subject}\r\n"
            f"Message-ID: <{mid or subject.lower().replace(' ', '-')}@example.org>\r\n{extra}\r\n{body}\r\n").encode()


def with_file(size: int, mid: str) -> bytes:
    data = base64.encodebytes(b"\x01\x02" * (size // 2)).replace(b"\n", b"\r\n")
    return (b"From: Dana <dana@example.org>\r\nTo: robin@example.test\r\nSubject: Plans\r\nMessage-ID: <" + mid.encode()
            + b"@example.org>\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=\"aa\"\r\n\r\n--aa\r\n"
            b"Content-Type: multipart/alternative; boundary=\"bb\"\r\n\r\n--bb\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"Content-Transfer-Encoding: quoted-printable\r\n\r\nCaf=C3=A9 at noon\r\n--bb\r\n"
            b"Content-Type: text/html\r\n\r\n"
            b"<b>Cafe at noon</b>\r\n--bb--\r\n\r\n--aa\r\nContent-Type: application/pdf; name=\"plans.pdf\"\r\n"
            b"Content-Transfer-Encoding: base64\r\n"
            b"Content-Disposition: attachment; filename=\"plans.pdf\"\r\n\r\n" + data
            + b"--aa\r\nContent-Type: message/rfc822\r\n\r\nFrom: kim@example.org\r\n"
            b"Subject: Inner\r\n\r\ninner text\r\n"
            b"--aa--\r\n")


async def command(box, *words: bytes) -> str:
    """One command of the test's own, on the provider's connection."""
    def job(c):
        c.selected = None
        return c.run(*words)[0]
    return await box._run(job)


async def make(box, name: bytes) -> None:
    assert await command(box, b"CREATE", imap._string(name)) == "OK"
    box._folders = (0.0, [])


async def put(box, folder: bytes, raw: bytes, flags: bytes = b"()") -> None:
    assert await command(box, b"APPEND", imap._string(folder), flags, imap._Literal(raw)) == "OK"


async def flags_in(box, folder: bytes) -> dict[int, set]:
    def job(c):
        c.folder(folder, fresh=True)
        return {uid: row["FLAGS"] - {b"\\recent"} for uid, row in c.fetch(c.newest(100), b"FLAGS").items()}
    return await box._run(job)


def utf7(name: str) -> bytes:
    from tests.fakes.imap_server import utf7
    return utf7(name)


def rows(block: str) -> list[list[str]]:
    return [line.split("\x01") for line in block.split("\n") if line]


def subjects(messages) -> list[str]:
    return [G.parse_metadata(m)["subject"] for m in messages]


@pytest.mark.parametrize("security", ["tls", "starttls"])
async def test_signing_in_on_both_ports(world, security):
    await imap.check(account(world.server, security=security), world.password)
    with pytest.raises(AuthError) as caught:
        await imap.check(account(world.server, security=security), "invented-wrong-password")
    assert caught.value.kind == "imap_auth_failed" and "wrong" not in str(caught.value)


async def test_a_wrong_password_is_marked_and_not_tried_again(world, box):
    world.password = "invented-wrong-password"
    for _ in range(2):
        with pytest.raises(AuthError):
            await box.sync("headers")
    assert world.expired == [world.server.user] and not world.published


async def test_another_authority_is_refused(world, tmp_path, monkeypatch):
    from tests.fakes.smtp_server import authority
    monkeypatch.setattr(tls, "EXTRA_CA_FILE", authority(tmp_path / "other")[0])
    for security in ("tls", "starttls"):
        with pytest.raises(MailError) as caught:
            await imap.check(account(world.server, security=security), world.password)
        assert caught.value.kind == "certificate"


async def test_every_part_is_read_and_nothing_is_marked(world, box):
    for part in ("headers", "raw", "history", "sent"):
        await box.sync(part)                                    # an empty mailbox first
    assert len(rows(world.published["headers"])) == 1 and world.published["raw"] == ""
    world.server.deliver(mail("First", "the first body"), "1")
    world.server.deliver(mail("Second", "the second body"), "2")
    await make(box, utf7(FILED))
    await make(box, b"Junk")
    await put(box, utf7(FILED), mail("Filed"))
    await put(box, utf7(FILED), mail("Filed and read"), b"(\\Seen)")
    await put(box, b"Junk", mail("Spam"))
    await put(box, b"Sent", mail("Mine"), b"(\\Seen)")
    for part in ("headers", "raw", "history", "sent"):
        await box.sync(part)
    for part in ("headers", "history"):
        found = rows(world.published[part])
        assert {r[8] for r in found[:-1]} == {"First", "Second"} and {r[2] for r in found[:-1]} == {"U"}
        assert found[-1][-3:] == ["2", "0", "0"] and all(abs(int(r[1]) - time.time()) < 600 for r in found[:-1])
    assert {r.split("\x01")[8] for r in world.published["raw"].split("\x02")} == {"the first body", "the second body"}
    assert [(r[8], r[-1]) for r in rows(world.published["folders"])] == [("Filed", FILED)]
    assert [r[8] for r in rows(world.published["junk"])] == ["Spam"]
    assert [r["subject"] for r in publish.sent_rows()[world.server.user]] == ["Mine"]
    assert not any((await flags_in(box, b"INBOX")).values())
    messages, capped = await box.index(30, 10)
    assert sorted(subjects(messages)) == ["First", "Mine", "Second"] and not capped
    assert subjects(await box.sent(30, 10)) == ["Mine"]


async def test_read_state_follows_the_server(world, box):
    world.server.deliver(mail("First"), "1")
    await box.sync("headers")
    await box.sync("raw")
    await box.triage("<first@example.org>", "read", True)
    await box.sync("headers")
    await box.sync("raw")
    assert rows(world.published["headers"])[0][2] == "R" and world.published["raw"].split("\x01")[1] == "R"


async def test_searching(world, box):
    world.server.deliver(mail("=?utf-8?q?R=C3=A9union?=", "les phares du port",
                              mid="reunion", extra="Content-Type: text/plain; charset=utf-8\r\n"), "1")
    world.server.deliver(mail("Harbour", "the lighthouse"), "2")
    await make(box, utf7(FILED))
    await put(box, utf7(FILED), mail("Filed", "a lighthouse too"))
    for hidden in (b"Trash", b"Drafts"):
        await put(box, hidden, mail("Hidden", "the lighthouse"))
    await put(box, b"Sent", mail("Mine", "my lighthouse"))
    found = await box.search(["lighthouse"])
    assert sorted(subjects(found)) == ["Filed", "Harbour", "Mine"]
    assert {m["labelIds"][0] for m in found} == {"INBOX", "SENT", "UNREAD"}
    assert subjects(await box.search(["réunion"])) == ["Réunion"]           # CHARSET UTF-8, as a literal
    assert subjects(await box.search(["phares", "dana@example.org"])) == ["Réunion"]
    assert await box.search(['x" ALL']) == [] and await box.search(["lighthouse"], end=time.time() - 5 * 86400) == []
    assert len(await box.search(["lighthouse"], start=time.time() - 86400, limit=1)) == 1


async def test_finding_and_reading_messages_small_and_large(world, box):
    small, large = with_file(3000, "small"), with_file(600_000, "large")
    world.server.deliver(small, "1")
    world.server.deliver(large, "2")
    for mid, raw in (("small", small), ("large", large)):
        found = await box.find(f"<{mid}@example.org>")
        expected = parse.gmail_shape(raw, id=found["id"], ts=0)["payload"]
        assert found["payload"]["headers"] == expected["headers"]
        assert G.extract_body(found["payload"]) == G.extract_body(expected) == "Café at noon"
        files = G.attachment_parts(found["payload"])
        assert [(f["name"], f["attachment_id"]) for f in files] == [("plans.pdf", "2"), ("Attached email.eml", "3")]
        assert await box.raw(found["id"], 10 ** 6) == raw
        for path in ("2", "3"):
            assert await box.attachment(found["id"], path, 10 ** 6) == parse.part_bytes(raw, path)
        with pytest.raises(MailError):
            await box.attachment(found["id"], "2", 100)
        with pytest.raises(MailError):
            await box.raw(found["id"], 100)
    assert len(await box.search([], attachments_only=True)) == 2
    assert await box.find("<nothing@example.org>") is None
    assert not any((await flags_in(box, b"INBOX")).values())


async def test_an_unusual_folder_name_comes_back_through_an_id(world, box):
    await make(box, utf7(FILED))
    raw = mail("Filed")
    await put(box, utf7(FILED), raw)
    found = await box.find("<filed@example.org>")
    assert G._SAFE_ID.match(found["id"]) and await box.raw(found["id"], 10_000) == raw


async def test_a_message_removed_between_listing_and_reading(world, box):
    world.server.deliver(mail("Going"), "1")
    world.server.deliver(mail("Staying"), "2")
    going = await box.find("<going@example.org>")
    other = imap.ImapProvider(account(world.server))            # another mail app
    uid = imap.split_id(going["id"])[2]

    def remove(c):
        c.folder(b"INBOX", write=True)
        c.need(b"UID STORE", str(uid).encode(), b"+FLAGS", b"(\\Deleted)")
        c.need(b"EXPUNGE")
    real = imap._message

    def late(c, folder, wanted, row=None):
        """The listing has been answered; the message goes before it is read."""
        if wanted == uid and not gone:
            gone.append(True)
            other._work(remove, 20, imap.threading.Event())
        return real(c, folder, wanted, row)
    gone: list[bool] = []
    imap._message = late
    try:
        await box.sync("raw")
    finally:
        imap._message = real
    assert gone and "Staying" in world.published["raw"]
    await box.sync("raw")
    assert "Going" not in world.published["raw"] and "Staying" in world.published["raw"]
    for ask in (box.raw(going["id"], 10_000), box.attachment(going["id"], "1", 10_000)):
        with pytest.raises(MessageGone):
            await ask
    assert await box.find("<going@example.org>") is None
    await other.close()


async def test_a_folder_made_anew_is_not_mistaken_for_the_old_one(world, box):
    await make(box, b"Work")
    await put(box, b"Work", mail("Old"))
    old = await box.find("<old@example.org>")
    assert await command(box, b"DELETE", b"Work") == "OK"
    await make(box, b"Work")
    await put(box, b"Work", mail("New"))
    with pytest.raises(MessageGone):
        await box.raw(old["id"], 10_000)


@pytest.mark.parametrize("without", [(), ("MOVE",), ("MOVE", "UIDPLUS")])
async def test_archiving_takes_only_that_message(world, box, monkeypatch, without):
    world.server.deliver(mail("Keep"), "1")
    world.server.deliver(mail("Done"), "2")
    with pytest.raises(MailError):
        await box.triage("<done@example.org>", "archive", True)         # there is no Archive yet
    await make(box, b"Archive")
    keep = imap.split_id((await box.find("<keep@example.org>"))["id"])[2]

    def prepare(c):
        c.capabilities = tuple(w for w in c.capabilities if w not in without)
        c.folder(b"INBOX", write=True)
        c.need(b"UID STORE", str(keep).encode(), b"+FLAGS", b"(\\Deleted)")     # marked by another mail app
    await box._run(prepare)
    await box.triage("<done@example.org>", "archive", True)
    assert len(await flags_in(box, b"Archive")) == 1

    def everything(c):
        c.folder(b"INBOX", fresh=True)
        return c.search(b"ALL")
    left = await box._run(everything)
    assert keep in left and len(left) == (2 if "UIDPLUS" in without else 1)
    await box.sync("headers")
    assert len(rows(world.published["headers"])) == 1                   # neither is shown in the Inbox
    assert G.parse_metadata(await box.find("<done@example.org>"))["subject"] == "Done"


async def test_marking_read_and_flagging(world, box):
    world.server.deliver(mail("First"), "1")
    for operation, on, expected in (("read", True, {b"\\seen"}), ("flag", True, {b"\\seen", b"\\flagged"}),
                                    ("read", False, {b"\\flagged"}), ("flag", False, set())):
        await box.triage("<first@example.org>", operation, on)
        assert list((await flags_in(box, b"INBOX")).values()) == [expected]


async def test_the_copy_in_sent_is_filed_once(world, box, monkeypatch):
    async def send(*_given):
        return SendResult(SUCCEEDED)
    monkeypatch.setattr(smtp, "send", send)
    message = compose.new_mail(box.account, to=["dana@example.org"], cc=[], subject="Grüße", body="Héllo")
    for _ in range(2):                                          # the second time it is already there
        assert (await box.send(message, Commit())).status == SUCCEEDED
        assert list((await flags_in(box, b"Sent")).values()) == [{b"\\seen"}]
    await box.sync("sent")
    assert [r["subject"] for r in publish.sent_rows()[world.server.user]] == ["Grüße"]


async def test_a_closed_connection_is_made_again(world, box):
    world.server.deliver(mail("First"), "1")
    await box.sync("headers")
    box._connection.sock.shutdown(2)
    await box.sync("headers")
    await box.close()
    await box.sync("headers")
    assert len(rows(world.published["headers"])) == 2
