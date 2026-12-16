"""Harbor's local models on Linux: llama.cpp, owned by the service (service/engine/linux)."""
from __future__ import annotations

import os

from service import hostplatform
from service.engine.linux import OWNER_ENV, managed

AREA = "engine"
TOOLS = {}


def tools() -> dict[str, str]:
    return {}


def _ours() -> bool:
    """Also in `harbor doctor`'s own process, which the launcher didn't start. A service
    whose launcher runs the engine was given the engine's address."""
    if not hostplatform.IS_LINUX or os.environ.get("HARBOR_ENGINE_URL"):
        return False
    return os.environ.get(OWNER_ENV, "service") == "service"


def _runtime():
    """The service's own engine; in any other process, one that only looks."""
    from service.engine.linux import layout, runtime
    layout.only_looking = not managed()
    engine = runtime.current()
    engine.state.keep = managed()
    return engine


def probe() -> None:
    """List the graphics devices, for a process that has just started. It touches no engine
    and saves nothing: over SSH, say, it may see other devices than the service does."""
    if _ours():
        _runtime().devices()


def doctor() -> list[tuple[str, str, str]]:
    """From what is already known: nothing is started or measured for this."""
    if not _ours():
        return []
    from service.engine.linux import choose, layout
    from service.engine.linux.devices import CPU_KIND
    engine = _runtime()
    if engine._devices is None:
        return [("Local model", "limited", "Harbor is still looking at this computer.")]
    rows = []
    plans = engine.ladder()
    if plans:
        plan, speed = plans[0], engine._speed_of(plans[0])
        pace = f", about {speed.write_tps:.0f} words or word parts a second" if speed else ", not measured yet"
        where = "the processor" if plan.device.kind == CPU_KIND else plan.device.label
        slow = speed is not None and speed.turn_seconds > choose.COMFORTABLE_TURN_S * 2
        unchecked = not managed() and not layout.checked(layout.lock().model(plan.model).file)
        rows.append(("Local model", "limited" if slow or unchecked else "ok", f"Runs on {where}{pace}."
                     + (" Harbor checks the model file when it next starts." if unchecked else "")))
    elif engine.recommended() is not None:
        rows.append(("Local model", "missing", "No model is downloaded yet. Harbor's setup downloads one."))
    else:
        from service.engine.linux.runtime import no_room_text
        rows.append(("Local model", "missing", no_room_text(engine._read_memory())))
    in_file, wrong = engine.state.set_by_file()
    if wrong:
        rows.append(("Engine settings", "limited", f"{engine.state.config} has values Harbor can't use, so it "
                                                   f"ignores them: {', '.join(wrong)}."))
    elif in_file:
        rows.append(("Engine settings", "ok", f"{engine.state.config} sets {', '.join(in_file)}, "
                                              "which wins over Settings."))
    failed = [key.partition(":")[2] for key in engine.state.refused() if not key.startswith("cpu:")]
    if failed:
        rows.append(("Graphics", "limited", f"{failed[0]} didn't pass Harbor's test, so the processor is used. "
                                            "A newer graphics driver may fix it."))
    elif engine._no_device_reason:
        rows.append(("Graphics", "limited", f"{engine._no_device_reason} Harbor uses the processor."))
    return rows


def start(app) -> None:
    if managed():
        from service.engine.linux import api, runtime
        from service.linux import capabilities
        api.register_cuda()
        capabilities.background(runtime.run(), "engine")


def routers() -> list:
    if not managed():
        return []
    from service.engine.linux.api import router
    return [router]
