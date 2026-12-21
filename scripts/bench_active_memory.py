#!/usr/bin/env python3
"""Repeatable non-model active memory benchmark for Harbor's Python backend.

Always runs against an isolated temporary HARBOR_HOME with
HARBOR_KEYCHAIN_LEGACY=off — never touches ~/.moe, macOS Keychain, or a
running Harbor.app instance.

Measures real macOS `phys_footprint` and `RSS` (via libproc `proc_pid_rusage`)
across:
  1. Cold import (`import service.main`)
  2. Active simulated workload (Smart Search 40 docs x 80 chunks x 1024-dim
     vectors + BM25 + 30k Notes stemmer lookups + 600 SQLite turns + reranker
     + temporal facts extraction)
  3. Light idle trim (`memory_trim.trim(aggressive=False)`)
  4. Deep idle trim (`memory_trim.trim(aggressive=True)`)
  5. Optional isolated `uvicorn service.main:app --no-proxy-headers` cold boot (`--with-uvicorn`)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _mb(n: int | None) -> float | None:
    return round(n / 1048576.0, 2) if isinstance(n, int) else None


def _run_inproc_bench() -> dict:
    t0 = time.perf_counter()
    import service.main as main
    import_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    from service import memory_trim
    from service.config.endpoints import Endpoint, Target
    from service.search import embedder, engine
    from service.tools import notes_tools

    def snap() -> dict:
        m = memory_trim.read_process_memory_bytes()
        return {
            "footprint_mb": _mb(m["phys_footprint_bytes"]),
            "rss_mb": _mb(m["rss_bytes"]),
            "modules": len(sys.modules),
        }

    after_import = snap()
    lazy_loaded = {
        "pypdf": "pypdf" in sys.modules,
        "PIL": "PIL" in sys.modules,
        "research_web": "service.research.web" in sys.modules,
        "research_orchestrator": "service.research.orchestrator" in sys.modules,
    }

    dummy_target = Target(
        role="embedding",
        endpoint=Endpoint(
            name="local",
            base_url="http://127.0.0.1:8000",
            credential_ref="local_omlx",
            managed=True,
        ),
        model="embed-bench",
        dimensions=1024,
    )

    async def simulate_work() -> None:
        rng = random.Random(42)
        base_vec = [rng.random() for _ in range(1024)]

        async def fake_embed(texts, *, timeout, target=None):
            return [list(base_vec) for _ in texts]

        orig_embed = embedder._embed
        embedder._embed = fake_embed
        try:
            for i in range(40):
                text = (
                    f"Document {i} paragraph about quarterly planning, architecture review, "
                    "and project milestones. " * 12 + "\n\n"
                ) * 80
                key, chunks, _bm25 = engine.extract_and_index(text)
                await embedder.index_document(key, chunks[:80], target=dummy_target)
        finally:
            embedder._embed = orig_embed

        for i in range(30_000):
            notes_tools.stem_keys(f"worditem{i}ing")

        sids = [main.store.create_session() for _ in range(20)]
        for i in range(300):
            sid = sids[i % 20]
            main.store.add_turn(sid, "user", f"Question {i}: " + ("context details " * 40))
            main.store.add_turn(sid, "assistant", f"Answer {i}: " + ("response details " * 40))
        _ = main.store.list_sessions()
        for sid in sids:
            _ = main.store.turns_from(sid, 0)

        from service.router import reranker
        reranker._lexical_index()

        from datetime import datetime, timezone as dt_timezone
        from service import temporal_facts
        temporal_facts.extract_temporal_facts(
            "Submit report by Friday at 5pm PST",
            captured_at=datetime(2026, 12, 20, 12, 0, tzinfo=dt_timezone.utc),
            timezone="America/Los_Angeles",
            evidence=None,
        )

    asyncio.run(simulate_work())
    after_workload = snap()

    light_report = memory_trim.trim(aggressive=False)
    after_light_trim = snap()

    deep_report = memory_trim.trim(aggressive=True)
    after_deep_trim = snap()

    return {
        "import_ms": import_ms,
        "lazy_modules_loaded_at_import": lazy_loaded,
        "after_import": after_import,
        "after_workload": after_workload,
        "after_light_trim": after_light_trim,
        "after_deep_trim": after_deep_trim,
        "light_trim_caches": light_report["caches_trimmed"],
        "deep_trim_caches": deep_report["caches_trimmed"],
        "sqlite_shrunk": deep_report["sqlite_shrunk"],
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _measure_uvicorn_boot(python_exe: str, harbor_home: str) -> dict:
    port = _free_port()
    env = os.environ.copy()
    env["HARBOR_HOME"] = harbor_home
    env["HARBOR_KEYCHAIN_LEGACY"] = "off"
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.Popen(
        [python_exe, "-m", "uvicorn", "service.main:app", "--no-proxy-headers",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        import urllib.request
        deadline = time.monotonic() + 20.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1.0) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.2)
        if not ready:
            return {"error": "uvicorn did not become ready"}
        time.sleep(1.5)
        diag: dict = {}
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/diagnostics/memory", timeout=2.0) as resp:
                diag = json.loads(resp.read().decode("utf-8"))
        except Exception:
            pass
        rss_kb = None
        try:
            out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(proc.pid)]).decode().strip()
            rss_kb = int(out)
        except Exception:
            pass
        return {
            "pid": proc.pid,
            "footprint_mb": _mb(diag.get("phys_footprint_bytes")),
            "rss_mb": _mb(diag.get("rss_bytes")) or (round(rss_kb / 1024.0, 2) if rss_kb else None),
            "loaded_modules": diag.get("loaded_modules"),
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark Harbor backend non-model memory.")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    parser.add_argument("--with-uvicorn", action="store_true", help="Also measure isolated uvicorn boot")
    parser.add_argument("--_inproc", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args._inproc:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        print(json.dumps(_run_inproc_bench()))
        return 0

    tmp_home = tempfile.mkdtemp(prefix="harbor_mem_bench_")
    try:
        env = os.environ.copy()
        env["HARBOR_HOME"] = tmp_home
        env["HARBOR_KEYCHAIN_LEGACY"] = "off"
        env["PYTHONPATH"] = str(ROOT)
        out = subprocess.check_output(
            [sys.executable, str(Path(__file__).resolve()), "--_inproc"],
            cwd=str(ROOT),
            env=env,
        ).decode("utf-8")
        result = json.loads(out)
        if args.with_uvicorn:
            uv_home = tempfile.mkdtemp(prefix="harbor_uv_bench_")
            try:
                result["uvicorn_boot"] = _measure_uvicorn_boot(sys.executable, uv_home)
            finally:
                shutil.rmtree(uv_home, ignore_errors=True)
    finally:
        shutil.rmtree(tmp_home, ignore_errors=True)

    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    imp = result["after_import"]
    wrk = result["after_workload"]
    lgt = result["after_light_trim"]
    dep = result["after_deep_trim"]
    print(f"Cold import:      fp={imp['footprint_mb']:6.2f} MB  rss={imp['rss_mb']:6.2f} MB  "
          f"modules={imp['modules']}  ({result['import_ms']:.0f} ms)")
    print(f"  lazy flags:     {result['lazy_modules_loaded_at_import']}")
    print(f"After workload:   fp={wrk['footprint_mb']:6.2f} MB  rss={wrk['rss_mb']:6.2f} MB")
    print(f"After light trim: fp={lgt['footprint_mb']:6.2f} MB  rss={lgt['rss_mb']:6.2f} MB  "
          f"trimmed={result['light_trim_caches']}")
    print(f"After deep trim:  fp={dep['footprint_mb']:6.2f} MB  rss={dep['rss_mb']:6.2f} MB  "
          f"trimmed={result['deep_trim_caches']} sqlite_shrunk={result['sqlite_shrunk']}")
    if wrk["footprint_mb"] is not None and dep["footprint_mb"] is not None:
        saved = round(wrk["footprint_mb"] - dep["footprint_mb"], 2)
        print(f"Idle trim saved:  {saved:.2f} MB footprint")
    if "uvicorn_boot" in result:
        uv = result["uvicorn_boot"]
        print(f"Uvicorn boot:     fp={uv.get('footprint_mb')} MB  rss={uv.get('rss_mb')} MB  "
              f"modules={uv.get('loaded_modules')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
