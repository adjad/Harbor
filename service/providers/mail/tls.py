"""The one place mail connections decide whether to trust a server.

Certificates are always checked: against the system's authorities, or, for a mail bridge on
this computer (Proton Mail Bridge makes its own certificate), against the fingerprint saved
when the person connected it. A pin is never honoured for a host elsewhere.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import ssl

from service.providers.mail.base import MailError

# Tests point this at their own authority's certificate. Nothing in the product sets it.
EXTRA_CA_FILE: str | None = None


def is_loopback(host: str) -> bool:
    if str(host or "").strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(str(host or "").strip("[]")).is_loopback
    except ValueError:
        return False


def _pinned(host: str, fingerprint: str) -> bool:
    return bool(fingerprint) and is_loopback(host)


def context(host: str, fingerprint: str = "") -> ssl.SSLContext:
    """A context for `host`. A caller must also call `check_peer` once the handshake is done
    and before it sends a password."""
    made = ssl.create_default_context(cafile=EXTRA_CA_FILE)
    made.minimum_version = ssl.TLSVersion.TLSv1_2
    if _pinned(host, fingerprint):
        made.check_hostname = False
        made.verify_mode = ssl.CERT_NONE        # check_peer compares the certificate itself
    return made


def fingerprint_of(sock: ssl.SSLSocket) -> str:
    return hashlib.sha256(sock.getpeercert(binary_form=True) or b"").hexdigest()


def check_peer(sock, host: str, fingerprint: str = "") -> None:
    """Refuse a socket that is not encrypted, or a pinned server whose certificate changed."""
    if not isinstance(sock, ssl.SSLSocket):
        raise MailError("That mail server doesn't offer an encrypted connection, so Harbor won't sign in to it.",
                        "certificate")
    if _pinned(host, fingerprint):
        if not hmac.compare_digest(fingerprint_of(sock), fingerprint.strip().lower()):
            raise MailError("The mail bridge on this computer has a new certificate. Connect the account again.",
                            "certificate")
    elif sock.context.verify_mode != ssl.CERT_REQUIRED or not sock.context.check_hostname:
        raise MailError("That mail server's certificate wasn't checked, so Harbor won't sign in to it.", "certificate")
