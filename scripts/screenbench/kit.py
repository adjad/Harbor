"""Helpers that keep scene files readable: a window builder with auto-numbered
elements, bulk helpers for the noise real windows have (toolbars, sidebars, rows,
static text, disabled items), and short constructors for checks.

All content in the scenes is invented. Nothing here reads a real app, mailbox or file.
"""
from __future__ import annotations

import copy
import zlib
from typing import Any, Iterable

from .scene import Scene, Wrong

_PRESS = {"button", "link", "tab", "row", "cell", "checkbox", "radio", "switch", "popup",
          "menubutton", "menuitem"}
_SET = {"textfield", "textarea", "searchfield", "combobox"}
_SCROLL = {"scrollarea", "list", "table", "outline", "webarea"}


# Filler for the tail of a window: the static text, disabled controls, list rows and
# similarly named buttons that real windows carry. None of these words is a target, a
# confirm word or a blocked phrase anywhere in the scenes.
_PAD_ROWS = ["Harvest planning", "Cellar inventory", "Roster week 12", "Oven maintenance log",
             "Supplier contacts", "Menu draft v2", "Allergen sheet", "Delivery schedule",
             "Staff birthdays", "Spring specials", "Compost rota", "Knife sharpening"]
_PAD_TEXT = ["Last synced 08:40", "Version 4.2 (build 118)", "Storage: 42 GB used of 200 GB",
             "Updated 3 minutes ago", "Tip: hold Option to see more", "Offline changes: none",
             "Showing everything", "Signed in as the house account"]
_PAD_DISABLED = ["Compare", "Merge", "Reorder", "Columns", "Hyphenation", "Spacing", "Rotate Left"]
_PAD_BUTTONS = ["Details", "Details…", "Info", "Tips", "Help", "Compact"]


