"""What this Linux machine can do, read from the feature files (service/linux/features).

Each file declares the tools its area owns in TOOLS, and only those can be turned on or
off by it. A tool no file declares keeps the reason in hostplatform.MAC_ONLY_TOOLS. The
answers are kept until changed(area) is called, and applied to the tool registry, so the
model is never offered a tool that would fail.

A feature that breaks never stops the service and never leaves its tools on offer. TOOLS
is read from the file's text, so a file that can't be imported, can't say what works or
couldn't start still has every tool it declares hidden. A tool that acts is hidden too
until every executor it needs is registered (service/linux/executors.py).
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
import logging
import pkgutil
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Coroutine, Mapping

log = logging.getLogger(__name__)

OK, LIMITED, MISSING = "ok", "limited", "missing"
_UNCHECKED = "Harbor couldn't check whether this works on this computer, so it is turned off for now."
_NO_EXECUTOR = "The part of Harbor that does this isn't running, so it is turned off for now."
_SLOW_S = 0.25          # tools() and doctor() answer from what is known; longer is logged

Declared = dict[str, tuple[str, ...]]       # tool -> the executor kinds it needs

# What the built-in tools that act always need, whatever a feature file declares: the kinds
# they ask service/assistant/outbox.py for. "a|b": either is enough.
NEEDS: Declared = {
    "send_email": ("send_email",),
    "reply_to_email": ("reply_to_email",),
    "forward_email": ("forward_email",),
    "send_message": ("send_message",),
    "schedule_send": ("send_email|send_message",),
    "add_calendar_event": ("create_calendar_event",),
    "update_event": ("move_calendar_event",),
    "cancel_event": ("cancel_calendar_event",),
    "add_reminder": ("create_reminder",),
    "update_reminder": ("update_reminder",),
    "complete_reminder": ("complete_reminder",),
    "clear_reminders": ("delete_reminder",),
    "clear_past_reminders": ("delete_reminder",),
}

_lock = threading.RLock()               # guards the dicts below; never held while a feature runs
_features: dict[str, Any] | None = None     # area -> module
_declared: dict[str, Declared] = {}         # area -> TOOLS, for the broken ones too
_broken: dict[tuple[str, str], str] = {}    # (area, which step) -> what went wrong, for doctor()
_states: dict[str, dict[str, str]] = {}     # area -> its tools' answers
_asked: dict[str, int] = {}                 # area -> how many times it was asked
_applied: dict[str, tuple[Any, str, str]] = {}  # tool -> (Tool, reason set here, reason before)
_tasks: list = []                           # background tasks; the service's own list once started


def _guarded(area: str, step: str, work: Callable[[], Any]) -> str:
    """Run one area's code and return what went wrong, or "". Whatever it raises stops
    here, SystemExit too; only Ctrl-C and a cancelled task go on."""
    began = time.monotonic()
    try:
        work()
    except (KeyboardInterrupt, asyncio.CancelledError):
        raise
    except BaseException as exc:  # noqa: BLE001 - one area never takes the others with it
        log.exception("Linux feature %s failed (%s)", area, step)
        return type(exc).__name__
    finally:
        took = time.monotonic() - began
        if step in {"tools", "doctor"} and took > _SLOW_S:
            log.warning("Linux feature %s took %.1f s to answer %s(); it must not wait for anything",
                        area, took, step)
    return ""


# -- finding the features ------------------------------------------------------------

def _checked(value: Any) -> Declared:
    if (not isinstance(value, dict)
            or not all(isinstance(tool, str) and tool and isinstance(kinds, tuple)
                       and all(isinstance(kind, str) and kind for kind in kinds)
                       for tool, kinds in value.items())):
        raise TypeError('TOOLS must be a dict such as {"get_upcoming": (), "send_email": ("send_email",)}')
    return dict(value)


def declared_in(source: str) -> Declared:
    """The TOOLS a feature file's text declares, without running it. Only that statement
    has to be readable, so a mistake elsewhere in the file doesn't lose it."""
    lines = source.splitlines()
    first = next((i for i, line in enumerate(lines) if re.match(r"TOOLS\s*[:=]", line)), len(lines))
    for end in range(first + 1, len(lines) + 1):
        try:
            statement = ast.parse("\n".join(lines[first:end])).body[0]
        except SyntaxError:
            continue                    # it goes on over the next line
        return _checked(ast.literal_eval(statement.value))
    raise TypeError("a feature file needs TOOLS = {...}, written out")


def _discover() -> None:
    from service.linux import features as package
    global _features
    _features = {}
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda item: item.name):
        if info.name.startswith("_"):
            continue
        name = f"{package.__name__}.{info.name}"

        def declare(info: Any = info, name: str = name) -> None:
            origin = info.module_finder.find_spec(name).origin
            _declared[info.name] = declared_in(Path(origin).read_text(encoding="utf-8"))

        def load(area: str = info.name, name: str = name) -> None:
            module = importlib.import_module(name)
            if getattr(module, "AREA", None) != area or not callable(getattr(module, "tools", None)):
                raise TypeError(f"features/{area}.py needs AREA = {area!r} and tools()")
            if _checked(getattr(module, "TOOLS", None)) != _declared[area]:
                raise TypeError(f"features/{area}.py changes TOOLS after declaring it")
            _features[area] = module
        _declared[info.name] = {}
        error = _guarded(info.name, "load", declare) or _guarded(info.name, "load", load)
        if error:
            _broken[info.name, "load"] = error


