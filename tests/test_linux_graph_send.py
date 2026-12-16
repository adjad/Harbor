"""Sending through Microsoft (service/providers/mail/graph.py), from the approved message to what is
said about it. Graph is tests/fakes/microsoft.py, which records every request; the last part uses a
real socket on 127.0.0.1. Everything is invented.

The rule under test: "nothing was sent" only with proof, doubt is "unknown", and there is never a
second request to send."""
from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time
from email import message_from_bytes, policy
from types import SimpleNamespace

import httpx
import pytest

from service.providers import microsoft as M
from service.providers.mail import accounts, compose, executor, graph
from service.providers.mail.base import Account, Commit
from tests.fakes import microsoft as fake
from tests.fakes.linux_action import action
from tests.fakes.loopback import listen
from tests.fakes.microsoft import ACCESS, ME, who

ALIAS = "robin@wren.test"


@pytest.fixture
def box(monkeypatch, tmp_path):
    made = fake.install(monkeypatch, tmp_path)
    fake.connect(made, "send", aliases=(ALIAS,))
    signed_in()
    monkeypatch.setattr(graph, "LOOK_EVERY_S", 0.01)
    monkeypatch.setattr(graph, "LOOK_S", 0.1)
    monkeypatch.setattr(graph, "LOOK_AFTER_YES_S", 0.1)
    yield made
    accounts._providers.clear()


def signed_in(seconds=3600):
    M._access[ME] = {"token": ACCESS, "expires": time.time() + seconds, "generation": accounts.generation(ME)}


def new(to=("dana@example.com",), cc=(), subject="Plan", body="Hello", **more):
    return compose.new_mail(accounts.own()[ME], to=list(to), cc=list(cc), subject=subject, body=body, **more)


def send(outgoing=None, commit=None):
    result = asyncio.run(accounts.provider(ME).send(outgoing or new(), commit or Commit()))
    fake.clean(repr(result))
    return result


def drafts(box):
    return [m for m in box.mail.values() if m["isDraft"]]


# --- the requests ----------------------------------------------------------------------------------------

def test_a_draft_is_checked_then_sent_once(box):
    outgoing, commit = new(["dana@example.com", "lee@example.com"], ["kim@example.com"], "Plan für Juni"), Commit()
    result = send(outgoing, commit)
    assert (result.status, result.provider_id, result.error, commit.begun) == ("succeeded", "draft1", "", True)
    paths = box.paths()
    assert paths[:3] == ["POST /me/messages", "GET /me/messages/draft1", "POST /me/messages/draft1/send"]
    assert len(box.sends) == 1 and all(p.startswith("GET") for p in paths[3:])
    assert box.drafted == [compose.wire_bytes(outgoing)]
    got = message_from_bytes(box.drafted[0], policy=policy.default)
    assert str(got["From"]) == f"Robin Wren <{ME}>" and got["Bcc"] is None and str(got["Subject"]) == "Plan für Juni"
    [request] = box.sends
    assert request.content == b"" and request.headers["content-length"] == "0"
    assert request.headers["authorization"] == f"Bearer {ACCESS}"


def test_the_limits_leave_room_for_each_other(box):
    send()
    waits = box.sends[0].extensions["timeout"]
    assert waits["connect"] < graph.SEND_TIMEOUT_S <= waits["read"]     # or "never connected" could not be told
    assert graph.TOTAL_S < executor.SEND_TIMEOUT_S
    assert all(c["follow_redirects"] is False and "transport" not in c for c in box.clients)


# --- through the outbox's handlers ------------------------------------------------------------------------

@pytest.fixture
def named(box, monkeypatch):
    monkeypatch.setattr(executor, "_refresh", lambda *a: None)
    box.add("orig1", subject="Lunch", internetMessageId="<a1@example.com>", conversationId="T1",
            toRecipients=[who(ALIAS), who("lee@example.com")], ccRecipients=[who("kim@example.com")],
            headers={"References": "<root@example.com> <mid@example.com>"})
    return box


