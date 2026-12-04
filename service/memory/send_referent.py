"""What "this" means in "send this to Trishy": Harbor's own previous answer.

2026-12-03 debug export: "what is up for tomorrow" -> a day plan; "send this to
trishe" -> "Trishy or the family group?"; "just Trishy" -> a send_message card
with the text "Thanks for the clarification! I'm sending this now." By the
third turn nothing told the model that "this" was the day plan two turns back,
so it wrote a filler line about the clarification instead.

The model does not get to guess. When the user points a send at Harbor's own
answer ("send this to X", "forward that to mom", "text Trishy this"), or answers
the clarification that followed one ("just Trishy"), the send's text is bound to
that answer, made readable as a text (markdown taken out, the closing "let me
know" offer dropped). The send still goes through policy and its always-shown
confirmation card, which now shows the real text.

Rules:
- Deterministic: built from the stored turns only, never by a model.
- Only Harbor's own answer: "this" is never bound to an answer that was itself
  offering a draft ("Want me to send it?"); the model handles that draft.
- Only a pointer, never a new body: a request that says what to write ("send
  this to mom: running late", quotes, more than a dozen words) is left alone.
- Short-lived: a clarification chain of at most MAX_CHAIN turns, and each
  link is a short answer to Harbor's own question.
"""
from __future__ import annotations

import re

MAX_CHAIN = 4             # user turns from the pointing request to now
_MIN_REFERENT = 40        # shorter answers are not worth sending as "this"
_MAX_REFERENT = 6000      # a longer one is left to the model
_MAX_POINTER_WORDS = 12
_MAX_SHORT_ANSWER_WORDS = 6

SEND_TOOLS = {"send_message": "text", "draft_message": "text",
              "send_email": "body", "draft_email": "body"}

_VERB = r"(?:send|text|forward|fwd|share|message|msg|email|e-mail|mail|pass|shoot|drop|imessage)"
_THING = (r"(?:this|that|these|those|the\s+above|all\s+(?:of\s+)?(?:this|that)|"
          r"(?:this|that|the|your)\s+(?:list|plan|schedule|summary|answer|reply|rundown|breakdown|recap|info|agenda)|"
          r"what\s+you\s+(?:just\s+)?(?:said|wrote|sent|told\s+me|gave\s+me))")
# "send this to Trishy", "can you forward that along to mom", "share this with dad",
# "send this" alone. The pointer must END or lead into a destination: in
# "text mom that I'm late" the "that" opens the message itself.
_POINTER_THEN_DEST = re.compile(
    rf"\b{_VERB}(?:\s+(?:it\s+)?(?:over|along|on))?\s+{_THING}"
    rf"(?:\s+(?:over|along|on))?(?=\s*(?:to|with|over\s+to|via|by|through|on|please|[.!?]|$))", re.I)
# "text Trishy this", "send mom the above": verb, one or two name words, pointer, end.
_DEST_THEN_POINTER = re.compile(
    rf"\b{_VERB}\s+(?!me\b)[\w'’.-]+(?:\s+[\w'’.-]+)?\s+{_THING}\s*[.!?]*\s*$", re.I)
_OWN_BODY = re.compile(r"[:\"“”]|\b(?:saying|that\s+says|and\s+(?:say|tell|add|ask|write))\b", re.I)

# Harbor's answer that offers a draft of its own ("Want me to send it?").
_DRAFT_OFFER = re.compile(
    r"\b(?:want\s+me\s+to|should\s+i|shall\s+i|would\s+you\s+like\s+me\s+to|ready\s+to\s+send|"
    r"here(?:'s|’s|\s+is)\s+(?:a|the|your)\s+draft)\b[^?]*\b(?:send|text|email|draft)\b", re.I)
