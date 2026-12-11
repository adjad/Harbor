"""Interface 1 of the Linux build (docs/linux/BUILD_PLAN.md): feature files decide which
tools are offered, the service mounts and starts them, what Harbor says about itself
follows them, and actions run through in-service executors.

Fake features and invented data only: no D-Bus, no model, no socket, no account.
"""
from __future__ import annotations

import asyncio
import pkgutil
import threading
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from starlette.testclient import TestClient

import service.skills.tools  # noqa: F401 - registers use_skill
import service.tools  # noqa: F401 - registers every built-in tool
from service import hostplatform
from service.assistant import outbox
from service.assistant.hub import Hub
from service.assistant.store import AssistantStore
from service.linux import capabilities, executors, wording
from service.tools.registry import REGISTRY, routable_tool_names

NO_ACCOUNT = "No calendar account is connected. Connect one in Settings."


@pytest.fixture(autouse=True)
def as_linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)
    monkeypatch.setattr(executors, "_handlers", {})
    monkeypatch.setattr(capabilities, "_tasks", [])


class Feature(SimpleNamespace):
    """A feature file: `state` is what tools() answers, and may be changed."""

    def __init__(self, state, **more):
        super().__init__(state=state, asked=0, **more)

    def tools(self):
        self.asked += 1
        if isinstance(self.state, Exception):
            raise self.state
        return dict(self.state)


def use(**features):
    capabilities.use_features(features)
    return hostplatform.hide_mac_only_tools()


# -- which tools are offered ---------------------------------------------------------

def test_a_feature_file_turns_its_tools_on_and_leaves_the_rest_hidden():
    use(calendar=Feature({"get_upcoming": ""}))
    assert REGISTRY["get_upcoming"].unavailable_reason == "" and "get_upcoming" in routable_tool_names()
    assert hostplatform.mac_only_reason("get_upcoming") == ""
    # Not named by any file: still the fallback's reason.
    assert REGISTRY["view_emails"].unavailable_reason == hostplatform.MAC_ONLY_TOOLS["view_emails"]


def test_a_feature_can_hide_a_tool_the_fallback_does_not_name():
    assert "web_search" not in hostplatform.MAC_ONLY_TOOLS
    use(web=Feature({"web_search": "Invented reason."}))
    assert REGISTRY["web_search"].unavailable_reason == "Invented reason."


def test_changed_reads_one_area_again_and_tells_the_shell(monkeypatch):
    from service.assistant.hub import hub
    told = []
    monkeypatch.setattr(hub, "publish_sync", lambda event, **k: told.append((event, k)))
    calendar, mail = Feature({"get_upcoming": NO_ACCOUNT}), Feature({"view_emails": "Invented."})
    use(calendar=calendar, mail=mail)
    for _ in range(3):
        assert hostplatform.mac_only_reason("get_upcoming") == NO_ACCOUNT
    assert (calendar.asked, mail.asked) == (1, 1)           # kept, not asked each time
    calendar.state = {"get_upcoming": ""}
    assert REGISTRY["get_upcoming"].unavailable_reason == NO_ACCOUNT
    capabilities.changed("calendar")
    assert REGISTRY["get_upcoming"].unavailable_reason == "" and (calendar.asked, mail.asked) == (2, 1)
    assert told == [({"type": "capabilities", "area": "calendar"}, {"durable": False})]
    calendar.state = {"get_upcoming": NO_ACCOUNT}           # the account was removed
    capabilities.changed("calendar")
    assert REGISTRY["get_upcoming"].unavailable_reason == NO_ACCOUNT
    with pytest.raises(KeyError):
        capabilities.changed("no_such_area")


def test_a_tool_no_longer_named_goes_back_to_the_fallback():
    calendar = Feature({"get_upcoming": ""})
    use(calendar=calendar)
    calendar.state = {}
    capabilities.changed("calendar")
    assert REGISTRY["get_upcoming"].unavailable_reason == hostplatform.MAC_ONLY_TOOLS["get_upcoming"]


def test_a_tool_turned_on_keeps_its_own_switch(monkeypatch):
    from service.tools import behavior_tools
    name = sorted(behavior_tools.BEHAVIOR_TOOL_NAMES)[0]
    monkeypatch.setattr(REGISTRY[name], "unavailable_reason", "")
    switch = ["Learning is off (invented)."]
    monkeypatch.setattr(behavior_tools, "_unavailable", lambda: switch[0])
    area = Feature({name: "Needs mail."})
    use(habits=area)
    assert REGISTRY[name].unavailable_reason == "Needs mail."
    area.state = {name: ""}
    capabilities.changed("habits")
    assert REGISTRY[name].unavailable_reason == switch[0]
    switch[0] = ""
    behavior_tools.sync_availability()
    assert REGISTRY[name].unavailable_reason == ""


