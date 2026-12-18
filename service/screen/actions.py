"""The action lines the model writes, their parser, their grammar, and slots.

One action per line, no prose:

    press 12
    set 7 "text"          set 7 $1
    key cmd+s
    menu "File > Export…"
    scroll 9 down         scroll down
    open "Safari"
    ask "Which account?"
    done
    fail

A reply is one to `actions_per_turn` action lines, optionally followed by `done`
(these actions finish the task), or a single ending line (`ask`, `done`, `fail`).
The grammar offers `fail` bare; the parser still takes words after it, and the loop
never shows them.

`parse` is tolerant of what a small model writes without a grammar (blank lines, a
code fence, a "- " or "1." in front of a line, smart quotes, trailing spaces) and
strict about meaning: anything it does not understand raises `ParseError`, whose
message is short and meant to be sent back to the model.

`grammar` builds a GBNF grammar (the dialect llama.cpp and xgrammar accept) for the
window as it is now, so a number that is not on screen cannot be written at all.
It uses `{m,n}` repetition to bound string lengths; both engines accept it.
"""
from __future__ import annotations

import re
from typing import Iterable, Mapping

from .contract import SCROLL_DIRECTIONS, TERMINAL_KINDS, Action, Snapshot

VERBS = ("press", "set", "key", "menu", "scroll", "open", "ask", "done", "fail")

# Modifiers in their canonical (fixed) order.
MODIFIERS = ("cmd", "shift", "alt", "ctrl")
MODIFIER_ALIASES = {
    "cmd": "cmd", "command": "cmd", "⌘": "cmd", "meta": "cmd", "super": "cmd",
    "shift": "shift", "⇧": "shift",
    "alt": "alt", "option": "alt", "opt": "alt", "⌥": "alt",
    "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl", "⌃": "ctrl",
}
# Named keys a combo may end in (besides one letter or digit).
KEY_NAMES = (
    "return", "enter", "escape", "tab", "space", "delete", "forwarddelete",
    "up", "down", "left", "right", "home", "end", "pageup", "pagedown",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "comma", "period", "slash", "backslash", "minus", "equal", "semicolon",
    "quote", "grave", "leftbracket", "rightbracket",
)
KEY_ALIASES = {
    "esc": "escape", "backspace": "delete", "del": "delete", "ret": "return",
    "↩": "return", "⏎": "return", "⌫": "delete", "⎋": "escape", "⇥": "tab",
    "spacebar": "space", "fwddelete": "forwarddelete", "pgup": "pageup", "pgdn": "pagedown",
    ",": "comma", ".": "period", "/": "slash", "\\": "backslash", "-": "minus",
    "=": "equal", ";": "semicolon", "'": "quote", "`": "grave",
    "[": "leftbracket", "]": "rightbracket",
}
_MULTIWORD_KEYS = {
    "page up": "pageup", "page down": "pagedown", "forward delete": "forwarddelete",
    "up arrow": "up", "down arrow": "down", "left arrow": "left", "right arrow": "right",
    "arrow up": "up", "arrow down": "down", "arrow left": "left", "arrow right": "right",
}

# Longest strings the grammar lets the model write.
MAX_SET_CHARS = 160
MAX_SAY_CHARS = 120      # ask / fail
MAX_ASK_CHARS = 90       # what the grammar lets a question run to
MAX_MENU_ITEM_CHARS = 40
MAX_MENU_DEPTH = 4
MAX_APP_CHARS = 40

_SMART = str.maketrans({"“": '"', "”": '"', "„": '"', "‟": '"', "«": '"', "»": '"',
                        "‘": "'", "’": "'", "‚": "'", "‛": "'"})
_MENU_SPLIT = re.compile(r"\s*(?:>|▸|→|->)\s*")


class ParseError(ValueError):
    """A reply the parser could not read. The message goes back to the model."""


# ---------------------------------------------------------------------------
# Key combos
# ---------------------------------------------------------------------------


