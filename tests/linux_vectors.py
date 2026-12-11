"""Runs the Linux ports against what the app's Swift logic answered.

tests/LinuxVectors.swift records calls as {"call", "args", "result"}. A test module maps each call
name to its Python port and hands both to `run`:

    run("notch_day", {"DayTimeline.length": timeline.length, ...}, functions={"clock": clock})

Arguments are rebuilt from the port's type hints (dataclasses, enums, lists, optionals), so a port
takes the same argument names in snake_case. Results are compared as plain JSON.

The shapes both sides agree on:
  - a Swift struct is a dataclass with the same stored fields, in snake_case;
  - an enum without payloads is an `enum.Enum` whose member names are the case names in
    UPPER_SNAKE (its values are free);
  - an enum case with a payload is a dataclass with `CASE: ClassVar[str] = "caseName"`; one field
    named `value` is an unlabelled payload.
"""
from __future__ import annotations

import dataclasses
import enum
import inspect
import json
import keyword
import math
import re
import types
import typing
from pathlib import Path

VECTORS = Path(__file__).resolve().parent / "linux" / "vectors"


def snake(name: str) -> str:
    name = re.sub(r"(ID|URL)s(?![a-z])", lambda m: m[1].capitalize() + "s", name)
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()
    return name + "_" if keyword.iskeyword(name) else name     # Swift's `from` is `from_`


def camel(member: str) -> str:
    head, *rest = member.lower().split("_")
    return head + "".join(part.capitalize() for part in rest)


def load(name: str) -> list[dict]:
    return json.loads((VECTORS / f"{name}.json").read_text(encoding="utf-8"))


