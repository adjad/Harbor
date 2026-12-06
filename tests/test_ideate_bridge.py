"""Ideate's service (service/ideate): ideas on disk, the conversation sent to the model, one
turn at a time, the streamed draft, Stop, errors, and the routes.

No real model: the runner gets a stand-in `stream` that yields typed events the way
OMLXClient.stream_events does. Ideas live under pytest's tmp_path.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service.ideate import api, config, runner, store


# ------------------------------------------------------------------------- stand-ins ----

class FakeModel:
    """A stand-in model: yields `words` one by one, waiting on `gate` before each when set."""

    def __init__(self, words=("Idea ", "one.\n", "Idea ", "two."), *, fail: Exception | None = None,
                 hang: bool = False, reasoning: int = 0):
        self.words = list(words)
        self.fail = fail
        self.hang = hang
        self.reasoning = reasoning
        self.calls: list[dict] = []
        self.gate: asyncio.Event | None = None

    async def stream(self, messages, *, max_tokens, thinking):
        self.calls.append({"messages": messages, "max_tokens": max_tokens, "thinking": thinking})
        for _ in range(self.reasoning):
            yield {"kind": "reasoning", "text": "hmm"}
        if self.fail is not None:
            raise self.fail
        if self.hang:
            await asyncio.sleep(3600)
        for word in self.words:
            if self.gate is not None:
                await self.gate.wait()
                self.gate.clear()
            yield {"kind": "content", "text": word}
        yield {"kind": "final", "message": {"content": "".join(self.words)}}

    async def info(self):
        return {"available": True, "reason": "", "model": "gemma-4-E4B-it-oQ4e-mtp", "on_device": True}


def make(tmp_path, model: FakeModel | None = None) -> tuple[runner.Manager, FakeModel]:
    model = model or FakeModel()
    manager = runner.Manager(store.Store(tmp_path / "ideas"), stream=model.stream, model_info=model.info)
    return manager, model


async def settle(manager: runner.Manager) -> None:
    run = manager.active
    if run is not None and run.task is not None:
        await asyncio.wait({run.task}, timeout=5)
    for _ in range(50):
        if manager.active is None:
            return
        await asyncio.sleep(0.01)


def kinds(manager, idea_id):
    return [e["kind"] for e in manager.view(idea_id)["events"]]


# --------------------------------------------------------------------------- store ----

def test_names_are_short_and_skip_the_ask_words(tmp_path):
    assert store.display_name("Brainstorm some ideas for a rainy-day picnic game") == "Rainy-day picnic game"
    assert store.display_name("!!!") == "Untitled idea"
    assert len(store.display_name("x" * 200)) <= 28


def test_create_list_and_events(tmp_path):
    s = store.Store(tmp_path / "ideas")
    idea = s.create("Names for a bakery", "write")
    assert store.valid_id(idea.id) and idea.meta_path.is_file()
    s.append(idea, "user", text="Names for a bakery", mode="write")
    s.append(idea, "text", text="1. **Crumb**")
    rows = s.list()
    assert rows[0]["id"] == idea.id and rows[0]["kind"] == "write" and rows[0]["status"] == "idle"
    events = s.events(idea)
    assert [e["kind"] for e in events] == ["user", "text"] and events[0]["mode"] == "write"
    assert [e["seq"] for e in s.events(idea, after=1)] == [2]
    with pytest.raises(ValueError):
        s.append(idea, "tool", text="ls")


def test_an_unknown_kind_becomes_brainstorm_and_ids_are_checked(tmp_path):
    s = store.Store(tmp_path / "ideas")
    assert s.meta(s.create("x", "debug"))["kind"] == "brainstorm"
    for bad in ("../etc", "ABCDEFGH", "short", ""):
        with pytest.raises(store.IdeaNotFound):
            s.idea(bad)


def test_an_idea_left_answering_by_a_stopped_service_is_failed_once(tmp_path):
    s = store.Store(tmp_path / "ideas")
    idea = s.create("x", "brainstorm")
    s.update(idea, status="running")
    s.recover(idea, running=False)
    s.recover(idea, running=False)
    assert s.meta(idea)["status"] == "failed"
    assert [e["kind"] for e in s.events(idea)] == ["error"]


def test_old_coding_projects_are_not_listed(tmp_path, monkeypatch):
    from service import paths
    monkeypatch.setattr(paths, "MOE_DIR", str(tmp_path))
    old = tmp_path / "ideate" / "projects" / "abcd1234" / ".ideate"
    old.mkdir(parents=True)
    (old / "meta.json").write_text(json.dumps({"id": "abcd1234", "name": "Old", "kind": "ui"}))
    assert store.Store().list() == []
    assert store.ideas_root() == tmp_path / "ideate" / "ideas"


# ------------------------------------------------------------------ the conversation ----

def test_the_model_sees_ideates_prompt_and_the_mode():
    events = [{"kind": "user", "text": "A cafe for night owls"}]
    for kind in store.KINDS:
        messages = runner.messages_for(events, kind)
        assert messages[0]["role"] == "system"
        assert messages[0]["content"].startswith(config.SYSTEM_PROMPT)
        assert config.KIND_PROMPTS[kind] in messages[0]["content"]
        assert messages[1:] == [{"role": "user", "content": "A cafe for night owls"}]
    assert "table" in config.SYSTEM_PROMPT.lower()          # never a table (Ask's style)


def test_roles_alternate_after_a_failed_turn():
    events = [{"kind": "user", "text": "one"}, {"kind": "error", "text": "x"},
              {"kind": "user", "text": "two"}, {"kind": "text", "text": "reply"},
              {"kind": "done"}, {"kind": "user", "text": "three"}]
    messages = runner.messages_for(events, "brainstorm")[1:]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[0]["content"] == "one\n\ntwo"


def test_a_long_conversation_keeps_the_newest_turns_and_the_first_prompt():
    events = [{"kind": "user", "text": "THE FIRST IDEA"}]
    for n in range(40):
        events += [{"kind": "text", "text": f"reply {n} " + "x" * 600}, {"kind": "user", "text": f"more {n}"}]
    messages = runner.messages_for(events, "refine", limit=3000)[1:]
    assert sum(len(m["content"]) for m in messages) < 3000 + 1400
    assert messages[-1] == {"role": "user", "content": "more 39"}
    assert "THE FIRST IDEA" in messages[0]["content"] and messages[0]["role"] == "user"
    assert all(a["role"] != b["role"] for a, b in zip(messages, messages[1:]))


# ------------------------------------------------------------------------- turns ----

def test_a_turn_streams_a_draft_then_writes_the_whole_reply(tmp_path):
    async def go():
        manager, model = make(tmp_path)
        model.gate = asyncio.Event()
        idea = await manager.start_new("A board game about tides", "brainstorm")
        assert manager.view(idea.id)["status"] == "running"
        model.gate.set()
        for _ in range(100):
            if manager.view(idea.id)["draft"]:
                break
            await asyncio.sleep(0.01)
        assert manager.view(idea.id)["draft"] == "Idea "
        with pytest.raises(runner.Busy):
            await manager.start_new("another", "brainstorm")
        for _ in range(3):
            model.gate.set()
            await asyncio.sleep(0.02)
        await settle(manager)
        view = manager.view(idea.id)
        assert view["status"] == "done" and view["draft"] == ""
        assert [e["kind"] for e in view["events"]] == ["user", "text", "done"]
        assert view["events"][1]["text"] == "Idea one.\nIdea two."
        call = model.calls[0]
        assert call["max_tokens"] == config.MAX_OUTPUT_TOKENS and call["thinking"] is False
        assert config.KIND_PROMPTS["brainstorm"] in call["messages"][0]["content"]
    asyncio.run(go())


def test_a_follow_up_carries_the_conversation_and_can_switch_mode(tmp_path):
    async def go():
        manager, model = make(tmp_path)
        idea = await manager.start_new("A podcast about maps", "brainstorm")
        await settle(manager)
        await manager.message(idea.id, "Take the second one further", "refine")
        await settle(manager)
        assert manager.store.meta(idea)["kind"] == "refine"
        sent = model.calls[1]["messages"]
        assert config.KIND_PROMPTS["refine"] in sent[0]["content"]
        assert [m["role"] for m in sent[1:]] == ["user", "assistant", "user"]
        assert kinds(manager, idea.id) == ["user", "text", "done", "user", "text", "done"]
        assert manager.view(idea.id)["events"][3]["mode"] == "refine"
    asyncio.run(go())


def test_stop_keeps_what_was_written(tmp_path):
    async def go():
        manager, model = make(tmp_path)
        model.gate = asyncio.Event()
        idea = await manager.start_new("A logo for a kite shop", "sketch")
        model.gate.set()
        for _ in range(100):
            if manager.view(idea.id)["draft"]:
                break
            await asyncio.sleep(0.01)
        await manager.cancel(idea.id)
        await settle(manager)
        view = manager.view(idea.id)
        assert view["status"] == "cancelled"
        assert [e["kind"] for e in view["events"]] == ["user", "text", "stopped"]
        assert view["events"][1]["text"] == "Idea"
        assert manager.busy_with() is None
    asyncio.run(go())


def test_a_model_error_ends_the_turn_with_one_plain_line(tmp_path):
    async def go():
        manager, _ = make(tmp_path, FakeModel(fail=ConnectionError("connect refused 127.0.0.1:8000")))
        idea = await manager.start_new("x", "write")
        await settle(manager)
        view = manager.view(idea.id)
        assert view["status"] == "failed"
        assert view["events"][-1] == {**view["events"][-1], "kind": "error",
                                      "text": "Harbor's model isn't answering. Try again in a moment."}
        assert "127.0.0.1" not in json.dumps(view)
    asyncio.run(go())


def _ideate_error_line(tmp_path, error: Exception) -> str:
    async def go():
        manager, _ = make(tmp_path, FakeModel(fail=error))
        idea = await manager.start_new("x", "write")
        await settle(manager)
        view = manager.view(idea.id)
        assert view["status"] == "failed"
        assert view["events"][-1]["kind"] == "error"
        return view["events"][-1]["text"]
    return asyncio.run(go())


def test_a_model_that_cannot_load_says_why_not_that_the_chat_got_too_long(tmp_path):
    from service.inference.inference_errors import (EngineGuardUnavailableError, ModelMemoryLimitError,
                                                    ModelNotDownloadedError)
    for error in (ModelMemoryLimitError(), ModelMemoryLimitError("Other apps are using the memory now."),
                  EngineGuardUnavailableError(), ModelNotDownloadedError(40.0), ModelNotDownloadedError()):
        assert _ideate_error_line(tmp_path / type(error).__name__ / str(id(error)), error) == str(error)


def test_a_request_the_engine_found_too_big_still_says_the_chat_got_too_long(tmp_path):
    from service.inference.inference_errors import ModelMemoryLimitError
    from service.inference.omlx_client import REQUEST_MEMORY_MESSAGE
    line = _ideate_error_line(tmp_path, ModelMemoryLimitError(REQUEST_MEMORY_MESSAGE))
    assert line == "This conversation got too long for Harbor's model. Start a new idea from the last reply."


def test_an_empty_reply_and_a_silent_model_both_fail(tmp_path, monkeypatch):
    async def go():
        manager, _ = make(tmp_path, FakeModel(words=(), reasoning=2))
        idea = await manager.start_new("x", "brainstorm")
        await settle(manager)
        assert manager.view(idea.id)["status"] == "failed"

        monkeypatch.setattr(config, "STALL_S", 0.05)
        monkeypatch.setattr(config, "FIRST_TOKEN_S", 0.05)
        monkeypatch.setattr(runner, "first_token_limit", lambda messages: 0.05)
        manager, _ = make(tmp_path, FakeModel(hang=True))
        idea = await manager.start_new("y", "brainstorm")
        await settle(manager)
        view = manager.view(idea.id)
        assert view["status"] == "failed" and view["events"][-1]["text"] == config.STALL_ERROR
    asyncio.run(go())


def test_thinking_shows_until_the_first_words(tmp_path):
    async def go():
        model = FakeModel(reasoning=1)
        model.gate = asyncio.Event()
        manager, _ = make(tmp_path, model)
        idea = await manager.start_new("x", "brainstorm")
        for _ in range(100):
            if manager.view(idea.id)["thinking"]:
                break
            await asyncio.sleep(0.01)
        assert manager.view(idea.id)["thinking"] is True
        manager.active.task.cancel()
        await settle(manager)
    asyncio.run(go())


# ------------------------------------------------------------------------- routes ----

@pytest.fixture
def routes(tmp_path, monkeypatch):
    model = FakeModel()
    manager = runner.Manager(store.Store(tmp_path / "ideas"), stream=model.stream, model_info=model.info)
    monkeypatch.setattr(runner, "_manager", manager)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield client, manager, model


def wait_done(client, idea_id):
    for _ in range(200):
        body = client.get(f"/ideate/ideas/{idea_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.01)
    raise AssertionError("still running")


def test_routes_start_poll_follow_up_and_list(routes):
    client, _, _ = routes
    status = client.get("/ideate/status").json()
    assert status["available"] and status["model"] == "gemma-4-E4B-it-oQ4e-mtp"
    assert status["kinds"] == ["brainstorm", "refine", "sketch", "write"]
    started = client.post("/ideate/ideas", json={"prompt": "Ideas for a garden party", "kind": "brainstorm"})
    assert started.status_code == 200, started.text
    idea_id = started.json()["id"]
    body = wait_done(client, idea_id)
    assert [e["kind"] for e in body["events"]] == ["user", "text", "done"]
    more = client.post(f"/ideate/ideas/{idea_id}/message", json={"text": "Sketch the best one", "kind": "sketch"})
    assert more.status_code == 200, more.text
    body = wait_done(client, idea_id)
    assert body["kind"] == "sketch"
    assert client.get(f"/ideate/ideas/{idea_id}", params={"after": 3}).json()["events"][0]["seq"] == 4
    assert client.get("/ideate/ideas").json()["ideas"][0]["id"] == idea_id


def test_routes_refuse_web_pages_unknown_kinds_and_missing_ideas(routes):
    client, _, _ = routes
    assert client.post("/ideate/ideas", json={"prompt": "x"}, headers={"Origin": "https://example.com"}).status_code == 403
    assert client.post("/ideate/ideas", content=b'{"prompt":"x"}',
                       headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.post("/ideate/ideas", json={"prompt": "x", "kind": "debug"}).status_code == 400
    assert client.post("/ideate/ideas", json={"prompt": "x", "tools": ["bash"]}).status_code == 422
    assert client.get("/ideate/ideas/zzzzzzzz").status_code == 404
    assert client.post("/ideate/ideas/zzzzzzzz/message", json={"text": "x"}).status_code == 404


def test_routes_say_why_when_the_model_is_not_set(routes):
    client, manager, _ = routes

    async def missing():
        return {"available": False, "reason": "Ideate needs Harbor's General model, and none is set.",
                "model": "", "on_device": True}
    manager.model_info = missing
    assert client.get("/ideate/status").json()["available"] is False
    refused = client.post("/ideate/ideas", json={"prompt": "x"})
    assert refused.status_code == 409 and "General model" in refused.json()["detail"]


def test_the_coding_routes_are_gone(routes):
    client, _, _ = routes
    assert client.post("/ideate/model/link", json={}).status_code in (404, 405)
    assert client.get("/ideate/projects").status_code == 404


def test_main_hands_ideate_harbors_general_model():
    import service.main as main
    assert runner.manager().stream is main._ideate_stream
    assert runner.manager().model_info is main._ideate_model_info
    assert main._IDEATE_ROLE == "general"


# ------------------------------------------------------------- review fixes (8da7ab9) ----

def test_two_overlapping_starts_never_both_reach_the_model(tmp_path):
    async def go():
        manager, model = make(tmp_path)
        model.gate = asyncio.Event()
        results = await asyncio.gather(manager.start_new("one", "brainstorm"),
                                       manager.start_new("two", "brainstorm"), return_exceptions=True)
        assert sum(isinstance(r, runner.Busy) for r in results) == 1
        idea = next(r for r in results if not isinstance(r, Exception))
        assert manager.busy_with() == idea.id
        for _ in range(5):
            model.gate.set()
            await asyncio.sleep(0.02)
        await settle(manager)
        assert len(model.calls) == 1 and manager.busy_with() is None
        assert manager.view(idea.id)["status"] == "done"
    asyncio.run(go())


def test_a_follow_up_and_a_start_overlapping_are_one_turn(tmp_path):
    async def go():
        manager, model = make(tmp_path)
        idea = await manager.start_new("first", "brainstorm")
        await settle(manager)
        results = await asyncio.gather(manager.message(idea.id, "more"), manager.start_new("other", "write"),
                                       return_exceptions=True)
        assert sum(isinstance(r, runner.Busy) for r in results) == 1
        await settle(manager)
        assert len(model.calls) == 2
    asyncio.run(go())


def test_a_claim_is_released_when_setting_up_fails(tmp_path, monkeypatch):
    async def go():
        manager, _ = make(tmp_path)
        monkeypatch.setattr(manager.store, "create", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
        with pytest.raises(OSError):
            await manager.start_new("x", "brainstorm")
        assert manager.busy_with() is None
    asyncio.run(go())


def test_a_poll_while_a_turn_is_being_set_up_is_not_a_stopped_service(tmp_path):
    s = store.Store(tmp_path / "ideas")
    manager = runner.Manager(s)
    idea = s.create("x", "brainstorm")
    s.update(idea, status="running")
    manager._claim = idea.id                       # the window between record() and self.active
    view = manager.view(idea.id)
    assert view["status"] == "running" and view["events"] == []
    manager._claim = None


def test_the_first_token_may_take_longer_than_the_gap_between_tokens(tmp_path, monkeypatch):
    class SlowStart(FakeModel):
        async def stream(self, messages, *, max_tokens, thinking):
            self.calls.append(messages)
            await asyncio.sleep(0.25)              # longer than STALL_S, shorter than FIRST_TOKEN_S
            yield {"kind": "content", "text": "ready"}

    async def go():
        monkeypatch.setattr(config, "STALL_S", 0.1)
        monkeypatch.setattr(config, "FIRST_TOKEN_S", 2.0)
        manager, _ = make(tmp_path, SlowStart())
        idea = await manager.start_new("x", "brainstorm")
        await settle(manager)
        assert manager.view(idea.id)["status"] == "done"
    asyncio.run(go())


def test_blank_words_are_refused(routes):
    client, _, model = routes
    assert client.post("/ideate/ideas", json={"prompt": "   \n "}).status_code == 422
    started = client.post("/ideate/ideas", json={"prompt": "garden party"}).json()
    wait_done(client, started["id"])
    assert client.post(f"/ideate/ideas/{started['id']}/message", json={"text": "\t"}).status_code == 422
    assert len(model.calls) == 1


def test_the_first_token_wait_scales_with_the_chip_and_never_shrinks(monkeypatch):
    """Ideate follows the rule Harbor's other model calls use (throughput.local_timeout): on the
    fast Mac the budgets were tuned on, FIRST_TOKEN_S as is; on a slow chip reading a long
    conversation, longer; if the estimate fails, FIRST_TOKEN_S."""
    from service.inference import throughput
    long_chat = [{"role": "system", "content": "s"}, {"role": "user", "content": "x" * 200_000}]
    monkeypatch.setenv("HARBOR_PERF_CLASS", "m5_pro")
    assert runner.first_token_limit(long_chat[:1]) == config.FIRST_TOKEN_S
    monkeypatch.setattr(config, "FIRST_TOKEN_S", 10.0)
    fast = runner.first_token_limit(long_chat)
    monkeypatch.setenv("HARBOR_PERF_CLASS", "m1")
    slow = runner.first_token_limit(long_chat)
    assert 10.0 <= fast < slow
    def broken(*_a, **_k):
        raise RuntimeError("no estimate")
    monkeypatch.setattr(throughput, "local_timeout", broken)
    assert runner.first_token_limit(long_chat) == 10.0


# ------------------------------------------------------------- the prompt limit ----

def _swift(name: str) -> str:
    from pathlib import Path
    return (Path(__file__).resolve().parents[1] / "app" / "Sources" / "HarborApp" / name).read_text()


def _swift_body(text: str, signature: str) -> str:
    start = text.index(signature)
    open_at = text.index("{", start)
    depth = 0
    for i in range(open_at, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[open_at:i + 1]
    raise AssertionError(f"unbalanced body after {signature!r}")


def test_a_prompt_over_the_limit_is_kept_and_answered_in_ask(routes):
    """The service refuses a prompt or follow-up over PROMPT_CHARS with a 422 the app read as
    "Try again", which could never work: Ask handed the same text back to Ideate on every
    Return, and the tab cleared what was pasted. The app now checks the limit first."""
    client, _, model = routes
    assert config.PROMPT_CHARS == 8000
    over = "x" * (config.PROMPT_CHARS + 1)
    assert client.post("/ideate/ideas", json={"prompt": over}).status_code == 422
    started = client.post("/ideate/ideas", json={"prompt": "y" * config.PROMPT_CHARS})
    assert started.status_code == 200, started.text
    wait_done(client, started.json()["id"])
    assert client.post(f"/ideate/ideas/{started.json()['id']}/message", json={"text": over}).status_code == 422
    assert len(model.calls) == 1

    routing = _swift("IdeateRouting.swift")
    assert f"static let promptLimit = {config.PROMPT_CHARS}" in routing
    assert "text.unicodeScalars.count <= promptLimit" in _swift_body(routing, "static func fits(_ text: String) -> Bool")
    # The model refuses over-long text before sending, and says whether it sent.
    ideate = _swift("IdeateModel.swift")
    start = _swift_body(ideate, "func start(prompt: String, kind: IdeateKind, onRefused: ((String) -> Void)? = nil) -> Bool")
    assert start.index("IdeateRoute.fits(text)") < start.index('call("POST", "ideas"')
    send = _swift_body(ideate, "func send(_ text: String, kind sendKind: IdeateKind? = nil) -> Bool")
    assert send.index("IdeateRoute.fits(text)") < send.index('call("POST", "ideas/\\(id)/message"')
    # The tab keeps what was typed unless it went.
    view = _swift("NotchIdeateView.swift")
    assert "if ideate.start(prompt: text, kind: kind) { prompt = \"\" }" in _swift_body(view, "private func begin()")
    assert "if ideate.send(text) { followUp = \"\" }" in view
    # Ask answers an over-long creative prompt itself instead of handing it over.
    overlay = _swift("OverlayModel.swift")
    submit = _swift_body(overlay, "    func submit() {")
    handoff = submit[submit.index("let routing = IdeateRoute.classify(prompt, ideateEnabled: ideateOn"):]
    assert handoff.index("IdeateRoute.fits(IdeateRoute.promptBody(prompt))") \
        < handoff.index("IdeateModel.shared.start(prompt: IdeateRoute.promptBody(prompt), kind: kind,")


def test_ask_routes_with_its_conversation_in_mind():
    """A follow-up such as "brainstorm replies to that" pointed at Ask's last answer, but the
    router saw only the prompt and sent it to Ideate, which can't see Ask's conversation.
    Ask now tells the router whether a conversation is under way."""
    routing = _swift("IdeateRouting.swift")
    assert "static func classify(_ text: String, ideateEnabled: Bool = true, askHasContext: Bool = false) -> Decision {" in routing
    classify = _swift_body(routing, "static func classify(_ text: String, ideateEnabled: Bool = true, askHasContext: Bool = false) -> Decision {")
    # After the overrides ("/ideate x" still forces it) and before routing.
    assert classify.index("switch override(trimmed)") < classify.index("if askHasContext && pointsBack(core) { return .ask }") \
        < classify.index('return .ideate(reason: "A \\(kind.title.lowercased()) request"')
    overlay = _swift("OverlayModel.swift")
    assert "IdeateRoute.classify(prompt, ideateEnabled: ideateOn, askHasContext: !turns.isEmpty)" in overlay
    from pathlib import Path
    checks = (Path(__file__).resolve().parent / "IdeateRoutingChecks.swift").read_text()
    assert 'IdeateRoute.classify(text, askHasContext: true) == .ask, "in a conversation, stays in Ask' in checks


# ------------------------------------------------- the starting mode and Recent ----

def test_only_settings_write_the_ideate_starting_mode():
    """"Ideate starts in" is the saved mode. The tab's working mode is in memory only, so
    opening a Recent idea, a follow-up chip or an Ask hand-off never rewrites that setting;
    a new idea starts from the saved mode again."""
    ideate = _swift("IdeateModel.swift")
    assert "UserDefaults.standard.set(" not in ideate
    assert "persistsKind" not in ideate
    new_idea = _swift_body(ideate, "func newIdea()")
    assert "kind = QuaysidePersonaStore.ideateKind()" in new_idea
    # Starting from the saved mode when the model is built.
    init = _swift_body(ideate, "    init() {\n        networking = true")
    assert "kind = QuaysidePersonaStore.ideateKind()" in init


def test_a_new_idea_reloads_the_recent_list():
    """Recent is loaded by refresh(); going back to the empty tab reloads it so the idea
    just finished is listed, and a first idea leaves a Recent section."""
    new_idea = _swift_body(_swift("IdeateModel.swift"), "func newIdea()")
    assert new_idea.index("reset(to: nil)") < new_idea.index("await refresh()")


# ------------------------------------------------- Ideate routing: the action rule ----

# (core text, did the OLD rule see an action, should the rule now). The old column is what the
# rule said before it was narrowed, so every row where the two differ is a creative prompt that
# was sent to Ask by mistake; every other row keeps the result it had.
ACTION_RULE_CASES = [
    ('brainstorm ways to cut costs and save money', True, False),
    ('brainstorm ideas for a play, set in victorian london', True, False),
    ('brainstorm ideas for a cafe and book shop', True, False),
    ('brainstorm ideas for a picnic and order of games', True, False),
    ('brainstorm ways to save time', False, False),
    ('brainstorm ideas, and save time on mornings', True, True),
    ('brainstorm ways to save energy and save money.', True, False),
    ('brainstorm a novel set in a lighthouse', False, False),
    ('brainstorm a story; set in 1920s paris', True, False),
    ('brainstorm a film, set during a storm', True, False),
    ('brainstorm names for a book club', False, False),
    ('brainstorm names for a shop that sells coffee and book covers', True, False),
    ('brainstorm names for a book fair and book stall', True, False),
    ('brainstorm gift ideas and save it', True, True),
    ('brainstorm gift ideas and save them for later', True, True),
    ('brainstorm gift ideas and save the best one', True, True),
    ('brainstorm gift ideas and save money for a trip to the shop', True, True),
    ('brainstorm gift ideas and save to my list', True, True),
    ('brainstorm gift ideas and book a table', True, True),
    ('brainstorm gift ideas and book dinner for friday', True, True),
    ('brainstorm gift ideas and book the venue', True, True),
    ('brainstorm party themes, then book club tickets', True, True),
    ('brainstorm a picnic menu and order the food', True, True),
    ('brainstorm a picnic menu and order of the day', True, False),
    ('brainstorm a picnic menu and order it', True, True),
    ('brainstorm a picnic menu and order pizza', True, True),
    ('brainstorm a toast and set a timer', True, True),
    ('brainstorm a toast, set the table', True, True),
    ('brainstorm a toast, set it up', True, True),
    ('brainstorm a toast and set up a reminder', True, True),
    ('brainstorm a toast and set in motion a plan', True, False),
    ('brainstorm a toast, set on silent', True, True),
    ('brainstorm a toast and set at five', True, True),
    ('brainstorm captions then post them', True, True),
    ('brainstorm captions and post in the group', True, True),
    ('brainstorm captions, put on the kettle', True, True),
    ('brainstorm captions and add in the dates', True, True),
    ('brainstorm captions and share the best', True, True),
    ('brainstorm captions and buy bread', True, True),
    ('brainstorm captions and send it', True, True),
    ('brainstorm captions and remind me friday', True, True),
    ('brainstorm captions. send them to sam', True, True),
    ('brainstorm captions and schedule them', True, True),
    ('brainstorm captions and email sam', True, True),
    ('brainstorm captions and text mom', True, True),
    ('brainstorm captions and message sam', True, True),
    ('brainstorm captions and create a list', True, True),
    ('brainstorm captions and forward it', True, True),
    ('brainstorm ideas for a bookshop and book club', True, False),
    ('brainstorm ways to save money?', False, False),
    ('brainstorm ways to save money on groceries', False, False),
    ('brainstorm ways to remind me to drink water', False, False),
    ('brainstorm things that save time', False, False),
    ('brainstorm names for the savemoney app', False, False),
    ('brainstorm names for the dog and book shop sign', True, True),
    ('brainstorm a story, set in-between worlds', True, False),
    ('brainstorm a story; set around a lake', True, False),
]


def _action_after():
    import re
    source = _swift("IdeateRouting.swift")
    pattern = re.search(r'actionAfter = try! NSRegularExpression\(\s*pattern: #"(.*?)"#\)', source, re.S).group(1)
    return re.compile(pattern)


@pytest.mark.parametrize("text,old,new", ACTION_RULE_CASES)
def test_the_action_rule_only_drops_creative_noun_and_participle_uses(text, old, new):
    """"…and save money", "…, set in london", "…and book shop" and "…and order of games" are
    creative prompts, not requests: the rule needs the verb to be one. A request keeps being one."""
    assert bool(_action_after().search(text)) is new
