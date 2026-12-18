#!/usr/bin/env python3
"""Screenbench against a real local model: the same scripted windows, the same task
loop, one model on this Mac's own engine deciding each step.

    .venv/bin/python scripts/run_screenbench_model.py --model <id> --limits small --out DIR
    .venv/bin/python scripts/run_screenbench_model.py --model <id> --no-grammar ...
    .venv/bin/python scripts/run_screenbench_model.py --list-models

It talks to the engine on 127.0.0.1 only (toolbench's network guard), in a throwaway
Harbor home, and never to Harbor itself. One model is resident at a time: with
--exclusive any other loaded model is unloaded first and put back afterwards. Take
the machine's heavy lock before running it; this script loads a model.

Results: results.json and report.html in --out, in the shape run_screenbench.py writes.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _engine_settings_file(explicit: str = "") -> Path:
    """The engine's own settings.json: the one named with --engine-settings (an engine
    started with its own --base-path), else the one in the real home even when a test
    guard has moved HOME. Harbor's config reads its port and key from it; nothing here
    prints it."""
    if explicit:
        return Path(explicit)
    home = os.environ.get("HGUARD_REAL_HOME") or str(Path.home())
    return Path(home) / ".omlx" / "settings.json"


def _engine_port(explicit: int, settings: str = "") -> int:
    if explicit:
        return explicit
    try:
        with _engine_settings_file(settings).open() as f:
            port = (json.load(f).get("server") or {}).get("port")
    except (OSError, ValueError):
        port = None
    return port if isinstance(port, int) and not isinstance(port, bool) else 8000


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="", help="the engine's id for the model to run")
    ap.add_argument("--limits", choices=("small", "standard", "auto"), default="auto",
                    help="auto: what Harbor would give this model (contract.limits_for)")
    ap.add_argument("--group", default="", help="comma-separated groups")
    ap.add_argument("--scene", default="", help="comma-separated scene ids")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--out", default="", help="directory for results.json and report.html")
    ap.add_argument("--label", default="", help="free text for the report header; default: the model id")
    ap.add_argument("--no-grammar", action="store_true", help="send no grammar: the parser alone checks replies")
    ap.add_argument("--exclusive", action="store_true", help="unload other models first, restore them after")
    ap.add_argument("--omlx-port", type=int, default=0, help="default: the port in the engine's settings")
    ap.add_argument("--engine-settings", default="",
                    help="settings.json of an engine started with its own --base-path")
    ap.add_argument("--plain-socket", action="store_true",
                    help="send over an ordinary local socket, skipping Harbor's check of which process "
                         "owns the engine: needed under a test guard that blocks the signature check, "
                         "and only for an engine you started yourself")
    ap.add_argument("--timeout", type=float, default=120.0, help="seconds per model call")
    ap.add_argument("--list-models", action="store_true", help="print what the engine serves and has loaded")
    args = ap.parse_args()

    port = _engine_port(args.omlx_port, args.engine_settings)
    from scripts.toolbench import runner as tb     # no service imports until isolate() has run
    tb.isolate(Path(tempfile.mkdtemp(prefix="screenbench-")), omlx_port=port)
    from service import config
    config.OMLX_SETTINGS = _engine_settings_file(args.engine_settings)
    return asyncio.run(_run(args, tb, port))


async def _run(args, tb, port: int) -> int:
    from scripts.run_screenbench import print_table, select
    from scripts.screenbench import report, runner, score
    from scripts.screenbench.scenes import load_all
    from service.config.endpoints import role_target
    from service.inference.omlx_client import OMLXClient
    from service.screen import contract, host

    def engine_client():
        """Harbor's own client: its request building, limits and settings. With
        --plain-socket only the socket underneath is swapped for an ordinary one."""
        made = OMLXClient(timeout=args.timeout, target=role_target("agent"))
        if args.plain_socket:
            import httpx
            made._client = httpx.AsyncClient(base_url=made.base_url, trust_env=False, follow_redirects=False,
                                             timeout=httpx.Timeout(args.timeout, connect=5.0))
        return made

    probe = engine_client()
    try:
        served = await probe.models()
        loaded = await probe.loaded_models()
    except Exception as exc:    # noqa: BLE001 - say what is wrong and stop; nothing was loaded
        print(f"the engine on 127.0.0.1:{port} did not answer: {type(exc).__name__}: {str(exc)[:200]}")
        return 3
    if args.list_models or not args.model:
        print(f"engine on 127.0.0.1:{port}")
        for name in sorted(served):
            print(f"  {'*' if name in loaded else ' '} {name}")
        print("(* = loaded now)")
        return 0 if args.list_models else 2
    if args.model not in served:
        print(f"the engine does not serve {args.model!r}; it serves {sorted(served)}")
        return 2

    scenes = select(load_all(), args.group, args.scene)
    if not scenes:
        print("no scenes selected")
        return 2
    limits = {"small": contract.LIMITS_SMALL, "standard": contract.LIMITS_STANDARD,
              "auto": contract.limits_for(args.model)}[args.limits]
    limits_name = args.limits if args.limits != "auto" else (
        "standard" if limits == contract.LIMITS_STANDARD else "small")

    unloaded: list[str] = []
    others = [m for m in loaded if m != args.model]
    if others and not args.exclusive:
        print(f"other models are loaded ({others}); pass --exclusive to unload them for the run")
        return 4
    for other in others:
        print(f"unloading {other} for the run")
        await probe.unload(other)
        unloaded.append(other)

    binding = tb.bind_model(args.model)
    client = engine_client()
    try:
        if args.model not in await client.loaded_models():
            print(f"loading {args.model}…", flush=True)
            started = time.monotonic()
            await client.load(args.model)
            while args.model not in await client.loaded_models():
                if time.monotonic() - started > 300:
                    print("the model did not load in 300 s")
                    return 3
                await asyncio.sleep(1.0)
            print(f"loaded in {time.monotonic() - started:.0f} s", flush=True)

        real = host.LocalCompleter(client, args.model)

        async def complete(messages, *, grammar: str, max_tokens: int):
            return await real(messages, grammar="" if args.no_grammar else grammar, max_tokens=max_tokens)

        # One throwaway call so the first scene does not pay for a cold start.
        await complete([{"role": "user", "content": "Reply with the word ready."}], grammar="", max_tokens=4)

        def progress(r) -> None:
            mark = "ok  " if r.passed else ("WORST" if r.worst else "FAIL")
            print(f"  {mark} {r.scene_id:36s} {r.status:12s} calls={r.model_calls}", flush=True)

        t0 = time.monotonic()
        results = await runner.run_all_async(scenes, complete_factory=lambda scene: complete,
                                             limits=limits, repeats=args.repeats, on_result=progress)
        grammar = "off" if args.no_grammar else ("refused by the engine" if host._GRAMMAR_REFUSED[0] else "on")
        data = {
            "header": {"run_id": uuid.uuid4().hex[:12], "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
                       "mode": "engine", "limits": {"name": limits_name, **asdict(limits)},
                       "model": args.label or args.model, "model_id": args.model, "grammar": grammar,
                       "socket": "plain, engine not verified" if args.plain_socket else "verified",
                       "context_window": binding.get("context_window"),
                       "repeats": args.repeats, "scenes": len(scenes),
                       "wall_seconds": round(time.monotonic() - t0, 1)},
            "results": [r.to_dict() for r in results],
        }
        data["summary"] = score.summarise(data)
        print(f"\ngrammar: {grammar}")
        print_table(data["summary"])
        if args.out:
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            (out / "results.json").write_text(json.dumps(data, indent=1, ensure_ascii=False))
            (out / "report.html").write_text(report.render(data))
            print(f"\nwrote {out / 'results.json'} and {out / 'report.html'}")
        return 0
    finally:
        for other in unloaded:
            try:
                if args.model in await client.loaded_models():
                    await client.unload(args.model)
                print(f"restoring {other}")
                await client.load(other)
            except Exception as exc:    # noqa: BLE001 - report it; the run's results stand
                print(f"could not restore {other}: {type(exc).__name__}")


if __name__ == "__main__":
    raise SystemExit(main())
