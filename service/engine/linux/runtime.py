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
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable

from . import choose, cuda, devices, layout, memory, process, selftest
from .choose import Plan, Speed
from .devices import CPU, CPU_KIND, Device
from .downloads import Downloads, Job
from .process import Child, EngineStartError, StillThere
from . import state as state_module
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
# A device list that failed is asked for again, this often and this many times.
RELIST_AFTER_S, RELISTS = 5 * 60, 3
# An engine that gets no further with a question for this long has hung. Generous: a slow
# processor can need over a minute for one batch of text.
HUNG_S = 180.0
CLOSE_S = 3.0           # for engines to end by themselves when Harbor quits


class NotDownloaded(RuntimeError):
    """The model's file isn't here. `progress` is a percentage while it downloads."""

    def __init__(self, progress: float | None = None):
        super().__init__("The model isn't downloaded yet.")
        self.progress = progress


class NothingFits(RuntimeError):
    """No local model can run on this computer."""


class NotEnoughMemory(EngineStartError):
    """A model would fit this computer, but not in the memory that is free right now."""


class Stopping(RuntimeError):
    """Harbor is closing, or the person is changing the engine."""


@dataclass
class Engine:
    child: Child
    plan: Plan | None           # None for the search model
    ready_s: float = 0.0
    uses: int = 0
    used: float = 0.0
    doubted: bool = False       # an answer was cut short: is the engine still working?
    hung: bool = False          # it isn't, so nothing is asked of it again

    def works(self) -> bool:
        return not self.hung and self.child.alive()


