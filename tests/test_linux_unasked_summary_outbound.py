"""A Daily Summary that runs on Linux with no window open, from mail and chats on this computer
(service/assistant/scheduler.py, brief.run_scheduled_brief): it sends nothing, carries out nothing,
calls no model and opens no connection. What it makes waits in the store for the next card.

The inbox summary the Brief shows beside it is a model call of its own (mail_gists._resident_reply).
It may reach a cloud model only with "Everything" on: with no cloud, or with cloud only for other
kinds of work, it stays on this computer. Facts Harbor learned about the person are in neither.
All names, addresses and text here are invented."""
from __future__ import annotations

import asyncio
import socket
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import service.config as config
from service import hostplatform, idle
from service.assistant import brief, mail_gists, outbox, scheduler
from service.assistant.hub import hub
from service.assistant.store import AssistantStore
from service.inference import omlx_client, remote_policy
from service.linux import executors
from service.tools import email_tools as E, imessage_tools as M

CLOUD = "example/cloud-model"
LEARNED = "Works at Fernhill Robotics"          # a learned fact; it must reach no model
SETTINGS = ["no cloud", "cloud for other work", "everything"]


def _cloud(monkeypatch, setting):
    """The person's cloud choice, as service.config and remote_policy read it."""
    if setting == "everything":
        monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: SimpleNamespace(model_id=CLOUD, max_tokens=16384, generation_roles=("fast", "chat")))
        monkeypatch.setattr(remote_policy, "remote_parity", lambda: True)
        return
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: None)
    monkeypatch.setattr(remote_policy, "remote_parity", lambda: False)
    if setting == "cloud for other work":
        base = config.models_config()
        inference = dict(base.get("inference") or {})
        bindings = dict(inference.get("bindings") or {})
        for role in config.CLOUD_ASSIGNABLE_ROLES:            # every role a lesser setting can hand over
            bindings[role] = {"endpoint": "cloud", "model_id": CLOUD}
        inference.update(bindings=bindings, super_model={"enabled": True, "model_id": CLOUD})
        monkeypatch.setattr(config, "models_config", lambda: {**base, "inference": inference})


@pytest.fixture
def outward(monkeypatch):
    """Everything that could leave this computer or act for the person, recorded."""
    seen = []

    def record(what):
        def stop(*args, **_kw):
            seen.append(what)
            raise AssertionError(f"{what} during an unasked summary")
        return stop
    monkeypatch.setattr(socket.socket, "connect", record("a connection"))
    monkeypatch.setattr(socket.socket, "connect_ex", record("a connection"))
    monkeypatch.setattr(socket, "create_connection", record("a connection"))
    monkeypatch.setattr(omlx_client.OMLXClient, "chat", record("a model call"))
    monkeypatch.setattr(omlx_client.OMLXClient, "ensure_only", record("a model load"))
    monkeypatch.setattr(brief, "_brief_synthesis", record("a model call"))
    monkeypatch.setattr(mail_gists, "_resident_reply", record("a model call"))
    monkeypatch.setattr(executors, "call", record("an action"))
    monkeypatch.setattr(outbox, "request", record("an action"))
    return seen


@pytest.fixture
def mine(monkeypatch, tmp_path):
    """Linux, no window open, plugged in, the evening run due, and mail and chats on this computer."""
    made = AssistantStore(tmp_path / "assistant.db")
    for module in (scheduler, brief):
        monkeypatch.setattr(module, "assistant_store", made)
    monkeypatch.setattr(hub, "_store", made)
    monkeypatch.setattr(hub, "_subs", set())
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(scheduler, "_brief_state_path", lambda: tmp_path / "brief_state.json")
    for name, value in (("_last_brief", None), ("_last_brief_loaded", False), ("_brief_attempts", {}),
                        ("_brief_task", None), ("_YIELD_POLL_S", 0.01), ("_held_for_chat", lambda: False),
                        ("_awaiting_first_permission", lambda _now: False), ("_saving_power", lambda: False),
                        ("_pending_slot", lambda _now: (date.today(), "evening"))):
        monkeypatch.setattr(scheduler, name, value)
    monkeypatch.setattr(idle, "_foreground_turns", 0)
    monkeypatch.setattr("service.assistant.sync_status.ensure_daily_sources",
                        AsyncMock(return_value={"syncing": False, "sources": []}))
    now = datetime.now().timestamp()
    monkeypatch.setattr(scheduler, "_sync_status", {
        source: {"available": True, "count": 1, "last_sync": now} for source in ("calendar", "reminders")})
    monkeypatch.setattr(brief.assistant_store, "upcoming", lambda now=0, days=7: [])
    monkeypatch.setattr(E, "_headers", "\n".join([
        f"{now - 1_000} | U | Google | Ola Brandt | Can we move Thursday's review?",
        f"{now - 2_000} | U | work@example.test | Quarry Books | Your order has shipped",
    ]))
    for name, value in (("_headers_sync_generation", 1), ("_email_available", True),
                        ("_email_sync_pending", False), ("_email_read_source", "mail_app")):
        monkeypatch.setattr(E, name, value)
    monkeypatch.setattr(M, "_parse_lines", lambda: [(now - 500, "Ola", "Running ten minutes late")])
    monkeypatch.setattr(M, "_lines", f"V2 | {now - 500} | U | chat:1 | Ola | Running ten minutes late")
    monkeypatch.setattr(M, "_sync_completed", True)
    monkeypatch.setattr(M, "_available", True)
    from service.memory import profile
    monkeypatch.setattr(profile, "load", lambda: {"facts": [{"text": LEARNED, "origin": "mail"}]})
    return made


