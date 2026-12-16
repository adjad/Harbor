"""One Microsoft mailbox (Outlook.com, Microsoft 365) through Microsoft Graph.

The sign-in and every request are service/providers/microsoft.py's. Graph describes a message as
JSON; here it becomes the Gmail-shaped message the rest of Harbor reads, so nothing after this file
knows which provider it came from. Ids are Graph's immutable ones: they survive a move between
folders, and a draft keeps its id once it is sent.

Sending takes three requests and one decision:
  1. the approved message is uploaded as a draft (for a reply, as a reply to the original);
  2. the draft is read back, and anything but the approved sender, recipients, subject and
     conversation stops the send here, with the draft deleted: nothing was sent;
  3. `commit.begin()`, then one request to send that draft. It is never made again.
What proves success is Microsoft's 202 to that request: it accepted this exact, checked message. The
answer carries no id, but the draft's own id then names the copy in Sent, which Microsoft makes only
once the message went out. So that copy is looked for: one that differs from what was approved makes
the send `unknown`, and one that matches settles a send whose answer was lost.
"""
from __future__ import annotations

import asyncio
import base64
import re
import time
from datetime import UTC, datetime
from email.header import Header
from email.utils import format_datetime, formataddr, getaddresses

import httpx

from service import gmail_source as G
from service.providers import microsoft
from service.providers.mail import accounts, publish
from service.providers.mail.base import (MODIFY, MOST_COPIES, PARTS, SEND, SUCCEEDED, AuthError, Commit, MailError, MessageGone,
                                         Outgoing, Provider, SendResult, not_attempted, unknown)
from service.providers.mail.gmail import NOTHING_SENT, _newest, _refused, _wire, _words

# The whole of `send`. Under executor.SEND_TIMEOUT_S, so the answer is this module's.
TOTAL_S = 57.0
SEND_TIMEOUT_S = 20.0                   # of the one request that sends
CONNECT_TIMEOUT_S = 10.0                # under it: a connection never made proves nothing was sent
LOOK_S = 6.0                            # looking for the copy in Sent
LOOK_AFTER_YES_S = 3.0                  # the same once Microsoft has accepted the message
LOOK_EVERY_S = 1.0
DISCARD_S = 4.0

SEARCH_PAGES = 4
FOLDERS_FRESH_S = 900.0
_PAGE = 50                              # messages with their headers or text in one answer
_ONE_BY_ONE = 8                         # up to so many missing messages are asked for by id
_FILES = 100                            # attachments of one message that are listed
_SEARCH_TERMS = 8

_SHORT = "id,receivedDateTime,sentDateTime,isRead,isDraft,parentFolderId"
_HEADERS = (f"{_SHORT},internetMessageId,conversationId,subject,from,toRecipients,ccRecipients,replyTo,"
            "internetMessageHeaders")
_FULL = f"{_HEADERS},body,hasAttachments"
_SENT_AS = "id,isDraft,changeKey,subject,from,toRecipients,ccRecipients,bccRecipients,conversationId"
# In-Reply-To and References of a message that was never received, such as one's own sent mail:
# Graph gives those no headers, so the two are asked for as the mailbox stores them.
_THREAD = {"String 0x1042": "In-Reply-To", "String 0x1039": "References"}
_EXPAND = ("singleValueExtendedProperties($filter="
           + " or ".join(f"id eq '{name}'" for name in _THREAD) + ")")
# Taken from the received headers as they are. The rest is written from Graph's own fields.
_RECEIVED = frozenset({"in-reply-to", "references", "list-id", "list-unsubscribe", "precedence", "auto-submitted",
                       "authentication-results", "delivered-to"})

# Graph's names for the folders that mean something here -> our role.
_FOLDERS = {"inbox": "inbox", "sentitems": "sent", "drafts": "drafts", "outbox": "drafts", "deleteditems": "trash",
            "junkemail": "junk", "archive": "archive"}
_LABELS = {"inbox": ["INBOX"], "sent": ["SENT"], "drafts": ["DRAFT"], "trash": ["TRASH"], "junk": ["SPAM"]}
_HIDDEN = ("drafts", "trash", "junk")       # a folder inside one of these is hidden with it

_UNREADABLE = "Microsoft's answer couldn't be read."
_ADDRESS = re.compile(r"[^\s@<>,;:\"()\[\]\\\x00-\x1f\x7f]{1,64}@[^\s@<>,;:\"()\[\]\\/\x00-\x1f\x7f]{1,255}")


# --- Graph's JSON as a message ----------------------------------------------------------------

def _id(value) -> str:
    return value if isinstance(value, str) and G._SAFE_ID.fullmatch(value) else ""


def _when(value) -> float:
    try:
        return datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp() if value else 0.0
    except (TypeError, ValueError):
        return 0.0


def _stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _line(value, limit: int = 8192) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", value).strip()[:limit] if isinstance(value, str) else ""


def _encoded(text: str) -> str:
    """Header text that is read back as exactly this, also when it looks like an encoded word."""
    return text if text.isascii() and "=?" not in text else Header(text, "utf-8", maxlinelen=10 ** 6).encode()


def _address(recipient) -> str:
    held = recipient.get("emailAddress") if isinstance(recipient, dict) else None
    address = _line(held.get("address")) if isinstance(held, dict) else ""
    return address if _ADDRESS.fullmatch(address) else ""