class Lease:
    """One request's hold on a running engine. `close` may be called more than once."""

    def __init__(self, owner: "Runtime", engine: Engine):
        self._owner, self.engine = owner, engine

    @property
    def child(self) -> Child:
        return self.engine.child

    def close(self, *, cut_short: bool = False) -> None:
        owner, self._owner = self._owner, None
        if owner is not None:
            owner._release(self.engine, cut_short)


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
        self._relist_at: float | None = None
        self._relists = 0
        self._here: set[str] | None = None                  # installed(), as last seen
        self._readers: set[str] = set()                     # the models whose picture reader is here
        self._unsure: dict[str, float] = {}                 # device key -> when a test couldn't tell
        self._failed: dict[str, tuple[float, str]] = {}     # plan key -> (when, why)
        self._crashes: dict[str, list[float]] = {}
        self._promised: dict[str, int] = {}                 # MB that an engine starting now is about to take
        self._reaped: set[str] = set()      # engines whose leftovers were cleared away
        self.short: Plan | None = None      # the best plan that the last start had no memory for
        self._waiting = 0               # questions waiting for an engine; a measurement gives way
        self._closed = False
        self.testing = ""               # the device being tested, for the setup page
        self.last_error = ""
        self._measure_wanted = self._settle_wanted = False

    # -- what is here --------------------------------------------------------------------------

    def installed(self) -> set[str]:
        """Reads the disk, and hashes a file not seen before: never on the event loop."""
        models = layout.lock().models
        self._readers = {model.id for model in models if model.projector and layout.installed(model.projector)}
        self._here = {model.id for model in models if layout.installed(model.file)}
        return set(self._here)

    def devices(self) -> list[Device]:
        """Graphics devices, listed once (the listing starts the driver). Results measured
        with another driver or engine are dropped here."""
        found = self._devices       # without the lock: a later listing can take a minute
        if found is not None:
            return list(found)
        with self._listing:
            if self._devices is None:
                self._list()
            return list(self._devices)

    def _list(self) -> None:
        """Ask the engine. The caller holds _listing."""
        found, reason = self._list_devices(layout.server())
        failed = not found and reason != devices.NO_CARD
        if (server := cuda.server()) is not None:
            cards, why = self._list_devices(server)
            failed = failed or (not cards and why != devices.NO_CARD)
            found = [*[card for card in cards if card.backend == "cuda"], *found]
        self._no_device_reason = reason if not found else ""
        if failed:
            # A driver still waking up, perhaps. What was measured before stays true.
            self._relist_at = self._clock() + RELIST_AFTER_S if self._relists < RELISTS else None
            self._relists += 1
        else:
            self._relist_at, self._relists = None, 0
            stamp = [f"engine:{layout.lock().engine_tag}", *devices.driver_stamp(),
                     *(f"{device.key}:{device.total_mb}" for device in found)]
            if not self.state.match(stamp):
                self._measure_wanted = True
        self._devices = found

    def look_again(self) -> None:
        """Forget the device list: the NVIDIA engine was added or removed, or the person asked."""
        with self._listing:
            self._devices, self._relist_at, self._relists = None, None, 0

    def ladder(self, here: set[str] | None = None, found: list[Device] | None = None) -> list[Plan]:
        plans = choose.ladder(layout.lock().models, self.installed() if here is None else here,
                              self.devices() if found is None else found,
                              self._read_memory(), self.state.speeds(), self.state.refused(),
                              self.state.choice())
        return [plan if not plan.projector or plan.model in self._readers
                else choose.replace(plan, projector=False, projector_on_device=False) for plan in plans]

    def recommended(self, found: list[Device] | None = None) -> Plan | None:
        return choose.recommend(layout.lock().models, self.devices() if found is None else found,
                                self._read_memory(), self.state.speeds(), self.state.refused(),
                                self.state.choice().device)

    def engine(self, name: str = CHAT) -> Engine | None:
        with self._lock:
            found = self._engines.get(name)
            return found if found is not None and found.works() else None

    def model(self) -> tuple[str, int]:
        """(model id, context) a chat request gets now. Never starts anything; before the
        devices and files are known it answers from the choice and the default. Called on the
        event loop, for every request: it uses what was last seen on disk."""
        engine = self.engine()
        if engine is not None:
            return engine.plan.model, engine.plan.context
        here, found = self._here, self._devices
        if found is not None and here is not None:
            try:
                plans = self._usable(self.ladder(here, found))
                plan = plans[0] if plans else self.recommended(found)
                if plan is not None:
                    return plan.model, plan.context
            except (OSError, RuntimeError):
                pass
        pinned = layout.lock()
        chosen = pinned.model(self.state.choice().model) or pinned.models[0]
        return chosen.id, choose.CONTEXT

    def rows(self) -> list[dict]:
        """The installed models as the client's status lists them. Starts nothing."""
        pinned = layout.lock()
        here, chat, search = self.installed(), self.engine(), self.engine(EMBED)
        rows = [{"id": model.id, "loaded": chat is not None and chat.plan.model == model.id,
                 "reads_pictures": model.id in self._readers}
                for model in pinned.models if model.id in here]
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
        pinned = layout.lock()
        return choose.speed_for(pinned.model(plan.model), pinned.models, speed)

    # -- using an engine -----------------------------------------------------------------------

    def lease(self, name: str = CHAT, *, start: bool = True, vision: bool = False) -> Lease:
        """A hold on a running engine, starting it first if `start`. With `vision`, one
        that has its picture reader loaded."""
        engine = self._take(name, vision)
        if engine is not None:
            return Lease(self, engine)
        if not start:
            raise EngineStartError("Harbor's engine isn't running.")
        with self._wanted(name):
            while True:
                with self._starting[name]:
                    engine = self._take(name, vision)
                    if engine is not None:
                        return Lease(self, engine)
                    if self._busy(name):
                        wait = True         # it runs, but without pictures, and is in use
                    elif vision and self._no_room_for_pictures():
                        raise self._too_little(self.short)      # and the engine there is stays
                    else:
                        wait = not self._clear(name)
                        if not wait:
                            self._open(name, vision)
                if wait:
                    time.sleep(0.2)

    @contextmanager
    def _wanted(self, name: str = CHAT):
        """While this is open, a measurement gives way."""
        with self._lock:
            self._waiting += name == CHAT
        try:
            yield
        finally:
            with self._lock:
                self._waiting -= name == CHAT

    def _take(self, name: str, vision: bool) -> Engine | None:
        with self._lock:
            if self._closed:
                raise Stopping("Harbor is closing.")
            engine = self._engines.get(name)
            if engine is None or not engine.works():
                return None
            if vision and not (engine.plan and engine.plan.projector):
                return None
            engine.uses += 1
            engine.used = self._clock()
            return engine

    def _busy(self, name: str) -> bool:
        with self._lock:
            engine = self._engines.get(name)
            return engine is not None and engine.uses > 0 and engine.works()

    def _release(self, engine: Engine, cut_short: bool = False) -> None:
        with self._lock:
            engine.doubted = engine.doubted or cut_short
            engine.uses = max(0, engine.uses - 1)
            engine.used = self._clock()

    def _usable(self, plans: list[Plan]) -> list[Plan]:
        """`plans` without the ones that failed lately; all of them if none is left. One that
        failed without its picture reader, left out for lack of memory, fails with it too. The
        other way round says nothing: the pictures may have been the trouble."""
        now = self._clock()

        def failed(plan: Plan) -> bool:
            return any(key in self._failed and now - self._failed[key][0] <= RETRY_AFTER_S
                       for key in (plan.key, choose.replace(plan, projector=False).key))
        return [plan for plan in plans if not failed(plan)] or plans

    def _plans(self, vision: bool) -> list[Plan]:
        """The ways to run now, best first; raises when there is none."""
        plans = self.ladder()
        if not plans:
            raise self._why_nothing()
        if vision:
            plans = [plan if plan.projector else choose.replace(plan, projector=True, projector_on_device=False)
                     for plan in plans if plan.model in self._readers]
            if not plans:
                raise NotDownloaded()
        return self._usable(plans)

    def _open(self, name: str, vision: bool) -> None:
        """Start `name`. The caller holds _starting[name] and has cleared the one before."""
        self._clear_leftovers(name)
        if name == EMBED:
            return self._open_embed()
        why, short, least = "", None, None
        for plan in self._plans(vision):
            if plan.device.kind != CPU_KIND and plan.device.key in self.state.refused():
                continue        # an earlier step just found that this device can't be trusted
            if self._closed:
                raise Stopping("Harbor is closing.")
            with self._promise(CHAT, self._need(plan)):
                fitted = self._fitted(plan, vision)
                if fitted is None:
                    # The search model goes first. Through its own lock (always taken after the chat
                    # model's): a new search engine uses the same socket and files as the one stopped.
                    self.unload(EMBED)
                    fitted = self._fitted(plan, vision)
                if fitted is None:
                    plan = plan if vision else choose.replace(plan, projector=False, projector_on_device=False)
                    short = short or plan
                    least = min(least or plan, plan, key=self._need)
                    continue
                plan = fitted
                try:
                    engine = self._start_chat(plan)
                except StillThere as error:
                    self.last_error = str(error)
                    raise
                except EngineStartError as error:
                    why = str(error)
                    self._note_failure(plan, error)
                    continue
                self._keep(CHAT, engine)
            self._last_plan, self.short = plan, short
            self._failed.pop(plan.key, None)
            self.last_error = ""
            return None
        self.last_error, self.short = why, least
        if least is not None and not why:
            raise self._too_little(least)
        raise EngineStartError(why or "Harbor's engine couldn't start.")

    def _keep(self, name: str, engine: Engine) -> None:
        with self._lock:
            if not self._closed:
                self._engines[name] = engine
                return
        engine.child.stop()
        raise Stopping("Harbor is closing.")

    def _start_chat(self, plan: Plan) -> Engine:
        child = self._chat_child(plan)
        try:
            ready = child.wait_ready(START_TIMEOUT, lambda: self._closed)
            if plan.device.kind != CPU_KIND and plan.device.key not in self.state.results:
                self._first_answer(child, plan)
            return Engine(child, plan, ready, used=self._clock())
        except BaseException:
            child.stop()            # nobody else knows this child yet
            raise

    def _first_answer(self, child: Child, plan: Plan) -> None:
        """A graphics device that has never answered Harbor answers a test question first:
        a broken driver can load a model and then write nonsense."""
        self.testing = plan.device.label
        try:
            with selftest.stopped_when(lambda: self._closed, child):
                result = selftest.ask(child, timeout=selftest.FIRST_ANSWER_TIMEOUT)
                if result.ok:
                    result = selftest.ask(child, timeout=selftest.FIRST_ANSWER_TIMEOUT)  # the first one compiled shaders
        finally:
            self.testing = ""
        if self._closed:
            raise Stopping("Harbor is closing.")
        if not result.ok:
            if result.fault:
                self.state.record(plan.device.key, False, result.reason)
            raise EngineStartError(result.reason)
        self.state.record(plan.device.key, True, speed=self._as_small(plan, result.speed))

    def _as_small(self, plan: Plan, speed: Speed) -> Speed:
        """Speeds are kept as the smaller model's, so that any two devices compare."""
        pinned = layout.lock()
        return choose.as_smallest(pinned.model(plan.model), pinned.models, speed)

    def _chat_child(self, plan: Plan, log_name: str = "engine.log") -> Child:
        if process.unended(CHAT):
            raise StillThere()
        model = layout.lock().model(plan.model)
        server = cuda.server() if plan.device.backend == "cuda" else layout.server()
        return self._child(server, chat_arguments(plan, model), name=CHAT, socket=layout.socket_path(CHAT),
                           log=layout.logs_dir() / log_name, label=model.label)

    def _open_embed(self) -> None:
        model = layout.lock().embedding
        if not layout.installed(model.file):
            raise NotDownloaded()
        with self._promise(EMBED, EMBED_WORKING_MB):
            now = self._read_memory()
            # The same live reserve as the chat model: no engine starts into the last free memory.
            if now.total_mb and choose.system_room_mb(now, now=True) - self._promised_to(CHAT) < EMBED_WORKING_MB:
                raise NotEnoughMemory("There isn't enough free memory to search by meaning right now.")
            child = self._child(layout.server(), embed_arguments(model), name=EMBED, socket=layout.socket_path(EMBED),
                                log=layout.logs_dir() / "engine-search.log", label=model.label)
            try:
                ready = child.wait_ready(EMBED_TIMEOUT, lambda: self._closed)
            except BaseException:
                child.stop()
                raise
            self._keep(EMBED, Engine(child, None, ready, used=self._clock()))

    def _why_nothing(self) -> Exception:
        if not self.installed() and self.recommended() is not None:
            return NotDownloaded(self.progress())
        return NothingFits(no_room_text(self._read_memory()))

    # -- memory --------------------------------------------------------------------------------

    def _need(self, plan: Plan) -> int:
        return choose.system_need_mb(layout.lock().model(plan.model), plan)

    @contextmanager
    def _promise(self, name: str, mb: int):
        """While `name` starts. Free memory doesn't show yet what it is about to take, so the
        other engine has to leave that much. Promised before memory is read: of two engines
        starting at once, at least one sees the other. The chat model then has the search model
        stopped and measures again; search is refused."""
        with self._lock:
            self._promised[name] = mb
        try:
            yield
        finally:
            with self._lock:
                self._promised.pop(name, None)

    def _promised_to(self, name: str) -> int:
        with self._lock:
            return self._promised.get(name, 0)

    def _given_back(self) -> int:
        """What stopping the engines would really free: the chat model's own memory, and the
        search model's if nobody is using it. The model files they map are left out, because
        the system already counts those pages as available."""
        with self._lock:
            going = [engine for name, engine in self._engines.items()
                     if engine.works() and (name == CHAT or not engine.uses)]
        return sum(memory.own_mb(engine.child.pid) for engine in going)

    def _fitted(self, plan: Plan, vision: bool = False, given_back: int = 0) -> Plan | None:
        """`plan` as the memory free right now allows it, or None. The picture reader stays out
        when only text was asked for, and earlier conversations get what is left over.
        `given_back`: what engines that would go first leave."""
        now = self._read_memory()
        if not now.total_mb:
            return plan             # it can't be read, so nothing is known against it
        if self._pressure() == memory.CRITICAL:
            return None             # the kernel is already fighting for memory: no load now
        # What is free less the live reserve, which a load always leaves for the desktop.
        room = choose.system_room_mb(now, now=True) + given_back - self._promised_to(EMBED)
        # Less context before leaving the picture reader out; the reader before the model itself.
        for way in (plan, None if vision else choose.replace(plan, projector=False, projector_on_device=False)):
            for smaller in choose.smaller_contexts(way) if way is not None else ():
                if (spare := room - self._need(smaller)) >= 0:
                    return choose.replace(smaller, cache_mb=min(choose.cache_mb(now), choose.CACHE_FLOOR_MB + spare))
        return None

    def _no_room_for_pictures(self) -> bool:
        """Known before the running engine is stopped for one that reads pictures."""
        if self.engine() is None:
            return False
        plans, given_back = self._plans(True), self._given_back()
        if any(self._fitted(plan, True, given_back) for plan in plans):
            return False
        self.short = min(plans, key=self._need)
        return True

    def lacks_memory(self) -> str:
        """Why no chat model can load at this moment, for the page; "" when one can, or nobody tried."""
        short = self.short
        if short is None or self.engine() is not None or self._fitted(short, short.projector) is not None:
            return ""
        return str(self._too_little(short))

    def _too_little(self, plan: Plan) -> NotEnoughMemory:
        what = "for Harbor to look at pictures" if plan.projector else "to run Harbor's model"
        now = self._read_memory()
        # The need as the person can check it: the model and what is left free beside it.
        need = self._need(plan) + choose.live_reserve_mb(now)
        return NotEnoughMemory(
            f"There isn't enough free memory {what} right now. It needs about {need / 1024:.1f} GB free, "
            f"with room left for your other programs, and {now.available_mb / 1024:.1f} GB is free. "
            "Close some programs, then try again.")

    # -- failures ------------------------------------------------------------------------------

    def _note_failure(self, plan: Plan, error: EngineStartError) -> None:
        log.warning("engine start failed on %s: %s", plan.device.backend, error)
        with self._lock:
            self._failed[plan.key] = (self._clock(), str(error))
        # A driver that crashes the engine is remembered until the driver changes. Being
        # ended for memory, or refused it, says nothing about the driver.
        if plan.device.kind != CPU_KIND and selftest.crashed(error.status, error.log):
            self.state.record(plan.device.key, False, "Its driver stopped Harbor's engine.")

    def _clear(self, name: str) -> bool:
        """Drop an engine that ended or is being replaced; a crash while in use counts.
        False: it is in use after all, and stays."""
        with self._lock:
            engine = self._engines.get(name)
            if engine is None:
                return True
            crashed = not engine.works()
            if engine.uses and not crashed:
                return False
            del self._engines[name]
        how = "it stopped answering" if engine.hung else engine.child.how_it_ended() if crashed else ""
        engine.child.stop()
        if not crashed or engine.plan is None:
            return True
        log.warning("the engine stopped by itself (%s)", how)
        now = self._clock()
        seen = [when for when in self._crashes.get(engine.plan.key, []) if now - when < CRASH_WINDOW_S] + [now]
        self._crashes[engine.plan.key] = seen
        if len(seen) >= CRASHES:
            self._failed[engine.plan.key] = (now, f"It stopped {len(seen)} times ({how}).")
        return True

    def check_doubted(self) -> None:
        """After an answer that was cut short: end an engine that no longer works, so that
        the next question gets a new one. A hung graphics driver leaves the process there."""
        for name in (CHAT, EMBED):
            engine = self.engine(name)
            if engine is None or not engine.doubted:
                continue
            engine.doubted = False
            if engine.child.hung(HUNG_S, lambda: self._closed):
                log.warning("the engine stopped answering, so it is being replaced")
                engine.hung = True                  # the next question clears it away
                engine.child.process.kill()

    # -- stopping ------------------------------------------------------------------------------

    def unload(self, name: str = CHAT, *, force: bool = False) -> bool:
        """Stop an engine nobody is using (`force`: even one in use)."""
        with self._wanted(name), self._starting[name]:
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
        # Together, and soon: the launcher gives the whole service a few seconds.
        for engine in engines:
            if engine.child.alive():
                engine.child.process.terminate()
        end = time.monotonic() + CLOSE_S
        for engine in engines:
            engine.child.stop(max(0.0, end - time.monotonic()))

    def tick(self) -> None:
        """Every half minute: let idle engines go, sooner when memory is short."""
        from service import stage_mode
        if stage_mode.active():
            return
        if self._relist_at is not None and self._clock() >= self._relist_at and self._listing.acquire(blocking=False):
            try:
                self._list()
                self._settle_wanted = True
            finally:
                self._listing.release()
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
        for name in (CHAT, EMBED):
            with self._starting[name]:
                self._clear_leftovers(name)
        cuda.remove_old()
        self.devices()
        self.installed()

    def _clear_leftovers(self, name: str) -> None:
        """End what an earlier Harbor left running, once, before anything starts in its place:
        a new engine writes its own record over the old one's. The caller holds _starting[name]."""
        if name in self._reaped:
            return
        self._reaped.add(name)
        for left in (CHAT, "check") if name == CHAT else (EMBED,):
            try:
                record = layout.socket_path(left).with_suffix(".pid")
            except layout.LayoutError:
                # A socket path that long can't exist, so no engine was ever started there and
                # there is nothing to end. Starting one still refuses, with the HARBOR_HOME sentence.
                continue
            process.reap_orphan(record)

    def needs_measuring(self) -> bool:
        return not self._closed and bool(self.installed()) and bool(self._unmeasured())

    def _unmeasured(self) -> list[Device]:
        chosen, now, results = self.state.choice().device, self._clock(), self.state.known()
        here = [CPU, *self.devices()]
        if chosen not in {device.key for device in here} - self.state.refused():
            chosen = AUTO       # it is gone or failed, so Harbor chooses again, and needs to know
        return [device for device in here
                if device.key not in results and chosen in (AUTO, device.key)
                and now - self._unsure.get(device.key, -RETRY_AFTER_S) >= RETRY_AFTER_S]

    def measure(self) -> None:
        """Test every device and record its speed, so the fastest right one is used. Gives
        way to a question at once; what is left is measured another time."""
        given_way = lambda: self._closed or self._waiting > 0       # noqa: E731
        pinned = layout.lock()
        here = [model for model in pinned.models if model.id in self.installed()]
        if not here:
            return
        with self._starting[CHAT]:
            if given_way() or not self._clear(CHAT):
                return
            self._clear_leftovers(CHAT)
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
            if given_way() and not checked.fault:
                return
            if not checked.ok:
                return self._no_result(device, checked)
        now = self._read_memory()
        layers = "0" if not graphics else "all" if choose.fits(model, device, now) else "auto"
        plan = Plan(model.id, device, layers=layers)
        with self._promise(CHAT, self._need(plan)):
            if self._fitted(plan) is None:
                return self._no_result(device, selftest.Result(False, "There isn't enough free memory right now."))
            result = selftest.measure(lambda: self._chat_child(plan, "engine-check.log"),
                                      warm_up=graphics, cancelled=given_way)
        if given_way() and not result.ok and not result.fault:
            return
        if result.ok:
            self.state.record(device.key, True, speed=self._as_small(Plan(model.id, device), result.speed))
        else:
            self._no_result(device, result)

    def _no_result(self, device: Device, result: selftest.Result) -> None:
        """Only the device's own fault counts against it. A card whose memory a game holds
        just then, or a model deleted meanwhile, is tested again later."""
        log.info("testing %s gave no result: %s", device.backend, result.reason)
        if result.fault:
            self.state.record(device.key, False, result.reason)
        else:
            self._unsure[device.key] = self._clock()

    def test_again(self) -> None:
        """The person asked: forget every result and failure."""
        self.look_again()
        with self._lock:
            self._failed.clear()
            self._crashes.clear()
            self._unsure.clear()
        self.state.match([])

    # -- choices and downloads -----------------------------------------------------------------

    def choose(self, *, model: str | None = None, device: str | None = None, layers=None, context=None) -> None:
        """Save the person's choice. The running engine is replaced at its next quiet moment."""
        if model is not None and model != AUTO and layout.lock().model(model) is None:
            raise ValueError("Choose one of Harbor's models.")
        if device is not None and device not in (AUTO, CPU.key, *(found.key for found in self.devices())):
            raise ValueError("Choose one of the devices Harbor found.")
        if layers is not None and (layers := state_module.layers_value(layers)) is None:
            raise ValueError('Layers on the graphics device: "auto", "all" or a number.')
        if context is not None and (context := state_module.context_value(context)) is None:
            raise ValueError(f"Context: 0 for Harbor to choose, or from {state_module.LEAST_CONTEXT:,} tokens up.")
        self.state.choose(model=model, device=device, layers=layers, context=context)
        with self._lock:
            self._failed.clear()
        self.settle()

    def settle(self) -> bool:
        """Put the best way to run in place: if it isn't what is running, and nothing is
        using the engine, stop it, so that the next question starts the right one."""
        engine = self.engine()
        self._settle_wanted = engine is not None and engine.uses > 0      # if so, again later
        if engine is None or engine.uses:
            return False
        plans = self._usable(self.ladder())
        if plans and (plans[0].model, plans[0].device.key) == (engine.plan.model, engine.plan.device.key):
            return False
        if plans and self._fitted(plans[0], given_back=self._given_back()) is None:
            self.short = plans[0]       # stopping this one would only bring it back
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
        with self._wanted(), self._starting[CHAT]:
            engine = self.engine()
            if engine is not None and engine.plan.device.backend == "cuda":
                raise RuntimeError("Harbor is using this. Try again when it has finished answering.")
            if not self.downloads.stop("cuda"):
                raise RuntimeError("Harbor is still stopping this download. Try again in a moment.")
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
        self.installed()
        self._measure_wanted = self._settle_wanted = True

    def remove_model(self, model_id: str) -> int:
        from .downloads import remove
        model = layout.lock().model(model_id)
        if model is None:
            raise ValueError("Choose one of Harbor's models.")
        if not self.downloads.stop(model_id):
            raise RuntimeError("Harbor is still stopping this model's download. Try again in a moment.")
        engine = self.engine()
        if engine is not None and engine.plan.model == model_id and not self.unload(CHAT):
            raise RuntimeError("Harbor is using this model. Try again when it has finished answering.")
        with self._wanted(), self._starting[CHAT]:      # not while a test is reading it
            engine = self.engine()
            if engine is not None and engine.plan.model == model_id:
                raise RuntimeError("Harbor is using this model. Try again when it has finished answering.")
            freed = remove([(asset, layout.model_file(asset)) for asset in (model.file, model.projector) if asset])
        self.installed()
        return freed


