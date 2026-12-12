"""One IMAP mailbox (Fastmail, iCloud, Yahoo, a mail bridge on this computer, a person's own server).

`imaplib` gives the tags and the response framing. Everything around it is here, because its own
command methods quote nothing, put server text (and with it, sometimes, mail) in their errors, keep
the last commands, password included, for a debug log, and believe any size a server announces.

How it works: one connection per account, used by one worker thread at a time, in short jobs, so a
long first sync never keeps a search waiting. A job that only reads is run again once on a new
connection when the old one was dropped; a job that has asked the server to change anything never is.

A message's id is its folder, the folder's UIDVALIDITY and its UID: it names the same message for as
long as the server keeps that promise, and is refused (`MessageGone`) the moment it doesn't.
Reading never marks mail as read: folders are opened with EXAMINE and bodies fetched with BODY.PEEK.
New mail is found by asking (IDLE needs a newer Python than Harbor ships).
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import calendar
import imaplib
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email import policy
from email.header import Header
from email.message import Message
from email.parser import BytesHeaderParser
from email.utils import formataddr

from service import gmail_source as G
from service.providers.mail import accounts, parse, publish, tls
from service.providers.mail.base import (MOST_COPIES, PARTS, SEND, SUCCEEDED, Account, AuthError, Commit, MailError, MessageGone,
                                         Outgoing, Provider, SendResult)

CONNECT_TIMEOUT_S = 15.0
IO_TIMEOUT_S = 25.0             # the longest silence in the middle of an answer
JOB_TIMEOUT_S = 60.0            # one job on the connection, however the server drips
IDLE_CHECK_S = 60.0             # older than this, a kept connection is tried before it is trusted
IDLE_CHECK_TIMEOUT_S = 5.0
LOGOUT_TIMEOUT_S = 2.0
APPEND_TIMEOUT_S = 300.0        # a copy can be 25 MB over a slow line
APPEND_WAIT_S = 5.0             # how long a finished send waits for its copy in Sent
SEARCH_BUDGET_S = 6.5           # callers give a search 8 seconds and then take nothing at all
FILE_SEARCH_BUDGET_S = 25.0     # looking for attachments, which somebody asked for and waits on
FOLDERS_FRESH_S = 900.0

_MAX_LINE = 8 * 1024 * 1024
_BASE_BYTES = 4 * 1024 * 1024       # everything but message text one command may answer with
_HEADER_BYTES = 64 * 1024           # of one message's headers
_SMALL = 256 * 1024                 # a message up to this size is fetched whole
_TEXT_BYTES = 1024 * 1024           # of one text part, still encoded
_TEXT_TOTAL = 2 * 1024 * 1024       # of all the text parts of one message
_MAX_FOLDERS = 1000
_VISIT_FOLDERS = 60                 # searched, or looked through for filed mail
_MAX_FOLDER_NAME = 1000
_MAX_TOKENS = 400_000
_MAX_NESTING = 60
_HEADER_BATCH = 100
_SET_LENGTH = 4000                  # characters of one message set (servers may refuse longer lines)
_SEARCH_TERMS = 8
_LOCAL_CHECKS = 40                  # messages read to match words the server can't search for
_FILE_CANDIDATES = 200              # per folder, when only mail with files is wanted

_HEADER_FIELDS = (b"FROM TO CC REPLY-TO DATE SUBJECT MESSAGE-ID IN-REPLY-TO REFERENCES LIST-ID "
                  b"AUTHENTICATION-RESULTS")
_ID = re.compile(r"([0-9A-Za-z_-]{1,1500})\.([1-9][0-9]{0,9})\.([1-9][0-9]{0,9})")
_PART = re.compile(r"[1-9][0-9]{0,3}(?:\.[1-9][0-9]{0,3}){0,20}")
_DATE = re.compile(rb" ?(\d{1,2})-([A-Za-z]{3})-(\d{4}) (\d\d):(\d\d):(\d\d) ([+-])(\d\d)(\d\d)")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_LOST = "The mail server stopped answering. Harbor will try again."
_ODD = "The mail server gave an answer Harbor couldn't read."
_LARGE = "That email is too large to read."
_REFUSED = "The mail server didn't accept this password. Connect the account again."


def ssl_context_for(server: dict, fingerprint: str = ""):
    """(context, check) for a mail server: `check(sock)` must pass after the handshake and before
    anything secret is sent. Tests replace this to trust their own authority."""
    host = str(server.get("host") or "")
    return tls.context(host, fingerprint), lambda sock: tls.check_peer(sock, host, fingerprint)


class _TooBig(Exception):
    """The server is sending more than this command can be worth."""


class _Malformed(ValueError):
    """An answer that isn't IMAP."""


class _NoFolder(MailError):
    def __init__(self):
        super().__init__("That mail folder couldn't be opened.", "not_found")


# --- the protocol, read ---------------------------------------------------------------------

class _Text(bytes):
    """A quoted string or a literal: never a keyword, whatever it says."""


# Exactly the characters the loop below doesn't handle itself: one that neither took would stop it.
_ATOM = re.compile(rb'[^ \t\r\n()"\[]+')
_QUOTED = re.compile(rb'"((?:[^"\\]|\\.)*)"', re.DOTALL)


def _tokens(pieces: list) -> list:
    """One response, given as plain bytes and `_Text` literals, as nested lists. Bounded in
    count and depth, and without recursion: the server chose the nesting."""
    top: list = []
    stack = [top]
    count = 0

    def add(value) -> None:
        nonlocal count
        count += 1
        if count > _MAX_TOKENS:
            raise _Malformed
        stack[-1].append(value)
    for piece in pieces:
        if isinstance(piece, _Text):
            add(piece)
            continue
        at, end = 0, len(piece)
        while at < end:
            c = piece[at]
            if c in b" \t\r\n":
                at += 1
            elif c == 0x28:                                     # (
                if len(stack) > _MAX_NESTING:
                    raise _Malformed
                inner: list = []
                add(inner)
                stack.append(inner)
                at += 1
            elif c == 0x29:                                     # )
                if len(stack) == 1:
                    raise _Malformed
                stack.pop()
                at += 1
            elif c == 0x22:                                     # "
                found = _QUOTED.match(piece, at)
                if not found:
                    raise _Malformed
                add(_Text(re.sub(rb"\\(.)", rb"\1", found.group(1), flags=re.DOTALL)))
                at = found.end()
            else:
                start = at
                while at < end:                                 # BODY[HEADER.FIELDS (FROM TO)]<0> is one atom
                    if piece[at] == 0x5B:
                        close = piece.find(b"]", at)
                        if close < 0:
                            raise _Malformed
                        at = close + 1
                        continue
                    found = _ATOM.match(piece, at)
                    if not found:
                        break
                    at = found.end()
                word = piece[start:at]
                if re.fullmatch(rb"\{\d+\}", word):
                    continue                                    # the literal's size; its bytes come next
                add(word)
    if len(stack) != 1:
        raise _Malformed
    return top


def _responses(items: list) -> list[list]:
    """imaplib's flat list as one token list per response. It stores (text, literal) pairs and
    ends each response with plain bytes. A response that can't be read is left out."""
    out, pieces = [], []
    for item in items:
        if isinstance(item, tuple):
            pieces += [item[0], _Text(item[1])]
            continue
        pieces.append(item or b"")
        try:
            out.append(_tokens(pieces))
        except _Malformed:
            pass
        pieces = []
    return out


def _number(value, top: int = 2 ** 32 - 1) -> int | None:
    return int(value) if isinstance(value, bytes) and re.fullmatch(rb"\d{1,10}", value) and int(value) <= top else None


def _timestamp(value) -> float:
    """INTERNALDATE as seconds, 0.0 when it isn't a date."""
    found = _DATE.fullmatch(value) if isinstance(value, bytes) else None
    if not found:
        return 0.0
    day, month, year, hour, minute, second, sign, zh, zm = found.groups()
    try:
        moment = datetime(int(year), _MONTHS.index(month.decode().title()) + 1, int(day), int(hour), int(minute),
                          min(int(second), 59))
    except ValueError:
        return 0.0
    shift = (int(zh) * 60 + int(zm)) * 60
    return max(0.0, calendar.timegm(moment.timetuple()) - (shift if sign == b"+" else -shift))


def _fetched(items: list) -> dict[int, dict]:
    """FETCH answers by UID: {"FLAGS": set, "INTERNALDATE": float, "SIZE", "BODYSTRUCTURE", "[section]": bytes}."""
    out: dict[int, dict] = {}
    for tokens in _responses(items):
        fields = tokens[1] if len(tokens) == 2 and isinstance(tokens[1], list) else []
        row: dict = {}
        uid = None
        for key, value in zip(fields[::2], fields[1::2], strict=False):
            if not isinstance(key, bytes) or isinstance(key, _Text):
                break
            name = key.upper()
            if name == b"UID":
                uid = _number(value)
            elif name == b"FLAGS" and isinstance(value, list):
                row["FLAGS"] = {f.lower() for f in value if isinstance(f, bytes)}
            elif name == b"INTERNALDATE":
                row["INTERNALDATE"] = _timestamp(value)
            elif name == b"RFC822.SIZE":
                row["SIZE"] = _number(value, 2 ** 40) or 0
            elif name == b"BODYSTRUCTURE" and isinstance(value, list):
                row["BODYSTRUCTURE"] = value
            elif name.startswith(b"BODY[") and isinstance(value, _Text):     # an atom here is NIL
                section = name[5:name.index(b"]")].decode("ascii", "replace")
                row["[HEADER.FIELDS]" if section.startswith("HEADER.FIELDS") else f"[{section}]"] = bytes(value)
        if uid:
            out.setdefault(uid, {}).update(row)
    return out


