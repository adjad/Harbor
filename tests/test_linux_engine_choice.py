"""Linux: which model and device suit a computer, and what Harbor reads to decide."""
from __future__ import annotations

import pytest

from service.engine.linux import choose, devices, layout, memory
from service.engine.linux.choose import Speed
from service.engine.linux.devices import CPU, Device
from service.engine.linux.memory import Memory
from tests import linux_crash_seam

SMALL, LARGE = (model.id for model in layout.lock().models)
MODELS = layout.lock().models
FAST, SLOW = Speed(1200, 45), Speed(120, 12)


def card(total: int, backend: str = "vulkan", name: str = "Invented RX 1") -> Device:
    return Device("Vulkan0" if backend == "vulkan" else "CUDA0", backend, name, devices.DISCRETE, total, total - 300)


BUILT_IN = Device("Vulkan0", "vulkan", "Invented Graphics", devices.INTEGRATED, 12000, 11000)


def gb(total: int) -> Memory:
    return Memory(total * 1024, total * 700)


@pytest.mark.parametrize("found, total, speeds, model, device", [
    ([], 4, {}, None, None),                                    # a cloud provider is offered
    ([], 8, {}, SMALL, "cpu"),
    ([], 32, {CPU.key: SLOW}, SMALL, "cpu"),
    ([], 64, {CPU.key: FAST}, LARGE, "cpu"),
    ([BUILT_IN], 16, {}, SMALL, "cpu"),                         # not trusted until measured
    ([BUILT_IN], 16, {CPU.key: SLOW, BUILT_IN.key: FAST}, SMALL, "vulkan"),     # 16 GB shared: the smaller one
    ([BUILT_IN], 24, {CPU.key: SLOW, BUILT_IN.key: FAST}, LARGE, "vulkan"),
    ([BUILT_IN], 8, {CPU.key: SLOW, BUILT_IN.key: FAST}, SMALL, "vulkan"),
    ([BUILT_IN], 16, {CPU.key: FAST, BUILT_IN.key: SLOW}, SMALL, "cpu"),
    ([BUILT_IN], 24, {CPU.key: FAST, BUILT_IN.key: SLOW}, LARGE, "cpu"),
    ([card(8192)], 16, {}, LARGE, "vulkan"),
    ([card(4096)], 16, {}, SMALL, "vulkan"),
    ([card(2048)], 8, {}, SMALL, "vulkan"),                     # shared with the processor
    ([card(8192)], 6, {}, LARGE, "vulkan"),                     # the card's own memory counts
    ([card(8192)], 4, {}, None, None),                          # 4 GB leaves the desktop nothing beside it
])
def test_recommended_model_and_device(found, total, speeds, model, device):
    plan = choose.recommend(MODELS, found, gb(total), speeds)
    assert (plan and plan.model, plan and plan.device.backend) == (model, device)


def test_a_device_that_failed_is_not_used():
    bad = card(8192)
    plan = choose.recommend(MODELS, [bad], gb(16), refused={bad.key})
    assert plan.device is CPU


def test_the_faster_of_two_measured_devices_wins_and_a_near_tie_goes_to_the_card():
    pick = lambda cpu, other: choose.pick_device([BUILT_IN], {CPU.key: cpu, BUILT_IN.key: other}, set())  # noqa: E731
    assert pick(SLOW, FAST) is BUILT_IN
    assert pick(FAST, SLOW) is CPU
    assert pick(FAST, Speed(1150, 43)) is BUILT_IN


def test_the_persons_device_is_used_unless_it_failed():
    found = card(8192)
    speeds = {CPU.key: FAST, found.key: SLOW}
    assert choose.pick_device([found], speeds, set(), found.key) is found
    assert choose.pick_device([found], {}, set(), CPU.key) is CPU
    assert choose.pick_device([found], speeds, {found.key}, found.key) is CPU


def steps(*args, **kwargs):
    return [(plan.model, plan.device.backend, plan.layers) for plan in choose.ladder(MODELS, *args, **kwargs)]


def test_every_way_down_from_a_graphics_card_ends_on_the_processor():
    found = steps({SMALL, LARGE}, [card(8192)], gb(16))
    assert found[0] == (LARGE, "vulkan", "all")
    assert (SMALL, "vulkan", "all") in found
    assert found[-1][1:] == ("cpu", "0")
    # The smaller model on the card comes before any model on the processor.
    assert found.index((SMALL, "vulkan", "all")) < next(i for i, step in enumerate(found) if step[1] == "cpu")


def test_the_model_that_is_here_stands_in_for_the_recommended_one():
    assert steps({SMALL}, [card(8192)], gb(16))[0] == (SMALL, "vulkan", "all")
    assert steps(set(), [card(8192)], gb(16)) == []


def test_a_small_computer_is_never_given_the_larger_model_unasked():
    assert steps({SMALL, LARGE}, [], gb(8)) == [(SMALL, "cpu", "0")]
    assert steps({SMALL, LARGE}, [], gb(16), choice=choose.Choice(model=LARGE))[0] == (LARGE, "cpu", "0")