def no_room_text(now: memory.Memory) -> str:
    """Why nothing local runs here, with the figures the person can check against their computer."""
    floor = choose.floor_mb(layout.lock().models)
    have = f"This computer has {now.total_mb / 1024:.1f} GB of memory. " if now.total_mb else ""
    return (f"{have}Harbor's smallest model needs a computer with about {floor / 1024:.0f} GB, so that your other "
            "programs keep enough to run smoothly. Connect a cloud provider in Settings instead.")


# -- arguments -----------------------------------------------------------------------------------

def chat_arguments(plan: Plan, model) -> list[str]:
    arguments = ["--model", str(layout.model_file(model.file)), "--alias", model.id,
                 "--ctx-size", str(plan.context),
                 # One slot keeps memory predictable. A question never waits behind background
                 # work for long: Harbor holds that work back itself (service/idle.py).
                 "--parallel", "1", "--threads", str(process.physical_cores()),
                 "--device", plan.device.id, "--gpu-layers", plan.layers,
                 # Conversations read earlier, kept in memory so that returning to one is quick.
                 "--cache-ram", str(plan.cache_mb), "--jinja"]
    if plan.device.kind == CPU_KIND or plan.layers != "auto":
        # What fits was worked out already; the engine would otherwise shrink the context.
        arguments += ["--fit", "off"]
    if plan.device.kind == CPU_KIND:
        # Smaller bites of a long text, so that even a slow processor shows progress (HUNG_S)
        # and a question that is stopped is let go soon. It computes 512 at a time anyway.
        arguments += ["--batch-size", "512"]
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
# Waiting for a load can take minutes. These threads are the engine's own, so that the
# questions waiting don't use up the few that everything else in Harbor shares.
_waiters = ThreadPoolExecutor(max_workers=64, thread_name_prefix="engine-wait")


