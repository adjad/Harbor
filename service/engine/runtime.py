"""The one engine this backend process owns, when running in bundled mode."""
from __future__ import annotations

import threading

from .manager import EngineLayout, EngineManager, user_model_dirs
from .mode import engine_code_root, engine_data_dir, is_bundled

_manager: EngineManager | None = None
_made = threading.Lock()


def manager() -> EngineManager:
    """Made from Harbor's own folders only, so it never waits on macOS's privacy prompt."""
    global _manager
    if _manager is None:
        with _made:
            if _manager is None:
                layout = EngineLayout(engine_code_root(), engine_data_dir())
                # Every model already on this Mac, not only Harbor's downloads
                # (manager.USER_MODEL_DIRS), or the folders the person chose in Settings ›
                # Models › Advanced. Found by the first prepare(), not here: they can be behind
                # macOS's privacy prompt (Desktop, Documents, Downloads), and the service's
                # startup must never wait for the person's answer.
                _manager = EngineManager(layout, find_folders=lambda: _extra_dirs(layout))
    return _manager


def write_key() -> bool:
    """Startup, before the client is made: the engine's key in its settings file (own folder only)."""
    return manager().write_key()


def prepare(then=None) -> None:
    """Startup, in the background: the engine's settings, with the person's model folders,
    then `then` under the same lock (EngineManager.prepare). An engine start runs prepare()
    itself and waits for this one (EngineManager._prepare_lock)."""
    manager().prepare(then)


def _extra_dirs(layout: EngineLayout) -> list:
    try:
        from service.advanced_settings import engine_folders
        return engine_folders(own=layout.models_dir)
    except Exception:  # noqa: BLE001 — an unreadable choice falls back to the usual folders
        return user_model_dirs(own=layout.models_dir)


def reap_orphan() -> bool:
    """Stop an engine a previous backend left running. Safe in any mode: only the process
    recorded in this data dir's engine.pid, and only if it is still the Harbor-launched engine."""
    from .manager import reap_orphan as _reap
    if _manager is not None and _manager.running():
        return False
    return _reap(EngineLayout(engine_code_root(), engine_data_dir()))


def stop_if_running(*, final: bool = False, grace: float = 10.0) -> bool:
    """Stop the bundled engine; never touches a user's oMLX. True if one was stopped.

    `final` (Harbor is quitting) also keeps it stopped: a model call still in flight
    cannot launch it again in a backend about to exit, even in a backend that never
    used the engine. It also stops an engine a previous backend left behind, which
    holds its models just the same. `grace` is how long the engine gets to leave on
    SIGTERM before it is killed; on quit it has to fit inside the app's wait."""
    if _manager is None and not final:
        return False
    engine = manager()
    was_running = engine.running()
    if final:
        engine.close(grace)
        return engine.reap_orphan() or was_running
    if was_running:
        engine.stop(grace)
    return was_running


__all__ = ["is_bundled", "manager", "reap_orphan", "stop_if_running"]
