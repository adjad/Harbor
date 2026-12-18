"""The service serves while macOS's privacy prompt holds a look into a person's folder.

A re-signed build asked "Harbor would like to access files in your Downloads folder", and
until it was answered the backend sat at "Waiting for application startup" for 36 minutes:
the lifespan awaited the engine's prepare(), which looked in the person's model folders
(Desktop, Documents, a folder chosen in Settings) and macOS held that call. Now only the
engine start waits for those folders; startup writes the engine's key from Harbor's own
folder and serves. Skills (whose declared folders are resolved) and saving the first-launch
engine choice get a bounded wait, across the whole app's startup.

Every folder here is invented under tmp_path, and the home folder is an invented one too,
so no test ever looks in the real Desktop, Documents or Downloads. The "prompt" is a stub
blocked on a threading.Event the test controls, released before the test ends. No socket,
no engine, no model.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import contextvars
import threading
import time
from pathlib import Path

import pytest

import service.skills.tools  # noqa: F401  (registered into the real registry first)
import service.tools  # noqa: F401
from service import advanced_settings, hostplatform
from service.engine import manager as engine_manager
from service.engine import runtime

# Far longer than startup may take, far shorter than a test hang.
PROMPT_HELD_SECONDS = 20


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An invented home folder: the usual model folders are looked for here, never in the
    real ~/Desktop or ~/Documents, whatever HOME the test run has."""
    invented = tmp_path / "home"
    invented.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: invented))
    # A Mac whose engine listed the Desktop and Documents model folders before: only there
    # does Harbor still look in them (tests/test_any_user.py covers a new Mac).
    monkeypatch.setattr(engine_manager, "_listed_before",
                        lambda: {str(invented / rel) for rel in engine_manager.USER_MODEL_DIRS})
    return invented


@pytest.fixture
def engine_home(tmp_path, monkeypatch, home):
    """runtime.manager() made over an invented engine folder, with no folders chosen in
    Settings (never the real settings file), and made afresh after."""
    code, data = tmp_path / "engine-code", tmp_path / "engine-data"
    code.mkdir()
    monkeypatch.setattr(runtime, "engine_code_root", lambda: code)
    monkeypatch.setattr(runtime, "engine_data_dir", lambda: data)
    monkeypatch.setattr(runtime, "_manager", None)
    monkeypatch.setattr(advanced_settings, "custom_folders", lambda path=None: None)
    yield data
    runtime._manager = None


@pytest.fixture
def prompt():
    """A look into a protected folder that macOS holds until `answer` is set."""
    answer = threading.Event()
    entered = threading.Event()
    yield answer, entered
    answer.set()                      # never leave a thread waiting


def _held_folder(answer, entered, found):
    def look(*args, **kwargs):
        entered.set()
        assert answer.wait(PROMPT_HELD_SECONDS), "the test never answered the prompt"
        return found
    return look


def _refuse(monkeypatch, protected: Path):
    """macOS says no: any look inside `protected` fails as it does on a Mac (EPERM)."""
    real_is_dir, real_is_symlink = Path.is_dir, Path.is_symlink

    def inside(path: Path) -> bool:
        return path == protected or protected in path.parents

    def is_dir(self, *args, **kwargs):
        if inside(self):
            raise PermissionError(1, "Operation not permitted", str(self))
        return real_is_dir(self, *args, **kwargs)

    def is_symlink(self):
        if inside(self):
            raise PermissionError(1, "Operation not permitted", str(self))
        return real_is_symlink(self)
    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setattr(Path, "is_symlink", is_symlink)


def _settings(data: Path) -> dict:
    return json.loads((data / "base" / "settings.json").read_text())


# -- the engine manager ------------------------------------------------------------------

def test_making_the_manager_and_its_key_never_look_in_the_persons_folders(engine_home, monkeypatch):
    looked = []
    monkeypatch.setattr(runtime, "_extra_dirs", lambda layout: looked.append(layout) or [])
    assert runtime.write_key() is True
    key = _settings(engine_home)["auth"]["api_key"]
    assert key == runtime.manager().api_key and len(key) >= 32
    assert runtime.write_key() is False                  # already there: not written again
    assert looked == [], "startup's part must not look for model folders"
    runtime.prepare()                                    # the engine's own prepare does
    assert len(looked) == 1
    runtime.prepare()
    assert len(looked) == 1, "found once, not at every engine start"