def test_a_roomy_card_gets_the_longest_context_and_keeps_pictures_on_the_card():
    plan = choose.recommend(MODELS, [card(16384)], gb(32))
    assert plan.context == choose.CONTEXT_STEPS[-1] and plan.projector and plan.projector_on_device


# -- devices -------------------------------------------------------------------------------------

LISTING = """\
ggml_vulkan: Found 3 Vulkan devices:
ggml_vulkan: 0 = AMD Radeon 780M (RADV PHOENIX) (radv) | uma: 1 | fp16: 1 | bf16: 0
ggml_vulkan: 1 = llvmpipe (LLVM 19.1.1, 256 bits) (llvmpipe) | uma: 1 | fp16: 1 | bf16: 0
Available devices:
  Vulkan0: AMD Radeon 780M (RADV PHOENIX) (16020 MiB, 15210 MiB free)
  Vulkan1: llvmpipe (LLVM 19.1.1, 256 bits) (15000 MiB, 14000 MiB free)
  CUDA0: NVIDIA GeForce RTX 9999 (8188 MiB, 7800 MiB free)
"""


def test_devices_are_read_from_the_engines_listing():
    found = devices.parse(LISTING)
    assert [(d.id, d.kind, d.total_mb) for d in found] == [
        ("Vulkan0", devices.INTEGRATED, 16020), ("CUDA0", devices.DISCRETE, 8188)]
    assert found[0].driver == "radv"


@pytest.mark.parametrize("name, kind", [
    ("Intel(R) Arc(TM) A770 Graphics", devices.DISCRETE), ("Intel(R) Iris(R) Xe Graphics", devices.INTEGRATED),
    ("Intel(R) Arc(TM) Graphics", devices.INTEGRATED), ("AMD Radeon RX 7800 XT (RADV NAVI32)", devices.DISCRETE),
    ("AMD Radeon Graphics (RADV RENOIR)", devices.INTEGRATED), ("NVIDIA GeForce GTX 1650", devices.DISCRETE)])
def test_kind_from_the_name_when_the_driver_line_is_absent(name, kind):
    assert devices.parse(f"Available devices:\n  Vulkan0: {name} (8000 MiB, 7000 MiB free)\n")[0].kind == kind


def test_no_devices_and_a_crashing_driver_both_mean_the_processor(tmp_path):
    assert devices.parse("Available devices:\n  (none)\n") == []
    crash = tmp_path / "llama-server"
    crash.write_text(f"#!/bin/sh\n{linux_crash_seam.shell_crash()}\n")
    crash.chmod(0o755)
    found, why = devices.list_devices(crash, run=linux_crash_seam.run)
    assert found == [] and "driver stopped the engine" in why
    assert devices.list_devices(tmp_path / "absent")[0] == []


def test_a_driver_update_changes_the_stamp(tmp_path):
    icd, lib = tmp_path / "usr/share/vulkan/icd.d", tmp_path / "usr/lib"
    icd.mkdir(parents=True), lib.mkdir(parents=True)
    (icd / "radeon.json").write_text('{"ICD": {"library_path": "libvulkan_radeon.so"}}')
    (lib / "libvulkan_radeon.so").write_bytes(b"one")
    before = devices.driver_stamp(tmp_path)
    assert before == devices.driver_stamp(tmp_path) and len(before) == 1
    (lib / "libvulkan_radeon.so").write_bytes(b"a newer driver")
    assert devices.driver_stamp(tmp_path) != before


# -- memory --------------------------------------------------------------------------------------

def test_memory_honours_the_tightest_container_limit(tmp_path, monkeypatch):
    monkeypatch.delenv("HARBOR_SIMULATE_MEMORY_GB", raising=False)
    proc, sysfs = tmp_path / "proc", tmp_path / "sys"
    (proc / "self").mkdir(parents=True)
    (proc / "meminfo").write_text("MemTotal: 33554432 kB\nMemFree: 1 kB\nMemAvailable: 20971520 kB\n")
    assert memory.read(proc, sysfs) == Memory(32768, 20480)
    (proc / "self" / "cgroup").write_text("0::/user.slice/app\n")
    folder = sysfs / "fs/cgroup/user.slice/app"
    folder.mkdir(parents=True)
    (folder / "memory.max").write_text("max\n")
    (folder.parent / "memory.max").write_text(f"{8 * 2**30}\n")
    (folder.parent / "memory.current").write_text(f"{2 * 2**30}\n")
    assert memory.read(proc, sysfs) == Memory(8192, 6144)


@pytest.mark.parametrize("some, full, level", [(0, 0, "normal"), (15, 1, "warn"), (30, 12, "critical")])
def test_memory_pressure_from_the_kernel(tmp_path, some, full, level):
    (tmp_path / "pressure").mkdir()
    (tmp_path / "pressure" / "memory").write_text(
        f"some avg10={some}.00 avg60=0.00 avg300=0.00 total=1\nfull avg10={full}.00 avg60=0.00 avg300=0.00 total=1\n")
    assert memory.pressure(tmp_path) == level