def _run():
    async def go():
        task = scheduler._start_daily_brief()
        assert task is not None, "the summary didn't start"
        await task
    asyncio.run(go())


@pytest.mark.parametrize("setting", SETTINGS)
def test_an_unasked_summary_does_nothing_but_wait_for_a_card(mine, outward, monkeypatch, setting):
    _cloud(monkeypatch, setting)
    _run()
    assert outward == []
    rows = mine.pending_events()
    assert [row["payload"]["type"] for row in rows] == ["daily_brief"]           # nothing else, no send, no change
    assert "Ola" in rows[0]["payload"]["text"]                                   # made from the mail and chats here


class Engine:
    """A model client that records where each call went: this computer's engine or the cloud."""
    def __init__(self, managed):
        self.managed, self.calls = managed, []

    async def loaded_models(self):
        return [config.role_to_model("fast")]

    def keep_warm(self):
        return []

    def activity_key(self, model):
        return model

    async def chat(self, model, messages, **_kw):
        self.calls.append((model, self.managed, "".join(m["content"] for m in messages)))
        return {"choices": [{"finish_reason": "stop", "message": {"content": "Ola asked to move the review."}}]}


def _knows_the_person(monkeypatch):
    """What Harbor learned about the person, where the inbox summary's prompt is built from
    (memory.identity reads profile.load): their chosen name, and facts it learned from their mail."""
    from service.memory import identity, profile
    monkeypatch.setattr(identity, "user_name", lambda: "R. Vale")                  # the account's own name
    monkeypatch.setattr(identity, "user_emails", lambda: ["r.vale@example.test"])
    monkeypatch.setattr(profile, "load", lambda: {**profile.empty(),
                                                  "name": "Robin", "about": LEARNED, "goals": [LEARNED],
                                                  "facts": [{"text": LEARNED, "origin": "mail"}]})


@pytest.mark.parametrize("setting", SETTINGS)
def test_the_inbox_summary_reaches_a_cloud_model_only_with_everything(monkeypatch, setting):
    """The background tick (mail_gists.refresh) as it runs with no window open, from its prompt to its call."""
    _cloud(monkeypatch, setting)
    _knows_the_person(monkeypatch)
    everything = setting == "everything"
    engine = Engine(managed=not everything)                 # brief._c(): the cloud client only with Everything
    monkeypatch.setattr(brief, "_c", lambda: engine)
    monkeypatch.setattr(idle, "_foreground_turns", 0)
    from service.proactive import ask_gate
    monkeypatch.setattr(ask_gate, "wait_for_ask", AsyncMock(return_value=ask_gate.CLEAR))
    job = {"kind": "summary", "key": "k1", "rules": "Summarize the inbox in one sentence.",
           "lines": ["From Ola Brandt: Can we move Thursday's review?"], "ok": lambda _gist: True}
    monkeypatch.setattr(mail_gists, "_jobs", lambda now, force=False: [job])
    cache = {}
    monkeypatch.setattr(mail_gists, "_load", lambda: cache)
    monkeypatch.setattr(mail_gists, "_save", lambda: None)
    for name, value in (("_attempts", {}), ("_retry_at", {}), ("_next_call_at", 0.0)):
        monkeypatch.setattr(mail_gists, name, value)
    assert asyncio.run(mail_gists.refresh(force=True)) is True
    [(model, local, sent)] = engine.calls
    assert (model == CLOUD) is everything and local is not everything
    assert "Robin" in sent and "Ola Brandt" in sent             # the profile was there to be read
    assert LEARNED not in sent                                  # and what it learned stayed out


def test_a_cloud_client_without_everything_is_refused(monkeypatch):
    """A remote profile with no "Everything" (remote_parity off) keeps the inbox summary here: no call."""
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: SimpleNamespace(model_id=CLOUD, max_tokens=16384, generation_roles=("fast", "chat")))
    monkeypatch.setattr(remote_policy, "remote_parity", lambda: False)
    engine = Engine(managed=False)
    monkeypatch.setattr(brief, "_c", lambda: engine)
    assert asyncio.run(mail_gists._resident_reply("Summarize.", "mail", lambda: False, local_only=True)) is None
    assert engine.calls == []
