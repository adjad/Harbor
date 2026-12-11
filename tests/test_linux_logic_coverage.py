"""Every call the Swift checks recorded for Linux (tests/linux/vectors) is checked by some port's test,
and the ports stay free of what the shell has no place for."""
from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
LOGIC = TESTS.parent / "linux" / "harbor_shell" / "logic"
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "linux"))

import linux_vectors  # noqa: E402


def claims() -> dict[str, set[str]]:
    """Vector file -> the Swift types the tests run; "*" for a run of the whole file."""
    found: dict[str, set[str]] = {}
    for path in sorted([*TESTS.glob("test_linux_day_*.py"), *TESTS.glob("test_linux_brief_*.py"),
                        *TESTS.glob("test_linux_proactive_*.py")]):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "run"
                    and node.args and isinstance(node.args[0], ast.Constant)):
                continue
            types = next((k.value for k in node.keywords if k.arg == "types"), None)
            names = {"*"} if types is None else set(eval(  # noqa: S307 - this repository's own test source
                compile(ast.Expression(types), str(path), "eval"), vars(importlib.import_module(path.stem))))
            found.setdefault(node.args[0].value, set()).update(names)
    return found


def test_every_recorded_type_is_checked_by_a_port():
    files = {p.stem for p in linux_vectors.VECTORS.glob("*.json")}
    claimed = claims()
    assert files == set(claimed)
    for name in files:
        if "*" in claimed[name]:
            continue
        recorded = {c["call"].split(".")[0] for c in linux_vectors.load(name)}
        assert recorded <= claimed[name], f"{name}: no port checks {sorted(recorded - claimed[name])}"


def test_the_ports_need_only_the_standard_library_and_no_event_loop():
    banned = {"asyncio", "threading", "gi", "cairo", "service"}
    for path in LOGIC.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else [])
            for name in names:
                top = name.split(".")[0]
                assert top in sys.stdlib_module_names and top not in banned, f"{path.name} imports {name}"
            assert not isinstance(node, (ast.AsyncFunctionDef, ast.Await)), f"{path.name} is async"
