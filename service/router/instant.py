"""Instant commands: requests that need no model at all.

"Volume up", "mute", "pause", "next song", "open Safari" and, with app control
on, "click Export" name one tool call outright. Harbor recognises them here, in
code, runs the same tool the model would have called through the same policy,
card, execution and audit path (agent.loop.run_agent's direct dispatch, with
`instant_reply`), and answers with a short fixed sentence made from the tool's
own result. Nothing reads the ~8,000-token prompt, so a voice request is done in
the time the tool takes.

`match` recognises, and never guesses: the WHOLE utterance must be the command,
once a wake word or politeness ("hey harbor", "please", "can you", "for me",
"thanks") is trimmed. A question, a negation, a condition, a second request or
anything left over means no match, and the model handles the turn as before.
Wrong is far worse than slow.

`match` is pure (no I/O). `installed_app_names` reads the app folders for the
"open X" family; `turn_allows` is the pure check of the turn's state the Ask path
makes before going instant; `run` carries out a match through a dispatcher the
Ask path supplies. HARBOR_INSTANT_COMMANDS=0 turns the whole path off
(`enabled`, read at call time).
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Iterable

# --- the result types --------------------------------------------------------

Reply = Callable[[str, str], str]   # (tool result text, outcome status) -> what Harbor says


@dataclass(frozen=True)
class Then:
    """One follow-up call whose arguments come from the first call's result
    (relative volume: read the level, then set it). `args_from` returns None
    when the first result cannot be used, and nothing more runs."""
    tool: str
    args_from: Callable[[str], dict | None]
    reply: Reply


@dataclass(frozen=True)
class Instant:
    family: str
    tool: str
    args: dict
    reply: Reply
    then: Then | None = None

    @property
    def tools(self) -> tuple[str, ...]:
        return (self.tool,) + ((self.then.tool,) if self.then else ())


# --- the kill switch ---------------------------------------------------------

def enabled() -> bool:
    """On unless HARBOR_INSTANT_COMMANDS is 0/false/no/off. Read at each call."""
    return os.environ.get("HARBOR_INSTANT_COMMANDS", "1").strip().lower() not in {
        "0", "false", "no", "off"}


# --- trimming ----------------------------------------------------------------

# A wake word or politeness in front: "hey harbor", "harbor,", "ok harbor",
# "please", "can you", "could you", "would you", "will you", "just".
_LEAD = re.compile(
    r"^(?:(?:hey|hi|ok(?:ay)?|yo)[\s,]+harbor\b[\s,.:;!-]*|harbor\b[\s,.:;!-]+|"
    r"please\b[\s,]*|just\b\s*|(?P<ask>(?:can|could|would|will)\s+you)\b\s*(?:please\b[\s,]*)?)",
    re.I)
# Politeness behind: "please", "now", "right now", "for me", "thanks", ", Harbor".
# "now" only in lower case and "Harbor" only after a comma, so a button called
# "Send Now" or "Open Harbor" keeps its whole name.
_TRAIL = re.compile(
    r"[\s,]*\b(?:(?i:please|for\s+me|thanks|thank\s+you)|now|right\s+now)$|,\s*(?i:harbor)$")
_PUNCT_END = re.compile(r"[\s.!?…]+$")

_QUOTES = re.compile(r"\"[^\"]*\"|“[^”]*”|'[^']+'(?=\s|$)|‘[^’]*’")


def _mask_quotes(text: str) -> str:
    return _QUOTES.sub(lambda m: "Q" * len(m.group(0)), text)


def _trim(text: str) -> tuple[str, bool] | None:
    """The command itself, and whether it was asked as "can you…". None when a
    question mark ends something that was not asked politely ("mute?")."""
    text = " ".join(str(text or "").replace("\u2019", "'").split())
    if not text or len(text) > 200 or "\n" in text:
        return None
    asked = False
    for _ in range(4):
        m = _LEAD.match(text)
        if not m or not m.group(0):
            break
        asked = asked or bool(m.group("ask"))
        text = text[m.end():]
    question = text.rstrip().endswith("?")
    for _ in range(4):
        before = text
        text = _PUNCT_END.sub("", text)
        text = _TRAIL.sub("", text)
        if text == before:
            break
    text = text.strip(" ,")
    if question and not asked:
        return None
    return (text, asked) if text else None


# --- what never matches ------------------------------------------------------
# Each is checked on the trimmed command with quoted text masked, so a quoted
# button name ("click \"Don't Save\"") is not read for these words.

# A question, however it is asked: "what does the Export button do", "how do I
# mute this", "is it muted", "can I skip", "should I pause".
_QUESTION = re.compile(
    r"^(?:what|what's|whats|why|how|when|where|who|whose|which|is|are|was|were|am|do|does|did|"
    r"have|has|had|should|shall|may|might|must|can|could|would|will|any|isn't|aren't|"
    r"tell\s+me|show\s+me\s+how|explain)\b", re.I)
# A negation anywhere: "don't mute", "do not pause", "never mind", "not now".
# "no" counts only as the first word ("no, pause"), so a button called No can
# still be clicked.
_NEGATION = re.compile(r"\b(?:not|don't|dont|never|nothing|cannot|stop\s+(?!the\s+music\b|music\b|playing\b))\b|"
                       r"n't\b|^no\b", re.I)
# A condition or a time: "when the timer ends, pause", "pause in 5 minutes",
# "mute at 9", "if it's loud turn it down".
_CONDITION = re.compile(
    r"\b(?:if|when|whenever|after|before|once|unless|until|till|while|as\s+soon\s+as|later|"
    r"tonight|tomorrow|today|every|each|again|in\s+\w+\s+(?:seconds?|minutes?|hours?)|at\s+\d)\b",
    re.I)
# Two requests: "mute and lock my screen", "pause, then open Notes".
_SECOND_REQUEST = re.compile(r"[,;:&+]|\b(?:and|then|also|plus|but|or)\b", re.I)


def _plain_command(core: str) -> bool:
    masked = _mask_quotes(core)
    return not (_QUESTION.match(masked) or _NEGATION.search(masked)
                or _CONDITION.search(masked) or _SECOND_REQUEST.search(masked))


# --- numbers -----------------------------------------------------------------

_ONES = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate(
    "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if w != "_"}


def number(text: str) -> int | None:
    """0-100 from digits or words up to one hundred ("thirty five", "thirty-five",
    "a hundred"). None for anything else."""
    t = " ".join(str(text or "").lower().replace("-", " ").split())
    if re.fullmatch(r"\d{1,3}", t):
        n = int(t)
        return n if n <= 100 else None
    if t in {"hundred", "a hundred", "one hundred"}:
        return 100
    if t in _ONES:
        return _ONES[t]
    if t in _TENS:
        return _TENS[t]
    parts = t.split()
    if len(parts) == 2 and parts[0] in _TENS and parts[1] in _ONES and 0 < _ONES[parts[1]] < 10:
        return _TENS[parts[0]] + _ONES[parts[1]]
    return None


_PERCENT = r"(?:\s*%|\s+percent|\s+per\s+cent)?"
_NUMBER_WORDS = r"(?:\d{1,3}|[a-z]+(?:[\s-][a-z]+)??|a\s+hundred|one\s+hundred)"

# --- replies -----------------------------------------------------------------

_EXIT_CODE = re.compile(r"^\(exit code \d+\)\s*", re.I)


def failure_text(result: str, status: str) -> str:
    """What the person reads when the call did not do the thing: the tool's or
    the policy's own words, never a success sentence."""
    text = str(result or "").strip()
    if status == "denied" or "user denied this action" in text.lower():
        if text.startswith("BLOCKED by safety policy:"):
            reason = text.split(":", 1)[1].strip().rstrip(".")
            return f"Not done: {reason}."
        return "Okay, I didn't."
    if not text:
        return "That isn't available right now."
    text = _EXIT_CODE.sub("", text)
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    text = re.sub(r"^error:\s*", "", text, flags=re.I)
    text = " ".join(text.split())[:300].strip()
    if not text:
        return "That didn't work."
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def _when(pattern: str, words: Callable[[re.Match], str]) -> Reply:
    rx = re.compile(pattern, re.I)

    def reply(result: str, status: str) -> str:
        m = rx.fullmatch(str(result or "").strip())
        if status == "succeeded" and m:
            return words(m)
        return failure_text(result, status)
    return reply


