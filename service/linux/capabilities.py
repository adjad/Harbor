"""What this Linux machine can do, read from the feature files (service/linux/features).

A tool a feature file names takes its state from there. Any other tool in
hostplatform.MAC_ONLY_TOOLS stays hidden with the reason written there. The answers are
kept until changed(area) is called, and applied to the tool registry, so the model is
never offered a tool that would fail.

A feature that breaks never stops the service and never leaves its tools on offer: one
that can't be imported counts as absent, and one whose tools() raises has every tool it
named before hidden.
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import pkgutil
import threading
from types import ModuleType
from typing import Any, Coroutine, Mapping

log = logging.getLogger(__name__)

OK, LIMITED, MISSING = "ok", "limited", "missing"
_UNCHECKED = "Harbor couldn't check whether this works on this computer, so it is turned off for now."

_lock = threading.RLock()               # guards the dicts below; never held while a feature runs
_features: dict[str, Any] | None = None     # area -> module
_broken: dict[tuple[str, str], str] = {}    # (area, which step) -> what went wrong, for doctor()
_states: dict[str, dict[str, str]] = {}     # area -> its tools' answers
_asked: dict[str, int] = {}                 # area -> how many times it was asked
_applied: dict[str, tuple[Any, str, str]] = {}  # tool -> (Tool, reason set here, reason before)
_tasks: list = []                           # background tasks; the service's own list once started


# -- finding the features ------------------------------------------------------------

def _discover() -> dict[str, ModuleType]:
    from service.linux import features as package
    found: dict[str, ModuleType] = {}
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda item: item.name):
        if info.name.startswith("_"):
            continue
        try:
            module = importlib.import_module(f"{package.__name__}.{info.name}")
            if getattr(module, "AREA", None) != info.name or not callable(getattr(module, "tools", None)):
                raise TypeError(f"features/{info.name}.py needs AREA = {info.name!r} and tools()")
        except Exception as exc:  # noqa: BLE001 - one bad feature never takes the others with it
            log.exception("Linux feature %s could not be loaded", info.name)
            _broken[info.name, "load"] = type(exc).__name__
            continue
        found[info.name] = module
    return found


def features() -> dict[str, Any]:
    """area -> feature module, found once."""
    global _features
    with _lock:
        if _features is None:
            _features = _discover()
        return dict(_features)


def use_features(modules: Mapping[str, Any] | None) -> None:
    """Forget everything known, give every tool hidden here its own reason back, and use
    exactly `modules` (None: find them again). Tests."""
    global _features
    with _lock:
        for tool, set_here, before in _applied.values():
            if tool.unavailable_reason == set_here:
                tool.unavailable_reason = before
        _features = None if modules is None else dict(modules)
        for known in (_broken, _states, _applied):
            known.clear()


# -- their answers -------------------------------------------------------------------

def _ask(area: str, module: Any) -> None:
    """Read one area's tools() and keep the answer, unless a later call already did."""
    with _lock:
        turn = _asked[area] = _asked.get(area, 0) + 1
        before = _states.get(area, {})
    problem = ""
    try:
        answer = {}
        for name, reason in dict(module.tools()).items():
            if not isinstance(name, str) or not isinstance(reason, str):
                raise TypeError("tools() must return names and sentences")
            answer[name] = reason.strip()
    except Exception as exc:  # noqa: BLE001 - documented never to raise; hidden if it does
        log.exception("Linux feature %s could not say what works", area)
        problem, answer = type(exc).__name__, dict.fromkeys(before, _UNCHECKED)
    with _lock:
        if _asked[area] != turn:
            return
        _states[area] = answer
        if problem:
            _broken[area, "tools"] = problem
        else:
            _broken.pop((area, "tools"), None)


def states() -> dict[str, str]:
    """Every tool the feature files name -> "" or why it doesn't work now. A tool two
    files name works only if both say so."""
    for area, module in features().items():
        with _lock:
            known = area in _states
        if not known:
            _ask(area, module)
    merged: dict[str, str] = {}
    with _lock:
        for area in sorted(_states):
            for name, reason in _states[area].items():
                merged[name] = merged.get(name) or reason
    return merged


def reason(tool_name: str) -> str:
    """Why `tool_name` is unavailable on this machine now, or ""."""
    from service import hostplatform
    known = states()
    return known[tool_name] if tool_name in known else hostplatform.MAC_ONLY_TOOLS.get(tool_name, "")


