"""An IMAP server for tests: folders in memory, and every way to misbehave the tests need.

It listens on 127.0.0.1 only. It implements what Harbor's mail provider asks for, strictly: a
command it doesn't know, a message number that doesn't exist or a malformed argument is BAD, and
reading a body without PEEK marks it as read in a folder opened for writing, as a real server does.
"""
from __future__ import annotations

import base64
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.message import Message

from tests.fakes.loopback import listen

USER, PASSWORD = "robin@example.test", "invented-app-password"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def utf7(name: str) -> bytes:
    """A folder name in IMAP's modified UTF-7."""
    def run(found) -> str:
        code = base64.b64encode(found.group(0).encode("utf-16-be")).decode().rstrip("=")
        return f"&{code.replace('/', ',')}-"
    return re.sub(r"[^\x20-\x7e]+", run, name.replace("&", "&-")).encode("ascii")


@dataclass
class Mail:
    uid: int
    raw: bytes
    ts: float
    flags: set = field(default_factory=set)


@dataclass
class Folder:
    raw: bytes
    attributes: tuple = ()
    validity: int = 1
    next_uid: int = 1
    mail: list = field(default_factory=list)
    readonly: bool = False

    def add(self, raw: bytes, ts: float | None = None, flags=()) -> int:
        uid, self.next_uid = self.next_uid, self.next_uid + 1
        self.mail.append(Mail(uid, raw, time.time() if ts is None else ts, set(flags)))
        return uid

    def flags_of(self, uid: int) -> set:
        return next(m.flags for m in self.mail if m.uid == uid)


def quoted(text: bytes) -> bytes:
    if re.fullmatch(rb"[\x20-\x7e]*", text):
        return b'"' + text.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
    return b"{%d}\r\n%s" % (len(text), text)


def structure(part: Message, text: bytes) -> bytes:
    """BODYSTRUCTURE of a parsed message."""
    def parameters(header: str) -> bytes:
        pairs = part.get_params(header=header) or []
        shown = []
        for name, value in pairs[1:]:
            if isinstance(value, tuple):
                name, value = name + "*", f"{value[0]}''" + "".join(
                    c if c.isascii() and c.isalnum() else "".join(f"%{b:02X}" for b in c.encode(value[0])) for c in
                    value[2].encode("latin-1", "replace").decode(value[0], "replace"))
            shown += [quoted(name.encode()), quoted(value.encode("utf-8", "surrogateescape"))]
        return b"(" + b" ".join(shown) + b")" if shown else b"NIL"
    disposition = part.get_content_disposition()
    tail = (b"(%s %s)" % (quoted(disposition.encode()), parameters("content-disposition")) if disposition else b"NIL")
    if part.is_multipart() and part.get_content_maintype() == "multipart":
        inner = b"".join(structure(child, _source(child)[1]) for child in part.get_payload())
        return b"(%s %s %s %s NIL NIL)" % (inner, quoted(part.get_content_subtype().encode()),
                                           parameters("content-type"), tail)
    kind, sub = part.get_content_maintype(), part.get_content_subtype()
    content_id = quoted(part["Content-ID"].encode()) if part["Content-ID"] else b"NIL"
    out = b"(%s %s %s %s NIL %s %d" % (quoted(kind.encode()), quoted(sub.encode()), parameters("content-type"),
                                       content_id,
                                       quoted((part["Content-Transfer-Encoding"] or "7bit").encode()), len(text))
    if kind == "message" and sub == "rfc822" and part.is_multipart():
        child = part.get_payload()[0]
        out += b" (NIL NIL NIL NIL NIL NIL NIL NIL NIL NIL) " + structure(child, _source(child)[1]) + b" 1"
    elif kind == "text":
        out += b" %d" % text.count(b"\n")
    return out + b" NIL " + tail + b" NIL NIL)"


def _source(part: Message) -> tuple[bytes, bytes]:
    """(headers, body) of a part, as they stand in the message."""
    data = re.sub(rb"\r\n|\r|\n", b"\r\n", part.as_bytes(policy=policy.compat32))
    head, _gap, body = data.partition(b"\r\n\r\n")
    return head + b"\r\n\r\n", body