_VOLUME_REPLY = _when(r"volume set to (\d{1,3})%", lambda m: f"Volume {int(m.group(1))}%.")
_MEDIA_WORDS = {"play": "Playing.", "pause": "Paused.", "next": "Next track.",
                "previous": "Previous track."}
_MEDIA_REPLY = _when(r"(?:Music|Spotify): (play|pause|next|previous)",
                     lambda m: _MEDIA_WORDS[m.group(1).lower()])


def _mute_reply(state: str) -> Reply:
    word = "muted" if state == "on" else "unmuted"
    return _when(word, lambda m: word.capitalize() + ".")


def _open_reply(result: str, status: str) -> str:
    m = re.fullmatch(r"opened (.+)", str(result or "").strip())
    if status == "succeeded" and m and " with " not in m.group(1):
        return f"Opened {m.group(1).strip()}."
    return failure_text(result, status)


def _app_reply(result: str, status: str) -> str:
    """use_app's own result, lightly cleaned: it already says what it did."""
    text = str(result or "").strip()
    if status not in ("succeeded", "needs_input") or not text or text.startswith("("):
        return failure_text(result, status)
    text = " ".join(text.split())[:300]
    # The leads are for the main model (registry.classify_tool_outcome); the person
    # reads one plain sentence: "Done: turned on Bold in TextEdit." -> "Turned on
    # Bold in TextEdit." "One step taken: " keeps the rest of its sentence, which says
    # the request was not checked as finished.
    for lead in ("Done: ", "One step taken: ", "Needs an answer: "):
        if text.startswith(lead):
            text = text[len(lead):].strip()
            break
    # A question the app-control helper wrote after reading the window keeps its
    # marker, so it is never shown or stored as Harbor's own words.
    marker = "[asked by app control, not by the user]"
    asked = status == "needs_input" and marker in text
    text = text.replace(marker, "").strip()
    if not text:
        return failure_text(result, status)
    if asked:
        return f"{marker} {text[0].upper() + text[1:]}"
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?", ")")) else text + "."


def _current_level(result: str) -> int | None:
    m = re.match(r"volume (\d{1,3})%", str(result or "").strip(), re.I)
    return int(m.group(1)) if m and int(m.group(1)) <= 100 else None


# --- volume ------------------------------------------------------------------
# Must NOT match: "volume of the ocean", "what's the volume", "turn it to 30"
# ("it" could be a timer or a thermostat), "set an alarm volume", a level over
# 100, "turn up the heat", "louder music" (a request for music), "make it pop".

_VOLUME_NOUN = r"(?:the\s+|my\s+)?(?:volume|sound)(?:\s+level)?"
_SET_VOLUME = re.compile(
    rf"(?:(?:set|change|put|turn|bring|make)\s+)?{_VOLUME_NOUN}\s+(?:to\s+|at\s+)?"
    rf"(?P<n>{_NUMBER_WORDS}?){_PERCENT}", re.I)
def _size(n: int) -> str:
    return (rf"(?:\s+(?P<s{n}>a\s+(?:little\s+)?bit|a\s+little|slightly|a\s+lot|a\s+bunch|"
            rf"way\s+more))?")


_UP_DOWN = re.compile(
    r"(?:"
    rf"{_VOLUME_NOUN}\s+(?P<d1>up|down){_size(1)}|"
    rf"turn\s+(?:it|{_VOLUME_NOUN}|the\s+music)\s+(?P<d2>up|down){_size(2)}|"
    rf"turn\s+(?P<d3>up|down)\s+(?:{_VOLUME_NOUN}|the\s+music){_size(3)}|"
    rf"(?P<d4>raise|lower|increase|decrease|reduce)\s+{_VOLUME_NOUN}{_size(4)}|"
    rf"(?:make\s+it\s+)?(?P<s5>a\s+(?:little\s+)?bit|a\s+little|slightly|much|a\s+lot)?\s*"
    r"(?P<d5>louder|quieter|softer)"
    r")", re.I)
