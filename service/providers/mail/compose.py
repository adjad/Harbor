"""Building the exact message an approved send puts on the wire.

Pure functions: nothing here touches the network. The recipients, sender and subject come
from what the person approved; nothing is read back out of a stranger's message except the
headers a reply must carry to stay in its conversation.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import uuid
from email import message_from_bytes, policy
from email.headerregistry import Address
from email.message import EmailMessage, Message
from email.utils import formatdate, getaddresses

from service.providers.mail.base import Account, Outgoing
from service.providers.mail.domains import to_ascii

# What a provider will take, encoded. Gmail's limit, and what most others allow.
MAX_SEND_BYTES = 25 * 1024 * 1024
_POLICY = policy.SMTP.clone(cte_type="7bit", max_line_length=78)
_ADDR = re.compile(r"[^\s@<>,;:\"()\[\]\\\x00-\x1f\x7f]+@[^\s@<>,;:\"()\[\]\\\x00-\x1f\x7f]+")
_MSGID = re.compile(r"<[^\s<>\x00-\x1f\x7f]{1,900}>")
_MAX_REFERENCES = 50
_MAX_RECIPIENTS = 100


class ComposeError(ValueError):
    """This message can't be built as approved. The text is a sentence safe to show."""


# --- addresses ---------------------------------------------------------------------------

def wire_address(address: str) -> str:
    """The address as a server takes it (an international domain in its ASCII form)."""
    address = str(address or "").strip()
    if not _ADDR.fullmatch(address):
        raise ComposeError("One of the addresses isn't valid, so nothing was sent.")
    local, domain = address.rsplit("@", 1)
    try:
        local.encode("ascii")
        ascii_domain = to_ascii(domain)
    except UnicodeError:
        raise ComposeError("One of the addresses uses letters this mail server can't take, so nothing was sent.") from None
    return f"{local}@{ascii_domain}"


def _header(message: dict, name: str) -> str:
    from service.gmail_source import _header as read
    return read(message.get("payload") or {}, name)


def header_addresses(message: dict, *names: str) -> list[str]:
    """Real addresses in these headers, in order, once each. Read from the raw header, before
    encoded words are decoded, so a display name can never become an address."""
    found: dict[str, str] = {}
    for name in names:
        for _display, address in getaddresses([_header(message, name)]):
            if _ADDR.fullmatch(address or ""):
                found.setdefault(address.casefold(), address)
    return list(found.values())


def _one_line(value) -> str:
    return re.sub(r"[\x00-\x1f\x7f  ]+", " ", str(value or "")).strip()


def decoded(message: dict, name: str) -> str:
    from service.gmail_source import _decode
    return _one_line(_decode(_header(message, name)))


# --- replies -----------------------------------------------------------------------------

def reply_subject(subject: str) -> str:
    subject = _one_line(subject)
    return subject if re.match(r"(?:re|aw|sv|vs|antw|res|rif|odp)\s*:", subject, re.I) else f"Re: {subject}".strip()


def forward_subject(subject: str) -> str:
    subject = _one_line(subject)
    return subject if re.match(r"(fwd?|fw)\s*:", subject, re.I) else f"Fwd: {subject}".strip()


def sender_identity(account: Account, original: dict) -> str:
    """The person's own address the original came to, so an alias answers as itself."""
    seen = {a.casefold() for a in header_addresses(original, "Delivered-To", "To", "Cc")}
    return next((i for i in account.identities if i.casefold() in seen), account.address)


def _bare(message_id: str) -> str:
    return str(message_id or "").strip().strip("<>").strip().casefold()


def reply_envelope(account: Account, original: dict, body: str, *, reply_all: bool, message_id: str) -> dict:
    """Who this reply goes to and from, in service/tasks/reply_contract.py's fields. The id
    comes back exactly as it was asked for: callers compare the two as plain text."""
    if not _bare(message_id) or _bare(_header(original, "Message-ID")) != _bare(message_id):
        raise ComposeError("Harbor found a different email than the one you are answering, so nothing was sent.")
    mine = {i.casefold() for i in account.identities}
    senders = header_addresses(original, "From")
    if senders and all(a.casefold() in mine for a in senders):
        to = header_addresses(original, "To")           # following up on one's own message
    else:
        to = header_addresses(original, "Reply-To") or senders
    if not to:
        raise ComposeError("Harbor couldn't tell who this email is from, so nothing was sent.")
    cc: list[str] = []
    if reply_all:
        taken = {a.casefold() for a in to} | mine
        cc = [a for a in header_addresses(original, "To", "Cc") if a.casefold() not in taken]
        to = [a for a in to if a.casefold() not in mine] or to
    if len(to) + len(cc) > _MAX_RECIPIENTS:
        raise ComposeError(f"That reply would go to more than {_MAX_RECIPIENTS} people, so nothing was sent.")
    return {"message_id": message_id, "account": account.address, "account_id": account.address,
            "from": sender_identity(account, original), "to": to, "cc": cc, "bcc": [],
            "subject": reply_subject(decoded(original, "Subject")), "content": body}


