"""Asks the real card for a long answer, over and over, each time in a program of its own.

    xvfb-run -a -s '-screen 0 1280x1024x24 -noreset' python3 tests/linux/shell/stress_card.py --runs 20 [--collect]

-noreset matters: between two runs nothing holds the display, and an X server that resets then
refuses the next card now and again.

A crash in GTK comes and goes, so one good run proves little. `--collect` runs Python's garbage
collector all the time on a thread that is not GTK's, which turns a once-in-many crash into a certain
one if widgets can be freed there. Exit 0 when every run answered."""
from __future__ import annotations

import argparse
import collections
import faulthandler
import gc
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LIMIT = 60
ROOT = Path(__file__).resolve().parents[3]
PART = ("## Part {0}\n\nSome **words** with `code`, a [link](https://example.com/{0}) and $x_{0}$.\n\n"
        "- one *thing*\n- two things\n\n| A | B |\n|---|---|\n| {0} | 2 |\n\n```py\nprint({0})\n```\n\n")


def once(collect: bool) -> int:
    home = tempfile.mkdtemp(prefix="harbor-stress-")
    os.environ.update(XDG_CONFIG_HOME=home + "/config", XDG_STATE_HOME=home + "/state")
    sys.path[:0] = [str(ROOT / "linux"), str(Path(__file__).resolve().parent)]
    from fake_service import FakeService

    from harbor_shell.card import selftest

    began, sent = time.monotonic(), []

    class Talker(FakeService):
        def _answer(self, request, question):
            sent.append("asked")
            self._event(request, {"type": "session", "id": "s1"})
            for word in "".join(PART.format(i) for i in range(12)).split(" "):
                self._event(request, {"type": "delta", "text": word + " "})
                time.sleep(0.008)
            sent.append("all words")
            self._event(request, {"type": "done"})
            sent.append("done")

    def collecting():
        while True:
            gc.collect()
            time.sleep(0.002)

    if collect:
        threading.Thread(target=collecting, daemon=True).start()
    faulthandler.dump_traceback_later(LIMIT - 5)      # what a run that hangs is doing
    code = selftest.run(lambda say, agreed: Talker(), "Tell me everything.", LIMIT,
                        lambda text: print(text[:200], file=sys.stderr, flush=True) if text.startswith("self-test") else None)
    faulthandler.cancel_dump_traceback_later()
    print(f"code {code} after {time.monotonic() - began:.1f} s; the service: {sent}", file=sys.stderr, flush=True)
    return code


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
    print("slowest:", max((said.strip().splitlines() or [""])[-1] for _, said in ended), flush=True)
    print("exit codes:", dict(collections.Counter(code for code, _ in ended)), flush=True)
    for code, said in [one for one in ended if one[0]][:3]:
        print(f"--- exit {code}\n{said[-6000:]}", flush=True)
    return 1 if any(code for code, _ in ended) else 0


if __name__ == "__main__":
    sys.exit(main())
