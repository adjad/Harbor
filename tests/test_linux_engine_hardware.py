"""The owner's hardware, and the low end Harbor must stay usable on, as a table.

Each machine is the engine's own device listing (`llama-server -lv 5 --list-devices`, in the
pinned build's words, with invented free sizes), read by devices.parse, then given to the same
choose.recommend and choose.ladder the engine uses. Memory is what /proc/meminfo reports for that
much RAM. Pure: nothing is started.

| Machine                                 | Device chosen            | Model | Context | Picture reader      |
|-----------------------------------------|--------------------------|-------|---------|---------------------|
| RX 7900 XT 20 GB + 64 GB (+ Ryzen iGPU) | the 7900 XT, all layers  | E4B   | 32,768  | on the card         |
| Intel iGPU + 16 GB, not yet measured    | processor                | E2B   | 16,384  | loaded when needed  |
| Intel iGPU + 16 GB, measured faster     | the iGPU, all layers     | E2B   | 16,384  | loaded when needed  |
| AMD APU (512 MB carve-out) + 16 GB      | the APU once measured    | E2B   | 16,384  | loaded when needed  |
| RTX 3060 12 GB, NVIDIA driver + pack    | CUDA0                    | E4B   | 32,768  | on the card         |
| RTX 3060 12 GB, no NVIDIA driver (NVK)  | Vulkan0                  | E4B   | 32,768  | on the card         |
| GTX 1650 4 GB + 16 GB                   | the card                 | E2B   | 16,384  | loaded when needed  |
| Intel Arc A770 16 GB + 32 GB            | the card                 | E4B   | 32,768  | on the card         |
| No graphics, no AVX2, 16 GB DDR3        | processor (sandybridge)  | E2B   | 16,384  | loaded when needed  |
| No graphics, no AVX2, 8 GB DDR3         | processor (sse42)        | E2B   | 16,384  | loaded when needed  |
"""
from __future__ import annotations

import signal
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from service.engine.linux import choose, cuda, devices, layout, process
from service.engine.linux.choose import Speed
from service.engine.linux.devices import CPU
from service.engine.linux.memory import Memory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux" / "packaging"))
import engine_files  # noqa: E402

MODELS = layout.lock().models
E2B, E4B = (model.id for model in MODELS)
FAST, SLOW = Speed(1200, 45), Speed(120, 12)
GB = 1024


def listing(*cards: tuple[str, str, str, int, int, int | None]) -> str:
    """The engine's own words for (prefix+index, name, driver, total MiB, free MiB, uma)."""
    log, lines = [], ["Available devices:"]
    for index, (device, name, driver, total, free, uma) in enumerate(cards):
        if uma is not None:
            log.append(f"ggml_vulkan: {device.removeprefix('Vulkan')} = {name} ({driver}) | uma: {uma} | fp16: 1 "
                       f"| bf16: 0 | warp size: 64 | shared memory: 65536 | int dot: 1 | matrix cores: none")
        lines.append(f"  {device}: {name} ({total} MiB, {free} MiB free)")
    return "\n".join([*log, *lines]) + "\n"


RX_7900_XT = ("Vulkan1", "AMD Radeon RX 7900 XT (RADV NAVI31)", "radv", 20464, 19900, 0)
RYZEN_IGPU = ("Vulkan0", "AMD Radeon Graphics (RADV RAPHAEL_MENDOCINO)", "radv", 32768, 30000, 1)
UHD_770 = ("Vulkan0", "Intel(R) UHD Graphics 770 (ADL-S GT1)", "Intel open-source Mesa driver", 7900, 7900, 1)
APU_780M = ("Vulkan0", "AMD Radeon 780M Graphics (RADV PHOENIX)", "radv", 512, 400, 1)
RTX_CUDA = ("CUDA0", "NVIDIA GeForce RTX 3060", "", 12288, 11800, None)
RTX_VULKAN = ("Vulkan0", "NVIDIA GeForce RTX 3060", "NVIDIA", 12288, 11800, 0)
RTX_NVK = ("Vulkan0", "NVIDIA GeForce RTX 3060 (NVK GA106)", "NVK", 12288, 11800, 0)
GTX_1650 = ("Vulkan0", "NVIDIA GeForce GTX 1650 (NVK TU117)", "NVK", 4096, 3900, 0)
ARC_A770 = ("Vulkan0", "Intel(R) Arc(tm) A770 Graphics (DG2)", "Intel open-source Mesa driver", 16288, 16000, 0)

# MemTotal for that much RAM: a little less than it, and less again for a built-in graphics
# processor's carve-out.
RAM_64, RAM_32, RAM_16, RAM_16_APU, RAM_8 = Memory(63_400, 55_000), Memory(31_700, 24_000), \
    Memory(15_800, 10_500), Memory(15_300, 10_000), Memory(7_800, 5_000)