def normalise_combo(text: str) -> str:
    """'Command+Shift+S' -> 'cmd+shift+s'. Modifiers in MODIFIERS order, one key
    last (a KEY_NAMES name, or one letter or digit). Raises ValueError otherwise."""
    s = (text or "").strip().lower()
    for word, name in _MULTIWORD_KEYS.items():
        s = s.replace(word, name)
    symbols = [c for c in s if c in "⌘⇧⌥⌃"]
    s = "".join(" " if c in "⌘⇧⌥⌃" else c for c in s)
    tokens: list[str] = list(symbols)
    for raw in re.split(r"[+\s]+", s):
        if not raw:
            continue
        if "-" in raw and len(raw) > 1:
            tokens.extend(p for p in raw.split("-") if p)
        else:
            tokens.append(raw)
    if not tokens:
        raise ValueError("empty key combo")
    mods: set[str] = set()
    key = ""
    for tok in tokens:
        if tok in MODIFIER_ALIASES:
            mod = MODIFIER_ALIASES[tok]
            if mod in mods:
                raise ValueError(f"{mod} twice")
            if key:
                raise ValueError("modifiers go before the key")
            mods.add(mod)
            continue
        if key:
            raise ValueError("one key per combo")
        name = KEY_ALIASES.get(tok, tok)
        if name in KEY_NAMES or (len(name) == 1 and name.isascii() and name.isalnum()):
            key = name
        else:
            raise ValueError(f'unknown key "{tok}"')
    if not key:
        raise ValueError("a combo needs a key")
    return "+".join([m for m in MODIFIERS if m in mods] + [key])


def combo_parts(combo: str) -> tuple[frozenset[str], str]:
    """A normalised combo split into (modifiers, key)."""
    parts = combo.split("+")
    return frozenset(parts[:-1]), parts[-1]


# ---------------------------------------------------------------------------
# Slots: text the person dictated, passed by reference
# ---------------------------------------------------------------------------

# Words that name something instead of being the text itself ("type my address").
_REFERENT_START = re.compile(
    r"^(?:my|our|your|his|her|their|its|this|that|these|those|the same|the following|"
    r"something|anything|what|whatever|a reply|an answer|a response|the answer|the reply)\b", re.I)
_REFERENT_WHOLE = re.compile(r"^(?:it|this|that|them|him|her|something|anything|text|the text)$", re.I)
_TAIL_ACTION = re.compile(
    r"(?:,\s*|\s+)(?:and\s+then|and|then)\s+(?:press|click|tap|hit|choose|select|push|open|"
    r"type|enter|write|put|search|send|submit|save|check|uncheck|turn)\b", re.I)
_QUOTED = re.compile(r'"([^"\n]+)"|(?:(?<=\s)|^)\'([^\'\n]+)\'(?=[\s.,!?;:]|$)')
_LEAD = r"^(?:please\s+|now\s+|ok(?:ay)?,?\s+|(?:can|could|would|will)\s+you\s+(?:please\s+)?)*"
_TYPE_VERB = re.compile(_LEAD + r"(type|write|enter|put|input|fill in)\s+(.+)$", re.I)
_SEARCH = re.compile(_LEAD + r"search\s+for\s+(.+)$", re.I)
_FILL_WITH = re.compile(_LEAD + r"fill(?:\s+in|\s+out)?\s+(?:the\s+)?.+?\s+with\s+(.+)$", re.I)
_TARGET_SPLIT = re.compile(r"\s+(?:in|into)\s+", re.I)


def quoted(text: str) -> list[str]:
    """The quoted pieces of a request, in order ("…", “…”, or '…' between spaces)."""
    s = (text or "").translate(_SMART)
    return [a or b for a, b in _QUOTED.findall(s) if (a or b).strip()]


def referent(raw: str) -> bool:
    """Whether a 'type X' phrase names something ("my address", "it") instead of giving it."""
    s = (raw or "").translate(_SMART).strip().rstrip(" .")
    return bool(s) and bool(_REFERENT_START.match(s) or _REFERENT_WHOLE.match(s))


def typed_text(raw: str) -> str | None:
    """The literal text in a 'type X' phrase, or None when unsure.

    Quoted text is taken as it is. Unquoted text is refused when it names
    something instead of being it ("my address", "it"), or when it runs on into
    another instruction ("hello and press Return")."""
    s = (raw or "").translate(_SMART).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        inner = s[1:-1]
        return inner if inner.strip() else None
    s = s.rstrip(" .")
    if not s or _REFERENT_START.match(s) or _REFERENT_WHOLE.match(s) or re.match(r"(?:in|into|on)\s", s, re.I):
        return None
    if _TAIL_ACTION.search(s) or '"' in s:
        return None
    return s


