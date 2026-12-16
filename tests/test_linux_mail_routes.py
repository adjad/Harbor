"""Mail's Settings routes on Linux (service/providers/mail/routes.py): finishing a Google sign-in
from a pasted address, and each account's other addresses. Everything is invented and in
tmp_path: no socket is opened, nothing is sent, and no real keyring is read."""
from __future__ import annotations

import asyncio
import logging
import threading
import time

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from service import gmail_source as G
from service import harbor_reset
from service.linux.features import mail as feature
from service.providers.mail import accounts, executor, routes
from service.providers.mail.base import READ, SEND, Account
from tests.fakes import linux_secrets

ME = "robin@example.test"
WORK = "robin.work@example.test"
PASTED = "http://127.0.0.1:40123/?state=invented-state&code=invented-one-time-code"
JSON = {"content-type": "application/json"}


@pytest.fixture
def client(monkeypatch):
    """The routes, called as the card: the kernel's proof is stood in for (card_proof below)."""
    monkeypatch.setattr(harbor_reset, "caller_is_shell", lambda request: True)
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


@pytest.mark.parametrize("google_said", [
    "token exchange failed: invalid_grant code=invented-one-time-code",
    "Google refused the Gmail profile request: {\"echo\": \"invented-one-time-code\"}"])
def test_googles_own_words_are_never_passed_on(client, monkeypatch, caplog, google_said):
    async def finish(url):
        raise G.GmailError(google_said)
    monkeypatch.setattr(G, "complete_from_pasted_url", finish)
    with caplog.at_level(logging.DEBUG):
        answer = post(client, "/providers/mail/google/pasted", {"url": PASTED})
    assert answer.status_code == 502 and answer.json() == {"detail": routes.NOT_FINISHED}
    assert "invented-one-time-code" not in caplog.text + answer.text


def test_a_wrong_address_leaves_the_sign_in_waiting(client, monkeypatch):
    """The real complete_from_pasted_url, with an invented waiting sign-in: a wrong state is
    refused and changes nothing, and the right address still works after it."""
    flow = {"state": "invented-state", "port": 40123, "used": False, "generation": G._flow_generation,
            "deadline": time.monotonic() + 600, "done": asyncio.Event()}
    monkeypatch.setattr(G, "_pending_flow", flow)
    settled = []

    async def settle(f, query):
        settled.append(query)
        f["used"] = True
        return True, "", "sam@example.com"
    monkeypatch.setattr(G, "_settle", settle)
    wrong = PASTED.replace("state=invented-state", "state=someone-elses-state")
    answer = post(client, "/providers/mail/google/pasted", {"url": wrong})
    assert answer.status_code == 400 and answer.json() == {"detail": G.WRONG_PAGE}
    assert settled == [] and flow["used"] is False and not flow["done"].is_set()
    answer = post(client, "/providers/mail/google/pasted", {"url": PASTED})
    assert answer.status_code == 200 and answer.json() == {"ok": True, "account": "sam@example.com"}
    assert settled == [{"state": ["invented-state"], "code": ["invented-one-time-code"]}]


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


@pytest.mark.parametrize("path, method, body", [
    ("/providers/mail/google/pasted", "post", {"url": PASTED}),
    (f"/providers/mail/aliases/{ME}", "put", {"aliases": []})])
@pytest.mark.parametrize("proof", ["unproven", "raises"])
def test_only_the_card_proven_by_the_kernel_may_change_anything(client, mailboxes, monkeypatch, path, method,
                                                                 body, proof):
    def check(request):
        if proof == "raises":
            raise OSError("the socket table couldn't be read")
        return False
    monkeypatch.setattr(harbor_reset, "caller_is_shell", check)

    async def finish(url):
        raise AssertionError("never reached")
    monkeypatch.setattr(G, "complete_from_pasted_url", finish)
    answer = getattr(client, method)(path, json=body, headers=JSON)
    assert answer.status_code == 403 and answer.json() == {"detail": routes.NOT_THE_CARD}
    assert accounts.own()[ME].aliases == ()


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
    assert answer.json() == {"most": accounts.MOST_ALIASES, "accounts": [
        {"account": WORK, "aliases": [], "hidden": [], "can_send": True},
        {"account": ME, "aliases": [], "hidden": [], "can_send": True}]}


