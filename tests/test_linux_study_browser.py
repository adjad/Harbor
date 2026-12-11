"""Study reading the school pages a person has open, through the browser extension's link."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service.linux.features import study
from service.setup import connections as c
from service.study import api


class LinkError(Exception):
    pass


@pytest.fixture
def browser(monkeypatch):
    """The browser account, and the pages or the error its link gives."""
    state = SimpleNamespace(connected="ok", pages=[], error=None)
    monkeypatch.setattr(c, "_KINDS", {})

    async def nothing(*_args):
        return c.Result()
    c.register(c.Kind("browser", "Browser", "", 80, "pair",
                      lambda: [c.Account("b", "Browser", state.connected)] if state.connected else [],
                      nothing, nothing))

    async def school_pages():
        if state.error:
            raise state.error
        return state.pages
    link = SimpleNamespace(school_pages=school_pages, LinkError=LinkError)
    import service
    package = SimpleNamespace(link=link)
    monkeypatch.setitem(sys.modules, "service.browser", package)
    monkeypatch.setitem(sys.modules, "service.browser.link", link)
    monkeypatch.setattr(service, "browser", package, raising=False)
    return state


@pytest.fixture
def web():
    app = FastAPI()
    app.include_router(study.router)
    return TestClient(app)


def test_the_button_is_offered_only_with_a_connected_browser(web, browser):
    assert web.get("/linux/study/browser").json() == {"connected": True}
    for state in ("reconnect", ""):
        browser.connected = state
        assert web.get("/linux/study/browser").json() == {"connected": False}
        answer = web.post("/linux/study/browser", json={})
        assert (answer.status_code, answer.json()["detail"]) == (409, study.NOT_CONNECTED)


def test_open_pages_go_through_the_ordinary_import(web, browser, monkeypatch):
    seen = []

    async def read_in(pages, zone):
        seen.extend(pages)
        return {"courses": 1, "assignments": 2, "pages": [], "state": {}}
    monkeypatch.setattr(api, "read_in", read_in)
    browser.pages = [{"url": "https://school.example.test/courses/1", "title": "Biology", "text": "x" * 10}] * 99
    answer = web.post("/linux/study/browser", json={})
    assert answer.status_code == 200 and answer.json()["assignments"] == 2
    assert len(seen) == api.MAX_PAGES and seen[0].title == "Biology"


def test_no_open_page_and_a_lost_browser_say_what_to_do(web, browser):
    answer = web.post("/linux/study/browser", json={})
    assert (answer.status_code, answer.json()["detail"]) == (409, study.NO_PAGES)
    browser.error = LinkError("The browser closed the connection. Open it and try again.")
    answer = web.post("/linux/study/browser", json={})
    assert answer.status_code == 502 and "browser closed" in answer.json()["detail"]


def test_study_refusals_keep_their_own_shape(web, browser, monkeypatch):
    async def read_in(pages, zone):
        raise api.Refusal(422, "invalid", "Harbor couldn't read that page.")
    monkeypatch.setattr(api, "read_in", read_in)
    browser.pages = [{"url": "https://school.example.test/", "title": "", "text": "words"}]
    answer = web.post("/linux/study/browser", json={})
    assert answer.status_code == 422 and answer.json()["message"] == "Harbor couldn't read that page."