# --- BODYSTRUCTURE ----------------------------------------------------------------------------

@dataclass
class _Node:
    """One part as BODYSTRUCTURE describes it. `path` numbers it as parse.py does."""
    path: str
    mime: str
    params: list[tuple[str, str]]
    encoding: str
    size: int
    disposition: str
    disposition_params: list[tuple[str, str]]
    content_id: str
    children: list | None = None


def _word(value, default: str = "") -> str:
    """A MIME word, or `default`: only characters that can't end a header line or a parameter."""
    text = value.decode("ascii", "replace").lower() if isinstance(value, bytes) else ""
    return text if re.fullmatch(r"[a-z0-9!#$&^_.+-]{1,100}", text) else default


def _pairs(value) -> list[tuple[str, str]]:
    out = []
    if isinstance(value, list):
        for name, text in zip(value[:80:2], value[1:80:2], strict=False):
            name = name.decode("ascii", "replace").lower() if isinstance(name, bytes) else ""
            if re.fullmatch(r"[a-z0-9!#$&^_.+*-]{1,60}", name) and isinstance(text, bytes):
                out.append((name, re.sub(r"[\x00-\x1f\x7f]+", " ", text.decode("utf-8", "surrogateescape"))[:1000]))
    return out


def _structure(value, path: str = "", depth: int = 0, budget: list[int] | None = None) -> _Node:
    """A BODYSTRUCTURE as nodes. _Malformed when it isn't one."""
    budget = budget if budget is not None else [parse.MAX_PARTS]
    budget[0] -= 1
    if budget[0] < 0 or depth > parse.MAX_DEPTH or not isinstance(value, list) or not value:
        raise _Malformed
    if isinstance(value[0], list):
        parts = [v for v in value[:next((i for i, v in enumerate(value) if not isinstance(v, list)), len(value))]]
        rest = value[len(parts):]
        if not rest:
            raise _Malformed
        children = [_structure(child, f"{path}.{i}" if path else str(i), depth + 1, budget)
                    for i, child in enumerate(parts, 1)]
        return _Node(path, f"multipart/{_word(rest[0], 'mixed')}", _pairs(rest[1]) if len(rest) > 1 else [],
                     "", 0, "", [], "", children)
    if len(value) < 7 or any(isinstance(v, list) for v in (value[0], value[1], value[5], value[6])):
        raise _Malformed
    kind, sub = _word(value[0], "application"), _word(value[1], "octet-stream")
    if kind == "multipart":
        raise _Malformed
    # After the size: text parts have a line count, attached emails an envelope, a structure and a
    # line count; then MD5, disposition. The disposition is found by its own place, not by its look.
    at = 7 + (1 if kind == "text" else 3 if (kind, sub) == ("message", "rfc822") else 0) + 1
    disposition = value[at] if len(value) > at and isinstance(value[at], list) and value[at] else []
    content_id = value[3].decode("ascii", "replace") if isinstance(value[3], _Text) else ""
    return _Node(path, f"{kind}/{sub}", _pairs(value[2]), _word(value[5]), _number(value[6], 2 ** 40) or 0,
                 _word(disposition[0]) if disposition else "", _pairs(disposition[1]) if len(disposition) > 1 else [],
                 re.sub(r"[\x00-\x1f\x7f]+", " ", content_id)[:500])


def _leaves(node: _Node) -> list[_Node]:
    if node.children is None:
        return [node]
    return [leaf for child in node.children for leaf in _leaves(child)]


def _described(node: _Node) -> bytes:
    """The part's headers, rebuilt from its description, for a server that won't send them."""
    def line(name: str, value: str, params) -> str:
        return f"{name}: {value}" + "".join(
            f'; {k}={v}' if k.endswith("*") and re.fullmatch(r"[^\s;\"\\]*", v) else
            '; {}="{}"'.format(k, v.replace("\\", "\\\\").replace('"', '\\"')) for k, v in params) + "\r\n"
    text = line("Content-Type", node.mime, node.params)
    if node.encoding:
        text += f"Content-Transfer-Encoding: {node.encoding}\r\n"
    if node.disposition:
        text += line("Content-Disposition", node.disposition, node.disposition_params)
    if node.content_id:
        text += f"Content-ID: {node.content_id}\r\n"
    return text.encode("utf-8", "surrogateescape") + b"\r\n"


def _part_message(node: _Node, headers: bytes | None) -> Message:
    """The part's headers as a Message with no content. The server's own copy is used only while
    it agrees with the structure on what is a container."""
    described = BytesHeaderParser(policy=policy.compat32).parsebytes(_described(node))
    made = BytesHeaderParser(policy=policy.compat32).parsebytes(headers) if headers else described
    if (made.get_content_maintype() == "multipart") != (node.children is not None):
        del made["Content-Type"]
        made["Content-Type"] = described["Content-Type"]
    made.set_payload("")
    return made


def _decoded_size(node: _Node) -> int:
    # Base64 in lines of 76 characters and a line end: 57 bytes of every 78.
    return node.size * 57 // 78 if node.encoding == "base64" else node.size


def _has_files(node: _Node) -> bool:
    return any(leaf.disposition == "attachment" or leaf.mime.startswith("message/")
               or any(name.split("*")[0] in ("name", "filename") for name, _v in
                      (*leaf.params, *leaf.disposition_params)) for leaf in _leaves(node))


# --- folders ----------------------------------------------------------------------------------

_ROLES = {b"\\all": "all", b"\\archive": "archive", b"\\junk": "junk", b"\\trash": "trash", b"\\drafts": "drafts",
          b"\\sent": "sent", b"\\flagged": "virtual", b"\\important": "virtual"}
# The names servers and mail apps give these folders, for servers that don't mark them.
_NAMES = {
    "sent": "sent|sent items|sent messages|sent mail|sent-mail|gesendet|gesendete objekte|gesendete elemente|"
            "gesendete nachrichten|envoyés|éléments envoyés|messages envoyés|enviados|elementos enviados|"
            "mensajes enviados|itens enviados|mensagens enviadas|posta inviata|inviata|inviati|elementi inviati|"
            "verzonden|verzonden items|verzonden berichten|skickat|skickade objekt|sendt|sendte elementer|sendt post|"
            "lähetetyt|wysłane|elementy wysłane|odeslané|odeslaná pošta|отправленные|отправлено|надіслані|"
            "gönderilmiş öğeler|gönderilenler|送信済み|送信済みアイテム|送信済みメール|已发送|已发送邮件|寄件備份|"
            "보낸 편지함|보낸편지함|elküldött|trimise|απεσταλμένα",
    "drafts": "drafts|draft|entwürfe|brouillons|borradores|rascunhos|bozze|concepten|utkast|kladder|luonnokset|"
              "szkice|wersje robocze|koncepty|черновики|чернетки|taslaklar|下書き|草稿|草稿箱|草稿匣|임시 보관함|임시보관함|"
              "piszkozatok|ciorne|πρόχειρα",
    "trash": "trash|deleted|deleted items|deleted messages|bin|rubbish|papierkorb|gelöschte objekte|gelöschte elemente|"
             "corbeille|éléments supprimés|messages supprimés|papelera|elementos eliminados|lixo|lixeira|"
             "itens excluídos|itens eliminados|cestino|posta eliminata|prullenbak|verwijderde items|papperskorg|"
             "papperskorgen|borttagna objekt|papirkurv|slettede elementer|slettet post|roskakori|poistetut|kosz|"
             "elementy usunięte|koš|odstraněná pošta|корзина|удаленные|удалённые|кошик|çöp kutusu|silinmiş öğeler|"
             "ゴミ箱|削除済みアイテム|已删除|已删除邮件|垃圾桶|刪除的郵件|휴지통|지운 편지함|kuka|törölt elemek|"
             "coș de gunoi|elemente șterse|κάδος απορριμμάτων|διαγραμμένα",
    "junk": "junk|junk e-mail|junk email|junk mail|spam|bulk|bulk mail|spamverdacht|unerwünscht|junk-e-mail|"
            "courrier indésirable|indésirables|pourriel|correo no deseado|no deseado|lixo eletrônico|lixo electrónico|"
            "posta indesiderata|ongewenste e-mail|ongewenst|skräppost|søppelpost|uønsket e-post|uønsket mail|"
            "roskaposti|wiadomości-śmieci|nevyžádaná pošta|нежелательная почта|спам|спам-пошта|önemsiz e-posta|"
            "önemsiz|迷惑メール|垃圾邮件|垃圾郵件|스팸|스팸메일함|정크 메일|levélszemét|ανεπιθύμητα",
    "archive": "archive|archives|archived|archiv|archivo|arquivo|arquivo morto|archivio|archief|arkiv|arkisto|"
               "archiwum|архив|архів|arşiv|アーカイブ|存档|归档|封存|보관함|보관|archívum|arhivă|αρχείο",
}
_ROLE_OF_NAME = {name.casefold(): role for role, names in _NAMES.items() for name in names.split("|")}
_HIDDEN = ("junk", "trash", "drafts")
_LABEL = {"inbox": "INBOX", "sent": "SENT", "junk": "SPAM", "trash": "TRASH", "drafts": "DRAFT"}


def _utf7(raw: bytes) -> str:
    """A folder's name as people see it, from IMAP's modified UTF-7 (or from UTF-8, which some send)."""
    def run(found) -> str:
        if not found.group(1):
            return "&"
        code = found.group(1).replace(",", "/")
        try:
            return base64.b64decode(code + "=" * (-len(code) % 4), validate=True).decode("utf-16-be")
        except (ValueError, binascii.Error):
            return "�"
    name = re.sub(r"&([A-Za-z0-9+,]*)-", run, raw.decode("utf-8", "replace"))
    return "".join(c if c.isprintable() else " " for c in name.encode("utf-8", "replace").decode("utf-8"))


