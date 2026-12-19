"""Stand-ins for the app, the model and the person, shared by tests and the benchmark.

FakeDriver world format
-----------------------
A world is a plain dict (JSON-friendly). Node dicts use the field names of
`contract.Node`; a node's `focused` follows the world's `focus` unless given.

    WORLD = {
        "app": "Mail", "bundle_id": "com.apple.mail",
        "window": "New Message", "modal": False,
        "default": None, "cancel": None, "focus": 3,
        "nodes": [
            {"id": 1, "role": "button", "label": "Send", "can_press": True},
            {"id": 2, "role": "textfield", "label": "To:", "can_set": True},
            {"id": 3, "role": "textfield", "label": "Subject:", "can_set": True},
            {"id": 4, "role": "checkbox", "label": "Sign", "can_press": True, "checked": "off"},
        ],
        # Optional: the only menu paths and apps that exist (else every one does).
        "menus": ["File > Export…"],
        "apps": ["Safari"],
        # What an action does, keyed by its canonical line (actions.format_action),
        # or by the short form "set 2" / "scroll 9", or by the verb alone ("key").
        "effects": {
            "press 1": {"goto": "sent"},                       # switch to another scene
            "set 3": {"add": [{"id": 9, "role": "text", "value": "Draft saved"}]},
            'menu "File > Export…"': {"modal": True, "window": "Export",
                                      "add": [{"id": 20, "role": "button", "label": "Save",
                                               "can_press": True}],
                                      "default": 20},
            "key cmd+s": {"change": {"3": {"value": "Saved"}}, "remove": [9]},
            "press 2": {"error": "stale", "detail": "gone", "once": True},
        },
        # Other windows the world can switch to with "goto". A scene's keys
        # replace the world's (app, bundle_id, window, modal, default, cancel,
        # focus, nodes, effects, menus, apps); keys it leaves out are kept.
        "scenes": {
            "sent": {"window": "Inbox", "focus": None,
                     "nodes": [{"id": 30, "role": "row", "label": "Dana Example", "can_press": True}]},
        },
    }

Effect keys: "add" (node dicts, appended), "remove" (ids), "change" ({id: {field:
value}}; ids may be strings), "app", "bundle_id", "window", "modal", "default",
"cancel", "focus", "goto" (a scene name, applied first), "error" + "detail" (the
action fails with that code; nothing else in the effect is applied unless
"applied" is true: the app did it and still answered with the error), "blind"
(the answer carries no window, as when the app timed out), "snapshot_error" (a
code: every later reading of the window fails with it), "once" (the effect is used
one time, then forgotten).

Built-in behaviour without an effect: `set` writes the text into the node's value;
pressing a node with `checked` on/off flips it; an id that does not exist answers
"stale"; a menu path or app not in "menus"/"apps" (when given) answers "not_found"; a one-title
path (["Format"]) is found when a listed path starts with that title.
"""
from __future__ import annotations

import copy
import inspect
from dataclasses import fields
from typing import Any, Callable, Iterable

from .actions import format_action
from .contract import (ERR_NOT_FOUND, ERR_STALE, Action, ActResult, Card, Completion, Node,
                       ScreenError, Snapshot)
from .observe import estimate_tokens

_NODE_FIELDS = {f.name for f in fields(Node)}
_SCENE_KEYS = ("app", "bundle_id", "window", "modal", "default", "cancel", "focus", "nodes",
               "effects", "menus", "apps")


def make_node(id: int, role: str = "button", label: str = "", **kw: Any) -> Node:
    """A Node with sensible defaults: buttons, links, tabs, rows, checkboxes and
    menu items can be pressed; text fields can be set; scroll areas scroll."""
    if role in ("button", "link", "tab", "row", "cell", "checkbox", "radio", "switch", "popup",
                "menubutton", "menuitem"):
        kw.setdefault("can_press", True)
    if role in ("textfield", "textarea", "searchfield", "combobox"):
        kw.setdefault("can_set", True)
    if role in ("scrollarea", "list", "table", "outline", "webarea"):
        kw.setdefault("can_scroll", True)
    return Node(id=id, role=role, label=label, **kw)


def button(id: int, label: str, **kw: Any) -> Node:
    return make_node(id, "button", label, **kw)


def field(id: int, label: str = "", **kw: Any) -> Node:
    return make_node(id, "textfield", label, **kw)