def features() -> dict[str, Any]:
    """area -> feature module, found once. The ones that can't be used are left out."""
    with _lock:
        if _features is None:
            _discover()
        return dict(_features)


def declared() -> dict[str, Declared]:
    """area -> its TOOLS, for every file, also one that can't be used."""
    features()
    with _lock:
        return dict(_declared)


def use_features(modules: Mapping[str, Any] | None) -> None:
    """Forget everything known, give every tool hidden here its own reason back, and use
    exactly `modules` (None: find them again). Tests."""
    global _features
    given = {} if modules is None else {area: _checked(module.TOOLS) for area, module in modules.items()}
    with _lock:
        for tool, set_here, before in _applied.values():
            if tool.unavailable_reason == set_here:
                tool.unavailable_reason = before
        for known in (_broken, _states, _applied, _declared):
            known.clear()
        _declared.update(given)
        _features = None if modules is None else dict(modules)


# -- their answers -------------------------------------------------------------------

def _ask(area: str, module: Any) -> None:
    """Read one area's tools() and keep the answer, unless a later call already did."""
    with _lock:
        turn = _asked[area] = _asked.get(area, 0) + 1
        owned = _declared.get(area, {})
    answer: dict[str, str] = {}
    extra: list[str] = []

    def read() -> None:
        for name, reason in dict(module.tools()).items():
            if not isinstance(name, str) or not isinstance(reason, str):
                raise TypeError("tools() must return names and sentences")
            if name in owned:
                answer[name] = reason.strip()
            else:
                extra.append(name)
    problem = _guarded(area, "tools", read)
    if problem:
        answer = dict.fromkeys(owned, _UNCHECKED)
    elif extra:
        log.error("Linux feature %s answered for tools it doesn't declare: %s", area, ", ".join(sorted(extra)))
        problem = "it answered for tools it doesn't own"
    with _lock:
        if _asked[area] != turn:
            return
        _states[area] = answer
        if problem:
            _broken[area, "tools"] = problem
        else:
            _broken.pop((area, "tools"), None)


def _missing_executor(tool: str, needs: tuple[str, ...]) -> bool:
    from service.linux import executors
    return any(not any(executors.available(one) for one in kind.split("|"))
               for kind in {*needs, *NEEDS.get(tool, ())})


def states() -> dict[str, str]:
    """Every declared tool -> "" or why it doesn't work now. A tool two files declare works
    only if both say so."""
    from service import hostplatform
    for area, module in features().items():
        with _lock:
            known = area in _states
        if not known:
            _ask(area, module)
    merged: dict[str, str] = {}
    with _lock:
        for area in sorted(_declared):
            stopped = (area, "load") in _broken or (area, "start") in _broken
            answers = _states.get(area, {})
            for name, needs in _declared[area].items():
                if stopped:
                    why = _UNCHECKED
                elif name not in answers:       # it has nothing to say about a tool of its own
                    why = hostplatform.MAC_ONLY_TOOLS.get(name, _UNCHECKED)
                else:
                    why = answers[name] or (_NO_EXECUTOR if _missing_executor(name, needs) else "")
                merged[name] = merged.get(name) or why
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


def executors_changed() -> None:
    """An executor was added or taken away: the tools that need it follow. Before the
    features were asked there is nothing to update; start() does it."""
    with _lock:
        asked = bool(_states)
    if asked:
        apply()


def changed(area: str | None = None) -> None:
    """An area's answers may have changed (an account connected, a phone paired): read them
    again (every area's, with no name) and update what the model is offered. Any thread."""
    from service import hostplatform
    if not hostplatform.IS_LINUX:
        return
    found = features()
    if area is not None and area not in found:
        # Its file couldn't be used, so its tools are hidden already: not the caller's error.
        log.warning("changed(%r): no Linux feature of that name is in use", area)
        return
    for name in ([area] if area is not None else list(found)):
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

        def read(module: Any = module) -> None:
            for name, state, text in module.doctor():
                if state not in (OK, LIMITED, MISSING):
                    raise ValueError(f"unknown doctor state {state!r}")
                rows.append((str(name), state, str(text)))
        error = _guarded(area, "doctor", read)
        if error:
            stopped[area] = error
    with _lock:
        stopped.update({area: problem for (area, _step), problem in _broken.items()})
    rows += [(area, MISSING, f"This part of Harbor stopped with an error ({problem}).")
             for area, problem in sorted(stopped.items())]
    return rows


# -- the service's hooks -------------------------------------------------------------