def test_aliases_are_saved_cleaned_and_an_email_can_go_out_as_one(client, mailboxes):
    answer = client.put(f"/providers/mail/aliases/{ME}", headers=JSON,
                        json={"aliases": [" Robin@Alias.test ", "robin@alias.test", ME]})
    assert answer.status_code == 200
    assert accounts.own()[ME].aliases == ("robin@alias.test",)
    assert answer.json()["accounts"][1] == {"account": ME, "aliases": ["robin@alias.test"], "hidden": [],
                                            "can_send": True}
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
    (["not an address"], 400, accounts.NOT_AN_ADDRESS),
    ([f"robin{n}@alias.test" for n in range(accounts.MOST_ALIASES + 1)], 400, accounts.TOO_MANY_ALIASES),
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


def test_two_changes_at_once_cant_both_claim_one_address(mailboxes, monkeypatch):
    """Both threads pass every check before either writes, unless the check and the write are one
    step: the first read of the list is held until the other thread is waiting too."""
    both, read = threading.Barrier(2, timeout=1), accounts._read
    first = threading.local()

    def slow_read():
        if not getattr(first, "done", False):
            first.done = True
            try:
                both.wait()
            except threading.BrokenBarrierError:
                pass                     # the other thread is held by the lock: that is the point
        return read()
    monkeypatch.setattr(accounts, "_read", slow_read)
    results = {}

    def claim(address):
        try:
            results[address] = accounts.set_aliases(address, ["shared@example.test"])
        except Exception as exc:  # noqa: BLE001
            results[address] = exc
    threads = [threading.Thread(target=claim, args=(a,)) for a in (ME, WORK)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    won = [a for a, r in results.items() if r == ("shared@example.test",)]
    lost = [r for r in results.values() if isinstance(r, accounts.MailError)]
    assert len(won) == 1 and len(lost) == 1 and lost[0].kind == "taken"
    owners = [a for a, acc in accounts.everyone().items() if "shared@example.test" in acc.identities]
    assert owners == won


def test_an_account_connected_with_anothers_alias_owns_it_and_the_alias_is_shown_hidden(client, mailboxes):
    client.put(f"/providers/mail/aliases/{ME}", headers=JSON, json={"aliases": ["later@example.test"]})
    accounts.save(Account("later@example.test", "imap", frozenset({READ, SEND}),
                          detail={"imap": {"host": "imap.example.test"}}), "invented-secret")
    assert accounts.everyone()[ME].aliases == ()
    assert [a for a, acc in accounts.everyone().items() if "later@example.test" in acc.identities] == \
        ["later@example.test"]
    assert getattr(executor._sender({"account": "later@example.test"}), "address", None) == "later@example.test"
    row = next(r for r in client.get("/providers/mail/aliases").json()["accounts"] if r["account"] == ME)
    assert row == {"account": ME, "aliases": [], "hidden": ["later@example.test"], "can_send": True}
    answer = client.put(f"/providers/mail/aliases/{WORK}", headers=JSON, json={"aliases": ["later@example.test"]})
    assert answer.status_code == 409


def test_an_alias_saved_on_two_accounts_is_never_chosen(client, mailboxes):
    """A list written before set_aliases checked may hold one alias on two accounts."""
    import json as _json
    data = _json.loads(accounts.PATH.read_text())
    for address in (ME, WORK):
        data["accounts"][address]["aliases"] = ["both@example.test", f"only.{address}"]
    accounts.PATH.write_text(_json.dumps(data))
    accounts._providers.clear()
    found = accounts.everyone()
    assert found[ME].aliases == (f"only.{ME}",) and found[WORK].aliases == (f"only.{WORK}",)
    assert isinstance(executor._sender({"account": "both@example.test"}), dict)        # refused, not guessed
    rows = {r["account"]: r for r in client.get("/providers/mail/aliases").json()["accounts"]}
    assert rows[ME]["hidden"] == ["both@example.test"] and rows[WORK]["hidden"] == ["both@example.test"]
    answer = client.put(f"/providers/mail/aliases/{ME}", headers=JSON, json={"aliases": ["both@example.test"]})
    assert answer.status_code == 409
