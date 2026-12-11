"""Lab: one model inside a memory limit, with only so much of it free. Run by a hosted job only.

    limited.py MODEL text|pictures FREE_MB      (inside a cgroup with a limit)
    limited.py fetch | nvidia
"""
import json
import os
import subprocess
import sys
import tempfile
import tarfile
import time
from pathlib import Path

sys.path.insert(0, os.getcwd())
from service.engine.linux import choose, cuda, layout, memory, report  # noqa: E402
from service.engine.linux.devices import CPU  # noqa: E402

pinned = layout.lock()


def say(*words):
    print(*words, flush=True)


def group() -> Path:
    line = next(line for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))
    return Path("/sys/fs/cgroup") / line[3:].lstrip("/")


def strain() -> dict:
    here = group()
    events = dict(line.split() for line in (here / "memory.events").read_text().splitlines())
    stat = dict(line.split() for line in (here / "memory.stat").read_text().splitlines())
    waits = {line.split()[0]: int(line.rsplit("total=", 1)[1]) // 1000
             for line in (here / "memory.pressure").read_text().splitlines()}
    return {"oom_kill": int(events["oom_kill"]), "waited_some_ms": waits["some"], "waited_full_ms": waits["full"],
            "read_again_mb": int(stat.get("workingset_refault_file", 0)) * 4096 // 2**20}


def limited(name: str, pictures: bool, free: int) -> None:
    model = pinned.model(name)
    assert layout.installed(model.file) and (not pictures or layout.installed(model.projector))
    held = []
    while (left := memory.read().available_mb - free) > 8:
        held.append(bytearray(os.urandom(2**20)) * min(64, max(1, left // 2)))
    now = memory.read()
    need = choose.system_need_mb(model, choose.Plan(model.id, CPU, layers="0", projector=pictures))
    say(f"\n{model.label}, {'pictures' if pictures else 'text'}: {now}. Harbor needs {need} MB, so it "
        f"{'starts' if now.usable_mb >= need else 'REFUSES'}. Started here either way.")
    report.LONG_QUESTIONS = 2
    before, began = strain(), time.monotonic()
    with tempfile.TemporaryDirectory(prefix="hb") as folder:
        row = report._memory_of(Path(folder), model, now, pictures)
    after = strain()
    say("LIMITED " + json.dumps({"model": model.label, "pictures": pictures, "free_mb": now.available_mb, "need_mb": need,
                                 "ok": row["ok"], "reason": row.get("reason"), "seconds": round(time.monotonic() - began),
                                 **{key: after[key] - before[key] for key in after}}))


def nvidia() -> None:
    fetch = layout.shell("fetch")
    pairs = cuda.files()
    for asset, dest in pairs:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fetch.fetch(asset, dest, allowed=pinned.allowed_urls())
    for _, dest in pairs:
        with tarfile.open(dest) as archive:
            names = [Path(member.name).name for member in archive if not member.isdir()]
        say(dest.name, "keeps", [name for name in names if cuda._WANTED.fullmatch(name)])
        say(dest.name, "leaves out", [name for name in names if not cuda._WANTED.fullmatch(name)])
    cuda.finish()
    server = cuda.server()
    say("on disk", sorted(path.name for path in server.parent.iterdir()))
    for command in (["ldd", str(server)], [str(server), "--version"], [str(server), "--list-devices"]):
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
        text = (done.stdout + done.stderr).strip()
        say(Path(command[0]).name, command[-1].split("/")[-1], "ended with", done.returncode, "| missing:",
            [line.strip() for line in text.splitlines() if "not found" in line], "|", text[-300:])


if __name__ == "__main__":
    if sys.argv[1] == "fetch":
        report._fetch([pinned.models[0].file, pinned.models[0].projector])
    elif sys.argv[1] == "nvidia":
        nvidia()
    else:
        limited(sys.argv[1], sys.argv[2] == "pictures", int(sys.argv[3]))