def reply(**payload):
    async def go():
        asked = {"message_id": "<a1@example.com>", "body": "Sure", "account": ME, **payload}
        prepared = await executor.prepare_email_reply(asked)
        assert prepared["ok"], prepared
        with action():
            return prepared["reply"], await executor.reply_to_email({**asked, "expected_reply": prepared["reply"]})
    return asyncio.run(go())


def test_a_reply_stays_in_its_conversation_and_comes_from_the_alias_it_was_sent_to(named):
    approved, answer = reply(reply_all=True)
    assert answer["ok"] and answer["status"] == "succeeded", answer
    assert "POST /me/messages/orig1/createReply" in named.paths() and len(named.sends) == 1
    got = message_from_bytes(named.drafted[0], policy=policy.default)
    assert got["In-Reply-To"] == "<a1@example.com>"
    assert got["References"].split() == ["<root@example.com>", "<mid@example.com>", "<a1@example.com>"]
    assert str(got["From"]) == f"Robin Wren <{ALIAS}>" == f"Robin Wren <{approved['from']}>"
    assert (str(got["To"]), str(got["Cc"])) == ("dana@example.com", "lee@example.com, kim@example.com")
    assert named.mail["draft1"]["conversationId"] == "T1"


def test_an_unsure_reply_is_unknown_in_the_outbox_too(named):
    named.on_send = lambda draft: fake.error(503)
    _, answer = reply()
    assert (answer["ok"], answer["status"], answer["dispatch_started"]) == (False, "unknown", True)
    assert len(named.sends) == 1


def test_a_reply_to_mail_that_is_gone(named):
    named.fail["POST /me/messages/orig1/createReply"] = lambda: fake.error(404)
    _, answer = reply()
    assert answer["status"] == "not_attempted" and "no longer in the mailbox" in answer["error"] and not named.sends


def test_a_reply_that_left_its_conversation_is_not_sent(named):
    named.alter_draft = lambda held: held.update(conversationId="T-other")
    assert reply()[1]["status"] == "not_attempted" and not named.sends and not drafts(named)


# --- before the point of no return: nothing was sent --------------------------------------------------------

def nothing(box, reason, outgoing=None, *, requests=None, commit=None):
    commit = commit or Commit()
    result = send(outgoing, commit)
    assert (result.status, result.reason, result.provider_id) == ("not_attempted", reason, ""), result
    assert "othing was sent" in result.error and not commit.begun and not box.sends
    assert requests is None or len(box.requests) == requests
    return result


def test_no_permission_to_send(box):
    fake.connect(box, "contacts")
    assert "isn't allowed to send" in nothing(box, "scope_missing_send", requests=0).error


def test_an_expired_sign_in(box):
    accounts.mark_expired(ME, accounts.generation(ME))
    nothing(box, "signin_expired", requests=0)


def test_a_sign_in_that_expires_while_asking_for_a_token(box):
    M._access.clear()
    box.token = lambda form: httpx.Response(400, json={"error": "invalid_grant"})
    nothing(box, "signin_expired", requests=1)
    nothing(box, "signin_expired", requests=1)


def test_a_locked_keyring(box):
    M._access.clear()
    box.keyring.problem = box.keyring.SecretsLocked("Your keyring is locked.")
    nothing(box, "secret_store_locked", requests=0)


def test_an_account_that_was_removed_or_hidden(box):
    provider, outgoing = accounts.provider(ME), new()
    box.client_path.unlink()
    result = asyncio.run(provider.send(outgoing, Commit()))
    assert (result.status, result.reason) == ("not_attempted", "not_connected") and box.requests == []


def test_a_message_that_is_not_the_approved_one(box):
    def altered(name, value):
        outgoing = new(["dana@example.com"], ["kim@example.com"])
        del outgoing.message[name]
        if value:
            outgoing.message[name] = value
        return outgoing
    for name, value in (("To", "eve@example.com"), ("Cc", "eve@example.com"), ("From", "eve@example.com"),
                        ("To", "dana@example.com, eve@example.com"), ("Cc", ""), ("Bcc", "eve@example.com")):
        nothing(box, "invalid", altered(name, value), requests=0)


