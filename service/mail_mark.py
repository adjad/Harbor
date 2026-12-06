"""The line Harbor adds under mail its model wrote: "Drafted with Harbor, an AI assistant."

IMPORTANT rules:
- Only mail Harbor's model wrote gets the line: Ask sends, replies, drafts and a forward's
  note (the agent loop, before the approval card; the forwarded original is never touched),
  the Brief reply composer's draft, and proactive "Reply drafted" cards the model wrote. It
  is added where the text is written, never in the send tools, the outbox, a scheduled-send
  replay or `send_reviewed_reply`: those carry what the person approved or edited, and the
  typed task engine sends the person's own words.
- Never under words the person dictated in any of their messages in the conversation, never
  under templates, never in iMessage, SMS or a chat app, and never twice: any copy of the
  line is taken out before one is added.
- The switch (`mark_mail_drafts` in ~/.moe/mail/settings.json) is ON by default. Only a real
  JSON false turns it off; a missing, unreadable or odd file means on.
- The line is never learned as the person's style: `strip_mark` is used where sent mail
  becomes a writing sample.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Iterable

from service import paths

MAIL_DRAFT_MARK = "Drafted with Harbor, an AI assistant."
_KEY = "mark_mail_drafts"
# Mail tools whose `body` Harbor's model writes in an Ask turn.
_BODY_TOOLS = frozenset({"send_email", "draft_email", "reply_to_email"})
_MARK_FOLDED = MAIL_DRAFT_MARK.rstrip(".").casefold()
_ODD_SPACE = re.compile(r"[\u00a0\u1680\u2000-\u200b\u202f\u205f\u3000\ufeff]")
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                         "«": '"', "»": '"'})


# --- the switch -----------------------------------------------------------------------

def _settings_path() -> Path:
    return paths.moe_dir() / "mail" / "settings.json"


def _read() -> dict:
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing or unreadable means the default
        return {}
    return data if isinstance(data, dict) else {}


def _write(value: dict) -> None:
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(value, f)
    tmp.replace(path)


def enabled() -> bool:
    """On unless the file holds a real JSON false."""
    return _read().get(_KEY) is not False


def set_enabled(value: bool) -> bool:
    if type(value) is not bool:
        raise ValueError("mark_mail_drafts must be true or false")
    _write({**_read(), _KEY: value})
    return value


def status() -> dict:
    return {"enabled": enabled()}


# --- the line -------------------------------------------------------------------------

def is_mark_line(line: str) -> bool:
    """A whole line that is the mark: any case, spaces around it or odd spaces inside it (a
    no-break space), its full stop optional."""
    return " ".join(_ODD_SPACE.sub(" ", str(line or "")).split()).rstrip(".").casefold() == _MARK_FOLDED


def strip_mark(text: str) -> str:
    """`text` without any line that is the mark, nor the blank line just before one."""
    if not isinstance(text, str) or MAIL_DRAFT_MARK[:7].casefold() not in text.casefold():
        return text
    out: list[str] = []
    for line in text.split("\n"):
        if is_mark_line(line):
            if out and not out[-1].strip():
                out.pop()
            continue
        out.append(line)
    return "\n".join(out)


def mark_drafted_body(body: str) -> str:
    """Model-written mail text with the mark under it, after one blank line.

    Unchanged when the switch is off or the text is blank. Any copy already in the text is
    taken out first, so the line can never appear twice."""
    if not isinstance(body, str) or not body.strip() or not enabled():
        return body
    # One kind of line ending, so the added line matches the text above it.
    kept = strip_mark(body.replace("\r\n", "\n")).rstrip()
    if not kept.strip():
        return kept
    return f"{kept}\n\n{MAIL_DRAFT_MARK}"


# A body this short ("OK", "Thanks!", "See you then") is too likely to sit inside the
# person's wording by chance, so it always gets the line.
_MIN_DICTATED_WORDS = 4


def _tokens(text: str) -> str:
    """The whole words of `text`, lower case, one space apart and padded, so a run of
    words can be looked for without matching inside a longer word."""
    words = re.findall(r"\w+(?:'\w+)*", str(text or "").translate(_QUOTES).casefold())
    return f" {' '.join(words)} "


def is_dictated(body: str, said: str | Iterable[str] | None) -> bool:
    """The body's words, in order, appear as one unbroken run of whole words in one thing
    the person typed: their wording, not the model's. Case, punctuation, quote marks and
    line breaks are ignored; a body under four words never counts."""
    if not said:
        return False
    words = [said] if isinstance(said, str) else [s for s in said if isinstance(s, str)]
    want = _tokens(strip_mark(body))
    if len(want.split()) < _MIN_DICTATED_WORDS:
        return False
    return any(want in _tokens(w) for w in words)


def _body_field(tool: str, args: dict) -> str | None:
    if tool in _BODY_TOOLS:
        return "body"
    if tool == "forward_email":
        # The note goes above the forwarded original, which is never changed.
        return "note"
    if tool == "schedule_send" and str(args.get("channel") or "").strip().lower() == "email":
        # schedule_send reads `body or text`.
        return "body" if str(args.get("body") or "").strip() else "text"
    return None


def mark_drafted_mail(tool: str, args: dict, *, said: str | Iterable[str] | None = None) -> dict:
    """A mail tool call's arguments with the mark under its body, as a new dict.

    Only send_email, draft_email, reply_to_email, forward_email's note and schedule_send with
    channel "email". Every other tool, a blank body, or a body found word for word in `said`
    (the person's own messages) comes back unchanged. With the switch off the body only loses any copy of the
    line the model wrote itself."""
    if not isinstance(args, dict):
        return args
    field = _body_field(tool, args)
    if field is None:
        return args
    body = args.get(field)
    if not isinstance(body, str) or not body.strip():
        return args
    if is_dictated(body, said):
        return args
    # Off: a copy the model echoed from an earlier marked mail is taken out too.
    marked = mark_drafted_body(body) if enabled() else strip_mark(body)
    return args if marked == body else {**args, field: marked}


def has_mark(text: str) -> bool:
    """`text` has a line that is the mark."""
    return isinstance(text, str) and any(is_mark_line(line) for line in text.split("\n"))


def unmarked_mail(tool: str, args: dict) -> dict:
    """A mail tool call's arguments with the line taken out of its body again: what the model
    itself wrote, for checks that judge its words (a body cut off mid-sentence)."""
    if not isinstance(args, dict):
        return args
    field = _body_field(tool, args)
    if field is None or not has_mark(args.get(field)):
        return args
    return {**args, field: strip_mark(args[field]).rstrip()}