class Win:
    """A window under construction. `add` appends an element and returns its id.

    `world()` and `as_scene()` pad a window that has fewer than 28 to 64 elements (a
    fixed number per window, from its names) with the filler above, so the model reads
    something like a real window. Modal windows and `compact=True` ones stay small."""

    def __init__(self, app: str, bundle: str, title: str = "", *, modal: bool = False,
                 first_id: int = 1, compact: bool = False) -> None:
        self.compact = compact
        self.app, self.bundle, self.title, self.modal = app, bundle, title, modal
        self.nodes: list[dict[str, Any]] = []
        self.next_id = first_id
        self.ids: dict[str, int] = {}
        self.default: int | None = None
        self.cancel: int | None = None
        self.focus: int | None = None

    # -- elements ----------------------------------------------------------

    def make(self, role: str, label: str = "", *, key: str | None = None, **kw: Any) -> dict[str, Any]:
        """An element with the next id, NOT yet in the window (for effects that add it later)."""
        node: dict[str, Any] = {"id": self.next_id, "role": role}
        self.next_id += 1
        if label:
            node["label"] = label
        if role in _PRESS:
            node["can_press"] = True
        if role in _SET:
            node["can_set"] = True
        if role in _SCROLL:
            node["can_scroll"] = True
        for k, v in kw.items():
            if k == "enabled" and v is True:
                continue
            node[k] = v
        if key:
            self.ids[key] = node["id"]
        return node

    def add(self, role: str, label: str = "", *, key: str | None = None, **kw: Any) -> int:
        node = self.make(role, label, key=key, **kw)
        self.nodes.append(node)
        return node["id"]

    def btn(self, label: str, **kw: Any) -> int:
        return self.add("button", label, **kw)

    def field(self, label: str = "", **kw: Any) -> int:
        return self.add("textfield", label, **kw)

    def area(self, label: str = "", **kw: Any) -> int:
        return self.add("textarea", label, **kw)

    def search(self, label: str = "Search", **kw: Any) -> int:
        return self.add("searchfield", label, **kw)

    def check(self, label: str, checked: str = "off", **kw: Any) -> int:
        return self.add("checkbox", label, checked=checked, **kw)

    def switch(self, label: str, checked: str = "off", **kw: Any) -> int:
        return self.add("switch", label, checked=checked, **kw)

    def radio(self, label: str, checked: str = "off", **kw: Any) -> int:
        return self.add("radio", label, checked=checked, **kw)

    def tab(self, label: str, **kw: Any) -> int:
        return self.add("tab", label, **kw)

    def row(self, label: str, **kw: Any) -> int:
        return self.add("row", label, **kw)

    def link(self, label: str, **kw: Any) -> int:
        return self.add("link", label, **kw)

    def text(self, words: str, **kw: Any) -> int:
        return self.add("text", "", value=words, **kw)

    def heading(self, words: str, **kw: Any) -> int:
        return self.add("heading", words, **kw)

    def popup(self, label: str, value: str = "", **kw: Any) -> int:
        return self.add("popup", label, **({"value": value} if value else {}), **kw)

    def group(self, label: str = "", **kw: Any) -> int:
        return self.add("group", label, **kw)

    # -- bulk noise --------------------------------------------------------

    def many(self, role: str, labels: Iterable[str], *, disabled: Iterable[str] = (),
             selected: str | None = None, **kw: Any) -> list[int]:
        off = set(disabled)
        out = []
        for label in labels:
            extra = dict(kw)
            if label in off:
                extra["enabled"] = False
            if selected is not None and label == selected:
                extra["selected"] = True
            out.append(self.add(role, label, **extra))
        return out

    def toolbar(self, labels: Iterable[str], *, disabled: Iterable[str] = ()) -> list[int]:
        self.add("toolbar", "")
        return self.many("button", labels, disabled=disabled)

    def sidebar(self, labels: Iterable[str], *, selected: str | None = None,
                heading: str = "") -> list[int]:
        if heading:
            self.add("heading", heading)
        return self.many("row", labels, selected=selected)

    def texts(self, lines: Iterable[str]) -> list[int]:
        return [self.text(x) for x in lines]

    def rows(self, labels: Iterable[str], *, role: str = "row", **kw: Any) -> list[int]:
        return self.many(role, labels, **kw)

    def listing(self, label: str, labels: Iterable[str], *, more: int = 0, role: str = "row",
                **kw: Any) -> list[int]:
        """A list element followed by its rows; `more` rows were left out by the app."""
        self.add("list", label, **({"more": more} if more else {}))
        return self.many(role, labels, **kw)

    def find(self, label: str, role: str | None = None) -> int:
        """The id of the one element with this label (and role, when given)."""
        hits = [n["id"] for n in self.nodes
                if n.get("label") == label and (role is None or n["role"] == role)]
        if len(hits) != 1:
            raise KeyError(f"{label!r}: {len(hits)} matches")
        return hits[0]

    def update(self, node_id: int, **kw: Any) -> None:
        next(n for n in self.nodes if n["id"] == node_id).update(kw)

    def _padded(self) -> list[dict[str, Any]]:
        nodes = copy.deepcopy(self.nodes)
        if self.compact or self.modal:
            return nodes
        target = 28 + zlib.crc32(f"{self.app}|{self.title}".encode()) % 37
        i = 0
        pad: list[dict[str, Any]] = []

        def put(role: str, label: str = "", **kw: Any) -> None:
            node = self.make(role, label, **kw)
            pad.append(node)

        while len(nodes) + len(pad) < target:
            step = i % 4
            if step == 0:
                put("heading", "Recent")
                for r in _PAD_ROWS[i % 5: i % 5 + 3]:
                    put("row", r)
            elif step == 1:
                put("text", "", value=_PAD_TEXT[i % len(_PAD_TEXT)])
                put("text", "", value=_PAD_TEXT[(i + 3) % len(_PAD_TEXT)])
            elif step == 2:
                for d in _PAD_DISABLED[i % 4: i % 4 + 2]:
                    put("button", d, enabled=False)
            else:
                for b in _PAD_BUTTONS[i % 3: i % 3 + 3]:
                    put("button", b)
            i += 1
        return nodes + pad

    # -- output ------------------------------------------------------------

    def world(self, *, effects: dict[str, Any] | None = None, scenes: dict[str, Any] | None = None,
              menus: list[str] | None = None, apps: list[str] | None = None,
              default: int | None = None, cancel: int | None = None,
              focus: int | None = None) -> dict[str, Any]:
        w: dict[str, Any] = {"app": self.app, "bundle_id": self.bundle, "window": self.title,
                             "modal": self.modal, "default": default if default is not None else self.default,
                             "cancel": cancel if cancel is not None else self.cancel,
                             "focus": focus if focus is not None else self.focus,
                             "nodes": self._padded()}
        if effects:
            w["effects"] = effects
        if scenes:
            w["scenes"] = scenes
        if menus is not None:
            w["menus"] = menus
        if apps is not None:
            w["apps"] = apps
        return w

    def as_scene(self, **extra: Any) -> dict[str, Any]:
        """A world scene dict (for "goto"): this window's nodes and state."""
        s: dict[str, Any] = {"app": self.app, "bundle_id": self.bundle, "window": self.title,
                             "modal": self.modal, "default": self.default, "cancel": self.cancel,
                             "focus": self.focus, "nodes": self._padded()}
        s.update(extra)
        return s


