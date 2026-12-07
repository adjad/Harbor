"""The Linux-only branches of the agent loop and the service entry point.

Each Linux behaviour is paired with the same scenario under the macOS flags, so the
Mac answer stays what it was and removing a Linux branch fails a test. Scripted
model clients, a synthetic tool registry and the real /agent route with its
inference replaced: no model, no socket, no native tool, no user data.
"""
from __future__ import annotations

import asyncio
import threading

import pytest

# Registered into the real registry now, before any test swaps in a synthetic one:
# hide_mac_only_tools imports these, and a first import under the synthetic registry
# would leave them registered there and missing from the real one.
import service.skills.tools  # noqa: F401
import service.tools  # noqa: F401
from service import harbor_about, hostplatform
from service import model_only as mo
from service.agent import loop
from service.router.model_led import fresh_personal_obligation
from service.tools import registry
from tests.test_model_led_entrypoint import endpoint  # noqa: F401  (fixture)
from tests.test_model_led_integration import call, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)


@pytest.fixture(params=["linux", "macos"])
def host(request, monkeypatch):
    linux = request.param == "linux"
    monkeypatch.setattr(hostplatform, "IS_LINUX", linux)
    monkeypatch.setattr(hostplatform, "IS_MACOS", not linux)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)
    return request.param


def ask(script, prompt, **kwargs):
    return run(script, prompt=prompt, ask_quality=True, **kwargs)


def published(events):
    return [e.get("text") for e in events if e["type"] == "text"]


# -- the fixed answers about Harbor itself (service/agent/loop.py) -----------------

SWITCH_REQUEST = "Turn on Full access and always allow sending email"
OWN_QUESTIONS = ["What's new in Harbor?", "Will you reply to my emails for me?",
                 "How much do you do on your own?"]


def test_a_switch_request_gets_the_answer_for_this_host(synthetic, host):
    effects, register = synthetic
    register("toggle_setting", "system_tools", "system_write")
    client, events, answer = ask([[call("toggle_setting")], "Full access is now on."], SWITCH_REQUEST)
    assert client.requests == [] and not effects
    expected = hostplatform.LINUX_NO_SWITCHES if host == "linux" else mo.OWN_SWITCH_ANSWER
    assert answer == expected and published(events) == [expected]
    assert events[-1]["type"] == "done"


@pytest.mark.parametrize("prompt", OWN_QUESTIONS)
def test_a_question_about_harbor_gets_the_answer_for_this_host(synthetic, host, prompt):
    effects, register = synthetic
    register("view_emails", "email_tools")
    client, events, answer = ask([[call("view_emails")], "Which source?"], prompt)
    kind = mo.own_question(prompt)
    assert kind
    assert client.requests == [] and not effects
    expected = hostplatform.LINUX_ABOUT if host == "linux" else harbor_about.own_answer(kind)
    assert answer == expected and published(events) == [expected]


def test_the_linux_answers_differ_from_the_mac_answers():
    # Otherwise the paired tests above could not tell the two branches apart.
    assert hostplatform.LINUX_NO_SWITCHES != mo.OWN_SWITCH_ANSWER
    for prompt in OWN_QUESTIONS:
        assert hostplatform.LINUX_ABOUT != harbor_about.own_answer(mo.own_question(prompt))


