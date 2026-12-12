"""The text side of Harbor's markdown view, with no GTK: block parsing, the link rule and
inline markdown to Pango markup. A port of MarkdownView.swift (blocks, StreamingMarkdown,
RollingMarkdown's timing) and MarkdownInline.swift (MarkdownLinks). Standard library only.

Deliberate differences from Swift: inline markdown is parsed here (CommonMark-style
emphasis, GFM strike) instead of by Foundation, and the result is Pango markup; entities
such as &amp; stay literal; a tilde run counts as strike only when it is exactly two.
A streamed answer keeps its finished blocks in a `StreamingParser`, with the cut rules of
streamingBlocks().

Every scan here is linear in the text: a model stuck repeating itself must not freeze the window.
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass
from urllib.parse import urlsplit

from .mathtext import (NEWLINES, SPACES, _clusters, _is_letter, _is_number, _is_ws,
                       prettify_math)

__all__ = ["Block", "parse", "StreamingParser", "drawable", "without_open_bold", "rolling_duration", "rolling_prefix",
           "may_open", "label_names_another_site", "link_allowed", "inline_markup",
           "plain_text", "heading_step"]


# --- blocks -------------------------------------------------------------------------

@dataclass(frozen=True)
class Block:
    kind: str                                   # code, table, list, paragraph, heading
    body: str = ""                              # code / paragraph / heading text
    rows: tuple[tuple[str, ...], ...] = ()      # table: the first row is the header
    items: tuple[tuple[str, str], ...] = ()     # list: (marker, text)
    lang: str = ""                              # code fence language
    level: int = 0                              # heading level, 1 to 6


# ICU's \s, "." and "$" differ from Python's, and the Swift patterns run on ICU.
_S = r"[\t\n\f\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]"
_DOT = r"[^\n\r\x0b\x0c\x85\u2028\u2029]"
_END = r"(?=(?:\r\n|[\n\r\x0b\x0c\x85\u2028\u2029])?\Z)"

_TABLE_ROW = re.compile(rf"{_S}*\|{_DOT}*\|{_S}*{_END}")
_TABLE_RULE = re.compile(r":?-{2,}:?")
_SEP_TRIM = "\t\n\x0b\x0c\r \x85\xa0\u1680\u2028\u2029\u202f\u205f\u3000" + "".join(map(chr, range(0x2000, 0x200B)))
# The (?!...) after a run of spaces stops the match giving them back one at a time.
_BULLET = re.compile(rf"{_S}*[-*•]{_S}+(?!{_S})({_DOT}*){_END}")
_NUMBERED = re.compile(rf"{_S}*(\d+)[.)]{_S}+(?!{_S})({_DOT}*){_END}")
# An ATX heading: up to three spaces, one to six "#", a space, the title, closing "#"s.
_HEADING = re.compile(rf"^ {{0,3}}(#{{1,6}})[ \t]+(?![ \t])({_DOT}*){_END}")
_BR_SLASH = re.compile(r"<br/>", re.I)
_BR = re.compile(r"<br>", re.I)


def _is_table_rule(line: str) -> bool:
    """The |---|:--:| line under a table's header."""
    s = line.strip(_SEP_TRIM)
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") else s
    return all(_TABLE_RULE.fullmatch(cell.strip(_SEP_TRIM)) for cell in s.split("|"))


def _heading(line: str) -> tuple[int, str] | None:
    """The level and title of a heading line, without its closing "#"s."""
    m = _HEADING.match(line)
    title = m.group(2).rstrip(" \t").rstrip("#").rstrip(" \t") if m else ""
    return (len(m.group(1)), title) if title else None


def heading_step(level: int) -> int:
    """How much larger than body text a heading of `level` is."""
    return 5 if level == 1 else 3 if level == 2 else 1


def _de_html(s: str) -> str:
    return _BR.sub("\n", _BR_SLASH.sub("\n", s))


def parse(text: str) -> list[Block]:
    """Fenced code, tables, lists, headings and paragraphs, in order (blocks())."""
    out: list[Block] = []
    for i, seg in enumerate(text.split("```")):
        if i % 2 == 1:
            lang = ""
            code = seg
            nl = re.search(r"(?<!\r)\n", code)
            if nl:
                first = code[:nl.start()].strip(SPACES)
                if " " not in first and len(_clusters(first)) < 16:
                    lang = first
                    code = code[nl.end():]
            out.append(Block("code", body=code.strip(NEWLINES), lang=lang))
        else:
            out.extend(_parse_prose(seg))
    return out


