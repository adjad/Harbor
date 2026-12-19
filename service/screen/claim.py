"""A main-model reply that says Harbor did something in an app when no tool ran.

Live test 2026-12-19 (real E4B, TextEdit in front): after a few instant app-control
turns, whose stored receipts read "Typed in TextEdit." and "Chose File > New in
TextEdit.", the main model answered later orders with a receipt of its own and no
tool call: "Made the selected text bold in TextEdit." and "Called use_app with ...".
Nothing had run.

Review 9 narrowed what the host does about it (service/agent/loop.py):

- The host runs use_app only for `instant_order`: a message that would itself take
  the instant route to use_app if Harbor had not spoken yet (the real
  `instant.match`, on a turn the instant route's own `turn_allows` gate admits,
  with the instant route's own `conversation`, or `conversation=False` only when
  Harbor's last turn was an app-control turn: its stored tool digest names use_app). It runs exactly that match (its task text, its app
  binding, its reply), and only when the reply `says_done` and neither asks back nor
  says it can't.
- For every other message the host never acts and no receipt check replaces the
  reply: written answers ("- Added dark mode in the app", "Created pivot-table
  dashboards in Excel ...") read exactly like a receipt, so any receipt test there
  would eat them. The one exception is `names_the_tool`: a reply that names use_app
  is never shown; it becomes `NOT_DONE` after the turn's other guards have run.
"""
from __future__ import annotations

import re
from typing import Callable, Iterable

NOT_DONE = "I didn't do that in the app, so nothing was changed there."

# Any mention of the tool itself: the person never reads a tool's name in an answer.
_TOOL_NAME = re.compile(r"\buse_app\b", re.I)


def names_the_tool(text: str) -> bool:
    """The reply names the use_app tool ("Called use_app with ...", "use_app(task=...)")."""
    return bool(_TOOL_NAME.search(text or ""))


def instant_order(prompt: str, *, tools: Iterable[str],
                  known_apps: Callable[[], Iterable[str]] | Iterable[str] | None,
                  conversation: bool = False):
    """The instant route's own use_app match for `prompt`, or None. `conversation` is
    the instant route's own: Harbor has spoken in this chat. The caller passes False
    only right after an app-control turn (its stored tool digest names use_app). `tools` are the tools this turn may use; a
    message the instant route gives another tool ("mute", "open Safari") is None.
    The caller checks the instant route's turn gate (instant.turn_allows)."""
    from service.router import instant
    found = instant.match(prompt, tools=set(tools), app_control=True, known_apps=known_apps,
                          conversation=conversation)
    if found is None or found.tool != "use_app" or found.then is not None:
        return None
    if not str((found.args or {}).get("task") or "").strip():
        return None
    return found


# --- the success test, used only for an instant_order ------------------------------

# Past-tense verbs of an app action, at the start of a sentence or after "I", "I've".
_VERBS = (r"typed|chose|chosen|opened|closed|pressed|clicked|selected|made|turned|set|sorted|exported|"
          r"printed|duplicated|zoomed|inserted|created|added|bolded|italici[sz]ed|underlined|cent(?:er|re)d|"
          r"switched|shuffled|applied|formatted|saved|undid|undone|redid|checked|unchecked|entered|"
          r"filled|scrolled|renamed|changed|picked|toggled|deleted|removed|moved|copied|pasted|"
          r"struck|enabled|disabled|started|did|done|finished|completed")
_RECEIPT = re.compile(
    rf"^(?:(?:ok(?:ay)?|done|sure|great|alright|all\s+set)[,!.:—–-]*\s+)?(?:successfully\s+)?"
    rf"(?:i\s+(?:have\s+|'ve\s+|’ve\s+)?|i've\s+|i’ve\s+)?(?:just\s+|now\s+|also\s+|successfully\s+)?"
    rf"(?:{_VERBS})\b", re.I)
_DONE_SHAPES = re.compile(
    rf"\b(?:has|have)\s+been\s+(?:\w+\s+)?(?:{_VERBS}|\w+ed)\b"          # "has been bolded", "has been made bold"
    r"|\b(?:is|are)\s+(?:now\s+)?(?:on|off|open|bold|italic|underlined|cent(?:er|re)d|sorted|"
    r"shuffling|repeating|playing|printed|exported|selected|closed|done|ready)\b"
    r"|\b(?:is|are)\s+now\b"                                          # "Your text in TextEdit is now bold."
    r"|^(?:done|all\s+set|finished)\b", re.I)                         # "Done — the new document is open ..."
# Asking back or saying it can't: the reply is kept and nothing runs.
_ASKS_BACK = re.compile(r"\?\s*$|\bwhich\b[^.!]*\?", re.I)
_CANT = re.compile(
    r"\b(?:can(?:no|')t|can\s+not|can’t|couldn(?:'|’)t|could\s+not|unable|not\s+able|won(?:'|’)t|"
    r"don(?:'|’)t\s+have|didn(?:'|’)t|did\s+not|wasn(?:'|’)t|was\s+not|no\s+access|not\s+allowed)\b", re.I)


def _sentences(text: str) -> list[str]:
    plain = re.sub(r"[*_`#>]+", "", str(text or ""))
    return [s.strip(" -•\t") for s in re.split(r"(?<=[.!?])\s+|\n+", plain) if s.strip(" -•\t")]


def asks_back_or_cant(text: str) -> bool:
    plain = " ".join(str(text or "").split())
    return bool(_ASKS_BACK.search(plain) or _CANT.search(plain))


def says_done(text: str) -> bool:
    """For a message that is an instant_order only: the reply says the action was
    done ("Made the selected text bold in TextEdit.", "Bold is now on for the selected
    text in TextEdit.", "Done — the new document is open in TextEdit.", "I bolded it
    for you.", "The text has been bolded.", "I closed the window in TextEdit.") or
    names use_app, and neither asks back nor says it can't. Too wide for any other
    message: never used on one."""
    if names_the_tool(text):
        return True
    if asks_back_or_cant(text):
        return False
    return any(_RECEIPT.match(s) or _DONE_SHAPES.search(s) for s in _sentences(text))
