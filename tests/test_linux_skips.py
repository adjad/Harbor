"""The Linux skip list and the regression runner's Linux reporting; synthetic modules only."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

from scripts import test_replay_failure_fixes as gate
from tests import linux_skips

ROOT = Path(__file__).resolve().parents[1]


def test_every_listed_module_exists_and_says_why():
    assert linux_skips.LINUX_SKIPPED_MODULES
    for relative, reason in linux_skips.LINUX_SKIPPED_MODULES.items():
        assert (ROOT / relative).is_file() and Path(relative).name.startswith("test_")
        assert reason.startswith("macOS only: ") and len(reason) > len("macOS only: ") + 10


def test_the_list_has_no_effect_on_macos():
    listed = next(iter(linux_skips.LINUX_SKIPPED_MODULES))
    assert linux_skips.linux_skip_reason(listed, "darwin") is None
    assert linux_skips.linux_skip_reason(listed, "linux") == linux_skips.LINUX_SKIPPED_MODULES[listed]
    assert linux_skips.linux_skip_reason("tests/test_linux_skips.py", "linux") is None


def test_conftest_reports_a_listed_pytest_module_as_skipped_with_its_reason():
    listed = "tests/test_runtime_peer.py"
    program = (
        "import sys, types, pytest\n"
        "import tests.linux_skips as skips\n"
        "skips.sys = types.SimpleNamespace(platform='linux')\n"
        f"raise SystemExit(pytest.main(['-q', '-rs', '-p', 'no:cacheprovider', {listed!r}]))\n")
    result = subprocess.run([sys.executable, "-c", program], cwd=ROOT, capture_output=True,
                            text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 skipped" in result.stdout
    assert linux_skips.LINUX_SKIPPED_MODULES[listed] in result.stdout


def _fixture(monkeypatch, tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    names = ["test_ok.py", "test_bad.py", "test_mac_script.py"]
    for name in names:
        (tests / name).write_text("", encoding="utf-8")
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate, "LEGACY_SCRIPT_TESTS", frozenset({"tests/test_mac_script.py"}))
    reasons = {"tests/test_mac_script.py": "macOS only: synthetic reason"}
    monkeypatch.setattr(gate, "linux_skip_reason", reasons.get)
    outcomes = {
        "test_ok.py": "print('1 passed')",
        "test_bad.py": "print('collected 2 items'); print('E   assert 1 == 2'); raise SystemExit(1)",
        "test_mac_script.py": "raise SystemExit('a listed legacy script must never start')",
    }
    monkeypatch.setattr(gate, "_command", lambda path: [sys.executable, "-c", outcomes[path.name]])


@pytest.mark.parametrize("jobs", ["1", "2"])
def test_runner_skips_listed_scripts_logs_every_module_and_names_the_first_failure(
        monkeypatch, tmp_path, capfd, jobs):
    _fixture(monkeypatch, tmp_path)
    logs = tmp_path / "logs"

    assert gate.main(["--jobs", jobs, "--log-dir", str(logs)]) == 1
    output = capfd.readouterr().out

    assert "SKIPPED (not macOS): tests/test_mac_script.py: macOS only: synthetic reason" in output
    assert "Regression gate: 2/3 test modules passed" in output
    assert "REGRESSION: tests/test_bad.py" in output
    table = output[output.index("Failed modules, first failing line:"):]
    assert "  tests/test_bad.py: E   assert 1 == 2" in table
    assert "Skipped off macOS (tests/linux_skips.py): 1 modules" in output
    assert sorted(path.name for path in logs.iterdir()) == [
        "tests__test_bad.py.log", "tests__test_mac_script.py.log", "tests__test_ok.py.log"]
    assert "E   assert 1 == 2" in (logs / "tests__test_bad.py.log").read_text()


@pytest.mark.parametrize("output,expected", [
    ("....F\nE   assert 'a' == 'b'\nFAILED tests/x.py::t\n", "E   assert 'a' == 'b'"),
    ("  ok one\n  FAIL the second check\n\n1 passed, 1 failed\n", "FAIL the second check"),
    ("Traceback (most recent call last):\n  File \"x\"\nModuleNotFoundError: No module named 'y'\n",
     "ModuleNotFoundError: No module named 'y'"),
    ("something odd\nlast words\n", "last words"),
    ("", "(no output)"),
])
def test_first_failure_line(output, expected):
    assert gate._first_failure(output) == expected