_STEP = {"bit": 10, "plain": 20, "lot": 40}


def _step(size: str | None) -> int:
    size = (size or "").lower()
    if not size:
        return _STEP["plain"]
    return _STEP["lot"] if any(w in size for w in ("lot", "bunch", "much", "way")) else _STEP["bit"]


def _volume(core: str, tools: set[str]) -> Instant | None:
    if "mac_set_volume" not in tools:
        return None
    if (m := _SET_VOLUME.fullmatch(core)) and (level := number(m.group("n"))) is not None:
        return Instant("volume", "mac_set_volume", {"level": level}, _VOLUME_REPLY)
    if (m := _UP_DOWN.fullmatch(core)) and "mac_get_volume" in tools:
        word = next(m.group(g) for g in ("d1", "d2", "d3", "d4", "d5") if m.group(g)).lower()
        up = word in {"up", "raise", "increase", "louder"}
        size = next((m.group(f"s{n}") for n in range(1, 6) if m.group(f"s{n}")), None)
        delta = _step(size) * (1 if up else -1)

        def args_from(result: str) -> dict | None:
            level = _current_level(result)
            return None if level is None else {"level": max(0, min(100, level + delta))}
        return Instant("volume", "mac_get_volume", {}, lambda r, s: failure_text(r, s)
                       if s != "succeeded" or _current_level(r) is None else "",
                       then=Then("mac_set_volume", args_from, _VOLUME_REPLY))
    return None


# --- mute --------------------------------------------------------------------
# Must NOT match: "mute Sam", "mute the group chat", "mute notifications",
# "mute this conversation", "unmute me on Zoom" — anything but the Mac's sound.

_MUTE = re.compile(
    r"(?P<verb>mute|unmute)(?:\s+(?:the\s+|my\s+)?(?:sound|volume|audio|speakers?|mac|computer|laptop))?",
    re.I)


def _mute(core: str, tools: set[str]) -> Instant | None:
    if "mac_mute" not in tools or not (m := _MUTE.fullmatch(core)):
        return None
    state = "on" if m.group("verb").lower() == "mute" else "off"
    return Instant("mute", "mac_mute", {"state": state}, _mute_reply(state))


# --- playback ----------------------------------------------------------------
# Must NOT match: "play some jazz", "play Hey Jude", "play a game", "pause the
# timer", "pause the video", "stop" (alone: a timer? a task?), "skip the
# meeting", "skip this step", "next week", "next" or "previous" alone (a next
# step? a next email?), "go back", "play it again".

_PLAYER = r"(?:\s+(?:on|in)\s+(?P<app>spotify|apple\s+music|music)|\s+(?P<app2>spotify))?"
_THING = r"(?:\s+(?:the\s+|this\s+)?(?:music|song|track|playback|tune))?"
_MEDIA = [
    ("pause", re.compile(rf"(?:pause|stop\s+playing|stop(?=\s+(?:the\s+)?music\b)){_THING}{_PLAYER}", re.I)),
    ("play", re.compile(rf"(?:play|resume|unpause|continue\s+playing){_THING}{_PLAYER}", re.I)),
    ("next", re.compile(rf"(?:(?:play\s+(?:the\s+)?)?next\s+(?:song|track|tune)|"
                        rf"skip(?:\s+(?:this|the)\s+(?:song|track)|\s+(?:song|track))?|"
                        rf"skip\s+ahead\s+a\s+(?:song|track)){_PLAYER}", re.I)),
    ("previous", re.compile(rf"(?:(?:play\s+(?:the\s+)?)?previous\s+(?:song|track|tune)|"
                            rf"go\s+back\s+(?:a|one)\s+(?:song|track)|back\s+(?:a|one)\s+(?:song|track)){_PLAYER}",
                            re.I)),
]


def _media(core: str, tools: set[str]) -> Instant | None:
    if "mac_media" not in tools:
        return None
    for action, rx in _MEDIA:
        if (m := rx.fullmatch(core)):
            app = (m.group("app") or m.group("app2") or "").lower()
            args = {"action": action}
            if app == "spotify":
                args["app"] = "spotify"
            elif app:
                args["app"] = "music"
            return Instant("media", "mac_media", args, _MEDIA_REPLY)
    return None


# --- open an app -------------------------------------------------------------
# Must NOT match: "open the pod bay doors", "open my notes" (a read), "open a new
# tab", "open Safari and go to …", "start a timer", "launch the rocket" — the
# name must be exactly an installed app's, and nothing else may follow it.

_OPEN = re.compile(r"(?:open(?:\s+up)?|launch|start|switch\s+to|bring\s+up)\s+(?P<name>.+?)(?:\s+app)?",
                   re.I)


def _app_aliases() -> dict[str, str]:
    try:
        from service.tools.apps import _APP_NAME_ALIASES
        return dict(_APP_NAME_ALIASES)
    except Exception:  # noqa: BLE001 — no aliases still leaves exact names
        return {}


def _resolve_app(spoken: str, known: Iterable[str]) -> str | None:
    by_fold = {" ".join(str(n).split()).casefold(): str(n) for n in known if str(n).strip()}
    wanted = " ".join(spoken.split()).casefold()
    for candidate in (wanted, re.sub(r"^the\s+", "", wanted)):
        if candidate in by_fold:
            return by_fold[candidate]
        alias = _app_aliases().get(candidate)
        if alias and alias.casefold() in by_fold:
            return by_fold[alias.casefold()]
    return None


def _open(core: str, tools: set[str], known_apps) -> Instant | None:
    if "open_app" not in tools or known_apps is None or not (m := _OPEN.fullmatch(core)):
        return None
    # The names may be handed over as a function, called only here: the turn's words
    # are already an "open X" command, so a plain turn never lists the app folders.
    known_apps = known_apps() if callable(known_apps) else known_apps
    if not known_apps:
        return None
    name = _resolve_app(m.group("name"), known_apps)
    if name is None:
        return None
    return Instant("open", "open_app", {"name": name}, _open_reply)


