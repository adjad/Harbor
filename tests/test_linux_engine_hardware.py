"""Device, model, layer split and context over a grid of computers, not a list of named ones.

Dimensions: system memory (6 to 64 GB, as /proc/meminfo reports it), a separate card's memory (2 to
24 GB) from every vendor and driver Harbor meets (AMD on RADV, Intel Arc on ANV, NVIDIA on its own
driver, on NVK and on CUDA), built-in graphics that share system memory (Intel, an AMD APU with a
small carve-out), each unmeasured, measured slow or measured fast, and the processor. Each machine
is read through devices.parse from the engine's own listing, then given to the same
choose.recommend and choose.ladder the engine uses. Every cell is checked against rules that hold
for any computer; a few anchors pin the machines the owner named. Pure: nothing is started.
"""
from __future__ import annotations

import itertools
import json
import signal
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from service.engine.linux import choose, cuda, devices, layout, process, state
from service.engine.linux.choose import CONTEXT, CONTEXT_STEPS, Choice, Plan, Speed
from service.engine.linux.devices import CPU, CPU_KIND, DISCRETE
from service.engine.linux.memory import Memory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux" / "packaging"))
import engine_files  # noqa: E402

MODELS = layout.lock().models
BY_SIZE = sorted(MODELS, key=lambda model: model.file.size)
SMALLEST, LARGEST = BY_SIZE[0], BY_SIZE[-1]
FAST, SLOW = Speed(1200, 45), Speed(120, 12)

RAM_GB = (6, 8, 12, 16, 24, 32, 64)
VRAM_GB = (2, 4, 6, 8, 12, 16, 20, 24)
# (listing prefix, name, driver line or None for CUDA): one card of each kind Harbor meets.
VENDORS = {
    "amd-radv": ("Vulkan", "AMD Radeon RX 7900 XT (RADV NAVI31)", "radv"),
    "intel-arc": ("Vulkan", "Intel(R) Arc(tm) A770 Graphics (DG2)", "Intel open-source Mesa driver"),
    "nvidia-vulkan": ("Vulkan", "NVIDIA GeForce RTX 3060", "NVIDIA"),
    "nvidia-nvk": ("Vulkan", "NVIDIA GeForce RTX 3060 (NVK GA106)", "NVK"),
    "nvidia-cuda": ("CUDA", "NVIDIA GeForce RTX 3060", None),
}
BUILT_IN = {
    "intel-igpu": ("Intel(R) UHD Graphics 770 (ADL-S GT1)", "Intel open-source Mesa driver", 7900),
    "amd-apu": ("AMD Radeon 780M Graphics (RADV PHOENIX)", "radv", 512),         # reports its carve-out
}


def ram(gb: int) -> Memory:
    """What a computer sold with `gb` reports: a little less, and about 70% of it free."""
    total = int(gb * 1024 * 0.97)
    return Memory(total, int(total * 0.7))


def listing(cards: list[tuple[str, str, str | None, int, bool]]) -> str:
    """The engine's own words for (prefix, name, driver, MiB, built in)."""
    log, lines, index = [], ["Available devices:"], {"Vulkan": 0, "CUDA": 0}
    for prefix, name, driver, mib, built_in in cards:
        number = index[prefix]
        index[prefix] += 1
        if driver is not None:
            log.append(f"ggml_vulkan: {number} = {name} ({driver}) | uma: {int(built_in)} | fp16: 1 | bf16: 0")
        lines.append(f"  {prefix}{number}: {name} ({mib} MiB, {max(0, mib - 300)} MiB free)")
    return "\n".join([*log, *lines]) + "\n"


def card(vendor: str, gb: int) -> devices.Device:
    prefix, name, driver = VENDORS[vendor]
    return devices.parse(listing([(prefix, name, driver, gb * 1024, False)]))[0]


def built_in(kind: str) -> devices.Device:
    name, driver, mib = BUILT_IN[kind]
    return devices.parse(listing([("Vulkan", name, driver, mib, True)]))[0]


