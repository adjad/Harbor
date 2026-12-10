"""The line Harbor adds under mail its model wrote: "Drafted with Harbor, an AI assistant."

IMPORTANT rules:
- Only mail Harbor's model wrote gets the line: Ask sends, replies, drafts and a forward's
  note (the agent loop, before the approval card; the forwarded original is never touched),
  the Brief reply composer's draft, and proactive "Reply drafted" cards the model wrote. It
  is added where the text is written, never in the send tools, the outbox, a scheduled-send
  replay or `send_reviewed_reply`: those carry what the person approved or edited, and the
  typed task engine sends the person's own words.
- `mail_field` is the one rule for which tool call carries such mail and in which argument.
  It covers Harbor's own mail tools and the Gmail send, draft, reply and forward tools of
  Harbor's Google tools helper (HELPER_PREFIX; any later tool whose name has a Gmail word
  and one of those verbs, with a string body). A server the person added is never
  rewritten. A helper body sent as HTML gets the line as its own paragraph, and the card
  shows the helper mail's text (`helper_mail_preview`, action_tools.confirm_preview).
- A workflow report sent, drafted or scheduled by email (service/workflows/executor.py)
  gets the line too, whoever it goes to, before its preview; a report by Messages never.
- Never under words the person dictated in any of their messages in the conversation, never
  under templates, never in iMessage, SMS or a chat app, and never twice: any copy of the
  line is taken out before one is added.
- The switch (`mark_mail_drafts` in ~/.moe/mail/settings.json) is OFF by default (the
  owner's decision for 0.2.2). Only a real JSON true, which only the Settings switch writes,
  turns it on; a missing, unreadable or odd file means off, so a person who never touched
  the switch gets off and one who turned it on keeps it.
- The line is never learned as the person's style: `strip_mark` is used where sent mail
  becomes a writing sample.
"""
from __future__ import annotations

import json
import os
import re
from bisect import bisect_left
from pathlib import Path
from typing import Iterable

from service import paths

MAIL_DRAFT_MARK = "Drafted with Harbor, an AI assistant."
_KEY = "mark_mail_drafts"
# Mail tools whose `body` Harbor's model writes in an Ask turn.
_BODY_TOOLS = frozenset({"send_email", "draft_email", "reply_to_email"})
# Harbor's own Google tools helper (google_workspace.SERVER "google_workspace"): the MCP
# manager registers each of its tools as mcp_google_workspace_<tool>.
HELPER_PREFIX = "mcp_google_workspace_"
# A helper tool writes mail when its name (after the prefix) has a Gmail word and a writing
# verb as whole words, so a renamed or new send/draft/reply/forward tool is covered, and
# none of the label, filter, read or delete tools are.
_HELPER_MAIL_WORDS = frozenset({"gmail", "email", "mail"})
_HELPER_WRITE_WORDS = frozenset({"send", "draft", "reply", "forward"})
_HELPER_OTHER_WORDS = frozenset({"get", "list", "search", "read", "delete", "remove", "trash",
                                 "untrash", "label", "labels", "filter", "filters", "modify"})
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
    """Off unless the file holds a real JSON true."""
    return _read().get(_KEY) is True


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


def strip_mark(text: str, *, html: bool = False) -> str:
    """`text` without any line that is the mark, nor the blank line just before one. With
    `html`, a copy inside tags (its own paragraph, line or wrapped in inline tags) goes too."""
    if not isinstance(text, str) or MAIL_DRAFT_MARK[:7].casefold() not in text.casefold():
        return text
    if html:
        return _strip_html(text)
    out: list[str] = []
    for line in text.split("\n"):
        if is_mark_line(line):
            if out and not out[-1].strip():
                out.pop()
            continue
        out.append(line)
    return "\n".join(out)


def mark_drafted_body(body: str, *, html: bool = False) -> str:
    """Model-written mail text with the mark under it, after one blank line (an HTML body:
    as its own paragraph).

    Unchanged when the switch is off or the text is blank. Any copy already in the text is
    taken out first, so the line can never appear twice."""
    if not isinstance(body, str) or not body.strip() or not enabled():
        return body
    if html:
        return _mark_html(body)
    # One kind of line ending, so the added line matches the text above it.
    kept = strip_mark(body.replace("\r\n", "\n")).rstrip()
    if not kept.strip():
        return kept
    return f"{kept}\n\n{MAIL_DRAFT_MARK}"


# --- the line in an HTML body ---------------------------------------------------------------

