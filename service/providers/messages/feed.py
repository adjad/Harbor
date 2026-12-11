"""Texts from a phone, as the feed the rest of Harbor already reads: V3 JSON records first,
led by one coverage line, then V2 lines (app/Sources/HarborApp/MessagesReader.swift writes
the same on a Mac; service/tools/imessage_tools.py reads both)."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Iterable

WINDOW_DAYS = 365
RECORD_LIMIT = 10_000
BYTE_LIMIT = 16_000_000
ROW_LIMIT = 20_000
TEXT_LIMIT = 8192
URL_LIMIT = 8192
LINK_LIMIT = 32

# Android's message types.
INBOX, SENT, DRAFT, OUTBOX, FAILED, QUEUED = 1, 2, 3, 4, 5, 6

_BREAKS = dict.fromkeys(map(ord, "\n\r\x0b\x0c\x1c\x1d\x1e\x85  "), " ")
_URL = re.compile(r"https?://[^\s<>\"“”]+", re.I)


@dataclass(frozen=True)
class Part:
    """One attached file: what KDE Connect needs to fetch it."""
    id: int
    mime: str
    key: str


@dataclass(frozen=True)
class Text:
    """One message. `people` are canonical handles: for an incoming one the sender first."""
    thread: int
    uid: int
    date_ms: int
    kind: int
    read: bool
    body: str
    people: tuple[str, ...]
    group: bool = False
    parts: tuple[Part, ...] = ()

    @property
    def key(self) -> tuple[int, int, int]:
        # Android numbers SMS and MMS separately, so the id alone can name two messages.
        return self.thread, self.uid, self.date_ms

    @property
    def incoming(self) -> bool:
        return self.kind == INBOX

    @property
    def guid(self) -> str:
        return f"phone-{self.thread}-{self.uid}-{self.date_ms}"


def flat(text: str) -> str:
    return text.translate(_BREAKS)


def _field(text: str) -> str:
    return flat(text).replace("|", "¦")


def _attachment_marker(parts: tuple[Part, ...]) -> str:
    mime = parts[0].mime.lower()
    kind = next((name for start, name in (("image/", "photo"), ("video/", "video"), ("audio/", "audio"),
                                          ("application/pdf", "document")) if mime.startswith(start)), "file")
    return f"[{len(parts)} attachments: {kind}]" if len(parts) > 1 else f"[attachment: {kind}]"


def _links(text: str) -> tuple[list[dict], bool]:
    """(literal links, whether some were left out)."""
    found: dict[str, None] = {}
    for match in _URL.finditer(text):
        url = match[0].rstrip(".,;:!?'’")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        found.setdefault(url)
    good = [url for url in found if len(url) <= URL_LIMIT]
    return ([{"url": url, "provenance": "literal_text"} for url in good[:LINK_LIMIT]],
            len(good) < len(found) or len(good) > LINK_LIMIT)


def _wire(value: dict) -> str:
    return "V3 | " + json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def conversations(texts: Iterable[Text]) -> dict[int, tuple[list[str], bool]]:
    """thread -> (the other people in it, whether it is a group)."""
    out: dict[int, tuple[dict[str, None], bool]] = {}
    for text in texts:
        people, group = out.get(text.thread, ({}, False))
        people.update(dict.fromkeys(text.people))
        out[text.thread] = people, group or text.group or len(text.people) > 1
    return {thread: (list(people), group or len(people) > 1) for thread, (people, group) in out.items()}


def chat_guid(thread: int, people: list[str], group: bool) -> str | None:
    if group:
        return f"SMS;+;chat{thread}"
    return f"SMS;-;{people[0]}" if people else None


def _label(people: list[str], group: bool, who: str) -> str:
    if group:
        shown = ", ".join(sorted(people)[:4])
        more = f", +{len(people) - 4} more" if len(people) > 4 else ""
        return f"Group of {len(people)} ({shown}{more})"
    return people[0] if people else who


def build(texts: Iterable[Text], *, now: float | None = None, unread_threads_left: int = 0) -> str:
    """The whole feed, newest first. `unread_threads_left` is how many conversations are
    known to hold more than was read: they make the coverage partial."""
    cutoff = ((time.time() if now is None else now) - WINDOW_DAYS * 86400) * 1000
    rows = sorted((t for t in texts if t.date_ms >= cutoff and t.kind != DRAFT),
                  key=lambda t: (t.date_ms, t.thread, t.uid), reverse=True)
    reached = len(rows) >= ROW_LIMIT
    rows = rows[:ROW_LIMIT]
    chats = conversations(rows)
    lines: list[str] = []
    records: list[str] = []
    attempted, skipped, truncated, size = 0, 0, max(0, unread_threads_left), 0
    taken: set[int] = set()
    for text in rows:
        attempted += 1
        body = text.body.strip() and text.body or (_attachment_marker(text.parts) if text.parts else "")
        if not body or text.thread <= 0 or not (text.people or text.kind != INBOX):
            skipped += 1
            continue
        people, group = chats[text.thread]
        # V2 and V3 rows are matched by time alone, so no two may share a millisecond. Rows
        # run newest first, so a clash moves the older one back.
        at = text.date_ms
        while at in taken:
            at -= 1
        taken.add(at)
        seconds = at / 1000
        who = (text.people[0] if text.people else "Unknown") if text.incoming else "Me"
        unread = text.incoming and not text.read
        lines.append(f"V2 | {seconds} | {'U' if unread else 'R'} | chat:{text.thread} | "
                     f"{_field(_label(people, group, who))} | {_field(who)}: {flat(body)}")
        if len(records) >= RECORD_LIMIT:
            truncated += 1
            continue
        clipped = body[:TEXT_LIMIT]
        links, cut = _links(clipped)
        short = len(clipped) < len(body)
        chat = chat_guid(text.thread, people, group)
        wire = _wire({
            "version": 1, "kind": "record",
            "record": {"guid": text.guid, "conversation": chat, "sender": who,
                       "direction": "incoming" if text.incoming else "outgoing",
                       "timestamp": seconds, "text": clipped, "links": links},
            "source": {"kind": "messages", "message_guid": text.guid, "chat_guid": chat,
                       "navigation_url": None, "service": "SMS"},
            "coverage": {"text": "partial" if short else "complete",
                         "links": "partial" if short or cut else "complete"}})
        length = len(wire.encode("utf-8", "replace"))
        if size + length > BYTE_LIMIT:
            truncated += 1
            continue
        truncated += short + cut
        size += length
        records.append(wire)
    head = _wire({"version": 1, "kind": "coverage", "attempted": attempted, "emitted": len(records),
                  "skipped": skipped, "truncated": truncated, "limit": RECORD_LIMIT, "byte_limit": BYTE_LIMIT,
                  "window_days": WINDOW_DAYS, "row_limit": ROW_LIMIT, "reached_row_limit": reached})
    return "\n".join([head, *records, *lines]).encode("utf-8", "replace").decode("utf-8")