def model(model_id: str):
    return next(entry for entry in MODELS if entry.id == model_id)


def outcome(plan: Plan | None):
    return None if plan is None else (plan.model, plan.layers, plan.context, plan.projector, plan.projector_on_device)


def check_plan(plan: Plan, memory: Memory, strict: bool = True) -> None:
    """What holds for any plan on any computer. Not `strict`: one the person chose or the only one
    downloaded, which only has to fit."""
    entry = model(plan.model)
    # It leaves the desktop, a browser and the live reserve their memory.
    assert choose.system_need_mb(entry, plan) <= choose.system_room_mb(memory)
    assert plan.context in CONTEXT_STEPS and plan.context <= entry.shape.context_max
    if plan.context > CONTEXT and plan.layers in ("all", "0"):
        # More context only with the extra attention memory within half of what the model leaves.
        if plan.device.kind == DISCRETE:
            left = choose.room_mb(plan.device, memory) - choose.working_mb(entry, CONTEXT)
        else:
            left = choose.system_room_mb(memory) - choose.working_mb(entry, CONTEXT) - choose.CACHE_FLOOR_MB \
                - (choose.projector_mb(entry) if plan.projector else 0)
        assert choose.kv_mb(entry, plan.context) - choose.kv_mb(entry, CONTEXT) <= left / 2
    if plan.device.kind == CPU_KIND:
        assert plan.layers == "0" and not plan.projector_on_device
    elif plan.device.kind == DISCRETE and plan.layers == "all":
        on_card = choose.working_mb(entry, plan.context) + (choose.projector_mb(entry) if plan.projector_on_device else 0)
        assert on_card <= choose.room_mb(plan.device, memory)
    elif plan.device.kind == DISCRETE:
        layers = int(plan.layers)
        assert choose.CARD_SHARE_MIN * entry.shape.layers <= layers < entry.shape.layers
        assert layers * choose.layer_mb(entry, plan.context) + choose._SCRATCH_MB <= choose.room_mb(plan.device, memory)
        assert not plan.projector_on_device
    else:                                                   # built-in graphics: shared memory
        assert plan.layers == "all" and not plan.projector_on_device
    if plan.model != SMALLEST.id and plan.device.kind != DISCRETE and strict:
        # A larger model on shared memory leaves the desktop most of it.
        assert choose.footprint_mb(entry, CONTEXT) <= choose.SHARED_SHARE * memory.total_mb
    if plan.projector and plan.device.kind != DISCRETE and strict:
        assert choose.footprint_mb(entry, CONTEXT) + choose.projector_mb(entry) <= choose.SHARED_SHARE * memory.total_mb


# -- separate cards ------------------------------------------------------------------------------

@pytest.mark.parametrize("gb", RAM_GB)
@pytest.mark.parametrize("vram", VRAM_GB)
def test_every_card_on_every_memory_size(gb, vram):
    memory = ram(gb)
    results = {}
    for vendor in VENDORS:
        found = [card(vendor, vram)]
        plan = choose.recommend(MODELS, found, memory)
        assert plan is not None and plan.device.kind == DISCRETE, (vendor, vram, gb)
        check_plan(plan, memory)
        for step in choose.ladder(MODELS, {entry.id for entry in MODELS}, found, memory):
            check_plan(step, memory)
        results[vendor] = outcome(plan)
    # Nothing depends on whose card it is: only on its memory and the computer's.
    assert len(set(results.values())) == 1, results


