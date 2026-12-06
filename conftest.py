"""Repository-wide pytest safety bootstrap.

This file is imported before test modules, which is early enough to keep
service modules with import-time stores away from the user's real Harbor state.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile

import pytest

from tests.linux_skips import linux_skip_reason
from tests.reference_platform import pin as _pin_reference_platform


_REPO_ROOT = Path(__file__).resolve().parent
_REAL_HARBOR_HOME = (Path.home() / ".moe").resolve()
_PYTEST_STATE = tempfile.TemporaryDirectory(prefix="harbor-pytest-state-")
_ISOLATED_ROOT = Path(_PYTEST_STATE.name).resolve()

# Never inherit an opt-in that could activate live tests, host credentials, or
# installed templates. Tests that need one set it explicitly with monkeypatch.
# Two documented switches are kept, because stripping them makes them dead: the
# first only turns a skipped ML-DSA test into a failure, the second runs the
# read-only Mail scripts and itself needs Mail open and the person's consent.
_KEPT_SWITCHES = ("HARBOR_REQUIRE_PQ", "HARBOR_RUN_MAIL_SCRIPTS")
_KEPT_ENV = {k: os.environ[k] for k in _KEPT_SWITCHES if k in os.environ}
for _key in tuple(os.environ):
    if _key.startswith("HARBOR_"):
        os.environ.pop(_key, None)

os.environ.update({
    "HARBOR_HOME": str(_ISOLATED_ROOT / "harbor"),
    "HARBORAIR_HOME": str(_ISOLATED_ROOT / "air"),
    "HARBOR_TEST_PYTHON": sys.executable,
    # Time budgets scale with the chip (service/inference/throughput.py). Tests run
    # as the M5 Pro the fixed budgets were tuned on, whatever Mac or CI runner they
    # are on; tests for slower Macs force their own class with monkeypatch.
    "HARBOR_PERF_CLASS": "m5_pro",
    "PYTHONDONTWRITEBYTECODE": "1",
})
os.environ.update(_KEPT_ENV)

# service/local_http.py refuses any request whose Host is not this Mac's
# loopback address. In-process test clients use made-up names instead, so the
# names in use are allowed here, for the test run only. A running Harbor never
# loads this file and keeps the set empty. tests/test_local_http_guard.py
# empties it again to check the real rules.
_IN_PROCESS_TEST_HOSTS = frozenset({
    "testserver",                # Starlette's TestClient default
    "test", "fixture",
    "test.invalid", "fixture.invalid", "synthetic.invalid",
})
# Off macOS the suite still runs as the Mac it was written for; see
# tests/reference_platform.py. Before any service module reads the flags.
_pin_reference_platform()

try:
    from service import local_http as _local_http
except ImportError:              # no web stack installed, so no guarded app either
    pass
else:
    _local_http._TEST_HOSTS.update(_IN_PROCESS_TEST_HOSTS)


@pytest.fixture(autouse=True)
def _reader_children_unsandboxed_off_macos(monkeypatch):
    """Off macOS there is no sandbox-exec, so the Mac document reader this suite acts out
    (tests/reference_platform.py) could never apply its sandbox and would refuse every file
    that is not the person's own. Its children run as with CHILD_SANDBOX off on a Mac.
    tests/test_audit_document_child_sandbox.py switches the sandbox logic back on to test it."""
    if sys.platform != "darwin":
        try:
            from service import documents
        except ImportError:          # no service dependencies installed
            pass
        else:
            monkeypatch.setattr(documents, "CHILD_SANDBOX", False)
    yield


def pytest_sessionstart(session: pytest.Session) -> None:
    """Fail closed if Harbor storage escaped the disposable test directory."""
    from service.paths import MOE_DIR

    resolved = MOE_DIR.resolve()
    if resolved == _REAL_HARBOR_HOME or not resolved.is_relative_to(_ISOLATED_ROOT):
        raise pytest.UsageError(
            f"refusing to run tests with Harbor state at {resolved}; "
            f"expected a path under {_ISOLATED_ROOT}"
        )


def pytest_unconfigure(config: pytest.Config) -> None:
    _PYTEST_STATE.cleanup()


class _LinuxSkippedTest(pytest.Item):
    def runtest(self) -> None:
        pytest.skip(self.parent.skip_reason)

    def reportinfo(self):
        return self.path, None, self.name


class _LinuxSkippedModule(pytest.File):
    """Stands in for a module that needs macOS without importing it. It yields
    one test that skips with the reason: a module-level skip alone would leave
    pytest with nothing collected (exit 5), which the runner counts as a failure."""

    skip_reason = ""

    def collect(self):
        return [_LinuxSkippedTest.from_parent(self, name="needs_macos")]


@pytest.hookimpl(tryfirst=True)
def pytest_pycollect_makemodule(module_path: Path, parent: pytest.Collector):
    # Off macOS only; tests/linux_skips.py lists the modules and why.
    try:
        relative = module_path.resolve().relative_to(_REPO_ROOT).as_posix()
    except ValueError:
        return None
    reason = linux_skip_reason(relative)
    if reason is None:
        return None
    module = _LinuxSkippedModule.from_parent(parent, path=module_path)
    module.skip_reason = f"{relative}: {reason}"
    return module
