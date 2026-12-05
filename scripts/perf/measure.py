#!/usr/bin/env python3
"""Measure Harbor's service speed (not the model's) in an isolated, invented setup.

Starts the perf stub engine and the service through scripts/perf/isolated_service.py
in a throwaway home, fills it with the sandbox's invented persona (tests/fixtures,
sandbox/world.py) through the same sync endpoints the app posts to, then measures:

- import:      `import service.main` wall time and `-X importtime` top modules
- cold start:  process spawn -> first 200 from /mode (the app's ready probe) and /health
- first call:  each notch route's first answer in a fresh process (lazy imports, caches)
- warm routes: median and p95 of each notch route
- ttft:        POST /agent -> first SSE event and first text, with an instant stub model
- idle:        service CPU and memory while idle, and while the app's idle polls run

Nothing here reads the person's ~/.moe, Keychain or apps, and no model is loaded.

    python scripts/perf/measure.py --out /tmp/perf.json [--quick]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
PORT = 8775
ENGINE_PORT = 8779
BASE = f"http://127.0.0.1:{PORT}"

# The routes the notch reads (app/Sources/HarborApp: TodayView, NotchBriefView,
# NotchDayView, OverlayView, MemoryView, BackendManager, the source readers).
def notch_routes() -> tuple:
    day = time.strftime("%Y-%m-%d")
    tz = "America/Los_Angeles"
    q = f"day={day}&timezone={tz}"
    return (
        ("ready probe", "/mode"),
        ("Day plan", f"/assistant/today?{q}"),
        ("Day week", f"/assistant/today/week?start={day}&timezone={tz}"),
        ("Brief upcoming", "/assistant/upcoming?days=7"),
        ("Brief latest", "/assistant/daily_summary/latest"),
        ("Brief schedule", "/assistant/summary_schedule"),
        ("Check-in", f"/assistant/checkin?{q}"),
        ("Needs you (attention)", "/assistant/attention"),
        ("Stale reminders", "/assistant/stale_reminders"),
        ("Hours", "/assistant/hours"),
        ("Ask suggestions", "/assistant/ask/suggestions"),
        ("Memory status", "/memory/status"),
        ("Sync status", "/assistant/sync/status"),
        ("Browser privacy ping", "/assistant/sync/browser_history"),
        ("Messages privacy ping", "/assistant/sync/messages"),
        ("Activity lease", "/behavior/activity/lease?client=perf"),
    )


# What the app asks for while it sits idle with the notch closed (seconds between calls).
def idle_polls() -> tuple:
    day = time.strftime("%Y-%m-%d")
    return (
        ("/mode", 5.0),
        ("/assistant/sync/browser_history", 5.0),
        ("/assistant/sync/messages", 5.0),
        ("/behavior/activity/lease?client=perf", 15.0),
        (f"/assistant/today?day={day}&timezone=America/Los_Angeles", 30.0),
    )


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def summary(values: list[float]) -> dict:
    return {"n": len(values), "median": round(statistics.median(values), 2) if values else None,
            "p95": round(pct(values, 0.95), 2) if values else None,
            "min": round(min(values), 2) if values else None}


class Stack:
    """The stub engine plus one service process, in one throwaway home."""

    def __init__(self, home: Path, python: str, env: dict[str, str]):
        self.home, self.python, self.env = home, python, env
        self.engine: subprocess.Popen | None = None
        self.service: subprocess.Popen | None = None

    def start_engine(self) -> None:
        _require_port_free(ENGINE_PORT)
        self.engine = subprocess.Popen([self.python, str(ROOT / "scripts/perf/stub_engine.py"),
                                        "--port", str(ENGINE_PORT)], env=self.env)
        _wait_for(f"http://127.0.0.1:{ENGINE_PORT}/health", 10)

    def start_service(self) -> float:
        _require_port_free(PORT)
        started = time.perf_counter()
        self.service = subprocess.Popen(
            [self.python, str(ROOT / "scripts/perf/isolated_service.py"), "--home", str(self.home),
             "--port", str(PORT), "--engine-port", str(ENGINE_PORT)],
            env=self.env, stdout=subprocess.DEVNULL, stderr=open(self.home / "service.log", "ab"))
        return started

    def stop_service(self) -> None:
        if self.service and self.service.poll() is None:
            self.service.send_signal(signal.SIGTERM)
            try:
                self.service.wait(10)
            except subprocess.TimeoutExpired:
                self.service.kill()
                self.service.wait()
        self.service = None
        _wait_port_free()

    def stop(self) -> None:
        self.stop_service()
        if self.engine and self.engine.poll() is None:
            self.engine.terminate()
            self.engine.wait(5)


def _wait_for(url: str, seconds: float, status: int = 200) -> float:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        try:
            if httpx.get(url, timeout=1.0).status_code == status:
                return time.perf_counter()
        except httpx.HTTPError:
            pass
        time.sleep(0.01)
    raise RuntimeError(f"{url} not ready in {seconds} s")


def _require_port_free(port: int) -> None:
    """Refuse to start when something already listens on `port` (a stale run, another
    test service): its answers would be measured and seeded as if they were ours."""
    with socket.socket() as probe:
        probe.settimeout(0.5)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(f"port {port} is already in use; stop whatever listens there first")


def _wait_port_free() -> None:
    for _ in range(200):
        try:
            httpx.get(f"{BASE}/mode", timeout=0.2)
        except httpx.HTTPError:
            return
        time.sleep(0.05)


def _proc_sample(pid: int) -> tuple[float, float]:
    """(cpu seconds, rss MB) of one process, from ps."""
    out = subprocess.run(["ps", "-o", "time=,rss=", "-p", str(pid)], capture_output=True, text=True).stdout.split()
    if len(out) < 2:
        return float("nan"), float("nan")
    parts = [float(p) for p in re.split("[:]", out[0])]
    cpu = parts[-1] + (parts[-2] * 60 if len(parts) > 1 else 0) + (parts[-3] * 3600 if len(parts) > 2 else 0)
    return cpu, int(out[1]) / 1024


def measure_import(python: str, env: dict[str, str], runs: int) -> dict:
    walls, tops = [], {}
    for i in range(runs):
        proc = subprocess.run([python, "-X", "importtime", "-c",
                               "import time;t=time.perf_counter();import service.main;"
                               "print(round((time.perf_counter()-t)*1000,1))"],
                              cwd=ROOT, env=env, capture_output=True, text=True)
        if proc.returncode:
            raise RuntimeError(proc.stderr[-2000:])
        walls.append(float(proc.stdout.strip().splitlines()[-1]))
        if i == runs - 1:
            for line in proc.stderr.splitlines():
                m = re.match(r"import time:\s+(\d+) \|\s+(\d+) \|(\s*)(\S+)", line)
                if m:
                    tops[m[4]] = max(tops.get(m[4], 0), int(m[2]) // 1000)
    top = sorted(((k, v) for k, v in tops.items() if not k.startswith("service.main")),
                 key=lambda kv: -kv[1])[:15]
    return {"wall_ms": summary(walls), "top_cumulative_ms": top}


# Invented volume on top of the sandbox persona, near what a busy person's Mac syncs.
BULK = {"emails": 600, "email_history": 2000, "messages": 1500, "events": 160, "reminders": 40}
_FIRST = ("Avery", "Jordan", "Riley", "Casey", "Morgan", "Quinn", "Rowan", "Sage", "Emery", "Parker")
_LAST = ("Lindqvist", "Okafor", "Marchetti", "Tanaka", "Delacroix", "Brennan", "Haddad", "Novak")
_TOPICS = ("budget review", "lab report", "field trip form", "quarterly plan", "club meeting",
           "invoice 4471", "design draft", "reading list", "soccer carpool", "dentist visit")


def _bulk_rows(now: float, rng) -> dict:
    people = [(f"{f} {l}", f"{f.lower()}.{l.lower()}@example.org") for f in _FIRST for l in _LAST]
    emails = []
    for i in range(BULK["email_history"]):
        name, addr = rng.choice(people)
        topic = rng.choice(_TOPICS)
        emails.append({"ts": int(now - i * 1800 - rng.random() * 900), "unread": i < 40 and rng.random() < .5,
                       "account": "Example", "sender_name": name, "sender_addr": addr,
                       "to": ["me@example.com"], "account_id": "perf:example",
                       "subject": f"Re: {topic} #{i}", "message_id": f"<perf-{i}@example.org>",
                       "body": "\n".join(
                           [f"Hi {rng.choice(_FIRST)},", "",
                            f"Following up on the {topic} (item {i}).",
                            rng.choice((f"Could you send the {topic} notes by {rng.choice(('Friday', 'Monday', 'noon'))}?",
                                        f"The {topic} moved to room {rng.randint(100, 999)}.",
                                        f"No action needed on the {topic}, just keeping you posted.")),
                            *(f"Line {k} of the update about {rng.choice(_TOPICS)}, version {i}.{k}."
                              for k in range(rng.randint(4, 14))),
                            "", f"Thanks, {name.split()[0]}"])})
    messages = []
    for i in range(BULK["messages"]):
        name, _ = rng.choice(people)
        who = "Me" if rng.random() < .4 else name
        messages.append({"ts": int(now - i * 600), "context": name, "who": who,
                         "text": f"Are we still on for the {rng.choice(_TOPICS)} at {rng.randint(1, 9)}?"})
    events = []
    for i in range(BULK["events"]):
        day = rng.randint(-20, 20)
        start = now + day * 86400 + rng.choice((-4, -2, 0, 2, 4)) * 3600
        events.append({"source_id": f"perf-ev-{i}", "kind": "event",
                       "title": f"{rng.choice(_TOPICS).title()} sync", "context": None,
                       "organizer": rng.choice(people)[0], "account": "Example",
                       "when_ts": start, "all_day": False, "location": None})
    reminders = [{"source_id": f"perf-rem-{i}", "kind": "reminder",
                  "title": f"Send the {rng.choice(_TOPICS)}", "context": None, "organizer": None,
                  "account": "Reminders", "when_ts": now + rng.randint(-5, 10) * 86400,
                  "all_day": True, "location": None} for i in range(BULK["reminders"])]
    return {"emails": emails, "messages": messages, "events": events, "reminders": reminders}


async def seed(world_dir: Path) -> dict:
    """The sandbox persona, then invented bulk merged into the same wholesale snapshots."""
    import random
    sys.path.insert(0, str(ROOT))
    from sandbox import sync as sandbox_sync
    from sandbox.world import World
    from tests.fixtures import wire
    world = World(path=world_dir / "world.json", seed=7)
    rng = random.Random(7)
    bulk = _bulk_rows(time.time(), rng)
    async with httpx.AsyncClient(base_url=BASE, timeout=120) as client:
        await sandbox_sync.SyncScheduler(world, client).push_all()

        async def post(path, body):
            (await client.post(path, json=body)).raise_for_status()
        persona_msgs = []
        for thread in world.state["threads"].values():
            label = thread.get("context_label") or thread.get("title") or "Unknown"
            persona_msgs += [{"ts": world.abs_ts(m["ts_off"]), "context": label,
                              "who": "Me" if m["from"] == "me" else m["from"], "text": m["text"]}
                             for m in thread["messages"]]
        await post("/assistant/sync/messages", {"lines": wire.messages_lines(persona_msgs + bulk["messages"]),
                                                "diagnostics": {"available": True}})
        heads = sandbox_sync._email_header_rows(world, deep=None) + bulk["emails"]
        await post("/assistant/sync/emails", {"headers": wire.email_headers(heads[:400]),
                                              "diagnostics": {"available": True}})
        await post("/assistant/sync/emails", {"history": wire.email_headers(heads)})
        raws = sandbox_sync._email_raw_rows(world) + bulk["emails"][:BULK["emails"]]
        await post("/assistant/sync/emails", {"raw": wire.email_raw(raws), "raw_coverage": {
            "accounts": sorted({r["account"] for r in raws}), "failed_accounts": [], "complete": True}})
        events = sandbox_sync._calendar_events(world, world.state["calendar"]) + bulk["events"]
        await post("/assistant/sync/calendar", {"events": events, "diagnostics": {
            "authorized": True, "calendar_count": 2, "events_found": len(events)}})
        rems = sandbox_sync._calendar_events(world, world.state["reminders"]) + bulk["reminders"]
        await post("/assistant/sync/calendar", {"source": "reminders", "events": rems,
                                                "diagnostics": {"authorized": True, "count": len(rems)}})
    return {"messages": len(persona_msgs) + len(bulk["messages"]), "email_headers": len(heads),
            "email_raw": len(raws), "events": len(events), "reminders": len(rems)}


def time_route(path: str, client: httpx.Client) -> tuple[float, int]:
    t = time.perf_counter()
    r = client.get(path)
    return (time.perf_counter() - t) * 1000, r.status_code


def measure_ttft(client: httpx.Client, prompt: str) -> dict:
    t = time.perf_counter()
    first_event = first_text = None
    events = 0
    with client.stream("POST", "/agent", json={"prompt": prompt, "debug": False}, timeout=60) as r:
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            events += 1
            now = (time.perf_counter() - t) * 1000
            first_event = first_event or now
            try:
                ev = json.loads(line[5:])
            except ValueError:
                continue
            if first_text is None and ev.get("type") in ("token", "text", "delta", "answer", "final"):
                first_text = now
    return {"first_event_ms": first_event, "first_text_ms": first_text,
            "done_ms": (time.perf_counter() - t) * 1000, "events": events}


def prepare_bytecode(python: str, mode: str, work: Path) -> dict[str, str]:
    """Bytecode as the app would have it. The app runs the service with
    PYTHONDONTWRITEBYTECODE=1 and no cache prefix (BackendManager.backendEnvironment):
    - "none": no .pyc anywhere, as Harbor shipped before build-support/pipeline.py's
      compile_bytecode: every start compiles the service, stdlib and dependencies.
    - "checked-hash": the .pyc that compile_bytecode puts in the bundle, built here into
      a prefix folder with the same settings (only where it reads them from differs).
    """
    prefix = work / f"pycache-{mode}"
    shutil.rmtree(prefix, ignore_errors=True)
    prefix.mkdir(parents=True)
    env = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": str(prefix)}
    if mode == "checked-hash":
        sys.path.insert(0, str(ROOT / "build-support"))
        from pipeline import BYTECODE_SKIP
        code = ("import compileall, py_compile, re, sys, sysconfig\n"
                "skip = re.compile(sys.argv[1])\n"
                "mode = py_compile.PycInvalidationMode.CHECKED_HASH\n"
                "compileall.compile_dir(sys.argv[2], quiet=1, invalidation_mode=mode)\n"
                "for key in ('stdlib', 'purelib'):\n"
                "    compileall.compile_dir(sysconfig.get_path(key), quiet=1, rx=skip, invalidation_mode=mode)\n")
        subprocess.run([python, "-W", "ignore::SyntaxWarning", "-c", code, BYTECODE_SKIP, str(ROOT / "service")],
                       env={**os.environ, "PYTHONPYCACHEPREFIX": str(prefix)}, check=True)
    return env


def run(args) -> dict:
    work = Path(args.work or tempfile.mkdtemp(prefix="harbor-perf-"))
    home = work / "home"
    if home.exists():
        shutil.rmtree(home)
    home.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("HARBOR_")}
    env.update({"HOME": str(home), "HARBOR_HOME": str(home / ".moe"),
                "HARBOR_ENGINE_MODE": "external", "HARBOR_KEYCHAIN_LEGACY": "off",
                "HARBOR_GOOGLE_KEYCHAIN": "off", "PYTHONPATH": str(ROOT)})
    python = args.python or sys.executable
    env.update(prepare_bytecode(python, args.bytecode, work))
    result: dict = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "python": python, "bytecode": args.bytecode,
                    "commit": subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                                             capture_output=True, text=True).stdout.strip(),
                    "load_avg_start": os.getloadavg()}
    quick = args.quick
    stack = Stack(home, python, env)
    try:
        stack.start_engine()
        # Warm-up start: creates the stores, then the invented persona goes in.
        stack.start_service()
        _wait_for(f"{BASE}/mode", 60)
        result["seeded"] = asyncio.run(seed(work))
        time.sleep(1.0)
        stack.stop_service()

        result["import"] = measure_import(python, env, 3 if quick else 6)

        cold_mode, cold_health, first_calls = [], [], {}
        for i in range(3 if quick else 6):
            started = stack.start_service()
            cold_mode.append((_wait_for(f"{BASE}/mode", 60) - started) * 1000)
            cold_health.append((_wait_for(f"{BASE}/health", 60) - started) * 1000)
            if i < (2 if quick else 3):
                # First answer of each route in this fresh process, in the order the app asks.
                with httpx.Client(base_url=BASE, timeout=60) as c:
                    for label, path in notch_routes():
                        ms, status = time_route(path, c)
                        first_calls.setdefault(label, []).append(ms)
            stack.stop_service()
        result["cold_start_mode_ms"] = summary(cold_mode)
        result["cold_start_health_ms"] = summary(cold_health)
        result["first_call_ms"] = {k: summary(v) for k, v in first_calls.items()}

        stack.start_service()
        _wait_for(f"{BASE}/mode", 60)
        with httpx.Client(base_url=BASE, timeout=60) as c:
            for label, path in notch_routes():
                time_route(path, c)
            warm, statuses = {}, {}
            reps = 10 if quick else 30
            for _ in range(reps):
                for label, path in notch_routes():
                    ms, status = time_route(path, c)
                    warm.setdefault(label, []).append(ms)
                    statuses[label] = status
            result["warm_ms"] = {k: summary(v) | {"status": statuses[k]} for k, v in warm.items()}

            # Concurrency: the Day loop's burst (today + upcoming + latest + checkin + attention)
            # alongside the Ask suggestions read, as on an Ask open during a Day refresh.
            async def burst() -> float:
                async with httpx.AsyncClient(base_url=BASE, timeout=60) as ac:
                    t = time.perf_counter()
                    await asyncio.gather(*(ac.get(p) for p in (
                        notch_routes()[1][1], "/assistant/upcoming?days=7", "/assistant/daily_summary/latest",
                        notch_routes()[6][1], "/assistant/attention", "/assistant/ask/suggestions",
                        "/mode", "/memory/status")))
                    return (time.perf_counter() - t) * 1000
            result["burst_ms"] = summary([asyncio.run(burst()) for _ in range(5 if quick else 15)])

            # A probe that should be instant, timed while the burst runs: event-loop stalls show here.
            async def probe_under_burst() -> list[float]:
                async with httpx.AsyncClient(base_url=BASE, timeout=60) as ac:
                    probes: list[float] = []

                    async def prober():
                        for _ in range(20):
                            t = time.perf_counter()
                            await ac.get("/mode")
                            probes.append((time.perf_counter() - t) * 1000)
                            await asyncio.sleep(0.005)
                    await asyncio.gather(prober(), *(ac.get(p) for p in (
                        "/assistant/ask/suggestions", "/assistant/upcoming?days=7",
                        "/assistant/daily_summary/latest", "/assistant/summary_schedule") * 3))
                    return probes
            result["mode_probe_under_burst_ms"] = summary(asyncio.run(probe_under_burst()))

            # The same probe while CPU-heavy reads run in the threadpool: they hold the GIL,
            # so every other request (the app's ready probe too) waits behind them.
            async def probe_under_heavy() -> tuple[list[float], list[float]]:
                async with httpx.AsyncClient(base_url=BASE, timeout=60) as ac:
                    probes: list[float] = []
                    heavy: list[float] = []

                    async def prober():
                        for _ in range(40):
                            t = time.perf_counter()
                            await ac.get("/mode")
                            probes.append((time.perf_counter() - t) * 1000)
                            await asyncio.sleep(0.005)

                    async def reader(path):
                        t = time.perf_counter()
                        await ac.get(path)
                        heavy.append((time.perf_counter() - t) * 1000)
                    await asyncio.gather(prober(), *(reader(p) for p in (
                        "/assistant/attention", notch_routes()[1][1]) * 4))
                    return probes, heavy
            probes, heavy = asyncio.run(probe_under_heavy())
            result["mode_probe_under_heavy_reads_ms"] = summary(probes)
            result["heavy_reads_concurrent_ms"] = summary(heavy)

            ttft = [measure_ttft(c, "What's on my calendar tomorrow?") for _ in range(2 if quick else 5)]
            result["ttft"] = {k: summary([t[k] for t in ttft if t[k] is not None])
                              for k in ("first_event_ms", "first_text_ms", "done_ms")}

        pid = stack.service.pid
        window = 15 if quick else 60
        time.sleep(3)
        c0, _ = _proc_sample(pid)
        time.sleep(window)
        c1, rss = _proc_sample(pid)
        result["idle"] = {"window_s": window, "cpu_pct": round((c1 - c0) / window * 100, 2), "rss_mb": round(rss, 1)}

        async def polls(seconds: float) -> int:
            async with httpx.AsyncClient(base_url=BASE, timeout=30) as ac:
                count = 0
                async def loop(path, every):
                    nonlocal count
                    end = time.perf_counter() + seconds
                    while time.perf_counter() < end:
                        await ac.get(path)
                        count += 1
                        await asyncio.sleep(every)
                await asyncio.gather(*(loop(p, e) for p, e in idle_polls()))
                return count
        c0, _ = _proc_sample(pid)
        t0 = time.perf_counter()
        n = asyncio.run(polls(window))
        elapsed = time.perf_counter() - t0          # the slowest poller overruns the window
        c1, rss = _proc_sample(pid)
        result["idle_with_app_polls"] = {"window_s": round(elapsed, 1), "requests": n,
                                         "cpu_pct": round((c1 - c0) / elapsed * 100, 2), "rss_mb": round(rss, 1)}
    finally:
        stack.stop()
        result["load_avg_end"] = os.getloadavg()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--work", help="throwaway folder (default: a new temp folder)")
    parser.add_argument("--python", help="interpreter for the service (default: this one)")
    parser.add_argument("--bytecode", choices=("none", "checked-hash"), default="none",
                        help="none: as shipped before this change; checked-hash: the bundle's bytecode")
    parser.add_argument("--quick", action="store_true", help="fewer repetitions")
    args = parser.parse_args()
    result = run(args)
    text = json.dumps(result, indent=1, default=str)
    if args.out:
        args.out.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
