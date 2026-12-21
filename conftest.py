"""Repository-wide pytest safety bootstrap.

This file is imported before test modules, which is early enough to keep
service modules with import-time stores away from the user's real Harbor state.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import threading
import time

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
    # Keychain, and the Linux password store, are off for the whole run. Their launchers also
    # look at PYTEST_CURRENT_TEST, but pytest sets that only while a test runs, so a worker
    # thread that outlived its test used to get past them.
    "HARBOR_KEYCHAIN_LEGACY": "off",
})
os.environ.update(_KEPT_ENV)


class KeychainProgramRefused(PermissionError):
    """This test run tried to start the Keychain program."""


def _refuse_the_keychain_program(event: str, args: tuple) -> None:
    """Some callers (provider_credentials, platforms/credentials, study/connector) start
    `security` themselves and never look at the switch above. A test's stand-in doesn't get
    here, because it starts no process. This covers this process, not the ones it starts."""
    if event not in ("subprocess.Popen", "os.posix_spawn", "os.exec", "os.system"):
        return
    words = []
    for value in args[:2]:
        words += value if isinstance(value, (list, tuple)) else [value]
    words = [os.fsdecode(word) for word in words if isinstance(word, (str, bytes, os.PathLike))]
    programs = words[:2] + [command for flag, command in zip(words, words[1:]) if flag == "-c"]
    if any(os.path.basename(word.split()[0]) == "security" for word in programs if word.strip()):
        raise KeychainProgramRefused("a test run may not start the Keychain program (security)")


sys.addaudithook(_refuse_the_keychain_program)       # nothing can take it out again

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


@pytest.fixture(autouse=True)
def _shell_guard_works_as_on_a_mac(request, monkeypatch):
    """The suite acts out a Mac whose run_shell sandbox (sandbox-exec) works, as on every
    supported Mac. macOS refuses a sandbox inside another one, and Simulation QA and
    guard/run start every test inside one, so the real probe would answer "missing" there
    and policy would ask about every shell command (a test waiting on that card hangs).
    Tests marked real_shell_guard_probe ask the real question (tests/test_shell_sandbox.py)."""
    if request.node.get_closest_marker("real_shell_guard_probe") is None:
        try:
            from service.safety import policy
        except ImportError:          # no service dependencies installed
            pass
        else:
            monkeypatch.setattr(policy, "_macos_shell_guard_missing", lambda: False)
    yield


@pytest.fixture(autouse=True)
def _no_linux_features():
    """Tests that act as Linux see no feature file unless they choose some
    (capabilities.use_features), so what one area can do never changes another's tests."""
    from service.linux import capabilities
    capabilities.use_features({})
    yield
    capabilities.use_features({})


@pytest.fixture(autouse=True)
def _reset_local_inference_circuits():
    """Keep OMLXClient's startup 404/connect circuit breaker isolated per test."""
    mod = sys.modules.get("service.inference.omlx_client")
    if mod is not None and hasattr(mod, "reset_local_circuits"):
        mod.reset_local_circuits()
    yield
    mod = sys.modules.get("service.inference.omlx_client")
    if mod is not None and hasattr(mod, "reset_local_circuits"):
        mod.reset_local_circuits()


def pytest_sessionstart(session: pytest.Session) -> None:
    """Fail closed if Harbor storage escaped the disposable test directory."""
    from service.paths import MOE_DIR

    resolved = MOE_DIR.resolve()
    if resolved == _REAL_HARBOR_HOME or not resolved.is_relative_to(_ISOLATED_ROOT):
        raise pytest.UsageError(
            f"refusing to run tests with Harbor state at {resolved}; "
            f"expected a path under {_ISOLATED_ROOT}"
        )


# One-shot service threads that write under the data home and that nothing joins: the
# use log's latch save, the two behavior cards (behavior.db), Gmail's Keychain sync
# (gmail.json), Study's prepare run (study.db) and the Linux engine's downloads. tests/test_use_log.py checks this
# list against every thread service/ starts.
_ONE_SHOT_WRITERS = frozenset({"use-log-latch", "harbor-behavior-card", "harbor-style-card",
                               "gmail-keychain-sync", "study-prepare", "engine-downloads"})
_WRITER_WAIT_S = 30.0


def _stop_background_writers() -> None:
    """Stop or wait out service threads that write under the test home before it is
    deleted. A writer still at work creates files inside the tree while it is removed
    ("Directory not empty"): the use log's writer, handling lines queued by the last
    tests, did exactly that. Modules are looked up, never imported here; a writer that
    does not end in time is an error that names it, not a silent wait."""
    use_log = sys.modules.get("service.inference.use_log")
    if use_log is not None and not use_log.close():
        raise RuntimeError(
            "the use log (service/inference/use_log.py) did not stop its writer in time, so "
            f"it may still be writing under the test home {_ISOLATED_ROOT}")
    store = sys.modules.get("service.platforms.store")
    if store is not None:
        store._reset_for_tests()     # cancels the chat store's pending save timers
    saving = getattr(store, "_write", None)
    end = time.monotonic() + _WRITER_WAIT_S
    for thread in threading.enumerate():
        if thread is threading.current_thread():
            continue
        if thread.name in _ONE_SHOT_WRITERS:
            what = f"the service thread {thread.name!r}"
        elif saving is not None and getattr(thread, "function", None) is saving:
            what = "a chat store save (service/platforms/store.py)"   # a timer that had fired
        else:
            continue
        thread.join(max(end - time.monotonic(), 0.0))
        if thread.is_alive():
            raise RuntimeError(
                f"{what} was still running {_WRITER_WAIT_S:g} s after the tests ended, so it "
                f"may still be writing under the test home {_ISOLATED_ROOT}")


def _clean_up_after(stop, cleanup) -> None:
    """stop(), then cleanup() whatever happened. When stop raised, the test home is still
    removed as far as it can be and stop's error (which names the writer) is the one
    reported: a "Directory not empty" from removing a tree that writer is still filling
    would only hide it."""
    try:
        stop()
    except BaseException:
        try:
            cleanup()
        except Exception:  # noqa: BLE001 - the writer's error below says why
            pass
        raise
    cleanup()


def pytest_unconfigure(config: pytest.Config) -> None:
    _clean_up_after(_stop_background_writers, _PYTEST_STATE.cleanup)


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