@dataclass(frozen=True)
class _Folder:
    raw: bytes                  # exactly as the server spells it
    name: str                   # for people
    role: str = ""              # inbox | sent | drafts | trash | junk | archive | all | virtual | ""

    @property
    def label(self) -> str:
        return _LABEL.get(self.role, "")


def _folder_list(items: list, marked: list = ()) -> list[_Folder]:
    """The folders that can be opened, with what each is for: what the server says first, then
    its name. `marked` is an extra listing of the marked folders only."""
    rows: dict[bytes, tuple[str, set, str]] = {}
    for tokens in [*_responses(items), *_responses(list(marked))]:
        if len(tokens) < 3 or not isinstance(tokens[0], list) or not isinstance(tokens[2], bytes):
            continue
        flags = {f.lower() for f in tokens[0] if isinstance(f, bytes)}
        raw = bytes(tokens[2])
        if not raw or len(raw) > _MAX_FOLDER_NAME or b"\0" in raw or b"\r" in raw or b"\n" in raw:
            continue
        if raw.upper() == b"INBOX":
            raw = b"INBOX"
        delimiter = _utf7(tokens[1])[:1] if isinstance(tokens[1], _Text) else ""
        if raw in rows:
            rows[raw][1].update(flags)
        elif len(rows) < _MAX_FOLDERS:
            rows[raw] = (_utf7(raw), flags, delimiter)
    taken: dict[str, bytes] = {}
    roles: dict[bytes, str] = {}
    for raw, (_name, flags, _delimiter) in rows.items():
        role = "inbox" if raw == b"INBOX" else next((r for f, r in _ROLES.items() if f in flags), "")
        if role:
            roles[raw] = role
            taken.setdefault(role, raw)
    for raw, (name, _flags, delimiter) in rows.items():
        if raw in roles:
            continue
        parts = name.split(delimiter) if delimiter else [name]
        if len(parts) == 2 and parts[0].casefold() in ("inbox", "[gmail]", "[google mail]"):
            parts = parts[1:]
        role = _ROLE_OF_NAME.get(parts[0].strip().casefold(), "") if len(parts) == 1 else ""
        # A second Spam or Trash is still not mail to read; a second Sent or Archive is a plain folder.
        if role and (role in _HIDDEN or role not in taken):
            roles[raw] = role
            taken.setdefault(role, raw)
    hidden = [(name + delimiter, roles[raw]) for raw, (name, _f, delimiter) in rows.items()
              if roles.get(raw) in _HIDDEN and delimiter]
    out = []
    for raw, (name, flags, delimiter) in rows.items():
        if flags & {b"\\noselect", b"\\nonexistent"}:
            continue
        role = roles.get(raw) or next((r for prefix, r in hidden if name.startswith(prefix)), "")
        shown = name.replace(delimiter, "/") if delimiter else name
        if shown.casefold().startswith("inbox/"):
            shown = shown[6:]
        out.append(_Folder(raw, shown[:200], role))
    if not any(f.role == "inbox" for f in out):
        out.insert(0, _Folder(b"INBOX", "INBOX", "inbox"))
    return out


def _readable(folders: list[_Folder]) -> list[_Folder]:
    """Every folder a search covers: never Spam, Trash or Drafts. The Inbox and Sent first, so a
    message that is also in a folder of all mail is known as what it is."""
    by = {role: [f for f in folders if f.role == role] for role in ("inbox", "sent", "all", "archive", "")}
    if by["all"]:
        return [*by["inbox"], *by["sent"], by["all"][0]]
    return [*by["inbox"], *by["sent"], *by["archive"], *by[""]][:_VISIT_FOLDERS]


# --- ids --------------------------------------------------------------------------------------

def make_id(folder: bytes, validity: int, uid: int) -> str:
    return f"{base64.urlsafe_b64encode(folder).decode('ascii').rstrip('=')}.{validity}.{uid}"


def split_id(message_id) -> tuple[bytes, int, int]:
    found = _ID.fullmatch(str(message_id or ""))
    if found:
        name = found.group(1)
        try:
            folder = base64.b64decode(name + "=" * (-len(name) % 4), altchars=b"-_", validate=True)
        except (ValueError, binascii.Error):
            folder = b""
        validity, uid = int(found.group(2)), int(found.group(3))
        if (folder and not re.search(rb"[\x00\r\n]", folder) and max(validity, uid) < 2 ** 32
                and make_id(folder, validity, uid) == found.group(0)):
            return folder, validity, uid
    raise MailError("That email reference isn't valid.", "invalid")


def _sets(uids) -> list[bytes]:
    """The UIDs as IMAP sets ("3:7,9"), each short enough for one command."""
    runs: list[list[int]] = []
    for uid in sorted(set(uids)):
        if runs and uid == runs[-1][1] + 1:
            runs[-1][1] = uid
        else:
            runs.append([uid, uid])
    out, line = [], ""
    for low, high in runs:
        item = str(low) if low == high else f"{low}:{high}"
        if line and len(line) + len(item) >= _SET_LENGTH:
            out.append(line)
            line = ""
        line = f"{line},{item}" if line else item
    return [text.encode("ascii") for text in ([*out, line] if line else out)]


def _day(ts: float) -> bytes:
    moment = datetime.fromtimestamp(max(0.0, min(ts, 4e9)), UTC)
    return f"{moment.day}-{_MONTHS[moment.month - 1]}-{moment.year}".encode("ascii")


# --- the connection ---------------------------------------------------------------------------

class _Literal(bytes):
    """An argument sent by its length, so no byte of it can be read as protocol."""


def _string(value: bytes) -> bytes:
    """A string argument: quoted when it is plain printable text, else a literal."""
    if b"\0" in value:
        raise ValueError("no NUL in a mail command")
    if re.fullmatch(rb"[\x20-\x7e]{0,900}", value):
        return b'"' + value.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
    return _Literal(value)


