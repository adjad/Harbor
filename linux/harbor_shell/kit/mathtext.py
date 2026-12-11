"""Readable math for a reply: a port of app/Sources/HarborApp/Math.swift.

`$..$`, `$$..$$`, `\\(..\\)` and `\\[..\\]` become Unicode, display math goes on its own
line, and a bare caret exponent becomes a superscript. Code is never touched, and a
dollar sign is only a delimiter when it cannot be a price. Standard library only.

Swift walks Characters (grapheme clusters); Python has no cluster support, so `_clusters`
approximates the common rules (CRLF, combining marks, ZWJ emoji, flag pairs, prepend
marks). Where plain code points could differ from Swift: Hangul jamo and Indic conjunct
clusters are split, and isLetter is approximated by str.isalpha() plus category Nl.
Output is normalised to NFC where Swift does (`_LaTeX.unicode`).
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from typing import NamedTuple

__all__ = ["prettify_math"]

# Far past any real formula. A model stuck repeating "\frac{" can nest thousands of
# levels; past this the rest reads flat (same cap as Swift).
MAX_DEPTH = 64

SUPER_MAP = {
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵",
    "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹", "-": "⁻", "+": "⁺",
    "=": "⁼", "(": "⁽", ")": "⁾", "n": "ⁿ", "i": "ⁱ",
    "a": "ᵃ", "b": "ᵇ", "c": "ᶜ", "d": "ᵈ", "e": "ᵉ", "f": "ᶠ", "g": "ᵍ", "h": "ʰ",
    "j": "ʲ", "k": "ᵏ", "l": "ˡ", "m": "ᵐ", "o": "ᵒ", "p": "ᵖ", "r": "ʳ", "s": "ˢ",
    "t": "ᵗ", "u": "ᵘ", "v": "ᵛ", "w": "ʷ", "x": "ˣ", "y": "ʸ", "z": "ᶻ",
    "T": "ᵀ", "α": "ᵅ", "β": "ᵝ", "γ": "ᵞ", "δ": "ᵟ", "θ": "ᶿ", "φ": "ᵠ", "χ": "ᵡ",
    "′": "′", "∘": "°", "⊤": "ᵀ", "*": "*", "†": "†",
}

SUB_MAP = {
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅",
    "6": "₆", "7": "₇", "8": "₈", "9": "₉", "-": "₋", "+": "₊",
    "=": "₌", "(": "₍", ")": "₎", "a": "ₐ", "e": "ₑ", "h": "ₕ", "i": "ᵢ", "j": "ⱼ",
    "k": "ₖ", "l": "ₗ", "m": "ₘ", "n": "ₙ", "o": "ₒ", "p": "ₚ", "r": "ᵣ", "s": "ₛ",
    "t": "ₜ", "u": "ᵤ", "v": "ᵥ", "x": "ₓ", "β": "ᵦ", "γ": "ᵧ", "ρ": "ᵨ", "φ": "ᵩ", "χ": "ᵪ",
}

# An exponent followed by ".digit" is a version range (^18.2.0, react@^5.0.1), not x
# squared; the atomic group keeps ^18.2 from shrinking to ^1 to slip past that. A caret
# after "@" or "~" is a range too, and so is one with nothing to raise (no letter, digit
# or closing bracket before it) followed by ".x". [^\W_] is "letter or digit".
_CARET_RE = re.compile(
    r"(?<![@~])(?:(?<=[^\W_])|(?<=[)\]}])|(?!\^\{?[0-9ni+\-]+\}?\.[xX]\b))"
    r"\^(?>\{?([0-9ni+\-]+)\}?)(?!\.\d)"
)


def _superscriptify(s: str) -> str:
    if "^" not in s:
        return s
    return _CARET_RE.sub(lambda m: "".join(SUPER_MAP.get(x, x) for x in m.group(1)), s)


# --- characters ---------------------------------------------------------------------

_WS = frozenset("\t\n\x0b\x0c\r \x85\xa0     　"
                + "".join(chr(o) for o in range(0x2000, 0x200B)))
_NL = frozenset("\n\x0b\x0c\r\x85  ")
# Foundation's CharacterSet.whitespaces (Zs and tab) and .newlines
SPACES = "\t \xa0   　" + "".join(chr(o) for o in range(0x2000, 0x200B))
NEWLINES = "\n\x0b\x0c\r\x85  "
SPACES_AND_NEWLINES = SPACES + NEWLINES
_PREPEND = frozenset([0x600, 0x601, 0x602, 0x603, 0x604, 0x605, 0x6DD, 0x70F, 0x890, 0x891,
                      0x8E2, 0x110BD, 0x110CD])


def _is_pict(o: int) -> bool:
    return (0x1F000 <= o <= 0x1FAFF or 0x2600 <= o <= 0x27BF or 0x2300 <= o <= 0x23FF
            or 0x2B00 <= o <= 0x2BFF or o in (0xA9, 0xAE, 0x203C, 0x2049, 0x2122, 0x2139))


def _is_control(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat in ("Cc", "Zl", "Zp") or (cat == "Cf" and ch not in "‌‍"
                                           and ord(ch) not in _PREPEND)


def _extends(ch: str) -> bool:
    o = ord(ch)
    if ch in "‌‍" or 0x1F3FB <= o <= 0x1F3FF or 0xE0020 <= o <= 0xE007F:
        return True
    return unicodedata.category(ch) in ("Mn", "Me", "Mc")


def _clusters(s: str) -> list[str]:
    """Approximate Swift's Characters (extended grapheme clusters)."""
    if s.isascii():
        return re.findall(r"\r\n|.", s, re.S) if "\r" in s else list(s)
    out: list[str] = []
    cur = ""
    for ch in s:
        if not cur:
            cur = ch
            continue
        last = cur[-1]
        join = False
        if cur == "\r" and ch == "\n":
            join = True
        elif _is_control(ch) or _is_control(cur[0]):
            join = False
        elif ord(last) in _PREPEND:
            join = True
        elif _extends(ch):
            join = True
        elif last == "‍" and len(cur) > 1 and _is_pict(ord(cur[0])) and _is_pict(ord(ch)):
            join = True
        elif 0x1F1E6 <= ord(ch) <= 0x1F1FF and all(0x1F1E6 <= ord(x) <= 0x1F1FF for x in cur) \
                and len(cur) % 2 == 1:
            join = True
        if join:
            cur += ch
        else:
            out.append(cur)
            cur = ch
    out.append(cur)
    return out