def _off_loop(work: Callable, *args) -> asyncio.Future:
    return asyncio.get_running_loop().run_in_executor(_waiters, work, *args)


def current() -> Runtime:
    global _runtime
    with _runtime_lock:
        if _runtime is None:
            _runtime = Runtime()
        return _runtime


def as_load_error(error: Exception) -> Exception:
    """The service's own error for anything that kept an engine from starting."""
    from service.inference.inference_errors import ModelLoadError, ModelMemoryLimitError, ModelNotDownloadedError
    if isinstance(error, NotDownloaded):
        return ModelNotDownloadedError(error.progress)
    if isinstance(error, NotEnoughMemory):
        return ModelMemoryLimitError(str(error))
    return ModelLoadError(str(error) or "Harbor's engine couldn't start.")


async def lease(name: str = CHAT, *, start: bool = True, vision: bool = False) -> Lease:
    """Runtime.lease off the event loop. If the caller gives up while the engine is still
    starting, the start goes on (the next question wants it) and the hold is let go."""
    runtime = current()
    try:
        if (engine := runtime._take(name, vision)) is not None:
            return Lease(runtime, engine)
    except Stopping as error:
        raise as_load_error(error) from None
    waiting = _off_loop(lambda: runtime.lease(name, start=start, vision=vision))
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
        work.result()
    finally:
        # Whatever ended this, the hold is let go: here, or by lease() when its start ends.
        if not work.done():
            work.cancel()
        elif not work.cancelled() and work.exception() is None:
            work.result().close()