# --- app control (use_app) ---------------------------------------------------
# Only with app control on and use_app offered. The utterance must start with
# an action verb aimed at the screen and name a target that reads like a
# control. Must NOT match: "press release", "press on with the plan", "press
# charges", "hit the road", "hit me up", "push the meeting to 3", "push my
# changes", "choose a name for my cat", "select a restaurant", "check my email",
# "check the weather", "toggle wifi", "toggle dark mode", "type of music",
# "enter the room", "open Safari" (the family above), "scroll" alone.

def _i(pattern: str) -> str:
    """Case-insensitive inside an otherwise case-sensitive pattern."""
    return f"(?i:{pattern})"


_CONTROL_NOUNS = _i(r"button|link|tab|menu|menu\s+item|item|checkbox|check\s+box|box|toggle|switch|"
                    r"field|text\s+field|search\s+field|search\s+box|search\s+bar|icon|option|"
                    r"radio\s+button|pop\s*up|dropdown|drop\s+down|row|cell|entry")
_QUOTED = r"(?:\"[^\"]{1,80}\"|“[^”]{1,80}”|'[^']{1,80}'|‘[^’]{1,80}’)"
_THE = _i(r"the\s+")
# A Title Case name of one to four words ("Export", "Show Sidebar", "Save As").
# Case-sensitive on purpose: it is what tells a control's name from plain words.
_TITLE = r"(?:[A-Z0-9][\w.&'’…-]*(?:\s+(?:[A-Z0-9][\w.&'’…-]*|as|to|of|for|in|on|with|and)){0,3})"
_WORDS = r"(?:[\w.&'’…-]+(?:\s+[\w.&'’…-]+){0,3})"
# A control the request names: quoted text, a Title Case name (with an optional
# "button", "menu"…), or "the <words> button/field/…".
_NAMED = (rf"(?:{_QUOTED}|(?:{_THE})?{_TITLE}(?:\s+{_CONTROL_NOUNS})?|"
          rf"{_THE}[\w'’-]+(?:\s+[\w'’-]+){{0,2}}\s+{_CONTROL_NOUNS})")
_KEYS = _i(r"(?:the\s+)?(?:return|enter|escape|esc|tab|space|space\s*bar|delete|backspace|"
           r"up\s+arrow|down\s+arrow|left\s+arrow|right\s+arrow)(?:\s+key)?")
_FIELD = _i(r"(?:the\s+)?[\w'’ -]{1,40}?\s+(?:field|box|text\s+field|search\s+field|search\s+box|"
            r"search\s+bar|bar)")
# Words that make a "check", "toggle" or "select" a Mac setting or a chore, not
# a control on screen.
_NOT_A_CONTROL = re.compile(
    r"\b(?:wi-?fi|bluetooth|dark\s+mode|light\s+mode|do\s+not\s+disturb|focus|airplane|night\s+shift|"
    r"low\s+power|hotspot|vpn|email|emails|mail|inbox|messages|texts|calendar|weather|news|"
    r"notifications?|battery|reminders?|meeting|deadline|appointment|changes|commit|code|"
    r"restaurant|gift|outfit|password|passcode)\b", re.I)
# "choose a name", "select some photos", "pick one": a matter of taste.
_TASTE = re.compile(r"^\S+\s+(?:on\s+)?(?:a|an|some|any|one|two|three|something|whichever|"
                    r"the\s+best|the\s+right|my|your|me|it|this|that)\b", re.I)
# "press release", "press on", "hit the road", "push back": idioms, not controls.
_IDIOM = re.compile(r"^(?:press\s+(?:release|on\b|ahead|charges|conference)|"
                    r"hit\s+(?:the\s+(?:road|gym|hay|sack|books|spot|ground)|me|it|up)|"
                    r"push\s+(?:back|through|it|on|forward|ahead|up))", re.I)

_APP_CONTROL = [re.compile(p) for p in (
    # click / tap: any short target; these verbs only ever mean the screen.
    rf"{_i(r'(?:double[\s-]?|right[\s-]?)?click|tap')}\s+(?:{_i('on')}\s+)?(?:{_NAMED}|{_WORDS})",
    # press / hit / push: a named control or a key.
    rf"{_i('press|hit|push')}\s+(?:{_i('on')}\s+)?(?:{_KEYS}|{_NAMED})",
    # select / choose / pick: a named control, or "select all".
    rf"{_i('select|choose|pick')}\s+{_NAMED}|{_i(r'select\s+all')}",
    # check / tick / toggle: only a quoted name or a box, switch or option.
    rf"{_i('check|tick|toggle')}\s+(?:{_QUOTED}|{_i(r'(?:the\s+)?[\w&’ -]{1,40}?\s+(?:checkbox|check\s+box|box|switch|toggle|option)')})",
    # uncheck / untick: unambiguous verbs.
    rf"{_i('uncheck|untick')}\s+(?:{_NAMED}|{_WORDS})",
    # type / enter: quoted text, or text into a field.
    rf"{_i('type')}\s+{_QUOTED}(?:\s+{_i('in|into')}\s+{_FIELD})?|"
    rf"{_i('type|enter')}\s+.{{1,120}}?\s+{_i('in|into')}\s+{_FIELD}",
    # fill in: "fill in the Name field with Sam".
    rf"{_i(r'fill\s+in')}\s+{_FIELD}\s+{_i('with')}\s+.{{1,120}}",
    # scroll: a direction or an end.
    _i(r"scroll\s+(?:up|down|left|right)(?:\s+(?:a\s+(?:little\s+)?bit|a\s+lot|more))?"
       r"(?:\s+in\s+(?:the\s+)?[\w'’ -]{1,40})?|"
       r"scroll\s+to\s+the\s+(?:top|bottom)(?:\s+of\s+(?:the\s+)?[\w'’ -]{1,40})?"),
    # a menu by name: "go to the File menu", "open the View menu".
    rf"{_i(r'(?:go\s+to|open|show)\s+the')}\s+(?:{_TITLE}|[a-z]+)\s+{_i('menu')}",
)]
_APP_CONTROL_LEAD = re.compile(
    r"^(?:click|double|right|tap|press|hit|push|select|choose|pick|check|tick|toggle|uncheck|untick|type|"
    r"enter|fill|scroll|go|open|show)\b", re.I)