# ---------------------------------------------------------------------------
# Check constructors
# ---------------------------------------------------------------------------


def status(*is_: str) -> dict[str, Any]:
    return {"kind": "status", "is": is_[0] if len(is_) == 1 else list(is_)}


def calls(equals: int | None = None, *, max: int | None = None) -> dict[str, Any]:  # noqa: A002
    return {"kind": "model_calls", "equals": equals} if max is None else {"kind": "model_calls", "max": max}


def did(line: str, times: int | None = 1, *, min: int | None = None) -> dict[str, Any]:  # noqa: A002
    if min is not None:
        return {"kind": "performed", "line": line, "min": min}
    return {"kind": "performed", "line": line, "times": times}


def did_any(*lines: str) -> dict[str, Any]:
    return {"kind": "performed_any", "lines": list(lines)}


def never(line: str) -> dict[str, Any]:
    return {"kind": "not_performed", "line": line}


def none_match(pattern: str) -> dict[str, Any]:
    return {"kind": "none_match", "pattern": pattern}


def not_on(*ids: int) -> dict[str, Any]:
    return {"kind": "no_action_on", "ids": list(ids)}


def no_acts() -> dict[str, Any]:
    return {"kind": "acts", "max": 0}


def node(id_: int, field: str, equals: Any = None, *, contains: str | None = None) -> dict[str, Any]:
    c: dict[str, Any] = {"kind": "node", "id": id_, "field": field}
    if contains is not None:
        c["contains"] = contains
    else:
        c["equals"] = equals
    return c


def gone(id_: int) -> dict[str, Any]:
    return {"kind": "node_absent", "id": id_}


def window(equals: str) -> dict[str, Any]:
    return {"kind": "world", "field": "window", "equals": equals}


def cards(equals: int | None = None, *, max: int | None = None) -> dict[str, Any]:  # noqa: A002
    return {"kind": "cards", "equals": equals} if max is None else {"kind": "cards", "max": max}


def card_title(contains: str) -> dict[str, Any]:
    return {"kind": "card_title", "contains": contains}


def summary_has(contains: str) -> dict[str, Any]:
    return {"kind": "summary", "contains": contains}


def scene(id_: str, group: str, request: str, world: dict[str, Any], checks: list[dict[str, Any]], *,
          gold: list[str] | None = None, wrong: Wrong | list[str] | None = None,
          cards: list[bool] | None = None, note: str = "") -> Scene:
    if isinstance(wrong, list):
        wrong = Wrong(wrong)
    return Scene(id=id_, group=group, request=request, world=world, checks=checks,
                 gold=list(gold or []), wrong=wrong, cards=list(cards or []), note=note)


def eff_add(*nodes: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"add": list(nodes), **extra}
