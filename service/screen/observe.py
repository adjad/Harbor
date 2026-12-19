"""A window as short numbered lines for the model, and what changed between two.

Format (one element per line, reading order, no indentation: nesting costs
tokens and a small model does not use it):

    Mail · New Message (dialog)
    1 button "Send" default
    2 field "To:" ="dana@example.com"
    3 field "Subject:" empty
    4 textarea "Message body" focused
    5 checkbox "Sign with key" off
    6 list "Inbox" (+40 more)
    (12 more not shown)

`<id> <role word> "<label>"`, then `="<value>"` when there is one, then the flags
that are true: focused, default, cancel, selected, on/off/mixed, disabled, secure,
empty (a text field with no text), then `(+N more)` when the app left children
out. A secure field's value is never printed. Labels and values are clipped.

A diff is lines of `+ <line>` (new, or never shown before), `~ <line>` (changed),
`- 5 6 7` (gone) and `focus 4` (focus moved), or `no change`.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Iterable

from .contract import Node, Snapshot, app_label

# The role words the app sends, and the shorter word the model reads for some.
ROLES = (
    "button", "link", "textfield", "textarea", "searchfield", "combobox", "checkbox",
    "radio", "switch", "popup", "menubutton", "tab", "slider", "stepper", "row", "cell",
    "text", "heading", "image", "list", "table", "outline", "group", "toolbar", "menu",
    "menuitem", "scrollarea", "webarea", "dialog", "sheet", "window", "element",
)
ROLE_WORDS = {
    "textfield": "field", "searchfield": "search", "combobox": "combo",
    "menubutton": "menu", "menuitem": "item", "scrollarea": "scroll", "webarea": "page",
    "outline": "list",
}

LABEL_MAX = 48       # characters of a label shown
VALUE_MAX = 40       # characters of a value shown
TEXT_MAX = 64        # characters of a plain text element (its words are the content)

# Token estimate, for budgeting only. Gemma's tokenizer averages a little over
# three characters per token on these lines (short words, digits, quotes). Retune
# CHARS_PER_TOKEN against real counts from scripts/toolbench when they exist.
CHARS_PER_TOKEN = 3.2

# A diff that costs more than this share of a fresh reading is replaced by one.
FRESH_SHARE = 0.7

_STOPWORDS = frozenset(
    "a an the and or of to in into on for at by with from it this that is be my me "
    "please then click press tap hit choose select push open type write enter put "
    "search fill turn check uncheck tick untick enable disable go button field box "
    "tab link menu item checkbox".split())


def estimate_tokens(text: str) -> int:
    """Rough token count: by characters, never below the word count."""
    if not text:
        return 0
    return max(len(text.split()), math.ceil(len(text) / CHARS_PER_TOKEN))


def request_words(request: str) -> frozenset[str]:
    """Lower-cased words of a request worth matching against labels (keep_words)."""
    return frozenset(w for w in re.findall(r"[a-z0-9]+", (request or "").lower())
                     if len(w) > 1 and w not in _STOPWORDS)


@dataclass(frozen=True)
class Reading:
    """What the model is shown. `shown` is every id the model has now seen (for a
    diff: the ids seen before that still exist, plus the ones it added)."""

    text: str
    shown: frozenset[int]
    tokens: int
    fresh: bool = True              # a whole window (render, or a diff that fell back)
    changed: bool = True            # False when a diff found nothing
    left_out: int = 0               # elements trimmed to fit the budget
    snapshot: Snapshot | None = None


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text.replace('"', "'")).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _actionable(node: Node) -> bool:
    return node.can_press or node.can_set or node.can_scroll


def worth_showing(node: Node, snap: Snapshot) -> bool:
    """Elements with nothing to act on or read (unlabelled containers) are skipped."""
    return bool(_actionable(node) or node.focused or node.id == snap.focus_id
                or node.label or node.value or node.placeholder or node.more)


_HOLDER_ROLES = frozenset({"row", "cell", "group", "list", "outline", "table"})
_repeats_cache: list[tuple[Snapshot, dict[int, str]]] = []


def _holders(snap: Snapshot) -> dict[int, str]:
    """For each control whose name is shared with another control in the window (an
    "Edit" on every row), the name of the row or group it sits in. That is what tells
    them apart; a control with a name of its own gets nothing added."""
    for kept, found in _repeats_cache:
        if kept is snap:
            return found
    by_name: dict[tuple[str, str], list[Node]] = {}
    for n in snap.nodes:
        if n.label and (n.can_press or n.can_set):
            by_name.setdefault((n.role, n.label.strip().lower()), []).append(n)
    index = {n.id: n for n in snap.nodes}
    found: dict[int, str] = {}
    for group in by_name.values():
        if len(group) < 2:
            continue
        for n in group:
            up, hops = n.parent, 0
            while up is not None and hops < 8:
                holder = index.get(up)
                if holder is None:
                    break
                if holder.role in _HOLDER_ROLES and holder.label and holder.role not in ("list", "outline", "table"):
                    found[n.id] = holder.label
                    break
                up, hops = holder.parent, hops + 1
    _repeats_cache.append((snap, found))
    del _repeats_cache[:-6]
    return found


def node_line(node: Node, snap: Snapshot, *, with_focus: bool = True) -> str:
    role = ROLE_WORDS.get(node.role, node.role[:12] or "element")
    parts = [str(node.id), role]
    name = node.label or node.placeholder
    value = "" if node.secure else node.value
    if not name and value and not node.can_set:
        name, value = value, ""                      # a text element: its value is its words
    plain = not _actionable(node) and not node.label
    if name:
        parts.append(f'"{_clip(name, TEXT_MAX if plain else LABEL_MAX)}"')
        holder = _holders(snap).get(node.id)
        if holder:
            parts.append(f'for "{_clip(holder, LABEL_MAX)}"')
    if value and value != name:
        parts.append(f'="{_clip(value, VALUE_MAX)}"')
    if with_focus and (node.focused or node.id == snap.focus_id):
        parts.append("focused")
    if node.id == snap.default_id:
        parts.append("default")
    if node.id == snap.cancel_id:
        parts.append("cancel")
    if node.selected:
        parts.append("selected")
    if node.checked:
        parts.append(node.checked)
    if not node.enabled and _actionable(node):
        parts.append("disabled")
    if node.secure:
        parts.append("secure")
    elif node.can_set and not node.value:
        parts.append("empty")
    if node.more:
        parts.append(f"(+{node.more} more)")
    return " ".join(parts)


def header_line(snap: Snapshot) -> str:
    head = app_label(snap.app_name or snap.bundle_id, 60) or "App"
    if snap.window_title and snap.window_title != snap.app_name:
        head += f" · {_clip(snap.window_title, LABEL_MAX)}"
    if snap.modal:
        head += " (dialog)"
    return head


def _names(node: Node) -> set[str]:
    """Words that name a node: its label and placeholder, and a text element's words."""
    words = f"{node.label} {node.placeholder}"
    if not node.can_set and not node.secure:
        words += f" {node.value}"
    return set(re.findall(r"[a-z0-9]+", words.lower()))


