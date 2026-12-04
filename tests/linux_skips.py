"""Test modules that cannot run off macOS, each with the reason.

Honoured only when ``sys.platform != "darwin"``: by the root ``conftest.py`` for
pytest modules (the module is reported as skipped with the reason, visible in
``-rs`` output) and by ``scripts/test_replay_failure_fixes.py`` for legacy script
modules, which pytest never collects. On macOS nothing here has any effect.

List a module only after reading it: it must execute a macOS tool or API for
real (codesign, security, swiftc with no skip of its own, osascript, libproc,
mlx, a Mach-O Node, the built-in oMLX engine). A module that merely mentions one,
or fakes it, belongs in the Linux run.
"""
from __future__ import annotations

import sys

_NODE = ("macOS only: needs a Mach-O Node binary in a macOS prefix "
         "(scripts/run_simulation_qa.py resolve_node_runtime)")

LINUX_SKIPPED_MODULES: dict[str, str] = {
    "tests/test_runtime_peer.py":
        "macOS only: attests real loopback peers through /usr/lib/libproc.dylib",
    "tests/test_day_plan_email.py":
        "macOS only: its native Mail fixtures compile Swift with swiftc and have no skip",
    "tests/browser_actions/test_action_executor.py":
        _NODE,
    "tests/browser_chrome/test_chrome_acquisition.py":
        _NODE,
    "tests/browser_dom/test_live_capture.py":
        _NODE,
    "tests/test_bundled_engine_api.py":
        "macOS only: the built-in oMLX engine can be selected only on a Mac, and its probes run in "
        "fresh interpreters",
    "tests/test_bundled_engine_startup.py":
        "macOS only: built-in oMLX engine start-up, which identifies the engine process through libproc",
}


def linux_skip_reason(relative: str, platform: str | None = None) -> str | None:
    """The skip reason for a repository-relative test path, or None to run it."""
    if (platform or sys.platform) == "darwin":
        return None
    return LINUX_SKIPPED_MODULES.get(relative)