def _is_letter(ch: str) -> bool:
    s = ch[0]
    if s < "\x80":
        return s.isalpha()
    return s.isalpha() or unicodedata.category(s) == "Nl"


def _is_number(ch: str) -> bool:
    s = ch[0]
    if s < "\x80":
        return "0" <= s <= "9"
    return unicodedata.numeric(s, None) is not None


def _is_ws(ch: str) -> bool:
    return ch[0] in _WS


def _is_nl(ch: str) -> bool:
    return ch[0] in _NL


def _has_any(s: str, chars) -> bool:
    """Whether any Character of `s` is one of `chars` (all single code points)."""
    if s.isascii():
        return any(x in s for x in chars)
    return any(x in chars for x in _clusters(s))


# --- math spans ---------------------------------------------------------------------

class _Span(NamedTuple):
    content: str
    display: bool
    end: int
    closed: bool


def _join(c: list[str], a: int, b: int) -> str:
    return "".join(c[a:b])


def prettify_math(text: str, for_speech: bool = False) -> str:
    """Readable math for display, or for read-aloud with `for_speech` (which leaves out
    the Markdown escapes the display text needs). Code fences are left alone."""
    segments = text.split("```")
    return "```".join(_render(seg, not for_speech) if i % 2 == 0 else seg
                      for i, seg in enumerate(segments))


