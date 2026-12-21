"""5C.2 split the three monolith modules move-only.

Every name each module had before the split (its `dir()` at origin/main 453c5530,
kept in fixtures/split_5c2_names.json) must still be importable from it, and each
name that moved must be the very same object in the old module and its new home,
so imports and `patch("service.<old>.<name>")` targets keep resolving.
"""
from __future__ import annotations

import ast
import importlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Python's own bookkeeping for annotated module-level assignments: it follows the
# annotated names to their new module and is not a name anything imports.
INTERPRETER_BOOKKEEPING = {"__conditional_annotations__"}
NAMES = json.loads((ROOT / "tests" / "fixtures" / "split_5c2_names.json").read_text())

# old module -> the modules its definitions moved to
SPLITS = {
    "service.safety.policy": [
        "service.safety.policy_rules",
        "service.safety.policy_linux",
        "service.safety.policy_shell_reach",
        "service.safety.policy_plain_delete",
        "service.safety.policy_review",
    ],
    "service.main": [
        "service.main_turn_hints",
        "service.main_cloud_setup",
        "service.main_answer_shaping",
    ],
}


def _defined(module: str) -> set[str]:
    path = ROOT / (module.replace(".", "/") + ".py")
    out: set[str] = set()
    for st in ast.parse(path.read_text()).body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(st.name)
        elif isinstance(st, ast.Assign):
            out.update(t.id for t in st.targets if isinstance(t, ast.Name))
        elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
            out.add(st.target.id)
    return out


@pytest.mark.parametrize("module", sorted(NAMES))
def test_every_pre_split_name_still_importable(module):
    mod = importlib.import_module(module)
    missing = [name for name in NAMES[module] if name not in INTERPRETER_BOOKKEEPING and not hasattr(mod, name)]
    assert missing == []


@pytest.mark.parametrize("old", sorted(SPLITS))
def test_moved_names_are_the_same_objects(old):
    old_mod = importlib.import_module(old)
    for new in SPLITS[old]:
        new_mod = importlib.import_module(new)
        moved = _defined(new)
        assert moved, new
        for name in moved:
            assert getattr(old_mod, name) is getattr(new_mod, name), f"{new}.{name}"
        # defined in one place only: a second definition would shadow a patch
        assert not (moved & _defined(old)), new


@pytest.mark.parametrize("old", sorted(SPLITS))
def test_new_modules_never_import_their_old_module(old):
    for new in SPLITS[old]:
        tree = ast.parse((ROOT / (new.replace(".", "/") + ".py")).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert node.module != old, new
                assert not (node.module == old.rpartition(".")[0]
                            and any(a.name == old.rpartition(".")[2] for a in node.names)), new
            elif isinstance(node, ast.Import):
                assert all(a.name != old for a in node.names), new
