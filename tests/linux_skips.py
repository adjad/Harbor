"""Test modules that cannot run off macOS, each with the reason.

Honoured only when ``sys.platform != "darwin"``: by the root ``conftest.py`` for
pytest modules (the module is reported as skipped with the reason, visible in
``-rs`` output) and by ``scripts/test_replay_failure_fixes.py`` for legacy script
modules, which pytest never collects. On macOS nothing here has any effect.

List a module only after reading it: it must execute a macOS tool or API for
real (codesign, security, swiftc with no skip of its own, osascript, libproc,
mlx). A module that merely mentions one, or fakes it, belongs in the Linux run.
"""
from __future__ import annotations

import sys

LINUX_SKIPPED_MODULES: dict[str, str] = {
    "tests/test_runtime_peer.py":
        "macOS only: attests real loopback peers through /usr/lib/libproc.dylib",
    "tests/test_day_plan_email.py":
        "macOS only: its native Mail fixtures compile Swift with swiftc and have no skip",
}


def linux_skip_reason(relative: str, platform: str | None = None) -> str | None:
    """The skip reason for a repository-relative test path, or None to run it."""
    if (platform or sys.platform) == "darwin":
        return None
    return LINUX_SKIPPED_MODULES.get(relative)