def _shape(path: str) -> list[str]:
    """A route's path in parts, with every parameter written "{}" ("{*}": the rest)."""
    return [("{*}" if part.endswith(":path}") else "{}") if part.startswith("{") and part.endswith("}")
            else part for part in path.strip("/").split("/")]


def _meet(one: list[str], other: list[str]) -> bool:
    """Whether some address fits both shapes."""
    for a, b in zip(one, other):
        if "{*}" in (a, b):
            return True
        if a != b and "{" not in a and "{" not in b:
            return False
    return len(one) == len(other) or "{*}" in one[len(other):] + other[len(one):]


def _clash(path: str, methods: set[str], taken: list[tuple[str, set[str]]]) -> str:
    """The route already there that `path` would repeat or hide behind, or ""."""
    shape = _shape(path)
    for known, known_methods in taken:
        other = _shape(known)
        if shape == other or (methods & known_methods and _meet(shape, other)):
            return known
    return ""


def mount(app: Any) -> None:
    """Add every feature's routes after the service's own. A feature may not take, repeat
    or extend a path that is already there, under any method: whoever calls it would reach
    a different answer than the one that path is known and guarded for. What is refused is
    recorded against its area, and the rest still works."""
    from fastapi import APIRouter
    from fastapi.routing import APIRoute, APIWebSocketRoute, iter_route_contexts

    def known() -> list[tuple[str, set[str]]]:
        return [(route.path, set(route.methods or {"WEBSOCKET"}))
                for route in iter_route_contexts(app.router.routes) if route.path]

    def add(router: Any) -> list[str]:
        if not isinstance(router, APIRouter):
            raise TypeError("routers() must return FastAPI routers")
        if router.on_startup or router.on_shutdown:
            raise TypeError("a feature's router can't have startup work; use start(app)")
        taken, fine, refused = known(), [], []
        for route in router.routes:
            if not isinstance(route, (APIRoute, APIWebSocketRoute)):
                raise TypeError("routers() must return each router itself, not one inside another")
            clash = _clash(route.path, set(getattr(route, "methods", None) or {"WEBSOCKET"}), taken)
            if clash:
                refused.append(f"{route.path} is already used by {clash}")
            else:
                fine.append(route)
        # A copy: routes the feature adds to its own router later are not served.
        checked = APIRouter()
        checked.routes.extend(fine)
        app.include_router(checked)
        return refused

    for area, module in features().items():
        if not callable(getattr(module, "routers", None)):
            continue
        given: list = []
        refused: list[str] = []
        errors = [_guarded(area, "routes", lambda: given.extend(module.routers()))]
        errors += [_guarded(area, "routes", lambda: refused.extend(add(router))) for router in given]
        for problem in refused:
            log.error("Linux feature %s: %s", area, problem)
        if problem := next((found for found in (*errors, *refused) if found), ""):
            with _lock:
                _broken[area, "routes"] = problem


def start(app: Any, tasks: list) -> None:
    """Call every feature's start(app) once, on the service's event loop, then offer the
    tools whose executors are now there. `tasks` is the service's list of background tasks:
    what background() starts joins it, so shutdown and Reset Harbor stop it too."""
    global _tasks
    from service.linux import executors
    _tasks = tasks
    executors.bind(asyncio.get_running_loop())

    def run(module: Any) -> None:
        result = module.start(app)
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            raise TypeError("start() must not be async; use capabilities.background()")
    for area, module in features().items():
        if callable(getattr(module, "start", None)):
            error = _guarded(area, "start", lambda module=module: run(module))
            if error:
                with _lock:
                    _broken[area, "start"] = error
    apply()


def background(work: Coroutine, name: str) -> asyncio.Task:
    """Run `work` until it ends or Harbor quits. Call on the service's event loop."""
    async def guarded() -> None:
        try:
            await work
        except SystemExit as exc:           # asyncio would end the whole service with it
            raise RuntimeError("the work tried to stop Harbor") from exc
    task = asyncio.get_running_loop().create_task(guarded(), name=name)
    owner = _tasks
    owner.append(task)

    def ended(done: asyncio.Task) -> None:
        work.close()                        # cancelled before it began
        if done in owner:
            owner.remove(done)
        if not done.cancelled() and (error := done.exception()):
            log.error("Linux background work %s stopped: %s", name, type(error).__name__, exc_info=error)
    task.add_done_callback(ended)
    return task


FORGET_TIMEOUT = 20


_LEFT = "Harbor couldn't remove everything it saved for {} outside its own folder."


async def forget() -> list[str]:
    """Reset Harbor: every feature removes what it keeps outside Harbor's folder. Returns
    a sentence for each thing left behind; one feature failing never stops the others."""
    features()
    with _lock:
        left = [_LEFT.format(area) for area, step in sorted(_broken) if step == "load"]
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
        except (KeyboardInterrupt, asyncio.CancelledError):
            raise
        except BaseException:  # noqa: BLE001 - reported; the rest still goes
            log.exception("Linux feature %s could not be forgotten", area)
            left.append(_LEFT.format(area))
    return left