def plain(value):
    """A port's answer in the recorded form."""
    if isinstance(value, enum.Enum):
        return camel(value.name)
    if dataclasses.is_dataclass(value):
        fields = {f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)
                  if f.metadata.get("vector", True)}
        case = getattr(value, "CASE", None)
        if case is None:
            return fields
        if not fields:
            return case
        return {case: fields["value"] if list(fields) == ["value"] else fields}
    if isinstance(value, (set, frozenset)):
        return sorted((plain(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))
    if isinstance(value, dict):
        return {(k if isinstance(k, str) else str(plain(k))): plain(v) for k, v in value.items()}
    if isinstance(value, tuple) and hasattr(value, "_fields"):
        return {k: plain(v) for k, v in value._asdict().items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def expected(value):
    """A recorded answer with its struct keys in snake_case."""
    if isinstance(value, dict):
        if set(value) == {"$date"}:
            return value["$date"]
        if set(value) == {"$double"}:
            return float(value["$double"])
        # One capital-free key may be an enum case; `same` accepts either spelling.
        return {k: expected(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expected(v) for v in value]
    return value


def same(got, want) -> bool:
    if isinstance(got, bool) or isinstance(want, bool):
        return got is want
    if isinstance(got, (int, float)) and isinstance(want, (int, float)):
        return got == want or math.isclose(got, want, rel_tol=1e-12, abs_tol=1e-9)
    if isinstance(got, dict) and isinstance(want, dict):
        if len(got) != len(want):
            return False
        for key, value in want.items():
            name = key if key in got else snake(key)
            if name not in got or not same(got[name], value):
                return False
        return True
    if isinstance(got, list) and isinstance(want, list):
        return len(got) == len(want) and all(map(same, got, want))
    return type(got) is type(want) and got == want


def revive(hint, value, functions):
    """A recorded argument as the port's own type."""
    if isinstance(value, dict) and set(value) == {"$function"}:
        return functions[value["$function"]]
    if isinstance(value, dict) and set(value) == {"$date"}:
        return value["$date"]
    if isinstance(value, dict) and set(value) == {"$double"}:
        return float(value["$double"])
    origin = typing.get_origin(hint)
    if origin in (typing.Union, types.UnionType):
        options = [a for a in typing.get_args(hint) if a is not type(None)]
        if value is None:
            return None
        if len(options) == 1:
            return revive(options[0], value, functions)
        return _case(options, value, functions)
    if value is None:
        return None
    if origin in (list, set, frozenset, tuple) or hint in (list, set, frozenset, tuple):
        args = typing.get_args(hint)
        if origin is tuple and args and args[-1] is not Ellipsis:
            items = list(value.values()) if isinstance(value, dict) else value
            return tuple(revive(a, v, functions) for a, v in zip(args, items, strict=True))
        inner = args[0] if args else typing.Any
        return (origin or hint)(revive(inner, v, functions) for v in value)
    if origin is dict:
        inner = typing.get_args(hint)[1]
        return {k: revive(inner, v, functions) for k, v in value.items()}
    if inspect.isclass(hint) and issubclass(hint, enum.Enum):
        return next(m for m in hint if camel(m.name) == value)
    if inspect.isclass(hint) and issubclass(hint, tuple) and hasattr(hint, "_fields"):
        hints = typing.get_type_hints(hint)
        return hint(**{snake(k): revive(hints[snake(k)], v, functions) for k, v in value.items()})
    if dataclasses.is_dataclass(hint):
        if getattr(hint, "CASE", None) is not None:
            return _case([hint], value, functions)
        return _struct(hint, value, functions)
    return value


def _struct(hint, value, functions):
    hints = typing.get_type_hints(hint)
    return hint(**{snake(k): revive(hints[snake(k)], v, functions) for k, v in value.items()})


def _case(options, value, functions):
    name, payload = (value, None) if isinstance(value, str) else (next(iter(value.items())) if isinstance(value, dict) and value else (None, None))
    for option in options:
        if getattr(option, "CASE", None) == name and name is not None:
            names = [f.name for f in dataclasses.fields(option)]
            if not names:
                return option()
            if names == ["value"]:
                return option(revive(typing.get_type_hints(option)["value"], payload, functions))
            return _struct(option, payload, functions)
        if inspect.isclass(option) and issubclass(option, enum.Enum) and isinstance(value, str):
            for member in option:
                if camel(member.name) == value:
                    return member
    return value


def reword(value, words: dict[str, str]):
    if isinstance(value, str):
        for mac, linux in words.items():
            value = value.replace(mac, linux)
        return value
    if isinstance(value, list):
        return [reword(v, words) for v in value]
    if isinstance(value, dict):
        return {k: reword(v, words) for k, v in value.items()}
    return value


def run(name: str, ports: dict, *, types: tuple[str, ...] = (), functions: dict | None = None, linux_words: dict[str, str] | None = None,
        linux_differs: dict[str, str] | None = None) -> int:
    """Checks every recorded case of `name`; returns how many ran.

    types: only calls on these Swift types ("DayWeek" takes "DayWeek.cards"), for a file several
    modules port between them. tests/test_linux_logic_coverage.py checks that none is left out.
    linux_words: Mac sentence -> Linux sentence, where the wording differs on purpose (arguments too).
    linux_differs: call name -> why Linux answers differently; the module tests those itself.
    Every entry of both must be used, and every recorded call must be ported or listed."""
    functions, linux_words, linux_differs = functions or {}, linux_words or {}, linux_differs or {}
    cases, failures, ran, used = load(name), [], 0, set()
    if types:
        cases = [c for c in cases if c["call"].split(".")[0] in types]
    unknown = {c["call"] for c in cases} - set(ports) - set(linux_differs)
    assert not unknown, f"{name}: recorded but not ported: {sorted(unknown)}"
    for case in cases:
        call = case["call"]
        if call in linux_differs:
            used.add(call)
            continue
        port = ports[call]
        hints = typing.get_type_hints(port if not inspect.isclass(port) else port.__init__)
        args = {}
        for key, value in case["args"].items():
            key = key if key in hints else snake(key)
            # What the app built carries its words into later calls; on Linux they are the Linux ones.
            args[key] = revive(hints.get(key, typing.Any), reword(value, linux_words), functions)
        want = expected(case["result"])
        text = json.dumps(want, ensure_ascii=False)
        for mac in linux_words:
            if json.dumps(mac, ensure_ascii=False)[1:-1] in text:
                used.add(mac)
        want = reword(want, linux_words)
        got = plain(port(**args))
        ran += 1
        if not same(got, want):
            failures.append(f"{call}({case['args']})\n    port: {got}\n    app:  {want}")
    assert not failures, f"{name}: {len(failures)} of {ran} differ\n" + "\n".join(failures[:8])
    unused = (set(linux_words) | set(linux_differs)) - used
    assert not unused, f"{name}: listed as different but never seen: {sorted(unused)}"
    assert set(ports) <= {c["call"] for c in cases}, f"{name}: no case for {sorted(set(ports) - {c['call'] for c in cases})}"
    return ran
