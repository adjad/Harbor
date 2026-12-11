"""The text side of Harbor's markdown view, with no GTK: block parsing, the link rule and
inline markdown to Pango markup. A port of MarkdownView.swift (blocks, StreamingMarkdown,
RollingMarkdown's timing) and MarkdownInline.swift (MarkdownLinks). Standard library only.

Deliberate differences from Swift: inline markdown is parsed here (CommonMark-style
emphasis, GFM strike) instead of by Foundation, and the result is Pango markup; entities
such as &amp; stay literal; a tilde run counts as strike only when it is exactly two.
The streaming parse cache is not ported.
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass
from urllib.parse import urlsplit

from .mathtext import (NEWLINES, SPACES, _clusters, _is_letter, _is_number, _is_ws,
                       prettify_math)

__all__ = ["Block", "parse", "without_open_bold", "rolling_duration", "rolling_prefix",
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
_TABLE_SEP = re.compile(rf"{_S}*\|?{_S}*:?-{{2,}}:?{_S}*(\|{_S}*:?-{{2,}}:?{_S}*)*\|?{_S}*{_END}")
_BULLET = re.compile(rf"{_S}*[-*•]{_S}+({_DOT}*){_END}")
_NUMBERED = re.compile(rf"{_S}*(\d+)[.)]{_S}+({_DOT}*){_END}")
# An ATX heading: up to three spaces, one to six "#", a space, the title, closing "#"s.
_HEADING = re.compile(rf"^ {{0,3}}(#{{1,6}})[ \t]+({_DOT}*?)[ \t]*#*[ \t]*{_END}")
_BR_SLASH = re.compile(r"<br/>", re.I)
_BR = re.compile(r"<br>", re.I)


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
        if len(table_lines) < 2 or not _TABLE_SEP.match(table_lines[1]):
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
        h = _HEADING.match(line)
        if h and h.group(2):
            flush_para()
            flush_list()
            out.append(Block("heading", body=_de_html(h.group(2)), level=len(h.group(1))))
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

def _split_url(url: str):
    if not isinstance(url, str) or not url:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return None
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises on a bad port
    except ValueError:
        return None
    return parts


def may_open(url: str) -> bool:
    """http or https with a host; nothing else opens from an answer."""
    parts = _split_url(url)
    return bool(parts) and parts.scheme.lower() in ("http", "https") and bool(parts.hostname)


def _host(url: str) -> str:
    parts = _split_url(url)
    return (parts.hostname or "") if parts else ""


_FILE_ENDINGS = frozenset((
    "md txt rtf pdf doc docx xls xlsx ppt pptx pages numbers key csv json xml yml yaml toml "
    "plist log html htm css js ts py rb go rs sh swift java cpp png jpg jpeg gif heic svg "
    "mov mp4 mp3 wav zip dmg pkg exe app").split())
_TRIM_WORD = "()[]{}<>\"'“”‘’.,;:!?…"
_WS_SPLIT = re.compile(r"[\t\n\x0b\x0c\r \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+")


def _site(host: str) -> str:
    out = host.lower().rstrip(".")
    return out[4:] if out.startswith("www.") else out


def _shown_site(word: str, bare_domain: bool) -> str | None:
    """The site a word names when it reads as a web address; None when it does not;
    "" when it reads as one but names no plain host."""
    rest = word.lower().strip(_TRIM_WORD)
    explicit = False
    if rest.startswith("https://"):
        rest, explicit = rest[8:], True
    elif rest.startswith("http://"):
        rest, explicit = rest[7:], True
    m = re.match(r"[^/?#]*", rest)
    host = m.group(0) if m else ""
    if "@" in host:  # "name@host" without a scheme is an email address
        return "" if explicit else None
    colon = host.rfind(":")
    if colon >= 0:
        port = host[colon + 1:]
        if port and port.isascii() and port.isdigit():
            host = host[:colon]
    host = host.rstrip(".")
    if host.startswith("www."):
        explicit = True
    if not explicit:
        if not bare_domain:
            return None
        parts = host.split(".")
        if len(parts) < 2 or not all(
                p and all(_is_letter(x) or _is_number(x) or x == "-" for x in _clusters(p))
                for p in parts):
            return None
        last = parts[-1]
        if not 2 <= len(_clusters(last)) <= 24 or not all(_is_letter(x) for x in _clusters(last)) \
                or last in _FILE_ENDINGS:
            return None
    return _site(host)


def label_names_another_site(label: str, destination: str) -> bool:
    """True when the label reads as a web address on a different site than the link
    opens: an address spelled out anywhere in it, or a label that is only a domain name.
    A subdomain of the site shown is the same site."""
    actual = _site(_host(destination))
    words = [w for w in _WS_SPLIT.split(label) if w]
    for word in words:
        shown = _shown_site(word, len(words) == 1)
        if shown is None:
            continue
        if not shown or not (actual == shown or actual.endswith("." + shown)):
            return True
    return False


def link_allowed(label: str, destination: str) -> bool:
    return may_open(destination) and not label_names_another_site(label, destination)


# --- inline markdown ----------------------------------------------------------------

_ILLEGAL_XML = re.compile("[^\\t\\n\\x20-\\ud7ff\\ue000-\\ufffd\\U00010000-\\U0010ffff]")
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


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


class _N:
    """An inline node, in a linked chain while the delimiters are matched."""
    __slots__ = ("kind", "text", "children", "prev", "next", "ch", "count", "orig",
                 "can_open", "can_close", "seq", "active", "url")

    def __init__(self, kind: str, text: str = "") -> None:
        self.kind = kind          # text code delim bracket emph strong strike link sentinel
        self.text = text
        self.children: list[_N] = []
        self.prev: _N | None = None
        self.next: _N | None = None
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
    """CommonMark's delimiter matching over the chain after `first`, plus ~~strike~~."""
    ds: list[_N] = []
    x = first.next
    while x is not None:
        if x.kind == "delim":
            ds.append(x)
        x = x.next
    bottoms: dict[tuple, int] = {}
    ci = 0
    while ci < len(ds):
        c = ds[ci]
        if not c.can_close:
            ci += 1
            continue
        key = (c.ch, c.can_open, c.orig % 3)
        bottom = bottoms.get(key, -1)
        found = -1
        j = ci - 1
        while j >= 0 and ds[j].seq > bottom:
            o = ds[j]
            if o.ch == c.ch and o.can_open:
                if c.ch == "~" or not ((o.can_close or c.can_open)
                                       and (o.orig + c.orig) % 3 == 0
                                       and not (o.orig % 3 == 0 and c.orig % 3 == 0)):
                    found = j
                    break
            j -= 1
        if found < 0:
            bottoms[key] = ds[ci - 1].seq if ci > 0 else -1
            if not c.can_open:
                c.kind, c.text = "text", c.ch * c.count
                del ds[ci]
            else:
                ci += 1
            continue
        o = ds[found]
        use = 2 if c.ch == "~" or (o.count >= 2 and c.count >= 2) else 1
        node = _N("strike" if c.ch == "~" else "strong" if use == 2 else "emph")
        inner: list[_N] = []
        y = o.next
        while y is not c:
            inner.append(y)
            y = y.next
        node.children = inner
        o.next, node.prev, node.next, c.prev = node, o, c, node
        for d in ds[found + 1:ci]:
            d.kind, d.text = "text", d.ch * d.count
        del ds[found + 1:ci]
        ci = found + 1
        o.count -= use
        c.count -= use
        if o.count == 0:
            o.prev.next, node.prev = node, o.prev
            del ds[found]
            ci -= 1
        if c.count == 0:
            node.next = c.next
            if c.next:
                c.next.prev = node
            del ds[ci]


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
        for b in self.brackets:  # links never nest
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


def plain_text(text: str) -> str:
    """The visible text of inline markdown, for accessibility and tests."""
    s = _clean(text)
    try:
        return _plain_nodes(_parse_inline(s))
    except Exception:
        return s