class ImapServer:
    """`with ImapServer(cert, key) as server:` then `server.folder("INBOX").add(raw)`.

    To misbehave, set before connecting:
      capabilities       the words it announces (STARTTLS, MOVE, UIDPLUS ... come and go with them)
      fragment=3         answers leave in pieces of that many bytes
      noise=b"* ..."     lines sent before every answer
      drop_on={"UID FETCH": 1}   hangs up on that command, that many times
      drop_after={"UID MOVE": 1} does it, then hangs up without answering
      answers={"LOGIN": b"NO [UNAVAILABLE] x"}  a fixed tagged answer
      raw_answers={"LIST": b"* LIST ..."}       untagged bytes in place of its own
      hold={"UID SEARCH": Event} waits before answering
      greeting, no_charset, peek_only
    """

    def __init__(self, cert: str, key: str, *, implicit: bool = True):
        self.implicit = implicit
        self.capabilities = ["IMAP4rev1", "LITERAL+", "UIDPLUS", "MOVE", "SPECIAL-USE", "AUTH=PLAIN"]
        if not implicit:
            self.capabilities.append("STARTTLS")
        self.greeting = b"* OK ready"
        self.fragment = 0
        self.noise = b""
        self.no_charset = False
        self.after_starttls = b""
        self.drop_on: dict[str, int] = {}
        self.drop_after: dict[str, int] = {}
        self.answers: dict[str, bytes] = {}
        self.raw_answers: dict[str, bytes] = {}
        self.hold: dict[str, threading.Event] = {}
        self.folders: dict[bytes, Folder] = {}
        for name, attributes in (("INBOX", ()), ("Drafts", (rb"\Drafts",)), ("Sent", (rb"\Sent",)),
                                 ("Junk", (rb"\Junk",)), ("Trash", (rb"\Trash",)), ("Archive", (rb"\Archive",))):
            self.make(name, attributes)
        self.commands: list[str] = []       # each command as received; a sign-in without its secrets
        self.sent_bytes = 0
        self.sessions = 0
        self.plain_auth = False
        self._trust = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._trust.load_cert_chain(cert, key)
        self._listener = listen()
        self.port = self._listener.getsockname()[1]
        self._open: set[socket.socket] = set()
        self._closing = False
        self._thread = threading.Thread(target=self._accept, daemon=True)

    def make(self, name: str, attributes=()) -> Folder:
        self.folders[utf7(name)] = made = Folder(utf7(name), tuple(attributes))
        return made

    def folder(self, name: str) -> Folder:
        return self.folders[utf7(name)]

    def count(self, verb: str) -> int:
        return sum(1 for c in self.commands if c.startswith(verb))

    # sockets ------------------------------------------------------------------------------

    def __enter__(self) -> ImapServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._closing = True
        for event in self.hold.values():
            event.set()
        try:
            socket.create_connection(("127.0.0.1", self.port), 1).close()
        except OSError:
            pass
        self._listener.close()
        self.hang_up()
        self._thread.join(5)

    def hang_up(self) -> None:
        for sock in list(self._open):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _accept(self) -> None:
        while not self._closing:
            try:
                sock, _peer = self._listener.accept()
            except OSError:
                return
            if self._closing:
                sock.close()
                return
            self.sessions += 1
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        sock.settimeout(20)
        self._open.add(sock)
        session = _Session(self, sock)
        try:
            if self.implicit:
                session.encrypt()
            session.talk()
        except (OSError, ValueError, EOFError):
            pass
        finally:
            self._open.discard(session.sock)
            self._open.discard(sock)
            session.close()


class _Bad(Exception):
    pass