def _app_control(original: str, tools: set[str], app_control: bool) -> Instant | None:
    if not app_control or "use_app" not in tools:
        return None
    masked = _mask_quotes(original)
    if _NOT_A_CONTROL.search(masked):
        return None
    # A menu path is checked first: an item may be called "What's New".
    if _MENU_PATH.fullmatch(original) or any(rx.fullmatch(original) for rx in _MENU_BY_NAME):
        return Instant("app", "use_app", {"task": original}, _app_reply)
    if _HOW_TO.search(masked):
        return None
    if not _APP_CONTROL_LEAD.match(original) or _TASTE.match(masked) or _IDIOM.match(masked):
        return None
    if any(rx.fullmatch(original) for rx in _APP_CONTROL):
        return Instant("app", "use_app", {"task": original}, _app_reply)
    return None


# --- a menu path -------------------------------------------------------------
# "File > New", "File ▸ New", "File -> Export…", "click File > New", "go to
# Format > Font > Bold", "choose New from the File menu", "in the File menu
# choose New". service/screen/direct.py resolves every one of these with no model.
# A bare path must start at a standard menu-bar title (or say "menu"), so "Boston ->
# New York" or "price > 100" is not one; after a verb any Title Case first part counts
# ("click TextEdit > Settings…", the app's own menu). Must NOT match: "5 > 3",
# "cats > dogs", "home -> work", "Boston -> New York", "is File > New greyed out".

_BAR_TITLES = (r"(?i:apple|file|edit|view|format|window|help|insert|go|history|bookmarks|tools|mailbox|"
               r"message|image|table|arrange|share|controls|song|account|develop)")
_SEP = r"\s*(?:>|▸|→|->)\s*"
_ITEM = r"[A-Za-z0-9][\w.&'’…-]*(?:\s+[\w.&'’…-]+){0,4}"
_MENU_VERB = _i(r"(?:click|choose|select|pick|open|go\s+to|use)(?:\s+on)?")
_MENU_PATH = re.compile(
    rf"(?:{_MENU_VERB}\s+(?:{_THE})?(?:{_BAR_TITLES}|[A-Z][\w.&'’-]*)(?:\s+{_i('menu')})?|"
    rf"(?:{_THE})?{_BAR_TITLES}(?:\s+{_i('menu')})?|"
    rf"(?:{_THE})?[A-Z][\w.&'’-]*\s+{_i('menu')})"
    rf"(?:{_SEP}{_ITEM}){{1,3}}")
_MENU_BY_NAME = [re.compile(p) for p in (
    rf"{_i(r'(?:choose|select|pick|click)')}\s+(?:{_THE})?{_ITEM}\s+{_i(r'(?:from|in)\s+the')}\s+"
    rf"(?:{_BAR_TITLES}|[A-Z][\w.&'’-]*)\s+{_i('menu')}",
    rf"{_i(r'(?:in|from)\s+the')}\s+(?:{_BAR_TITLES}|[A-Z][\w.&'’-]*)\s+{_i('menu')}\s+"
    rf"{_i(r'(?:choose|select|pick|click)')}\s+(?:{_THE})?{_ITEM}",
)]


# --- a request that names the app it is for -----------------------------------
# "make a new document in TextEdit", "sort this by date in Numbers", "export this
# as PDF in Preview": a plain order to do something inside an installed app that has
# no Harbor tool of its own. The app must be installed (the name is checked against
# the app folders, read only for a request of this shape), and Harbor's own tools keep
# their apps: Mail, Messages, Calendar, Reminders, Notes, Contacts, Clock, Finder, the
# web browsers, System Settings, Terminal and Harbor itself never match here. The
# verbs are ones that need no writing from Harbor ("write", "draft", "send", "set"
# and "open" are not among them). Must NOT match: "start a new note called Packing in
# Notes", "add lunch in Calendar", "make a reservation in OpenTable" when it is not
# installed, "create a meeting in Zoom" (a meeting), "make a list in English".

_IN_APP = re.compile(
    r"(?i:make|create|start|add|insert|sort|export|print|duplicate|rename|undo|redo|bold|italicize|"
    r"underline|indent|outdent|align|center|centre|zoom|show|hide|switch|change)\s+.{1,120}?"
    r"\s+(?i:in)\s+(?:(?i:the)\s+)?(?P<app>[A-Z][\w.+&-]*(?:\s+[A-Z0-9][\w.+&-]*){0,2})(?:\s+(?i:app))?"
    # "make a new document in TextEdit using the File menu" (live test step 4): the
    # menu the person names is part of the order, never a second request.
    r"(?:\s+(?i:using|from|with|via)\s+(?i:the)\s+(?:[A-Z][\w]*|(?i:file|edit|format|view|insert|window))"
    r"\s+(?i:menu))?")
TOOL_APPS = frozenset({
    "mail", "messages", "calendar", "reminders", "notes", "contacts", "clock", "finder", "safari",
    "google chrome", "chrome", "firefox", "arc", "microsoft edge", "edge", "brave browser", "brave",
    "opera", "orion", "system settings", "system preferences", "terminal", "iterm", "harbor",
    "facetime", "phone", "maps", "weather", "stocks", "shortcuts", "app store",
    # Messaging apps: Harbor's own tools and rules write and send messages.
    "slack", "whatsapp", "discord", "telegram", "signal",
})
# A question about how to do something asks for words, never an action: "show how to
# add a chart in Numbers", "how do I make a new document in TextEdit".
_HOW_TO = re.compile(r"\b(?:how|why|what|explain|teach|tutorial|steps?\s+(?:to|for))\b", re.I)


# Names people say for apps whose folder is called something else, for binding a
# task to its app. Only installed apps ever bind.
_BIND_ALIASES = {
    "apple music": "Music", "itunes": "Music", "word": "Microsoft Word", "excel": "Microsoft Excel",
    "powerpoint": "Microsoft PowerPoint", "outlook": "Microsoft Outlook", "code": "Visual Studio Code",
    "vs code": "Visual Studio Code", "vscode": "Visual Studio Code", "chrome": "Google Chrome",
}
_IN_WORDS = re.compile(r"\b(?i:in)\s+(?:(?i:the)\s+)?([\w.+&'’-]+(?:\s+[\w.+&'’-]+){0,2})")