def _cut_target(rest: str) -> str | None:
    """'the meeting moved to three in the subject field' -> the text before the
    last ' in '/' into '. None when there is no target to cut off."""
    rest = _TAIL_ACTION.split(rest, maxsplit=1)[0] if _TAIL_ACTION.search(rest) else rest
    found = list(_TARGET_SPLIT.finditer(rest))
    if not found:
        return None
    last = found[-1]
    target = rest[last.end():].strip()
    if not target or len(target.split()) > 6:
        return None
    return rest[:last.start()]


_SEVERAL = re.compile(r"(?i)\b(?:and|then|as|with|called|named|saying)\b|[,;:]")


def slots_from(request: str) -> tuple[str, dict[str, str]]:
    """(request_for_model, slots). Slots are '$1', '$2', … -> literal text.

    Quoted text always becomes a slot. Without quotes, the text after
    type/write/enter/put/fill in up to ' in/into <target>', the text after
    'fill <target> with', and the text after 'search for' become one slot, when
    `typed_text` accepts it. When unsure there is no slot and the model writes the
    string. The request the model sees is unchanged: slots are listed beside it.
    """
    request = request or ""
    found: list[str] = []
    found.extend(quoted(request))
    if not found:
        text: str | None = None
        m = _FILL_WITH.match(request.strip())
        if m:
            text = typed_text(m.group(1))
        else:
            m = _TYPE_VERB.match(request.strip())
            if m:
                rest = m.group(2)
                cut = _cut_target(rest)
                text = typed_text(cut if cut is not None else rest)
            else:
                m = _SEARCH.match(request.strip())
                if m:
                    rest = m.group(1)
                    cut = _cut_target(rest)
                    text = typed_text(cut if cut is not None else rest)
        # A tail that holds more than one thing ("Jordan Lee as the name and … as the
        # email") is not one text to type: no slot, the model picks the words.
        if text and not _SEVERAL.search(text):
            found.append(text)
    slots: dict[str, str] = {}
    for text in found:
        if text not in slots.values():
            slots[f"${len(slots) + 1}"] = text
    return request, slots


def slot_lines(slots: Mapping[str, str]) -> str:
    """How the slots are shown to the model, once: '$1 = "lemon cake"'."""
    return "\n".join(f'{k} = "{v}"' for k, v in slots.items())


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

_LINE_PREFIX = re.compile(r"^(?:[-*•]\s+|\d{1,2}[.)]\s+|>\s*|(?i:you|reply)\s*:\s*)")


def _string_arg(rest: str, *, verb: str, bare_ok: bool) -> str:
    rest = rest.strip()
    if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in "\"'":
        return rest[1:-1]
    if rest.startswith(("\"", "'")):
        raise ParseError(f"{verb}: close the quotes")
    if bare_ok and rest:
        return rest
    raise ParseError(f'{verb} needs text in quotes, like {verb} "…"')


def _int_arg(tok: str, verb: str) -> int:
    tok = tok.lstrip("#")
    if not tok.isdigit():
        raise ParseError(f"{verb} needs an element number, like {verb} 12")
    return int(tok)