def test_the_key_is_added_beside_what_the_settings_already_hold(engine_home):
    base = engine_home / "base"
    base.mkdir(parents=True)
    (base / "settings.json").write_text(json.dumps({"server": {"port": 1234}, "extra": {"kept": True}}))
    assert runtime.write_key() is True
    saved = _settings(engine_home)
    assert saved["extra"] == {"kept": True} and saved["server"] == {"port": 1234}
    assert saved["auth"]["api_key"] == runtime.manager().api_key


def test_an_engine_start_waits_for_the_folder_answer_and_then_lists_it(engine_home, tmp_path,
                                                                     monkeypatch, prompt):
    answer, entered = prompt
    shared = tmp_path / "Invented Downloads" / "models"
    monkeypatch.setattr(runtime, "_extra_dirs", _held_folder(answer, entered, [shared]))
    runtime.write_key()
    engine = runtime.manager()
    background = threading.Thread(target=runtime.prepare)      # what startup leaves running
    background.start()
    assert entered.wait(5)
    start = threading.Thread(target=engine.prepare)            # an engine start's own prepare
    start.start()
    start.join(0.3)
    assert start.is_alive(), "the engine start must wait for the folders, not race past them"
    answer.set()
    background.join(5)
    start.join(5)
    assert not background.is_alive() and not start.is_alive()
    assert str(shared) in _settings(engine_home)["model"]["model_dirs"]


def test_a_refused_usual_folder_is_named_plainly_and_left_out(engine_home, home, monkeypatch, capsys):
    # The real finder (runtime._extra_dirs -> advanced_settings.engine_folders ->
    # manager.user_model_dirs), with macOS refusing Desktop.
    (home / "Desktop/OMLX_Model_Files").mkdir(parents=True)
    (home / "Documents/OMLX_Model_Files").mkdir(parents=True)
    _refuse(monkeypatch, home / "Desktop")
    runtime.write_key()
    runtime.prepare()
    dirs = _settings(engine_home)["model"]["model_dirs"]
    assert str(home / "Documents/OMLX_Model_Files") in dirs
    assert not any("Desktop" in d for d in dirs)
    out = capsys.readouterr().out
    assert "macOS did not let Harbor look in ~/Desktop/OMLX_Model_Files" in out
    assert "Privacy & Security" in out and "Operation not permitted" not in out


def test_a_refused_chosen_folder_is_named_plainly_and_left_out(engine_home, home, monkeypatch, capsys):
    chosen = home / "Downloads" / "Invented Models"
    chosen.mkdir(parents=True)
    monkeypatch.setattr(advanced_settings, "custom_folders", lambda path=None: [str(chosen)])
    _refuse(monkeypatch, home / "Downloads")
    runtime.write_key()
    runtime.prepare()
    assert _settings(engine_home)["model"]["model_dirs"] == [str(runtime.manager().layout.models_dir)]
    assert "macOS did not let Harbor look in ~/Downloads/Invented Models" in capsys.readouterr().out


def test_a_newer_choice_in_settings_beats_a_search_still_waiting(engine_home, tmp_path, monkeypatch, prompt):
    answer, entered = prompt
    old, new = tmp_path / "old-choice", tmp_path / "new-choice"
    monkeypatch.setattr(runtime, "_extra_dirs", _held_folder(answer, entered, [old]))
    engine = runtime.manager()
    background = threading.Thread(target=runtime.prepare)
    background.start()
    assert entered.wait(5)
    engine.choose_folders([new])        # the person saves new folders meanwhile
    answer.set()
    background.join(5)
    assert not background.is_alive()
    assert engine.extra_model_dirs == [new]
    engine.prepare()
    dirs = _settings(engine_home)["model"]["model_dirs"]
    assert str(new) in dirs and str(old) not in dirs


def test_the_cap_writer_runs_under_the_prepare_lock(engine_home, monkeypatch, prompt):
    answer, entered = prompt
    monkeypatch.setattr(runtime, "_extra_dirs", lambda layout: [])
    engine = runtime.manager()
    held = threading.Thread(target=engine.prepare, args=(_held_folder(answer, entered, None),))
    held.start()
    assert entered.wait(5)
    other = threading.Thread(target=engine.prepare)
    other.start()
    other.join(0.3)
    assert other.is_alive(), "a second writer waits while `then` still writes"
    answer.set()
    held.join(5)
    other.join(5)
    assert not held.is_alive() and not other.is_alive()


