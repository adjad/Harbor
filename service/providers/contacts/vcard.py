"""vCard 2.1, 3.0 and 4.0, read and written without a library.

Reading is bounded and forgiving: it unfolds lines, reads grouped properties (`item1.TEL`),
quoted-printable and charset parameters, escaped text, the TYPE forms of each version, `tel:` and
`mailto:` values, BDAY with and without a year, and related names (RELATED, X-ABRELATEDNAMES with
its X-ABLabel). A card that is too big, too deep or too long is cut down or skipped, never
followed: nothing here reads more than a fixed number of bytes, lines, properties or cards. Text
that ends up in a `Person` has its control characters replaced by spaces, so a name can never
carry a second line.

Writing is deliberately small. `new_card` makes a 3.0 card. `add_property` edits a card someone
else wrote by inserting one property before END:VCARD and touching nothing else: every other
byte, unknown lines and their folding included, comes back exactly as it was.
"""
from __future__ import annotations

import datetime
import quopri
import re
from urllib.parse import unquote

from service.providers.contacts.base import ContactsError, Person, clean_address, clean_text

MAX_BYTES = 16 * 1024 * 1024        # one parse call
MAX_CARDS = 20000
MAX_CARD_BYTES = 256 * 1024         # one stored or imported card
MAX_LINES = 400_000                 # physical lines read from one file
MAX_LINE = 64 * 1024                # one unfolded property
MAX_PROPS = 400                     # properties read from one card
MAX_LIST = 30                       # phones, addresses, names kept per person

_EOL = re.compile(r"\r\n|\n|\r")
_NAME = re.compile(r"[A-Z0-9-]{1,40}")
_ENCODINGS = {"QUOTED-PRINTABLE": "QUOTED-PRINTABLE", "BASE64": "B", "B": "B", "8BIT": "8BIT", "7BIT": "7BIT"}
_BDAY = re.compile(r"(?:\d{4}-?|--)?(\d{2})-?(\d{2})")
_BINARY = (b"PHOTO", b"LOGO", b"SOUND", b"KEY")
_END = re.compile(rb"(?im)^END:VCARD[ \t]*(?:\r\n|\n|\r|$)")
_VERSION = re.compile(rb"(?im)^VERSION:[ \t]*([0-9.]+)")


# --- reading ------------------------------------------------------------------------------

