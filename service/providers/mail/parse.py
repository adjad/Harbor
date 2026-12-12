"""RFC 5322 bytes as the message dict Gmail's API returns.

Everything downstream (gmail_source.parse_metadata, raw_record, attachment_parts) then reads
mail from any provider exactly as it reads Gmail's. Every byte here came from a stranger:
the parse is bounded and never raises on malformed mail.
"""
from __future__ import annotations

import base64
import re
from email import message_from_bytes, policy
from email.message import Message

MAX_PARTS = 300
MAX_DEPTH = 20
_FOLD = re.compile(r"\r?\n(?=[ \t])")


def _text(value) -> str:
    """A header value as one unfolded line. Raw 8-bit bytes are read as UTF-8."""
    text = str(value) if not isinstance(value, str) else value
    if any("\udc80" <= c <= "\udcff" for c in text):
        text = text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    return re.sub(r"[\r\n\x00]+", " ", _FOLD.sub("", text))


def _headers(part: Message) -> list[dict]:
    return [{"name": _text(name), "value": _text(value)} for name, value in part.raw_items()]


def _filename(part: Message) -> str:
    from service.gmail_source import _decode
    try:
        name = part.get_filename() or ""
    except Exception:  # noqa: BLE001 - a malformed RFC 2231 name is no name
        name = ""
    return _decode(_text(name))


def _bytes(part: Message) -> bytes:
    """A leaf's decoded bytes; an attached email's own source."""
    if part.get_content_maintype() == "message" and part.is_multipart():
        children = part.get_payload()
        return b"\r\n".join(child.as_bytes(policy=policy.compat32) for child in children)
    try:
        data = part.get_payload(decode=True)
    except Exception:  # noqa: BLE001 - broken transfer encoding
        data = None
    return data if isinstance(data, bytes) else b""


def _walk(part: Message, path: str, depth: int, budget: list[int]):
    """(path, part, is_leaf) in order. Paths are IMAP section numbers: "1.2" is the second
    part of the first; a message that is one part is "1"."""
    budget[0] -= 1
    if budget[0] < 0 or depth > MAX_DEPTH:
        return
    if part.get_content_maintype() == "multipart" and part.is_multipart():
        yield path, part, False
        for index, child in enumerate(part.get_payload(), 1):
            yield from _walk(child, f"{path}.{index}" if path else str(index), depth + 1, budget)
    else:
        yield path or "1", part, True


def _is_body(part: Message) -> bool:
    """A text part that is the message, not a file sent with it."""
    if part.get_content_type() not in ("text/plain", "text/html") or _filename(part):
        return False
    return part.get_content_disposition() != "attachment"


def _shape(part: Message, path: str, depth: int, budget: list[int], counter: list[int]) -> dict:
    budget[0] -= 1
    out = {"partId": path, "mimeType": part.get_content_type(), "filename": "",
           "headers": _headers(part), "body": {"size": 0}}
    if budget[0] < 0 or depth > MAX_DEPTH:
        return out
    if part.get_content_maintype() == "multipart" and part.is_multipart():
        out["parts"] = [_shape(child, f"{path}.{index}" if path else str(index), depth + 1, budget, counter)
                        for index, child in enumerate(part.get_payload(), 1) if budget[0] > 0]
        return out
    data = _bytes(part)
    out["body"]["size"] = len(data)
    if _is_body(part):
        out["body"]["data"] = base64.urlsafe_b64encode(data).decode("ascii")
        return out
    name = _filename(part)
    if not name and part.get_content_maintype() == "message":
        name = "Attached email.eml"
    elif not name and part.get_content_disposition() == "attachment":
        counter[0] += 1
        name = f"attachment {counter[0]}"
    out["filename"] = name
    out["body"]["attachmentId"] = path or "1"
    return out


def gmail_shape(raw: bytes, *, id: str, ts: float, labels=(), thread_id: str = "") -> dict:
    """The "full" message for `raw`. Attachments carry their section path as `attachmentId`
    and no data; `part_bytes` reads one. `labels` are Gmail's names: INBOX, SENT, UNREAD, SPAM."""
    message = message_from_bytes(raw, policy=policy.compat32)
    return {"id": id, "threadId": thread_id, "internalDate": str(int(max(0.0, ts) * 1000)),
            "labelIds": list(labels), "payload": _shape(message, "", 0, [MAX_PARTS], [0])}


def headers_shape(raw_headers: bytes, *, id: str, ts: float, labels=(), thread_id: str = "") -> dict:
    """The same with headers only (Gmail's "metadata" format)."""
    message = message_from_bytes(raw_headers, policy=policy.compat32)
    return {"id": id, "threadId": thread_id, "internalDate": str(int(max(0.0, ts) * 1000)),
            "labelIds": list(labels), "payload": {"headers": _headers(message)}}


def part_bytes(raw: bytes, path: str) -> bytes | None:
    """The decoded bytes of the part `attachmentId` names, or None."""
    message = message_from_bytes(raw, policy=policy.compat32)
    for found, part, leaf in _walk(message, "", 0, [MAX_PARTS]):
        if leaf and found == path:
            return _bytes(part)
    return None
