"""Sending through Gmail on Linux (service/providers/mail/gmail.py), from the approved message to
what is said about it. Google is a MockTransport that counts every request; the last part uses a
real socket on 127.0.0.1, because whether a lost connection is tried again is the HTTP client's
own doing. Everything is invented.

The rule under test: "nothing was sent" only with proof, doubt is "unknown", and after any answer
but a success there is no second request of any kind."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket
import threading
import time
from email import message_from_bytes, policy
from types import SimpleNamespace

import httpx
import pytest

from service import gmail_source as G
from service.providers.mail import accounts, compose, executor, gmail, parse, wording
from service.providers.mail.base import Account, Commit
from tests.fakes.linux_action import action
from tests.fakes.loopback import listen
from tests.test_linux_google_secrets import (ACCESS_TOKEN, LOCKED, ME, NEW, OLD, SECRET, connected, forget_memory,
                                             saved, world)  # noqa: F401 - `world` is a fixture

ALIAS = "robin@wren.test"
SEND_SCOPES = [*G._consent_scopes(), G.SEND_SCOPE]
ORIGINAL = (f"From: Dana Holt <dana@example.com>\r\nTo: {ALIAS}, lee@example.com\r\nCc: kim@example.com\r\n"
            "Subject: Lunch\r\nMessage-ID: <a1@example.com>\r\nReferences: <root@example.com> <mid@example.com>\r\n"
            "\r\nHello\r\n").encode()
FRESH = "invented-fresh-token"
SECRETS = (ACCESS_TOKEN, FRESH, OLD, NEW, SECRET)


class Gmail:
    """Google's token, messages/send and messages endpoints."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.clients: list[dict] = []
        self.answer = lambda: httpx.Response(200, json={"id": "sent1", "threadId": "t1", "labelIds": ["SENT"]})
        self.token = lambda: httpx.Response(200, json={"access_token": FRESH, "expires_in": 3600})
        self.read_back = None               # async () -> Response, in place of the sent message
        self.changed: dict = {}             # headers Gmail changed on the way ("threadId" too)
        self.on_token = self.on_send = lambda: None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == G.TOKEN_URL:
            self.on_token()
            return self.token()
        if url == gmail.SEND_URL:
            self.on_send()
            result = self.answer()
            return await result if asyncio.iscoroutine(result) else result
        assert request.method == "GET", request
        if url.startswith(f"{G.API}/messages/sent1"):
            return await self.read_back() if self.read_back else httpx.Response(200, json=self.kept())
        if url.startswith(f"{G.API}/messages/orig1"):
            return httpx.Response(200, json=parse.gmail_shape(ORIGINAL, id="orig1", ts=1_700_000_000, thread_id="t1"))
        assert url.startswith(f"{G.API}/messages?")
        return httpx.Response(200, json={"messages": [{"id": "orig1"}]})

    @property
    def sends(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "POST" and str(r.url) == gmail.SEND_URL]

    def mail(self):
        """The message Google was handed."""
        return message_from_bytes(base64.urlsafe_b64decode(json.loads(self.sends[0].content)["raw"]),
                                  policy=policy.default)

    def kept(self) -> dict:
        """The sent message as Gmail answers for it: headers only."""
        message = self.mail()
        headers = {name: str(message[name]) for name in ("From", "To", "Cc", "Subject") if message[name] is not None}
        headers.update(self.changed)
        thread = headers.pop("threadId", json.loads(self.sends[0].content).get("threadId", "t-new"))
        return {"id": "sent1", "threadId": thread,
                "payload": {"headers": [{"name": k, "value": v} for k, v in headers.items()]}}


@pytest.fixture
def box(world, monkeypatch):  # noqa: F811 - the fixture imported above
    connected(world, scopes=SEND_SCOPES)
    made = Gmail()
    real = httpx.AsyncClient

    def client(**kwargs):
        made.clients.append(kwargs)
        return real(transport=httpx.MockTransport(made), **kwargs)
    monkeypatch.setattr(G.httpx, "AsyncClient", client)
    accounts._providers.clear()
    accounts._generations.clear()
    made.world = world
    signed_in()
    yield made
    accounts._providers.clear()


def signed_in(seconds=3600):
    G._access[ME] = {"token": ACCESS_TOKEN, "expires": time.time() + seconds}


def me(**more) -> Account:
    return Account(ME, "gmail", name="Robin Wren", aliases=(ALIAS,), **more)


