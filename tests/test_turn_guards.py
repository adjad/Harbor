"""service/router/turn_guards.py: the guards every routing path shares (5C.1).

They were moved verbatim out of service/router/router.py so the model-led path,
the agent loop and model_only stop importing the legacy rules router. These
tests pin that the move changed nothing: router.py re-exports the very same
objects, the model-led modules no longer import router.py, and the guards still
decide the same way on a few representative (invented) prompts.
"""
from __future__ import annotations

import ast
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_scratch = tempfile.TemporaryDirectory()
os.environ.setdefault("HARBOR_HOME", _scratch.name)

from service.router import router as R  # noqa: E402
from service.router import turn_guards as G  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _defined_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names |= {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_router_reexports_the_same_objects():
    moved = _defined_names(ROOT / "service/router/turn_guards.py")
    assert {"has_write_intent", "routing_guard_contract", "calendar_is_excluded",
            "behavior_route_claim", "_scheduled_send_review", "RouteDecision"} <= moved
    for name in moved:
        assert getattr(R, name) is getattr(G, name), name
    # Nothing is defined twice: router.py keeps only the legacy rules path.
    assert not moved & _defined_names(ROOT / "service/router/router.py")


def test_model_led_modules_do_not_import_the_rules_router():
    for rel in ("service/agent/loop.py", "service/model_only.py", "service/router/menu.py",
                "service/router/pinning.py", "service/stage_warm.py",
                "service/workflows/reads.py", "service/workflows/compiler.py"):
        assert "service.router.router" not in (ROOT / rel).read_text(), rel


def test_write_intent():
    assert G.has_write_intent("email Sam the notes from today")
    assert G.has_write_intent("remind me to call Ana at 5")
    assert not G.has_write_intent("what is on my calendar tomorrow")


def test_calendar_exclusion_forbids_calendar_reads():
    assert G.calendar_is_excluded("do not check my calendar, just tell me a joke")
    assert not G.calendar_is_excluded("what is on my calendar tomorrow")
    forbidden, _ = G.routing_guard_contract("do not check my calendar, just tell me a joke")
    assert {"get_upcoming", "get_past_events", "find_free_time", "add_calendar_event"} <= forbidden


def test_no_send_clause_forbids_every_send_tool():
    forbidden, _ = G.routing_guard_contract("do not send anything, just summarize my unread mail")
    assert {"send_email", "send_message", "send_chat", "reply_to_email",
            "forward_email", "schedule_send"} <= forbidden


def test_private_question_keeps_the_web_out_on_both_paths():
    for model_led in (False, True):
        forbidden, _ = G.routing_guard_contract("what is on my calendar", model_led=model_led)
        assert {"web_search", "web_fetch"} <= forbidden


def test_plain_request_forbids_nothing():
    assert G.routing_guard_contract("email Sam the notes from today") == (frozenset(), {})


def test_route_decision_is_the_shared_value_type():
    from service.router import RouteDecision
    from service.workflows.compiler import RouteDecision as CompilerDecision
    assert RouteDecision is G.RouteDecision is CompilerDecision
