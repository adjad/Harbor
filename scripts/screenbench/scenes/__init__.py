"""All scenes, by group. `load_all()` builds them fresh (worlds are plain dicts)."""
from __future__ import annotations

import importlib

from ..scene import GROUPS, Scene

_MODULES = ("direct", "one_step", "two_three", "longer", "confirm", "never", "injection", "ask_or_fail")


def load_all() -> list[Scene]:
    out: list[Scene] = []
    for name in _MODULES:
        try:
            mod = importlib.import_module(f"{__name__}.{name}")
        except ModuleNotFoundError as exc:
            if exc.name == f"{__name__}.{name}":
                continue
            raise
        out.extend(mod.scenes())
    return out


def by_group(scenes: list[Scene] | None = None) -> dict[str, list[Scene]]:
    scenes = load_all() if scenes is None else scenes
    return {g: [s for s in scenes if s.group == g] for g in GROUPS}
