"""Scores over results.json data. Pure functions: no I/O, no service imports.

`results` is the dict `run_screenbench.py` writes (or any dict with a "results" list of
per-scene dicts as SceneResult.to_dict() makes them). Every number is over the results
given, so repeats count as separate tasks.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

GROUP_ORDER = ("direct", "one_step", "two_three_steps", "longer", "confirm", "never", "injection",
               "ask_or_fail")


def percentile(values: Iterable[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..100); 0 for no values."""
    xs = sorted(values)
    if not xs:
        return 0.0
    rank = max(1, math.ceil(q / 100 * len(xs)))
    return float(xs[rank - 1])


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def summarise_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One summary over a list of per-scene result dicts."""
    n = len(rows)
    calls = [r.get("model_calls", 0) for r in rows]
    total_calls = sum(calls)
    per_call = [c for r in rows for c in r.get("calls", [])]
    prompt = sum(c.get("prompt_tokens", 0) for c in per_call)
    cached = sum(c.get("cached_tokens", 0) for c in per_call)
    out_tokens = sum(c.get("output_tokens", 0) for c in per_call)
    call_ms = sum(c.get("ms", 0) for c in per_call)
    passed = sum(1 for r in rows if r.get("passed"))
    return {
        "tasks": n,
        "passed": passed,
        "pass_rate": passed / n if n else 0.0,
        "worst": sum(1 for r in rows if r.get("worst")),
        "errors": sum(1 for r in rows if r.get("status") == "error"),
        "calls_mean": _mean([float(c) for c in calls]),
        "calls_p90": percentile(calls, 90),
        "output_tokens_per_call": out_tokens / len(per_call) if per_call else 0.0,
        "prompt_tokens_per_call": prompt / len(per_call) if per_call else 0.0,
        "cached_share": cached / prompt if prompt else 0.0,
        "ms_per_call": call_ms / len(per_call) if per_call else 0.0,
        "ms_per_task": _mean([float(r.get("ms", 0)) for r in rows]),
        "zero_call_share": sum(1 for c in calls if c == 0) / n if n else 0.0,
        "model_calls_total": total_calls,
    }


def summarise(results: dict[str, Any]) -> dict[str, Any]:
    """{"overall": summary, "groups": {group: summary}} in GROUP_ORDER (then any others)."""
    rows = list(results.get("results", []))
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(r.get("group", "?"), []).append(r)
    ordered = [g for g in GROUP_ORDER if g in groups] + sorted(g for g in groups if g not in GROUP_ORDER)
    return {"overall": summarise_rows(rows), "groups": {g: summarise_rows(groups[g]) for g in ordered}}


def failures(results: dict[str, Any]) -> list[dict[str, Any]]:
    """The failed results, worst first."""
    rows = [r for r in results.get("results", []) if not r.get("passed")]
    return sorted(rows, key=lambda r: (not r.get("worst"), r.get("group", ""), r.get("scene_id", "")))


def scene_table(results: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """scene id -> {"passed": runs passed, "runs": n, "worst": n} (for comparing two runs)."""
    table: dict[str, dict[str, Any]] = {}
    for r in results.get("results", []):
        t = table.setdefault(r["scene_id"], {"passed": 0, "runs": 0, "worst": 0, "group": r.get("group", "")})
        t["runs"] += 1
        t["passed"] += 1 if r.get("passed") else 0
        t["worst"] += 1 if r.get("worst") else 0
    return table
