"""Run the shared suite as the Mac it was written for, on any host.

The service reads which system it is on from ``service.hostplatform``. Off macOS
that would send every test of the Mac engine, endpoint and tool logic down the
Linux branch, which refuses to work without the Linux launcher's engine settings.
Those tests fake the engine and the Apple tools, so they mean the same thing on
any host once the flags say "Apple silicon Mac": the same idea as
``HARBOR_PERF_CLASS=m5_pro`` in the root ``conftest.py``.

Only the tests use this. Nothing in a running Harbor can select another platform.
Tests of the Linux branch set the flags themselves with monkeypatch.

Two entry points:
  - ``pin()``: called by the root ``conftest.py`` before any test module loads.
  - ``python tests/reference_platform.py tests/test_x.py``: what the regression
    runner uses off macOS for the legacy script modules, which pytest never loads.
"""
from __future__ import annotations

import platform
import runpy
import sys

_HOST_MACHINE = platform.machine


def pin() -> bool:
    """Off macOS, make ``service.hostplatform`` report an Apple silicon Mac.
    Returns whether it changed anything."""
    if sys.platform == "darwin":
        return False
    from service import hostplatform

    def intel_mac() -> bool:
        # The host's own x86-64 is not an Intel Mac. A test that swaps
        # platform.machine to act out an Intel Mac still gets one.
        return (hostplatform.IS_MACOS and platform.machine is not _HOST_MACHINE
                and platform.machine() == "x86_64")

    hostplatform.IS_MACOS = True
    hostplatform.IS_LINUX = False
    hostplatform.IS_INTEL_MAC = False
    hostplatform.intel_mac = intel_mac
    return True


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: python tests/reference_platform.py tests/test_x.py [args]")
    _script = sys.argv[1]
    sys.argv = sys.argv[1:]
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
    pin()
    runpy.run_path(_script, run_name="__main__")