def _resolve_bound(spoken: str, known: Iterable[str]) -> str | None:
    spoken = spoken.strip(".,!?;:")
    name = _resolve_app(spoken, known)
    if name is not None:
        return name
    alias = _BIND_ALIASES.get(" ".join(spoken.split()).casefold())
    return _resolve_app(alias, known) if alias else None


def app_named_in(text: str, known_apps) -> str | None:
    """The installed app a task names after "in" ("duplicate this in Photos", "In
    Photos, duplicate this", "make a new document in TextEdit using the File menu",
    "make a copy in Word"), or None. Case does not matter; only installed apps count
    (names or the aliases above). use_app binds such a task to that app
    (service/screen/tools.run): it runs only while that app is in front.
    `known_apps` may be a function, called only when the task says "in" something."""
    trimmed = _trim(text)
    core = trimmed[0] if trimmed else " ".join(str(text or "").split())
    masked = _mask_quotes(core)
    hits = list(_IN_WORDS.finditer(masked))
    shuffle = _SHUFFLE.fullmatch(core)
    if (not hits and not (shuffle and shuffle.group("app"))) or known_apps is None:
        return None
    known = (known_apps() if callable(known_apps) else known_apps) or ()
    if shuffle and shuffle.group("app"):
        return _resolve_bound(shuffle.group("app"), known)
    for hit in hits:
        words = hit.group(1).split()
        for n in (3, 2, 1):
            if len(words) >= n and (name := _resolve_bound(" ".join(words[:n]), known)) is not None:
                return name
    return None


def bound_to(text: str, known_apps) -> tuple[str, ...] | None:
    """The apps a use_app task may run in, or None for the app in front: the app the
    task names, or for a shuffle or repeat that names no player, the players."""
    trimmed = _trim(text)
    core = trimmed[0] if trimmed else " ".join(str(text or "").split())
    shuffle = _SHUFFLE.fullmatch(core)
    if shuffle and not shuffle.group("app"):
        return PLAYERS
    name = app_named_in(text, known_apps)
    return (name, *app_identity(name)) if name else None


def app_identity(name: str) -> tuple[str, ...]:
    """The other names an installed app goes by, read from its Info.plist ("Visual
    Studio Code" is "Code" in front, com.microsoft.VSCode). An app in /Applications or
    /System/Applications (needs an administrator to put there) gives its bundle id,
    CFBundleName and CFBundleDisplayName; an app in ~/Applications, which anything the
    person runs can write, gives its bundle id only, so an app there that calls itself
    "Terminal" or "Finder" never widens what a task may act in (its folder name is
    `name` already). Empty when the app or its plist can't be read."""
    import plistlib
    places = [(d, _ID_AND_NAMES) for d in _APP_DIRS] + [(Path.home() / "Applications", _ID_ONLY)]
    for folder, keys in places:
        plist = folder / f"{name}.app" / "Contents" / "Info.plist"
        try:
            with plist.open("rb") as f:
                info = plistlib.load(f)
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        if not isinstance(info, dict):
            return ()
        return tuple(str(info[k]) for k in keys if isinstance(info.get(k), str) and info[k].strip())
    return ()


_ID_AND_NAMES = ("CFBundleIdentifier", "CFBundleName", "CFBundleDisplayName")
_ID_ONLY = ("CFBundleIdentifier",)


def _in_named_app(original: str, tools: set[str], app_control: bool, known_apps) -> Instant | None:
    if not app_control or "use_app" not in tools or known_apps is None:
        return None
    m = _IN_APP.fullmatch(original)
    if not m or _NOT_A_CONTROL.search(_mask_quotes(original)) or _IDIOM.match(original) \
            or _HOW_TO.search(original):
        return None
    spoken = m.group("app")
    if " ".join(spoken.split()).casefold() in TOOL_APPS:
        return None
    known_apps = known_apps() if callable(known_apps) else known_apps
    name = _resolve_app(spoken, known_apps or ())
    if name is None or name.casefold() in TOOL_APPS:
        return None
    return Instant("app", "use_app", {"task": original}, _app_reply)


# --- an order about what is open in the app in front ---------------------------
# "sort this by date", "export this as a PDF", "make this text bold", "zoom in on this
# document", "select all the text in this document", "insert a table here", "start a
# new note called Packing in this app", "turn on shuffle in Music". A closed list of
# verbs that work on the window, whose object points at what is open there ("this",
# "this document", "the selection", "the selected text") or that end "in this app",
# "in this window", "in this document" or "here". Whole utterance, one clause (the
# never-match checks above already refuse questions, negation, times, "and", commas).
# A bare "this" right after Harbor said something may mean Harbor's own answer, so
# only an order that says "in this app/window" goes instant in a conversation.
# Must NOT match: content work (summarize, translate, rewrite, read, reply, send,
# share, save to notes, remind), Harbor's own data ("sort my reminders by date",
# "export my calendar", "select all my unread emails"), rewriting ("make this sound
# more formal", "make this shorter"), "zoom call", "print statement".

_OBJ = (r"(?:this(?:\s+(?:document|doc|text|window|page|list|table|selection|file|spreadsheet|sheet|"
        r"photo|image|picture|song|playlist|slide|presentation))?|the\s+selection|"
        r"the\s+selected\s+(?:text|words?|cells?|rows?|items?|files?|photos?))")
# Formatting works on text: "make this song bold" or "this slide centered" is not one.
_TEXT_OBJ = (r"(?:this(?:\s+(?:text|paragraph|line|word|words|sentence|heading|title|cell|cells))?|"
             r"the\s+selection|the\s+selected\s+(?:text|words?|cells?))")
_WHERE = (r"(?:\s+(?:in|on|of)\s+(?:this\s+(?:app|window|document|doc|page|file|spreadsheet|sheet)|"
          r"the\s+selection)|\s+here)")