def _render(text: str, escaping_markdown: bool) -> str:
    if "$" not in text and "\\" not in text and "`" not in text:
        return _superscriptify(text)
    c = _clusters(text)
    n = len(c)
    i = 0
    out: list[str] = []
    literal: list[str] = []
    marks: _Marks | None = None

    def flush() -> None:
        if literal:
            out.append(_superscriptify("".join(literal)))
            literal.clear()

    while i < n:
        ch = c[i]
        if ch == "`":
            run = 0
            while i + run < n and c[i + run] == "`":
                run += 1
            # Unclosed (still streaming): the rest of the line stays as written.
            end = _closing_backticks(c, i + run, run)
            if end is None:
                end = _line_end(c, i + run)
            flush()
            out.append(_join(c, i, end))
            i = end
            continue
        span: _Span | None = None
        if ch == "\\" and i + 1 < n:
            marks = marks or _Marks(c)
            span = _bracket_span(c, i, marks)
            if span is None:
                # An escape such as \$ is not a delimiter; Markdown resolves it.
                literal.append(ch)
                literal.append(c[i + 1])
                i += 2
                continue
        elif ch == "$":
            end = _price_level_end(c, i)
            if end is not None:
                literal.append(_join(c, i, end))
                i = end
                continue
            span = _dollar_span(c, i)
        if span is None:
            literal.append(ch)
            i += 1
            continue
        flush()
        converted = _LaTeX.unicode(span.content, partial=not span.closed)
        if escaping_markdown:
            converted = _escaped(converted)
        if span.display:
            _strip_trailing_spaces(out)
            if not _opens_line(out):
                out.append("\n")
            out.append(converted)
            i = span.end
            while i < n and c[i] == " ":
                i += 1
            if i < n and not _is_nl(c[i]) and c[i] not in (".", ",", ";", ":"):
                out.append("\n")
        else:
            out.append(converted)
            i = span.end
    flush()
    return "".join(out)


def _strip_trailing_spaces(parts: list[str]) -> None:
    while parts:
        stripped = parts[-1].rstrip(" ")
        if stripped:
            parts[-1] = stripped
            return
        parts.pop()


def _opens_line(parts: list[str]) -> bool:
    """Nothing but a list marker (or nothing) so far on the line being written."""
    acc: list[str] = []
    for p in reversed(parts):
        k = p.rfind("\n")
        if k >= 0:
            acc.append(p[k + 1:])
            break
        acc.append(p)
    line = "".join(reversed(acc)).strip(SPACES)
    if not line or line in ("-", "*", "•", "+"):
        return True
    return line.endswith(".") and all(_is_number(x) for x in _clusters(line[:-1]))


def _dollar_span(c: list[str], i: int) -> _Span | None:
    """`$$..$$` or `$..$` at i, or None when this dollar is just a dollar. Inline math
    follows Pandoc's rule, which keeps "$5 and $10" and "$5-$10" prose."""
    n = len(c)
    if i + 1 >= n:
        return None
    if c[i + 1] == "$":
        j = i + 2
        while j + 1 < n and not _is_blank_line(c, j):
            if c[j] == "\\":
                j += 2
                continue
            if c[j] == "$" and c[j + 1] == "$":
                content = _join(c, i + 2, j)
                return _Span(content, True, j + 2, True) if _looks_like_math(content) else None
            j += 1
        end = _block_end(c, i + 2)
        # A closer that has only half arrived must not flash a stray dollar.
        tail = _join(c, i + 2, end).replace("$", "")
        return _Span(tail, True, end, False) if _has_math_sign(tail) else None
    nxt = c[i + 1]
    if _is_ws(nxt):
        return None
    if i > 0 and (_is_letter(c[i - 1]) or _is_number(c[i - 1])):  # US$5
        return None
    j = i + 1
    while j < n and not _is_nl(c[j]):
        if c[j] == "\\":
            j += 2
            continue
        if c[j] == "$":
            if _is_ws(c[j - 1]):
                return None
            if j + 1 < n and (_is_letter(c[j + 1]) or _is_number(c[j + 1])):
                return None
            content = _join(c, i + 1, j)
            return _Span(content, False, j + 1, True) if _looks_like_math(content) else None
        j += 1
    # No closer on this line. A backslash command can't be a price.
    if not (nxt == "\\" and i + 2 < n and _is_letter(c[i + 2])):
        return None
    end = min(j, n)
    return _Span(_join(c, i + 1, end), False, end, False)


