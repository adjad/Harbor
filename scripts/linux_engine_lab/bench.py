"""Harbor's tool benchmark as Linux offers its tools. LAB_WORLD:
today     the tools this build has now; the rest are hidden, as in the app.
complete  the tools the other Linux parts are adding work too, with invented data.
The benchmark alone would offer every tool while the prompt says most don't exist."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import run_toolbench  # noqa: E402
from scripts.toolbench import runner  # noqa: E402

# Never on Linux, whatever the other parts add.
NEVER = {"run_applescript", "route_to_arrive"}
WORLD = os.environ["LAB_WORLD"]
assert WORLD in {"today", "complete"}
isolate = runner.isolate


def linux(*args, **kwargs):
    import asyncio
    import subprocess
    real = (subprocess.Popen.__init__, asyncio.create_subprocess_exec)
    result = isolate(*args, **kwargs)           # first: nothing may open the real data folder
    from service import hostplatform
    if os.environ.get("LAB_PRETEND_LINUX"):     # to try this file on another computer
        hostplatform.IS_LINUX = True
    assert hostplatform.IS_LINUX
    import service.tools  # noqa: F401
    from service.linux import capabilities, wording
    if WORLD == "complete":
        works = {name: "" for name in hostplatform.MAC_ONLY_TOOLS if name not in NEVER}
        capabilities.states = lambda: works
    capabilities.apply()
    # Full access needs a sandbox this process has proven (service/linux/sandbox.py); without one
    # it lapses and every write asks, so "full" would really measure the default mode.
    from service.linux import sandbox
    from service.safety import policy
    # The benchmark refuses subprocesses, and proving the sandbox starts bubblewrap: lift that
    # for the check alone, then put the benchmark's guard back before any case runs.
    # LAB_ACCESS=default skips the proof on purpose: the same head in the default mode, to compare.
    if os.environ.get("LAB_ACCESS", "full") == "full":
        guarded = (subprocess.Popen.__init__, asyncio.create_subprocess_exec)
        subprocess.Popen.__init__, asyncio.create_subprocess_exec = real
        try:
            form = sandbox.check()
        finally:
            subprocess.Popen.__init__, asyncio.create_subprocess_exec = guarded
        print(f"sandbox: {sandbox.known()[0]} {form}; {sandbox.why_not() or 'no failures'}", flush=True)
        if form is None or not policy.full_access_offer()[0]:
            raise SystemExit("no proven sandbox here, so Full access would not take effect")
    elif policy.full_access_offer()[0]:
        raise SystemExit("the default-mode arm has Full access in force")
    else:
        print("access: default mode (no sandbox proven, on purpose)", flush=True)
    from service.tools.registry import routable_tool_names
    print(f"world {WORLD}: {len(routable_tool_names())} tools; {wording.index_note()}", flush=True)
    return result


def enough_memory() -> bool:       # the benchmark's own check asks macOS
    if sys.platform != "linux":
        return True
    kb = dict(line.split(":", 1) for line in open("/proc/meminfo"))["MemAvailable"]
    return int(kb.split()[0]) > 1_000_000


run_toolbench._swap_ok = enough_memory
runner.isolate = linux
raise SystemExit(run_toolbench.main())
