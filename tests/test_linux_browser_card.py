"""Who can open a browser turn and read pages into Study, through the service's real entry point
(service/linux/serve.py) in a child process: only the card, over its own Unix socket. The app key
alone, from another program or over the local port, opens nothing. No page, browser or model."""
from __future__ import annotations

import http.client
import json

import pytest

from tests import test_linux_transport as transport
from tests.test_linux_transport import Client, _another_program, folder, service  # noqa: F401 - fixtures

AGENT = '''
from service import build_features
build_features._browser_link = True          # no build has it on yet
from service import local_http
from service.browser.link import turn

@app.post("/agent")
async def agent():
    return {"may_browse": turn._turn.get() is not None}

@app.post("/study")                 # the question canvas.py's route asks, without loading Study here
async def study(request: Request):
    return {"let_in": local_http._from_the_app(request.scope, request.headers)}
'''


@pytest.fixture(autouse=True)
def tiny(monkeypatch):
    monkeypatch.setattr(transport, "TINY", transport.TINY.replace("app.add_middleware(AppKeyGuard)",
                                                                  AGENT + "app.add_middleware(AppKeyGuard)"))


def _ask(service, path, **headers):
    """One request on the card's own connection, with extra headers."""
    conn = transport.client.connection(service.address, timeout=30)
    try:
        conn.request("POST", path, "{}", {"Content-Type": "application/json", **service.card()._headers({}), **headers})
        answer = conn.getresponse()
        return answer.status, json.loads(answer.read() or b"null")
    except http.client.HTTPException as error:
        pytest.fail(f"no answer: {type(error).__name__}")
    finally:
        conn.close()


def test_only_the_cards_own_connection_opens_a_browser_turn(service):  # noqa: F811
    card = service.card()
    assert card.request("POST", "/agent", {}) == (200, {"may_browse": True})
    assert card.request("POST", "/study", {}) == (200, {"let_in": True})
    assert service.card(key=False).request("POST", "/agent", {})[0] == 403
    assert _another_program(service, "/agent").startswith("closed")

    port = card.request("GET", "/linux/local_port")[1]["port"]
    assert card.request("POST", "/linux/local_port", {"on": True})[1]["listening"] is True
    over_port = Client(port, service.key)                                       # the key, from anywhere else
    assert over_port.request("POST", "/agent", {}) == (200, {"may_browse": False})
    assert over_port.request("POST", "/study", {}) == (200, {"let_in": False})


def test_a_request_that_names_another_caller_is_not_the_cards(service):  # noqa: F811
    assert _ask(service, "/agent") == (200, {"may_browse": True})
    assert _ask(service, "/agent", **{"X-Forwarded-For": "127.0.0.1"}) == (200, {"may_browse": False})
    assert _ask(service, "/study", **{"X-Forwarded-For": "127.0.0.1"}) == (200, {"let_in": False})