_SP = r"(?:&nbsp;|&#160;|&#[xX][aA]0;|[\s\u00a0\u1680\u2000-\u200b\u202f\u205f\u3000\ufeff])"
# The same without a line break, for the runs just before and after the line: in front, so
# each break in a long run of them is tried once, not with all the breaks after it; after,
# so a possessive run never swallows the break that ends the line.
_SP_IN_LINE = r"(?:&nbsp;|&#160;|&#[xX][aA]0;|[^\S\n]|[\u00a0\u1680\u2000-\u200b\u202f\u205f\u3000\ufeff])"
_TAG = r"<[^<>]*>"
_BLOCK = r"(?:p|div|br|td|th|li|ul|ol|tr|table|blockquote|body|html|h[1-6])"
# A tag that does not start or end a block: bold, italic, a span, a link.
_INLINE = rf"<(?!/?{_BLOCK}\b)[^<>]*>"
# Possessive (*+, Python 3.11): spaces and tags are never given back, so a long run of
# them costs one pass, not one pass per tag (a model-written body runs on the event loop).
_GAP = rf"(?:{_INLINE})*+{_SP}(?:{_SP}|{_INLINE})*+"
# The words of the line, any case, odd spaces and inline tags between words, its full stop
# optional.
_MARK_RE = (_GAP.join(re.escape(w).replace(",", rf"(?:{_INLINE})*+,")
                     for w in MAIL_DRAFT_MARK.rstrip(".").split())
            + rf"(?:{_INLINE})*+\.?")
# The line as a block of its own: after the start, a block tag or a line break, with only
# spaces and inline tags around it; the block tag in front is kept.
_HTML_LINE = re.compile(
    rf"(?P<lead>^|<{_BLOCK}\b[^<>]*>|\n)(?:{_SP_IN_LINE}|{_INLINE})*+"
    rf"{_MARK_RE}(?:{_SP_IN_LINE}|{_INLINE})*+(?=$|</?{_BLOCK}\b|\n)",
    re.IGNORECASE)
# What a removed line leaves: an empty paragraph, and breaks or spaces at the end.
_EMPTY_BLOCK = re.compile(rf"<(p|div)\b[^<>]*>(?:{_SP}|<br\s*/?>)*+</\1\s*>", re.IGNORECASE)
_END_BREAK = re.compile(r"(?:<br\s*/?>|&nbsp;|&#160;|&#[xX][aA]0;)\Z", re.IGNORECASE)
_CLOSERS = (re.compile(r"</body\s*>", re.IGNORECASE), re.compile(r"</html\s*>", re.IGNORECASE))
_HTML_PARAGRAPH = f"<p>{MAIL_DRAFT_MARK}</p>"


def _mentions_mark(html: str) -> bool:
    """The words of the line appear in what a reader sees (one linear pass): only then is
    the body searched for a copy of it."""
    seen = " ".join(_ODD_SPACE.sub(" ", _html_text(html)).split()).casefold()
    return _MARK_FOLDED in seen


def _strip_html(html: str) -> str:
    if not _mentions_mark(html):
        return html
    out = _HTML_LINE.sub(lambda m: m.group("lead") if m.group("lead") != "\n" else "", html)
    return _EMPTY_BLOCK.sub("", out)


def _trim_breaks(html: str) -> str:
    """`html` without breaks and spaces at its end (the tail only is looked at: a long run
    of spaces must not make this slow)."""
    while True:
        html = html.rstrip()
        if not (tail := _END_BREAK.search(html[-24:])):
            return html
        html = html[:len(html) - len(tail.group())]


def _mark_html(body: str) -> str:
    kept = _strip_html(body.replace("\r\n", "\n"))
    if not _html_text(kept).strip():
        return kept.rstrip()
    for closer in _CLOSERS:
        if found := list(closer.finditer(kept)):
            at = found[-1].start()
            head = _trim_breaks(kept[:at])
            return f"{head}\n{_HTML_PARAGRAPH}\n{kept[at:]}"
    return f"{_trim_breaks(kept)}\n{_HTML_PARAGRAPH}"


def _html_text(html: str) -> str:
    """The words a reader sees in an HTML body: tags gone (a block end or break is a line
    break), entities read."""
    import html as _html
    text = re.sub(rf"<(?:/?{_BLOCK}\b)[^<>]*>", "\n", html, flags=re.IGNORECASE)
    return _html.unescape(re.sub(_TAG, "", text))