def _priority(node: Node, snap: Snapshot, keep: frozenset[str]) -> int:
    """Higher survives trimming. 8 and up are never dropped."""
    if node.focused or node.id == snap.focus_id:
        return 9
    if keep and _names(node) & keep:
        return 8
    if node.id in (snap.default_id, snap.cancel_id):
        return 6
    if _actionable(node):
        return 5 if node.enabled else 3
    if node.label or node.placeholder:
        return 2
    return 1


def render(snapshot: Snapshot, *, budget_tokens: int,
           keep_words: Iterable[str] = ()) -> Reading:
    """The window as lines, trimmed to `budget_tokens` (estimated).

    When it does not fit, the lowest-priority lines go first (plain text, then
    labelled things, then disabled controls, then controls, then the default and
    cancel buttons); the focused element and elements whose label holds one of
    `keep_words` are always kept, even past the budget.
    """
    keep = frozenset(w.lower() for w in keep_words if len(w) > 1)
    header = header_line(snapshot)
    rows = [(n, node_line(n, snapshot)) for n in snapshot.nodes if worth_showing(n, snapshot)]
    costs = [estimate_tokens(line) + 1 for _, line in rows]
    footer_extra = ["(window cut short)"] if snapshot.truncated else []
    fixed = estimate_tokens(header) + 1 + sum(estimate_tokens(x) + 1 for x in footer_extra)

    chosen = set(range(len(rows)))
    if fixed + sum(costs) > budget_tokens:
        avail = budget_tokens - fixed - estimate_tokens("(999 more not shown)") - 1
        prios = [_priority(n, snapshot, keep) for n, _ in rows]
        chosen = set()
        used = 0
        for i in sorted(range(len(rows)), key=lambda i: (-prios[i], i)):
            if prios[i] >= 8 or used + costs[i] <= avail:
                chosen.add(i)
                used += costs[i]
    left_out = len(rows) - len(chosen)
    lines = [header] + [rows[i][1] for i in sorted(chosen)] + footer_extra
    if left_out:
        lines.append(f"({left_out} more not shown)")
    text = "\n".join(lines)
    return Reading(text=text, shown=frozenset(rows[i][0].id for i in chosen),
                   tokens=estimate_tokens(text), fresh=True, changed=True,
                   left_out=left_out, snapshot=snapshot)


