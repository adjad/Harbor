"""Files texted to the phone: listed from the messages already read, and fetched one at a
time only when asked for. The same answers as the Mac app's `message_attachments` and
`message_attachment` (service/mail_memory/bridge.py checks them like the app's).

IMPORTANT: KDE Connect writes the file into its own cache folder and says where. That path is
used only if it is a plain file of this user, under that cache, named as asked, with no link
on the way, and is read through the descriptor that was checked.
"""
from __future__ import annotations

import asyncio
import logging
import os
import stat
from pathlib import Path
from urllib.parse import unquote

from service.providers.messages import feed, source
from service.providers.messages.feed import Part, Text
from service.providers.messages.kdeconnect import Unavailable

log = logging.getLogger(__name__)

MAX_BYTES = 25 * 1024 * 1024
FETCH_S = 35.0
_EXTENSION = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp",
              "image/heic": "heic", "video/mp4": "mp4", "video/3gpp": "3gp", "audio/amr": "amr",
              "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/ogg": "ogg", "application/pdf": "pdf",
              "text/x-vcard": "vcf", "text/vcard": "vcf", "text/plain": "txt", "text/calendar": "ics"}


def _files() -> list[tuple[Text, Part]]:
    """Every attached file with a usable id, newest first."""
    rows = [(text, part) for text in source.SOURCE.texts() for part in text.parts
            if 0 < part.id < 10 ** 18 and part.key and "/" not in unquote(part.key)]
    return sorted(rows, key=lambda row: row[0].date_ms, reverse=True)


def _name(part: Part) -> str:
    given = "".join(c for c in unquote(part.key) if c.isprintable())[:200]
    if "." in given.strip("."):
        return given
    return f"{given or part.id}.{_EXTENSION.get(part.mime.lower(), 'bin')}"


def index(terms: list[str], handles: list[str], since: float, until: float, limit: int) -> dict:
    from service.tools.imessage_tools import _norm_handle
    wanted = {_norm_handle(h) for h in handles}
    chats = feed.conversations(source.SOURCE.texts())
    rows, capped = [], False
    for text, part in _files():
        at = text.date_ms / 1000
        if (since and at < since) or (until and at > until):
            continue
        sender = text.people[0] if text.incoming and text.people else ""
        if wanted and _norm_handle(sender) not in wanted:
            continue
        chat = feed._label(*chats.get(text.thread, ([], False)), sender)
        name = _name(part)
        if not all(t.casefold() in f"{chat}\n{sender}\n{name}".casefold() for t in terms):
            continue
        if len(rows) >= limit:
            capped = True
            break
        # The size is not known before the file is fetched, and it is fetched from the phone.
        rows.append({"id": str(part.id), "ts": at, "chat": chat[:120], "sender": sender, "from_me": not text.incoming,
                     "name": name, "mime": part.mime, "size": 0, "on_disk": True})
    return {"ok": True, "rows": rows, "capped": capped}


def _cache_root() -> Path:
    base = os.environ.get("XDG_CACHE_HOME", "")
    return Path(base) if os.path.isabs(base) else Path.home() / ".cache"


def _read(path: str, part: Part) -> bytes | str:
    """The file's bytes, or why not."""
    given = str(_cache_root())
    root = os.path.realpath(given)
    inside = os.path.relpath(path, given) if os.path.isabs(path) else ""
    real = os.path.join(root, inside)
    if (not inside.startswith("kdeconnect") or os.path.normpath(path) != path
            or os.path.realpath(path) != real           # a link somewhere below the cache folder
            or unquote(os.path.basename(real)) != unquote(part.key)):
        return "unreadable"
    try:
        fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return "not_on_disk"
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            return "unreadable"
        if info.st_size > MAX_BYTES:
            return "too_large"
        data = handle.read(MAX_BYTES + 1)
    return data if len(data) <= MAX_BYTES else "too_large"


async def fetch(attachment_id: str) -> tuple[bytes | None, str, str]:
    """(data, name, why not), as bridge.read_message_attachment returns."""
    part = next((part for _text, part in _files() if str(part.id) == attachment_id), None)
    phone = source.chosen()
    if part is None or phone is None:
        return None, "", "not_found"
    texts, loop = source.SOURCE, asyncio.get_running_loop()
    arrived: asyncio.Future[str] = loop.create_future()

    def seen(path: str, name: str) -> None:
        if unquote(name) == unquote(part.key):
            loop.call_soon_threadsafe(lambda: arrived.done() or arrived.set_result(path))
    unwatch = texts.watch_files(seen)
    try:
        await asyncio.to_thread(texts.link.check, phone["device"])
        if not await asyncio.to_thread(texts.same_daemon):
            return None, "", "unreadable"
        await asyncio.to_thread(texts.link.fetch, phone["device"], part, texts.owner)
        path = await asyncio.wait_for(arrived, FETCH_S)
    except (Unavailable, asyncio.TimeoutError):
        return None, "", "not_on_disk"
    except Exception as error:  # noqa: BLE001 - a read that failed
        log.info("phone texts: a file could not be fetched (%s)", type(error).__name__)
        return None, "", "unreadable"
    finally:
        unwatch()
    data = await asyncio.to_thread(_read, path, part)
    return (None, "", data) if isinstance(data, str) else (data, _name(part), "")
