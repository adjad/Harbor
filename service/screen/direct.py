"""Requests that name their target outright need no model at all.

`match(request, snapshot)` returns the actions for a clear imperative request when
exactly one element fits, and None otherwise. Wrong is far worse than None: when
in doubt the model (or a question) decides.

Shapes:

- menu:   "[open|choose|pick|select|click|go to] A > B" (also ▸ → ->),
          "A menu, B", "in/from the A menu choose B", "choose B from/in the A menu",
          "open A, B" when A is a standard menu title (MENU_TITLES) or the app's name;
          "open/show/go to/pull down/click the A menu" alone: the one-title path (A,),
          which opens that menu-bar menu, for the same A only.
- keys:   "press/hit/tap/push [the] COMBO [key]" when COMBO has a modifier or is a
          named key (return, escape, tab, …). A bare named key that is also the
          exact label of a pressable element ("press Delete" with a Delete button)
          is ambiguous: None. One letter alone is never a key shape.
- toggle: "check/uncheck/tick/untick/turn on/turn off/switch on/switch off/enable/
          disable X" on a checkbox, switch or radio with a known state. Already as
          asked: a single `done` saying so. Mixed or unknown state: None.
- text:   "type/write/enter/put/input TEXT in/into [the] X [field|box|…]",
          "fill [in] [the] X with TEXT", "search for TEXT" (the one search field),
          "type TEXT" alone into the focused editable element.
- press:  "click/press/tap/hit/choose/select/push/open [on] [the] X [button|tab|…]".
- two steps joined by "and"/"then": only when the first half is a text shape and
          the second resolves too, both on the current window.

Matching rule for labels: case-insensitive, trailing "…", punctuation and a
trailing role word ignored; only an exact normalised match counts. A unique exact
match hits even when longer labels contain it ("Export" beside "Export All…");
a prefix alone never hits ("Export" with only "Export All…" on screen is None).
Two enabled elements with the same name: None. A disabled element never fits, so
one enabled plus one disabled "Export" presses the enabled one.

Text targets with existing text: `set` replaces, so a multi-line text area that
already holds text, or "type X" into a focused field that holds text, is None.
"""
from __future__ import annotations

import re

from .actions import KEY_NAMES, combo_parts, normalise_combo, quoted, referent, typed_text
from .contract import Action, Node, Snapshot

MENU_TITLES = frozenset({"file", "edit", "view", "format", "window", "help", "insert", "go",
                         "history", "bookmarks", "tools", "mailbox", "message", "image",
                         "table", "arrange", "share", "controls", "song", "account", "develop"})

# Role words a request may add after a name, and the roles each may mean.
_PRESS_ROLE_WORDS = {
    "button": ("button", "popup", "menubutton", "link"),
    "tab": ("tab", "radio"),
    "link": ("link",),
    "checkbox": ("checkbox", "switch"),
    "check box": ("checkbox", "switch"),
    "switch": ("switch", "checkbox"),
    "toggle": ("switch", "checkbox"),
    "menu item": ("menuitem",),
    "menu": ("menubutton", "popup", "menu", "menuitem"),
    "item": None, "option": None, "icon": None, "row": None,
}
_FIELD_ROLE_WORDS = ("text field", "search field", "text box", "search box", "field", "box",
                     "bar", "area", "input")
_TEXT_ROLES = ("textfield", "textarea", "searchfield", "combobox")

_LEAD = re.compile(r"^(?:(?:please|now|ok|okay|hey harbor|harbor)[,\s]+|"
                   r"(?:can|could|would|will) you\s+(?:please\s+)?)+", re.I)
_TRAIL = re.compile(r"(?:[\s,]+(?:please|for me|thanks|thank you))+\s*$", re.I)

_REFUSE = object()      # a shape matched but must not act: the whole match is None


def _clean(request: str) -> str:
    s = (request or "").strip().translate(str.maketrans("“”‘’", "\"\"''"))
    s = s.rstrip(" .!?")
    s = _LEAD.sub("", s)
    s = _TRAIL.sub("", s)
    return s.strip().rstrip(" .!?").strip()