def test_quitting_while_the_start_waits_for_the_answer_never_launches(engine_home, monkeypatch, prompt):
    answer, entered = prompt
    monkeypatch.setattr(runtime, "_extra_dirs", _held_folder(answer, entered, []))
    engine = runtime.manager()
    engine.launcher = ["/usr/bin/false"]          # never reached: nothing may launch
    launched = []
    monkeypatch.setattr(engine_manager.subprocess, "Popen", lambda *a, **k: launched.append(a))
    errors = []

    def start():
        try:
            engine.start()
        except engine_manager.EngineError as error:
            errors.append(str(error))
    starting = threading.Thread(target=start)
    starting.start()
    assert entered.wait(5)
    began = time.monotonic()
    engine.close(0.1, lock_wait=0.2)              # returns: it does not wait for the answer
    assert time.monotonic() - began < 2
    answer.set()
    starting.join(5)
    assert launched == [] and errors and "quitting" in errors[0]


def test_quitting_stops_a_running_engine_even_without_the_lock(engine_home):
    engine = runtime.manager()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    engine._proc = child
    # A start stuck in prepare() holds the lock on ANOTHER thread: the lock is re-entrant, so
    # holding it on this one would let close() straight in and never reach the lock-free stop.
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with engine._lock:
            held.set()
            release.wait(20)
    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(5)
    try:
        assert not engine._lock.acquire(timeout=0.05), "the lock must really be out of reach"
        began = time.monotonic()
        engine.close(1.0, lock_wait=0.2)
        assert time.monotonic() - began < 3
        assert child.poll() is not None, "a running engine must still be stopped"
    finally:
        release.set()
        holder.join(5)
        if child.poll() is None:
            child.kill()
        child.wait(5)


def test_quitting_with_the_lock_free_stops_as_before(engine_home):
    engine = runtime.manager()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    engine._proc = child
    try:
        engine.close(1.0)
        assert child.poll() is not None and engine._proc is None and engine._closed
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(5)


# -- the service's startup (service/main.py lifespan) ------------------------------------

def _quiet_start(monkeypatch, *, bundled: bool):
    """Every lifespan step stubbed except the engine's (runtime) and the step under test."""
    from service import (attachment_store, gmail_source, google_workspace, identity, main, nodes,
                         omlx_cache, personal_style, skills)
    from service.assistant import scheduler
    from service.browser import host as browser_host
    from service.config import quarantine
    from service.engine import api as engine_api, downloads
    from service.memory.api import worker as memory_worker
    from service.platforms import registry as chat_platforms
    from service.tools import timers_alarms

    def background(*args, **kwargs):
        async def idle():
            return None
        return idle()

    class Client:
        managed = True

        async def ensure_only(self, *models):
            pass

        async def aclose(self):
            pass

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.delenv("HARBOR_LAUNCH_NONCE", raising=False)
    monkeypatch.setattr(main, "_chain_sigterm", lambda loop: None)
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)
    monkeypatch.setattr(hostplatform, "hide_mac_only_tools", lambda: [])
    monkeypatch.setattr(identity, "refuse_sandbox_on_production_port", lambda *a, **k: None)
    monkeypatch.setattr(quarantine, "check", lambda: None)
    monkeypatch.setattr(quarantine, "watch", background)
    monkeypatch.setattr(main, "remote_only_profile", lambda: None)
    monkeypatch.setattr(main, "is_bundled", lambda: bundled)
    monkeypatch.setattr(engine_api, "persist_default", lambda: None)
    monkeypatch.setattr(runtime, "reap_orphan", lambda: False)
    monkeypatch.setattr(downloads, "warm_checks", lambda: None)
    monkeypatch.setattr(main, "client", None, raising=False)
    monkeypatch.setattr(main, "OMLXClient", Client)
    monkeypatch.setattr(main, "role_to_model", lambda role: "example-fast-model")
    monkeypatch.setattr(main, "_sync_keep_warm", lambda: None)
    monkeypatch.setattr(main, "ensure_omlx", nothing)
    monkeypatch.setattr(main, "cloud_super_model_enabled", lambda: False)
    monkeypatch.setattr(skills, "scan", lambda: (0, {}, []))
    monkeypatch.setattr(skills, "publish", lambda *a: {})
    monkeypatch.setattr(google_workspace, "ensure_env", lambda: None)
    monkeypatch.setattr(google_workspace, "sync_credentials", lambda *a, **k: None)
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda: {})
    monkeypatch.setattr(main.mcp_manager, "start", background)
    monkeypatch.setattr(main.mcp_manager, "stop", nothing)
    monkeypatch.setattr(main.research_manager.store, "purge_stale_bodies", lambda *a, **k: None)
    monkeypatch.setattr(main.research_cache, "purge_older_than", lambda *a, **k: None)
    monkeypatch.setattr(omlx_cache, "ensure_cap", lambda *a, **k: False)
    monkeypatch.setattr(omlx_cache, "maintain", lambda *a, **k: None)
    monkeypatch.setattr(omlx_cache, "run", background)
    monkeypatch.setattr(main.idle_unloader, "run", background)
    monkeypatch.setattr(scheduler, "run", background)
    monkeypatch.setattr(gmail_source, "run", background)
    monkeypatch.setattr(nodes, "run", background)
    monkeypatch.setattr(memory_worker, "run", background)
    monkeypatch.setattr(main.store, "clear_old_text", lambda *a, **k: None)
    monkeypatch.setattr(attachment_store, "prune_if_due", lambda *a, **k: None)
    monkeypatch.setattr(timers_alarms, "rearm_all", lambda: None)
    monkeypatch.setattr(chat_platforms, "start_all", background)
    monkeypatch.setattr(chat_platforms, "stop_all", nothing)
    monkeypatch.setattr(browser_host, "start_from_environment", lambda *a, **k: None)
    monkeypatch.setattr(personal_style, "recover", lambda: False)
    return main


