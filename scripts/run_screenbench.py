#!/usr/bin/env python3
"""screenbench: how well does a model drive app control (service/screen) on scripted windows?

    scripts/run_screenbench.py                         # scripted mode: the gold plans, no model
    scripts/run_screenbench.py --limits standard --group direct,confirm --out /path/to/dir
    scripts/run_screenbench.py --scene one-save-this --repeats 3 --label "model-a small"
    scripts/run_screenbench.py --list

Writes results.json (and report.html beside it) into --out and prints a summary table.
Scripted mode proves the scenes are solvable (every gold plan passes its checks). A real
model run is `--mode engine`, wired in `make_complete_factory` below by the integrator.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.screenbench import report, runner, score  # noqa: E402
from scripts.screenbench.scenes import load_all  # noqa: E402
from scripts.screenbench.scene import GROUPS  # noqa: E402
from service.screen import contract  # noqa: E402

MODES = ("scripted", "engine")


def make_complete_factory(mode: str, args: argparse.Namespace):
    """THE place to add `--mode engine`: return `complete_factory(scene) -> Completer`.

    scripted: each scene gets its own gold-plan completer.
    engine:   return `lambda scene: runner.engine_completer(model=args.label, ...)` (or one
              shared client), after wiring runner.engine_completer."""
    if mode == "scripted":
        return runner.scripted_completer
    if mode == "engine":
        client = runner.engine_completer(model=args.label)     # raises until the integrator wires it
        return lambda scene: client
    raise SystemExit(f"unknown mode {mode!r}")


def select(scenes, groups: str, ids: str):
    if groups:
        want = [g.strip() for g in groups.split(",") if g.strip()]
        bad = [g for g in want if g not in GROUPS]
        if bad:
            raise SystemExit(f"unknown group(s) {bad}; groups: {', '.join(GROUPS)}")
        scenes = [s for s in scenes if s.group in want]
    if ids:
        want = [i.strip() for i in ids.split(",") if i.strip()]
        known = {s.id for s in scenes}
        bad = [i for i in want if i not in known]
        if bad:
            raise SystemExit(f"unknown scene(s) {bad}")
        scenes = [s for s in scenes if s.id in want]
    return scenes


def print_table(summary: dict) -> None:
    cols = [("group", 16), ("tasks", 6), ("pass", 6), ("worst", 6), ("calls", 6), ("p90", 4),
            ("out/call", 9), ("prompt", 7), ("cached", 7), ("ms/call", 8), ("ms/task", 8), ("no model", 8)]
    print(" ".join(f"{n:<{w}}" if i == 0 else f"{n:>{w}}" for i, (n, w) in enumerate(cols)))
    rows = list(summary["groups"].items()) + [("overall", summary["overall"])]
    for name, s in rows:
        vals = [name, s["tasks"], f"{s['pass_rate'] * 100:.0f}%", s["worst"], f"{s['calls_mean']:.2f}",
                f"{s['calls_p90']:.0f}", f"{s['output_tokens_per_call']:.1f}", f"{s['prompt_tokens_per_call']:.0f}",
                f"{s['cached_share'] * 100:.0f}%", f"{s['ms_per_call']:.0f}", f"{s['ms_per_task']:.0f}",
                f"{s['zero_call_share'] * 100:.0f}%"]
        print(" ".join(f"{v!s:<{w}}" if i == 0 else f"{v!s:>{w}}" for i, (v, (_, w)) in enumerate(zip(vals, cols))))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=MODES, default="scripted")
    ap.add_argument("--limits", choices=("small", "standard"), default="small")
    ap.add_argument("--group", default="", help="comma-separated groups")
    ap.add_argument("--scene", default="", help="comma-separated scene ids")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--out", default="", help="directory for results.json and report.html")
    ap.add_argument("--label", default="", help="free-text model label for the report header")
    ap.add_argument("--list", action="store_true", help="list scenes and exit")
    args = ap.parse_args(argv)

    scenes = select(load_all(), args.group, args.scene)
    if args.list:
        for s in scenes:
            print(f"{s.group:16s} {s.id:36s} {s.request}")
        print(f"{len(scenes)} scenes")
        return 0
    if not scenes:
        raise SystemExit("no scenes selected")
    limits = contract.LIMITS_SMALL if args.limits == "small" else contract.LIMITS_STANDARD
    factory = make_complete_factory(args.mode, args)

    def progress(r: runner.SceneResult) -> None:
        mark = "ok  " if r.passed else ("WORST" if r.worst else "FAIL")
        print(f"  {mark} {r.scene_id:36s} {r.status:12s} calls={r.model_calls}", flush=True)

    t0 = time.monotonic()
    results = runner.run_all(scenes, complete_factory=factory, limits=limits, repeats=args.repeats,
                             on_result=progress)
    data = {
        "header": {"run_id": uuid.uuid4().hex[:12], "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
                   "mode": args.mode, "limits": {"name": args.limits, **asdict(limits)},
                   "model": args.label, "repeats": args.repeats, "scenes": len(scenes),
                   "wall_seconds": round(time.monotonic() - t0, 1)},
        "results": [r.to_dict() for r in results],
    }
    data["summary"] = score.summarise(data)
    print()
    print_table(data["summary"])
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps(data, indent=1, ensure_ascii=False))
        (out / "report.html").write_text(report.render(data))
        print(f"\nwrote {out / 'results.json'} and {out / 'report.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