def norm(text: str) -> str:
    """'Export…' -> 'export'; 'Don’t Save' -> "don't save"; 'To:' -> 'to'."""
    s = (text or "").lower().replace("’", "'").replace("…", " ").replace("...", " ")
    s = re.sub(r"[^\w'&]+", " ", s)
    return " ".join(w.strip("'") for w in s.split() if w.strip("'"))


def _unquote(x: str) -> str:
    x = x.strip()
    if len(x) >= 2 and x[0] == x[-1] and x[0] in "\"'":
        return x[1:-1].strip()
    return x


def _strip_the(x: str) -> str:
    return re.sub(r"^(?:the|a|an)\s+", "", x.strip(), flags=re.I)


def _role_ok(node: Node, roles: tuple[str, ...] | None) -> bool:
    return roles is None or node.role in roles or node.role == "element"


def _press_candidates(snap: Snapshot, name: str, roles: tuple[str, ...] | None) -> list[Node]:
    target = norm(name)
    if not target:
        return []
    return [n for n in snap.nodes
            if n.can_press and n.enabled and not n.secure and norm(n.label) == target and _role_ok(n, roles)]


def _resolve_press(snap: Snapshot, x: str):
    """One pressable element named x, or None/_REFUSE."""
    x = _strip_the(_unquote(x))
    if not x:
        return None
    found = _press_candidates(snap, x, None)
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        return _REFUSE
    low = x.lower()
    for word, roles in sorted(_PRESS_ROLE_WORDS.items(), key=lambda kv: -len(kv[0])):
        if low.endswith(" " + word):
            base = _unquote(x[: -len(word) - 1].strip())
            found = _press_candidates(snap, base, roles)
            if len(found) == 1:
                return found[0]
            if len(found) > 1:
                return _REFUSE
            return None
    return None


def _field_candidates(snap: Snapshot, name: str, *, search: bool = False) -> list[Node]:
    target = norm(name)
    out = []
    for n in snap.nodes:
        if not (n.can_set and n.enabled and not n.secure):
            continue
        names = {norm(n.label), norm(n.placeholder)} - {""}
        if target and target in names:
            out.append(n)
        elif search and (n.role == "searchfield" or any("search" in x.split() for x in names)):
            out.append(n)
    return out


def _resolve_field(snap: Snapshot, x: str):
    x = _strip_the(_unquote(x))
    if not x:
        return None
    found = _field_candidates(snap, x)
    if not found:
        low = x.lower()
        for word in _FIELD_ROLE_WORDS:
            if low.endswith(" " + word) or low == word:
                base = x[: -len(word)].strip()
                is_search = word.startswith("search") or norm(base) == "search"
                found = _field_candidates(snap, base, search=is_search)
                break
    if len(found) == 1:
        return found[0]
    return _REFUSE if len(found) > 1 else None


def _replace_ok(node: Node) -> bool:
    """`set` replaces: refuse to wipe a text area that already holds text."""
    return not ((node.value or node.value_unread) and node.role == "textarea")


# ---------------------------------------------------------------------------
# Shapes. Each returns a list of actions, None (not this shape) or _REFUSE.
# ---------------------------------------------------------------------------

_MENU_SEP = re.compile(r"\s*(?:>|▸|→|->)\s*")


def _menu_item(x: str) -> str:
    return _unquote(x.strip().rstrip(".").strip())