def apply() -> list[str]:
    """Put every answer into the tool registry. Returns the tools newly hidden (or hidden
    with a new reason). A tool that works again gets back the reason it had of its own,
    such as a switch that is off."""
    from service import hostplatform
    from service.tools.registry import REGISTRY
    answers = {**hostplatform.MAC_ONLY_TOOLS, **states()}
    hidden, restored = [], []
    with _lock:
        for name, why in answers.items():
            tool = REGISTRY.get(name)
            if tool is None:
                continue
            was = _applied.get(name)
            ours = was is not None and was[0] is tool and tool.unavailable_reason == was[1]
            if why:
                if tool.unavailable_reason != why:
                    hidden.append(name)
                _applied[name] = (tool, why, was[2] if ours else tool.unavailable_reason)
                tool.unavailable_reason = why
            elif was is not None:
                del _applied[name]
                if ours:
                    tool.unavailable_reason = was[2]
                    restored.append(name)
    from service.tools import behavior_tools
    if set(restored) & set(behavior_tools.BEHAVIOR_TOOL_NAMES):
        behavior_tools.sync_availability()      # its switch may have moved while these were hidden
    return hidden


def changed(area: str | None = None) -> None:
    """An area's answers may have changed (an account connected, a phone paired): read them
    again (every area's, with no name) and update what the model is offered. Any thread."""
    from service import hostplatform
    if not hostplatform.IS_LINUX:
        return
    found = features()
    for name in ([area] if area is not None else list(found)):
        if name not in found:
            raise KeyError(f"no Linux feature named {name!r}")
        _ask(name, found[name])
    apply()
    from service.assistant.hub import hub
    hub.publish_sync({"type": "capabilities", "area": area or ""}, durable=False)


# -- `harbor doctor` -----------------------------------------------------------------

def doctor() -> list[tuple[str, str, str]]:
    """(name, "ok" | "limited" | "missing", plain sentence) for every area."""
    rows: list[tuple[str, str, str]] = []
    stopped: dict[str, str] = {}
    for area, module in features().items():
        if not callable(getattr(module, "doctor", None)):
            continue
        try:
            for name, state, text in module.doctor():
                if state not in (OK, LIMITED, MISSING):
                    raise ValueError(f"unknown doctor state {state!r}")
                rows.append((str(name), state, str(text)))
        except Exception as exc:  # noqa: BLE001 - the report must always finish
            log.exception("Linux feature %s could not report on itself", area)
            stopped[area] = type(exc).__name__
    with _lock:
        stopped.update({area: problem for (area, _step), problem in _broken.items()})
    rows += [(area, MISSING, f"This part of Harbor stopped with an error ({problem}).")
             for area, problem in sorted(stopped.items())]
    return rows


# -- the service's hooks -------------------------------------------------------------

def routers() -> list:
    """Every feature's routers; service/main.py mounts them after its own routes."""
    found = []
    for area, module in features().items():
        if callable(getattr(module, "routers", None)):
            try:
                found += list(module.routers())
            except Exception as exc:  # noqa: BLE001
                log.exception("Linux feature %s has no usable routes", area)
                with _lock:
                    _broken[area, "routes"] = type(exc).__name__
    return found


def start(app: Any, tasks: list) -> None:
    """Call every feature's start(app) once, on the service's event loop. `tasks` is the
    service's list of background tasks: what background() starts joins it, so shutdown and
    Reset Harbor stop it too."""
    global _tasks
    from service.linux import executors
    _tasks = tasks
    executors.bind(asyncio.get_running_loop())
    for area, module in features().items():
        if not callable(getattr(module, "start", None)):
            continue
        try:
            result = module.start(app)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError("start() must not be async; use capabilities.background()")
        except Exception as exc:  # noqa: BLE001 - one feature never stops the service starting
            log.exception("Linux feature %s could not start", area)
            with _lock:
                _broken[area, "start"] = type(exc).__name__


def background(work: Coroutine, name: str) -> asyncio.Task:
    """Run `work` until it ends or Harbor quits. Call on the service's event loop."""
    task = asyncio.get_running_loop().create_task(work, name=name)
    owner = _tasks
    owner.append(task)

    def ended(done: asyncio.Task) -> None:
        if done in owner:
            owner.remove(done)
        if not done.cancelled() and (error := done.exception()):
            log.error("Linux background work %s stopped: %s", name, type(error).__name__, exc_info=error)
    task.add_done_callback(ended)
    return task


FORGET_TIMEOUT = 20


async def forget() -> list[str]:
    """Reset Harbor: every feature removes what it keeps outside Harbor's folder. Returns
    a sentence for each thing left behind; one feature failing never stops the others."""
    left: list[str] = []
    for area, module in features().items():
        step = getattr(module, "forget", None)
        if not callable(step):
            continue
        try:
            if inspect.iscoroutinefunction(step):
                said = await asyncio.wait_for(step(), FORGET_TIMEOUT)
            else:
                said = await asyncio.wait_for(asyncio.to_thread(step), FORGET_TIMEOUT)
            left += [line for line in said or () if isinstance(line, str) and line]
        except Exception:  # noqa: BLE001 - reported; the rest still goes
            log.exception("Linux feature %s could not be forgotten", area)
            left.append(f"Harbor couldn't remove everything it saved for {area} outside its own folder.")
    return left