def textarea(id: int, label: str = "", **kw: Any) -> Node:
    return make_node(id, "textarea", label, **kw)


def search(id: int, label: str = "Search", **kw: Any) -> Node:
    return make_node(id, "searchfield", label, **kw)


def secure(id: int, label: str = "Password", **kw: Any) -> Node:
    return make_node(id, "textfield", label, secure=True, **kw)


def checkbox(id: int, label: str, checked: str = "off", **kw: Any) -> Node:
    return make_node(id, "checkbox", label, checked=checked, **kw)


def text(id: int, words: str, **kw: Any) -> Node:
    return Node(id=id, role="text", value=words, **kw)


def make_snapshot(app: str = "Notes", nodes: Iterable[Node] = (), *, bundle_id: str | None = None,
                  title: str = "", **kw: Any) -> Snapshot:
    """A Snapshot. focus_id defaults to the node marked focused; bundle_id to
    'com.example.<app>'."""
    nodes = tuple(nodes)
    if "focus_id" not in kw:
        kw["focus_id"] = next((n.id for n in nodes if n.focused), None)
    if bundle_id is None:
        bundle_id = "com.example." + app.lower().replace(" ", "")
    return Snapshot(app_name=app, bundle_id=bundle_id, window_title=title, nodes=nodes, **kw)


# ---------------------------------------------------------------------------
# FakeDriver
# ---------------------------------------------------------------------------


class FakeDriver:
    """A scripted app. Records every action (`acts`), every snapshot request
    (`snapshots`) and every ended task (`ended`)."""

    def __init__(self, world: dict[str, Any], *, snapshot_error: str | None = None) -> None:
        self.world = copy.deepcopy(world)
        self.world.setdefault("nodes", [])
        self.world.setdefault("effects", {})
        self.snapshot_error = snapshot_error
        self.acts: list[Action] = []
        self.act_nodes: list[Node | None] = []
        self.snapshots = 0
        self.ended: list[str] = []

    # -- reading -----------------------------------------------------------

    def current(self, max_nodes: int = 10_000) -> Snapshot:
        w = self.world
        focus = w.get("focus")
        nodes = []
        for raw in w["nodes"][:max_nodes]:
            unknown = set(raw) - _NODE_FIELDS
            if unknown:
                raise ValueError(f"unknown node field(s) {sorted(unknown)} in {raw}")
            d = dict(raw)
            d.setdefault("focused", d["id"] == focus)
            nodes.append(Node(**d))
        return Snapshot(app_name=w.get("app", ""), bundle_id=w.get("bundle_id", ""),
                        window_title=w.get("window", ""), modal=bool(w.get("modal")),
                        default_id=w.get("default"), cancel_id=w.get("cancel"), focus_id=focus,
                        nodes=tuple(nodes), truncated=len(w["nodes"]) > max_nodes)

    async def snapshot(self, task_id: str, *, max_nodes: int) -> Snapshot:
        self.snapshots += 1
        if self.snapshot_error:
            raise ScreenError(self.snapshot_error, "scripted")
        return self.current(max_nodes)

    # -- acting ------------------------------------------------------------

    def _raw(self, node_id: int) -> dict[str, Any] | None:
        return next((n for n in self.world["nodes"] if n["id"] == node_id), None)

    def _effect(self, action: Action) -> dict[str, Any] | None:
        effects = self.world.get("effects") or {}
        keys = [format_action(action)]
        if action.kind == "menu":
            keys.append("menu " + " > ".join(action.path))
        if action.kind == "open":
            keys.append("open " + action.app)
        if action.id is not None:
            keys.append(f"{action.kind} {action.id}")
        keys.append(action.kind)
        for key in keys:
            if key in effects:
                effect = effects[key]
                if effect.get("once"):
                    del effects[key]
                return effect
        return None

    def _apply(self, effect: dict[str, Any]) -> None:
        w = self.world
        if "goto" in effect:
            scene = w.get("scenes", {})[effect["goto"]]
            for key in _SCENE_KEYS:
                if key in scene:
                    w[key] = copy.deepcopy(scene[key])
        for key in ("app", "bundle_id", "window", "modal", "default", "cancel", "focus"):
            if key in effect:
                w[key] = effect[key]
        if "remove" in effect:
            gone = set(effect["remove"])
            w["nodes"] = [n for n in w["nodes"] if n["id"] not in gone]
        for node_id, changes in (effect.get("change") or {}).items():
            raw = self._raw(int(node_id))
            if raw is not None:
                raw.update(changes)
        for raw in effect.get("add") or ():
            w["nodes"].append(copy.deepcopy(raw))

    def _result(self, ok: bool, observe: bool, max_nodes: int, error: str = "", detail: str = "") -> ActResult:
        return ActResult(ok=ok, error=error, detail=detail,
                         snapshot=self.current(max_nodes) if observe else None)

    async def act(self, task_id: str, action: Action, node: Node | None, *,
                  observe: bool, max_nodes: int) -> ActResult:
        self.acts.append(action)
        self.act_nodes.append(node)
        effect = self._effect(action)
        if effect and effect.get("snapshot_error"):
            self.snapshot_error = effect["snapshot_error"]
        observe = observe and not (effect and effect.get("blind"))
        if effect and effect.get("error"):
            if effect.get("applied"):
                self._apply(effect)
            return self._result(False, observe, max_nodes, effect["error"], effect.get("detail", ""))
        if action.id is not None and self._raw(action.id) is None:
            return self._result(False, observe, max_nodes, ERR_STALE, "no such element")
        if action.kind == "menu" and "menus" in self.world \
                and " > ".join(action.path) not in self.world["menus"] \
                and not (len(action.path) == 1
                         and any(m.split(" > ")[0] == action.path[0] for m in self.world["menus"])):
            # A one-title path opens that menu-bar menu, as the app does when the
            # title is on the bar.
            return self._result(False, observe, max_nodes, ERR_NOT_FOUND, "no such menu item")
        if action.kind == "open" and "apps" in self.world and action.app not in self.world["apps"]:
            return self._result(False, observe, max_nodes, ERR_NOT_FOUND, "no such app")
        if action.kind == "set":
            self._raw(action.id)["value"] = action.text  # type: ignore[index]
        if action.kind == "press":
            raw = self._raw(action.id)  # type: ignore[arg-type]
            if raw is not None and raw.get("checked") in ("on", "off"):
                raw["checked"] = "off" if raw["checked"] == "on" else "on"
        if effect:
            self._apply(effect)
        return self._result(True, observe, max_nodes)

    async def end(self, task_id: str) -> None:
        self.ended.append(task_id)