def _people(recipients) -> str:
    out = []
    for one in recipients if isinstance(recipients, list) else [recipients]:
        address = _address(one)
        if not address:
            continue
        name = _line(one["emailAddress"].get("name"), 300)
        if not name or name.casefold() == address.casefold():
            out.append(address)
        elif name.isascii() and "=?" not in name and address.isascii():
            out.append(formataddr((name, address)))
        else:
            out.append(f"{_encoded(name) if not name.isascii() or '=?' in name else name} <{address}>")
    return ", ".join(out)


def _headers(item: dict, ts: float) -> list[dict]:
    """The message's headers. Who it is from and to, its subject and its id are Graph's own
    fields, so a second, forged header can't stand in for them."""
    subject = _line(item.get("subject"))
    found = [("From", _people(item.get("from"))), ("To", _people(item.get("toRecipients"))),
             ("Cc", _people(item.get("ccRecipients"))), ("Reply-To", _people(item.get("replyTo"))),
             ("Subject", _encoded(subject)), ("Message-ID", _line(item.get("internetMessageId"), 1000)),
             ("Date", format_datetime(datetime.fromtimestamp(ts, UTC)) if ts > 0 else "")]
    received = item.get("internetMessageHeaders")
    for held in received if isinstance(received, list) else []:
        if isinstance(held, dict) and str(held.get("name") or "").lower() in _RECEIVED:
            found.append((str(held["name"]), _line(held.get("value"))))
    names = {name.lower() for name, _value in found}
    stored = item.get("singleValueExtendedProperties")
    for held in stored if isinstance(stored, list) else []:
        name = {k.lower(): v for k, v in _THREAD.items()}.get(str(held.get("id") or "").lower()) \
            if isinstance(held, dict) else None
        if name and name.lower() not in names:
            found.append((name, _line(held.get("value"))))
    return [{"name": name, "value": value} for name, value in found if value]


def _body(item: dict) -> dict:
    held = item.get("body") if isinstance(item.get("body"), dict) else {}
    data = (held.get("content") if isinstance(held.get("content"), str) else "").encode("utf-8", "replace")
    mime = "text/plain" if str(held.get("contentType") or "").lower() == "text" else "text/html"
    return {"partId": "0", "mimeType": mime, "filename": "",
            "headers": [{"name": "Content-Type", "value": f"{mime}; charset=utf-8"}],
            "body": {"size": len(data), "data": base64.urlsafe_b64encode(data).decode("ascii")}}


def _file(held: dict, number: int) -> dict | None:
    """An attachment as a part. A link to a file kept elsewhere has no bytes to read."""
    kind, name, attachment_id = str(held.get("@odata.type") or ""), _line(held.get("name"), 300), _id(held.get("id"))
    if not attachment_id or kind.endswith("referenceAttachment"):
        return None
    attached_item = kind.endswith("itemAttachment")
    if attached_item:
        name = f"{name or 'Attached email'}.eml"
    size = held.get("size")
    how = "inline" if held.get("isInline") is True else "attachment"
    return {"partId": str(number), "filename": name or f"attachment {number}",
            "mimeType": "message/rfc822" if attached_item else
            _line(held.get("contentType"), 100) or "application/octet-stream",
            "headers": [{"name": "Content-Disposition", "value": how}],
            "body": {"attachmentId": attachment_id, "size": size if isinstance(size, int) and size > 0 else 0}}


def _search_query(terms: list[str], low: float, high: float, files: bool) -> str:
    """Graph's $search value, or "" when there is nothing to look for. Words only: whatever could
    be an operator, a property name or a quote in its language is left out."""
    words = []
    for term in terms:
        for word in re.sub(r"[^\w@.'+-]+", " ", str(term or ""))[:200].lower().split():
            word = word.strip("-+'.@")
            if word and word not in words:
                words.append(word)
    # A word alone looks at the sender, the subject and the text; the people who got it are added.
    parts = [f"({word} OR participants:{word})" for word in words[:_SEARCH_TERMS * 2]]
    if files:
        parts.append("hasAttachments:true")
    if not parts:
        return ""
    # Whole days, in a time zone that isn't ours: a day wider here, then exact.
    if low:
        parts.append(f"received>={_stamp(low - 86400)[:10]}")
    if high < 4e9:
        parts.append(f"received<={_stamp(high + 86400)[:10]}")
    return '"' + " AND ".join(parts) + '"'


class _Short:
    """One line of a listing: enough to know the message by."""
    __slots__ = ("id", "ts", "unread", "folder", "draft")

    def __init__(self, item: dict, by: str = "receivedDateTime"):
        self.id, self.folder = _id(item.get("id")), _id(item.get("parentFolderId"))
        self.ts = _when(item.get(by)) or _when(item.get("receivedDateTime")) or _when(item.get("sentDateTime"))
        self.unread, self.draft = item.get("isRead") is False, item.get("isDraft") is True


# --- the provider ---------------------------------------------------------------------------------