def test_two_files_naming_one_tool_must_both_say_it_works():
    use(a=Feature({"get_upcoming": ""}), b=Feature({"get_upcoming": "Invented."}))
    assert REGISTRY["get_upcoming"].unavailable_reason == "Invented."


@pytest.mark.parametrize("answer", [RuntimeError("invented"), {"get_upcoming": None}, {"get_upcoming": False}])
def test_a_broken_feature_hides_its_tools_and_not_the_others(answer):
    calendar = Feature({"get_upcoming": ""})
    use(calendar=calendar, mail=Feature({"view_emails": ""}))
    calendar.state = answer
    capabilities.changed("calendar")
    assert "couldn't check" in REGISTRY["get_upcoming"].unavailable_reason
    assert REGISTRY["view_emails"].unavailable_reason == ""
    assert [row[:2] for row in capabilities.doctor()] == [("calendar", "missing")]
    calendar.state = {"get_upcoming": ""}
    capabilities.changed("calendar")
    assert REGISTRY["get_upcoming"].unavailable_reason == "" and capabilities.doctor() == []


def test_a_feature_broken_from_the_start_leaves_the_fallback():
    use(calendar=Feature(RuntimeError("invented")))
    assert REGISTRY["get_upcoming"].unavailable_reason == hostplatform.MAC_ONLY_TOOLS["get_upcoming"]


def test_a_late_answer_never_replaces_a_newer_one():
    entered, release = threading.Event(), threading.Event()
    calendar = Feature({"get_upcoming": NO_ACCOUNT})
    use(calendar=calendar)

    def slow():
        entered.set()
        assert release.wait(10)
        return {"get_upcoming": NO_ACCOUNT}
    calendar.tools = slow
    first = threading.Thread(target=capabilities.changed, args=("calendar",))
    first.start()
    assert entered.wait(10)
    calendar.tools = lambda: {"get_upcoming": ""}
    capabilities.changed("calendar")
    release.set()
    first.join(10)
    assert REGISTRY["get_upcoming"].unavailable_reason == ""


def test_a_mac_never_reads_a_feature_file(monkeypatch):
    calendar = Feature({"web_search": "Invented."})
    capabilities.use_features({"calendar": calendar})
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert hostplatform.hide_mac_only_tools() == []
    assert hostplatform.mac_only_reason("web_search") == ""
    capabilities.changed("calendar")
    assert calendar.asked == 0 and REGISTRY["web_search"].unavailable_reason == ""


# -- the feature files in the tree ---------------------------------------------------

def test_features_are_found_by_file_name_and_a_bad_one_stops_nothing(tmp_path, monkeypatch):
    from service.linux import features
    (tmp_path / "invented_good.py").write_text("AREA = 'invented_good'\ndef tools(): return {'get_upcoming': ''}\n")
    (tmp_path / "invented_bad.py").write_text("raise RuntimeError('invented')\n")
    (tmp_path / "invented_misnamed.py").write_text("AREA = 'other'\ndef tools(): return {}\n")
    (tmp_path / "_helper.py").write_text("raise RuntimeError('never imported')\n")
    monkeypatch.setattr(features, "__path__", [str(tmp_path)])
    capabilities.use_features(None)
    assert list(capabilities.features()) == ["invented_good"]
    assert capabilities.reason("get_upcoming") == ""
    assert {row[0] for row in capabilities.doctor()} == {"invented_bad", "invented_misnamed"}


def test_every_real_feature_file_keeps_to_the_interface():
    from service.linux import features as package
    names = {info.name for info in pkgutil.iter_modules(package.__path__) if not info.name.startswith("_")}
    capabilities.use_features(None)
    found = capabilities.features()
    assert set(found) == names                               # every one imports
    owner: dict[str, str] = {}
    for area, module in found.items():
        for tool, why in module.tools().items():
            assert tool in REGISTRY, f"{area} names {tool}, which is not a tool"
            assert tool not in owner, f"{area} and {owner.get(tool)} both name {tool}"
            owner[tool] = area
            assert why == "" or (why[0].isupper() and why.endswith(".")), f"{area}: {tool}: {why!r}"
        for name, state, text in module.doctor():
            assert name and state in {"ok", "limited", "missing"} and text.strip(), area


