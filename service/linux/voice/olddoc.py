"""The words of an old Word file (.doc, Word 97 to 2003), read here with no other program.

LibreOffice can't start without a local socket, which the readers' sandbox forbids, and the
layout is simple: Microsoft's MS-CFB (a small file system in one file) around MS-DOC, where a
table says which bytes hold the text. Only the text is read: no macro, picture or object is
opened. Runs in the document child, on files from strangers.

Not known here: text deleted with tracked changes is still in the file and is read too, and a
table's empty cell looks like the end of its row.
"""
from __future__ import annotations

import re
import struct

from service import document_extract as extract

MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
TOO_OLD = "Harbor can't read Word files this old. Save it as .docx and try again."
_END = 0xFFFFFFFA               # sector numbers from here up mean "no more"
_WORD97 = 0xC1
_CLX = 33                       # the text table's place in the list of tables


def text(data: bytes) -> str:
    """Paragraphs on their own lines, table cells separated by tabs. ValueError with a sentence."""
    try:
        return _words(_Files(data))
    except (struct.error, IndexError, KeyError, OverflowError, UnicodeDecodeError):
        raise ValueError(extract.DAMAGED) from None


def _u32s(data: bytes) -> tuple[int, ...]:
    return struct.unpack(f"<{len(data) // 4}I", data[:len(data) // 4 * 4])


class _Files:
    """The named streams of a compound file. Whatever its tables claim, no table and no
    stream is read as longer than the file itself: a sector can name itself as the next one."""

    def __init__(self, data: bytes) -> None:
        if data[:8] != MAGIC:
            raise ValueError(extract.DAMAGED)
        self._data = data
        shift, small_shift = struct.unpack_from("<HH", data, 0x1E)
        if shift not in (9, 12) or small_shift != 6:
            raise ValueError(extract.DAMAGED)
        self._size, self._small = 1 << shift, 1 << small_shift
        directory, self._cutoff, small_fat, _count, more = struct.unpack_from("<I4xIIII", data, 0x30)
        self._sectors = len(data) // self._size + 1
        each = self._size // 4                      # sector numbers in one sector
        needed = self._sectors // each + 2          # table sectors that a file this long can use
        where = dict.fromkeys(n for n in struct.unpack_from("<109I", data, 0x4C) if n < _END)
        seen: set[int] = set()
        while more < _END and more not in seen and len(where) < needed:
            seen.add(more)
            here = _u32s(self._sector(more))
            where.update(dict.fromkeys(n for n in here[:-1] if n < _END))
            more = here[-1]
        self._fat = [n for sector in list(where)[:needed] for n in _u32s(self._sector(sector))]
        self._small_fat = _u32s(self._chain(small_fat)[:4 * (len(data) // self._small + each)])
        self._entries: dict[str, tuple[int, int]] = {}
        listing = self._chain(directory)
        for at in range(0, len(listing) - 127, 128):
            length, kind = struct.unpack_from("<HB", listing, at + 64)
            start, size = struct.unpack_from("<II", listing, at + 116)
            if kind in (2, 5) and 2 <= length <= 64:
                name = listing[at:at + length - 2].decode("utf-16-le", "replace")
                self._entries.setdefault("/" if kind == 5 else name, (start, size))
        self._little = self._chain(self._entries["/"][0])

    def _sector(self, number: int) -> bytes:
        start = (number + 1) * self._size
        return self._data[start:start + self._size]

    def _chain(self, number: int) -> bytes:
        parts = []
        while number < _END:
            if len(parts) > self._sectors:
                raise ValueError(extract.DAMAGED)
            parts.append(self._sector(number))
            number = self._fat[number]
        return b"".join(parts)

    def read(self, name: str) -> bytes:
        start, size = self._entries[name]
        if size >= self._cutoff:
            return self._chain(start)[:size]
        parts = []
        while start < _END:
            if len(parts) > len(self._little) // self._small:
                raise ValueError(extract.DAMAGED)
            parts.append(self._little[start * self._small:(start + 1) * self._small])
            start = self._small_fat[start]
        return b"".join(parts)[:size]


def _words(files: _Files) -> str:
    document = files.read("WordDocument")
    ident, version = struct.unpack_from("<HH", document)
    flags, = struct.unpack_from("<H", document, 0x0A)
    if ident != 0xA5EC or version < _WORD97:
        raise ValueError(TOO_OLD)
    if flags & 0x0100:
        raise ValueError(extract.LOCKED)
    at = 34 + 2 * struct.unpack_from("<H", document, 32)[0]
    counts = struct.unpack_from("<11i", document, at + 2)
    at += 2 + 4 * struct.unpack_from("<H", document, at)[0]
    start, length = struct.unpack_from("<II", document, at + 2 + 8 * _CLX)
    table = files.read("1Table" if flags & 0x0200 else "0Table")[start:start + length]
    everything = _pieces(document, table)
    # The parts lie one after another: the document, footnotes, headers, macros, comments,
    # endnotes, text boxes, text boxes in headers. Headers and comments are left out.
    said, begin = [], 0
    for number, size in enumerate(counts[3:11]):
        if size < 0:
            raise ValueError(extract.DAMAGED)
        if number in (0, 1, 5, 6):
            said.append(_plain(everything[begin:begin + size]))
        begin += size
    return "\n".join(part for part in said if part.strip())


def _pieces(document: bytes, table: bytes) -> str:
    at = 0
    while table[at] == 1:                       # formatting that comes before the list of pieces
        at += 3 + struct.unpack_from("<H", table, at + 1)[0]
    if table[at] != 2:
        raise ValueError(extract.DAMAGED)
    size, = struct.unpack_from("<I", table, at + 1)
    rows = table[at + 5:at + 5 + size]
    count = (len(rows) - 4) // 12
    ends = struct.unpack_from(f"<{count + 1}I", rows)
    out, left = [], extract.LARGE_TEXT_CHARS * 4
    for number in range(count):
        place, = struct.unpack_from("<I", rows, 4 * (count + 1) + 8 * number + 2)
        characters = ends[number + 1] - ends[number]
        if characters < 0:
            raise ValueError(extract.DAMAGED)
        characters = min(characters, left)      # pieces may all point at the same bytes
        left -= characters
        if place & 0x40000000:                  # one byte a letter
            begin = (place & 0x3FFFFFFF) // 2
            out.append(document[begin:begin + characters].decode("cp1252", "replace"))
        else:
            # Surrogates pass: a pair may be split over two pieces.
            out.append(document[place:place + 2 * characters].decode("utf-16-le", "surrogatepass"))
    return "".join(out)


_SIGNS = {"\r": "\n", "\x0b": "\n", "\x0c": "\n", "\x0e": "\n", "\x1e": "-", "\xa0": " ", "\t": "\t", "\n": "\n"}


def _plain(raw: str) -> str:
    out, fields = [], []                        # for each open field: whether its result has begun
    hiding = 0                                  # how many of them haven't
    for letter in re.sub("\x07\x07", "\n", raw).replace("\x07", "\t"):
        if letter == "\x13":
            fields.append(False)
            hiding += 1
        elif letter == "\x14" and fields:
            hiding -= not fields[-1]
            fields[-1] = True
        elif letter == "\x15" and fields:
            hiding -= not fields.pop()
        elif not hiding:                       # a field's instructions ("HYPERLINK ...") are not text
            out.append(letter if letter >= " " and letter != "\xa0" else _SIGNS.get(letter, ""))
    joined = "".join(out).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return "\n".join(line.strip(" ") for line in joined.split("\n")).strip("\n")