def _run_held(main, inside, *, release, whole_app=False):
    """Start the lifespan, run `inside()` at its yield, stop it, then answer the prompt.

    `whole_app`: the real app's merged lifespan (main's, then the engine router's), as
    uvicorn runs it before serving, instead of main's alone. Returns (seconds to reach the
    yield, seconds to stop). The prompt is answered only after the stop, so both are
    measured with the held call still waiting."""
    timings = {}

    async def go():
        began = time.monotonic()
        context = main.app.router.lifespan_context(main.app) if whole_app else main.lifespan(None)
        try:
            async with context:
                timings["ready"] = time.monotonic() - began
                await inside()
                stopping = time.monotonic()
            timings["stopped"] = time.monotonic() - stopping
        finally:
            release.set()             # before asyncio.run waits for its worker threads
    asyncio.run(asyncio.wait_for(go(), 30))
    return timings["ready"], timings["stopped"]


def test_startup_serves_while_a_model_folder_waits_for_macos(engine_home, tmp_path, monkeypatch, prompt,
                                                             capsys):
    answer, entered = prompt
    shared = tmp_path / "Invented Downloads" / "models"
    monkeypatch.setattr(runtime, "_extra_dirs", _held_folder(answer, entered, [shared]))
    main = _quiet_start(monkeypatch, bundled=True)
    seen = {}

    async def inside():
        # Startup is done while the look is still held...
        assert entered.wait(5) and not answer.is_set()
        # ...the client's key was written first, from Harbor's own folder...
        seen["key"] = _settings(engine_home)["auth"]["api_key"]
        # ...and the engine start (the feature that needs the folders) waits for the answer.
        starting = asyncio.ensure_future(asyncio.to_thread(runtime.manager().prepare))
        done, _ = await asyncio.wait({starting}, timeout=0.3)
        seen["start waited"] = not done
        starting.cancel()

    ready, stopped = _run_held(main, inside, release=answer)
    assert ready < 3, f"startup took {ready:.1f} s behind a held folder"
    assert stopped < 5, f"quitting took {stopped:.1f} s behind a held folder"
    assert seen["key"] == runtime.manager().api_key
    assert seen["start waited"] is True
    assert "[lifecycle] serving" in capsys.readouterr().out


def test_the_prompt_cache_cap_waits_for_the_background_prepare(engine_home, tmp_path, monkeypatch, prompt):
    from service import omlx_cache
    answer, entered = prompt
    monkeypatch.setattr(runtime, "_extra_dirs", _held_folder(answer, entered, []))
    main = _quiet_start(monkeypatch, bundled=True)
    capped = threading.Event()
    monkeypatch.setattr(omlx_cache, "ensure_cap", lambda *a, **k: capped.set())

    async def inside():
        assert entered.wait(5)
        assert not capped.is_set(), "not on the loop, and not before the held prepare"
        answer.set()
        for _ in range(250):
            if capped.is_set():
                break
            await asyncio.sleep(0.02)
        assert capped.is_set(), "it runs once the prepare is done"
    _run_held(main, inside, release=answer)


