"""Deterministic emoji backstop for Ask's answer text (pure, no I/O).

Ask's style is a gentle tone and no emoji, but the small local model sometimes ends an
answer with one anyway. `strip_emoji` removes emoji from answer prose:

- removed: pictographs and emoticons (U+1F000-1FAFF blocks), emoji-presentation symbols and
  dingbats (sparkles, check-mark button, cross mark, star, ...), any symbol followed by the
  emoji variation selector U+FE0F, ZWJ sequences (families, professions), regional-indicator
  flags and tag-sequence flags, skin-tone modifiers, keycaps (1️⃣, #️⃣).
- kept: fenced code blocks and inline code untouched; ordinary symbols written as text
  (→ • ✓ ° ™ © — – … × ÷ ± currency signs), CJK, accented letters, math.
- after removal: no double space where the emoji was, no space left before punctuation or
  at the end of a line.

Not for text sent on the user's behalf (a dictated message or email is the user's words):
apply it to Ask's own answer only. It does not detect a quotation of the user's words, so
an emoji inside a quoted phrase in the answer is removed too.
"""
from __future__ import annotations

import re

# Pictographic planes: mahjong/cards/enclosed supplements (incl. regional indicators),
# misc symbols & pictographs, emoticons, transport, geometric ext., supplemental
# symbols & pictographs, symbols & pictographs ext.-A. (Skin tones U+1F3FB-1F3FF are inside.)
_WIDE = "\U0001F000-\U0001F2FF\U0001F300-\U0001F6FF\U0001F780-\U0001F7FF\U0001F900-\U0001FAFF"
# BMP characters whose default presentation is emoji (Unicode Emoji_Presentation=Yes),
# plus a few text-default ones models write as emoji without U+FE0F (heart, smiley).
_BMP_EMOJI = ("⌚⌛⏩-⏬⏰⏳◽◾☔☕♈-♓♿"
              "⚓⚡⚪⚫⚽⚾⛄⛅⛎⛔⛪⛲⛳⛵"
              "⛺⛽✅✊✋✨❌❎❓-❕❗➕-➗"
              "➰➿⬛⬜⭐⭕"
              "❤☺☹")
# Text-default symbols that become emoji when followed by U+FE0F.
_TEXT_BASE = ("©®‼⁉™ℹ↔-↪⌀-⏿Ⓜ▪-◾"
              "☀-➿⤴⤵⬅-⭕〰〽㊗㊙")
_MODS = "(?:[\U0001F3FB-\U0001F3FF]|️|[\U000E0020-\U000E007F])*"
_ATOM = (f"(?:[0-9#*]️?⃣|[{_TEXT_BASE}]️|[{_WIDE}]|[{_BMP_EMOJI}]){_MODS}")
_EMOJI = re.compile(f"{_ATOM}(?:‍{_ATOM})*|[️⃣]")

_CODE = re.compile(r"```[\s\S]*?(?:```|\Z)|`[^`\n]+`")
_MARK = "\x00"
_GAP = re.compile(rf"([ \t]*)(?:{_MARK}[ \t]*)+")
_CLOSE = set(".,;:!?)]}\"'’”\n")


def _tidy(text: str) -> str:
    def fix(m: re.Match) -> str:
        before = text[m.start() - 1] if m.start() else "\n"
        after = text[m.end()] if m.end() < len(text) else "\n"
        if before == "\n" or after in _CLOSE:
            return ""
        spaced = bool(m.group(1)) or m.group(0).rstrip(" \t") != m.group(0)
        return " " if spaced or (before.isalnum() and after.isalnum()) else ""
    return _GAP.sub(fix, text)


def strip_emoji(text: str) -> str:
    """`text` without emoji outside code, spacing tidied where one was removed."""
    if not text or not _EMOJI.search(text):
        return text
    kept: list[str] = []

    def hold(m: re.Match) -> str:
        kept.append(m.group(0))
        return f"\x01{len(kept) - 1}\x01"
    body = _CODE.sub(hold, text.replace(_MARK, ""))
    body = _tidy(_EMOJI.sub(_MARK, body))
    return re.sub(r"\x01(\d+)\x01", lambda m: kept[int(m.group(1))], body)
