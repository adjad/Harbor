"""Measure this computer and print a report that can be shared.

    linux/engine/measure.sh [--models small|all] [--no-download] [--json FILE]
    linux/engine/measure.sh --memory [--no-download] [--json FILE]

For a computer with a real graphics card: Harbor's hosted checks have none, so they prove
that the graphics engine loads and answers, and nothing about its speed. This tests every
device with the real models, in Harbor's own order, and says what Harbor would choose.
It keeps no results, changes no setting, and reports no names, paths or addresses.

`--memory` instead measures what each model takes on the processor with its 16k context full,
beside what Harbor counts on before it loads one (choose.system_need_mb).

`--paste` is for someone sending the result back by hand. It downloads nothing and sends nothing
(the engine runs with --offline): it tests the models Harbor already has, refuses while Harbor's
own engine is running, and ends with one block to paste, with the home folder shown as "~".
On an installed Harbor, one command runs it from wherever `harbor` is:

    cd "$(dirname "$(readlink -f "$(command -v harbor)")")/../lib/harbor/backend" && \
      PYTHONPATH=../site-packages ../python/bin/python3 -B -m service.engine.linux.report --paste
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import sys
import tempfile
import time
from pathlib import Path

from . import choose, cuda, devices, downloads, layout, memory, process, runtime, selftest
from .choose import Plan
from .devices import CPU, CPU_KIND

TOOL_TRIES = 8
_CALCULATOR = {"type": "function", "function": {
    "name": "calculator", "description": "Work out arithmetic exactly.",
    "parameters": {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}}}


def _say(text: str = "") -> None:
    print(text, flush=True)


def _computer() -> dict:
    cpu = ""
    try:
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.startswith("model name"):
                cpu = line.partition(":")[2].strip()
                break
    except OSError:
        pass
    system = ""
    try:
        found = re.search(r'^PRETTY_NAME="?([^"\n]+)', Path("/etc/os-release").read_text(), re.M)
        system = found.group(1) if found else ""
    except OSError:
        pass
    now = memory.read()
    return {"system": system, "kernel": platform.release(), "arch": platform.machine(), "processor": cpu,
            "cores_used": process.physical_cores(), "memory_gb": round(now.total_mb / 1024, 1),
            "memory_free_gb": round(now.available_mb / 1024, 1), "nvidia_driver": devices.nvidia_driver()}


def _fetch(assets) -> None:
    fetch = layout.shell("fetch")
    for asset in assets:
        if layout.installed(asset):
            continue
        job = downloads.Job(asset.name, asset.name, [(asset, layout.model_file(asset))])
        _say(f"Downloading {asset.name} ({asset.size / 1e9:.1f} GB)")
        downloads.Downloads(fetch=fetch)._download(job)
        if job.state != "done":
            raise SystemExit(job.error)


def _tool_calls(child) -> int:
    """How many of TOOL_TRIES requests end in the one tool call they ask for."""
    called = 0
    with child.client() as client:
        for number in range(TOOL_TRIES):
            reply = client.post("/v1/chat/completions", json={
                "messages": [{"role": "user", "content": f"Use the calculator to work out {311 + number} times 47."}],
                "tools": [_CALCULATOR], "max_tokens": 600, "temperature": 1.0, "top_p": 0.95, "top_k": 64,
                "chat_template_kwargs": {"enable_thinking": True}}).json()
            called += bool(reply["choices"][0]["message"].get("tool_calls"))
    return called


def _one(folder: Path, server: Path, model, device, now) -> dict:
    graphics = device.kind != CPU_KIND
    layers = "0" if not graphics else "all" if choose.fits(model, device, now) else "auto"
    plan = Plan(model.id, device, layers=layers)
    row = {"model": model.label, "device": device.label, "backend": device.backend, "layers": layers}
    log = folder / "engine.log"
    child = None
    try:
        child = process.Child(server, [*runtime.chat_arguments(plan, model), "-lv", "4"], name="measure",
                              socket=folder / "measure.sock", log=log)
        row["start_s"] = round(child.wait_ready(selftest.MEASURE_START_TIMEOUT), 1)
        first = selftest.ask(child)
        result = selftest.ask(child) if first.ok and graphics else first
        row.update(ok=result.ok, reason=result.reason)
        if result.ok:
            row.update(read_per_s=result.speed.read_tps, write_per_s=result.speed.write_tps,
                       tool_calls=f"{_tool_calls(child)}/{TOOL_TRIES}")
    except (process.EngineStartError, OSError, KeyError, ValueError) as error:
        row.update(ok=False, reason=str(error))
    except Exception as error:  # noqa: BLE001 - a report says what failed and carries on
        row.update(ok=False, reason=type(error).__name__)
    finally:
        if child is not None:
            child.stop()
    # Where the memory went, in the engine's own words (no paths in these lines).
    text = log.read_text(errors="replace") if log.exists() else ""
    row["buffers"] = re.findall(r"(\S+ +(?:model|KV|compute|output) buffer size = +[\d.]+ MiB)", text)
    return row


# -- memory --------------------------------------------------------------------------------------

LONG_TOKENS, LONG_QUESTIONS = 14000, 4      # nearly the whole context, more often than the store of earlier ones holds


def _long_text(client, number: int) -> str:
    """About LONG_TOKENS tokens that differ from the first word, so that nothing is reused."""
    lines = [f"Harbour book {number}."] + [
        f"Boat {number * 1000 + row} left pier {row % 9} with {row * 7 % 53} crates of fish and {row * 3 % 11} people."
        for row in range(1000)]
    # Counted by the model itself: how many tokens a number takes differs from model to model.
    counted = client.post("/tokenize", json={"content": "\n".join(lines)}).json().get("tokens")
    keep = len(lines) * LONG_TOKENS // len(counted) if counted else len(lines) // 2
    return "\n".join(lines[:keep]) + "\nHow many piers are there? Answer in one sentence."


def _picture() -> str:
    """A plain 896 x 896 picture as a data address."""
    import base64
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + bytes((30, 90, 200)) * 896) * 896
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 896, 896, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _taken(pid: int, proc: Path = Path("/proc")) -> dict:
    """MB: `own` can't be given back while it runs; `file` is the part of the model file that is
    in memory, which the system can drop and read again; `peak` is the most of both at once."""
    found = dict(re.findall(r"^(VmHWM|RssAnon|RssFile|VmSwap):\s+(\d+) kB", (proc / str(pid) / "status").read_text(), re.M))
    return {name: int(found.get(key, 0)) // 1024
            for name, key in (("own", "RssAnon"), ("file", "RssFile"), ("peak", "VmHWM"), ("swapped", "VmSwap"))}


def _memory_of(folder: Path, model, now, pictures: bool) -> dict:
    plan = choose.replace(Plan(model.id, CPU, layers="0", projector=pictures), cache_mb=choose.cache_mb(now))
    counted = choose.system_need_mb(model, plan) - choose.CACHE_FLOOR_MB + plan.cache_mb
    row = {"model": model.label, "pictures": pictures, "context": plan.context, "cache_mb": plan.cache_mb,
           "counted_mb": counted, "free_before_mb": memory.read().available_mb, "steps": {}}
    log, child = folder / "engine.log", None

    def ask(client, content) -> None:
        client.post("/v1/chat/completions", json={
            "messages": [{"role": "user", "content": content}], "max_tokens": 24, "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False}}).raise_for_status()

    def note(step: str) -> None:
        row["steps"][step] = {**_taken(child.pid), "free": memory.read().available_mb}
        _say(f"  {step:>16}: " + ", ".join(f"{name} {value} MB" for name, value in row["steps"][step].items()))
    try:
        child = process.Child(layout.server(), runtime.chat_arguments(plan, model), name="measure",
                              socket=folder / "measure.sock", log=log)
        child.wait_ready(selftest.MEASURE_START_TIMEOUT)
        note("loaded")
        with child.client(3600.0) as client:
            ask(client, "What colour is the sky? Answer in one sentence.")
            note("short question")
            if pictures:
                ask(client, [{"type": "text", "text": "What colour is this?"},
                             {"type": "image_url", "image_url": {"url": _picture()}}])
                note("picture")
            for number in range(1, LONG_QUESTIONS + 1):
                ask(client, _long_text(client, number))
                note(f"long text {number}")
        row["ok"] = True
    except Exception as error:  # noqa: BLE001 - a report says what failed and carries on
        row.update(ok=False, reason=str(error) if isinstance(error, process.EngineStartError) else type(error).__name__)
    finally:
        if child is not None:
            child.stop()
    return row


def _measure_memory(pinned, now, options, report: dict) -> int:
    """Processor only. Stops nothing and refuses nothing: it says what is taken."""
    _say("\nMemory on the processor with a full context. This can take an hour on a slow processor.")
    if not options.no_download:
        _fetch([asset for model in pinned.models for asset in (model.file, model.projector) if asset])
    report["memory"] = []
    with tempfile.TemporaryDirectory(prefix="hb", dir=layout.run_dir()) as name:  # sockets: a short, private folder
        for model in pinned.models:
            for pictures in (False, True):
                if not layout.installed(model.file) or (pictures and not (model.projector and layout.installed(model.projector))):
                    continue
                _say(f"\n{model.label}{' with its picture reader' if pictures else ''}")
                row = _memory_of(Path(name), model, now, pictures)
                report["memory"].append(row)
                if not row["ok"]:
                    _say(f"  failed: {row['reason']}")
                    continue
                most = max(step["own"] + step["swapped"] for step in row["steps"].values())
                peak = max(step["peak"] for step in row["steps"].values())
                _say(f"  Harbor counts on {row['counted_mb']} MB. It took {most} MB of its own, and at most {peak} MB "
                     "with the model file.")
    if options.json:
        options.json.write_text(json.dumps(report, indent=1) + "\n")
        _say(f"Report written to {options.json}")
    return 0 if report["memory"] and all(row["ok"] for row in report["memory"]) else 1


PASTE_START = "----- Harbor hardware report: paste everything from this line -----"
PASTE_END = "----- to this line -----"


def paste_block(report: dict, home: str = str(Path.home())) -> str:
    """The report as one block to copy, with the home folder written "~"."""
    text = json.dumps(report, separators=(",", ":"), sort_keys=True)
    if home and home != "/":
        text = text.replace(json.dumps(home)[1:-1], "~")
    return f"{PASTE_START}\n{text}\n{PASTE_END}"


def engines_running(run: Path | None = None) -> list[str]:
    """Harbor's own engines that are running now, from the records the service keeps beside
    their sockets. Only read: nothing is stopped or removed."""
    found = []
    try:
        folder = run or layout.shell("paths").runtime_dir() / "engine"
        records = sorted(folder.glob("*.pid"))
    except OSError:
        return found
    for record in records:
        try:
            pid_record = json.loads(record.read_text())
            pid, started = int(pid_record["pid"]), str(pid_record["started"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        try:
            if started and process.start_time(pid) == started:
                found.append(record.stem)
        except OSError:
            continue
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="measure.sh", description=__doc__.split("\n\n")[0])
    parser.add_argument("--models", choices=("small", "all"), default="small",
                        help="small: E2B (3.3 GB). all: E4B too, where it fits (5 GB more)")
    parser.add_argument("--no-download", action="store_true", help="use only what is already here")
    parser.add_argument("--memory", action="store_true",
                        help="measure only what both models take on the processor (9 GB of downloads)")
    parser.add_argument("--json", type=Path, help="also write the report as JSON")
    parser.add_argument("--paste", action="store_true",
                        help="download nothing, test the models already here, and end with a block to paste back")
    options = parser.parse_args(argv)
    if options.paste:
        options.no_download, options.models = True, "all"
        if running := engines_running():
            _say("Harbor's engine is running (" + ", ".join(running) + "). Quit Harbor first, then run this again: "
                 "two engines at once would measure each other and could run out of memory.")
            return 2
    report: dict = {}
    try:
        return _measure(options, report)
    finally:
        if options.paste and report:
            _say("\n" + paste_block(report))


def _measure(options, report: dict) -> int:
    pinned, now = layout.lock(), memory.read()
    report.update({"engine": pinned.engine_tag, "when": time.strftime("%Y-%m-%d"), "computer": _computer()})
    _say("Close Harbor and other heavy programs first. This takes a few minutes.\n")
    for name, value in report["computer"].items():
        _say(f"{name.replace('_', ' '):>16}: {value}")
    if options.memory:
        return _measure_memory(pinned, now, options, report)
    found, reason = devices.list_devices(layout.server())
    servers = {"cpu": layout.server(), "vulkan": layout.server()}
    if (nvidia := cuda.server()) is not None:
        servers["cuda"] = nvidia
        found += [card for card in devices.list_devices(nvidia)[0] if card.backend == "cuda"]
    report["devices"] = [{"name": d.name, "backend": d.backend, "kind": d.kind, "driver": d.driver,
                          "memory_mb": d.total_mb, "free_mb": d.free_mb} for d in found]
    _say(f"\nGraphics devices: {len(found)}. {reason}")
    for device in found:
        _say(f"  {device.backend}: {device.name}, {device.kind}, {device.total_mb} MB, {device.driver}")
    report["nvidia_engine"] = cuda.available() or ("installed" if nvidia else "can be downloaded")
    models = [model for model in (pinned.models if options.models == "all" else pinned.models[:1])
              if any(choose.fits(model, device, now) for device in (*found, CPU))]
    if not models:
        _say("\nNo local model fits this computer. Harbor would offer a cloud provider.")
        return 0
    if not options.no_download:
        _fetch([pinned.selftest.file, *(model.file for model in models)])
    missing = [model.label for model in models if not layout.installed(model.file)]
    if missing:
        report["not_downloaded"] = missing
        _say("\nNot downloaded yet, so not tested: " + ", ".join(missing) + ". Open Harbor once and let it "
             "download its model, then run this again.")
    speeds, refused, report["results"] = {}, set(), []
    with tempfile.TemporaryDirectory(prefix="hb", dir=layout.run_dir()) as name:  # sockets: a short, private folder
        folder = Path(name)
        for device in (*found, CPU):
            if device is not CPU and layout.installed(pinned.selftest.file):
                checked = selftest.check(lambda device=device: process.Child(
                    servers[device.backend], selftest.check_arguments(layout.model_file(pinned.selftest.file), device),
                    name="check", socket=folder / "check.sock", log=folder / "check.log"))
                if not checked.ok:
                    refused.add(device.key)
                    report["results"].append({"model": "test model", "device": device.label,
                                              "backend": device.backend, "ok": False, "reason": checked.reason})
                    _say(f"\n{device.label}: {checked.reason}")
                    continue
            for model in models:
                if not layout.installed(model.file):
                    continue
                _say(f"\nTesting {model.label} on {device.label} ({device.backend})")
                row = _one(folder, servers[device.backend], model, device, now)
                report["results"].append(row)
                if row["ok"]:
                    _say(f"  right answer; reads {row['read_per_s']} and writes {row['write_per_s']} tokens a second; "
                         f"called the tool {row['tool_calls']}; ready in {row['start_s']} s")
                    if model is models[0]:
                        speeds[device.key] = choose.Speed(row["read_per_s"], row["write_per_s"])
                else:
                    _say(f"  failed: {row['reason']}")
                    if model is models[0] and device is not CPU:
                        refused.add(device.key)
                for line in row["buffers"]:
                    _say(f"    {line}")
    plan = choose.recommend(pinned.models, found, now, speeds, refused)
    report["choice"] = {"model": plan.model, "device": plan.device.label, "context": plan.context,
                        "why": plan.reason} if plan else None
    _say(f"\nHarbor would choose: {plan.model} on {plan.device.label}. {plan.reason}" if plan
         else "\nHarbor would offer a cloud provider.")
    if options.json:
        options.json.write_text(json.dumps(report, indent=1) + "\n")
        _say(f"Report written to {options.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
