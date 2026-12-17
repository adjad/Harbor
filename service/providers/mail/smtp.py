"""Sending one approved message over SMTP, once.

`smtplib.sendmail` is not used: it delivers to whichever recipients the server accepted and
drops the rest, and its errors don't say whether the message had left. Here every recipient
must be accepted before any of the message is given, and `Commit.begin` is called at the one
step after which the server may have it. Nothing is ever tried twice.
"""
from __future__ import annotations

import asyncio
import smtplib
import socket

from service.providers.mail import tls
from service.providers.mail.base import (SUCCEEDED, Account, AuthError, Commit, MailError, Outgoing, SendResult,
                                         not_attempted, unknown)
from service.providers.mail.compose import ComposeError, wire_bytes

CONNECT_TIMEOUT_S = 15.0
# What Harbor calls itself in EHLO. smtplib's default asks the system for this computer's full
# network name, which can stall for many seconds where reverse lookups are slow, and would tell
# every mail server the computer's name. An address literal is valid (RFC 5321 4.1.3) and says
# nothing about the computer.
EHLO_NAME = "[127.0.0.1]"
# After the message's last byte a server may scan it before it answers (RFC 5321 allows ten
# minutes). The executor's own limit is shorter and reports "unknown"; this only frees the thread.
ANSWER_TIMEOUT_S = 120.0


def _open(account: Account, password: str) -> smtplib.SMTP:
    """A signed-in connection. MailError (AuthError when the password was refused)."""
    server = account.detail.get("smtp") or {}
    host, port = str(server.get("host") or ""), int(server.get("port") or 0)
    fingerprint = str(account.detail.get("fingerprint") or "")
    if not host or not port:
        raise MailError("This account has no outgoing mail server.", "scope_missing_send")
    trust = tls.context(host, fingerprint)
    client = None
    try:
        if server.get("security") == "tls":
            client = smtplib.SMTP_SSL(host, port, local_hostname=EHLO_NAME, timeout=CONNECT_TIMEOUT_S,
                                      context=trust)
            client.ehlo()
        else:
            client = smtplib.SMTP(host, port, local_hostname=EHLO_NAME, timeout=CONNECT_TIMEOUT_S)
            client.ehlo()
            if not client.has_extn("starttls"):
                raise MailError("The outgoing mail server doesn't offer an encrypted connection, so Harbor won't use it.",
                                "certificate")
            client.starttls(context=trust)
            client.ehlo()
        tls.check_peer(client.sock, host, fingerprint)
        client.login(str(account.detail.get("username") or account.address), password)
        return client
    except MailError:
        _close(client)
        raise
    except smtplib.SMTPAuthenticationError as exc:
        _close(client)
        if 400 <= int(exc.smtp_code or 0) < 500:
            raise MailError("The outgoing mail server can't sign Harbor in right now. Try again later.") from None
        raise AuthError("The outgoing mail server didn't accept this password.", "imap_auth_failed") from None
    except smtplib.SMTPNotSupportedError:
        _close(client)
        raise MailError("The outgoing mail server doesn't accept password sign-in.", "imap_auth_failed") from None
    except tls.ssl.SSLCertVerificationError:
        _close(client)
        raise MailError("The outgoing mail server's certificate couldn't be verified, so Harbor didn't sign in.",
                        "certificate") from None
    except (OSError, smtplib.SMTPException, ValueError, UnicodeError):
        _close(client)
        raise MailError("The outgoing mail server couldn't be reached.") from None


def _close(client: smtplib.SMTP | None) -> None:
    """Drop the connection. QUIT is skipped: nothing may wait on a server that is being left."""
    if client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def _quote(data: bytes) -> bytes:
    """Dot-stuffed (RFC 5321 4.5.2) and ended, from bytes that already use CRLF."""
    if data.startswith(b"."):
        data = b"." + data
    data = data.replace(b"\r\n.", b"\r\n..")
    return data + (b"" if data.endswith(b"\r\n") else b"\r\n") + b".\r\n"


def _send(account: Account, password: str, outgoing: Outgoing, commit: Commit) -> SendResult:
    try:
        data = wire_bytes(outgoing)
    except ComposeError as exc:
        return not_attempted(str(exc), "compose")
    if not outgoing.recipients:
        return not_attempted("There is nobody to send this to, so nothing was sent.", "compose")
    try:
        client = _open(account, password)
    except MailError as exc:
        return not_attempted(f"{exc} Nothing was sent.", exc.kind)
    try:
        # Up to here, and through every recipient, the server holds no message: any failure
        # is proof nothing was sent.
        try:
            limit = int((client.esmtp_features.get("size") or "0").split()[0] or 0)
        except (ValueError, IndexError):
            limit = 0
        if limit and len(data) > limit:
            return not_attempted("This email is larger than your mail server allows, so nothing was sent.", "too_large")
        try:
            options = [f"SIZE={len(data)}"] if client.has_extn("size") else []
            code, _text = client.mail(outgoing.sender, options)
            if code != 250:
                return not_attempted("Your mail server refused the sending address, so nothing was sent.", "refused")
            for recipient in outgoing.recipients:
                code, _text = client.rcpt(recipient)
                if code not in (250, 251):
                    return not_attempted(f"Your mail server refused {recipient}, so nothing was sent to anyone.", "refused")
            code, _text = client.docmd("DATA")
            if code != 354:
                return not_attempted("Your mail server refused this email before reading it, so nothing was sent.", "refused")
        except (OSError, smtplib.SMTPException, ValueError, UnicodeError):
            return not_attempted("The connection to your mail server was lost before the email was sent.", "unreachable")
        if not commit.begin():
            return not_attempted("The mail server took too long to answer, so nothing was sent.", "timeout")
        # From here the server may have the whole message whatever else happens.
        try:
            client.sock.settimeout(ANSWER_TIMEOUT_S)
            client.sock.sendall(_quote(data))
            code, _text = client.getreply()
        except Exception:  # noqa: BLE001 - every failure now means the same thing
            return unknown()
        if code == 250:
            return SendResult(SUCCEEDED)
        # A refusal after the data is still reported as unknown: some servers queue a message
        # for some recipients and then answer with an error.
        return unknown()
    finally:
        _close(client)


async def send(account: Account, password: str, outgoing: Outgoing, commit: Commit) -> SendResult:
    return await asyncio.to_thread(_send, account, password, outgoing, commit)


def _check(account: Account, password: str) -> None:
    _close(_open(account, password))


async def check(account: Account, password: str) -> None:
    """Sign in and leave, sending nothing."""
    await asyncio.to_thread(_check, account, password)


def certificate_fingerprint(host: str, port: int, security: str) -> str:
    """The certificate a mail bridge on this computer shows now, to pin when it is connected.
    Loopback only: anywhere else a certificate must be one the system trusts."""
    if not tls.is_loopback(host):
        raise MailError("That mail server's certificate couldn't be verified.", "certificate")
    loose = tls.ssl.create_default_context()
    loose.check_hostname = False
    loose.verify_mode = tls.ssl.CERT_NONE
    try:
        if security == "tls":
            with socket.create_connection((host, port), CONNECT_TIMEOUT_S) as plain:
                with loose.wrap_socket(plain) as sock:
                    return tls.fingerprint_of(sock)
        client = smtplib.SMTP(host, port, local_hostname=EHLO_NAME, timeout=CONNECT_TIMEOUT_S)
        try:
            client.starttls(context=loose)
            return tls.fingerprint_of(client.sock)
        finally:
            _close(client)
    except (OSError, smtplib.SMTPException, ValueError):
        raise MailError("The mail bridge on this computer couldn't be reached.") from None
