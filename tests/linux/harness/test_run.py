"""The Linux test runner: shares lose nothing, package lists are safe."""
from __future__ import annotations

import json

import pytest

from tests.linux import run


@pytest.mark.parametrize("count", [1, 2, 3, 7])
def test_shares_hold_every_name_exactly_once(count):
    names = [f"tests/test_{index}.py" for index in range(100)]
    split = run.shares(names, count, {"tests/test_5.py": 300, "tests/test_6.py": 90})
    assert len(split) == count
    assert sorted(name for share in split for name in share) == sorted(names)


def test_a_long_module_does_not_also_get_the_short_ones():
    names = ["long", *[f"short{index}" for index in range(20)]]
    split = run.shares(names, 2, {"long": 100})
    assert ["long"] in split


def test_recorded_times_are_numbers_for_paths():
    recorded = json.loads(run.TIMINGS.read_text())
    assert recorded and all(name.endswith(".py") and value > 0 for name, value in recorded.items())


def test_package_lists_refuse_anything_but_a_package_name(monkeypatch, tmp_path):
    monkeypatch.setattr(run, "HERE", tmp_path)
    (tmp_path / "apt.txt").write_text("sway  # a comment\n\n# only a comment\n")
    assert run.apt_packages() == ["sway"]
    (tmp_path / "apt.txt").write_text("sway; rm -rf /\n")
    with pytest.raises(SystemExit):
        run.apt_packages()