# -- what the service does with them -------------------------------------------------

def test_routers_are_mounted_after_the_services_own_routes():
    from service import main
    mine = APIRouter()
    mine.get("/linux/invented")(lambda: {"invented": True})
    mine.get("/taken")(lambda: {"owner": "feature"})
    app = FastAPI()
    app.get("/taken")(lambda: {"owner": "service"})
    capabilities.use_features({
        "invented": Feature({"get_upcoming": NO_ACCOUNT}, routers=lambda: [mine],
                            doctor=lambda: [("calendar", "missing", NO_ACCOUNT)]),
        "broken": Feature({}, routers=lambda: 1 / 0)})
    main._mount_linux_routers(app)
    client = TestClient(app)
    assert client.get("/linux/invented").json() == {"invented": True}
    assert client.get("/taken").json() == {"owner": "service"}
    report = client.get("/linux/capabilities").json()
    assert report["tools"] == {"get_upcoming": {"available": False, "reason": NO_ACCOUNT}}
    assert {"name": "calendar", "state": "missing", "text": NO_ACCOUNT} in report["checks"]
    assert any(row["name"] == "broken" and row["state"] == "missing" for row in report["checks"])


def test_start_runs_once_each_and_its_background_work_is_the_services():
    began, ended = [], []

    async def work():
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(True)

    async def scenario():
        app, tasks = object(), []

        def start(given):
            began.append(given)
            capabilities.background(work(), "invented")

        async def wrong(_app):
            pass
        capabilities.use_features({"a": Feature({}, start=lambda _app: 1 / 0), "b": Feature({}, start=wrong),
                                   "c": Feature({}, start=start)})
        capabilities.start(app, tasks)
        assert began == [app] and [task.get_name() for task in tasks] == ["invented"]
        assert {row[0] for row in capabilities.doctor()} == {"a", "b"}
        await asyncio.sleep(0)
        task = tasks[0]
        task.cancel()                                        # what shutdown and Reset Harbor do
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)
        assert tasks == [] and ended == [True]
    asyncio.run(scenario())


# -- what Harbor says about itself ---------------------------------------------------

MINIMUM_NOTE = (
    "This is Harbor's Linux build. Not available here yet: mail, messages, contacts, calendar, "
    "reminders, timers, notes, browser history, the day brief, skills and controlling apps or "
    "settings. If asked for one of these, say it is not available in the Linux build yet. "
    "Never invent emails, events, reminders or messages, and never claim to have sent, "
    "scheduled or changed one.")


def test_with_no_feature_the_note_is_the_minimum_builds():
    assert wording.index_note() == MINIMUM_NOTE
    assert "I can also" not in wording.about()


def test_the_note_and_the_about_text_follow_the_live_states():
    calendar = Feature({"get_upcoming": NO_ACCOUNT, "add_calendar_event": NO_ACCOUNT,
                        "update_event": NO_ACCOUNT, "cancel_event": NO_ACCOUNT})
    use(calendar=calendar)
    for text in (wording.index_note(), wording.about()):
        assert text.count(NO_ACCOUNT) == 1                   # once, not per tool
        assert "contacts, reminders" in text                 # calendar left the "not in this build" list
    calendar.state = dict.fromkeys(calendar.state, "")
    capabilities.changed("calendar")
    note, about = wording.index_note(), wording.about()
    assert NO_ACCOUNT not in note + about and "calendar" not in note
    assert note.endswith("changed one unless a tool did it.")
    assert "I can also read your calendar and add, move and cancel calendar events." in about
    assert "Your calendar goes only between this computer and the accounts you connected." in about
    for text in (note, about):
        assert "Mac" not in text and "notch" not in text


def test_reading_without_sending_is_said():
    use(mail=Feature({"view_emails": ""}))
    assert "Not available here yet: sending mail, messages," in wording.index_note()


def test_can_you_questions_get_the_live_answer():
    from service.tools import misc_t1
    use(calendar=Feature({"get_upcoming": ""}), mail=Feature({"view_emails": "No mail account is connected."}))
    assert misc_t1.harbor_capabilities(query="can you see my calendar?").startswith("Yes, I can read your calendar.")
    assert misc_t1.harbor_capabilities(query="can you read my email?").startswith("No mail account is connected.")


def test_a_personal_source_is_only_what_can_be_read():
    assert not hostplatform.personal_source() and not hostplatform.personal_source("calendar")
    use(calendar=Feature({"get_upcoming": ""}))
    assert hostplatform.personal_source() and hostplatform.personal_source("calendar")
    assert not hostplatform.personal_source("mail") and not hostplatform.personal_source("communications")