def new(to=("dana@example.com",), cc=(), subject="Plan", body="Hello", **more):
    return compose.new_mail(me(), to=list(to), cc=list(cc), subject=subject, body=body, **more)


def send(outgoing=None, commit=None):
    result = asyncio.run(gmail.GmailProvider(me()).send(outgoing or new(), commit or Commit()))
    assert not any(secret in repr(result) for secret in SECRETS)
    return result


# --- the request ----------------------------------------------------------------------------------

def test_one_exact_request(box):
    outgoing, commit = new(["dana@example.com", "lee@example.com"], ["kim@example.com"], "Plan für Juni"), Commit()
    result = send(outgoing, commit)
    assert (result.status, result.provider_id, result.error, commit.begun) == ("succeeded", "sent1", "", True)
    [request] = box.sends
    assert str(request.url) == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
    assert request.headers["authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert request.headers["content-type"] == "application/json"
    body = json.loads(request.content)
    assert set(body) == {"raw"} and base64.urlsafe_b64decode(body["raw"]) == compose.wire_bytes(outgoing)
    got = box.mail()
    assert str(got["From"]) == f"Robin Wren <{ME}>" and str(got["Subject"]) == "Plan für Juni"
    assert str(got["To"]) == "dana@example.com, lee@example.com" and str(got["Cc"]) == "kim@example.com"
    assert got["Bcc"] is None
    assert got["In-Reply-To"] is None and got["References"] is None
    # The one other request reads the sent message back.
    assert [r.method for r in box.requests] == ["POST", "GET"]


def test_the_client_never_follows_or_waits_past_the_connection(box):
    send()
    kwargs = box.clients[0]
    assert kwargs["follow_redirects"] is False and "transport" not in kwargs
    waits = box.sends[0].extensions["timeout"]
    assert waits["connect"] < gmail.SEND_TIMEOUT_S <= waits["read"]     # or "never connected" could not be told
    assert gmail.TOTAL_S < executor.SEND_TIMEOUT_S


def test_an_address_in_another_alphabet_goes_out_in_ascii(box):
    assert send(new(["dana@bücher.example"])).status == "succeeded"
    assert "xn--bcher-kva.example" in str(box.mail()["To"])


# --- through the outbox's handlers ------------------------------------------------------------------

def reply(**payload):
    """A reply as it really goes: worked out, approved, then sent."""
    async def go():
        asked = {"message_id": "<a1@example.com>", "body": "Sure", "account": ME, **payload}
        prepared = await executor.prepare_email_reply(asked)
        assert prepared["ok"], prepared
        with action():
            return prepared["reply"], await executor.reply_to_email({**asked, "expected_reply": prepared["reply"]})
    return asyncio.run(go())


@pytest.fixture
def named(box, monkeypatch):
    accounts.update(ME, name="Robin Wren")
    accounts.set_aliases(ME, [ALIAS])
    monkeypatch.setattr(executor, "_refresh", lambda *a: None)
    return box


def test_a_reply_stays_in_its_conversation_and_comes_from_the_alias_it_was_sent_to(named):
    approved, answer = reply(reply_all=True)
    assert answer["ok"] and answer["status"] == "succeeded"
    [request] = named.sends
    assert json.loads(request.content)["threadId"] == "t1"
    got = named.mail()
    assert got["In-Reply-To"] == "<a1@example.com>"
    assert got["References"].split() == ["<root@example.com>", "<mid@example.com>", "<a1@example.com>"]
    assert str(got["From"]) == f"Robin Wren <{ALIAS}>" == f"Robin Wren <{approved['from']}>"
    assert (str(got["To"]), str(got["Cc"])) == ("dana@example.com", "lee@example.com, kim@example.com")
    assert str(got["Subject"]) == "Re: Lunch"


def test_copies_lists_every_email_with_the_id_but_no_hidden_one(box, monkeypatch):
    said = {"one": ("<a1@example.com>", ["INBOX"]), "two": ("<A1@example.com>", ["SENT"]),
            "spam": ("<a1@example.com>", ["SPAM"]), "near": ("<xa1@example.com>", ["INBOX"])}
    asked = []

    async def listed(_http, limit, *, query="", **_more):
        asked.append((limit, query))
        return list(said)

    async def get(_http, path, _params=None):
        rfc_id, labels = said[path.rpartition("/")[2]]
        return {"labelIds": labels, "payload": {"headers": [{"name": "Message-Id", "value": rfc_id}]}}
    monkeypatch.setattr(G, "_list_ids", listed)
    monkeypatch.setattr(G, "_get", get)
    provider = accounts.provider(ME)
    assert asyncio.run(provider.copies("<a1@example.com>")) == ["one", "two"] and asked == [(6, "rfc822msgid:a1@example.com")]
    assert asyncio.run(provider.copies("<a b>")) == [] and len(asked) == 1


def test_new_mail_from_an_alias(named):
    async def go():
        with action():
            return await executor.send_email({"account": ALIAS, "to": ["dana@example.com"], "subject": "x", "body": "y"})
    answer = asyncio.run(go())
    assert answer["status"] == "succeeded" and answer["account"] == ME
    assert str(named.mail()["From"]) == f"Robin Wren <{ALIAS}>" and "threadId" not in json.loads(named.sends[0].content)


def test_an_unsure_reply_is_unknown_in_the_outbox_too(named):
    named.answer = lambda: httpx.Response(503)
    _, answer = reply()
    assert (answer["ok"], answer["status"], answer["dispatch_started"]) == (False, "unknown", True)
    assert len(named.sends) == 1 and named.requests[-1] is named.sends[0]


# --- before the point of no return: nothing was sent, and nothing was asked ---------------------------

def nothing(box, reason, outgoing=None, *, requests=0, commit=None):
    commit = commit or Commit()
    result = send(outgoing, commit)
    assert (result.status, result.reason, result.provider_id) == ("not_attempted", reason, "")
    assert "othing was sent" in result.error
    assert not commit.begun and not box.sends and len(box.requests) == requests
    return result


def test_no_permission_to_send(box):
    connected(box.world, scopes=[*G._consent_scopes(), G.EVENTS_SCOPE, G.CONTACTS_SCOPE])
    assert "isn't allowed to send" in nothing(box, "scope_missing_send").error


def test_an_expired_sign_in(box):
    connected(box.world, scopes=SEND_SCOPES, auth_expired=5)
    assert "expired" in nothing(box, "signin_expired").error


def test_a_sign_in_that_expires_while_asking_for_a_token(box):
    G._access.clear()
    box.token = lambda: httpx.Response(400, json={"error": "invalid_grant", "error_description": OLD})
    assert "expired" in nothing(box, "signin_expired", requests=1).error
    assert saved()["accounts"][ME]["auth_expired"]
    nothing(box, "signin_expired", requests=1)                  # and it isn't asked again


def test_a_locked_or_missing_sign_in(box):
    box.world.store.problem = box.world.store.SecretsLocked(LOCKED)
    forget_memory()
    G.load_config()
    assert LOCKED in nothing(box, "secret_store_locked").error
    box.world.store.problem = None
    box.world.store.held.clear()
    forget_memory()
    G.load_config()
    assert G.TOKEN_GONE in nothing(box, "signin_expired").error


def test_an_account_that_is_not_connected(box):
    stranger = Account("sam@example.com", "gmail")
    outgoing = compose.new_mail(stranger, to=["dana@example.com"], cc=[], subject="x", body="y")
    result = asyncio.run(gmail.GmailProvider(stranger).send(outgoing, Commit()))
    assert (result.status, result.reason) == ("not_attempted", "not_connected") and not box.requests


@pytest.mark.parametrize("token", [
    lambda: httpx.Response(500, text="invented server words"), lambda: httpx.Response(200, text="<html>"),
    lambda: httpx.Response(200, json={"access_token": FRESH, "expires_in": 30}),
    lambda: (_ for _ in ()).throw(httpx.ConnectError("invented")),
    lambda: (_ for _ in ()).throw(httpx.ReadTimeout("invented"))])
def test_no_usable_token(box, token):
    G._access.clear()
    box.token = token
    assert "invented" not in nothing(box, "unreachable", requests=1).error


def test_a_token_that_never_comes(box, monkeypatch):
    G._access.clear()
    monkeypatch.setattr(gmail, "TOKEN_TIMEOUT_S", 0.05)

    async def stuck(_http):
        await asyncio.sleep(30)
    monkeypatch.setattr(G, "access_token", stuck)
    nothing(box, "unreachable")


def test_a_token_about_to_run_out_is_replaced_first(box):
    signed_in(90)
    assert send().status == "succeeded"
    assert [str(r.url) for r in box.requests][:2] == [G.TOKEN_URL, gmail.SEND_URL]
    assert box.sends[0].headers["authorization"] == f"Bearer {FRESH}"


def test_an_account_disconnected_or_reconnected_meanwhile(box):
    G._access.clear()
    box.on_token = lambda: G._epochs.__setitem__(ME, G._epochs.get(ME, 0) + 1)
    nothing(box, "unreachable", requests=1)


def test_a_message_that_is_not_the_approved_one(box):
    def altered(change):
        outgoing = new(["dana@example.com"], ["kim@example.com"])
        change(outgoing.message)
        return outgoing

    def swap(name, value):
        def change(message):
            del message[name]
            message[name] = value
        return change
    for change in (swap("To", "eve@example.com"), swap("Cc", "eve@example.com"), swap("From", "eve@example.com"),
                   swap("To", "dana@example.com, eve@example.com"), lambda m: m.__delitem__("Cc"),
                   swap("Bcc", "eve@example.com")):
        nothing(box, "invalid", altered(change))


def test_mail_of_another_account_or_a_made_up_conversation(box):
    nothing(box, "invalid", compose.new_mail(Account("sam@example.com", "gmail"), to=["dana@example.com"], cc=[],
                                             subject="x", body="y"))
    for thread in ("../drafts", "t 1", "t1\n"):
        outgoing = new()
        object.__setattr__(outgoing, "thread_id", thread)
        nothing(box, "invalid", outgoing)


def test_too_large(box, monkeypatch):
    monkeypatch.setattr(compose, "MAX_SEND_BYTES", 2000)
    nothing(box, "too_large", new(body="y" * 3000))


def test_a_send_given_up_before_it_began(box):
    commit = Commit()
    assert commit.abandon()
    nothing(box, "cancelled", commit=commit)


def test_a_message_is_never_sent_twice_under_one_approval(box):
    commit = Commit()
    assert send(commit=commit).status == "succeeded"
    asked = len(box.requests)
    assert send(commit=commit).status == "not_attempted" and len(box.requests) == asked


def test_anything_unplanned_before_the_request(box, monkeypatch):
    monkeypatch.setattr(compose, "seen_by_server", lambda data: 1 / 0)
    nothing(box, "failed")


def test_a_client_that_cannot_be_made(box, monkeypatch):
    def client(**_kwargs):
        raise OSError("invented certificate store trouble")
    monkeypatch.setattr(gmail.httpx, "AsyncClient", client)
    G._access[ME]["expires"] = time.time() + 3600
    monkeypatch.setattr(gmail.GmailProvider, "_token", lambda self: asyncio.sleep(0, ACCESS_TOKEN))
    nothing(box, "failed")


# --- after it: one request, and only Google's refusal proves nothing was sent ---------------------------

def after(box, status, reason=None):
    """What a send came to, once the request had begun; it made one request and no other."""
    commit = Commit()
    result = send(commit=commit)
    assert result.status == status and commit.begun and not result.provider_id
    if reason:
        assert result.reason == reason and "othing was sent" in result.error
    else:
        assert result.reason == "unconfirmed" and "Check your Sent mail" in result.error
        assert wording.MAY_HAVE_GONE in result.error
        assert "othing was sent" not in result.error
    assert len(box.sends) == 1 and len(box.requests) == 1
    return result


def error(*reasons, key="errors"):
    return {"error": {"code": 403, "message": "invented server words", key: [{"reason": r} for r in reasons]}}


@pytest.mark.parametrize("code, body, reason", [
    (400, None, "refused"), (404, None, "refused"), (413, None, "too_large"), (429, None, "provider_rate_limited"),
    (401, None, "signin_expired"), (403, None, "refused"), (403, error("domainPolicy"), "refused"),
    (403, error("insufficientPermissions"), "scope_missing_send"),
    (403, error("ACCESS_TOKEN_SCOPE_INSUFFICIENT", key="details"), "scope_missing_send"),
    (403, error("userRateLimitExceeded"), "provider_rate_limited"),
    (403, error("RATE_LIMIT_EXCEEDED", key="details"), "provider_rate_limited"),
    (403, {"error": ["not", "the", "shape"]}, "refused"), (403, [1], "refused"),
    (403, {"error": {"errors": {"reason": 1}, "details": [None, "x"]}}, "refused")])
def test_googles_refusal_is_proof(box, code, body, reason):
    box.answer = lambda: httpx.Response(code, json=body) if body is not None else httpx.Response(code, text="<html>")
    assert "invented" not in after(box, "not_attempted", reason).error


@pytest.mark.parametrize("code", [400, 401, 403, 404, 413, 429])
def test_a_refusal_once_it_began_is_unknown_to_whoever_asked(box, code):
    box.answer = lambda: httpx.Response(code)

    async def go():
        with action() as start:
            return await executor.deliver(accounts.provider(ME), new(), request=executor.Request()), start.give_up()
    result, stopped = asyncio.run(go())
    assert (result.status, result.reason, stopped) == ("unknown", "unconfirmed", False)
    assert "othing was sent" not in result.error and len(box.sends) == 1


@pytest.mark.parametrize("code", [201, 202, 204, 206, 301, 302, 307, 308, 402, 405, 406, 408, 409, 410, 412, 418, 425,
                                  500, 502, 503, 504, 599])
def test_any_other_status_proves_nothing(box, code):
    box.answer = lambda: httpx.Response(code, json={"id": "sent1"},
                                        headers={"location": gmail.SEND_URL, "retry-after": "0"})
    after(box, "unknown")


@pytest.mark.parametrize("answer", [
    b"", b"<html>", b"{", b"[]", b"null", b'"sent1"', b"{}", b'{"id": ""}', b'{"id": null}', b'{"id": 7}',
    b'{"id": ["sent1"]}', b'{"id": "../x"}', b"\xff\xfe", b"[" * 60_000,
    b'{"id": "sent1", "pad": "' + b"x" * 70_000 + b'"}'])
def test_a_success_that_cannot_be_read_proves_nothing(box, answer):
    box.answer = lambda: httpx.Response(200, content=answer)
    after(box, "unknown")


@pytest.mark.parametrize("failure", [
    httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.WriteError, httpx.CloseError,
    httpx.RemoteProtocolError, httpx.LocalProtocolError, httpx.ProxyError, httpx.DecodingError, OSError, RuntimeError,
    TimeoutError])
def test_a_request_that_failed_after_it_began(box, failure):
    def answer():
        raise failure("invented server words")
    box.answer = answer
    assert "invented" not in after(box, "unknown").error


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout])
def test_a_connection_that_was_never_made_is_proof(box, failure):
    def answer():
        raise failure("invented")
    box.answer = answer
    result = after(box, "not_attempted", "unreachable")
    assert "invented" not in result.error and result.never_left