# A body this short ("OK", "Thanks!", "See you then") is too likely to sit inside the
# person's wording by chance, so it counts as theirs only in dictation position.
_MIN_DICTATED_WORDS = 4
_WORD = re.compile(r"\w+(?:'\w+)*")
# What the app puts in front when the person presses "Ask about this":
# About “<someone else's text>” (<where it came from>): — not the person's words.
_ASK_ABOUT = re.compile(r"\s*About \u201c")
_ASK_ABOUT_END = re.compile(r"\u201d(?: \([^()\n]*\))?:")
# The words that open dictated text in a request, as the fast path reads them
# ("saying", "that says", "and say", "to say", "that", "and tell her"), plus "said".
_MARK_WORDS = frozenset({"saying", "say", "says", "said", "that"})
_TELL_WHO = frozenset({"them", "him", "her"})
_SENTENCE_END = re.compile(r"[.!?;\n]")


def _own_words(text: str) -> str:
    """`text` without the app's "Ask about this" quote in front."""
    if not (start := _ASK_ABOUT.match(text)):
        return text
    end = _ASK_ABOUT_END.search(text, start.end())
    # No end found: the whole message may be the quote, so none of it counts.
    return text[end.end():] if end else ""


def _tokens(text: str) -> str:
    """The whole words of `text`, lower case, one space apart and padded, so a run of
    words can be looked for without matching inside a longer word."""
    words = _WORD.findall(str(text or "").translate(_QUOTES).casefold())
    return f" {' '.join(words)} "


def _in_dictation_position(want: list[str], said: str) -> bool:
    """`want` is the whole of what follows a dictation mark in `said`: after "saying",
    "say", "says", "said", "that" or "and tell them/him/her", after a colon, or inside
    quote marks; and it runs to the closing quote mark, the end of the sentence or the
    end of the message. Linear in `said`: only places where the run starts are checked."""
    text = said.translate(_QUOTES)
    found = list(_WORD.finditer(text))
    words = [m.group().casefold() for m in found]
    quotes = [i for i, ch in enumerate(text) if ch == '"']
    count = len(want)
    for i in range(len(words) - count + 1):
        if words[i:i + count] != want:
            continue
        before = text[found[i - 1].end() if i else 0:found[i].start()]
        last = i + count
        after = text[found[last - 1].end():found[last].start() if last < len(words) else len(text)]
        opened = before.rstrip()[-1:]
        if opened == '"':
            # An opening quote mark: an even number of quote marks comes before it.
            at = (found[i - 1].end() if i else 0) + before.rindex('"')
            if bisect_left(quotes, at) % 2 == 0 and '"' in after:
                return True
            continue
        if opened == "'":
            if "'" in after:
                return True
            continue
        ends = last == len(words) or _SENTENCE_END.search(after)
        if not ends or _SENTENCE_END.search(before):
            continue
        if opened == ":" or (i and not before.strip(" ,\t") and (
                words[i - 1] in _MARK_WORDS
                or (i >= 3 and words[i - 1] in _TELL_WHO and words[i - 2] == "tell"
                    and words[i - 3] == "and"))):
            return True
    return False


def is_dictated(body: str, said: str | Iterable[str] | None) -> bool:
    """The body is the person's wording, not the model's: its words, in order, appear as
    one unbroken run of whole words in one thing the person typed, and the run is either
    four words or longer or the whole of what follows a dictation mark there ('saying
    "hello"', 'email Sam: running late'). Case, punctuation, quote marks and line breaks
    are ignored. The app's "Ask about this" quote is someone else's text and never counts."""
    if not said:
        return False
    texts = [said] if isinstance(said, str) else [s for s in said if isinstance(s, str)]
    texts = [_own_words(t) for t in texts]
    want = _tokens(strip_mark(body))
    count = len(want.split())
    if not count:
        return False
    if count >= _MIN_DICTATED_WORDS:
        return any(want in _tokens(t) for t in texts)
    return any(want in _tokens(t) and _in_dictation_position(want.split(), t) for t in texts)


def _helper_mail_body(tool: str, args: dict) -> bool:
    """A Gmail send/draft/reply/forward tool of Harbor's own Google tools helper, with a
    string `body` in the call."""
    if not tool.startswith(HELPER_PREFIX) or not isinstance(args.get("body"), str):
        return False
    words = set(tool[len(HELPER_PREFIX):].split("_"))
    return bool(words & _HELPER_MAIL_WORDS and words & _HELPER_WRITE_WORDS
                and not words & _HELPER_OTHER_WORDS)


