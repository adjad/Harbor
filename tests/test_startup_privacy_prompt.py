"""The service serves while macOS's privacy prompt holds a look into a person's folder.

A re-signed build asked "Harbor would like to access files in your Downloads folder", and
until it was answered the backend sat at "Waiting for application startup" for 36 minutes:
the lifespan awaited the engine's prepare(), which looked in the person's model folders
(Desktop, Documents, a folder chosen in Settings) and macOS held that call. Now only the
engine start waits for those folders; startup writes the engine's key from Harbor's own
folder and serves, and a skill whose declared folder waits the same way is bounded too.

Every folder here is invented under tmp_path; the "prompt" is a stub blocked on a
threading.Event the test controls, released before the test ends. No socket, no engine,
no model, no real Desktop, Documents or Downloads.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest

import service.skills.tools  # noqa: F401  (registered into the real registry first)
import service.tools  # noqa: F401
from service import hostplatform
from service.engine import manager as engine_manager
from service.engine import runtime

# Far longer than startup may take, far shorter than a test hang.
PROMPT_HELD_SECONDS = 20


@pytest.fixture
def engine_home(tmp_path, monkeypatch):
    """runtime.manager() made over an invented engine folder, and made afresh after."""
    code, data = tmp_path / "engine-code", tmp_path / "engine-data"
    code.mkdir()
    monkeypatch.setattr(runtime, "engine_code_root", lambda: code)
    monkeypatch.setattr(runtime, "engine_data_dir", lambda: data)
    monkeypatch.setattr(runtime, "_manager", None)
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


def test_a_refused_folder_is_said_plainly_and_the_engine_gets_its_own_models(engine_home, monkeypatch,
                                                                             capsys):
    def refused(layout):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(runtime, "_extra_dirs", refused)
    runtime.write_key()
    runtime.prepare()
    saved = _settings(engine_home)
    assert saved["model"]["model_dirs"] == [str(runtime.manager().layout.models_dir)]
    out = capsys.readouterr().out
    assert "could not look for models outside its own folder" in out
    assert "Operation not permitted" not in out                 # plain words, not the errno text


def test_a_usual_folder_macos_refuses_is_named_and_left_out(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    (home / "Desktop/OMLX_Model_Files").mkdir(parents=True)
    (home / "Documents/OMLX_Model_Files").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    real_is_dir = Path.is_dir

    def is_dir(self, *args, **kwargs):
        if "Desktop" in self.parts:
            raise PermissionError(1, "Operation not permitted")
        return real_is_dir(self, *args, **kwargs)
    monkeypatch.setattr(Path, "is_dir", is_dir)
    assert engine_manager.user_model_dirs(home) == [home / "Documents/OMLX_Model_Files"]
    out = capsys.readouterr().out
    assert "macOS did not let Harbor look in ~/Desktop/OMLX_Model_Files" in out
    assert "Privacy & Security" in out


def test_quitting_while_the_start_waits_for_the_answer_never_launches(engine_home, tmp_path,
                                                                     monkeypatch, prompt):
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
    closing = threading.Thread(target=engine.close, args=(0.1,))
    closing.start()
    closing.join(0.3)                             # waits for the start's lock, as before
    answer.set()
    starting.join(5)
    closing.join(5)
    assert launched == [] and errors and "quitting" in errors[0]


# -- the service's startup (service/main.py lifespan) ------------------------------------

def _quiet_start(monkeypatch, *, bundled: bool):
    """Every lifespan step stubbed except the engine's (runtime) and the step under test."""
    from service import (attachment_store, gmail_source, google_workspace, identity, main, nodes,
                         omlx_cache, personal_style)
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


def _run_held(main, inside, *, release):
    """Start the lifespan, run `inside()` at its yield, stop it, then answer the prompt.

    Returns (seconds to reach the yield, seconds to stop). The prompt is answered only after
    the stop, so both are measured with the held call still waiting."""
    timings = {}

    async def go():
        began = time.monotonic()
        try:
            async with main.lifespan(None):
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


def test_a_refused_model_folder_never_stops_startup(engine_home, monkeypatch, capsys):
    def refused(layout):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(runtime, "_extra_dirs", refused)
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
    assert "could not look for models outside its own folder" in out
    assert _settings(engine_home)["model"]["model_dirs"] == [str(runtime.manager().layout.models_dir)]


def test_a_skill_folder_waiting_for_macos_is_bounded(monkeypatch, prompt, capsys):
    from service import skills
    answer, entered = prompt
    monkeypatch.setattr(skills, "load", _held_folder(answer, entered, {}))
    main = _quiet_start(monkeypatch, bundled=False)
    monkeypatch.setattr(main, "_STARTUP_STEP_SECONDS", 0.2)

    async def inside():
        assert entered.is_set() and not answer.is_set()

    ready, stopped = _run_held(main, inside, release=answer)
    assert ready < 3 and stopped < 5
    out = capsys.readouterr().out
    assert "[lifecycle] loading skills is still running" in out
    assert out.index("loading skills is still running") < out.index("[lifecycle] serving")


def test_a_skill_load_that_finishes_in_time_is_awaited_as_before(monkeypatch, capsys):
    from service import skills
    loaded = threading.Event()
    monkeypatch.setattr(skills, "load", lambda: loaded.set() or {})
    main = _quiet_start(monkeypatch, bundled=False)

    async def inside():
        assert loaded.is_set(), "loaded before serving, as before"
    _run_held(main, inside, release=threading.Event())
    assert "still running" not in capsys.readouterr().out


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