def test_the_email_goes_only_after_begin(box):
    commit, begun = Commit(), []

    def answer():
        begun.append(commit.begun)
        return httpx.Response(400)
    box.answer = answer
    result = send(commit=commit)
    assert begun == [True] and result.status == "not_attempted" and not result.never_left


def slow(status, *parts, fail=None):
    """An answer whose body stops after `parts`: it hangs, or the connection fails."""
    async def body():
        for part in parts:
            yield part
        if fail:
            raise fail("invented")
        await asyncio.sleep(30)
    return lambda: httpx.Response(status, content=body())


def test_no_answer_in_time(box, monkeypatch):
    monkeypatch.setattr(gmail, "SEND_TIMEOUT_S", 0.05)
    box.answer = lambda: asyncio.sleep(30)
    after(box, "unknown")


@pytest.mark.parametrize("fail", [None, httpx.ReadError, httpx.RemoteProtocolError])
def test_an_answer_cut_off(box, monkeypatch, fail):
    monkeypatch.setattr(gmail, "SEND_TIMEOUT_S", 0.05)
    box.answer = slow(200, b'{"id": "sent1"', fail=fail)
    after(box, "unknown")
    for code, status, reason in ((400, "not_attempted", "refused"), (403, "not_attempted", "refused"),
                                 (401, "not_attempted", "signin_expired"), (503, "unknown", None)):
        box.requests.clear()
        signed_in()
        box.answer = slow(code, b'{"error": {', fail=fail)
        after(box, status, reason)                              # the status had already said it