def _price_level_end(c: list[str], i: int) -> int | None:
    """Where the dollars at i end when they rate a price rather than open display math
    ($$, $$$, "($$)", "$$-$$$", "Bella · $$ · family-run"), or None."""
    n = len(c)
    if not (i + 1 < n and c[i + 1] == "$" and (i == 0 or c[i - 1] != "$")):
        return None
    end = i
    while end < n and c[end] == "$":
        end += 1
    if end - i >= 3:
        return end
    if end < n and c[end] in (")", "]", ",", ";", "/"):
        return end
    j = end
    while j + 1 < n and not _is_blank_line(c, j):
        if c[j] == "\\":
            j += 2
            continue
        if c[j] == "$" and c[j + 1] == "$":
            between = _join(c, end, j)
            if not _looks_like_math(between):
                return None
            bc = _clusters(between)
            if not any(_is_letter(x) or _is_number(x) for x in bc):
                return end
            if j + 2 < n and c[j + 2] == "$":
                if not any(x in ("\\", "^", "_") for x in bc) and _has_word(between, 3):
                    return end
                return None
            loose = (_is_ws(c[end]) or c[end] in (".", ":", "!", "?")) \
                and (_is_ws(c[j - 1]) or c[j - 1] in ("(", "["))
            # A formula on lines of its own keeps its words ("$$\nprofit - cost\n$$"), and
            # so does one in words mid-line unless punctuation sets prose items apart.
            own_lines = (_starts_line(c, i) and _ends_line(c, j + 2)) \
                or (_ends_line(c, end) and _starts_line(c, j))
            prose = _reads_as_prose(between) and _has_prose_punctuation(between)
            return end if loose and prose and not own_lines else None
        j += 1
    tail = _join(c, end, _block_end(c, end)).replace("$", "")
    if not _has_math_sign(tail) or _has_formula_mark(tail):
        return None
    return end if (not _starts_line(c, i) or _has_word(tail, 3)) else None


class _Marks:
    """Where a bracket span can end, found once for the whole text. Looking ahead again from
    every opener made a reply full of unclosed ones take seconds."""

    def __init__(self, c: list[str]) -> None:
        self.n = n = len(c)
        self.closers: dict[str, list[int]] = {")": [], "]": []}
        self.blanks: list[int] = []        # blank lines, as a walk that skips escapes sees them
        self.all_blanks: list[int] = []
        self.line_ends: list[int] = []
        self.signs: list[int] = []
        escaped = False
        for j, ch in enumerate(c):
            if ch in _MATH_SIGNS:
                self.signs.append(j)
            if _is_nl(ch):
                self.line_ends.append(j)
                if _is_blank_line(c, j):
                    self.all_blanks.append(j)
                    if not escaped:
                        self.blanks.append(j)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
                if j + 1 < n and c[j + 1] in self.closers:
                    self.closers[c[j + 1]].append(j)

    def next(self, places: list[int], start: int) -> int:
        """The first of `places` at or after `start`, else the end of the text."""
        k = bisect_left(places, start)
        return places[k] if k < len(places) else self.n

    def has_sign(self, start: int, end: int) -> bool:
        return self.next(self.signs, start) < end


def _bracket_span(c: list[str], i: int, marks: _Marks) -> _Span | None:
    """`\\(..\\)` or `\\[..\\]` at i. `\\[` is also how Markdown writes a literal bracket,
    so "\\[1\\]" and "\\[link\\](url)" stay prose."""
    n = len(c)
    opener = c[i + 1]
    if opener not in ("(", "["):
        return None
    display = opener == "["
    close = "]" if display else ")"
    start = i + 2
    j = marks.next(marks.closers[close], start)
    if j < marks.next(marks.blanks, start):
        is_link = j + 2 < n and c[j + 2] == "("
        if display and (is_link or not marks.has_sign(start, j)):
            return None
        return _Span(_join(c, start, j), display, j + 2, True)
    end = marks.next(marks.all_blanks if display else marks.line_ends, start)
    return _Span(_join(c, start, end), display, end, False) if marks.has_sign(start, end) else None


_MATH_SIGNS = frozenset("\\^_=<>+-")


def _has_math_sign(s: str) -> bool:
    return _has_any(s, _MATH_SIGNS)


def _looks_like_math(content: str) -> bool:
    """Whether what sits between two dollars reads as math rather than prose that
    happens to have two dollar signs in it ("$100 for the US$")."""
    trimmed = content.strip(SPACES_AND_NEWLINES)
    if not trimmed or "$" in trimmed:
        return False
    first = _clusters(trimmed[:8])[0]
    if _is_number(first) and "\\" not in trimmed and _has_word(trimmed):
        return False
    if _has_math_sign(trimmed):
        return True
    return trimmed == content and not any(_is_ws(x) for x in _clusters(trimmed))


def _has_formula_mark(s: str) -> bool:
    return _has_any(s, "\\^_=")


def _reads_as_prose(s: str) -> bool:
    return not _has_formula_mark(s) and _has_word(s, 3)