def test_a_turn_must_read_a_source_that_works_here(monkeypatch):
    from service import main
    question = "What's on my calendar tomorrow?"
    assert main._fresh_personal_scope(question, "") is None
    use(calendar=Feature({"get_upcoming": ""}))
    assert main._fresh_personal_scope(question, "")["scope"] == "calendar"
    assert main._fresh_personal_scope("Anything in my inbox today?", "") is None
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert main._fresh_personal_scope("Anything in my inbox today?", "")["scope"] == "mail"


# -- executors -----------------------------------------------------------------------

@pytest.fixture
def hub(tmp_path, monkeypatch):
    made = Hub(AssistantStore(tmp_path / "assistant.db"))
    monkeypatch.setattr(outbox, "hub", made)
    return made


EVENT = {"title": "Invented workshop", "when_ts": 2_000_000_000.0, "duration_min": 30, "location": ""}
CREATED = {"ok": True, "status": "succeeded", "error": "", "source_id": "invented-1"}


def test_a_send_runs_its_executor_with_no_shell_connected(hub):
    seen = []

    async def send(event):
        seen.append(event)
        return {"ok": True}
    executors.register("send_email", send)
    result = asyncio.run(outbox.request("send_email", {"to": "pat@example.com", "body": "Hi"}))
    assert result["ok"] is True and result["status"] == "succeeded" and result["dispatch_started"] is True
    assert len(seen) == 1 and seen[0]["type"] == "send_email" and seen[0]["action_id"] == result["action_id"]
    assert seen[0]["to"] == "pat@example.com" and not hub.has_subscribers


@pytest.mark.parametrize("kind, status", [("send_email", "not_attempted"), ("create_calendar_event", "failed")])
def test_an_action_with_no_executor_is_refused_even_with_a_shell_connected(hub, kind, status):
    async def scenario():
        queue = hub.subscribe()
        result = await outbox.request(kind, dict(EVENT))
        assert queue.empty()                                 # the shell is never asked to do it
        return result
    result = asyncio.run(scenario())
    assert (result["ok"], result["status"], result["error"]) == (False, status, executors.NOTHING_SET_UP)


def test_only_a_raised_proof_counts_as_not_sent(hub):
    def refused(event):
        raise executors.NotAttempted("The server refused the connection, so nothing was sent.")

    def claims(event):
        return {"ok": False, "status": "not_attempted", "error": "trust me", "dispatch_started": False}

    def fails(event):
        raise OSError("invented")
    for work, status in ((refused, "not_attempted"), (claims, "unknown"), (fails, "unknown"),
                         (lambda event: None, "unknown")):
        undo = executors.register("send_email", work)
        result = asyncio.run(outbox.request("send_email", {"to": "pat@example.com"}))
        assert result["ok"] is False and result["status"] == status, work
        assert ("server refused" in result["error"]) is (work is refused)
        undo()
        assert not executors.available("send_email")


def test_a_calendar_write_is_claimed_once_and_its_receipt_saved(hub):
    calls = []
    executors.register("create_calendar_event", lambda event: calls.append(event) or dict(CREATED))
    key = "capture:invented"
    for _ in range(2):                                       # the second reuses the saved receipt
        assert asyncio.run(outbox.request("create_calendar_event", dict(EVENT), idempotency_key=key)) == CREATED
    assert len(calls) == 1
    [row] = hub.store.reminder_actions_by_prefix(calls[0]["action_id"])
    assert row["result"] == CREATED and row["claim_token"]


@pytest.mark.parametrize("raised, status, tries", [
    (executors.NotAttempted("The calendar is read only, so nothing was added."), "failed", 2),
    (OSError("invented"), "unknown", 1)])
def test_an_uncertain_calendar_write_is_never_repeated(hub, raised, status, tries):
    calls = []

    def write(event):
        calls.append(event)
        raise raised
    executors.register("create_calendar_event", write)
    for _ in range(2):
        result = asyncio.run(outbox.request("create_calendar_event", dict(EVENT), idempotency_key="capture:x"))
        assert result["ok"] is False and result["status"] == status
    assert len(calls) == tries


def test_a_result_that_is_not_valid_is_unknown(hub):
    executors.register("create_calendar_event", lambda event: {"ok": True})
    assert asyncio.run(outbox.request("create_calendar_event", dict(EVENT)))["status"] == "unknown"


