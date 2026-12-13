"""Mail's Settings routes on Linux (service/providers/mail/routes.py): finishing a Google sign-in
from a pasted address, and each account's other addresses. Everything is invented and in
tmp_path: no socket is opened, nothing is sent, and no real keyring is read."""
from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from service import gmail_source as G
from service.linux.features import mail as feature
from service.providers.mail import accounts, executor, routes
from service.providers.mail.base import READ, SEND, Account
from tests.fakes import linux_secrets

ME = "robin@example.test"
WORK = "robin.work@example.test"
PASTED = "http://127.0.0.1:40123/?state=invented-state&code=invented-one-time-code"
JSON = {"content-type": "application/json"}


@pytest.fixture
def client():
    app = FastAPI()
    for router in feature.routers():
        app.include_router(router)
    return TestClient(app)


@pytest.fixture
def mailboxes(monkeypatch, tmp_path):
    """Two IMAP accounts that can send, and no Google ones."""
    linux_secrets.install(monkeypatch)
    monkeypatch.setattr(accounts, "PATH", tmp_path / "mail_accounts.json")
    monkeypatch.setattr(G, "connected_accounts", lambda cfg=None: {})
    accounts._providers.clear()
    for address in (ME, WORK):
        accounts.save(Account(address, "imap", frozenset({READ, SEND}), detail={"imap": {"host": "imap.example.test"}}),
                      "invented-secret")
    return tmp_path


def post(client, path, body, **headers):
    return client.post(path, json=body, headers={**JSON, **headers})


# --- the pasted Google sign-in address ---------------------------------------------------------

def test_a_pasted_address_finishes_the_sign_in(client, monkeypatch):
    got = []

    async def finish(url):
        got.append(url)
        return "sam@example.com"
    monkeypatch.setattr(G, "complete_from_pasted_url", finish)
    answer = post(client, "/providers/mail/google/pasted", {"url": PASTED})
    assert answer.status_code == 200 and answer.json() == {"ok": True, "account": "sam@example.com"}
    assert got == [PASTED]


def test_with_no_sign_in_waiting_it_says_start_again(client, monkeypatch):
    monkeypatch.setattr(G, "_pending_flow", None)
    answer = post(client, "/providers/mail/google/pasted", {"url": PASTED})
    assert answer.status_code == 409 and answer.json() == {"detail": G.SIGNIN_OVER}


@pytest.mark.parametrize("message, status", [(G.WRONG_PAGE, 400), (G.SIGNIN_OVER, 409),
                                             ("Google sign-in was declined or cancelled.", 502)])
def test_each_refusal_has_its_own_status_and_sentence(client, monkeypatch, message, status):
    async def finish(url):
        raise G.GmailError(message)
    monkeypatch.setattr(G, "complete_from_pasted_url", finish)
    answer = post(client, "/providers/mail/google/pasted", {"url": PASTED})
    assert answer.status_code == status and answer.json() == {"detail": message}


def test_an_unexpected_failure_never_shows_the_code(client, monkeypatch, caplog):
    async def finish(url):
        raise RuntimeError(f"broke on {url}")
    monkeypatch.setattr(G, "complete_from_pasted_url", finish)
    with caplog.at_level(logging.DEBUG):
        answer = post(client, "/providers/mail/google/pasted", {"url": PASTED})
    assert answer.status_code == 502 and answer.json() == {"detail": G.SIGNIN_NOT_SAVED}
    assert "invented-one-time-code" not in caplog.text and "invented-one-time-code" not in answer.text


@pytest.mark.parametrize("raw", [b'{"url": 5}', b'{"url": "x", "more": 1}', b"[1]", b"not json", b"{}"])
def test_a_body_it_cant_read_is_refused_without_quoting_it(client, monkeypatch, raw):
    async def finish(url):
        raise AssertionError("never reached")
    monkeypatch.setattr(G, "complete_from_pasted_url", finish)
    answer = client.post("/providers/mail/google/pasted", content=raw, headers=JSON)
    assert answer.status_code == 400 and answer.json() == {"detail": routes.BAD}


def test_a_body_that_is_too_long_is_refused(client):
    answer = post(client, "/providers/mail/google/pasted", {"url": "x" * (routes.MAX_BODY + 1)})
    assert answer.status_code == 413