def _has_prose_punctuation(s: str) -> bool:
    """Punctuation that sets prose items apart: comma, semicolon, list dot, dash, bar,
    colon, apostrophe, line break, ! or ?, or a full stop that ends a sentence."""
    cs = _clusters(s)
    for k, ch in enumerate(cs):
        if _is_nl(ch) or ch in (",", ";", "·", "—", "–", "|", ":", "'", "!", "?"):
            return True
        if ch == "." and k + 1 < len(cs) and _is_ws(cs[k + 1]):
            return True
    return False


def _has_word(s: str, minimum: int = 2) -> bool:
    run = 0
    for ch in _clusters(s):
        run = run + 1 if _is_letter(ch) else 0
        if run >= minimum:
            return True
    return False


def _closing_backticks(c: list[str], start: int, run: int) -> int | None:
    n = len(c)
    j = start
    while j < n:
        if c[j] != "`":
            j += 1
            continue
        k = 0
        while j + k < n and c[j + k] == "`":
            k += 1
        if k == run:
            return j + k
        j += k
    return None


def _line_end(c: list[str], start: int) -> int:
    j = start
    n = len(c)
    while j < n and not _is_nl(c[j]):
        j += 1
    return j


def _is_blank_line(c: list[str], j: int) -> bool:
    if not _is_nl(c[j]):
        return False
    k = j + 1
    n = len(c)
    while k < n and (c[k] == " " or c[k] == "\t"):
        k += 1
    return k < n and _is_nl(c[k])


def _starts_line(c: list[str], i: int) -> bool:
    """Only spaces or tabs before i on its line."""
    k = i - 1
    while k >= 0 and (c[k] == " " or c[k] == "\t"):
        k -= 1
    return k < 0 or _is_nl(c[k])


def _ends_line(c: list[str], i: int) -> bool:
    """Nothing after i on its line but a closing mark such as a full stop, and spaces."""
    n = len(c)
    k = i
    if k < n and c[k] in (".", ",", ";", ":"):
        k += 1
    while k < n and (c[k] == " " or c[k] == "\t"):
        k += 1
    return k >= n or _is_nl(c[k])


def _block_end(c: list[str], start: int) -> int:
    j = start
    n = len(c)
    while j < n and not _is_blank_line(c, j):
        j += 1
    return j


def _escaped(s: str) -> str:
    """The renderer parses inline Markdown afterwards; a converted formula's `*`, `_`
    and brackets are math, not emphasis or a link."""
    if s.isascii():
        return re.sub(r"[*_\[\]<`~]", lambda m: "\\" + m.group(0), s)
    return "".join(("\\" + x) if x in ("*", "_", "[", "]", "<", "`", "~") else x
                   for x in _clusters(s))


# --- LaTeX to Unicode ---------------------------------------------------------------