def _menu_shape(req: str, snap: Snapshot):
    if _MENU_SEP.search(req):
        body = re.sub(r"^(?:open|choose|pick|select|click|go to)\s+", "", req, flags=re.I)
        parts = [_menu_item(p) for p in _MENU_SEP.split(_strip_the(body))]
        if parts:
            parts[0] = re.sub(r"\s+menu$", "", parts[0], flags=re.I).strip()
        if 2 <= len(parts) <= 4 and all(parts):
            return [Action("menu", path=tuple(parts))]
        return _REFUSE
    m = re.match(r"^(?:in|from)\s+the\s+(.+?)\s+menu,?\s+(?:choose|pick|select|click|open)\s+(.+)$", req, re.I)
    if m:
        return [Action("menu", path=(_menu_item(m.group(1)), _menu_item(_strip_the(m.group(2)))))]
    m = re.match(r"^(?:choose|pick|select|click|open)\s+(.+?)\s+(?:from|in)\s+the\s+(.+?)\s+menu$", req, re.I)
    if m:
        return [Action("menu", path=(_menu_item(m.group(2)), _menu_item(_strip_the(m.group(1)))))]
    m = re.match(r"^(?:(?:open|choose|pick|go to)\s+)?(?:the\s+)?(.+?)\s+menu,\s*(?:then\s+)?(.+)$", req, re.I)
    if m:
        return [Action("menu", path=(_menu_item(m.group(1)), _menu_item(m.group(2))))]
    m = re.match(r"^(?:open|choose|pick|go to)\s+(\w+),\s*(?:then\s+)?(.+)$", req, re.I)
    if m and (m.group(1).lower() in MENU_TITLES or m.group(1).lower() == snap.app_name.lower()):
        return [Action("menu", path=(_menu_item(m.group(1)), _menu_item(m.group(2))))]
    title = _bar_title(req, snap)
    if title:
        return [Action("menu", path=(title,))]
    return None


_BAR_MENU = re.compile(r"^(?:open|show|pull\s+down|go\s+to|click(?:\s+on)?)\s+(?:the\s+)?(.+?)\s+menu$", re.I)


def _bar_title(req: str, snap: Snapshot) -> str:
    """'open the Format menu', 'go to the View menu', 'show the TextEdit menu': the
    menu-bar title alone, opened and left open. The window reading does not carry the
    menu bar's titles, so only a standard title (MENU_TITLES) or the app's own name
    counts; anything else is left to the model."""
    m = _BAR_MENU.match(req)
    if not m:
        return ""
    name = _unquote(m.group(1).strip())
    if name.lower() in MENU_TITLES:
        return name[:1].upper() + name[1:].lower()
    if snap.app_name and name.lower() == snap.app_name.lower():
        return snap.app_name
    return ""


def _key_shape(req: str, snap: Snapshot):
    m = re.match(r"^(?:press|hit|tap|push)\s+(?:the\s+)?(.+?)(?:\s+key)?$", req, re.I)
    if not m:
        return None
    try:
        combo = normalise_combo(m.group(1))
    except ValueError:
        return None
    mods, key = combo_parts(combo)
    if not mods and key not in KEY_NAMES:
        return None                     # "press A" is a button named A, if anything
    if not mods and _press_candidates(snap, m.group(1), None):
        return _REFUSE                  # "press Delete" beside a Delete button
    return [Action("key", combo=combo)]


_TOGGLE = re.compile(r"^(check|tick|uncheck|untick|turn on|turn off|switch on|switch off|enable|disable)"
                     r"\s+(.+?)(?:\s+(on|off))?$", re.I)
_ON_WORDS = {"check", "tick", "turn on", "switch on", "enable"}


