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
  offering or presenting a draft ("Want me to send it?", 'You could say: "..."');
  the model handles that draft.
- Only a pointer, never a new body: a request that says what to write or adds
  to it ("send this to mom: running late", "... with a note", "..., she'll love
  it", quotes, more than a dozen words) is left alone.
- Short-lived: a clarification chain of at most MAX_CHAIN turns, and each
  link is a short reply naming a recipient to Harbor's own question about who
  or how to send. "no", "never mind", "what's the weather", "tell her hi" and
  any reply after Harbor reported the send end it. After an open "Who should I
  send it to?" the reply cannot be found in the question, so it is taken only
  when it is one of the user's saved contacts or a relation word ("mom"); a
  question that also asks about the content takes no such reply.
- Never a question: an answer that ends by asking something is not sent on.
"""
from __future__ import annotations

import re

MAX_CHAIN = 4             # user turns from the pointing request to now
_MIN_REFERENT = 40        # shorter answers are not worth sending as "this"
_MAX_REFERENT = 6000      # a longer one is left to the model
_MAX_POINTER_WORDS = 12
_MAX_SHORT_ANSWER_WORDS = 6

SEND_TOOLS = {"send_message": ("text",), "draft_message": ("text",),
              "send_email": ("body",), "draft_email": ("body",),
              "schedule_send": ("body", "text")}

_VERB = r"(?:send|text|forward|fwd|share|message|msg|email|e-mail|mail|shoot|imessage)"
# "pass" and "drop" also decline ("I'll pass on that", "drop it"): they point
# only when a destination follows ("pass this along to Sam", "drop this in the chat").
_PASS_DROP = r"(?:pass|drop)"
_THING = (r"(?:this|that|these|those|the\s+above|all\s+(?:of\s+)?(?:this|that)|"
          r"(?:this|that|the|your)\s+(?:list|plan|schedule|summary|answer|reply|rundown|breakdown|recap|info|agenda)|"
          r"what\s+you\s+(?:just\s+)?(?:said|wrote|sent|told\s+me|gave\s+me))")
# "send this to Trishy", "can you forward that along to mom", "share this with dad",
# "send this" alone. The pointer must END or lead into a destination: in
# "text mom that I'm late" the "that" opens the message itself.
_POINTER_THEN_DEST = re.compile(
    rf"\b{_VERB}(?:\s+(?:it\s+)?(?:over|along|on))?\s+{_THING}"
    rf"(?:\s+(?:over|along|on))?(?=\s*(?:to|with|over\s+to|via|by|through|on|please|[.!?]|$))", re.I)
_PASS_DROP_THEN_DEST = re.compile(
    rf"\b{_PASS_DROP}(?:\s+(?:it\s+)?(?:over|along|on))?\s+{_THING}"
    rf"(?:\s+(?:over|along|on))?(?=\s+(?:to|over\s+to|in|into|via)\b)", re.I)
# "text Trishy this", "send mom the above": verb, one or two name words, pointer, end.
_DEST_THEN_POINTER = re.compile(
    rf"\b{_VERB}\s+(?!me\b)[\w'’.-]+(?:\s+[\w'’.-]+)?\s+{_THING}\s*[.!?]*\s*$", re.I)
# The user says what to write, or adds to it: the model writes that message.
_OWN_BODY = re.compile(
    r"[:\"“”]|,\s*(?!please\b)\w|\b(?:saying|that\s+says|and\s+(?:say|tell|add|ask|write|mention|let))\b|"
    r"\bwith\s+(?:a|an|the|my|this|some)?\s*(?:note|message|subject|comment|line|caption|title|intro)\b", re.I)
# A short reply that is not a recipient: it declines, moves on, or dictates.
_NOT_A_RECIPIENT = re.compile(
    r"\b(?:no|nope|nah|cancel|stop|don['’]?t|do\s+not|never\s*mind|nvm|forget|actually|instead|"
    r"thanks|thank\s+you|wait|hold|later|what|how|why|when|where|tell|say|ask|write|mention|let)\b", re.I)
# A reply that names a recipient: "just Trishy", "Robin Park", "the family
# group", "text", an address or a number. Its words must be ones Harbor's own
# question offered, and every one a name (capitalised there), a group word or a
# number, so "just the meetings", "keep it short", "only the AM items" and
# "Monday" are answers about the message, not a person.
_LEAD = re.compile(r"^(?:(?:just|only|to|the|my|our|send\s+(?:it\s+)?to)\s+)+", re.I)
_CHANNEL = r"(?:text|texts|message|messages|imessage|sms|email|e-mail|mail)"
_GROUP_WORDS = {"group", "family", "chat", "of", "the"}
_NOT_NAMES = {
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "am", "pm", "today", "tomorrow", "tonight",
    "morning", "afternoon", "evening", "full", "short", "all", "both", "none", "everything"}
# An open question about who gets it ("Who should I send it to?", "Who's it
# for?", "Which contact?"): the reply's name cannot be in the question, so it is
# accepted when it reads as a name and nothing else.
_WHO_QUESTION = re.compile(
    r"\bwho(?:m)?\b(?:(?!\?).){0,60}\b(?:send|text|message|email|e-mail|forward|share|go|to|for)\b"
    r"|\bwho(?:['’]s|\s+is)\s+(?:it|this|that)\s+for\b"
    r"|\bwhich\s+(?:contact|person|recipient)\b"
    r"|\b(?:send|text|message|email|forward|share)\s+(?:it|this|that)\s+to\s+who(?:m)?\b", re.I)
# Words a person's name can be, lower case or not.
_RELATIONS = {"mom", "mum", "mother", "dad", "father", "mama", "papa", "sister", "brother", "sis",
              "bro", "wife", "husband", "partner", "grandma", "grandpa", "nana", "aunt", "uncle",
              "cousin", "boss", "roommate", "son", "daughter"}
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\+?[\d(][\d ()./-]{6,}\d")
# Harbor already reported the send's outcome: the chain is over.
_SEND_OUTCOME = re.compile(r"\b(?:sent|didn['’]?t\s+send|did\s+not\s+send|not\s+sent|scheduled|cancel(?:l)?ed)\b", re.I)
# Inside Harbor's question the bare participle may only offer the send ("Should
# this be sent to ...?", "Who would you like this sent to?"): no outcome then.
_OFFERED_BEFORE = re.compile(
    r"\b(?:be|get|it|this|that|them|these|those|want|like|or)\s+(?:\w+\s+)?$", re.I)
_OFFERED_AFTER = re.compile(r"^\s+to\s+who(?:m)?\b", re.I)

# Harbor's answer that offers a draft of its own ("Want me to send it?").
_DRAFT_OFFER = re.compile(
    r"\b(?:want\s+me\s+to|should\s+i|shall\s+i|would\s+you\s+like\s+me\s+to|ready\s+to\s+send|"
    r"here(?:'s|’s|\s+is)\s+(?:a|the|your)\s+draft)\b[^?]*\b(?:send|text|email|draft)\b", re.I)
# Harbor's answer that opens by presenting a message for the user to send, with
# no closing offer: 'You could say: "..."', "Here's a message you could send Sam:".
_DRAFT_LEAD = re.compile(
    r"(?:\byou\s+(?:could|can|might|may)\s+(?:say|send|write|text|reply|tell|put|try|use)\b"
    r"|\bhere(?:'s|’s|\s+is)\s+(?:a|an|the|your|one|some)\s+(?:\w+\s+){0,2}?"
    r"(?:draft|message|text|note|reply|response|version|wording)\b"
    r"|\bsomething\s+like\b)[^\n.!?]*?[:\"“]", re.I)
# One quoted span that is most of the answer is a message to send, not the answer.
_QUOTED = re.compile(r"[\"“]([^\"“”\n]{20,})[\"”]")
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
    return bool(_POINTER_THEN_DEST.search(text) or _DEST_THEN_POINTER.search(text)
                or _PASS_DROP_THEN_DEST.search(text))


def _short_answer(prompt: str) -> bool:
    """A reply that can only be naming who (or how) to send to."""
    text = (prompt or "").strip()
    return (bool(text) and "?" not in text and len(text.split()) <= _MAX_SHORT_ANSWER_WORDS
            and not _OWN_BODY.search(text) and not _NOT_A_RECIPIENT.search(text))


def _asks(reply: str) -> bool:
    """Harbor's reply ends by asking something, with no send outcome reported."""
    reply = reply or ""
    end = reply.rfind("?")
    if not (end >= len(reply) - 300 and end >= 0):
        return False
    # The final question: after the last sentence end before its "?".
    start = max(reply.rfind(c, 0, end) for c in ".!?\n") + 1
    if _SEND_OUTCOME.search(reply[:start]) or _SEND_OUTCOME.search(reply[end + 1:]):
        return False
    question = reply[start:end]
    for found in _SEND_OUTCOME.finditer(question):
        offered = (found.group().lower() in {"sent", "scheduled", "canceled", "cancelled"}
                   and (_OFFERED_BEFORE.search(question[:found.start()])
                        or _OFFERED_AFTER.match(question[found.end():])))
        if not offered:
            return False
    return True


def _names_recipient(prompt: str, question: str) -> bool:
    """The short reply is one of the recipients Harbor's question offered."""
    text = re.sub(r"[\s,]+please$", "", (prompt or "").strip().rstrip(".!"), flags=re.I).strip()
    if not _short_answer(text) or not _asks(question):
        return False
    if _ADDRESS.fullmatch(text):
        return True
    core = _LEAD.sub("", text).strip()
    asked = re.sub(r"[*_`]", "", question)
    if re.fullmatch(_CHANNEL, core, re.I):
        return bool(re.search(rf"\b{_CHANNEL}\b", asked, re.I))
    found = re.search(rf"(?<![\w]){re.escape(core)}(?![\w])", asked, re.I) if core else None
    # "Should I add the Standup too?" -> "Standup" is about the message.
    about_content = re.search(r"\b(?:add|include|keep|drop|leave|remove|mention|put|skip|cut)\b", asked, re.I)
    if found and not (about_content and not _WHO_QUESTION.search(asked)):
        words = re.findall(r"[\w'’.-]+", found.group())
        if (not any(w.lower() in _NOT_NAMES for w in words)
                and all(w[0].isupper() or w[0].isdigit() or w.lower() in _GROUP_WORDS
                        or w.lower() in _RELATIONS for w in words)
                and any(w[0].isupper() or w.lower() == "group" or w.lower() in _RELATIONS
                        for w in words)):
            return True
    return _open_who_answer(core, asked)


def _open_who_answer(core: str, asked: str) -> bool:
    """A recipient given to an open "who should get it?" question that offered
    none: a relation word on its own ("mom", "my sister") or one of the user's
    saved contacts, matched on whole words. Anything else ("not now", "open
    Safari", "add lunch", "hi mom") is not a recipient."""
    # Only the final question, and only when it asks about nothing else.
    last = re.split(r"(?<=[.!?\n])\s+", asked.strip().rstrip("?").strip())[-1]
    if not _WHO_QUESTION.search(last + "?") or re.search(r"\b(?:and|also|or)\b", last, re.I):
        return False
    words = core.split()
    if not 1 <= len(words) <= 3 or not all(re.fullmatch(r"[A-Za-z][A-Za-z'’.-]*", w) for w in words):
        return False
    if len(words) == 1 and words[0].lower() in _RELATIONS:
        return True
    return _is_saved_contact(core)


def _is_saved_contact(name: str) -> bool:
    try:
        from service.tools import imessage_tools
        found = imessage_tools.find_contacts(name)
        aliases = imessage_tools._contact_aliases  # nickname, organization, ...
    except Exception:  # noqa: BLE001 - no contacts: not a recipient we can vouch for
        return False
    whole = re.compile(rf"(?<![\w]){re.escape(name.strip())}(?![\w])", re.I)
    return any(whole.search(n) for c in found
               for n in [str(c.get("name") or ""), *aliases.get(str(c.get("name") or "").lower(), [])])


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
        chain.append(points_at_answer(user) or (prev and _names_recipient(user, reply_before)))
    last_reply = exchanges[-1][1] if exchanges else ""
    now = points_at_answer(prompt) or (bool(chain) and chain[-1]
                                        and _names_recipient(prompt, last_reply))
    if not now:
        return None
    start = len(exchanges)
    while start > 0 and chain[start - 1]:
        start -= 1
    if start == 0 or len(exchanges) - start + 1 > MAX_CHAIN:
        return None
    answer = exchanges[start - 1][1]
    if _DRAFT_OFFER.search(answer[-400:]) or _DRAFT_LEAD.search(answer[:300]):
        return None
    if any(len(q.group(1)) * 2 >= len(answer.strip()) for q in _QUOTED.finditer(answer)):
        return None
    text = for_text(answer)
    if text.endswith("?"):
        return None  # Harbor's own question is not something to send on
    return text if _MIN_REFERENT <= len(text) <= _MAX_REFERENT else None


def bindings(text: str) -> dict[str, dict]:
    """run_agent tool_argument_bindings that make every send carry `text`."""
    return {tool: {field: text for field in fields} for tool, fields in SEND_TOOLS.items()}


def system_message() -> dict:
    return {"role": "system", "content": (
        "The user wants to send your earlier answer (\"this\") to someone. Harbor fills in that "
        "answer as the message text itself, so do not write a new message or a note about the "
        "request. Work out only the recipient (ask one short question if it is unclear), then "
        "call the send tool; the user confirms the text on a card.")}
