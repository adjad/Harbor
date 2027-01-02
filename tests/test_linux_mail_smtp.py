"""One approved message over SMTP, once (service/providers/mail/{smtp,tls}.py).

A server on 127.0.0.1 that delivers nothing. Every failure before the message is handed over
must say nothing was sent; every failure after it must say nobody knows.
"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest

from service.providers.mail import compose, smtp, tls
from service.providers.mail.base import SEND, Account, AuthError, Commit, MailError
from tests.fakes import smtp_server as fake

pytestmark = pytest.mark.skipif(not fake.have_openssl(), reason="needs the openssl command")


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    return fake.authority(tmp_path_factory.mktemp("certs"))


@pytest.fixture(autouse=True)
def trusted(certs, monkeypatch):
    monkeypatch.setattr(tls, "EXTRA_CA_FILE", certs[0])


@pytest.fixture
def server(certs):
    with fake.SmtpServer(certs[1], certs[2]) as running:
        yield running


def account(port: int, *, host="localhost", security="starttls", fingerprint="") -> Account:
    return Account(fake.USER, "imap", frozenset({SEND}), detail={
        "smtp": {"host": host, "port": port, "security": security}, "fingerprint": fingerprint})


def message(*to: str, body="Hello"):
    return compose.new_mail(Account(fake.USER, "imap"), to=list(to) or ["a@example.org"], cc=[], subject="Hi", body=body)


def send(target: Account, outgoing=None, password=fake.PASSWORD, commit=None):
    return asyncio.run(smtp.send(target, password, outgoing or message(), commit or Commit()))


def test_a_message_arrives_once_and_unchanged(server):
    outgoing = message("a@example.org", "b@example.org", body=".\n..two\nend.")
    assert send(account(server.port), outgoing).status == "succeeded"
    [got] = server.messages
    assert (got["from"], got["to"]) == (fake.USER, ["a@example.org", "b@example.org"])
    assert got["data"] == compose.wire_bytes(outgoing)
    assert server.sessions == 1 and not server.plain_auth


def test_implicit_tls(certs):
    with fake.SmtpServer(certs[1], certs[2], implicit=True) as running:
        assert send(account(running.port, security="tls")).status == "succeeded"
        assert len(running.messages) == 1


def test_the_greeting_names_no_computer_and_asks_the_system_nothing(certs, monkeypatch):
    """EHLO is an address literal: smtplib's default looks up this computer's full name, which
    stalled each send for over 20 seconds on a hosted Mac and would tell servers the name."""
    def no_lookup(*_args):
        raise AssertionError("asked the system for this computer's name")
    monkeypatch.setattr(smtp.socket, "getfqdn", no_lookup)
    for security, implicit in (("starttls", False), ("tls", True)):
        with fake.SmtpServer(certs[1], certs[2], implicit=implicit) as running:
            assert send(account(running.port, security=security)).status == "succeeded"
            assert running.greetings and set(running.greetings) == {"ehlo [127.0.0.1]"}

# --- nothing was sent, and that is certain --------------------------------------------------

def refused(server, reason, outgoing=None, **more):
    commit = Commit()
    result = send(account(server.port), outgoing, commit=commit, **more)
    assert (result.status, result.reason) == ("not_attempted", reason)
    assert "othing was sent" in result.error or "before the email was sent" in result.error \
        or "nothing was sent" in result.error
    assert not commit.begun and server.messages == [] and server.sessions <= 1
    return result


def test_a_wrong_password(server):
    result = refused(server, "imap_auth_failed", password="wrong-but-secret")
    assert "wrong-but-secret" not in result.error and "MAIL" not in " ".join(server.commands)


def test_one_refused_recipient_stops_it_for_everyone(server):
    server.answers["RCPT b@example.org"] = "550 no such user, private server words"
    result = refused(server, "refused", message("a@example.org", "b@example.org"))
    assert "b@example.org" in result.error and "private server words" not in result.error
    assert "DATA" not in server.commands


@pytest.mark.parametrize("command", ["MAIL", "DATA"])
def test_refusals_before_the_message(server, command):
    server.answers[command] = "451 later"
    refused(server, "refused")


def test_a_message_over_the_servers_limit(certs):
    with fake.SmtpServer(certs[1], certs[2], size=500) as running:
        refused(running, "too_large", message(body="y" * 2000))


def test_a_server_without_encryption_never_sees_the_password(certs):
    with fake.SmtpServer(certs[1], certs[2], starttls=False) as running:
        refused(running, "certificate")
        assert "AUTH" not in running.commands


def test_a_server_that_refuses_encryption_never_sees_the_password(server):
    server.answers["STARTTLS"] = "454 not now"
    refused(server, "unreachable")
    assert "AUTH" not in server.commands


def test_nobody_listening(server):
    port = server.port
    server.__exit__()
    result = send(account(port))
    assert (result.status, result.reason) == ("not_attempted", "unreachable")


def test_an_abandoned_send_never_leaves(server):
    server.hold_before["DATA"] = threading.Event()
    commit = Commit()

    async def give_up():
        task = asyncio.ensure_future(smtp.send(account(server.port), fake.PASSWORD, message(), commit))
        until = time.monotonic() + 10
        while "DATA" not in server.commands:
            assert not task.done() and time.monotonic() < until, "the send never got as far as the message"
            await asyncio.sleep(0.01)
        assert commit.abandon()
        server.hold_before["DATA"].set()
        return await asyncio.wait_for(task, 10)
    assert asyncio.run(give_up()).status == "not_attempted"
    assert server.messages == []


# --- nobody knows ---------------------------------------------------------------------------

@pytest.mark.parametrize("answer", [None, "451 try later", "554 rejected", "nonsense"])
def test_anything_but_yes_after_the_message_is_unknown(server, answer):
    server.after_data = answer
    commit = Commit()
    result = send(account(server.port), commit=commit)
    assert (result.status, result.reason) == ("unknown", "unconfirmed")
    assert commit.begun and not commit.abandon()
    assert len(server.messages) == 1 and server.sessions == 1      # never tried again


def test_silence_after_the_message_is_unknown(server, monkeypatch):
    monkeypatch.setattr(smtp, "ANSWER_TIMEOUT_S", 0.2)
    server.hold_after_data = threading.Event()
    assert send(account(server.port)).status == "unknown"
    assert server.sessions == 1


# --- certificates -----------------------------------------------------------------------------

def test_an_unknown_authority_is_refused_before_the_password(server, monkeypatch, tmp_path):
    monkeypatch.setattr(tls, "EXTRA_CA_FILE", fake.authority(tmp_path, "other")[0])
    refused(server, "certificate")
    assert "AUTH" not in server.commands


def test_a_certificate_for_another_name_is_refused(server):
    result = send(account(server.port, host="127.0.0.1"))          # issued to "localhost" only
    assert (result.status, result.reason) == ("not_attempted", "certificate")
    assert "AUTH" not in server.commands


def test_a_bridge_on_this_computer_is_trusted_by_its_fingerprint(server, monkeypatch, tmp_path):
    monkeypatch.setattr(tls, "EXTRA_CA_FILE", fake.authority(tmp_path, "other")[0])
    pin = smtp.certificate_fingerprint("127.0.0.1", server.port, "starttls")
    assert send(account(server.port, host="127.0.0.1", fingerprint=pin)).status == "succeeded"
    server.commands.clear()
    result = send(account(server.port, host="127.0.0.1", fingerprint="0" * 64))
    assert (result.status, result.reason) == ("not_attempted", "certificate")
    assert "AUTH" not in server.commands


def test_a_pin_counts_only_on_this_computer():
    for host in ("mail.example.org", "127.0.0.1.example.org", "192.168.1.5", "localhost.example.org"):
        assert tls.context(host, "0" * 64).verify_mode == tls.ssl.CERT_REQUIRED
        with pytest.raises(MailError):
            smtp.certificate_fingerprint(host, 465, "tls")
    assert tls.is_loopback("LOCALHOST") and tls.is_loopback("::1") and tls.is_loopback("127.0.0.1")


def test_a_socket_whose_certificate_was_not_checked_is_refused(server):
    loose = tls.ssl.create_default_context()
    loose.check_hostname, loose.verify_mode = False, tls.ssl.CERT_NONE
    client = smtp.smtplib.SMTP("localhost", server.port, timeout=5, local_hostname=smtp.EHLO_NAME)
    try:
        client.starttls(context=loose)
        with pytest.raises(MailError, match="wasn't checked"):
            tls.check_peer(client.sock, "localhost")
    finally:
        client.close()


def test_check_signs_in_and_sends_nothing(server):
    asyncio.run(smtp.check(account(server.port), fake.PASSWORD))
    assert server.messages == [] and "MAIL" not in " ".join(server.commands)
    with pytest.raises(AuthError):
        asyncio.run(smtp.check(account(server.port), "wrong"))


def test_tls_context_uses_certifi_when_no_extra_ca_and_falls_back(monkeypatch):
    calls = []
    real_create = tls.ssl.create_default_context

    def spy_create(*, cafile=None, **kwargs):
        ctx = real_create(cafile=cafile, **kwargs)
        calls.append(cafile)
        return ctx

    monkeypatch.setattr(tls.ssl, "create_default_context", spy_create)
    monkeypatch.setattr(tls, "EXTRA_CA_FILE", None)
    assert tls.certifi is not None
    tls.context("mail.example.org")
    assert calls == [tls.certifi.where()]

    calls.clear()
    monkeypatch.setattr(tls, "certifi", None)
    tls.context("mail.example.org")
    assert calls == [None]