def test_a_refused_token_is_dropped_but_the_send_is_not_repeated(box):
    box.answer = lambda: httpx.Response(401)
    after(box, "not_attempted", "signin_expired")
    assert ME not in G._access and "auth_expired" not in saved()["accounts"][ME]
    # A second approval is a second send: it starts with a new token.
    box.requests.clear()
    box.answer = Gmail().answer
    assert send().status == "succeeded"
    assert [str(r.url) for r in box.requests][:2] == [G.TOKEN_URL, gmail.SEND_URL]


@pytest.mark.parametrize("answer", [lambda: httpx.Response(500), lambda: httpx.Response(200, text="<html>"),
                                    lambda: (_ for _ in ()).throw(httpx.ReadTimeout("invented"))])
def test_an_unknown_send_with_a_token_that_also_went_bad(box, answer):
    """The refresh path is the one place a request could be made again."""
    def revoke():
        G._access.clear()
    box.on_send, box.answer = revoke, answer
    after(box, "unknown")
    assert not [r for r in box.requests if str(r.url) == G.TOKEN_URL]


def test_the_caller_giving_up_after_it_began(box):
    async def go():
        started = asyncio.Event()
        box.on_send = started.set
        box.answer = lambda: asyncio.sleep(30)
        result = await executor.deliver(gmail.GmailProvider(me()), new(), timeout=0.2)
        assert started.is_set()
        for task in list(executor._left):
            task.cancel()
        return result
    assert asyncio.run(go()).status == "unknown" and len(box.requests) == 1