def test_mail_of_another_account_or_a_made_up_original(box):
    nothing(box, "invalid", compose.new_mail(Account("sam@example.com", "graph"), to=["dana@example.com"], cc=[],
                                             subject="x", body="y"), requests=0)
    for original, thread in (("../drafts", "T1"), ("orig1\n", "T1"), ("orig1", ""), ("", "T1")):
        outgoing = new()
        for key, value in (("kind", "reply"), ("original_id", original), ("thread_id", thread)):
            object.__setattr__(outgoing, key, value)
        nothing(box, "invalid", outgoing, requests=0)


def test_too_large(box, monkeypatch):
    box.fail["POST /me/messages"] = lambda: fake.error(413)
    nothing(box, "too_large")
    monkeypatch.setattr(compose, "MAX_SEND_BYTES", 2000)
    nothing(box, "too_large", new(body="y" * 3000), requests=1)


def test_a_send_given_up_before_it_began(box):
    commit = Commit()
    assert commit.abandon()
    nothing(box, "cancelled", commit=commit)
    assert drafts(box) == []                                    # Harbor's own draft is taken away again


def test_a_message_is_never_sent_twice_under_one_approval(box):
    commit = Commit()
    assert send(commit=commit).status == "succeeded"
    assert send(commit=commit).status == "not_attempted" and len(box.sends) == 1


def lost(kind):
    def give():
        raise kind("invented")
    return give


@pytest.mark.parametrize("answer", [
    lambda: fake.error(400), lambda: fake.error(401), lambda: fake.error(403), lambda: fake.error(500),
    lambda: fake.error(429), lambda: httpx.Response(201, text="<html>"), lambda: httpx.Response(201, json={}),
    lambda: httpx.Response(201, json={"id": "../x"}), lost(httpx.ReadTimeout), lost(httpx.ConnectError),
    lost(RuntimeError)])
def test_a_draft_that_cannot_be_made(box, answer):
    box.fail["POST /me/messages"] = answer
    result = send()
    assert result.status == "not_attempted" and "othing was sent" in result.error and not box.sends
    assert box.paths().count("POST /me/messages") == 1


@pytest.mark.parametrize("answer", [lambda: fake.error(500), lambda: fake.error(404), lost(httpx.ReadTimeout),
                                    lambda: httpx.Response(200, text="<html>")])
def test_a_draft_that_cannot_be_read_back_is_not_sent(box, answer):
    real, looks = answer, []

    def once():                                 # only the first look fails; the one before deleting works
        looks.append(1)
        return real() if len(looks) == 1 else httpx.Response(200, json=box.chosen(box.mail["draft1"], {}))
    box.fail["GET /me/messages/draft1"] = once
    result = send()
    assert result.status == "not_attempted" and not box.sends and drafts(box) == []


@pytest.mark.parametrize("change", [
    {"from": who("eve@example.com")}, {"from": None}, {"subject": "Other"}, {"toRecipients": []},
    {"toRecipients": [who("dana@example.com"), who("eve@example.com")]}, {"toRecipients": [{"emailAddress": {}}]},
    {"toRecipients": None}, {"ccRecipients": [who("eve@example.com")]}, {"bccRecipients": [who("eve@example.com")]},
    {"bccRecipients": None}, {"isDraft": False}, {"isDraft": None}])
def test_a_draft_microsoft_changed_is_not_sent(box, change):
    box.alter_draft = lambda held: held.update(change)
    nothing(box, "mismatch")
    assert ("draft1" in box.mail) is ("isDraft" in change)      # what isn't a draft is never deleted


def test_the_same_message_written_another_way_is_the_same(box):
    box.alter_draft = lambda held: held.update(
        subject="Plan  ", toRecipients=[who("DANA@Example.com", "Dana Holt")], **{"from": who(ME.upper(), "R. Wren")})
    assert send().status == "succeeded"


