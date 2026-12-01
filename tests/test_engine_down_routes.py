"""`/models` and `/health` when the engine isn't running or can't be verified.

Found by running the packaged service live with no engine: both routes answered 500. Settings
reads `/models` back after every save, so a 500 there emptied the role map and the Models page
showed fallback models as if they were the saved ones.
"""
import asyncio
import types
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from service import main
from service.inference.omlx_client import ModelLoadError

DOWN = [httpx.ConnectError("Inference connection unavailable"), httpx.ConnectTimeout("slow"),
        httpx.ReadTimeout("slow"), ModelLoadError("Invalid or unavailable inference readiness response")]


def _client(monkeypatch, *, models=None, health=None, error=None):
    fake = types.SimpleNamespace(models=AsyncMock(return_value=models, side_effect=error),
                                 health=AsyncMock(return_value=health, side_effect=error))
    monkeypatch.setattr(main, "client", fake, raising=False)
    return fake


def _roles(monkeypatch):
    monkeypatch.setattr(main, "models_config", lambda: {"roles": {"fast": {}, "coding": {}}})
    monkeypatch.setattr(main, "role_target", lambda role: types.SimpleNamespace(model=f"saved-{role}"))
    monkeypatch.setattr(main, "remote_only_profile", lambda: None)


@pytest.mark.parametrize("error", DOWN, ids=lambda e: type(e).__name__)
def test_models_keeps_the_role_map_when_the_engine_is_down(monkeypatch, error):
    _client(monkeypatch, error=error)
    _roles(monkeypatch)
    saved = []
    monkeypatch.setattr(main, "save_installed_models", saved.append)
    assert asyncio.run(main.models()) == {
        "installed": [], "roles": {"fast": "saved-fast", "coding": "saved-coding"}, "available": False}
    assert saved == [], "an unread list is never saved as this Mac's roster"


def test_models_reports_the_installed_list_when_the_engine_answers(monkeypatch):
    _client(monkeypatch, models=["invented-model-a", "invented-model-b"])
    _roles(monkeypatch)
    saved = []
    monkeypatch.setattr(main, "save_installed_models", saved.append)
    assert asyncio.run(main.models()) == {
        "installed": ["invented-model-a", "invented-model-b"],
        "roles": {"fast": "saved-fast", "coding": "saved-coding"}, "available": True}
    assert saved == [["invented-model-a", "invented-model-b"]]


def test_models_does_not_hide_other_failures(monkeypatch):
    _client(monkeypatch, error=RuntimeError("a real bug"))
    _roles(monkeypatch)
    with pytest.raises(RuntimeError):
        asyncio.run(main.models())


@pytest.mark.parametrize("error", DOWN, ids=lambda e: type(e).__name__)
def test_health_answers_503_when_the_engine_is_down(monkeypatch, error):
    _client(monkeypatch, error=error)
    with pytest.raises(HTTPException) as raised:
        asyncio.run(main.health())
    assert raised.value.status_code == 503
    assert raised.value.detail and "Traceback" not in raised.value.detail


def test_health_passes_a_healthy_answer_through(monkeypatch):
    _client(monkeypatch, health={"status": "ok"})
    assert asyncio.run(main.health()) == {"status": "ok"}