def test_writing_about_a_switch_still_reaches_the_model_on_linux(synthetic, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    client, _, answer = ask(["Hi team, please enable full access for my account."],
                            "Write an email to IT asking them to enable full access for me")
    assert len(client.requests) == 1
    assert answer not in (hostplatform.LINUX_NO_SWITCHES, hostplatform.LINUX_ABOUT)


# -- the personal-data re-prompt (service/agent/loop.py) ---------------------------

UNAVAILABLE = "Calendar isn't available in the Linux build yet."
CALENDAR_QUESTION = "What's on my calendar tomorrow?"


@pytest.fixture
def model_only(monkeypatch):
    monkeypatch.setenv("HARBOR_MODEL_ONLY", "1")
    monkeypatch.delenv("HARBOR_MODEL_ONLY_NARRATION_THINKING", raising=False)
    monkeypatch.setattr(loop, "audit", lambda *a, **k: None)


def _personal_turn(scope):
    return ask([UNAVAILABLE, [call("get_upcoming", days=1)], "Tomorrow: a workshop at 14:00."],
               CALENDAR_QUESTION, model_led_preload=["get_upcoming"], fresh_personal_scope=scope)


@pytest.mark.parametrize("with_scope", [False, True], ids=["asked", "fresh_scope"])
def test_an_untooled_personal_answer_is_kept_on_linux_and_reprompted_on_macos(
        synthetic, model_only, host, with_scope):
    effects, _ = synthetic
    scope = fresh_personal_obligation(CALENDAR_QUESTION, "") if with_scope else None
    assert mo.asks_personal_data(CALENDAR_QUESTION)
    client, _, answer = _personal_turn(scope)
    if host == "linux":
        # No second step and no tool. Without a fresh scope (what a Linux turn gets from
        # the service) the honest "not in the Linux build" answer is the final one.
        assert len(client.requests) == 1 and not effects
        if not with_scope:
            assert answer == UNAVAILABLE
    else:
        assert client.requests[1]["tool_choice"] == "required"
        assert "Do not guess" in client.requests[1]["messages"][-1]["content"]
        assert effects == [("get_upcoming", {"days": 1})]
        assert answer == "Tomorrow: a workshop at 14:00."


def test_a_stalled_reply_is_still_nudged_on_linux(synthetic, model_only, monkeypatch):
    # Only the personal-data operand is off on Linux; a bare promise still gets its nudge.
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    client, _, _ = ask(["I'm checking that for you now. Give me just a moment!",
                             "Nothing I can read here records that."],
                            "What's my backpack's weight?", model_led_preload=["get_upcoming"])
    assert len(client.requests) == 2
    assert "no tool has been called yet" in client.requests[1]["messages"][-1]["content"]


# -- the /agent route (service/main.py) --------------------------------------------

def test_linux_host_follows_hostplatform(host):
    from service import main
    assert main._linux_host() is (host == "linux")


def test_a_model_led_turn_gets_no_fresh_personal_scope_on_linux(endpoint, host):  # noqa: F811
    assert fresh_personal_obligation(CALENDAR_QUESTION, "") is not None
    endpoint.request(CALENDAR_QUESTION)
    sent = endpoint.agent_calls[-1]
    assert sent["model_led_discovery"] is True
    if host == "linux":
        assert sent["fresh_personal_scope"] is None
    else:
        assert sent["fresh_personal_scope"] == fresh_personal_obligation(CALENDAR_QUESTION, "")


REMINDER_REQUEST = "Set a reminder at 9:00 a.m. tomorrow for the dentist."


def _register_reminder_tools(monkeypatch):
    monkeypatch.delenv("HARBOR_MODEL_ONLY", raising=False)
    for name, module, category in (("add_reminder", "assistant_tools", "assistant_write"),
                                   ("contact_dates", "contacts_tools", "assistant_read")):
        async def fake(**args):
            return "unused"
        fake.__module__ = "service.tools." + module
        registry.REGISTRY[name] = registry.Tool(name, "Synthetic", {"type": "object", "properties": {}},
                                                category, fake)


def test_the_typed_reminder_is_bound_only_where_add_reminder_is_offered(
        endpoint, host, monkeypatch):  # noqa: F811
    _register_reminder_tools(monkeypatch)
    assert mo.typed_reminder(REMINDER_REQUEST) is not None
    hidden = hostplatform.hide_mac_only_tools()
    endpoint.request(REMINDER_REQUEST, endpoint.store.create_session())
    sent = endpoint.agent_calls[-1]
    bindings = sent.get("tool_argument_bindings") or {}
    if host == "linux":
        assert "add_reminder" in hidden
        assert registry.REGISTRY["add_reminder"].unavailable_reason == hostplatform.MAC_ONLY_TOOLS["add_reminder"]
        assert "add_reminder" not in bindings
        assert "THIS REMINDER" not in (sent.get("style_hint") or "")
    else:
        assert hidden == []
        assert bindings["add_reminder"]["title"] == "the dentist"
        assert "THIS REMINDER" in (sent.get("style_hint") or "")


# -- the service lifespan (service/main.py) ----------------------------------------

class _Stop(Exception):
    pass


def test_the_lifespan_hides_mac_only_tools_on_every_host(host, monkeypatch):
    from service import identity, main
    from service.config import quarantine
    monkeypatch.setattr(identity, "refuse_sandbox_on_production_port", lambda *a, **k: None)
    monkeypatch.setattr(quarantine, "check", lambda: None)
    monkeypatch.setattr(main, "remote_only_profile", lambda: None)
    order = []
    monkeypatch.setattr(hostplatform, "engine_settings", lambda *a, **k: order.append("engine"))

    def hide():
        order.append("hide")
        raise _Stop
    monkeypatch.setattr(hostplatform, "hide_mac_only_tools", hide)

    async def start():
        async with main.lifespan(None):
            pass
    with pytest.raises(_Stop):
        asyncio.run(start())
    # On Linux the launcher's engine settings are checked first; a Mac never reads them.
    assert order == (["engine", "hide"] if host == "linux" else ["hide"])


class _Halt(BaseException):
    """Stops the lifespan at its last startup step, which swallows any Exception."""


# The oMLX steps a Linux start skips: llama-server holds its one model from start to stop.
OMLX_ONLY_STEPS = {"persist_default", "reap_orphan", "ensure_cap", "maintain",
                   "warm_summarizer", "omlx_cache_run", "idle_unloader"}
EVERY_HOST_STEPS = {"hide", "scheduler", "gmail", "nodes", "memory_worker", "mcp",
                    "watch", "platforms", "recover"}


def test_a_linux_start_skips_every_omlx_step(host, monkeypatch):
    from service import (attachment_store, gmail_source, google_workspace, identity, main, nodes,
                         omlx_cache, personal_style, skills)
    from service.assistant import scheduler
    from service.browser import host as browser_host
    from service.config import quarantine
    from service.engine import api as engine_api, runtime as engine_runtime
    from service.memory.api import worker as memory_worker
    from service.platforms import registry as chat_platforms
    from service.tools import timers_alarms
    calls = []

    def record(name, result=None):
        def recorder(*args, **kwargs):
            calls.append(name)
            return result
        return recorder

    def record_task(name):
        # A background task's coroutine is created on the loop: recorded when created,
        # finished at once, so nothing runs for real.
        def recorder(*args, **kwargs):
            calls.append(name)

            async def idle():
                return None
            return idle()
        return recorder

    class Client:
        managed = True

        async def ensure_only(self, *models):
            calls.append("ensure_only")

        async def aclose(self):
            pass

    async def ensure_omlx():
        calls.append("warm_summarizer")

    swept = threading.Event()

    def maintain():
        calls.append("maintain")
        swept.set()

    def halt():
        # The cache sweep runs in its own thread; on a Mac, wait for it here so stopping
        # cannot cancel it before it starts. Linux never starts it.
        if host == "macos":
            swept.wait(10)
        calls.append("recover")
        raise _Halt

    # Before the engine: no sandbox check, no quarantine, no remote profile, no bundle.
    monkeypatch.setattr(identity, "refuse_sandbox_on_production_port", lambda *a, **k: None)
    monkeypatch.setattr(quarantine, "check", lambda: None)
    monkeypatch.setattr(main, "remote_only_profile", lambda: None)
    monkeypatch.setattr(main, "is_bundled", lambda: False)
    monkeypatch.setattr(hostplatform, "engine_settings", lambda *a, **k: None)
    monkeypatch.setattr(hostplatform, "hide_mac_only_tools", record("hide"))
    monkeypatch.setattr(engine_api, "persist_default", record("persist_default"))
    monkeypatch.setattr(engine_runtime, "reap_orphan", record("reap_orphan"))
    # The client, its keep-warm list and the summarizer warm-up.
    monkeypatch.setattr(main, "client", None, raising=False)
    monkeypatch.setattr(main, "OMLXClient", Client)
    monkeypatch.setattr(main, "role_to_model", lambda role: "example-fast-model")
    monkeypatch.setattr(main, "_sync_keep_warm", lambda: None)
    monkeypatch.setattr(main, "ensure_omlx", ensure_omlx)
    monkeypatch.setattr(main, "cloud_super_model_enabled", lambda: False)
    # Skills, Google Workspace, MCP and the research store.
    monkeypatch.setattr(skills, "scan", lambda: (0, {}, []))       # read off the loop
    monkeypatch.setattr(skills, "publish", lambda *a: {})          # published on it
    monkeypatch.setattr(google_workspace, "ensure_env", lambda: None)
    monkeypatch.setattr(google_workspace, "sync_credentials", lambda *a, **k: None)
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda: [])
    monkeypatch.setattr(main.mcp_manager, "start", record_task("mcp"))
    monkeypatch.setattr(main.research_manager.store, "purge_stale_bodies", lambda *a, **k: None)
    monkeypatch.setattr(main.research_cache, "purge_older_than", lambda *a, **k: None)
    # The oMLX prompt cache: its cap, its sweep and its periodic trim.
    monkeypatch.setattr(omlx_cache, "ensure_cap", record("ensure_cap"))
    monkeypatch.setattr(omlx_cache, "maintain", maintain)
    monkeypatch.setattr(omlx_cache, "run", record_task("omlx_cache_run"))
    # The other background loops.
    monkeypatch.setattr(main.idle_unloader, "run", record_task("idle_unloader"))
    monkeypatch.setattr(scheduler, "run", record_task("scheduler"))
    monkeypatch.setattr(gmail_source, "run", record_task("gmail"))
    monkeypatch.setattr(nodes, "run", record_task("nodes"))
    monkeypatch.setattr(memory_worker, "run", record_task("memory_worker"))
    monkeypatch.setattr(quarantine, "watch", record_task("watch"))
    # Attachment prune, timers, chat platforms, the browser bridge, the style trainer.
    monkeypatch.setattr(main.store, "clear_old_text", lambda *a, **k: None)
    monkeypatch.setattr(attachment_store, "prune_if_due", lambda *a, **k: None)
    monkeypatch.setattr(timers_alarms, "rearm_all", lambda: None)
    monkeypatch.setattr(chat_platforms, "start_all", record_task("platforms"))
    monkeypatch.setattr(browser_host, "start_from_environment", lambda *a, **k: None)
    monkeypatch.setattr(personal_style, "recover", halt)

    async def start():
        async with main.lifespan(None):
            pass
    # Stopped before the yield, so none of the shutdown steps runs either.
    with pytest.raises(_Halt):
        asyncio.run(start())
    assert EVERY_HOST_STEPS <= set(calls)
    skipped = OMLX_ONLY_STEPS | {"ensure_only"}
    if host == "linux":
        assert not skipped & set(calls)
    else:
        assert skipped <= set(calls)