def test_a_draft_that_takes_too_long(box, monkeypatch):
    monkeypatch.setattr(graph, "TOTAL_S", 0.15)
    monkeypatch.setattr(graph, "SEND_TIMEOUT_S", 0.0)

    looks = []

    async def stuck():
        looks.append(1)
        if len(looks) == 1:
            await asyncio.sleep(30)
        return httpx.Response(200, json=box.chosen(box.mail["draft1"], {}))
    box.fail["GET /me/messages/draft1"] = stuck
    nothing(box, "timeout")
    assert drafts(box) == []


def test_a_token_lost_after_the_draft_takes_the_draft_away(box, monkeypatch):
    real = M.access_token

    async def short(address, life=M._LIFE_S):
        if life == graph.SEND_TIMEOUT_S + 60.0:
            raise M.MailError(M.UNREACHABLE)
        return await real(address, life)
    monkeypatch.setattr(M, "access_token", short)
    nothing(box, "unreachable")
    assert drafts(box) == []


# --- after it: one request, and only Microsoft's refusal proves nothing was sent --------------------------------

@pytest.mark.parametrize("code, reason", [(400, "refused"), (401, "signin_expired"), (403, "refused"),
                                          (404, "refused"), (413, "too_large"), (429, "provider_rate_limited")])
def test_microsofts_refusal_is_proof(box, code, reason):
    box.on_send = lambda draft: fake.error(code)
    commit = Commit()
    result = send(commit=commit)
    assert (result.status, result.reason) == ("not_attempted", reason) and "othing was sent" in result.error
    assert commit.begun and len(box.sends) == 1
    assert len(drafts(box)) == 1 and not deletes(box)           # the request had begun: it stays in Drafts


@pytest.mark.parametrize("code", [400, 401, 403, 404, 413, 429])
def test_a_refusal_once_it_began_is_unknown_to_whoever_asked(box, code):
    box.on_send = lambda draft: fake.error(code)

    async def go():
        with action() as start:
            return await executor.deliver(accounts.provider(ME), new(), request=executor.Request()), start.give_up()
    result, stopped = asyncio.run(go())
    assert (result.status, result.reason, stopped) == ("unknown", "unconfirmed", False)
    assert "othing was sent" not in result.error and len(box.sends) == 1


# --- the draft Harbor made ---------------------------------------------------------------------------------

def deletes(box):
    return [p for p in box.paths() if p.startswith("DELETE")]


@pytest.mark.parametrize("code", [400, 403, 404, 429])
def test_a_refusal_never_deletes_the_copy_in_sent(box, code):
    """The id stays the same when a message moves to Sent."""
    sent_but(box, lambda: fake.error(code))
    send()
    assert box.mail["draft1"]["parentFolderId"] == "F-sentitems" and not deletes(box)


def never_connected(box, meanwhile):
    def go(draft):
        meanwhile(box.mail[draft])
        raise httpx.ConnectError("invented")
    box.on_send = go
    assert send().never_left and len(box.sends) == 1


def test_harbors_own_unsent_draft_is_taken_away(box):
    never_connected(box, lambda held: None)
    assert "draft1" not in box.mail and len(deletes(box)) == 1


@pytest.mark.parametrize("meanwhile", [
    {"changeKey": "key-edited", "subject": "My own words"},                     # the person edited it
    {"isDraft": False, "parentFolderId": "F-sentitems"},                        # or sent it
    {"isDraft": None}, {"changeKey": None}, {"changeKey": ""}])
def test_a_draft_that_is_the_persons_now_is_never_deleted(box, meanwhile):
    never_connected(box, lambda held: held.update(meanwhile))
    assert "draft1" in box.mail and not deletes(box)


@pytest.mark.parametrize("key", [None, ""])
def test_a_draft_with_no_version_to_compare_is_never_deleted(box, key):
    box.alter_draft = lambda held: held.update(changeKey=key)
    never_connected(box, lambda held: None)
    assert "draft1" in box.mail and not deletes(box)