def _parse_prose(seg: str) -> list[Block]:
    # Math first, so a formula reads the same in a paragraph, a list item or a table cell.
    lines = prettify_math(seg).split("\n")
    out: list[Block] = []
    para: list[str] = []
    table_lines: list[str] = []
    list_items: list[tuple[str, str]] = []

    def flush_para() -> None:
        joined = "\n".join(para).strip(SPACES + NEWLINES)
        if joined:
            out.append(Block("paragraph", body=_de_html(joined)))
        para.clear()

    def flush_table() -> None:
        if len(table_lines) < 2 or not _is_table_rule(table_lines[1]):
            para.extend(table_lines)
            table_lines.clear()
            flush_para()
            return
        rows = []
        for idx, line in enumerate(table_lines):
            if idx == 1:
                continue  # the |---|---| rule
            trimmed = line.strip(SPACES)
            if trimmed.startswith("|"):
                trimmed = trimmed[1:]
            if trimmed.endswith("|"):
                trimmed = trimmed[:-1]
            rows.append(tuple(_de_html(cell.strip(SPACES)) for cell in trimmed.split("|")))
        out.append(Block("table", rows=tuple(rows)))
        table_lines.clear()

    def flush_list() -> None:
        if list_items:
            out.append(Block("list", items=tuple((m, _de_html(t)) for m, t in list_items)))
            list_items.clear()

    for line in lines:
        if _TABLE_ROW.match(line):
            flush_para()
            flush_list()
            table_lines.append(line)
            continue
        if table_lines:
            flush_table()
        h = _heading(line)
        if h:
            flush_para()
            flush_list()
            out.append(Block("heading", body=_de_html(h[1]), level=h[0]))
            continue
        m = _BULLET.match(line)
        if m:
            flush_para()
            list_items.append(("•", m.group(1)))
            continue
        m = _NUMBERED.match(line)
        if m:
            flush_para()
            list_items.append((m.group(1) + ".", m.group(2)))
            continue
        if list_items:
            flush_list()
        para.append(line)
    flush_table()
    flush_list()
    flush_para()
    return out


# --- streaming ----------------------------------------------------------------------

class StreamingParser:
    """`parse` for an answer that grows. Blocks no later text can change are kept, so each
    new piece costs a parse of the unfinished end only. The result always equals `parse`."""

    def __init__(self) -> None:
        self._settled = ""      # the text the kept blocks came from
        self._must_follow = ""  # what has to come next for them to hold (an opening fence)
        self._blocks: list[Block] = []

    @property
    def settled(self) -> int:
        """How many leading characters the next parse can skip."""
        return len(self._settled)

    def parse(self, text: str) -> list[Block]:
        if not text.startswith(self._settled + self._must_follow):
            self._settled, self._must_follow, self._blocks = "", "", []
        tail = text[len(self._settled):]
        cut, follow = _stable_cut(tail)
        if cut:
            self._blocks = self._blocks + parse(tail[:cut])
            self._settled, self._must_follow = text[:len(self._settled) + cut], follow
            tail = tail[cut:]
        return self._blocks + parse(tail)


def _stable_cut(text: str) -> tuple[int, str]:
    """The last place in `text` that nothing added later can reach back over, and what must
    still follow it. Just before an open code fence, just after a closed one, or after the
    blank line that ends a list or a table. Never after a paragraph: those join across blank
    lines. Inline code can close paragraphs later, so an open backtick rules a place out."""
    segments = text.split("```")
    last = segments[-1]
    start = len(text) - len(last)
    if len(segments) % 2 == 0:
        return start - 3, "```" if start > 3 else ""
    return start + _prose_cut(last), ""


def _prose_cut(seg: str) -> int:
    if "\r" in seg:
        return 0
    best = 0                    # the cut so far; parsing would start again there
    ticked = math = False       # a backtick, and a "$" or "\\", since the cut
    open_run = 0                # the length of the inline-code span still open
    block_math = False          # math in the last lines with words, back to a blank line
    grouped = False             # the last line with words is a list item or a table row
    blank = escaped = False     # the line before is blank; the last one with words ends in "\\"
    at = 0
    for line in seg.split("\n")[:-1]:
        at += len(line) + 1
        if line.strip(" \t"):
            if blank and not escaped:
                block_math = False
            # A backtick with an accent on it is not one (mathtext reads whole characters).
            whole = line if line.isascii() else "".join(x if len(x) == 1 else "-" for x in _clusters(line))
            for m in _TICKS.finditer(whole):
                run = len(m.group())
                open_run = run if not open_run else 0 if run == open_run else open_run
                ticked = True
            if "$" in line or "\\" in line:
                math = block_math = True
            grouped = bool(_TABLE_ROW.match(line) or _BULLET.match(line) or _NUMBERED.match(line))
            blank, escaped = False, line.endswith("\\")
        else:
            blank = True
            if not line and grouped and not block_math and not open_run and not (math and ticked):
                best, ticked, math = at, False, False
    return best

