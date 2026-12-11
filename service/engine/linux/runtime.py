"""Owns Harbor's engines on Linux: one chat model at most, and the small search model.

Nothing loads until it is needed. `lease()` starts the engine if it has to, and nothing
stops an engine while a lease on it is open. A start that fails, or an engine that keeps
crashing, hands over to the next way to run (choose.ladder), so a bad graphics driver
costs the person some speed and never an answer.

Everything here blocks and is called from worker threads; `ensure_chat` is the one for
the service's event loop.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import choose, cuda, devices, layout, memory, process, selftest
from .choose import Plan, Speed
from .devices import CPU, CPU_KIND, Device
from .downloads import Downloads, Job
from .process import Child, EngineStartError
from .state import AUTO, State

log = logging.getLogger(__name__)

# The endpoint addresses the rest of Harbor carries for the two engines. Nothing listens
# there and nothing connects there: ports below 1024 are closed to ordinary programs, and
# the transport (service/inference/linux_transport.py) goes to the engine's private socket.
CHAT_URL, EMBED_URL = "http://127.0.0.1:1", "http://127.0.0.1:2"
CHAT, EMBED = "chat", "search"

START_TIMEOUT = 300.0
EMBED_TIMEOUT = 60.0
EMBED_WORKING_MB = 1100
# How long an unused engine stays. Reading Harbor's instructions again costs up to a minute
# on a processor, so the chat model goes early only when memory is wanted elsewhere.
CHAT_IDLE_S, CHAT_IDLE_WARN_S, EMBED_IDLE_S = 30 * 60, 5 * 60, 3 * 60
# A way to run that failed is left alone for this long (unless it is the last one).
RETRY_AFTER_S = 30 * 60
CRASHES, CRASH_WINDOW_S = 2, 10 * 60


class NotDownloaded(RuntimeError):
    """The model's file isn't here. `progress` is a percentage while it downloads."""

    def __init__(self, progress: float | None = None):
        super().__init__("The model isn't downloaded yet.")
        self.progress = progress


class NothingFits(RuntimeError):
    """No local model can run on this computer."""


class Stopping(RuntimeError):
    """Harbor is closing, or the person is changing the engine."""


@dataclass
class Engine:
    child: Child
    plan: Plan | None           # None for the search model
    ready_s: float = 0.0
    uses: int = 0
    used: float = 0.0


class Lease:
    """One request's hold on a running engine. `close` may be called more than once."""

    def __init__(self, owner: "Runtime", engine: Engine):
        self._owner, self.engine = owner, engine

    @property
    def child(self) -> Child:
        return self.engine.child

    def close(self) -> None:
        owner, self._owner = self._owner, None
        if owner is not None:
            owner._release(self.engine)