def test_a_draft_that_cannot_be_looked_at_again_is_never_deleted(box):
    never_connected(box, lambda held: box.fail.__setitem__("GET /me/messages/draft1", lambda: fake.error(503)))
    assert "draft1" in box.mail and not deletes(box)


def test_a_cancelled_send_leaves_a_draft_the_person_edited(box):
    commit = Commit(lambda: box.mail["draft1"].update(changeKey="key-edited"))   # says no: None
    assert send(commit=commit).reason == "cancelled"
    assert "draft1" in box.mail and not deletes(box) and not box.sends


@pytest.mark.parametrize("code", [200, 201, 204, 302, 307, 408, 409, 418, 500, 502, 503, 504])
def test_any_other_status_proves_nothing(box, code):
    box.on_send = lambda draft: httpx.Response(code, headers={"location": "https://graph.microsoft.com/v1.0/x"})
    result = send()
    assert (result.status, result.reason) == ("unknown", "unconfirmed") and "Sent" in result.error
    assert len(box.sends) == 1
    assert len(drafts(box)) == 1 and "DELETE /me/messages/draft1" not in box.paths()    # it may still go out


@pytest.mark.parametrize("kind", [httpx.ReadTimeout, httpx.ReadError, httpx.WriteError, httpx.WriteTimeout,
                                  httpx.RemoteProtocolError, RuntimeError])
def test_a_request_that_failed_after_it_began(box, kind):
    box.on_send = lambda draft: lost(kind)()
    assert send().status == "unknown" and len(box.sends) == 1


@pytest.mark.parametrize("kind", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout])
def test_a_connection_that_was_never_made_is_proof(box, kind):
    box.on_send = lambda draft: lost(kind)()
    assert (send().status, len(box.sends)) == ("not_attempted", 1)


def test_no_answer_in_time(box, monkeypatch):
    monkeypatch.setattr(graph, "SEND_TIMEOUT_S", 0.05)

    async def stuck():
        await asyncio.sleep(30)
    box.on_send = lambda draft: stuck()
    assert send().status == "unknown" and len(box.sends) == 1


# --- the copy in Sent -----------------------------------------------------------------------------------------------

def sent_but(box, then):
    def go(draft):
        box.deliver(draft)
        return then()
    box.on_send = go


@pytest.mark.parametrize("then", [lambda: fake.error(503), lost(httpx.ReadTimeout)])
def test_a_lost_answer_is_settled_by_the_copy_in_sent(box, then):
    sent_but(box, then)
    result = send()
    assert (result.status, result.provider_id) == ("succeeded", "draft1") and len(box.sends) == 1


@pytest.mark.parametrize("then", [lambda: httpx.Response(202), lambda: fake.error(503)])
def test_a_copy_that_differs_is_not_called_sent_as_approved(box, then):
    sent_but(box, then)
    box.alter_sent = lambda held: held["toRecipients"].append(who("eve@example.com"))
    result = send()
    assert result.status == "unknown" and "differently" in result.error and len(box.sends) == 1


@pytest.mark.parametrize("change", [{"isDraft": True}, {"parentFolderId": "F-outbox"}, {"parentFolderId": "F-drafts"}])
def test_only_a_sent_message_in_sent_settles_it(box, change):
    sent_but(box, lambda: fake.error(503))
    box.alter_sent = lambda held: held.update(change)
    assert send().status == "unknown"


def test_the_copy_may_take_a_moment(box):
    looked = []

    def give():
        looked.append(1)
        if len(looked) == 2:
            return fake.error(404)
        return httpx.Response(200, json=box.chosen(box.mail["draft1"], {}))
    box.on_send = lambda draft: (box.deliver(draft), box.fail.__setitem__("GET /me/messages/draft1", give),
                                 looked.append(1), fake.error(503))[-1]
    assert send().status == "succeeded" and len(looked) >= 3