def test_the_caller_giving_up_before_it_began(box):
    async def go():
        waiting = asyncio.Event()

        async def token(self):
            await waiting.wait()
            return ACCESS_TOKEN
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(gmail.GmailProvider, "_token", token)
            result = await executor.deliver(gmail.GmailProvider(me()), new(), timeout=0.05)
            waiting.set()                                       # the send goes on alone, and stops itself
            await asyncio.gather(*list(executor._left))
        return result
    result = asyncio.run(go())
    assert result.status == "not_attempted" and not box.requests


# --- the sent message, read back --------------------------------------------------------------------------

@pytest.mark.parametrize("changed", [
    {"From": "other@example.org"}, {"To": "eve@example.com"}, {"To": "dana@example.com, eve@example.com"},
    {"To": "dana@example.com <eve@example.com>"}, {"Cc": ""}, {"Cc": "eve@example.com"}, {"Bcc": "eve@example.com"},
    {"Subject": "Another plan"}, {"threadId": "t2"}])
def test_a_message_gmail_changed_is_not_called_sent_as_approved(box, changed):
    outgoing = new(cc=["kim@example.com"])
    object.__setattr__(outgoing, "thread_id", "t1")
    box.changed = changed
    result = send(outgoing)
    assert (result.status, result.reason) == ("unknown", "unconfirmed")
    assert "differently" in result.error and len(box.sends) == 1


