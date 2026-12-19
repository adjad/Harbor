"""One line per email for the Brief's Emails tab: what it is about or asks.

Pure string work, no I/O, no model call. A thread's `gist` is built once per
cycle in cycle._threads (where the item is at hand) and kept with the thread;
cycle._served_thread backfills one from the stored summary and title for a
thread written before the field existed.

The rules, in order (thread_gist):
1. A withheld, sensitive or critical item: only what its vetted reading already
   shows (withheld: "Details withheld."; critical: its fixed safe title). Never
   the body.
2. A real model summary (triage's, not a code-built stand-in: no `fallback`,
   `neutral`, `withheld`, `add_only` or `critical` flag, and not a sentence
   triage.template_summary builds): its first sentence, the sender's
   attribution taken off the front ("Sam emailed you about …", "Sam wants …").
3. Otherwise (no model, a light cycle, a stand-in summary): the cleaned subject
   plus the first meaningful sentence of the item's display-redacted lines,
   preferring the newest incoming message. Boilerplate, greetings, sign-offs,
   quoted lines, bare links and a repeat of the subject are skipped. If that
   first meaningful sentence trips a privacy guard (an identifier, a credential,
   an address, a link or a phone number), or any shown line carries one of
   Harbor's own privacy masks or stand-ins (the body was redacted), the
   subject stands alone.
   Joining: the sentence alone when the subject is empty, a stand-in ("new
   email") or already inside the sentence; "Subject: sentence" when it fits the cap; else the sentence alone
   when it fits (it says more than a subject); else the subject alone when it
   has 4 or more words; else the joined text cut to fit.

Every gist is one line, no quote marks, no markdown, no "…" hole in the middle,
and at most HARD_CAP characters (fit): cut at a sentence end, else at a clause
boundary, else at a word with one trailing "…". The cap is len() of the Python
string, i.e. Unicode code points; a cut never splits a user-perceived character
(an emoji ZWJ sequence, a flag pair, a skin tone, a variation selector or a
combining mark stays whole: _grapheme_floor). Sentence ends (_sentence_ends)
skip common abbreviations ("Dr.", "Mon.", "U.S.", "e.g.", "No. 4", initials)
and accept 。！？ with no space after them.
"""
from __future__ import annotations

import re
import unicodedata

from service.proactive import guard, planted

HARD_CAP = 110
# A cut shorter than this keeps too little: the next rule down is tried instead.
_MIN_CUT = 30

_REPLY_PREFIX = re.compile(r"^\s*(?:(?:re|fwd?|fw|aw|sv|wg|tr|res|antw|vs|rv)(?:\[\d+\])?\s*[:：]\s*)+", re.I)
_LIST_TAG = re.compile(r"^\s*\[[^\]\n]{1,60}\]\s*")
_FOLDER_SUFFIX = re.compile(r"\s+·\s+in\s+.*$")
_NO_SUBJECT = re.compile(r"^\(?no subject\)?$", re.I)

_BOILERPLATE = re.compile(
    r"\breplies to this (?:email|message)\b|\breply to this (?:email|message) (?:will|is)\b|"
    r"\bview (?:this|it|the)?\s*(?:email|message|newsletter)?\s*(?:in|on) (?:your |a |the )?(?:web )?browser\b|"
    r"\bunsubscribe\b|\bdo[- ]?not[- ]reply\b|\bno[- ]?reply\b|\bplease do not (?:reply|respond)\b|"
    r"\bthis (?:is an? )?(?:automated|automatic|auto-generated|system[- ]generated) (?:message|email|notification)\b|"
    r"\bthis (?:message|email) (?:was|is) (?:sent )?automatically\b|"
    r"\byou(?:'re| are)? receiv(?:ing|ed) this\b|\byou received this\b|\bthis email was sent to\b|"
    r"\bmanage (?:your )?(?:email |notification )?(?:preferences|settings|subscriptions?)\b|"
    r"\bto stop receiving\b|\bprivacy policy\b|\bclick here\b|\bsent from my (?:iphone|ipad|android|phone)\b|"
    r"\bif you (?:no longer|did not|didn't) (?:wish|want|request|sign)\b|\ball rights reserved\b|"
    + guard.PICTURES_FOOTER + r"|"
    r"^\s*(?:\[forwarded\]|-{2,}\s*forwarded)", re.I)