class Runtime:
    def __init__(self, *, child: Callable[..., Child] = Child, clock: Callable[[], float] = time.monotonic,
                 list_devices=devices.list_devices, read_memory=memory.read, pressure=memory.pressure,
                 fetch=None):
        self._child, self._clock = child, clock
        self._list_devices, self._read_memory, self._pressure = list_devices, read_memory, pressure
        self.state = State(layout.data_dir() / "linux.json")
        self.downloads = Downloads(fetch=fetch, finished=self._downloaded)
        # _starting is held while an engine starts or stops, which can take minutes;
        # _lock only for the moment it takes to read or change the fields below.
        self._starting = {CHAT: threading.Lock(), EMBED: threading.Lock()}
        self._lock = threading.RLock()
        self._listing = threading.Lock()
        self._last_plan: Plan | None = None
        self._engines: dict[str, Engine] = {}
        self._devices: list[Device] | None = None
        self._no_device_reason = ""
        self._failed: dict[str, tuple[float, str]] = {}     # plan key -> (when, why)
        self._crashes: dict[str, list[float]] = {}
        self._waiting = 0               # questions waiting for an engine; a measurement gives way
        self._closed = False
        self.testing = ""               # the device being tested, for the setup page
        self.last_error = ""
        self._measure_wanted = False

    # -- what is here --------------------------------------------------------------------------

    def installed(self) -> set[str]:
        return {model.id for model in layout.lock().models if layout.installed(model.file)}

    def devices(self) -> list[Device]:
        """Graphics devices, listed once (the listing starts the driver). Results measured
        with another driver or engine are dropped here."""
        with self._listing:
            if self._devices is None:
                found, reason = self._list_devices(layout.server())
                if (server := cuda.server()) is not None:
                    cards, _ = self._list_devices(server)
                    found = [*[card for card in cards if card.backend == "cuda"], *found]
                self._no_device_reason = reason if not found else ""
                stamp = [f"engine:{layout.lock().engine_tag}", *devices.driver_stamp(),
                         *(f"{device.key}:{device.total_mb}" for device in found)]
                if not self.state.match(stamp):
                    self._measure_wanted = True
                self._devices = found
            return list(self._devices)

    def look_again(self) -> None:
        """Forget the device list: the NVIDIA engine was added or removed, or the person asked."""
        with self._listing:
            self._devices = None

    def ladder(self) -> list[Plan]:
        return choose.ladder(layout.lock().models, self.installed(), self.devices(), self._read_memory(),
                             self.state.speeds(), self.state.refused(), self.state.model, self.state.device)

    def recommended(self) -> Plan | None:
        return choose.recommend(layout.lock().models, self.devices(), self._read_memory(), self.state.speeds(),
                                self.state.refused(), self.state.device)

    def engine(self, name: str = CHAT) -> Engine | None:
        with self._lock:
            found = self._engines.get(name)
            return found if found is not None and found.child.alive() else None

    def model(self) -> tuple[str, int]:
        """(model id, context) a chat request gets now. Never starts anything; before the
        devices are known it answers from the choice and the default."""
        engine = self.engine()
        if engine is not None:
            return engine.plan.model, engine.plan.context
        if self._devices is not None:
            try:
                plans = self._usable(self.ladder())
                plan = plans[0] if plans else self.recommended()
                if plan is not None:
                    return plan.model, plan.context
            except (OSError, RuntimeError):
                pass
        pinned = layout.lock()
        chosen = pinned.model(self.state.model) or pinned.models[0]
        return chosen.id, choose.CONTEXT

    def rows(self) -> list[dict]:
        """The installed models as the client's status lists them. Starts nothing."""
        pinned = layout.lock()
        chat, search = self.engine(), self.engine(EMBED)
        rows = [{"id": model.id, "loaded": chat is not None and chat.plan.model == model.id,
                 "reads_pictures": self._has_projector(model.id)}
                for model in pinned.models if layout.installed(model.file)]
        if layout.installed(pinned.embedding.file):
            rows.append({"id": pinned.embedding.id, "loaded": search is not None, "reads_pictures": False})
        return rows

    def speed(self) -> Speed | None:
        """What the chat model does here now, for time limits; None while unmeasured."""
        engine = self.engine()
        if engine is not None:
            return self._speed_of(engine.plan)
        return self._speed_of(self._last_plan) if self._last_plan is not None else None

    def _speed_of(self, plan: Plan) -> Speed | None:
        speed = self.state.speeds().get(plan.device.key)
        if speed is None:
            return None
        return speed if plan.model == layout.lock().models[0].id else speed.scaled(choose.LARGE_SPEED)

    # -- using an engine -----------------------------------------------------------------------

    def lease(self, name: str = CHAT, *, start: bool = True, vision: bool = False) -> Lease:
        """A hold on a running engine, starting it first if `start`. With `vision`, one
        that has its picture reader loaded."""
        engine = self._take(name, vision)
        if engine is not None:
            return Lease(self, engine)
        if not start:
            raise EngineStartError("Harbor's engine isn't running.")
        with self._lock:
            self._waiting += name == CHAT
        try:
            while True:
                with self._starting[name]:
                    engine = self._take(name, vision)
                    if engine is not None:
                        return Lease(self, engine)
                    if self._busy(name):
                        wait = True         # it runs, but without pictures, and is in use
                    else:
                        wait = False
                        self._open(name, vision)
                if wait:
                    time.sleep(0.2)
        finally:
            with self._lock:
                self._waiting -= name == CHAT

    def _take(self, name: str, vision: bool) -> Engine | None:
        with self._lock:
            if self._closed:
                raise Stopping("Harbor is closing.")
            engine = self._engines.get(name)
            if engine is None or not engine.child.alive():
                return None
            if vision and not (engine.plan and engine.plan.projector):
                return None
            engine.uses += 1
            engine.used = self._clock()
            return engine

    def _busy(self, name: str) -> bool:
        with self._lock:
            engine = self._engines.get(name)
            return engine is not None and engine.uses > 0 and engine.child.alive()

    def _release(self, engine: Engine) -> None:
        with self._lock:
            engine.uses = max(0, engine.uses - 1)
            engine.used = self._clock()

    def _usable(self, plans: list[Plan]) -> list[Plan]:
        """`plans` without the ones that failed lately; all of them if none is left."""
        now = self._clock()
        good = [plan for plan in plans if plan.key not in self._failed
                or now - self._failed[plan.key][0] > RETRY_AFTER_S]
        return good or plans

    def _open(self, name: str, vision: bool) -> None:
        """Start `name`. The caller holds _starting[name]."""
        self._clear(name)
        if name == EMBED:
            return self._open_embed()
        plans = self.ladder()
        if not plans:
            raise self._why_nothing()
        why = ""
        for plan in self._usable(plans):
            if plan.device.kind != CPU_KIND and plan.device.key in self.state.refused():
                continue        # an earlier step just found that this device can't be trusted
            if vision and not plan.projector:
                plan = choose.replace(plan, projector=self._has_projector(plan.model), projector_on_device=False)
                if not plan.projector:
                    raise NotDownloaded()
            elif plan.projector and not self._has_projector(plan.model):
                plan = choose.replace(plan, projector=False, projector_on_device=False)
            if self._closed:
                raise Stopping("Harbor is closing.")
            self._make_room(plan)
            try:
                engine = self._start_chat(plan)
            except EngineStartError as error:
                why = str(error)
                self._note_failure(plan, error)
                continue
            with self._lock:
                if self._closed:
                    engine.child.stop()
                    raise Stopping("Harbor is closing.")
                self._engines[CHAT] = engine
                self._last_plan = plan
                self._failed.pop(plan.key, None)
                self.last_error = ""
            return None
        self.last_error = why
        raise EngineStartError(why or "Harbor's engine couldn't start.")

    def _start_chat(self, plan: Plan) -> Engine:
        child = self._chat_child(plan)
        ready = child.wait_ready(START_TIMEOUT, lambda: self._closed)
        if plan.device.kind != CPU_KIND and plan.device.key not in self.state.results:
            # A graphics device that has never answered Harbor answers a test question first:
            # a broken driver can load a model and then write nonsense.
            self.testing = plan.device.label
            try:
                result = selftest.ask(child)
                if result.ok and not self._closed:
                    result = selftest.ask(child)        # the first one also compiled shaders
            finally:
                self.testing = ""
            if not result.ok:
                child.stop()
                self.state.record(plan.device.key, False, result.reason)
                raise EngineStartError(result.reason)
            self.state.record(plan.device.key, True, speed=self._as_small(plan, result.speed))
        return Engine(child, plan, ready, used=self._clock())

    def _as_small(self, plan: Plan, speed: Speed) -> Speed:
        """Speeds are kept as the smaller model's, so that any two devices compare."""
        return speed if plan.model == layout.lock().models[0].id else speed.scaled(1 / choose.LARGE_SPEED)

    def _chat_child(self, plan: Plan, log_name: str = "engine.log") -> Child:
        model = layout.lock().model(plan.model)
        server = cuda.server() if plan.device.backend == "cuda" else layout.server()
        return self._child(server, chat_arguments(plan, model), name=CHAT, socket=layout.socket_path(CHAT),
                           log=layout.logs_dir() / log_name, label=model.label)

    def _open_embed(self) -> None:
        model = layout.lock().embedding
        if not layout.installed(model.file):
            raise NotDownloaded()
        free = self._read_memory().available_mb
        if free and free < EMBED_WORKING_MB:
            raise EngineStartError("There isn't enough free memory to search by meaning right now.")
        child = self._child(layout.server(), embed_arguments(model), name=EMBED, socket=layout.socket_path(EMBED),
                            log=layout.logs_dir() / "engine-search.log", label=model.label)
        ready = child.wait_ready(EMBED_TIMEOUT, lambda: self._closed)
        with self._lock:
            if self._closed:
                child.stop()
                raise Stopping("Harbor is closing.")
            self._engines[EMBED] = Engine(child, None, ready, used=self._clock())

    def _has_projector(self, model_id: str) -> bool:
        model = layout.lock().model(model_id)
        return bool(model and model.projector and layout.installed(model.projector))

    def _why_nothing(self) -> Exception:
        if not self.installed() and self.recommended() is not None:
            return NotDownloaded(self.progress())
        return NothingFits("This computer doesn't have enough memory to run a model. "
                           "Connect a cloud provider in Settings instead.")

    def _make_room(self, plan: Plan) -> None:
        """The search model goes first when the chat model would otherwise not fit."""
        if choose.fits(layout.lock().model(plan.model), plan.device, self._read_memory(), plan.context, now=True):
            return
        with self._lock:
            engine = self._engines.get(EMBED)
            if engine is None or engine.uses:
                return
            del self._engines[EMBED]
        engine.child.stop()

    # -- failures ------------------------------------------------------------------------------

    def _note_failure(self, plan: Plan, error: EngineStartError) -> None:
        log.warning("engine start failed on %s: %s", plan.device.backend, error)
        with self._lock:
            self._failed[plan.key] = (self._clock(), str(error))
        # A driver that crashes the engine is remembered until the driver changes. Being
        # ended for memory, or refused it, says nothing about the driver.
        if (plan.device.kind != CPU_KIND and error.status is not None and error.status < 0
                and -error.status not in (signal.SIGKILL, signal.SIGTERM)):
            self.state.record(plan.device.key, False, "Its driver stopped Harbor's engine.")

    def _clear(self, name: str) -> None:
        """Drop an engine that ended or is being replaced; a crash while in use counts."""
        with self._lock:
            engine = self._engines.pop(name, None)
        if engine is None:
            return
        crashed = not engine.child.alive()
        how = engine.child.how_it_ended() if crashed else ""
        engine.child.stop()
        if not crashed or engine.plan is None:
            return
        log.warning("the engine stopped by itself (%s)", how)
        now = self._clock()
        seen = [when for when in self._crashes.get(engine.plan.key, []) if now - when < CRASH_WINDOW_S] + [now]
        self._crashes[engine.plan.key] = seen
        if len(seen) >= CRASHES:
            self._failed[engine.plan.key] = (now, f"It stopped {len(seen)} times ({how}).")

    # -- stopping ------------------------------------------------------------------------------

    def unload(self, name: str = CHAT, *, force: bool = False) -> bool:
        """Stop an engine nobody is using (`force`: even one in use)."""
        with self._starting[name]:
            with self._lock:
                engine = self._engines.get(name)
                if engine is None or (engine.uses and not force):
                    return False
                del self._engines[name]
            engine.child.stop()
            return True

    def close(self) -> None:
        """Harbor is quitting: nothing starts after this. Does not wait for a start."""
        with self._lock:
            self._closed = True
            engines, self._engines = list(self._engines.values()), {}
        self.downloads.cancel_all()
        for engine in engines:
            engine.child.stop()

    def tick(self) -> None:
        """Every half minute: let idle engines go, sooner when memory is short."""
        from service import stage_mode
        if stage_mode.active():
            return
        now, pressure = self._clock(), self._pressure()
        limits = {CHAT: CHAT_IDLE_S, EMBED: EMBED_IDLE_S}
        if pressure == memory.WARN:
            limits = {CHAT: CHAT_IDLE_WARN_S, EMBED: 30}
        elif pressure == memory.CRITICAL:
            limits = {CHAT: 20, EMBED: 0}
        for name, limit in limits.items():
            engine = self.engine(name)
            if engine is not None and not engine.uses and now - engine.used >= limit:
                self.unload(name)

    # -- measuring -----------------------------------------------------------------------------

    def prepare(self) -> None:
        """Once at startup: end engines an earlier Harbor left, then list the devices."""
        for name in (CHAT, EMBED, "check"):
            process.reap_orphan(layout.socket_path(name).with_suffix(".pid"))
        self.devices()

    def needs_measuring(self) -> bool:
        return not self._closed and bool(self.installed()) and bool(self._unmeasured())

    def _unmeasured(self) -> list[Device]:
        chosen = self.state.device
        return [device for device in (CPU, *self.devices())
                if device.key not in self.state.results and chosen in (AUTO, device.key)]

    def measure(self) -> None:
        """Test every device and record its speed, so the fastest right one is used. Gives
        way to a question at once; what is left is measured another time."""
        given_way = lambda: self._closed or self._waiting > 0       # noqa: E731
        pinned = layout.lock()
        here = [model for model in pinned.models if model.id in self.installed()]
        if not here:
            return
        with self._starting[CHAT]:
            if self._busy(CHAT) or given_way():
                return
            self._clear(CHAT)
            try:
                for device in self._unmeasured():
                    if given_way():
                        return
                    self.testing = device.label
                    self._measure_one(device, here[0], given_way)
            finally:
                self.testing = ""

    def _measure_one(self, device: Device, model, given_way) -> None:
        graphics = device.kind != CPU_KIND
        small = layout.lock().selftest
        server = cuda.server() if device.backend == "cuda" else layout.server()
        if graphics and layout.installed(small.file):
            checked = selftest.check(lambda: self._child(
                server, selftest.check_arguments(layout.model_file(small.file), device), name="check",
                socket=layout.socket_path("check"), log=layout.logs_dir() / "engine-check.log"), given_way)
            if given_way():
                return
            if not checked.ok:
                self.state.record(device.key, False, checked.reason)
                return
        now = self._read_memory()
        layers = "0" if not graphics else "all" if choose.fits(model, device, now) else "auto"
        result = selftest.measure(lambda: self._chat_child(Plan(model.id, device, layers=layers), "engine-check.log"),
                                  warm_up=graphics, cancelled=given_way)
        if given_way() and not result.ok:
            return
        if result.ok:
            self.state.record(device.key, True, speed=self._as_small(Plan(model.id, device), result.speed))
        else:
            self.state.record(device.key, False, result.reason)     # the processor is still used if all else fails

    def test_again(self) -> None:
        """The person asked: forget every result and failure."""
        self.look_again()
        with self._lock:
            self._failed.clear()
            self._crashes.clear()
        self.state.match([])

    # -- choices and downloads -----------------------------------------------------------------

    def choose(self, *, model: str | None = None, device: str | None = None) -> None:
        """Save the person's choice. The running engine is replaced at its next quiet moment."""
        if model is not None and model != AUTO and layout.lock().model(model) is None:
            raise ValueError("Choose one of Harbor's models.")
        if device is not None and device not in (AUTO, CPU.key, *(found.key for found in self.devices())):
            raise ValueError("Choose one of the devices Harbor found.")
        self.state.choose(model=model, device=device)
        with self._lock:
            self._failed.clear()
        self.settle()

    def settle(self) -> bool:
        """Put the best way to run in place: if it isn't what is running, and nothing is
        using the engine, stop it, so that the next question starts the right one."""
        engine = self.engine()
        if engine is None or engine.uses:
            return False
        plans = self._usable(self.ladder())
        if plans and (plans[0].model, plans[0].device.key) == (engine.plan.model, engine.plan.device.key):
            return False
        return self.unload(CHAT)

    def download(self, model_id: str) -> Job:
        """The model, its picture reader, the search model and the small test model."""
        pinned = layout.lock()
        model = pinned.model(model_id)
        if model is None:
            raise ValueError("Choose one of Harbor's models.")
        # The test model first: it is tiny, and the device test can then follow at once. The
        # model itself is always listed, so that a page has something to show.
        files = [(asset, layout.model_file(asset)) for asset in (
            pinned.selftest.file, model.file, model.projector, pinned.embedding.file)
            if asset and (asset == model.file or not layout.installed(asset))]
        return self.downloads.start(Job(model.id, model.label, files))

    def download_cuda(self) -> Job:
        why = cuda.available()
        if why:
            raise ValueError(why)
        return self.downloads.start(Job("cuda", "Faster answers on NVIDIA cards", cuda.files(), after=cuda.finish))

    def remove_cuda(self) -> None:
        """Stop using the NVIDIA engine, then delete it."""
        engine = self.engine()
        if engine is not None and engine.plan.device.backend == "cuda" and not self.unload(CHAT):
            raise RuntimeError("Harbor is using this. Try again when it has finished answering.")
        with self._starting[CHAT]:
            cuda.uninstall()
        self.look_again()

    def progress(self) -> float | None:
        for job in self.downloads.view():
            if job["id"] != "cuda" and job["state"] in ("waiting", "downloading", "checking") and job["total_bytes"]:
                return 100.0 * job["done_bytes"] / job["total_bytes"]
        return None

    def _downloaded(self, job: Job) -> None:
        if job.id == "cuda":
            self.look_again()
            self.devices()
        self._measure_wanted = True

    def remove_model(self, model_id: str) -> int:
        from .downloads import remove
        model = layout.lock().model(model_id)
        if model is None:
            raise ValueError("Choose one of Harbor's models.")
        engine = self.engine()
        if engine is not None and engine.plan.model == model_id and not self.unload(CHAT):
            raise RuntimeError("Harbor is using this model. Try again when it has finished answering.")
        return remove([(asset, layout.model_file(asset)) for asset in (model.file, model.projector) if asset])