def test_an_alias_gmail_replaced_is_noticed(box):
    box.changed = {"From": f"Robin Wren <{ME}>"}
    assert send(new(sender=ALIAS)).status == "unknown"


@pytest.mark.parametrize("changed", [
    {"From": f'"Wren, Robin" <{ME.upper()}>'}, {"To": "Dana Holt <Dana@Example.com>"},
    {"Subject": "=?utf-8?q?Plan_f=C3=BCr?=\r\n =?utf-8?q?_Juni?="}])
def test_the_same_message_written_another_way_is_the_same(box, changed):
    box.changed = changed
    assert send(new(subject="Plan für  Juni")).status == "succeeded"


def test_a_message_that_cannot_be_read_back_was_still_sent(box, monkeypatch):
    monkeypatch.setattr(gmail, "READ_BACK_TIMEOUT_S", 0.05)

    async def fails():
        raise httpx.ReadError("invented")

    def answers(response):
        async def go():
            return response
        return go
    for read_back in (fails, lambda: asyncio.sleep(30), answers(httpx.Response(404)), answers(httpx.Response(500)),
                      answers(httpx.Response(200, text="<html>")), answers(httpx.Response(200, json=[])),
                      answers(httpx.Response(200, json={"payload": {}}))):
        box.requests.clear()
        box.read_back = read_back
        assert send().status == "succeeded" and len(box.sends) == 1


def test_a_token_refused_while_reading_back_never_repeats_the_send(box):
    answers = [httpx.Response(401)]

    async def read_back():
        return answers.pop() if answers else httpx.Response(200, json=box.kept())
    box.read_back = read_back
    assert send().status == "succeeded"
    assert [(r.method, str(r.url).split("?")[0].rsplit("/", 1)[1]) for r in box.requests] == [
        ("POST", "send"), ("GET", "sent1"), ("POST", "token"), ("GET", "sent1")]