MACHINES = [
    # name, listing, memory, speeds by device id, model, device id, layers, context, pictures on device
    ("RX 7900 XT + 64 GB", [RYZEN_IGPU, RX_7900_XT], RAM_64, {}, E4B, "Vulkan1", "all", choose.LONG_CONTEXT, True),
    ("Intel iGPU + 16 GB, unmeasured", [UHD_770], RAM_16, {}, E2B, "none", "0", choose.CONTEXT, False),
    ("Intel iGPU + 16 GB, measured", [UHD_770], RAM_16, {"Vulkan0": FAST, "none": SLOW}, E2B, "Vulkan0", "all",
     choose.CONTEXT, False),
    ("AMD APU + 16 GB, measured", [APU_780M], RAM_16_APU, {"Vulkan0": FAST, "none": SLOW}, E2B, "Vulkan0", "all",
     choose.CONTEXT, False),
    ("RTX 3060, CUDA pack", [RTX_CUDA, RTX_VULKAN], RAM_32, {}, E4B, "CUDA0", "all", choose.LONG_CONTEXT, True),
    ("RTX 3060, no NVIDIA driver", [RTX_NVK], RAM_32, {}, E4B, "Vulkan0", "all", choose.LONG_CONTEXT, True),
    ("GTX 1650 4 GB + 16 GB", [GTX_1650], RAM_16, {}, E2B, "Vulkan0", "all", choose.CONTEXT, False),
    ("Arc A770 + 32 GB", [ARC_A770], RAM_32, {}, E4B, "Vulkan0", "all", choose.LONG_CONTEXT, True),
    ("CPU only, 16 GB DDR3", [], RAM_16, {}, E2B, "none", "0", choose.CONTEXT, False),
    ("CPU only, 8 GB DDR3", [], RAM_8, {}, E2B, "none", "0", choose.CONTEXT, False),
]


def found(cards) -> list[devices.Device]:
    return devices.parse(listing(*cards))


@pytest.mark.parametrize("name, cards, memory, speeds, model, device, layers, context, on_device",
                         MACHINES, ids=[row[0] for row in MACHINES])
def test_each_machine_gets_its_tier(name, cards, memory, speeds, model, device, layers, context, on_device):
    here = found(cards)
    by_id = {d.id: d.key for d in (*here, CPU)}
    plan = choose.recommend(MODELS, here, memory, {by_id[d]: speed for d, speed in speeds.items()})
    assert (plan.model, plan.device.id, plan.layers, plan.context) == (model, device, layers, context), name
    assert plan.projector_on_device is on_device, name
    # What is offered is also the first thing the engine starts, with what is installed.
    first = choose.ladder(MODELS, {E2B, E4B}, here, memory, {by_id[d]: s for d, s in speeds.items()})[0]
    assert (first.model, first.device.id) == (model, device), name


@pytest.mark.parametrize("cards, kinds", [
    ([RYZEN_IGPU, RX_7900_XT], ["integrated", "discrete"]),
    ([UHD_770], ["integrated"]), ([APU_780M], ["integrated"]), ([ARC_A770], ["discrete"]),
    ([RTX_CUDA, RTX_VULKAN], ["discrete", "discrete"]), ([RTX_NVK], ["discrete"]),
])
def test_every_vendor_is_read_as_the_kind_of_device_it_is(cards, kinds):
    assert [d.kind for d in found(cards)] == kinds


def test_a_software_driver_is_never_a_graphics_device():
    lavapipe = ("Vulkan0", "llvmpipe (LLVM 19.1.1, 256 bits)", "llvmpipe", 15800, 15800, 1)
    assert found([lavapipe]) == []


def test_built_in_graphics_are_budgeted_from_system_memory_not_reported_memory():
    """The APU reports 512 MB (its carve-out); the Ryzen iGPU reports 32 GB (every heap added up)."""
    apu, igpu = found([APU_780M])[0], found([RYZEN_IGPU])[0]
    assert choose.room_mb(apu, RAM_16_APU) == choose.room_mb(CPU, RAM_16_APU) > 0
    assert choose.room_mb(igpu, RAM_16) == choose.room_mb(CPU, RAM_16) < igpu.total_mb
    assert choose.room_mb(apu, RAM_16_APU, now=True) == choose.system_room_mb(RAM_16_APU, now=True)


@pytest.mark.parametrize("memory", [RAM_16, RAM_16_APU])
def test_sixteen_gigabytes_shared_keeps_the_smaller_model_however_fast(memory):
    igpu = found([UHD_770])[0]
    plan = choose.recommend(MODELS, [igpu], memory, {igpu.key: Speed(5000, 200), CPU.key: SLOW})
    assert plan.model == E2B and not plan.projector