# -- arguments -----------------------------------------------------------------------------------

def chat_arguments(plan: Plan, model) -> list[str]:
    arguments = ["--model", str(layout.model_file(model.file)), "--alias", model.id,
                 "--ctx-size", str(plan.context),
                 # One slot keeps memory predictable. A question never waits behind background
                 # work for long: Harbor holds that work back itself (service/idle.py).
                 "--parallel", "1", "--threads", str(process.physical_cores()),
                 "--device", plan.device.id, "--gpu-layers", plan.layers,
                 # Conversations read earlier, kept in memory so that returning to one is quick.
                 "--cache-ram", "1024", "--jinja"]
    if plan.device.kind == CPU_KIND or plan.layers == "all":
        # What fits was worked out already; the engine would otherwise shrink the context.
        arguments += ["--fit", "off"]
    if temperature := (os.environ.get("HARBOR_ENGINE_TEMPERATURE") or "").strip():
        # For requests that name none; at 0 one question gets one answer (the smoke test).
        # Anything that isn't a temperature is refused by the engine's own parser.
        arguments += ["--temp", temperature]
    if plan.projector:
        arguments += ["--mmproj", str(layout.model_file(model.projector))]
        if not plan.projector_on_device:
            arguments.append("--no-mmproj-offload")
    return arguments