_GREETING_ONLY = re.compile(
    r"^(?:hi|hello|hey|dear|greetings|good (?:morning|afternoon|evening)|hiya|howdy)\b[^.!?]{0,40}[,!.:]?$", re.I)
_GREETING_LEAD = re.compile(r"^(?:hi|hello|hey|dear|greetings|good (?:morning|afternoon|evening))\b[^,!.:]{0,40}[,!:]\s+",
                            re.I)
_SIGN_OFF = re.compile(r"^(?:thanks|thank you|thx|best|best regards|kind regards|regards|cheers|sincerely|warmly|"
                       r"take care|talk soon|see you)\b[^.!?]{0,30}[,.!]?$", re.I)
_QUOTED = re.compile(r"^\s*(?:>|&gt;)|^\s*on\b.{0,400}\bwrote\s*:?\s*$|^\s*(?:from|sent|to|cc|subject|date)\s*:", re.I)
_BARE_LINK = re.compile(r"^\W*(?:https?://|www\.)\S+\W*$", re.I)
# Harbor's own privacy masks and stand-ins: a sentence carrying one is never a gist.
_MASK = re.compile(r"\[(?:secret |code |number |link details )?omitted\]|\[removed\]|details omitted|"
                   r"details withheld|review (?:the )?original (?:request|message)|requires review", re.I)
# The exact subject stand-ins sources.shown_title writes for a withheld subject ("Sam: new email"),
# one per daily_workspace._PLACEHOLDER_KINDS noun (its leading article dropped; "email" is
# "course update" for school mail). Matched whole, case-folded, after clean_subject drops "Sam:".
_PLACEHOLDER_SUBJECTS = frozenset({
    "new security notice", "new health or safety notice", "new request with a deadline", "new deadline notice",
    "new schedule change", "new possible request", "new request", "new email", "new course update"})
_ELLIPSIS = re.compile(r"\s*(?:…|\.{3,})\s*")
_LINK_MD = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_SENTENCE_MARK = re.compile(r"[.!?](?=\s|$)|[。！？]")
_CLAUSE = re.compile(r", |; | — | – | - |: |[，；：、]")
# Words whose period is an abbreviation's, never a sentence end ("Dr. Vale", "Mon. Oct 5").
_ABBREV_ALWAYS = frozenset(
    "mr mrs ms dr prof st vs mon tue tues wed thu thur thurs fri sat sun "
    "jan feb mar apr jun jul aug sep sept oct nov dec".split())
# Ends a sentence only when a capitalized word follows ("… and so on, etc. Then").
_ABBREV_BEFORE_LOWER = frozenset({"e.g", "i.e", "etc"})
# "a.m." / "p.m.": not an end before a lowercase word or a digit.
_ABBREV_CLOCK = frozenset({"a.m", "p.m"})
_STANDIN = re.compile(r"^(?:.{1,80} emailed(?:: .*| you\.?)|.{1,80} texted (?:you\.?|about .{1,80}|you — .*)|"
                      r"Texts with .{1,80})$", re.I | re.S)
_ATTRIBUTION_VERB = (r"emailed|texted|wrote|sent|messaged|replied|reached out|forwarded|shared|posted|"
                     r"announced|reminded|reminds|asked|asks|is asking|wants|wanted|needs|invited|invites|"
                     r"says|said|told|tells|let you know|is reminding|is inviting|would like|offers|offered|"
                     r"confirmed|confirms|followed up|follows up|requests|requested|notes|noted|mentions|mentioned|"
                     r"shares|updated|updates")
_ABOUT = re.compile(r"^(?:you\s+)?(?:about|regarding|re|on|with)\b\s*:?\s*", re.I)


# --- the one-line shape --------------------------------------------------------