# ---------------------------------------------------------------------------
# Model and person stand-ins
# ---------------------------------------------------------------------------

Reply = str | Completion | BaseException | Callable[[list[dict[str, str]]], Any]


class ScriptedCompleter:
    """Returns the given replies in order. A reply may be a string, a Completion,
    an exception (raised), or a callable taking the messages (sync or async).
    Records each call as {"messages", "grammar", "max_tokens"}."""

    def __init__(self, replies: Iterable[Reply] = ()) -> None:
        self.replies: list[Reply] = list(replies)
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, messages: list[dict[str, str]], *, grammar: str,
                       max_tokens: int) -> Completion:
        self.calls.append({"messages": [dict(m) for m in messages], "grammar": grammar,
                           "max_tokens": max_tokens})
        if not self.replies:
            raise AssertionError("ScriptedCompleter ran out of replies")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if callable(reply) and not isinstance(reply, Completion):
            reply = reply(messages)
            if inspect.isawaitable(reply):
                reply = await reply
        if isinstance(reply, Completion):
            return reply
        prompt = sum(estimate_tokens(m["content"]) for m in messages)
        return Completion(text=str(reply), prompt_tokens=prompt, output_tokens=estimate_tokens(str(reply)))


class RecordingGate:
    """Answers cards from `answers` in order (no when it runs out), records cards
    and status lines. `stop()` (or `stop_after` status lines) stops the task."""

    def __init__(self, answers: Iterable[bool] = (), *, stop_after: int | None = None) -> None:
        self.answers = list(answers)
        self.cards: list[Card] = []
        self.statuses: list[str] = []
        self.stop_after = stop_after
        self._stopped = False

    async def confirm(self, card: Card) -> bool:
        self.cards.append(card)
        return self.answers.pop(0) if self.answers else False

    async def status(self, text: str) -> None:
        self.statuses.append(text)
        if self.stop_after is not None and len(self.statuses) >= self.stop_after:
            self._stopped = True

    def stop(self) -> None:
        self._stopped = True

    def stopped(self) -> bool:
        return self._stopped