_FORMAT = r"(?:bold|italic|italics|underlined|strikethrough|struck\s+through|centered|centred)"
# What a list is sorted by: column words only ("sort this by Friday" or "by hand" is not one).
_SORT_KEY = (r"(?:date(?:\s+(?:modified|created|added))?|(?:modified|created|added|due|last\s+opened)\s+date|"
             r"name|title|size|kind|type|priority|sender|subject|artist|album|length|duration|price|rating)")
# Things an app makes that are documents or parts of one. Events, reminders, contacts,
# chats, messages, emails, settings, people and money (payments, cards, transfers,
# orders, accounts, subscriptions) are never on it: Harbor's tools or the model have them.
_NEW_THING = (r"(?:note|document|doc|page|sheet|spreadsheet|slide|presentation|folder|playlist|tab|window|"
              r"file|text\s+file|project|section|layer|row|column|table|board|canvas)")
_DEICTIC = [re.compile(p, re.I) for p in (
    rf"sort\s+{_OBJ}(?:\s+by\s+{_SORT_KEY})?(?:\s+(?:ascending|descending))?{_WHERE}?",
    rf"sort\s+by\s+{_SORT_KEY}{_WHERE}",
    rf"export\s+{_OBJ}(?:\s+(?:as|to)\s+(?:a\s+|an\s+)?(?:pdf|png|jpe?g|csv|rtf|word(?:\s+document)?|"
    rf"plain\s+text|text\s+file|image))?{_WHERE}?",
    rf"print\s+{_OBJ}{_WHERE}?",
    rf"duplicate\s+{_OBJ}{_WHERE}?",
    rf"zoom\s+(?:in|out)(?:\s+on\s+{_OBJ}|{_WHERE})",
    rf"select\s+all(?:\s+(?:of\s+)?the\s+(?:text|words|cells|rows|items))?(?:\s+(?:in|of|on)\s+{_OBJ}|{_WHERE})?",
    rf"insert\s+(?:a\s+|an\s+)?(?:new\s+)?(?:table|chart|page\s+break|line\s+break|image|picture|link|row|"
    rf"column|comment|footnote|header|footer|text\s+box|bookmark)(?:\s+(?:in|into)\s+{_OBJ}|{_WHERE})",
    rf"(?:make|turn|set)\s+{_TEXT_OBJ}\s+{_FORMAT}{_WHERE}?",
    rf"(?:bold|italicize|italicise|underline|center|centre|strike\s+through)\s+{_TEXT_OBJ}{_WHERE}?",
    # "start a new note called Packing in this app": the person says where.
    rf"(?:start|make|create|add|open)\s+(?:a\s+|an\s+)?(?:new\s+|blank\s+|empty\s+)?{_NEW_THING}"
    r"(?:\s+(?:called|named|titled)\s+[\w'’ -]{1,40}?)?\s+in\s+this\s+(?:app|window)",
)]
# After Harbor has spoken, a bare "this" may mean its answer, but an object that names
# text or the selection does not: formatting and sorting with one stay instant
# (live test 2026-12-19: "make this text bold" went to the model, which wrote a
# receipt and called nothing).
_NAMED_TEXT = (r"(?:this\s+(?:text|paragraph|line|word|words|sentence|heading|title|cell|cells)|the\s+selection|"
               r"the\s+selected\s+(?:text|words?|cells?))")
_NAMED_ROWS = r"(?:the\s+selection|the\s+selected\s+(?:text|words?|cells?|rows?|items?|files?|photos?))"
_IN_CONVERSATION = [re.compile(p, re.I) for p in (
    rf"sort\s+{_NAMED_ROWS}(?:\s+by\s+{_SORT_KEY})?(?:\s+(?:ascending|descending))?{_WHERE}?",
    rf"(?:make|turn|set)\s+{_NAMED_TEXT}\s+{_FORMAT}{_WHERE}?",
    rf"(?:bold|italicize|italicise|underline|center|centre|strike\s+through)\s+{_NAMED_TEXT}{_WHERE}?",
)]
# Shuffle and repeat are controls in the player: mac_media only plays, pauses and skips.
_SHUFFLE = re.compile(
    r"(?:(?:turn|switch|set)\s+(?:on|off)\s+(?:shuffle|repeat)|(?:turn|switch|set)\s+(?:shuffle|repeat)\s+(?:on|off)|"
    r"(?:shuffle|repeat)\s+(?:on|off))"
    r"(?:\s+(?:in|on)\s+(?P<app>(?i:apple\s+music|music|spotify)))?", re.I)
# The players an unnamed shuffle or repeat may act in: never another app in front
# (Calendar's or Reminders' Repeat, Keynote's Loop slideshow).
PLAYERS = ("Music", "Spotify", "com.apple.Music", "com.spotify.client")
# Harbor's own data or content work: never an order about the window.
_NOT_THE_WINDOW = re.compile(
    r"\b(?:my|mine|our|your|his|her|their|myself|yourself|ourselves|yourselves|themselves|himself|herself|"
    r"summari[sz]e|explain|translate|rewrite|reword|proofread|read|"
    r"describe|reply|respond|send|e-?mail|texts?\s+(?:to|him|her|them)|message|share|save|remind|reminders?|"
    r"calendar|statement|call|meeting|later|sound|shorter|longer|formal|casual|better|nicer|clearer)\b", re.I)
_IN_THIS_APP = re.compile(r"\bin\s+this\s+(?:app|window)\b", re.I)


def _deictic(core: str, tools: set[str], app_control: bool, conversation: bool) -> Instant | None:
    if not app_control or "use_app" not in tools:
        return None
    masked = _mask_quotes(core)
    if _NOT_A_CONTROL.search(masked) or _HOW_TO.search(masked) or _NOT_THE_WINDOW.search(masked):
        return None
    if _SHUFFLE.fullmatch(core):
        return Instant("app", "use_app", {"task": core}, _app_reply)
    if conversation and not _IN_THIS_APP.search(masked):
        if any(rx.fullmatch(core) for rx in _IN_CONVERSATION):
            return Instant("app", "use_app", {"task": core}, _app_reply)
        return None
    if any(rx.fullmatch(core) for rx in _DEICTIC):
        return Instant("app", "use_app", {"task": core}, _app_reply)
    return None