class _LaTeX:
    """A small, forgiving LaTeX-to-Unicode converter for what models actually write.
    Never fails: an unknown command keeps its name, an unclosed group ends at the end of
    the input, and anything Unicode has no glyph for falls back to plain notation."""

    def __init__(self, c: list[str], partial: bool) -> None:
        self.c = c
        self.partial = partial
        self.i = 0
        self.depth = 0

    @staticmethod
    def unicode(source: str, partial: bool) -> str:
        raw = _LaTeX(_clusters(source), partial)._sequence(False)
        lines = []
        for line in re.split(r"(?<!\r)\n", raw):
            line = " ".join(w for w in re.split(r"[ \t]+", line) if w)
            if line:
                lines.append(line)
        return unicodedata.normalize("NFC", "\n".join(lines))

    def _sequence(self, in_group: bool) -> str:
        c = self.c
        n = len(c)
        parts: list[str] = []
        last = ""
        while self.i < n:
            ch = c[self.i]
            piece = ""
            if ch == "}":
                self.i += 1
                if in_group:
                    return "".join(parts)
            elif ch == "{":
                self.i += 1
                if self.depth >= MAX_DEPTH:
                    continue
                self.depth += 1
                piece = self._sequence(True)
                self.depth -= 1
            elif ch == "\\":
                piece = self._command(last)
            elif ch == "^":
                self.i += 1
                piece = _script(self._argument(), SUPER_MAP, "^")
            elif ch == "_":
                self.i += 1
                piece = _script(self._argument(), SUB_MAP, "_")
            elif ch in ("&", "~"):
                self.i += 1
                piece = " "
            elif ch == "'":
                self.i += 1
                piece = "′"
            else:
                self.i += 1
                piece = " " if _is_nl(ch) else ch
            if piece:
                parts.append(piece)
                last = piece[-1]
        return "".join(parts)

    def _argument(self) -> str:
        """A command's or script's argument: a {group}, a command, or one character."""
        c = self.c
        n = len(c)
        while self.i < n and _is_ws(c[self.i]):
            self.i += 1
        if self.i >= n:
            return ""
        if self.depth >= MAX_DEPTH:
            self.i += 1
            return c[self.i - 1]
        self.depth += 1
        try:
            ch = c[self.i]
            if ch == "{":
                self.i += 1
                return self._sequence(True)
            if ch == "\\":
                return self._command("")
            self.i += 1
            return ch
        finally:
            self.depth -= 1

    def _command(self, preceding_last: str) -> str:
        c = self.c
        n = len(c)
        self.i += 1  # the backslash
        if self.i >= n:
            return ""
        if not _is_letter(c[self.i]):
            symbol = c[self.i]
            self.i += 1
            if symbol == "\\":
                return "\n"
            if symbol in (",", ";", ":", " "):
                return " "
            if symbol == "!":
                return ""
            if symbol == "|":
                return "‖"
            return symbol  # \{ \} \% \$ \# \_ \&
        start = self.i
        while self.i < n and _is_letter(c[self.i]):
            self.i += 1
        name = "".join(c[start:self.i])
        at_end = self.i >= n

        sym = _SYMBOLS.get(name)
        if sym is not None:
            return sym
        accent = _ACCENTS.get(name)
        if accent is not None:
            # An accent goes after each non-space character and the marks already on it.
            # Done in C by a regex: nested accents would otherwise re-walk the rest of a
            # long input at every level.
            arg = self._argument()
            # Over a very long argument (a model stuck in a loop) the accent is skipped.
            return arg if len(arg) > 200 else _ACCENT_TARGET.sub("\\g<0>" + accent, arg)
        if name in ("frac", "dfrac", "tfrac", "cfrac"):
            top = self._argument()
            bottom = self._argument()
            lead = " " if preceding_last and (_is_letter(preceding_last) or _is_number(preceding_last)) else ""
            trail = " " if self.i < n and (_is_letter(c[self.i]) or _is_number(c[self.i])
                                           or c[self.i] == "\\") else ""
            return lead + _atom(top) + "/" + _atom(bottom) + trail
        if name == "sqrt":
            index = ""
            if self.i < n and c[self.i] == "[":
                try:
                    close = c.index("]", self.i)
                except ValueError:
                    close = n
                index = "".join(c[self.i + 1:close])
                self.i = min(close + 1, n)
            root = {"3": "∛", "4": "∜"}.get(index)
            if root is None:
                root = "".join(SUPER_MAP.get(x, x) for x in _clusters(index)) + "√"
            return root + _atom(self._argument())
        if name == "binom":
            top = self._argument()
            bottom = self._argument()
            return f"C({top}, {bottom})"
        if name == "mathbb":
            inner = self._argument()
            return {"R": "ℝ", "N": "ℕ", "Z": "ℤ", "Q": "ℚ", "C": "ℂ", "E": "𝔼", "P": "ℙ"}.get(inner, inner)
        if name in _WRAPPERS:
            return self._argument()
        if name == "tag":
            return "  (" + self._argument() + ")"
        if name == "pmod":
            return " (mod " + self._argument() + ")"
        if name in ("begin", "end", "label"):
            self._argument()
            return ""
        if name in _SIZING:
            if self.i < n and c[self.i] == ".":
                self.i += 1
            return ""
        if name in _STYLE:
            return "  " if name.endswith("quad") else ""
        # A command still arriving ("\fra") shows nothing rather than a stray fragment.
        return "" if self.partial and at_end else name


def _script(arg: str, glyphs: dict[str, str], mark: str) -> str:
    """Script characters when every one has a glyph, else plain notation."""
    if len(arg) > 200:      # a model stuck in a loop: no formula, and every level would walk it again
        return mark + "(" + "".join(arg.split()) + ")"
    if arg.isascii():
        body = [x for x in arg if x not in _WS]
    else:
        body = [x for x in _clusters(arg) if not _is_ws(x)]
    if not body:
        return ""
    if all(x in glyphs for x in body):
        return "".join(glyphs[x] for x in body)
    text = "".join(body)
    return mark + text if len(body) == 1 else mark + "(" + text + ")"