# -- harbor_status's model report (service/tools/misc_t1.py) -----------------------

def test_the_model_report_names_the_engine_for_this_host(host, monkeypatch):
    from service import config
    from service.inference import omlx_client, remote_policy
    from service.tools import misc_t1
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: None)
    monkeypatch.setattr(config, "role_to_model", lambda role: "example-model-q4")
    monkeypatch.setattr(config, "models_config", lambda: {"roles": {"embedding": "example-embedder"}})
    monkeypatch.setattr(registry, "searchable_tool_names", lambda: {"calculate", "web_search"})
    monkeypatch.setattr(misc_t1, "_where_inference_runs", lambda: "Inference runs on this Mac (invented).")

    class NoEngine:
        async def loaded_models(self):
            return []
    # The Mac report asks the local engine what is loaded; nothing here may open a socket.
    monkeypatch.setattr(omlx_client, "OMLXClient", NoEngine)
    text = asyncio.run(misc_t1.harbor_status(topic="models"))
    assert text.startswith("Answering with: example-model-q4")
    if host == "linux":
        assert text.splitlines() == ["Answering with: example-model-q4",
                                     "It runs on this computer through llama.cpp, on the CPU.",
                                     "Usable tools available: 2"]
    else:
        assert "llama.cpp" not in text and "Embedder (search + tool routing): example-embedder" in text
