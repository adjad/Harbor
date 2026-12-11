"""Runs the Python tests for the Linux workflow.

    python tests/linux/run.py suite --shard 1/3 --log-dir DIR
        One share of the whole suite, through scripts/test_replay_failure_fixes.py.
    python tests/linux/run.py live --log-dir DIR
        tests/linux/** with every stand-in program installed: test_*.py on this Python,
        then check_*.py (tests that need ``gi``) on /usr/bin/python3, each with an X screen
        of its own in DISPLAY.
    python tests/linux/run.py packages
        The apt packages those tests want: the shared list and each part's apt.txt.
    python tests/linux/run.py timings DIR
        Rewrites timings.json from a run's logs (``gh run download``).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TIMINGS = HERE / "timings.json"
# A module with no recorded time: most take about this long, start-up included.
USUAL_SECONDS = 2.0


def shares(names: list[str], count: int, seconds: dict[str, float]) -> list[list[str]]:
    """Split names into ``count`` shares of about equal time: longest first, each to the
    share with the least so far. Every name lands in exactly one share."""
    totals, split = [0.0] * count, [[] for _ in range(count)]
    for name in sorted(names, key=lambda item: (-seconds.get(item, USUAL_SECONDS), item)):
        least = totals.index(min(totals))
        split[least].append(name)
        totals[least] += seconds.get(name, USUAL_SECONDS)
    return split


def apt_packages() -> list[str]:
    found: set[str] = set()
    for path in [HERE / "apt.txt", *sorted(HERE.glob("*/apt.txt"))]:
        for line in path.read_text(encoding="utf-8").splitlines():
            name = line.split("#", 1)[0].strip()
            if not name:
                continue
            # The list reaches a root command line, so only a package name passes.
            if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*[a-z0-9+.]", name):
                raise SystemExit(f"{path}: not a package name: {name!r}")
            found.add(name)
    return sorted(found)


def suite(share: str, log_dir: Path) -> int:
    from scripts import test_replay_failure_fixes as gate

    number, count = (int(part) for part in share.split("/"))
    if not 1 <= number <= count:
        raise SystemExit(f"no share {share}")
    everything = gate._tests()
    mine = set(shares([path.relative_to(ROOT).as_posix() for path in everything], count,
                      json.loads(TIMINGS.read_text()))[number - 1])
    chosen = [path for path in everything if path.relative_to(ROOT).as_posix() in mine]
    print(f"Share {share}: {len(chosen)} of {len(everything)} modules", flush=True)
    gate._tests = lambda: chosen
    return gate.main(["--log-dir", str(log_dir)])


def live(log_dir: Path) -> int:
    from scripts import test_replay_failure_fixes as gate

    os.environ["LINUX_LIVE"] = "1"
    tests = sorted(HERE.rglob("test_*.py"))
    gate._tests = lambda: tests
    # A few at a time: each may start a compositor or a mail server.
    failed = gate.main(["--jobs", "2", "--log-dir", str(log_dir)])
    for path in sorted(HERE.rglob("check_*.py")):
        relative = path.relative_to(ROOT).as_posix()
        print(f"Running on the system Python: {relative}", flush=True)
        with tempfile.TemporaryDirectory(prefix="harbor-check-") as state:
            env = gate._environment(state)
            env["PYTHONPATH"] = f"{ROOT}{os.pathsep}{ROOT / 'linux'}"
            # The service's packages are not installed here, so the conftest files above
            # tests/linux (which import the service) stay out.
            done = subprocess.run(
                ["xvfb-run", "-a", "-s", "-screen 0 1440x900x24", "/usr/bin/python3", "-m", "pytest", "-q", "-rs", "--confcutdir", str(HERE), relative],
                cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        print(done.stdout, flush=True)
        (log_dir / (relative.replace("/", "__") + ".log")).write_text(done.stdout, encoding="utf-8")
        if done.returncode:
            print(f"REGRESSION: {relative}", flush=True)
            failed = 1
    return failed


def timings(folder: Path) -> int:
    found = {}
    for log in folder.rglob("*.log"):
        times = re.findall(r" in ([0-9.]+)s\b", log.read_text(encoding="utf-8", errors="replace"))
        if times and float(times[-1]) >= 4:
            found[log.name.removesuffix(".log").replace("__", "/")] = round(float(times[-1]) + 1)
    TIMINGS.write_text(json.dumps(dict(sorted(found.items())), indent=1) + "\n")
    print(f"{len(found)} modules of 4 s or more, {sum(found.values())} s")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("suite")
    one.add_argument("--shard", required=True)
    one.add_argument("--log-dir", type=Path, required=True)
    two = commands.add_parser("live")
    two.add_argument("--log-dir", type=Path, required=True)
    commands.add_parser("packages")
    commands.add_parser("timings").add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.command == "packages":
        print(" ".join(apt_packages()))
        return 0
    if args.command == "timings":
        return timings(args.folder)
    args.log_dir.mkdir(parents=True, exist_ok=True)
    return suite(args.shard, args.log_dir) if args.command == "suite" else live(args.log_dir)


if __name__ == "__main__":
    raise SystemExit(main())
