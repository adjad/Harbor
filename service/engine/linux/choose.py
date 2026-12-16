"""Which model, device, layer split and context suit this computer. Pure rules, no reading or
starting.

The person never has to know what a model or a device is: with everything left on "auto" this
answers for them, and every answer has a next step down (`ladder`), ending at "connect a cloud
provider". Every answer comes from measurements only: system memory (total and free), each
device's memory, its kind and backend, its measured speed, and each model's size and shape from
the lock (`linux/engine.lock.json`). Nothing here names a model, a card or a vendor. The models
are taken smallest first, and a larger one is chosen only where the measurements allow it.

Sizes. Gemma 4 keeps a large table of per-layer embeddings that is looked up a row at a time.
llama.cpp leaves it in system memory, mapped from the file, so it costs a graphics card nothing
and little of it is resident while a model works. `shape.lookup_mb` is that table; the rest of
the file is the weights, which a device holds whole ("working" memory, with its attention memory
and scratch buffers).
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .devices import CPU, CPU_KIND, DISCRETE, Device
from .memory import Memory

MB = 2**20
# The engine's scratch buffers beside a model, and beside its picture reader.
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
# A model larger than the smallest, on memory it shares with the desktop (the processor's, or a
# built-in graphics processor's), takes at most this share of it, its whole file included (the
# table pages in as it is read). So does keeping the picture reader loaded there. The smallest
# model only has to fit beside the reserves: it is the one that keeps a small computer local.
SHARED_SHARE = 0.3
# The least context Harbor runs a chat model with: its tools and a conversation need it. More is
# given in these steps, up to what the model was trained for, where two things allow it: the
# extra attention memory takes at most half of what is left once the model is loaded, and the
# device reads a whole context in CONTEXT_READ_S (an unmeasured separate card is trusted).
CONTEXT = 16384
CONTEXT_STEPS = (16384, 32768, 65536, 131072)
CONTEXT_READ_S = 60.0
# Split between a separate card and the processor only when at least this share of the layers
# goes on the card; with less, the processor alone is about as quick and simpler.
CARD_SHARE_MIN = 0.25

# A typical question once the tools are cached: new text read, then words written.
_TURN_READ, _TURN_WRITE = 1500, 150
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
class Choice:
    """What the person set, in Settings or in the engine's config file. "auto" or 0: Harbor
    decides. `layers`: "all" or how many layers go on the graphics device."""
    model: str = "auto"
    device: str = "auto"
    layers: str = "auto"
    context: int = 0


AUTO = Choice()


@dataclass(frozen=True)
class Plan:
    """One way to start the chat model."""
    model: str
    device: Device
    context: int = CONTEXT
    layers: str = "all"             # what --gpu-layers takes: "all", a number, "auto" or "0"
    projector: bool = False         # keep the picture reader loaded
    projector_on_device: bool = False
    reason: str = ""
    cache_mb: int = CACHE_FLOOR_MB  # earlier conversations; not part of what makes a plan another one

    @property
    def key(self) -> str:
        """What failures and crashes are counted against. Not the context, which grows once the
        device's speed is known: a way that failed twice stays failed however long its context."""
        return f"{self.model}|{self.device.key}|{self.layers}" + ("|pictures" if self.projector else "")


# -- what a model takes --------------------------------------------------------------------------

def _shape(model):
    shape = model.shape
    if shape is None:
        raise ValueError(f"{model.id} has no shape in the lock")
    return shape


