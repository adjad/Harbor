"""Asks the real card for a long answer, over and over, each time in a program of its own.

    xvfb-run -a python3 tests/linux/shell/stress_card.py --runs 20 [--collect]

A crash in GTK comes and goes, so one good run proves little. `--collect` runs Python's garbage
collector all the time on a thread that is not GTK's, which turns a once-in-many crash into a certain
one if widgets can be freed there. Exit 0 when every run answered."""
from __future__ import annotations

import argparse
import collections
import gc
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PART = ("## Part {0}\n\nSome **words** with `code`, a [link](https://example.com/{0}) and $x_{0}$.\n\n"
        "- one *thing*\n- two things\n\n| A | B |\n|---|---|\n| {0} | 2 |\n\n```py\nprint({0})\n```\n\n")


def once(collect: bool) -> int:
    home = tempfile.mkdtemp(prefix="harbor-stress-")
    os.environ.update(XDG_CONFIG_HOME=home + "/config", XDG_STATE_HOME=home + "/state")
    sys.path[:0] = [str(ROOT / "linux"), str(Path(__file__).resolve().parent)]
    from fake_service import FakeService

    from harbor_shell.card import selftest

    class Talker(FakeService):
        def _answer(self, request, question):
            self._event(request, {"type": "session", "id": "s1"})
            for word in "".join(PART.format(i) for i in range(12)).split(" "):
                self._event(request, {"type": "delta", "text": word + " "})
                time.sleep(0.008)
            self._event(request, {"type": "done"})

    def collecting():
        while True:
            gc.collect()
            time.sleep(0.002)

    if collect:
        threading.Thread(target=collecting, daemon=True).start()
    return selftest.run(lambda say, agreed: Talker(), "Tell me everything.", 60, lambda text: None)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--once", action="store_true")
    options = parser.parse_args()
    if options.once:
        return once(options.collect)

    def run(_index: int) -> tuple[int, str]:
        done = subprocess.run([sys.executable, "-X", "faulthandler", __file__, "--once",
                               *(["--collect"] if options.collect else [])],
                              capture_output=True, text=True, timeout=180)
        return done.returncode, done.stderr

    with ThreadPoolExecutor(3) as pool:
        ended = list(pool.map(run, range(options.runs)))
    print("exit codes:", dict(collections.Counter(code for code, _ in ended)), flush=True)
    for code, said in [one for one in ended if one[0]][:3]:
        print(f"--- exit {code}\n{said[-6000:]}", flush=True)
    return 1 if any(code for code, _ in ended) else 0


if __name__ == "__main__":
    sys.exit(main())
