"""Emoji out of Ask's streamed answer, using service.text_emoji.strip_emoji.

A final `text` event is stripped whole. Streamed deltas arrive a few characters
at a time, so a piece is released only once it is safe to judge:
- an emoji at the end of a piece may still grow (skin tone, ZWJ family, flag
  pair, keycap), so the trailing emoji run is held until a later character ends it;
- whitespace at the end is held, so a space before an emoji that is then
  removed does not stay behind ("Nice 😊" -> "Nice", not "Nice ");
- an inline `code` span is held until it closes or the line ends, and up to two
  trailing backticks are held, since they may start a ``` fence;
- inside a ``` fence everything passes through untouched, as in strip_emoji.

Only Ask's own answer goes through this. Message drafts and send payloads are the
user's words and never do.
"""
from __future__ import annotations

import re

from service.text_emoji import _ATOM, strip_emoji

# Characters that can continue an emoji sequence: ZWJ, variation selector,
# keycap, skin tones, tag characters, regional indicators.
_JOINERS = "‍️⃣\U0001F3FB-\U0001F3FF\U000E0020-\U000E007F\U0001F1E6-\U0001F1FF"
_TRAILING_EMOJI = re.compile(rf"(?:{_ATOM}|[{_JOINERS}]|[0-9#*])+$")
_TRAILING_SPACE = re.compile(r"[ \t]+$")


class EmojiStream:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.buf = ""
        self.in_fence = False
        self.last = "\n"   # the last character released, for spacing at a piece's start

    def _clean(self, text: str) -> str:
        if not text:
            return ""
        lead = self.last if self.last.isspace() else ("a" if self.last.isalnum() else ".")
        out = strip_emoji(lead + text)[1:] if strip_emoji(lead) == lead else strip_emoji(text)
        return out

    def _release(self, text: str, *, raw: bool = False) -> str:
        out = text if raw else self._clean(text)
        if out:
            self.last = out[-1]
        return out

    def feed(self, text: str) -> str:
        """What to send now for one streamed piece ("" means nothing yet)."""
        self.buf += text or ""
        out: list[str] = []
        while self.buf:
            fence = self.buf.find("```")
            if self.in_fence:
                if fence < 0:
                    keep = len(self.buf) - len(self.buf.rstrip("`"))
                    cut = len(self.buf) - min(keep, 2)
                    out.append(self._release(self.buf[:cut], raw=True))
                    self.buf = self.buf[cut:]
                    break
                out.append(self._release(self.buf[:fence + 3], raw=True))
                self.buf, self.in_fence = self.buf[fence + 3:], False
                continue
            if fence >= 0:
                out.append(self._release(self.buf[:fence]))
                out.append(self._release("```", raw=True))
                self.buf, self.in_fence = self.buf[fence + 3:], True
                continue
            cut = self._safe_end(self.buf)
            out.append(self._release(self.buf[:cut]))
            self.buf = self.buf[cut:]
            break
        return "".join(out)

    @staticmethod
    def _safe_end(text: str) -> int:
        cut = len(text)
        # Up to two trailing backticks may begin a fence.
        ticks = len(text) - len(text.rstrip("`"))
        if 0 < ticks < 3:
            cut -= ticks
        # An inline code span still open on this line waits for its closing tick.
        line_start = text.rfind("\n", 0, cut) + 1
        if text[line_start:cut].count("`") % 2:
            cut = text.rfind("`", line_start, cut)
        head = text[:cut]
        if m := _TRAILING_EMOJI.search(head):
            # Digits are text, but the last one may still become a keycap (1️⃣).
            head = head[:len(head) - 1] if re.fullmatch(r"[0-9#*]+", m.group(0)) else head[:m.start()]
        if m := _TRAILING_SPACE.search(head):
            head = head[:m.start()]
        return len(head)

    def flush(self) -> str:
        """The rest, once the answer is complete."""
        rest, self.buf = self.buf, ""
        return self._release(rest, raw=self.in_fence)