class _Connection(imaplib.IMAP4):
    """imaplib's framing over a socket with limits on size and time. Every command goes through
    `run`, which refuses a line break in any argument."""

    def __init__(self, server: dict, fingerprint: str, deadline: float, left: threading.Event):
        self.security = str(server.get("security") or "")
        host, port = str(server.get("host") or ""), server.get("port")
        if (self.security not in ("tls", "starttls") or not host or not isinstance(port, int)
                or not 0 < port < 65536):
            raise MailError("This account's mail server settings are incomplete.", "invalid")
        self._trust, self._check = ssl_context_for(server, fingerprint)
        self._held = bytearray()
        self._allowance = _BASE_BYTES
        self.deadline, self.left = deadline, left
        self.mutated = False            # a command that changes mail was given to the server
        self.selected: tuple | None = None
        self.validity = self.exists = 0
        self.no_charset = False
        self.used = time.monotonic()
        super().__init__(host, port, timeout=CONNECT_TIMEOUT_S)
        try:
            if self.state != "NONAUTH":
                # Signed in before we spoke: no one this account's owner chose to be.
                raise MailError("The mail server answered in a way Harbor doesn't trust.", "certificate")
            if self.security == "starttls":
                self._encrypt()
        except BaseException:
            self.drop()
            raise

    # imaplib's hooks ------------------------------------------------------------------

    def open(self, host="", port=0, timeout=None):
        self.host, self.port = host, port
        self.sock = socket.create_connection((host, port), min(CONNECT_TIMEOUT_S, self._left()))
        try:
            if self.security == "tls":
                self.sock = self._trust.wrap_socket(self.sock, server_hostname=host)
                self._check(self.sock)
        except BaseException:
            self.drop()
            raise

    def shutdown(self):
        self.drop()

    def drop(self) -> None:
        try:
            self.sock.close()
        except (OSError, AttributeError):
            pass

    def _log(self, line):
        pass                            # it would keep the password

    def _left(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0 or (self.left.is_set() and not self.mutated):
            raise TimeoutError
        return left

    def _more(self) -> None:
        # Short waits, so a caller who has left (or a total limit) is noticed under a slow server.
        silent = time.monotonic() + IO_TIMEOUT_S
        while True:
            self.sock.settimeout(max(0.05, min(1.0, self._left(), silent - time.monotonic())))
            try:
                data = self.sock.recv(65536)
                break
            except TimeoutError:
                if time.monotonic() >= silent:
                    raise
        if not data:
            raise ConnectionResetError
        self._held += data

    def _spend(self, size: int) -> None:
        self._allowance -= size
        if self._allowance < 0:
            raise _TooBig

    def read(self, size):
        self._spend(size)               # before a byte of it is read
        while len(self._held) < size:
            self._more()
        data = bytes(self._held[:size])
        del self._held[:size]
        return data

    def readline(self):
        at = 0
        while (end := self._held.find(b"\n", at)) < 0:
            at = len(self._held)
            if at > min(_MAX_LINE, self._allowance):
                raise _TooBig
            self._more()
        self._spend(end + 1)
        line = bytes(self._held[:end + 1])
        del self._held[:end + 1]
        return line

    def send(self, data):
        for at in range(0, len(data), 65536):       # the limit is for each piece, not a long message
            self.sock.settimeout(min(IO_TIMEOUT_S, self._left()))
            self.sock.sendall(data[at:at + 65536])

    def _get_capabilities(self):
        self.run(b"CAPABILITY")
        words = b" ".join(d for d in self.untagged_responses.get("CAPABILITY", []) if isinstance(d, bytes))
        self.capabilities = tuple(words.decode("ascii", "replace").upper().split())

    # commands ---------------------------------------------------------------------------

    def run(self, *words: bytes, allow: int = 0) -> tuple[str, bytes]:
        """One command, and its result: ("OK" | "NO" | "BAD", the server's words). Its untagged
        answers are in `untagged_responses`. `allow` is how much mail the answer may carry."""
        self._allowance = _BASE_BYTES + allow
        self.untagged_responses = {}
        for word in words:
            if not isinstance(word, _Literal) and re.search(rb"[\x00\r\n]", word):
                raise ValueError("a line break in a mail command")
        tag = self._new_tag()
        line = bytearray(tag)
        capabilities = getattr(self, "capabilities", ())
        for word in words:
            line += b" "
            if not isinstance(word, _Literal):
                line += word
                continue
            at_once = "LITERAL+" in capabilities or ("LITERAL-" in capabilities and len(word) <= 4096)
            line += b"{%d%s}\r\n" % (len(word), b"+" if at_once else b"")
            if not at_once:
                self.send(bytes(line))
                line.clear()
                if not self._go_on(tag):
                    return self._result(tag)
            line += word
        self.send(bytes(line) + b"\r\n")
        return self._result(tag)

    def _go_on(self, tag: bytes) -> bool:
        """Wait for "+". False when the command was answered instead."""
        while self._get_response() is not None:
            if self.tagged_commands[tag] is not None:
                return False
            if "BYE" in self.untagged_responses:
                raise ConnectionResetError
        return True

    def _result(self, tag: bytes) -> tuple[str, bytes]:
        while self.tagged_commands[tag] is None:
            if "BYE" in self.untagged_responses:
                raise ConnectionResetError
            self._get_response()
        kind, data = self.tagged_commands.pop(tag)
        self.used = time.monotonic()
        return kind, data[-1] or b""

    def need(self, *words: bytes, allow: int = 0) -> None:
        if self.run(*words, allow=allow)[0] != "OK":
            raise _Malformed

    def answer(self, name: str) -> list:
        return self.untagged_responses.get(name, [])

    def _encrypt(self) -> None:
        if "STARTTLS" not in self.capabilities:
            raise MailError("The mail server doesn't offer an encrypted connection, so Harbor won't sign in to it.",
                            "certificate")
        kind, _words = self.run(b"STARTTLS")
        # Anything already received was sent without encryption, so anyone could have written it.
        if kind != "OK" or self._held:
            raise MailError("The mail server couldn't start an encrypted connection, so Harbor didn't sign in.",
                            "certificate")
        self.sock.settimeout(min(CONNECT_TIMEOUT_S, self._left()))
        self.sock = self._trust.wrap_socket(self.sock, server_hostname=self.host)
        self._check(self.sock)
        self._get_capabilities()

    def sign_in(self, user: str, password: str) -> None:
        if not isinstance(self.sock, ssl.SSLSocket):
            raise MailError("Harbor only signs in over an encrypted connection.", "certificate")
        if re.search(r"[\x00\r\n]", user + password):
            raise AuthError("That password has characters a mail server can't take.", "imap_auth_failed")
        if "AUTH=PLAIN" in self.capabilities:
            self._allowance, self.untagged_responses = _BASE_BYTES, {}
            tag = self._new_tag()
            self.send(tag + b" AUTHENTICATE PLAIN\r\n")
            if self._go_on(tag):
                self.send(base64.b64encode(f"\0{user}\0{password}".encode()) + b"\r\n")
            kind, words = self._result(tag)
        elif "LOGINDISABLED" in self.capabilities:
            raise MailError("The mail server doesn't accept password sign-in.", "imap_auth_failed")
        else:
            kind, words = self.run(b"LOGIN", _string(user.encode()), _string(password.encode()))
        if kind != "OK":
            # RFC 5530: these mean "not now". Some servers say so only in words.
            if kind != "NO" or re.search(rb"(?i)\[(UNAVAILABLE|INUSE|LIMIT|SERVERBUG|CONTACTADMIN)\b|too many|"
                                         rb"temporar|try again later", words):
                raise MailError("The mail server can't sign Harbor in right now. It will try again later.")
            raise AuthError(_REFUSED, "imap_auth_failed")
        self.state = "AUTH"
        self._get_capabilities()

    def folder(self, raw: bytes, *, validity: int = 0, write: bool = False, fresh: bool = False) -> None:
        """Open a folder, read-only unless `write`. `validity` is what an id said: MessageGone when
        the folder has been numbered anew. `fresh` asks again, for the folder's present size."""
        if fresh or self.selected != (raw, write):
            self.selected = None
            kind, words = self.run(b"SELECT" if write else b"EXAMINE", _string(raw))
            if kind != "OK":
                if re.search(rb"(?i)\[(UNAVAILABLE|INUSE|LIMIT|SERVERBUG)\b", words):
                    raise MailError("The mail server is busy. Harbor will try again.")
                raise _NoFolder
            values = [self.answer("UIDVALIDITY"), self.answer("EXISTS")]
            self.validity, self.exists = (_number(v[-1]) or 0 if v else 0 for v in values)
            if not self.validity:
                raise _Malformed
            if write and (self.answer("READ-ONLY") or b"[READ-ONLY]" in words.upper()):
                raise MailError("The mail server only lets Harbor read this folder.", "scope_missing_modify")
            self.selected = (raw, write)
        if validity and validity != self.validity:
            raise MessageGone

    def search(self, *words: bytes) -> list[int] | None:
        """UIDs matching, in order. None when the server refused the search."""
        kind, _words = self.run(b"UID SEARCH", *words)
        if kind != "OK":
            return None
        found = set()
        for line in self.answer("SEARCH"):
            for item in (line.split() if isinstance(line, bytes) else ()):
                if uid := _number(item):
                    found.add(uid)
        return sorted(found)

    def newest(self, count: int, *words: bytes) -> list[int]:
        """The UIDs of the folder's newest `count` messages, or those of them that match."""
        if not self.exists:
            return []
        uids = self.search(f"{max(1, self.exists - count + 1)}:*".encode(), b"UNDELETED", *words)
        if uids is None:
            raise _Malformed
        return uids[-count:]

    def fetch(self, uids, items: bytes, *, each: int = 0) -> dict[int, dict]:
        """`items` of these messages by UID; a message that is gone is missing. `each`: bytes of
        mail one of them may carry."""
        wanted = set(uids)
        out: dict[int, dict] = {}
        for part in _sets(wanted):
            kind, words = self.run(b"UID FETCH", part, b"(UID " + items + b")", allow=each * len(wanted))
            # RFC 5530: some of them were removed meanwhile; the others were still sent.
            if kind != "OK" and not re.search(rb"(?i)\[(EXPUNGEISSUED|NONEXISTENT)\b", words):
                raise _Malformed
            for uid, row in _fetched(self.answer("FETCH")).items():
                if uid in wanted:
                    out.setdefault(uid, {}).update(row)
        return out


def _connect(account: Account, password: str, deadline: float, left: threading.Event) -> _Connection:
    """A signed-in connection. MailError (AuthError when the password was refused)."""
    connection = problem = None
    try:
        connection = _Connection(account.detail.get("imap") or {}, str(account.detail.get("fingerprint") or ""),
                                 deadline, left)
        connection.sign_in(str(account.detail.get("username") or account.address), password)
        return connection
    except MailError as exc:
        problem = exc
    except ssl.SSLCertVerificationError:
        problem = MailError("The mail server's certificate couldn't be verified, so Harbor didn't sign in.",
                            "certificate")
    except Exception:  # noqa: BLE001 - whatever a broken server caused, its words go no further
        problem = MailError("The mail server couldn't be reached.")
    if connection is not None:
        connection.drop()
    # Raised here, outside the handlers, so no imaplib error (they quote the server) travels along.
    raise problem


def _check(account: Account, password: str) -> None:
    connection = _connect(account, password, time.monotonic() + JOB_TIMEOUT_S, threading.Event())
    problem = None
    try:
        connection.folder(b"INBOX")
    except MailError as exc:
        problem = exc
    except Exception:  # noqa: BLE001
        problem = MailError(_LOST)
    connection.drop()
    if problem is not None:
        raise problem


async def check(account: Account, password: str) -> None:
    """Sign in, open the Inbox read-only and leave. For an account that may not be saved yet."""
    await asyncio.to_thread(_check, account, password)


# --- messages, inside a job --------------------------------------------------------------------

def _labels(folder: _Folder, flags) -> list[str]:
    return [*([folder.label] if folder.label else []), *([] if b"\\seen" in flags else ["UNREAD"])]


def _headers_of(row: dict) -> bytes:
    return row.get("[HEADER.FIELDS]") or row.get("[HEADER]") or b""


def _whole(c: _Connection, uid: int, limit: int) -> bytes:
    row = c.fetch([uid], b"BODY.PEEK[]", each=limit).get(uid)
    if row is None or "[]" not in row:
        raise MessageGone
    return row["[]"]


def _read_structure(c: _Connection, uid: int) -> tuple[_Node | None, dict]:
    row = c.fetch([uid], b"BODYSTRUCTURE BODY.PEEK[HEADER]<0.%d>" % _SMALL, each=_SMALL).get(uid)
    if row is None:
        raise MessageGone
    try:
        return _structure(row.get("BODYSTRUCTURE")), row
    except _Malformed:
        return None, row


def _light(c: _Connection, uid: int, *, id: str, ts: float, labels: list[str]) -> dict:
    """A large message without its files: headers and text parts only, in the shape parse.py makes,
    with the same part paths."""
    root, row = _read_structure(c, uid)
    if root is None:
        # The server's description makes no sense: the start of the message holds its text.
        start = c.fetch([uid], b"BODY.PEEK[]<0.%d>" % _SMALL, each=_SMALL).get(uid, {}).get("[]", b"")
        return parse.gmail_shape(start, id=id, ts=ts, labels=labels)
    nodes: list[_Node] = []

    def gather(node: _Node) -> None:
        nodes.append(node)
        for child in node.children or ():
            gather(child)
    gather(root)
    inner = [n for n in nodes if n.path]
    heads: dict[str, bytes] = {}
    for start in range(0, len(inner), 50):
        items = b" ".join(b"BODY.PEEK[%s.MIME]<0.16384>" % n.path.encode() for n in inner[start:start + 50])
        heads.update(c.fetch([uid], items, each=50 * 16384).get(uid, {}))
    made = {n.path: _part_message(n, heads.get(f"[{n.path}.MIME]") if n.path else row.get("[HEADER]")) for n in nodes}
    for node in nodes:
        if node.children is not None:
            made[node.path].set_payload([made[child.path] for child in node.children])
    # Only text that is the message itself is fetched.
    room = _TEXT_TOTAL
    for node in nodes:
        if node.children is not None or room <= 0 or not parse._is_body(made[node.path]):
            continue
        section = node.path or "TEXT"
        size = min(room, _TEXT_BYTES)
        row = c.fetch([uid], f"BODY.PEEK[{section}]<0.{size}>".encode(), each=size).get(uid, {})
        body = row.get(f"[{section}]", b"")
        room -= len(body)
        made[node.path].set_payload(body.decode("ascii", "surrogateescape"))
    shape = parse._shape(made[""], "", 0, [parse.MAX_PARTS], [0])
    sizes = {node.path or "1": _decoded_size(node) for node in nodes if node.children is None}

    def measure(part: dict) -> None:
        if path := part["body"].get("attachmentId"):
            part["body"]["size"] = sizes.get(path, 0)
        for child in part.get("parts") or ():
            measure(child)
    measure(shape)
    return {"id": id, "threadId": "", "internalDate": str(int(max(0.0, ts) * 1000)), "labelIds": labels,
            "payload": shape}


def _message(c: _Connection, folder: _Folder, uid: int, row: dict | None = None) -> dict:
    """One full message (Gmail shape). The folder is open; `row` is what is known of it already."""
    if row is None or not {"FLAGS", "INTERNALDATE", "SIZE"} <= set(row):
        row = c.fetch([uid], b"FLAGS INTERNALDATE RFC822.SIZE").get(uid)
        if row is None:
            raise MessageGone
    known = {"id": make_id(folder.raw, c.validity, uid), "ts": row.get("INTERNALDATE", 0.0),
             "labels": _labels(folder, row.get("FLAGS", ()))}
    if row.get("SIZE", 0) > _SMALL:
        return _light(c, uid, **known)
    return parse.gmail_shape(_whole(c, uid, 2 * _SMALL), **known)


def _locate(c: _Connection, folder: _Folder, rfc_id: str, *, write: bool = False) -> list[int]:
    """The messages in this folder with exactly this Message-ID, oldest first. SEARCH HEADER matches
    part of a value, so each one's own header is read."""
    c.folder(folder.raw, write=write, fresh=True)
    if not c.exists:
        return []
    uids = c.search(b"UNDELETED", b"UNDRAFT", b"HEADER MESSAGE-ID", _string(rfc_id.encode("ascii")))
    if uids is None:
        raise _Malformed
    uids = uids[-20:]
    rows = c.fetch(uids, b"BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]<0.8192>", each=8192) if uids else {}
    wanted = G._mid_key(rfc_id)
    return [uid for uid in uids if uid in rows and G._mid_key(G.parse_metadata(
        parse.headers_shape(_headers_of(rows[uid]), id="x", ts=0))["message_id"]) == wanted]


def _bare_rfc_id(value) -> str:
    bare = str(value or "").strip().strip("<>").strip()
    return bare if re.fullmatch(r"[\x21-\x7e]{1,900}", bare) else ""


def _line_message(line: str) -> dict:
    """A cached history line as the message it came from, as far as a history line needs it."""
    _h2, ts, read, _a, _b, name, address, rfc_id, subject, message_id = line.split("\x01")

    def encoded(text: str) -> str:
        return text if text.isascii() and "=?" not in text else Header(text, "utf-8", maxlinelen=10 ** 6).encode()
    sender = (f"{encoded(name)} <{address}>" if not name.isascii() or "=?" in name else formataddr((name, address)))
    headers = {"From": sender if name else address, "Subject": encoded(subject), "Message-ID": rfc_id}
    return {"id": message_id, "threadId": "", "internalDate": str(int(ts) * 1000),
            "labelIds": ["INBOX", *(["UNREAD"] if read == "U" else [])],
            "payload": {"headers": [{"name": k, "value": v} for k, v in headers.items()]}}


def _search_words(term) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in str(term or "")).split())[:80]