def test_a_refused_model_folder_never_stops_startup(engine_home, home, monkeypatch, capsys):
    (home / "Documents/OMLX_Model_Files").mkdir(parents=True)
    _refuse(monkeypatch, home / "Documents")
    main = _quiet_start(monkeypatch, bundled=True)

    async def inside():
        for _ in range(100):                          # the background prepare finishes
            if (engine_home / "base" / "model_settings.json").exists():
                break
            await asyncio.sleep(0.02)
    ready, _ = _run_held(main, inside, release=threading.Event())
    assert ready < 3
    out = capsys.readouterr().out
    assert "[lifecycle] serving" in out
    assert "macOS did not let Harbor look in ~/Documents/OMLX_Model_Files" in out
    assert _settings(engine_home)["model"]["model_dirs"] == [str(runtime.manager().layout.models_dir)]


def test_the_whole_app_serves_while_saving_the_engine_choice_waits(engine_home, monkeypatch, prompt, capsys):
    # The engine router's own lifespan runs after main's, before serving: it must not wait again.
    from service.engine import api as engine_api
    answer, entered = prompt
    main = _quiet_start(monkeypatch, bundled=False)
    monkeypatch.setattr(engine_api, "persist_default", _held_folder(answer, entered, None))
    monkeypatch.setattr(main, "_STARTUP_STEP_SECONDS", 0.2)

    async def inside():
        assert entered.is_set() and not answer.is_set()

    ready, stopped = _run_held(main, inside, release=answer, whole_app=True)
    assert ready < 3, f"the app took {ready:.1f} s to start serving behind a held save"
    assert stopped < 5
    assert "[lifecycle] saving the engine choice is still running" in capsys.readouterr().out


def test_the_engine_router_alone_bounds_its_own_save(monkeypatch, prompt):
    from fastapi import FastAPI
    from service.engine import api as engine_api
    answer, entered = prompt
    monkeypatch.setattr(engine_api, "persist_default", _held_folder(answer, entered, None))
    monkeypatch.setattr(engine_api, "_PERSIST_WAIT_SECONDS", 0.2)
    app = FastAPI()
    app.include_router(engine_api.router)

    async def go():
        began = time.monotonic()
        try:
            async with app.router.lifespan_context(app):
                assert time.monotonic() - began < 3
        finally:
            answer.set()
    asyncio.run(asyncio.wait_for(go(), 30))


# -- skills ------------------------------------------------------------------------------

def test_a_skill_folder_waiting_for_macos_is_bounded_and_published_on_the_loop(monkeypatch, prompt, capsys):
    from service import skills
    answer, entered = prompt
    main = _quiet_start(monkeypatch, bundled=False)
    monkeypatch.setattr(skills, "scan", _held_folder(answer, entered, (7, {}, [])))
    published = []
    monkeypatch.setattr(skills, "publish", lambda *a: published.append((a, threading.get_ident())) or {})
    monkeypatch.setattr(main, "_STARTUP_STEP_SECONDS", 0.2)
    loop_thread = {}

    async def inside():
        loop_thread["id"] = threading.get_ident()
        assert entered.is_set() and published == []
        answer.set()                                  # the person answers while serving
        for _ in range(250):
            if published:
                break
            await asyncio.sleep(0.02)

    ready, stopped = _run_held(main, inside, release=answer)
    assert ready < 3 and stopped < 5
    assert published == [((7, {}, []), loop_thread["id"])], \
        "late skills change the tool registry on the event loop, never from the worker thread"
    out = capsys.readouterr().out
    assert "[lifecycle] loading skills is still running" in out
    assert out.index("loading skills is still running") < out.index("[lifecycle] serving")


def test_skills_read_in_time_are_published_before_serving(monkeypatch, capsys):
    from service import skills
    main = _quiet_start(monkeypatch, bundled=False)
    scanned_on, published_on = [], []
    monkeypatch.setattr(skills, "scan", lambda: scanned_on.append(threading.get_ident()) or (1, {}, []))
    monkeypatch.setattr(skills, "publish", lambda *a: published_on.append(threading.get_ident()) or {})
    loop_thread = {}

    async def inside():
        loop_thread["id"] = threading.get_ident()
        assert published_on, "published before serving, as before"
    _run_held(main, inside, release=threading.Event())
    assert scanned_on and scanned_on[0] != loop_thread["id"], "read off the loop"
    assert published_on == [loop_thread["id"]], "published on the loop"
    assert "still running" not in capsys.readouterr().out


