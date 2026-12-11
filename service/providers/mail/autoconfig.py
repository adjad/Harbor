"""Find the IMAP and SMTP servers for a mail address.

The order is: a built-in preset for well-known providers, then the domain's own autoconfig file
(autoconfig.<domain>, then /.well-known/autoconfig on the domain), then Mozilla's ISP database.
Only the domain is ever sent, never the address or its local part, and only over HTTPS.

Everything fetched is hostile input: sizes, redirects, time and XML are bounded, a config that
offers only OAuth2 or only unencrypted sockets is refused, and hosts and ports are validated
before anything is returned. Nothing here ever connects to a mail server or sees a password.

Limit: the "no private addresses" check resolves the name first and fetches second, so a DNS
server that answers differently the second time (rebinding) can still get one request through to
a private address. The request carries no secret and the response is only parsed as a bounded
XML document, so what leaks is at most that a private host exists.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from service.providers.mail.domains import to_ascii

MAX_BYTES = 256 * 1024
_EACH_SECONDS = 5.0
_TOTAL_SECONDS = 12.0
_MAX_REDIRECTS = 3
_MAX_ELEMENTS = 2000
_REDIRECTS = {301, 302, 303, 307, 308}
_PASSWORD_AUTH = {"password-cleartext", "password-encrypted", "plain", "secure"}
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_PLACEHOLDER = re.compile(r"%[A-Za-z_]+%")
_BAD_TLDS = {"localhost", "local", "internal", "localdomain"}
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "ne", "or"}
_BAD_ADDRESS_CHARS = re.compile(r"[\s<>,;:\"()\[\]\\\x00-\x1f\x7f]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

REFUSED_MICROSOFT = (
    "Microsoft no longer allows password sign-in for Outlook, Hotmail, Live and MSN mail, "
    "so Harbor can't connect to this address with a password."
)
_MICROSOFT_NAMES = {"outlook", "hotmail", "live", "msn", "windowslive", "passport"}


@dataclass(frozen=True)
class Server:
    host: str
    port: int
    security: str  # "tls" or "starttls"


@dataclass(frozen=True)
class Settings:
    imap: Server
    smtp: Server
    username: str
    sent_copy: str  # "append": Harbor files the sent message itself; "server": the provider does
    source: str  # "preset", "domain", "ispdb" or "manual"
    help_url: str = ""
    hint: str = ""


# ---------------------------------------------------------------------------------------------
# Addresses and hosts


def _split(address) -> tuple[str, str] | None:
    """Local part and lower-case ASCII (punycode) domain, or None when this isn't a usable address."""
    if not isinstance(address, str):
        return None
    text = address.strip()
    local, at, domain = text.rpartition("@")
    if not at or not 1 <= len(local) <= 64 or "@" in local or _BAD_ADDRESS_CHARS.search(text):
        return None
    domain = domain.lower().rstrip(".")
    try:
        domain = to_ascii(domain)
    except UnicodeError:
        return None
    if not _valid_host(domain):
        return None
    return local, domain


def _valid_host(host: str) -> bool:
    """A dotted name of letters, digits and hyphens: no IP literal, no local-only name."""
    if not host or len(host) > 253 or not host.isascii():
        return False
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL.match(label) for label in labels):
        return False
    return not labels[-1].isdigit() and labels[-1] not in _BAD_TLDS


def _base(name: str) -> str:
    """The registrable-looking tail of a name: example.org, or example.co.uk."""
    labels = name.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _related(host: str, domain: str) -> bool:
    return _base(host) == _base(domain)