def _parse_line(line: str, slots: Mapping[str, str]) -> Action:
    m = re.match(r"^(\S+)\s*(.*)$", line)
    assert m
    verb, rest = m.group(1).lower(), m.group(2).strip()
    if verb not in VERBS:
        raise ParseError(f'unknown verb "{m.group(1)[:20]}"; use {", ".join(VERBS)}')
    if verb == "press":
        if not rest or len(rest.split()) != 1:
            raise ParseError("press needs one element number, like press 12")
        return Action("press", id=_int_arg(rest, "press"))
    if verb == "set":
        parts = rest.split(None, 1)
        if len(parts) != 2:
            raise ParseError('set needs a number and text, like set 7 "hello"')
        node_id = _int_arg(parts[0], "set")
        arg = parts[1].strip()
        if arg.startswith("$"):
            if arg not in slots:
                raise ParseError(f"no slot {arg[:6]}" + (f"; slots: {', '.join(slots)}" if slots else ""))
            return Action("set", id=node_id, text=slots[arg])
        return Action("set", id=node_id, text=_string_arg(arg, verb="set", bare_ok=False))
    if verb == "key":
        arg = rest.strip("\"'")
        try:
            return Action("key", combo=normalise_combo(arg))
        except ValueError as exc:
            raise ParseError(f"key: {exc}") from None
    if verb == "menu":
        path = tuple(p.strip() for p in _MENU_SPLIT.split(_string_arg(rest, verb="menu", bare_ok=True)))
        if len(path) < 2 or not all(path):
            raise ParseError('menu needs a path, like menu "File > Export…"')
        return Action("menu", path=path)
    if verb == "scroll":
        parts = rest.lower().split()
        if len(parts) == 1 and parts[0] in SCROLL_DIRECTIONS:
            return Action("scroll", direction=parts[0])
        if len(parts) == 2 and parts[1] in SCROLL_DIRECTIONS:
            return Action("scroll", id=_int_arg(parts[0], "scroll"), direction=parts[1])
        raise ParseError("scroll needs a direction, like scroll 9 down or scroll down")
    if verb == "open":
        return Action("open", app=_string_arg(rest, verb="open", bare_ok=True).strip())
    if verb == "ask":
        text = _string_arg(rest, verb="ask", bare_ok=True).strip()
        if not text:
            raise ParseError('ask needs a question, like ask "Which account?"')
        return Action("ask", text=text)
    if verb == "fail":
        return Action("fail", text=_string_arg(rest, verb="fail", bare_ok=True).strip() if rest else "")
    # done
    return Action("done", text=_string_arg(rest, verb="done", bare_ok=True).strip() if rest else "")


def parse(reply: str, *, slots: Mapping[str, str] | None = None,
          actions_per_turn: int | None = None) -> list[Action]:
    """The actions in a reply. Raises ParseError with a short message for the model."""
    slots = slots or {}
    lines: list[str] = []
    for raw in (reply or "").translate(_SMART).splitlines():
        line = raw.strip()
        if not line or line.startswith("```"):
            continue
        line = _LINE_PREFIX.sub("", line).strip().strip("`").strip()
        if line:
            lines.append(line)
    if not lines:
        raise ParseError("write one action line, like press 12")
    out: list[Action] = []
    for i, line in enumerate(lines):
        try:
            out.append(_parse_line(line, slots))
        except ParseError as exc:
            raise ParseError(f"line {i + 1}: {exc}" if len(lines) > 1 else str(exc)) from None
    endings = [i for i, a in enumerate(out) if a.kind in TERMINAL_KINDS]
    if len(endings) > 1:
        raise ParseError("write only one of done, ask or fail")
    if endings:
        last = out[endings[0]]
        if endings[0] != len(out) - 1:
            raise ParseError(f"{last.kind} must be the last line")
        if last.kind in ("ask", "fail") and len(out) > 1:
            raise ParseError(f"{last.kind} goes alone, with no actions")
    body = len(out) - len(endings)
    if actions_per_turn and body > actions_per_turn:
        raise ParseError(f"at most {actions_per_turn} action line{'s' if actions_per_turn > 1 else ''} per reply")
    return out


def _q(text: str) -> str:
    return '"' + text.replace('"', "'").replace("\n", "\\n") + '"'


def format_action(action: Action) -> str:
    """The canonical line for an action (history, repeat detection, effects keys)."""
    k = action.kind
    if k == "press":
        return f"press {action.id}"
    if k == "set":
        return f"set {action.id} {_q(action.text)}"
    if k == "key":
        return f"key {action.combo}"
    if k == "menu":
        return f"menu {_q(' > '.join(action.path))}"
    if k == "scroll":
        return f"scroll {action.id} {action.direction}" if action.id is not None else f"scroll {action.direction}"
    if k == "open":
        return f"open {_q(action.app)}"
    if k in ("ask", "fail"):
        return f"{k} {_q(action.text)}" if action.text else k
    return "done"


format = format_action  # noqa: A001 - the name the design uses


# ---------------------------------------------------------------------------
# Grammar
# ---------------------------------------------------------------------------