def test_a_stale_skill_scan_never_replaces_a_newer_reload(monkeypatch):
    from service import skills
    from service.skills import tools as skill_tools
    applied = []
    monkeypatch.setattr(skill_tools, "apply_skill_tools", lambda planned: applied.append(planned) or [])
    monkeypatch.setattr(skills, "_skills", {})
    monkeypatch.setattr(skills, "_generation", 0)
    monkeypatch.setattr(skills, "_published", 0)
    scans = iter([{"startup": "invented"}, {"reload": "invented"}])
    monkeypatch.setattr(skills, "_scan", lambda: next(scans))
    monkeypatch.setattr(skill_tools, "plan_skill_tools", lambda found: [tuple(found)])
    startup = skills.scan()                  # began first, waited for the prompt
    assert skills.load() == {"reload": "invented"}       # /skills/reload meanwhile
    assert skills.publish(*startup) == {"reload": "invented"}
    assert skills._skills == {"reload": "invented"} and applied == [[("reload",)]]


def test_applying_skill_tools_never_takes_a_built_in_registered_after_the_plan(monkeypatch):
    from service.skills import tools as skill_tools
    from service.tools import registry
    monkeypatch.setattr(skill_tools, "_registered", set())
    name = "invented_late_builtin"

    async def builtin(**args):
        return "built-in"
    monkeypatch.setitem(registry.REGISTRY, name, registry.Tool(
        name, "Synthetic", {"type": "object", "properties": {}}, "assistant_read", builtin))

    async def runner(**args):
        return "skill"
    assert skill_tools.apply_skill_tools([(name, "d", {"type": "object", "properties": {}}, runner)]) == []
    assert registry.REGISTRY[name].func is builtin


def test_the_bounded_step_hands_back_a_steps_own_error():
    from service import main

    def broken():
        raise ValueError("invented")

    async def go():
        lingering = []
        with pytest.raises(ValueError):
            await main._startup_step("an invented step", asyncio.to_thread(broken), lingering, 2)
        assert lingering == []
    asyncio.run(go())


def test_the_other_settings_writer_still_runs_when_prepare_fails(engine_home, monkeypatch):
    """The cache cap rides behind prepare() under its lock; a prepare that fails must not
    leave it skipped for the whole launch."""
    engine = runtime.manager()
    ran = []

    def fail() -> None:
        raise OSError("invented: the settings folder could not be written")
    monkeypatch.setattr(engine, "_prepare", fail)
    with pytest.raises(OSError):
        engine.prepare(lambda: ran.append("cap"))
    assert ran == ["cap"]
    assert engine._prepare_lock.acquire(timeout=1), "the lock is released after a failure"
    engine._prepare_lock.release()


# -- follow-ups: an unexpected search error, the visible wait, a second startup -----------

def test_an_unexpected_error_in_the_folder_search_keeps_the_engine_on_its_own_models(
        engine_home, monkeypatch, capsys):
    calls = []

    def broken(layout):
        calls.append(time.monotonic())
        raise RuntimeError("invented: a link loop above a model folder")
    monkeypatch.setattr(runtime, "_extra_dirs", broken)
    engine = runtime.manager()
    engine.prepare()                                   # succeeds: Harbor's own models
    assert _settings(engine_home)["model"]["model_dirs"] == [str(engine.layout.models_dir)]
    out = capsys.readouterr().out
    assert "Harbor could not list your model folders (RuntimeError)" in out
    assert "only its own models are available for now" in out
    assert "invented" not in out, "the error's own text (paths, file contents) is never logged"
    # Not tried again at once: a lasting error would be logged at every engine start.
    engine.prepare()
    assert len(calls) == 1 and capsys.readouterr().out == ""
    # Tried again at a later start, once FOLDER_RETRY_SECONDS have passed.
    found = engine_home.parent / "Invented Models"
    monkeypatch.setattr(runtime, "_extra_dirs", lambda layout: calls.append(time.monotonic()) or [found])
    engine._find_retry_at = 0.0                        # as if a minute had gone by
    engine.prepare()
    assert len(calls) == 2
    assert str(found) in _settings(engine_home)["model"]["model_dirs"]
    assert engine_manager.FOLDER_RETRY_SECONDS >= 30


def test_a_choice_made_after_a_failed_search_is_not_replaced_by_the_retry(engine_home, tmp_path, monkeypatch):
    def broken(layout):
        raise ValueError("invented")
    monkeypatch.setattr(runtime, "_extra_dirs", broken)
    engine = runtime.manager()
    engine.prepare()
    chosen = tmp_path / "chosen"
    engine.choose_folders([chosen])                    # the person saves folders in Settings
    engine._find_retry_at = 0.0
    engine.prepare()
    assert engine.find_folders is None and engine.extra_model_dirs == [chosen]