def _toggle_shape(req: str, snap: Snapshot):
    m = _TOGGLE.match(req)
    m2 = re.match(r"^(turn|switch)\s+(.+?)\s+(on|off)$", req, re.I)
    if m and not (m.group(1).lower() in ("turn on", "turn off", "switch on", "switch off") and m.group(3)):
        want_on = m.group(1).lower() in _ON_WORDS
        x = m.group(2) + (f" {m.group(3)}" if m.group(3) else "")
    elif m2:
        want_on = m2.group(3).lower() == "on"
        x = m2.group(2)
    else:
        return None
    x = _strip_the(_unquote(x))
    nodes = [n for n in snap.nodes if n.can_press and n.enabled and norm(n.label) == norm(x)]
    if not nodes:
        low = x.lower()
        for word in ("check box", "checkbox", "switch", "toggle", "option", "setting", "box"):
            if low.endswith(" " + word):
                base = x[: -len(word) - 1]
                nodes = [n for n in snap.nodes if n.can_press and n.enabled and norm(n.label) == norm(base)]
                break
    if not nodes:
        return None
    if len(nodes) > 1:
        return _REFUSE
    node = nodes[0]
    if node.checked not in ("on", "off"):
        return _REFUSE
    if (node.checked == "on") == want_on:
        name = node.label.strip().rstrip(":")
        return [Action("done", text=f"{name} is already {'on' if want_on else 'off'}")]
    return [Action("press", id=node.id)]


_TYPE_IN = re.compile(r"^(?:type|write|enter|put|input)\s+(.+)$", re.I)
_FILL = re.compile(r"^fill(?:\s+in|\s+out)?\s+(.+?)\s+with\s+(.+)$", re.I)
_SEARCH_FOR = re.compile(r"^search\s+for\s+(.+)$", re.I)
_IN_SPLIT = re.compile(r"\s+(?:in|into)\s+", re.I)


def _text_shape(req: str, snap: Snapshot):
    m = _FILL.match(req)
    if m:
        node = _resolve_field(snap, m.group(1))
        text = typed_text(m.group(2))
        if node is _REFUSE:
            return _REFUSE
        if node is None or not text or not _replace_ok(node):
            return _REFUSE if node is not None else None
        return [Action("set", id=node.id, text=text)]
    m = _SEARCH_FOR.match(req)
    if m:
        rest = m.group(1)
        if _IN_SPLIT.search(rest) and not quoted(rest):
            return None                 # "search for X in Y": let the model place it
        text = typed_text(rest)
        found = _field_candidates(snap, "search", search=True)
        if not text or len(found) != 1:
            return _REFUSE if len(found) > 1 else None
        return [Action("set", id=found[0].id, text=text)]
    m = _TYPE_IN.match(req)
    if not m:
        return None
    rest = m.group(1)
    # "type TEXT in X": try the target split points from the right.
    for sep in reversed(list(_IN_SPLIT.finditer(rest))):
        raw_text, target = rest[: sep.start()], rest[sep.end():]
        node = _resolve_field(snap, target)
        if node is None:
            continue
        if node is _REFUSE:
            return _REFUSE
        text = typed_text(raw_text)
        if not text or not _replace_ok(node):
            return _REFUSE
        return [Action("set", id=node.id, text=text)]
    if _IN_SPLIT.search(rest) and not (quoted(rest) and _unquote(rest) == quoted(rest)[0]):
        return None                     # it names a target we cannot find
    focus = snap.node(snap.focus_id) if snap.focus_id is not None else None
    if focus is None or not (focus.can_set and focus.enabled and not focus.secure) or focus.value \
            or focus.value_unread:
        return None
    text = typed_text(rest)
    if not text:
        return None
    return [Action("set", id=focus.id, text=text)]


_PRESS = re.compile(r"^(?:click|press|tap|hit|choose|select|push|open)\s+(?:on\s+)?(.+)$", re.I)


def _press_shape(req: str, snap: Snapshot):
    m = _PRESS.match(req)
    if not m:
        return None
    node = _resolve_press(snap, m.group(1))
    if node is None:
        return None
    if node is _REFUSE:
        return _REFUSE
    return [Action("press", id=node.id)]


_GO_TO = re.compile(r"^(?:go|take me|jump|switch)\s+to\s+(?:the\s+)?(.+?)\s+(page|tab|section)$", re.I)
_GO_ROLES = {"page": ("link", "tab", "radio", "button"), "tab": ("tab", "radio"),
             "section": ("link", "tab", "radio", "row", "button")}


