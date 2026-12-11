"""The accounts and study feature files under the rules of service/linux/capabilities.py: they
load, every route of theirs is served by the real service, and Study's two tools are offered."""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI

from service import hostplatform
from service.linux import capabilities
from service.linux.features import accounts, study
from service.study import ask_tools, connector


@pytest.fixture
def ours(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    capabilities.use_features({"accounts": accounts, "study": study})
    yield
    capabilities.use_features(None)


def test_both_files_declare_their_tools_where_the_service_reads_them():
    for module, tools in ((accounts, {}), (study, {"study_slides": (), "study_make": ()})):
        with open(module.__file__, encoding="utf-8") as source:
            assert capabilities.declared_in(source.read()) == module.TOOLS == tools
        assert set(module.tools()) == set(tools)


def test_every_route_fits_beside_the_services_own(ours):
    from service.main import app
    beside = FastAPI()
    beside.router.routes.extend(route for route in app.router.routes
                                if not str(getattr(route, "path", "")).startswith("/linux/"))
    capabilities.mount(beside)
    assert [row for row in capabilities.doctor() if "stopped with an error" in row[2]] == []
    paths = set(beside.openapi()["paths"])
    assert {"/setup/accounts", "/setup/accounts/{kind}/{account}/option", "/setup/extras/{extra}",
            "/setup/progress", "/setup/computer", "/linux/study/browser"} <= paths


def test_studys_tools_are_offered_on_linux(ours):
    assert capabilities.reason("study_slides") == capabilities.reason("study_make") == ""


def test_making_something_with_a_locked_store_says_so(monkeypatch):
    class Store:
        source = staticmethod(lambda _ident: {"title": "Lecture 7", "course_id": None})

    async def not_ready():
        return {"ready": False}
    monkeypatch.setattr(ask_tools, "_store", Store)
    monkeypatch.setattr(connector, "status_async", not_ready)
    monkeypatch.setattr(connector, "choice", lambda: ("openrouter", "a/one"))
    monkeypatch.setattr(connector, "_store_said", {"openrouter": "Your keyring is locked."})
    made = asyncio.run(ask_tools.study_make("quiz", [{"source_id": "s1", "page": 1}]))
    assert "Your keyring is locked. Nothing was made." in made
    connector._store_said.clear()
    made = asyncio.run(ask_tools.study_make("quiz", [{"source_id": "s1", "page": 1}]))
    assert connector.MESSAGES["missing"] in made