@pytest.mark.parametrize("gb", RAM_GB)
def test_a_larger_card_never_gets_less(gb):
    """In 16 MB steps from 1.5 to 25 GB: never a smaller model, never fewer layers on the card, and
    for the same model never less context (the picture reader yields its place on the card first).
    A larger model may start at less context: that is the model growing, not the room shrinking."""
    rank = lambda plan: (model(plan.model).file.size, plan.layers == "all",  # noqa: E731
                         int(plan.layers) if plan.layers.isdigit() else 0, plan.context)
    found = []
    for mib in range(1536, 25 * 1024, 16):
        plan = choose.recommend(MODELS, [_card_mib(mib)], ram(gb))
        if plan is None:                # too small a card, and too little memory for the processor
            found.append((0, False, 0, 0))
            continue
        check_plan(plan, ram(gb))
        found.append(rank(plan))
    assert found == sorted(found)


@pytest.mark.parametrize("vram", VRAM_GB)
def test_more_system_memory_never_gets_less_beside_a_card(vram):
    found = [outcome(choose.recommend(MODELS, [card("amd-radv", vram)], ram(gb))) for gb in RAM_GB]
    sizes = [model(entry[0]).file.size for entry in found]
    assert sizes == sorted(sizes) and [entry[2] for entry in found] == sorted(entry[2] for entry in found)


def test_a_card_too_small_for_the_whole_model_shares_it_with_the_processor():
    plan = choose.recommend(MODELS, [card("nvidia-nvk", 2)], ram(16))
    layers = int(plan.layers)
    assert plan.model == SMALLEST.id and 0 < layers < SMALLEST.shape.layers
    # The layers left here are counted in what the processor's side needs.
    whole = choose.replace(plan, layers="all")
    assert choose.system_need_mb(SMALLEST, plan) > choose.system_need_mb(SMALLEST, whole)


def test_a_model_harbor_wouldnt_choose_still_runs_when_it_is_the_only_one_here():
    plans = choose.ladder(MODELS, {LARGEST.id}, [], ram(16))
    assert plans and plans[0].model == LARGEST.id and plans[0].device is CPU
    for plan in plans:
        assert choose.system_need_mb(LARGEST, plan) <= choose.system_room_mb(ram(16))


def _card_mib(mib: int) -> devices.Device:
    return devices.parse(listing([("Vulkan", *VENDORS["amd-radv"][1:], mib, False)]))[0]


