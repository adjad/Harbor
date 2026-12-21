"""Every card's end says which surface answered and how long it waited: in the audit log
and in the turn's trace. The phone is decided by the key a request came in on, never by
what the request says, and the label never decides whether an answer is accepted. The one
exception only narrows: an answer through the iCloud phone relay ("phone_relay", marked by
the Mac app's relay on its body) applies once, so it can never widen what the Mac allows.

Invented keys, ids and tool arguments; a temp HARBOR_HOME and audit log only.
"""
from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import pytest
from fastapi import FastAPI

from service import credential_pipe, diagnostics, gateway_link, main
from service.agent import approver as A
from service.gateway_link import GATEWAY_KEY_HEADER
from service.local_http import AppKeyGuard

APP_KEY = "a7" * 32                         # invented
PRIVATE = "PRIVATE-TEXT"
TIMES = {"raised", "answered", "waited_s"}


@pytest.fixture
def log(tmp_path, monkeypatch):
    audit = importlib.import_module("service.safety.audit")
    monkeypatch.setattr(audit, "AUDIT_LOG", tmp_path / "audit.jsonl")
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path))
    monkeypatch.setattr(credential_pipe, "_app_key", APP_KEY)
    monkeypatch.setattr(credential_pipe, "_app_launch", True)
    main.SESSIONS.clear()

    def entries(event="approval"):
        if not audit.AUDIT_LOG.exists():
            return []
        rows = [json.loads(line) for line in audit.AUDIT_LOG.read_text().splitlines()]
        return [row for row in rows if row["event"] == event]
    yield entries
    main.SESSIONS.clear()


class Upstream:
    """The real route behind the real key guard, with a card waiting."""

    def __init__(self, tmp_path):
        self.trace = diagnostics.Trace("agent", root=tmp_path)
        routes = FastAPI()
        routes.post("/agent/approve")(main.approve)
        routes.post("/agent/approvals/{request_id}/decide")(main.approvals_decide)
        routes.get("/agent/approvals/pending")(main.approvals_pending)
        self.app = AppKeyGuard(routes)

    def answer(self, headers, approved=True, request_id="r1", path="/agent/approve", **more):
        async def scenario():
            import httpx

            async def emit(_event):
                pass
            card = A.InteractiveApprover(emit, timeout=5, request_id="r1")
            main.SESSIONS["r1"] = {"sid": "s1", "queue": None, "approver": card, "trace": self.trace}
            waiting = asyncio.create_task(card.confirm(
                {"id": "call_0", "tool": "send_message", "args": {"text": PRIVATE}, "preview": PRIVATE}))
            await asyncio.sleep(0)
            body = {"session_id": "s1", "action_id": "call_0", "approved": approved, "scope": "once", **more}
            if request_id:
                body["request_id"] = request_id
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                         base_url="http://127.0.0.1:8765") as client:
                self.pending = (await client.get("/agent/approvals/pending", headers=headers))
                reply = await client.post(path, headers=headers, json=body)
            if reply.status_code != 200:
                waiting.cancel()
                return reply, None
            return reply, await waiting
        return asyncio.run(scenario())


@pytest.fixture
def upstream(log, tmp_path):
    return Upstream(tmp_path)


APP = {"x-harbor-app-key": APP_KEY}


@pytest.mark.parametrize("sent,label", [
    ({"surface": "notch"}, "notch"), ({"surface": "chat"}, "chat"), ({"surface": "linux"}, "linux"),
    ({}, "unknown"),                                  # an older client
    ({"surface": "phone"}, "unknown"),                # only the key says phone
    ({"surface": "phone_relay"}, "phone_relay"),      # the Mac app's iCloud relay
    ({"origin": "phone"}, "phone_relay"),             # the relay's turn marker, on an answer
    ({"origin": "phone", "surface": "notch"}, "phone_relay"),
    ({"surface": "none"}, "unknown"), ({"surface": "someone@example.com"}, "unknown"),
    ({"surface": None}, "unknown"), ({"surface": ["notch"]}, "unknown"), ({"surface": {"a": 1}}, "unknown"),
])
@pytest.mark.parametrize("approved", [True, False])
@pytest.mark.parametrize("request_id", ["r1", None])
def test_an_app_key_answer_carries_a_closed_label_and_is_always_accepted(
        upstream, log, sent, label, approved, request_id):
    reply, verdict = upstream.answer(APP, approved, request_id, **sent)
    assert reply.json() == {"ok": True, "scope": "once"} and verdict is approved
    [row] = log()
    word = "approved" if approved else "denied"
    assert (row["tool"], row["answer"], row["surface"], row["scope"]) == ("send_message", word, label, "once")
    assert TIMES <= set(row) and 0 <= row["waited_s"] < 5 and row["raised"] <= row["answered"]
    assert set(row) == {"ts", "event", "tool", "answer", "surface", "scope"} | TIMES
    traced = [e for e in upstream.trace.events if e["stage"] == word]
    assert len(traced) == 1 and traced[0]["surface"] == label and traced[0]["waited_ms"] >= 0


