"""Which model, device and context suit this computer. Pure rules, no reading or starting.

The person never has to know what a model or a device is: with both left on "auto" this
answers for them, and every answer has a next step down (`ladder`), ending at "connect a
cloud provider".

Sizes. Gemma 4 E2B and E4B keep a large table of per-layer embeddings that is looked up a
row at a time. llama.cpp leaves it in system memory, mapped from the file, so it costs a
graphics card nothing and little of it is ever resident. `_LOOKUP_MB` is that table at the
file's 4.5 bits a weight (vocabulary 262,144 x 256 x layers); the rest is "working" memory.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .devices import CPU, CPU_KIND, DISCRETE, INTEGRATED, Device
from .memory import Memory

MB = 2**20
_LOOKUP_MB = {"gemma-4-E2B-it-qat-q4_0": 1260, "gemma-4-E4B-it-qat-q4_0": 1512}
# Attention memory per 1,000 tokens of context, rounded up (both models use a 512-token
# window in most layers, so it stays small), and the engine's scratch buffers.
_KV_MB_PER_1K = {"gemma-4-E2B-it-qat-q4_0": 6, "gemma-4-E4B-it-qat-q4_0": 14}
_SCRATCH_MB = 700
_PROJECTOR_SCRATCH_MB = 250

# What the engine takes of system memory beside a model that is on a separate card.
_HOST_MB = 300
# Conversations read earlier, kept so that returning to one is quick: how much at most, by the
# computer's memory, and the least that still holds a whole one.
CACHE_MB, CACHE_FLOOR_MB = ((24000, 1024), (12000, 512), (0, 256)), 256

# Left for the desktop on a separate card, and for a desktop with a browser open in system
# memory. What is offered leaves this much, so that Harbor doesn't then refuse to load it.
CARD_RESERVE_MB = 500
SYSTEM_RESERVE_MB = 3500
# Free system memory that a load must leave untouched, on top of what the desktop already uses:
# what it opens next and the files it reads. A sixteenth of the memory, at least 512 MB and at most
# 2 GB (1 GB on 16 GB). Counted in what is offered and again right before every load, so a model is
# never started into the last free memory, which is how a computer freezes.
LIVE_RESERVE_MIN_MB, LIVE_RESERVE_MAX_MB = 512, 2048
# Computers sold as 8 GB report a little less; below this nothing local is offered.
LOCAL_FLOOR_MB = 7000
# The larger model on shared memory (a built-in graphics processor or the processor itself), and
# keeping the picture reader loaded there, need room for the person's other programs too: from
# 24 GB computers up, which report about 22 GB or more. A 16 GB one keeps the smaller model.
LARGE_SHARED_MB = 22000
CONTEXT, LONG_CONTEXT = 16384, 32768

# A typical question once the tools are cached: new text read, then words written.
_TURN_READ, _TURN_WRITE = 1500, 150
# The larger model runs at a little over half the smaller one's speed.
LARGE_SPEED = 0.55
COMFORTABLE_TURN_S = 15.0


@dataclass(frozen=True)
class Speed:
    read_tps: float
    write_tps: float

    @property
    def turn_seconds(self) -> float:
        return _TURN_READ / max(self.read_tps, 0.1) + _TURN_WRITE / max(self.write_tps, 0.1)

    def scaled(self, factor: float) -> "Speed":
        return Speed(self.read_tps * factor, self.write_tps * factor)


@dataclass(frozen=True)
class Plan:
    """One way to start the chat model."""
    model: str
    device: Device
    context: int = CONTEXT
    layers: str = "all"             # what --gpu-layers takes: "all", "auto" or "0"
    projector: bool = False         # keep the picture reader loaded
    projector_on_device: bool = False
    reason: str = ""
    cache_mb: int = CACHE_FLOOR_MB  # earlier conversations; not part of what makes a plan another one

    @property
    def key(self) -> str:
        return f"{self.model}|{self.device.key}|{self.layers}|{self.context}" + ("|pictures" if self.projector else "")


def working_mb(model, context: int) -> int:
    size = model.file.size // MB
    return size - _LOOKUP_MB.get(model.id, 0) + _KV_MB_PER_1K.get(model.id, 20) * context // 1024 + _SCRATCH_MB


def projector_mb(model) -> int:
    return model.projector.size // MB + _PROJECTOR_SCRATCH_MB if model.projector else 0


def cache_mb(memory: Memory) -> int:
    return next(most for total, most in CACHE_MB if memory.total_mb >= total)


def live_reserve_mb(memory: Memory) -> int:
    return max(LIVE_RESERVE_MIN_MB, min(LIVE_RESERVE_MAX_MB, memory.total_mb // 16))


def system_room_mb(memory: Memory, *, now: bool = False) -> int:
    """System memory a model may use: what is free at this moment, or what a desktop with a
    browser open can be expected to leave; less the live reserve either way."""
    free = memory.usable_mb if now else memory.total_mb - SYSTEM_RESERVE_MB
    return max(0, free - live_reserve_mb(memory))


def room_mb(device: Device, memory: Memory, *, now: bool = False) -> int:
    """What the model may use on `device`. A separate card: its own memory. Anything else shares
    system memory, and is budgeted from that alone: for a built-in graphics processor the engine
    reports the sum of every memory heap the driver lists, system memory included, which is no
    limit and can be more than the computer has (ggml_backend_vk_get_device_memory)."""
    if device.kind == DISCRETE:
        return max(0, (device.free_mb if now else device.total_mb) - CARD_RESERVE_MB)
    return system_room_mb(memory, now=now)


def system_need_mb(model, plan: Plan) -> int:
    """The system memory `plan` takes, with the smallest store of earlier conversations.
    The one sum behind both what is offered and what is refused."""
    pictures = projector_mb(model) if plan.projector else 0
    if plan.device.kind != DISCRETE:
        return working_mb(model, plan.context) + pictures + CACHE_FLOOR_MB
    here = _HOST_MB + CACHE_FLOOR_MB + (0 if plan.projector_on_device else pictures)
    if plan.layers == "all":
        return here
    # Shared: the card takes what it has free, and the rest stays here.
    return here + max(0, working_mb(model, plan.context) - room_mb(plan.device, Memory(0, 0), now=True))


def fits(model, device: Device, memory: Memory, context: int = CONTEXT, *, now: bool = False) -> bool:
    """Whether the whole model goes on `device`, without its picture reader."""
    if device.kind != DISCRETE and memory.total_mb < LOCAL_FLOOR_MB:
        return False
    plan = Plan(model.id, device, context)
    return (working_mb(model, context) <= room_mb(device, memory, now=now)
            and system_need_mb(model, plan) <= system_room_mb(memory, now=now))


def _plan(model, device: Device, memory: Memory, reason: str) -> Plan:
    context = CONTEXT
    room = room_mb(device, memory)
    if device.kind == DISCRETE and room >= working_mb(model, LONG_CONTEXT) + projector_mb(model) + 2000:
        context = LONG_CONTEXT
    spare = room - working_mb(model, context) - (0 if device.kind == DISCRETE else CACHE_FLOOR_MB)
    on_device = device.kind != CPU_KIND and spare >= projector_mb(model)
    # On a card it costs system memory nothing. Anything else shares system memory with the desktop,
    # built-in graphics included, so there it is kept loaded only where that is easy.
    keep = bool(model.projector) and ((on_device and device.kind == DISCRETE) or memory.total_mb >= LARGE_SHARED_MB)
    return Plan(model.id, device, context, "0" if device.kind == CPU_KIND else "all", keep,
                keep and on_device, reason)


def pick_device(devices: list[Device], speeds: dict[str, Speed], refused: set[str], chosen: str = "auto") -> Device:
    """The fastest device that gave right answers. Unmeasured: a separate graphics card is
    trusted, a built-in one is not yet, because many are slower than the processor."""
    usable = [device for device in devices if device.key not in refused]
    if chosen == CPU.key:
        return CPU
    if chosen != "auto":
        picked = next((device for device in usable if device.key == chosen), None)
        if picked is not None:
            return picked
    measured = [device for device in (*usable, CPU) if device.key in speeds]
    if measured and all(device.key in speeds for device in usable if device.kind == DISCRETE):
        best = min(measured, key=lambda device: speeds[device.key].turn_seconds)
        if best is CPU:
            # Near enough: the graphics side leaves the processor free for everything else.
            near = [device for device in measured if device is not CPU
                    and speeds[device.key].turn_seconds <= 1.1 * speeds[CPU.key].turn_seconds]
            best = min(near, key=lambda device: speeds[device.key].turn_seconds) if near else CPU
        return best
    cards = [device for device in usable if device.kind == DISCRETE]
    # CUDA and Vulkan both list an NVIDIA card; the larger pack was installed to be used.
    return max(cards, key=lambda device: (device.backend == "cuda", device.total_mb), default=CPU)


def _graphics(devices: list[Device], speeds: dict[str, Speed], refused: set[str], chosen: str) -> list[Device]:
    found, passed = [], set(refused)
    while (device := pick_device(devices, speeds, passed, chosen)).kind != CPU_KIND:
        found.append(device)
        passed.add(device.key)
        chosen = "auto"
    return found


def recommend(models, devices: list[Device], memory: Memory, speeds: dict[str, Speed] | None = None,
              refused: set[str] = frozenset(), device_choice: str = "auto") -> Plan | None:
    """The model this computer should have, downloaded or not; None: none fits, so a
    cloud provider is offered. `speeds` are the small model's, by device key."""
    speeds = speeds or {}
    small, large = models[0], models[-1]
    device = pick_device(devices, speeds, refused, device_choice)
    if device.kind == DISCRETE:
        for model in (large, small):
            if fits(model, device, memory):
                return _plan(model, device, memory, "Fits on the graphics card.")
        if fits(small, CPU, memory):
            return replace(_plan(small, device, memory, "Shared between the graphics card and the processor."),
                           layers="auto", projector_on_device=False)
        return None
    speed = speeds.get(device.key)
    if (speed is not None and memory.total_mb >= LARGE_SHARED_MB and fits(large, device, memory)
            and speed.scaled(LARGE_SPEED).turn_seconds <= COMFORTABLE_TURN_S):
        return _plan(large, device, memory, "Fast enough here for the more capable model.")
    if fits(small, device, memory):
        return _plan(small, device, memory, "The quicker model suits this computer.")
    if device.kind != CPU_KIND and fits(small, CPU, memory):
        return _plan(small, CPU, memory, "The graphics processor has too little memory for a model.")
    return None