def _atom(s: str) -> str:
    """A fraction part or radicand, in parentheses unless it is one unbroken token."""
    t = s.strip(SPACES)
    if _ATOM_RE.fullmatch(t):
        return t
    return "(" + t + ")"


_ATOM_RE = re.compile(r"(?:[^\W_]|[.\u0300-\u036f])*")
_ACCENT_TARGET = re.compile(r"[^\s][\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff]*")
_WRAPPERS = frozenset((
    "text", "mbox", "textrm", "textbf", "textit", "mathrm", "mathbf", "mathit", "mathsf",
    "mathtt", "mathcal", "mathfrak", "boldsymbol", "bm", "operatorname", "boxed", "cancel",
    "underbrace", "overbrace"))
_SIZING = frozenset((
    "left", "right", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr", "Biggl", "Biggr",
    "big", "Big", "bigg", "Bigg"))
_STYLE = frozenset((
    "displaystyle", "textstyle", "scriptstyle", "limits", "nolimits", "nonumber", "notag",
    "centering", "quad", "qquad"))

_ACCENTS = {
    "hat": "̂", "widehat": "̂", "bar": "̄", "overline": "̄",
    "underline": "̲", "vec": "⃗", "dot": "̇", "ddot": "̈",
    "tilde": "̃", "widetilde": "̃", "check": "̌",
}

_SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "varpi": "ϖ", "rho": "ρ",
    "varrho": "ϱ", "sigma": "σ", "varsigma": "ς", "tau": "τ", "upsilon": "υ", "phi": "φ",
    "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π",
    "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "sum": "Σ", "prod": "∏", "coprod": "∐", "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮",
    "cdot": "·", "times": "×", "div": "÷", "pm": "±", "mp": "∓", "ast": "∗", "star": "⋆",
    "circ": "∘", "bullet": "•", "oplus": "⊕", "otimes": "⊗", "dagger": "†",
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠", "approx": "≈",
    "sim": "∼", "simeq": "≃", "cong": "≅", "equiv": "≡", "propto": "∝", "ll": "≪", "gg": "≫",
    "infty": "∞", "partial": "∂", "nabla": "∇", "hbar": "ℏ", "ell": "ℓ", "Re": "ℜ", "Im": "ℑ",
    "aleph": "ℵ", "prime": "′", "degree": "°", "angle": "∠", "perp": "⊥", "parallel": "∥",
    "top": "⊤", "bot": "⊥", "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "subseteq": "⊆",
    "supset": "⊃", "supseteq": "⊇", "cup": "∪", "cap": "∩", "setminus": "∖", "emptyset": "∅",
    "varnothing": "∅", "forall": "∀", "exists": "∃", "nexists": "∄", "neg": "¬", "lnot": "¬",
    "land": "∧", "wedge": "∧", "lor": "∨", "vee": "∨", "to": "→", "rightarrow": "→",
    "leftarrow": "←", "gets": "←", "leftrightarrow": "↔", "Rightarrow": "⇒", "implies": "⇒",
    "Leftarrow": "⇐", "Leftrightarrow": "⇔", "iff": "⇔", "mapsto": "↦", "uparrow": "↑",
    "downarrow": "↓", "ldots": "…", "dots": "…", "cdots": "⋯", "vdots": "⋮", "ddots": "⋱",
    "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉",
    "lvert": "|", "rvert": "|", "vert": "|", "mid": "|", "lVert": "‖", "rVert": "‖", "Vert": "‖",
    "lbrace": "{", "rbrace": "}", "backslash": "\\", "therefore": "∴", "because": "∵",
    "sin": "sin", "cos": "cos", "tan": "tan", "cot": "cot", "sec": "sec", "csc": "csc",
    "arcsin": "arcsin", "arccos": "arccos", "arctan": "arctan", "sinh": "sinh", "cosh": "cosh",
    "tanh": "tanh", "log": "log", "ln": "ln", "lg": "lg", "exp": "exp", "lim": "lim", "max": "max",
    "min": "min", "sup": "sup", "inf": "inf", "det": "det", "dim": "dim", "gcd": "gcd", "arg": "arg",
    "Pr": "Pr", "mod": "mod", "bmod": "mod",
}
