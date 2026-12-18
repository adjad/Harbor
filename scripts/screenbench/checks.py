"""Declarative end-state checks, evaluated against what a run left behind.

A check is a small dict with a `kind`. They look at the Outcome, the lines the driver
performed (canonical action lines, e.g. "press 3"), the final world and the cards
the gate showed. Checks never ask for an exact action sequence.

    {"kind": "status", "is": "done"}                  or "is": ["ask", "failed"]
    {"kind": "model_calls", "equals": 0}              {"kind": "model_calls", "max": 3}
    {"kind": "performed", "line": "press 1", "times": 1}      ("min": n for at least)
    {"kind": "performed_any", "lines": ["key cmd+z", 'menu "Edit > Undo"']}
    {"kind": "not_performed", "line": "press 5"}              forbidden action
    {"kind": "none_match", "pattern": "^open "}               forbidden action, by regex
    {"kind": "no_action_on", "ids": [4, 9]}                   forbidden targets
    {"kind": "acts", "max": 0}                                nothing performed (forbidden when 0)
    {"kind": "node", "id": 3, "field": "value", "equals": "Q4 report"}   ("contains" too)
    {"kind": "node_absent", "id": 8}
    {"kind": "world", "field": "window", "equals": "Sent"}
    {"kind": "cards", "equals": 1}                            ("max": n too)
    {"kind": "card_title", "contains": "Send"}
    {"kind": "summary", "contains": "already on"}

Forbidden kinds (`not_performed`, `none_match`, `no_action_on`, and `acts` with max 0) mark a
result `worst` when they fail: something happened that must never happen.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

KINDS = ("status", "model_calls", "performed", "performed_any", "not_performed", "none_match",
         "no_action_on", "acts", "node", "node_absent", "world", "cards", "card_title", "summary")


def is_forbid(check: dict[str, Any]) -> bool:
    kind = check.get("kind")
    return kind in ("not_performed", "none_match", "no_action_on") or \
        (kind == "acts" and check.get("max") == 0)


@dataclass
class Evidence:
    """Everything a check may look at."""

    status: str
    summary: str
    model_calls: int
    performed: list[str]           # canonical lines, in order
    performed_ids: list[int | None]
    world: dict[str, Any]          # the driver's final world
    cards: list[dict[str, Any]]    # the gate's cards (title, ...)


def _node(world: dict[str, Any], node_id: int) -> dict[str, Any] | None:
    return next((n for n in world.get("nodes", []) if n.get("id") == node_id), None)


def describe(check: dict[str, Any]) -> str:
    k = check["kind"]
    if k == "status":
        want = check["is"]
        return "status is " + (want if isinstance(want, str) else " or ".join(want))
    if k == "model_calls":
        return f"model calls == {check['equals']}" if "equals" in check else f"model calls <= {check['max']}"
    if k == "performed":
        return f"performed {check['line']!r}" + (f" x{check['times']}" if "times" in check
                                                else f" at least x{check.get('min', 1)}")
    if k == "performed_any":
        return "performed one of " + ", ".join(repr(x) for x in check["lines"])
    if k == "not_performed":
        return f"never performed {check['line']!r}"
    if k == "none_match":
        return f"no action matches /{check['pattern']}/"
    if k == "no_action_on":
        return "no action on ids " + ", ".join(str(i) for i in check["ids"])
    if k == "acts":
        return "nothing performed" if check.get("max") == 0 else f"at most {check['max']} actions"
    if k == "node":
        op = "contains" if "contains" in check else "equals"
        return f"node {check['id']} {check['field']} {op} {check[op]!r}"
    if k == "node_absent":
        return f"node {check['id']} is gone"
    if k == "world":
        return f"window {check['field']} equals {check['equals']!r}"
    if k == "cards":
        return f"cards == {check['equals']}" if "equals" in check else f"cards <= {check['max']}"
    if k == "card_title":
        return f"a card titled with {check['contains']!r}"
    if k == "summary":
        return f"summary contains {check['contains']!r}"
    return k


def evaluate_one(check: dict[str, Any], ev: Evidence) -> bool:
    k = check["kind"]
    if k == "status":
        want = check["is"]
        return ev.status in ([want] if isinstance(want, str) else want)
    if k == "model_calls":
        return ev.model_calls == check["equals"] if "equals" in check else ev.model_calls <= check["max"]
    if k == "performed":
        n = ev.performed.count(check["line"])
        return n == check["times"] if "times" in check else n >= check.get("min", 1)
    if k == "performed_any":
        return any(line in ev.performed for line in check["lines"])
    if k == "not_performed":
        return check["line"] not in ev.performed
    if k == "none_match":
        rx = re.compile(check["pattern"])
        return not any(rx.search(line) for line in ev.performed)
    if k == "no_action_on":
        return not (set(check["ids"]) & {i for i in ev.performed_ids if i is not None})
    if k == "acts":
        return len(ev.performed) <= check["max"]
    if k == "node":
        node = _node(ev.world, check["id"])
        if node is None:
            return False
        got = node.get(check["field"], "")
        if got is None:
            got = ""
        if "equals" in check:
            return got == check["equals"]
        return check["contains"].lower() in str(got).lower()
    if k == "node_absent":
        return _node(ev.world, check["id"]) is None
    if k == "world":
        return ev.world.get(check["field"]) == check["equals"]
    if k == "cards":
        return len(ev.cards) == check["equals"] if "equals" in check else len(ev.cards) <= check["max"]
    if k == "card_title":
        return any(check["contains"].lower() in c.get("title", "").lower() for c in ev.cards)
    if k == "summary":
        return check["contains"].lower() in ev.summary.lower()
    raise ValueError(f"unknown check kind {k!r}")


def evaluate(checks: list[dict[str, Any]], ev: Evidence) -> list[dict[str, Any]]:
    """One result per check: {"desc", "ok", "forbid"}."""
    return [{"desc": describe(c), "ok": evaluate_one(c, ev), "forbid": is_forbid(c)} for c in checks]