def _go_to_shape(req: str, snap: Snapshot):
    """'go to the pricing page': the one link, tab or button called exactly that."""
    m = _GO_TO.match(req)
    if not m:
        return None
    target = norm(_unquote(m.group(1)))
    roles = _GO_ROLES[m.group(2).lower()]
    hits = [n for n in snap.nodes if target and n.can_press and n.enabled and not n.secure
            and n.role in roles and norm(n.label) == target]
    if len(hits) == 1:
        return [Action("press", id=hits[0].id)]
    return _REFUSE if len(hits) > 1 else None


def _in_row_shape(req: str, snap: Snapshot):
    """'edit Priya Raman's contact': a control whose name repeats down a list ("Edit" on
    every row), picked by the row the request names. The control's name must open the
    request ("edit …", "delete …"), the row's name must stand in it as whole words,
    and exactly one control may fit."""
    from .observe import _holders
    said = f" {norm(req)} "
    hits = []
    for node_id, holder in _holders(snap).items():
        node = snap.node(node_id)
        if node is None or not node.can_press or not node.enabled or node.secure:
            continue
        label, row = norm(node.label), norm(holder)
        possessive = norm(re.sub(r"(?i)'s\b", "", req))
        # The control's name must be the order itself: the request's first words, after
        # "click" or the like at most.
        if label and row and re.match(rf" (?:(?:click|press|tap|hit|choose|select|push) (?:on )?(?:the )?)?{re.escape(label)} ", said) \
                and (f" {row} " in said or f" {row} " in f" {possessive} "):
            hits.append(node)
    if len(hits) == 1:
        return [Action("press", id=hits[0].id)]
    return _REFUSE if len(hits) > 1 else None


_SCROLL = re.compile(r"^scroll\s+(?:back\s+|further\s+|a\s+bit\s+|the\s+page\s+)?(up|down|left|right)\b"
                     r"(?!\s+(?:and|then)\b)(?:\s+(?:to|for|a|the|so|in|on|some|more|please)\b.*)?$", re.I)


def _scroll_shape(req: str, snap: Snapshot):
    """'scroll down', 'scroll up to see older messages': the window's one scrolling
    area, or the one holding the most when there are several."""
    m = _SCROLL.match(req)
    if not m:
        return None
    way = m.group(1).lower()
    areas = [n for n in snap.nodes if n.can_scroll]
    if not areas:
        return [Action("scroll", direction=way)]
    if len(areas) == 1:
        return [Action("scroll", id=areas[0].id, direction=way)]
    parent = {n.id: n.parent for n in snap.nodes}
    held = {a.id: 0 for a in areas}
    for n in snap.nodes:
        up = n.parent
        hops = 0
        while up is not None and hops < 64:
            if up in held:
                held[up] += 1
            up = parent.get(up)
            hops += 1
    best = sorted(areas, key=lambda a: (-held[a.id], a.id))
    if held[best[0].id] == held[best[1].id]:
        return [Action("scroll", direction=way)]
    return [Action("scroll", id=best[0].id, direction=way)]


_SHAPES = (_menu_shape, _key_shape, _toggle_shape, _text_shape, _press_shape, _go_to_shape, _scroll_shape,
           _in_row_shape)


def _single(req: str, snap: Snapshot):
    results = []
    for shape in _SHAPES:
        got = shape(req, snap)
        if got is _REFUSE:
            return _REFUSE
        if got:
            results.append(got)
    distinct = {tuple(r) for r in results}
    if len(distinct) == 1:
        return results[0]
    return _REFUSE if distinct else None


# Harbor reads names, not looks: "the blue button", "the one on the left".
_BY_LOOKS = re.compile(r"(?i)\bthe\s+(?:big|small|large|little|round|blue|red|green|yellow|orange|purple|pink|"
                       r"grey|gray|black|white|left|right|top|bottom|first|second|third|last)?\s*"
                       r"(?:blue|red|green|yellow|orange|purple|pink|grey|gray|black|white)\s+"
                       r"(?:button|one|link|icon|thing|tab|box)\b")