def test_a_card_with_room_for_too_few_layers_is_left_to_the_processor():
    share = choose.CARD_SHARE_MIN * SMALLEST.shape.layers
    holds = lambda mib: int((mib - choose.CARD_RESERVE_MB - choose._SCRATCH_MB)  # noqa: E731
                            // choose.layer_mb(SMALLEST, CONTEXT))
    few = next(mib for mib in range(1300, 4000, 16) if 0 < holds(mib) < share)
    enough = next(mib for mib in range(few, 4000, 16) if holds(mib) >= share)
    assert choose._split(SMALLEST, _card_mib(few), ram(16)) is None
    assert choose.recommend(MODELS, [_card_mib(few)], ram(16)).device is CPU
    # Unless the person chose that model there: then a few layers are better than none.
    assert choose._split(SMALLEST, _card_mib(few), ram(16), chosen=True).layers == str(holds(few))
    assert choose.recommend(MODELS, [_card_mib(enough)], ram(16)).layers == str(holds(enough))


@pytest.mark.parametrize("gb", [16, 64])
def test_a_reader_kept_in_system_memory_costs_the_card_no_context(gb):
    """On a card with no room for the picture reader, keeping it loaded in system memory leaves
    the card's context as it is without it."""
    found = card("amd-radv", 4)
    plan = choose.recommend(MODELS, [found], ram(gb))
    assert plan.projector and not plan.projector_on_device
    assert plan.context == choose._context(model(plan.model), MODELS, found, ram(gb), None, 0)


# -- shared memory -------------------------------------------------------------------------------

SPEEDS = {"unmeasured": None, "slow": SLOW, "fast": FAST}
PROCESSOR = Speed(300, 20)          # between the two, for the processor beside built-in graphics


@pytest.mark.parametrize("gb", RAM_GB)
@pytest.mark.parametrize("kind", [*BUILT_IN, "processor"])
@pytest.mark.parametrize("pace", SPEEDS)
def test_shared_memory_on_every_memory_size(gb, kind, pace):
    memory, speed = ram(gb), SPEEDS[pace]
    found = [] if kind == "processor" else [built_in(kind)]
    device_key = CPU.key if kind == "processor" else found[0].key
    speeds = {} if speed is None else {device_key: speed, **({} if kind == "processor" else {CPU.key: PROCESSOR})}
    plan = choose.recommend(MODELS, found, memory, speeds)
    if memory.total_mb < choose.floor_mb(MODELS):
        assert plan is None
        return
    assert plan is not None
    check_plan(plan, memory)
    # A built-in graphics processor is used once measured faster than the processor, never before.
    assert (plan.device.kind != CPU_KIND) == (kind != "processor" and pace == "fast")
    # The larger model needs a measured pace that keeps a turn comfortable.
    if plan.model != SMALLEST.id:
        pace_here = choose.speed_for(model(plan.model), MODELS, speed)
        assert pace_here is not None and pace_here.turn_seconds <= choose.COMFORTABLE_TURN_S
    for step in choose.ladder(MODELS, {entry.id for entry in MODELS}, found, memory, speeds):
        check_plan(step, memory)


@pytest.mark.parametrize("kind", BUILT_IN)
def test_built_in_graphics_are_budgeted_from_system_memory_whatever_they_report(kind):
    found = built_in(kind)
    for gb in RAM_GB:
        assert choose.room_mb(found, ram(gb)) == choose.room_mb(CPU, ram(gb))


def test_the_context_grows_with_what_is_left_and_with_the_pace_to_read_it():
    igpu = built_in("intel-igpu")
    small = [choose.recommend(MODELS, [igpu], ram(gb), {igpu.key: FAST, CPU.key: SLOW}) for gb in RAM_GB[1:]]
    assert all(plan.context >= CONTEXT for plan in small)
    # Unmeasured, or too slow to read more in time: the least context.
    assert choose.recommend(MODELS, [], ram(64)).context == CONTEXT
    assert choose.recommend(MODELS, [], ram(64), {CPU.key: SLOW}).context == CONTEXT
    roomy = choose.recommend(MODELS, [card("amd-radv", 20)], ram(64))
    assert roomy.context == min(CONTEXT_STEPS[-1], LARGEST.shape.context_max)


# -- the floor -----------------------------------------------------------------------------------

def test_the_floor_is_where_the_smallest_model_stops_fitting():
    floor = choose.floor_mb(MODELS)
    assert choose.fits(SMALLEST, CPU, Memory(floor, floor))
    assert not choose.fits(SMALLEST, CPU, Memory(floor - 256, floor - 256))
    assert 6 * 1024 < floor <= 8 * 1024 * 0.97          # a computer sold with 8 GB still runs locally


def test_below_the_floor_the_answer_says_what_it_has_and_needs():
    from service.engine.linux import runtime
    text = runtime.no_room_text(ram(6))
    assert "This computer has 5.8 GB of memory" in text and "about 7 GB" in text and "cloud provider" in text


# -- loading: less context before less of anything else ------------------------------------------

def test_a_load_with_less_free_memory_steps_the_context_down():
    plan = choose.recommend(MODELS, [card("amd-radv", 20)], ram(64))
    ways = choose.smaller_contexts(plan)
    assert [way.context for way in ways] == sorted((step for step in CONTEXT_STEPS if step <= plan.context),
                                                   reverse=True)
    assert {way.key for way in ways} == {plan.key}       # failures are counted against one way


@pytest.mark.parametrize("free, loads", [(10_000, True), (4_100, True), (3_900, False), (3_000, False)])
def test_a_load_is_refused_when_it_would_take_the_last_free_memory(free, loads):
    """The smallest model on the processor needs about 3 GB; on 16 GB a load must leave about 1 GB
    free beside it."""
    plan = Plan(SMALLEST.id, CPU)
    need = choose.system_need_mb(SMALLEST, plan)
    assert (need <= choose.system_room_mb(Memory(15_800, free), now=True)) is loads


@pytest.mark.parametrize("total, reserve", [(7_800, 512), (15_800, 987), (31_700, 1981), (63_400, 2048)])
def test_the_live_reserve(total, reserve):
    assert choose.live_reserve_mb(Memory(total, 0)) == reserve


# -- the person's own choice ---------------------------------------------------------------------

def test_a_layer_split_and_a_context_can_be_set_by_hand():
    found = [card("amd-radv", 8)]
    every = {entry.id for entry in MODELS}
    chosen = choose.ladder(MODELS, every, found, ram(32), choice=Choice(layers="20", context=65536))
    on_card = [plan for plan in chosen if plan.device.kind == DISCRETE]
    assert on_card and all(plan.layers == "20" and plan.context == 65536 for plan in on_card)
    # Fewer layers on the card than Harbor would put there: the rest is counted here, so the
    # memory guard still stops a load that wouldn't leave the desktop its share.
    whole = [choose.replace(plan, layers="all") for plan in on_card]
    assert all(choose.system_need_mb(model(plan.model), plan) > choose.system_need_mb(model(plan.model), full)
               for plan, full in zip(on_card, whole))
    assert all(plan.layers == "0" for plan in chosen if plan.device.kind == CPU_KIND)
    # More layers than the model has means all of them; a context past what it was trained for, the most.
    big = choose.ladder(MODELS, every, [card("amd-radv", 24)], ram(32), choice=Choice(layers="999", context=1048576))[0]
    assert big.layers == "all" and big.context == model(big.model).shape.context_max
    assert choose.ladder(MODELS, every, found, ram(32), choice=Choice(device=CPU.key))[0].device is CPU


def test_the_config_file_wins_over_settings_and_bad_values_are_ignored(tmp_path):
    config = tmp_path / "engine.json"
    kept = state.State(tmp_path / "linux.json", config)
    kept.choose(model=SMALLEST.id, layers="10", context=32768)
    assert kept.choice() == Choice(model=SMALLEST.id, layers="10", context=32768)
    config.write_text(json.dumps({"device": "cpu:CPU", "layers": 12, "context": 65536}))
    assert kept.choice() == Choice(model=SMALLEST.id, device="cpu:CPU", layers="12", context=65536)
    assert kept.set_by_file() == (["context", "device", "layers"], [])
    config.write_text(json.dumps({"layers": "most", "context": 1000, "speed": 3, "model": LARGEST.id}))
    assert kept.choice() == Choice(model=LARGEST.id, layers="10", context=32768)
    assert kept.set_by_file() == (["model"], ["layers", "context", "speed"])
    config.write_text("{not json")
    assert kept.choice().layers == "10" and kept.set_by_file() == ([], ["the file"])
    # Settings are kept across a restart; the file is read each time.
    again = state.State(tmp_path / "linux.json", tmp_path / "absent.json")
    assert again.choice() == Choice(model=SMALLEST.id, layers="10", context=32768)


def _lock_module():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
    from harbor_shell import lock
    return lock


@pytest.mark.parametrize("change", [
    lambda entry: entry.pop("shape"), lambda entry: entry["shape"].pop("layers"),
    lambda entry: entry["shape"].update(layers=0), lambda entry: entry["shape"].update(kv_mb_per_1k="6"),
    lambda entry: entry["shape"].update(context_max=8192), lambda entry: entry["shape"].update(lookup_mb=10**6),
    lambda entry: entry["shape"].update(extra=1)],
    ids=["missing", "no-layers", "no-layers-at-all", "text", "shorter-than-default", "table-larger-than-file", "extra"])
def test_the_lock_refuses_a_chat_model_without_a_sound_shape(change):
    lock = _lock_module()
    doc = json.loads((Path(__file__).resolve().parents[1] / "linux" / "engine.lock.json").read_text())
    lock.validate(json.loads(json.dumps(doc)))
    change(doc["models"][-1])
    with pytest.raises(lock.LockError):
        lock.validate(doc)


@pytest.mark.parametrize("value", ["²", "①", "٣", "1²", "Ⅻ", " 12", "12 ", "+12", "-1", "1000", 1000, -1, True, 12.0])
def test_only_plain_numbers_are_layers(value):
    assert state.layers_value(value) is None


def test_a_bad_value_in_the_config_file_is_named_and_the_rest_still_counts(tmp_path):
    config = tmp_path / "engine.json"
    kept = state.State(tmp_path / "linux.json", config)
    config.write_text(json.dumps({"layers": "²", "context": 65536}), encoding="utf-8")
    assert kept.choice() == Choice(context=65536)
    assert kept.set_by_file() == (["context"], ["layers"])
    # Everything that reads the choice still works: a model is still planned.
    assert choose.ladder(MODELS, {SMALLEST.id}, [], ram(16), choice=kept.choice())


def test_the_config_file_is_read_only_when_it_is_a_small_regular_file(tmp_path, monkeypatch):
    import os
    config = tmp_path / "engine.json"
    config.write_text(json.dumps({"layers": 12}) + " " * (state.CONFIG_MOST_BYTES + 1))
    # Too big: refused before it is opened, and the read is capped too, in case it grew since.
    opened = []
    real_parse = state._parse_config
    monkeypatch.setattr(state, "_parse_config", lambda path: opened.append(path) or real_parse(path))
    assert state.read_config(config) == ({}, ["the file"]) and opened == []
    assert real_parse(config) == ({}, ["the file"])
    monkeypatch.undo()
    config.unlink()
    os.mkfifo(config)                   # read, it would wait for a writer forever
    import threading
    answer = []
    reader = threading.Thread(target=lambda: answer.append(state.read_config(config)), daemon=True)
    reader.start()
    reader.join(5)
    if reader.is_alive():               # it opened the pipe: free it, so the failure doesn't hang the run
        with open(config, "w"):
            pass
        reader.join(5)
        pytest.fail("read_config opened a named pipe")
    assert answer == [({}, ["the file"])]
    # A pipe swapped in after the first check: opened without waiting and refused once open.
    swapped = threading.Thread(target=lambda: answer.append(real_parse(config)), daemon=True)
    swapped.start()
    swapped.join(5)
    if swapped.is_alive():
        with open(config, "w"):
            pass
        swapped.join(5)
        pytest.fail("the config file's open waited on a named pipe")
    assert answer[-1] == ({}, ["the file"])
    config.unlink()
    config.write_text(json.dumps({"layers": 12}))
    parsed = []
    real = state._parse_config
    monkeypatch.setattr(state, "_parse_config", lambda path: parsed.append(path) or real(path))
    assert state.read_config(config)[0] == {"layers": "12"} and state.read_config(config)[0] == {"layers": "12"}
    assert len(parsed) == 1             # unchanged: not read again
    config.write_text(json.dumps({"layers": 20}))
    os.utime(config, ns=(1, 1))
    assert state.read_config(config)[0] == {"layers": "20"} and len(parsed) == 2


@pytest.mark.parametrize("vram", [2, 4, 6, 8])
@pytest.mark.parametrize("gb", [8, 16, 32])
@pytest.mark.parametrize("choice", [Choice(layers="all"), Choice(model=LARGEST.id, layers="all"),
                                    Choice(context=131072), Choice(layers="30", context=131072),
                                    Choice(model=LARGEST.id, context=65536)],
                         ids=["all", "larger-all", "long", "split-long", "larger-long"])
def test_a_chosen_split_or_context_is_held_to_the_cards_free_memory(vram, gb, choice):
    found = [card("amd-radv", vram)]
    plans = choose.ladder(MODELS, {entry.id for entry in MODELS}, found, ram(gb), choice=choice)
    assert plans and plans[-1].device is CPU            # the processor is still there to fall back on
    for plan in plans:
        if plan.device.kind == DISCRETE:
            assert choose.card_part_mb(model(plan.model), plan) <= choose.room_mb(plan.device, ram(gb), now=True)
            assert plan.reason.startswith("Set in Settings")


@pytest.mark.parametrize("choice", [Choice(layers="all"), Choice(layers="20"), Choice(context=131072)],
                         ids=["all", "split", "long"])
def test_a_card_too_full_for_one_layer_leaves_a_choice_to_the_processor(choice):
    """Free memory below scratch plus one layer: never zero or fewer layers (a negative
    --gpu-layers can mean all of them), and the processor is next. With exactly one layer's
    room, one layer."""
    import dataclasses
    one = int(choose.layer_mb(SMALLEST, CONTEXT))
    least = choose.CARD_RESERVE_MB + choose._SCRATCH_MB + one
    for free_mb in (least - 1, least - one // 2, least - one - 1, choose.CARD_RESERVE_MB, 0):
        full = dataclasses.replace(card("amd-radv", 8), free_mb=free_mb)
        plans = choose.ladder(MODELS, {SMALLEST.id}, [full], ram(16), choice=choice)
        assert plans and all(plan.device.kind != DISCRETE for plan in plans), (free_mb, plans)
        assert plans[0].device is CPU
    full = dataclasses.replace(card("amd-radv", 8), free_mb=least)
    first = choose.ladder(MODELS, {SMALLEST.id}, [full], ram(16), choice=choice)[0]
    assert first.device.kind == DISCRETE and first.layers == "1"


def test_a_chosen_long_context_on_a_split_is_made_smaller_not_kept():
    found = [card("amd-radv", 2)]
    plan = choose.ladder(MODELS, {SMALLEST.id}, found, ram(16), choice=Choice(context=131072))[0]
    assert plan.device.kind == DISCRETE and plan.context < 131072 and "made smaller" in plan.reason


def test_the_config_file_is_under_the_persons_config_folder(tmp_path):
    assert state.config_path({"XDG_CONFIG_HOME": str(tmp_path)}) == tmp_path / "harbor" / "engine.json"
    assert state.config_path({"HOME": str(tmp_path), "XDG_CONFIG_HOME": "relative"}) == \
        tmp_path / ".config" / "harbor" / "engine.json"


# -- the machines the owner named ----------------------------------------------------------------

def test_the_owners_test_pc():
    """An RX 7900 XT (20 GB) and 64 GB, with the processor's own graphics beside it."""
    found = devices.parse(listing([("Vulkan", "AMD Radeon Graphics (RADV RAPHAEL_MENDOCINO)", "radv", 32768, True),
                                   ("Vulkan", *VENDORS["amd-radv"][1:], 20464, False)]))
    plan = choose.recommend(MODELS, found, ram(64))
    assert (plan.model, plan.device.id, plan.layers) == (LARGEST.id, "Vulkan1", "all")
    assert plan.context == min(CONTEXT_STEPS[-1], LARGEST.shape.context_max) and plan.projector_on_device


@pytest.mark.parametrize("kind", BUILT_IN)
def test_sixteen_gigabytes_with_built_in_graphics_keeps_the_smallest_model_however_fast(kind):
    found = built_in(kind)
    plan = choose.recommend(MODELS, [found], ram(16), {found.key: Speed(5000, 200), CPU.key: SLOW})
    assert plan.model == SMALLEST.id and plan.device is found and not plan.projector


def test_nvidia_uses_cuda_where_its_engine_is_installed_and_vulkan_otherwise():
    both = devices.parse(listing([("CUDA", "NVIDIA GeForce RTX 3060", None, 12288, False),
                                  ("Vulkan", "NVIDIA GeForce RTX 3060", "NVIDIA", 12288, False)]))
    assert choose.recommend(MODELS, both, ram(32)).device.backend == "cuda"
    assert choose.recommend(MODELS, both[1:], ram(32)).device.backend == "vulkan"


def _driver(root: Path, version: str | None) -> Path:
    if version:
        (root / "sys/module/nvidia").mkdir(parents=True)
        (root / "sys/module/nvidia/version").write_text(version + "\n")
    return root


@pytest.mark.parametrize("version, offered", [(None, False), ("535.183.01", False), ("570.26", True),
                                               ("580.82.07", True)])
def test_the_cuda_engine_is_offered_only_with_a_new_enough_nvidia_driver(tmp_path, version, offered):
    assert (cuda.available(_driver(tmp_path, version), "x86_64") == "") is offered


# -- devices of every vendor ---------------------------------------------------------------------

@pytest.mark.parametrize("vendor", VENDORS)
def test_every_vendors_card_is_a_card(vendor):
    assert card(vendor, 8).kind == DISCRETE


@pytest.mark.parametrize("kind", BUILT_IN)
def test_every_built_in_graphics_processor_is_built_in(kind):
    assert built_in(kind).kind == devices.INTEGRATED


def test_a_software_driver_is_never_a_graphics_device():
    assert devices.parse(listing([("Vulkan", "llvmpipe (LLVM 19.1.1, 256 bits)", "llvmpipe", 15800, True)])) == []


# -- processors ----------------------------------------------------------------------------------

FEATURES = ["SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX_VNNI", "AVX512", "AVX512_VBMI", "AVX512_VNNI",
            "AVX512_BF16", "AMX_TILE", "AMX_INT8"]
# What each feature needs before it: only these combinations are real processors.
BEFORE = {"AVX": {"SSE42"}, "F16C": {"AVX"}, "FMA": {"AVX"}, "AVX2": {"AVX"}, "BMI2": {"AVX2"},
          "AVX_VNNI": {"AVX2"}, "AVX512": {"AVX2", "FMA", "F16C", "BMI2"}, "AVX512_VBMI": {"AVX512"},
          "AVX512_VNNI": {"AVX512"}, "AVX512_BF16": {"AVX512"}, "AMX_TILE": {"AVX512"}, "AMX_INT8": {"AMX_TILE"}}
PROCESSORS = [set(combo) for size in range(len(FEATURES) + 1) for combo in itertools.combinations(FEATURES, size)
              if all(BEFORE.get(feature, set()) <= set(combo) for feature in combo)]


def test_every_processor_from_plain_x86_64_up_has_a_variant_it_can_run():
    """Every feature set a real x86-64 processor can have: the variant loaded needs none it lacks,
    and none that it could also run uses more."""
    assert len(PROCESSORS) > 50
    for has in PROCESSORS:
        variant = engine_files.x86_variant(has)
        assert engine_files.X86_NEEDS[variant] <= has, has
        assert all(len(needs) <= len(engine_files.X86_NEEDS[variant])
                   for needs in engine_files.X86_NEEDS.values() if needs <= has), has


@pytest.mark.parametrize("has, variant", [
    (set(), "x64"), ({"SSE42"}, "sse42"), ({"SSE42", "AVX"}, "sandybridge"),
    ({"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2"}, "haswell"),
    ({"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512"}, "skylakex")],
    ids=["x86-64", "sse4.2", "avx-no-avx2", "avx2", "avx-512"])
def test_each_instruction_level_the_owner_named(has, variant):
    assert engine_files.x86_variant(has) == variant


def test_the_package_and_the_cuda_engine_ship_the_same_processor_variants():
    shipped = engine_files.PROCESSORS["x86_64"]
    assert shipped == {f"libggml-cpu-{name}.so" for name in engine_files.X86_NEEDS}
    assert {name for name in cuda._NEEDED if name.startswith("libggml-cpu-")} == shipped


def test_an_illegal_instruction_says_so():
    ended = SimpleNamespace(process=SimpleNamespace(returncode=-signal.SIGILL))
    assert "lacks an instruction" in process.Child.how_it_ended(ended)