def _decode(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _unfold(text: str):
    """Logical lines: folded continuations joined, quoted-printable soft breaks joined. A line
    longer than MAX_LINE comes out as None (kept as a place, so BEGIN and END still pair)."""
    parts: list[str] = []
    size = 0
    over = False
    soft = False
    count = 0
    for physical in _EOL.split(text):
        count += 1
        if count > MAX_LINES:
            break
        if parts and (soft or physical[:1] in (" ", "\t")):
            piece = physical if soft else physical[1:]
            soft = False
        else:
            if parts:
                yield None if over else "".join(parts)
            parts, size, over = [], 0, False
            piece = physical
        if not over:
            size += len(piece)
            if size > MAX_LINE:
                over, parts = True, [""]
            else:
                parts.append(piece)
        if not over and piece.endswith("=") and parts:
            joined = "".join(parts)
            head = joined.split(":", 1)[0].lower()
            if "quoted-printable" in head:
                parts = [joined[:-1]]
                soft = True
    if parts:
        yield None if over else "".join(parts)


def _split_outside_quotes(text: str, sep: str) -> list[str]:
    out, cur, quoted = [], [], False
    for c in text:
        if c == '"':
            quoted = not quoted
            cur.append(c)
        elif c == sep and not quoted:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
    out.append("".join(cur))
    return out


def _parse_line(line: str):
    """(group, NAME, {PARAM: [values]}, value) or None."""
    quoted = False
    cut = -1
    for index, c in enumerate(line):
        if c == '"':
            quoted = not quoted
        elif c == ":" and not quoted:
            cut = index
            break
        if index > 2000:
            return None                      # a property name or its parameters this long is not one
    if cut < 1:
        return None
    pieces = _split_outside_quotes(line[:cut], ";")
    group, _, name = pieces[0].strip().upper().rpartition(".")
    if not _NAME.fullmatch(name):
        return None
    params: dict[str, list[str]] = {}
    for piece in pieces[1:]:
        key, eq, raw = piece.partition("=")
        if not eq:                           # 2.1: a bare word is an encoding or a type
            word = key.strip().upper()
            if word in _ENCODINGS:
                params.setdefault("ENCODING", []).append(_ENCODINGS[word])
            elif word:
                params.setdefault("TYPE", []).append(word)
            continue
        values = [v.strip().strip('"') for v in _split_outside_quotes(raw, ",")]
        params.setdefault(key.strip().upper(), []).extend(v for v in values if v)
    return group, name, params, line[cut + 1:]


def _decode_value(raw: str, params: dict) -> str | None:
    """The property's text, with its transfer encoding and charset undone. None for binary."""
    encodings = {e.upper() for e in params.get("ENCODING", [])}
    if "B" in encodings:
        return None
    if "QUOTED-PRINTABLE" not in encodings:
        return raw
    data = quopri.decodestring(raw.encode("utf-8", "replace"))
    charset = (params.get("CHARSET") or ["utf-8"])[0]
    for name in (charset, "utf-8", "latin-1"):
        try:
            return data.decode(name)
        except (LookupError, UnicodeError, ValueError):
            continue
    return None


def _unescape(text: str) -> str:
    def one(match: re.Match) -> str:
        char = match.group(1)
        return "\n" if char in "nN" else char if char in ",;\\:" else match.group(0)
    return re.sub(r"\\(.)", one, text, flags=re.S)


def _components(value: str, sep: str) -> list[str]:
    """Split on a separator that is not escaped; each piece is returned still escaped."""
    out, cur, i = [], [], 0
    while i < len(value):
        c = value[i]
        if c == "\\" and i + 1 < len(value):
            cur.append(value[i:i + 2])
            i += 2
            continue
        if c == sep:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def _birthday(value: str) -> str:
    match = _BDAY.fullmatch(value.strip().split("T")[0].strip())
    if not match:
        return ""
    month, day = int(match.group(1)), int(match.group(2))
    try:
        datetime.date(2000, month, day)      # a leap year, so 02-29 is kept
    except ValueError:
        return ""
    return f"{month:02d}-{day:02d}"


def _label(raw: str) -> str:
    """Apple's `_$!<Mother>!$_` and plain labels, as a title: 'Mother'."""
    text = clean_text(raw, 40)
    text = re.sub(r"^_\$!<(.*)>!\$_$", r"\1", text)
    return text.replace("_", " ").strip().title() if text.islower() else text


def _text(value: str, params: dict, limit: int = 200) -> str:
    decoded = _decode_value(value, params)
    return clean_text(_unescape(decoded), limit) if decoded is not None else ""


def _person(props: list[tuple], source: str) -> Person | None:
    names: dict[str, tuple] = {}
    person = Person(uid="", source=source, name="")
    fn = ""
    labels: dict[str, str] = {}
    related: list[tuple[str, str, str]] = []     # (group, type label, value)
    for group, name, params, raw in props:
        if name in ("KIND", "X-ADDRESSBOOKSERVER-KIND"):
            if raw.strip().lower() in ("group", "location"):
                return None
        elif name == "UID":
            person.uid = clean_text(_unescape(raw), 200)
        elif name == "N" and "N" not in names:
            decoded = _decode_value(raw, params)
            if decoded is not None:
                parts = [clean_text(_unescape(p), 100) for p in _components(decoded, ";")] + [""] * 5
                names["N"] = (parts[0], parts[1], parts[2])
        elif name == "FN" and not fn:
            fn = _text(raw, params)
        elif name == "NICKNAME":
            decoded = _decode_value(raw, params)
            for piece in _components(decoded or "", ","):
                nick = clean_text(_unescape(piece), 100)
                if nick and len(person.nicknames) < MAX_LIST:
                    person.nicknames.append(nick)
        elif name == "ORG" and not person.organization:
            decoded = _decode_value(raw, params)
            person.organization = clean_text(_unescape(_components(decoded or "", ";")[0]), 120)
        elif name == "TEL" and len(person.phones) < MAX_LIST:
            value = (_decode_value(raw, params) or "").strip()
            if value[:4].lower() == "tel:":
                value = unquote(value[4:].split(";", 1)[0])
            value = clean_text(_unescape(value), 64)
            if any(c.isdigit() for c in value) and value not in person.phones:
                person.phones.append(value)
        elif name == "EMAIL" and len(person.emails) < MAX_LIST:
            value = (_decode_value(raw, params) or "").strip()
            if value[:7].lower() == "mailto:":
                value = unquote(value[7:].split("?", 1)[0])
            value = clean_address(_unescape(value))
            if value and value.lower() not in {e.lower() for e in person.emails}:
                person.emails.append(value)
        elif name == "BDAY" and not person.birthday:
            person.birthday = _birthday(_decode_value(raw, params) or "")
        elif name == "X-ABLABEL":
            labels[group] = _label(_decode_value(raw, params) or "")
        elif name in ("RELATED", "X-ABRELATEDNAMES", "X-SPOUSE") and len(related) < MAX_LIST:
            kind = ", ".join(t for t in params.get("TYPE", []) if t.lower() != "contact") or (
                "Spouse" if name == "X-SPOUSE" else "")
            related.append((group, kind, _text(raw, params, 120)))
    if "N" in names:
        person.family, person.given, person.middle = names["N"]
    full = " ".join(p for p in (person.given, person.family) if p)
    person.name = full or fn or (person.nicknames[0] if person.nicknames else "") or person.organization
    for group, kind, who in related:
        if not who or who[:4].lower() in ("urn:", "http", "mail"):
            continue                             # a link, not a name
        label = _label(kind) if kind else labels.get(group, "")
        person.relations.append(f"{label}: {who}" if label else who)
    return person if person.name or person.phones or person.emails else None


def parse(data: bytes, *, source: str = "", writable: bool = False) -> list[Person]:
    """Every card in `data`. Cards without any name, number or address are left out. `uid` is
    the card's own UID line ('' when it has none); the caller gives it a proper id."""
    if len(data) > MAX_BYTES:
        data = data[:MAX_BYTES]
    people: list[Person] = []
    props: list[tuple] | None = None
    cards = 0
    for line in _unfold(_decode(data)):
        if line is None:
            continue
        upper = line.strip().upper()
        if upper == "BEGIN:VCARD":
            props = []
        elif upper == "END:VCARD":
            if props is not None:
                cards += 1
                person = _person(props, source)
                if person is not None:
                    person.writable = writable
                    people.append(person)
            props = None
            if cards >= MAX_CARDS:
                break
        elif props is not None and len(props) < MAX_PROPS:
            parsed = _parse_line(line)
            if parsed is not None:
                props.append(parsed)
    return people


def split_cards(data: bytes) -> tuple[list[bytes], int]:
    """(each card's own bytes, from its BEGIN line to its END line, and how many were too big
    to keep). Bytes outside a card are dropped; the cards themselves are not changed."""
    cards: list[bytes] = []
    skipped = 0
    start = -1
    size = 0
    offset = 0
    for line in data.splitlines(keepends=True)[:MAX_LINES]:
        stripped = line.strip().upper()
        if stripped == b"BEGIN:VCARD":
            start = offset
        elif stripped == b"END:VCARD" and start >= 0:
            card = data[start:offset + len(line)]
            if not card.endswith((b"\n", b"\r")):
                card += b"\r\n"
            if len(card) > MAX_CARD_BYTES:
                card = strip_binary(card)
            if len(card) > MAX_CARD_BYTES:
                skipped += 1
            else:
                cards.append(card)
            start = -1
            if len(cards) + skipped >= MAX_CARDS:
                break
        offset += len(line)
    return cards, skipped


def strip_binary(card: bytes) -> bytes:
    """The card without its photo, logo, sound and key properties (and their folded lines)."""
    out: list[bytes] = []
    dropping = False
    for line in card.splitlines(keepends=True):
        if line[:1] in (b" ", b"\t"):
            if not dropping:
                out.append(line)
            continue
        name = line.split(b":", 1)[0].split(b";", 1)[0].rpartition(b".")[2].strip().upper()
        dropping = name in _BINARY
        if not dropping:
            out.append(line)
    return b"".join(out)


# --- writing ------------------------------------------------------------------------------

def escape(value: str) -> str:
    """Text for a 3.0 or 4.0 value: control characters become spaces, then \\ ; , are escaped."""
    text = clean_text(value, 500)
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")


def fold(line: str, eol: str = "\r\n") -> str:
    """The line cut into pieces of at most 75 bytes, each later one starting with a space."""
    data = line.encode("utf-8")
    if len(data) <= 75:
        return line
    pieces, limit = [], 75
    while data:
        cut = min(limit, len(data))
        while cut < len(data) and cut > 0 and (data[cut] & 0xC0) == 0x80:
            cut -= 1                             # never inside a character
        pieces.append(data[:cut].decode("utf-8"))
        data, limit = data[cut:], 74
    return (eol + " ").join(pieces)


def new_card(uid: str, given: str, family: str = "", *, phone: str = "", email: str = "") -> bytes:
    """A version 3.0 card, CRLF line ends."""
    full = " ".join(p for p in (clean_text(given, 100), clean_text(family, 100)) if p)
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Harbor//Contacts//EN",
             f"UID:{escape(uid)}", f"N:{escape(family)};{escape(given)};;;", f"FN:{escape(full)}"]
    if phone:
        lines.append(f"TEL;TYPE=VOICE:{escape(phone)}")
    if email:
        lines.append(f"EMAIL;TYPE=INTERNET:{escape(email)}")
    lines.append("END:VCARD")
    return ("\r\n".join(fold(line) for line in lines) + "\r\n").encode("utf-8")


def version_of(card: bytes) -> str:
    match = _VERSION.search(card)
    return match.group(1).decode("ascii") if match else "3.0"


def add_property(card: bytes, name: str, value: str) -> bytes:
    """`card` with one TEL or EMAIL line inserted before END:VCARD, in the card's own line-end
    style and version's form. Every other byte is returned exactly as it was."""
    name = name.upper()
    if name not in ("TEL", "EMAIL"):
        raise ContactsError("Harbor can't add that to a contact.", "unsupported")
    ends = list(_END.finditer(card))
    if not ends:
        raise ContactsError("That contact card is damaged, so Harbor left it alone.", "invalid")
    at = ends[-1].start()
    eol = "\r\n" if card[max(0, at - 2):at] == b"\r\n" else "\n" if card[max(0, at - 1):at] == b"\n" else "\r\n"
    text = clean_text(value, 254)
    if not text:
        raise ContactsError("There is nothing to add.", "invalid")
    kind = "VOICE" if name == "TEL" else "INTERNET"
    head = name if version_of(card).startswith("2") else f"{name};TYPE={kind}"
    line = fold(f"{head}:{escape(text)}", eol)
    return card[:at] + (line + eol).encode("utf-8") + card[at:]