@pytest.mark.parametrize("claim", [{}, {"surface": "notch"}, {"surface": "chat"}, {"surface": "phone"}])
def test_the_gateway_key_is_always_the_phone(upstream, log, claim):
    key = gateway_link.ensure_secret()
    reply, verdict = upstream.answer({GATEWAY_KEY_HEADER: key}, **claim)
    assert reply.status_code == 200 and verdict is True
    assert [row["surface"] for row in log()] == ["phone"]
    assert key not in json.dumps(log()) and APP_KEY not in json.dumps(log())


def test_the_gateway_key_is_the_phone_on_a_backend_that_requires_no_key(upstream, log, monkeypatch):
    monkeypatch.setattr(credential_pipe, "_app_launch", False)
    monkeypatch.setattr(credential_pipe, "_app_key", None)
    assert credential_pipe.app_key_state()[0] is False
    key = gateway_link.ensure_secret()
    upstream.answer({GATEWAY_KEY_HEADER: key, "x-harbor-app-key": "made-up"}, surface="notch")
    upstream.answer({}, surface="chat")
    assert [row["surface"] for row in log()] == ["phone", "chat"]


def test_an_app_key_request_cannot_pass_as_the_phone(upstream, log):
    upstream.answer({**APP, GATEWAY_KEY_HEADER: "0" * 64}, surface="notch")
    assert [row["surface"] for row in log()] == ["notch"]


def test_the_phone_gateway_forwards_no_label():
    from service.phone_gateway.app import _build_approve_body
    body = _build_approve_body({"session_id": "s1", "action_id": "a1", "approved": True,
                                "scope": "once", "surface": "notch"})
    assert "surface" not in body


def test_a_refused_request_answers_nothing(upstream, log):
    reply, _ = upstream.answer({}, surface="notch")
    assert reply.status_code == 403
    assert [row["answer"] for row in log()] == ["cancelled"]      # still open when the turn ended


def _confirm(events=None, timeout=5.0, then=None):
    async def scenario():
        async def emit(event):
            if events is not None:
                events.append(event)
        card = A.InteractiveApprover(emit, timeout=timeout)
        waiting = asyncio.create_task(card.confirm({"id": "a1", "tool": "send_email", "args": {"body": PRIVATE}}))
        await asyncio.sleep(0)
        if then:
            then(card)
        return card, await waiting
    return asyncio.run(scenario())


def test_a_timeout_says_nobody_answered(log, tmp_path):
    events = []
    card, verdict = _confirm(events, timeout=0.05)
    assert verdict is False
    [row] = log()
    assert (row["answer"], row["surface"]) == ("timeout", "none") and TIMES <= set(row)
    assert PRIVATE not in json.dumps(row)
    assert A.answer_fields(card, "a1")["answer"] == "timeout"
    trace = diagnostics.Trace("agent", root=tmp_path)
    for event in events:
        trace.observe(event)
    last = trace.events[-1]
    assert (last["stage"], last["surface"]) == ("confirm_timeout", "none") and last["waited_ms"] >= 40


@pytest.mark.parametrize("answered", [False, True])
def test_a_turn_that_ends_with_its_card_open_is_logged_once(log, answered):
    async def run():
        async def emit(_event):
            pass
        card = A.InteractiveApprover(emit)
        task = asyncio.create_task(card.confirm({"id": "a1", "tool": "send_message", "args": {}}))
        await asyncio.sleep(0)
        if answered:
            card.resolve("a1", True, "once", "notch")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    [row] = log()
    assert (row["answer"], row["surface"]) == (("approved", "notch") if answered else ("cancelled", "none"))


def test_a_late_answer_adds_no_second_line(log):
    card, _ = _confirm(timeout=0.05)
    assert card.resolve("a1", True, "once", "notch") is False
    assert [row["answer"] for row in log()] == ["timeout"]


def test_an_answer_that_contradicts_itself_is_written_as_the_denial_it_was(log):
    _, verdict = _confirm(then=lambda card: card.resolve("a1", True, "never", "chat"))
    assert verdict is False
    assert [(r["answer"], r["scope"]) for r in log()] == [("denied", "once")]


def test_a_review_run_says_no_surface_answered(log):
    from service.safety.policy import review_scope
    with review_scope():
        _, verdict = _confirm()
    assert verdict is False
    [row] = log()
    assert (row["answer"], row["surface"]) == ("review_run", "none") and "raised" not in row