def ladder(models, installed: set[str], devices: list[Device], memory: Memory, speeds: dict[str, Speed] | None = None,
           refused: set[str] = frozenset(), model_choice: str = "auto", device_choice: str = "auto") -> list[Plan]:
    """Every way to run an installed model here, best first. The engine starts the first;
    each one that fails hands over to the next. Empty: nothing local can run."""
    speeds = speeds or {}
    here = [model for model in sorted(models, key=lambda model: model.file.size) if model.id in installed]
    if not here:
        return []
    best = recommend(models, devices, memory, speeds, refused, device_choice)
    first = model_choice if model_choice != "auto" else best.model if best is not None else ""
    head = next((model for model in here if model.id == first), None)
    if head is None:
        # The right model isn't here: the largest that fits stands in for it until it is.
        head = next((model for model in reversed(here) if fits(model, CPU, memory)), here[0])
    # Only ever downwards: a smaller model is the remedy when one fails, a larger one isn't.
    order = [head, *(model for model in reversed(here) if model.file.size < head.file.size)]
    plans: list[Plan] = []
    # Every graphics device worth using, best first: if one fails, another may not.
    for device in _graphics(devices, speeds, refused, device_choice):
        for model in order:
            if fits(model, device, memory):
                plans.append(_plan(model, device, memory, "Runs on the graphics processor."))
            if device.kind == DISCRETE and (fits(model, CPU, memory) or model.id == model_choice):
                plans.append(Plan(model.id, device, CONTEXT, "auto",
                                  reason="Shared between the graphics card and the processor."))
    # On the processor the smaller model answers about twice as fast, so it goes first, unless
    # the larger one was chosen or this processor was measured fast enough for it.
    quick = best is not None and best.device.kind == CPU_KIND and best.model == head.id
    for model in (order if model_choice != "auto" or quick else reversed(order)):
        if fits(model, CPU, memory) or (model.id == model_choice and memory.total_mb >= LOCAL_FLOOR_MB):
            plans.append(_plan(model, CPU, memory, "Runs on the processor."))
    return plans