@pytest.mark.parametrize("answer", [lambda: fake.error(500), lambda: fake.error(401), lost(httpx.ReadTimeout)])
def test_accepted_mail_stays_sent_when_the_copy_cannot_be_read(box, answer):
    def go(draft):
        box.deliver(draft)
        box.fail["GET /me/messages/draft1"] = answer
    box.on_send = go
    assert send().status == "succeeded" and len(box.sends) == 1


def test_the_caller_giving_up_after_it_began(box):
    async def go():
        began = asyncio.Event()

        async def stuck():
            began.set()
            await asyncio.sleep(30)
        box.on_send = lambda draft: stuck()
        commit = Commit()
        task = asyncio.create_task(accounts.provider(ME).send(new(), commit))
        await began.wait()
        assert commit.abandon() is False
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
    assert len(box.sends) == 1


def test_nothing_secret_or_private_is_printed(box, capfd, caplog):
    for answer in (None, fake.error(400), fake.error(503)):
        box.on_send = lambda draft, answer=answer: answer
        send(new(subject="private"))
    out = capfd.readouterr()
    shown = out.out + out.err + caplog.text
    fake.clean(shown)
    assert not any(w in shown for w in ("private", "dana@example.com"))


# --- a real connection ------------------------------------------------------------------------------------------------

@pytest.fixture
def wire(box, monkeypatch):
    """Only the request that sends goes to a server on 127.0.0.1, which does `do(connection)`."""
    for name in ("http_proxy", "all_proxy", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    made = SimpleNamespace(connections=0, posts=0, do=lambda connection: None, box=box)
    listener = listen()
    made.port = listener.getsockname()[1]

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
                while b"\r\n\r\n" not in data and (more := connection.recv(65536)):
                    data += more
                made.posts += data.startswith(b"POST /v1.0/me/messages/draft1/send ")
                made.do(connection)
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    class ToServer(httpx.AsyncBaseTransport):
        def __init__(self):
            self.plain, self.real = httpx.MockTransport(box), httpx.AsyncHTTPTransport()

        async def handle_async_request(self, request):
            if not request.url.path.endswith("/send"):
                return await self.plain.handle_async_request(request)
            request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=made.port)
            return await self.real.handle_async_request(request)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: box.real_client(transport=ToServer(), **kwargs))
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
    lambda c: c.sendall(b"HTTP/1.1 202 Acc"),
    lambda c: c.sendall(b"not http at all\r\n\r\n"),
    lambda c: c.sendall(b"HTTP/1.1 503 Busy\r\nRetry-After: 0\r\nContent-Length: 0\r\n\r\n"),
    lambda c: c.sendall(b"HTTP/1.1 307 Again\r\nLocation: /v1.0/me/messages/draft1/send\r\nContent-Length: 0\r\n\r\n")])
def test_a_real_connection_lost_after_the_request_is_unknown_and_not_tried_again(wire, do):
    wire.do = do
    result = send()
    assert (result.status, result.reason) == ("unknown", "unconfirmed")
    time.sleep(0.05)
    assert (wire.connections, wire.posts) == (1, 1)


def test_a_real_yes(wire):
    wire.do = lambda c: c.sendall(b"HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n")
    assert send().status == "succeeded" and (wire.connections, wire.posts) == (1, 1)


def test_the_email_goes_only_after_begin(box):
    commit, begun = Commit(), []

    def answer(_draft):
        begun.append(commit.begun)
        return fake.error(400)
    box.on_send = answer
    result = send(commit=commit)
    assert begun == [True] and result.status == "not_attempted" and not result.never_left


def test_a_real_refusal(wire):
    wire.do = lambda c: c.sendall(b"HTTP/1.1 400 Bad\r\nContent-Length: 0\r\n\r\n")
    assert send().reason == "refused" and wire.connections == 1


def test_nobody_listening(wire):
    with listen() as gone:
        wire.port = gone.getsockname()[1]
    result = send()
    assert (result.status, result.reason, wire.connections) == ("not_attempted", "unreachable", 0) and result.never_left