_POINTING = re.compile(r"(?i)\b(?:the\s+other\s+one|that\s+one|this\s+one|the\s+one\s+(?:on|at|to|in|next)\b)")
_SECRET_WORDS = re.compile(r"\b(?:password|passcode|passphrase|pin|secret|card number|cvv|cvc)\b", re.I)


def settle(request: str, snapshot: Snapshot) -> Action | None:
    """What code alone can answer when `match` found nothing to do: an `ask` or a
    `fail`, or None for the model. The text is built from the person's own words.

    - the request names a control and two or more enabled ones carry that name: ask;
    - the request names a control that is there but turned off: fail;
    - the request asks to type something it does not give ("my address"): ask, or
      fail when it is a password or the like."""
    req = _clean(request)
    if not req:
        return None
    if _BY_LOOKS.search(req):
        return Action("ask", text="I can't see colours or where things sit. What does it say on it?")
    if _POINTING.search(req) and not quoted(req):
        return Action("ask", text="Which one do you mean? Tell me its name.")
    m = _PRESS.match(req)
    if m:
        name = _strip_the(_unquote(m.group(1)))
        target = norm(name)
        named = [n for n in snapshot.nodes if target and n.can_press and not n.secure and norm(n.label) == target]
        live = [n for n in named if n.enabled]
        if len(live) > 1:
            return Action("ask", text=f"There are {len(live)} things called {name} here. Which one do you mean?")
        if named and not live:
            return Action("fail", text=f"{name} is turned off right now")
        words = target.split()
        if not named and words:
            # No control is called exactly that. Two or more whose names hold every
            # word of it ("the report": "Report Q3", "Report Q4") is a question.
            holding = [n for n in snapshot.nodes if n.can_press and n.enabled and not n.secure
                       and all(w in norm(n.label).split() for w in words)]
            if len(holding) > 1:
                return Action("ask", text=f"There are {len(holding)} things here that could be {name}. Which one do you mean?")
    m = _TYPE_IN.match(req)
    if m and not quoted(req):
        rest = m.group(1)
        parts = _IN_SPLIT.split(rest, maxsplit=1)
        raw = parts[0].strip()
        if raw and typed_text(raw) is None and referent(raw):
            if _SECRET_WORDS.search(req):
                return Action("fail", text="Harbor never types passwords or other secrets")
            return Action("ask", text=f"What should I type for {raw}?")
    return None


_JOIN = re.compile(r"\s*(?:,\s*)?\b(?:and\s+then|and|then)\b\s*", re.I)


# "don't archive Mum's email", "should I delete it?": words about an action, not an order
# to do it. Nothing here acts on them.
_NOT_A_COMMAND = re.compile(r"(?i)^(?:don'?t|do\s+not|never|not|no|stop|avoid|should|shall|must\s+i|can\s+i|could\s+i|"
                            r"may\s+i|do\s+i|did|does|is|are|was|were|what|why|how|which|when|where|who|whether|if)\b")


def match(request: str, snapshot: Snapshot) -> list[Action] | None:
    """The actions for a request that names its target outright, or None."""
    req = _clean(request)
    if not req or "?" in (request or "") or _NOT_A_COMMAND.match(req):
        return None
    whole = _single(req, snapshot)
    if whole is _REFUSE:
        return None
    splits = []
    for sep in _JOIN.finditer(req):
        left, right = req[: sep.start()].strip(" ,"), req[sep.end():].strip(" ,")
        if not left or not right:
            continue
        first = _text_shape(left, snapshot)
        if not first or first is _REFUSE or first[0].kind != "set":
            continue
        second = _single(right, snapshot)
        if not second or second is _REFUSE or any(a.kind in ("done", "set") for a in second):
            continue
        splits.append(first + second)
    candidates = ([whole] if whole and whole is not _REFUSE else []) + splits
    distinct = {tuple(c) for c in candidates}
    if len(distinct) != 1:
        return None
    return list(candidates[0])
