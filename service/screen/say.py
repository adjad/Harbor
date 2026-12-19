"""The short lines the person sees: what Harbor is doing now, and how a task ended.

Typed text is never repeated here and a secure value never could be: a line names
the control, not what went into it.
"""
from __future__ import annotations

import re
from typing import Sequence

from .contract import Action, Node, Snapshot, Step

NAME_MAX = 32
_MOD_SYMBOLS = (("ctrl", "⌃"), ("alt", "⌥"), ("shift", "⇧"), ("cmd", "⌘"))   # macOS display order
_KEY_WORDS = {
    "return": "Return", "enter": "Enter", "escape": "Escape", "tab": "Tab", "space": "Space",
    "delete": "Delete", "forwarddelete": "Forward Delete", "up": "↑", "down": "↓",
    "left": "←", "right": "→", "home": "Home", "end": "End", "pageup": "Page Up",
    "pagedown": "Page Down", "comma": ",", "period": ".", "slash": "/", "backslash": "\\",
    "minus": "-", "equal": "=", "semicolon": ";", "quote": "'", "grave": "`",
    "leftbracket": "[", "rightbracket": "]",
}


def node_name(node: Node | None) -> str:
    """A control's name for a person: its label (or placeholder), clipped, without
    a trailing colon. Empty when it has none."""
    if node is None:
        return ""
    name = re.sub(r"\s+", " ", node.label or node.placeholder).strip().rstrip(":").strip()
    if len(name) > NAME_MAX:
        name = name[: NAME_MAX - 1].rstrip() + "…"
    return name


def combo_text(combo: str) -> str:
    """'cmd+shift+s' -> '⇧⌘S', 'return' -> 'Return'."""
    parts = combo.split("+")
    mods, key = set(parts[:-1]), parts[-1]
    key_text = _KEY_WORDS.get(key, key.upper() if len(key) == 1 or re.fullmatch(r"f\d+", key) else key)
    sym = "".join(s for m, s in _MOD_SYMBOLS if m in mods)
    return sym + key_text


def menu_text(path: Sequence[str]) -> str:
    return " ▸ ".join(path)


def _target(action: Action, snapshot: Snapshot | None) -> tuple[Node | None, str]:
    node = snapshot.node(action.id) if (snapshot is not None and action.id is not None) else None
    return node, node_name(node)


def say(action: Action, snapshot: Snapshot | None) -> str:
    """'Pressing Export', 'Typing in Subject', 'Opening File ▸ Export…', 'Pressing ⌘S'."""
    node, name = _target(action, snapshot)
    k = action.kind
    if k == "press":
        if node is not None and node.checked in ("on", "off") and name:
            return f"Turning {'off' if node.checked == 'on' else 'on'} {name}"
        return f"Pressing {name}" if name else "Pressing a button"
    if k == "set":
        return f"Typing in {name}" if name else "Typing"
    if k == "key":
        return f"Pressing {combo_text(action.combo)}"
    if k == "menu":
        if len(action.path) == 1:
            return f"Opening the {action.path[0]} menu"
        return f"Opening {menu_text(action.path)}"
    if k == "scroll":
        return f"Scrolling {name} {action.direction}" if name else f"Scrolling {action.direction}"
    if k == "open":
        return f"Opening {action.app}"
    if k == "ask":
        return "Asking you"
    if k == "fail":
        return "Stopping"
    return "Done"


def past(step: Step, snapshot: Snapshot | None = None) -> str:
    """'pressed Export', 'typed in Subject', 'chose File ▸ Export…'. Built from the
    status line already shown, so it needs no snapshot."""
    said = step.said
    for now, then in (("Pressing ", "pressed "), ("Typing in ", "typed in "), ("Typing", "typed"),
                      ("Turning on ", "turned on "), ("Turning off ", "turned off "),
                      ("Scrolling ", "scrolled "), ("Opening ", "opened ")):
        if said.startswith(now):
            rest = said[len(now):]
            if then == "opened " and step.action.kind == "menu":
                if len(step.action.path) == 1:
                    return "opened " + rest          # "opened the Format menu"
                return "chose " + rest
            return then + rest
    return said[:1].lower() + said[1:]


_GERUNDS = (("Press ", "pressing "), ("Type ", "typing "), ("Replace ", "replacing "),
            ("Choose ", "choosing "), ("Switch to ", "switching to "), ("Open ", "opening "))


def declined(title: str) -> str:
    """The reason a task stopped at a card the person said no to:
    'Press an unnamed button in TextEdit' -> 'You said no to pressing an unnamed button in TextEdit'."""
    text = " ".join(str(title or "").split()).rstrip("?").strip()
    for card, doing in _GERUNDS:
        if text.startswith(card):
            return f"You said no to {doing}{text[len(card):]}"
    return f"You said no to {text[:1].lower() + text[1:]}" if text else "You said no"


def _join(items: list[str]) -> str:
    if len(items) > 3:
        items = items[:3] + [f"{len(items) - 3} more"]
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def summary(status: str, steps: Sequence[Step], *, reason: str = "") -> str:
    """The closing line.

    done:   'Done: pressed Export.' (or `reason` when given, e.g. already on)
    other:  '<reason>.' plus ' I pressed Export first.' when something was done.
    """
    did = [past(s) for s in steps if s.outcome == "ok"]
    if status == "done":
        if reason:
            return _sentence(reason)
        return f"Done: {_join(did)}." if did else "Done."
    text = _sentence(reason or "I couldn't finish that")
    if did:
        text += f" I {_join(did)} first."
    return text


def did(steps: Sequence[Step]) -> str:
    """What was done, with no claim that the request is finished: 'I pressed Forward.'
    The loop uses it when code, not the model, ended the task after a step."""
    done = [past(s) for s in steps if s.outcome == "ok"]
    return f"I {_join(done)}." if done else "Done."


def _sentence(text: str) -> str:
    text = text.strip()
    if not text:
        return text
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".?!" else text + "."