def _alts(values: Iterable[str]) -> str:
    return " | ".join(f'"{v}"' for v in values)


MAX_SPAN_WORDS = 12
MAX_SPANS = 600
_SPAN_EDGE = ".,!?;:()[]"


_TYPING = re.compile(
    r"(?i)\b(?:type|write|enter|fill|put|input|search|find|look\s+(?:for|up)|say|reply|answer|call(?:ed)?\s+it|"
    r"called|named|titled|rename|name\s+it|subject|draft|compose|note\s+that|page\s+\d+|"
    r"with\s+(?:the\s+)?(?:phone|email|name|title|number|address))\b"
    r"|[\"“”]|\b[\w-]+\.[a-z]{2,}\b|\S+@\S+")


def wants_typing(request: str) -> bool:
    """Whether the request asks for text to be typed: a typing word, quoted text, an
    address, or a page number. 'make it bold' and 'throw away this note' do not."""
    return bool(_TYPING.search(request or ""))


SEARCH_ROLES = frozenset({"searchfield", "search"})
_SEARCHES = re.compile(r"(?i)\b(?:search|find|look\s+(?:for|up)|filter|where)\b")
_OPENS = re.compile(r"(?i)\b(?:open|launch|start|switch\s+to|bring\s+up)\b")


_NOT_AN_APP = frozenset("the a an this that these those my your our it its first second third last next new "
                        "other another all some any one two three and then".split())


def app_names(request: str) -> list[str]:
    """What `open` may name: the words right after open/launch/start/switch to, up to
    three, when they do not begin like a thing in the window ("the first article",
    "a new tab"). Nothing when the request opens no app."""
    words = (request or "").translate(_SMART).split()
    out: dict[str, None] = {}
    for m in _OPENS.finditer(" ".join(words)):
        rest = " ".join(words)[m.end():].split()
        if not rest or rest[0].strip(_SPAN_EDGE).lower() in _NOT_AN_APP:
            continue
        for size in (3, 2, 1):
            name = " ".join(rest[:size]).strip(_SPAN_EDGE)
            if name and '"' not in name and "\\" not in name and len(name) <= MAX_APP_CHARS \
                    and not any(w.lower() in ("and", "then") for w in name.split()):
                out.setdefault(name, None)
    return list(out)


def request_spans(request: str) -> list[str]:
    """Every run of neighbouring words in the request, longest first, with and without
    punctuation at its ends: the only text a reply may type or name as an app when the
    grammar is built from the request. Runs holding a quote or a backslash are left out."""
    words = (request or "").translate(_SMART).split()
    seen: dict[str, None] = {}
    # The first word is the instruction ("add", "open", "type"), never part of the text.
    first = 1 if len(words) > 1 else 0
    for size in range(min(len(words) - first, MAX_SPAN_WORDS), 0, -1):
        for start in range(first, len(words) - size + 1):
            span = " ".join(words[start:start + size])
            for form in (span, span.strip(_SPAN_EDGE)):
                if form and '"' not in form and "\\" not in form and len(form) <= MAX_SET_CHARS:
                    seen.setdefault(form, None)
            if len(seen) >= MAX_SPANS:
                return list(seen)
    return list(seen)