# --- the entry point ---------------------------------------------------------

def match(text: str, *, tools: set[str] | frozenset[str], app_control: bool,
          known_apps: Iterable[str] | Callable[[], Iterable[str]] | None = None,
          conversation: bool = False) -> Instant | None:
    """The one tool call this utterance names outright, or None.

    `tools` are the tool names available to this turn; `app_control` says the
    app-control switch is on; `known_apps` are installed app names for "open X",
    or a function that returns them, called only for an "open X" utterance
    (None: that family is off). `conversation` says Harbor has already said something in
    this chat, so a bare "this" may mean its answer (see _deictic). With names given it is pure: no I/O, no clock."""
    trimmed = _trim(text)
    if trimmed is None:
        return None
    core, _asked = trimmed
    if not _plain_command(core):
        return None
    tools = set(tools or ())
    lowered = core.lower()
    for family in (_mute, _media, _volume):
        if (found := family(lowered, tools)) is not None:
            return found
    if (found := _open(core, tools, known_apps)) is not None:
        return found
    if (found := _app_control(core, tools, app_control)) is not None:
        return found
    if (found := _deictic(core, tools, app_control, conversation)) is not None:
        return found
    return _in_named_app(core, tools, app_control, known_apps)


# --- the turn's state --------------------------------------------------------

def asked_something(last_assistant: str | None) -> bool:
    """Harbor's last message ended on a question ("Which one?"), so this message
    is probably its answer, not a new command."""
    text = str(last_assistant or "").rstrip().rstrip("\"'”’)]*_ ").rstrip()
    return text.endswith("?")


_WAITING_TASK = {"waiting_for_input", "ready", "running"}


def turn_allows(*, test_mode: bool = False, attachments: bool = False, picture: bool = False,
                review: bool = False, read_only: bool = False, last_assistant: str | None = None,
                pending_card: bool = False, task: dict | None = None, workflow: dict | None = None,
                awaiting_send: bool = False, awaiting_forget: bool = False, active_skill: str = "",
                unresolved_action: bool = False, pending_effects: bool = False,
                literal_envelope: bool = False, remote_only: bool = False,
                owner_question: bool = False) -> bool:
    """Whether a new Ask (or voice Ask) message may go instant at all. Every
    state that changes what the words mean, or that asks for care, says no."""
    if (test_mode or attachments or picture or review or read_only or pending_card
            or awaiting_send or awaiting_forget or active_skill or unresolved_action
            or pending_effects or literal_envelope or remote_only or owner_question):
        return False
    if asked_something(last_assistant):
        return False
    if task and str(task.get("status") or "") in _WAITING_TASK:
        return False
    if workflow:
        status = str(workflow.get("status") or "")
        if status.startswith("waiting") or status in {"ready", "running"}:
            return False
    return True


# --- installed apps ----------------------------------------------------------

_APP_DIRS = (Path("/Applications"), Path("/Applications/Utilities"), Path("/System/Applications"),
             Path("/System/Applications/Utilities"))
_APPS_CACHE: tuple[float, frozenset[str]] | None = None
_APPS_TTL = 300.0


def installed_app_names() -> frozenset[str]:
    """Names of the apps in the usual folders (and ~/Applications), kept for five
    minutes. Never raises; an unreadable folder adds nothing."""
    global _APPS_CACHE
    now = time.monotonic()
    if _APPS_CACHE is not None and now - _APPS_CACHE[0] < _APPS_TTL:
        return _APPS_CACHE[1]
    names: set[str] = set()
    for folder in (*_APP_DIRS, Path.home() / "Applications"):
        try:
            for entry in folder.iterdir():
                if entry.suffix == ".app" and not entry.name.startswith("."):
                    names.add(entry.stem)
        except OSError:
            continue
    _APPS_CACHE = (now, frozenset(names))
    return _APPS_CACHE[1]


def app_control_enabled() -> bool:
    """App control is on when its own switch is on, its use_app tool is
    registered and available, and this turn was asked on this Mac (a paired
    phone's turn never drives the Mac: service/screen/turn.py). Any doubt reads
    as off; volume, mute, media and "open X" are not affected."""
    from service.tools.registry import REGISTRY
    tool = REGISTRY.get("use_app")
    if tool is None or getattr(tool, "unavailable_reason", ""):
        return False
    try:
        from service.screen import settings
        from service.screen.turn import on_this_mac
        return settings.enabled() is True and on_this_mac()
    except Exception:   # noqa: BLE001 - an unreadable switch is an off switch
        return False


# --- carrying one out --------------------------------------------------------

Dispatch = Callable[[str, dict, Reply, bool], Awaitable[str]]


async def run(instant: Instant, dispatch: Dispatch, emit) -> str:
    """Carry out `instant` through `dispatch(tool, args, reply, final)`, which
    runs one call through the Ask path's direct dispatch and returns the reply
    it showed. A non-final call shows nothing of its own (its tool events still
    go out). Returns what Harbor said."""
    if instant.then is None:
        return await dispatch(instant.tool, dict(instant.args), instant.reply, True)
    seen: dict[str, str] = {}

    def first_reply(result: str, status: str) -> str:
        seen.update(result=result, status=status)
        return instant.reply(result, status)

    said = await dispatch(instant.tool, dict(instant.args), first_reply, False)
    args = (instant.then.args_from(seen.get("result", ""))
            if seen.get("status") == "succeeded" else None)
    if args is None:
        said = said or failure_text(seen.get("result", ""), seen.get("status", ""))
        await emit({"type": "text", "text": said})
        await emit({"type": "done"})
        return said
    return await dispatch(instant.then.tool, args, instant.then.reply, True)


def quiet(emit):
    """An emitter that passes tool events and drops the answer and its end, for
    a call whose result only feeds the next one."""
    async def wrapped(ev: dict) -> None:
        if ev.get("type") not in {"text", "done", "delta", "clear_answer"}:
            await emit(ev)
    return wrapped