class GraphProvider(Provider):
    kind = "graph"

    exact_raw = False               # Graph writes the message out again each time it is asked

    def __init__(self, account) -> None:
        super().__init__(account)
        self._meta: dict[str, dict] = G._Bounded(G.META_CACHE_MAX)      # id -> headers, no labels
        self._records: dict[str, str] = {}      # id -> body record, for what the last listing held
        self._known: dict[str, tuple[str, str]] = {}    # folder id -> (role, name)
        self._places: dict[str, str] = {}       # Graph's folder name -> its id, "" when there is none
        self._folders_at = 0.0

    def _reading(self, timeout: float = 30.0) -> microsoft.Graph:
        return microsoft.Graph(self.address, timeout=timeout)

    async def check(self) -> None:
        async with self._reading() as graph:
            me = await graph.get("/me", {"$select": "mail,userPrincipalName"})
            await graph.get("/me/mailFolders/inbox", {"$select": "id"})
        if self.address not in {accounts.clean_address(me.get(k)) for k in ("mail", "userPrincipalName")}:
            raise AuthError("This sign-in belongs to another Microsoft account. Reconnect in Settings.")

    # folders ------------------------------------------------------------------------------------

    async def _named(self, graph) -> dict[str, str]:
        """The id of each folder in _FOLDERS, read again every quarter of an hour."""
        if not self._places or not 0 <= time.monotonic() - self._folders_at <= FOLDERS_FRESH_S:
            async def one(name: str) -> str:
                try:
                    return _id((await graph.get(f"/me/mailFolders/{name}", {"$select": "id"})).get("id"))
                except MailError as exc:
                    if exc.kind == "not_found":
                        return ""
                    raise
            ids = await asyncio.gather(*map(one, _FOLDERS))
            if not ids[0]:
                raise MailError(_UNREADABLE)
            self._places = dict(zip(_FOLDERS, ids))
            self._known = {i: (_FOLDERS[name], "") for name, i in self._places.items() if i}
            self._folders_at = time.monotonic()
        return self._places

    async def _folder(self, graph, folder_id: str) -> tuple[str, str]:
        """(role, name) of a folder. One inside Deleted Items, Junk or Drafts has that role. A
        folder that can't be placed is "trash": better left out than read from where it shouldn't."""
        await self._named(graph)
        path: list[tuple[str, str]] = []
        role, at = "", folder_id
        while at not in self._known:
            if not at or len(path) >= 30:
                return "trash", ""
            try:
                item = await graph.get(f"/me/mailFolders/{microsoft.segment(at)}",
                                       {"$select": "id,displayName,parentFolderId"})
            except MailError as exc:
                if exc.kind != "not_found":
                    raise
                if not path:
                    return "trash", ""
                break                           # the top of the mailbox
            parent = _id(item.get("parentFolderId"))
            path.append((at, _line(item.get("displayName"), 200)))
            if not parent or parent == at:
                break
            at = parent
        else:
            role = self._known[at][0] if self._known[at][0] in _HIDDEN else ""
        for at, name in path:
            self._known[at] = (role, name)
        return self._known[folder_id]

    async def _labels(self, graph, row: _Short) -> list[str]:
        role = "drafts" if row.draft else (await self._folder(graph, row.folder))[0]
        return [*_LABELS.get(role, []), *(["UNREAD"] if row.unread else [])]

    # listing and reading ------------------------------------------------------------------------

    async def _list(self, graph, where: str, *, limit: int, since: float = 0.0, also: str = "",
                    by: str = "receivedDateTime") -> tuple[list[_Short], int | None]:
        """(the newest `limit` messages there, how many there are). Nothing but ids and states."""
        wanted = [f"{by} ge {_stamp(since if since > 0 else 0)}", *([also] if also else [])]
        params = {"$select": _SHORT, "$filter": " and ".join(wanted), "$orderby": f"{by} desc",
                  "$top": str(min(limit, 1000)), "$count": "true"}
        rows: dict[str, _Short] = {}
        total = None
        async for answer in graph.pages(where, params):
            if total is None:
                total = answer.get("@odata.count")
            for item in microsoft.values(answer):
                row = _Short(item, by)
                if row.id and row.ts > 0:
                    rows.setdefault(row.id, row)
            if len(rows) >= limit:
                break
        found = sorted(rows.values(), key=lambda row: (row.ts, row.id), reverse=True)
        return found[:limit], total if isinstance(total, int) else None

    def _keep(self, item: dict, by: str) -> None:
        ts = _Short(item, by).ts
        self._meta[item["id"]] = {
            "id": item["id"], "threadId": _id(item.get("conversationId")),
            "internalDate": str(int(max(0.0, ts) * 1000)), "labelIds": [], "payload": {"headers": _headers(item, ts)}}

    async def _fill(self, graph, where: str, rows: list[_Short], by: str = "receivedDateTime") -> int:
        """Read into `_meta` the headers not there yet. Returns how many couldn't be had."""
        G._touch(self._meta, [row.id for row in rows])
        missing = {row.id: row for row in rows if row.id not in self._meta}
        params = {"$select": _HEADERS, "$expand": _EXPAND}
        if len(missing) > _ONE_BY_ONE:
            times = [row.ts for row in missing.values()]
            # One second wider: a listing shows whole seconds.
            span = f"{by} ge {_stamp(min(times) - 1)} and {by} le {_stamp(max(times) + 1)}"
            async for answer in graph.pages(where, {**params, "$filter": span, "$orderby": f"{by} desc",
                                                    "$top": str(_PAGE)}):
                for item in microsoft.values(answer):
                    if missing.pop(_id(item.get("id")), None) is not None:
                        self._keep(item, by)
                if not missing:
                    break
        else:
            async def one(message_id: str) -> None:
                try:
                    item = await graph.get(f"/me/messages/{microsoft.segment(message_id)}", params)
                except MailError as exc:
                    if exc.kind in ("not_found", "too_large"):
                        return
                    raise
                if item.get("id") == message_id:
                    self._keep(item, by)
                    missing.pop(message_id, None)
            await asyncio.gather(*map(one, list(missing)))
        return len(missing)

    def _rows(self, rows: list[_Short], labels: list[str]) -> list[dict]:
        """The messages read, with their state as it is now, newest first."""
        return _newest({**self._meta[row.id], "labelIds": [*labels, *(["UNREAD"] if row.unread else [])]}
                       for row in rows if row.id in self._meta)

    async def _whole(self, graph, item: dict) -> dict:
        """A message Graph gave with its text, its attachments listed but not read."""
        row = _Short(item)
        if not row.id:
            raise MailError(_UNREADABLE)
        files: list[dict] = []
        body = _body(item)
        text = item["body"].get("content") if isinstance(item.get("body"), dict) else ""
        if item.get("hasAttachments") is True or "cid:" in (text or ""):     # the flag ignores inline files
            listed: list[dict] = []
            async for answer in graph.pages(f"/me/messages/{microsoft.segment(row.id)}/attachments",
                                            {"$select": "id,name,contentType,size,isInline"}, most=10):
                listed += microsoft.values(answer)
                if len(listed) >= _FILES:
                    break
            files = [part for n, held in enumerate(listed[:_FILES], 1) if (part := _file(held, n))]
        labels = await self._labels(graph, row)
        return {"id": row.id, "threadId": _id(item.get("conversationId")),
                "internalDate": str(int(row.ts * 1000)), "labelIds": labels,
                "payload": {"partId": "", "mimeType": "multipart/mixed", "filename": "", "body": {"size": 0},
                            "headers": _headers(item, row.ts), "parts": [body, *files]}}

    # syncing ------------------------------------------------------------------------------------

    async def sync(self, part: str) -> None:
        if part not in PARTS:
            raise ValueError(f"not a mail part: {part!r}")
        generation = accounts.generation(self.address)

        def current() -> bool:
            return accounts.generation(self.address) == generation and publish.current(self.address)
        work = {"headers": self._sync_headers, "raw": self._sync_raw, "history": self._sync_history,
                "sent": self._sync_sent}[part]
        async with self._reading() as graph:
            await work(graph, current)

    async def _sync_headers(self, graph, current) -> None:
        inbox = "/me/mailFolders/inbox/messages"
        rows, total = await self._list(graph, inbox, limit=G.HEADERS_LIMIT)
        skipped = await self._fill(graph, inbox, rows)
        if not current():
            return
        await publish.headers(self.address, self._rows(rows, ["INBOX"]), skipped=skipped,
                              capped=len(rows) >= G.HEADERS_LIMIT or (total or 0) > G.HEADERS_LIMIT)
        for extra in (self._sync_folders, self._sync_junk):
            try:
                await extra(graph, current)
            except Exception:  # noqa: BLE001 - mail outside the Inbox is an addition: the Inbox sync stands
                pass

    async def _sync_folders(self, graph, current) -> None:
        """Unread mail of the last week that a rule filed in one of the person's own folders."""
        rows, _total = await self._list(graph, "/me/messages", limit=G.FOLDER_LIST_LIMIT, also="isRead eq false",
                                        since=time.time() - G.FOLDER_DAYS * 86400)
        filed = []
        for row in rows:
            role, name = await self._folder(graph, row.folder)
            if not role and not row.draft:
                filed.append((row, name))
        kept = filed[:G.FOLDER_LIMIT]
        await self._fill(graph, "/me/messages", [row for row, _name in kept])
        found = [(message, name) for row, name in kept for message in self._rows([row], [])]
        if current():
            await publish.folders(self.address, found, more=len(filed) - len(kept))

    async def _sync_junk(self, graph, current) -> None:
        junk = "/me/mailFolders/junkemail/messages"
        rows, _total = await self._list(graph, junk, limit=G.JUNK_LIMIT, also="isRead eq false",
                                        since=time.time() - G.FOLDER_DAYS * 86400)
        await self._fill(graph, junk, rows)
        if current():
            await publish.junk(self.address, self._rows(rows, ["SPAM"]))

    async def _sync_sent(self, graph, current) -> None:
        sent = "/me/mailFolders/sentitems/messages"
        rows, _total = await self._list(graph, sent, limit=G.SENT_LIMIT, by="sentDateTime",
                                        since=time.time() - G.SENT_DAYS * 86400)
        await self._fill(graph, sent, rows, "sentDateTime")
        if current():
            publish.sent(self.address, self._rows(rows, ["SENT"]))

    async def _sync_raw(self, graph, current) -> None:
        cloud = G._cloud()
        newest = G.CLOUD_RAW_LIMIT if cloud else G.RAW_LIMIT
        week = G.CLOUD_WEEK_RAW_LIMIT if cloud else G.WEEK_RAW_LIMIT
        since = time.time() - (G.CLOUD_WEEK_RAW_DAYS if cloud else G.WEEK_RAW_DAYS) * 86400
        listed, _total = await self._list(graph, "/me/mailFolders/inbox/messages", limit=max(newest, week))
        rows = [row for at, row in enumerate(listed) if at < newest or row.ts >= since]
        missing = [row for row in rows if row.id not in self._records]
        batch = missing[:G.CLOUD_RAW_FETCHES_PER_PASS] if cloud else missing
        failures = 0

        async def one(row: _Short) -> None:
            nonlocal failures
            try:
                message = await self._whole(graph, await graph.get(
                    f"/me/messages/{microsoft.segment(row.id)}", {"$select": _FULL}))
            except MailError as exc:
                if exc.kind not in ("not_found", "too_large"):
                    raise
                failures += exc.kind == "too_large"         # this one message's own trouble
                if failures > 10:
                    raise
                return
            if current():
                # Kept the moment it lands: a pass that is cut short loses nothing.
                self._records[row.id] = publish.record(self.address, message)
        for at in range(0, len(batch), 20):
            await asyncio.gather(*map(one, batch[at:at + 20]))
            if not current():
                return
        self._records = {row.id: publish.with_read_state(self._records[row.id], row.unread)
                         for row in rows if row.id in self._records}
        before = publish.last.get(self.address, {}).get("raw")
        await publish.raw(self.address, list(self._records.values()))
        if len(batch) < len(missing) and current():
            self._unfinished("raw", before)

    def _unfinished(self, part: str, before: float | None) -> None:
        """What was published is real but not all of it: the next pass goes on at once."""
        mine = publish.last.setdefault(self.address, {})
        if before is None:
            mine.pop(part, None)
        else:
            mine[part] = before

    async def _sync_history(self, graph, current) -> None:
        from service.providers.mail.imap import _line_message
        cloud = G._cloud()
        limit = G.CLOUD_HISTORY_LIMIT if cloud else G.HISTORY_LIMIT
        since = time.time() - (G.CLOUD_HISTORY_DAYS if cloud else G.HISTORY_DAYS) * 86400
        inbox = "/me/mailFolders/inbox/messages"
        rows, total = await self._list(graph, inbox, limit=limit, since=since)
        prior = G._cached_history_lines(self.address)
        missing = [row for row in rows if row.id not in self._meta and row.id not in prior]
        wanted = missing[:G.CLOUD_HISTORY_FETCHES_PER_PASS] if cloud else missing
        skipped = await self._fill(graph, inbox, wanted)
        if not current():
            return
        found = self._rows(rows, ["INBOX"])
        for row in rows:
            if row.id not in self._meta and row.id in prior:
                # After a restart: a header never changes under its id.
                found.append({**_line_message(prior[row.id]),
                              "labelIds": ["INBOX", *(["UNREAD"] if row.unread else [])]})
        partial = len(wanted) < len(missing)
        before = publish.last.get(self.address, {}).get("history")
        await publish.history(self.address, _newest(found), skipped=skipped,
                              capped=partial or len(rows) >= limit or (total or 0) > limit)
        if partial and current():
            self._unfinished("history", before)

    async def index(self, days: int, limit: int) -> tuple[list[dict], bool]:
        days, limit = max(1, min(int(days), 36500)), max(1, min(int(limit), G.CLOUD_HISTORY_LIMIT))
        found, capped = [], False
        async with self._reading() as graph:
            for name, label, by in (("inbox", "INBOX", "receivedDateTime"), ("sentitems", "SENT", "sentDateTime")):
                where = f"/me/mailFolders/{name}/messages"
                rows, total = await self._list(graph, where, limit=limit, since=time.time() - days * 86400, by=by)
                failed = await self._fill(graph, where, rows, by)
                found += self._rows(rows, [label])
                capped = capped or bool(failed) or (len(rows) >= limit if total is None else total > len(rows))
        return _newest(found)[:limit], capped or len(found) > limit

    async def sent(self, days: int, limit: int) -> list[dict]:
        where = "/me/mailFolders/sentitems/messages"
        async with self._reading() as graph:
            rows, total = await self._list(graph, where, limit=limit + 1, by="sentDateTime",
                                           since=time.time() - max(1, min(int(days), 36500)) * 86400)
            # Pages are counted out, not frozen: a message deleted meanwhile can push another out of
            # sight. Microsoft's own count says whether every one was seen.
            if len(rows) > limit or total != len(rows) or await self._fill(graph, where, rows, "sentDateTime"):
                raise MailError("Some of your sent mail couldn't be read.", "sent_incomplete")
        return self._rows(rows, ["SENT"])

    # finding and fetching -------------------------------------------------------------------------

    async def search(self, terms: list[str], *, start: float | None = None, end: float | None = None,
                     limit: int = 10, attachments_only: bool = False) -> list[dict]:
        """As the interface says. A term of several words matches mail that has them all."""
        limit = max(1, min(int(limit), 50))
        low = float(start) if start and 0 < start < 4e9 else 0.0
        high = float(end) if end and 0 < end < 4e9 else float("inf")
        query = _search_query(terms or [], low, high, attachments_only)
        if not query:
            return []
        found: dict[str, dict] = {}
        async with self._reading() as graph:
            async for answer in graph.pages("/me/messages", {
                    "$search": query, "$select": _FULL, "$top": str(min(50, limit + 10))}, most=SEARCH_PAGES):
                for item in microsoft.values(answer):
                    row = _Short(item)
                    if not row.id or not low <= row.ts < high or row.id in found or row.draft:
                        continue
                    if (await self._folder(graph, row.folder))[0] not in _HIDDEN:
                        found[row.id] = item
                if len(found) >= limit:
                    break
            newest = sorted(found.values(), key=lambda item: _Short(item).ts, reverse=True)[:limit]
            messages = await asyncio.gather(*(self._search_hit(graph, item) for item in newest))
        return _newest(m for m in messages if m is not None)

    async def _search_hit(self, graph, item: dict) -> dict | None:
        try:
            return await self._whole(graph, item)
        except MailError as exc:
            if exc.kind == "not_found":         # deleted since it was found
                return None
            raise

    async def _where(self, graph, rfc_id: str, select: str) -> tuple[dict, str] | None:
        """(the message, its folder's role) for this Message-ID, the Inbox's copy first."""
        bare = str(rfc_id or "").strip().strip("<>").strip()
        if not re.fullmatch(r"[\x21-\x7e]{1,900}", bare):
            return None
        best: list[tuple[int, dict, str]] = []
        for text in (f"<{bare}>", bare):
            quoted = text.replace("'", "''")
            answer = await graph.get("/me/messages", {"$filter": f"internetMessageId eq '{quoted}'",
                                                      "$select": select, "$top": "25"})
            for item in microsoft.values(answer):
                row = _Short(item)
                if (not row.id or row.draft or str(item.get("internetMessageId") or "").strip().strip("<>").casefold()
                        != bare.casefold()):
                    continue
                role = (await self._folder(graph, row.folder))[0]
                if role not in _HIDDEN:
                    best.append(({"inbox": 0, "sent": 2}.get(role, 1), item, role))
            if best:
                _rank, item, role = min(best, key=lambda found: found[0])
                return item, role
        return None

    async def find(self, rfc_id: str) -> dict | None:
        async with self._reading() as graph:
            where = await self._where(graph, rfc_id, _FULL)
            return await self._search_hit(graph, where[0]) if where else None

    async def copies(self, rfc_id: str) -> list[str]:
        bare = str(rfc_id or "").strip().strip("<>").strip()
        if not re.fullmatch(r"[\x21-\x7e]{1,900}", bare):
            return []
        found: dict[str, int] = {}
        async with self._reading() as graph:
            for text in (f"<{bare}>", bare):
                quoted = text.replace("'", "''")
                answer = await graph.get("/me/messages", {
                    "$filter": f"internetMessageId eq '{quoted}'", "$select": f"{_SHORT},internetMessageId", "$top": "25"})
                for item in microsoft.values(answer):
                    row = _Short(item)
                    if (row.id and not row.draft and str(item.get("internetMessageId") or "").strip().strip("<>").casefold()
                            == bare.casefold()):
                        role = (await self._folder(graph, row.folder))[0]
                        if role not in _HIDDEN:
                            found[row.id] = {"inbox": 0, "sent": 2}.get(role, 1)
        return sorted(found, key=found.get)[:MOST_COPIES + 1]

    async def _bytes(self, path: str, limit: int, gone: MailError, large: str) -> bytes:
        async with self._reading(60.0) as graph:
            try:
                return await graph.get_bytes(path, limit)
            except MailError as exc:
                if exc.kind == "not_found":
                    raise gone from None
                if exc.kind == "too_large":
                    raise MailError(large, "too_large") from None
                raise

    async def raw(self, message_id: str, limit: int) -> bytes:
        if not _id(message_id):
            raise MessageGone()
        return await self._bytes(f"/me/messages/{microsoft.segment(message_id)}/$value", limit, MessageGone(),
                                 "That email is too large.")

    async def attachment(self, message_id: str, attachment_id: str, limit: int) -> bytes:
        if not _id(message_id) or not _id(attachment_id):
            raise MailError("That attachment reference is not valid.", "not_found")
        return await self._bytes(
            f"/me/messages/{microsoft.segment(message_id)}/attachments/{microsoft.segment(attachment_id)}/$value",
            limit, MailError("That attachment is no longer in the email.", "not_found"),
            "That attachment is too large to read.")

    # changing -------------------------------------------------------------------------------------

    async def triage(self, rfc_id: str, operation: str, on: bool) -> None:
        if operation not in ("archive", "read", "flag") or (operation == "archive" and not on):
            raise MailError("Harbor can't do that to an email.", "invalid")
        if MODIFY not in self.account.capabilities:
            raise MailError("Harbor isn't allowed to change mail in this Microsoft account. Connect it again in "
                            "Settings and allow sending email.", "scope_missing_modify")
        async with self._reading() as graph:
            where = await self._where(graph, rfc_id, f"{_SHORT},internetMessageId")
            if where is None:
                raise MessageGone
            item, role = where
            path = f"/me/messages/{microsoft.segment(item['id'])}"
            if operation == "archive":
                if role != "inbox":
                    return                      # it already left the Inbox
                if not (await self._named(graph))["archive"]:
                    raise MailError("This account has no Archive folder to move the email to.", "not_found")
                request = ("POST", f"{path}/move", {"destinationId": "archive"})
            elif operation == "read":
                request = ("PATCH", path, {"isRead": on})
            else:
                request = ("PATCH", path, {"flag": {"flagStatus": "flagged" if on else "notFlagged"}})
            try:
                await graph.change(request[0], request[1], body=request[2])
            except MailError as exc:
                if exc.kind == "not_found":
                    raise MessageGone from None
                if str(exc) in (microsoft.UNREACHABLE, _UNREADABLE) or exc.kind == "too_large":
                    raise MailError("Microsoft stopped answering. Check the email before trying again.") from None
                raise

    # sending ----------------------------------------------------------------------------------------

    async def send(self, outgoing: Outgoing, commit: Commit) -> SendResult:
        clock = asyncio.get_running_loop().time
        end = clock() + TOTAL_S
        data = await self._checked(outgoing)
        if isinstance(data, SendResult):
            return data
        draft = key = ""
        try:
            async with asyncio.timeout_at(end - SEND_TIMEOUT_S - LOOK_S):
                made = await self._draft(outgoing, data)
                if isinstance(made, SendResult):
                    return made
                draft, key = made
                # One that outlives the request, so it can't run out on the way.
                token = await microsoft.access_token(self.address, SEND_TIMEOUT_S + 60.0)
        except TimeoutError:
            problem = not_attempted("Microsoft took too long to answer" + NOTHING_SENT, "timeout")
        except MailError as exc:
            problem = self._before(exc)
        except Exception:  # noqa: BLE001 - nothing that sends was asked for yet
            problem = not_attempted("Harbor couldn't prepare this email" + NOTHING_SENT, "failed")
        else:
            problem = None
        if problem is not None:
            if draft:
                await self._discard(draft, key)
            return problem
        result = await self._dispatch(draft, token, commit, end)
        if result.status == "not_attempted":
            # Once the request began, only a connection that was never made proves that this is
            # still Harbor's own unsent draft. After a refusal it stays where the person can see it.
            if result.never_left or not commit.begun:
                await self._discard(draft, key)
            return result
        accepted = result.status == SUCCEEDED
        copy = await self._copy(outgoing, draft, min(end, clock() + (LOOK_AFTER_YES_S if accepted else LOOK_S)))
        if copy is False:
            return unknown("Microsoft sent this email differently from what you approved. Check your Sent mail.")
        return SendResult(SUCCEEDED, provider_id=draft) if accepted or copy else result

    @staticmethod
    def _before(exc: MailError) -> SendResult:
        if str(exc) == microsoft.UNREACHABLE:
            return not_attempted("Microsoft couldn't be reached" + NOTHING_SENT, "unreachable")
        if exc.kind == "too_large":
            return not_attempted("Microsoft says this email is too large" + NOTHING_SENT, "too_large")
        return _refused(str(exc), exc.kind)

    async def _checked(self, outgoing: Outgoing) -> SendResult | bytes:
        """The finished message, or why it may not go. No request is made here."""
        from service.providers.mail import compose
        try:
            now = microsoft.account(self.address)
            if now is None:
                return _refused("That Microsoft account isn't connected.", "not_connected")
            if now.auth_expired:
                return _refused(microsoft.EXPIRED, "signin_expired")
            if SEND not in now.capabilities:
                return _refused(f"Harbor isn't allowed to send from {self.address}. Connect it again in Settings and "
                                "allow sending email.", "scope_missing_send")
            if outgoing.account != self.address:
                return not_attempted("That email belongs to another account" + NOTHING_SENT, "invalid")
            if outgoing.kind == "reply" and not (_id(outgoing.original_id) and _id(outgoing.thread_id)):
                return not_attempted("Harbor couldn't find that conversation" + NOTHING_SENT, "invalid")
            try:
                data = await asyncio.to_thread(compose.wire_bytes, outgoing)
            except compose.ComposeError as exc:
                return not_attempted(str(exc), "too_large" if "larger" in str(exc) else "invalid")
            # Microsoft delivers to whoever the headers name, so they must be the approved people.
            seen = compose.seen_by_server(data)
            if (seen["bcc"] or {*seen["to"], *seen["cc"]} != {r.casefold() for r in outgoing.recipients}
                    or seen["from"] != [outgoing.sender.casefold()]):
                return not_attempted("This email doesn't match what you approved" + NOTHING_SENT, "invalid")
            return data
        except Exception:  # noqa: BLE001 - before any request, whatever failed sent nothing
            return not_attempted("Harbor couldn't prepare this email" + NOTHING_SENT, "failed")

    async def _draft(self, outgoing: Outgoing, data: bytes) -> SendResult | tuple[str, str]:
        """Save the message as a draft and read it back: its id and the version that was checked,
        or why it may not be sent."""
        path = "/me/messages"
        if outgoing.kind == "reply":
            path += f"/{microsoft.segment(outgoing.original_id)}/createReply"
        async with self._reading(TOTAL_S) as graph:
            try:
                made = await graph.change("POST", path, text=base64.b64encode(data))
            except MailError as exc:
                if exc.kind == "not_found" and outgoing.kind == "reply":
                    return not_attempted("That email is no longer in the mailbox" + NOTHING_SENT, "not_found")
                raise
            draft = _id(made.get("id"))
            if not draft:
                raise MailError(_UNREADABLE)
            try:
                held = await graph.get(f"/me/messages/{microsoft.segment(draft)}", {"$select": _SENT_AS})
            except BaseException:
                await self._discard(draft, _line(made.get("changeKey")))
                raise
        if held.get("id") == draft and held.get("isDraft") is True and self._as_approved(outgoing, held):
            return draft, _line(held.get("changeKey"))
        await self._discard(draft, _line(made.get("changeKey")))
        return not_attempted("Microsoft changed this email from what you approved" + NOTHING_SENT, "mismatch")

    async def _dispatch(self, draft: str, token: str, commit: Commit, end: float) -> SendResult:
        """The one request that sends. `succeeded` here means Microsoft answered 202."""
        status = 0
        try:
            async with asyncio.timeout_at(min(end, asyncio.get_running_loop().time() + SEND_TIMEOUT_S)):
                # No retry, no redirect, and a connection of its own: a reused one could drop the
                # request after Microsoft had read it.
                async with httpx.AsyncClient(timeout=httpx.Timeout(SEND_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
                                             follow_redirects=False) as http:
                    if not commit.begin():
                        return not_attempted("Sending was cancelled" + NOTHING_SENT, "cancelled")
                    async with http.stream(
                            "POST", f"{microsoft.GRAPH}/me/messages/{microsoft.segment(draft)}/send", content=b"",
                            headers={"Authorization": f"Bearer {token}", "Content-Length": "0",
                                     "Prefer": 'IdType="ImmutableId"'}) as response:
                        status = response.status_code
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            return not_attempted("Microsoft couldn't be reached" + NOTHING_SENT, "unreachable", never_left=True)
        except Exception:  # noqa: BLE001 - only `commit` knows whether the request began
            if not commit.begun:
                return not_attempted("Harbor couldn't send this email" + NOTHING_SENT, "failed")
            # A status that arrived is the whole answer: it has no body worth reading.
        if status == 202:
            return SendResult(SUCCEEDED)
        if status == 401:
            microsoft.forget_access(self.address)
            return not_attempted("Microsoft didn't accept this sign-in" + NOTHING_SENT + " Try again, or reconnect "
                                 "in Settings.", "signin_expired")
        if status == 429:
            return not_attempted("Microsoft's sending limit was reached" + NOTHING_SENT + " Try again later.",
                                 "provider_rate_limited")
        if status == 413:
            return not_attempted("Microsoft says this email is too large" + NOTHING_SENT, "too_large")
        if status in (400, 403, 404):
            return not_attempted("Microsoft refused this email" + NOTHING_SENT, "refused")
        return unknown()                        # no answer, 408, any 5xx, a redirect, anything unforeseen

    @staticmethod
    def _as_approved(outgoing: Outgoing, held: dict) -> bool:
        """Whether a draft or a sent copy says what was approved. Anything missing is a no."""
        def people(key: str) -> set[str] | None:
            listed = held.get(key)
            found = [_address(one) for one in listed] if isinstance(listed, list) else [""]
            return _wire(set(found)) if all(found) else None
        approved = outgoing.message
        wanted = {key: _wire({a for _n, a in getaddresses([str(v) for v in approved.get_all(name, [])]) if a})
                  for key, name in (("toRecipients", "To"), ("ccRecipients", "Cc"), ("bccRecipients", "Bcc"))}
        sender = _address(held.get("from"))
        return (bool(sender) and _wire({sender}) == _wire({outgoing.sender})
                and all(people(key) == wanted[key] for key in wanted)
                and _words(_line(held.get("subject"))) == _words(str(approved.get("Subject", "")))
                and (outgoing.kind != "reply" or held.get("conversationId") == outgoing.thread_id))

    async def _copy(self, outgoing: Outgoing, draft: str, until: float) -> bool | None:
        """The copy in Sent: True when it is there as approved, False when it is there and differs,
        None when it can't be found in time. Microsoft makes it once the message has gone out."""
        with_folder = f"{_SENT_AS},parentFolderId"
        try:
            async with asyncio.timeout_at(until), self._reading(LOOK_S) as graph:
                sent = await graph.get("/me/mailFolders/sentitems", {"$select": "id"})
                while True:
                    try:
                        held = await graph.get(f"/me/messages/{microsoft.segment(draft)}", {"$select": with_folder})
                        if (held.get("id") == draft and held.get("isDraft") is False
                                and held.get("parentFolderId") == sent.get("id")):
                            return self._as_approved(outgoing, held)
                    except MailError as exc:
                        if exc.kind != "not_found":     # between the two folders it is in neither
                            return None
                    await asyncio.sleep(LOOK_EVERY_S)
        except Exception:  # noqa: BLE001 - not found, so nothing learned
            return None

    async def _discard(self, draft: str, key: str) -> None:
        """Remove Harbor's own draft of a message that is known not to have been sent: only while it
        is still a draft, and the very version Harbor made or checked (`key`). The id stays the
        same when the person edits the draft or sends it themself, and theirs is never deleted."""
        path = f"/me/messages/{microsoft.segment(draft)}"
        try:
            async with asyncio.timeout(DISCARD_S), self._reading(DISCARD_S) as graph:
                held = await graph.get(path, {"$select": "id,isDraft,changeKey"})
                if key and held.get("id") == draft and held.get("isDraft") is True and held.get("changeKey") == key:
                    await graph.change("DELETE", path)
        except Exception:  # noqa: BLE001 - it stays in Drafts, where the person can see it
            pass