def mail_field(tool: str, args: dict) -> str | None:
    """The argument that holds mail Harbor's model wrote in this tool call, or None when the
    call carries none (any other tool, a message channel). The one place that decides it."""
    if not isinstance(args, dict) or not isinstance(tool, str):
        return None
    if tool in _BODY_TOOLS:
        return "body"
    if tool == "forward_email":
        # The note goes above the forwarded original, which is never changed.
        return "note"
    if tool == "schedule_send" and str(args.get("channel") or "").strip().lower() == "email":
        # schedule_send reads `body or text`.
        return "body" if str(args.get("body") or "").strip() else "text"
    if _helper_mail_body(tool, args):
        return "body"
    return None


def _is_html(tool: str, args: dict) -> bool:
    """A helper tool's body is HTML (body_format "html"); Harbor's own tools take plain text."""
    return (tool.startswith(HELPER_PREFIX)
            and str(args.get("body_format") or "").strip().lower() == "html")


def _mark_text(body: str, said, *, html: bool = False) -> str:
    """`body` with the line under it, left alone when blank or the person's own words; with
    the switch off only a copy the model echoed is taken out."""
    if not isinstance(body, str) or not body.strip():
        return body
    if is_dictated(_html_text(body) if html else body, said):
        return body
    return mark_drafted_body(body, html=html) if enabled() else strip_mark(body, html=html)


def mark_drafted_mail(tool: str, args: dict, *, said: str | Iterable[str] | None = None) -> dict:
    """A mail tool call's arguments with the mark under its body, as a new dict.

    Only send_email, draft_email, reply_to_email, forward_email's note, schedule_send with
    channel "email" and the Gmail write tools of Harbor's Google tools helper (see
    `mail_field`). Every other tool, a blank body, or a body found word for word in `said`
    (the person's own messages) comes back unchanged. With the switch off the body only loses
    any copy of the line the model wrote itself."""
    field = mail_field(tool, args)
    if field is None:
        return args
    body = args.get(field)
    if not isinstance(body, str) or not body.strip():
        return args
    marked = _mark_text(body, said, html=_is_html(tool, args))
    return args if marked == body else {**args, field: marked}


_BLANK_RUN = re.compile(r"\n{3,}")


def helper_mail_preview(tool: str, args: dict) -> str | None:
    """What an approval card shows for a Gmail write tool of the Google tools helper: who
    it goes to, the subject and the body as a reader sees it (an HTML body's words, the
    line included), or None for any other call. The helper builds the message itself, so
    without this the card would show no text at all."""
    if not isinstance(tool, str) or not tool.startswith(HELPER_PREFIX) or mail_field(tool, args) != "body":
        return None
    head = [f"{label}: {value}" for label, key in (("To", "to"), ("Cc", "cc"), ("Bcc", "bcc"))
            if (value := str(args.get(key) or "").strip())]
    head.append(f"Subject: {str(args.get('subject') or '').strip() or '(no subject)'}")
    body = args["body"]
    shown = _html_text(body) if _is_html(tool, args) else body
    shown = "\n".join(line.rstrip() for line in shown.strip().split("\n"))
    note = "\n\n(Sent as formatted mail through Google.)" if _is_html(tool, args) else ""
    shown = _BLANK_RUN.sub("\n\n", shown) or "(empty)"
    return "\n".join(head) + "\n\n" + shown + note


def mark_report_body(body: str, said: str | Iterable[str] | None = None) -> str:
    """A report Harbor itself sends by email (a workflow's), with the line under it: the same
    rules as `mark_drafted_mail` for a plain body."""
    return _mark_text(body, said)


def has_mark(text: str, *, html: bool = False) -> bool:
    """`text` has a line that is the mark."""
    if not isinstance(text, str):
        return False
    if html:
        return _mentions_mark(text) and bool(_HTML_LINE.search(text))
    return any(is_mark_line(line) for line in text.split("\n"))


def unmarked_mail(tool: str, args: dict) -> dict:
    """A mail tool call's arguments with the line taken out of its body again: what the model
    itself wrote, for checks that judge its words (a body cut off mid-sentence)."""
    field = mail_field(tool, args)
    if field is None:
        return args
    html = _is_html(tool, args)
    if not has_mark(args.get(field), html=html):
        return args
    return {**args, field: strip_mark(args[field], html=html).rstrip()}