class _Session:
    def __init__(self, server: ImapServer, sock: socket.socket):
        self.server, self.sock = server, sock
        self.stream = sock.makefile("rb")
        self.signed_in = False
        self.folder: Folder | None = None
        self.writable = False

    def encrypt(self) -> None:
        plain = self.sock
        self.stream.close()
        self.sock = self.server._trust.wrap_socket(plain, server_side=True)
        self.server._open.discard(plain)
        self.server._open.add(self.sock)
        self.stream = self.sock.makefile("rb")

    def close(self) -> None:
        self.stream.close()
        self.sock.close()

    def say(self, data: bytes) -> None:
        data += b"\r\n"
        self.server.sent_bytes += len(data)
        step = self.server.fragment or len(data)
        for at in range(0, len(data), step):
            self.sock.sendall(data[at:at + step])

    def command(self) -> list:
        """One command as words: bytes for atoms and strings, lists for groups."""
        pieces: list = []
        while True:
            line = self.stream.readline()
            if not line.endswith(b"\r\n"):
                raise EOFError
            found = re.search(rb"\{(\d+)(\+?)\}\r\n$", line)
            if not found:
                pieces.append(line[:-2])
                break
            pieces.append(line[:found.start()])
            if not found.group(2):
                self.say(b"+ go on")
            pieces.append(("literal", self.stream.read(int(found.group(1)))))
        top: list = []
        stack = [top]
        for piece in pieces:
            if isinstance(piece, tuple):
                stack[-1].append(piece[1])
                continue
            for word in re.finditer(rb'"((?:[^"\\]|\\.)*)"|(\()|(\))|((?:[^\s()"\[]|\[[^\]]*\])+)', piece):
                if word.group(2):
                    stack[-1].append([])
                    stack.append(stack[-1][-1])
                elif word.group(3):
                    stack.pop()
                else:
                    stack[-1].append(re.sub(rb"\\(.)", rb"\1", word.group(1)) if word.group(1) is not None
                                     else word.group(4))
        return top

    def talk(self) -> None:
        server = self.server
        self.say(server.greeting)
        while True:
            words = self.command()
            if len(words) < 2:
                self.say(b"* BAD what")
                continue
            tag, verb = words[0], words[1].upper().decode()
            rest = words[2:]
            if verb == "UID" and rest:
                verb, rest = f"UID {rest[0].upper().decode()}", rest[1:]
            secret = verb in ("LOGIN", "AUTHENTICATE")
            server.commands.append(verb if secret else " ".join([verb, *(_shown(w) for w in rest)]))
            if verb in server.hold:
                server.hold[verb].wait(20)
            if server.drop_on.get(verb, 0) > 0:
                server.drop_on[verb] -= 1
                return
            if server.noise:
                self.say(server.noise)
            if verb in server.answers:
                self.say(tag + b" " + server.answers[verb])
                continue
            if verb in server.raw_answers:
                self.say(server.raw_answers[verb])
                self.say(tag + b" OK done")
                continue
            try:
                result = self.do(verb, rest, tag)
            except (_Bad, IndexError, AttributeError, TypeError, ValueError):
                result = b"BAD not understood"
            if server.drop_after.get(verb, 0) > 0:
                server.drop_after[verb] -= 1
                return
            if result is not None:
                self.say(tag + b" " + result)
            if verb == "LOGOUT":
                return

    # commands -------------------------------------------------------------------------------

    def do(self, verb: str, rest: list, tag: bytes) -> bytes | None:
        server = self.server
        encrypted = isinstance(self.sock, ssl.SSLSocket)
        if verb == "CAPABILITY":
            words = [w for w in server.capabilities if w != "STARTTLS" or not encrypted]
            self.say(b"* CAPABILITY " + " ".join(words).encode())
            return b"OK done"
        if verb == "NOOP":
            return b"OK done"
        if verb == "LOGOUT":
            self.say(b"* BYE bye")
            return b"OK done"
        if verb == "STARTTLS":
            if encrypted or "STARTTLS" not in server.capabilities:
                return b"BAD no"
            self.sock.sendall(tag + b" OK go ahead\r\n" + server.after_starttls)
            self.encrypt()
            return None
        if verb in ("LOGIN", "AUTHENTICATE"):
            server.plain_auth = server.plain_auth or not encrypted
            if verb == "LOGIN":
                user, password = rest
            else:
                if rest != [b"PLAIN"]:
                    return b"NO not that way"
                self.say(b"+ ")
                _zone, user, password = base64.b64decode(self.stream.readline()).split(b"\0")
            if (user.decode(), password.decode()) != (USER, PASSWORD):
                return b"NO [AUTHENTICATIONFAILED] wrong password " + password
            self.signed_in = True
            return b"OK welcome"
        if not self.signed_in:
            return b"BAD sign in first"
        if verb == "LIST":
            marked_only = isinstance(rest[0], list)
            for folder in server.folders.values():
                marks = [a for a in folder.attributes if "SPECIAL-USE" in server.capabilities]
                if marked_only and not marks:
                    continue
                self.say(b'* LIST (%s) "/" %s' % (b" ".join([rb"\HasNoChildren", *marks]), quoted(folder.raw)))
            return b"OK done"
        if verb == "STATUS":
            folder = server.folders[rest[0]]
            unseen = sum(1 for m in folder.mail if rb"\Seen" not in m.flags)
            self.say(b"* STATUS %s (UNSEEN %d)" % (quoted(folder.raw), unseen))
            return b"OK done"
        if verb in ("SELECT", "EXAMINE"):
            self.folder = None
            folder = server.folders.get(rest[0])
            if folder is None:
                return b"NO [NONEXISTENT] no such folder"
            self.folder, self.writable = folder, verb == "SELECT" and not folder.readonly
            self.say(rb"* FLAGS (\Answered \Flagged \Deleted \Seen \Draft)")
            self.say(b"* %d EXISTS" % len(folder.mail))
            self.say(b"* 0 RECENT")
            self.say(b"* OK [UIDVALIDITY %d] valid" % folder.validity)
            self.say(b"* OK [UIDNEXT %d] next" % folder.next_uid)
            return b"OK [READ-WRITE] open" if self.writable else b"OK [READ-ONLY] open"
        if verb == "APPEND":
            folder = server.folders.get(rest[0])
            if folder is None:
                return b"NO [TRYCREATE] no such folder"
            folder.add(rest[-1], flags=rest[1] if isinstance(rest[1], list) else ())
            return b"OK [APPENDUID %d %d] done" % (folder.validity, folder.next_uid - 1)
        if self.folder is None:
            return b"BAD open a folder first"
        if verb == "UID SEARCH":
            return self.search(rest)
        if verb == "UID FETCH":
            return self.fetch(rest)
        if not self.writable:
            return b"NO [READ-ONLY] not allowed"
        chosen = self.chosen(rest[0], by_uid=True) if rest else []
        if verb == "UID STORE":
            flags, how = set(rest[2]), rest[1].upper()
            for mail in chosen:
                mail.flags = mail.flags | flags if how[:1] == b"+" else mail.flags - flags
            return b"OK done"
        if verb in ("UID MOVE", "UID COPY"):
            if verb == "UID MOVE" and "MOVE" not in server.capabilities:
                return b"BAD no"
            target = server.folders.get(rest[1])
            if target is None:
                return b"NO [TRYCREATE] no such folder"
            for mail in chosen:
                target.add(mail.raw, mail.ts, mail.flags)
                if verb == "UID MOVE":
                    self.folder.mail.remove(mail)
            return b"OK done"
        if verb in ("UID EXPUNGE", "EXPUNGE"):
            if verb == "UID EXPUNGE" and "UIDPLUS" not in server.capabilities:
                return b"BAD no"
            within = chosen if verb == "UID EXPUNGE" else list(self.folder.mail)
            for mail in within:
                if rb"\Deleted" in mail.flags:
                    self.folder.mail.remove(mail)
            return b"OK done"
        return b"BAD unknown command"

    def chosen(self, text: bytes, *, by_uid: bool) -> list[Mail]:
        if not re.fullmatch(rb"(?:\d+|\*)(?::(?:\d+|\*))?(?:,(?:\d+|\*)(?::(?:\d+|\*))?)*", text):
            raise _Bad
        mail = self.folder.mail
        numbers = [m.uid for m in mail] if by_uid else list(range(1, len(mail) + 1))
        top = numbers[-1] if numbers else 0
        out = set()
        for item in text.split(b","):
            ends = [top if end == b"*" else int(end) for end in item.split(b":")]
            low, high = min(ends), max(ends)
            if not by_uid and high > len(mail):
                raise _Bad                      # a message number that doesn't exist
            out.update(n for n in numbers if low <= n <= high)
        return [m for m, n in zip(mail, numbers, strict=True) if n in out]

    def search(self, words: list) -> bytes:
        if words and words[0].upper() == b"CHARSET":
            if self.server.no_charset:
                return b"NO [BADCHARSET (US-ASCII)] no"
            words = words[2:]
        elif any(not w.isascii() for w in words):
            raise _Bad
        at = 0

        def day(text: bytes) -> float:
            found = re.fullmatch(r"(\d{1,2})-(\w{3})-(\d{4})", text.decode())
            return datetime(int(found[3]), MONTHS.index(found[2]) + 1, int(found[1]), tzinfo=UTC).timestamp()

        def holds(text: str, value: bytes) -> bool:
            return value.decode("utf-8").casefold() in text.casefold()

        def key():
            nonlocal at
            word = words[at]
            at += 1
            name = word.upper().decode()
            if re.fullmatch(r"[\d:,*]+", name):
                kept = {m.uid for m in self.chosen(word, by_uid=False)}
                return lambda m: m.uid in kept
            if name == "OR":
                first, second = key(), key()
                return lambda m: first(m) or second(m)
            if name == "ALL":
                return lambda m: True
            if name.startswith("UN"):
                flag = b"\\" + name[2:].lower().encode()
                return lambda m: flag not in {f.lower() for f in m.flags}
            value = words[at]
            at += 1
            if name == "SINCE":
                return lambda m, low=day(value): m.ts >= low
            if name == "BEFORE":
                return lambda m, high=day(value): m.ts < high
            if name in ("FROM", "TO", "CC", "SUBJECT"):
                return lambda m: holds(_header(m.raw, name), value)
            if name == "BODY":
                return lambda m: holds(_body_text(m.raw), value)
            if name == "HEADER":
                wanted = words[at]
                at += 1
                return lambda m: holds(_header(m.raw, value.decode()), wanted)
            raise _Bad
        tests = []
        while at < len(words):
            tests.append(key())
        found = [m.uid for m in self.folder.mail if all(test(m) for test in tests)]
        self.say(b"* SEARCH" + b"".join(b" %d" % uid for uid in found))
        return b"OK done"

    def fetch(self, rest: list) -> bytes:
        items = rest[1] if isinstance(rest[1], list) else [rest[1]]
        for mail in self.chosen(rest[0], by_uid=True):
            number = self.folder.mail.index(mail) + 1
            out = []
            for item in items:
                name = item.upper() if not isinstance(item, list) else b""
                if name == b"UID":
                    out.append(b"UID %d" % mail.uid)
                elif name == b"FLAGS":
                    out.append(b"FLAGS (" + b" ".join(sorted(mail.flags)) + b")")
                elif name == b"INTERNALDATE":
                    moment = datetime.fromtimestamp(mail.ts, UTC)
                    out.append(b'INTERNALDATE "%2d-%s-%d %s +0000"' % (
                        moment.day, MONTHS[moment.month - 1].encode(), moment.year,
                        moment.strftime("%H:%M:%S").encode()))
                elif name == b"RFC822.SIZE":
                    out.append(b"RFC822.SIZE %d" % len(mail.raw))
                elif name == b"BODYSTRUCTURE":
                    whole = message_from_bytes(mail.raw, policy=policy.compat32)
                    out.append(b"BODYSTRUCTURE " + structure(whole, mail.raw.partition(b"\r\n\r\n")[2]))
                elif found := re.fullmatch(rb"BODY(\.PEEK)?\[(.*?)\](?:<0\.(\d+)>)?", name):
                    data = self.section(mail.raw, found.group(2).decode())
                    if data is None:
                        raise _Bad
                    end = b"<0>" if found.group(3) else b""
                    data = data[:int(found.group(3))] if found.group(3) else data
                    out.append(b"BODY[%s]%s {%d}\r\n%s" % (found.group(2), end, len(data), data))
                    if not found.group(1) and self.writable:
                        mail.flags.add(rb"\Seen")
                else:
                    raise _Bad
            self.say(b"* %d FETCH (%s)" % (number, b" ".join(out)))
        return b"OK done"

    def section(self, raw: bytes, name: str) -> bytes | None:
        head, _gap, body = raw.partition(b"\r\n\r\n")
        if name == "":
            return raw
        if name == "HEADER":
            return head + b"\r\n\r\n"
        if name == "TEXT":
            return body
        if name.startswith("HEADER.FIELDS"):
            wanted = set(re.search(r"\((.*)\)", name).group(1).split())
            fields = re.findall(rb"(?m)^[!-9;-~]+:.*?(?:\r\n(?![ \t])|\Z)", head + b"\r\n", re.DOTALL)
            return b"".join(f for f in fields if f.split(b":")[0].upper().decode() in wanted) + b"\r\n"
        mime = name.endswith(".MIME")
        part = message_from_bytes(raw, policy=policy.compat32)
        for index in name.removesuffix(".MIME").split("."):
            if part.is_multipart() and part.get_content_maintype() == "multipart":
                children = part.get_payload()
                if not 0 < int(index) <= len(children):
                    return b""
                part = children[int(index) - 1]
            elif index != "1":
                return b""
        return _source(part)[0 if mime else 1]


def _shown(word) -> str:
    return "(" + " ".join(map(_shown, word)) + ")" if isinstance(word, list) else word.decode("utf-8", "replace")


def _header(raw: bytes, name: str) -> str:
    message = message_from_bytes(raw, policy=policy.default)
    return " ".join(str(v) for v in message.get_all(name, []))


def _body_text(raw: bytes) -> str:
    out = []
    for part in message_from_bytes(raw, policy=policy.compat32).walk():
        if part.get_content_maintype() == "text":
            out.append((part.get_payload(decode=True) or b"").decode("utf-8", "replace"))
    return "\n".join(out)