def _port(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not (value.isascii() and value.isdigit() and len(value) <= 5):
            return None
        value = int(value)
    if isinstance(value, int) and 1 <= value <= 65535:
        return value
    return None


# ---------------------------------------------------------------------------------------------
# Presets

_GMAIL_HELP = "https://support.google.com/accounts/answer/185833"
_ICLOUD_HELP = "https://support.apple.com/102654"
_YAHOO_HELP = "https://help.yahoo.com/kb/SLN15241.html"
_BRIDGE_HELP = "https://proton.me/mail/bridge"
_ZOHO_HINT = "Zoho needs IMAP access switched on in its mail settings, and an app password if two-factor sign-in is on."

# key -> (imap, smtp, sent_copy, help_url, hint)
_PRESETS: dict[str, tuple[Server, Server, str, str, str]] = {
    "gmail": (
        Server("imap.gmail.com", 993, "tls"),
        Server("smtp.gmail.com", 465, "tls"),
        "server",
        _GMAIL_HELP,
        "Gmail needs an app password, and Google only offers those once 2-Step Verification is on.",
    ),
    "icloud": (
        Server("imap.mail.me.com", 993, "tls"),
        Server("smtp.mail.me.com", 587, "starttls"),
        "append",
        _ICLOUD_HELP,
        "iCloud needs an app-specific password.",
    ),
    "yahoo": (
        Server("imap.mail.yahoo.com", 993, "tls"),
        Server("smtp.mail.yahoo.com", 465, "tls"),
        "append",
        _YAHOO_HELP,
        "Yahoo needs an app password, made in the account's security settings.",
    ),
    "aol": (
        Server("imap.aol.com", 993, "tls"),
        Server("smtp.aol.com", 465, "tls"),
        "append",
        "",
        "AOL needs an app password, made in the account's security settings.",
    ),
    "fastmail": (
        Server("imap.fastmail.com", 993, "tls"),
        Server("smtp.fastmail.com", 465, "tls"),
        "append",
        "",
        "Fastmail needs an app password made for mail access.",
    ),
    "gmx": (
        Server("imap.gmx.net", 993, "tls"),
        Server("mail.gmx.net", 587, "starttls"),
        "append",
        "",
        "GMX needs IMAP access switched on in its mail settings.",
    ),
    "webde": (
        Server("imap.web.de", 993, "tls"),
        Server("smtp.web.de", 587, "starttls"),
        "append",
        "",
        "WEB.DE needs IMAP access switched on in its mail settings.",
    ),
    "zoho": (
        Server("imap.zoho.com", 993, "tls"),
        Server("smtp.zoho.com", 465, "tls"),
        "append",
        "",
        _ZOHO_HINT,
    ),
    "zoho-eu": (
        Server("imap.zoho.eu", 993, "tls"),
        Server("smtp.zoho.eu", 465, "tls"),
        "append",
        "",
        _ZOHO_HINT,
    ),
    "mailbox": (
        Server("imap.mailbox.org", 993, "tls"),
        Server("smtp.mailbox.org", 465, "tls"),
        "append",
        "",
        "",
    ),
    "proton": (
        Server("127.0.0.1", 1143, "starttls"),
        Server("127.0.0.1", 1025, "starttls"),
        "append",
        _BRIDGE_HELP,
        "Proton Mail works through Proton Mail Bridge, which has to be running on this computer. "
        "Use the username and password Bridge shows, not your Proton password.",
    ),
}

_DOMAINS: dict[str, str] = {
    "gmail.com": "gmail",
    "googlemail.com": "gmail",
    "icloud.com": "icloud",
    "me.com": "icloud",
    "mac.com": "icloud",
    "yahoo.com": "yahoo",
    "yahoo.co.uk": "yahoo",
    "yahoo.ca": "yahoo",
    "yahoo.com.au": "yahoo",
    "yahoo.de": "yahoo",
    "yahoo.fr": "yahoo",
    "yahoo.es": "yahoo",
    "yahoo.it": "yahoo",
    "ymail.com": "yahoo",
    "rocketmail.com": "yahoo",
    "aol.com": "aol",
    "fastmail.com": "fastmail",
    "fastmail.fm": "fastmail",
    "gmx.net": "gmx",
    "gmx.de": "gmx",
    "gmx.at": "gmx",
    "gmx.ch": "gmx",
    "web.de": "webde",
    "zoho.com": "zoho",
    "zohomail.com": "zoho",
    "zoho.eu": "zoho-eu",
    "zohomail.eu": "zoho-eu",
    "mailbox.org": "mailbox",
    "proton.me": "proton",
    "protonmail.com": "proton",
    "protonmail.ch": "proton",
    "pm.me": "proton",
}


def preset(address) -> Settings | None:
    """The built-in settings for a well-known provider, or None."""
    parts = _split(address)
    if parts is None:
        return None
    key = _DOMAINS.get(parts[1])
    if key is None:
        return None
    imap, smtp, sent_copy, help_url, hint = _PRESETS[key]
    return Settings(imap, smtp, f"{parts[0]}@{parts[1]}", sent_copy, "preset", help_url, hint)


def refused(address) -> str:
    """A sentence when this address can't be used with a password at all, else an empty string."""
    parts = _split(address)
    if parts is None:
        return ""
    labels = parts[1].split(".")
    if labels[0] not in _MICROSOFT_NAMES:
        return ""
    tail = labels[1:]
    if tail == ["com"] or (len(tail) == 1 and len(tail[0]) == 2) or (
        len(tail) == 2 and tail[0] in {"com", "co"} and len(tail[1]) == 2
    ):
        return REFUSED_MICROSOFT
    return ""


# ---------------------------------------------------------------------------------------------
# Fetching


async def _resolve(host: str) -> list[str]:
    """Every address the name resolves to. Tests replace this."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def _is_public(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip.is_global and not ip.is_multicast


def _in_scope(host: str, scope: str) -> bool:
    return host == scope or host.endswith("." + scope)


async def _fetch(client: httpx.AsyncClient, url: str, scope: str) -> bytes | None:
    """GET one config document: HTTPS only, public addresses only, bounded size, a few redirects
    that stay under `scope`. None for anything else."""
    for _ in range(_MAX_REDIRECTS + 1):
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if (
            parts.scheme != "https"
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
            or not _valid_host(host)
            or not _in_scope(host, scope)
        ):
            return None
        try:
            addresses = await _resolve(host)
        except OSError:
            return None
        if not addresses or not all(_is_public(a) for a in addresses):
            return None
        async with client.stream(
            "GET",
            url,
            follow_redirects=False,
            timeout=_EACH_SECONDS,
            headers={"Accept": "application/xml, text/xml;q=0.9", "User-Agent": "Harbor-autoconfig"},
        ) as response:
            if response.status_code in _REDIRECTS:
                location = response.headers.get("location", "")
                if not location or len(location) > 2000:
                    return None
                url = urljoin(url, location)
                continue
            if response.status_code != 200:
                return None
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_BYTES:
                return None
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    return None
            return bytes(body)
    return None


# ---------------------------------------------------------------------------------------------
# Parsing


def _fill(text: str, local: str, domain: str, *, host: bool) -> str | None:
    """Substitute the placeholders. A host may only carry the domain, never the local part."""
    out = text.replace("%EMAILDOMAIN%", domain)
    if not host:
        out = out.replace("%EMAILADDRESS%", f"{local}@{domain}").replace("%EMAILLOCALPART%", local)
    if host and "%" in out:
        return None
    if _PLACEHOLDER.search(out) and not host:
        return None
    return out


def _child(element: ET.Element, tag: str) -> str:
    found = element.find(tag)
    return (found.text or "").strip() if found is not None and found.text else ""


def _candidates(root: ET.Element, kind: str, local: str, domain: str):
    """Servers of one kind that use a password and an encrypted socket, as (server, username)
    in document order."""
    tag, type_name = ("incomingServer", "imap") if kind == "imap" else ("outgoingServer", "smtp")
    for element in root.iter(tag):
        if (element.get("type") or "").lower() != type_name:
            continue
        auths = {(a.text or "").strip().lower() for a in element.findall("authentication")}
        if not auths & _PASSWORD_AUTH:
            continue
        security = {"SSL": "tls", "STARTTLS": "starttls"}.get(_child(element, "socketType").upper())
        port = _port(_child(element, "port"))
        host = _fill(_child(element, "hostname"), local, domain, host=True)
        host = host.lower() if host else host
        if security is None or port is None or not host or not _valid_host(host):
            continue
        username = _fill(_child(element, "username"), local, domain, host=False)
        if username is None or len(username) > 254 or _CONTROL.search(username):
            continue
        yield Server(host, port, security), username


def _choose(found: list[tuple[Server, str]]) -> tuple[Server, str] | None:
    for wanted in ("tls", "starttls"):
        for item in found:
            if item[0].security == wanted:
                return item
    return None


def _parse(data: bytes, local: str, domain: str, source: str) -> Settings | None:
    upper = data.upper()
    if b"\x00" in data or b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        return None
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError):
        return None
    if root.tag != "clientConfig":
        return None
    for count, _ in enumerate(root.iter(), 1):
        if count > _MAX_ELEMENTS:
            return None
    imap = _choose(list(_candidates(root, "imap", local, domain)))
    smtp = _choose(list(_candidates(root, "smtp", local, domain)))
    if imap is None or smtp is None:
        return None
    username = imap[1] or f"{local}@{domain}"
    return Settings(imap[0], smtp[0], username, "append", source, _doc_url(root))


def outside(address, settings: Settings) -> tuple[str, ...]:
    """The servers found for this address that belong to somebody else's domain, so the person
    can be told where the password goes before it goes there. Servers they typed themselves and
    the built-in ones for a well-known provider are not news to them."""
    parts = _split(address)
    if parts is None or settings.source not in ("domain", "ispdb"):
        return ()
    return tuple(sorted({s.host for s in (settings.imap, settings.smtp) if not _related(s.host, parts[1])}))


def _doc_url(root: ET.Element) -> str:
    for element in root.iter("documentation"):
        text = (element.get("url") or "").strip()
        parts = urlsplit(text)
        if (
            parts.scheme == "https"
            and not parts.username
            and not parts.password
            and _valid_host((parts.hostname or "").lower())
            and len(text) <= 200
            and not re.search(r"\s", text)
        ):
            return text
    return ""


# ---------------------------------------------------------------------------------------------
# Public calls


async def discover(address, *, client: httpx.AsyncClient | None = None) -> Settings | None:
    """Settings for this address, or None when nothing trustworthy was found. Never raises for
    network or parse trouble."""
    found = preset(address)
    if found is not None:
        return found
    if refused(address):
        return None
    parts = _split(address)
    if parts is None:
        return None
    local, domain = parts
    sources = (
        ("domain", f"https://autoconfig.{domain}/mail/config-v1.1.xml", domain),
        ("domain", f"https://{domain}/.well-known/autoconfig/mail/config-v1.1.xml", domain),
        ("ispdb", f"https://autoconfig.thunderbird.net/v1.1/{domain}", "autoconfig.thunderbird.net"),
    )
    own = client is None
    http = client or httpx.AsyncClient(timeout=_EACH_SECONDS, follow_redirects=False, trust_env=False)
    try:
        async with asyncio.timeout(_TOTAL_SECONDS):
            for source, url, scope in sources:
                try:
                    async with asyncio.timeout(_EACH_SECONDS):
                        data = await _fetch(http, url, scope)
                except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, OSError, ValueError):
                    continue
                if data is None:
                    continue
                settings = _parse(data, local, domain, source)
                if settings is not None:
                    return settings
    except TimeoutError:
        return None
    finally:
        if own:
            await http.aclose()
    return None


def _manual_host(value, label: str) -> str:
    host = value.strip().lower() if isinstance(value, str) else ""
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    if not host or len(host) > 253 or not host.isascii():
        raise ValueError(f"Enter the {label} server name, such as mail.example.com.")
    if not all(_LABEL.match(part) for part in host.split(".")):
        raise ValueError(f"The {label} server name can only use letters, numbers, dots and hyphens.")
    return host


def _manual_port(value, label: str) -> int:
    port = _port(value)
    if port is None:
        raise ValueError(f"The {label} port must be a number from 1 to 65535.")
    return port


def _manual_security(value, port: int, secure_port: int, label: str) -> str:
    if value is None:
        return "tls" if port == secure_port else "starttls"
    if value not in ("tls", "starttls"):
        raise ValueError(f"Harbor only connects with encryption, so the {label} server must use TLS or STARTTLS.")
    return value


def manual(
    address,
    imap_host,
    imap_port,
    smtp_host,
    smtp_port,
    username="",
    *,
    imap_security=None,
    smtp_security=None,
    sent_copy="append",
) -> Settings:
    """Settings typed in by hand. Raises ValueError with a plain sentence for anything unusable."""
    parts = _split(address)
    if parts is None:
        raise ValueError("That doesn't look like an email address.")
    imap_name = _manual_host(imap_host, "incoming")
    smtp_name = _manual_host(smtp_host, "outgoing")
    imap_number = _manual_port(imap_port, "incoming")
    smtp_number = _manual_port(smtp_port, "outgoing")
    imap_mode = _manual_security(imap_security, imap_number, 993, "incoming")
    smtp_mode = _manual_security(smtp_security, smtp_number, 465, "outgoing")
    if sent_copy not in ("append", "server"):
        raise ValueError("Choose whether Harbor or the mail server keeps the copy of sent mail.")
    name = username.strip() if isinstance(username, str) else ""
    if not name:
        name = f"{parts[0]}@{parts[1]}"
    if len(name) > 254 or _CONTROL.search(name):
        raise ValueError("That username can't be used.")
    return Settings(
        Server(imap_name, imap_number, imap_mode),
        Server(smtp_name, smtp_number, smtp_mode),
        name,
        sent_copy,
        "manual",
    )