def test_the_waited_seconds_are_the_cards_own(log, monkeypatch):
    clock = iter([100.0, 111.04])
    monkeypatch.setattr(A.time, "monotonic", lambda: next(clock))
    card = A.InteractiveApprover(None)
    card._raised["a1"] = ("2026-01-01T00:00:00", A.time.monotonic())
    assert card._record({"id": "a1", "tool": "send_email"}, "approved", "notch")["waited_s"] == 11.0


def test_a_headless_approver_has_no_surface():
    assert A.answer_fields(A.AutoApprover(True), "a1") == {"surface": "none"}


class StepClient:
    """One model step that makes these calls, then a final answer."""

    def __init__(self, calls):
        self.steps = [{"role": "assistant", "content": "", "tool_calls": [
            {"id": id, "function": {"name": name, "arguments": json.dumps(args)}} for id, name, args in calls]}]

    async def ensure_only(self, *args, **kwargs):
        pass

    async def stream_events(self, model, messages, **kwargs):
        yield {"kind": "final", "message": self.steps.pop(0) if self.steps else
               {"role": "assistant", "content": "Done.", "tool_calls": None}}


def _loop_run(monkeypatch, calls, approved, *, direct=False):
    from dataclasses import replace

    from service.agent import loop
    from service.safety import policy
    from service.tools.registry import REGISTRY
    monkeypatch.setattr(policy, "_FULL_ACCESS", False)
    for _, name, _args in calls:
        monkeypatch.setitem(REGISTRY, name, replace(REGISTRY[name], func=lambda **_kw: "Fixture done."))
    cards = []

    async def scenario():
        async def emit(event):
            if event["type"] == "confirm":
                cards.append(event["id"])
                asyncio.get_running_loop().call_soon(
                    lambda: card.resolve(event["id"], approved, "once", "notch"))
        card = A.InteractiveApprover(emit, timeout=5)
        await loop.run_agent(
            StepClient([] if direct else calls), "fixture-model",
            [{"role": "user", "content": "Make the calendar changes."}], emit, card,
            tools=[name for _, name, _ in calls], max_steps=2, include_memory_context=False, debug=False,
            direct_calls=[(name, args) for _, name, args in calls] if direct else None)
    asyncio.run(scenario())
    return cards


@pytest.mark.parametrize("approved,event", [(True, "confirm_allow"), (False, "confirm_deny")])
@pytest.mark.parametrize("direct", [True, False])
def test_the_loops_own_audit_lines_carry_the_answer(log, monkeypatch, approved, event, direct):
    cards = _loop_run(monkeypatch, [("c1", "cancel_event", {"title": "Fixture old"})], approved, direct=direct)
    [row] = log(event)
    assert len(cards) == 1 and len(log()) == 1
    assert (row["surface"], row["answer"]) == ("notch", "approved" if approved else "denied")
    assert TIMES <= set(row) and row["tool"] == "cancel_event"


def test_each_call_of_one_batched_card_carries_that_cards_answer(log, monkeypatch):
    cards = _loop_run(monkeypatch, [("c1", "cancel_event", {"title": "Fixture old"}),
                                    ("c2", "cancel_event", {"title": "Fixture older"})], True)
    assert len(cards) == 1 and [row["tool"] for row in log()] == ["calendar_changes"]
    rows = log("confirm_allow")
    assert len(rows) == 2 and {row["surface"] for row in rows} == {"notch"}


def test_readers_of_the_log_and_the_journal_keep_the_new_fields(upstream, log, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "linux"))
    from harbor_shell.logic import problem_report
    upstream.answer(APP, surface="notch")
    newest = asyncio.run(main.get_audit())["entries"][0]
    assert newest["surface"] == "notch"
    kept = problem_report.journal(upstream.trace.id, tmp_path / "diagnostics")
    [row] = [e for e in kept["events"] if e["stage"] == "approved"]
    assert row["surface"] == "notch" and "waited_ms" in row


# ---------------------------------------------------------------- the iCloud phone relay

@pytest.fixture
def no_grants(monkeypatch):
    from service.safety import grants
    recorded = []
    monkeypatch.setattr(grants, "grant", lambda *a, **k: recorded.append((a, k)))
    return recorded


@pytest.mark.parametrize("marker", [{"origin": "phone"}, {"surface": "phone_relay"},
                                    {"origin": "phone", "surface": "notch"}])
def test_the_relay_cannot_say_always(upstream, log, no_grants, marker):
    reply, verdict = upstream.answer(APP, scope="always", **marker)
    assert reply.status_code == 403 and "once" in reply.json()["detail"]
    assert verdict is None and no_grants == []
    assert [row["answer"] for row in log()] == ["cancelled"]      # nothing answered the card