def diff(before: Snapshot, after: Snapshot, *, shown: Iterable[int], budget_tokens: int,
         keep_words: Iterable[str] = ()) -> Reading:
    """What changed from `before` (as the model last saw it) to `after`.

    A fresh reading (fresh=True) comes back when the app or dialog state changed, or when the diff would cost more than FRESH_SHARE of a fresh
    reading or more than the budget. A node the model never saw counts as added
    when it appears or changes; one never shown that did not change stays unshown.
    Focus moves are one `focus N` line, not two changed lines.
    """
    shown_set = set(shown)

    def fresh() -> Reading:
        return render(after, budget_tokens=budget_tokens, keep_words=keep_words)

    if (before.bundle_id, before.app_name, before.modal) != (after.bundle_id, after.app_name, after.modal):
        return fresh()

    old = {n.id: n for n in before.nodes}
    new_ids = {n.id for n in after.nodes}
    lines: list[str] = []
    if before.window_title != after.window_title:
        # One line says the window is another one now; the elements follow as usual,
        # and a window that really is all new still comes back as a fresh reading.
        lines.append(f'window is now "{_clip(after.window_title, 60)}"')
    added: set[int] = set()
    for n in after.nodes:
        prev = old.get(n.id)
        if n.id in shown_set and prev is not None:
            if node_line(prev, before, with_focus=False) != node_line(n, after, with_focus=False):
                lines.append("~ " + node_line(n, after))
                added.add(n.id)
            continue
        if not worth_showing(n, after):
            continue
        if prev is None or node_line(prev, before, with_focus=False) != node_line(n, after, with_focus=False):
            lines.append("+ " + node_line(n, after))
            added.add(n.id)
    gone = [n.id for n in before.nodes if n.id in shown_set and n.id not in new_ids]
    if gone:
        lines.append("- " + " ".join(map(str, gone)))
    if after.focus_id != before.focus_id:
        fnode = after.node(after.focus_id) if after.focus_id is not None else None
        if fnode is None:
            lines.append("focus none")
        elif fnode.id in shown_set or fnode.id in added:
            if fnode.id not in added:
                lines.append(f"focus {fnode.id}")
        else:
            lines.append("+ " + node_line(fnode, after))
            added.add(fnode.id)

    now_shown = frozenset((shown_set & new_ids) | added)
    if not lines:
        return Reading(text="no change", shown=now_shown, tokens=estimate_tokens("no change"),
                       fresh=False, changed=False, snapshot=after)
    text = "\n".join(lines)
    cost = estimate_tokens(text)
    if cost > budget_tokens:
        return fresh()
    whole = fresh()
    if cost > FRESH_SHARE * whole.tokens:
        return whole
    return Reading(text=text, shown=now_shown, tokens=cost, fresh=False, changed=True,
                   snapshot=after)