def test_only_the_apps_own_json_request_may_paste(client, monkeypatch):
    async def finish(url):
        raise AssertionError("never reached")
    monkeypatch.setattr(G, "complete_from_pasted_url", finish)
    assert post(client, "/providers/mail/google/pasted", {"url": PASTED},
                origin="https://elsewhere.example").status_code == 403
    assert client.post("/providers/mail/google/pasted", content=b'{"url": "x"}',
                       headers={"content-type": "text/plain"}).status_code == 415


# --- other addresses -------------------------------------------------------------------------

def test_the_list_shows_each_account_and_whether_it_can_send(client, mailboxes):
    answer = client.get("/providers/mail/aliases")
    assert answer.status_code == 200
    assert answer.json() == {"most": routes.MOST_ALIASES, "accounts": [
        {"account": WORK, "aliases": [], "can_send": True},
        {"account": ME, "aliases": [], "can_send": True}]}


def test_aliases_are_saved_cleaned_and_an_email_can_go_out_as_one(client, mailboxes):
    answer = client.put(f"/providers/mail/aliases/{ME}", headers=JSON,
                        json={"aliases": [" Robin@Alias.test ", "robin@alias.test", ME]})
    assert answer.status_code == 200
    assert accounts.own()[ME].aliases == ("robin@alias.test",)
    assert answer.json()["accounts"][1] == {"account": ME, "aliases": ["robin@alias.test"], "can_send": True}
    sender = executor._sender({"account": "robin@alias.test"})
    assert getattr(sender, "address", None) == ME


def test_an_empty_list_removes_them(client, mailboxes):
    client.put(f"/providers/mail/aliases/{ME}", headers=JSON, json={"aliases": ["robin@alias.test"]})
    answer = client.put(f"/providers/mail/aliases/{ME}", headers=JSON, json={"aliases": []})
    assert answer.status_code == 200 and accounts.own()[ME].aliases == ()
    assert isinstance(executor._sender({"account": "robin@alias.test"}), dict)     # refused: not connected


def test_an_address_of_another_account_is_refused(client, mailboxes):
    client.put(f"/providers/mail/aliases/{WORK}", headers=JSON, json={"aliases": ["shared@example.test"]})
    for taken in (WORK, "shared@example.test"):
        answer = client.put(f"/providers/mail/aliases/{ME}", headers=JSON, json={"aliases": [taken]})
        assert answer.status_code == 409 and taken in answer.json()["detail"]
    assert accounts.own()[ME].aliases == ()


@pytest.mark.parametrize("aliases, status, detail", [
    (["not an address"], 400, routes.NOT_ADDRESS),
    ([f"robin{n}@alias.test" for n in range(routes.MOST_ALIASES + 1)], 400, routes.TOO_MANY),
])
def test_bad_aliases_are_refused_and_nothing_changes(client, mailboxes, aliases, status, detail):
    answer = client.put(f"/providers/mail/aliases/{ME}", headers=JSON, json={"aliases": aliases})
    assert answer.status_code == status and answer.json() == {"detail": detail}
    assert accounts.own()[ME].aliases == ()


def test_an_account_that_isnt_connected_is_refused(client, mailboxes):
    answer = client.put("/providers/mail/aliases/nobody@example.test", headers=JSON, json={"aliases": []})
    assert answer.status_code == 404 and answer.json() == {"detail": routes.NOT_CONNECTED}


@pytest.mark.parametrize("raw", [b'{"aliases": "a@b.test"}', b'{"aliases": [1]}', b'{"aliases": [], "x": 1}',
                                 b"nope"])
def test_an_alias_body_it_cant_read_is_refused(client, mailboxes, raw):
    answer = client.put(f"/providers/mail/aliases/{ME}", content=raw, headers=JSON)
    assert answer.status_code == 400 and answer.json() == {"detail": routes.BAD}


def test_only_the_apps_own_json_request_may_change_aliases(client, mailboxes):
    assert client.put(f"/providers/mail/aliases/{ME}", json={"aliases": []},
                      headers={**JSON, "origin": "https://elsewhere.example"}).status_code == 403
    assert client.put(f"/providers/mail/aliases/{ME}", content=b'{"aliases": []}',
                      headers={"content-type": "text/plain"}).status_code == 415
