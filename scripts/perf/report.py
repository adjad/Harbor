#!/usr/bin/env python3
"""Print a Markdown before/after table from two scripts/perf/measure.py results.

    python scripts/perf/report.py before.json after.json
"""
from __future__ import annotations

import json
import sys


def _get(d: dict, path: str):
    for part in path.split("/"):
        if not isinstance(d, dict) or part not in d:
            return None
        d = d[part]
    return d


def _fmt(v) -> str:
    if v is None:
        return "–"
    return f"{v:,.1f}" if isinstance(v, float) else str(v)


def _change(a, b) -> str:
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or not a:
        return ""
    pct = (b - a) / a * 100
    return f"{pct:+.0f}%"


def rows(before: dict, after: dict):
    yield "Service import (`import service.main`), ms", "import/wall_ms"
    yield "Cold start to ready probe (/mode), ms", "cold_start_mode_ms"
    yield "Cold start to /health, ms", "cold_start_health_ms"
    for label in (after.get("first_call_ms") or before.get("first_call_ms") or {}):
        yield f"First call in a fresh process: {label}, ms", f"first_call_ms/{label}"
    for label in (after.get("warm_ms") or before.get("warm_ms") or {}):
        yield f"Warm: {label}, ms", f"warm_ms/{label}"
    yield "Day-refresh burst (8 parallel reads), ms", "burst_ms"
    yield "/mode while slow reads run (event-loop stall), ms", "mode_probe_under_burst_ms"
    yield "/mode while Needs-you + Day reads run (GIL stall), ms", "mode_probe_under_heavy_reads_ms"
    yield "4× Needs-you + 4× Day plan at once, per read, ms", "heavy_reads_concurrent_ms"
    yield "Ask: POST /agent to first event, ms", "ttft/first_event_ms"
    yield "Ask: POST /agent to first text, ms", "ttft/first_text_ms"


def main() -> None:
    before, after = (json.load(open(p)) for p in sys.argv[1:3])
    print("| Measure | Before median | Before p95 | After median | After p95 | Change (median) |")
    print("|---|---:|---:|---:|---:|---:|")
    for label, path in rows(before, after):
        b, a = _get(before, path) or {}, _get(after, path) or {}
        print(f"| {label} | {_fmt(b.get('median'))} | {_fmt(b.get('p95'))} | "
              f"{_fmt(a.get('median'))} | {_fmt(a.get('p95'))} | {_change(b.get('median'), a.get('median'))} |")
    for key, title in (("idle", "Idle service"), ("idle_with_app_polls", "Idle service + app's idle polls")):
        b, a = before.get(key) or {}, after.get(key) or {}
        print(f"| {title}: CPU % | {_fmt(b.get('cpu_pct'))} | | {_fmt(a.get('cpu_pct'))} | | |")
        print(f"| {title}: memory (RSS MB) | {_fmt(b.get('rss_mb'))} | | {_fmt(a.get('rss_mb'))} | | |")
    print()
    for name, d in (("Before", before), ("After", after)):
        print(f"{name}: commit {d.get('commit')}, {d.get('when')}, load average "
              f"{[round(x, 1) for x in d.get('load_avg_start') or []]} → "
              f"{[round(x, 1) for x in d.get('load_avg_end') or []]}")


if __name__ == "__main__":
    main()