async def run() -> None:
    """The background work, from the service's start to its end: list devices, measure when
    nothing else is happening, let idle engines go, and stop everything at the end."""
    runtime = current()
    try:
        try:
            await _off_loop(runtime.prepare)
        except Exception:  # noqa: BLE001 - a question then finds out, with its own message
            log.exception("the engine's devices could not be read")
        quiet = 0
        while True:
            await asyncio.sleep(5)
            try:
                from service import idle
                busy = idle.foreground_busy() or runtime._busy(CHAT) or runtime._waiting
                quiet = 0 if busy else quiet + 1
                await _off_loop(runtime.check_doubted)
                if quiet and await _off_loop(runtime.needs_measuring):
                    # At once after a download or a driver change; else once it is quiet.
                    if runtime._measure_wanted or quiet >= 12:
                        await _off_loop(runtime.measure)
                        runtime._measure_wanted, runtime._settle_wanted = False, True
                elif quiet and runtime._settle_wanted:
                    await _off_loop(runtime.settle)
                if quiet % 6 == 5:
                    await _off_loop(runtime.tick)
            except Exception:  # noqa: BLE001 - housekeeping never ends
                log.exception("engine housekeeping failed")
    finally:
        # Not awaited: the service is being cancelled, and a thread outlives that.
        runtime.close()
