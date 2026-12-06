"""The root conftest keeps the two documented opt-in switches and strips every other HARBOR_ variable."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = ("import os, conftest; "
         "print(os.environ.get('HARBOR_REQUIRE_PQ'), os.environ.get('HARBOR_RUN_MAIL_SCRIPTS'), "
         "os.environ.get('HARBOR_SOME_LIVE_OPT_IN'))")


def _imported_with(extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("HARBOR")}
    env.update({"PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"})
    env.update(extra)
    out = subprocess.run([sys.executable, "-B", "-c", PROBE], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    return out.stdout.split()


def test_documented_switches_survive_the_strip():
    assert _imported_with({"HARBOR_REQUIRE_PQ": "1", "HARBOR_RUN_MAIL_SCRIPTS": "1"})[:2] == ["1", "1"]


def test_unset_switches_stay_unset():
    assert _imported_with({}) == ["None", "None", "None"]


def test_other_harbor_variables_are_still_stripped():
    got = _imported_with({"HARBOR_REQUIRE_PQ": "1", "HARBOR_SOME_LIVE_OPT_IN": "1"})
    assert got == ["1", "None", "None"]
