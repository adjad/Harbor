"""What Ideate, Study and the usage counts say about where Harbor runs. Each is worked out
once, so a fresh Python loads it once as Linux and once as a Mac."""
import subprocess
import sys

import pytest

pytest.importorskip("httpx")            # the service's own Python, not the shell's

READ = """
from service import hostplatform
hostplatform.IS_LINUX = {linux}
from service.ideate import config
from service.study import ask_tools
from service.behavior import usage
if hostplatform.IS_LINUX:          # capabilities.start calls it, on Linux only
    from service.linux.features import usage as feature
    feature.start(None)
print(config.SYSTEM_PROMPT.split(". ")[0])
print(ask_tools._HERE)
print(usage.HERE)
"""


@pytest.mark.parametrize("linux, here", [(True, "this computer"), (False, "this Mac")])
def test_the_right_computer_is_named(linux, here):
    done = subprocess.run([sys.executable, "-c", READ.format(linux=linux)], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr[-800:]
    assert done.stdout.splitlines() == [f"You are Ideate, a creative partner inside Harbor on {here}", here, here]


def test_usage_lines_name_this_computer(monkeypatch):
    from datetime import datetime, timezone

    from service.behavior import usage
    monkeypatch.setattr(usage, "HERE", "this computer")
    now = datetime(2026, 1, 12, 12, tzinfo=timezone.utc).timestamp()
    rows = [{"day": "2026-01-08", "hour": 9, "event": "ask", "detail": "local", "n": 30, "total_ms": 60_000}]
    said = " ".join([*(pattern.statement for pattern in usage.mine_usage(rows, now, timezone.utc)),
                     *usage.usage_report(rows, now, timezone.utc)["lines"]])
    assert "answered on this computer" in said and "seconds on this computer" in said and "Mac" not in said