def _criteria(terms: list[str]) -> list[bytes]:
    """Each term in From, To, Cc, the subject or the text."""
    out: list[bytes] = []
    for term in terms:
        value = _string(term.encode())
        for field in (b"OR FROM", b"OR TO", b"OR CC", b"OR SUBJECT", b"BODY"):
            out += [field, value]
    return out


def _holds(message: dict, terms: list[str]) -> bool:
    meta = G.parse_metadata(message)
    text = "\n".join([meta["name"], meta["address"], meta["to"], meta["cc"], meta["subject"],
                      G.extract_body(message.get("payload") or {})]).casefold()
    return all(term.casefold() in text for term in terms)


# --- the provider -------------------------------------------------------------------------------

class ImapProvider(Provider):
    kind = "imap"

    def __init__(self, account: Account):
        super().__init__(account)
        self._lock = threading.Lock()           # whoever holds it has the connection
        self._connection: _Connection | None = None
        self._folders: tuple[float, list[_Folder]] = (0.0, [])
        self._refused = account.auth_expired
        self._meta: dict[str, dict] = G._Bounded(G.META_CACHE_MAX)      # id -> headers, no labels
        self._records: dict[str, str] = {}      # id -> body record, for what the last listing held
        self._appending: set[asyncio.Task] = set()

    # running jobs ---------------------------------------------------------------------------

    async def _run(self, job, *, seconds: float = 0):
        """`job(connection)` in a worker thread. A caller who leaves stops a job that hasn't
        changed anything."""
        left = threading.Event()
        try:
            return await asyncio.to_thread(self._work, job, seconds or JOB_TIMEOUT_S, left)
        except asyncio.CancelledError:
            left.set()
            raise

    def _work(self, job, seconds: float, left: threading.Event):
        deadline = time.monotonic() + seconds
        while not self._lock.acquire(timeout=0.25):
            if left.is_set() or time.monotonic() > deadline:
                raise MailError("Harbor is still busy with this mailbox. Try again in a moment.")
        try:
            for again in (False, True):
                problem = None
                connection = self._ready(deadline, left)
                try:
                    return job(connection)
                except MailError as exc:
                    if connection.mutated:
                        self._drop()
                    problem, final = exc, True
                except _TooBig:
                    self._drop()
                    problem, final = MailError(_LARGE, "too_large"), True
                except Exception as exc:  # noqa: BLE001 - dropped, or an answer that isn't IMAP
                    # A dropped connection is worth one more try; silence and nonsense are not.
                    self._drop()
                    dropped = isinstance(exc, (ConnectionError, ssl.SSLEOFError, ssl.SSLZeroReturnError))
                    final = again or not dropped or connection.mutated
                    odd = isinstance(exc, (ValueError, imaplib.IMAP4.error, LookupError, TypeError))
                    problem = MailError(_ODD if odd else _LOST)
                if final:
                    raise problem
            raise AssertionError("unreachable")
        finally:
            self._lock.release()

    def _ready(self, deadline: float, left: threading.Event) -> _Connection:
        held = self._connection
        if held is not None:
            held.mutated, held.left = False, left
            if time.monotonic() - held.used > IDLE_CHECK_S:
                held.deadline = min(deadline, time.monotonic() + IDLE_CHECK_TIMEOUT_S)
                try:
                    held.need(b"NOOP")
                except Exception:  # noqa: BLE001 - it went away while nobody was using it
                    self._drop()
                    held = None
        if held is None:
            if self._refused:
                raise AuthError(_REFUSED, "imap_auth_failed")
            generation = accounts.generation(self.address)
            try:
                held = _connect(self.account, accounts.secret(self.address, "imap"), deadline, left)
            except AuthError:
                # Asked again with the same password, a server may lock the account.
                self._refused = True
                accounts.mark_expired(self.address, generation)
                raise
            self._connection = held
        held.deadline, held.left = deadline, left
        return held

    def _drop(self) -> None:
        held, self._connection = self._connection, None
        if held is not None:
            held.drop()

    async def close(self) -> None:
        def leave() -> None:
            # Not waited for: whoever is using the connection finds it closed.
            mine = self._lock.acquire(timeout=0.5)
            held, self._connection = self._connection, None
            if held is not None:
                if mine:
                    held.deadline, held.left = time.monotonic() + LOGOUT_TIMEOUT_S, threading.Event()
                    try:
                        held.send(b"Z LOGOUT\r\n")
                    except OSError:
                        pass
                held.drop()
            if mine:
                self._lock.release()
        await asyncio.to_thread(leave)

    async def check(self) -> None:
        generation = accounts.generation(self.address)

        def sign_in() -> str:
            password = accounts.secret(self.address, "imap")
            try:
                _check(self.account, password)
            except AuthError:
                self._refused = True
                accounts.mark_expired(self.address, generation)
                raise
            return password
        password = await asyncio.to_thread(sign_in)
        self._refused = False
        if SEND in self.account.capabilities:
            from service.providers.mail import smtp
            await smtp.check(self.account, password)

    # folders ----------------------------------------------------------------------------------

    def _list(self, c: _Connection, fresh_s: float = FOLDERS_FRESH_S) -> list[_Folder]:
        at, known = self._folders
        if known and time.monotonic() - at < fresh_s:
            return known
        c.need(b"LIST", b'""', b'"*"')
        items, marked = c.answer("LIST"), []
        if "SPECIAL-USE" in c.capabilities and not any(
                flag in _ROLES for tokens in _responses(items) if tokens and isinstance(tokens[0], list)
                for flag in (f.lower() for f in tokens[0] if isinstance(f, bytes))):
            # Some servers mark them only when asked for the marked ones.
            if c.run(b"LIST (SPECIAL-USE)", b'""', b'"*"')[0] == "OK":
                marked = c.answer("LIST")
        folders = _folder_list(items, marked)
        self._folders = (time.monotonic(), folders)
        return folders

    def _role(self, c: _Connection, role: str) -> _Folder | None:
        return next((f for f in self._list(c) if f.role == role), None)

    def _by_name(self, c: _Connection, raw: bytes) -> _Folder:
        return next((f for f in self._list(c) if f.raw == raw), _Folder(raw, _utf7(raw)))

    # headers, cached -----------------------------------------------------------------------------

    def _forget_old(self, raw: bytes, validity: int) -> None:
        """Drop what was kept under this folder's earlier numbering."""
        mine = make_id(raw, validity, 1)[:-1]
        folder = mine.split(".", 1)[0] + "."
        for store in (self._meta, self._records):
            for key in [k for k in store if k.startswith(folder) and not k.startswith(mine)]:
                del store[key]
        # The same messages come back under new ids: not two messages sharing one Message-ID.
        for key, held in list(publish._auth.items()):
            if (held and key[0] == self.address.casefold() and held["provider_id"].startswith(folder)
                    and not held["provider_id"].startswith(mine)):
                del publish._auth[key]

    async def _headers(self, folder: _Folder, validity: int, uids: list[int]) -> int:
        """Fetch into `_meta` the headers not there yet. Returns how many couldn't be read; a
        message that is gone is simply missing."""
        G._touch(self._meta, [make_id(folder.raw, validity, uid) for uid in uids])
        missing = [uid for uid in reversed(uids) if make_id(folder.raw, validity, uid) not in self._meta]

        def job(batch):
            def fetch(c: _Connection) -> dict[int, dict]:
                c.folder(folder.raw, validity=validity)
                items = b"INTERNALDATE BODY.PEEK[HEADER.FIELDS (%s)]<0.%d>" % (_HEADER_FIELDS, _HEADER_BYTES)
                return c.fetch(batch, items, each=_HEADER_BYTES)
            return fetch
        failed, queue = 0, [missing[i:i + _HEADER_BATCH] for i in range(0, len(missing), _HEADER_BATCH)]
        while queue:
            batch = queue.pop(0)
            try:
                rows = await self._run(job(batch))
            except (AuthError, MessageGone):
                raise
            except MailError as exc:
                # One message the server chokes on must not hide the rest of its batch.
                if exc.kind != "too_large" and str(exc) != _ODD:
                    raise
                if len(batch) == 1:
                    failed += 1
                    if failed > 10:
                        raise
                else:
                    middle = len(batch) // 2
                    queue[:0] = [batch[:middle], batch[middle:]]
                continue
            for uid, row in rows.items():
                if "[HEADER.FIELDS]" not in row:
                    failed += 1
                    continue
                key = make_id(folder.raw, validity, uid)
                self._meta[key] = parse.headers_shape(_headers_of(row), id=key, ts=row.get("INTERNALDATE", 0.0))
        return failed

    def _rows(self, folder: _Folder, validity: int, uids, unread: set[int]) -> list[dict]:
        """The cached messages with their labels as they are now, newest first."""
        out = []
        for uid in uids:
            held = self._meta.get(make_id(folder.raw, validity, uid))
            if held is not None:
                out.append((float(held["internalDate"]), uid,
                            {**held, "labelIds": _labels(folder, () if uid in unread else (b"\\seen",))}))
        return [row for _ts, _uid, row in sorted(out, key=lambda item: item[:2], reverse=True)]

    # syncing ----------------------------------------------------------------------------------------

    async def sync(self, part: str) -> None:
        if part not in PARTS:
            raise ValueError(f"not a mail part: {part!r}")
        generation = accounts.generation(self.address)

        def current() -> bool:
            return accounts.generation(self.address) == generation and publish.current(self.address)
        work = {"headers": self._sync_headers, "raw": self._sync_raw, "history": self._sync_history,
                "sent": self._sync_sent}[part]
        for again in (False, True):
            try:
                return await work(current)
            except MessageGone:
                # The Inbox was numbered anew in the middle of the pass: start over, once.
                if again:
                    raise MailError(_LOST) from None

    async def _sync_headers(self, current) -> None:
        def listing(c: _Connection):
            folder = self._by_name(c, b"INBOX")
            c.folder(folder.raw, fresh=True)
            uids = c.newest(G.HEADERS_LIMIT)
            # One range: the newest messages follow each other, and a range is a short command.
            rows = c.fetch(range(uids[0], uids[-1] + 1), b"FLAGS") if uids and uids[-1] - uids[0] < 10 ** 5 else (
                c.fetch(uids, b"FLAGS") if uids else {})
            unread = {uid for uid, row in rows.items() if b"\\seen" not in row.get("FLAGS", ())}
            return folder, c.validity, uids, c.exists, unread
        inbox, validity, uids, exists, unread = await self._run(listing)
        self._forget_old(inbox.raw, validity)
        skipped = await self._headers(inbox, validity, uids)
        if not current():
            return
        await publish.headers(self.address, self._rows(inbox, validity, uids, unread), skipped=skipped,
                              capped=len(uids) >= G.HEADERS_LIMIT or exists > G.HEADERS_LIMIT)
        for extra in (self._sync_folders, self._sync_junk):
            try:
                await extra(current)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - mail outside the Inbox is an addition: the Inbox sync stands
                pass

    async def _unread_of_the_week(self, folder: _Folder, limit: int) -> tuple[int, dict[int, float]]:
        """(UIDVALIDITY, {uid: ts}) of a folder's unread mail of the last week, the newest `limit`."""
        since = time.time() - G.FOLDER_DAYS * 86400

        def job(c: _Connection):
            # STATUS is one answer and opens nothing; most folders have nothing unread.
            kind, _words = c.run(b"STATUS", _string(folder.raw), b"(UNSEEN)")
            if kind == "OK" and any(re.search(rb"\(UNSEEN 0\)", item, re.IGNORECASE)
                                    for item in c.answer("STATUS") if isinstance(item, bytes)):
                return 0, {}
            c.folder(folder.raw, fresh=True)
            if not c.exists:
                return c.validity, {}
            uids = (c.search(b"UNSEEN UNDELETED UNDRAFT SINCE", _day(since - 86400)) or [])[-limit:]
            rows = c.fetch(uids, b"INTERNALDATE") if uids else {}
            return c.validity, {uid: row["INTERNALDATE"] for uid, row in rows.items()
                                if row.get("INTERNALDATE", 0) >= since}
        return await self._run(job)

    async def _sync_folders(self, current) -> None:
        """Unread mail of the last week that a rule filed in one of the person's own folders."""
        folders = [f for f in await self._run(self._list) if not f.role][:_VISIT_FOLDERS]
        found: list[tuple[float, _Folder, int, int]] = []
        for folder in folders:
            try:
                validity, uids = await self._unread_of_the_week(folder, G.FOLDER_LIST_LIMIT)
            except _NoFolder:
                continue
            if validity:
                self._forget_old(folder.raw, validity)
            found += [(ts, folder, validity, uid) for uid, ts in uids.items()]
        found.sort(key=lambda item: (item[0], item[3]), reverse=True)
        kept = found[:G.FOLDER_LIMIT]
        for folder in {item[1] for item in kept}:
            for validity in {item[2] for item in kept if item[1] == folder}:
                await self._headers(folder, validity, sorted(i[3] for i in kept if i[1] == folder and i[2] == validity))
        rows = [(row, folder.name) for _ts, folder, validity, uid in kept
                for row in self._rows(folder, validity, [uid], {uid})]
        if current():
            await publish.folders(self.address, rows, more=len(found) - len(kept))

    async def _sync_junk(self, current) -> None:
        junk = await self._run(lambda c: self._role(c, "junk"))
        rows: list[dict] = []
        if junk is not None:
            validity, uids = await self._unread_of_the_week(junk, G.JUNK_LIMIT)
            if uids:
                self._forget_old(junk.raw, validity)
                await self._headers(junk, validity, sorted(uids))
                rows = self._rows(junk, validity, uids, set(uids))
        if current():
            await publish.junk(self.address, rows)

    async def _sync_sent(self, current) -> None:
        sent, validity, uids = await self._run(lambda c: self._recent(c, "sent", G.SENT_DAYS, G.SENT_LIMIT))
        rows: list[dict] = []
        if sent is not None:
            self._forget_old(sent.raw, validity)
            await self._headers(sent, validity, uids)
            rows = self._rows(sent, validity, uids, set())
        if current():
            publish.sent(self.address, rows)

    def _recent(self, c: _Connection, role: str, days: int, limit: int) -> tuple[_Folder | None, int, list[int]]:
        folder = self._role(c, role)
        if folder is None:
            return None, 0, []
        c.folder(folder.raw, fresh=True)
        return folder, c.validity, c.newest(limit, b"SINCE", _day(time.time() - days * 86400))

    async def _sync_raw(self, current) -> None:
        cloud = G._cloud()
        newest = G.CLOUD_RAW_LIMIT if cloud else G.RAW_LIMIT
        week = G.CLOUD_WEEK_RAW_LIMIT if cloud else G.WEEK_RAW_LIMIT
        days = G.CLOUD_WEEK_RAW_DAYS if cloud else G.WEEK_RAW_DAYS

        def listing(c: _Connection):
            folder, validity, recent = self._recent(c, "inbox", days, week)
            uids = sorted({*c.newest(newest), *recent})
            return folder, validity, c.fetch(uids, b"FLAGS INTERNALDATE RFC822.SIZE") if uids else {}
        inbox, validity, rows = await self._run(listing)
        self._forget_old(inbox.raw, validity)
        order = sorted(rows, key=lambda uid: (rows[uid].get("INTERNALDATE", 0.0), uid), reverse=True)
        key = {uid: make_id(inbox.raw, validity, uid) for uid in order}
        missing = [uid for uid in order if key[uid] not in self._records]
        batch = missing[:G.CLOUD_RAW_FETCHES_PER_PASS] if cloud else missing
        gone = failures = 0
        for uid in batch:
            def one(c: _Connection, uid=uid) -> dict:
                c.folder(inbox.raw, validity=validity)
                try:
                    return _message(c, inbox, uid, rows[uid])
                except MessageGone:
                    return {}
            try:
                message = await self._run(one)
            except (AuthError, MessageGone):
                raise
            except MailError as exc:
                if exc.kind != "too_large" and str(exc) != _ODD:
                    raise
                failures += 1                   # this one message's own trouble
                if failures > 10:
                    raise
                continue
            if not current():
                return
            if not message:
                gone += 1
                continue
            # Kept the moment it lands: a pass that is cut short loses nothing.
            self._records[key[uid]] = publish.record(self.address, message)
        if not current():
            return
        records = {key[uid]: publish.with_read_state(self._records[key[uid]],
                                                     b"\\seen" not in rows[uid].get("FLAGS", ()))
                   for uid in order if key[uid] in self._records}
        self._records = records
        before = publish.last.get(self.address, {}).get("raw")
        await publish.raw(self.address, list(records.values()))
        if len(batch) < len(missing) and current():
            self._unfinished("raw", before)

    def _unfinished(self, part: str, before: float | None) -> None:
        """What was published is real but not all of it: the next pass goes on at once."""
        mine = publish.last.setdefault(self.address, {})
        if before is None:
            mine.pop(part, None)
        else:
            mine[part] = before

    async def _sync_history(self, current) -> None:
        cloud = G._cloud()
        limit = G.CLOUD_HISTORY_LIMIT if cloud else G.HISTORY_LIMIT
        days = G.CLOUD_HISTORY_DAYS if cloud else G.HISTORY_DAYS

        def listing(c: _Connection):
            folder, validity, uids = self._recent(c, "inbox", days, limit)
            return folder, validity, uids, c.newest(limit, b"UNSEEN")
        inbox, validity, uids, unseen = await self._run(listing)
        self._forget_old(inbox.raw, validity)
        unread, key = set(unseen), {uid: make_id(inbox.raw, validity, uid) for uid in uids}
        prior = G._cached_history_lines(self.address)
        missing = [uid for uid in uids if key[uid] not in self._meta and key[uid] not in prior]
        wanted = missing[-G.CLOUD_HISTORY_FETCHES_PER_PASS:] if cloud else missing
        skipped = await self._headers(inbox, validity, wanted)
        if not current():
            return
        rows = self._rows(inbox, validity, uids, unread)
        for uid in uids:
            if key[uid] not in self._meta and key[uid] in prior:
                # After a restart: a header never changes under its id.
                labels = _labels(inbox, () if uid in unread else (b"\\seen",))
                rows.append({**_line_message(prior[key[uid]]), "labelIds": labels})
        rows.sort(key=lambda row: float(row["internalDate"]), reverse=True)
        partial = len(wanted) < len(missing)
        before = publish.last.get(self.address, {}).get("history")
        await publish.history(self.address, rows, skipped=skipped,
                              capped=partial or len(uids) >= limit)
        if partial and current():
            self._unfinished("history", before)

    async def index(self, days: int, limit: int) -> tuple[list[dict], bool]:
        days, limit = max(1, min(int(days), 36500)), max(1, min(int(limit), G.CLOUD_HISTORY_LIMIT))
        since, capped, rows = time.time() - days * 86400, False, []
        for role in ("inbox", "sent"):
            def listing(c: _Connection, role=role):
                folder, validity, uids = self._recent(c, role, days, limit)
                unseen = c.newest(limit, b"UNSEEN") if folder is not None else []
                return folder, validity, uids, set(unseen)
            folder, validity, uids, unread = await self._run(listing)
            if folder is None:
                continue
            self._forget_old(folder.raw, validity)
            await self._headers(folder, validity, uids)
            rows += self._rows(folder, validity, uids, unread)
            capped = capped or len(uids) >= limit
        rows = sorted((r for r in rows if float(r["internalDate"]) / 1000 >= since),
                      key=lambda row: float(row["internalDate"]), reverse=True)
        return rows[:limit], capped or len(rows) > limit

    async def sent(self, days: int, limit: int) -> list[dict]:
        days = max(1, min(int(days), 36500))
        since = time.time() - days * 86400

        def listing(c: _Connection):
            folder = self._role(c, "sent")
            if folder is None:
                raise MailError("Harbor can't tell which folder holds your sent mail.", "no_sent_mailbox")
            c.folder(folder.raw, fresh=True)
            # The whole folder by date: old mail moved in later comes after the newest there.
            uids = c.search(b"UNDELETED SINCE", _day(since - 86400)) if c.exists else []
            if uids is None:
                raise _Malformed
            return folder, c.validity, uids
        folder, validity, uids = await self._run(listing)
        self._forget_old(folder.raw, validity)
        if len(uids) > limit or await self._headers(folder, validity, uids):
            raise MailError("Some of your sent mail couldn't be read.", "sent_incomplete")
        return [row for row in self._rows(folder, validity, uids, set()) if float(row["internalDate"]) / 1000 >= since]

    # finding and fetching ---------------------------------------------------------------------------

    async def search(self, terms: list[str], *, start: float | None = None, end: float | None = None,
                     limit: int = 10, attachments_only: bool = False) -> list[dict]:
        """As the interface says. Labels name INBOX and SENT; a caller that wants no sent-only mail
        drops those. What isn't reached within SEARCH_BUDGET_S is left out: an answer with the
        Inbox and the newest mail is worth more than none."""
        words = [w for w in map(_search_words, terms or []) if w][:_SEARCH_TERMS]
        if not words and not attachments_only:
            return []
        limit = max(1, min(int(limit), 50))
        low = float(start) if start and 0 < start < 4e9 else 0.0
        high = float(end) if end and 0 < end < 4e9 else float("inf")
        plain = [w for w in words if w.isascii()]
        # SINCE and BEFORE know only days, in the server's own time zone: a day wider, then exact.
        dates = [*([b"SINCE", _day(low - 86400)] if low else []),
                 *([b"BEFORE", _day(high + 2 * 86400)] if high < 4e9 else [])]
        each = _FILE_CANDIDATES if attachments_only else max(limit, 50)

        def look(folder: _Folder):
            def job(c: _Connection):
                c.folder(folder.raw, fresh=True)
                if not c.exists:
                    return []
                exact, uids = True, None
                if len(plain) == len(words) or not c.no_charset:
                    charset = [b"CHARSET UTF-8"] if len(plain) < len(words) else []
                    uids = c.search(*charset, b"UNDELETED UNDRAFT", *dates, *_criteria(words))
                    if uids is None and charset:
                        c.no_charset = True
                if uids is None:
                    # It can't search for those letters: they are looked for here, in the newest few.
                    exact = len(plain) == len(words)
                    uids = c.search(b"UNDELETED UNDRAFT", *dates, *_criteria(plain))
                if uids is None:
                    raise _NoFolder
                items = b"FLAGS INTERNALDATE RFC822.SIZE" + (b" BODYSTRUCTURE" if attachments_only else b"")
                rows = c.fetch(uids[-each:], items, each=20_000) if uids else {}
                return [(row["INTERNALDATE"], uid, c.validity, row, exact) for uid, row in rows.items()
                        if low <= row.get("INTERNALDATE", 0.0) < high and (not attachments_only or files(row))]
            return job

        def files(row: dict) -> bool:
            try:
                return _has_files(_structure(row.pop("BODYSTRUCTURE", None)))
            except _Malformed:
                return False
        begun = time.monotonic()
        budget = FILE_SEARCH_BUDGET_S if attachments_only else SEARCH_BUDGET_S
        found = []
        for rank, folder in enumerate(_readable(await self._run(self._list))):
            left = begun + budget * 0.7 - time.monotonic()      # the rest is for reading what is found
            if left <= 0:
                break
            try:
                found += [(-ts, rank, -uid, folder, validity, row, exact)
                          for ts, uid, validity, row, exact in await self._run(look(folder), seconds=left)]
            except (_NoFolder, MessageGone):
                continue
            except MailError:
                if not found or time.monotonic() < begun + budget * 0.7:
                    raise
                break
        found.sort(key=lambda item: item[:3])
        out: list[dict] = []
        seen: set[tuple[str, str]] = set()
        checks = reads = 0
        for _ts, _rank, uid, folder, validity, row, exact in found:
            if len(out) >= limit or reads >= limit + _LOCAL_CHECKS or (reads and time.monotonic() > begun + budget):
                break
            if not exact:
                checks += 1
                if checks > _LOCAL_CHECKS:
                    continue
            reads += 1

            def one(c: _Connection, folder=folder, validity=validity, uid=-uid, row=row) -> dict:
                c.folder(folder.raw, validity=validity)
                return _message(c, folder, uid, row)
            try:
                message = await self._run(one)
            except MessageGone:
                continue
            except MailError as exc:
                if exc.kind == "too_large" or str(exc) == _ODD:
                    continue
                raise
            # The same message in two folders (all mail, a copy): the Inbox's or Sent's is kept.
            rfc_id = G._mid_key(G._header(message["payload"], "Message-ID"))
            if rfc_id and (rfc_id, message["internalDate"]) in seen:
                continue
            seen.add((rfc_id, message["internalDate"]))
            if exact or _holds(message, words):
                out.append(message)
        return out

    async def _where(self, rfc_id: str) -> tuple[_Folder, int, list[int]] | None:
        """(folder, UIDVALIDITY, uids) of the first folder holding this Message-ID, or None."""
        bare = _bare_rfc_id(rfc_id)
        if not bare:
            return None
        folders = _readable(await self._run(self._list))
        for folder in sorted(folders, key=lambda f: {"inbox": 0, "sent": 2}.get(f.role, 1)):
            def job(c: _Connection, folder=folder):
                return _locate(c, folder, bare), c.validity
            try:
                uids, validity = await self._run(job)
            except _NoFolder:
                continue
            if uids:
                return folder, validity, uids
        return None

    async def find(self, rfc_id: str) -> dict | None:
        where = await self._where(rfc_id)
        if where is None:
            return None
        folder, validity, uids = where

        def job(c: _Connection) -> dict:
            c.folder(folder.raw, validity=validity)
            return _message(c, folder, uids[-1])
        try:
            return await self._run(job)
        except MessageGone:
            return None

    async def copies(self, rfc_id: str) -> list[str]:
        bare, found = _bare_rfc_id(rfc_id), []
        folders = _readable(await self._run(self._list)) if bare else []
        for folder in sorted(folders, key=lambda f: {"inbox": 0, "sent": 2}.get(f.role, 1)):
            def job(c: _Connection, folder=folder) -> list[str]:
                return [make_id(folder.raw, c.validity, uid) for uid in _locate(c, folder, bare)]
            try:
                found += await self._run(job)
            except _NoFolder:
                continue
            if len(found) > MOST_COPIES:
                break
        return found[:MOST_COPIES + 1]

    async def raw(self, message_id: str, limit: int) -> bytes:
        raw, validity, uid = split_id(message_id)

        def job(c: _Connection) -> bytes:
            c.folder(raw, validity=validity)
            row = c.fetch([uid], b"RFC822.SIZE").get(uid)
            if row is None:
                raise MessageGone
            if row.get("SIZE", 0) > limit:
                raise MailError(_LARGE, "too_large")
            data = _whole(c, uid, limit + 1)
            if len(data) > limit:
                raise MailError(_LARGE, "too_large")
            return data
        return await self._run(job)

    async def attachment(self, message_id: str, attachment_id: str, limit: int) -> bytes:
        raw, validity, uid = split_id(message_id)
        path = str(attachment_id or "")
        if not _PART.fullmatch(path):
            raise MailError("That attachment reference isn't valid.", "invalid")
        too_large = MailError("That attachment is too large to read.", "too_large")
        encoded = limit * 78 // 57 + 4096       # base64's own size for `limit` bytes

        def job(c: _Connection) -> bytes:
            c.folder(raw, validity=validity)
            size = (c.fetch([uid], b"RFC822.SIZE").get(uid) or {}).get("SIZE")
            if size is None:
                raise MessageGone
            root, row = _read_structure(c, uid) if size > _SMALL else (None, {})
            if root is None:
                # Small, or described in a way that can't be followed: read as it was listed.
                if size > encoded + _SMALL:
                    raise too_large
                data = parse.part_bytes(_whole(c, uid, encoded + 2 * _SMALL), path)
            else:
                node = next((leaf for leaf in _leaves(root) if (leaf.path or "1") == path), None)
                if node is None:
                    raise MailError("That attachment is no longer in the email.", "not_found")
                if node.size > encoded:
                    raise too_large
                section = node.path or "TEXT"
                items = f"BODY.PEEK[{section}]" + (f" BODY.PEEK[{node.path}.MIME]<0.16384>" if node.path else "")
                got = c.fetch([uid], items.encode(), each=encoded + 16384).get(uid, {})
                if f"[{section}]" not in got:
                    raise MessageGone
                head = got.get(f"[{node.path}.MIME]") if node.path else row.get("[HEADER]")
                # One part as a message of its own, so it is decoded exactly as a whole message's is.
                part = _part_message(node, head)
                lines = b"".join(f"{n}: {v}\r\n".encode("utf-8", "surrogateescape") for n, v in part.raw_items()
                                 if n.lower().startswith("content-"))
                data = parse.part_bytes(lines + b"\r\n" + got[f"[{section}]"], "1")
            if data is None:
                raise MailError("That attachment is no longer in the email.", "not_found")
            if len(data) > limit:
                raise too_large
            return data
        return await self._run(job, seconds=2 * JOB_TIMEOUT_S)

    # writing ----------------------------------------------------------------------------------------

    async def triage(self, rfc_id: str, operation: str, on: bool) -> None:
        if operation not in ("archive", "read", "flag") or (operation == "archive" and not on):
            raise MailError("Harbor can't do that to an email.", "invalid")
        where = await self._where(rfc_id)
        if where is None:
            raise MessageGone
        folder, validity, _uids = where
        if operation == "archive" and folder.role != "inbox":
            return                              # it already left the Inbox
        flag = {"read": b"(\\Seen)", "flag": b"(\\Flagged)"}.get(operation, b"")

        def change(c: _Connection) -> None:
            target = None
            if operation == "archive":
                target = self._role(c, "archive") or self._role(c, "all")
                if target is None:
                    raise MailError("This account has no Archive folder to move the email to.", "not_found")
            uids = _locate(c, folder, _bare_rfc_id(rfc_id), write=True)
            if not uids or c.validity != validity:
                raise MessageGone
            these = _sets(uids)[0]
            # From here nothing is tried twice: a second MOVE or COPY could act on something else.
            c.mutated = True
            if target is None:
                done = c.run(b"UID STORE", these, b"+FLAGS.SILENT" if on else b"-FLAGS.SILENT", flag)[0]
                if done != "OK":
                    raise MailError("The mail server refused to change that email.", "refused")
            elif "MOVE" in c.capabilities:
                if c.run(b"UID MOVE", these, _string(target.raw))[0] != "OK":
                    raise MailError("The mail server refused to archive that email.", "refused")
            else:
                if c.run(b"UID COPY", these, _string(target.raw))[0] != "OK":
                    raise MailError("The mail server refused to archive that email.", "refused")
                if c.run(b"UID STORE", these, b"+FLAGS.SILENT", b"(\\Deleted)")[0] != "OK":
                    raise MailError("Harbor copied the email to Archive but couldn't take it out of the Inbox.",
                                    "refused")
                # A plain EXPUNGE would also remove whatever else is marked. Without UIDPLUS the
                # marked message waits for the person's own mail app; Harbor already leaves it out.
                if "UIDPLUS" in c.capabilities:
                    c.run(b"UID EXPUNGE", these)
        try:
            await self._run(change)
        except _NoFolder:
            raise MessageGone from None
        except MailError as exc:
            if str(exc) in (_LOST, _ODD):
                raise MailError("The mail server stopped answering. Check the email before trying again.") from None
            raise

    async def send(self, outgoing: Outgoing, commit: Commit) -> SendResult:
        from service.providers.mail import smtp
        from service.providers.mail.base import not_attempted
        try:
            password = await asyncio.to_thread(accounts.secret, self.address, "imap")
        except MailError as exc:
            return not_attempted(f"{str(exc).rstrip('.')}. Nothing was sent.", exc.kind)
        result = await smtp.send(self.account, password, outgoing, commit)
        del password
        if result.status == SUCCEEDED and self.account.detail.get("sent_copy") == "append":
            task = asyncio.ensure_future(self._file_sent(outgoing))
            self._appending.add(task)
            task.add_done_callback(self._appending.discard)
            # The message is sent: a slow mailbox only delays its copy, never the answer.
            await asyncio.wait({task}, timeout=APPEND_WAIT_S)
        return result

    async def _file_sent(self, outgoing: Outgoing) -> None:
        """Put a copy in Sent, for a server that doesn't keep one itself. Never raises."""
        def append(c: _Connection) -> None:
            sent = self._role(c, "sent")
            if sent is None:
                raise _NoFolder
            data = _Literal(wire_bytes(outgoing))
            # Some providers file what they send themselves, whatever was known when the account was
            # added. A look that fails counts as "maybe there": one copy too few beats two.
            if _locate(c, sent, _bare_rfc_id(outgoing.message["Message-ID"])):
                return
            c.mutated = True                    # given twice, it would be there twice
            if c.run(b"APPEND", _string(sent.raw), b"(\\Seen)", data)[0] != "OK":
                raise _NoFolder
        try:
            from service.providers.mail.compose import wire_bytes
            await self._run(append, seconds=APPEND_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            print("[imap] a sent email was delivered, but its copy couldn't be saved in Sent", flush=True)