# Closing lines that speak to the user, not to whoever gets the message.
_CLOSING_OFFER = re.compile(
    r"^\s*(?:i\s+hope\b|let\s+me\s+know\b|would\s+you\s+like\b|want\s+me\s+to\b|"
    r"do\s+you\s+want\s+me\b|if\s+you(?:'d|’d|\s+would)\s+like\b|feel\s+free\b|"
    r"is\s+there\s+anything\b|anything\s+else\b)", re.I)


def points_at_answer(prompt: str) -> bool:
    """True when the prompt sends "this" (Harbor's answer) somewhere."""
    text = (prompt or "").strip()
    if not text or _OWN_BODY.search(text) or len(text.split()) > _MAX_POINTER_WORDS:
        return False
    return bool(_POINTER_THEN_DEST.search(text) or _DEST_THEN_POINTER.search(text))


def _short_answer(prompt: str) -> bool:
    text = (prompt or "").strip()
    return bool(text) and "?" not in text and len(text.split()) <= _MAX_SHORT_ANSWER_WORDS


def _asks(reply: str) -> bool:
    return "?" in (reply or "")[-300:]


def for_text(answer: str) -> str:
    """Harbor's markdown answer as something readable in Messages or Mail."""
    lines = []
    for line in (answer or "").replace("\r\n", "\n").split("\n"):
        line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)            # headings
        line = re.sub(r"^(\s*)[*+-]\s+", r"\1- ", line)           # bullets
        line = re.sub(r"(\*\*|__)(.+?)\1", r"\2", line)           # bold
        line = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"\1", line)  # italics
        line = re.sub(r"`([^`]*)`", r"\1", line)
        lines.append(line.rstrip())
    paragraphs = [p.strip("\n") for p in re.split(r"\n\s*\n", "\n".join(lines)) if p.strip()]
    while len(paragraphs) > 1 and _CLOSING_OFFER.match(paragraphs[-1]):
        paragraphs.pop()
    return "\n\n".join(paragraphs).strip()


def referent(exchanges: list[tuple[str, str]], prompt: str) -> str | None:
    """The answer "this" points at for the current prompt, ready to send, or None.

    exchanges: the session's completed (user, assistant) pairs, oldest first,
    not including the current prompt. A turn is in the send chain when it
    points at an answer, or when it is a short reply to Harbor's question
    about a turn that was ("Trishy or the family group?" -> "just Trishy").
    The referent is Harbor's answer just before the chain began.
    """
    exchanges = [(str(u or ""), str(a or "")) for u, a in exchanges][-(MAX_CHAIN + 1):]
    chain = []
    for i, (user, _) in enumerate(exchanges):
        prev = chain[-1] if chain else False
        reply_before = exchanges[i - 1][1] if i else ""
        chain.append(points_at_answer(user) or (prev and _short_answer(user) and _asks(reply_before)))
    last_reply = exchanges[-1][1] if exchanges else ""
    now = points_at_answer(prompt) or (bool(chain) and chain[-1]
                                        and _short_answer(prompt) and _asks(last_reply))
    if not now:
        return None
    start = len(exchanges)
    while start > 0 and chain[start - 1]:
        start -= 1
    if start == 0 or len(exchanges) - start + 1 > MAX_CHAIN:
        return None
    answer = exchanges[start - 1][1]
    if _DRAFT_OFFER.search(answer[-400:]):
        return None
    text = for_text(answer)
    return text if _MIN_REFERENT <= len(text) <= _MAX_REFERENT else None


def bindings(text: str) -> dict[str, dict]:
    """run_agent tool_argument_bindings that make every send carry `text`."""
    return {tool: {field: text} for tool, field in SEND_TOOLS.items()}


def system_message() -> dict:
    return {"role": "system", "content": (
        "The user wants to send your earlier answer (\"this\") to someone. Harbor fills in that "
        "answer as the message text itself, so do not write a new message or a note about the "
        "request. Work out only the recipient (ask one short question if it is unclear), then "
        "call the send tool; the user confirms the text on a card.")}