def without_open_bold(text: str) -> str:
    """A streaming answer without a bold marker still waiting for its pair. Markers inside
    `inline code` don't count, nor do asterisks with a space on both sides ("2 ** 3").
    Left alone with a code fence in it, where ** can be code (**kwargs)."""
    if "```" in text:
        return text
    c = _clusters(text)
    n = len(c)
    in_code = False
    markers: list[int] = []
    i = 0
    while i < n:
        if c[i] == "`":
            in_code = not in_code
        elif not in_code and c[i] == "*" and i + 1 < n and c[i + 1] == "*":
            end = i + 2
            space_before = i == 0 or _is_ws(c[i - 1])
            space_after = end < n and _is_ws(c[end])
            if not (space_before and space_after):
                markers.append(i)
            i = end
            continue
        i += 1
    # An odd marker with a space after it closes nothing and opens nothing.
    if len(markers) % 2 == 0:
        return text
    last = markers[-1]
    if last + 2 < n and _is_ws(c[last + 2]):
        return text
    return "".join(c[:last] + c[last + 2:])


ROLLING_MIN_RATE = 450.0   # characters per second
ROLLING_MAX_DURATION = 2.0


def rolling_duration(count: int) -> float:
    """Seconds a reply of `count` characters takes to roll in."""
    return min(count / ROLLING_MIN_RATE, ROLLING_MAX_DURATION)


def rolling_prefix(text: str, elapsed: float) -> str:
    """The prefix shown `elapsed` seconds in, cut at the end of a word."""
    c = _clusters(text)
    total = len(c)
    d = rolling_duration(total)
    if not d > 0 or elapsed >= d:
        return text
    shown = max(0, int(total * elapsed / d))
    if shown >= total:
        return text
    end = shown
    while end < total and not _is_ws(c[end]):
        end += 1
    return "".join(c[:end])


# --- link rule ----------------------------------------------------------------------

# Characters that draw nothing without being in Unicode's format or control categories.
_BLANK = frozenset([0x34F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2065, 0x2800, 0x3164, 0xFFA0, *range(0x180B, 0x1810),
                    *range(0xFFF0, 0xFFF9), *range(0xFDD0, 0xFDF0),
                    *range(0xFE00, 0xFE10), *range(0xE0000, 0xE1000)])
_HAIR_SPACES = frozenset((0x2006, 0x2008, 0x2009, 0x200A))      # too thin to see between letters
# Dots browsers read as ".", and marks that look like one; Unicode's own folding does the rest.
_DOTS = dict.fromkeys((0x3002, 0xFF61, 0x6D4, 0x701, 0x702, 0xA4F8, 0xA60E, 0x10A50, 0x1D16D), ".")
_SLASHES = dict.fromkeys((0x5C, 0x2044, 0x2215, 0x29F8, 0x2571, 0xFF0F, 0xFF3C, 0xFE68, 0x29F5, 0x2216), "/")
_DIGIT_DOT = re.compile("(?<=[a-z0-9])[٠۰](?=[a-z])")   # an Arabic zero is drawn as a dot


