"""Measure this computer and print a report that can be shared.

    linux/engine/measure.sh [--models small|all] [--no-download] [--json FILE]

For a computer with a real graphics card: Harbor's hosted checks have none, so they prove
that the graphics engine loads and answers, and nothing about its speed. This tests every
device with the real models, in Harbor's own order, and says what Harbor would choose.
It keeps no results, changes no setting, and reports no names, paths or addresses.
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="measure.sh", description=__doc__.split("\n\n")[0])
    parser.add_argument("--models", choices=("small", "all"), default="small",
                        help="small: E2B (3.3 GB). all: E4B too, where it fits (5 GB more)")
    parser.add_argument("--no-download", action="store_true", help="use only what is already here")
    parser.add_argument("--json", type=Path, help="also write the report as JSON")
    options = parser.parse_args(argv)
    pinned, now = layout.lock(), memory.read()
    report: dict = {"engine": pinned.engine_tag, "when": time.strftime("%Y-%m-%d"), "computer": _computer()}
    _say("Close Harbor and other heavy programs first. This takes a few minutes.\n")
    for name, value in report["computer"].items():
        _say(f"{name.replace('_', ' '):>16}: {value}")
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
    speeds, refused, report["results"] = {}, set(), []
    with tempfile.TemporaryDirectory(prefix="hb") as name:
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