def test_the_larger_model_runs_on_a_processor_that_is_fast_enough():
    for speed, first in ((FAST, LARGE), (SLOW, SMALL)):
        speeds = {CPU.key: speed}
        plans = choose.ladder(MODELS, {SMALL, LARGE}, [], gb(64), speeds)
        assert plans[0].model == first == choose.recommend(MODELS, [], gb(64), speeds).model


def test_every_graphics_device_is_tried_before_the_processor():
    plans = choose.ladder(MODELS, {SMALL}, [card(8192, "cuda"), card(8192)], gb(16))
    order = list(dict.fromkeys(plan.device.backend for plan in plans))
    assert order == ["cuda", "vulkan", "cpu"]
    measured = {CPU.key: FAST, BUILT_IN.key: SLOW}          # but never one slower than the processor
    assert {plan.device for plan in choose.ladder(MODELS, {SMALL}, [BUILT_IN], gb(16), measured)} == {CPU}


def test_a_picture_failing_says_nothing_about_text():
    plan = choose.Plan(SMALL, CPU)
    assert choose.replace(plan, projector=True).key != plan.key


def test_a_built_in_graphics_processor_is_budgeted_from_system_memory_not_what_it_reports():
    """An AMD APU with a 512 MB carve-out reports little; what it really uses is system memory."""
    tiny = Device("Vulkan0", "vulkan", "Invented Graphics", devices.INTEGRATED, 512, 400)
    plan = choose.recommend(MODELS, [tiny], gb(16), {tiny.key: FAST, CPU.key: SLOW})
    assert plan.model == SMALL and plan.device == tiny and plan.layers == "all"
    assert choose.room_mb(tiny, gb(16)) == choose.room_mb(CPU, gb(16))


def test_the_data_folder_is_private_when_the_engine_makes_it(tmp_path, monkeypatch):
    """Under Ubuntu's umask 002 its group could write to it, and Harbor then refused to start."""
    import os
    import stat
    from service.engine.linux import layout
    home = tmp_path / "home"
    monkeypatch.setattr(layout, "only_looking", False)
    monkeypatch.setenv("HARBOR_HOME", str(home))
    before = os.umask(0o002)
    try:
        layout.data_dir()
    finally:
        os.umask(before)
    assert stat.S_IMODE(home.stat().st_mode) == 0o700


def test_files_a_container_has_read_are_not_memory_in_use(tmp_path, monkeypatch):
    monkeypatch.delenv("HARBOR_SIMULATE_MEMORY_GB", raising=False)
    proc, sysfs = tmp_path / "proc", tmp_path / "sys"
    (proc / "self").mkdir(parents=True)
    (proc / "meminfo").write_text("MemTotal: 33554432 kB\nMemAvailable: 20971520 kB\nSwapFree: 8388608 kB\n")
    (proc / "self" / "cgroup").write_text("0::/box\n")
    folder = sysfs / "fs/cgroup/box"
    folder.mkdir(parents=True)
    for name, gigabytes in (("memory.max", 8), ("memory.current", 7), ("memory.swap.max", 1), ("memory.swap.current", 0)):
        (folder / name).write_text(f"{gigabytes * 2**30}\n")
    (folder / "memory.stat").write_text(f"anon 1\nfile {6 * 2**30}\nactive_file 1\ninactive_file {5 * 2**30}\n")
    assert memory.read(proc, sysfs) == Memory(8192, 6144, 1024)


def test_only_a_little_swap_counts_as_room():
    assert Memory(8192, 1000).usable_mb == 1000
    assert Memory(8192, 1000, 800).usable_mb == 1400
    assert Memory(8192, 1000, 64000).usable_mb == 1000 + memory.SWAP_COUNTED_MB


def test_what_is_offered_can_also_load_beside_a_desktop_with_a_browser():
    """The offer and the refusal before a load use the same sums (runtime._fitted)."""
    offered = set()
    for total in range(4000, 34000, 100):
        now = Memory(total, max(0, total - choose.SYSTEM_RESERVE_MB))
        for found in ([], [BUILT_IN], [card(2048)], [card(8192)]):
            for speeds in ({}, {CPU.key: FAST, BUILT_IN.key: FAST}):
                plan = choose.recommend(MODELS, found, now, speeds)
                if plan is None:
                    continue
                offered.add(plan.model)
                model = next(model for model in MODELS if model.id == plan.model)
                text = choose.replace(plan, projector=False, projector_on_device=False)
                assert choose.system_need_mb(model, text) + choose.live_reserve_mb(now) <= now.usable_mb, (total, plan)
    assert offered == {SMALL, LARGE}
    assert choose.fits(MODELS[0], CPU, Memory(7100, 0)) and not choose.fits(MODELS[-1], CPU, Memory(7100, 0))