def embed_arguments(model) -> list[str]:
    return ["--model", str(layout.model_file(model.file)), "--alias", model.id, "--embedding", "--pooling", "last",
            "--ctx-size", str(model.context), "--batch-size", "2048", "--ubatch-size", "2048", "--parallel", "4",
            "--kv-unified", "--threads", str(max(1, process.physical_cores() // 2)), "--device", "none",
            "--gpu-layers", "0", "--fit", "off", "--cache-ram", "0"]


# -- the one for this process ----------------------------------------------------------------------

_runtime: Runtime | None = None
_runtime_lock = threading.Lock()


def current() -> Runtime:
    global _runtime
    with _runtime_lock:
        if _runtime is None:
            _runtime = Runtime()
        return _runtime


def as_load_error(error: Exception) -> Exception:
    """The service's own error for anything that kept an engine from starting."""
    from service.inference.inference_errors import ModelLoadError, ModelNotDownloadedError
    if isinstance(error, NotDownloaded):
        return ModelNotDownloadedError(error.progress)
    return ModelLoadError(str(error) or "Harbor's engine couldn't start.")


async def lease(name: str = CHAT, *, start: bool = True, vision: bool = False) -> Lease:
    """Runtime.lease off the event loop. If the caller gives up while the engine is still
    starting, the start goes on (the next question wants it) and the hold is let go."""
    waiting = asyncio.ensure_future(asyncio.to_thread(current().lease, name, start=start, vision=vision))
    try:
        return await asyncio.shield(waiting)
    except asyncio.CancelledError:
        def let_go(done: asyncio.Future) -> None:
            if not done.cancelled() and done.exception() is None:
                done.result().close()
        waiting.add_done_callback(let_go)
        raise
    except (EngineStartError, NotDownloaded, NothingFits, Stopping, layout.LayoutError, OSError) as error:
        raise as_load_error(error) from None


async def ensure_chat(*, vision: bool = False, emit=None) -> None:
    """Have the chat model loaded. `emit` hears about a load that takes a while."""
    if current().engine() is not None and not vision:
        return
    work = asyncio.ensure_future(lease(vision=vision))
    began = time.monotonic()
    try:
        while not (await asyncio.wait({work}, timeout=2.0))[0]:
            if emit:
                await emit({"type": "status", "text": f"Loading the model… ({int(time.monotonic() - began)}s)"})
        work.result().close()
    except asyncio.CancelledError:
        work.cancel()
        raise


async def run() -> None:
    """The background work, from the service's start to its end: list devices, measure when
    nothing else is happening, let idle engines go, and stop everything at the end."""
    runtime = current()
    try:
        try:
            await asyncio.to_thread(runtime.prepare)
        except Exception:  # noqa: BLE001 - a question then finds out, with its own message
            log.exception("the engine's devices could not be read")
        quiet = 0
        while True:
            await asyncio.sleep(5)
            try:
                from service import idle
                busy = idle.foreground_busy() or runtime._busy(CHAT) or runtime._waiting
                quiet = 0 if busy else quiet + 1
                if quiet and await asyncio.to_thread(runtime.needs_measuring):
                    # At once after a download or a driver change; else once it is quiet.
                    if runtime._measure_wanted or quiet >= 12:
                        await asyncio.to_thread(runtime.measure)
                        runtime._measure_wanted = False
                        await asyncio.to_thread(runtime.settle)
                if quiet % 6 == 5:
                    await asyncio.to_thread(runtime.tick)
            except Exception:  # noqa: BLE001 - housekeeping never ends
                log.exception("engine housekeeping failed")
    finally:
        # Not awaited: the service is being cancelled, and a thread outlives that.
        runtime.close()