def _references(original: dict) -> tuple[str, str]:
    """(In-Reply-To, References) for an answer to `original`."""
    own = _MSGID.findall(_header(original, "Message-ID"))
    if not own:
        return "", ""
    chain = _MSGID.findall(_header(original, "References")) or _MSGID.findall(_header(original, "In-Reply-To"))[:1]
    chain = list(dict.fromkeys(i for i in chain if i != own[0]))
    if len(chain) >= _MAX_REFERENCES:                    # keep the root and the newest
        chain = chain[:1] + chain[-(_MAX_REFERENCES - 2):]
    return own[0], " ".join([*chain, own[0]])


# --- building ----------------------------------------------------------------------------

def _text(body: str) -> str:
    """Line ends made uniform; nothing else about the approved words changes."""
    return str(body or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")


def _html(body: str) -> str:
    return ('<html><body><div style="white-space:pre-wrap">' + html.escape(_text(body), quote=False)
            + "</div></body></html>")


def _base(account: Account, sender: str, to: list[str], cc: list[str], subject: str) -> EmailMessage:
    if sender.casefold() not in {i.casefold() for i in account.identities}:
        raise ComposeError("That sending address doesn't belong to this account, so nothing was sent.")
    if not to:
        raise ComposeError("There is nobody to send this to, so nothing was sent.")
    if len(to) + len(cc) > _MAX_RECIPIENTS:
        raise ComposeError(f"That is more than {_MAX_RECIPIENTS} recipients, so nothing was sent.")
    wire = wire_address(sender)
    message = EmailMessage(policy=_POLICY)
    try:
        message["From"] = Address(display_name=_one_line(account.name), addr_spec=wire)
        message["To"] = [Address(addr_spec=wire_address(a)) for a in to]
        if cc:
            message["Cc"] = [Address(addr_spec=wire_address(a)) for a in cc]
        message["Subject"] = _one_line(subject)
        message["Date"] = formatdate(localtime=True)
        message["Message-ID"] = f"<{uuid.uuid4()}@{wire.rsplit('@', 1)[1]}>"
    except ComposeError:
        raise
    except Exception:  # noqa: BLE001 - the header classes raise several kinds for bad input
        raise ComposeError("This email's addresses or subject can't be sent as written, so nothing was sent.") from None
    return message


def _outgoing(account: Account, sender: str, to, cc, message: EmailMessage, **extra) -> Outgoing:
    recipients = list(dict.fromkeys(wire_address(a) for a in (*to, *cc)))
    return Outgoing(account=account.address, sender=wire_address(sender), recipients=tuple(recipients),
                    message=message, **extra)


def new_mail(account: Account, *, to: list[str], cc: list[str], subject: str, body: str, sender: str = "") -> Outgoing:
    sender = sender or account.address
    message = _base(account, sender, to, cc, subject)
    message.set_content(_text(body))
    message.add_alternative(_html(body), subtype="html")
    return _outgoing(account, sender, to, cc, message)


def reply(account: Account, envelope: dict, original: dict) -> Outgoing:
    """The message for an approved reply envelope, in the original's conversation."""
    if envelope["bcc"]:
        raise ComposeError("A reply can't carry hidden recipients, so nothing was sent.")
    message = _base(account, envelope["from"], envelope["to"], envelope["cc"], envelope["subject"])
    answered, references = _references(original)
    if answered:
        message["In-Reply-To"] = answered
        message["References"] = references
    message.set_content(_text(envelope["content"]))
    message.add_alternative(_html(envelope["content"]), subtype="html")
    return _outgoing(account, envelope["from"], envelope["to"], envelope["cc"], message, kind="reply",
                     thread_id=str(original.get("threadId") or ""), original_id=str(original.get("id") or ""))


def _body_parts(raw: bytes) -> list[Message]:
    """The original's content as parts to carry along untouched, its envelope headers left
    behind: routing headers and Bcc are the person's own business, not the new reader's."""
    source = message_from_bytes(raw, policy=policy.compat32)
    if source.get_content_type() == "multipart/mixed" and source.is_multipart():
        return list(source.get_payload())
    part = Message(policy=policy.compat32)
    for name, value in source.raw_items():
        if name.lower().startswith("content-"):
            part._headers.append((name, value))
    part._payload = source._payload
    part._charset = source._charset
    part.preamble, part.epilogue = source.preamble, source.epilogue
    return [part]


def content_digest(raw: bytes) -> str:
    """A fingerprint of what a reader of this email gets: who, when, what about, and every part's
    type, name and bytes. The same for two copies that differ only in how they travelled."""
    message = message_from_bytes(raw, policy=policy.compat32)
    seen: list = [[name, [str(v) for v in message.get_all(name, [])]]
                  for name in ("From", "To", "Cc", "Subject", "Date", "Message-ID")]
    for part in message.walk():
        about = [part.get_content_type(), str(part.get_content_charset() or ""), [str(part.get(h, "")) for h in (
            "Content-Disposition", "Content-ID")], str(part.get_filename() or "")]
        if not part.is_multipart():
            data = part.get_payload(decode=True)
            about.append(hashlib.sha256(data if isinstance(data, bytes) else b"").hexdigest())
        elif part is not message:
            about.append([str(part.get(h, "")) for h in ("From", "To", "Subject", "Date")])
        seen.append(about)
    return hashlib.sha256(json.dumps(seen).encode("utf-8", "surrogatepass")).hexdigest()


def file_names(message: dict) -> list[str]:
    """The names of the files attached to a Gmail-shaped message."""
    found, waiting = [], [message.get("payload") or {}]
    while waiting:
        part = waiting.pop(0)
        if name := _one_line(part.get("filename")):
            found.append(name)
        waiting[:0] = [p for p in part.get("parts") or [] if isinstance(p, dict)]
    return found


def forward(account: Account, original: dict, raw: bytes, *, to: list[str], note: str) -> Outgoing:
    """The original, its text and every attachment intact, under the note and a short header."""
    if len(raw) > MAX_SEND_BYTES:
        raise ComposeError("That email is too large to forward, so nothing was sent.")
    sender = sender_identity(account, original)
    message = _base(account, sender, to, [], forward_subject(decoded(original, "Subject")))
    lines = ["---------- Forwarded message ----------"]
    lines += [f"{name}: {value}" for name in ("From", "Date", "Subject", "To", "Cc")
              if (value := decoded(original, name))]
    top = EmailMessage(policy=_POLICY)
    top.set_content((_text(note).rstrip() + "\n\n" if note.strip() else "") + "\n".join(lines) + "\n\n")
    message["MIME-Version"] = "1.0"
    message["Content-Type"] = "multipart/mixed"
    message.set_payload([top, *_body_parts(raw)])
    return _outgoing(account, sender, to, [], message, kind="forward", original_id=str(original.get("id") or ""))


def wire_bytes(outgoing: Outgoing) -> bytes:
    """The bytes to send: CRLF lines, 7-bit safe, no Bcc header."""
    if "Bcc" in outgoing.message:
        raise ComposeError("This email carries a hidden recipient header, so nothing was sent.")
    try:
        data = outgoing.message.as_bytes(policy=_POLICY)
    except Exception:  # noqa: BLE001 - the generator raises several kinds on broken originals
        raise ComposeError("This email couldn't be put together, so nothing was sent.") from None
    data = re.sub(rb"\r\n|\r|\n", b"\r\n", data)
    if len(data) > MAX_SEND_BYTES:
        raise ComposeError("This email is larger than 25 MB, so nothing was sent.")
    return data


def seen_by_server(data: bytes) -> dict:
    """What the finished bytes say, read back: the last check that the message is the approved one."""
    message = message_from_bytes(data, policy=policy.default)

    def addresses(name: str) -> list[str]:
        return [a.casefold() for _n, a in getaddresses([str(v) for v in message.get_all(name, [])]) if a]
    return {"from": addresses("From"), "to": addresses("To"), "cc": addresses("Cc"),
            "subject": _one_line(message.get("Subject", "")), "bcc": addresses("Bcc")}


def same_as_approved(data: bytes, *, sender: str, to: list[str], cc: list[str], subject: str) -> bool:
    seen = seen_by_server(data)
    return (seen["from"] == [wire_address(sender).casefold()] and not seen["bcc"]
            and seen["to"] == [wire_address(a).casefold() for a in to]
            and seen["cc"] == [wire_address(a).casefold() for a in cc]
            and " ".join(seen["subject"].split()) == " ".join(_one_line(subject).split()))