def kv_mb(model, context: int) -> int:
    return -(-_shape(model).kv_mb_per_1k * context // 1024)


def weights_mb(model) -> int:
    return model.file.size // MB - _shape(model).lookup_mb


def working_mb(model, context: int) -> int:
    """What the device holds for the whole model: weights, attention memory and scratch."""
    return weights_mb(model) + kv_mb(model, context) + _SCRATCH_MB


def footprint_mb(model, context: int) -> int:
    """What it comes to in shared memory once the lookup table has been read too."""
    return model.file.size // MB + kv_mb(model, context) + _SCRATCH_MB


def layer_mb(model, context: int) -> float:
    return (weights_mb(model) + kv_mb(model, context)) / _shape(model).layers


def projector_mb(model) -> int:
    return model.projector.size // MB + _PROJECTOR_SCRATCH_MB if model.projector else 0


def speed_for(model, models, speed: Speed | None) -> Speed | None:
    """Speeds are kept as the smallest model's; another one reads and writes in proportion to its
    weights, which every word passes through."""
    if speed is None:
        return None
    return speed.scaled(weights_mb(_smallest(models)) / weights_mb(model))


def as_smallest(model, models, speed: Speed) -> Speed:
    return speed.scaled(weights_mb(model) / weights_mb(_smallest(models)))


def _smallest(models):
    return min(models, key=lambda model: model.file.size)


# -- what this computer has ----------------------------------------------------------------------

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


def card_layers(plan: Plan) -> int | None:
    """How many layers `plan` puts on a separate card; None: all of them, or the engine decides."""
    return int(plan.layers) if plan.device.kind == DISCRETE and plan.layers.isdigit() else None


def system_need_mb(model, plan: Plan) -> int:
    """The system memory `plan` takes, with the smallest store of earlier conversations.
    The one sum behind both what is offered and what is refused."""
    pictures = projector_mb(model) if plan.projector else 0
    if plan.device.kind != DISCRETE:
        return working_mb(model, plan.context) + pictures + CACHE_FLOOR_MB
    here = _HOST_MB + CACHE_FLOOR_MB + (0 if plan.projector_on_device else pictures)
    if plan.layers == "all":
        return here
    on_card = card_layers(plan)
    if on_card is not None:
        # The layers that stay here, worked out from the same figures that put the rest there.
        return here + round((_shape(model).layers - on_card) * layer_mb(model, plan.context))
    # "auto": the card takes what it has free, and the rest stays here.
    return here + max(0, working_mb(model, plan.context) - room_mb(plan.device, Memory(0, 0), now=True))


def fits(model, device: Device, memory: Memory, context: int = CONTEXT, *, now: bool = False) -> bool:
    """Whether the whole model goes on `device`, without its picture reader."""
    plan = Plan(model.id, device, context, "0" if device.kind == CPU_KIND else "all")
    return (working_mb(model, context) <= room_mb(device, memory, now=now)
            and system_need_mb(model, plan) <= system_room_mb(memory, now=now))


def floor_mb(models) -> int:
    """The least memory a computer can have for the smallest model to run on its processor, beside
    the desktop and the live reserve."""
    small = _smallest(models)
    total = 1024
    while not fits(small, CPU, Memory(total, total)):
        total += 256
    return total


# -- choosing ------------------------------------------------------------------------------------

def smaller_contexts(plan: Plan) -> list[Plan]:
    """`plan`, then with less context, down to the least Harbor runs with: what a load tries when
    less memory is free than when the plan was made."""
    return [plan, *(replace(plan, context=context) for context in reversed(CONTEXT_STEPS)
                    if CONTEXT <= context < plan.context)]


def _shared(device: Device) -> bool:
    return device.kind != DISCRETE


def suits(model, models, device: Device, memory: Memory, speed: Speed | None) -> bool:
    """Whether `model` should run on `device`: it fits, and, unless it is the smallest, it leaves
    the desktop its share and answers in good time."""
    if not fits(model, device, memory):
        return False
    if model.id == _smallest(models).id:
        return True
    if _shared(device) and (speed is None or footprint_mb(model, CONTEXT) > SHARED_SHARE * memory.total_mb):
        return False
    pace = speed_for(model, models, speed)
    return pace is None or pace.turn_seconds <= COMFORTABLE_TURN_S


def _context(model, models, device: Device, memory: Memory, speed: Speed | None, taken: int) -> int:
    """The most context this device has room and pace for, `taken` (the picture reader) aside."""
    room = room_mb(device, memory) if not _shared(device) else system_room_mb(memory)
    spare = room - taken - (working_mb(model, CONTEXT) if not _shared(device)
                            else working_mb(model, CONTEXT) + CACHE_FLOOR_MB)
    pace = speed_for(model, models, speed)
    best = CONTEXT
    for context in CONTEXT_STEPS:
        if context <= best or context > _shape(model).context_max:
            continue
        if kv_mb(model, context) - kv_mb(model, CONTEXT) > spare / 2:
            break
        if pace is None and (_shared(device) or device.kind == CPU_KIND):
            break
        if pace is not None and pace.read_tps * CONTEXT_READ_S < context:
            break
        best = context
    return best


def _plan(model, models, device: Device, memory: Memory, speed: Speed | None, reason: str) -> Plan:
    if not _shared(device):
        # A card: the context first, so that a larger card never gets less of it. The picture reader
        # goes on the card where it still fits beside that, costing system memory nothing; else into
        # system memory within the share; else it loads when a picture comes.
        context = _context(model, models, device, memory, speed, 0)
        on_card = room_mb(device, memory) - working_mb(model, context) >= projector_mb(model)
        keep = bool(model.projector) and (on_card or _HOST_MB + projector_mb(model) <= SHARED_SHARE * memory.total_mb)
        return Plan(model.id, device, context, "all", keep, keep and on_card, reason)
    # Shared memory: the reader stays loaded only where what Harbor then holds is within the share,
    # and then it counts against the context's room.
    keep = bool(model.projector) and \
        footprint_mb(model, CONTEXT) + projector_mb(model) <= SHARED_SHARE * memory.total_mb
    context = _context(model, models, device, memory, speed, projector_mb(model) if keep else 0)
    return Plan(model.id, device, context, "0" if device.kind == CPU_KIND else "all", keep, False, reason)


def _split(model, device: Device, memory: Memory, *, chosen: bool = False) -> Plan | None:
    """The model split between a separate card and the processor, as many layers on the card as
    its memory holds; None when too few would go there, or the rest has no room here."""
    if device.kind != DISCRETE:
        return None
    layers = _shape(model).layers
    on_card = min(layers - 1, int((room_mb(device, memory) - _SCRATCH_MB) // layer_mb(model, CONTEXT)))
    if on_card < CARD_SHARE_MIN * layers and not (chosen and on_card > 0):
        return None
    plan = Plan(model.id, device, CONTEXT, str(on_card),
                reason=f"{on_card} of its {layers} layers on the graphics card, the rest on the processor.")
    return plan if system_need_mb(model, plan) <= system_room_mb(memory) else None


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
    cloud provider is offered. `speeds` are the smallest model's, by device key."""
    speeds = speeds or {}
    by_size = sorted(models, key=lambda model: model.file.size)
    device = pick_device(devices, speeds, refused, device_choice)
    speed = speeds.get(device.key)
    where = "Fits on the graphics card." if device.kind == DISCRETE else "Suits this computer."
    for model in reversed(by_size):
        if suits(model, models, device, memory, speed):
            return _plan(model, models, device, memory, speed,
                         where if model is by_size[0] or device.kind == DISCRETE
                         else "Fast enough here for the more capable model.")
    split = _split(by_size[0], device, memory)
    if split is not None:
        return split
    if device.kind != CPU_KIND and fits(by_size[0], CPU, memory):
        return _plan(by_size[0], models, CPU, memory, speeds.get(CPU.key),
                     "The graphics device has too little memory for a model.")
    return None


def ladder(models, installed: set[str], devices: list[Device], memory: Memory, speeds: dict[str, Speed] | None = None,
           refused: set[str] = frozenset(), choice: Choice = AUTO) -> list[Plan]:
    """Every way to run an installed model here, best first. The engine starts the first;
    each one that fails hands over to the next. Empty: nothing local can run."""
    speeds = speeds or {}
    here = [model for model in sorted(models, key=lambda model: model.file.size) if model.id in installed]
    if not here:
        return []
    best = recommend(models, devices, memory, speeds, refused, choice.device)
    first = choice.model if choice.model != "auto" else best.model if best is not None else ""
    head = next((model for model in here if model.id == first), None)
    if head is None:
        # The right model isn't here: the largest that fits stands in for it until it is.
        head = next((model for model in reversed(here) if fits(model, CPU, memory)), here[0])
    # Only ever downwards: a smaller model is the remedy when one fails, a larger one isn't.
    order = [head, *(model for model in reversed(here) if model.file.size < head.file.size)]
    chosen = choice.model != "auto"
    plans = _steps(models, order, head, best, devices, memory, speeds, refused, choice, strict=True) or \
        _steps(models, order, head, best, devices, memory, speeds, refused, choice, strict=False)
    return [chosen for plan in plans if (chosen := _chosen(plan, choice, models, memory)) is not None]


def _steps(models, order, head, best, devices, memory, speeds, refused, choice, *, strict: bool) -> list[Plan]:
    """`strict`: only what Harbor would choose on each device, or what the person chose. Without:
    anything that fits, for a computer that has only a model it wouldn't choose for itself."""
    chosen = choice.model != "auto"
    plans: list[Plan] = []

    def allowed(model, device: Device) -> bool:
        return not strict or model.id == choice.model or suits(model, models, device, memory, speeds.get(device.key)) \
            or (not _shared(device) and fits(model, device, memory))

    # Every graphics device worth using, best first: if one fails, another may not.
    for device in _graphics(devices, speeds, refused, choice.device):
        speed = speeds.get(device.key)
        for model in order:
            if fits(model, device, memory) and allowed(model, device):
                plans.append(_plan(model, models, device, memory, speed, "Runs on the graphics processor."))
            # Also where it fits whole: a card that other programs filled since can still take part.
            if (split := _split(model, device, memory, chosen=model.id == choice.model)) is not None:
                plans.append(split)
    # On the processor the smaller model answers about twice as fast, so it goes first, unless
    # the larger one was chosen or this processor was measured fast enough for it.
    quick = best is not None and best.device.kind == CPU_KIND and best.model == head.id
    for model in (order if chosen or quick else reversed(order)):
        if fits(model, CPU, memory) and allowed(model, CPU):
            plans.append(_plan(model, models, CPU, memory, speeds.get(CPU.key), "Runs on the processor."))
    return plans


def card_part_mb(model, plan: Plan) -> int:
    """What `plan` puts on a separate card: its layers there with their attention memory for the
    plan's context, the scratch buffers, and the picture reader if it goes there too."""
    if plan.layers == "all":
        return working_mb(model, plan.context) + (projector_mb(model) if plan.projector_on_device else 0)
    on_card = card_layers(plan)
    return round((on_card or 0) * layer_mb(model, plan.context)) + _SCRATCH_MB


def _chosen(plan: Plan, choice: Choice, models, memory: Memory) -> Plan | None:
    """The person's layer split and context, where they set one. On a separate card what they set
    is held to the card's free memory: less context first, then fewer layers, and None where not
    even one layer fits, so the steps after it (the processor) are tried. Overflowing a card would
    spill into system memory that no budget counts. In system memory the guard checks every start."""
    model = next(model for model in models if model.id == plan.model)
    set_here = False
    if choice.context:
        plan = replace(plan, context=max(CONTEXT // 2, min(choice.context, _shape(model).context_max)))
        set_here = True
    if choice.layers != "auto" and plan.device.kind != CPU_KIND:
        layers = choice.layers if choice.layers == "all" else str(min(int(choice.layers), _shape(model).layers))
        if layers == str(_shape(model).layers):
            layers = "all"
        plan = replace(plan, layers=layers, projector_on_device=plan.projector_on_device and layers == "all")
        set_here = True
    if not set_here:
        return plan
    plan = replace(plan, reason="Set in Settings.")
    if plan.device.kind != DISCRETE or plan.layers == "auto":
        return plan
    free = room_mb(plan.device, memory, now=True)
    if card_part_mb(model, plan) <= free:
        return plan
    smaller = "Set in Settings, made smaller to fit the graphics card's free memory."
    for context in sorted({step for step in CONTEXT_STEPS if step < plan.context} | {min(plan.context, CONTEXT)},
                          reverse=True):
        fewer = replace(plan, context=context, reason=smaller)
        if card_part_mb(model, fewer) <= free:
            return fewer
    context = min(plan.context, CONTEXT)
    layers = min(_shape(model).layers - 1, int((free - _SCRATCH_MB) // layer_mb(model, context)))
    if layers < 1:
        return None
    return replace(plan, context=context, layers=str(layers), projector_on_device=False, reason=smaller)