@pytest.mark.parametrize("stop", ["timeout", "cancel"])
def test_a_stop_or_a_timeout_never_cuts_an_action_in_half(hub, stop):
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()

        async def write(event):
            started.set()
            await release.wait()
            return dict(CREATED)
        executors.register("create_calendar_event", write)
        asked = asyncio.create_task(outbox.request("create_calendar_event", dict(EVENT),
                                                   0.05 if stop == "timeout" else 30,
                                                   idempotency_key="capture:slow"))
        await started.wait()
        if stop == "timeout":
            assert (await asked)["status"] == "unknown"
        else:
            asked.cancel()
            await asyncio.gather(asked, return_exceptions=True)
        release.set()
        await asyncio.gather(*capabilities._tasks)
        executors._handlers.clear()
        executors.register("create_calendar_event", lambda event: pytest.fail("ran twice"))
        # The late receipt was saved, and answers the next request.
        assert await outbox.request("create_calendar_event", dict(EVENT), idempotency_key="capture:slow") == CREATED
    asyncio.run(scenario())


def test_one_executor_per_kind():
    def one(event): ...
    executors.register("send_email", one)
    executors.register("send_email", one)
    with pytest.raises(ValueError):
        executors.register("send_email", lambda event: {})


def test_a_mac_never_uses_an_executor(hub, monkeypatch):
    executors.register("send_email", lambda event: pytest.fail("ran on a Mac"))
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)

    async def scenario():
        assert await outbox.app_connected(0) is False
        result = await outbox.request("send_email", {"to": "pat@example.com"}, 0.05)
        assert result["status"] == "not_attempted" and "app is not connected" in result["error"]
        queue = hub.subscribe()
        assert (await outbox.request("send_email", {"to": "pat@example.com"}, 0.05))["status"] == "unknown"
        assert queue.get_nowait()["type"] == "send_email"
    asyncio.run(scenario())


# -- asking the shell, and listening to events ---------------------------------------

def test_ask_shell_waits_for_the_shells_answer(hub):
    async def scenario():
        executors.bind(asyncio.get_running_loop())
        try:
            ask = lambda: executors.ask_shell("ui_clipboard_read", {"limit": 5}, 5)  # noqa: E731
            assert await asyncio.to_thread(ask) is None      # no shell
            queue = hub.subscribe()
            assert ask() is None                             # would stop its own answer arriving
            waiting = asyncio.create_task(asyncio.to_thread(ask))
            event = await asyncio.wait_for(queue.get(), 5)
            assert event["type"] == "ui_clipboard_read" and event["limit"] == 5
            assert outbox.complete(event["action_id"], {"ok": True, "text": "invented"})
            assert await waiting == {"ok": True, "text": "invented"}
            late = await asyncio.to_thread(executors.ask_shell, "ui_look", {}, 0.05)
            assert late["ok"] is False and late["error"]
            with pytest.raises(ValueError):
                executors.ask_shell("send_email", {}, 1)
        finally:
            executors.bind(None)
    asyncio.run(scenario())


def test_listeners_hear_events_without_counting_as_the_app(hub):
    async def scenario():
        heard = []
        hub.listen("sync_invented", lambda event: 1 / 0)     # never stops the next one
        stop = hub.listen("sync_invented", heard.append)
        assert not hub.has_subscribers
        await hub.publish({"type": "sync_invented", "n": 1}, durable=False)
        await hub.publish({"type": "other_invented"}, durable=False)
        await asyncio.to_thread(hub.publish_sync, {"type": "sync_invented", "n": 2}, durable=False)
        await asyncio.sleep(0.05)
        assert [event["n"] for event in heard] == [1, 2]
        stop()
        await hub.publish({"type": "sync_invented", "n": 3}, durable=False)
        await asyncio.sleep(0.05)
        assert len(heard) == 2
    asyncio.run(scenario())


def test_reset_asks_every_feature_to_forget_and_reports_what_stayed(monkeypatch):
    from service import harbor_reset
    asked = []

    async def slowly():
        asked.append("accounts")
        return []

    def broken():
        asked.append("broken")
        raise RuntimeError("invented")

    use(accounts=Feature({}, forget=slowly), broken=Feature({}, forget=broken),
        keys=Feature({}, forget=lambda: ["One saved key is still in the keyring."]), plain=Feature({}))
    problems = []
    asyncio.run(harbor_reset._remove_legacy_keys(None, problems))
    assert asked == ["accounts", "broken"]
    assert [p["detail"] for p in problems] == [
        "Harbor couldn't remove everything it saved for broken outside its own folder.",
        "One saved key is still in the keyring."]
