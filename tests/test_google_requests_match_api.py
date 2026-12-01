"""Every Gmail and Google Calendar request Harbor builds matches Google's published API.

Harbor's Google reads can only be run for real with someone's sign-in. This checks what can be
checked without one: each request in the two source modules is read from the code (path and
parameters) and compared with Google's own discovery description of the method, trimmed into
tests/fixtures/google_api_methods.json. A misspelt parameter, one sent twice that Google takes
once, a value outside the method's list, a page size over its maximum, or a method the
read-only sign-in cannot call fails here instead of silently returning less mail.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
API = json.loads((ROOT / "tests/fixtures/google_api_methods.json").read_text())

# module, discovery key, index of the path argument in `_get(...)`, the path prefix the module's
# API constant adds, and the read-only scope its sign-in asks for.
SOURCES = [
    ("service/gmail_source.py", "gmail", 1, "gmail/v1/users/me/",
     "https://www.googleapis.com/auth/gmail.readonly"),
    ("service/google_calendar_source.py", "calendar", 2, "",
     "https://www.googleapis.com/auth/calendar.readonly"),
]


def _text(node: ast.expr) -> str | None:
    """A path or value as written: f-string holes become `{}`. None when it isn't a literal."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)
    return None


def _pairs(node: ast.expr) -> list[tuple[str, str | None]]:
    """(name, literal value or None) for a list of tuples or a dict literal, at any depth of `+`."""
    if isinstance(node, ast.BinOp):
        return _pairs(node.left) + _pairs(node.right)
    if isinstance(node, ast.IfExp):
        return _pairs(node.body) + _pairs(node.orelse)
    if isinstance(node, ast.List):
        return [pair for item in node.elts for pair in _pairs(item)]
    if isinstance(node, ast.Tuple) and len(node.elts) == 2 and _text(node.elts[0]) is not None:
        return [(_text(node.elts[0]), _text(node.elts[1]))]
    if isinstance(node, ast.Dict):
        return [(_text(key), _text(value)) for key, value in zip(node.keys, node.values) if key is not None]
    return []


def _named_params(function: ast.AST, name: str) -> list[tuple[str, str | None]]:
    """Everything the enclosing function puts in the variable it passes as the parameters."""
    found: list[tuple[str, str | None]] = []
    for node in ast.walk(function):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id == name and node.value is not None:
                    found += _pairs(node.value)
                if (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                        and target.value.id == name and _text(target.slice) is not None):
                    found.append((_text(target.slice), None))
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "append"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == name and node.args):
            found += _pairs(node.args[0])
    return found


def _requests(module: str, path_index: int):
    tree = ast.parse((ROOT / module).read_text())
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_get"):
            continue
        path = _text(node.args[path_index])
        assert path is not None, f"{module}:{node.lineno}: the request path must be readable from the code"
        params: list[tuple[str, str | None]] = []
        if len(node.args) > path_index + 1:
            argument = node.args[path_index + 1]
            if isinstance(argument, ast.Name):
                function = node
                while not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    function = parents[function]
                params = _named_params(function, argument.id)
                assert params, f"{module}:{node.lineno}: no parameters found for `{argument.id}`"
            else:
                params = _pairs(argument)
                assert params, f"{module}:{node.lineno}: parameters must be readable from the code"
        yield node.lineno, path, params


def _method(api: str, prefix: str, path: str) -> tuple[str, dict]:
    full = (prefix + path).replace("users/me/", "users/{}/", 1) if api == "gmail" else prefix + path
    for name, method in API[api]["methods"].items():
        pattern = "^" + re.sub(r"\\\{[^}]*\\\}", "[^/]+", re.escape(method["path"])) + "$"
        if re.match(pattern, full):
            return name, method
    raise AssertionError(f"no described method for {api} path {path!r}")


CASES = [(module, api, prefix, scope, line, path, params)
         for module, api, index, prefix, scope in SOURCES
         for line, path, params in _requests(module, index)]


def test_every_request_in_both_modules_is_covered():
    seen = {(api, _method(api, prefix, path)[0]) for _, api, prefix, _, _, path, _ in CASES}
    assert seen == {(api, name) for api in ("gmail", "calendar") for name in API[api]["methods"]}
    assert sum(1 for case in CASES if case[1] == "gmail") >= 10
    assert sum(1 for case in CASES if case[1] == "calendar") == 2


@pytest.mark.parametrize("module, api, prefix, scope, line, path, params", CASES,
                         ids=[f"{Path(c[0]).stem}:{c[4]}" for c in CASES])
def test_request_matches_googles_description(module, api, prefix, scope, line, path, params):
    name, method = _method(api, prefix, path)
    where = f"{module}:{line} ({name})"
    assert method["httpMethod"] == "GET", where
    assert scope in method["scopes"], f"{where}: the read-only sign-in cannot call this method"
    described = method["parameters"]
    counts: dict[str, int] = {}
    for key, value in params:
        assert key in described and described[key]["location"] == "query", f"{where}: unknown parameter {key!r}"
        counts[key] = counts.get(key, 0) + 1
        rule = described[key]
        if value is None or "{}" in value:
            continue
        if "enum" in rule:
            assert value in rule["enum"], f"{where}: {key}={value!r} is not one of {rule['enum']}"
        if rule.get("type") == "boolean":
            assert value in ("true", "false"), f"{where}: {key}={value!r}"
        if rule.get("type") == "integer" and "maximum" in rule:
            assert int(value) <= int(rule["maximum"]), f"{where}: {key}={value} is over {rule['maximum']}"
    for key, count in counts.items():
        # A name written twice in one function is either a repeatable parameter (labelIds,
        # metadataHeaders) or two branches of the same request; only the first may repeat on the wire.
        if count > 1 and not described[key].get("repeated"):
            literal = [value for k, value in params if k == key]
            assert len(set(literal)) > 1 or None in literal, f"{where}: {key!r} is sent more than once"


def _stated_limit(api: str, method: str) -> int:
    """Google states these page-size limits in the parameter's description, not as a field."""
    text = API[api]["methods"][method]["parameters"]["maxResults"]["description"]
    found = re.search(r"(?:maximum allowed value for this field is|can never be larger than) (\d+)", text)
    assert found, text
    return int(found.group(1))


def test_page_sizes_stay_within_googles_limits():
    sizes = {(api, _method(api, prefix, path)[0]): value
             for _, api, prefix, _, _, path, params in CASES for key, value in params
             if key == "maxResults" and value is not None and value.isdigit()}
    assert sizes[("calendar", "calendar.calendarList.list")] == "250"
    assert sizes[("calendar", "calendar.events.list")] == "250"
    for (api, method), value in sizes.items():
        assert int(value) <= _stated_limit(api, method), (method, value)
    # The Inbox listing computes its page size; its ceiling is written in the code.
    source = (ROOT / "service/gmail_source.py").read_text()
    assert '("maxResults", str(min(500, limit - len(ids))))' in source
    assert _stated_limit("gmail", "gmail.users.messages.list") >= 500
    assert "startTime" in API["calendar"]["methods"]["calendar.events.list"]["parameters"]["orderBy"]["enum"]


def test_spam_is_listed_the_documented_way():
    listing = API["gmail"]["methods"]["gmail.users.messages.list"]["parameters"]
    assert listing["labelIds"].get("repeated") is True and listing["includeSpamTrash"]["type"] == "boolean"
    assert "`SPAM`" in listing["includeSpamTrash"]["description"]
    source = (ROOT / "service/gmail_source.py").read_text()
    assert 'label="SPAM", spam=True' in source
    assert 'params.append(("includeSpamTrash", "true"))' in source
