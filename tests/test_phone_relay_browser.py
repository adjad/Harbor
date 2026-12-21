"""A phone turn never counts as asked in Harbor's own window, so it never gets the browser.

The Mac app's iCloud phone relay forwards a phone's /agent request with this launch's app
key and marks it `"origin": "phone"`. AppKeyGuard opens a browser turn for any /agent
request that carries the app key (service/local_http.py _from_the_app); the /agent route
closes it again once the body says the request came from the phone. Invented keys only.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from service import build_features, credential_pipe, hostplatform
from service import main
from service.browser.link import turn

APP_KEY = "invented-app-key-for-tests"


class _Stop(Exception):
    pass


@pytest.fixture
def browser_link_on(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setenv("HARBOR_BROWSER_LINK", "1")
    monkeypatch.setattr(credential_pipe, "_app_key", APP_KEY)
    monkeypatch.setattr(credential_pipe, "_app_launch", True)
    build_features.reset_for_tests()
    assert turn.available() is True
    yield
    build_features.reset_for_tests()


def _turn_seen_by_agent(monkeypatch, body: dict) -> dict:
    """POST /agent with the app key and report the browser turn the route sees, stopping
    the turn before anything else runs (no model is loaded)."""
    seen: dict = {}

    def watch(body_, request):
        current = turn._turn.get()
        seen["turn"] = current
        seen["open"] = None if current is None else current.open
        try:
            with turn.running(type("T", (), {"name": "read_browser_page", "category": "browser"})()):
                turn.current()
            seen["allowed"] = True
        except turn.NotAllowed as refused:
            seen["allowed"] = False
            seen["why"] = str(refused)
        raise _Stop()

    monkeypatch.setattr(main, "_asked_on_this_mac", watch)
    client = TestClient(main.app, raise_server_exceptions=False)
    client.post("/agent", json=body, headers={"X-Harbor-App-Key": APP_KEY})
    return seen


def test_a_relayed_phone_turn_cannot_use_the_browser(browser_link_on, monkeypatch):
    seen = _turn_seen_by_agent(monkeypatch, {"prompt": "what is on my tab", "debug": False,
                                             "origin": "phone"})
    assert seen["turn"] is not None          # the app key alone opened one...
    assert seen["open"] is False             # ...and the phone marker closed it
    assert seen["allowed"] is False
    assert seen["why"] == turn.REFUSED


def test_the_same_request_from_harbors_window_keeps_the_browser(browser_link_on, monkeypatch):
    seen = _turn_seen_by_agent(monkeypatch, {"prompt": "what is on my tab", "debug": False})
    assert seen["open"] is True
    assert seen["allowed"] is True


@pytest.mark.parametrize("origin", ["Phone", "mac", "", None, 1])
def test_only_the_exact_phone_marker_closes_the_turn(origin):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(hostplatform, "IS_LINUX", False)
        mp.setenv("HARBOR_BROWSER_LINK", "1")
        build_features.reset_for_tests()
        try:
            with turn.opened(by_person=True):
                main._no_browser_for_phone({"origin": origin})
                assert turn._turn.get().open is True
                main._no_browser_for_phone({"origin": "phone"})
                assert turn._turn.get().open is False
        finally:
            build_features.reset_for_tests()


def test_no_turn_is_a_no_op():
    assert turn._turn.get() is None
    main._no_browser_for_phone({"origin": "phone"})
    assert turn._turn.get() is None