def grammar(source, *, actions_per_turn: int = 1, slots: Mapping[str, str] | None = None,
            shown_ids: Iterable[int] | None = None, request: str | None = None,
            done_with_action: bool = True, skip_press: Iterable[int] = (),
            slots_only: bool = False) -> str:
    """A GBNF grammar for one reply on this window.

    `source` is a Snapshot or an observe.Reading (which carries its snapshot and
    the ids it showed). `press` accepts only shown, enabled, pressable, non-secure
    ids; `set` only shown, enabled, settable, non-secure ids; `scroll N` only
    shown scrollable ids. A verb with no valid target is left out.

    With `request`, typed text and the app in `open` can only be words of the request
    as they stand there (`request_spans`) or a slot: the model cannot invent text or
    name an app the person did not. With `slots_only` (the person put the text in
    quotes) only a slot can be typed. `open` is offered only when the request asks to
    open, launch, start or switch to something, and a search field is a `set` target
    only when the request talks of searching or finding. `skip_press` leaves ids out of `press`: the
    control just pressed, so the next reply cannot press it again. With `done_with_action` False a reply is either
    actions or an ending, so `done` can only follow a look at what the actions did.
    """
    snap: Snapshot | None = source if isinstance(source, Snapshot) else getattr(source, "snapshot", None)
    if snap is None:
        raise ValueError("grammar needs a Snapshot or a Reading that carries one")
    if shown_ids is None and not isinstance(source, Snapshot):
        shown_ids = getattr(source, "shown", None)
    shown = set(shown_ids) if shown_ids is not None else None
    nodes = [n for n in snap.nodes if shown is None or n.id in shown]
    skipped = set(skip_press)
    press_ids = [str(n.id) for n in nodes if n.enabled and n.can_press and not n.secure and n.id not in skipped]
    set_ids = [str(n.id) for n in nodes if n.enabled and n.can_set and not n.secure]
    scroll_ids = [str(n.id) for n in nodes if n.can_scroll]
    slot_names = list((slots or {}).keys())

    acts: list[str] = []
    rules: list[str] = []
    if press_ids:
        acts.append('"press " pid')
        rules.append(f"pid ::= {_alts(press_ids)}")
    spans = request_spans(request) if request is not None else None
    if spans:
        rules.append("span ::= " + _alts(spans))
    if request is not None and not _SEARCHES.search(request):
        searches = {str(n.id) for n in nodes if n.role in SEARCH_ROLES}
        set_ids = [i for i in set_ids if i not in searches]
    only_slots = bool(slots_only and slot_names)
    # Typing is offered when the request asks for text to go somewhere, not otherwise.
    typed = spans is None or (bool(spans) and wants_typing(request or ""))
    if set_ids and (typed or slot_names):
        acts.append('"set " sid " " text')
        rules.append(f"sid ::= {_alts(set_ids)}")
        kinds = (["str"] if typed and not only_slots else []) + (["slot"] if slot_names else [])
        rules.append("text ::= " + " | ".join(kinds))
        if slot_names:
            rules.append(f"slot ::= {_alts(slot_names)}")
        if "str" in kinds:
            if spans is None:
                rules.append(f'str ::= "\\"" [^"\\n]{{1,{MAX_SET_CHARS}}} "\\""')
            else:
                rules.append('str ::= "\\"" span "\\""')
    acts.append('"key " combo')
    acts.append('"menu \\"" item (" > " item){1,%d} "\\""' % (MAX_MENU_DEPTH - 1))
    if scroll_ids:
        acts.append('"scroll " (scid " ")? dir')
        rules.append(f"scid ::= {_alts(scroll_ids)}")
    else:
        acts.append('"scroll " dir')
    if spans is None:
        acts.append(f'"open \\"" [^"\\n]{{1,{MAX_APP_CHARS}}} "\\""')
    elif spans and app_names(request or ""):
        acts.append('"open \\"" app "\\""')
        rules.append("app ::= " + _alts(app_names(request or "")))
    rules.append(f'item ::= [^"\\n>]{{1,{MAX_MENU_ITEM_CHARS}}}')
    rules.append(f"dir ::= {_alts(SCROLL_DIRECTIONS)}")
    # A letter or digit alone is typing, not a shortcut: it needs a modifier.
    rules.append('combo ::= (mod "+")* keyname | (mod "+")+ [a-z0-9]')
    rules.append(f"mod ::= {_alts(MODIFIERS)}")
    rules.append(f"keyname ::= {_alts(KEY_NAMES)}")
    # A question is letters, digits, spaces and , ' ? - only: no address or markup fits.
    rules.append(f'say ::= "\\"" [A-Za-z0-9 ,\'?-]{{1,{MAX_ASK_CHARS}}} "\\""')

    n = max(1, int(actions_per_turn))
    chain = "act"
    for _ in range(n - 1):
        chain = f'act ("\\n" {chain})?'
    tail = ' ("\\n" "done")?' if done_with_action else ""
    head = [
        f'root ::= {chain}{tail} | end',
        'end ::= "done" | "ask " say | "fail"',
        "act ::= " + " | ".join(acts),
    ]
    return "\n".join(head + rules) + "\n"
