"""After a reset, the Brief and Day write nothing back into Harbor's erased home. Each file they keep
(logic/day_plan.DayPlanDiskCache, brief_needs.NeedsYouSnoozeStore.file, day_actions.IgnoredCaught) is
written only while `keep()` answers True; False, any other answer or an error means not written."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell.logic.brief_needs import NeedsYouSnoozeStore  # noqa: E402
from harbor_shell.logic.day_actions import IgnoredCaught  # noqa: E402
from harbor_shell.logic.day_plan import DayPlanDiskCache  # noqa: E402


def _raises():
    raise RuntimeError("can't tell")


SAYS_NO = {"false": lambda: False, "raises": _raises, "not a yes": lambda: "yes", "none": lambda: None}
PLAN = '{"day": "2026-10-17", "timezone": "UTC"}'


def _files(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def _write_all(folder: Path, keep) -> None:
    DayPlanDiskCache(folder, keep).save(PLAN)
    snoozes = NeedsYouSnoozeStore.file(folder / "brief-snoozed.json", keep)
    snoozes.save({"row-1": 1_792_000_000.0})
    IgnoredCaught(folder / "ignored-plans.json", keep).add("plan-1")


def test_each_writes_while_keep_says_yes(tmp_path):
    _write_all(tmp_path, lambda: True)
    assert set(_files(tmp_path)) == {DayPlanDiskCache.file_name, "brief-snoozed.json", "ignored-plans.json"}


@pytest.mark.parametrize("answer", list(SAYS_NO))
def test_none_writes_after_a_reset(tmp_path, answer):
    _write_all(tmp_path, SAYS_NO[answer])
    assert _files(tmp_path) == {}


@pytest.mark.parametrize("answer", list(SAYS_NO))
def test_what_was_there_stays_as_it_was(tmp_path, answer):
    """Not written over, and an emptied snooze list doesn't remove its file either."""
    _write_all(tmp_path, lambda: True)
    before = _files(tmp_path)
    keep = SAYS_NO[answer]
    DayPlanDiskCache(tmp_path, keep).save('{"day": "2026-10-18", "timezone": "UTC"}')
    NeedsYouSnoozeStore.file(tmp_path / "brief-snoozed.json", keep).save({})
    IgnoredCaught(tmp_path / "ignored-plans.json", keep).add("plan-2")
    assert _files(tmp_path) == before


def test_a_failed_keep_says_why_the_plan_was_not_kept(tmp_path):
    DayPlanDiskCache(tmp_path, _raises).save(PLAN)
    assert DayPlanDiskCache.last_failure_reason() == "not kept: Harbor was reset"


def test_every_file_writer_has_to_be_told():
    """No writer has a default that writes: whoever builds one says what ends it."""
    with pytest.raises(TypeError):
        DayPlanDiskCache("/nowhere")                    # type: ignore[call-arg]
    with pytest.raises(TypeError):
        DayPlanDiskCache.app()                          # type: ignore[call-arg]
    with pytest.raises(TypeError):
        NeedsYouSnoozeStore.file("/nowhere/x.json")     # type: ignore[call-arg]
    with pytest.raises(TypeError):
        IgnoredCaught(Path("/nowhere/x.json"))
    assert IgnoredCaught().load() == set()              # one in memory needs nothing


@pytest.mark.parametrize("answer", [1, "yes", None, 0, [], object()])
def test_only_true_itself_lets_a_writer_write(answer):
    from harbor_shell.logic.reset_guard import may_write
    assert may_write(lambda: answer) is False
    assert may_write(lambda: True) is True


def test_a_write_never_makes_its_folder_and_is_owner_only(tmp_path):
    import stat
    from harbor_shell.logic.reset_guard import replace_privately
    with pytest.raises(OSError):
        replace_privately(tmp_path / "home" / "x.json", b"{}")
    assert not (tmp_path / "home").exists()
    replace_privately(tmp_path / "x.json", b"{}")
    assert stat.S_IMODE((tmp_path / "x.json").stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]
