"""Content hashes for POST /assistant/sync/unchanged.

The Mac app reads Messages and Mail every few minutes and used to re-post the
whole payload even when nothing had changed. It now sends a small "unchanged"
body naming a lane and the sha256 of what it would have posted; the service
replays its last receipt for that lane only when it computed the same hash
itself over content it received in THIS process (never restored from disk,
never a hash the app merely claimed).

Hash definition (must match SyncLaneHash in MessagesReader.swift and
MailReader.LaneAcks.hash in MailReader.swift byte for byte):

    sha256 over the UTF-8 bytes of, for each field of the lane in this fixed
    order, when the body carried that field:
        name + U+001F + value + U+001E
    lowercase hex digest.

Lanes and their fields, in order:
    messages       lines
    email_headers  headers, folder_headers, junk_headers   (each only when sent)
    email_raw      raw
`raw_coverage` is NOT hashed: the app re-sends the (small) coverage object in
the unchanged body and the service applies it exactly as a full post would, so
no canonical-JSON agreement between Swift and Python is needed.

Test vector (tests/test_sync_unchanged.py, tests/MessagesReaderRegression.swift):
    [("lines", "V2 | 1 | U | chat:1 | Ann | Ann: hi ☕")]
    -> d18070c797ed18b736d07292e417bf0eadfaa06e0b2e0c97dbabfdba51b35cf5
"""
from __future__ import annotations

import asyncio
import hashlib
import re
from typing import Iterable

LANE_FIELDS: dict[str, tuple[str, ...]] = {
    "messages": ("lines",),
    "email_headers": ("headers", "folder_headers", "junk_headers"),
    "email_raw": ("raw",),
}

HEX_RE = re.compile(r"[0-9a-f]{64}")

VECTOR_FIELDS = (("lines", "V2 | 1 | U | chat:1 | Ann | Ann: hi ☕"),)
VECTOR_HEX = "d18070c797ed18b736d07292e417bf0eadfaa06e0b2e0c97dbabfdba51b35cf5"


# Characters encoded per step. str.encode holds the GIL for the whole call, so a
# 16 MB field encoded at once would stall the event loop even when the hash runs
# in a worker thread; per step the loop can take the GIL back between pieces.
# Encoding piecewise gives the same bytes: a str holds code points, never a
# surrogate pair that a cut could split (a lone surrogate fails either way).
_CHUNK_CHARS = 1 << 20

# Lane content up to this many characters is hashed on the event loop: sha256
# runs at well over 1 GB/s, so this is far below a millisecond, less than the
# thread hop would cost. Empty content never starts a thread.
INLINE_HASH_MAX_CHARS = 64 * 1024


def lane_hash(fields: Iterable[tuple[str, str]]) -> str | None:
    """sha256 hex of the canonical lane string, or None when a value cannot be
    encoded as UTF-8 (a lone surrogate: nothing the app can send, so such a
    receipt is simply never replayable). Hashes incrementally: the only extra
    memory is one transient UTF-8 encoding of one piece of a field."""
    digest = hashlib.sha256()
    try:
        for name, value in fields:
            digest.update(name.encode("utf-8"))
            digest.update(b"\x1f")
            if len(value) <= _CHUNK_CHARS:
                digest.update(value.encode("utf-8"))
            else:
                for start in range(0, len(value), _CHUNK_CHARS):
                    digest.update(value[start:start + _CHUNK_CHARS].encode("utf-8"))
            digest.update(b"\x1e")
    except UnicodeEncodeError:
        return None
    return digest.hexdigest()


async def lane_hash_off_loop(fields: Iterable[tuple[str, str]]) -> str | None:
    """lane_hash for an async handler: in a worker thread (hashlib releases the
    GIL while it digests) unless the content is small. The caller attaches the
    result only if its caches still hold those very objects when this returns
    (imessage_tools.attach_messages_receipt, email_tools.attach_header_lane and
    attach_raw_lane)."""
    fields = tuple(fields)
    if sum(len(value) for _, value in fields) <= INLINE_HASH_MAX_CHARS:
        return lane_hash(fields)
    return await asyncio.to_thread(lane_hash, fields)