def _unseen(ch: str) -> bool:
    """Draws nothing. A character Unicode added after this Python was made is not one of these: it
    is drawn, so in a label it counts as the letter or sign it is."""
    return (ord(ch) in _BLANK or ord(ch) & 0xFFFE == 0xFFFE
            or unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co"))


_BROKEN = re.compile("[\0\ud800-\udfff]")


def whole(text: str) -> str:
    """Text GTK can take. Half an emoji (a surrogate without its other half) would raise, and stop
    everything after it on the page from being drawn; a NUL would end the text there. Both become
    the sign for an unreadable character."""
    if not _BROKEN.search(text):
        return text
    return text.replace("\0", "\ufffd").encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


ZWNJ, ZWJ = "\u200c", "\u200d"
# Scripts whose letters change shape at a joiner: Arabic to Mandaic, the Indian ones, Tibetan to
# Burmese, Khmer and Mongolian, and their later additions.
_JOINING = ((0x0600, 0x08FF), (0x0900, 0x0DFF), (0x0F00, 0x109F), (0x1780, 0x18AF), (0xA840, 0xA87F),
            (0xA8E0, 0xA8FF), (0xA980, 0xA9FF), (0xAA60, 0xAA7F), (0xFB50, 0xFDFF), (0xFE70, 0xFEFC),
            (0x11000, 0x11FFF))
_PICTURES = frozenset((0xA9, 0xAE, 0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D, 0x3297, 0x3299))
# The only flags spelt with tags: England, Scotland and Wales.
_FLAGS = re.compile("\U0001f3f4(?:%s)\U000e007f" % "|".join(
    "".join(chr(0xE0000 + ord(c)) for c in name) for name in ("gbeng", "gbsct", "gbwls")))


def _joins(ch: str) -> bool:
    return unicodedata.category(ch)[0] in "LM" and any(a <= ord(ch) <= b for a, b in _JOINING)


def _picture(ch: str) -> bool:
    """An emoji, or a sign that becomes one."""
    o = ord(ch)
    return 0x1F000 <= o <= 0x1FAFF or o in _PICTURES or 0x2190 <= o <= 0x2BFF and unicodedata.category(ch)[0] == "S"


def _belongs(text: str, i: int) -> bool:
    """Whether the joiner or variation selector at `i` does the one thing it is for there: it joins
    two emoji, picks an emoji's form, or shapes a letter of a script that needs it."""
    ch, before, after = text[i], text[i - 1:i], text[i + 1:i + 2]
    if not before:
        return False
    if ch in "\ufe0e\ufe0f":
        return _picture(before) or before in "0123456789#*" and after == "\u20e3"
    if ch == ZWJ and after and _picture(after):
        return _picture(before) or before == "\ufe0f" and i > 1 and _picture(text[i - 2])
    if not _joins(before):
        return False
    # A letter after it, or the sign that silences a vowel before it: there it shows at a word's end too.
    return ch == ZWJ or ch == ZWNJ and (bool(after) and _joins(after) or unicodedata.combining(before) == 9)


def _address(word: str) -> bool:
    return "@" in word or "://" in word or word.lower().startswith(("www.", "mailto:"))


def exact(text: str) -> str:
    """Text a person is about to say yes to, with nothing hidden: a character that draws nothing or
    turns the writing direction round is shown by its number. "invoice\u202efdp.exe" would otherwise
    read as "invoiceexe.pdf". Joiners stay where emoji, Persian or an Indian script need them, but
    never in an address."""
    text = text.replace("\r\n", "\n")
    flags = {i for found in _FLAGS.finditer(text) for i in range(found.start() + 1, found.end())}
    out: list[str] = []
    for part in re.finditer(r"\s+|\S+", text):
        address = _address(part[0])
        for i in range(part.start(), part.end()):
            ch = text[i]
            hidden = ch not in "\n\t" and _unseen(ch) and i not in flags and (address or not _belongs(text, i))
            out.append(f"[U+{ord(ch):04X}]" if hidden else ch)
    return "".join(out)


def _plain_host(host: str) -> str:
    """A host as a browser reads it: one form for each letter, "." for every dot."""
    return unicodedata.normalize("NFKC", host).translate(_DOTS).lower()


def _split_url(url: str):
    """The parts of an address every browser reads the same way, or None. A "\\" is a "/" to a
    browser and an ordinary character to urlsplit, so the two would disagree on the site."""
    if not isinstance(url, str) or not url:
        return None
    if any(ch == "\\" or ch.isspace() or _unseen(ch) for ch in url):
        return None
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises on a bad port
        host = _plain_host(parts.hostname or "")
    except ValueError:
        return None
    if not all(ch in "-._:" or unicodedata.category(ch)[0] in "LMN" for ch in host):
        return None     # percent-encoding or punctuation in the host
    return parts


def may_open(url: str) -> bool:
    """http or https with a host; nothing else opens from an answer."""
    parts = _split_url(url)
    return bool(parts) and parts.scheme.lower() in ("http", "https") and bool(parts.hostname)


def _host(url: str) -> str:
    parts = _split_url(url)
    return _plain_host(parts.hostname or "") if parts else ""


_FILE_ENDINGS = frozenset((
    "md txt rtf pdf doc docx xls xlsx ppt pptx pages numbers key csv json xml yml yaml toml "
    "plist log html htm css js ts py rb go rs sh swift java cpp png jpg jpeg gif heic svg "
    "mov mp4 mp3 wav zip dmg pkg exe app").split())
_TRIM_WORD = "()[]{}<>\"'“”‘’.,;:!?…"
_WS_SPLIT = re.compile(r"[\t\n\x0b\x0c\r \x85\xa0  -     　]+")
_SCHEME = re.compile(r"https?:/+")
# A run that could be a host: anything but spaces and the punctuation that ends one.
_HOST_RUN = re.compile(r"[^\s!\"#$%&'()*+,/:;<=>?@\[\]^`{|}~“”‘’]+")


def _site(host: str) -> str:
    """A host to compare: "münchen.de" and "xn--mnchen-3ya.de" are one site. Punycode alone, with
    none of IDNA's older foldings, which take "straße.de" for "strasse.de", another site."""
    out = host.lower().rstrip(".")
    if not out.isascii():
        out = ".".join(part if part.isascii() or len(part) > 63 else "xn--" + part.encode("punycode").decode("ascii")
                       for part in out.split("."))
    return out[4:] if out.startswith("www.") else out


def _as_seen(label: str) -> str:
    """A label as the eye reads it: nothing invisible, and one character for each look-alike
    dot and slash."""
    kept = "".join(ch for ch in label
                   if ch in "\t\n\r" or not (_unseen(ch) or ord(ch) in _HAIR_SPACES))
    kept = unicodedata.normalize("NFKC", kept.translate(_SLASHES)).translate(_DOTS).lower()
    return _DIGIT_DOT.sub(".", kept)


def _bare_domain(run: str) -> str | None:
    """The domain name a run of characters reads as, or None."""
    parts = run.strip(".").split(".")
    ending = re.match(r"xn--[a-z0-9-]+|[^\W\d_]*", parts[-1]).group()
    rest = parts[-1][len(ending):]
    if rest and (rest[0].isalnum() or rest[0] in "-_" or unicodedata.category(rest[0])[0] == "M"):
        return None
    if len(parts) < 2 or not all(parts) or not 2 <= len(ending) <= (63 if ending.startswith("xn--") else 24) or ending in _FILE_ENDINGS:
        return None
    return ".".join([*parts[:-1], ending])


def _shown_sites(word: str):
    """Every site a word of a label names; "" for one that names no plain host."""
    scheme = _SCHEME.search(word)
    for m in _HOST_RUN.finditer(word, 0, scheme.start() if scheme else len(word)):
        run, after = m.group(), word[m.end():m.end() + 1]
        if after == "@" or (m.start() > 1 and word[m.start() - 1] == "@"):
            continue        # an email address
        shown = run if run.startswith("www.") else _bare_domain(run)
        if shown is not None:
            yield _site(shown)
            if after in ("/", "?", "#"):
                return      # the rest is that address's path
    if scheme:
        host = re.match(r"[^/?#]*", word[scheme.end():]).group()
        yield "" if "@" in host else _site(re.sub(r":[0-9]+$", "", host.strip(_TRIM_WORD)))


def label_names_another_site(label: str, destination: str) -> bool:
    """True when any word of the label reads as a web address on a different site than the
    link opens, with or without "https://". A subdomain of the site shown is the same site,
    and a file name ("notes.md") is not an address."""
    actual = _site(_host(destination))
    return any(not shown or not (actual == shown or actual.endswith("." + shown))
               for word in _WS_SPLIT.split(_as_seen(label)) if word for shown in _shown_sites(word))


def link_allowed(label: str, destination: str) -> bool:
    return may_open(destination) and not label_names_another_site(label, destination)


# --- inline markdown ----------------------------------------------------------------

# What XML refuses, and Unicode's noncharacters: GLib may reject the whole string over one.
_ILLEGAL_XML = re.compile("[^\\t\\n\\x20-\\ud7ff\\ue000-\\ufdcf\\ufdf0-\\ufffd"
                          + "".join(f"{chr(p << 16)}-{chr((p << 16) + 0xFFFD)}" for p in range(1, 17)) + "]")
_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_PLAIN_RUN = re.compile(r"[^\\`*_~\[\]<]+")
_TICKS = re.compile(r"`+")
_URI_AUTOLINK = re.compile(r"<([A-Za-z][A-Za-z0-9+.\-]{1,31}:[^\s<>]*)>")
_EMAIL_AUTOLINK = re.compile(
    r"<([A-Za-z0-9.!#$%&'*+/=?^_`{|}~\-]+@[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)*)>")


def _clean(text) -> str:
    """Text safe to put in markup: newlines normalised, XML-illegal characters removed."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    return _ILLEGAL_XML.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def drawable(text) -> str:
    """Text as a label can draw it, for what is shown without markup (code)."""
    return _clean(text)


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


class _N:
    """An inline node, in a linked chain while the delimiters are matched."""
    __slots__ = ("kind", "text", "children", "prev", "next", "before", "after", "ch", "count", "orig",
                 "can_open", "can_close", "seq", "active", "url")

    def __init__(self, kind: str, text: str = "") -> None:
        self.kind = kind          # text code delim bracket emph strong strike link sentinel
        self.text = text
        self.children: list[_N] = []
        self.prev: _N | None = None
        self.next: _N | None = None
        self.before: _N | None = None       # the delimiters either side, while they are matched
        self.after: _N | None = None
        self.ch = ""
        self.count = self.orig = 0
        self.can_open = self.can_close = False
        self.seq = 0
        self.active = True
        self.url: str | None = None


def _is_punct(ch: str) -> bool:
    """Unicode punctuation or symbol (CommonMark's flanking rules)."""
    return ch != "" and (ch in _PUNCT or (ord(ch) > 127 and unicodedata.category(ch)[0] in "PS"))


def _unescape(s: str) -> str:
    return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", s)


def _link_tail(s: str, p: int):
    """`(destination "title")` at p, as (destination, end), or None."""
    n = len(s)
    if p >= n or s[p] != "(":
        return None
    p += 1
    while p < n and s[p] in " \t\n":
        p += 1
    if p < n and s[p] == "<":
        q = p + 1
        while q < n and s[q] not in ">\n<":
            q += 2 if s[q] == "\\" else 1
        if q >= n or s[q] != ">":
            return None
        dest = _unescape(s[p + 1:q])
        p = q + 1
    else:
        q = p
        depth = 0
        while q < n:
            ch = s[q]
            if ch == "\\" and q + 1 < n and s[q + 1] in _PUNCT:
                q += 2
            elif ch.isspace() or ord(ch) < 0x20:
                break
            elif ch == "(":
                depth += 1
                if depth > 32:      # as CommonMark's own parser; "[a](" repeated never balances
                    return None
                q += 1
            elif ch == ")":
                if depth == 0:
                    break
                depth -= 1
                q += 1
            else:
                q += 1
        if depth != 0:
            return None
        dest = _unescape(s[p:q])
        p = q
    gap = p
    while p < n and s[p] in " \t\n":
        p += 1
    if p > gap and p < n and s[p] in "\"'(":
        close = ")" if s[p] == "(" else s[p]
        q = p + 1
        while q < n and s[q] != close:
            if s[q] == "(" and close == ")":    # CommonMark: only an escaped one may be inside
                return None
            q += 2 if s[q] == "\\" else 1
        if q >= n:
            return None
        p = q + 1
        while p < n and s[p] in " \t\n":
            p += 1
    if p < n and s[p] == ")":
        return dest, p + 1
    return None


def _plain_nodes(nodes: list[_N]) -> str:
    out: list[str] = []
    stack = [iter(nodes)]
    while stack:
        nd = next(stack[-1], None)
        if nd is None:
            stack.pop()
        elif nd.kind in ("emph", "strong", "strike", "link"):
            stack.append(iter(nd.children))
        elif nd.kind == "delim":
            out.append(nd.ch * nd.count)
        elif nd.kind == "bracket":
            out.append("[")
        else:
            out.append(nd.text)
    return "".join(out)


def _process_emphasis(first: _N) -> None:
    """CommonMark's delimiter matching over the chain after `first`, plus ~~strike~~. The
    delimiters are a chain of their own, so that taking one out costs the same in any answer."""
    last = first
    first.before = first.after = None
    x = first.next
    while x is not None:
        if x.kind == "delim":
            x.before, x.after, last.after = last, None, x
            last = x
        x = x.next

    def drop(d: _N) -> None:
        d.before.after = d.after
        if d.after is not None:
            d.after.before = d.before

    bottoms: dict[tuple, int] = {}
    c = first.after
    while c is not None:
        if not c.can_close:
            c = c.after
            continue
        key = (c.ch, c.can_open, c.orig % 3)
        bottom = bottoms.get(key, -1)
        o = c.before
        while o is not first and o.seq > bottom:
            if o.ch == c.ch and o.can_open and (
                    c.ch == "~" or not ((o.can_close or c.can_open) and (o.orig + c.orig) % 3 == 0
                                        and not (o.orig % 3 == 0 and c.orig % 3 == 0))):
                break
            o = o.before
        else:
            bottoms[key] = c.before.seq if c.before is not first else -1
            if not c.can_open:
                c.kind, c.text = "text", c.ch * c.count
                drop(c)
            c = c.after
            continue
        use = 2 if c.ch == "~" or (o.count >= 2 and c.count >= 2) else 1
        node = _N("strike" if c.ch == "~" else "strong" if use == 2 else "emph")
        y = o.next
        while y is not c:
            node.children.append(y)
            y = y.next
        o.next, node.prev, node.next, c.prev = node, o, c, node
        d = o.after
        while d is not c:
            d.kind, d.text = "text", d.ch * d.count
            d = d.after
        o.after, c.before = c, o
        o.count -= use
        c.count -= use
        if o.count == 0:
            o.prev.next, node.prev = node, o.prev
            drop(o)
        if c.count == 0:
            node.next = c.next
            if c.next:
                c.next.prev = node
            drop(c)
            c = c.after


class _Parser:
    def __init__(self, s: str) -> None:
        self.s = s
        self.n = len(s)
        self.head = _N("sentinel")
        self.tail = self.head
        self.brackets: list[_N] = []
        self.buf: list[str] = []
        self.seq = 0
        self.ticks: dict[int, list[int]] = {}
        for m in _TICKS.finditer(s):
            self.ticks.setdefault(len(m.group()), []).append(m.start())

    def add(self, node: _N) -> None:
        node.prev = self.tail
        self.tail.next = node
        self.tail = node

    def flush(self) -> None:
        if self.buf:
            self.add(_N("text", "".join(self.buf)))
            self.buf = []

    def run(self) -> list[_N]:
        s, n = self.s, self.n
        i = 0
        while i < n:
            m = _PLAIN_RUN.match(s, i)
            if m:
                self.buf.append(m.group())
                i = m.end()
                continue
            ch = s[i]
            if ch == "\\":
                if i + 1 < n and s[i + 1] in _PUNCT:
                    self.buf.append(s[i + 1])
                    i += 2
                elif i + 1 < n and s[i + 1] == "\n":
                    self.buf.append("\n")
                    i += 2
                else:
                    self.buf.append("\\")
                    i += 1
            elif ch == "`":
                i = self.code(i)
            elif ch in "*_~":
                i = self.delim(i)
            elif ch == "[":
                self.flush()
                node = _N("bracket", "[")
                self.add(node)
                self.brackets.append(node)
                i += 1
            elif ch == "]":
                i = self.close_bracket(i)
            else:  # "<"
                i = self.angle(i)
        self.flush()
        _process_emphasis(self.head)
        out = []
        x = self.head.next
        while x is not None:
            out.append(x)
            x = x.next
        return out

    def code(self, i: int) -> int:
        s = self.s
        j = i
        while j < self.n and s[j] == "`":
            j += 1
        run = j - i
        starts = self.ticks.get(run, [])
        k = bisect_left(starts, j)
        if k >= len(starts):
            self.buf.append("`" * run)
            return j
        content = s[j:starts[k]]
        if len(content) > 2 and content[0] == " " and content[-1] == " " and content.strip(" "):
            content = content[1:-1]
        self.flush()
        self.add(_N("code", content))
        return starts[k] + run

    def delim(self, i: int) -> int:
        s, n = self.s, self.n
        ch = s[i]
        j = i
        while j < n and s[j] == ch:
            j += 1
        run = j - i
        if ch == "~" and run != 2:
            self.buf.append(s[i:j])
            return j
        prev = s[i - 1] if i > 0 else ""
        nxt = s[j] if j < n else ""
        ws_prev = prev == "" or _is_ws(prev)
        ws_next = nxt == "" or _is_ws(nxt)
        p_prev = _is_punct(prev)
        p_next = _is_punct(nxt)
        left = not ws_next and (not p_next or ws_prev or p_prev)
        right = not ws_prev and (not p_prev or ws_next or p_next)
        if ch == "_":
            can_open = left and (not right or p_prev)
            can_close = right and (not left or p_next)
        else:
            can_open, can_close = left, right
        self.flush()
        node = _N("delim")
        node.ch, node.count, node.orig = ch, run, run
        node.can_open, node.can_close = can_open, can_close
        self.seq += 1
        node.seq = self.seq
        self.add(node)
        return j

    def angle(self, i: int) -> int:
        m = _URI_AUTOLINK.match(self.s, i)
        if m:
            dest = m.group(1)
            self.flush()
            node = _N("link")
            node.children = [_N("text", dest)]
            node.url = dest if link_allowed(dest, dest) else None
            self.add(node)
            return m.end()
        m = _EMAIL_AUTOLINK.match(self.s, i)
        if m:
            self.buf.append(m.group(1))
            return m.end()
        self.buf.append("<")
        return i + 1

    def close_bracket(self, i: int) -> int:
        if not self.brackets:
            self.buf.append("]")
            return i + 1
        opener = self.brackets[-1]
        if not opener.active:
            self.brackets.pop()
            self.buf.append("]")
            return i + 1
        tail = _link_tail(self.s, i + 1)
        if tail is None:
            self.brackets.pop()
            self.buf.append("]")
            return i + 1
        dest, end = tail
        self.flush()
        self.brackets.pop()
        _process_emphasis(opener)
        children = []
        x = opener.next
        while x is not None:
            children.append(x)
            x = x.next
        label = _plain_nodes(children)
        opener.kind, opener.children, opener.next = "link", children, None
        opener.url = dest if link_allowed(label, dest) else None
        self.tail = opener
        for b in reversed(self.brackets):  # links never nest
            if not b.active:
                break       # and neither does anything before it
            b.active = False
        return end


def _parse_inline(s: str) -> list[_N]:
    return _Parser(s).run()


def _valid_color(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{3,12}|[A-Za-z]{3,20}", value) is not None


def _code_tags(code_bg) -> tuple[str, str]:
    if isinstance(code_bg, str):
        m = re.fullmatch(r"(#[0-9a-fA-F]{6})([0-9a-fA-F]{2})?", code_bg)
        if m:
            alpha = ""
            if m.group(2):
                alpha = f' bgalpha="{max(1, round(int(m.group(2), 16) / 255 * 65535))}"'
            return f'<span background="{m.group(1)}"{alpha}><tt>', "</tt></span>"
    return "<tt>", "</tt>"


def _render(nodes: list[_N], code_tags: tuple[str, str], link_color) -> str:
    out: list[str] = []
    stack = [(iter(nodes), "")]
    tags = {"emph": ("<i>", "</i>"), "strong": ("<b>", "</b>"), "strike": ("<s>", "</s>")}
    while stack:
        it, closing = stack[-1]
        nd = next(it, None)
        if nd is None:
            out.append(closing)
            stack.pop()
            continue
        k = nd.kind
        if k in tags:
            out.append(tags[k][0])
            stack.append((iter(nd.children), tags[k][1]))
        elif k == "link":
            if nd.url is None:
                stack.append((iter(nd.children), ""))
            elif link_color:
                out.append(f'<a href="{_esc(nd.url)}"><span foreground="{link_color}">')
                stack.append((iter(nd.children), "</span></a>"))
            else:
                out.append(f'<a href="{_esc(nd.url)}">')
                stack.append((iter(nd.children), "</a>"))
        elif k == "code":
            out.append(code_tags[0] + _esc(nd.text) + code_tags[1])
        elif k == "delim":
            out.append(_esc(nd.ch * nd.count))
        elif k == "bracket":
            out.append("[")
        else:
            out.append(_esc(nd.text))
    return "".join(out)


def inline_markup(text: str, *, code_bg: str | None = "#ffffff1a", link_color: str | None = None) -> str:
    """Inline markdown as valid Pango markup. Everything user-supplied is escaped, tags
    are always balanced, and malformed input degrades to literal text."""
    s = _clean(text)
    try:
        return _render(_parse_inline(s), _code_tags(code_bg),
                       link_color if _valid_color(link_color) else None)
    except Exception:  # never fail a redraw over odd text
        return _esc(s)


def read_out(text: str) -> str:
    """An answer as a screen reader should say it: its words, without the marks that format them."""
    said = []
    for block in parse(text):
        if block.kind == "table":
            said += [", ".join(plain_text(cell) for cell in row if cell.strip()) for row in block.rows]
        elif block.kind == "list":
            said += [(marker + " " if marker != "•" else "") + plain_text(item) for marker, item in block.items]
        else:
            said.append(block.body if block.kind == "code" else plain_text(block.body))
    return "\n".join(line for line in "\n".join(said).split("\n") if line.strip())


def plain_text(text: str) -> str:
    """The visible text of inline markdown, for accessibility and tests."""
    s = _clean(text)
    try:
        return _plain_nodes(_parse_inline(s))
    except Exception:
        return s