def sanitize(text) -> str:
    """One plain line: links' words kept, markdown, quote marks and any mid-text
    ellipsis gone (the text stops before such a hole), whitespace collapsed.
    Markdown markers go only when paired (**x**, *x*, __x__, _x_, `x`) or at a line
    start ("# Heading", "- item", "* item") or a word's edge; "Lab #4", "#lab" and
    "snake_case" keep theirs. A backtick never stays."""
    text = str(text or "")
    text = _LINK_MD.sub(r"\1", text)
    text = re.sub(r"`+([^`\n]*)`+", r"\1", text)
    text = text.replace("`", "")
    text = re.sub(r"(\*\*|__)(\S(?:[^\n]*?\S)?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(\S(?:[^*\n]*?\S)?)\*(?![\w*])", r"\1", text)
    text = re.sub(r"(?<!\w)_(\S(?:[^_\n]*?\S)?)_(?!\w)", r"\1", text)
    text = re.sub(r"(?m)^[ \t]*(?:#{1,6}|[-*+])[ \t]+", "", text)
    text = re.sub(r"(?<!\S)#{1,6}(?=\s|$)", " ", text)            # a lone "#" or "##"
    text = re.sub(r"(?<!\S)[*_]+|[*_]+(?!\S)", " ", text)           # a marker at a word's edge
    text = re.sub(r"[\"“”„«»]", "", text)
    text = re.sub(r"(?<![A-Za-z])['‘’]|['‘’](?![A-Za-z])", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    parts = [p.strip() for p in _ELLIPSIS.split(text)]
    if len(parts) > 1:
        # A hole ("…") in the text: keep the words before it, else the words after.
        text = parts[0] if len(parts[0].split()) >= 3 or not any(parts[1:]) else next(p for p in parts[1:] if p)
    text = text.strip(" -–—:;,")
    return text


def _sentence_ends(text: str) -> list[int]:
    """Each index just past a sentence's end mark in `text`. A [.!?] counts when
    followed by whitespace or the end, and not by a lowercase word; a period after
    an abbreviation or an initial does not count (the rules on the module's
    abbreviation sets, plus "No." before a digit, "U.S."-style dotted capitals and a
    single capital letter: "J. Vale"). 。！？ count with nothing after them."""
    ends = []
    for m in _SENTENCE_MARK.finditer(text):
        mark, end = m.group(0), m.end()
        if mark in "。！？":
            ends.append(end)
            continue
        after = text[end:].lstrip()
        nxt = after[:1]
        if nxt and nxt.islower():
            continue                              # "… and then. later" is no sentence end
        if mark == ".":
            token = re.split(r"\s", text[:m.start()])[-1].lstrip("([{\"'“‘")
            low = token.casefold()
            if low in _ABBREV_ALWAYS or re.fullmatch(r"[A-Z]", token) or re.fullmatch(r"(?:[A-Z]\.)+[A-Z]", token):
                continue                          # "Dr.", "Mon.", "J.", "U.S."
            if low in _ABBREV_BEFORE_LOWER and nxt and nxt.islower():
                continue
            if low in _ABBREV_CLOCK and nxt and (nxt.islower() or nxt.isdigit()):
                continue
            if low == "no" and nxt.isdigit():
                continue                          # "No. 4"
        ends.append(end)
    return ends


def _extends(ch: str) -> bool:
    """A code point that joins the one before it into one visible character."""
    code = ord(ch)
    return (unicodedata.combining(ch) != 0 or unicodedata.category(ch) in ("Mn", "Me", "Mc")
            or code == 0x200D or 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF
            or 0x1F3FB <= code <= 0x1F3FF or 0xE0020 <= code <= 0xE007F or 0xDC00 <= code <= 0xDFFF)


def _regional(ch: str) -> bool:
    return 0x1F1E6 <= ord(ch) <= 0x1F1FF


def _grapheme_floor(text: str, index: int) -> int:
    """The largest index <= `index` where `text` may be cut without splitting a
    visible character: not before a combining mark, variation selector, skin tone,
    tag or ZWJ, not right after a ZWJ, and not inside a regional-indicator pair."""
    index = max(0, min(index, len(text)))
    while 0 < index < len(text):
        here, before = text[index], text[index - 1]
        if _extends(here) or ord(before) == 0x200D:
            index -= 1
            continue
        if _regional(here) and _regional(before):
            run = 0
            while index - run - 1 >= 0 and _regional(text[index - run - 1]):
                run += 1
            if run % 2:
                index -= 1                        # between the two halves of a flag
                continue
        break
    return index


def _dangling_trim(words: list[str]) -> list[str]:
    while len(words) > 1 and words[-1].strip(",;:-–—(").casefold() in guard._TITLE_DANGLING:
        words.pop()
    return words


def fit(text: str, cap: int = HARD_CAP) -> str:
    """`text` within `cap`: whole when it fits; else cut at the last sentence end,
    else at the last clause boundary, else at a word with one trailing "…"."""
    text = sanitize(text)
    if len(text) <= cap:
        return text
    window = text[:cap + 1]
    ends = [e for e in _sentence_ends(text) if _MIN_CUT <= e <= cap and _grapheme_floor(text, e) == e]
    if ends:
        return text[:ends[-1]].strip()
    clauses = [m.start() for m in _CLAUSE.finditer(window)
               if _MIN_CUT <= m.start() <= cap and _grapheme_floor(text, m.start()) == m.start()]
    if clauses:
        cut = text[:clauses[-1]].rstrip(" ,;:-–—，；：、")
        words = _dangling_trim(cut.split(" "))
        return " ".join(words).rstrip(" ,;:-–—，；：、")
    room = _grapheme_floor(text, cap - 1)
    words = text[:room].split(" ")
    if len(words) > 1 and text[room:room + 1] not in ("", " "):
        words = words[:-1]                      # the last piece was cut mid-word
    words = _dangling_trim(words)
    out = " ".join(words).rstrip(" ,;:-–—.，；：、")
    return out[:_grapheme_floor(out, cap - 1)] + "…"


# --- pieces --------------------------------------------------------------------


def clean_subject(subject, who: str = "") -> str:
    """The subject without reply/forward chains, list tags, the " · in Folder"
    suffix, a leading "Sender:" or the "(no subject)" stand-in."""
    text = re.sub(r"\s+", " ", str(subject or "")).strip()
    text = _FOLDER_SUFFIX.sub("", text)
    for _ in range(6):
        before = text
        text = _REPLY_PREFIX.sub("", text)
        text = _LIST_TAG.sub("", text)
        if text == before:
            break
    who = re.sub(r"\s+", " ", str(who or "")).strip()
    if who and text.casefold().startswith(who.casefold() + ":"):
        text = text[len(who) + 1:].strip()
    if _NO_SUBJECT.match(text):
        return ""
    return sanitize(text)


def _first_sentence(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    ends = _sentence_ends(text)
    return text[:ends[0]].strip() if ends else text


def _cap_first(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


_SAID = re.compile(r"(?:emailed|texted|wrote|messaged|sent(?: you)?(?: an? (?:email|message|note))?|"
                   r"reached out|followed up|replied)(?: to)?(?: you)?\b\s*[:,—-]?\s*", re.I)
_VERB = re.compile(r"(?:" + _ATTRIBUTION_VERB + r")\b", re.I)


def strip_attribution(text: str, who: str = "") -> str:
    """The sentence without the sender in front: "Sam Lee emailed you about the
    trip." → "The trip."; "From Sam: …" → "…"; "Sam wants you to …" → "Wants you to …".

    The sender in front is `who`, any leading run of its words ("Quill Harbor" for
    "Quill Harbor Books"), or the whole `who` with one or two more capitalized words
    after it ("Sam Lee" for "Sam"). Only an attribution verb right after it lets it go, so a
    name that is merely the subject of another sentence stays. The one exception,
    kept from before: the whole `who` or its first word with a possessive ("Sam's
    quiz moved." → "Quiz moved.")."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    text = re.sub(r"^from\s+[^:]{1,60}:\s*", "", text, flags=re.I)
    tokens = re.sub(r"\s+", " ", str(who or "")).strip().split(" ") if str(who or "").strip() else []
    prefixes = [" ".join(tokens[:n]) for n in range(len(tokens), 0, -1)]
    prefixes = [p for p in prefixes if len(p) >= 2]
    for name in prefixes:
        whole = name.casefold() == " ".join(tokens).casefold()
        whole_or_first = whole or name.casefold() == tokens[0].casefold()
        # More capitalized words after the name only for the whole `who` ("Sam" → "Sam Lee").
        extras = ("", r"\s+[A-Z][\w'’.-]*", r"(?:\s+[A-Z][\w'’.-]*){2}") if whole else ("",)
        for extra in extras:
            m = re.match(re.escape(name) + extra + r"(?:'s|’s)?\s+", text, flags=re.I if not extra else 0)
            if not m:
                continue
            rest = text[m.end():]
            said = _SAID.match(rest)
            if said:
                return _cap_first(_ABOUT.sub("", rest[said.end():]).strip())
            if _VERB.match(rest):
                return _cap_first(rest)
            if not extra and whole_or_first and m.group(0).strip().endswith(("'s", "’s")):
                return _cap_first(rest)       # "Sam's quiz moved to Friday." → "Quiz moved to Friday."
    return text


def _privacy_ok(text: str) -> bool:
    """None of the guards the summary path uses trips on the text."""
    from service.proactive import triage
    return not (guard.output_has_pii(text) or guard.has_contact_or_link(text) or guard.source_sensitive(text)
                or triage.has_identifier_value(text) or triage.raw_secret(text) or _MASK.search(text))


def _words(text: str) -> int:
    return len(re.findall(r"[\w']+", text or ""))


def _meaningful(line: str, subject: str) -> str:
    """The line as a gist sentence, or "" when it is boilerplate, a greeting or
    sign-off alone, a quoted line, a bare link, or the subject again."""
    line = re.sub(r"\s+", " ", str(line or "")).strip()
    if not line or _QUOTED.search(line) or _BARE_LINK.match(line) or _BOILERPLATE.search(line):
        return ""
    if _GREETING_ONLY.match(line) or _SIGN_OFF.match(line):
        return ""
    line = _GREETING_LEAD.sub("", line).strip()
    plain = sanitize(line)
    if _words(plain) < 3:
        return ""
    fold = lambda s: re.sub(r"[^\w]+", " ", s.casefold()).strip()  # noqa: E731
    if subject and (fold(plain) == fold(subject) or
                    (fold(subject) in fold(plain) and len(plain) <= len(subject) + 12)):
        return ""
    return _cap_first(line)


def _newest_block(text: str) -> str:
    """The newest incoming message's words in an item's text ("" when unknown)."""
    blocks = re.split(r"\n(?=From [^\n]{1,200}:\n)", "\n" + str(text or ""))
    for block in reversed(blocks):
        head, sep, body = block.strip("\n").partition(":\n")
        if sep and head.startswith("From ") and not head.startswith("From You (the user)"):
            return re.sub(r"\s+", " ", body)
    return ""


def body_sentence(item: dict, subject: str) -> tuple[str, bool]:
    """(the first meaningful sentence of the item's shown lines, whether one was
    found). Found but tripping a privacy guard: ("", True), so the subject stands
    alone. The lines are the display-redacted ones (sources.mail_items `lines`,
    after the subject); the newest incoming message's come first."""
    lines = [str(x) for x in (item.get("lines") or [])]
    if item.get("source") == "mail" and lines and not item.get("digest"):
        lines = lines[1:]                     # lines[0] is the subject itself
    newest = _newest_block(item.get("text") or "")
    squash = lambda s: re.sub(r"\s+", " ", s).strip()  # noqa: E731
    if any(_MASK.search(x) for x in lines):
        return "", True                       # the body was redacted for privacy: none of it is used
    ordered = ([x for x in lines if newest and squash(x) and squash(x) in newest]
               + [x for x in lines if not (newest and squash(x) and squash(x) in newest)])
    for line in ordered:
        sentence = _meaningful(line, subject)
        if not sentence:
            continue
        if not _privacy_ok(line):
            return "", True
        return sanitize(sentence), True
    return "", False


def _join(subject: str, sentence: str) -> str:
    """The deterministic gist from its two pieces (rule 3 in the module docstring)."""
    subject, sentence = sanitize(subject), sanitize(sentence)
    if not sentence:
        return fit(subject)
    if not subject or subject.casefold().rstrip(".") in _PLACEHOLDER_SUBJECTS:
        return fit(sentence)
    fold = lambda s: re.sub(r"[^\w]+", " ", s.casefold()).strip()  # noqa: E731
    if fold(subject) in fold(sentence):
        return fit(sentence)
    joined = subject + (" " if subject[-1:] in ".?!" else ": ") + sentence
    if len(joined) <= HARD_CAP:
        return joined
    if len(sentence) <= HARD_CAP:
        return sentence
    if _words(subject) >= 4:
        return fit(subject)
    return fit(joined)


# --- the thread's gist ---------------------------------------------------------


def is_standin(summary: str, who: str = "") -> bool:
    """A sentence code built in place of a model summary (triage.template_summary,
    triage.withheld_result): "Sam emailed: Subject.", "Sam emailed you.",
    "Texts with Sam.", "Sam texted about the trip.", "… — details withheld."."""
    summary = re.sub(r"\s+", " ", str(summary or "")).strip()
    if not summary:
        return True
    return bool(_MASK.search(summary) or _STANDIN.match(summary))


def model_summary(result: dict, item: dict) -> str:
    """The result's summary when a model wrote it and it was vetted, else ""."""
    if not isinstance(result, dict):
        return ""
    if any(result.get(flag) for flag in ("fallback", "neutral", "withheld", "add_only", "critical", "sensitive",
                                         "redacted")):
        return ""
    summary = str(result.get("summary") or "")
    if is_standin(summary, item.get("who", "")):
        return ""
    try:
        from service.proactive import triage
        if summary.strip() == triage.template_summary(item, result).strip():
            return ""
    except Exception:  # noqa: BLE001 — a stand-in check is best-effort; the regex above holds
        pass
    return summary


def from_summary(summary: str, who: str = "") -> str:
    """The gist of a vetted summary: its first sentence, the sender off the front."""
    sentence = strip_attribution(_first_sentence(summary), who)
    sentence = sanitize(sentence)
    if _words(sentence) < 2 or not _privacy_ok(sentence):
        return ""
    return fit(_cap_first(sentence))


def thread_gist(item: dict, result: dict, *, add_only: bool = False) -> str:
    """The gist for a mail item and its triage reading (rules in the module docstring)."""
    result = result if isinstance(result, dict) else {}
    who = str(item.get("who") or "")
    if result.get("withheld"):
        return "Details withheld."
    if item.get("only_planted"):
        return planted.NOTE
    if result.get("critical") or item.get("critical"):
        return fit(clean_subject(result.get("title") or item.get("title"), who))
    hidden = result.get("sensitive") or item.get("secret")
    if not hidden:
        try:
            from service.proactive import triage
            hidden = triage.withheld(item)
        except Exception:  # noqa: BLE001 — unknown reads as withheld: no body
            hidden = True
    subject = clean_subject(result.get("title") if hidden else (item.get("title") or result.get("title")), who)
    if subject and not _privacy_ok(subject):
        subject = ""
    if hidden:
        # Only what the vetted reading shows; never the body.
        return fit(subject)
    if not add_only:
        summary = model_summary(result, item)
        if summary:
            gist = from_summary(summary, who)
            if gist:
                return gist
    sentence, _found = body_sentence(item, subject)
    return _join(subject, sentence)


def stored_gist(thread: dict) -> str:
    """For a stored thread with no `gist` (written by an older build): from its
    summary and title only, as the body is not at hand."""
    who = str(thread.get("who") or "")
    summary = str(thread.get("summary") or "")
    if "details withheld" in summary.casefold():
        return "Details withheld."
    subject = clean_subject(thread.get("title"), who)
    if subject and not _privacy_ok(subject):
        subject = ""
    if summary and not is_standin(summary, who):
        gist = from_summary(summary, who)
        if gist:
            return gist
    return fit(subject)