def test_a_folder_that_cannot_be_resolved_is_skipped_not_fatal(home, monkeypatch):
    (home / "Desktop/OMLX_Model_Files").mkdir(parents=True)
    (home / "Documents/OMLX_Model_Files").mkdir(parents=True)
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if "Desktop" in self.parts:
            raise RuntimeError("invented: symlink loop")
        return real_resolve(self, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", resolve)
    own = home / "own-models"
    assert engine_manager.user_model_dirs(home, own=own) == [home / "Documents/OMLX_Model_Files"]


def test_a_turn_waiting_on_the_folder_search_is_told_why(engine_home, monkeypatch, prompt, capsys):
    from service.errors import MODEL_FOLDERS_WAIT_STATUS
    answer, entered = prompt
    monkeypatch.setattr(runtime, "_extra_dirs", _held_folder(answer, entered, []))
    monkeypatch.setattr(engine_manager, "FOLDER_WAIT_NOTICE_SECONDS", 0.2)
    engine = runtime.manager()
    background = threading.Thread(target=engine.prepare)       # the search startup left running
    background.start()
    assert entered.wait(5)
    events = []

    async def turn():
        # As service/main.py's runner_body installs it: a status event on this turn's stream.
        loop = asyncio.get_running_loop()

        async def emit(event):
            events.append(event)

        def notice(searching):
            assert searching is True, "the folder search is what holds the lock here"
            loop.call_soon_threadsafe(lambda: loop.create_task(emit({"type": "status",
                                                                     "text": MODEL_FOLDERS_WAIT_STATUS})))
        engine_manager.FOLDER_WAIT_NOTICE.set(notice)

        def over():
            loop.call_soon_threadsafe(lambda: loop.create_task(emit({"type": "status",
                                                                     "text": "Starting the AI engine…"})))
        engine_manager.FOLDER_WAIT_OVER.set(over)
        starting = asyncio.ensure_future(asyncio.to_thread(engine.prepare))   # the engine start
        for _ in range(150):
            if events:
                break
            await asyncio.sleep(0.02)
        assert not starting.done(), "the start still waits: no timeout fails the turn"
        answer.set()
        await asyncio.wait_for(starting, 5)
        for _ in range(150):
            if len(events) > 1:
                break
            await asyncio.sleep(0.02)
    asyncio.run(turn())
    background.join(5)
    assert events == [{"type": "status", "text": MODEL_FOLDERS_WAIT_STATUS},
                      {"type": "status", "text": "Starting the AI engine…"}], \
        "said once, and taken back once the search ended"
    assert "macOS is asking" in MODEL_FOLDERS_WAIT_STATUS and "If" in MODEL_FOLDERS_WAIT_STATUS
    assert "still waiting for the model-folder search" in capsys.readouterr().out


def test_a_quick_prepare_says_nothing(engine_home, monkeypatch, capsys):
    monkeypatch.setattr(runtime, "_extra_dirs", lambda layout: [])
    monkeypatch.setattr(engine_manager, "FOLDER_WAIT_NOTICE_SECONDS", 1.5)   # room on a slow runner
    told = []
    token = engine_manager.FOLDER_WAIT_NOTICE.set(lambda searching: told.append("still looking"))
    over = engine_manager.FOLDER_WAIT_OVER.set(lambda: told.append("over"))
    try:
        runtime.manager().prepare()
        time.sleep(1.8)
    finally:
        engine_manager.FOLDER_WAIT_NOTICE.reset(token)
        engine_manager.FOLDER_WAIT_OVER.reset(over)
    assert told == [] and "still waiting" not in capsys.readouterr().out


def test_each_ask_turn_installs_the_folder_wait_line():
    source = (Path(__file__).resolve().parents[1] / "service/main.py").read_text(encoding="utf-8")
    body = source[source.index("    async def runner_body():"):][:4000]
    assert "FOLDER_WAIT_NOTICE.set(folder_wait_notice)" in body
    assert "FOLDER_WAIT_OVER.set(folder_wait_over)" in body
    assert "MODEL_FOLDERS_WAIT_STATUS" in body


def test_a_second_startup_on_the_same_loop_saves_the_engine_choice_again(engine_home, monkeypatch):
    from service.engine import api as engine_api
    main = _quiet_start(monkeypatch, bundled=False)
    saved = []
    monkeypatch.setattr(engine_api, "persist_default", lambda: saved.append(True))

    async def twice():
        for _ in range(2):
            async with main.app.router.lifespan_context(main.app):   # main's, then the router's
                pass
    asyncio.run(asyncio.wait_for(twice(), 30))
    assert saved == [True, True], "each startup saves once: not zero, not twice"


def test_the_router_alone_saves_again_at_a_second_startup(monkeypatch):
    from fastapi import FastAPI
    from service.engine import api as engine_api
    saved = []
    monkeypatch.setattr(engine_api, "persist_default", lambda: saved.append(True))
    app = FastAPI()
    app.include_router(engine_api.router)

    async def twice():
        for _ in range(2):
            async with app.router.lifespan_context(app):
                pass
    asyncio.run(asyncio.wait_for(twice(), 30))
    assert saved == [True, True]


def test_harbors_own_folder_that_cannot_be_resolved_is_not_reported_as_one_of_yours(tmp_path, monkeypatch, capsys):
    """An error resolving Harbor's own models folder is not a refusal of the person's folder."""
    home = tmp_path / "invented-home"
    theirs = home / engine_manager.USER_MODEL_DIRS[0]
    theirs.mkdir(parents=True)
    own = tmp_path / "own-models"
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self == own:
            raise PermissionError(1, "invented: Operation not permitted")
        return real_resolve(self, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", resolve)
    assert engine_manager.user_model_dirs(home, own=own, listed_before={str(theirs)}) == [theirs]
    assert "did not let Harbor look" not in capsys.readouterr().out


def test_a_wait_that_is_not_the_folder_search_names_no_folder(engine_home, monkeypatch, capsys):
    """The lock also covers writing the engine's settings and the cache cap. Held by one of
    those (a slow disk), with no folder search running, the line must not say Harbor is
    looking through the person's folders."""
    from service.errors import ENGINE_PREPARE_WAIT_STATUS, MODEL_FOLDERS_WAIT_STATUS
    monkeypatch.setattr(runtime, "_extra_dirs", lambda layout: [])
    monkeypatch.setattr(engine_manager, "FOLDER_WAIT_NOTICE_SECONDS", 0.2)
    engine = runtime.manager()
    entered, release = threading.Event(), threading.Event()

    def slow_cap() -> None:                       # the other writer of settings.json, held
        entered.set()
        release.wait(20)
    background = threading.Thread(target=engine.prepare, args=(slow_cap,))
    background.start()
    assert entered.wait(5)
    assert engine._searching is False, "the search is over; only the settings writer holds the lock"
    told = []
    token = engine_manager.FOLDER_WAIT_NOTICE.set(told.append)
    over = engine_manager.FOLDER_WAIT_OVER.set(lambda: told.append("over"))
    waiting = threading.Thread(target=contextvars.copy_context().run, args=(engine.prepare,))
    try:
        waiting.start()
        for _ in range(150):
            if told:
                break
            time.sleep(0.02)
        assert told == [False] and waiting.is_alive(), "told once, not about folders, and still waiting"
    finally:
        release.set()
        background.join(5)
        waiting.join(5)
        engine_manager.FOLDER_WAIT_NOTICE.reset(token)
        engine_manager.FOLDER_WAIT_OVER.reset(over)
    assert told == [False, "over"]
    out = capsys.readouterr().out
    assert "still waiting for the engine's settings to be written" in out
    assert "model-folder search" not in out and "macOS" not in out
    assert "folder" not in ENGINE_PREPARE_WAIT_STATUS and "macOS" not in ENGINE_PREPARE_WAIT_STATUS
    assert ENGINE_PREPARE_WAIT_STATUS != MODEL_FOLDERS_WAIT_STATUS


def test_the_turn_shows_the_folder_line_only_for_a_folder_search():
    source = (Path(__file__).resolve().parents[1] / "service/main.py").read_text(encoding="utf-8")
    body = source[source.index("        def folder_wait_notice(searching: bool):"):][:500]
    assert "MODEL_FOLDERS_WAIT_STATUS if searching else ENGINE_PREPARE_WAIT_STATUS" in body


def test_a_closed_log_never_stops_the_wait_line(monkeypatch):
    import builtins

    def closed(*args, **kwargs):
        raise ValueError("I/O operation on closed file")
    monkeypatch.setattr(builtins, "print", closed)
    told = []
    engine_manager._explain_folder_wait(told.append, True)
    assert told == [True]