def test_reading_back_never_outlasts_the_whole_wait(box, monkeypatch):
    monkeypatch.setattr(gmail, "TOTAL_S", 0.3)
    box.read_back = lambda: asyncio.sleep(30)
    started = time.monotonic()
    assert send().status == "succeeded" and time.monotonic() - started < 5


# --- what is printed and saved -----------------------------------------------------------------------------

def test_nothing_secret_or_private_is_printed(box, capfd, caplog):
    caplog.set_level("INFO", logger="harbor")
    for answer in (box.answer, lambda: httpx.Response(401), lambda: httpx.Response(503),
                   lambda: httpx.Response(403, json=error("domainPolicy"))):
        box.answer = answer
        signed_in()
        send(new(subject="a private subject", body="private words"))
    shown = "".join(capfd.readouterr()) + caplog.text
    assert not any(words in shown for words in (*SECRETS, "private", "dana@example.com", "invented server words"))


# --- a real connection ----------------------------------------------------------------------------------------

@pytest.fixture
def wire(world, monkeypatch):  # noqa: F811
    """A server on 127.0.0.1 that reads each request and then does `do(connection)`."""
    connected(world, scopes=SEND_SCOPES)
    signed_in()
    for name in ("http_proxy", "all_proxy", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    made = SimpleNamespace(connections=0, posts=0, do=lambda connection: None, read_all=True)
    listener = listen()
    made.listener = listener
    url = f"http://127.0.0.1:{listener.getsockname()[1]}"

    def serve():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            made.connections += 1
            with connection, contextlib.suppress(OSError):
                connection.settimeout(5)
                data = b""
                while b"\r\n\r\n" not in data:
                    if not (more := connection.recv(65536)):
                        break
                    data += more
                made.posts += data.startswith(b"POST /messages/send ")
                head, _, body = data.partition(b"\r\n\r\n")
                length = next((int(line.split(b":")[1]) for line in head.split(b"\r\n")
                               if line.lower().startswith(b"content-length:")), 0)
                while made.read_all and len(body) < length and (more := connection.recv(65536)):
                    body += more
                made.do(connection)
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    monkeypatch.setattr(G, "API", url)
    monkeypatch.setattr(gmail, "SEND_URL", f"{url}/messages/send")
    yield made
    with contextlib.suppress(OSError):
        listener.shutdown(socket.SHUT_RDWR)
    listener.close()
    thread.join(5)
    assert not thread.is_alive()


def reset(connection):
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")


@pytest.mark.parametrize("do", [
    lambda c: None,                                                                 # closed without a word
    reset,
    lambda c: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{\"id\": \"sent1\""),
    lambda c: c.sendall(b"HTTP/1.1 200 OK\r\n"),
    lambda c: c.sendall(b"not http at all\r\n\r\n"),
    lambda c: c.sendall(b"HTTP/1.1 503 Busy\r\nRetry-After: 0\r\nContent-Length: 0\r\n\r\n"),
    lambda c: c.sendall(b"HTTP/1.1 307 Again\r\nLocation: /messages/send\r\nContent-Length: 0\r\n\r\n")])
def test_a_real_connection_lost_after_the_request_is_unknown_and_not_tried_again(wire, do):
    wire.do = do
    result = send()
    assert (result.status, result.reason) == ("unknown", "unconfirmed")
    time.sleep(0.05)
    assert (wire.connections, wire.posts) == (1, 1)


def test_a_real_connection_lost_while_the_message_is_going_out(wire):
    wire.read_all, wire.do = False, reset
    assert send(new(body="y" * 8_000_000)).status == "unknown" and (wire.connections, wire.posts) == (1, 1)


def test_a_real_refusal(wire):
    wire.do = lambda c: c.sendall(b"HTTP/1.1 400 Bad\r\nContent-Length: 0\r\n\r\n")
    result = send()
    assert (result.status, result.reason, wire.connections) == ("not_attempted", "refused", 1)


def test_nobody_listening(wire, monkeypatch):
    with listen() as gone:
        port = gone.getsockname()[1]
    monkeypatch.setattr(gmail, "SEND_URL", f"http://127.0.0.1:{port}/messages/send")
    result = send()
    assert (result.status, result.reason, wire.connections) == ("not_attempted", "unreachable", 0)
