"""A reply that says Harbor did something in an app when no tool ran this turn.

Live test 2026-12-19 (real E4B, TextEdit in front): after a few instant app-control
turns, whose stored receipts read "Typed in TextEdit." and "Chose File > New in
TextEdit.", the main model answered later orders with a receipt of its own and no
tool call: "Made the selected text bold in TextEdit." and "Called use_app with ...".
Nothing had run. service/agent/loop.py checks every final reply of a turn that
offered use_app and called no tool with `claims_app_action`; if the person's message
was an order (`is_order`), use_app runs once with their own words, through the
normal policy, card and audit path, and otherwise the reply becomes `NOT_DONE`.
"""
from __future__ import annotations

import re
from typing import Callable, Iterable

NOT_DONE = "I didn't do that in the app, so nothing was changed there."

# Any mention of the tool itself: the person never reads a tool's name in an answer.
_TOOL_NAME = re.compile(r"\buse_app\b", re.I)
# use_app's receipt vocabulary (service/screen/say.py past tense, tools.result_text)
# and its near forms, at the start of a sentence or after "I", "I've", "I have".
_VERBS = (r"typed|chose|chosen|opened|pressed|clicked|selected|made|turned|set|sorted|exported|printed|"
          r"duplicated|zoomed|inserted|created|added|bolded|italici[sz]ed|underlined|cent(?:er|re)d|"
          r"switched|shuffled|applied|formatted|saved|undid|undone|redid|checked|unchecked|entered|"
          r"filled|scrolled|renamed|changed|picked|toggled")
_RECEIPT = re.compile(
    rf"^(?:(?:ok(?:ay)?|done|sure|great|alright)[,!.:]?\s+)?"
    rf"(?:i\s+(?:have\s+|'ve\s+|’ve\s+)?|i've\s+|i’ve\s+)?(?:just\s+|now\s+|also\s+)?(?:{_VERBS})\b"
    rf"(?P<rest>[^\n]*)", re.I)
# "... has been made bold in TextEdit", "The ruler is now shown in TextEdit".
_PASSIVE = re.compile(rf"\b(?:has|have)\s+been\s+(?:{_VERBS})\b(?P<rest>[^\n]*)", re.I)
_IN_APP = re.compile(r"\bin\s+(?:the\s+)?(?P<app>[\w.+&'’-]+(?:\s+[\w.+&'’-]+){0,2})", re.I)
_GENERIC_PLACES = ("this app", "the app", "this document", "the document", "your document", "the window",
                   "this window", "the app in front")


def _sentences(text: str) -> list[str]:
    plain = re.sub(r"[*_`#>]+", "", str(text or ""))
    return [s.strip(" -•\t") for s in re.split(r"(?<=[.!?])\s+|\n+", plain) if s.strip(" -•\t")]


def _names_an_app(rest: str, known: Callable[[], Iterable[str]] | Iterable[str] | None) -> bool:
    lowered = " ".join(rest.lower().split())
    if any(f"in {place}" in lowered for place in _GENERIC_PLACES):
        return True
    hits = list(_IN_APP.finditer(rest))
    if not hits or known is None:
        return False
    from service.router.instant import _resolve_bound
    names = (known() if callable(known) else known) or ()
    for hit in hits:
        words = hit.group("app").split()
        for n in (3, 2, 1):
            if len(words) >= n and _resolve_bound(" ".join(words[:n]), names) is not None:
                return True
    return False


def claims_app_action(text: str, known_apps: Callable[[], Iterable[str]] | Iterable[str] | None) -> bool:
    """`text` says an app action was done or use_app was called: a sentence that names
    use_app, or one that opens with a receipt verb (or says "has been <verb>") and
    places it "in" an installed app or "in this app/the document". Advice ("You can
    make it bold from the Format menu in TextEdit.") and talk about an app ("TextEdit
    can do that") are not claims. Installed names are read only when a sentence
    already has the receipt shape."""
    if _TOOL_NAME.search(text or ""):
        return True
    for sentence in _sentences(text):
        m = _RECEIPT.match(sentence) or _PASSIVE.search(sentence)
        if m and _names_an_app(m.group("rest"), known_apps):
            return True
    return False


def is_order(prompt: str) -> bool:
    """The person's message is one plain order: not a question, a how-to, a negation,
    a condition or two requests (the instant route's own filters)."""
    from service.router import instant
    trimmed = instant._trim(prompt)
    if trimmed is None:
        return False
    core = trimmed[0]
    return instant._plain_command(core) and not instant._HOW_TO.search(instant._mask_quotes(core))