def test_the_relay_may_answer_once_or_never(upstream, log, no_grants):
    reply, verdict = upstream.answer(APP, approved=False, scope="never", origin="phone")
    assert reply.json() == {"ok": True, "scope": "never"} and verdict is False
    assert [(row["surface"], row["scope"]) for row in log()] == [("phone_relay", "never")]


def test_the_gateway_key_stays_the_phone_with_a_relay_marker(upstream, log):
    key = gateway_link.ensure_secret()
    reply, verdict = upstream.answer({GATEWAY_KEY_HEADER: key}, surface="phone_relay")
    assert reply.status_code == 200 and verdict is True
    assert [row["surface"] for row in log()] == ["phone"]


def test_the_mac_is_not_refused_always(upstream, log):
    # The card's own rules still apply (a message is never grantable, so it is written
    # as once); what matters here is that only the phone's answers are refused.
    reply, verdict = upstream.answer(APP, scope="always", surface="notch")
    assert reply.status_code == 200 and reply.json()["ok"] is True and verdict is True
    assert [row["surface"] for row in log()] == ["notch"]


# ---------------------------------------------------------------- the phone's one-tap list

DECIDE = "/agent/approvals/r1/decide"


def test_the_pending_list_shows_the_card_without_its_arguments(upstream, log):
    upstream.answer(APP)
    listing = upstream.pending.json()["approvals"]
    assert [(c["request_id"], c["session_id"], c["action_id"], c["tool"]) for c in listing] == [
        ("r1", "s1", "call_0", "send_message")]
    assert set(listing[0]) == {"request_id", "session_id", "action_id", "tool", "reason", "preview", "raised"}
    assert "args" not in json.dumps(listing)


@pytest.mark.parametrize("headers,label", [(APP, "phone_relay"), ("gateway", "phone")])
def test_a_one_tap_answer_is_the_phones_and_applies_once(upstream, log, headers, label):
    if headers == "gateway":
        headers = {GATEWAY_KEY_HEADER: gateway_link.ensure_secret()}
    reply, verdict = upstream.answer(headers, path=DECIDE, surface="notch")
    assert reply.json() == {"ok": True, "scope": "once"} and verdict is True
    assert [(row["surface"], row["scope"]) for row in log()] == [(label, "once")]


@pytest.mark.parametrize("headers", [APP, "gateway"])
def test_a_one_tap_answer_cannot_say_always(upstream, log, no_grants, headers):
    if headers == "gateway":
        headers = {GATEWAY_KEY_HEADER: gateway_link.ensure_secret()}
    reply, verdict = upstream.answer(headers, path=DECIDE, scope="always")
    assert reply.status_code == 403 and verdict is None and no_grants == []
    assert [row["answer"] for row in log()] == ["cancelled"]


def test_a_one_tap_answer_for_another_request_answers_nothing(upstream, log):
    async def scenario():
        import httpx
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream.app),
                                     base_url="http://127.0.0.1:8765") as client:
            return await client.post("/agent/approvals/r2/decide", headers=APP,
                                     json={"action_id": "call_0", "approved": True})
    reply = asyncio.run(scenario())
    assert reply.json() == {"ok": False, "error": "no pending action for that id"}
    assert log() == []


@pytest.mark.parametrize("body", [{"action_id": "", "approved": True}, {"action_id": "a", "approved": "yes"},
                                  {"action_id": "a", "approved": True, "scope": 3}, {"approved": True}])
def test_a_malformed_one_tap_answer_is_422(upstream, log, body):
    async def scenario():
        import httpx
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream.app),
                                     base_url="http://127.0.0.1:8765") as client:
            return await client.post(DECIDE, headers=APP, json=body)
    assert asyncio.run(scenario()).status_code == 422


def test_the_gateway_key_cannot_say_always_on_a_backend_that_requires_no_key(upstream, log, monkeypatch):
    # With no app key required, AppKeyGuard does not read the body (local_http._gateway_approval);
    # the route itself still refuses the phone's "always".
    from service.safety import grants
    recorded = []
    monkeypatch.setattr(grants, "grant", lambda *a, **k: recorded.append(a))
    monkeypatch.setattr(credential_pipe, "_app_launch", False)
    monkeypatch.setattr(credential_pipe, "_app_key", None)
    assert credential_pipe.app_key_state()[0] is False
    key = gateway_link.ensure_secret()
    reply, verdict = upstream.answer({GATEWAY_KEY_HEADER: key}, scope="always")
    assert reply.status_code == 403 and "once" in reply.json()["detail"]
    assert verdict is None and recorded == []
    assert [row["answer"] for row in log()] == ["cancelled"]