@pytest.mark.parametrize("memory", [RAM_16, RAM_16_APU, RAM_8])
def test_a_low_end_machine_keeps_room_for_the_desktop(memory):
    """Offered with a desktop and a browser open (SYSTEM_RESERVE_MB in use), the model still leaves
    the live reserve free."""
    plan = choose.recommend(MODELS, found([UHD_770]), memory, {})
    model = layout.lock().model(plan.model)
    with_browser = memory.total_mb - choose.SYSTEM_RESERVE_MB
    assert choose.system_need_mb(model, plan) + choose.live_reserve_mb(memory) <= with_browser


@pytest.mark.parametrize("total, reserve", [(7_800, 512), (15_800, 987), (31_700, 1981), (63_400, 2048)])
def test_the_live_reserve(total, reserve):
    assert choose.live_reserve_mb(Memory(total, 0)) == reserve


@pytest.mark.parametrize("free, loads", [(10_000, True), (4_100, True), (3_900, False), (3_000, False)])
def test_a_load_is_refused_when_it_would_take_the_last_free_memory(free, loads):
    """E2B on the processor needs about 3 GB; on 16 GB a load must leave about 1 GB free beside it."""
    plan = choose.Plan(E2B, CPU)
    need = choose.system_need_mb(layout.lock().model(E2B), plan)
    assert (need <= choose.system_room_mb(Memory(15_800, free), now=True)) is loads


# -- NVIDIA: CUDA when the driver allows it, else Vulkan --------------------------------------

def _driver(root: Path, version: str | None) -> Path:
    if version:
        (root / "sys/module/nvidia").mkdir(parents=True)
        (root / "sys/module/nvidia/version").write_text(version + "\n")
    return root


@pytest.mark.parametrize("version, offered", [(None, False), ("535.183.01", False), ("570.26", True),
                                               ("580.82.07", True)])
def test_the_cuda_engine_is_offered_only_with_a_new_enough_nvidia_driver(tmp_path, version, offered):
    assert (cuda.available(_driver(tmp_path, version), "x86_64") == "") is offered


def test_without_the_cuda_engine_an_nvidia_card_runs_on_vulkan():
    plan = choose.recommend(MODELS, found([RTX_VULKAN]), RAM_32)
    assert plan.device.backend == "vulkan" and plan.model == E4B


# -- older processors -------------------------------------------------------------------------

PROCESSORS = [
    # what it has, the variant the engine loads
    ("Core 2 / Phenom II (x86-64 only)", set(), "x64"),
    ("Nehalem / Westmere (SSE4.2, no AVX)", {"SSE42"}, "sse42"),
    ("Sandy Bridge, DDR3 (AVX, no AVX2)", {"SSE42", "AVX"}, "sandybridge"),
    ("Bulldozer (AVX, FMA4 only, no F16C)", {"SSE42", "AVX"}, "sandybridge"),
    ("Ivy Bridge (AVX, F16C)", {"SSE42", "AVX", "F16C"}, "ivybridge"),
    ("Piledriver (AVX, F16C, FMA, no AVX2)", {"SSE42", "AVX", "F16C", "FMA"}, "piledriver"),
    ("Haswell to Raptor Lake without AVX-512", {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2"}, "haswell"),
    ("Alder Lake (AVX-VNNI)", {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX_VNNI"}, "alderlake"),
    ("Skylake-X (AVX-512)", {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512"}, "skylakex"),
    ("Zen 4 (AVX-512 with VBMI, VNNI, BF16)",
     {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512", "AVX512_VBMI", "AVX512_VNNI", "AVX512_BF16"}, "zen4"),
]


@pytest.mark.parametrize("name, has, variant", PROCESSORS, ids=[row[0] for row in PROCESSORS])
def test_every_processor_has_a_variant_it_can_run(name, has, variant):
    assert engine_files.x86_variant(has) == variant
    assert engine_files.X86_NEEDS[variant] <= has
    assert f"libggml-cpu-{variant}.so" in engine_files.PROCESSORS["x86_64"]


def test_the_package_and_the_cuda_engine_ship_the_same_processor_variants():
    shipped = engine_files.PROCESSORS["x86_64"]
    assert shipped == {f"libggml-cpu-{name}.so" for name in engine_files.X86_NEEDS}
    assert {name for name in cuda._NEEDED if name.startswith("libggml-cpu-")} == shipped


def test_an_illegal_instruction_says_so():
    ended = SimpleNamespace(process=SimpleNamespace(returncode=-signal.SIGILL))
    assert "lacks an instruction" in process.Child.how_it_ended(ended)
