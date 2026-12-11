"""The accounts, study and usage feature files under the rules of service/linux/capabilities.py: they
load, every route of theirs is served by the real service, and Study's two tools are offered."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("fastapi")          # the service's own Python, not the shell's
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts

from service import hostplatform
from service.linux import capabilities
from service.linux.features import accounts, study, usage
from service.study import ask_tools, connector


@pytest.fixture
def ours(monkeypatch):
    import service.main  # noqa: F401 - first, so it isn't built as on Linux for the tests after this one
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    capabilities.use_features({"accounts": accounts, "study": study})
    yield
    capabilities.use_features(None)


def test_the_files_declare_their_tools_where_the_service_reads_them():
    for module, tools in ((accounts, {}), (usage, {}), (study, {"study_slides": (), "study_make": ()})):
        with open(module.__file__, encoding="utf-8") as source:
            assert capabilities.declared_in(source.read()) == module.TOOLS == tools
        assert set(module.tools()) == set(tools)


def test_every_route_fits_beside_the_services_own(ours):
    from service.main import app
    own = {(route.path, method) for router in accounts.routers()
           for route in router.routes for method in route.methods}
    beside = FastAPI()
    for route in iter_route_contexts(app.router.routes):        # on Linux ours are there already
        methods = {method for method in route.methods or () if (route.path, method) not in own}
        if route.path and methods:
            beside.add_api_route(route.path, lambda: None, methods=sorted(methods), include_in_schema=False)
    capabilities.mount(beside)
    assert [row for row in capabilities.doctor() if "stopped with an error" in row[2]] == []
    paths = set(beside.openapi()["paths"])
    assert {"/setup/accounts", "/setup/accounts/{kind}/{account}/option", "/setup/extras/{extra}",
            "/setup/progress", "/setup/computer"} <= paths


# Also the "pages" lines of tests/test_linux_hidden_routes.py (LINUX_ONLY_CHANGES).
CHANGES = {
    "POST /setup/accounts/{kind}":
        "Only the card, with this launch's app key and its own JSON, may connect an account with what the person typed; "
        "it sends nothing as them, and reading or sending later is each tool's own gate.",
    "DELETE /setup/accounts/{kind}/{account}":
        "Only the card, with this launch's app key and its own JSON, may disconnect an account; it only takes access "
        "away, and works for a kind that is hidden now.",
    "POST /setup/accounts/{kind}/{account}/option":
        "Only the card, with this launch's app key and its own JSON, may change one setting of a connected account, to "
        "one of the choices the service offered; a hidden kind is refused.",
    "POST /setup/extras/{extra}":
        "Only the card, with this launch's app key and its own JSON, may get, stop or remove a download the service "
        "lists itself; the request can't name a file or an address.",
    "PUT /setup/progress":
        "Only the card, with this launch's app key and its own JSON, may save which setup step the person is on; it "
        "writes one small file and does no tool's work.",
}


def test_only_the_card_can_change_anything(monkeypatch):
    """No web page, no other program and not the phone gateway: for each route that changes something."""
    from starlette.datastructures import Headers

    from service import credential_pipe, gateway_link, local_http
    from service.memory_saver_api import native_only
    monkeypatch.setattr(credential_pipe, "app_key_state", lambda: (True, "the-launch-key"))
    monkeypatch.setattr(gateway_link, "read_secret", lambda: "the-gateway-key")
    found = set()
    for router in accounts.routers():
        for route in router.routes:
            for method in route.methods - {"GET", "HEAD", "OPTIONS"}:
                found.add(f"{method} {route.path}")
                assert native_only in [need.dependency for need in route.dependencies], route.path
                path = route.path.format_map({"kind": "imap", "account": "a", "extra": "speech"})
                for sent in ({}, {local_http.APP_KEY_HEADER: "wrong"},
                             {gateway_link.GATEWAY_KEY_HEADER: "the-gateway-key"}):
                    assert local_http.app_key_problem(path, Headers(sent), method)
                assert local_http.app_key_problem(path, Headers({local_http.APP_KEY_HEADER: "the-launch-key"}),
                                                  method) is None
    assert found == set(CHANGES)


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
